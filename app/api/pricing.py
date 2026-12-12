# -*- coding: utf-8 -*-
"""Автопилот цен: /api/pricing/*."""
from app.api._common import *  # noqa: F401,F403
from app.api._common import _wb_creds  # noqa: F401  (импорт * не тащит _-имена)

from sqlalchemy.exc import SQLAlchemyError

router = APIRouter()



# ---------------------------------------------------------------------------
# Автопилот цен Wildberries
# ---------------------------------------------------------------------------
@router.get("/pricing/defaults")
def pricing_defaults():
    return {"defaults": pricing_service.PRICING_DEFAULTS}


@router.post("/pricing/recommendations")
def pricing_recommendations(payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """Read-only расчёт рекомендаций по правилам R1-R10. body = настройки (перекрытие дефолтов).

    ``articles`` — список «Артикулы ▾» (по одному значению в строке): артикулы,
    баркоды, nmID WB и артикулы Ozon резолвятся здесь же, как в остальных
    вкладках, и фильтруют только вывод (T-69).
    """
    arts, arts_meta = article_tokens_service.resolve_filter(db, payload.get("articles"))
    prices_df, updated_at, source = pricing_service.resolve_prices(db)
    main_map = pricing_service.main_influence_map(db, payload)
    rec = pricing_service.recommendations(
        db, settings=payload, prices_df=prices_df, main_map=main_map,
    )
    rec["rows"] = article_tokens_service.filter_rows(rec.get("rows"), arts)
    if arts_meta:
        rec["articles"] = arts_meta
    rec["prices_source"] = source
    rec["prices_updated_at"] = updated_at.isoformat() if updated_at else None
    rec["main_influence"] = {"count": len(main_map)}
    return rec


@router.post("/pricing/apply")
def pricing_apply(payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """Применяет скидки через WB API upload/task и пишет журнал price_changes.

    Если в теле передан list `ui_rows` (видимые строки таблицы автопилота) —
    применяет ровно их (то, что видит пользователь с учётом фильтров поиска и
    скрытых колонок). Иначе пересчитывает рекомендации и применяет всё.
    """
    prov = provider_factory.get_wb_provider(credentials=_wb_creds(db))
    ui_rows = payload.get("ui_rows")
    try:
        if ui_rows:
            return pricing_service.apply_rows(
                db, ui_rows, settings=payload, provider=prov,
            )
        prices_df, updated_at, source = pricing_service.resolve_prices(db)
        main_map = pricing_service.main_influence_map(db, payload)
        res = pricing_service.apply_recommendations(
            db, settings=payload, prices_df=prices_df, provider=prov, main_map=main_map,
        )
        res["prices_source"] = source
        res["prices_updated_at"] = updated_at.isoformat() if updated_at else None
        return res
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except WbApiError as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(e))
    except SQLAlchemyError as e:  # noqa: BLE001
        # Ошибка схемы/записи журнала — это не отказ WB API (иначе пользователь
        # видит «WB API не принял изменение цен» на UndefinedColumn).
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Ошибка БД при записи журнала автопилота: {e}",
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"WB API не принял изменение цен: {e}")


@router.post("/pricing/apply-min")
def pricing_apply_min(payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """Минимальные (break-even) цены в WB: где цена ниже пола, ставим пол/скидку 0%.

    Тело — настройки автопилота (как /pricing/apply); опционально ui_rows (видимые
    строки таблицы) — тогда отправляются только они, иначе сервер пересчитает всё.
    """
    prov = provider_factory.get_wb_provider(credentials=_wb_creds(db))
    ui_rows = payload.get("ui_rows")
    try:
        res = pricing_service.apply_min_prices(
            db, rows=(ui_rows if ui_rows else None), settings=payload, provider=prov,
        )
        return res
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except WbApiError as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"WB API не принял минимальные цены: {e}")


@router.get("/pricing/last-apply")
def pricing_last_apply(mp: str = "", top: int = 10, db: Session = Depends(get_db)):
    """Последнее применение автопилота по активной связке (плашка + зелёная строка).

    mp = wb|ozon фильтрует по маркетплейсу; пусто — все применения связки.
    """
    marketplace = mp if mp in ("wb", "ozon") else None
    res = pricing_service.last_apply_summary(db, marketplace=marketplace,
                                             top=min(max(top, 1), 50))
    return {"last_apply": res}


@router.get("/pricing/apply-history")
def pricing_apply_history(mp: str = "", runs: int = 2, limit: int = 2000,
                          db: Session = Depends(get_db)):
    """T-101: снимки последних применений автопилота (история изменений).

    mp = wb|ozon фильтрует по маркетплейсу; пусто — все применения связки.
    ``runs`` — сколько последних применений вернуть (1..5).
    """
    marketplace = mp if mp in ("wb", "ozon") else None
    return {"runs": pricing_service.apply_history(
        db, marketplace=marketplace, runs=runs, limit=limit)}


@router.get("/pricing/history")
def pricing_history(limit: int = 50, db: Session = Depends(get_db)):
    """Журнал решений автопилота (последние события)."""
    rows = db.execute(
        select(models.PriceChange)
        .order_by(models.PriceChange.calculated_at.desc())
        .limit(min(max(limit, 1), 200))
    ).scalars().all()
    return {
        "rows": [
            {
                "article": r.article,
                "nm_id": r.nm_id,
                "calculated_at": str(r.calculated_at) if r.calculated_at else None,
                "applied_at": str(r.applied_at) if r.applied_at else None,
                "before_discount": float(r.before_discount or 0),
                "after_discount": float(r.after_discount) if r.after_discount is not None else None,
                "action": r.action,
                "status": r.status,
                "reason": r.reason,
            }
            for r in rows
        ],
        "count": len(rows),
    }


PRICING_ACTION_RU = {
    "RAISE": "поднять цену", "LOWER": "снизить цену", "HOLD": "держать", "SKIP": "пропустить",
    "MIN": "минимальная цена", "MINPRICE": "шаблон мин. цены автоакций",
}


@router.post("/pricing/export")
def pricing_export(payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """Рекомендации автопилота в Excel. Изменения в WB API НЕ вносятся.

    ``articles`` фильтрует выгрузку так же, как таблицу на экране (T-69).
    """
    cols = payload.get("cols")
    arts, _arts_meta = article_tokens_service.resolve_filter(db, payload.get("articles"))
    prices_df, _updated_at, _source = pricing_service.resolve_prices(db)
    main_map = pricing_service.main_influence_map(db, payload)
    rec = pricing_service.recommendations(
        db, settings=payload, prices_df=prices_df, main_map=main_map,
    )
    df = pd.DataFrame(article_tokens_service.filter_rows(rec["rows"], arts))
    if not df.empty:
        df["action"] = df["action"].map(PRICING_ACTION_RU)
        df["replenishable"] = df["replenishable"].map({True: "да", False: "нет"})
    keep = [
        "nm_id", "article", "name", "price", "current_vis", "current_discount", "target_vis",
        "target_discount", "delta_discount", "net_cost", "action", "status", "reason",
        "doc", "velocity", "trend",
        "influenced_by_main", "main_delta_pct",
        "conv_pct", "backlog", "stock", "in_way", "stock_value", "avg_price", "eff", "floor_price",
        "minpromo_price",
        "max_discount_item", "margin_pct_at_target", "replenishable",
        "feedback_rating", "buyouts", "conv_buyout_percent", "cancel_sum",
        "add_to_wishlist", "stock_wb", "return_rate", "margin", "margin_gross",
        "margin_pct", "margin_per_one",
        "revenue_per_one", "income_per_one", "commission_per_one",
        "logistics_per_one", "storage_per_one", "detail_sells", "detail_returns_qty",
        "promo_count", "promo_names", "promo_part_pct", "promo_tier_pct",
        "promo_tier_boost", "promo_need_rows", "promo_cap_pct",
        "promo_push_applied", "promo_delta_discount", "promo_score",
        "promo_score_confidence", "promo_plan_pct", "promo_cap_applied",
        "promo_limit_count", "promo_limit_keep", "promo_limit_total",
        "promo_limit_price", "promo_limit_applied", "promo_limit_age_days",
        "promo_limit_source",
        "last_sale_days_ago",
        "days_in_sale", "orders_net", "inflight",
        "views", "adds", "orders", "cancelled", "demand_strength",
        "conv_to_cart_percent", "conv_cart_to_order_percent",
        "avg_orders_per_day",
    ]
    df = df[[c for c in keep if c in df.columns]]
    df, ru = excel_io.project_export(df, export_cols("pricing_export"), cols)
    df = df.rename(columns=ru)
    buf = excel_io.df_to_excel_stream(df, sheet_name="Автопилот")
    fname = f"pricing_{date.today().isoformat()}.xlsx"
    return StreamingResponse(
        buf,
        media_type=XLSX_MEDIA,
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "X-Count": str(len(df)),
        },
    )


# WB не публикует метод API для минимальной цены автоакций (раздел «Цены и
# скидки» ограничен upload/task, club-discount, size, list и quarantine) —
# доставка идёт Excel-шаблоном личного кабинета. Загруженное значение действует
# 30 дней, поэтому дата последней выгрузки ведётся в журнале и подсказывается в UI.
MINPROMO_VALIDITY_DAYS = 30


@router.get("/pricing/minpromo-status")
def pricing_minpromo_status(db: Session = Depends(get_db)):
    """Дата последней выгрузки шаблона автоакций и остаток 30-дневного срока."""
    last = pricing_service.minpromo_last_export(db)
    days = None
    if last is not None:
        days = max(0, (date.today() - last.date()).days)
    return {
        "last_export_at": last.isoformat() if last else None,
        "days_ago": days,
        "validity_days": MINPROMO_VALIDITY_DAYS,
        "expired": days is not None and days >= MINPROMO_VALIDITY_DAYS,
    }


@router.post("/pricing/minpromo-export")
def pricing_minpromo_export(payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """Файл «Минимальные цены и блокировки для автоакций» WB (.xlsx).

    Тело — настройки автопилота (как /pricing/export); при наличии ui_rows
    выгружаются ровно видимые строки. Значения колонки «Мин. цена автоакций»
    переносятся в шаблон WB как «Новая минимальная цена…»; при включённой
    блокировке добавляется «Новая блокировка…» (7 дней / 30 дней / бессрочно).
    Файл нужно вручную загрузить в кабинете WB: «Цены и скидки» → «Обновить
    через Excel» → «Минимальные цены и блокировки для автоакций».
    """
    ui_rows = payload.get("ui_rows")
    if ui_rows:
        s = pricing_service.merge_settings(payload)
        buf, count, total = pricing_service.minpromo_template(ui_rows, s)
        pricing_service.record_minpromo_export(db, ui_rows, s)
    else:
        prices_df, _updated_at, _source = pricing_service.resolve_prices(db)
        main_map = pricing_service.main_influence_map(db, payload)
        rec = pricing_service.recommendations(
            db, settings=payload, prices_df=prices_df, main_map=main_map,
        )
        rows = rec.get("rows") or []
        s = rec.get("settings") or pricing_service.merge_settings(payload)
        buf, count, total = pricing_service.minpromo_template(rows, s)
        pricing_service.record_minpromo_export(db, rows, s)
    fname = f"minpromo_{date.today().isoformat()}.xlsx"
    return StreamingResponse(
        buf,
        media_type=XLSX_MEDIA,
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "X-Count": str(count),
            "X-Total": str(total),
            "X-Truncated": str(int(total > count)),
        },
    )
