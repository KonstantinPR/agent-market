# -*- coding: utf-8 -*-
"""Excel-выгрузки отчётов: margin/sales/products/replenish/dashboard."""
from app.api._common import *  # noqa: F401,F403
from app.api._common import (
    _REPLENISH_EXPORT,
    _REPLENISH_EXPORT_SIZES,
    _apply_cabinet,
    _fmt_days,
    _parse_window400,
    _replenish_cols,
    _resolve_compare_window,
    _xlsx_response,
)
from app.services import excel_io

router = APIRouter()



@router.get("/export/dashboard")
def export_dashboard(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    marketplace: Optional[str] = None,
    compare: int = 0,
    compare_mode: Optional[str] = None,
    compare_from: Optional[str] = None,
    compare_to: Optional[str] = None,
    group_by: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Дашборд одним Excel-файлом: KPI, топы, изменения цен, группы."""
    from_, to_ = _parse_window400(date_from, date_to)
    mp_param = marketplace or "all"

    prev = None
    if compare and from_ and to_:
        prev = _resolve_compare_window(
            date_from, date_to, compare_mode or "", compare_from, compare_to)

    kpis = dashboard_service.dashboard_kpis(db, from_, to_, prev, mp_param)
    profit = dashboard_service.top_products(db, from_, to_, mp_param, kind="profit")
    loss = dashboard_service.top_products(db, from_, to_, mp_param, kind="loss")
    price = dashboard_service.price_delta(db, from_, to_, prev, mp_param)
    prefixes = dashboard_service.grouped_margin(
        db, from_, to_, mp_param, group_by=group_by or "prefix")

    # ABC/XYZ-анализ (только WB).
    xyz_block = None
    if str(mp_param or "").strip().lower() != "ozon":
        try:
            detail = dashboard_service.combined_detail(db, from_, to_, "wb")
            ab = dashboard_service._by_article(detail)
            xyz = xyz_service.xyz_rows(db, from_, to_, "wb", ab_rows=ab)
            xyz_map = {str(r["article"]).strip().upper(): r["xyz_class"]
                       for r in xyz["rows"]}
            matrix = xyz_service.abc_xyz_matrix(ab, xyz_map)
            xyz_block = {"rows": xyz["rows"], "matrix": matrix}
        except Exception:
            xyz_block = None

    def _kpi_frame(row):
        return {
            "Показатель": row["marketplace"] or "Итого",
            "Выручка, руб": row["revenue"],
            "Доход, руб": row["income"],
            "Прибыль, руб": row["margin"],
            "Прибыль/шт, руб": row["margin_per_one"],
            "Рентабельность, %": row["margin_pct"],
            "Продано, шт": row["sells"],
            "Товаров": row["articles"],
        }

    kpi_rows = [_kpi_frame(kpis["total"])] + [_kpi_frame(m) for m in kpis["per_mp"]]
    if kpis["compare"]:
        kpi_rows.append({
            "Показатель": "Δ к прошлому периоду, руб",
            "Прибыль, руб": kpis["compare"]["delta_ru"],
            "Рентабельность, %": kpis["compare"]["delta_pct"],
        })

    tops_cols = ["article", "name", "marketplace", "sells", "returns_qty",
                 "revenue", "income", "margin", "margin_per_one", "margin_pct"]
    tops_ru = {
        "article": "Артикул", "name": "Наименование", "marketplace": "МП",
        "sells": "Продано, шт", "returns_qty": "Возвращено, шт",
        "revenue": "Выручка, руб", "income": "Доход, руб", "margin": "Прибыль, руб",
        "margin_per_one": "Прибыль/шт, руб", "margin_pct": "Рентабельность, %",
    }
    price_cols = ["article", "name", "avg", "avg_prev", "delta_ru", "delta_pct", "margin"]
    price_ru = {
        "article": "Артикул", "name": "Наименование", "avg": "Цена сейчас, руб",
        "avg_prev": "Цена прошлого пер., руб", "delta_ru": "Δ, руб",
        "delta_pct": "Δ, %", "margin": "Прибыль, руб",
    }
    prefix_cols = ["prefix", "sample", "articles", "sells", "revenue", "income",
                   "margin", "margin_per_one", "margin_pct"]
    prefix_ru = {
        "prefix": "Группа", "sample": "Артикулы (примеры)",
        "articles": "Товаров", "sells": "Продано, шт",
        "revenue": "Выручка, руб", "income": "Доход, руб", "margin": "Прибыль, руб",
        "margin_per_one": "Прибыль/шт, руб", "margin_pct": "Рентабельность, %",
    }

    def frame(rows, cols, ru):
        df = pd.DataFrame(rows, columns=cols)
        if df.empty:
            df = pd.DataFrame(columns=cols)
        return df.rename(columns=ru)

    sheets = {
        "KPI": pd.DataFrame(kpi_rows),
        "Прибыльные": frame(profit["rows"], tops_cols, tops_ru),
        "Убыточные": frame(loss["rows"], tops_cols, tops_ru),
        "Рост цены": frame(price["up"]["rows"], price_cols, price_ru),
        "Снижение цены": frame(price["down"]["rows"], price_cols, price_ru),
        "Группы": frame(prefixes["rows"], prefix_cols, prefix_ru),
    }
    if xyz_block:
        xyz_rows = xyz_block["rows"]
        xyz_df = pd.DataFrame([{
            "Артикул": r.get("article"),
            "Наименование": r.get("name"),
            "ABC": r.get("abc"),
            "XYZ": r.get("xyz_class"),
            "Класс": r.get("xyz_label"),
            "Средн. в мес., шт": r.get("avg_month_qty"),
            "CV, %": r.get("cv_pct"),
            "Активных мес.": r.get("active_months"),
            "Выручка, руб": r.get("revenue"),
            "Прибыль, руб": r.get("margin"),
        } for r in xyz_rows])
        if xyz_df.empty:
            xyz_df = pd.DataFrame(columns=["Артикул", "Наименование", "ABC", "XYZ",
                                           "Класс", "Средн. в мес., шт", "CV, %",
                                           "Активных мес.", "Выручка, руб", "Прибыль, руб"])
        sheets["ABC×XYZ"] = xyz_df

        cells = xyz_block["matrix"].get("cells") or []
        mt = pd.DataFrame([{
            "ABC": c.get("abc"), "XYZ": c.get("xyz"),
            "Артикулов": c.get("articles"),
            "Выручка, руб": c.get("revenue"),
            "Прибыль, руб": c.get("margin"),
        } for c in cells])
        if mt.empty:
            mt = pd.DataFrame(columns=["ABC", "XYZ", "Артикулов", "Выручка, руб", "Прибыль, руб"])
        sheets["ABC×XYZ матрица"] = mt
    buf = excel_io.dfs_to_excel_stream(sheets)
    fname = f"dashboard_{from_}_{to_}.xlsx"
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/export/products")
def export_products(
    like: Optional[str] = None,
    sizes: int = 0,
    stocks: int = 0,
    articles: Optional[str] = None,
    cols: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Экспорт каталога «Наш склад → Товары» в Excel по видимым колонкам."""
    payload = api_products(like=like, sizes=sizes, stocks=stocks,
                           articles=articles, db=db)
    df = pd.DataFrame(payload["rows"])
    if "tags" in df.columns:
        df["tags"] = df["tags"].map(lambda v: ", ".join(v) if isinstance(v, list) else v)
    order = [c for c in ["article", "name", "brand", "subject", "size", "sizes_count",
                         "barcode", "gtin", "marking_required", "volume_l", "composition",
                         "net_cost", "replenishable",
                         "tags", "start_qty", "received", "shipped", "own_stock", "mp_stock",
                         "stock_value", "recommended_price", "min_price", "markup"]
             if c in df.columns]
    if order:
        df = df[order]
    df, ru = excel_io.project_export(df, export_cols("export_products"), cols)
    df = df.rename(columns=ru)
    return _xlsx_response(df, "products.xlsx", payload["count"])


@router.get("/export/replenish")
def export_replenish(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    target_days: int = 30,
    window_days: int = 30,
    marketplace: Optional[str] = None,
    sort: str = "urgency",
    article_like: Optional[str] = None,
    articles: Optional[str] = None,
    show_inactive: int = 0,
    hide_zero_sizes: int = 0,
    view: str = "article",
    cols: Optional[str] = None,
    wish: int = 0,
    wish_step: str = "",
    max_per_size: int = 0,
    rehab_units: int = 0,
    cabinet: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """Excel-выгрузка «Потребности»: те же фильтры, что у таблицы.

    ``articles=ART1,ART2,…`` — список «Артикулы ▾» вкладки: артикулы, баркоды,
    nmID WB и артикулы Ozon резолвятся в UPPER-артикулы, как в ``/api/replenish``.
    """
    _apply_cabinet(db, cabinet)
    from_, to_ = _parse_window400(date_from, date_to)
    try:
        replenish_service.parse_wish_step(wish_step)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if date_from is None and date_to is None:
        back = max(1, int(window_days or settings.sync_days_default))
        from_ = to_ - timedelta(days=back - 1)
    span = (to_ - from_).days + 1
    tokens = article_tokens_service.split_tokens(articles)
    arts, _matched = article_tokens_service.resolve_articles(db, tokens) \
        if tokens else (None, set())
    result = replenish_service.replenish_rows(
        db, from_, to_, target_days=target_days, span_days=span,
        marketplace=marketplace, sort=sort, article_like=article_like,
        articles=arts,
        show_inactive=bool(show_inactive), hide_zero_sizes=bool(hide_zero_sizes),
        view=view, wish=wish, wish_step=wish_step,
        max_per_size=max_per_size, rehab_units=rehab_units,
    )
    df = pd.DataFrame(result["rows"])
    if df.empty:
        df = pd.DataFrame(columns=list(_REPLENISH_EXPORT))
    key_map = _REPLENISH_EXPORT if view != "sizes" else _REPLENISH_EXPORT_SIZES
    df, ru = excel_io.project_export(df, key_map, ",".join(_replenish_cols(cols, key_map)))
    df = df.rename(columns=ru)
    sheet = "Потребность по размерам" if view == "sizes" else "Потребность"
    buf = excel_io.df_to_excel_stream(df, sheet_name=sheet)
    tpl = "replenish_{0}_{1}_{2}.xlsx"
    fname = tpl.format(view, from_, to_)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/export/replenish/template")
def export_replenish_template():
    """Пустой Excel-шаблон «Потребности» для правок и дропзоны PDF ▾.

    Два листа — «Потребность» и «Потребность по размерам» — с теми же
    подписями колонок, что у кнопки «Экспорт в Excel». Заполнять не нужно:
    файл нужен, чтобы владелец мог заранее подготовить правки и загрузить
    их обратно через меню «PDF ▾».
    """
    sheets = {
        "Потребность": pd.DataFrame(columns=list(_REPLENISH_EXPORT.values())),
        "Потребность по размерам": pd.DataFrame(
            columns=list(_REPLENISH_EXPORT_SIZES.values())
        ),
    }
    buf = excel_io.dfs_to_excel_stream(sheets)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="replenish_template.xlsx"'},
    )


@router.get("/export/replenish/pdf")
def export_replenish_pdf(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    target_days: int = 30,
    window_days: int = 30,
    marketplace: Optional[str] = None,
    sort: str = "urgency",
    article_like: Optional[str] = None,
    articles: Optional[str] = None,
    show_inactive: int = 0,
    cols: Optional[str] = None,
    with_photos: int = 1,
    photo_count: int = 6,
    vel_days: int = replenish_service.WB_SORT_VELOCITY_DAYS,
    profit: int = 1,
    supplier: int = 0,
    mobile: int = 0,
    limit: int = PDF_DEFAULT_LIMIT,
    wish: int = 0,
    wish_step: str = "",
    max_per_size: int = 0,
    rehab_units: int = 0,
    cabinet: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """Карточки потребности в PDF из строк таблицы (базовый режим).

    ``cols`` — те же ключи, что и в Excel-выгрузке. Фото подтягиваются из
    индекса фотографий (рекурсивный обход диска, кэш в памяти), миниатюры
    кэшируются на диске, поэтому повторные выгрузки быстрые.

    ``vel_days`` — окно скорости продаж размера: 180, 365 или 0 (всё время).

    ``profit`` — учитывать прибыльность: покрытие = период/4 дней продаж, а
    целевой уровень домножается на коэффициент по рентабельности (0…2).
    При ``profit=0`` работает как раньше: покрытие = «Запас», без коэффициента.

    ``supplier`` — упрощённый режим «для поставщика»: только фото, артикул,
    название и размеры с количеством (> 0), без аналитики и остатков.

    ``mobile`` — раскладка под смартфон: по два крупных фото в ряд и крупнее
    шрифты. Обычно идёт вместе с ``supplier`` (пресет «Для поставщика мобайл»).

    ``wish``/``wish_step`` — «Пожелание»: ручной объём N шт на WB и шаг размера;
    при заданном пожелании PDF-план строится из него (кроме режима файла).

    ``max_per_size`` — потолок штук на один размер (0 — без потолка).
    ``rehab_units`` — сколько штук точечно вернуть в убыточные карточки:
    по одной штуке в самые «далёкие» размеры (0 — выключено). Оба параметра
    действуют только в базовом режиме; PDF из Excel задаёт бюджет сам.

    ``articles=ART1,ART2,…`` — тот же список «Артикулы ▾», что фильтрует
    таблицу (``/api/replenish``): артикулы, баркоды, nmID WB и артикулы Ozon
    резолвятся в UPPER-артикулы. Без него карточки собираются по всем товарам.

    PDF из Excel-файла с правками — отдельный ``POST /export/replenish/pdf``.
    """
    _apply_cabinet(db, cabinet)
    from_, to_ = _parse_window400(date_from, date_to)
    try:
        replenish_service.parse_wish_step(wish_step)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if date_from is None and date_to is None:
        back = max(1, int(window_days or settings.sync_days_default))
        from_ = to_ - timedelta(days=back - 1)
    span = (to_ - from_).days + 1

    tokens = article_tokens_service.split_tokens(articles)
    arts, _matched = article_tokens_service.resolve_articles(db, tokens) \
        if tokens else (None, set())
    common = dict(
        target_days=target_days, span_days=span, marketplace=marketplace,
        sort=sort, article_like=article_like, show_inactive=bool(show_inactive),
        articles=arts,
    )
    main = replenish_service.replenish_rows(db, from_, to_, view="article", **common)

    rows = main["rows"]
    cap = max(1, min(int(limit or PDF_DEFAULT_LIMIT), PDF_MAX_LIMIT))
    truncated = max(0, len(rows) - cap)
    rows = rows[:cap]
    return _replenish_pdf_build(
        db, rows,
        from_=from_, to_=to_, span=span, truncated=truncated,
        target_days=target_days, vel_days=vel_days, profit=profit,
        cols=cols, with_photos=with_photos, photo_count=photo_count,
        article_like=article_like, wish=wish, wish_step=wish_step,
        max_per_size=max_per_size, rehab_units=rehab_units,
        supplier=bool(supplier), mobile=bool(mobile),
    )


@router.post("/export/replenish/pdf")
def export_replenish_pdf_from_excel(
    payload: dict = Body(...),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    target_days: int = 30,
    window_days: int = 30,
    cols: Optional[str] = None,
    with_photos: int = 1,
    photo_count: int = 6,
    vel_days: int = replenish_service.WB_SORT_VELOCITY_DAYS,
    profit: int = 1,
    supplier: int = 0,
    mobile: int = 0,
    limit: int = PDF_DEFAULT_LIMIT,
    cabinet: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """PDF из строк Excel-файла (дропзона в меню PDF).

    ``payload`` = ``{"rows": [...], "source": "имя.xlsx"}`` — строки из
    ``POST /replenish/import-excel``, ключи как в выгрузке Excel.

    ``wb_def`` («WB дефицит, шт») каждой строки задаёт бюджет «Итого
    дослать» по артикулу (см. ``replenish.apply_sort_budget``): пустая
    ячейка — бюджет не задан, размеры считаются по складу как обычно.
    Отбраковка убыточных/полных карточек не применяется: файл есть истина,
    ненужное владелец удалил сам. Фильтры таблицы (marketplace, поиск,
    сортировка) игнорируются — состав задаёт файл; окно/скорость/прибыльность
    и фото действуют как в базовом режиме.
    """
    _apply_cabinet(db, cabinet)
    from_, to_ = _parse_window400(date_from, date_to)
    if date_from is None and date_to is None:
        back = max(1, int(window_days or settings.sync_days_default))
        from_ = to_ - timedelta(days=back - 1)
    span = (to_ - from_).days + 1

    raw = payload.get("rows")
    if not isinstance(raw, list) or not raw:
        raise HTTPException(400, "В файле нет строк для карточек")
    rows: list = []
    budgets: dict = {}
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise HTTPException(
                400, f"Строка {i + 1}: ожидался объект, получен {type(item).__name__}"
            )
        r = dict(item)
        art = str(r.get("article") or "").strip()
        if not art:
            raise HTTPException(400, f"Строка {i + 1}: нет артикула")
        r["article"] = art
        rows.append(r)
        v = r.get("wb_def")
        if v is None or v == "":
            continue  # пустая ячейка = бюджет не задан, план как обычно
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if f != f:  # NaN
            continue
        budgets[art.upper()] = max(0, int(round(f)))

    cap = max(1, min(int(limit or PDF_DEFAULT_LIMIT), PDF_MAX_LIMIT))
    truncated = max(0, len(rows) - cap)
    rows = rows[:cap]

    source = str(payload.get("source") or "").strip()[:60]
    return _replenish_pdf_build(
        db, rows,
        from_=from_, to_=to_, span=span, truncated=truncated,
        target_days=target_days, vel_days=vel_days, profit=profit,
        cols=cols, with_photos=with_photos, photo_count=photo_count,
        budgets=budgets, supplier=bool(supplier), mobile=bool(mobile),
        subtitle_extra=(" · из Excel: " + source) if source else " · из Excel",
    )

def _replenish_pdf_build(
    db: Session,
    rows: list,
    *,
    from_: date,
    to_: date,
    span: int,
    truncated: int,
    target_days: int,
    vel_days: int,
    profit,
    cols: Optional[str],
    with_photos: int,
    photo_count: int,
    article_like: Optional[str] = None,
    budgets: Optional[dict] = None,
    subtitle_extra: str = "",
    wish: int = 0,
    wish_step: str = "",
    max_per_size: int = 0,
    rehab_units: int = 0,
    supplier: bool = False,
    mobile: bool = False,
) -> Response:
    """Общая сборка PDF-потребности: план подсортировки, фото, карточки.

    ``rows`` — строки с ключами выгрузки, уже обрезанные по ``limit``.
    ``budgets`` не None = режим файла (PDF из Excel): «Итого дослать»
    берёт бюджет из колонки «WB дефицит» по артикулу, а отбраковка
    убыточных/полных карточек не применяется — файл есть истина
    (см. ``replenish.apply_sort_budget``). В этом режиме пожелание игнорируется.
    ``wish``/``wish_step`` — ручной объём N шт на WB: поверх плана применяется
    ``replenish.apply_wish`` (маржа из ``rows[].margin_per_one``).
    ``max_per_size``/``rehab_units`` — лимит штук на размер и точечная
    реабилитация убыточных карточек; не применяются в режиме файла.
    ``supplier`` — упрощённый режим «для поставщика»: карточка без аналитики
    и остатков, пустые (ничего не отгружать) товары из выгрузки убираются.
    ``mobile`` — раскладка под смартфон: по два крупных фото в ряд, крупнее
    шрифты (обычно вместе с ``supplier``).
    ``subtitle_extra`` — приписка в шапке (имя Excel-файла).
    """
    vel_days = int(vel_days or 0)
    if vel_days not in replenish_service.WB_SORT_VELOCITY_WINDOWS:
        vel_days = replenish_service.WB_SORT_VELOCITY_DAYS
    vel_label = "всё время" if vel_days == 0 else f"{vel_days} дн"

    # План подсортировки: полный список размеров берём из карточки WB, а
    # скорость — за длинное окно. По окну спроса (30 дн) размеры без продаж
    # получают цель 0 и выпадают, хотя остатков на них может не быть вовсе.
    use_profit = bool(int(profit or 0))
    coverage = None
    factors = None
    if use_profit:
        # покрытие = четверть выбранного периода: недельный цикл пополнения
        coverage = max(0.25, span / 4.0)
        factors = replenish_service.wb_profit_factors(
            db, to_, velocity_days=vel_days,
            articles=[r.get("article") for r in rows],
            article_like=article_like,
        )
    plan = replenish_service.wb_sorting_plan(
        db, to_, target_days=target_days, velocity_days=vel_days,
        articles=[r.get("article") for r in rows],
        coverage_days=coverage, profit_factor=factors,
    )

    wish_note = ""
    plan_note = ""
    if budgets is not None:
        # Режим Excel: «Итого дослать» и распределение по размерам идут по
        # колонке «WB дефицит» из файла (пустые ячейки не задают бюджет).
        # Файл есть истина — пожелание не применяется.
        replenish_service.apply_sort_budget(plan, budgets)
    else:
        if int(wish or 0) > 0:
            margin_by_art = {
                str(r.get("article") or "").strip().upper():
                    float(r.get("margin_per_one") or 0)
                for r in rows
            }
            summary = replenish_service.apply_wish(
                plan, wish, wish_step, margin_by_art)
            if summary.get("reason") != "no_eligible":
                wish_note = f" · пожелание: {int(wish)} шт, шаг {summary['step']}"
        plan_summary = replenish_service.apply_sort_plan_options(
            plan,
            max_per_size=max_per_size,
            rehab_units=rehab_units,
            allow_rehab=int(wish or 0) == 0,
        )
        if plan_summary["max_per_size"] > 0:
            plan_note += (
                f" · лимит {plan_summary['max_per_size']} шт/размер"
                if plan_summary["capped_sizes"]
                else f" · лимит {plan_summary['max_per_size']} шт/размер (без правок)"
            )
        rehab = plan_summary["rehab"]
        if rehab["requested"] > 0:
            plan_note += (
                f" · реабилитация: {rehab['placed']} из {rehab['requested']} шт"
            )
        if use_profit or supplier:
            # убыточные и уже полные товары в шопинг-листе не нужны: иначе PDF
            # наполовину состоит из нулей. В режиме «для поставщика» из выгрузки
            # убираем и товары, где отгружать нечего (сумма размеров = 0).
            # Считаем отбракованные, чтобы X-Truncated остался честным.
            # В режиме Excel не применяется: файл есть истина.
            alive = [r for r in rows if plan.get(
                str(r.get("article") or "").strip().upper(), {"total": 0}
            )["total"] > 0]
            truncated += len(rows) - len(alive)
            rows = alive
            plan = {k: v for k, v in plan.items() if v["total"] > 0}

    # Дальше идёт только CPU-работа (обход фото, ReportLab) — она занимает
    # секунды-двадцать. Соединение из пула (5 + overflow 10) держим ровно
    # столько, сколько нужно БД: иначе несколько открытых PDF занимают весь
    # пул, и обычные запросы вроде «Применить» встают в 30-секундную очередь
    # pool_timeout. Дальше db не используется, close() в get_db идемпотентен.
    db.close()

    # Размеры по артикулу: в карточке это блок «размер / наличие / дослать».
    sizes_by_article: dict[str, list[dict]] = {
        art: v["sizes"] for art, v in plan.items() if v["sizes"]
    }

    want_photos = bool(with_photos) and photo_count > 0
    n_photos = max(0, min(int(photo_count or 0), PDF_MAX_PHOTOS)) if want_photos else 0

    index = photos_service.get_index()
    if want_photos and rows and not index.root.is_dir():
        raise HTTPException(
            400,
            f"Папка с фотографиями не найдена: {index.root}. "
            "Укажите путь в настройке PHOTOS_ROOT.",
        )
    jobs: list = []
    if want_photos and rows:
        tasks = []
        for i, r in enumerate(rows):
            paths = index.find(r.get("article") or "", n_photos)
            for p in paths:
                tasks.append((i, p))
        results: dict[tuple[int, str], bytes] = {}
        if tasks:
            with ThreadPoolExecutor(max_workers=min(8, (os.cpu_count() or 4))) as pool:
                futures = {
                    pool.submit(thumbs_service.thumb_bytes, p): (i, p) for i, p in tasks
                }
                for fut in as_completed(futures):
                    idx, path = futures[fut]
                    try:
                        data = fut.result()
                    except Exception:
                        data = None
                    if data:
                        results[(idx, str(path))] = data
        buckets: dict[int, list[bytes]] = {i: [] for i in range(len(rows))}
        for (i, path), data in sorted(results.items(), key=lambda kv: kv[0]):
            buckets[i].append(data)
        for i, r in enumerate(rows):
            jobs.append((r, sizes_by_article.get(str(r.get("article") or "").strip().upper(), []),
                         buckets.get(i, [])))
    else:
        jobs = [
            (r, sizes_by_article.get(str(r.get("article") or "").strip().upper(), []), [])
            for r in rows
        ]

    # Только колонки из карты экспорта — иначе в подписи останется сырой ключ.
    wanted = _replenish_cols(cols, _REPLENISH_EXPORT)
    if not wanted:
        wanted = ["name", "need_buy", "demand", "status_label"]

    pdf = pdf_demand.build_demand_pdf(
        jobs,
        cols=wanted,
        labels=_REPLENISH_EXPORT,
        with_photos=want_photos,
        photo_count=n_photos or PDF_MAX_PHOTOS,
        supplier=supplier,
        mobile=mobile,
        subtitle=(
            f"{from_:%d.%m.%Y} — {to_:%d.%m.%Y}"
            f" · {'покрытие ' + _fmt_days(coverage) + ' дн (период/4)' if use_profit else 'запас ' + str(int(target_days or 0)) + ' дн'}"
            f" · скорость по {vel_label}"
            + (f" · прибыльность 0…{replenish_service.PROFIT_FACTOR_MAX:g}×"
               if use_profit else "")
             + (f" · пустой размер ≥ {replenish_service.WB_SORT_MIN_SIZE_STOCK} шт"
                if use_profit else "")
            + " · WB"
            + wish_note
            + plan_note
            + subtitle_extra
        ),
    )
    hits = sum(1 for _, _, t in jobs if t)
    fname = f"potrebnost_{from_:%Y-%m-%d}_{to_:%Y-%m-%d}.pdf"
    return Response(
        content=pdf,
        media_type=PDF_MEDIA,
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "X-Count": str(len(jobs)),
            "X-Photo-Hits": str(hits),
            "X-Truncated": str(truncated),
        },
    )


@router.get("/export/margin/detail")
def export_margin_detail(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    article_like: Optional[str] = None,
    articles: Optional[str] = None,
    missing_only: int = 0,
    compare: int = 0,
    compare_mode: Optional[str] = None,
    compare_from: Optional[str] = None,
    compare_to: Optional[str] = None,
    compare_fields: Optional[str] = None,
    compare_periods: Optional[str] = None,
    cols: Optional[str] = None,
    db: Session = Depends(get_db),
):
    from app.api._common import resolve_compare_periods
    from app.api.margin import _resolve_compare_window

    from_, to_ = _parse_window400(date_from, date_to)
    tokens = article_tokens_service.split_tokens(articles)
    arts, _ = article_tokens_service.resolve_articles(db, tokens) \
        if tokens else (None, set())

    df = margin_service.margin_detail_dataframe(
        db, date_from=from_, date_to=to_, article_like=article_like,
        default_net_cost=settings.default_net_cost, articles=arts,
        include_universe=True,
    )
    cmp_periods = resolve_compare_periods(
        date_from, date_to, compare_periods, ozon_small=False,
    ) if compare and compare_periods else []
    cmp_fields = [f.strip() for f in (compare_fields or "").split(",") if f.strip()]
    cmp_fields = [f for f in cmp_fields if f in margin_service.MARGIN_CMP_FIELDS]
    labels = {}
    if cmp_periods and cmp_fields:
        frames = {}
        windows = []
        for win in cmp_periods:
            key = (win["date_from"], win["date_to"])
            if key not in frames:
                frames[key] = margin_service.margin_detail_dataframe(
                    db, date_from=date.fromisoformat(win["date_from"]),
                    date_to=date.fromisoformat(win["date_to"]),
                    article_like=article_like,
                    default_net_cost=settings.default_net_cost, articles=arts,
                )
            windows.append((win, frames[key]))
        df, cmp_cols = margin_service.compare_margin_periods_multi(
            df, windows, cmp_fields)
        labels = {c["k"]: c["label"] for c in cmp_cols}
    elif compare and date_from and date_to:
        cw = _resolve_compare_window(date_from, date_to, compare_mode,
                                     compare_from, compare_to, ozon_small=False)
        if cw:
            prev_from, prev_to = cw
            prev_df = margin_service.margin_detail_dataframe(
                db, date_from=prev_from, date_to=prev_to,
                article_like=article_like, default_net_cost=settings.default_net_cost,
                articles=arts,
            )
            df = margin_service.compare_margin_periods(df, prev_df)
    if missing_only:
        df = df[df["net_cost_est"] == True].drop(columns=["net_cost_est"])
    rename = export_cols("export_margin_detail")
    if labels:
        rename = dict(rename)
        rename.update(labels)
    df, ru = excel_io.project_export(df, rename, cols)
    df = df.rename(columns=ru)
    buf = excel_io.df_to_excel_stream(df, sheet_name="Маржа")
    fname = (("detail_missing_cost" if missing_only else "margin_detail")) + f"_{from_}_{to_}.xlsx"
    if compare:
        fname = fname.replace(".xlsx", "_compare.xlsx")
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/export/margin/ozon-detail")
def export_margin_ozon_detail(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    article_like: Optional[str] = None,
    missing_only: int = 0,
    compare: int = 0,
    compare_mode: Optional[str] = None,
    compare_from: Optional[str] = None,
    compare_to: Optional[str] = None,
    by_size: int = 0,
    cols: Optional[str] = None,
    db: Session = Depends(get_db),
):
    from app.api.margin import _resolve_compare_window

    from_, to_ = _parse_window400(date_from, date_to)

    df = margin_service.ozon_margin_detail_dataframe(
        db, date_from=from_, date_to=to_, article_like=article_like,
        default_net_cost=settings.default_net_cost, by_size=bool(by_size),
    )
    if compare and date_from and date_to:
        cw = _resolve_compare_window(date_from, date_to, compare_mode,
                                     compare_from, compare_to, ozon_small=False)
        if cw:
            prev_from, prev_to = cw
            prev_df = margin_service.ozon_margin_detail_dataframe(
                db, date_from=prev_from, date_to=prev_to,
                article_like=article_like, default_net_cost=settings.default_net_cost,
                by_size=bool(by_size),
            )
            df = margin_service.compare_margin_periods(df, prev_df)
    if missing_only:
        df = df[df["net_cost_est"] == True].drop(columns=["net_cost_est"])
    df, ru = excel_io.project_export(df, export_cols("export_margin_ozon_detail"), cols)
    df = df.rename(columns=ru)
    buf = excel_io.df_to_excel_stream(df, sheet_name="Маржа")
    fname = (("detail_missing_cost" if missing_only else "margin_ozon_detail")) + f"_{from_}_{to_}.xlsx"
    if compare:
        fname = fname.replace(".xlsx", "_compare.xlsx")
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/export/margin/funnel")
def export_margin_funnel(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    article_like: Optional[str] = None,
    compare: int = 0,
    compare_fields: Optional[str] = None,
    compare_periods: Optional[str] = None,
    cols: Optional[str] = None,
    db: Session = Depends(get_db),
):
    from app.api._common import resolve_compare_periods

    from_, to_ = _parse_window400(date_from, date_to)

    df = margin_service.funnel_dataframe(
        db, date_from=from_, date_to=to_, article_like=article_like,
        include_universe=True,
    )
    cmp_periods = resolve_compare_periods(
        date_from, date_to, compare_periods, ozon_small=False,
    ) if compare and compare_periods else []
    cmp_fields = [f.strip() for f in (compare_fields or "").split(",") if f.strip()]
    cmp_fields = [f for f in cmp_fields if f in funnel_service.FUNNEL_CMP_FIELDS]
    labels = {}
    if cmp_periods and cmp_fields:
        df, cmp_meta = margin_service.compare_funnel_periods(
            db, df, cmp_periods, cmp_fields, article_like=article_like)
        labels = {c["k"]: c["label"] for c in cmp_meta.get("columns", [])}
    rename = export_cols("export_margin_funnel")
    if labels:
        rename = dict(rename)
        rename.update(labels)
    df, ru = excel_io.project_export(df, rename, cols)
    df = df.rename(columns=ru)
    buf = excel_io.df_to_excel_stream(df, sheet_name="Воронка")
    fname = f"margin_funnel_{from_}_{to_}" + ("_compare" if cmp_periods and cmp_fields else "") + ".xlsx"
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/export/sales")
def export_sales(
    marketplace: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    article_like: Optional[str] = None,
    articles: Optional[str] = None,
    cols: Optional[str] = None,
    db: Session = Depends(get_db),
):
    payload = api_sales(marketplace, date_from, date_to, articles=articles, db=db)
    df = pd.DataFrame(payload["rows"])
    if article_like and not df.empty:
        keep = df["article"].str.lower().str.contains(
            common_service.like_to_regex(article_like), regex=True, na=False
        )
        df = df[keep].reset_index(drop=True)
    df, ru = excel_io.project_export(df, export_cols("export_sales"), cols)
    df = df.rename(columns=ru)
    fname = f"sales_{payload['date_from']}_{payload['date_to']}.xlsx"
    return _xlsx_response(df, fname, len(df))
