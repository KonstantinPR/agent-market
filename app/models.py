from datetime import date as date_type, datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Marketplace(Base):
    __tablename__ = "marketplaces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)

    sales: Mapped[list["Sale"]] = relationship(back_populates="marketplace")
    stocks: Mapped[list["Stock"]] = relationship(back_populates="marketplace")


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (Index("ix_products_gtin", "gtin"),)

    article: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(500), default="")
    barcode: Mapped[str] = mapped_column(String(100), default="")
    # T-116: GTIN (14 цифр, с ведущими нулями) — идентификатор товара для ЧЗ и WB.
    # Отделен от barcode: баркод карточки WB/Ozon и GTIN могут не совпадать.
    gtin: Mapped[str] = mapped_column(String(14), default="")
    #: T-116: товар подлежит маркировке «Честный знак» (попадает в заявку кодов).
    marking_required: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    brand: Mapped[str] = mapped_column(String(200), default="")
    subject: Mapped[str] = mapped_column(String(200), default="")
    volume_l: Mapped[float] = mapped_column(Numeric(10, 3), default=0)
    composition: Mapped[str] = mapped_column(Text, default="")
    net_cost: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    value: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    supplier: Mapped[str] = mapped_column(String(200), default="")
    replenishable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    sizes: Mapped[list["ProductSize"]] = relationship(
        back_populates="product", cascade="all, delete-orphan", order_by="ProductSize.size"
    )


class ProductSize(Base):
    """Размеры товара общего каталога «Наш склад → Товары».

    Одна строка — размер товара (объединяется из карточек WB и Ozon: у одного
    товара на маркетплейсах могут быть свои размеры/баркоды). Себестоимость
    общая на товар (products.net_cost), здесь хранятся только размер и баркод.
    """

    __tablename__ = "product_sizes"
    __table_args__ = (
        UniqueConstraint("article", "size", name="uq_product_sizes_article_size"),
        Index("ix_product_sizes_barcode", "barcode"),
        Index("ix_product_sizes_gtin", "gtin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    article: Mapped[str] = mapped_column(
        ForeignKey("products.article", ondelete="CASCADE"), nullable=False, index=True
    )
    size: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    barcode: Mapped[str] = mapped_column(String(200), default="")
    # T-116: GTIN конкретного размера; пусто — наследуем products.gtin.
    gtin: Mapped[str] = mapped_column(String(14), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())

    product: Mapped[Product] = relationship(back_populates="sizes")


class ProductAlias(Base):
    """Карта «чужой» артикул → канонический товар каталога.

    Когда один физический товар встречается на WB и Ozon под разными артикулами
    и совпал по баркоду, старый артикул запоминается как алиас, чтобы последующие
    строки карточек разрешались в тот же товар каталога.
    """

    __tablename__ = "product_aliases"

    alias_article: Mapped[str] = mapped_column(String(100), primary_key=True)
    article: Mapped[str] = mapped_column(
        ForeignKey("products.article", ondelete="CASCADE"), nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())


class Sale(Base):
    __tablename__ = "sales"
    __table_args__ = (
        UniqueConstraint(
            "marketplace_id", "date", "article", "source",
            name="uq_sales_market_date_article_source",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    marketplace_id: Mapped[int] = mapped_column(ForeignKey("marketplaces.id"), nullable=False)
    date: Mapped[date_type] = mapped_column(Date, nullable=False)
    article: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="v5", server_default="v5")

    quantity: Mapped[int] = mapped_column(Integer, default=0)
    returns_qty: Mapped[int] = mapped_column(Integer, default=0)

    revenue: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    commission: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    logistics: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    storage: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    services: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    income: Mapped[float] = mapped_column(Numeric(14, 2), default=0)

    marketplace: Mapped[Marketplace] = relationship(back_populates="sales")


class Stock(Base):
    __tablename__ = "stocks"
    __table_args__ = (
        UniqueConstraint(
            "marketplace_id", "date", "article", "warehouse", "chrt_id",
            name="uq_stocks_market_date_article_wh_chrt",
        ),
        Index("ix_stocks_base_article", "base_article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    marketplace_id: Mapped[int] = mapped_column(ForeignKey("marketplaces.id"), nullable=False)
    date: Mapped[date_type] = mapped_column(Date, nullable=False)
    article: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    base_article: Mapped[str] = mapped_column(String(100), default="")
    warehouse: Mapped[str] = mapped_column(String(200), default="Все")
    chrt_id: Mapped[str] = mapped_column(String(40), default="", index=True)
    size: Mapped[str] = mapped_column(String(50), default="")
    barcode: Mapped[str] = mapped_column(String(100), default="")
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    quantity_full: Mapped[int] = mapped_column(Integer, default=0)
    in_way: Mapped[int] = mapped_column(Integer, default=0)

    marketplace: Mapped[Marketplace] = relationship(back_populates="stocks")


class CustomStock(Base):
    __tablename__ = "custom_stock"

    article: Mapped[str] = mapped_column(String(100), primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    net_cost: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())


class FunnelMetric(Base):
    __tablename__ = "funnel_metric"
    __table_args__ = (
        UniqueConstraint("date_from", "date_to", "article", name="uq_funnel_period_article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    date_from: Mapped[date_type] = mapped_column(Date, nullable=False, index=True)
    date_to: Mapped[date_type] = mapped_column(Date, nullable=False, index=True)
    nm_id: Mapped[str] = mapped_column(String(40), default="")
    article: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    views: Mapped[int] = mapped_column(Integer, default=0)
    opens: Mapped[int] = mapped_column(Integer, default=0)
    adds: Mapped[int] = mapped_column(Integer, default=0)
    orders: Mapped[int] = mapped_column(Integer, default=0)
    cancelled: Mapped[int] = mapped_column(Integer, default=0)
    buyouts: Mapped[int] = mapped_column(Integer, default=0)
    avg_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    revenue: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    buyout_sum: Mapped[float] = mapped_column(Numeric(14, 2), default=0)

    subject_name: Mapped[str] = mapped_column(String(80), default="")
    brand_name: Mapped[str] = mapped_column(String(120), default="")
    product_rating: Mapped[float] = mapped_column(Numeric(4, 1), default=0)
    feedback_rating: Mapped[float] = mapped_column(Numeric(4, 2), default=0)
    stock_wb: Mapped[int] = mapped_column(Integer, default=0)
    stock_mp: Mapped[int] = mapped_column(Integer, default=0)
    stock_balance_sum: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    cancel_sum: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    avg_orders_per_day: Mapped[float] = mapped_column(Numeric(10, 3), default=0)
    share_order_percent: Mapped[float] = mapped_column(Numeric(8, 3), default=0)
    add_to_wishlist: Mapped[int] = mapped_column(Integer, default=0)
    time_to_ready_min: Mapped[int] = mapped_column(Integer, default=0)
    localization_percent: Mapped[float] = mapped_column(Numeric(8, 3), default=0)
    conv_to_cart_percent: Mapped[float] = mapped_column(Numeric(8, 3), default=0)
    conv_cart_to_order_percent: Mapped[float] = mapped_column(Numeric(8, 3), default=0)
    conv_buyout_percent: Mapped[float] = mapped_column(Numeric(8, 3), default=0)
    wb_club_order_count: Mapped[int] = mapped_column(Integer, default=0)
    wb_club_order_sum: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    wb_club_buyout_count: Mapped[int] = mapped_column(Integer, default=0)
    wb_club_buyout_sum: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    wb_club_cancel_count: Mapped[int] = mapped_column(Integer, default=0)
    wb_club_cancel_sum: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    wb_club_avg_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    wb_club_buyout_percent: Mapped[float] = mapped_column(Numeric(8, 3), default=0)
    wb_club_avg_orders_per_day: Mapped[float] = mapped_column(Numeric(10, 3), default=0)
    title: Mapped[str] = mapped_column(String(250), default="")
    subject_id: Mapped[str] = mapped_column(String(40), default="")
    tags: Mapped[str] = mapped_column(Text, default="")
    past_json: Mapped[Optional[str]] = mapped_column(Text, default="")
    comparison_json: Mapped[Optional[str]] = mapped_column(Text, default="")
    raw_json: Mapped[Optional[str]] = mapped_column(Text, default="")


class MarketplaceCard(Base):
    """Карточки товара маркетплейса «как есть»: одна строка — размер/SKU.

    Для WB — штатная выгрузка ЛК (chrt_id, артикул продавца, артикул WB,
    размер, баркод, объём, состав). В будущем то же для Ozon и др.
    (поле marketplace_id).
    """

    __tablename__ = "marketplace_cards"
    __table_args__ = (
        UniqueConstraint("marketplace_id", "chrt_id", name="uq_mp_cards_marketplace_chrt"),
        Index("ix_mp_cards_barcode", "barcode"),
        Index("ix_mp_cards_vendor", "vendor_code"),
        Index("ix_mp_cards_base_article", "base_article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    marketplace_id: Mapped[int] = mapped_column(ForeignKey("marketplaces.id"), nullable=False)
    chrt_id: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    nm_id: Mapped[str] = mapped_column(String(40), default="")
    vendor_code: Mapped[str] = mapped_column(String(200), default="")
    base_article: Mapped[str] = mapped_column(String(200), default="")
    brand: Mapped[str] = mapped_column(String(200), default="")
    subject: Mapped[str] = mapped_column(String(200), default="")
    size: Mapped[str] = mapped_column(String(50), default="")
    barcode: Mapped[str] = mapped_column(String(200), default="")
    volume_l: Mapped[float] = mapped_column(Numeric(10, 3), default=0)
    composition: Mapped[str] = mapped_column(Text, default="")
    name: Mapped[str] = mapped_column(String(500), default="")
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())


class NmArticle(Base):
    """Карта nmID Wildberries -> артикул продавца (из Карточек товара)."""

    __tablename__ = "nm_articles"

    nm_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    article: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())


class PriceChange(Base):
    """Журнал решений автопилота цен WB/Ozon (applied и skipped с причинами).

    before_discount/after_discount — скидки, % (WB). before_price/after_price —
    цена (витрина) до/после применения; у WB базовая цена не меняется, поэтому
    цена витрины = база×(1−скидка). marketplace различает WB и Ozon.
    """

    __tablename__ = "price_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    article: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(500), default="")
    nm_id: Mapped[str] = mapped_column(String(40), default="")
    marketplace: Mapped[str] = mapped_column(String(10), default="wb", index=True)
    calculated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), index=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    before_price: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    after_price: Mapped[float] = mapped_column(Numeric(10, 2), nullable=True)
    before_discount: Mapped[float] = mapped_column(Numeric(6, 2), default=0)
    after_discount: Mapped[float] = mapped_column(Numeric(6, 2), nullable=True)
    action: Mapped[str] = mapped_column(String(20), default="")
    status: Mapped[str] = mapped_column(String(30), default="")
    reason: Mapped[str] = mapped_column(String(500), default="")


class Promotion(Base):
    """Акции WB «Календарь акций» (dp-calendar-api): участие, потолок и уровни ranging.

    starts_at/ends_at — наивный UTC datetime (в БД хранится как есть, сравнение
    с datetime.utcnow()). participation_percent — доля наших товаров в акции,
    %; ranging_json — уровни [{participationRate, boost, condition}].
    """

    __tablename__ = "wb_promotions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    promo_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(300), default="")
    adv_type: Mapped[str] = mapped_column(String(30), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    advantages: Mapped[str] = mapped_column(Text, default="")
    starts_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, index=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, index=True)
    participation_percent: Mapped[float] = mapped_column(Numeric(6, 2), nullable=True)
    in_promo_total: Mapped[int] = mapped_column(Integer, default=0)
    in_promo_leftovers: Mapped[int] = mapped_column(Integer, default=0)
    not_in_promo_total: Mapped[int] = mapped_column(Integer, default=0)
    not_in_promo_leftovers: Mapped[int] = mapped_column(Integer, default=0)
    exception_count: Mapped[int] = mapped_column(Integer, default=0)
    ranging_json: Mapped[str] = mapped_column(Text, default="")
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class PromoNomenclature(Base):
    """Номенклатура акции WB (GET /calendar/promotions/nomenclatures) — источник
    рекомендованной WB скидки `planDiscount`.

    Только для regular-акций (у автоакций endpoint отвечает 422 и per-product
    требований WB не отдаёт). Строки для `in_action=True` (участники) и
    `in_action=False` (подходящие кандидаты) складываются в одну таблицу:
    `nm_id` + `plan_discount` = потолок скидки, который автопилот не должен
    переступать, пока акция активна.
    """

    __tablename__ = "wb_promo_nomenclatures"
    __table_args__ = (
        UniqueConstraint("promo_id", "nm_id", name="uq_promo_nom_promo_nm"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    promo_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    nm_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    in_action: Mapped[bool] = mapped_column(Boolean, default=False)
    price: Mapped[float] = mapped_column(Numeric(12, 2), nullable=True)
    plan_price: Mapped[float] = mapped_column(Numeric(12, 2), nullable=True)
    discount: Mapped[float] = mapped_column(Numeric(6, 2), nullable=True)
    plan_discount: Mapped[float] = mapped_column(Numeric(6, 2), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class PromoLimit(Base):
    """Порог участия в акции WB («до N ₽» = planPrice) из Excel ЛК.

    Публичный API WB порогов автоакций не отдаёт (`/promotions/nomenclatures`
    для auto отвечает 422), поэтому строки заводятся Excel-выгрузкой из ЛК
    («Цены и скидки» → акция → «Обновить через Excel»). `plan_price` — плановая
    цена WB: товар остаётся участником, пока витрина ≤ plan_price. `promo_id=0`
    — файл без привязки к акции (пороги всё равно работают).

    Unique `(promo_id, nm_id)`: повторный импорт того же файла обновляет строки.
    """

    __tablename__ = "wb_promo_limits"
    __table_args__ = (
        UniqueConstraint("promo_id", "nm_id", name="uq_promo_limit_promo_nm"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    promo_id: Mapped[int] = mapped_column(Integer, default=0, index=True)
    nm_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    plan_price: Mapped[float] = mapped_column(Numeric(12, 2), nullable=True)
    price: Mapped[float] = mapped_column(Numeric(12, 2), nullable=True)
    discount: Mapped[float] = mapped_column(Numeric(6, 2), nullable=True)
    #: Участвует ли товар в акции сейчас (ЛК: «Товар уже участвует в акции»).
    #: None — в файле не было такой колонки (тогда участие считается по цене).
    in_action: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="excel")
    file_name: Mapped[str] = mapped_column(String(255), default="")
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class ApiPull(Base):
    """Лог последних успешных загрузок из API маркетплейсов (по api+kind)."""

    __tablename__ = "api_pulls"
    __table_args__ = (
        UniqueConstraint("api", "kind", name="uq_api_pull_api_kind"),
    )

    api: Mapped[str] = mapped_column(String(20), primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), primary_key=True)
    last_success_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    rows: Mapped[int] = mapped_column(Integer, default=0)
    db_rows: Mapped[int] = mapped_column(Integer, default=0)
    window: Mapped[str] = mapped_column(String(50), default="")


class RefreshRun(Base):
    """История массовых обновлений данных (кнопка «Обновить WB/Ozon»)."""

    __tablename__ = "refresh_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    api: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    finished_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="running")
    results: Mapped[str] = mapped_column(Text, default="[]")


class BatchRun(Base):
    """История прогонов «Массовых действий» (меню в шапке).

    В отличие от refresh_runs, прогон батча не привязан к одной связке: он
    проходит по нескольким, поэтому таблица живёт только в public (явная
    схема) — воркер батча переключает search_path на схему связки, и без
    квалификатора запись ушла бы не туда. payload — снимок состояния прогона
    (шаги и связки) на момент завершения, чтобы подробности переживали
    перезапуск сервера.
    """

    __tablename__ = "batch_runs"
    __table_args__ = {"schema": "public"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    finished_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="running")
    scope: Mapped[str] = mapped_column(String(20), default="all")
    actions: Mapped[str] = mapped_column(Text, default="[]")
    ok: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    payload: Mapped[str] = mapped_column(Text, default="{}")


class PriceSnapshot(Base):
    """Снимок текущих цен/скидок WB|Ozon по размеру (срез последней загрузки)."""

    __tablename__ = "price_snapshots"
    __table_args__ = (
        UniqueConstraint("article", "size", name="uq_price_snap_article_size"),
        Index("ix_price_snap_base_article", "base_article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    marketplace: Mapped[str] = mapped_column(String(10), default="wb", index=True)
    article: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    base_article: Mapped[str] = mapped_column(String(100), default="")
    nm_id: Mapped[str] = mapped_column(String(40), default="")
    size: Mapped[str] = mapped_column(String(50), default="")
    price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    discounted_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    discount: Mapped[float] = mapped_column(Numeric(6, 2), default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class StorageCost(Base):
    """Стоимость хранения WB по товару (срез последней загрузки)."""

    __tablename__ = "storage_costs"
    __table_args__ = (
        UniqueConstraint("nm_id", name="uq_storage_cost_nm"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nm_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    article: Mapped[str] = mapped_column(String(100), default="", index=True)
    barcodes_count: Mapped[int] = mapped_column(Integer, default=0)
    volume: Mapped[float] = mapped_column(Numeric(10, 3), default=0)
    storage_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    warehouse_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class StorageCharge(Base):
    """Фактическое хранение WB по товару за конкретный день.

    Из отчёта `seller-analytics-api/v1/paid_storage` (поля date, nmId,
    vendorCode, volume, warehousePrice). Это фактическая сумма за день по
    артикулу (нетто: начисления минус корректировки) — в отличие от
    storage_costs (rolling-срез последних 7 дней «объём×тариф»), из которого
    хранение приходилось распределять эвристикой. Ключ (nm_id, date).
    """

    __tablename__ = "storage_charges"
    __table_args__ = (
        UniqueConstraint("nm_id", "date", name="uq_storage_charge_nm_date"),
        Index("ix_storage_charge_article", "article"),
        Index("ix_storage_charge_date", "date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    nm_id: Mapped[str] = mapped_column(String(40), nullable=False)
    article: Mapped[str] = mapped_column(String(100), default="")
    date: Mapped[date_type] = mapped_column(Date, nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    volume: Mapped[float] = mapped_column(Numeric(10, 3), default=0)
    barcodes_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class Counterparty(Base):
    """Контрагент учётной системы «Наш склад»: поставщик/покупатель/маркетплейс.

    WB и Ozon заводятся сразу как контрагенты типа `marketplace` — отгрузка
    в их сторону = передача товара на склад маркетплейса.
    """

    __tablename__ = "counterparties"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), unique=True, nullable=False, index=True)
    inn: Mapped[str] = mapped_column(String(20), default="")
    ctype: Mapped[str] = mapped_column(String(20), default="other")  # supplier|buyer|marketplace|carrier|other
    phone: Mapped[str] = mapped_column(String(50), default="")
    note: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())


class WarehouseDoc(Base):
    """Документ складского учёта: Приход (receipt) или Отгрузка (shipment).

    Остатки считаются как ∑приход − ∑отгрузка. Документ — шапка (дата, №,
    контрагент) + строки items. Excel-файл = пачка документов: строки
    группируются в документы по (дата, №, контрагент).
    """

    __tablename__ = "warehouse_docs"
    __table_args__ = (
        Index(
            "uq_wh_doc_src",
            "doc_type", "doc_num", "doc_date", "counterparty_id", "source_ref",
            unique=True,
        ),
        Index("ix_wh_docs_type_date", "doc_type", "doc_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    doc_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # receipt | shipment
    doc_num: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    doc_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    counterparty_id: Mapped[int] = mapped_column(ForeignKey("counterparties.id"), nullable=True)
    # Связка, из папки которой импортирован документ (склад общий, поэтому без FK).
    cabinet_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    # Стабильный ключ источника: "<code кабинета>:<имя папки>" для импорта с диска.
    source_ref: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    note: Mapped[str] = mapped_column(String(1000), default="")
    source: Mapped[str] = mapped_column(String(20), default="excel")  # excel | ui | disk | paths
    total: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())

    items: Mapped[list["WarehouseDocItem"]] = relationship(
        back_populates="doc", cascade="all, delete-orphan"
    )


class WarehouseDocItem(Base):
    """Строка документа «Наш склад»: артикул, наименование, кол-во, цена."""

    __tablename__ = "warehouse_doc_items"
    __table_args__ = (Index("ix_wh_items_article", "article"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("warehouse_docs.id", ondelete="CASCADE"), nullable=False)
    article: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(500), default="")
    barcode: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    size: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    quantity: Mapped[float] = mapped_column(Numeric(14, 3), default=0)
    price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)

    doc: Mapped[WarehouseDoc] = relationship(back_populates="items")


class MarkingBatch(Base):
    """T-116: партия кодов «Честный знак» по приходу (обычный документ склада).

    Партия создаётся только явной кнопкой «Подготовить ЧЗ» — импорт файла
    кодов сам партии не создаёт. Источник — приход с контрагентом
    «Инвентаризация» (новый тип документа не нужен).
    """

    __tablename__ = "marking_batches"
    __table_args__ = (
        Index("ix_marking_batches_gtin", "gtin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    doc_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouse_docs.id", ondelete="SET NULL"), nullable=True)
    gtin: Mapped[str] = mapped_column(String(14), default="", nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    note: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())

    codes: Mapped[list["MarkingCode"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan")


class MarkingCode(Base):
    """T-116: код маркировки одной единицы товара (полный КМ, 85 символов)."""

    __tablename__ = "marking_codes"
    __table_args__ = (
        UniqueConstraint("code", name="uq_marking_codes_code"),
        Index("ix_marking_codes_gtin", "gtin"),
        Index("ix_marking_codes_batch", "batch_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("marking_batches.id", ondelete="SET NULL"), nullable=True)
    code: Mapped[str] = mapped_column(Text, nullable=False)
    gtin: Mapped[str] = mapped_column(String(14), default="", nullable=False)
    serial: Mapped[str] = mapped_column(String(100), default="")
    check_code: Mapped[str] = mapped_column(String(20), default="")
    crypto: Mapped[str] = mapped_column(Text, default="")
    source_file: Mapped[str] = mapped_column(String(300), default="")
    printed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())

    batch: Mapped[MarkingBatch] = relationship(back_populates="codes")


class WbDetailRow(Base):
    """Строки «Детализации продаж» WB (финансовый отчёт) из файлов ЛК или finance-API.

    Ключ op_key — идентификатор операции: srid (если есть), иначе report_id:rrd_id,
    иначе rrd_id (для API), иначе номер строки. Уникальный ключ позволяет
    идемпотентно перезаписывать строки повторными загрузками: zip-файлы и
    finance-API пишут в один и тот же ключ и не конфликтуют.
    """

    __tablename__ = "wb_detail_rows"
    __table_args__ = (
        UniqueConstraint("op_key", name="uq_wb_detail_op_key"),
        Index("ix_wb_detail_dates", "sale_dt"),
        Index("ix_wb_detail_article", "article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    op_key: Mapped[str] = mapped_column(String(200), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # excel | api
    report_id: Mapped[str] = mapped_column(String(40), default="")
    rrd_id: Mapped[str] = mapped_column(String(40), default="")
    gi_id: Mapped[str] = mapped_column(String(40), default="")
    nm_id: Mapped[str] = mapped_column(String(40), default="")
    article: Mapped[str] = mapped_column(String(100), default="")
    brand: Mapped[str] = mapped_column(String(200), default="")
    title: Mapped[str] = mapped_column(String(500), default="")
    tech_size: Mapped[str] = mapped_column(String(50), default="")
    sku: Mapped[str] = mapped_column(String(200), default="")
    doc_type_name: Mapped[str] = mapped_column(String(60), default="")
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    retail_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    retail_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    commission_percent: Mapped[float] = mapped_column(Numeric(6, 2), default=0)
    office_name: Mapped[str] = mapped_column(String(200), default="")
    sale_dt: Mapped[date_type] = mapped_column(Date, nullable=True)
    order_dt: Mapped[date_type] = mapped_column(Date, nullable=True)
    ppvz_sales_commission: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    for_pay: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    delivery_service: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    delivery_count: Mapped[int] = mapped_column(Integer, default=0)  # «Количество доставок»
    return_delivery_count: Mapped[int] = mapped_column(Integer, default=0)  # «Количество возврата»
    paid_storage: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    pvz_compensation: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # «Возмещение за выдачу и возврат товаров на ПВЗ»
    payment_services: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # «Компенсация платёжных услуг/Комиссия за интеграцию платёжных сервисов»
    penalty: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    deduction: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    additional_payment: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    rebill_logistic_cost: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    srid: Mapped[str] = mapped_column(String(120), default="")
    order_uid: Mapped[str] = mapped_column(String(120), default="")
    imported_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class OzonDetailRow(Base):
    """Строки детализации реализаций Ozon (постинги + выкупы) по артикулам.

    Ключ op_key — дата|постинг|sku. Идемпотентно перезаписывается при повторных
    загрузках (прямой метод /v1/finance/realization/posting и фолбэк-отчёт
    /v1/report/realization/posting пишут в один и тот же ключ и не конфликтуют).
    income — сумма к перечислению (с продажи по этой строке), включая возвраты;
    commission — отрицательное значение (комиссия в минус).
    Базовые деньги продажи (amount) берутся из «комиссия + к перечислению».
    """

    __tablename__ = "ozon_detail_rows"
    __table_args__ = (
        UniqueConstraint("op_key", name="uq_ozon_detail_op_key"),
        Index("ix_ozon_detail_dates", "date"),
        Index("ix_ozon_detail_offer_id", "offer_id"),
        Index("ix_ozon_detail_base_article", "base_article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    op_key: Mapped[str] = mapped_column(String(220), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # api | report
    date: Mapped[date_type] = mapped_column(Date, nullable=True)
    posting_number: Mapped[str] = mapped_column(String(40), default="")
    offer_id: Mapped[str] = mapped_column(String(100), default="")
    base_article: Mapped[str] = mapped_column(String(100), default="")
    size: Mapped[str] = mapped_column(String(50), default="")
    name: Mapped[str] = mapped_column(String(500), default="")
    sku: Mapped[str] = mapped_column(String(40), default="")
    barcode: Mapped[str] = mapped_column(String(100), default="")
    quantity: Mapped[int] = mapped_column(Integer, default=0)  # продано по строке
    seller_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # цена продавца за шт
    amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # сумма продажи
    commission_ratio: Mapped[float] = mapped_column(Numeric(6, 4), default=0)
    commission: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # отрицательное
    standard_fee: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # услуги (в минус)
    income: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # к перечислению
    return_qty: Mapped[int] = mapped_column(Integer, default=0)
    return_total: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class OzonPlacement(Base):
    """Стоимость размещения (хранение) Ozon по артикулам и дням.

    Отчёт «Стоимость размещения на складе» (аналог ЛК): /v1/report/placement/
    by-products -> XLSX. Суммы начисления отрицательные (расход).
    Ключ op_key — дата|sku|склад.
    """

    __tablename__ = "ozon_placements"
    __table_args__ = (
        UniqueConstraint("op_key", name="uq_ozon_placement_op_key"),
        Index("ix_ozon_placement_dates", "date"),
        Index("ix_ozon_placement_offer_id", "offer_id"),
        Index("ix_ozon_placement_base_article", "base_article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    op_key: Mapped[str] = mapped_column(String(220), nullable=False)
    date: Mapped[date_type] = mapped_column(Date, nullable=True)
    sku: Mapped[str] = mapped_column(String(40), default="")
    offer_id: Mapped[str] = mapped_column(String(100), default="")
    base_article: Mapped[str] = mapped_column(String(100), default="")
    size: Mapped[str] = mapped_column(String(50), default="")
    warehouse: Mapped[str] = mapped_column(String(200), default="")
    paid_quantity: Mapped[int] = mapped_column(Integer, default=0)  # платных экз.
    paid_volume: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # платный объём, мл
    storage: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # начислено, в минус
    imported_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class OzonCashFlow(Base):
    """Движение средств Ozon (/v1/finance/cash-flow-statement/list) по периодам.

    Ключ op_key — period_begin (дата начала периода). Идемпотентно
    перезаписывается при повторных загрузках.
    """

    __tablename__ = "ozon_cash_flows"
    __table_args__ = (
        UniqueConstraint("op_key", name="uq_ozon_cashflow_op_key"),
        Index("ix_ozon_cashflow_period_begin", "period_begin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    op_key: Mapped[str] = mapped_column(String(40), nullable=False)
    period_begin: Mapped[date_type] = mapped_column(Date, nullable=True)
    period_end: Mapped[date_type] = mapped_column(Date, nullable=True)
    begin_balance: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    payments_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    delivery_total: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    return_total: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    services_total: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    others_total: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    end_balance: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class OzonAccrual(Base):
    """Начисления (аккруалы) Ozon (/v1/finance/accrual/by-day) по SKU и типам.

    Каждая строка — одна смысловая начисленная сумма по товару за день:
    продажа (bucket=sale, положительная), комиссия (bucket=commission),
    логистика/доставка (bucket=logistics), услуги (bucket=services) и
    непривязанные к товару начисления (bucket=other, sku пуст).
    Ключ op_key — date|accrual_id|sku|bucket|type_id|seq — идемпотентно
    перезаписывается при повторных загрузках того же дня.
    """

    __tablename__ = "ozon_accruals"
    __table_args__ = (
        UniqueConstraint("op_key", name="uq_ozon_accrual_op_key"),
        Index("ix_ozon_accrual_dates", "date"),
        Index("ix_ozon_accrual_offer_id", "offer_id"),
        Index("ix_ozon_accrual_base_article", "base_article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    op_key: Mapped[str] = mapped_column(String(220), nullable=False)
    date: Mapped[date_type] = mapped_column(Date, nullable=True)
    accrual_id: Mapped[str] = mapped_column(String(40), default="")
    bucket: Mapped[str] = mapped_column(String(20), default="")  # sale|commission|logistics|services|other
    type_id: Mapped[int] = mapped_column(Integer, default=0)
    sku: Mapped[str] = mapped_column(String(40), default="")
    offer_id: Mapped[str] = mapped_column(String(100), default="")
    base_article: Mapped[str] = mapped_column(String(100), default="")
    size: Mapped[str] = mapped_column(String(50), default="")
    unit_number: Mapped[str] = mapped_column(String(40), default="")  # постинг
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # начисленная сумма (в минус — расход)
    seller_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # цена продавца за шт (для продажи)
    sale_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # цена покупателя (для продажи)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class Company(Base):
    """Компания (фирма) пользователя. У компании может быть несколько связок —
    `cabinets` (компания × маркетплейс), см. Cabinet.marketplace."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0)
    #: Папка Dropbox для выгрузки аналитики (Прибыльность → Excel на диск):
    #: внутри неё создаются подпапки WB/OZON. Пусто — фирма не выгружается.
    analytics_dir: Mapped[str] = mapped_column(String(500), default="", nullable=False)


class User(Base):
    """Пользователь приложения. Сейчас один (КонстантинPR), но структура
    заведена на будущее: у пользователя несколько фирм (companies), у фирмы —
    связки-маркетплейсы (cabinets).
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), default="")
    last_cabinet_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    # Главная связка (кабинет-эталон) для межсвязочного влияния цен автопилота:
    # остальные связки подстраиваются под неё на half (см. main_influence_pct).
    # NULL = влияния нет. Общий каталог products — в public, поэтому влияем
    # по article (общие товары видны из всех схем связок).
    main_cabinet_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)


class Cabinet(Base):
    """Связка «фирма × маркетплейс» = личный кабинет пользователя.

    Одна строка = один маркетплейс одной компании (company_id + marketplace).
    Данные связки живут в отдельной PG-схеме (schema), общий каталог/склад —
    в public. creds — зашифрованный Fernet-JSON ключей по api:
    {"wb": {"standard":..,"finance":..,"finance2":..}, "ozon": {"client_id":..,"api_key":..}}.
    """

    __tablename__ = "cabinets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    schema: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    marketplace: Mapped[str] = mapped_column(String(20), default="")
    creds: Mapped[str] = mapped_column(Text, default="")
    # Настройки автопилота цен (JSON) в разрезе этой связки — включаются галкой
    # «Синхронизация автопилота цен» в панели кабинетов; пусто = не заданы.
    pricing_settings: Mapped[str] = mapped_column(Text, default="")
    # Настройки импорта отправок из папок WB (JSON): root, mode, price_mode,
    # counterparty_id, sheet, skip_archive. Пусто = дефолты по code.
    warehouse_settings: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0)


class OzonBuyout(Base):
    """Выкупы Ozon (/v1/finance/products/buyout) по артикулам.

    Каждая строка отчёта — товар с количеством выкупов и ценой выкупа
    (buyout_price за единицу товара). Ключ op_key — постинг|sku.
    Даты выкупленных заказов API не отдаёт, поэтому уникальность держится
    только на постинге и SKU.
    """

    __tablename__ = "ozon_buyouts"
    __table_args__ = (
        UniqueConstraint("op_key", name="uq_ozon_buyout_op_key"),
        Index("ix_ozon_buyout_offer_id", "offer_id"),
        Index("ix_ozon_buyout_base_article", "base_article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    op_key: Mapped[str] = mapped_column(String(220), nullable=False)
    posting_number: Mapped[str] = mapped_column(String(40), default="")
    offer_id: Mapped[str] = mapped_column(String(100), default="")
    # артикул товара (база) и размер — заполняются резолвером ozon_article,
    # нужны для группировки выкупов и поиска по базовому артикулу
    base_article: Mapped[str] = mapped_column(String(100), default="")
    size: Mapped[str] = mapped_column(String(50), default="")
    name: Mapped[str] = mapped_column(String(500), default="")
    sku: Mapped[str] = mapped_column(String(40), default="")
    quantity: Mapped[int] = mapped_column(Integer, default=0)  # кол-во выкупов
    seller_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # цена продавца за шт
    buyout_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # цена выкупа за шт
    amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)  # сумма выкупа
    deduction_by_category_percent: Mapped[float] = mapped_column(Numeric(8, 3), default=0)
    vat_percent: Mapped[int] = mapped_column(Integer, default=0)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )


class PackingList(Base):
    """T-101: Упаковочный лист — манифест коммита списания остатков."""

    __tablename__ = "packing_lists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), nullable=False)
    reverted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)  # draft|committed|reverted
    stock_file: Mapped[str] = mapped_column(Text, default="", nullable=False)
    backup_file: Mapped[str] = mapped_column(Text, default="", nullable=False)
    packing_file: Mapped[str] = mapped_column(Text, default="", nullable=False)
    stock_hash_before: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    stock_hash_after: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    params_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    meta_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)

    items: Mapped[list["PackingListItem"]] = relationship(
        back_populates="packing_list", cascade="all, delete-orphan"
    )


class PackingListItem(Base):
    __tablename__ = "packing_list_items"
    __table_args__ = (
        Index("ix_packing_list_items_list", "packing_list_id"),
        Index("ix_packing_list_items_article", "article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    packing_list_id: Mapped[int] = mapped_column(
        ForeignKey("packing_lists.id", ondelete="CASCADE"), nullable=False
    )
    article: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    name: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    size: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    barcode: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    need_qty: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    available_qty: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pack_qty: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    allocation_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="", nullable=False)

    packing_list: Mapped[PackingList] = relationship(back_populates="items")


class AppSetting(Base):
    """Глобальные настройки проекта (T-80): ключ → JSON-строка.

    Сейчас используется одна строка ``project``: корни хранилищ (фото,
    аналитика на Google Drive, папка отчётов на Яндекс.Диске) и список
    ссылок. Живёт в public — это настройки всего проекта, а не связки.
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now()
    )
