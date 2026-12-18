# -*- coding: utf-8 -*-
"""Общий багаж, кросс-групповые хелперы и вьюхи, переиспользуемые экспортами."""
import os
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from typing import List, Optional

import pandas as pd
from fastapi import APIRouter, Body, Depends, HTTPException, UploadFile, File
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app import models
from app.config import settings
from app.database import get_db
from app.providers import factory as provider_factory
from app.providers.errors import WbApiError
from app.providers.ozon import OZON_RU_COLUMNS
from app.providers.wb import DETAIL_RU_COLUMNS, DETAIL_UPLOAD_RENAME, SALES_RU_COLUMNS, V5_RU_COLUMNS
from app.services import (
    article_tokens as article_tokens_service,
    base_price as base_price_service,
    cabinets as cabinet_service,
    common as common_service,
    dashboard as dashboard_service,
    excel_import,
    excel_io,
    funnel as funnel_service,
    margin as margin_service,
    ozon_article,
    pdf_demand,
    photos as photos_service,
    pricing as pricing_service,
    promo_limits as promo_limits_service,
    refresh as refresh_service,
    replenish as replenish_service,
    sync as sync_service,
    thumbs as thumbs_service,
    tickets as tickets_service,
    warehouse as warehouse_service,
    xyz as xyz_service,
    yandex_disk as yandex_service,
)
from app.services.window import parse_window
from app.services.columns import export_cols


def _wb_creds(db=None):
    """WB-ключи активного кабинета для провайдера (None — фолбэк на .env).

    Contextvar активной связки виден не всегда: эндпоинт может выполняться в
    другом треде threadpool, чем get_db, и тогда `active_credentials` пуст.
    Раньше это молча уводило провайдер на .env-ключ (другой продавец) — при
    смене связки задачи уходили не тому продавцу. При пустом contextvar берём
    активную связку из сессии; если связка есть, а ключей в ней нет — ошибка,
    а не чужие ключи из .env (см. `cabinets.provider_credentials`).
    """
    return cabinet_service.provider_credentials(db, "wb") or None


def _oz_creds(db=None):
    """Ozon-ключи активного кабинета для провайдера (None — фолбэк на .env)."""
    return cabinet_service.provider_credentials(db, "ozon") or None


router = APIRouter()



def _parse_window400(date_from=None, date_to=None):
    """parse_window + превращает некорректную дату в HTTP 400 (а не 500)."""
    try:
        return parse_window(date_from, date_to)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Некорректная дата: {e}")


def _compare_window(date_from, date_to, ozon_small=True):
    """Окно предыдущего аналогичного периода или None, если compare невозможно."""
    try:
        f = date.fromisoformat(date_from)
        t = date.fromisoformat(date_to)
        delta = (t - f).days
        prev_from = f - timedelta(days=delta + (1 if ozon_small else 0))
        return prev_from, f - timedelta(days=1)
    except (ValueError, TypeError):
        return None


def _resolve_compare_window(date_from, date_to, mode="", compare_from=None,
                            compare_to=None, ozon_small=True):
    """Окно сравнения по режиму селектора «Сравнить ▾».

    mode:
      ""/"prev" — предыдущий аналогичный период (как ``_compare_window``);
      "custom"  — явные даты ``compare_from``/``compare_to`` (обе обязательны);
      "last_year" — то же окно, сдвинутое на год назад (год = 365 дней);
      "prev365" — 365 дней непосредственно перед текущим окном.
    Возвращает (prev_from, prev_to) либо None, если окно построить нельзя.
    """
    mode = (mode or "").strip().lower()
    if mode == "custom":
        try:
            return date.fromisoformat(compare_from), date.fromisoformat(compare_to)
        except (ValueError, TypeError):
            return None
    if mode == "last_year":
        try:
            f = date.fromisoformat(date_from)
            t = date.fromisoformat(date_to)
            return f - timedelta(days=365), t - timedelta(days=365)
        except (ValueError, TypeError):
            return None
    if mode == "prev365":
        try:
            f = date.fromisoformat(date_from)
            return f - timedelta(days=365), f - timedelta(days=1)
        except (ValueError, TypeError):
            return None
    return _compare_window(date_from, date_to, ozon_small=ozon_small)


_CMP_YEAR_MIN, _CMP_YEAR_MAX = 2000, 2100


def _cmp_short(d_from, d_to):
    """Короткая подпись окна для заголовка колонки (ДД.ММ–ДД.ММ.ГГГГ)."""
    if d_from == d_to:
        return d_from.strftime("%d.%m.%Y")
    if d_from.year == d_to.year:
        return "%s–%s" % (d_from.strftime("%d.%m"), d_to.strftime("%d.%m.%Y"))
    return "%s–%s" % (d_from.strftime("%d.%m.%Y"), d_to.strftime("%d.%m.%Y"))


def resolve_compare_periods(date_from, date_to, specs, ozon_small=False, limit=3):
    """Окна сравнения из параметра ``compare_periods`` для мультивыбора периодов.

    Токены через запятую, порядок задаёт порядок колонок:
      ``prev`` — предыдущий аналогичный период;
      ``last_year`` — то же окно год назад;
      ``prev365`` — 365 дней непосредственно перед текущим окном;
      ``year:2025`` — весь календарный год (01.01–31.12);
      ``custom:2025-03-01:2025-03-31`` — произвольный диапазон.
    Битые/пустые токены пропускаются, одинаковые окна схлопываются,
    возвращается не больше ``limit`` окон.
    """
    out = []
    seen = set()
    for raw in (specs or "").split(","):
        spec = raw.strip()
        if not spec:
            continue
        mode = spec
        if spec.startswith("year:"):
            mode = "year"
            try:
                year = int(spec.split(":", 1)[1].strip())
            except (TypeError, ValueError):
                continue
            if not (_CMP_YEAR_MIN <= year <= _CMP_YEAR_MAX):
                continue
            window = (date(year, 1, 1), date(year, 12, 31))
            label = "Весь %d" % year
            short = str(year)
        elif spec.startswith("custom:"):
            mode = "custom"
            parts = spec.split(":", 2)
            if len(parts) != 3:
                continue
            try:
                window = (date.fromisoformat(parts[1].strip()),
                          date.fromisoformat(parts[2].strip()))
            except (TypeError, ValueError):
                continue
            if window[0] > window[1]:
                continue
            label = "Произвольный период"
            short = _cmp_short(*window)
        elif spec in ("prev", "last_year", "prev365"):
            window = _resolve_compare_window(
                date_from, date_to, spec, ozon_small=ozon_small)
            if not window:
                continue
            if spec == "prev":
                label, short = "Предыдущий аналогичный", "пред. период"
            elif spec == "last_year":
                label, short = "Тот же период год назад", "год назад"
            else:
                label, short = "365 дней до периода", "365 дн. до"
        else:
            continue
        if window in seen:
            continue
        seen.add(window)
        out.append({
            "key": "cmp%d" % (len(out) + 1),
            "mode": mode,
            "label": label,
            "short": short,
            "date_from": window[0].isoformat(),
            "date_to": window[1].isoformat(),
        })
        if len(out) >= limit:
            break
    return out


def _resolve_links_param(db, links_param, mp_code=None):
    """Параметр `links=id,id,…` → список включённых связок (CabinetInfo).

    Связки отфильтровываются по marketplace (mp_code), иначе — только «свои»
    для запрошенного МП. Возвращает [] при пустом/невалидном параметре.
    Сравнение запускается только если связок больше одной.
    """
    if not links_param:
        return []
    out = []
    for part in str(links_param).split(","):
        part = part.strip()
        if not part.isdigit():
            continue
        info = cabinet_service.info_by_id(db, int(part))
        if info is None or not info.enabled or not info.schema:
            continue
        if mp_code and info.marketplace != mp_code:
            continue
        out.append(info)
    uniq = []
    seen = set()
    for i in out:
        if i.id in seen:
            continue
        seen.add(i.id)
        uniq.append(i)
    return uniq


def _apply_cabinet(db, cabinet):
    """Локальный выбор связки в разделе: переключает search_path сессии.

    `cabinet` — id связки (или None → ничего не делаем, работает активная из
    куки). Возвращает CabinetInfo либо бросает 404. Нужен там, где раздел
    показывает данные не активной, а выбранной в тулбаре связки (например
    «Потребность в товаре»).
    """
    if cabinet is None:
        return None
    inf = cabinet_service.info_by_id(db, int(cabinet))
    if inf is None or not inf.schema:
        raise HTTPException(status_code=404, detail="Связка не найдена")
    cabinet_service.apply_search_path(db, inf.schema)
    return inf


def _df_totals(df: pd.DataFrame, extra_skip=None) -> dict:
    """Итоговая строка по числовым колонкам df (для UI-футера)."""
    if df is None or df.empty:
        return {}
    skip = {"margin_pct", "delta_pct", "margin_per_one", "net_cost_est",
            "commission_per_one", "logistics_per_one", "logistics_out_per_one",
            "logistics_in_per_one", "storage_per_one", "services_per_one",
            "income_per_one",
            "revenue_per_one", "margin_gross_per_one", "return_rate",
            "avg_price", "product_rating", "feedback_rating",
            "avg_orders_per_day", "share_order_percent", "time_to_ready_min",
            "localization_percent", "conv_to_cart_percent",
            "conv_cart_to_order_percent", "conv_buyout_percent",
            "wb_club_avg_price", "wb_club_buyout_percent",
            "wb_club_avg_orders_per_day",
            "buyout_percent", "commission_ratio", "deduction_by_category_percent",
            "vat_percent",
            "past_avg_price",
            "dy_views", "dy_adds", "dy_orders", "dy_cancelled", "dy_buyouts",
            "dy_revenue", "dy_avg_price",
            # счётчики групп (суммировать бессмысленно — это «сколько в строке»)
            "sizes_count", "offers_count"}
    if extra_skip:
        skip = skip | set(extra_skip)
    out: dict = {}
    for c in df.columns:
        if c in skip:
            continue
        s = df[c]
        if s.dtype.kind in "iuf":
            out[c] = round(float(s.sum()), 2)
    return out


def _cashflow_received(db, from_, to_):
    """Фактически получено на р/с: -(сумма payments_amount) по периодам
    движения средств, пересекающимся с окном. Возвращает (received, periods)."""
    q = select(func.coalesce(func.sum(models.OzonCashFlow.payments_amount), 0.0))
    if from_:
        q = q.where(models.OzonCashFlow.period_end >= from_)
    if to_:
        q = q.where(models.OzonCashFlow.period_begin <= to_)
    try:
        paid = float(db.execute(q).scalar())
        periods = int(db.execute(
            select(func.count()).select_from(models.OzonCashFlow)
        ).scalar() or 0)
        return round(-paid, 2), periods
    except Exception:  # noqa: BLE001
        return None, 0


def req_window(date_from, date_to) -> dict:
    """Запрошенное окно — UI пишет фактический период запроса, а не зашитый."""
    return {"date_from": date_from or None, "date_to": date_to or None}


def ozon_date_range(db, model, column=None) -> dict:
    """Границы фактического покрытия по датам в таблице Ozon.

    Нужно UI, чтобы пустой результат объяснять фактами («в базе покрыто
    2026-02-21 … 2026-08-30»), а не зашитым в JS текстом: покрытие меняется при
    каждой загрузке, а окно запроса — нет.
    """
    col = column if column is not None else model.date
    try:
        row = db.execute(
            select(func.min(col), func.max(col), func.count())
        ).fetchone()
    except Exception:  # noqa: BLE001
        return {"date_from": None, "date_to": None, "rows": 0}
    d1, d2, n = row if row else (None, None, 0)
    return {
        "date_from": d1.isoformat() if d1 else None,
        "date_to": d2.isoformat() if d2 else None,
        "rows": int(n or 0),
    }


def ozon_detail_range(db) -> dict:
    """Покрытие детализации Ozon (ozon_detail_rows) — для маржи и раздела OZON API."""
    return ozon_date_range(db, models.OzonDetailRow)


# Удельные/процентные колонки детализации маржинальности: в «Итого» — среднее.
_MARGIN_AVG_TOTALS = (
    "margin_per_one", "margin_pct", "margin_roi_pct", "commission_per_one",
    "logistics_per_one", "logistics_out_per_one", "logistics_in_per_one",
    "storage_per_one", "income_per_one", "revenue_per_one",
    "margin_gross_per_one", "services_per_one", "return_rate", "delta_pct",
)


def _margin_detail_totals(df: pd.DataFrame, avg_cols=(), sum_cols=()) -> dict:
    """Итоги для «Детализации» маржинальности: суммы + средние по удельным.

    _df_totals даёт суммы денежных/количественных колонок (включая остатки WB);
    сверху добавляются `{avg}` для удельных и процентных показателей —
    фронт рендерит их как «≈ среднее по видимым строкам».
    ``avg_cols``/``sum_cols`` — динамические колонки сравнения периодов:
    удельные/процентные считаются средними, деньги и штуки — суммой
    (object-dtype _df_totals не суммирует).
    """
    totals = _df_totals(df)
    # margin_accrued хранится dtype=object (float + None) и _df_totals его
    # пропускает — суммируем вручную (без None).
    if "margin_accrued" in df.columns:
        s = pd.to_numeric(df["margin_accrued"], errors="coerce").dropna()
        if len(s):
            totals["margin_accrued"] = round(float(s.sum()), 2)
    # Колонки сравнения периодов: суммы (артикулы без данных пред. периода дают None).
    for c in ("sells_pp", "margin_pp", "delta_ru"):
        if c not in df.columns:
            continue
        s = pd.to_numeric(pd.Series(df[c]), errors="coerce").dropna()
        if len(s):
            totals[c] = round(float(s.sum()), 2)
    for c in tuple(_MARGIN_AVG_TOTALS) + tuple(avg_cols):
        if c not in df.columns:
            continue
        s = pd.to_numeric(pd.Series(df[c]), errors="coerce").dropna()
        if len(s):
            totals[c] = {"avg": round(float(s.mean()), 2)}
    for c in tuple(sum_cols):
        if c not in df.columns:
            continue
        s = pd.to_numeric(pd.Series(df[c]), errors="coerce").dropna()
        if len(s):
            totals[c] = round(float(s.sum()), 2)
    return totals


@router.get("/sales")
def api_sales(
    marketplace: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    articles: Optional[str] = None,
    db: Session = Depends(get_db),
):
    from_, to_ = _parse_window400(date_from, date_to)

    query = (
        select(
            models.Marketplace.code.label("marketplace"),
            models.Sale.date,
            models.Sale.article,
            func.max(models.Product.name).label("name"),
            func.sum(models.Sale.quantity).label("quantity"),
            func.sum(models.Sale.revenue).label("revenue"),
            func.sum(models.Sale.income).label("income"),
        )
        .select_from(models.Sale)
        .join(models.Marketplace, models.Sale.marketplace_id == models.Marketplace.id)
        .join(models.Product, models.Sale.article == models.Product.article)
        .where(models.Sale.date >= from_, models.Sale.date <= to_,
               models.Sale.source != "detail")
        .group_by(models.Marketplace.code, models.Sale.date, models.Sale.article)
        .order_by(models.Sale.date.desc(), models.Sale.article)
    )
    if marketplace:
        query = query.where(models.Marketplace.code == marketplace)
    arts_cond, arts_meta = article_tokens_service.sql_filter(
        db, articles, [models.Sale.article])
    if arts_cond is not None:
        query = query.where(arts_cond)

    rows = [
        {
            "date": str(r.date),
            "marketplace": r.marketplace,
            "article": r.article,
            "name": r.name,
            "quantity": int(r.quantity or 0),
            "revenue": float(r.revenue or 0),
            "income": float(r.income or 0),
        }
        for r in db.execute(query)
    ]
    _t = _df_totals(pd.DataFrame(rows)) if rows else {}
    resp = {"rows": rows, "count": len(rows), "date_from": str(from_), "date_to": str(to_), "totals": _t}
    if arts_meta:
        resp["articles"] = arts_meta
    return resp


@router.get("/funnel")
def api_funnel(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    article_like: Optional[str] = None,
    articles: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Строки воронки продаж WB из funnel_metric.

    Без дат — окно последней загрузки (max(date_to)); иначе запрошенный период.
    Срез выбирается через pick_funnel_window (точное окно → самый широкий
    внутри запрошенного → самый свежий пересекающийся → последний в базе).
    В ответе date_from/date_to — запрошенный период, snapshot_from/snapshot_to —
    фактически показанный срез, matched — совпали ли они.
    """
    arts_cond, arts_meta = article_tokens_service.sql_filter(
        db, articles, [models.FunnelMetric.article, models.FunnelMetric.nm_id])
    latest_win = db.execute(
        select(models.FunnelMetric.date_from, models.FunnelMetric.date_to)
        .order_by(models.FunnelMetric.date_to.desc(), models.FunnelMetric.date_from.desc())
        .limit(1)
    ).first()
    windows = [
        (r[0], r[1])
        for r in db.execute(
            select(models.FunnelMetric.date_from, models.FunnelMetric.date_to).distinct()
        )
    ]

    requested = None
    if date_from is not None and date_to is not None:
        requested = _parse_window400(date_from, date_to)
        if latest_win is None:
            from_, to_ = requested
        else:
            chosen = funnel_service.pick_funnel_window(windows, requested[0], requested[1])
            from_, to_ = chosen if chosen is not None else (latest_win[0], latest_win[1])
    else:
        if latest_win is None:
            return {"rows": [], "count": 0, "date_from": "", "date_to": "",
                    "snapshot_from": "", "snapshot_to": "", "matched": False, "totals": {}}
        from_, to_ = latest_win[0], latest_win[1]

    name_subq = (
        select(models.Product.name)
        .where(models.Product.article == models.FunnelMetric.article)
        .limit(1)
        .scalar_subquery()
    )

    def snapshot_rows(sf: date, st: date) -> list:
        q = (
            select(
                models.FunnelMetric.date_from,
                models.FunnelMetric.date_to,
                models.FunnelMetric.nm_id,
                models.FunnelMetric.article,
                name_subq.label("name"),
                models.FunnelMetric.views,
                models.FunnelMetric.opens,
                models.FunnelMetric.adds,
                models.FunnelMetric.orders,
                models.FunnelMetric.cancelled,
                models.FunnelMetric.buyouts,
                models.FunnelMetric.avg_price,
                models.FunnelMetric.revenue,
                models.FunnelMetric.buyout_sum,
                models.FunnelMetric.subject_name,
                models.FunnelMetric.brand_name,
                models.FunnelMetric.product_rating,
                models.FunnelMetric.feedback_rating,
                models.FunnelMetric.stock_wb,
                models.FunnelMetric.stock_mp,
                models.FunnelMetric.stock_balance_sum,
                models.FunnelMetric.cancel_sum,
                models.FunnelMetric.avg_orders_per_day,
                models.FunnelMetric.share_order_percent,
                models.FunnelMetric.add_to_wishlist,
                models.FunnelMetric.time_to_ready_min,
                models.FunnelMetric.localization_percent,
                models.FunnelMetric.conv_to_cart_percent,
                models.FunnelMetric.conv_cart_to_order_percent,
                models.FunnelMetric.conv_buyout_percent,
                models.FunnelMetric.wb_club_order_count,
                models.FunnelMetric.wb_club_order_sum,
                models.FunnelMetric.wb_club_buyout_count,
                models.FunnelMetric.wb_club_buyout_sum,
                models.FunnelMetric.wb_club_cancel_count,
                models.FunnelMetric.wb_club_cancel_sum,
                models.FunnelMetric.wb_club_avg_price,
                models.FunnelMetric.wb_club_buyout_percent,
                models.FunnelMetric.wb_club_avg_orders_per_day,
                models.FunnelMetric.title,
                models.FunnelMetric.subject_id,
                models.FunnelMetric.tags,
                models.FunnelMetric.past_json,
                models.FunnelMetric.comparison_json,
            )
            .where(models.FunnelMetric.date_from == sf,
                   models.FunnelMetric.date_to == st)
            .order_by(models.FunnelMetric.revenue.desc(), models.FunnelMetric.article)
        )
        if article_like:
            q = q.where(common_service.like_col(models.FunnelMetric.article, article_like))
        if arts_cond is not None:
            q = q.where(arts_cond)
        out_cols = [
            "date_from", "date_to", "nm_id", "article", "name",
            "views", "opens", "adds", "orders", "cancelled", "buyouts",
            "avg_price", "revenue", "buyout_sum", "subject_name", "brand_name",
            "product_rating", "feedback_rating", "stock_wb", "stock_mp",
            "stock_balance_sum", "cancel_sum", "avg_orders_per_day",
            "share_order_percent", "add_to_wishlist", "time_to_ready_min",
            "localization_percent", "conv_to_cart_percent",
            "conv_cart_to_order_percent", "conv_buyout_percent",
            "wb_club_order_count", "wb_club_order_sum", "wb_club_buyout_count",
            "wb_club_buyout_sum", "wb_club_cancel_count", "wb_club_cancel_sum",
            "wb_club_avg_price", "wb_club_buyout_percent",
            "wb_club_avg_orders_per_day",
            "title", "subject_id", "tags", "past_json", "comparison_json",
        ]

        def _row(r):
            d = {}
            for c in out_cols:
                v = getattr(r, c)
                if isinstance(v, (date, datetime)):
                    d[c] = str(v)
                elif isinstance(v, Decimal):
                    f = float(v)
                    d[c] = int(f) if f.is_integer() else f
                elif isinstance(v, float):
                    d[c] = float(v)
                elif isinstance(v, int):
                    d[c] = int(v)
                else:
                    d[c] = str(v or "")
            return d

        return [_row(r) for r in db.execute(q)]

    rows = snapshot_rows(from_, to_)
    if not rows and latest_win is not None and (from_, to_) != (latest_win[0], latest_win[1]):
        rows = snapshot_rows(latest_win[0], latest_win[1])
    for r in rows:
        funnel_service.flatten_past_dy(r)
    resp = {"rows": rows, "count": len(rows),
            "date_from": str(requested[0]) if requested else str(from_),
            "date_to": str(requested[1]) if requested else str(to_),
            "snapshot_from": str(from_), "snapshot_to": str(to_),
            "matched": bool(requested) and (from_, to_) == (requested[0], requested[1]),
            "totals": _df_totals(pd.DataFrame(rows)) if rows else {}}
    if arts_meta:
        resp["articles"] = arts_meta
    return resp


@router.get("/stocks")
def api_stocks(
    marketplace: Optional[str] = None,
    articles: Optional[str] = None,
    db: Session = Depends(get_db),
):
    latest_q = select(func.max(models.Stock.date))
    if marketplace:
        latest = db.scalar(
            latest_q.where(
                models.Stock.marketplace_id ==
                select(models.Marketplace.id).where(models.Marketplace.code == marketplace).scalar_subquery()
            )
        )
    else:
        latest = db.scalar(latest_q)
    query = (
        select(
            models.Marketplace.code.label("marketplace"),
            models.Stock.article,
            models.Product.name,
            models.Stock.chrt_id,
            models.Stock.size,
            models.Stock.barcode,
            models.Stock.warehouse,
            models.Stock.quantity,
            models.Stock.quantity_full,
            models.Stock.in_way,
        )
        .select_from(models.Stock)
        .join(models.Marketplace, models.Stock.marketplace_id == models.Marketplace.id)
        .outerjoin(models.Product, models.Stock.article == models.Product.article)
        .where(models.Stock.date == latest)
    )
    if marketplace:
        query = query.where(models.Marketplace.code == marketplace)
    arts_cond, arts_meta = article_tokens_service.sql_filter(
        db, articles, [models.Stock.article, models.Stock.barcode, models.Stock.chrt_id])
    if arts_cond is not None:
        query = query.where(arts_cond)

    rows = [
        {
            "date": str(latest),
            "marketplace": r.marketplace,
            "article": r.article,
            "name": r.name,
            "chrt_id": str(r.chrt_id or ""),
            "size": str(r.size or ""),
            "barcode": str(r.barcode or ""),
            "warehouse": r.warehouse,
            "quantity": int(r.quantity or 0),
            "quantity_full": int(r.quantity_full or 0),
            "in_way": int(r.in_way or 0),
        }
        for r in db.execute(query)
    ]
    resp = {"date": str(latest), "rows": rows, "count": len(rows)}
    if arts_meta:
        resp["articles"] = arts_meta
    return resp


@router.get("/prices")
def api_prices(
    marketplace: str = "wb",
    article_like: Optional[str] = None,
    articles: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Срез текущих цен/скидок из price_snapshots (последняя загрузка)."""
    name_subq = (
        select(models.Product.name)
        .where(models.Product.article == models.PriceSnapshot.article)
        .limit(1)
        .scalar_subquery()
    )
    q = (
        select(
            models.PriceSnapshot.article,
            models.PriceSnapshot.nm_id,
            models.PriceSnapshot.size,
            name_subq.label("name"),
            models.PriceSnapshot.price,
            models.PriceSnapshot.discounted_price,
            models.PriceSnapshot.discount,
            models.PriceSnapshot.updated_at,
        )
        .where(models.PriceSnapshot.marketplace == marketplace)
        .order_by(models.PriceSnapshot.article, models.PriceSnapshot.size)
    )
    if article_like:
        q = q.where(common_service.like_col(models.PriceSnapshot.article, article_like))
    arts_cond, arts_meta = article_tokens_service.sql_filter(
        db, articles, [models.PriceSnapshot.article, models.PriceSnapshot.nm_id])
    if arts_cond is not None:
        q = q.where(arts_cond)
    rows = [
        {
            "article": r.article, "nm_id": str(r.nm_id or ""),
            "size": str(r.size or ""), "name": str(r.name or ""),
            "price": float(r.price or 0),
            "discounted_price": float(r.discounted_price or 0),
            "discount": float(r.discount or 0),
            "updated_at": str(r.updated_at),
        }
        for r in db.execute(q)
    ]
    updated = db.scalar(select(func.max(models.PriceSnapshot.updated_at)))
    resp = {"rows": rows, "count": len(rows), "updated_at": str(updated or "")}
    if arts_meta:
        resp["articles"] = arts_meta
    return resp


@router.get("/storage-cost")
def api_storage_cost(
    article_like: Optional[str] = None,
    articles: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Срез стоимости хранения WB из storage_costs (последняя загрузка)."""
    name_subq = (
        select(models.Product.name)
        .where(models.Product.article == models.StorageCost.article)
        .limit(1)
        .scalar_subquery()
    )
    q = (
        select(
            models.StorageCost.nm_id,
            models.StorageCost.article,
            name_subq.label("name"),
            models.StorageCost.barcodes_count,
            models.StorageCost.volume,
            models.StorageCost.storage_price,
            models.StorageCost.warehouse_price,
            models.StorageCost.updated_at,
        )
        .order_by(models.StorageCost.article)
    )
    if article_like:
        q = q.where(common_service.like_col(models.StorageCost.article, article_like))
    arts_cond, arts_meta = article_tokens_service.sql_filter(
        db, articles, [models.StorageCost.article, models.StorageCost.nm_id])
    if arts_cond is not None:
        q = q.where(arts_cond)
    rows = [
        {
            "nm_id": r.nm_id, "article": r.article, "name": str(r.name or ""),
            "barcodes_count": int(r.barcodes_count or 0),
            "volume": float(r.volume or 0),
            "storage_price": float(r.storage_price or 0),
            "warehouse_price": float(r.warehouse_price or 0),
            "updated_at": str(r.updated_at),
        }
        for r in db.execute(q)
    ]
    updated = db.scalar(select(func.max(models.StorageCost.updated_at)))
    resp = {"rows": rows, "count": len(rows), "updated_at": str(updated or "")}
    if arts_meta:
        resp["articles"] = arts_meta
    return resp


def _catalog_size_map(db: Session) -> dict:
    """{article: [{size, barcode, gtin}, ...]} из product_sizes (по размеру)."""
    out: dict = {}
    for s in db.execute(select(models.ProductSize).order_by(models.ProductSize.size)).scalars():
        out.setdefault(s.article, []).append(
            {"size": s.size, "barcode": s.barcode, "gtin": s.gtin})
    return out


def _catalog_tags(db: Session) -> dict:
    """{article: [коды маркетплейсов]} по карточкам (артикул разрешается через алиасы)."""
    alias = {a: c for a, c in db.execute(
        select(models.ProductAlias.alias_article, models.ProductAlias.article))}
    tags: dict = {}
    q = (
        select(models.Marketplace.code, models.MarketplaceCard.vendor_code)
        .join(models.Marketplace, models.MarketplaceCard.marketplace_id == models.Marketplace.id)
    )
    for code, vendor in db.execute(q):
        art = alias.get(vendor, vendor)
        if art:
            tags.setdefault(art, set()).add(code)
    return {a: sorted(v) for a, v in tags.items()}


def _catalog_stock_maps(db: Session):
    """Остатки по последнему срезу.

    mp_stock:      {(мрп, артикул): кол-во} — агрегат по артикулу;
    mp_stock_size: {(мрп, артикул, размер): кол-во} — для WB (размер из techSize карточек);
    mp_covers:     {артикул: {размер: кол-во}} — WB-остатки в разрезе размеров;
    ozon_total:    {артикул: кол-во} — Ozon без размера (суммируется целиком на строку);
    own:           {артикул: баланс склада};
    stock:         {артикул: строка stock_view} — начальный/приход/отгрузка/баланс/себестоимость.
    """
    mp_stock: dict = {}
    mp_stock_size: dict = {}
    ozon_total: dict = {}
    for code in ("wb", "ozon"):
        mp_id = select(models.Marketplace.id).where(models.Marketplace.code == code).scalar_subquery()
        latest = db.scalar(select(func.max(models.Stock.date)).where(models.Stock.marketplace_id == mp_id))
        if latest is None:
            continue
        for art, size, qty in db.execute(
            select(models.Stock.article, func.coalesce(models.Stock.size, ""),
                   func.sum(models.Stock.quantity))
            .where(models.Stock.marketplace_id == mp_id, models.Stock.date == latest)
            .group_by(models.Stock.article, models.Stock.size)
        ):
            mp_stock[(code, art)] = mp_stock.get((code, art), 0) + int(qty or 0)
            mp_stock_size[(code, art, size or "")] = int(qty or 0)
            if code == "ozon":
                ozon_total[art] = ozon_total.get(art, 0) + int(qty or 0)
    stock_rows = warehouse_service.stock_view(db)
    own = {r["article"]: float(r["balance"]) for r in stock_rows}
    stock = {r["article"]: r for r in stock_rows}
    mp_covers = {art: {} for art in {a for (_, a, _) in mp_stock_size if (_, a) and _ in ("wb",)}}
    for (code, art, size), qty in mp_stock_size.items():
        if code == "wb" and size:
            mp_covers.setdefault(art, {})[size] = mp_covers.get(art, {}).get(size, 0) + qty
    return mp_stock, mp_stock_size, mp_covers, ozon_total, own, stock


def _product_prefix(article) -> str:
    """Префикс артикула до первой «-» (для группировки похожих товаров)."""
    return str(article or "").strip().split("-", 1)[0].strip()

def _prefix_avg_cost_map(prods) -> dict:
    """Префикс → средневзвешенная (по объёму) себестоимость среди товаров с net_cost>0."""
    acc: dict = {}
    for o in prods:
        cost = float(o.net_cost or 0)
        if cost <= 0:
            continue
        key = _product_prefix(o.article)
        if not key:
            continue
        w = max(float(o.volume_l or 0), 1.0)
        a = acc.setdefault(key, [0.0, 0.0])
        a[0] += cost * w
        a[1] += w
    return {k: (v[0] / v[1]) if v[1] else 0.0 for k, v in acc.items()}

def _eff_net_cost(article, raw_cost, prefix_map) -> float:
    """Себестоимость для расчёта: своя; если 0 — выводить из среднего по префиксу артикула."""
    cost = float(raw_cost or 0)
    if cost > 0:
        return cost
    return float(prefix_map.get(_product_prefix(article), 0) or 0)


def _unit_econ(rows) -> Optional[dict]:
    """Усреднённая единичная экономика по строкам продаж (как pricing._unit_economics).

    rows — итерируемые записи с полями revenue, commission, logistics, storage,
    services, qty. Возвращает {"comm_rate", "logistics_unit", "storage_unit",
    "other_unit"} или None, если данных мало.
    """
    revenue = 0.0
    qty = 0.0
    expense_qty = 0.0
    commission = 0.0
    logistics = 0.0
    storage = 0.0
    services = 0.0
    for r in rows:
        row_qty = max(float(getattr(r, "qty", 0) or 0), 0)
        row_expense = float(getattr(r, "expense_qty", 0) or 0)
        if row_expense <= 0:
            row_expense = row_qty
        qty += row_qty
        expense_qty += row_expense
        revenue += float(getattr(r, "revenue", 0) or 0)
        commission += float(getattr(r, "commission", 0) or 0)
        if row_expense > 0:
            logistics += float(getattr(r, "logistics", 0) or 0)
            storage += float(getattr(r, "storage", 0) or 0)
            services += float(getattr(r, "services", 0) or 0)
    if revenue <= 0 or qty <= 0 or expense_qty <= 0:
        return None
    comm_rate = min(0.5, abs(commission) / revenue)
    return {
        "comm_rate": float(comm_rate),
        "logistics_unit": abs(logistics) / expense_qty,
        "storage_unit": abs(storage) / expense_qty,
        "other_unit": abs(services) / expense_qty,
    }


def _sale_agg_rows(db: Session, days: int):
    """Агрегированные продажи WB за последние days дней: article -> строка(суммы + qty)."""
    start = date.today() - timedelta(days=days)
    q = (
        select(
            models.Sale.article,
            func.sum(case(
                (models.Sale.quantity < 0, models.Sale.quantity),
                else_=models.Sale.quantity - models.Sale.returns_qty,
            )).label("qty"),
            func.sum(case(
                (models.Sale.quantity > 0, models.Sale.quantity), else_=0,
            )).label("expense_qty"),
            func.sum(models.Sale.revenue).label("revenue"),
            func.sum(models.Sale.commission).label("commission"),
            func.sum(case(
                (models.Sale.quantity > 0, models.Sale.logistics), else_=0,
            )).label("logistics"),
            func.sum(case(
                (models.Sale.quantity > 0, models.Sale.storage), else_=0,
            )).label("storage"),
            func.sum(case(
                (models.Sale.quantity > 0, models.Sale.services), else_=0,
            )).label("services"),
        )
        .where(models.Sale.date >= start)
        .group_by(models.Sale.article)
    )
    return {str(r.article).strip().upper(): r for r in db.execute(q)}


def _unit_economics_map(db: Session, days: int = 30) -> tuple:
    """Карта UPPER(article) -> unit-экономика за окно + глобальное среднее.

    Возвращает (by_article, global_ue): by_article — для артикулов с собственными
    продажами; global_ue — усреднённое по всем продажам окна (fallback для
    артикулов без истории или None). Ключи by_article — UPPER(article).
    """
    rows = _sale_agg_rows(db, days)
    by_article: dict = {}
    for art, r in rows.items():
        ue = _unit_econ([r])
        if ue:
            by_article[art] = ue
    global_ue = _unit_econ(rows.values())
    return by_article, global_ue


def _catalog_price_fields(prod, settings, net_cost=None, ue=None) -> dict:
    cost = float(prod.net_cost or 0) if net_cost is None else float(net_cost or 0)
    comp = base_price_service.price_components(cost, prod.volume_l, settings)
    return {
        "recommended_price": base_price_service.recommended_price(cost, prod.volume_l, settings),
        "markup": comp["markup"],
        "f_cost": comp["f_cost"],
        "f_vol": comp["f_vol"],
        "min_price": base_price_service.minimum_price(cost, ue, settings),
        "ue_comm_rate": round(float(ue.get("comm_rate") or 0), 4) if ue else None,
        "ue_logistics": round(float(ue.get("logistics_unit") or 0), 2) if ue else None,
        "ue_storage": round(float(ue.get("storage_unit") or 0), 2) if ue else None,
        "ue_other": round(float(ue.get("other_unit") or 0), 2) if ue else None,
    }


@router.get("/products")
def api_products(
    like: Optional[str] = None,
    sizes: int = 0,
    stocks: int = 0,
    articles: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Каталог «Наш склад → Товары».

    sizes=0 — агрегат по товару (кол-во размеров, первый баркод, теги WB/Ozon);
    sizes=1 — строки по размерам (product_sizes);
    stocks=1 — добавляет складские колонки: start_qty (начальный), received (приход),
    shipped (отгрузка), own_stock (баланс склада), stock_value (стоимость остатков),
    mp_stock/ozon_stock (последний срез WB+Ozon), а также рекомендуемую цену/наценку.
    """
    prods = list(db.execute(
        select(models.Product).order_by(models.Product.article)
    ).scalars())
    prefix_map = _prefix_avg_cost_map(prods)
    ue_map, ue_global = _unit_economics_map(db)

    def ue_for(article: str):
        return ue_map.get((article or "").strip().upper()) or ue_global

    if like and like.strip():
        prods = [p for p in prods if common_service.like_match(p.article, like)
                 or common_service.like_match(p.name, like)
                 or common_service.like_match(p.brand, like)
                 or common_service.like_match(p.barcode, like)
                 or common_service.like_match(p.gtin, like)
                 or common_service.like_match(p.subject, like)]
    arts, arts_meta = article_tokens_service.resolve_filter(db, articles)
    if arts is not None:
        ups = {article_tokens_service.normalize_token(t).upper()
               for t in article_tokens_service.split_tokens(articles)}
        allowed = set(arts) | ups
        prods = [p for p in prods
                 if article_tokens_service.normalize_token(p.article).upper() in allowed
                 or article_tokens_service.normalize_token(p.barcode).upper() in allowed
                 or article_tokens_service.normalize_token(p.gtin).upper() in allowed]
    size_map = _catalog_size_map(db)
    tags = _catalog_tags(db)
    mp_stock: dict = {}
    mp_stock_size: dict = {}
    mp_covers: dict = {}
    ozon_total: dict = {}
    own: dict = {}
    stock: dict = {}
    with_stock = bool(int(stocks))
    if with_stock:
        mp_stock, mp_stock_size, mp_covers, ozon_total, own, stock = _catalog_stock_maps(db)
    settings = base_price_service.PRICE_DEFAULTS

    def mp_total(article: str) -> int:
        return mp_stock.get(("wb", article), 0) + mp_stock.get(("ozon", article), 0)

    def wb_size_qty(article: str, size: str) -> int:
        """WB-остаток в разрезе размера (0 если данных по размеру нет)."""
        return int(mp_stock_size.get(("wb", article, size or ""), 0))

    def fill_stock(row: dict, article: str) -> None:
        """Складские колонки из stock_view: начальный/приход/отгрузка/стоимость остатков."""
        sr = stock.get(article)
        row["start_qty"] = float(sr["start_qty"]) if sr else 0.0
        row["received"] = float(sr["received"]) if sr else 0.0
        row["shipped"] = float(sr["shipped"]) if sr else 0.0
        row["stock_value"] = float(sr["stock_value"]) if sr else 0.0

    rows = []
    if int(sizes):
        for p in prods:
            for s in size_map.get(p.article, [{"size": "", "barcode": p.barcode}]):
                row = {
                    "article": p.article, "name": p.name, "brand": p.brand,
                    "subject": p.subject, "size": s["size"], "barcode": s["barcode"],
                    "gtin": (s.get("gtin") or p.gtin),
                    "marking_required": bool(p.marking_required),
                    "volume_l": float(p.volume_l or 0), "composition": p.composition,
                    "net_cost": float(p.net_cost or 0), "replenishable": bool(p.replenishable),
                    "tags": tags.get(p.article, []),
                }
                if with_stock:
                    row["own_stock"] = own.get(p.article, 0.0)
                    row["mp_stock"] = wb_size_qty(p.article, s["size"])
                    row["ozon_stock"] = int(ozon_total.get(p.article, 0))
                    fill_stock(row, p.article)
                row.update(_catalog_price_fields(p, settings, _eff_net_cost(p.article, p.net_cost, prefix_map), ue_for(p.article)))
                rows.append(row)
    else:
        for p in prods:
            sizes_lst = size_map.get(p.article, [])
            row = {
                "article": p.article, "name": p.name, "brand": p.brand,
                "subject": p.subject, "sizes_count": len(sizes_lst),
                "barcode": (sizes_lst[0]["barcode"] if sizes_lst else p.barcode),
                "gtin": ((sizes_lst[0].get("gtin") if sizes_lst else "") or p.gtin),
                "marking_required": bool(p.marking_required),
                "volume_l": float(p.volume_l or 0), "composition": p.composition,
                "net_cost": float(p.net_cost or 0), "replenishable": bool(p.replenishable),
                "tags": tags.get(p.article, []),
            }
            if with_stock:
                row["own_stock"] = own.get(p.article, 0.0)
                row["mp_stock"] = mp_total(p.article)
                row["ozon_stock"] = int(ozon_total.get(p.article, 0))
                fill_stock(row, p.article)
            row.update(_catalog_price_fields(p, settings, _eff_net_cost(p.article, p.net_cost, prefix_map), ue_for(p.article)))
            rows.append(row)
    totals = {}
    if with_stock and rows:
        if int(sizes):
            totals["own_stock"] = sum(own.get(p.article, 0.0) for p in prods)
            totals["mp_stock"] = sum(mp_total(p.article) for p in prods)
            totals["start_qty"] = sum(float(stock.get(p.article, {}).get("start_qty", 0.0)) for p in prods)
            totals["received"] = sum(float(stock.get(p.article, {}).get("received", 0.0)) for p in prods)
            totals["shipped"] = sum(float(stock.get(p.article, {}).get("shipped", 0.0)) for p in prods)
            totals["stock_value"] = sum(float(stock.get(p.article, {}).get("stock_value", 0.0)) for p in prods)
        else:
            totals["own_stock"] = sum(r["own_stock"] for r in rows)
            totals["mp_stock"] = sum(r["mp_stock"] for r in rows)
            totals["start_qty"] = sum(r["start_qty"] for r in rows)
            totals["received"] = sum(r["received"] for r in rows)
            totals["shipped"] = sum(r["shipped"] for r in rows)
            totals["stock_value"] = sum(r["stock_value"] for r in rows)
    resp = {"rows": rows, "count": len(rows), "price_settings": settings, "totals": totals}
    if arts_meta:
        resp["articles"] = arts_meta
    return resp


_REPLENISH_EXPORT = export_cols("_REPLENISH_EXPORT")
_REPLENISH_EXPORT_SIZES = export_cols("_REPLENISH_EXPORT_SIZES")


#: Ключи колонок из «Вида таблицы» → ключи строк экспорта. В таблице статус
#: рисуется тегом по ключу ``status`` (в строке нужны и код, и подпись), а в
#: карточке PDF и в Excel печатается готовая подпись по ключу ``status_label``.
_REPLENISH_COL_ALIASES = {"status": "status_label"}


def _replenish_cols(cols: Optional[str], key_map: dict) -> list[str]:
    """CSV ключей видимых колонок UI → ключи, которые есть в карте экспорта."""
    out: list[str] = []
    for raw in (cols or "").split(","):
        k = _REPLENISH_COL_ALIASES.get(raw.strip(), raw.strip())
        if k and k in key_map and k not in out:
            out.append(k)
    return out


PDF_MEDIA = "application/pdf"

#: Сколько товаров класть в один PDF по умолчанию. Замерено на живых данных:
#: 100 карточек × 4 фото ≈ 18 МБ и ≈ 20 с (миниатюры уже в кэше `data/thumbs`).
PDF_DEFAULT_LIMIT = 100
#: Жёсткий потолок, чтобы случайный `limit=100000` не положил сервер.
PDF_MAX_LIMIT = 500
#: Потолок фото на карточку (предел разумной полосы на страницу).
PDF_MAX_PHOTOS = 9


def _fmt_days(v) -> str:
    """Дни для подписи PDF: 7.5 -> «7.5», 8.0 -> «8» (без хвостовых нулей)."""
    return f"{float(v):.2f}".rstrip("0").rstrip(".") or "0"


_MAX_CARDS_UPLOAD = 100 * 1024 * 1024  # 100 МБ


@router.get("/cards")
def api_cards(
    marketplace: str = "wb",
    like: Optional[str] = None,
    articles: Optional[str] = None,
    limit: int = 300,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    """Сырые карточки маркетплейса (marketplace_cards): одна строка = размер/SKU.

    Серверная пагинация: offset/limit; total — реальное число строк по фильтру.
    """
    base_where = [models.Marketplace.code == marketplace]
    if like and like.strip():
        base_where.append(
            common_service.like_col(
                func.concat(
                    models.MarketplaceCard.vendor_code, " ",
                    models.MarketplaceCard.barcode, " ",
                    models.MarketplaceCard.brand, " ",
                    models.MarketplaceCard.name, " ",
                    models.MarketplaceCard.nm_id,
                ),
                like,
            )
        )
    arts_cond, arts_meta = article_tokens_service.sql_filter(db, articles, [
        models.MarketplaceCard.vendor_code,
        models.MarketplaceCard.nm_id,
        models.MarketplaceCard.barcode,
        models.MarketplaceCard.base_article,
    ])
    if arts_cond is not None:
        base_where.append(arts_cond)
    total = db.scalar(
        select(func.count(func.distinct(models.MarketplaceCard.id)))
        .select_from(models.MarketplaceCard)
        .join(models.Marketplace, models.MarketplaceCard.marketplace_id == models.Marketplace.id)
        .where(*base_where)
    ) or 0
    limit = min(max(int(limit), 1), 5000)
    offset = max(int(offset), 0)
    q = (
        select(models.MarketplaceCard)
        .join(models.Marketplace, models.MarketplaceCard.marketplace_id == models.Marketplace.id)
        .where(*base_where)
        .order_by(models.MarketplaceCard.imported_at.desc(), models.MarketplaceCard.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = db.execute(q).scalars().all()
    resp = {
        "marketplace": marketplace,
        "total": total,
        "count": len(rows),
        "offset": offset,
        "limit": limit,
        "rows": [
            {
                "chrt_id": r.chrt_id,
                "nm_id": r.nm_id,
                "vendor_code": r.vendor_code,
                "brand": r.brand,
                "subject": r.subject,
                "size": r.size,
                "barcode": r.barcode,
                "volume_l": float(r.volume_l or 0),
                "composition": r.composition,
                "name": r.name,
                "imported_at": str(r.imported_at) if r.imported_at else "",
            }
            for r in rows
        ],
    }
    if arts_meta:
        resp["articles"] = arts_meta
    return resp


# ---------------------------------------------------------------------------
# Загрузки данных через WB API (раздел «WB API» в меню)
# ---------------------------------------------------------------------------
XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_response(df: pd.DataFrame, filename: str, count: int):
    buf = excel_io.df_to_excel_stream(df)
    return StreamingResponse(
        buf,
        media_type=XLSX_MEDIA,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Count": str(count),
        },
    )


def _pull_json(res: dict):
    return {"ok": True, "count": res.get("count", 0), "rows": res.get("rows", 0),
            "window": res.get("window", "")}


OZON_DETAIL_RU_COLUMNS = export_cols("OZON_DETAIL_RU_COLUMNS")

OZON_ACCRUAL_RU_COLUMNS = export_cols("OZON_ACCRUAL_RU_COLUMNS")

OZON_BUYOUT_RU_COLUMNS = export_cols("OZON_BUYOUT_RU_COLUMNS")


OZON_PLACEMENT_RU_COLUMNS = export_cols("OZON_PLACEMENT_RU_COLUMNS")

OZON_PLACEMENT_SUMMARY_RU_COLUMNS = export_cols("OZON_PLACEMENT_SUMMARY_RU_COLUMNS")

OZON_CASHFLOW_RU_COLUMNS = export_cols("OZON_CASHFLOW_RU_COLUMNS")


def _ozon_placement_agg(db, from_, to_, article_like=None, by_size=False,
                        articles_cond=None) -> list:
    """Свод размещений Ozon по товару (или по артикулу размера).

    Общая часть для /ozon/placement-summary и экспорта, чтобы by_size и
    группировка по базовому артикулу нигде не расходились.
    """
    q = select(models.OzonPlacement).where(models.OzonPlacement.date.isnot(None))
    if from_:
        q = q.where(models.OzonPlacement.date >= from_)
    if to_:
        q = q.where(models.OzonPlacement.date <= to_)
    if article_like:
        q = q.where(common_service.like_col(models.OzonPlacement.offer_id, article_like)
                    | common_service.like_col(models.OzonPlacement.base_article, article_like))
    if articles_cond is not None:
        q = q.where(articles_cond)
    rows = list(db.execute(q).scalars().all())
    omap = ozon_article.build_offer_map(
        db, offers={(r.offer_id or "").strip() for r in rows})
    cells: dict = {}
    titles: dict = {}
    group_sizes: dict = {}
    group_offers: dict = {}
    for r in rows:
        art = (r.offer_id or "").strip()
        if not art:
            continue
        key = ozon_article.group_key(art, omap, by_size)
        c = cells.setdefault(key, [set(), 0, 0.0, 0.0, 0])
        if r.date:
            c[0].add(r.date)
        c[1] += int(r.paid_quantity or 0)
        c[2] += float(r.paid_volume or 0)
        c[3] += float(r.storage or 0)
        c[4] += 1  # операций
        titles.setdefault(key, art)
        _sz = (r.size or "").strip() or ozon_article.size_of(art, omap)
        if _sz:
            group_sizes.setdefault(key, set()).add(_sz)
        group_offers.setdefault(key, set()).add(art)
    out = []
    for key, c in cells.items():
        offers = sorted(group_offers.get(key) or ([key] if by_size else []))
        out.append({
            "article": key, "name": titles.get(key, ""),
            "size": (ozon_article.size_of(offers[0], omap) if by_size and offers else ""),
            "sizes_count": len(group_sizes.get(key) or ()),
            "offers_count": len(offers) or 1,
            "days": len(c[0]), "paid_quantity": c[1],
            "paid_volume": round(c[2], 2), "storage": round(c[3], 2),
            "ops_count": c[4],
        })
    return sorted(out, key=lambda x: x["storage"])


# ------------------------------------------------------------------ тикеты

def _ticket_or_error(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except tickets_service.TicketError as e:
        raise HTTPException(status_code=e.status, detail=str(e))


# ----------------------------------------------------------- акции WB (календарь)


def _promo_row(p: models.Promotion) -> dict:
    """Строка акции для UI: участие, потолок, уровни ranging."""
    from app.services import pricing as _pricing

    tiers = _pricing._parse_ranging(p.ranging_json)  # noqa: SLF001
    return {
        "promo_id": p.promo_id,
        "name": p.name or "",
        "adv_type": p.adv_type or "",
        "starts_at": p.starts_at.isoformat(sep=" ") if p.starts_at else None,
        "ends_at": p.ends_at.isoformat(sep=" ") if p.ends_at else None,
        "participation_percent": float(p.participation_percent)
        if p.participation_percent is not None else None,
        "in_promo_total": p.in_promo_total or 0,
        "not_in_promo_total": p.not_in_promo_total or 0,
        "exception_count": p.exception_count or 0,
        "cap_pct": _pricing._promo_cap_pct(p.description),
        "description": (p.description or "")[:300],
        "tiers": tiers,
        "fetched_at": p.fetched_at.isoformat(sep=" ") if p.fetched_at else None,
    }
