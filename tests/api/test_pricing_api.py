"""API-тесты автопилота цен WB и флага докупаемости."""
import io
import json
from datetime import date, datetime, timedelta

import pandas as pd
import pytest
from sqlalchemy import select

from app import models
from app.services.pricing import PRICING_DEFAULTS

TODAY = date.today()

# T-85: защита «спрос / новинка / заказы в пути» гасит снижение цены. Тесты
# остальных правил и путей применения работают с ней выключенной — иначе
# строка с заказами превращается в HOLD (см. tests/unit/test_pricing.py:T85_OFF).
T85_OFF = {
    "demand_hold_min_orders": 0,
    "demand_hold_min_backlog": 0,
    "demand_hold_min_views": 0,
    "demand_hold_max_doc": 0,
    "protect_inflight_orders": False,
    "new_item_grace_days": 0,
}


def _read_xlsx(r):
    return pd.read_excel(io.BytesIO(r.content))


def _seed(db, art, nm, *, stock, sales, funnel=(0, 0, 0, 0, 0), replenishable=False,
          stock_days_ago=90):
    """Товар TST-n с nm-картой, остатком, воронкой, продажами (см. unit/test_pricing._seed).

    stock_days_ago=90 по умолчанию: товар не должен попадать в грейс-период
    новинки T-85, иначе любое снижение цены превратится в HOLD.
    """
    wb = db.execute(select(models.Marketplace.id).where(models.Marketplace.code == "wb")).scalar_one()
    db.add(models.Product(article=art, name=art, net_cost=300, replenishable=replenishable))
    db.add(models.NmArticle(nm_id=nm, article=art))
    db.add(models.Stock(marketplace_id=wb, date=TODAY - timedelta(days=stock_days_ago),
                        article=art, warehouse="Все", quantity=stock))
    views, adds, orders, cancelled, avg_price = funnel
    db.add(models.FunnelMetric(
        date_from=TODAY - timedelta(days=7), date_to=TODAY - timedelta(days=1),
        nm_id=nm, article=art, views=views, adds=adds, orders=orders,
        cancelled=cancelled, avg_price=avg_price,
    ))
    for offset, qty, ret in sales:
        d = TODAY - timedelta(days=offset)
        db.add(models.Sale(
            marketplace_id=wb, date=d, article=art, source="v5",
            quantity=qty, returns_qty=ret,
            revenue=qty * 500.0, commission=qty * 75.0,
            logistics=qty * 40.0, storage=qty * 10.0,
            services=qty * 5.0, income=qty * 350.0,
        ))
    db.commit()


def test_defaults(api_client):
    r = api_client.get("/api/pricing/defaults")
    assert r.status_code == 200
    assert r.json()["defaults"]["window_days"] == PRICING_DEFAULTS["window_days"]
    assert r.json()["defaults"]["cooldown_days"] == 3
    # T-14: новые (пороговые) параметры присутствуют в дефолтах
    assert r.json()["defaults"]["min_rating_for_raise"] == 4.2
    assert r.json()["defaults"]["raise_boost_pct"] == 25.0


def test_recommendations_read_only(db, api_client):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    r = api_client.post("/api/pricing/recommendations", json=T85_OFF)
    body = r.json()
    assert r.status_code == 200
    assert body["rows"]
    assert any(row["action"] == "LOWER" for row in body["rows"])
    # read-only: не пишет журнал
    assert db.execute(select(models.PriceChange)).first() is None


def test_recommendations_applies_settings(db, api_client):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    r = api_client.post("/api/pricing/recommendations", json={"window_days": 7})
    assert r.json()["settings"]["window_days"] == 7


def test_recommendations_honors_dates(db, api_client):
    """T-13: период берётся из дат запроса (шапки), а не из window_days."""
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    r = api_client.post("/api/pricing/recommendations",
                        json={"date_from": "2026-08-01", "date_to": "2026-08-14"})
    body = r.json()
    assert body["date_from"] == "2026-08-01"
    assert body["date_to"] == "2026-08-14"
    assert body["window_days"] == 14


def test_recommendations_articles_list_resolves_barcode(db, api_client):
    """T-69: «Артикулы ▾» в автопилоте резолвится на сервере, как в других вкладках.

    Баркод в списке раньше давал 0 строк: клиент сравнивал сырые значения
    списка с артикулами. Теперь сервер превращает баркод в артикул.
    """
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    _seed(db, "TST-2", "1002", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    product = db.execute(
        select(models.Product).where(models.Product.article == "TST-1")).scalar_one()
    product.barcode = "4600001"
    db.commit()

    body = api_client.post("/api/pricing/recommendations",
                           json={"articles": "4600001"}).json()
    assert body["rows"]
    assert {r["article"] for r in body["rows"]} == {"TST-1"}
    assert body["articles"] == {"tokens": 1, "matched": 1, "unmatched": []}

    # Нераспознанный список — пусто, а не «фильтра нет».
    body = api_client.post("/api/pricing/recommendations",
                           json={"articles": "NOPE"}).json()
    assert body["rows"] == []
    assert body["articles"]["matched"] == 0
    assert body["articles"]["unmatched"] == ["NOPE"]


def test_export_honors_articles_list(db, api_client):
    """T-69: выгрузка автопилота фильтруется тем же списком, что и таблица."""
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    _seed(db, "TST-2", "1002", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    r = api_client.post("/api/pricing/export", json={"articles": "TST-2"})
    assert r.status_code == 200
    assert r.headers["X-Count"] == "1"
    text = _read_xlsx(r).to_string()
    assert "TST-2" in text and "TST-1" not in text


def test_apply_pushes_and_writes_history(db, api_client):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    r = api_client.post("/api/pricing/apply", json=T85_OFF)
    body = r.json()
    assert r.status_code == 200
    assert body["applied"] == ["TST-1"]
    assert body["pushed"] == 1
    # журнал
    hist = api_client.get("/api/pricing/history").json()
    assert hist["rows"]
    row = hist["rows"][0]
    assert row["article"] == "TST-1"
    assert row["status"] == "applied"
    assert row["action"] == "LOWER"
    assert row["before_discount"] == 0.0 and row["after_discount"] > 0


def test_last_apply_endpoint_after_apply(db, api_client):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    api_client.post("/api/pricing/apply", json=T85_OFF)
    body = api_client.get("/api/pricing/last-apply").json()
    la = body["last_apply"]
    assert la is not None
    assert la["count"] == 1
    assert la["marketplace"] == "wb"
    assert la["articles"][0]["article"] == "TST-1"


def test_last_apply_endpoint_empty(db, api_client):
    body = api_client.get("/api/pricing/last-apply").json()
    assert body["last_apply"] is None


def test_apply_history_endpoint_after_apply(db, api_client):
    """T-101: история изменений отдаёт снимок последнего применения."""
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    api_client.post("/api/pricing/apply", json=T85_OFF)
    body = api_client.get("/api/pricing/apply-history?runs=2").json()
    assert len(body["runs"]) == 1
    run = body["runs"][0]
    assert run["count"] == 1
    assert run["marketplaces"] == ["wb"]
    row = run["articles"][0]
    assert row["article"] == "TST-1"
    assert row["name"] == "TST-1"
    assert row["action"] == "LOWER"
    assert row["before_discount"] == 0.0 and row["after_discount"] > 0


def test_apply_history_endpoint_empty(db, api_client):
    body = api_client.get("/api/pricing/apply-history").json()
    assert body["runs"] == []


def test_apply_error_returns_502_and_logs(db, api_client, stub_wb):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    stub_wb.update_prices_error = RuntimeError("boom: WB API недоступен")
    r = api_client.post("/api/pricing/apply", json=T85_OFF)
    assert r.status_code == 502
    assert "boom" in r.json()["detail"]
    hist = api_client.get("/api/pricing/history").json()
    assert any(x["status"] == "error" for x in hist["rows"])


def test_apply_cooldown_blocks_second(db, api_client):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    first = api_client.post("/api/pricing/apply", json=T85_OFF).json()
    assert first["pushed"] == 1
    second = api_client.post("/api/pricing/apply", json=T85_OFF).json()
    assert second["pushed"] == 0
    assert any(r.get("status") == "skipped_cooldown"
               for r in second["rows"] if r["action"] in ("RAISE", "LOWER"))


def test_apply_min_prices_pushes_floor(db, api_client, stub_wb):
    """Минимальные цены: только строки ниже пола, price=пол, discount=0, action=MIN."""
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    rec = api_client.post("/api/pricing/recommendations", json={}).json()
    row = next(r for r in rec["rows"] if r["article"] == "TST-1")
    floor = float(row["floor_price"])
    row["price"] = floor + 300.0
    row["current_vis"] = floor - 10.0
    row["current_discount"] = 75.0
    r = api_client.post("/api/pricing/apply-min", json={"ui_rows": [row]})
    assert r.status_code == 200
    body = r.json()
    assert body["pushed"] == 1
    assert stub_wb.applied_prices[0]["discount"] == 0
    assert stub_wb.applied_prices[0]["price"] >= floor - 1e-6
    hist = api_client.get("/api/pricing/history").json()
    assert any(x["action"] == "MIN" for x in hist["rows"])


def test_apply_min_prices_nothing_below_floor(db, api_client):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    rec = api_client.post("/api/pricing/recommendations", json={}).json()
    row = next(r for r in rec["rows"] if r["article"] == "TST-1")
    row["current_vis"] = float(row["floor_price"]) + 100.0
    r = api_client.post("/api/pricing/apply-min", json={"ui_rows": [row]})
    assert r.status_code == 200
    assert r.json()["pushed"] == 0


def test_export_excel(db, api_client):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    r = api_client.post("/api/pricing/export", json={})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert int(r.headers["x-count"]) >= 1
    assert "filename=" in r.headers["content-disposition"]
    assert b"PK" in r.content[:4]
    assert db.execute(select(models.PriceChange)).first() is None


def test_export_contains_funnel_columns(db, api_client):
    """T-46: в Excel-выгрузку автопилота попали поля воронки продаж."""
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    r = api_client.post("/api/pricing/export", json={})
    assert r.status_code == 200
    df = _read_xlsx(r)
    for col in ("Просмотры", "Добавления в корзину", "Заказы", "Отмены",
                "Просмотр→Корзина, %", "Корзина→Заказ, %", "Заказов в день",
                "В продаже, дн.", "Заказов без отмен", "Ждут выкупа",
                "Прибыль, руб", "Маржа, до себестоимости, руб"):
        assert col in df.columns, col
    row = df.iloc[0]
    assert int(row["Просмотры"]) == 200
    assert int(row["Заказы"]) == 2
    assert int(row["Добавления в корзину"]) == 3


def test_recommendations_t85_fields(db, api_client):
    """T-85: строка отдаёт дни в продаже, заказы без отмен и ожидающие выкупа."""
    _seed(db, "TST-9", "1009", stock=5, stock_days_ago=10,
          sales=[(40, 1, 0)], funnel=(142, 10, 3, 2, 4900))
    db.add(models.PriceSnapshot(
        marketplace="wb", article="TST-9", base_article="TST-9", nm_id="1009",
        size="", price=4900, discounted_price=4900, discount=0))
    db.commit()
    body = api_client.post("/api/pricing/recommendations", json={}).json()
    row = next(r for r in body["rows"] if r["article"] == "TST-9")
    assert row["days_in_sale"] == 10
    assert row["orders_net"] == 1
    assert row["inflight"] == 1
    assert row["action"] == "HOLD" and row["status"] == "hold_new"
    assert "новинка" in row["reason"]


def test_replenishable_toggle(db, api_client):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    r = api_client.post("/api/products/replenishable",
                        json={"article": "TST-1", "value": True})
    assert r.status_code == 200
    assert r.json()["replenishable"] is True
    prods = api_client.get("/api/products").json()["rows"]
    row = next(p for p in prods if p["article"] == "TST-1")
    assert row["replenishable"] is True


def test_replenishable_not_found(api_client):
    r = api_client.post("/api/products/replenishable",
                        json={"article": "NO-SUCH", "value": True})
    assert r.status_code == 404


def test_replenishable_empty_article_400(api_client):
    r = api_client.post("/api/products/replenishable", json={"article": "", "value": True})
    assert r.status_code == 400


# ------------------------------------------------------------ акции WB (T-31)


def _active_promo_db(db, promo_id=777, participation=30.0):
    now = datetime.utcnow()
    db.add(models.Promotion(
        promo_id=promo_id, name="ХИТЫ ГОДА", adv_type="auto",
        description="промо-скидка не более 7%",
        starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5),
        participation_percent=participation,
        ranging_json=json.dumps([
            {"participationRate": 20, "boost": 0},
            {"participationRate": 50, "boost": 30},
        ]),
    ))
    db.commit()


def test_defaults_include_promo(db, api_client):
    r = api_client.get("/api/pricing/defaults")
    d = r.json()["defaults"]
    assert d["promo_enabled"] is False
    assert d["promo_push_pct"] == 2.0
    assert d["promo_max_beyond_floor_pp"] == 5.0
    # пороги отбора разгрузки
    assert d["promo_max_rows"] == 30
    assert d["promo_min_stale_days"] == 30
    assert d["promo_protect_velocity"] == 0.5


def test_recommendations_promo_fields(db, api_client):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    _active_promo_db(db)
    off = api_client.post("/api/pricing/recommendations", json=T85_OFF).json()
    on = api_client.post("/api/pricing/recommendations",
                         json={**T85_OFF, "promo_enabled": True, "promo_push_pct": 2.0,
                               # товар свежий — порог залежалости снимаем
                               "promo_min_stale_days": 0}).json()
    r_off = next(r for r in off["rows"] if r["article"] == "TST-1")
    r_on = next(r for r in on["rows"] if r["article"] == "TST-1")
    assert r_off["action"] == "LOWER"
    assert r_off["promo_count"] == 1
    assert r_off["promo_tier_pct"] == 50.0
    assert r_off["promo_cap_pct"] == 7.0
    assert r_off["promo_push_applied"] is False
    assert r_off["promo_score"] is None          # выключено — оценки нет
    assert r_on["promo_push_applied"] is True
    assert r_on["target_discount"] == pytest.approx(r_off["target_discount"] + 2.0, abs=0.1)
    # вклад акции отделён от общей дельты
    assert r_off["promo_delta_discount"] == 0.0
    assert r_on["promo_delta_discount"] == pytest.approx(2.0, abs=0.1)
    assert r_on["promo_delta_discount"] == pytest.approx(
        r_on["target_discount"] - r_off["target_discount"], abs=0.1)
    # оценка разгрузки и её полнота — вместо прежних gap/boost
    assert r_on["promo_score"] > 0
    assert r_on["promo_score_confidence"] in ("full", "partial")
    assert r_on["last_sale_days_ago"] == 5
    assert "+2.0 п.п." in r_on["reason"]
    assert "разгрузка" in r_on["reason"]
    assert "добор участия" not in r_on["reason"]
    # удалённые диагностические поля больше не отдаём
    for gone in ("promo_gap_pp", "promo_boost_gain"):
        assert gone not in r_on


def test_export_contains_promo_columns(db, api_client):
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    _active_promo_db(db)
    r = api_client.post("/api/pricing/export", json={"promo_enabled": True})
    assert r.status_code == 200
    df = _read_xlsx(r)
    # спека R11 (T-51/T-34): разгрузка склада, а не добор участия
    for col in ("Вклад разгрузки в скидку, п.п.", "Оценка жертвенности",
                "Полнота оценки", "Дней без продаж"):
        assert col in df.columns, col
    # старые диагностики доборучастия (gap/boost) убраны
    for col in ("Разрыв до тира, п.п.", "Буст своего уровня, ×"):
        assert col not in df.columns, col


def test_promo_refresh_api(db, api_client):
    r = api_client.post("/api/promo/refresh")
    assert r.status_code == 200
    body = r.json()
    assert body["rows"] == 1 and body["db_rows"] == 1
    p = db.execute(select(models.Promotion)).scalar_one()
    assert p.promo_id == 7001
    assert float(p.participation_percent) == 25.0
    pulls = db.execute(
        select(models.ApiPull).where(models.ApiPull.kind == "promotions")
    ).scalars().all()
    assert pulls and pulls[-1].api == "wb"


def test_promo_list_api(db, api_client):
    _active_promo_db(db, promo_id=8001, participation=15.0)
    r = api_client.get("/api/promo/list")
    body = r.json()
    assert body["promotions"]
    row = next(p for p in body["promotions"] if p["promo_id"] == 8001)
    assert row["name"] == "ХИТЫ ГОДА"
    assert row["participation_percent"] == 15.0
    assert row["cap_pct"] == 7.0
    assert row["tiers"][0]["rate"] == 20.0


# ------------------------------------ номенклатура акций / потолок (T-41 / R19)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_promo_refresh_api_fetches_nomenclatures_for_regular(db, api_client, stub_wb):
    """Refresh тянет planDiscount только для активных regular-акций (auto — 422)."""
    now = datetime.utcnow()
    stub_wb.promo_list = [
        {"id": 9100, "name": "ЛЕТО", "type": "regular",
         "startDateTime": _iso(now - timedelta(days=1)),
         "endDateTime": _iso(now + timedelta(days=5))},
        {"id": 9200, "name": "АВТО", "type": "auto",
         "startDateTime": _iso(now - timedelta(days=1)),
         "endDateTime": _iso(now + timedelta(days=5))},
    ]
    stub_wb.promo_nomenclatures = {
        9100: {
            True: [{"id": "1001", "inaction": True, "price": 4200,
                    "planprice": 4116, "discount": 0, "plandiscount": 2}],
            False: [{"id": "1002", "inaction": False, "price": 2000,
                     "planprice": 1860, "discount": 3, "plandiscount": 7}],
        },
        9200: {
            True: [{"id": "9999", "inaction": True, "plandiscount": 50}],
            False: [],
        },
    }
    r = api_client.post("/api/promo/refresh")
    assert r.status_code == 200
    assert r.json()["promo_nom_rows"] == 2
    noms = db.execute(select(models.PromoNomenclature)).scalars().all()
    assert sorted((n.promo_id, n.nm_id) for n in noms) == [(9100, "1001"), (9100, "1002")]


def test_recommendations_promo_plan_cap_api(db, api_client):
    """promo_plan_pct/promo_cap_applied в ответе и потолок по плану WB."""
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    plain = api_client.post("/api/pricing/recommendations",
                            json={**T85_OFF, "promo_enabled": True}).json()
    r_plain = next(r for r in plain["rows"] if r["article"] == "TST-1")
    assert r_plain["promo_plan_pct"] is None
    assert r_plain["promo_cap_applied"] is False

    now = datetime.utcnow()
    db.add(models.Promotion(
        promo_id=9300, name="ЛЕТО", adv_type="regular", description="",
        starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5),
        participation_percent=10.0, ranging_json=""))
    db.add(models.PromoNomenclature(
        promo_id=9300, nm_id="1001", in_action=False,
        price=2000, plan_price=1980, discount=0, plan_discount=1.0))
    db.commit()
    capped = api_client.post("/api/pricing/recommendations",
                             json={**T85_OFF, "promo_enabled": True}).json()
    row = next(r for r in capped["rows"] if r["article"] == "TST-1")
    assert row["promo_plan_pct"] == 1.0
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx(1.0, abs=0.01)
    assert row["promo_cap_applied"] is True


# --- T-76: пороги акций WB («до N ₽») — импорт Excel и R20 ------------------

def _limits_xlsx(rows):
    buf = io.BytesIO()
    pd.DataFrame([["Артикул WB", "Наименование", "Плановая цена"]] + rows) \
        .to_excel(buf, index=False, header=False)
    return buf.getvalue()


def test_promo_limits_import_summary_and_recommendation(db, api_client):
    """Импорт двух файлов (разные акции) → cap повышения по минимальному порогу."""
    nm = "1099756595"
    _seed(db, "R20A", nm, stock=15, replenishable=True,
          sales=[(2, 4, 0), (20, 4, 0), (40, 1, 0)],
          funnel=(200, 30, 10, 0, 900))
    db.add(models.PriceSnapshot(
        marketplace="wb", article="R20A", base_article="R20A", nm_id=nm,
        size="", price=1590, discounted_price=1287.9, discount=19))
    db.commit()

    r1 = api_client.post(
        "/api/promo/limits/import?promo_id=2766",
        files={"file": ("limits_2766.xlsx", _limits_xlsx([[nm, "Товар", 1450]]),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert r1.status_code == 200, r1.text
    r2 = api_client.post(
        "/api/promo/limits/import?promo_id=2767",
        files={"file": ("limits_2767.xlsx", _limits_xlsx([[nm, "Товар", 1388]]),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert r2.status_code == 200, r2.text

    body = api_client.get("/api/promo/limits").json()
    assert body["total_products"] == 1
    assert {p["promo_id"] for p in body["promotions"]} == {2766, 2767}

    rec = api_client.post("/api/pricing/recommendations", json={}).json()
    row = next(x for x in rec["rows"] if x["article"] == "R20A")
    assert row["promo_limit_total"] == 2
    assert row["promo_limit_count"] == 2
    assert row["promo_limit_price"] == 1388.0
    assert row["target_vis"] <= 1388.0 + 1e-6
    assert row["promo_limit_applied"] is True

    d = api_client.delete("/api/promo/limits/2766")
    assert d.status_code == 200 and d.json()["deleted"] == 1
    rest = api_client.get("/api/promo/limits").json()
    assert {p["promo_id"] for p in rest["promotions"]} == {2767}
    assert api_client.delete("/api/promo/limits").json()["deleted"] == 1


def test_promo_limits_import_rejects_empty_or_unknown(db, api_client):
    empty = api_client.post(
        "/api/promo/limits/import",
        files={"file": ("x.xlsx", b"", "application/octet-stream")})
    assert empty.status_code == 400
    bad = api_client.post(
        "/api/promo/limits/import",
        files={"file": ("x.xlsx", b"not an excel", "application/octet-stream")})
    assert bad.status_code == 400


# --- T-48: минимальная цена автоакций WB ------------------------------------

def test_minpromo_status_empty(db, api_client):
    """До первой выгрузки статус пустой (last_export_at=None, expired=False)."""
    r = api_client.get("/api/pricing/minpromo-status")
    assert r.status_code == 200
    body = r.json()
    assert body["last_export_at"] is None
    assert body["days_ago"] is None
    assert body["validity_days"] == 30
    assert body["expired"] is False


def test_minpromo_export_writes_template_and_journal(db, api_client):
    """Экспорт: файл-шаблон WB + журнал MINPRICE/exported + заголовки X-Count/Total."""
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    r = api_client.post("/api/pricing/minpromo-export", json={"minpromo_block": True,
                                                              "minpromo_block_days": 7.0})
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith("application/vnd.openxmlformats")
    assert int(r.headers["X-Count"]) >= 1
    assert int(r.headers["X-Total"]) >= int(r.headers["X-Count"])
    assert r.headers["X-Truncated"] in ("0", "1")

    df = _read_xlsx(r)
    assert list(df.columns) == [
        "Артикул WB",
        "Новая минимальная цена для применения скидки по автоакции",
        "Новая блокировка применения скидки по автоакции",
    ]
    # Целые и не ниже 100 ₽; блокировка проставлена по настройкам
    assert (df.iloc[:, 1] >= 100).all()
    assert (df.iloc[:, 1] == df.iloc[:, 1].astype(int)).all()
    assert (df.iloc[:, 2] == "на 7 дней").all()

    # Журнал: запись MINPRICE/exported (без applied_at — в WB ещё не загружено)
    rec = db.execute(select(models.PriceChange)
                     .where(models.PriceChange.action == "MINPRICE")).scalars().first()
    assert rec is not None
    assert rec.status == "exported"
    assert rec.applied_at is None

    # Статус после выгрузки: дата есть, срок не истёк
    st = api_client.get("/api/pricing/minpromo-status").json()
    assert st["last_export_at"] is not None
    assert st["days_ago"] == 0
    assert st["expired"] is False


def test_minpromo_export_honors_ui_rows(db, api_client):
    """ui_rows (видимые строки) ограничивают файл — как в apply-min."""
    _seed(db, "TST-1", "1001", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    _seed(db, "TST-2", "1002", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), (40, 1, 0)], funnel=(200, 3, 2, 0, 0))
    all_rows = api_client.post("/api/pricing/recommendations", json={}).json()["rows"]
    only = [r for r in all_rows if r["article"] == "TST-1"]
    r = api_client.post("/api/pricing/minpromo-export", json={"ui_rows": only})
    assert r.status_code == 200
    df = _read_xlsx(r)
    assert len(df) == 1  # только TST-1


def test_minpromo_defaults_in_defaults_endpoint(api_client):
    """minpromo-ключи есть в /pricing/defaults (merge_settings их знает)."""
    d = api_client.get("/api/pricing/defaults").json()["defaults"]
    assert d["minpromo_mode"] == "floor_reserve"
    assert d["minpromo_reserve_pct"] == 5.0
    assert d["minpromo_block"] is False
    assert d["minpromo_block_days"] == 30.0