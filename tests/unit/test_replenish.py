"""Тесты сервиса «Потребность в товаре» (app/services/replenish.py)."""
import io
from datetime import date, timedelta

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from app import models
from app.api._common import _REPLENISH_EXPORT, _REPLENISH_EXPORT_SIZES
from app.services.replenish import (
    WB_SORT_VELOCITY_DAYS, _sync_wish_summary, apply_rehab_stock,
    apply_size_cap, apply_sort_budget, apply_sort_plan_options, apply_wish,
    parse_wish_step, profit_factor, replenish_rows, wb_profit_factors,
    wb_sorting_plan,
)

TODAY = date(2026, 9, 20)
D0 = TODAY - timedelta(days=29)  # окно 30 дней


def _mp_id(db, code):
    return db.execute(
        select(models.Marketplace.id).where(models.Marketplace.code == code)
    ).scalar_one()


def _wb_row(op_key, article, day, qty, amount=1000.0, income=850.0,
            doc_type="Продажа"):
    return models.WbDetailRow(
        op_key=op_key, source="excel", article=article, doc_type_name=doc_type,
        sale_dt=day, quantity=qty, retail_amount=amount, for_pay=income,
    )


def _oz_row(op_key, article, day, qty=1, ret=0, income=850.0):
    return models.OzonDetailRow(
        op_key=op_key, source="api", date=day, posting_number="p" + op_key,
        offer_id=article, name="Товар " + article, sku="", barcode="",
        quantity=qty, seller_price=1000.0, amount=1000.0 * qty,
        commission_ratio=0.0, commission=-100.0, standard_fee=-50.0,
        income=income, return_qty=ret, return_total=0.0,
    )


def _card(db, code, vendor="", barcode="", size=""):
    db.add(models.MarketplaceCard(
        marketplace_id=_mp_id(db, code),
        chrt_id=f"c:{vendor}:{size}{barcode}",
        vendor_code=vendor, nm_id="", barcode=barcode, size=size,
    ))


def _stock(db, code, article, date_, qty=0, qf=0, way=0):
    db.add(models.Stock(
        marketplace_id=_mp_id(db, code), date=date_, article=article,
        warehouse="Стек", quantity=qty, quantity_full=qf, in_way=way,
    ))


# ------------------------------------------------------------------ расчёт
def test_replenish_wb_ship_and_buy(db):
    """WB продажи без возвратов: отгрузка со склада + докупка до целевого."""
    db.add(models.Product(article="WB-1", name="ВБ", net_cost=100.0, replenishable=True))
    db.add(models.CustomStock(article="WB-1", quantity=50, net_cost=100))
    _card(db, "wb", vendor="WB-1")
    db.add(_wb_row("w1", "WB-1", TODAY, qty=60, income=54000.0,
                   amount=60000.0))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    assert r["meta"]["count"] == 1
    row = r["rows"][0]
    assert row["article"] == "WB-1"
    assert row["demand"] == 2.0            # 60/30, без возвратов
    assert row["demand_wb"] == 2.0
    assert row["wb_sells"] == 60           # продано WB за окно, шт
    assert row["demand_oz"] == 0.0
    assert row["actual"] is True
    assert row["actual_mp"] == "wb"
    assert row["our_stock"] == 50
    # «Дослать»/«WB дефицит» — из плана подсортировки как PDF: скорость 180 дн
    # (60 × 2.0 коэффициента / 180 дн × 30), не из окна спроса 30 дн.
    assert row["to_sort"] == 20
    assert row["wb_def"] == 20
    assert row["ship_wb"] == 20            # покрываем плановый дефицит WB из нашего склада
    assert row["ship_oz"] == 0
    assert row["need_buy"] == 10           # 30 дн × 2/дн − (50 + 0 + 0)
    assert row["status"] == "urgent"
    assert r["meta"]["need_total"] == 10
    assert r["meta"]["ship_total"] == 20


def test_supplier_transit_reduces_buy_but_not_sort(db, monkeypatch):
    """Товар от поставщика уменьшает закупку, но не отгрузку со склада."""
    from app.services import transit

    monkeypatch.setattr(
        transit, "supplier_in_transit",
        lambda db_, as_of=None: {("WB-1", ""): 10},
    )
    db.add(models.Product(article="WB-1", name="ВБ", net_cost=100.0, replenishable=True))
    db.add(models.CustomStock(article="WB-1", quantity=50, net_cost=100))
    _card(db, "wb", vendor="WB-1")
    db.add(_wb_row("w1", "WB-1", TODAY, qty=60, income=54000.0, amount=60000.0))
    db.commit()

    row = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)["rows"][0]
    assert row["supplier_in_way"] == 10
    assert row["mp_in_way"] == 0
    assert row["need_buy"] == 0             # 30 дн × 2/дн − (50 + 10), не 10
    assert row["to_sort"] == 20             # план WB не зависит от поставщика
    assert row["ship_wb"] == 20             # отгружаем из того, что уже на складе


def test_mp_transit_reduces_wb_deficit_and_buy(db, monkeypatch):
    """Наш товар в пути на WB закрывает дефицит МП — повторно не докупаем."""
    from app.services import transit

    monkeypatch.setattr(
        transit, "marketplace_in_transit",
        lambda db_, as_of=None: {"wb": {("WB-1", ""): 20}, "ozon": {}},
    )
    db.add(models.Product(article="WB-1", name="ВБ", net_cost=100.0, replenishable=True))
    db.add(models.CustomStock(article="WB-1", quantity=50, net_cost=100))
    _card(db, "wb", vendor="WB-1")
    db.add(_wb_row("w1", "WB-1", TODAY, qty=60, income=54000.0, amount=60000.0))
    db.commit()

    row = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)["rows"][0]
    assert row["wb_mp_in_way"] == 20
    assert row["mp_in_way"] == 20
    assert row["wb_avail"] == 20            # к продаже: остаток + наши поставки в пути
    assert row["wb_def"] == 0               # дефицит уже закрыт тем, что едет
    assert row["to_sort"] == 0
    assert row["need_buy"] == 0             # 60 − (50 нашего + 20 в пути)
    assert row["ship_wb"] == 0              # повторно на WB не отгружаем


def test_mp_transit_is_separate_from_marketplace_in_way(db, monkeypatch):
    """Данные МП «в пути» и наши поставки в пути — разные слагаемые, без двойного счёта."""
    from app.services import transit

    monkeypatch.setattr(
        transit, "marketplace_in_transit",
        lambda db_, as_of=None: {"wb": {("WB-1", ""): 5}, "ozon": {}},
    )
    db.add(models.Product(article="WB-1", name="ВБ", net_cost=100.0, replenishable=True))
    _card(db, "wb", vendor="WB-1")
    _stock(db, "wb", "WB-1", TODAY, qty=0, qf=0, way=5)
    db.add(_wb_row("w1", "WB-1", TODAY, qty=60, income=54000.0, amount=60000.0))
    db.commit()

    row = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)["rows"][0]
    assert row["wb_in_way"] == 5            # данные МП
    assert row["wb_mp_in_way"] == 5         # наша поставка на МП
    assert row["mp_in_way"] == 5
    assert row["wb_avail"] == 10            # 5 + 5, а не 5 или 20
    assert row["need_buy"] == 50            # 60 − (5 + 5)


def test_replenish_ship_shows_mp_when_buy_needed(db):
    """Свой склад пуст: «Отгрузить WB» — адрес докупки, а не 0.

    Если «Купить у поставщика» > 0, товар кому-то адресован: недостающее
    уедет на маркетплейс после закупки, поэтому отгрузка не должна быть 0.
    """
    db.add(models.Product(article="WB-2", name="Ноль склада", net_cost=100.0,
                          replenishable=True))
    _card(db, "wb", vendor="WB-2")
    db.add(_wb_row("w2", "WB-2", TODAY, qty=60, income=54000.0, amount=60000.0))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    row = r["rows"][0]
    assert row["our_stock"] == 0
    assert row["need_buy"] == 60           # 30 дн × 2/дн − 0
    assert row["wb_def"] == 20             # из плана подсортировки (180 дн)
    assert row["ship_wb"] == 20            # адрес докупки, а не 0
    assert row["ship_oz"] == 0
    assert row["ship_wb"] + row["ship_oz"] > 0


def test_replenish_ship_shows_both_mps_when_buy_needed(db):
    """Спрос на обоих МП и пустые склады: обе отгрузки показывают адрес."""
    db.add(models.Product(article="PRI-1", name="Приоритет", net_cost=100.0,
                          replenishable=True))
    _card(db, "wb", vendor="PRI-1")
    _card(db, "ozon", vendor="PRI-1")
    db.add(_wb_row("p1", "PRI-1", TODAY, qty=60, income=54000.0, amount=60000.0))
    db.add(_oz_row("p2", "PRI-1", TODAY, qty=30))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    row = r["rows"][0]
    assert row["our_stock"] == 0
    assert row["need_buy"] > 0
    assert row["ship_wb"] > 0              # WB-дефицит адресован WB
    assert row["ship_oz"] > 0              # Ozon-дефицит адресован Ozon

def test_replenish_ship_when_plan_zeroes_wb_deficit(db):
    """План обнулил дефицит WB, но в окне спроса он есть — отгрузка не 0.

    План подсортировки считает по 180 дням и может дать to_sort=0 (спрос
    свежий, а на WB уже что-то лежит). Если мы докупаем (need_buy>0), товар
    кому-то адресован: закрываем оконный дефицит WB, а не оставляем 0.
    """
    db.add(models.Product(article="WB-3", name="План-ноль", net_cost=100.0,
                          replenishable=True))
    _card(db, "wb", vendor="WB-3")
    _stock(db, "wb", "WB-3", TODAY, qty=2, qf=2)
    db.add(_wb_row("w3", "WB-3", TODAY, qty=5, income=5400.0, amount=6000.0))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    row = r["rows"][0]
    assert row["our_stock"] == 0
    assert row["wb_def"] == 0              # план обнулил (180 дн и остаток на WB)
    assert row["to_sort"] == 0
    assert row["need_buy"] > 0             # докупаем: 30 дн × 5/30 − 2
    assert row["ship_wb"] > 0              # но не 0 — адрес докупки

def test_replenish_stock_nmid_resolves_to_article(db):
    """Остатки WB приходят с nmID в колонке article: сопоставляем с планом через
    карту nm_articles (nmID -> vendorCode). Иначе «наши» остатки на WB кажутся
    нулевыми (связка oo_joinco), хотя товар лежит на складе WB."""
    db.add(models.Product(article="WB-9", name="НМИД", net_cost=100.0,
                          replenishable=True))
    _card(db, "wb", vendor="WB-9")
    db.add(models.NmArticle(nm_id="111", article="WB-9"))
    db.add(_wb_row("w9", "WB-9", TODAY, qty=30, income=27000.0, amount=30000.0))
    _stock(db, "wb", "111", TODAY, qty=4, qf=5, way=1)   # article = nmID, не vendor
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    row = {x["article"]: x for x in r["rows"]}["WB-9"]
    assert row["wb_avail"] == 6            # qf 5 + way 1 (nmID найден по карте)
    assert row["wb_qty"] == 4              # quantity
    assert all(x["article"] != "111" for x in r["rows"])   # nmID не отдельной строкой


def test_replenish_nm_id_column(db):
    """Колонка «Артикул WB»: nmID из nm_articles попадает в строку артикула."""
    db.add(models.Product(article="NM-1", name="Товар", net_cost=100.0))
    _card(db, "wb", vendor="NM-1")
    db.add(models.NmArticle(nm_id="214832048", article="NM-1"))
    db.add(_wb_row("nm1", "NM-1", TODAY, qty=10, income=8500.0, amount=10000.0))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    row = {x["article"]: x for x in r["rows"]}["NM-1"]
    assert row["nm_id"] == "214832048"
    # артикул без карты nm_articles — пустая строка, а не KeyError
    db.add(models.Product(article="NM-2", name="Без nm", net_cost=100.0))
    _card(db, "wb", vendor="NM-2")
    db.add(_wb_row("nm2", "NM-2", TODAY, qty=5, income=4250.0, amount=5000.0))
    db.commit()
    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    row2 = {x["article"]: x for x in r["rows"]}["NM-2"]
    assert row2["nm_id"] == ""


def test_size_view_nm_id_column(db):
    """В размерном разрезе nmID одинаков для всех размеров артикула."""
    db.add(models.Product(article="NMS", name="Размерный", net_cost=100.0))
    _card(db, "wb", vendor="NMS", size="S")
    _card(db, "wb", vendor="NMS", size="L")
    db.add(models.NmArticle(nm_id="777", article="NMS"))
    db.add(_wb_row_size("ns", "NMS", TODAY, qty=10, tech_size="S",
                        income=8500.0, amount=10000.0))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                       view="sizes")
    assert r["rows"] and all(x["nm_id"] == "777" for x in r["rows"])


def test_api_replenish_nm_id_excel_header(db, api_client):
    """«Артикул WB» — колонка и в API-строках, и в шапке Excel-выгрузки."""
    db.add(models.Product(article="NMX", name="Товар", net_cost=100.0))
    _card(db, "wb", vendor="NMX")
    db.add(models.NmArticle(nm_id="31415926", article="NMX"))
    db.add(_wb_row("nmx", "NMX", TODAY, qty=10, income=8500.0, amount=10000.0))
    db.commit()

    resp = api_client.get("/api/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
    })
    assert resp.status_code == 200
    assert resp.json()["rows"][0]["nm_id"] == "31415926"

    xp = api_client.get("/api/export/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
    })
    assert xp.status_code == 200
    ws = load_workbook(io.BytesIO(xp.content)).active
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    assert "Артикул WB" in headers
    col = headers.index("Артикул WB") + 1
    assert str(ws.cell(2, col).value) == "31415926"

def test_replenish_returns_net_demand(db):
    """Возвраты вычтены из sells у обоих МП (нетто); в return_rate — отдельно."""
    db.add(models.Product(article="NET-1", name="Нетто", net_cost=100.0))
    _card(db, "wb", vendor="NET-1")
    _card(db, "ozon", vendor="NET-1")
    db.add(_wb_row("n1", "NET-1", TODAY, qty=100, income=85000.0,
                   amount=100000.0))
    db.add(_wb_row("n2", "NET-1", TODAY, qty=40, income=-34000.0,
                   amount=-40000.0, doc_type="Возврат"))
    db.add(_oz_row("o1", "NET-1", TODAY, qty=90, ret=30))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    row = r["rows"][0]
    assert row["demand_wb"] == 2.0          # (100 − 40)/30
    assert row["demand_oz"] == 2.0          # (90 − 30)/30
    assert row["demand"] == 4.0
    assert row["wb_sells"] == 60           # нетто WB: 100 продаж − 40 возвратов
    assert row["return_rate"] == round(70 / 190 * 100, 1)  # 70 / ((60 + 60) + 70)
    assert row["need_buy"] == 120           # 30 × 4, остатков нет нигде


def test_replenish_nostock_and_urgency_ordering(db):
    """Нет остатков нигде → nostock, идёт первым в сортировке по срочности."""
    db.add(models.Product(article="NS-1", name="Нет склада", net_cost=100.0))
    db.add(models.Product(article="OK-1", name="Норма", net_cost=50.0))
    _card(db, "wb", vendor="NS-1")
    _card(db, "ozon", vendor="OK-1")
    db.add(_wb_row("a1", "NS-1", TODAY, qty=30, income=27000.0, amount=30000.0))
    db.add(_wb_row("a2", "OK-1", TODAY, qty=30, income=27000.0, amount=30000.0))
    _stock(db, "ozon", "OK-1", TODAY, qty=40, qf=37, way=3)
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    assert r["rows"][0]["article"] == "NS-1"
    assert r["rows"][0]["status"] == "nostock"
    assert r["rows"][0]["need_buy"] == 30    # 30 дн × 1/дн
    ok = {x["article"]: x for x in r["rows"]}["OK-1"]
    assert ok["status"] == "normal"          # Ozon-склад 40 ≥ 30 дней запаса
    assert ok["oz_avail"] == 40
    assert ok["need_buy"] == 0
    assert ok["ship_oz"] == 0
    assert r["meta"]["nostock"] == 1
    assert r["meta"]["urgent"] == 0


def test_replenish_inactive_hidden_by_default(db):
    """Без карточки на WB/Ozon — неактуальный, из выдачи скрыт."""
    db.add(models.Product(article="GHOST", name="Призрак", net_cost=100.0))
    db.add(_wb_row("g1", "GHOST", TODAY, qty=60, income=54000.0, amount=60000.0))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    assert r["rows"] == []
    assert r["meta"]["inactive_total"] == 1

    r2 = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                        show_inactive=True)
    assert len(r2["rows"]) == 1
    assert r2["rows"][0]["status"] == "inactive"
    assert r2["rows"][0]["actual"] is False


def test_replenish_barcode_match_actual(db):
    """Актуальность и по баркоду карточки (артикул не совпадает)."""
    db.add(models.Product(article="BAR-1", name="По баркоду",
                          barcode="ABC123456789", net_cost=100.0))
    _card(db, "ozon", vendor="", barcode="ABC123456789")
    db.add(_oz_row("z1", "BAR-1", TODAY, qty=60))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    row = r["rows"][0]
    assert row["actual"] is True
    assert row["actual_mp"] == "ozon"
    assert row["demand_oz"] == 2.0


def test_replenish_sort_by_margin(db):
    db.add(models.Product(article="M1", name="Дорого", net_cost=100.0))
    db.add(models.Product(article="M2", name="Дёшево", net_cost=400.0))
    _card(db, "wb", vendor="M1")
    _card(db, "wb", vendor="M2")
    db.add(_wb_row("m1", "M1", TODAY, qty=30, income=60000.0, amount=60000.0))
    db.add(_wb_row("m2", "M2", TODAY, qty=30, income=60000.0, amount=60000.0))
    db.commit()

    by_margin = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                               sort="margin")
    arts = [x["article"] for x in by_margin["rows"]]
    assert arts[0] == "M1"                   # маржа/шт выше


def test_replenish_marketplace_filter_and_article_like(db):
    db.add(models.Product(article="TIE-1", name="Галстук", net_cost=100.0))
    db.add(models.Product(article="SH-9", name="Штора", net_cost=100.0))
    _card(db, "wb", vendor="TIE-1")
    _card(db, "ozon", vendor="SH-9")
    db.add(_wb_row("t1", "TIE-1", TODAY, qty=30, income=27000.0, amount=30000.0))
    db.add(_oz_row("s1", "SH-9", TODAY, qty=30))
    db.commit()

    only_oz = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                             marketplace="ozon")
    assert [x["article"] for x in only_oz["rows"]] == ["SH-9"]
    like = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                          article_like="tie")
    assert [x["article"] for x in like["rows"]] == ["TIE-1"]


def test_replenish_empty_wb_card_gets_one_to_sort(db):
    """Главная боль: пустая карточка WB без продаж в окне не должна давать 0.

    «Дослать»/«WB дефицит» из плана подсортировки (как PDF) добавляет 1 шт в
    пустой размер карточки, и «Отгрузить» покрывает её с нашего склада.
    Раньше в окне без WB-продаж дефицит был 0, хотя размер на карточке пуст.
    """
    db.add(models.Product(article="DRY-1", name="Пусто на WB", net_cost=100.0))
    db.add(models.CustomStock(article="DRY-1", quantity=5, net_cost=100))
    _card(db, "wb", vendor="DRY-1", size="42")
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    row = r["rows"][0]
    assert row["wb_sells"] == 0
    assert row["wb_avail"] == 0
    assert row["to_sort"] == 1
    assert row["wb_def"] == 1
    assert row["ship_wb"] == 1          # пол покрывается с нашего склада
    assert row["ship_oz"] == 0
    assert row["need_buy"] == 0
    assert row["status"] == "normal"


def test_replenish_to_sort_matches_sorting_plan(db):
    """«Дослать» в таблице — ровно итог плана подсортировки, что печатает PDF."""
    db.add(models.Product(article="MCH-1", name="Совпадение", net_cost=50.0))
    _card(db, "wb", vendor="MCH-1", size="42")
    db.add(_wb_row("mch1", "MCH-1", TODAY, qty=180, income=170000.0,
                   amount=180000.0))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30)
    row = r["rows"][0]
    # фильтр по уникальному артикулу — план строится по тем же данным ключей
    plan = wb_sorting_plan(
        db, TODAY, target_days=30, articles=["MCH-1"],
        profit_factor=wb_profit_factors(db, TODAY, articles=["MCH-1"]),
    )
    assert plan["MCH-1"]["total"] > 0
    assert row["to_sort"] == plan["MCH-1"]["total"]
    assert row["to_sort"] == row["wb_def"]


def test_to_sort_zero_when_wb_excluded(db):
    """Фильтр «только Ozon»: WB-плана нет, «Дослать» пусто, дефицит Ozon свой."""
    db.add(models.Product(article="OZ-ONLY", name="Только Ozon", net_cost=100.0))
    _card(db, "ozon", vendor="OZ-ONLY")
    db.add(_oz_row("zo1", "OZ-ONLY", TODAY, qty=30))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                       marketplace="ozon")
    assert len(r["rows"]) == 1
    row = r["rows"][0]
    assert row["to_sort"] == 0
    assert row["wb_def"] == 0
    assert row["oz_def"] == 30


# ------------------------------------------------------------------ размеры
def _wb_row_size(op_key, article, day, qty, tech_size="", sku="",
                 amount=1000.0, income=850.0, doc_type="Продажа"):
    return models.WbDetailRow(
        op_key=op_key, source="excel", article=article, doc_type_name=doc_type,
        sale_dt=day, quantity=qty, retail_amount=amount, for_pay=income,
        tech_size=tech_size, sku=sku,
    )


def _stock_size(db, code, article, date_, qty=0, qf=0, way=0, size="", barcode=""):
    db.add(models.Stock(
        marketplace_id=_mp_id(db, code), date=date_, article=article,
        warehouse="Стек", quantity=qty, quantity_full=qf, in_way=way,
        size=size, barcode=barcode,
    ))


def _psize(db, article, size, barcode):
    db.add(models.ProductSize(article=article, size=size, barcode=barcode))


def test_size_view_splits_by_size(db):
    """Разрез по размерам: WB-спрос, остатки и отгрузка со склада — по размеру."""
    db.add(models.Product(article="SZ", name="Свитшот", net_cost=100.0))
    _card(db, "wb", vendor="SZ", size="S")
    _card(db, "wb", vendor="SZ", size="L")
    db.add(models.CustomStock(article="SZ", quantity=100, net_cost=100))
    _psize(db, "SZ", "S", "BCODE-S")
    _psize(db, "SZ", "L", "BCODE-L")
    db.add(_wb_row_size("s1", "SZ", TODAY, qty=60, tech_size="S",
                        income=54000.0, amount=60000.0))
    db.add(_wb_row_size("s2", "SZ", TODAY, qty=30, tech_size="L",
                        income=27000.0, amount=30000.0))
    _stock_size(db, "wb", "SZ", TODAY, qty=10, qf=10, size="S", barcode="BCODE-S")
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30, view="sizes")
    assert r["meta"]["unit"] == "sizes"
    assert r["meta"]["count"] == 2
    by_size = {x["size"]: x for x in r["rows"]}
    s = by_size["S"]
    assert s["article"] == "SZ"
    assert s["barcode"] == "BCODE-S"
    assert s["wb_vel"] == 2.0
    assert s["wb_sells"] == 60
    assert s["wb_avail"] == 10
    # «Дослать»/«WB дефицит» — из плана подсортировки (180 дн, ×2 прибыльность):
    # S: 20 − остаток 10 = 10; L: 20 − 0 = 10.
    assert s["wb_def"] == 10
    assert s["to_sort"] == 10
    assert s["ship_wb"] == 10
    sz_l = by_size["L"]
    assert sz_l["barcode"] == "BCODE-L"
    assert sz_l["wb_vel"] == 1.0
    assert sz_l["wb_avail"] == 0
    assert sz_l["wb_def"] == 10
    assert sz_l["to_sort"] == 10
    assert sz_l["ship_wb"] == 10
    # плоский разрез: «у нас» — по всему артикулу на каждой строке
    assert s["our_stock"] == 100 and sz_l["our_stock"] == 100
    assert r["meta"]["ship_total"] == 20
    assert r["meta"]["need_total"] == 0  # Ozon/докупка по размерам не считаются


def test_size_view_barcode_from_wb_and_stock(db):
    """Баркод размера из отчёта WB (sku) и из остатков склада, без каталога."""
    db.add(models.Product(article="SK", name="Без каталога", net_cost=100.0))
    _card(db, "wb", vendor="SK", size="M")
    _card(db, "wb", vendor="SK", size="XL")
    db.add(_wb_row_size("k1", "SK", TODAY, qty=30, tech_size="M", sku="SKU-M",
                        income=27000.0, amount=30000.0))
    db.add(_wb_row_size("k2", "SK", TODAY, qty=30, tech_size="XL", sku="SKU-XL",
                        income=27000.0, amount=30000.0))
    _stock_size(db, "wb", "SK", TODAY, qty=5, qf=5, size="M", barcode="BAR-M")
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30, view="sizes")
    by_size = {x["size"]: x for x in r["rows"]}
    assert by_size["M"]["barcode"] == "SKU-M"   # sku отчёта имеет приоритет
    assert by_size["XL"]["barcode"] == "SKU-XL"


def test_size_view_nostock_inactive_and_filter(db):
    """nostock по размеру без остатков; неактуальные скрыты; фильтр по артикулу."""
    db.add(models.Product(article="EMPTY", name="Пусто", net_cost=100.0))
    db.add(models.Product(article="GHOST", name="Призрак", net_cost=100.0))
    _card(db, "wb", vendor="EMPTY", size="S")
    _card(db, "wb", vendor="EMPTY", size="L")
    _psize(db, "EMPTY", "S", "B-E")
    _psize(db, "EMPTY", "L", "B-E2")
    _psize(db, "GHOST", "S", "B-G")
    db.add(_wb_row_size("e1", "EMPTY", TODAY, qty=30, tech_size="S",
                        income=27000.0, amount=30000.0))
    db.add(_wb_row_size("e2", "EMPTY", TODAY, qty=30, tech_size="L",
                        income=27000.0, amount=30000.0))
    db.add(_wb_row_size("g1", "GHOST", TODAY, qty=30, tech_size="S",
                        income=27000.0, amount=30000.0))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30, view="sizes")
    # GHOST скрыт (нет карточки), его 1 размер ушёл в inactive_total
    assert r["meta"]["count"] == 2
    assert r["meta"]["inactive_total"] == 1
    assert all(x["article"] == "EMPTY" for x in r["rows"])
    by_size = {x["size"]: x for x in r["rows"]}
    assert by_size["S"]["status"] == "nostock"
    assert by_size["L"]["status"] == "nostock"
    assert r["meta"]["nostock"] == 2

    r2 = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                        view="sizes", article_like="ghost", show_inactive=True)
    assert [x["article"] for x in r2["rows"]] == ["GHOST"]
    assert r2["rows"][0]["status"] == "inactive"


def test_size_view_includes_card_sizes_without_sales_or_stock(db):
    """Размеры карточки WB без продаж и остатков видны в разрезе по умолчанию."""
    db.add(models.Product(article="ZERO", name="Нулевые", net_cost=100.0))
    _card(db, "wb", vendor="ZERO", size="S", barcode="B-S")
    _card(db, "wb", vendor="ZERO", size="L", barcode="B-L")
    db.add(_wb_row_size("z1", "ZERO", TODAY, qty=60, tech_size="S",
                        income=54000.0, amount=60000.0))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30, view="sizes")
    assert r["meta"]["count"] == 2
    by_size = {x["size"]: x for x in r["rows"]}
    assert set(by_size) == {"S", "L"}
    sz_l = by_size["L"]
    assert sz_l["wb_sells"] == 0
    assert sz_l["wb_vel"] == 0.0
    assert sz_l["wb_avail"] == 0
    assert sz_l["barcode"] == "B-L"           # баркод мёртвого размера — из карточки
    assert sz_l["status"] == "normal"

    r2 = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                        view="sizes", hide_zero_sizes=True)
    assert [x["size"] for x in r2["rows"]] == ["S"]
    assert r2["meta"]["count"] == 1


def test_size_view_floor_gives_one_to_empty_card_size(db):
    """Пустой размер карточки получает «Дослать» 1 (правило пола из PDF)."""
    db.add(models.Product(article="FLR-1", name="Пол", net_cost=100.0))
    db.add(models.CustomStock(article="FLR-1", quantity=3, net_cost=100))
    _card(db, "wb", vendor="FLR-1", size="S", barcode="B-FS")
    _card(db, "wb", vendor="FLR-1", size="L", barcode="B-FL")
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30, view="sizes")
    by_size = {x["size"]: x for x in r["rows"]}
    assert set(by_size) == {"S", "L"}
    for s in ("S", "L"):
        assert by_size[s]["wb_sells"] == 0
        assert by_size[s]["wb_avail"] == 0
        assert by_size[s]["to_sort"] == 1
        assert by_size[s]["wb_def"] == 1
        assert by_size[s]["ship_wb"] == 1   # пол обоих размеров покрыт (склад 3)


def test_size_view_transit_by_size(db, monkeypatch):
    """Транзит в размерном режиме: по своему размеру, без размазывания пустого."""
    from app.services import transit

    monkeypatch.setattr(
        transit, "supplier_in_transit",
        lambda db_, as_of=None: {("TZ", "S"): 3, ("TZ", ""): 99},
    )
    monkeypatch.setattr(
        transit, "marketplace_in_transit",
        lambda db_, as_of=None: {"wb": {("TZ", "S"): 20}, "ozon": {}},
    )
    db.add(models.Product(article="TZ", name="Транзит", net_cost=100.0))
    _card(db, "wb", vendor="TZ", size="S", barcode="B-TS")
    _card(db, "wb", vendor="TZ", size="L", barcode="B-TL")
    db.add(_wb_row_size("tz1", "TZ", TODAY, qty=60, tech_size="S",
                        income=54000.0, amount=60000.0))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30, view="sizes")
    by_size = {x["size"]: x for x in r["rows"]}
    s = by_size["S"]
    assert s["supplier_in_way"] == 3
    assert s["wb_mp_in_way"] == 20
    assert s["mp_in_way"] == 20
    assert s["wb_avail"] == 20
    assert s["to_sort"] == 0
    assert s["wb_def"] == 0
    sz_l = by_size["L"]
    # ключ с пустым размером не размазывается по всем размерам артикула
    assert sz_l["supplier_in_way"] == 0
    assert sz_l["mp_in_way"] == 0
    assert sz_l["to_sort"] == 1             # пол пустого размера остаётся
    assert r["meta"]["supplier_in_way_total"] == 3
    assert r["meta"]["mp_in_way_total"] == 20


def test_size_view_hide_zero_keeps_sizes_with_stock(db):
    """hide_zero_sizes убирает «везде 0», но держит размер с остатком на складе."""
    db.add(models.Product(article="STK", name="С остатком", net_cost=100.0))
    _card(db, "wb", vendor="STK", size="42")
    _card(db, "wb", vendor="STK", size="44")
    _stock_size(db, "wb", "STK", TODAY, qty=5, qf=5, size="44", barcode="B-44")
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                       view="sizes", hide_zero_sizes=True)
    assert [x["size"] for x in r["rows"]] == ["44"]
    assert r["meta"]["count"] == 1


def test_size_view_hide_zero_keeps_size_with_ozon_stock(db):
    """Остаток Ozon тоже держит размер «живым» (проверка по всем кодам)."""
    db.add(models.Product(article="OZS", name="Озон-остаток", net_cost=100.0))
    _card(db, "wb", vendor="OZS", size="42")
    _stock_size(db, "ozon", "OZS", TODAY, qty=5, qf=5, size="42", barcode="B-42")
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                       view="sizes", hide_zero_sizes=True)
    assert [x["size"] for x in r["rows"]] == ["42"]


def test_api_replenish_size_view(db, api_client):
    db.add(models.Product(article="SZ", name="Свитшот", net_cost=100.0))
    _card(db, "wb", vendor="SZ", size="S")
    _card(db, "wb", vendor="SZ", size="L")
    _psize(db, "SZ", "S", "BCODE-S")
    _psize(db, "SZ", "L", "BCODE-L")
    db.add(_wb_row_size("s1", "SZ", TODAY, qty=60, tech_size="S",
                        income=54000.0, amount=60000.0))
    db.add(_wb_row_size("s2", "SZ", TODAY, qty=30, tech_size="L",
                        income=27000.0, amount=30000.0))
    _stock_size(db, "wb", "SZ", TODAY, qty=10, qf=10, size="S", barcode="BCODE-S")
    db.commit()

    resp = api_client.get("/api/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "target_days": 30, "window_days": 30, "view": "sizes",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["meta"]["unit"] == "sizes"
    sizes = [x["size"] for x in data["rows"]]
    assert sizes == ["L", "S"]           # L без остатка — первым по срочности
    assert data["rows"][0]["barcode"] == "BCODE-L"

    xp = api_client.get("/api/export/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(), "view": "sizes",
    })
    assert xp.status_code == 200
    assert xp.content.startswith(b"PK")


def test_api_replenish_size_view_hide_zero_sizes(db, api_client):
    """hide_zero_sizes в API: таблица и Excel-выгрузка следуют фильтру."""
    db.add(models.Product(article="SZ", name="Свитшот", net_cost=100.0))
    _card(db, "wb", vendor="SZ", size="S", barcode="B-S")
    _card(db, "wb", vendor="SZ", size="L", barcode="B-L")
    db.add(_wb_row_size("s1", "SZ", TODAY, qty=60, tech_size="S",
                        income=54000.0, amount=60000.0))
    db.commit()

    all_ = api_client.get("/api/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "target_days": 30, "window_days": 30, "view": "sizes",
    })
    assert all_.status_code == 200
    assert {x["size"] for x in all_.json()["rows"]} == {"S", "L"}

    filt = api_client.get("/api/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "target_days": 30, "window_days": 30, "view": "sizes",
        "hide_zero_sizes": 1,
    })
    assert filt.status_code == 200
    assert [x["size"] for x in filt.json()["rows"]] == ["S"]

    xp = api_client.get("/api/export/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "view": "sizes", "hide_zero_sizes": 1,
    })
    assert xp.status_code == 200
    ws = load_workbook(io.BytesIO(xp.content)).active
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    col = headers.index("Размер") + 1          # позиция может меняться
    sizes_in_excel = [ws.cell(row, col).value for row in range(2, ws.max_row + 1)]
    assert sizes_in_excel == ["S"]       # мёртвый L не добрался до выгрузки


# ------------------------------------------------------------------ API
def test_api_replenish(db, api_client):
    db.add(models.Product(article="WB-1", name="ВБ", net_cost=100.0))
    db.add(models.CustomStock(article="WB-1", quantity=50, net_cost=100))
    _card(db, "wb", vendor="WB-1")
    db.add(_wb_row("w1", "WB-1", TODAY, qty=60, income=54000.0, amount=60000.0))
    db.commit()

    resp = api_client.get("/api/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "target_days": 30, "window_days": 30,
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["date_from"] == D0.isoformat()
    assert data["rows"][0]["article"] == "WB-1"
    assert data["rows"][0]["need_buy"] == 10
    assert data["meta"]["count"] == 1


def test_api_replenish_article_like_or_and(db, api_client):
    """T-111: фильтр артикула понимает «or»/«или», пробел — «И»."""
    for art in ("SK004A-N30", "SK035-MUTON", "SK-IZABELLA2-N30-COLDWHITE",
                "SH030-PERO", "XX-PERO"):
        db.add(models.Product(article=art, name=art, net_cost=100.0))
        db.add(models.CustomStock(article=art, quantity=10, net_cost=100))
        _card(db, "wb", vendor=art)
        db.add(_wb_row("w-" + art, art, TODAY, qty=10,
                       income=9000.0, amount=10000.0))
    db.commit()

    resp = api_client.get("/api/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "target_days": 30, "window_days": 30,
        "article_like": "^SK or ^SH * MUTON$ or N30$ or PERO",
    })
    assert resp.status_code == 200
    arts = {r["article"] for r in resp.json()["rows"]}
    assert arts == {"SK004A-N30", "SK035-MUTON", "SH030-PERO"}


def test_api_replenish_export(db, api_client):
    db.add(models.Product(article="WB-1", name="ВБ", net_cost=100.0))
    db.add(models.CustomStock(article="WB-1", quantity=50, net_cost=100))
    _card(db, "wb", vendor="WB-1")
    db.add(_wb_row("w1", "WB-1", TODAY, qty=60, income=54000.0, amount=60000.0))
    db.commit()

    resp = api_client.get("/api/export/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
    })
    assert resp.status_code == 200
    assert resp.content.startswith(b"PK")
    assert resp.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


def test_api_replenish_transit_fields_and_excel(db, api_client, monkeypatch):
    """Новые поля «в пути» есть в API и в Excel-выгрузке (с подписями)."""
    from app.services import transit

    monkeypatch.setattr(
        transit, "supplier_in_transit",
        lambda db_, as_of=None: {("TXP", ""): 4},
    )
    monkeypatch.setattr(
        transit, "marketplace_in_transit",
        lambda db_, as_of=None: {"wb": {("TXP", ""): 6}, "ozon": {}},
    )
    db.add(models.Product(article="TXP", name="Транзит", net_cost=100.0))
    db.add(models.CustomStock(article="TXP", quantity=50, net_cost=100))
    _card(db, "wb", vendor="TXP")
    db.add(_wb_row("tx1", "TXP", TODAY, qty=60, income=54000.0, amount=60000.0))
    db.commit()

    resp = api_client.get("/api/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "target_days": 30, "window_days": 30,
    })
    assert resp.status_code == 200
    row = resp.json()["rows"][0]
    assert row["supplier_in_way"] == 4
    assert row["mp_in_way"] == 6
    assert row["wb_mp_in_way"] == 6
    assert row["oz_mp_in_way"] == 0
    meta = resp.json()["meta"]
    assert meta["supplier_in_way_total"] == 4
    assert meta["mp_in_way_total"] == 6

    xp = api_client.get("/api/export/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
    })
    assert xp.status_code == 200
    ws = load_workbook(io.BytesIO(xp.content)).active
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    assert "В пути от поставщиков" in headers
    assert "В пути на маркетплейсы" in headers
    col = headers.index("В пути от поставщиков") + 1
    assert ws.cell(2, col).value == 4
    col = headers.index("В пути на маркетплейсы") + 1
    assert ws.cell(2, col).value == 6


def test_api_replenish_to_sort_column(db, api_client):
    """«Дослать» приходит в таблицу и колонкой уходит в Excel-выгрузку."""
    db.add(models.Product(article="EXP-1", name="Выгрузка", net_cost=100.0))
    _card(db, "wb", vendor="EXP-1", size="42")
    db.add(models.CustomStock(article="EXP-1", quantity=2, net_cost=100))
    db.commit()

    resp = api_client.get("/api/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "target_days": 30, "window_days": 30,
    })
    assert resp.status_code == 200
    row = resp.json()["rows"][0]
    assert row["to_sort"] == 1
    assert row["wb_def"] == 1

    xp = api_client.get("/api/export/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
    })
    assert xp.status_code == 200
    ws = load_workbook(io.BytesIO(xp.content)).active
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    assert "Дослать" in headers


# ------------------------------------------------- план подсортировки на WB
def _card_size(db, code, vendor, size, barcode=""):
    db.add(models.MarketplaceCard(
        marketplace_id=_mp_id(db, code), chrt_id=f"c:{vendor}:{size}",
        vendor_code=vendor, nm_id="", barcode=barcode, size=size,
    ))


def _wb_size_row(op_key, article, size, day, qty, doc_type="Продажа"):
    return models.WbDetailRow(
        op_key=op_key, source="excel", article=article, doc_type_name=doc_type,
        sale_dt=day, quantity=qty, retail_amount=1000.0, for_pay=850.0,
        tech_size=size, sku="",
    )


def _plan_size(plan, article, size):
    items = {s["size"]: s for s in plan[article]["sizes"]}
    return items[size]


def test_plan_lists_every_card_size_even_without_sales(db):
    """Главная боль: размеры без продаж в окне тоже должны попасть в план.

    Здесь ``min_size_stock=0``, чтобы проверить именно попадание размера в
    список — правило «1 шт в пустой размер» разбирается отдельно.
    """
    _card_size(db, "wb", "PLAN-1", "42", "111")
    _card_size(db, "wb", "PLAN-1", "44", "222")
    _card_size(db, "wb", "PLAN-1", "46", "333")
    db.add(_wb_size_row("p1", "PLAN-1", "42", TODAY, qty=180))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30, min_size_stock=0)
    assert [s["size"] for s in plan["PLAN-1"]["sizes"]] == ["42", "44", "46"]
    assert _plan_size(plan, "PLAN-1", "42")["to_sort"] > 0
    # у 44 и 46 продаж нет вообще — остаются в плане, но добавлять нечего
    assert _plan_size(plan, "PLAN-1", "44")["to_sort"] == 0
    assert _plan_size(plan, "PLAN-1", "46")["to_sort"] == 0
    assert _plan_size(plan, "PLAN-1", "42")["barcode"] == "111"


def test_plan_velocity_spans_long_window(db):
    """Продажа 60 дней назад обязана учитываться: окно скорости — 180 дней."""
    _card_size(db, "wb", "PLAN-2", "42")
    db.add(_wb_size_row("p2", "PLAN-2", "42", TODAY - timedelta(days=59), qty=180))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30)
    s = _plan_size(plan, "PLAN-2", "42")
    assert s["net"] == 180
    assert s["vel"] == pytest.approx(1.0, abs=0.01)
    assert s["to_sort"] == 30                    # 30 дн × 1 шт/дн


def test_plan_ignores_sales_older_than_velocity_window(db):
    _card_size(db, "wb", "PLAN-3", "42")
    db.add(_wb_size_row("p3", "PLAN-3", "42",
                        TODAY - timedelta(days=WB_SORT_VELOCITY_DAYS + 10), qty=500))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30, min_size_stock=0)
    assert _plan_size(plan, "PLAN-3", "42")["to_sort"] == 0


def test_plan_subtracts_marketplace_stock_and_in_way(db):
    """Остаток WB и наш товар в пути уменьшают подсортировку."""
    _card_size(db, "wb", "PLAN-4", "42")
    db.add(_wb_size_row("p4", "PLAN-4", "42", TODAY, qty=180))
    db.add(models.Stock(
        marketplace_id=_mp_id(db, "wb"), date=TODAY, article="PLAN-4", size="42",
        warehouse="Стек", quantity=0, quantity_full=5, in_way=4,
    ))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30)
    s = _plan_size(plan, "PLAN-4", "42")
    assert s["avail"] == 9                        # 5 на складе WB + 4 в пути
    assert s["to_sort"] == 21                     # 30 − 9


def test_plan_never_negative_on_returns_only_size(db):
    """Возвраты могут дать отрицательное нетто — план всё равно не отрицательный."""
    _card_size(db, "wb", "PLAN-5", "42")
    # возврат в WB приходит положительным количеством и вычитается из нетто
    db.add(_wb_size_row("p5", "PLAN-5", "42", TODAY, qty=1, doc_type="Возврат"))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30, min_size_stock=0)
    s = _plan_size(plan, "PLAN-5", "42")
    assert s["net"] == 0 or s["net"] >= 0
    assert s["to_sort"] == 0
    assert plan["PLAN-5"]["total"] >= 0


def test_plan_total_is_sum_and_filtered_by_articles(db):
    _card_size(db, "wb", "PLAN-6", "42")
    _card_size(db, "wb", "PLAN-7", "42")
    db.add(_wb_size_row("p6", "PLAN-6", "42", TODAY, qty=180))
    db.add(_wb_size_row("p7", "PLAN-7", "42", TODAY, qty=90))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30, articles=["PLAN-6"])
    assert set(plan) == {"PLAN-6"}
    assert plan["PLAN-6"]["total"] == sum(
        s["to_sort"] for s in plan["PLAN-6"]["sizes"])


def test_plan_keeps_sold_size_missing_from_card(db):
    """Размер вне карточек не теряем: он приносил продажи, значит важен."""
    db.add(_wb_size_row("p8", "PLAN-8", "42", TODAY, qty=180))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30)
    assert _plan_size(plan, "PLAN-8", "42")["to_sort"] == 30


def test_plan_sizes_are_sorted_naturally(db):
    """9 должно идти раньше 10, а не после."""
    for sz in ("10", "9", "42", "2XL"):
        _card_size(db, "wb", "PLAN-9", sz)
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30)
    got = [s["size"] for s in plan["PLAN-9"]["sizes"]]
    assert got == ["2XL", "9", "10", "42"]


def test_plan_ignores_ozon_cards(db):
    """Пока считаем только WB — карточки Ozon не должны попадать в план."""
    _card_size(db, "ozon", "PLAN-10", "42")
    db.add(_wb_size_row("p9", "PLAN-10", "42", TODAY, qty=180))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30, articles=["PLAN-10"])
    sizes = plan["PLAN-10"]["sizes"]
    assert [s["size"] for s in sizes] == ["42"]   # только из продаж WB
    assert _plan_size(plan, "PLAN-10", "42")["to_sort"] == 30


# ------------------------------------------- правило «пустой размер не пустой»
def test_plan_keeps_one_piece_in_empty_size(db):
    """Размер в карточке, пустой на WB и без продаж, получает 1 штуку."""
    _card_size(db, "wb", "EMPTY-1", "42")
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30)
    assert _plan_size(plan, "EMPTY-1", "42")["to_sort"] == 1


def test_plan_does_not_touch_size_that_already_has_stock(db):
    """Если размер уже лежит на WB — добавлять ничего не нужно."""
    _card_size(db, "wb", "EMPTY-2", "42")
    db.add(models.Stock(
        marketplace_id=_mp_id(db, "wb"), date=TODAY, article="EMPTY-2", size="42",
        warehouse="Стек", quantity=0, quantity_full=3, in_way=0,
    ))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30)
    assert _plan_size(plan, "EMPTY-2", "42")["to_sort"] == 0


def test_plan_floor_can_be_switched_off(db):
    _card_size(db, "wb", "EMPTY-3", "42")
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30, min_size_stock=0)
    assert _plan_size(plan, "EMPTY-3", "42")["to_sort"] == 0


def test_plan_floor_does_not_override_demand(db):
    """Правило не должно урезать реальный дефицит."""
    _card_size(db, "wb", "EMPTY-4", "42")
    db.add(_wb_size_row("f4", "EMPTY-4", "42", TODAY, qty=900))  # 5 шт/дн
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30)
    assert _plan_size(plan, "EMPTY-4", "42")["to_sort"] == 150


def test_plan_total_counts_floor_across_sizes(db):
    for sz in ("42", "44", "46"):
        _card_size(db, "wb", "EMPTY-5", sz)
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30)
    assert plan["EMPTY-5"]["total"] == 3


def test_plan_all_time_window_uses_whole_history(db):
    """Окно «всё время»: продажа 3-летней давности должна попасть в скорость."""
    _card_size(db, "wb", "ALL-1", "42")
    db.add(_wb_size_row("a1", "ALL-1", "42", TODAY - timedelta(days=900), qty=900))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30, velocity_days=0)
    s = _plan_size(plan, "ALL-1", "42")
    assert s["net"] == 900
    assert s["vel"] > 0.0, "скорость не должна обнуляться на всём окне"
    assert s["to_sort"] > 1


def test_plan_365_window_ignores_older_sales(db):
    _card_size(db, "wb", "ALL-2", "42")
    db.add(_wb_size_row("a2", "ALL-2", "42", TODAY - timedelta(days=400), qty=900))
    db.add(_wb_size_row("a3", "ALL-2", "44", TODAY - timedelta(days=10), qty=360))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30, velocity_days=365)
    assert _plan_size(plan, "ALL-2", "42")["to_sort"] == 1   # забытая продажа → пол
    assert _plan_size(plan, "ALL-2", "44")["to_sort"] > 1   # свежая продажа учтена


# ------------------------------------------- покрытие и коэффициент прибыльности
def test_profit_factor_is_smooth_and_capped():
    """Плавная шкала: ≤0 → не подсортировываем, 15% → ×1.0, 30%+ → ×2.0."""
    assert profit_factor(None) == 0.0
    assert profit_factor(-12.0) == 0.0
    assert profit_factor(0.0) == 0.0
    assert profit_factor(7.5) == pytest.approx(0.5)
    assert profit_factor(15.0) == pytest.approx(1.0)
    assert profit_factor(30.0) == pytest.approx(2.0)
    assert profit_factor(90.0) == pytest.approx(2.0)


def test_plan_coverage_days_replaces_target_days(db):
    """Покрытие period/4 вместо «Запаса»: покрытие — шаг умножения скорости."""
    _card_size(db, "wb", "COV-1", "42")
    db.add(_wb_size_row("c1", "COV-1", "42", TODAY, qty=180))  # 1 шт/дн
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30, coverage_days=7.5,
                           min_size_stock=0)
    assert _plan_size(plan, "COV-1", "42")["to_sort"] == 8      # ceil(7.5 × 1.0)


def test_plan_factor_multiplies_target(db):
    """Коэффициент ×1.0 — нейтральный, ×2.0 удваивает подсорт."""
    _card_size(db, "wb", "FCT-1", "42")
    db.add(_wb_size_row("f1", "FCT-1", "42", TODAY, qty=180))
    db.commit()

    one = wb_sorting_plan(db, TODAY, target_days=30, coverage_days=10,
                          profit_factor={"FCT-1": 1.0}, min_size_stock=0)
    two = wb_sorting_plan(db, TODAY, target_days=30, coverage_days=10,
                          profit_factor={"FCT-1": 2.0}, min_size_stock=0)
    assert _plan_size(one, "FCT-1", "42")["to_sort"] == 10
    assert _plan_size(two, "FCT-1", "42")["to_sort"] == 20


def test_plan_loss_making_article_gets_nothing(db):
    """Убыточный товар не подсортировывается совсем — даже пустой размер."""
    _card_size(db, "wb", "LOSS-1", "42")
    db.add(_wb_size_row("l1", "LOSS-1", "42", TODAY, qty=180))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30, coverage_days=7.5,
                           profit_factor={"LOSS-1": 0.0})
    assert _plan_size(plan, "LOSS-1", "42")["to_sort"] == 0
    assert plan["LOSS-1"]["total"] == 0
    assert plan["LOSS-1"]["factor"] == 0.0


def test_plan_loss_making_article_keeps_nothing_even_with_floor(db):
    """Правило пола не должно resurrect-ить убыточный товар."""
    _card_size(db, "wb", "LOSS-2", "42")
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30,
                           profit_factor={"LOSS-2": 0.0})
    assert _plan_size(plan, "LOSS-2", "42")["to_sort"] == 0


def test_plan_factor_only_present_in_profit_mode(db):
    """Ключ factor — признак включённого режима прибыльности (его читает PDF)."""
    _card_size(db, "wb", "MODE-1", "42")
    db.commit()

    off = wb_sorting_plan(db, TODAY, target_days=30)
    on = wb_sorting_plan(db, TODAY, target_days=30, profit_factor={"MODE-1": 1.2})
    assert "factor" not in off["MODE-1"]
    assert "factor" not in _plan_size(off, "MODE-1", "42")
    assert on["MODE-1"]["factor"] == pytest.approx(1.2)
    assert _plan_size(on, "MODE-1", "42")["factor"] == pytest.approx(1.2)


def test_plan_unknown_article_keeps_default_factor(db):
    """Артикул без маржи (нет продаж) — нейтральный коэффициент и правило пола."""
    _card_size(db, "wb", "MODE-2", "42")
    db.commit()

    plan = wb_sorting_plan(db, TODAY, target_days=30,
                           profit_factor={"OTHER": 0.0})
    assert _plan_size(plan, "MODE-2", "42")["to_sort"] == 1


def test_plan_empty_article_list_returns_empty_plan(db):
    """articles=[] — это «ничего не брать», а не «взять всё»."""
    _card_size(db, "wb", "EMPTY-LIST", "42")
    db.add(_wb_size_row("e1", "EMPTY-LIST", "42", TODAY, qty=180))
    db.commit()

    assert wb_sorting_plan(db, TODAY, target_days=30, articles=[]) == {}


def test_wb_profit_factors_uses_margin_pct(db):
    """Коэффициенты берутся из маржи по детализации, окно ограничено годом."""
    _card_size(db, "wb", "PF-1", "42")
    _card_size(db, "wb", "PF-2", "42")
    _card_size(db, "wb", "PF-3", "42")
    # без Product net_cost подставляется settings.default_net_cost и PF-1
    # выходит убыточным — поэтому себестоимость задаём явно
    db.add(models.Product(article="PF-1", name="Прибыльный", net_cost=50.0,
                          replenishable=True))
    db.add(models.Product(article="PF-3", name="Убыточный", net_cost=900.0,
                          replenishable=True))
    # PF-1: маржа сильно выше себестоимости -> высокий процент
    db.add(_wb_size_row("pf1", "PF-1", "42", TODAY, qty=10))
    db.add(_wb_size_row("pf1b", "PF-1", "42", TODAY, qty=10))
    # PF-2: продажа 400 дней назад — за год её не видно, коэффициента не будет
    db.add(_wb_size_row("pf2", "PF-2", "42", TODAY - timedelta(days=400), qty=10))
    # PF-3: цена реализации ниже себестоимости -> убыток
    db.add(models.WbDetailRow(
        op_key="pf3", source="excel", article="PF-3", doc_type_name="Продажа",
        sale_dt=TODAY, quantity=10, retail_amount=1000.0, for_pay=850.0,
        tech_size="42", sku="",
    ))
    db.commit()

    factors = wb_profit_factors(db, TODAY, velocity_days=0)
    assert "PF-3" in factors and factors["PF-3"] == 0.0   # убыток -> не подсортируем
    assert factors["PF-1"] > 0.0                          # прибыльный -> подсортируем
    assert factors.get("PF-2") is None                    # нет продаж за год


def test_wb_profit_factors_respects_article_filter(db):
    _card_size(db, "wb", "PFF-1", "42")
    _card_size(db, "wb", "PFF-2", "42")
    for a in ("PFF-1", "PFF-2"):
        db.add(_wb_size_row(f"pff{a}", a, "42", TODAY, qty=10))
    db.commit()

    factors = wb_profit_factors(db, TODAY, articles=["PFF-1"])
    assert set(factors) == {"PFF-1"}


# — PDF из Excel: бюджет «Итого дослать» из колонки «WB дефицит» ———————
# Разрез «по размерам» файла в PDF не участвует: бюджет по артикулу
# распределяется по размерам, чтобы карточка не противоречила файлу.

def _budget_plan():
    """План-заглушка: два продающихся размера и один мёртвый (vel=0)."""
    sizes = [
        {"size": "M", "to_sort": 10, "vel": 5.0},
        {"size": "L", "to_sort": 4, "vel": 0.0},
        {"size": "S", "to_sort": 6, "vel": 2.5},
    ]
    return {"BUD-1": {"article": "BUD-1", "sizes": sizes,
                      "total": sum(s["to_sort"] for s in sizes)}}


def _to_sorts(plan, art="BUD-1"):
    return [s["to_sort"] for s in plan[art]["sizes"]]


def test_sort_budget_unknown_article_keeps_plan():
    plan = _budget_plan()
    before = _to_sorts(plan)
    apply_sort_budget(plan, {"OTHER": 3})
    assert _to_sorts(plan) == before
    assert plan["BUD-1"]["total"] == 20


def test_sort_budget_equal_total_is_noop():
    plan = _budget_plan()
    apply_sort_budget(plan, {"BUD-1": 20})
    assert _to_sorts(plan) == [10, 4, 6]
    assert plan["BUD-1"]["total"] == 20


def test_sort_budget_cut_fills_best_sellers_first():
    """Меньший бюджет: сначала продающиеся размеры, мёртвый — последним."""
    plan = _budget_plan()
    apply_sort_budget(plan, {"BUD-1": 8})
    # приоритет M (vel 5) -> S (vel 2.5) -> L (vel 0): M берёт min(10, 8)
    assert _to_sorts(plan) == [8, 0, 0]
    assert plan["BUD-1"]["total"] == 8


def test_sort_budget_cut_stops_when_exhausted():
    plan = _budget_plan()
    apply_sort_budget(plan, {"BUD-1": 13})
    # M: 10 (vel 5), затем S: 3 из 6 (vel 2.5), L: 0
    assert _to_sorts(plan) == [10, 0, 3]
    assert plan["BUD-1"]["total"] == 13


def test_sort_budget_increase_goes_to_selling_sizes():
    """Больший бюджет: докидка только продающимся размерам."""
    plan = _budget_plan()
    apply_sort_budget(plan, {"BUD-1": 25})
    # база 20 + 5 сверху: live = [M, S] по кругу -> M+3, S+2, L без изменений
    assert _to_sorts(plan) == [13, 4, 8]
    assert plan["BUD-1"]["total"] == 25


def test_sort_budget_zero_zeroes_everything():
    plan = _budget_plan()
    apply_sort_budget(plan, {"BUD-1": 0})
    assert _to_sorts(plan) == [0, 0, 0]
    assert plan["BUD-1"]["total"] == 0


def test_sort_budget_negative_is_clamped_to_zero():
    plan = _budget_plan()
    apply_sort_budget(plan, {"BUD-1": -7})
    assert plan["BUD-1"]["total"] == 0
    assert _to_sorts(plan) == [0, 0, 0]


def test_sort_budget_total_always_equals_sum_of_sizes():
    for budget in (1, 7, 19, 20, 21, 54):
        plan = _budget_plan()
        apply_sort_budget(plan, {"BUD-1": budget})
        sizes = plan["BUD-1"]["sizes"]
        assert sum(s["to_sort"] for s in sizes) == budget, budget
        assert plan["BUD-1"]["total"] == budget, budget
        assert all(s["to_sort"] >= 0 for s in sizes), budget


def test_sort_budget_applied_to_real_plan(db):
    """Бюджет поверх настоящего плана: итог равен «WB дефицит» из файла."""
    _card_size(db, "wb", "BUDR-1", "42")
    _card_size(db, "wb", "BUDR-1", "43")
    db.add(_wb_size_row("budr142", "BUDR-1", "42", TODAY, qty=30))
    db.add(_wb_size_row("budr143", "BUDR-1", "43", TODAY, qty=10))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, articles=["BUDR-1"])
    natural = plan["BUDR-1"]["total"]
    assert natural > 1

    apply_sort_budget(plan, {"BUDR-1": 1})
    assert plan["BUDR-1"]["total"] == 1
    assert sum(s["to_sort"] for s in plan["BUDR-1"]["sizes"]) == 1
    # выдали продающемуся размеру (42 продавался активнее)
    assert max(plan["BUDR-1"]["sizes"], key=lambda s: s["to_sort"])["size"] == "42"


# — «Пожелание»: ручной объём N шт + шаг размера ————————————————————————

def _wish_plan():
    """План-заглушка: два артикула по четыре размера-«лесенки».

    Индекс размера в списке — позиция в лесенке (0 — самый мелкий). У всех
    размеров план «дослать» = 5. Рейтинг выгоды = маржа × скорость, поэтому
    W-A (маржа 200) стоит выше W-B (маржа 100).
    """
    def entry(art, speeds):
        sizes = [{"size": s, "to_sort": base, "vel": vel}
                 for s, base, vel in speeds]
        return {"article": art, "sizes": sizes,
                "total": sum(s["to_sort"] for s in sizes)}
    return {
        "W-A": entry("W-A", [("A0", 5, 10.0), ("A1", 5, 8.0),
                             ("A2", 5, 6.0), ("A3", 5, 4.0)]),
        "W-B": entry("W-B", [("B0", 5, 5.0), ("B1", 5, 4.0),
                             ("B2", 5, 3.0), ("B3", 5, 2.0)]),
    }


_WISH_MARGIN = {"W-A": 200.0, "W-B": 100.0}


def _wish_sizes(plan, art):
    return [s["to_sort"] for s in plan[art]["sizes"]]


def test_parse_wish_step_valid():
    assert parse_wish_step("2") == (2, 2)
    assert parse_wish_step("2-4") == (2, 4)
    assert parse_wish_step(" 3 ") == (3, 3)
    assert parse_wish_step("") == (1, 1)
    assert parse_wish_step(None) == (1, 1)


@pytest.mark.parametrize("bad", ["0", "-1", "4-2", "a", "2-4-6", "2-", "x-y"])
def test_parse_wish_step_invalid(bad):
    with pytest.raises(ValueError):
        parse_wish_step(bad)


def test_wish_zero_total_is_noop():
    plan = _wish_plan()
    before = _wish_sizes(plan, "W-A")
    summary = apply_wish(plan, 0, "", _WISH_MARGIN)
    assert summary["reason"] == "off"
    assert _wish_sizes(plan, "W-A") == before


def test_wish_empty_plan():
    summary = apply_wish({}, 5, "", {})
    assert summary["reason"] == "empty"


def test_wish_total_scales_without_step():
    """Инвариант: итог по всем размерам всегда равен пожеланию N."""
    for total in (1, 7, 40, 41, 999):
        plan = _wish_plan()
        summary = apply_wish(plan, total, "", _WISH_MARGIN)
        sizes = [s for e in plan.values() for s in e["sizes"]]
        assert sum(s["to_sort"] for s in sizes) == total, total
        assert summary["placed"] + summary["short"] == total
        assert summary["step"] == "1"
        for e in plan.values():
            assert e["total"] == sum(s["to_sort"] for s in e["sizes"])


def test_wish_circles_by_rank_when_total_le_base():
    """N не больше плана: раздача кругами по рейтингу выгоды."""
    plan = _wish_plan()
    apply_wish(plan, 6, "", _WISH_MARGIN)
    # ранг: A0,A1,A2,A3,B0,B1,B2,B3 -> по кругу +1 первым шести
    assert _wish_sizes(plan, "W-A") == [1, 1, 1, 1]
    assert _wish_sizes(plan, "W-B") == [1, 1, 0, 0]
    assert plan["W-A"]["total"] == 4
    assert plan["W-B"]["total"] == 2


def test_wish_grow_above_plan_goes_to_live():
    """N больше плана: все получают план, остаток — живым по кругу."""
    plan = _wish_plan()
    apply_wish(plan, 45, "", _WISH_MARGIN)
    assert _wish_sizes(plan, "W-A") == [6, 6, 6, 6]
    assert _wish_sizes(plan, "W-B") == [6, 5, 5, 5]


def test_wish_step_two_uses_even_positions():
    plan = _wish_plan()
    apply_wish(plan, 4, "2", _WISH_MARGIN)
    # шаг 2: участвуют только позиции 0 и 2 (самый мелкий и через один)
    assert _wish_sizes(plan, "W-A") == [1, 0, 1, 0]
    assert _wish_sizes(plan, "W-B") == [1, 0, 1, 0]


def test_wish_step_range_halves():
    plan = _wish_plan()
    apply_wish(plan, 40, "2-4", _WISH_MARGIN)
    a, b = _wish_sizes(plan, "W-A"), _wish_sizes(plan, "W-B")
    # первая половина рейтинга (A0,A1,A2,A3) — шаг 2: позиции 0,2
    # вторая половина (B0..B3) — шаг 4: только позиция 0
    assert a[1] == a[3] == 0
    assert b[1] == b[2] == b[3] == 0
    assert a[0] >= a[2] >= b[0] > 0
    assert sum(a) + sum(b) == 40


def test_wish_clamped_when_no_live_sizes():
    """Живых размеров нет — остаток разместить некуда, short > 0."""
    plan = {"W-C": {"article": "W-C", "total": 4, "sizes": [
        {"size": "C0", "to_sort": 2, "vel": 0.0},
        {"size": "C1", "to_sort": 2, "vel": 0.0},
    ]}}
    summary = apply_wish(plan, 10, "", {"W-C": 50.0})
    assert summary["placed"] == 4
    assert summary["short"] == 6
    assert sum(s["to_sort"] for s in plan["W-C"]["sizes"]) == 4


def test_wish_excludes_unprofitable_article():
    plan = {
        "GOOD": {"article": "GOOD", "factor": 1.5, "total": 3,
                 "sizes": [{"size": "g0", "to_sort": 3, "vel": 5.0}]},
        "BAD": {"article": "BAD", "factor": 0, "total": 7,
                "sizes": [{"size": "b0", "to_sort": 7, "vel": 5.0}]},
    }
    apply_wish(plan, 2, "", {"GOOD": 10.0, "BAD": 9999.0})
    assert plan["GOOD"]["total"] == 2
    assert plan["BAD"]["total"] == 0


def test_wish_no_eligible_leaves_plan_untouched():
    """Все артикулы убыточны — пожелание не применяем, таблицу не обнуляем."""
    plan = {"BAD": {"article": "BAD", "factor": 0, "total": 5,
                    "sizes": [{"size": "b0", "to_sort": 5, "vel": 3.0}]}}
    summary = apply_wish(plan, 4, "", {"BAD": 10.0})
    assert summary["reason"] == "no_eligible"
    assert summary["short"] == 4
    assert plan["BAD"]["total"] == 5
    assert plan["BAD"]["sizes"][0]["to_sort"] == 5


def test_wish_applied_to_real_plan(db):
    _card_size(db, "wb", "WISH-1", "42")
    _card_size(db, "wb", "WISH-1", "44")
    _card_size(db, "wb", "WISH-1", "46")
    db.add(_wb_size_row("wish42", "WISH-1", "42", TODAY, qty=300))
    db.add(_wb_size_row("wish44", "WISH-1", "44", TODAY, qty=200))
    db.add(_wb_size_row("wish46", "WISH-1", "46", TODAY, qty=100))
    db.commit()

    plan = wb_sorting_plan(db, TODAY, articles=["WISH-1"], target_days=30)
    apply_wish(plan, 5, "", {"WISH-1": 100.0})
    sizes = plan["WISH-1"]["sizes"]
    assert sum(s["to_sort"] for s in sizes) == 5
    assert plan["WISH-1"]["total"] == 5


def test_replenish_rows_wish_sets_meta_and_total(db):
    db.add(models.Product(article="WROWS", name="Товар", net_cost=50.0))
    _card_size(db, "wb", "WROWS", "42")
    _card_size(db, "wb", "WROWS", "44")
    db.add(_wb_size_row("wrows42", "WROWS", "42", TODAY, qty=10))
    db.add(_wb_size_row("wrows44", "WROWS", "44", TODAY, qty=10))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                       wish=5, wish_step="")
    assert r["meta"]["wish"] == {"total": 5, "step": "1", "placed": 5,
                                 "short": 0, "reason": ""}
    row = next(x for x in r["rows"] if x["article"] == "WROWS")
    assert row["to_sort"] == 5
    assert row["wb_def"] == 5


def test_size_view_wish_keeps_hidden_zero_size(db):
    """С пожеланием «везде 0» размер со штуками нельзя прятать (футер = N)."""
    db.add(models.Product(article="WSZ", name="Товар", net_cost=50.0))
    _card_size(db, "wb", "WSZ", "42")
    _card_size(db, "wb", "WSZ", "46")
    db.add(_wb_size_row("wsz42", "WSZ", "42", TODAY, qty=10))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30, view="sizes",
                       hide_zero_sizes=True, wish=100, wish_step="")
    to_sorts = {x["size"]: x["to_sort"] for x in r["rows"]
                if x["article"] == "WSZ"}
    assert sum(to_sorts.values()) == 100
    assert to_sorts.get("46", 0) >= 1
    assert r["meta"]["wish"]["placed"] == 100


def test_size_view_wish_ignores_ghost_plan_size(db):
    """Пожелание не утекает в размер плана, которого нет в разрезе.

    Размер «44» продавался только 100 дней назад: он есть в 180-дневном окне
    плана подсортировки, но вне 30-дневного окна разреза и без карточки/остатка,
    поэтому в таблице его нет. Раньше N распределялось и по нему, и футер
    «Итого дослать» выходил меньше пожелания.
    """
    db.add(models.Product(article="GHOST-1", name="Призрак", net_cost=50.0))
    _card_size(db, "wb", "GHOST-1", "42")
    db.add(_wb_size_row("gh42", "GHOST-1", "42", TODAY, qty=10))
    db.add(_wb_size_row("gh44", "GHOST-1", "44", TODAY - timedelta(days=100),
                        qty=5))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                       view="sizes", wish=20, wish_step="")
    rows = [x for x in r["rows"] if x["article"] == "GHOST-1"]
    assert [x["size"] for x in rows] == ["42"]     # «44» — призрак, не в разрезе
    assert sum(x["to_sort"] for x in rows) == 20   # футер «Итого дослать» = N
    assert r["meta"]["wish"]["placed"] == 20


def test_size_view_wish_ignores_inactive_article(db):
    """Пожелание распределяется только по показанным (не скрытым) строкам."""
    db.add(models.Product(article="ACT-1", name="Актив", net_cost=50.0))
    _card_size(db, "wb", "ACT-1", "42")
    db.add(_wb_size_row("act42", "ACT-1", "42", TODAY, qty=10))
    db.add(models.Product(article="INACT-1", name="Неактив", net_cost=50.0))
    db.add(_wb_size_row("inact42", "INACT-1", "42", TODAY, qty=10))
    db.commit()

    r = replenish_rows(db, D0, TODAY, target_days=30, span_days=30,
                       view="sizes", wish=10, wish_step="")
    assert "INACT-1" not in {x["article"] for x in r["rows"]}
    to_sort = sum(x["to_sort"] for x in r["rows"] if x["article"] == "ACT-1")
    assert to_sort == 10
    assert r["meta"]["wish"]["placed"] == 10


def _seed_wish_article(db, art="WAPI"):
    db.add(models.Product(article=art, name="Товар", net_cost=50.0))
    _card_size(db, "wb", art, "42")
    _card_size(db, "wb", art, "44")
    db.add(_wb_size_row(f"{art}42", art, "42", TODAY, qty=10))
    db.add(_wb_size_row(f"{art}44", art, "44", TODAY, qty=10))
    db.commit()


def test_api_replenish_wish_sets_total(db, api_client):
    _seed_wish_article(db)
    resp = api_client.get("/api/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "target_days": 30, "window_days": 30, "wish": 5, "wish_step": "",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["meta"]["wish"]["placed"] == 5
    assert sum(x["to_sort"] for x in data["rows"]) == 5


def test_api_replenish_wish_bad_step_400(db, api_client):
    _seed_wish_article(db)
    resp = api_client.get("/api/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "wish": 5, "wish_step": "abc",
    })
    assert resp.status_code == 400


def test_api_replenish_export_wish_and_bad_step(db, api_client):
    _seed_wish_article(db)
    ok = api_client.get("/api/export/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "wish": 5, "wish_step": "2",
    })
    assert ok.status_code == 200 and ok.content.startswith(b"PK")
    bad = api_client.get("/api/export/replenish", params={
        "date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
        "wish": 5, "wish_step": "0",
    })
    assert bad.status_code == 400


# ------------------------------------------------- фильтр «Артикулы ▾» (API)
def _seed_arts_filter(db):
    for art in ("ARTS-1", "ARTS-2"):
        db.add(models.Product(article=art, name="Товар " + art, net_cost=100.0,
                              replenishable=True))
        db.add(models.CustomStock(article=art, quantity=5, net_cost=100.0))
        _card(db, "wb", vendor=art)
        db.add(_wb_row("art-" + art, art, TODAY, qty=30))
    db.commit()


def _excel_articles(content):
    ws = load_workbook(io.BytesIO(content)).active
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    col = headers.index("Артикул") + 1
    return [ws.cell(r, col).value for r in range(2, ws.max_row + 1)]


def test_api_replenish_articles_filter_reaches_excel(db, api_client):
    """Список «Артикулы ▾» фильтрует и таблицу, и Excel-выгрузку."""
    _seed_arts_filter(db)
    win = {"date_from": D0.isoformat(), "date_to": TODAY.isoformat(),
           "target_days": 30, "window_days": 30}

    full = api_client.get("/api/replenish", params=win)
    assert {x["article"] for x in full.json()["rows"]} == {"ARTS-1", "ARTS-2"}

    ui = api_client.get("/api/replenish", params={**win, "articles": "ARTS-1"})
    assert [x["article"] for x in ui.json()["rows"]] == ["ARTS-1"]

    xp = api_client.get("/api/export/replenish", params={**win, "articles": "ARTS-1"})
    assert xp.status_code == 200
    assert _excel_articles(xp.content) == ["ARTS-1"]


def test_api_replenish_articles_filter_unmatched_exports_empty(db, api_client):
    """Список из нераспознанных значений даёт пустую выгрузку, а не всё подряд."""
    _seed_arts_filter(db)
    win = {"date_from": D0.isoformat(), "date_to": TODAY.isoformat()}
    xp = api_client.get("/api/export/replenish",
                        params={**win, "articles": "НЕТ-ТАКОГО"})
    assert xp.status_code == 200
    assert _excel_articles(xp.content) == []


def test_export_replenish_template_matches_excel_headers(api_client):
    resp = api_client.get("/api/export/replenish/template")
    assert resp.status_code == 200
    wb = load_workbook(io.BytesIO(resp.content))
    assert wb.sheetnames == ["Потребность", "Потребность по размерам"]
    assert ([c.value for c in wb["Потребность"][1]]
            == list(_REPLENISH_EXPORT.values()))
    assert ([c.value for c in wb["Потребность по размерам"][1]]
            == list(_REPLENISH_EXPORT_SIZES.values()))


def test_api_replenish_passes_plan_options(db, api_client, monkeypatch):
    captured = {}

    def fake_rows(*args, **kwargs):
        captured.update(kwargs)
        return {"rows": [], "meta": {}}

    monkeypatch.setattr(
        "app.api.replenish.replenish_service.replenish_rows", fake_rows
    )
    resp = api_client.get("/api/replenish", params={
        "max_per_size": 1, "rehab_units": 3,
    })
    assert resp.status_code == 200
    assert captured["max_per_size"] == 1
    assert captured["rehab_units"] == 3


def _sort_options_plan():
    return {
        "PROFIT": {
            "article": "PROFIT", "factor": 1.0, "total": 10,
            "sizes": [
                {"size": "42", "to_sort": 5, "vel": 0.5, "avail": 0, "net": 10},
                {"size": "44", "to_sort": 5, "vel": 1.0, "avail": 0, "net": 20},
            ],
        },
        "LOSS": {
            "article": "LOSS", "factor": 0.0, "total": 0,
            "sizes": [
                {"size": "40", "to_sort": 0, "vel": 0.0, "avail": 0, "net": 0},
                {"size": "42", "to_sort": 0, "vel": 0.02, "avail": 0, "net": 1},
                {"size": "44", "to_sort": 0, "vel": 0.5, "avail": 2, "net": 10},
            ],
        },
    }


def test_apply_size_cap_limits_every_size():
    plan = _sort_options_plan()
    changed = apply_size_cap(plan, 1)
    assert changed == 2
    assert all(it["to_sort"] <= 1
               for e in plan.values() for it in e["sizes"])
    assert plan["PROFIT"]["total"] == 2
    assert apply_size_cap(plan, 0) == 0


def test_apply_rehab_stock_picks_most_distant_loss_sizes():
    plan = _sort_options_plan()
    summary = apply_rehab_stock(plan, 2)
    assert summary == {"requested": 2, "placed": 2, "short": 0}
    loss = {it["size"]: it["to_sort"] for it in plan["LOSS"]["sizes"]}
    assert loss == {"40": 1, "42": 1, "44": 0}
    assert plan["LOSS"]["total"] == 2
    assert plan["PROFIT"]["total"] == 10


def test_apply_sort_plan_options_caps_after_rehab():
    plan = _sort_options_plan()
    summary = apply_sort_plan_options(plan, max_per_size=1, rehab_units=5)
    assert summary["rehab"]["placed"] == 3
    assert summary["max_per_size"] == 1
    assert summary["capped_sizes"] == 2
    assert all(it["to_sort"] <= 1
               for e in plan.values() for it in e["sizes"])
    assert plan["LOSS"]["total"] == 3


def test_sync_wish_summary_after_cap():
    summary = {"total": 10, "step": "2", "placed": 10, "short": 0, "reason": ""}
    plan = {"A": {"sizes": [{"to_sort": 2}, {"to_sort": 3}]}}
    assert _sync_wish_summary(summary, plan) is summary
    assert summary["placed"] == 5
    assert summary["short"] == 5





