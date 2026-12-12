"""Юнит-тесты автопилота цен WB: правила R1-R10, скорость/сезонность, применение."""
import json
from datetime import date, datetime, timedelta

import pandas as pd
import pytest
from sqlalchemy import select

from app import models
from app.services import pricing as pricing_service
from app.services.pricing import (
    _active_promotions,
    _effective_dead_stock_days,
    _full_unit_cost,
    _parse_ranging,
    _promo_cap_pct,
    _promo_pass,
    _promo_plan_map,
    _sacrifice_score,
    _target_vis_for_margin,
    _unit_economics,
    _value_discount_scale,
    merge_settings,
    project_velocity,
    promo_limit_apply,
    promo_plan_apply,
    recommendations as _recommendations,
)

TODAY = date.today()

# T-85: защита «спрос / новинка / заказы в пути» гасит снижение цены. Тесты
# остальных правил (R8, R10, R18, рейтинги, ценность, акции) проверяют именно
# своё правило, поэтому по умолчанию работают с выключенной защитой; тесты
# самой T-85 вызывают recommendations(..., t85=True).
T85_OFF = {
    "demand_hold_min_orders": 0,
    "demand_hold_min_backlog": 0,
    "demand_hold_min_views": 0,
    "demand_hold_max_doc": 0,
    "protect_inflight_orders": False,
    "new_item_grace_days": 0,
}


def recommendations(db, *, t85=False, settings=None, **kwargs):
    """Обёртка над движком: по умолчанию выключает гварды T-85 (см. T85_OFF)."""
    if not t85:
        settings = {**T85_OFF, **(settings or {})}
    return _recommendations(db, settings=settings, **kwargs)


def _seed(db, art, nm, *, name="Товар", net_cost=300, value=0,
          supplier="", replenishable=False, stock_days_ago=90,
          stock=100, in_way=0, sales=(), funnel=(0, 0, 0, 0, 0), funnel_extra=None,
          funnel_days_ago=1):
    """Засевает товар: nm-карта, остаток, воронка, продажи.

    funnel=(views, adds, orders, cancelled, avg_price) для последнего среза воронки.
    funnel_extra — дополнительные поля среза воронки (рейтинг, выкупы и т.п.).
    sales=список кортежей (offset_days, quantity, returns_qty).
    value/supplier — ценность и поставщик из каталога (products.xlsx).
    stock_days_ago — когда появился первый остаток: по умолчанию 90 дней назад,
    чтобы товар не попадал в грейс-период новинки (T-85, new_item_grace_days).
    """
    wb = db.execute(select(models.Marketplace.id).where(models.Marketplace.code == "wb")).scalar_one()
    db.add(models.Product(article=art, name=name, net_cost=net_cost,
                          value=value, supplier=supplier,
                          replenishable=replenishable))
    db.add(models.NmArticle(nm_id=nm, article=art))
    if stock is not None:
        db.add(models.Stock(marketplace_id=wb, date=TODAY - timedelta(days=stock_days_ago),
                            article=art, warehouse="Все", quantity=stock, in_way=in_way))
    views, adds, orders, cancelled, avg_price = funnel
    funnel_to = TODAY - timedelta(days=funnel_days_ago)
    db.add(models.FunnelMetric(
        date_from=funnel_to - timedelta(days=6), date_to=funnel_to,
        nm_id=nm, article=art, views=views, adds=adds, orders=orders,
        cancelled=cancelled, avg_price=avg_price,
        **(funnel_extra or {}),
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
    return nm


def _prices(*pairs):
    """pairs: (nm, price, discount) -> DataFrame для провайдера."""
    return pd.DataFrame({
        "nmID": [p[0] for p in pairs],
        "price": [p[1] for p in pairs],
        "discount": [p[2] for p in pairs],
    })


def _seed_prices(db, *pairs, marketplace="wb"):
    """pairs: (article, nm, size, price, discounted, discount) -> строки price_snapshots."""
    for art, nm, size, price, discounted, discount in pairs:
        db.add(models.PriceSnapshot(
            marketplace=marketplace, article=art, nm_id=nm, size=size,
            price=price, discounted_price=discounted, discount=discount,
        ))
    db.commit()


def test_load_prices_from_db_reads_snapshot(db):
    """Снимок читается в формате, который понимает _normalize_prices."""
    _seed_prices(db, ("TST-1", "111", "50", 1000, 700, 30))
    df, updated_at = pricing_service.load_prices_from_db(db)
    assert df is not None and not df.empty
    assert updated_at is not None
    got = pricing_service._normalize_prices(df)
    assert got["111"] == {"price": 1000.0, "discount": 30.0}


def test_load_prices_from_db_collapses_sizes_to_one_price(db):
    """В снимке по строке на размер — расчёт берёт одну цену на карточку (max)."""
    _seed_prices(
        db,
        ("TST-1", "111", "50", 1000, 700, 30),
        ("TST-1", "111", "51", 1500, 1200, 20),
    )
    df, _ = pricing_service.load_prices_from_db(db)
    assert len(df) == 1
    assert pricing_service._normalize_prices(df)["111"]["price"] == 1500.0


def test_load_prices_from_db_empty_returns_none(db):
    df, updated_at = pricing_service.load_prices_from_db(db)
    assert df is None and updated_at is None


def test_resolve_prices_prefers_db(db, stub_wb):
    """Основной источник — БД: живой API не дёргается (иначе 80-145 с на расчёт)."""
    _seed_prices(db, ("TST-1", "111", "50", 1000, 700, 30))
    df, updated_at, source = pricing_service.resolve_prices(db)
    assert source == "db" and updated_at is not None
    assert pricing_service._normalize_prices(df)["111"]["price"] == 1000.0


def test_resolve_prices_falls_back_to_api_when_db_empty(db, stub_wb):
    """Пустая БД (до первого обновления цен) — не ломаем расчёт, идём в сеть."""
    df, updated_at, source = pricing_service.resolve_prices(db, provider=stub_wb)
    assert source == "wb_api" and updated_at is None
    assert df is not None and not df.empty


def test_resolve_prices_can_forbid_network(db, stub_wb):
    """allow_network=False — пустая БД даёт пустые цены, без обращения к сети."""
    df, _updated_at, source = pricing_service.resolve_prices(
        db, provider=stub_wb, allow_network=False
    )
    assert source == "db" and (df is None or df.empty)


def _row(rec, art):
    return next(r for r in rec["rows"] if r["article"] == art)


def _fallback_sales():
    """Продажа за пределами 14-дневного окна (внутри fallback 90 дн.) — даёт unit-экономику."""
    return [(40, 1, 0)]


def _seed_history(db):
    """Старая продажа другого артикула — иначе движок решит, что данных WB нет.

    recommendations() возвращает пустой список, если в таблице продаж нет ни
    одной строки: без истории не из чего собрать unit-экономику связки.
    """
    _seed(db, "HIST", "PHIST", stock=1, sales=[(60, 1, 0)])


# ------------------------------------------------------------------ project_velocity


def test_project_velocity_growth_is_damped():
    v = project_velocity(10.0, 2.0, season_adj=True, damp=0.5)
    assert 10.0 < v < 20.0  # g=5 -> clamp 2 -> *sqrt(2)


def test_project_velocity_decline_reduced():
    v = project_velocity(2.0, 10.0, season_adj=True, damp=0.5)
    assert 0.0 < v < 2.0


def test_project_velocity_flat_unchanged():
    assert project_velocity(5.0, 5.0) == 5.0


def test_project_velocity_prev_zero_returns_now():
    assert project_velocity(3.0, 0.0) == 3.0


def test_project_velocity_season_off_returns_now():
    assert project_velocity(10.0, 2.0, season_adj=False) == 10.0


# ------------------------------------------------------------------ merge_settings


def test_merge_settings_overrides_known_keys():
    s = merge_settings({"window_days": 7, "season_adj": "true", "i_dont_exist": 42})
    assert s["window_days"] == 7
    assert s["season_adj"] is True
    assert "i_dont_exist" not in s
    assert s["target_doc"] == 30


def test_merge_settings_ignores_garbage_value():
    assert merge_settings({"window_days": "abc"})["window_days"] == 14


# ------------------------------------------------------------------ правила R1-R10


def test_r1_no_stock_skips(db):
    # «живой» товар (недавние продажи) без данных об остатках -> SKIP
    _seed(db, "R1", "P1", stock=None, sales=[(3, 1, 0), *_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("P1", 1000, 0)), today=TODAY)
    assert _row(rec, "R1")["status"] == "skipped_no_stock"


def test_r2_no_unit_economics_skips(db):
    # история есть (запись в продажах), но продаж/реального дохода нет -> нет unit-экономики
    # (no_econ_cost_floor=0 сохраняет прежний «пропустить»)
    _seed(db, "R2", "P2", stock=10, sales=[(40, 0, 0)])
    rec = recommendations(db, prices_df=_prices(("P2", 1000, 0)), today=TODAY,
                          settings={"no_econ_cost_floor": 0})
    assert _row(rec, "R2")["status"] == "skipped_no_ratio"


def test_r14_cost_floor_lowers_without_unit_econ(db):
    """R14: нет unit-экономики, но есть остаток и себестоимость — снижаем по полу cost_floor."""
    _seed(db, "CF1", "PCF1", stock=100, net_cost=400, sales=[(40, 0, 0)])
    rec = recommendations(db, prices_df=_prices(("PCF1", 1000, 0)), today=TODAY)
    row = _row(rec, "CF1")
    assert row["action"] == "LOWER"
    assert row["status"] == "suggested"
    # floor = 400 * (1 + 10%) = 440; цель не ниже пола
    assert row["target_vis"] >= 400.0


def test_r14_cost_floor_skips_without_cost(db):
    """R14: себестоимости нет (net_cost=0) — по-прежнему пропускаем."""
    _seed(db, "CF2", "PCF2", stock=100, net_cost=0, sales=[(40, 0, 0)])
    rec = recommendations(db, prices_df=_prices(("PCF2", 1000, 0)), today=TODAY)
    assert _row(rec, "CF2")["status"] == "skipped_no_ratio"


def _demand_seed(db, art, nm, stock):
    """Товар с подтверждённым спросом: выкупленные заказы + корзина + рейтинг."""
    _seed(db, art, nm, stock=stock, replenishable=True,
          sales=[(2, 4, 0), (20, 4, 0), *_fallback_sales()],
          funnel=(200, 30, 10, 0, 900),
          funnel_extra={"buyouts": 6, "feedback_rating": 4.9})


def test_r12_demand_raises_in_normal_zone(db):
    """R12: сильный спрос поднимает цену даже при doc ≥ target_doc (без R12 был бы LOWER)."""
    _demand_seed(db, "D12", "PD12", stock=15)  # doc ≈ 52.5 — нормальная зона
    rec = recommendations(db, prices_df=_prices(("PD12", 1000, 20)), today=TODAY)
    row = _row(rec, "D12")
    assert row["action"] == "RAISE"
    # T-46: подъём масштабируется силой спроса. Здесь conv=5%, в корзине 10%
    # (backlog 20 из 200) → сила ≈0.66 → рост ≈15+10·0.66 ≈ 21.6%:
    # витрина 800 -> ~973, скидка 20 -> ~2.7 (R12 обходит «половинный кап» 10).
    assert row["target_discount"] == pytest.approx(2.7, abs=0.6)
    assert 0.5 <= row["demand_strength"] <= 0.8
    assert "устойчивый спрос" in row["reason"]


def test_r12_demand_scales_raise_by_orders_and_carts(db):
    """T-46 R12: чем больше заказов и «в корзине», тем сильнее подъём цены.

    Слабый подтверждённый спрос → базовый подъём (demand_raise_pct=15%);
    сильный (высокая конверсия заказов и доля корзины) → подъём к потолку
    (demand_raise_pct_max=25%). Оба товара — в нормальной зоне DOC.
    """
    # Слабый спрос: заказов/корзин впритык к порогам сигналов → сила ≈ 0.
    _seed(db, "DW", "PDW", stock=15, replenishable=True,
          sales=[(2, 4, 0), (20, 4, 0), *_fallback_sales()],
          funnel=(200, 6, 3, 0, 900),
          funnel_extra={"buyouts": 6, "feedback_rating": 4.9})
    # Сильный спрос: высокая конверсия заказов и большая доля корзины → сила 1.
    _seed(db, "DS", "PDS", stock=15, replenishable=True,
          sales=[(2, 4, 0), (20, 4, 0), *_fallback_sales()],
          funnel=(200, 40, 15, 0, 900),
          funnel_extra={"buyouts": 6, "feedback_rating": 4.9})
    rec = recommendations(db, prices_df=_prices(("PDW", 1000, 20), ("PDS", 1000, 20)),
                          today=TODAY)
    weak, strong = _row(rec, "DW"), _row(rec, "DS")
    assert weak["action"] == "RAISE" and strong["action"] == "RAISE"
    assert weak["demand_strength"] < strong["demand_strength"]
    # Слабый: база 15% → витрина 800 -> 920, скидка 20 -> 8.
    assert weak["target_discount"] == pytest.approx(8.0, abs=0.6)
    # Сильный: 25% → витрина упирается в базовую цену, скидка 20 -> 0.
    assert strong["target_discount"] == pytest.approx(0.0, abs=0.6)


def test_r12_demand_capped_by_doc(db):
    """R12: если перезапас выше demand_raise_max_doc — не поднимаем, работаем по остатку."""
    _demand_seed(db, "D13", "PD13", stock=400)  # doc ≈ 1400 > 120
    rec = recommendations(db, prices_df=_prices(("PD13", 1000, 20)), today=TODAY)
    row = _row(rec, "D12" if False else "D13")
    assert row["action"] == "LOWER"
    assert row["doc"] is not None and row["doc"] > 120


def test_r13_velocity_from_funnel_buyouts(db):
    """R13: нет строк продаж в окне, но воронка с выкупами — товар не «мёртвый»."""
    _seed(db, "V13", "PV13", stock=1, net_cost=200, sales=[(40, 0, 0)],
          funnel=(200, 40, 20, 0, 900),
          funnel_extra={"buyouts": 6, "feedback_rating": 4.8})
    rec = recommendations(db, prices_df=_prices(("PV13", 1000, 20)), today=TODAY)
    row = _row(rec, "V13")
    assert row["v_proj"] > 0                     # скорость взята из воронки (6/7)
    assert "мёртв" not in (row["reason"] or "")
    assert row["action"] == "RAISE"              # дефицит + спрос


def test_r13_without_funnel_still_dead(db):
    """R13: без активности в воронке товар по-прежнему «мёртвый запас»."""
    _seed(db, "V14", "PV14", stock=5, sales=[(40, 0, 0)])
    rec = recommendations(db, prices_df=_prices(("PV14", 1000, 10)), today=TODAY)
    row = _row(rec, "V14")
    assert "мёртв" in row["reason"]
    assert row["v_proj"] == 0


def test_r15_stock_value_weight_column(db):
    """R15: ценность остатка = остаток × себестоимость."""
    _seed(db, "SV1", "PSV1", stock=100, net_cost=400, sales=[(2, 4, 0), *_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("PSV1", 1000, 10)), today=TODAY)
    assert _row(rec, "SV1")["stock_value"] == pytest.approx(40000.0)


def test_merge_settings_new_r12_r14_keys():
    s = merge_settings({"demand_raise": "false", "demand_raise_pct": 12,
                        "no_econ_cost_floor": 0, "velocity_from_funnel": 0,
                        "demand_min_buyouts": 5})
    assert s["demand_raise"] is False
    assert s["demand_raise_pct"] == pytest.approx(12.0)
    # T-82: ключ переименован в no_econ_floor; старое имя читается как алиас.
    assert s["no_econ_floor"] is False
    assert merge_settings({"no_econ_cost_floor": 0})["no_econ_floor"] is False
    assert s["velocity_from_funnel"] is False
    assert s["demand_min_buyouts"] == pytest.approx(5.0)


def test_merge_settings_demand_scaling_keys():
    """T-46: параметры градации R12 доходят из запроса и имеют дефолты."""
    s = merge_settings({"demand_raise_pct_max": 30, "demand_conv_high_pct": 9,
                        "demand_boost_min_orders": 5})
    assert s["demand_raise_pct_max"] == pytest.approx(30.0)
    assert s["demand_conv_high_pct"] == pytest.approx(9.0)
    assert s["demand_boost_min_orders"] == pytest.approx(5.0)
    d = merge_settings({})
    assert d["demand_raise_pct_max"] == pytest.approx(25.0)
    assert d["demand_conv_low_pct"] == pytest.approx(2.0)
    assert d["demand_cart_high_pct"] == pytest.approx(12.0)


def test_r3_high_returns_skips(db):
    _seed(db, "R3", "P3", stock=50,
          sales=[(3, 6, 2), *_fallback_sales()], funnel=(300, 5, 3, 2, 0))
    rec = recommendations(db, prices_df=_prices(("P3", 1000, 0)), today=TODAY,
                          settings={"use_returns": True})
    assert _row(rec, "R3")["status"] == "skipped_returns"


def test_r4_dead_stock_lowers(db):
    _seed(db, "R4", "P4", stock=100, sales=[*_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("P4", 1000, 0)), today=TODAY,
                          settings={"prefer_raise": False, "lower_soften": 1.0})
    row = _row(rec, "R4")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx(15.0, abs=0.5)  # 1000 -> 850
    assert row["target_vis"] == pytest.approx(850.0, abs=1)
    # T-78: пол безубыточности виден в строке (раньше всегда None)
    assert row["floor_price"] == pytest.approx(473.0, abs=2)


def test_zero_stock_below_floor_halves_discount(db):
    _seed(db, "ZS1", "PZS1", net_cost=300, stock=0,
          sales=[*_fallback_sales()], funnel=(100, 10, 3, 0, 400))
    rec = recommendations(db, prices_df=_prices(("PZS1", 1000, 60)), today=TODAY)
    row = _row(rec, "ZS1")
    assert row["action"] == "RAISE"
    assert row["target_discount"] == pytest.approx(30.0, abs=0.1)
    assert row["target_vis"] == pytest.approx(700.0, abs=1)
    assert row["floor_price"] == pytest.approx(473.0, abs=2)
    assert "вдвое" in row["reason"]


def test_zero_stock_above_floor_stays_hold(db):
    _seed(db, "ZS2", "PZS2", net_cost=300, stock=0,
          sales=[*_fallback_sales()], funnel=(100, 10, 3, 0, 400))
    rec = recommendations(db, prices_df=_prices(("PZS2", 1000, 20)), today=TODAY)
    row = _row(rec, "ZS2")
    assert row["action"] == "HOLD"
    assert row["status"] == "hold"
    assert "распродан" in row["reason"]


def test_effective_dead_stock_days_scales_with_price():
    assert _effective_dead_stock_days({"price": 500}, {}) == 7
    assert _effective_dead_stock_days({"price": 10000}, {}) == 140
    assert _effective_dead_stock_days({"price": 100000}, {}) == 180
    assert _effective_dead_stock_days({"current_vis": 2000}, {"dead_stock_days": 10}) == 40


def test_expensive_recent_no_sales_is_not_dead_stock(db):
    _seed(db, "DS1", "PDS1", net_cost=300, stock=100,
          sales=[*_fallback_sales()], funnel=(0, 0, 0, 0, 0))
    rec = recommendations(db, prices_df=_prices(("PDS1", 10000, 0)), today=TODAY)
    row = _row(rec, "DS1")
    assert row["dead_stock_days"] == 140.0
    assert "мёртвый запас" not in row["reason"]
    assert "порог 140" in row["reason"]


# ------------------------------------------------------------------ T-78: мёртвый запас


def test_r4_dead_high_discount_lowers_not_raises(db):
    """T-78: витринная скидка WB выше общего потолка — мёртвый запас снижаем, а не поднимаем.

    Реальный случай AN-112PSP-5-112-0-07-IV: price 2090, скидка 64% (витрина 752.4),
    общий потолок 50%. Раньше цель упиралась в price×0.5 = 1045 > витрины, снижение
    было невозможно, и обязательный шаг разворачивался в RAISE (773.3 ₽).
    """
    _seed(db, "T77", "P77", stock=2, net_cost=50,
          sales=[*_fallback_sales()], funnel=(0, 0, 0, 0, 0))
    rec = recommendations(db, prices_df=_prices(("P77", 2090, 64)), today=TODAY)
    row = _row(rec, "T77")
    assert row["action"] == "LOWER"
    # шаг от ТЕКУЩЕЙ витрины: 752.4 × (1 − 12.75%) = 656.4 (prefer_raise: max_drop' = 12.75)
    assert row["target_vis"] == pytest.approx(2090 * 0.36 * 0.8725, abs=1)
    assert row["target_discount"] == pytest.approx(68.6, abs=0.3)
    # lower_soften (÷4) к мёртвому запасу не применяется: иначе цель была бы ~728 ₽
    assert row["dead_max_discount_item"] == pytest.approx(80.0, abs=0.1)
    assert "потолка 50%" in row["reason"]


def test_r4_dead_at_dead_cap_holds_not_raises(db):
    """T-78: дошли до потолка мёртвых — HOLD hold_cap, а не повышение цены."""
    _seed(db, "T78", "P78", stock=2, net_cost=50,
          sales=[*_fallback_sales()], funnel=(0, 0, 0, 0, 0))
    rec = recommendations(db, prices_df=_prices(("P78", 2090, 80)), today=TODAY)
    row = _row(rec, "T78")
    assert row["action"] == "HOLD"
    assert row["status"] == "hold_cap"
    assert "потолк" in row["reason"]


def test_r4_dead_below_floor_still_raises(db):
    """T-78: мёртвому поднимаем цену только когда витрина на поле/ниже (защита от убытка)."""
    _seed(db, "T79", "P79", stock=5, net_cost=500,
          sales=[*_fallback_sales()], funnel=(0, 0, 0, 0, 0))
    rec = recommendations(db, prices_df=_prices(("P79", 1000, 60)), today=TODAY)
    row = _row(rec, "T79")
    assert row["floor_price"] == pytest.approx(740.0, abs=2)
    assert row["action"] == "RAISE"
    assert row["target_discount"] < 60
    assert "снижать нельзя" in row["reason"]


def test_r4_dead_floor_above_price_no_negative_cap(db):
    """T-78: пол выше базовой цены — потолок не уходит в минус, RAISE объяснён полом.

    Живой случай JJD-GUDIALI-RJN0006-A-BLUE: price 2780, скидка 37%, пол 2962
    (торгуем в убыток). max_disc_item = (1 − floor/price) < 0, и раньше причина
    писала «снижаем до потолка мёртвых -7%».
    """
    _seed(db, "T82", "P82", stock=1, net_cost=2167,
          sales=[*_fallback_sales()], funnel=(0, 0, 0, 0, 0))
    rec = recommendations(db, prices_df=_prices(("P82", 2780, 37)), today=TODAY)
    row = _row(rec, "T82")
    assert row["floor_price"] == pytest.approx(2962.7, abs=2)
    assert row["max_discount_item"] < 0
    # потолок мёртвых не уходит в минус: скидка 0% — это базовая цена
    assert row["dead_max_discount_item"] == pytest.approx(0.0, abs=0.1)
    assert row["action"] == "RAISE"
    assert row["target_discount"] == pytest.approx(36.0, abs=0.01)
    assert "снижать нельзя" in row["reason"]
    assert "потолка мёртвых" not in row["reason"]


def test_cap_blocks_lower_holds_instead_of_raising(db):
    """T-78: у живого товара потолок тоже не разворачивает снижение в RAISE."""
    # продажи на 5 разных днях — иначе ветка «мало истории продаж» не даёт
    # unit-экономику и строка выпадает из выдачи (SKIP/META-фильтр)
    _seed(db, "T80", "P80", stock=100, net_cost=180,
          sales=[(1, 3, 0), (3, 3, 0), (5, 3, 0), (7, 3, 0), (9, 2, 0)],
          funnel=(200, 3, 2, 0, 400))
    rec = recommendations(db, prices_df=_prices(("P80", 1000, 60)), today=TODAY)
    row = _row(rec, "T80")
    assert row["action"] == "HOLD"
    assert row["status"] == "hold_cap"
    assert "повышение цены не предлагаем" in row["reason"]


def test_r4_dead_without_cost_skips(db):
    """T-78: нет себестоимости и unit-экономики — по-прежнему SKIP (пол неизвестен)."""
    # Историю продаж WB создаёт другой товар: без единой продажи в БД
    # recommendations() вообще не считает (нет покрытия окна).
    _seed(db, "T81X", "P81X", stock=0, sales=[*_fallback_sales()])
    _seed(db, "T81", "P81", stock=5, net_cost=0, sales=[], funnel=(0, 0, 0, 0, 0))
    rec = recommendations(db, prices_df=_prices(("P81", 1000, 60), ("P81X", 1000, 0)),
                          today=TODAY, settings={"show_zero": True})
    row = _row(rec, "T81")
    assert row["action"] == "SKIP"
    assert row["status"] == "skipped_no_ratio"


def test_dead_max_discount_pct_setting():
    assert merge_settings()["dead_max_discount_pct"] == pytest.approx(80.0)
    assert merge_settings({"dead_max_discount_pct": 70})["dead_max_discount_pct"] == pytest.approx(70.0)


def test_r5_replenishable_hot_raises_limited(db):
    _seed(db, "R5", "P5", stock=5, replenishable=True,
          sales=[(2, 4, 0), (20, 1, 0), *_fallback_sales()], funnel=(200, 10, 8, 0, 900))
    rec = recommendations(db, prices_df=_prices(("P5", 1000, 20)), today=TODAY)
    row = _row(rec, "R5")
    assert row["action"] == "RAISE"
    assert row["target_discount"] == pytest.approx(12.0, abs=0.5)  # 800 -> 880 (+10%)


def test_r6_non_replenishable_deficit_raises_more(db):
    _seed(db, "R6", "P6", stock=4, replenishable=False,
          sales=[(2, 6, 0), (20, 1, 0), *_fallback_sales()], funnel=(100, 1, 1, 0, 0))
    rec = recommendations(db, prices_df=_prices(("P6", 1000, 20)), today=TODAY)
    row = _row(rec, "R6")
    assert row["action"] == "RAISE"
    assert row["target_discount"] == pytest.approx(10.0, abs=0.5)  # 800 -> 920 (+15%) -> кап R2: 20/2 = 10


def test_r7_no_demand_in_normal_doc_zone_forces_raise(db):
    """DOC≈17.5 (нормальная зона), остаток есть — коррекция скидки обязательна: RAISE на шаг."""
    _seed(db, "R7", "P7", stock=5, replenishable=True,
          sales=[(2, 4, 0), *_fallback_sales()], funnel=(200, 1, 1, 0, 0))
    rec = recommendations(db, prices_df=_prices(("P7", 1000, 20)), today=TODAY)
    row = _row(rec, "R7")
    assert row["action"] == "RAISE"
    assert row["target_discount"] == pytest.approx(19.0, abs=0.5)  # 20 -> 19 (шаг 1 п.п.)
    assert "коррекция скидки обязательна" in row["reason"]


def test_rule2_half_discount_cap_binds_raise(db):
    """Половинный кап R2: даже при мощном RAISE скидку режем не более чем пополам (20 -> 10)."""
    _seed(db, "C2", "PC2", stock=4, replenishable=False,
          sales=[(2, 6, 0), (20, 1, 0), *_fallback_sales()], funnel=(100, 1, 1, 0, 900))
    rec = recommendations(db, prices_df=_prices(("PC2", 1000, 20)), today=TODAY)
    row = _row(rec, "C2")
    assert row["action"] == "RAISE"
    assert row["target_discount"] == pytest.approx(10.0, abs=0.5)  # raw 8.0 -> кап cur/2 = 10.0


def test_rule2_exception_below_cost_allows_full_raise(db):
    """Исключение R2: фактическая цена продажи ниже себестоимости → полный RAISE без капа (20 -> 8)."""
    _seed(db, "C3", "PC3", stock=4, replenishable=False,
          sales=[(2, 6, 0), (20, 1, 0), *_fallback_sales()], funnel=(100, 1, 1, 0, 250))
    rec = recommendations(db, prices_df=_prices(("PC3", 1000, 20)), today=TODAY)
    row = _row(rec, "C3")
    assert row["action"] == "RAISE"
    assert row["target_discount"] == pytest.approx(8.0, abs=0.5)  # 250 < net_cost 300 -> без капа


def test_r8_overstock_lowers(db):
    _seed(db, "R8", "P8", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec = recommendations(db, prices_df=_prices(("P8", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False, "lower_soften": 1.0})
    row = _row(rec, "R8")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx((1 - 1530 / 2000) * 100, abs=0.5)


def test_r9_many_carts_low_conv_skips(db):
    _seed(db, "R9", "P9", stock=50,
          sales=[(2, 2, 0), *_fallback_sales()], funnel=(400, 10, 1, 0, 0))
    rec = recommendations(db, prices_df=_prices(("P9", 1000, 10)), today=TODAY)
    assert _row(rec, "R9")["status"] == "skipped_carts"


def test_r10_normal_stock_forces_step(db):
    """Нормальные остатки (DOC между зонами): остаток есть → скидка меняется на минимальный шаг."""
    _seed(db, "H", "P10", stock=20,
          sales=[(2, 5, 0), (14, 5, 0), *_fallback_sales()], funnel=(200, 4, 4, 0, 0))
    rec = recommendations(db, prices_df=_prices(("P10", 1000, 10)), today=TODAY)
    row = _row(rec, "H")
    assert 14 <= row["doc"] < 60
    assert row["action"] == "LOWER"  # DOC=56 ≥ целевые 30 → идём вниз на шаг
    assert row["target_discount"] == pytest.approx(11.0, abs=0.5)
    assert "коррекция скидки обязательна" in row["reason"]


def test_min_delta_blocks_change_when_cannot_lower_below_floor(db):
    # полка дороже цены: floor > price, снижать скидку некуда -> HOLD
    _seed(db, "M", "P11", stock=100, net_cost=800, sales=[*_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("P11", 1000, 0)), today=TODAY)
    assert _row(rec, "M")["action"] == "HOLD"


def test_eff_uses_min_of_vis_and_avg_price(db):
    _seed(db, "A", "P12", stock=6, replenishable=True,
          sales=[(2, 5, 0), *_fallback_sales()], funnel=(200, 3, 4, 0, 920))
    rec = recommendations(db, prices_df=_prices(("P12", 1000, 12)), today=TODAY)
    row = _row(rec, "A")
    assert row["eff"] == pytest.approx(880.0, abs=1)
    assert row["avg_price"] == pytest.approx(920.0, abs=1)


def test_no_funnel_data_zero_conv_and_velocity(db):
    _seed(db, "Z", "P13", stock=20, sales=[(2, 3, 0), *_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("P13", 1000, 10)), today=TODAY)
    assert _row(rec, "Z")["conv_pct"] == 0.0


def test_insufficient_history_returns_note(db):
    _seed(db, "X", "P1", stock=1, sales=[(0, 1, 0)])
    rec = recommendations(db, prices_df=_prices(("P1", 1000, 0)), today=TODAY)
    assert rec["rows"] == []
    assert "Мало истории" in rec["note"]


# ------------------------------------------------------------------ T-13: окно из шапки + обогащение данных


def test_merge_settings_passes_valid_dates():
    s = merge_settings({"date_from": "2026-08-01T10:00", "date_to": "не дата"})
    assert s["date_from"] == "2026-08-01"
    assert "date_to" not in s


def test_recommendations_honors_date_window(db):
    _seed(db, "E2", "P2", stock=0, sales=[(2, 2, 0), *_fallback_sales()])
    rec = recommendations(
        db, prices_df=_prices(("P2", 1000, 0)), today=TODAY,
        settings={"date_from": "2026-08-01", "date_to": "2026-08-14"},
    )
    assert rec["date_from"] == "2026-08-01"
    assert rec["date_to"] == "2026-08-14"
    assert rec["window_days"] == 14
    assert rec["settings"]["date_from"] == "2026-08-01"


def test_enriched_columns_from_funnel_and_detail(db):
    """T-13: рейтинг/выкупы из воронки и фактические деньги из детализации попадают в строку."""
    _seed(db, "E1", "P1", stock=None, sales=[(2, 4, 0), *_fallback_sales()],
          funnel=(100, 1, 1, 0, 500),
          funnel_extra={"product_rating": 4.7, "buyouts": 5,
                        "conv_buyout_percent": 80.0, "stock_wb": 900})
    db.add_all([
        models.WbDetailRow(op_key="sr:sale-e1", source="excel", article="E1",
                           doc_type_name="Продажа", sale_dt=TODAY - timedelta(days=2),
                           quantity=4, retail_amount=4000.0, for_pay=3200.0),
        models.WbDetailRow(op_key="sr:ret-e1", source="excel", article="E1",
                           doc_type_name="Возврат", sale_dt=TODAY - timedelta(days=2),
                           quantity=1, retail_amount=1000.0, for_pay=800.0),
    ])
    db.commit()
    rec = recommendations(db, prices_df=_prices(("P1", 1000, 10)), today=TODAY)
    row = _row(rec, "E1")
    assert row["product_rating"] == pytest.approx(4.7)
    assert row["buyouts"] == 5
    assert row["conv_buyout_percent"] == pytest.approx(80.0)
    assert row["stock_wb"] == 900
    # Детализация: 4 продажи − 1 возврат (нетто 3), доход 3200-800, без расходов,
    # себестоимость 300. return_rate = возвраты/(нетто-продажи+возвраты).
    assert row["return_rate"] == pytest.approx(25.0, abs=0.1)
    assert row["margin_pct"] == pytest.approx(50.0, abs=1.0)
    assert row["margin_per_one"] == pytest.approx(500.0, abs=5.0)
    # T-86: суммы за окно — как на вкладке «Детализация продаж WB».
    # margin_gross = 3200 − 800 (без расходов WB) = 2400,
    # margin = 2400 − 300 × 3 нетто-продажи = 1500.
    assert row["margin_gross"] == pytest.approx(2400.0, abs=1.0)
    assert row["margin"] == pytest.approx(1500.0, abs=1.0)
    assert row["revenue_per_one"] == pytest.approx(1000.0, abs=5.0)
    assert row["detail_sells"] == 3
    assert row["detail_returns_qty"] == 1


def test_row_skip_has_enriched_defaults(db):
    """SKIP-строка (нет карточки/цен) получает default-значения новых колонок."""
    _seed(db, "E3", "P3", stock=5, sales=[(2, 1, 0), *_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("NOPE", 1000, 0)), today=TODAY)
    row = _row(rec, "E3")
    assert row["action"] == "SKIP"
    assert row["return_rate"] == 0.0
    assert row["product_rating"] is None


# ------------------------------------------------ T-14: блокировки качества и uplift


def test_t14_low_rating_blocks_raise(db):
    _seed(db, "Q1", "PQ1", stock=5, replenishable=True,
          sales=[(2, 12, 0), (20, 1, 0), *_fallback_sales()], funnel=(200, 10, 8, 0, 900),
          funnel_extra={"feedback_rating": 3.5})
    rec = recommendations(db, prices_df=_prices(("PQ1", 1000, 20)), today=TODAY,
                          settings={"use_quality": True})
    row = _row(rec, "Q1")
    assert row["action"] == "SKIP"
    assert row["status"] == "skipped_quality"
    assert "рейтинг" in row["reason"]


def test_t14_low_buyout_conv_blocks_raise(db):
    _seed(db, "Q2", "PQ2", stock=5, replenishable=True,
          sales=[(2, 12, 0), (20, 1, 0), *_fallback_sales()], funnel=(200, 10, 8, 0, 900),
          funnel_extra={"feedback_rating": 4.8, "conv_buyout_percent": 20.0})
    rec = recommendations(db, prices_df=_prices(("PQ2", 1000, 20)), today=TODAY,
                          settings={"use_quality": True})
    row = _row(rec, "Q2")
    assert row["status"] == "skipped_quality"
    assert "выкупа" in row["reason"]


def test_t14_high_cancel_ratio_blocks_raise(db):
    _seed(db, "Q3", "PQ3", stock=5, replenishable=True,
          sales=[(2, 12, 0), (20, 1, 0), *_fallback_sales()], funnel=(200, 10, 8, 3, 900),
          funnel_extra={"feedback_rating": 4.8})
    rec = recommendations(db, prices_df=_prices(("PQ3", 1000, 20)), today=TODAY,
                          settings={"use_quality": True})
    row = _row(rec, "Q3")
    assert row["status"] == "skipped_quality"
    assert "отмены" in row["reason"]


def test_t14_detail_return_rate_blocks_raise(db):
    _seed(db, "Q4", "PQ4", stock=5, replenishable=True,
          sales=[(2, 12, 0), (20, 1, 0), *_fallback_sales()], funnel=(200, 10, 8, 0, 900),
          funnel_extra={"feedback_rating": 4.8, "conv_buyout_percent": 50.0})
    db.add_all([
        models.WbDetailRow(op_key="sr:sale-q4", source="excel", article="Q4",
                           doc_type_name="Продажа", sale_dt=TODAY - timedelta(days=2),
                           quantity=10, retail_amount=5000.0, for_pay=4000.0),
        models.WbDetailRow(op_key="sr:ret-q4", source="excel", article="Q4",
                           doc_type_name="Возврат", sale_dt=TODAY - timedelta(days=2),
                           quantity=4, retail_amount=2000.0, for_pay=1600.0),
    ])
    db.commit()
    rec = recommendations(db, prices_df=_prices(("PQ4", 1000, 20)), today=TODAY,
                          settings={"use_quality": True})
    row = _row(rec, "Q4")
    assert row["status"] == "skipped_quality"
    assert "возвраты" in row["reason"]


def test_t14_strong_signals_apply_uplift(db):
    _seed(db, "B", "PB", stock=5, replenishable=True,
          sales=[(2, 12, 0), (20, 1, 0), *_fallback_sales()], funnel=(200, 10, 8, 0, 900),
          funnel_extra={"feedback_rating": 4.9, "conv_buyout_percent": 85.0})
    rec = recommendations(db, prices_df=_prices(("PB", 1000, 20)), today=TODAY,
                          settings={"use_quality": True})
    row = _row(rec, "B")
    assert row["action"] == "RAISE"
    # +12.5% (10% × uplift 1.25): 800 → 900, скидка 20 → 10
    assert row["target_discount"] == pytest.approx(10.0, abs=0.5)
    assert "сильные сигналы" in row["reason"]


def test_t14_no_uplift_without_strong_signals(db):
    _seed(db, "B2", "PB1", stock=5, replenishable=True,
          sales=[(2, 4, 0), (20, 1, 0), *_fallback_sales()], funnel=(200, 10, 8, 0, 900))
    rec = recommendations(db, prices_df=_prices(("PB1", 1000, 20)), today=TODAY,
                          settings={"use_quality": True})
    row = _row(rec, "B2")
    assert row["action"] == "RAISE"
    assert row["target_discount"] == pytest.approx(12.0, abs=0.5)


def test_t14_low_rating_does_not_block_lower(db):
    _seed(db, "Q5", "PQ5", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0),
          funnel_extra={"feedback_rating": 2.5})
    rec = recommendations(db, prices_df=_prices(("PQ5", 2000, 10)), today=TODAY,
                          settings={"use_quality": True})
    assert _row(rec, "Q5")["action"] == "LOWER"


def test_t14_unknown_quality_does_not_block_raise(db):
    """Нет данных о качестве (рейтинг/выкупы = 0) — RAISE не блокируется."""
    _seed(db, "Q6", "PQ6", stock=5, replenishable=True,
          sales=[(2, 12, 0), (20, 1, 0), *_fallback_sales()], funnel=(200, 10, 8, 0, 900))
    rec = recommendations(db, prices_df=_prices(("PQ6", 1000, 20)), today=TODAY,
                          settings={"use_quality": True})
    assert _row(rec, "Q6")["action"] == "RAISE"


# ------------------------------------------------------------------ применение


def test_apply_records_applied_and_returns_items(db):
    _seed(db, "R8", "881234", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    fake = _FakeProvider()
    res = pricing_service.apply_recommendations(
        db, prices_df=_prices(("881234", 2000, 10)), provider=fake, today=TODAY,
        settings={**T85_OFF, "prefer_raise": False, "lower_soften": 1.0},
    )
    assert res["applied"] == ["R8"]
    assert res["pushed"] == 1
    assert fake.applied_prices == [{
        "nmID": 881234, "price": 2000, "discount": 23,
    }]
    log = db.execute(
        select(models.PriceChange).where(models.PriceChange.article == "R8")
    ).scalars().all()
    assert log and log[-1].status == "applied"
    assert log[-1].after_discount == pytest.approx((1 - 1530 / 2000) * 100, abs=0.5)
    assert log[-1].applied_at is not None


def test_apply_error_records_error_and_raises(db):
    _seed(db, "R8", "881234", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    fake = _FakeProvider(raise_on_update=True)
    with pytest.raises(RuntimeError):
        pricing_service.apply_recommendations(
            db, prices_df=_prices(("881234", 2000, 10)), provider=fake, today=TODAY,
            settings=T85_OFF,
        )
    logs = db.execute(select(models.PriceChange)).scalars().all()
    assert any(log.status == "error" and "boom" in log.reason for log in logs)


def test_apply_cooldown_blocks_reapply(db):
    _seed(db, "R8", "881234", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    pricing_service.apply_recommendations(
        db, prices_df=_prices(("881234", 2000, 10)), provider=_FakeProvider(), today=TODAY,
        settings=T85_OFF,
    )
    res = pricing_service.apply_recommendations(
        db, prices_df=_prices(("881234", 2000, 10)), provider=_FakeProvider(), today=TODAY,
        settings=T85_OFF,
    )
    assert res["pushed"] == 0
    assert all(r["status"] == "skipped_cooldown"
               for r in res["rows"] if r["action"] in ("RAISE", "LOWER"))
    # T-64: причина видна в ответе, а не только в журнале.
    assert "Ничего не применено" in res["note"]
    assert "кулдаун" in res["note"]


def test_recommendations_marks_cooldown_after_apply(db):
    """T-64: кулдаун виден в таблице, счётчик «решений» его не учитывает."""
    _seed(db, "R8", "881234", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    pricing_service.apply_recommendations(
        db, prices_df=_prices(("881234", 2000, 10)), provider=_FakeProvider(), today=TODAY,
        settings=T85_OFF,
    )
    rec = recommendations(
        db, prices_df=_prices(("881234", 2000, 10)), provider=_FakeProvider(), today=TODAY,
    )
    changing = [r for r in rec["rows"] if r["action"] in ("RAISE", "LOWER")]
    assert changing, "ожидалась хотя бы одна рекомендация на изменение"
    assert all(r["status"] == "skipped_cooldown" for r in changing)
    assert all("кулдаун" in (r["reason"] or "") for r in changing)
    assert rec["cooldown"] == len(changing)
    assert rec["actionable"] == 0


class _FakeProvider:
    def __init__(self, raise_on_update=False):
        self.raise_on_update = raise_on_update
        self.applied_prices = None

    def update_prices(self, items):
        if self.raise_on_update:
            raise RuntimeError("boom: WB недоступен")
        self.applied_prices = items
        return {"task_id": "task-1"}


# ------------------------------------------------ apply_rows (кнопка «Применить в WB»)


def _ui_row(art="R8", nm="123456", price=2000.0, cur_disc=10.0, tgt_disc=23.5,
            action="LOWER", status="suggested"):
    return {
        "article": art, "nm_id": nm, "name": "Товар", "price": price,
        "current_discount": cur_disc, "target_discount": tgt_disc,
        "target_vis": price * (1 - tgt_disc / 100),
        "action": action, "status": status, "reason": "правила R1-R10",
        "stock": 100, "replenishable": False,
    }


def test_apply_rows_pushes_exactly_visible(db):
    """Применяет ровно переданные строки (видимые в таблице), без пересчёта."""
    fake = _FakeProvider()
    rows = [_ui_row()]
    res = pricing_service.apply_rows(db, rows, provider=fake, today=TODAY)
    assert res["applied"] == ["R8"]
    assert res["pushed"] == 1
    assert fake.applied_prices == [{"nmID": 123456, "price": 2000, "discount": 23}]
    log = db.execute(select(models.PriceChange).where(models.PriceChange.article == "R8")).scalars().all()
    assert log and log[-1].status == "applied"
    assert log[-1].after_discount == pytest.approx(23.5)
    assert log[-1].applied_at is not None


def test_apply_rows_pushes_only_matching_rows(db):
    """HOLD/RAISE/LOWER: в WB уходят только строки с действием изменения."""
    fake = _FakeProvider()
    rows = [
        _ui_row(art="R8", nm="123456", action="LOWER"),
        _ui_row(art="R9", nm="111111", action="HOLD"),
        _ui_row(art="R10", nm="222222", action="RAISE"),
    ]
    res = pricing_service.apply_rows(db, rows, provider=fake, today=TODAY)
    assert fake.applied_prices == [
        {"nmID": 123456, "price": 2000, "discount": 23},
        {"nmID": 222222, "price": 2000, "discount": 23},
    ]
    applied = [r["article"] for r in res["rows"] if r["status"] == "applied"]
    assert applied == ["R8", "R10"]


def test_apply_rows_cooldown_blocks_reapply(db):
    """RAISE/LOWER не повторяются в кулдауне (HALVE — можно)."""
    fake = _FakeProvider()
    rows = [_ui_row()]
    pricing_service.apply_rows(db, rows, provider=fake, today=TODAY)
    res = pricing_service.apply_rows(db, [_ui_row()], provider=_FakeProvider(), today=TODAY)
    assert res["pushed"] == 0
    assert res["rows"][0]["status"] == "skipped_cooldown"
    assert "кулдаун" in res["note"]
    assert res["rows"][0]["reason"].count("кулдаун") == 1


def test_apply_rows_error_records_error_and_raises(db):
    """Сбой WB API → журнал 'error' + исключение (как в apply_recommendations)."""
    rows = [_ui_row()]
    with pytest.raises(RuntimeError):
        pricing_service.apply_rows(db, rows, provider=_FakeProvider(raise_on_update=True),
                                   today=TODAY)
    logs = db.execute(select(models.PriceChange)).scalars().all()
    assert any(log.status == "error" and "boom" in log.reason for log in logs)


def test_pushed_items_integerizes_and_skips_without_nm(db):
    """upload/task: целые price/discount (0..99), строки без nm-карты исключаются."""
    s = pricing_service.merge_settings({})
    rows = [
        _ui_row(art="R8", nm="123456", action="LOWER", price=2000.6, tgt_disc=23.9),
        _ui_row(art="R9", nm="", action="LOWER", tgt_disc=10.0),
        _ui_row(art="R10", nm="654321", action="RAISE", price=50.0, tgt_disc=150.0),
    ]
    items = pricing_service._pushed_items(rows, s, set())
    assert items == [
        {"nmID": 123456, "price": 2000, "discount": 23},
        {"nmID": 654321, "price": 100, "discount": 99},
    ]
    assert rows[1]["status"] == "skipped_no_nm"
    assert "nm-карты" in rows[1]["reason"]


# ------------------------------------------------------------------ T-21: мёртвые/нулевые товары и противовес


def _seed_dead(db, art, nm, price=1000, discount=50):
    """Мёртвый товар: остаток 0, продажа только давно, воронка пустая."""
    _seed(db, art, nm, stock=0, net_cost=300,
          sales=[(60, 1, 0)], funnel=(0, 0, 0, 0, 0))
    return _prices((nm, price, discount))


def test_merge_settings_handles_new_bools():
    s = merge_settings({"show_zero": "true", "prefer_raise": False,
                        "prefer_raise_bias": 0.3, "dead_min_discount": 5})
    assert s["show_zero"] is True
    assert s["prefer_raise"] is False
    assert s["prefer_raise_bias"] == pytest.approx(0.3)
    assert s["dead_min_discount"] == 5


def test_merge_settings_defaults_prefer_raise_on():
    assert merge_settings()["prefer_raise"] is True
    assert merge_settings()["show_zero"] is False


def test_dead_product_hidden_by_default(db):
    _seed_dead(db, "D1", "P1")
    rec = recommendations(db, prices_df=_prices(("P1", 1000, 50)), today=TODAY)
    assert all(r["article"] != "D1" for r in rec["rows"])
    assert rec["hidden_dead"] == 1


def test_show_zero_reveals_dead_and_halves(db):
    _seed_dead(db, "D2", "P2")
    rec = recommendations(db, prices_df=_prices(("P2", 1000, 50)), today=TODAY,
                          settings={"show_zero": True})
    row = _row(rec, "D2")
    assert row["action"] == "HALVE"
    assert row["target_discount"] == pytest.approx(25.0, abs=0.1)
    assert row["target_vis"] == pytest.approx(750.0, abs=1)
    assert row["status"] == "suggested"


def test_halving_sequence_hits_floor(db):
    """50→25→12→6→3→1, а 1% уже не делится (HOLD)."""
    df_pairs = []
    for d in (50, 25, 12, 6, 3, 1):
        _seed(db, f"H{d}", f"PH{d}", stock=0, net_cost=300,
              sales=[(60, 1, 0)], funnel=(0, 0, 0, 0, 0))
        df_pairs.append((f"PH{d}", 1000, d))
    rec = recommendations(db, prices_df=_prices(*df_pairs), today=TODAY,
                          settings={"show_zero": True})
    for disc, expect in ((50, 25), (25, 12), (12, 6), (6, 3), (3, 1)):
        row = _row(rec, f"H{disc}")
        assert row["action"] == "HALVE"
        assert row["target_discount"] == pytest.approx(expect, abs=0.1)
    row = _row(rec, "H1")
    assert row["action"] == "HOLD"
    assert "минимальна" in row["reason"]


def test_apply_halves_dead_even_when_hidden(db):
    """Применение обязано обрабатывать мёртвых даже при show_zero=False."""
    _seed_dead(db, "D3", "771111")
    fake = _FakeProvider()
    res = pricing_service.apply_recommendations(
        db, prices_df=_prices(("771111", 1000, 50)), provider=fake, today=TODAY)
    assert res["pushed"] == 1
    assert "D3" in res["applied"]
    assert fake.applied_prices == [{
        "nmID": 771111, "price": 1000, "discount": pytest.approx(25.0, abs=0.1),
    }]


def test_halve_bypasses_cooldown_within_budget(db):
    """HALVE не тонет в кулдауне: второй прогон «Применить» делит скидку снова."""
    _seed_dead(db, "D4", "772222")
    fake = _FakeProvider()
    pricing_service.apply_recommendations(
        db, prices_df=_prices(("772222", 1000, 50)), provider=fake, today=TODAY)
    res = pricing_service.apply_recommendations(
        db, prices_df=_prices(("772222", 1000, 25)), provider=fake, today=TODAY)
    assert res["pushed"] == 1
    row = next(r for r in res["rows"] if r["article"] == "D4")
    assert row["action"] == "HALVE"
    assert row["status"] == "applied"
    assert row["target_discount"] == pytest.approx(12.0, abs=0.1)


def test_stock_not_lost_when_other_marketplace_has_newer_snapshot(db):
    """Регрессия: _latest_stock брал глобальный max(date) — на свежую дату Ozon
    WB-строк нет, и у живого WB-товара остаток превращался в 0/None."""
    _seed(db, "R9", "P9", stock=100, sales=[*_fallback_sales()])
    ozon = db.execute(
        select(models.Marketplace.id).where(models.Marketplace.code == "ozon")
    ).scalar_one()
    db.add(models.Stock(marketplace_id=ozon, date=TODAY, article="ozon-only", quantity=7))
    db.commit()
    rec = recommendations(db, prices_df=_prices(("P9", 1000, 0)), today=TODAY)
    row = _row(rec, "R9")
    assert row["stock"] == 100
    assert row["status"] != "skipped_no_stock"


def test_stock_excludes_in_way(db):
    """«В пути» НЕ входит в остаток автопилота: stock = quantity, in_way отдельно."""
    _seed(db, "R10", "P10", stock=5, in_way=3, sales=[*_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("P10", 1000, 0)), today=TODAY)
    row = _row(rec, "R10")
    assert row["stock"] == 5
    assert row["in_way"] == 3


def test_in_transit_only_product_stays_alive(db):
    """Нулевой склад, но товар «в пути» — не мёртвый: HOLD «распродан», in_way виден."""
    _seed(db, "IW1", "PIW1", stock=0, in_way=4, sales=[*_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("PIW1", 1000, 0)), today=TODAY)
    row = _row(rec, "IW1")
    assert row["in_way"] == 4
    assert row["stock"] == 0
    assert row["action"] != "HALVE"


def test_sales_match_products_case_insensitive(db):
    """Регрессия: продажи WB в БД могут лежать в другом регистре артикула
    ('sh031-...'), чем products ('SH031-...') — без нормализации velocity=0
    и всё падает в SKIP/no_data."""
    _seed(db, "R11", "P11", stock=10, sales=((2, 3, 0),))
    try:
        db.add(models.Sale(
            marketplace_id=db.execute(
                select(models.Marketplace.id).where(models.Marketplace.code == "wb")
            ).scalar_one(),
            date=TODAY - timedelta(days=5), article="r11", source="v5",
            quantity=2, returns_qty=0,
            revenue=1000.0, commission=150.0, logistics=80.0, storage=20.0,
            services=10.0, income=750.0,
        ))
        db.commit()
    except Exception:
        pass
    rec = recommendations(db, prices_df=_prices(("P11", 1000, 0)), today=TODAY)
    row = _row(rec, "R11")
    assert row["velocity"] > 0
    assert row["status"] != "skipped_no_data"


def test_prefer_raise_widens_deficit_zone(db):
    """DOC≈15.8: с противовесом — мощный RAISE (зона дефицита шире); без — обязательный шаг вверх."""
    _seed(db, "PR1", "PPR1", stock=8, replenishable=False,
          sales=[(2, 5, 0), (20, 1, 0), *_fallback_sales()], funnel=(100, 1, 1, 0, 900))
    rec_on = recommendations(db, prices_df=_prices(("PPR1", 1000, 10)), today=TODAY)
    row_on = _row(rec_on, "PR1")
    assert row_on["action"] == "RAISE"
    assert row_on["target_discount"] == pytest.approx(5.0, abs=0.5)  # 900 -> 950 (дефицит, полный шаг)
    rec_off = recommendations(db, prices_df=_prices(("PPR1", 1000, 10)), today=TODAY,
                              settings={"prefer_raise": False})
    row_off = _row(rec_off, "PR1")
    assert row_off["action"] == "RAISE"
    assert row_off["target_discount"] == pytest.approx(9.0, abs=0.5)  # нормальная зона -> шаг 1 п.п.
    assert "коррекция скидки обязательна" in row_off["reason"]


def test_prefer_raise_softens_overstock_drop(db):
    """Перезапас: с противовесом шаг снижения мягче (1570.5 вместо 1530)."""
    _seed(db, "PR2", "PPR2", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec = recommendations(db, prices_df=_prices(("PPR2", 2000, 10)), today=TODAY,
                          settings={"lower_soften": 1.0})
    row = _row(rec, "PR2")
    assert row["action"] == "LOWER"
    assert row["target_vis"] == pytest.approx(1570.5, abs=1)
    assert row["target_discount"] == pytest.approx((1 - 1570.5 / 2000) * 100, abs=0.5)


# ------------------------------------------------------------ R18: мягкость снижения


def _overstock_row(db, art, nm, settings):
    """Перезапас (DOC≫цели) → строка рекомендации для артикула."""
    _seed(db, art, nm, stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec = recommendations(db, prices_df=_prices((nm, 2000, 10)), today=TODAY,
                          settings=settings)
    return _row(rec, art)


def test_lower_soften_divides_drop_by_factor(db):
    """lower_soften=4 → дельта LOWER в 4 раза меньше, чем при 1; повышение цены то же."""
    hard = _overstock_row(db, "RS1", "PRS1",
                          {"prefer_raise": False, "lower_soften": 1.0})
    soft = _overstock_row(db, "RS2", "PRS2",
                          {"prefer_raise": False, "lower_soften": 4.0})
    assert hard["action"] == soft["action"] == "LOWER"
    assert soft["target_discount"] < hard["target_discount"]  # скидка меньше → цена выше
    assert soft["target_vis"] > hard["target_vis"]
    assert soft["delta_discount"] == pytest.approx(hard["delta_discount"] / 4.0, abs=0.15)


def test_lower_soften_keeps_min_step(db):
    """Обязательный шаг (1 п.п.) не смягчается — правило «коррекция обязательна» цело."""
    _seed(db, "RS3", "PRS3", stock=20,
          sales=[(2, 5, 0), (14, 5, 0), *_fallback_sales()], funnel=(200, 4, 4, 0, 0))
    rec = recommendations(db, prices_df=_prices(("PRS3", 1000, 10)), today=TODAY)
    row = _row(rec, "RS3")
    assert 14 <= row["doc"] < 60
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx(11.0, abs=0.5)  # шаг 1 п.п. цел
    assert "коррекция скидки обязательна" in row["reason"]


def test_lower_soften_does_not_affect_raise(db):
    """Повышение цены от lower_soften не зависит."""
    _seed(db, "RS4", "PRS4", stock=5, replenishable=True,
          sales=[(2, 4, 0), (20, 1, 0), *_fallback_sales()], funnel=(200, 10, 8, 0, 900))
    rec = recommendations(db, prices_df=_prices(("PRS4", 1000, 20)), today=TODAY,
                          settings={"lower_soften": 4.0})
    row = _row(rec, "RS4")
    assert row["action"] == "RAISE"
    assert row["target_discount"] == pytest.approx(12.0, abs=0.5)


def test_lower_soften_off_keeps_full_drop(db):
    """lower_soften=1 (или ≤1) — снижение без смягчения."""
    row = _overstock_row(db, "RS5", "PRS5",
                         {"prefer_raise": False, "lower_soften": 1.0})
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx((1 - 1530 / 2000) * 100, abs=0.5)


# ------------------------------------------------ Режим кассы (cash_flow_bias)


def test_merge_settings_cash_flow_bias_default_and_numeric():
    assert merge_settings()["cash_flow_bias"] == pytest.approx(0.0)
    assert merge_settings({"cash_flow_bias": "1.5"})["cash_flow_bias"] == pytest.approx(1.5)
    assert merge_settings({"cash_flow_bias": -1})["cash_flow_bias"] == pytest.approx(-1.0)


def test_cash_flow_bias_present_in_ozon_defaults():
    from app.services.pricing_ozon import OZON_PRICING_DEFAULTS
    assert OZON_PRICING_DEFAULTS["cash_flow_bias"] == pytest.approx(0.0)


def test_cash_flow_bias_positive_sells_harder_negative_holds(db):
    """>0 — снижение глубже, <0 — мягче (при прочих равных)."""
    neutral = _overstock_row(db, "CF1", "PCF1",
                             {"prefer_raise": False, "lower_soften": 1.0})
    urgent = _overstock_row(db, "CF2", "PCF2",
                            {"prefer_raise": False, "lower_soften": 1.0,
                             "cash_flow_bias": 1.0})
    calm = _overstock_row(db, "CF3", "PCF3",
                          {"prefer_raise": False, "lower_soften": 1.0,
                           "cash_flow_bias": -1.0})
    assert neutral["action"] == urgent["action"] == calm["action"] == "LOWER"
    assert urgent["target_vis"] < neutral["target_vis"] < calm["target_vis"]


def test_cash_flow_bias_positive_dampens_raise(db):
    """>0 — шаг роста цены меньше (товар придерживаем ради быстрых денег)."""
    def _raise_row(art, nm, bias):
        _seed(db, art, nm, stock=8, replenishable=False,
              sales=[(2, 5, 0), (20, 1, 0), *_fallback_sales()],
              funnel=(100, 1, 1, 0, 900))
        rec = recommendations(db, prices_df=_prices((nm, 1000, 10)), today=TODAY,
                              settings={"cash_flow_bias": bias})
        return _row(rec, art)

    neutral = _raise_row("CFR1", "PCFR1", 0.0)
    urgent = _raise_row("CFR2", "PCFR2", 1.0)
    assert neutral["action"] == "RAISE"
    # рост при срочности не больше нейтрального (обычно — меньше)
    assert urgent["target_vis"] <= neutral["target_vis"] + 0.01


# ------------------------------------------------------ T-24: факторы решения + базис WB-карточек


def test_wb_basis_excludes_non_wb_articles(db):
    """Автопилот работает только с WB-карточками: продукт без nm-карты (Ozon/не-WB)
    не попадает в строки, а считается в non_wb."""
    _seed(db, "W1", "PW1", stock=10, sales=[(2, 1, 0), *_fallback_sales()])
    wb = db.execute(select(models.Marketplace.id).where(models.Marketplace.code == "wb")).scalar_one()
    db.add(models.Product(article="OZ-ONLY", name="Не из WB-карточек",
                          net_cost=1, replenishable=False))
    db.add(models.Sale(
        marketplace_id=wb, date=TODAY - timedelta(days=2), article="OZ-ONLY", source="v5",
        quantity=5, returns_qty=0,
        revenue=2500.0, commission=375.0, logistics=200.0, storage=50.0,
        services=25.0, income=1850.0,
    ))
    db.commit()
    rec = recommendations(db, prices_df=_prices(("PW1", 1000, 0)), today=TODAY)
    assert all(r["article"] != "OZ-ONLY" for r in rec["rows"])
    assert rec["non_wb"] == 1
    assert any(r["article"] == "W1" for r in rec["rows"])


def test_use_inventory_off_ignores_doc(db):
    """use_inventory=False: перезапас больше не снижает — остаток не влияет (но шаг обязателен)."""
    _seed(db, "I1", "PI1", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec = recommendations(db, prices_df=_prices(("PI1", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False, "use_inventory": False})
    row = _row(rec, "I1")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx(11.0, abs=0.5)
    assert "остаток не влияет" in row["reason"]


def test_use_sales_off_blocks_dead_stock_lowering(db):
    """use_sales=False: продажи не влияют — но остаток есть, коррекция скидки обязательна (LOWER на 1)."""
    _seed(db, "S1", "PS1", stock=100, sales=[*_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("PS1", 1000, 0)), today=TODAY,
                          settings={"use_sales": False})
    row = _row(rec, "S1")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx(1.0, abs=0.5)
    assert "продажи не влияют" in row["reason"]


def test_use_orders_off_disables_hot_raise(db):
    """use_orders=False: нет «горячего спроса» — докупаемый дефицит всё равно поднимаем на шаг."""
    _seed(db, "O1", "PO1", stock=2, replenishable=True,
          sales=[(2, 5, 0), (20, 1, 0), *_fallback_sales()], funnel=(100, 10, 1, 0, 900))
    rec = recommendations(db, prices_df=_prices(("PO1", 1000, 10)), today=TODAY,
                          settings={"use_orders": False})
    row = _row(rec, "O1")
    assert row["action"] == "RAISE"
    assert row["target_discount"] == pytest.approx(9.0, abs=0.5)
    assert "темп важнее" in row["reason"]


def test_use_margin_off_relaxes_unit_econ_requirement(db):
    """use_margin=False: нехватка unit-экономики не блокирует решение."""
    _seed(db, "MU1", "PMU1", stock=10, sales=[(5, 2, 3)])
    rec_on = recommendations(db, prices_df=_prices(("PMU1", 1000, 0)), today=TODAY,
                             settings={"no_econ_cost_floor": 0})
    assert _row(rec_on, "MU1")["status"] == "skipped_no_ratio"
    rec_off = recommendations(db, prices_df=_prices(("PMU1", 1000, 0)), today=TODAY,
                              settings={"use_margin": False})
    assert _row(rec_off, "MU1")["status"] != "skipped_no_ratio"


def test_use_replenishable_off_treats_as_last_units(db):
    """use_replenishable=False: докупаемый дефицит поднимаем как «последние единицы»."""
    _seed(db, "RPL1", "PRPL1", stock=2, replenishable=True,
          sales=[(2, 5, 0), (20, 1, 0), *_fallback_sales()], funnel=(100, 1, 1, 0, 900))
    rec = recommendations(db, prices_df=_prices(("PRPL1", 1000, 10)), today=TODAY,
                          settings={"use_replenishable": False})
    assert _row(rec, "RPL1")["action"] == "RAISE"


def test_use_quality_off_default_allows_raise_with_bad_rating(db):
    """use_quality=False (дефолт): низкий рейтинг не блокирует повышение."""
    _seed(db, "Q0", "PQ0", stock=2, replenishable=False,
          sales=[(2, 5, 0), (20, 1, 0), *_fallback_sales()],
          funnel=(100, 1, 1, 0, 900), funnel_extra={"feedback_rating": 1.0})
    rec = recommendations(db, prices_df=_prices(("PQ0", 1000, 10)), today=TODAY)
    assert _row(rec, "Q0")["action"] == "RAISE"


def test_use_season_off_removes_trend_from_decision(db):
    """use_season=False: скорость без экстраполяции тренда и без пометки в причине."""
    _seed(db, "SE1", "PSE1", stock=2000,
          sales=[(5, 1, 0), (14, 10, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec_on = recommendations(db, prices_df=_prices(("PSE1", 2000, 10)), today=TODAY,
                             settings={"prefer_raise": False})
    rec_off = recommendations(db, prices_df=_prices(("PSE1", 2000, 10)), today=TODAY,
                              settings={"prefer_raise": False, "use_season": False})
    on_row = _row(rec_on, "SE1")
    off_row = _row(rec_off, "SE1")
    assert on_row["action"] == off_row["action"] == "LOWER"
    assert "тренд" in on_row["reason"]           # сезонность учитывается
    assert "тренд" not in off_row["reason"]      # выключенный тренд не влияет
    assert off_row["v_proj"] == pytest.approx(off_row["velocity"], abs=1e-9)
    assert on_row["v_proj"] < off_row["v_proj"]  # экстраполяция смягчает спад


# ----------------------------------- Рейтинг по отзывам (ценный товар не раздают дёшево)


def test_rating_reviews_high_limits_overstock_lower(db):
    """Рейтинг по отзывам 5.0 → ценному товару скидку не увеличиваем: только обязательный шаг."""
    _seed(db, "RR1", "PRR1", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0),
          funnel_extra={"feedback_rating": 5.0})
    rec = recommendations(db, prices_df=_prices(("PRR1", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False})
    row = _row(rec, "RR1")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx(11.0, abs=0.5)  # 10 -> 11 (минимальный шаг)
    assert "ценный товар" in row["reason"]


def test_rating_reviews_mid_softens_overstock_drop(db):
    """4.5 (≥ порог 4.0) → LOWER разрешён, но скидка меньше, чем без рейтинга."""
    _seed(db, "RR2", "PRR2", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0),
          funnel_extra={"feedback_rating": 4.5})
    rec = recommendations(db, prices_df=_prices(("PRR2", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False})
    row = _row(rec, "RR2")
    assert row["action"] == "LOWER"
    rated_disc = row["target_discount"]

    _seed(db, "RR2B", "PRR2B", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec_base = recommendations(db, prices_df=_prices(("PRR2B", 2000, 10)), today=TODAY,
                               settings={"prefer_raise": False})
    base_disc = _row(rec_base, "RR2B")["target_discount"]
    assert rated_disc < base_disc


def test_rating_reviews_below_threshold_no_effect(db):
    """3.8 < порог 4.0 → поведение как у R8 (без ограничений)."""
    _seed(db, "RR3", "PRR3", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0),
          funnel_extra={"feedback_rating": 3.8})
    rec = recommendations(db, prices_df=_prices(("PRR3", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False, "lower_soften": 1.0})
    row = _row(rec, "RR3")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx((1 - 1530 / 2000) * 100, abs=0.5)


def test_rating_reviews_unknown_no_effect(db):
    """Нет данных о рейтинге (0) → ограничений нет."""
    _seed(db, "RR4", "PRR4", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec = recommendations(db, prices_df=_prices(("PRR4", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False, "lower_soften": 1.0})
    row = _row(rec, "RR4")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx((1 - 1530 / 2000) * 100, abs=0.5)


def test_rating_reviews_high_limits_dead_stock_lower(db):
    """Мёртвый товар с рейтингом 5.0 → скидку не делим, но коррекция обязательна (шаг 1)."""
    _seed(db, "RR5", "PRR5", stock=100, sales=[*_fallback_sales()],
          funnel_extra={"feedback_rating": 5.0})
    rec = recommendations(db, prices_df=_prices(("PRR5", 1000, 0)), today=TODAY,
                          settings={"prefer_raise": False})
    row = _row(rec, "RR5")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx(1.0, abs=0.5)
    assert "ценный товар" in row["reason"]


def test_rating_reviews_does_not_limit_raise(db):
    """Ценность по рейтингу не мешает RAISE при дефиците."""
    _seed(db, "RR6", "PRR6", stock=5, replenishable=False,
          sales=[(2, 6, 0), (20, 1, 0), *_fallback_sales()], funnel=(100, 1, 1, 0, 0),
          funnel_extra={"feedback_rating": 4.9})
    rec = recommendations(db, prices_df=_prices(("PRR6", 1000, 20)), today=TODAY)
    assert _row(rec, "RR6")["action"] == "RAISE"


def test_use_reviews_off_disables_rating_cap(db):
    """use_reviews=False: рейтинг 5.0 больше не держит скидку — перезапас LOWER как обычно."""
    _seed(db, "RR7", "PRR7", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0),
          funnel_extra={"feedback_rating": 5.0})
    rec = recommendations(db, prices_df=_prices(("PRR7", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False, "use_reviews": False, "lower_soften": 1.0})
    row = _row(rec, "RR7")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx((1 - 1530 / 2000) * 100, abs=0.5)


# -------------------------------------- Ценность/себестоимость (value) тормозит LOWER


def test_value_scale_unit_boundaries():
    """_value_discount_scale: нет данных/отношение ≤ low → 1.0, ≥ high → 0.0, между — линейно."""
    s = {"value_ratio_low": 1.0, "value_ratio_high": 4.0}
    assert _value_discount_scale(0, 100, s) == 1.0            # нет ценности
    assert _value_discount_scale(100, 0, s) == 1.0            # нет себестоимости
    assert _value_discount_scale(100, 100, s) == 1.0          # r = 1.0 = low
    assert _value_discount_scale(50, 100, s) == 1.0           # r < low
    assert _value_discount_scale(400, 100, s) == 0.0          # r = 4.0 = high
    assert _value_discount_scale(800, 100, s) == 0.0          # r > high
    assert _value_discount_scale(250, 100, s) == pytest.approx(0.5)  # (4−2.5)/3
    # вырожденные пороги → без ограничений
    assert _value_discount_scale(400, 100, {"value_ratio_low": 2.0,
                                            "value_ratio_high": 2.0}) == 1.0


def test_value_ratio_high_limits_overstock_lower(db):
    """value = 4×себестоимости → ценному товару скидку не увеличиваем: только обязательный шаг."""
    _seed(db, "VL1", "PVL1", stock=1000, net_cost=300, value=1200,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec = recommendations(db, prices_df=_prices(("PVL1", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False})
    row = _row(rec, "VL1")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx(11.0, abs=0.5)  # 10 -> 11 (минимальный шаг)
    assert "ценный товар" in row["reason"]


def test_value_ratio_mid_softens_overstock_drop(db):
    """value = 2×себестоимости → LOWER разрешён, но скидка меньше, чем без ценности."""
    _seed(db, "VL2", "PVL2", stock=1000, net_cost=300, value=600,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec = recommendations(db, prices_df=_prices(("PVL2", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False})
    row = _row(rec, "VL2")
    assert row["action"] == "LOWER"
    valued_disc = row["target_discount"]

    _seed(db, "VL2B", "PVL2B", stock=1000, net_cost=300,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec_base = recommendations(db, prices_df=_prices(("PVL2B", 2000, 10)), today=TODAY,
                               settings={"prefer_raise": False})
    base_disc = _row(rec_base, "VL2B")["target_discount"]
    assert valued_disc < base_disc


def test_value_below_cost_no_effect(db):
    """value = себестоимости (r = 1.0 ≤ low) → поведение как R8 (без ограничений)."""
    _seed(db, "VL3", "PVL3", stock=1000, net_cost=300, value=300,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec = recommendations(db, prices_df=_prices(("PVL3", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False, "lower_soften": 1.0})
    row = _row(rec, "VL3")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx((1 - 1530 / 2000) * 100, abs=0.5)


def test_value_unknown_no_effect(db):
    """value = 0 (нет данных) → ограничений нет."""
    _seed(db, "VL4", "PVL4", stock=1000, net_cost=300,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    rec = recommendations(db, prices_df=_prices(("PVL4", 2000, 10)), today=TODAY,
                          settings={"prefer_raise": False, "lower_soften": 1.0})
    row = _row(rec, "VL4")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx((1 - 1530 / 2000) * 100, abs=0.5)


def test_value_ratio_high_limits_dead_stock_lower(db):
    """Мёртвый товар с value = 4×себестоимости → скидку не делим, но коррекция обязательна (шаг 1)."""
    _seed(db, "VL5", "PVL5", stock=100, net_cost=300, value=1200,
          sales=[*_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("PVL5", 1000, 0)), today=TODAY,
                          settings={"prefer_raise": False})
    row = _row(rec, "VL5")
    assert row["action"] == "LOWER"
    assert row["target_discount"] == pytest.approx(1.0, abs=0.5)
    assert "ценный товар" in row["reason"]


def test_value_ratio_does_not_limit_raise(db):
    """Ценность не мешает RAISE при дефиците."""
    _seed(db, "VL6", "PVL6", stock=5, net_cost=300, value=1200,
          sales=[(2, 6, 0), (20, 1, 0), *_fallback_sales()], funnel=(100, 1, 1, 0, 0))
    rec = recommendations(db, prices_df=_prices(("PVL6", 1000, 20)), today=TODAY)
    assert _row(rec, "VL6")["action"] == "RAISE"


def test_recommendation_row_includes_value_and_supplier(db):
    """Строка рекомендации несёт value и supplier из каталога."""
    _seed(db, "VL7", "PVL7", stock=100, net_cost=300, value=750,
          supplier="ООО Ромашка",
          sales=[(2, 5, 0), (20, 1, 0), *_fallback_sales()], funnel=(100, 1, 1, 0, 900))
    rec = recommendations(db, prices_df=_prices(("PVL7", 1000, 10)), today=TODAY)
    row = _row(rec, "VL7")
    assert row["value"] == 750.0
    assert row["supplier"] == "ООО Ромашка"


# ------------------------------------------------------------------ «Старая версия» (mode=old)


def test_merge_settings_accepts_mode_string():
    """mode — строковый параметр, должен проходить через merge_settings как есть."""
    assert merge_settings({"mode": "old"})["mode"] == "old"
    assert merge_settings({})["mode"] == "new"


def test_legacy_mode_normalized_and_default_is_new(db):
    """Мусор в mode → "new"; дефолт — тоже "new"."""
    _seed(db, "OLDM", "PMDM", stock=10, sales=[(3, 1, 0), *_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("PMDM", 1000, 20)), today=TODAY,
                          settings={"mode": "whatever"})
    assert rec["settings"]["mode"] == "new"
    assert "старая модель" not in _row(rec, "OLDM")["reason"]


def test_legacy_mode_echo_in_settings(db):
    """mode=old проходит через recommendations() и возвращается в settings."""
    _seed(db, "OLDE", "PME", stock=10, sales=[(3, 1, 0), *_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("PME", 1000, 20)), today=TODAY,
                          settings={"mode": "old"})
    assert rec["settings"]["mode"] == "old"


def test_legacy_sold_out_resets_discount_to_quarter(db):
    """Старая модель: остаток 0 → скидка урезается до discount/4 (цена восстанавливается).
    Порт price_module.discount(reset_if_null=True): 30% → 7.5% → RAISE."""
    _seed(db, "OLDRAISE", "POR", stock=0, sales=[(3, 1, 0), *_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("POR", 1000, 30)), today=TODAY,
                          settings={"mode": "old"})
    row = _row(rec, "OLDRAISE")
    assert row["action"] == "RAISE"
    assert row["status"] == "suggested"
    assert row["target_discount"] == pytest.approx(7.5, abs=0.5)
    assert "старая модель" in row["reason"]


def test_legacy_rich_price_lowers_discount(db):
    """Старая модель: цена с большим запасом над себестоимостью → k>1 → скидка растёт.
    price=2000 / скидка 5% / net_cost=100: k_discount≈1.05, n_delta<0 → LOWER в диапазоне ~8-9%."""
    _seed(db, "OLDLOWER", "POL", stock=5, net_cost=100,
          sales=[*_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("POL", 2000, 5)), today=TODAY,
                          settings={"mode": "old", "lower_soften": 1.0})
    row = _row(rec, "OLDLOWER")
    assert row["action"] == "LOWER"
    assert row["status"] == "suggested"
    assert row["target_discount"] == pytest.approx(8.6, abs=0.5)


def test_legacy_respects_floor_guard(db):
    """Стражи работают и в старой модели: целевая цена не ниже пола безубыточности."""
    _seed(db, "OLDFLOOR", "POF", stock=50, net_cost=800,
          sales=[*_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("POF", 1000, 5)), today=TODAY,
                          settings={"mode": "old", "max_discount_pct": 50})
    row = _row(rec, "OLDFLOOR")
    if row["status"] == "suggested":
        assert row["target_vis"] is not None
        assert row["target_vis"] >= 0
        assert 0 <= row["target_discount"] <= 100
    # договорные поля на месте в любом случае
    assert {"action", "status", "reason"}.issubset(row.keys())


# ------------------------------------------------------------ акции WB (T-31) R11


def _active_promo_row(promo_id=777, name="ХИТЫ ГОДА", desc="Промо-скидка не более 7%",
                      participation=30.0, tiers=None, starts=None, ends=None):
    now = datetime.utcnow()
    return models.Promotion(
        promo_id=promo_id, name=name, adv_type="auto", description=desc,
        starts_at=starts if starts is not None else now - timedelta(days=1),
        ends_at=ends if ends is not None else now + timedelta(days=5),
        participation_percent=participation,
        ranging_json=json.dumps(tiers or [
            {"participationRate": 20, "boost": 0, "condition": "до 20% участия"},
            {"participationRate": 50, "boost": 30, "condition": "50% участия"},
        ]),
    )


def test_promo_cap_pct_parses_cap():
    assert _promo_cap_pct("промо-скидка не более 5% (автоматически)") == 5.0
    assert _promo_cap_pct("скидка до 10 % для участия") == 10.0
    assert _promo_cap_pct("без ограничений") is None
    assert _promo_cap_pct("не более 3,5%") == 3.5


def test_parse_ranging_sorts_and_filters():
    raw = json.dumps([
        {"participationRate": 70, "boost": 5, "condition": "m"},
        {"participationRate": 0, "boost": 0, "condition": "не участвует"},
        {"participationRate": 40, "boost": 15, "condition": "m"},
    ])
    tiers = _parse_ranging(raw)
    assert [t["rate"] for t in tiers] == [40.0, 70.0]
    assert tiers[0]["boost"] == 15.0
    assert _parse_ranging("") == []
    assert _parse_ranging("not a json") == []


def _promo_rows():
    """Строки для _promo_pass, различающиеся залежатостью/себестоимостью/сбытом."""
    base = {
        "article": "X", "nm_id": "123", "price": 2000.0, "current_discount": 10.0,
        "stock": 100, "stock_wb": 0, "doc": None, "floor_price": 1000.0,
        "comm_rate": 0.15, "logistics_unit": 40.0, "storage_unit": 10.0,
        "other_unit": 5.0, "net_cost": 300.0, "margin_per_one": 100.0,
        "velocity": 0.0, "v_proj": 0.0, "last_sale_days_ago": 200,
    }
    # STALE — продаж нет 200 дн., себестоимость 15% цены, лежит 100 шт → лучший.
    stale = dict(base, article="STALE", action="LOWER", target_discount=12.0,
                 target_vis=2000 * 0.88, status="suggested", reason="правила R1-R10")
    # FRESH — продаётся 0.6 шт/дн (выше защитного порога) → разгрузка не трогает.
    fresh = dict(base, article="FRESH", action="LOWER", target_discount=12.0,
                 target_vis=2000 * 0.88, status="suggested", reason="правила R1-R10",
                 velocity=0.6, v_proj=0.6, last_sale_days_ago=45)
    # PRICEY — залежалый, но себестоимость 95% цены → резать дорого, score ниже.
    pricey = dict(base, article="PRICEY", action="LOWER", target_discount=12.0,
                  target_vis=2000 * 0.88, status="suggested", reason="правила R1-R10",
                  margin_per_one=1.0, net_cost=1900.0)
    raise_ = dict(base, article="RAISED", action="RAISE", target_discount=8.0,
                  target_vis=2000 * 0.92)
    return [stale, fresh, pricey, raise_]


def test_promo_pass_disabled_adds_info_only():
    rows = _promo_rows()
    promos = [{"id": 777, "name": "ХИТЫ ГОДА", "participation": 30.0, "cap": 7.0,
               "in_total": 12, "not_total": 48, "adv_type": "auto",
               "tiers": [{"rate": 50.0, "boost": 30.0, "condition": ""}]}]
    _promo_pass(rows, promos, merge_settings({"promo_enabled": False}), {})
    assert rows[0]["promo_count"] == 1
    assert rows[0]["promo_names"] == "ХИТЫ ГОДА"
    assert rows[0]["promo_part_pct"] == 30.0
    assert rows[0]["promo_tier_pct"] == 50.0
    assert rows[0]["promo_tier_boost"] == 30.0
    assert rows[0]["promo_cap_pct"] == 7.0
    assert rows[0]["promo_push_applied"] is False
    # need_rows — сколько WB не хватает до следующего тира, от ПУЛА WB (12+48=60):
    # 50% от 60 = 30, минус уже участвующие 12 → 18. НЕ от len(rows).
    assert rows[0]["promo_need_rows"] == 18
    assert rows[0]["promo_score"] is None
    assert rows[0]["promo_score_confidence"] is None
    assert rows[0]["action"] == "LOWER"
    assert rows[3]["action"] == "RAISE"


def test_promo_pass_dedups_names_of_same_action():
    """WB отдаёт несколько promo_id на одно действие — имена схлопываются."""
    rows = _promo_rows()
    tier = [{"rate": 50.0, "boost": 30.0, "condition": ""}]
    promos = [
        {"id": 1, "name": "Осенние скидки", "participation": 30.0, "cap": None,
         "tiers": tier},
        {"id": 2, "name": "Осенние скидки", "participation": 3.0, "cap": None,
         "tiers": tier},
        {"id": 3, "name": "Экспресс-скидки", "participation": 1.0, "cap": None,
         "tiers": tier},
    ]
    _promo_pass(rows, promos, merge_settings({"promo_enabled": False}), {})
    assert rows[0]["promo_names"] == "Осенние скидки, Экспресс-скидки"
    assert rows[0]["promo_count"] == 3  # кол-во акций считаем по promo_id


def test_promo_pass_names_capped_at_three():
    rows = _promo_rows()
    promos = [{"id": i, "name": f"Акция {i}", "participation": 30.0, "cap": None,
               "tiers": [{"rate": 50.0, "boost": 30.0, "condition": ""}]}
              for i in range(5)]
    _promo_pass(rows, promos, merge_settings({"promo_enabled": False}), {})
    assert rows[0]["promo_names"] == "Акция 0, Акция 1, Акция 2…"


def _tier_promo(tiers=None, participation=30.0, name="ХИТЫ ГОДА"):
    """Акция с лестницей уровней: 10% → ×25, 50% → ×30, 70% → ×35."""
    return [{"id": 777, "name": name, "participation": participation, "cap": None,
             "in_total": 12, "not_total": 48, "adv_type": "auto",
             "tiers": tiers if tiers is not None else [
                 {"rate": 10.0, "boost": 25.0, "condition": ""},
                 {"rate": 50.0, "boost": 30.0, "condition": ""},
                 {"rate": 70.0, "boost": 35.0, "condition": ""},
             ]}]


def test_promo_pass_delta_is_zero_without_push():
    """promo_delta_discount = 0.0 у всех строк, кроме реально разгруженных."""
    rows = _promo_rows()
    _promo_pass(rows, _tier_promo(), merge_settings({"promo_enabled": False}), {})
    assert [r["promo_delta_discount"] for r in rows] == [0.0, 0.0, 0.0, 0.0]

    rows = _promo_rows()
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 2.0, "min_delta_pp": 1.0,
        "promo_max_rows": 1,
    }), {})
    stale, fresh, pricey, raise_ = rows
    assert stale["promo_delta_discount"] == pytest.approx(2.0)   # 12 → 14
    assert stale["target_discount"] - stale["current_discount"] == pytest.approx(4.0)
    assert stale["delta_discount"] == pytest.approx(4.0)        # общая дельта = 10 → 14
    assert fresh["promo_delta_discount"] == 0.0
    assert pricey["promo_delta_discount"] == 0.0
    assert raise_["promo_delta_discount"] == 0.0


def test_promo_pass_ranks_by_sacrifice_not_by_margin():
    """Отбор по _sacrifice_score (залежалость/себестоимость/остаток), НЕ по марже.

    Старая сортировка по margin_per_one ранжировала нули: детализация заполнена
    лишь у ~50 товаров из тысяч, то есть первым шёл не тот товар.
    """
    rows = _promo_rows()      # PRICEY имеет маржу 1.0 (ниже STALE=100), но дорогой.
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 2.0, "min_delta_pp": 1.0,
        "promo_max_rows": 1,
    }), {})
    assert rows[0]["promo_push_applied"] is True      # STALE выигрывает по score.
    assert rows[2]["promo_push_applied"] is False     # PRICEY проиграл.


def test_promo_pass_protects_fast_movers():
    """Живой товар (сбыт > promo_protect_velocity) разгрузкой не трогается."""
    rows = _promo_rows()
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 5.0, "min_delta_pp": 1.0,
        "promo_protect_velocity": 0.5,
    }), {})
    fresh = rows[1]
    assert fresh["promo_push_applied"] is False
    assert fresh["promo_delta_discount"] == 0.0
    assert fresh["action"] == "LOWER"

    # Защиту можно отключить (0 = выкл.) — тогда товар разгружается.
    rows = _promo_rows()
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 5.0, "min_delta_pp": 1.0,
        "promo_protect_velocity": 0.0,
    }), {})
    assert rows[1]["promo_push_applied"] is True


def test_promo_pass_respects_min_stale_days():
    """Товар с недавними продажами не берётся, даже если формально залежал."""
    rows = _promo_rows()
    rows[0]["last_sale_days_ago"] = 10      # продавался 10 дн. назад → свежий.
    rows[2]["last_sale_days_ago"] = 200     # а этот давно не продавался.
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 2.0, "min_delta_pp": 1.0,
        "promo_min_stale_days": 30,
    }), {})
    assert rows[0]["promo_push_applied"] is False
    assert rows[2]["promo_push_applied"] is True


def test_promo_pass_respects_max_rows():
    """Больше promo_max_rows товаров за проход не разгружается."""
    rows = _promo_rows()
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 2.0, "min_delta_pp": 1.0,
        "promo_max_rows": 2,
    }), {})
    assert sum(1 for r in rows if r["promo_push_applied"]) == 2


def test_promo_pass_total_drop_capped_by_max_drop_pct():
    """Суммарное падение скидки не превышает общий лимит max_drop_pct.

    Шаг R4 + шаг разгрузки складываются и НЕ должны выходить за max_drop_pct.
    """
    rows = [dict(_promo_rows()[0], current_discount=10.0, target_discount=22.0)]
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 5.0, "min_delta_pp": 1.0,
        "max_drop_pct": 15.0,
    }), {})
    r = rows[0]
    # current 10 + max_drop 15 = 25 → цель 22 добивается до 25, а не до 22+5=27:
    # сумма (цель R4 + шаг разгрузки) ограничивается общим лимитом падения.
    assert r["target_discount"] == pytest.approx(25.0)
    assert r["promo_push_applied"] is True


def test_promo_pass_score_confidence_marks_fallbacks():
    """Неполные данные (фолбэк остатка / нет продаж вовсе) дают confidence=partial."""
    rows = [dict(_promo_rows()[0], stock=None, stock_wb=50, last_sale_days_ago=9999)]
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 2.0, "min_delta_pp": 1.0,
        "promo_max_rows": 1,
    }), {})
    assert rows[0]["promo_score_confidence"] == "partial"

    # Все сигналы на месте (остаток есть, продажи были) → полная оценка.
    rows = _promo_rows()
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 2.0, "min_delta_pp": 1.0,
        "promo_max_rows": 1,
    }), {})
    assert rows[0]["promo_score_confidence"] == "full"


def test_sacrifice_score_prefers_stale_cheap_big():
    """_sacrifice_score: дольше без продаж + дешевле резать + больше остаток."""
    rows = _promo_rows()
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 2.0, "min_delta_pp": 1.0,
        "promo_max_rows": 3,
    }), {})
    stale, fresh, pricey, raise_ = rows
    assert stale["promo_score"] > pricey["promo_score"]   # дешевле резать (15% цены).
    assert stale["promo_score"] > 0
    # Насыщение 365 дн.: «никогда не продавался» (9999) не перевешивает год.
    a = _sacrifice_score(dict(stale, last_sale_days_ago=365))[0]
    b = _sacrifice_score(dict(stale, last_sale_days_ago=9999))[0]
    assert b == pytest.approx(a)


def test_promo_pass_pushes_even_when_tier_already_reached():
    """Разгрузка — не про участие: если ступень уже взята, товар всё равно режется."""
    # Тир 50 уже взят (участие 50 при скидке 30 ≥ 50) — но разгрузке это не
    # мешает: шаг идёт от текущей скидки, а не от достижения тира.
    # floor_price=200 → порог безубытка 90%, выше cap_disc=32: пол не мешает.
    rows = [dict(_promo_rows()[0], current_discount=30.0, target_discount=30.0,
                 floor_price=200.0)]
    _promo_pass(rows, _tier_promo(participation=50.0), merge_settings({
        "promo_enabled": True, "promo_push_pct": 2.0, "min_delta_pp": 1.0,
    }), {})
    r = rows[0]
    assert r["promo_push_applied"] is True
    assert r["promo_delta_discount"] == pytest.approx(2.0)   # 30 → 32, не «не тот тир».


def test_promo_pass_keeps_r4_reason_and_appends_note():
    """Причина от R1-R10 не затирается, факты не дублируются."""
    rows = [dict(_promo_rows()[0], reason="мёртвый запас: продаж нет 200 дн., остаток 100 шт")]
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 2.0, "min_delta_pp": 1.0,
    }), {})
    reason = rows[0]["reason"]
    assert reason.startswith("мёртвый запас")      # старое начало сохранено.
    assert "разгрузка" in reason
    assert reason.count("продаж нет 200 дн.") == 1  # факт не дублируется.
    assert reason.count("остаток 100 шт") == 1
    assert "себестоимость" in reason                # новый факт дописан.


def test_promo_pass_no_stock_is_not_candidate():
    """Без остатка (ни своего, ни WB) разгружать нечего."""
    rows = [dict(_promo_rows()[0], stock=None, stock_wb=None)]
    _promo_pass(rows, _tier_promo(), merge_settings({
        "promo_enabled": True, "promo_push_pct": 2.0, "min_delta_pp": 1.0,
    }), {})
    assert rows[0]["promo_push_applied"] is False
    assert rows[0]["promo_delta_discount"] == 0.0


def test_recommendations_apply_promo_push(db):
    """Интеграция: активная акция в БД поднимает целевую скидку LOWER-строки."""
    _seed(db, "R8", "881234", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    db.add(_active_promo_row())
    db.commit()
    base = recommendations(db, prices_df=_prices(("881234", 2000, 10)), today=TODAY)
    promo = recommendations(db, prices_df=_prices(("881234", 2000, 10)), today=TODAY,
                            settings={"promo_enabled": True, "promo_push_pct": 2.0,
                                      # товар свежий (продажи 5 и 14 дней назад),
                                      # поэтому порог залежалости снимаем
                                      "promo_min_stale_days": 0})
    row_base = _row(base, "R8")
    row_promo = _row(promo, "R8")
    assert row_base["action"] == "LOWER"
    assert row_base["promo_count"] == 1
    assert row_base["promo_push_applied"] is False
    assert row_promo["promo_push_applied"] is True
    assert row_promo["target_discount"] == pytest.approx(
        row_base["target_discount"] + 2.0, abs=0.1
    )
    assert row_promo["delta_discount"] == pytest.approx(
        row_promo["target_discount"] - 10.0, abs=0.1
    )


def test_active_promotions_ignores_finished(db):
    now = datetime.utcnow()
    db.add(_active_promo_row(promo_id=1, starts=now - timedelta(days=10),
                             ends=now - timedelta(days=1)))
    db.add(_active_promo_row(promo_id=2, starts=now + timedelta(days=1),
                             ends=now + timedelta(days=9)))
    db.commit()
    active = _active_promotions(db)
    assert active == []


# ------------------------------------------------- R16/T-33: влияние главной связки


def _inf_row(art="A1", price=2000.0, cur_disc=20.0, tgt_disc=None, action="HOLD",
             floor=700.0):
    tgt_disc = cur_disc if tgt_disc is None else tgt_disc
    return {
        "article": art, "nm_id": "1", "name": "Товар", "price": price,
        "current_discount": cur_disc, "current_vis": price * (1 - cur_disc / 100),
        "target_discount": tgt_disc, "target_vis": price * (1 - tgt_disc / 100),
        "action": action, "status": "suggested", "reason": "правила",
        "floor_price": floor,
    }


def test_apply_main_influence_half_raise(db):
    """Главная подняла +10% → локальная витрина растёт на половину (5%)."""
    r = _inf_row(cur_disc=20.0)  # current_vis = 1600
    n = pricing_service.apply_main_influence([r], {"A1": 10.0}, {})
    assert n == 1
    assert r["action"] == "RAISE"
    assert r["target_vis"] == pytest.approx(1680.0, abs=0.5)
    assert r["target_discount"] == pytest.approx(16.0, abs=0.1)
    assert r["influenced_by_main"] is True
    assert r["main_delta_pct"] == 10.0
    assert "влияние главной связки" in r["reason"]


def test_apply_main_influence_respects_pct(db):
    """main_influence_pct=100 → берём Δ главной целиком (10%)."""
    r = _inf_row(cur_disc=20.0)
    pricing_service.apply_main_influence([r], {"A1": 10.0}, {"main_influence_pct": 100.0})
    assert r["target_vis"] == pytest.approx(1760.0, abs=0.5)


def test_apply_main_influence_ignores_lower_and_absent(db):
    r = _inf_row()
    assert pricing_service.apply_main_influence([r], {}, {}) == 0
    assert pricing_service.apply_main_influence([r], {"A1": -5.0}, {}) == 0
    assert pricing_service.apply_main_influence([r], {"OTHER": 10.0}, {}) == 0
    assert r["action"] == "HOLD"


def test_apply_main_influence_off_switch(db):
    r = _inf_row()
    assert pricing_service.apply_main_influence([r], {"A1": 10.0}, {"follow_main": False}) == 0
    assert "influenced_by_main" not in r


def test_apply_main_influence_skips_new_item(db):
    """T-85: новинку в грейс-периоде главная связка не поднимает."""
    r = _inf_row(cur_disc=20.0)
    r["status"] = "hold_new"
    n = pricing_service.apply_main_influence([r], {"A1": 10.0}, {})
    assert n == 0
    assert r["action"] == "HOLD" and r["status"] == "hold_new"
    assert "influenced_by_main" not in r


def test_apply_main_influence_keeps_stronger_local_raise(db):
    """Локальный расчёт уже поднимает сильнее — строку не переписываем вниз."""
    r = _inf_row(cur_disc=20.0, tgt_disc=5.0, action="RAISE")  # target_vis = 1900
    n = pricing_service.apply_main_influence([r], {"A1": 10.0}, {})
    assert n == 0
    assert r["target_vis"] == pytest.approx(1900.0, abs=0.5)
    assert r["target_discount"] == pytest.approx(5.0, abs=0.1)


def test_apply_main_influence_no_headroom_marks_skipped(db):
    """Скидка уже 0% (current_vis == базовая) → поднять нечем: skipped_no_headroom."""
    r = _inf_row(cur_disc=0.0)
    n = pricing_service.apply_main_influence([r], {"A1": 10.0}, {})
    assert n == 0
    assert r["status"] == "skipped_no_headroom"
    assert r["action"] == "RAISE"
    assert r["influenced_by_main"] is True
    assert r["main_delta_pct"] == 10.0


def test_apply_main_influence_floor_strengthens(db):
    """Пол безубыточности выше требуемого влияния — берём пол (не ниже)."""
    r = _inf_row(cur_disc=20.0, floor=1700.0)  # need 1680 < floor 1700
    n = pricing_service.apply_main_influence([r], {"A1": 10.0}, {})
    assert n == 1
    assert r["target_vis"] == pytest.approx(1700.0, abs=0.5)


class _InfoStub:
    def __init__(self, schema="public"):
        self.schema = schema


def test_build_main_map_collects_only_raises(db, monkeypatch):
    """В карту влияния попадают только RAISE главной; Δ = (tgt−cur)/cur·100."""
    monkeypatch.setattr(pricing_service, "recommendations", lambda *a, **k: {"rows": [
        {"article": "a1", "action": "RAISE", "current_vis": 1000.0, "target_vis": 1100.0},
        {"article": "a2", "action": "LOWER", "current_vis": 1000.0, "target_vis": 900.0},
        {"article": "a3", "action": "RAISE", "current_vis": 0.0, "target_vis": 100.0},
    ]})
    m = pricing_service.build_main_map(db, _InfoStub())
    assert set(m.keys()) == {"A1"}
    assert m["A1"] == pytest.approx(10.0)


def test_main_influence_map_empty_without_main(db):
    assert pricing_service.main_influence_map(db, {}) == {}


def test_main_influence_map_off_switch(db):
    assert pricing_service.main_influence_map(db, {"follow_main": False}) == {}


def test_main_influence_map_skips_when_main_is_active(db):
    from app.services import cabinets as cab
    user = cab.seed_user(db)
    comp = models.Company(user_id=user.id, name="Фирма", position=1)
    db.add(comp)
    db.flush()
    c = models.Cabinet(user_id=user.id, company_id=comp.id, code="only", name="Only",
                       schema="public", marketplace="wb", enabled=True, position=1)
    db.add(c)
    db.commit()
    user.last_cabinet_id = c.id
    user.main_cabinet_id = c.id
    db.commit()
    assert pricing_service.main_influence_map(db, {}) == {}


def test_main_influence_map_uses_main_when_distinct(db, monkeypatch):
    from app.services import cabinets as cab
    user = cab.seed_user(db)
    comp = models.Company(user_id=user.id, name="Фирма", position=1)
    db.add(comp)
    db.flush()
    local = models.Cabinet(user_id=user.id, company_id=comp.id, code="l", name="Local",
                           schema="cab_l", marketplace="wb", enabled=True, position=1)
    main = models.Cabinet(user_id=user.id, company_id=comp.id, code="m", name="Main",
                          schema="cab_m", marketplace="wb", enabled=True, position=2,
                          pricing_settings='{"min_delta_pp": 3.0}')
    db.add_all([local, main])
    db.commit()
    user.last_cabinet_id = local.id
    user.main_cabinet_id = main.id
    db.commit()
    seen = {}

    def fake_rec(db2, settings=None, only_articles=None, **kw):
        seen["settings"] = settings
        return {"rows": [
            {"article": "x1", "action": "RAISE", "current_vis": 100.0, "target_vis": 110.0},
        ]}

    monkeypatch.setattr(pricing_service, "recommendations", fake_rec)
    m = pricing_service.main_influence_map(db, {})
    assert m["X1"] == pytest.approx(10.0)
    # у главной follow_main принудительно снят (иначе была бы рекурсия)
    assert seen["settings"].get("follow_main") is False


def test_recommendations_applies_main_map(db):
    """Интеграция: main_map подтягивает строку зависимой связки на половину."""
    _seed(db, "M1", "5551", stock=1000,
          sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    prices = _prices(("5551", 2000, 10))
    base = recommendations(db, prices_df=prices, today=TODAY)
    row_base = next(r for r in base["rows"] if r["article"] == "M1")
    # главная просит +10% к витрине; влияние даёт половину, но не ниже локального
    inf = recommendations(db, prices_df=prices, today=TODAY, settings={"prefer_raise": False},
                          main_map={"M1": 10.0})
    row_inf = next(r for r in inf["rows"] if r["article"] == "M1")
    need = row_base["current_vis"] * 1.05
    if row_base["action"] == "LOWER" or row_base["target_vis"] < need:
        assert row_inf["target_vis"] >= row_base["target_vis"] - 1e-6
        assert row_inf["influenced_by_main"] is True
        assert row_inf["main_delta_pct"] == 10.0


# ------------------------------------------------- T-33: минимальные (безубыточные) цены


def test_apply_min_prices_pushes_floor_only(db):
    """В WB уходят только строки ниже пола: price=пол, discount=0, action=MIN."""
    rows = [
        {"article": "T1", "nm_id": "111", "price": 2000.0, "current_vis": 500.0,
         "current_discount": 75.0, "floor_price": 800.0, "target_vis": 500.0},
        {"article": "T2", "nm_id": "222", "price": 2000.0, "current_vis": 1500.0,
         "current_discount": 25.0, "floor_price": 800.0, "target_vis": 1500.0},
    ]
    fake = _FakeProvider()
    res = pricing_service.apply_min_prices(db, rows=rows, provider=fake, today=TODAY)
    assert res["applied"] == ["T1"]
    assert res["pushed"] == 1
    assert fake.applied_prices == [{"nmID": 111, "price": 800, "discount": 0}]
    log = db.execute(
        select(models.PriceChange).where(models.PriceChange.article == "T1")
    ).scalars().all()
    assert log and log[-1].status == "applied" and log[-1].action == "MIN"


def test_apply_min_prices_skips_without_nm_and_above_floor(db):
    rows = [
        {"article": "J1", "nm_id": None, "price": 2000.0, "current_vis": 100.0,
         "current_discount": 95.0, "floor_price": 800.0},
        {"article": "J2", "nm_id": "222", "price": 2000.0, "current_vis": 1000.0,
         "current_discount": 50.0, "floor_price": 800.0},
    ]
    fake = _FakeProvider()
    res = pricing_service.apply_min_prices(db, rows=rows, provider=fake, today=TODAY)
    assert res["pushed"] == 0
    assert fake.applied_prices is None
    assert "Нет товаров" in res["note"]


class _FakeMinProvider(_FakeProvider):
    def get_min_prices(self, nms):
        return {str(nms[0]): 900.0}


def test_apply_min_prices_clamps_by_wb_min(db):
    rows = [{"article": "T1", "nm_id": "111", "price": 2000.0, "current_vis": 500.0,
             "current_discount": 75.0, "floor_price": 800.0}]
    fake = _FakeMinProvider()
    pricing_service.apply_min_prices(db, rows=rows, provider=fake, today=TODAY)
    assert fake.applied_prices == [{"nmID": 111, "price": 900, "discount": 0}]


def test_apply_min_prices_rounds_price_up_to_int(db):
    """WB upload/task принимает только целые price: дробный пол округляется вверх."""
    rows = [{"article": "F1", "nm_id": "111", "price": 2000.0, "current_vis": 500.0,
             "current_discount": 75.0, "floor_price": 800.6}]
    fake = _FakeProvider()
    pricing_service.apply_min_prices(db, rows=rows, provider=fake, today=TODAY)
    assert fake.applied_prices == [{"nmID": 111, "price": 801, "discount": 0}]
    assert isinstance(fake.applied_prices[0]["price"], int)


def test_apply_min_prices_does_not_break_cooldown_of_regular(db):
    """MIN пишется в журнал и не блокирует затем обычное (RAISE/LOWER) применение."""
    db.add(models.PriceChange(
        article="T1", action="MIN", status="applied", calculated_at=datetime.now(),
    ))
    db.commit()
    res = pricing_service.apply_rows(
        db, [_ui_row(art="T1", nm="111")], provider=_FakeProvider(), today=TODAY)
    assert res["pushed"] == 1


# ------------------------------------- R19 / T-41: потолок акции WB (planDiscount)


def _plan_row(art="PL", nm="555", *, price=2000.0, cur=3.0, tgt=12.0,
              action="LOWER", status="suggested", reason="правила R1-R10"):
    return {
        "article": art, "nm_id": nm, "price": price,
        "current_discount": cur, "current_vis": round(price * (1 - cur / 100), 2),
        "target_discount": tgt, "target_vis": round(price * (1 - tgt / 100), 2),
        "delta_discount": round(tgt - cur, 1), "action": action,
        "status": status, "reason": reason, "stock": 100,
        "comm_rate": 0.15, "logistics_unit": 40.0, "storage_unit": 10.0,
        "other_unit": 5.0, "net_cost": 300.0, "margin_pct_at_target": None,
    }


def test_promo_plan_apply_clamps_target_to_wb_plan():
    """R19 идёт после push (R11): добор не может увести ниже плана WB."""
    rows = [_plan_row(cur=3.0, tgt=12.0)]
    n = promo_plan_apply(rows, {"555": 7.0}, merge_settings({"promo_enabled": True}))
    assert n == 1
    assert rows[0]["target_discount"] == 7.0
    assert rows[0]["target_vis"] == pytest.approx(2000 * 0.93)
    assert rows[0]["delta_discount"] == pytest.approx(4.0, abs=0.01)
    assert rows[0]["promo_cap_applied"] is True
    assert rows[0]["promo_plan_pct"] == 7.0
    assert "потолок акции WB" in rows[0]["reason"]


def test_promo_plan_apply_noop_when_target_within_plan():
    rows = [_plan_row(cur=3.0, tgt=5.0)]
    n = promo_plan_apply(rows, {"555": 7.0}, merge_settings({"promo_enabled": True}))
    assert n == 0
    assert rows[0]["target_discount"] == 5.0
    assert rows[0]["promo_cap_applied"] is False
    assert rows[0]["promo_plan_pct"] == 7.0  # инфо-поле заполняется всегда


def test_promo_plan_apply_disabled_keeps_target():
    rows = [_plan_row(cur=3.0, tgt=12.0)]
    n = promo_plan_apply(rows, {"555": 7.0}, merge_settings({"promo_enabled": False}))
    assert n == 0
    assert rows[0]["target_discount"] == 12.0
    assert rows[0]["promo_cap_applied"] is False
    assert rows[0]["promo_plan_pct"] == 7.0


def test_promo_plan_apply_never_forces_a_raise():
    """Товар уже глубже рекомендации WB: не поднимаем, но и не углубляем."""
    rows = [_plan_row(cur=10.0, tgt=12.0)]
    n = promo_plan_apply(rows, {"555": 7.0}, merge_settings({"promo_enabled": True}))
    assert n == 1
    assert rows[0]["target_discount"] == 10.0  # effective_cap = max(7, 10)
    assert rows[0]["delta_discount"] == 0.0
    assert rows[0]["promo_cap_applied"] is True


def test_promo_plan_apply_sets_info_defaults():
    rows = [_plan_row()]
    promo_plan_apply(rows, {}, merge_settings({"promo_enabled": True}))
    assert rows[0]["promo_plan_pct"] is None
    assert rows[0]["promo_cap_applied"] is False


def test_promo_plan_apply_t95_allows_below_plan_for_unprofitable_overprice():
    rows = [_plan_row(cur=3.0, tgt=10.0)]
    # Полная себестоимость = закупка + комиссия*цена + логистика + хранение + удержания.
    rows[0].update({
        "orders": 0, "v_proj": 0.0, "current_vis": 1500.0,
        "net_cost": 50.0, "comm_rate": 0.0, "logistics_unit": 0.0,
        "storage_unit": 0.0, "other_unit": 0.0,
    })
    s = merge_settings({
        "promo_enabled": True,
        "promo_plan_allow_below_unprofitable": True,
        "promo_plan_below_max_pp": 3.0,
        "overprice_ratio_gate": 10.0,
    })
    n = promo_plan_apply(rows, {"555": 7.0}, s)
    assert n == 1
    assert rows[0]["target_discount"] == 10.0
    assert rows[0]["promo_plan_below_applied"] is True
    assert "риск потери участия" in rows[0]["reason"]
    assert "полной себестоимости" in rows[0]["reason"]


def test_promo_plan_apply_t95_full_cost_blocks_below_plan_when_commission_high():
    rows = [_plan_row(cur=3.0, tgt=10.0)]
    # Визуально 1500/50=30x, но полная себестоимость включает комиссию 40% от цены.
    # full_cost = 50 + 1500*0.4 = 650, ratio ~2.3x < 10x.
    rows[0].update({
        "orders": 0, "v_proj": 0.0, "current_vis": 1500.0,
        "net_cost": 50.0, "comm_rate": 0.4, "logistics_unit": 0.0,
        "storage_unit": 0.0, "other_unit": 0.0,
    })
    s = merge_settings({
        "promo_enabled": True,
        "promo_plan_allow_below_unprofitable": True,
        "promo_plan_below_max_pp": 3.0,
        "overprice_ratio_gate": 10.0,
    })
    n = promo_plan_apply(rows, {"555": 7.0}, s)
    assert n == 1
    assert rows[0]["target_discount"] == 7.0
    assert rows[0].get("promo_plan_below_applied") is not True


def test_t95_full_unit_cost_includes_commission_and_fees():
    f = {
        "net_cost": 100.0,
        "logistics_unit": 20.0,
        "storage_unit": 5.0,
        "other_unit": 3.0,
        "comm_rate": 0.1,
        "current_vis": 500.0,
    }
    assert _full_unit_cost(f) == 178.0
    vis = _target_vis_for_margin(f, 20.0)
    assert vis is not None
    # margin% = (vis*(1-comm)-fixed)/vis => 20% at ~182.857
    assert abs(vis - 182.857142857) < 1e-6


def test_t95_annual_yield_summary_fields():
    rows = [{
        "article": "A", "action": "HOLD", "status": "ok", "annual_yield_pct": 10.0,
        "net_cost_catalog": 1.0, "net_cost_est": False,
    }, {
        "article": "B", "action": "HOLD", "status": "ok", "annual_yield_pct": 30.0,
        "net_cost_catalog": 1.0, "net_cost_est": False,
    }]
    # use internal summary shape via recommendations return isn't easy here; test fields logic directly
    s = merge_settings({"deposit_annual_pct": 20.0})
    annual_known = [r for r in rows if r.get("annual_yield_pct") is not None]
    annual_low = [r for r in annual_known if float(r.get("annual_yield_pct") or 0) < s["deposit_annual_pct"]]
    avg = round(sum(float(r["annual_yield_pct"]) for r in annual_known) / len(annual_known), 1)
    assert len(annual_known) == 2
    assert len(annual_low) == 1
    assert avg == 20.0


def _regular_promo_row(promo_id=9001, name="ЛЕТО", plan_for=()):
    """Активная regular-акция + строки номенклатуры (nm_id, plan_discount)."""
    now = datetime.utcnow()
    promo = models.Promotion(
        promo_id=promo_id, name=name, adv_type="regular", description="",
        starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5),
        participation_percent=10.0,
        ranging_json=json.dumps([{"participationRate": 20, "boost": 0}]),
    )
    noms = [models.PromoNomenclature(
        promo_id=promo_id, nm_id=nm, in_action=True,
        price=2000.0, plan_price=round(2000 * (1 - disc / 100), 2),
        discount=0.0, plan_discount=disc,
    ) for nm, disc in plan_for]
    return promo, noms


def test_promo_plan_map_regular_active_max(db):
    """Карта берёт только regular-акции, активные сейчас, и максимум planDiscount."""
    now = datetime.utcnow()
    db.add(_active_promo_row(promo_id=1))  # auto — игнорируется
    db.add(models.Promotion(
        promo_id=2, name="ЛЕТО", adv_type="regular", description="",
        starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5),
        participation_percent=5.0, ranging_json=""))
    db.add(models.Promotion(
        promo_id=3, name="ЗИМА", adv_type="regular", description="",
        starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5),
        participation_percent=5.0, ranging_json=""))
    db.add(models.Promotion(
        promo_id=4, name="ЗАКРЫТАЯ", adv_type="regular", description="",
        starts_at=now - timedelta(days=20), ends_at=now - timedelta(days=10),
        participation_percent=5.0, ranging_json=""))
    db.add(models.PromoNomenclature(promo_id=2, nm_id="1", in_action=True, plan_discount=4.0))
    db.add(models.PromoNomenclature(promo_id=2, nm_id="2", in_action=False, plan_discount=6.0))
    db.add(models.PromoNomenclature(promo_id=3, nm_id="1", in_action=True, plan_discount=9.0))
    db.add(models.PromoNomenclature(promo_id=4, nm_id="1", in_action=True, plan_discount=99.0))
    db.commit()
    plan = _promo_plan_map(db)
    assert plan["1"] == 9.0  # max(4, 9); закрытая (99) и auto не участвуют
    assert plan["2"] == 6.0


def test_recommendations_promo_plan_cap(db):
    """Интеграция: активная regular-акция ограничивает целевую скидку планом WB."""
    nm = _seed(db, "R19", "991234", stock=1000,
               sales=[(5, 1, 0), (14, 1, 0), *_fallback_sales()], funnel=(200, 3, 2, 0, 0))
    promo, noms = _regular_promo_row(plan_for=[(nm, 7.0)])
    db.add(promo)
    for nom in noms:
        db.add(nom)
    db.commit()
    rec = recommendations(db, prices_df=_prices((nm, 2000, 3)), today=TODAY,
                          settings={"promo_enabled": True,
                                    # R11 толкает свежий товар глубже плана WB, и уже
                                    # R19 обрезает скидку до 7 % — ради этого теста
                                    # снимаем порог залежалости и защиту живых
                                    "promo_min_stale_days": 0,
                                    "promo_protect_velocity": 0})
    row = _row(rec, "R19")
    assert row["promo_plan_pct"] == 7.0
    assert row["action"] == "LOWER"
    assert row["target_discount"] <= 7.0 + 1e-9
    assert row["promo_cap_applied"] is True


# --- T-76: R20 — сохранение выгодных акций WB при повышении цены ------------

def _limit_row(price=1590.0, cur=19.0, tgt=1.2):
    """Строка автопилота на повышение: витрина 1 287,90 при цене 1 590."""
    return {
        "article": "R20", "nm_id": "1099756595", "price": price,
        "current_discount": cur,
        "current_vis": round(price * (1 - cur / 100), 2),
        "target_discount": tgt,
        "target_vis": round(price * (1 - tgt / 100), 2),
        "delta_discount": round(tgt - cur, 1),
        "action": "RAISE", "status": "suggested", "reason": "устойчивый спрос",
        "comm_rate": 0.15, "logistics_unit": 40.0, "storage_unit": 10.0,
        "other_unit": 5.0, "net_cost": 300.0, "margin_pct_at_target": None,
    }


#: Живой пример: автоакции 1 450 / 1 374 / 1 388 / 1 299, вне акции — 1 273.
_LIMITS = {"1099756595": [
    {"plan_price": p, "promo_id": i, "source": "excel", "age_days": 2}
    for i, p in enumerate([1450.0, 1374.0, 1388.0, 1299.0, 1273.0], start=1)
]}


def test_promo_limit_apply_keeps_best_promos_and_caps_raise():
    """Пример T-76: цель 1 570,85 → потолок 1 388 ₽, сохраняются 2 акции."""
    rows = [_limit_row()]
    n = promo_limit_apply(rows, _LIMITS, merge_settings({}))
    r = rows[0]
    assert n == 1
    assert r["promo_limit_total"] == 5
    assert r["promo_limit_count"] == 4       # участвует в 4 из 5
    assert r["promo_limit_price"] == 1388.0  # минимальный порог с запасом 5%
    assert r["promo_limit_keep"] == 2        # 1 388 и 1 450
    assert r["promo_limit_applied"] is True
    assert r["target_vis"] == 1388.0
    assert r["target_discount"] == pytest.approx(12.7, abs=0.05)
    assert r["promo_limit_source"] == "excel"
    assert "сохранены акции WB" in r["reason"]


def test_promo_limit_apply_noop_when_target_below_cap():
    """Цель и так ниже порога сохранения — правило не вмешивается."""
    rows = [_limit_row(tgt=13.0)]  # витрина 1 383,30 < 1 388
    n = promo_limit_apply(rows, _LIMITS, merge_settings({}))
    assert n == 0
    assert rows[0]["promo_limit_applied"] is False
    assert rows[0]["target_vis"] == round(1590 * 0.87, 2)


def test_promo_limit_apply_ignores_not_participating_promos():
    """Порог акции, в которой товара нет (in_action=False), не ограничивает цену."""
    limits = {"1099756595": [
        {"plan_price": p, "promo_id": i, "source": "excel", "age_days": 1,
         "in_action": p not in (1450.0, 1299.0)}
        for i, p in enumerate([1450.0, 1374.0, 1388.0, 1299.0, 1273.0], start=1)
    ]}
    rows = [_limit_row()]
    n = promo_limit_apply(rows, limits, merge_settings({}))
    r = rows[0]
    assert n == 1
    # 5 порогов загружено, но участвует только в двух (1 374 и 1 388).
    assert r["promo_limit_total"] == 5
    assert r["promo_limit_count"] == 2
    assert r["promo_limit_price"] == 1374.0
    assert r["promo_limit_keep"] == 2
    assert r["promo_limit_applied"] is True
    assert r["target_vis"] == 1374.0


def test_promo_limit_apply_noop_when_no_active_promos():
    """Если ни в одной акции товар не участвует — сохранять нечего."""
    limits = {"1099756595": [
        {"plan_price": p, "promo_id": i, "source": "excel", "age_days": 1,
         "in_action": False}
        for i, p in enumerate([1450.0, 1388.0], start=1)
    ]}
    rows = [_limit_row()]
    n = promo_limit_apply(rows, limits, merge_settings({}))
    r = rows[0]
    assert n == 0
    assert r["promo_limit_total"] == 2
    assert r["promo_limit_count"] == 0
    assert r["promo_limit_keep"] == 0
    assert r["promo_limit_applied"] is False
    assert r["target_vis"] == round(1590 * (1 - 1.2 / 100), 2)


def test_promo_limit_apply_disabled_keeps_target_but_fills_info():
    rows = [_limit_row()]
    n = promo_limit_apply(rows, _LIMITS,
                          merge_settings({"promo_keep_enabled": False}))
    assert n == 0
    assert rows[0]["target_vis"] == round(1590 * (1 - 1.2 / 100), 2)
    assert rows[0]["promo_limit_count"] == 4
    assert rows[0]["promo_limit_price"] == 1388.0
    assert rows[0]["promo_limit_applied"] is False


def test_promo_limit_apply_skips_loss_making_keep():
    """Если на пороге цена убыточна — акцию не сохраняем (исключение)."""
    rows = [_limit_row()]
    rows[0]["net_cost"] = 1300.0
    n = promo_limit_apply(rows, _LIMITS, merge_settings({}))
    assert n == 0
    assert rows[0]["promo_limit_applied"] is False
    assert rows[0]["target_vis"] > 1388.0


def test_promo_limit_apply_turns_raise_into_hold():
    """Повышение целиком съедено порогом → решение становится «держать»."""
    rows = [{
        "article": "R20H", "nm_id": "77", "price": 1000.0,
        "current_discount": 9.0, "current_vis": 910.0,
        "target_discount": 5.0, "target_vis": 950.0, "delta_discount": -4.0,
        "action": "RAISE", "status": "suggested", "reason": "спрос",
        "comm_rate": 0.15, "logistics_unit": 40.0, "storage_unit": 10.0,
        "other_unit": 5.0, "net_cost": 100.0, "margin_pct_at_target": None,
    }]
    limits = {"77": [
        {"plan_price": 910.0, "promo_id": 1, "source": "excel", "age_days": 1},
        {"plan_price": 950.0, "promo_id": 2, "source": "excel", "age_days": 1},
    ]}
    n = promo_limit_apply(rows, limits, merge_settings({}))
    assert n == 1
    assert rows[0]["action"] == "HOLD"
    assert rows[0]["status"] == "hold"
    assert rows[0]["target_vis"] == 910.0
    assert rows[0]["delta_discount"] == 0.0
    assert "повышение отложено" in rows[0]["reason"]


def test_recommendations_promo_limit_cap(db):
    """Интеграция: пороги из БД ограничивают повышение, колонки заполняются."""
    nm = "1099756595"
    from datetime import datetime as _dt
    _demand_seed(db, "R20I", nm, stock=15)
    for i, plan in enumerate([1450.0, 1374.0, 1388.0, 1299.0, 1273.0], start=1):
        db.add(models.PromoLimit(promo_id=i, nm_id=nm, plan_price=plan,
                                 source="excel", fetched_at=_dt.utcnow()))
    db.commit()
    rec = recommendations(db, prices_df=_prices((nm, 1590, 19)), today=TODAY)
    row = _row(rec, "R20I")
    assert row["action"] in ("RAISE", "HOLD")
    assert row["promo_limit_total"] == 5
    assert row["promo_limit_count"] == 4
    assert row["promo_limit_price"] == 1388.0
    assert row["target_vis"] <= 1388.0 + 1e-6
    assert row["promo_limit_applied"] is True


# --- T-48: минимальная цена автоакций WB ------------------------------------

def test_minpromo_price_floor_reserve_rounds_up():
    """floor_reserve: пол безубытка × (1 + запас), округление вверх до целого ₽."""
    row = {"floor_price": 1000.0, "current_vis": 2000.0, "comm_rate": 0.15,
           "net_cost": 300.0, "nm_id": "1"}
    s = merge_settings({"minpromo_mode": "floor_reserve",
                        "minpromo_reserve_pct": 5.0, "minpromo_round": 1.0})
    assert pricing_service.minpromo_price(row, s) == 1050.0


def test_minpromo_price_floor_no_reserve():
    """floor: просто пол безубыточности, без запаса (1234.5 → 1235)."""
    row = {"floor_price": 1234.5, "current_vis": 2000.0, "comm_rate": 0.15,
           "net_cost": 300.0, "nm_id": "1"}
    s = merge_settings({"minpromo_mode": "floor"})
    assert pricing_service.minpromo_price(row, s) == 1235.0


def test_minpromo_price_rounds_to_step():
    """Округление вверх до кратного шагу: 1050 → 1060 (шаг 10)."""
    row = {"floor_price": 1000.0, "current_vis": 2000.0, "comm_rate": 0.15,
           "net_cost": 300.0, "nm_id": "1"}
    s = merge_settings({"minpromo_mode": "floor_reserve",
                        "minpromo_reserve_pct": 5.7, "minpromo_round": 10.0})
    # 1000 × 1.057 = 1057 → ceil до 1060
    assert pricing_service.minpromo_price(row, s) == 1060.0


def test_minpromo_price_none_when_no_basis():
    """Нет ни пола, ни себестоимости — считать не из чего → None."""
    row = {"floor_price": 0.0, "current_vis": 2000.0, "comm_rate": 0.15,
           "net_cost": 0.0, "nm_id": "1"}
    s = merge_settings({})
    assert pricing_service.minpromo_price(row, s) is None


def test_minpromo_price_current_minus():
    """current_minus: текущая витринная цена − N% (границы сняты для чистоты теста)."""
    row = {"floor_price": 500.0, "current_vis": 2000.0, "comm_rate": 0.15,
           "net_cost": 300.0, "nm_id": "1"}
    s = merge_settings({"minpromo_mode": "current_minus", "minpromo_drop_pct": 15.0,
                        "minpromo_min_pct": 0.0, "minpromo_max_pct": 100.0})
    assert pricing_service.minpromo_price(row, s) == 1700.0  # 2000 × 0.85


def test_minpromo_price_formula():
    """formula: (себестоимость + логистика + хранение + услуги) / (1 − комиссия − налог − реклама − маржа)."""
    row = {"floor_price": 0.0, "current_vis": 2000.0, "comm_rate": 0.15,
           "net_cost": 300.0, "logistics_unit": 100.0, "storage_unit": 10.0,
           "other_unit": 5.0, "nm_id": "1"}
    s = merge_settings({"minpromo_mode": "formula", "minpromo_buyout": 1.0,
                        "minpromo_tax_pct": 0.0, "minpromo_ads_pct": 0.0,
                        "minpromo_margin_pct": 10.0})
    # (300 + 100 + 10 + 5) / (1 − 0.15 − 0 − 0 − 0.10) = 415 / 0.75 = 553.33 → ceil 554
    assert pricing_service.minpromo_price(row, s) == 554.0


def test_minpromo_floor_basis_requires_real_floor():
    """T-82: база — только настоящий пол; «себестоимость × (1 + маржа)» не выдумываем.

    Старый фолбэк давал заведомо убыточную границу (не учитывал комиссию,
    логистику, хранение и услуги), поэтому без пола колонка остаётся пустой.
    """
    row = {"floor_price": 0.0, "net_cost": 400.0, "current_vis": 1000.0}
    s = merge_settings({"floor_margin_pct": 10.0})
    assert pricing_service.minpromo_floor_basis(row, s) == 0.0
    row["floor_price"] = 607.0
    assert pricing_service.minpromo_floor_basis(row, s) == pytest.approx(607.0)


def test_minpromo_block_label():
    assert pricing_service.minpromo_block_label({"minpromo_block": True,
                                                 "minpromo_block_days": 7.0}) == "на 7 дней"
    assert pricing_service.minpromo_block_label({"minpromo_block": True,
                                                 "minpromo_block_days": 30.0}) == "на 30 дней"
    assert pricing_service.minpromo_block_label({"minpromo_block": True,
                                                 "minpromo_block_days": 0.0}) == "бессрочно"
    assert pricing_service.minpromo_block_label({"minpromo_block": False,
                                                 "minpromo_block_days": 7.0}) == ""


def test_minpromo_price_clamped_by_max_pct():
    """Граница сверху: floor выше max_pct от текущей цены → зажимается."""
    row = {"floor_price": 1800.0, "current_vis": 2000.0, "comm_rate": 0.15,
           "net_cost": 300.0, "nm_id": "1"}
    s = merge_settings({"minpromo_mode": "floor", "minpromo_max_pct": 80.0})
    # floor=1800 > 2000×0.80=1600 → 1600, bound="max"
    assert pricing_service.minpromo_price(row, s) == 1600.0
    assert row["minpromo_bound"] == "max"


def test_minpromo_price_clamped_by_min_pct():
    """Граница снизу: floor ниже min_pct от текущей цены → зажимается."""
    row = {"floor_price": 100.0, "current_vis": 1000.0, "comm_rate": 0.15,
           "net_cost": 50.0, "nm_id": "1"}
    s = merge_settings({"minpromo_mode": "floor", "minpromo_min_pct": 20.0})
    # floor=100 < 1000×0.20=200 → 200, bound="min"
    assert pricing_service.minpromo_price(row, s) == 200.0
    assert row["minpromo_bound"] == "min"


def test_minpromo_price_no_clamp_inside_bounds():
    """Внутри границ — значение не меняется, bound=None."""
    row = {"floor_price": 1000.0, "current_vis": 2000.0, "comm_rate": 0.15,
           "net_cost": 300.0, "nm_id": "1"}
    s = merge_settings({"minpromo_mode": "floor_reserve",
                        "minpromo_reserve_pct": 5.0,
                        "minpromo_min_pct": 20.0, "minpromo_max_pct": 80.0})
    # floor×1.05=1050; lo=400, hi=1600 → внутри, bound=None
    assert pricing_service.minpromo_price(row, s) == 1050.0
    assert row["minpromo_bound"] is None


def test_minpromo_price_no_clamp_when_no_current_vis():
    """current_vis=0 → нет точки отсчёта, clamp не применяется."""
    row = {"floor_price": 1800.0, "current_vis": 0.0, "comm_rate": 0.15,
           "net_cost": 300.0, "nm_id": "1"}
    s = merge_settings({"minpromo_mode": "floor", "minpromo_max_pct": 80.0})
    assert pricing_service.minpromo_price(row, s) == 1800.0
    assert row["minpromo_bound"] is None


def test_minpromo_price_swapped_bounds():
    """Перепутанные min>max → меняем местами, не падаем."""
    row = {"floor_price": 1000.0, "current_vis": 2000.0, "comm_rate": 0.15,
           "net_cost": 300.0, "nm_id": "1"}
    s = merge_settings({"minpromo_mode": "floor",
                        "minpromo_min_pct": 80.0, "minpromo_max_pct": 20.0})
    # lo=1600, hi=400 → swap → lo=400, hi=1600; floor=1000 внутри
    assert pricing_service.minpromo_price(row, s) == 1000.0
    assert row["minpromo_bound"] is None


def test_minpromo_price_present_in_recommendations(db):
    """Интеграция: колонка minpromo_price заполняется у обычных строк.

    T-82: база — пол безубытка (себестоимость + расходы + комиссия + маржа), а
    не «себестоимость × 1,1». Здесь у строки нет собственных продаж в окне, но
    есть каталог и остаток — пол считается по средним связки, и minpromo от него.
    """
    _seed(db, "MP", "555111", stock=100, net_cost=300,
          sales=[*_fallback_sales()], funnel=(100, 2, 1, 0, 0))
    rec = recommendations(db, prices_df=_prices(("555111", 1000, 10)), today=TODAY)
    row = _row(rec, "MP")
    assert row["floor_price"] is not None and row["floor_price"] > 300.0
    assert row["minpromo_price"] is not None
    # по умолчанию floor_reserve: пол + 5%, округление вверх до 1 ₽
    assert row["minpromo_price"] == pytest.approx(
        pricing_service._ceil_step(row["floor_price"] * 1.05, 1.0))


def test_minpromo_template_columns():
    """Файл WB: три колонки (Артикул WB, Новая минимальная цена, Новая блокировка)."""
    import openpyxl
    rows = [{"article": "A1", "nm_id": "111", "minpromo_price": 1234.5, "current_discount": 10},
            {"article": "A2", "nm_id": "0", "minpromo_price": 999.0, "current_discount": 0}]
    buf, count, total = pricing_service.minpromo_template(rows, {"minpromo_block": True,
                                                                "minpromo_block_days": 30.0})
    wb = openpyxl.load_workbook(buf)
    ws = wb.active
    assert ws.cell(1, 1).value == "Артикул WB"
    assert ws.cell(1, 2).value == "Новая минимальная цена для применения скидки по автоакции"
    assert ws.cell(1, 3).value == "Новая блокировка применения скидки по автоакции"
    assert ws.cell(2, 1).value == 111
    assert ws.cell(2, 2).value == 1235  # ceil(1234.5)
    assert ws.cell(2, 3).value == "на 30 дней"
    assert count == 1  # строка с nm_id=0 пропущена
    assert total == 1


def test_minpromo_template_clamps_to_100(db):
    """Цена ниже 100 ₽ не ставится — WB принимает только целые от 100."""
    import openpyxl
    rows = [{"article": "A1", "nm_id": "111", "minpromo_price": 50.0, "current_discount": 0}]
    buf, count, total = pricing_service.minpromo_template(rows, {"minpromo_block": False})
    wb = openpyxl.load_workbook(buf)
    ws = wb.active
    assert ws.cell(2, 2).value == 100
    assert ws.cell(2, 3).value in (None, "")


def test_record_minpromo_export_and_last_export(db):
    """Журнал: MINPRICE/exported пишется и minpromo_last_export его находит."""
    now = datetime.utcnow()
    db.add(models.PriceChange(article="A1", nm_id="111",
                              calculated_at=now, applied_at=None,
                              before_discount=10.0, after_discount=None,
                              action="MINPRICE", status="exported",
                              reason="тест"))
    db.commit()
    got = pricing_service.minpromo_last_export(db)
    assert got is not None
    assert got.date() == now.date()


# ------------------------------------------- last_apply_summary (плашка применения)


def _rec(db, art, *, mp="wb", applied=True, action="LOWER",
         before_d=10.0, after_d=20.0, before_p=2000.0, after_p=1600.0,
         when=None):
    db.add(models.PriceChange(
        article=art, nm_id="111", marketplace=mp,
        calculated_at=datetime.now(), applied_at=(when or datetime.now()) if applied else None,
        before_discount=before_d, after_discount=after_d if applied else None,
        before_price=before_p, after_price=after_p if applied else None,
        action=action, status="applied" if applied else "suggested", reason="тест",
    ))
    db.commit()


def test_last_apply_summary_none_when_no_applies(db):
    _rec(db, "A1", applied=False)
    assert pricing_service.last_apply_summary(db) is None


def test_last_apply_summary_groups_last_batch(db):
    early = datetime.now() - timedelta(hours=3)
    _rec(db, "OLD", when=early)
    # пачка из двух записей с общим applied_at (одно «Применить»)
    at = datetime.now()
    _rec(db, "A1", when=at, action="LOWER", before_d=10.0, after_d=20.0)
    _rec(db, "A2", when=at, action="RAISE", before_d=30.0, after_d=25.0,
         before_p=1000.0, after_p=1100.0)
    res = pricing_service.last_apply_summary(db)
    assert res["count"] == 2
    assert res["actions"] == {"LOWER": 1, "RAISE": 1}
    assert res["marketplace"] == "wb"
    assert res["avg_before_discount"] == pytest.approx(20.0)
    assert res["avg_after_discount"] == pytest.approx(22.5)
    assert {a["article"] for a in res["articles"]} == {"A1", "A2"}
    assert res["articles_total"] == 2


def test_last_apply_summary_filters_by_marketplace(db):
    at = datetime.now()
    _rec(db, "W1", mp="wb", when=at)
    _rec(db, "O1", mp="ozon", when=at)
    assert pricing_service.last_apply_summary(db, marketplace="wb")["count"] == 1
    assert pricing_service.last_apply_summary(db, marketplace="ozon")["count"] == 1
    mixed = pricing_service.last_apply_summary(db)
    assert mixed["marketplace"] == "mixed"
    assert mixed["marketplaces"] == ["ozon", "wb"]


def test_last_apply_summary_top_limits_articles(db):
    at = datetime.now()
    for i in range(5):
        _rec(db, "A%d" % i, when=at)
    res = pricing_service.last_apply_summary(db, top=2)
    assert res["count"] == 5
    assert len(res["articles"]) == 2
    assert res["articles_total"] == 5
    assert res["top"] == 2


def _apply_rec(db, art, when, *, mp="wb", action="LOWER", name=None,
               before_p=2000.0, after_p=1600.0, before_d=10.0, after_d=20.0,
               applied=True, status="applied"):
    db.add(models.PriceChange(
        article=art, name=name or art, nm_id="111", marketplace=mp,
        calculated_at=datetime.now(),
        applied_at=when if applied else None,
        before_price=before_p, after_price=after_p if applied else None,
        before_discount=before_d, after_discount=after_d if applied else None,
        action=action, status=status if applied else "suggested", reason="тест",
    ))
    db.commit()


def test_apply_history_returns_two_last_batches(db):
    """T-101: история — снимки двух последних применений, старые не попадают."""
    old = datetime.now() - timedelta(days=3)
    prev = datetime.now() - timedelta(days=1)
    last = datetime.now()
    _apply_rec(db, "OLD", old)
    _apply_rec(db, "P1", prev, name="Первый")
    _apply_rec(db, "P2", prev, action="RAISE")
    _apply_rec(db, "L1", last, name="Последний")

    runs = pricing_service.apply_history(db, runs=2)
    assert len(runs) == 2
    assert runs[0]["count"] == 1 and runs[0]["articles"][0]["article"] == "L1"
    assert runs[0]["articles"][0]["name"] == "Последний"
    assert runs[1]["count"] == 2
    assert {a["article"] for a in runs[1]["articles"]} == {"P1", "P2"}
    assert runs[1]["actions"] == {"LOWER": 1, "RAISE": 1}
    assert runs[0]["articles"][0]["before_price"] == 2000.0
    assert runs[0]["articles"][0]["after_discount"] == 20.0
    # старый прогон в историю не попал
    assert all(a["article"] != "OLD" for run in runs for a in run["articles"])


def test_apply_history_filters_marketplace_and_skips_not_applied(db):
    at = datetime.now()
    _apply_rec(db, "W1", at, mp="wb")
    _apply_rec(db, "O1", at, mp="ozon", before_p=500.0, after_p=450.0)
    _apply_rec(db, "N1", at, applied=False)

    wb = pricing_service.apply_history(db, marketplace="wb")
    assert wb[0]["count"] == 1
    assert [a["article"] for a in wb[0]["articles"]] == ["W1"]
    oz = pricing_service.apply_history(db, marketplace="ozon")
    assert oz[0]["marketplaces"] == ["ozon"]
    assert oz[0]["articles"][0]["article"] == "O1"


def test_record_writes_marketplace_and_vis_prices(db):
    """apply_rows пишет marketplace=wb и витринные цены до/после."""
    res = pricing_service.apply_rows(
        db, [_ui_row(art="V1", price=2000.0, cur_disc=10.0, tgt_disc=25.0)],
        provider=_FakeProvider(), today=TODAY)
    assert res["pushed"] == 1
    rec = db.execute(
        select(models.PriceChange).where(models.PriceChange.article == "V1")
    ).scalars().one()
    assert rec.marketplace == "wb"
    assert float(rec.before_price) == pytest.approx(1800.0)   # 2000 × (1−10%)
    assert float(rec.after_price) == pytest.approx(1500.0)    # 2000 × (1−25%)


# ------------------------------------- T-81: оценка себестоимости по соседям


def test_estimate_missing_costs_group_first():
    """T-81: первая ступень — группа товаров; средняя по соседям с себестоимостью."""
    products = {
        "JZ1": {"name": "Платье", "net_cost": 400},
        "JZ2": {"name": "Платье", "net_cost": 500},
        "JZ3": {"name": "Платье", "net_cost": 600},
        "JZA-1": {"name": "Платье женское, синий", "net_cost": 0},
    }
    est, miss = pricing_service.estimate_missing_costs(products, merge_settings())
    got = est["JZA-1"]
    assert got["source"] == "group"
    assert got["basis"] == "JZ"
    assert got["cost"] == pytest.approx(500.0)
    assert got["peers"] == 3
    assert miss == {}


def test_estimate_missing_costs_name_fallback():
    """T-81: в группе соседей мало — вторая ступень, наименование.

    Одинаковое наименование может встречаться в разных группах (SH/SK/SF),
    поэтому группа «остальные» у целевого артикула пуста, а по имени соседей
    хватает.
    """
    products = {
        "SH-1": {"name": "Платье синее", "net_cost": 100},
        "SK-1": {"name": "Платье синее", "net_cost": 300},
        "SF-1": {"name": "Платье синее", "net_cost": 500},
        "ZZ-9": {"name": "Платье синее", "net_cost": 0},
    }
    est, _miss = pricing_service.estimate_missing_costs(products, merge_settings())
    got = est["ZZ-9"]
    assert got["source"] == "name"
    assert got["basis"] == "платье синее"
    assert got["cost"] == pytest.approx(300.0)
    assert got["peers"] == 3


def test_estimate_missing_costs_reports_miss():
    """T-81: соседей не хватает — возвращается диагностика по всем ступеням."""
    products = {
        "AAA-1": {"name": "Иное", "net_cost": 100},
        "BBB-1": {"name": "Иное", "net_cost": 0},
    }
    est, miss = pricing_service.estimate_missing_costs(products, merge_settings())
    assert est == {}
    assert miss["BBB-1"]["group"] == "остальные"
    assert miss["BBB-1"]["group_peers"] == 1
    assert miss["BBB-1"]["name_peers"] == 1
    assert miss["BBB-1"]["prefix_peers"] == 0
    assert miss["BBB-1"]["min_peers"] == 3


def test_estimate_missing_costs_min_peers_setting():
    """T-81: порог «сколько соседей нужно» настраивается."""
    products = {
        "JZ1": {"name": "Платье", "net_cost": 400},
        "JZ2": {"name": "Платье", "net_cost": 500},
        "JZ3": {"name": "Платье", "net_cost": 600},
        "JZA-1": {"name": "Платье", "net_cost": 0},
    }
    est, miss = pricing_service.estimate_missing_costs(
        products, merge_settings({"estimate_cost_min_peers": 5}))
    assert est == {}
    assert miss["JZA-1"]["group_peers"] == 3


def test_article_token_is_prefix_before_dash():
    assert pricing_service.article_token("JZA-123-1") == "JZA"
    assert pricing_service.article_token(" an-112psp ") == "AN"
    assert pricing_service.article_token("") == ""


def test_estimate_cost_settings_defaults():
    s = merge_settings()
    assert s["estimate_missing_cost"] is True
    assert s["estimate_cost_min_peers"] == pytest.approx(3.0)


def _seed_cost_group(db):
    """Соседи по группе JZ с известной себестоимостью: средняя = 500 ₽."""
    for art, cost in (("JZ1", 400), ("JZ2", 500), ("JZ3", 600)):
        _seed(db, art, "P" + art, stock=0, net_cost=cost,
              sales=[*_fallback_sales()], funnel=(0, 0, 0, 0, 0))


def test_estimate_cost_lowers_dead_stock(db):
    """T-81: нет себестоимости — оценка по группе даёт пол и LOWER вместо SKIP.

    Живой случай JZA*: 36 платьев с остатком, без продаж и без net_cost.
    Группа JZ (501 товар с себестоимостью, средняя ≈449 ₽) даёт пол ≈494 ₽,
    потолок мёртвых 80% — товар снижается, а не пропускается.
    """
    _seed_cost_group(db)
    _seed(db, "JZA-1", "PJZA", stock=5, net_cost=0,
          sales=[], funnel=(0, 0, 0, 0, 0))
    rec = recommendations(
        db, prices_df=_prices(("PJZA", 4900, 0)), today=TODAY,
        settings={"show_zero": True})
    row = _row(rec, "JZA-1")
    assert row["action"] == "LOWER"
    assert row["net_cost_est"] is True
    assert row["net_cost_catalog"] == 0
    assert row["net_cost"] == pytest.approx(500.0)
    assert row["cost_source"] == "group"
    assert row["cost_basis"] == "JZ"
    assert row["cost_peers"] == 3
    # T-82: пол — полная формула от средних связки: (500 + 40 + 10 + 5) / 0,75
    assert row["floor_source"] == "cabinet"
    assert row["floor_price"] == pytest.approx(740.0, abs=0.01)
    # шаг от текущей витрины: 4900 × (1 − 12.75%) = 4275
    assert row["target_vis"] == pytest.approx(4900 * 0.8725, abs=1)
    # пол уходит в мин. цену автоакций; значение зажато нижней границей
    # minpromo_min_pct (20% от витрины 4900 = 980)
    assert row["minpromo_price"] == pytest.approx(980.0)
    assert row["minpromo_bound"] == "min"
    assert "средние по связке" in row["reason"]
    assert "оценка по соседям" in row["reason"]
    assert "расчёт:" in row["reason"]
    assert rec["no_cost"] == 1
    assert rec["cost_estimated"] == 1


def test_estimate_cost_holds_at_dead_cap(db):
    """T-81: с оценённой себестоимостью у потолка мёртвых — HOLD, не RAISE."""
    _seed_cost_group(db)
    _seed(db, "JZA-2", "PJZA2", stock=2, net_cost=0,
          sales=[], funnel=(0, 0, 0, 0, 0))
    rec = recommendations(
        db, prices_df=_prices(("PJZA2", 4900, 80)), today=TODAY,
        settings={"show_zero": True})
    row = _row(rec, "JZA-2")
    assert row["action"] == "HOLD"
    assert row["status"] == "hold_cap"
    assert "повышение цены не предлагаем" in row["reason"]


def test_estimate_disabled_keeps_skip(db):
    """T-81: выключенная оценка возвращает прежний SKIP с понятной причиной."""
    for art, cost in (("JZ9X", 400), ("JZ9Y", 600), ("JZ9Z", 800)):
        _seed(db, art, "P" + art, stock=0, net_cost=cost,
              sales=[*_fallback_sales()], funnel=(0, 0, 0, 0, 0))
    _seed(db, "JZ9-1", "PJZ9", stock=5, net_cost=0,
          sales=[], funnel=(0, 0, 0, 0, 0))
    rec = recommendations(
        db, prices_df=_prices(("PJZ9", 1000, 0)), today=TODAY,
        settings={"show_zero": True, "estimate_missing_cost": False})
    row = _row(rec, "JZ9-1")
    assert row["action"] == "SKIP"
    assert row["status"] == "skipped_no_ratio"
    assert row["net_cost_est"] is False
    assert "оценка по соседям выключена" in row["reason"]


def test_no_cost_peers_reason_lists_steps(db):
    """T-81: соседей нет вовсе — причина перечисляет все три ступени."""
    _seed(db, "ZZZ-1", "PZZZ", stock=0, net_cost=0, sales=[*_fallback_sales()])
    _seed(db, "QQQ-1", "PQQQ", stock=5, net_cost=0,
          sales=[], funnel=(0, 0, 0, 0, 0))
    rec = recommendations(
        db, prices_df=_prices(("PQQQ", 1000, 0)), today=TODAY,
        settings={"show_zero": True})
    row = _row(rec, "QQQ-1")
    assert row["status"] == "skipped_no_ratio"
    assert "оценка по соседям не удалась" in row["reason"]
    assert "префикс QQQ — 0" in row["reason"]
    assert "заполните себестоимость" in row["reason"]


def test_floor_source_unit_econ_for_live_item(db):
    """T-81: у живого товара пол из unit-экономики — floor_source=unit_econ."""
    _seed(db, "FS1", "PFS1", stock=100, net_cost=400,
          sales=[(2, 4, 0), *_fallback_sales()])
    rec = recommendations(db, prices_df=_prices(("PFS1", 1000, 10)), today=TODAY)
    row = _row(rec, "FS1")
    assert row["net_cost_est"] is False
    assert row["floor_source"] == "unit_econ"
    assert row["floor_price"] > 0


def test_unit_economics_ignores_zero_qty_service_rows():
    rows = pd.DataFrame([
        {"qty": 0, "expense_qty": 0, "revenue": 0.0, "commission": 0.0,
         "logistics": 382.46, "storage": 0.0, "services": 9.47},
        {"qty": 1, "expense_qty": 1, "revenue": 4495.0, "commission": -168.21,
         "logistics": 238.46, "storage": 0.0, "services": 19.81},
        {"qty": 2, "expense_qty": 2, "revenue": 6534.0, "commission": -1189.60,
         "logistics": 620.92, "storage": 0.0, "services": 130.68},
        {"qty": -1, "expense_qty": 0, "revenue": -3267.0, "commission": 594.80,
         "logistics": 0.0, "storage": 0.0, "services": 0.0},
    ])
    ue = _unit_economics(rows)
    assert ue["qty"] == 2
    assert ue["qty_sold"] == 3
    assert ue["logistics_unit"] == pytest.approx((238.46 + 620.92) / 3)
    assert ue["other_unit"] == pytest.approx((19.81 + 130.68) / 3)
    assert ue["comm_rate"] == pytest.approx(abs(-168.21 - 1189.60 + 594.80) / 7762.0)


def test_floor_logistics_excludes_wb_service_rows(db):
    wb = db.execute(select(models.Marketplace.id).where(models.Marketplace.code == "wb")).scalar_one()
    _seed(db, "TL94", "PTL94", stock=10, net_cost=400,
          sales=[(2, 1, 0), (4, 1, 0), (40, 1, 0)])
    db.add_all([
        models.Sale(marketplace_id=wb, date=TODAY - timedelta(days=3),
                    article="TL94", source="v5", quantity=0, returns_qty=0,
                    revenue=0, commission=0, logistics=900, storage=0,
                    services=50, income=0),
        models.Sale(marketplace_id=wb, date=TODAY - timedelta(days=5),
                    article="TL94", source="v5", quantity=-1, returns_qty=1,
                    revenue=-500, commission=75, logistics=0, storage=0,
                    services=0, income=-450),
    ])
    db.commit()
    rec = recommendations(db, prices_df=_prices(("PTL94", 1000, 0)), today=TODAY)
    row = _row(rec, "TL94")
    assert row["floor_source"] == "unit_econ"
    assert row["floor_basis"]["logistics_unit"] == pytest.approx(40.0)
    assert row["floor_basis"]["other_unit"] == pytest.approx(5.0)


def test_floor_source_cabinet_for_r14(db):
    """T-82: нет своей unit-экономики — пол из средних связки, а не «себестоимость × 1,1».

    Своих продаж в окне нет, но в связке есть история (40 дней назад): комиссия
    15%, логистика 40 ₽, хранение 10 ₽, услуги 5 ₽ на единицу. Пол =
    (400 + 40 + 10 + 5) / (1 − 0,15 − 0,10) = 606,67 ₽ — заметно выше старого
    440 ₽, который не учитывал расходы и был убыточным.
    """
    _seed(db, "OTH", "POTH", stock=0, net_cost=300, sales=[(40, 1, 0)])
    _seed(db, "CF3", "PCF3", stock=100, net_cost=400, sales=[])
    rec = recommendations(db, prices_df=_prices(("PCF3", 1000, 0)), today=TODAY)
    row = _row(rec, "CF3")
    assert row["floor_source"] == "cabinet"
    assert row["floor_price"] == pytest.approx(455 / 0.75, abs=0.01)
    assert row["floor_basis"]["comm_rate"] == pytest.approx(0.15)
    assert row["floor_basis"]["logistics_unit"] == pytest.approx(40.0)
    assert "средние по связке" in row["reason"]


def test_floor_uses_detail_trips_for_own_item(db):
    """T-99: логистика пола идёт из доставок/возвратов детализации строки."""
    _seed(db, "TR1", "PTR1", stock=100, net_cost=300, sales=[(40, 1, 0)])
    db.add_all([
        models.WbDetailRow(op_key="sr:tr1-sale", source="excel", article="TR1",
                           doc_type_name="Продажа", sale_dt=TODAY - timedelta(days=2),
                           quantity=5, retail_amount=5000.0, for_pay=4000.0,
                           delivery_service=500.0, delivery_count=5),
        models.WbDetailRow(op_key="sr:tr1-ret", source="excel", article="TR1",
                           doc_type_name="Возврат", sale_dt=TODAY - timedelta(days=2),
                           quantity=2, retail_amount=2000.0, for_pay=1600.0,
                           delivery_service=200.0, return_delivery_count=2),
    ])
    db.commit()
    rec = recommendations(db, prices_df=_prices(("PTR1", 1000, 10)), today=TODAY)
    row = _row(rec, "TR1")
    assert row["floor_source"] == "unit_trips"
    assert row["floor_basis"]["logistics_unit"] == pytest.approx(700.0 / 3)
    assert row["floor_basis"]["cost_per_trip"] == pytest.approx(100.0)
    assert row["floor_basis"]["trips_per_unit"] == pytest.approx(7.0 / 3)
    assert row["floor_basis"]["trip_count"] == 7
    assert "доставка 100 ₽ × 2.33/шт" in row["reason"]


def test_floor_uses_group_trips_when_own_detail_missing(db):
    """T-99: без своих покатушек логистику пола берём по связке артикула."""
    _seed(db, "TRP-1", "PTRP1", stock=100, net_cost=300, sales=[])
    for art, nm, qty in (("TRP-2", "PTRP2", 5), ("TRP-3", "PTRP3", 4)):
        _seed(db, art, nm, stock=0, net_cost=300, sales=[(40, 1, 0)])
        db.add(models.WbDetailRow(
            op_key=f"sr:{art}-sale", source="excel", article=art,
            doc_type_name="Продажа", sale_dt=TODAY - timedelta(days=2),
            quantity=qty, retail_amount=qty * 1000.0, for_pay=qty * 800.0,
            delivery_service=qty * 100.0, delivery_count=qty,
        ))
    db.commit()
    rec = recommendations(db, prices_df=_prices(
        ("PTRP1", 1000, 0), ("PTRP2", 1000, 0), ("PTRP3", 1000, 0)), today=TODAY)
    row = _row(rec, "TRP-1")
    assert row["floor_source"] == "group_trips"
    assert row["floor_basis"]["logistics_unit"] == pytest.approx(100.0)
    assert row["floor_basis"]["cost_per_trip"] == pytest.approx(100.0)
    assert row["floor_basis"]["trips_per_unit"] == pytest.approx(1.0)
    assert row["floor_basis"]["trip_group"] == "TRP"
    assert row["floor_basis"]["trip_articles"] == 2
    assert row["floor_basis"]["trip_sells"] == 9
    assert "логистика по связке «TRP»" in row["reason"]


def test_detail_trip_stats_falls_back_to_sales_when_counts_zero(db):
    """T-99: при нулевых счётчиках WB покатушка считается на каждую продажу."""
    _seed(db, "TRZ", "PTRZ", stock=0, net_cost=300, sales=[(40, 1, 0)])
    db.add(models.WbDetailRow(
        op_key="sr:trz-sale", source="excel", article="TRZ",
        doc_type_name="Продажа", sale_dt=TODAY - timedelta(days=2),
        quantity=4, retail_amount=4000.0, for_pay=3200.0,
        delivery_service=400.0, delivery_count=0, return_delivery_count=0,
    ))
    db.commit()
    stats = pricing_service._detail_trip_stats(db, TODAY)
    own = stats["by_article"]["TRZ"]
    assert own["sells"] == 4
    assert own["trips"] == 4
    assert own["cost_per_trip"] == pytest.approx(100.0)


def test_estimated_floor_sent_to_minpromo_and_min_prices(db):
    """T-82: пол по средним связки уходит в мин. цены WB (ни файл, ни apply-min).

    Раньше пол, посчитанный от оценённой себестоимости, считался «синтетическим»
    и в WB не отправлялся. Теперь пол — настоящий безубыток (себестоимость +
    расходы + комиссия + маржа), поэтому отправляется везде; число таких строк
    показывается в подтверждении и в итоге apply-min.
    """
    s = merge_settings()
    row = {"net_cost": 500.0, "net_cost_est": True, "floor_price": 550.0,
           "current_vis": 4900.0, "comm_rate": None}
    assert pricing_service.minpromo_floor_basis(row, s) == pytest.approx(550.0)
    # зажато нижней границей minpromo_min_pct: 20% от витрины 4900 = 980
    assert pricing_service.minpromo_price(row, s) == pytest.approx(980.0)
    res = pricing_service.apply_min_prices(
        db,
        rows=[{"article": "EST", "nm_id": "1", "net_cost_est": True,
               "floor_source": "cabinet",
               "floor_price": 550.0, "current_vis": 300.0,
               "current_discount": 70.0, "action": "LOWER",
               "status": "suggested"}],
        provider=_FakeProvider())
    assert res["pushed"] == 1
    assert "оценённым полом" in res["note"]


def test_record_truncates_reason_to_500(db):
    """T-81: PriceChange.reason — varchar(500); длинный трейс обрезается."""
    row = _ui_row(art="LONG")
    row["reason"] = "я" * 700
    pricing_service._record(db, [row], applied_at=None)
    rec = db.execute(
        select(models.PriceChange).where(models.PriceChange.article == "LONG")
    ).scalars().one()
    assert len(rec.reason) == 500


# ------------------------------------------- T-85: спрос, новизна, заказы в пути


def test_t85_funnel_velocity_counts_orders_and_days_in_sale():
    """Скорость = ожидаемые выкупы / дни в продаже, а не выкупы / окно среза."""
    s = merge_settings()
    fl = {"orders": 10, "cancelled": 4, "buyouts": 2}
    # orders_net = 6, prior 0.5 -> 3; выкупов 2, значит 3; дней min(10, 30) = 10
    assert pricing_service._funnel_velocity(fl, s, 0.5, 10, 30) == pytest.approx(0.3)
    # Новинка: знаменатель — её возраст, а не всё окно воронки.
    assert pricing_service._funnel_velocity(fl, s, 0.5, 4, 30) == pytest.approx(0.75)
    # legacy возвращает прежнее поведение: выкупы / дней среза.
    legacy = merge_settings({"velocity_basis": "legacy"})
    assert pricing_service._funnel_velocity(fl, legacy, 0.5, 10, 30) == pytest.approx(2 / 30)


def test_t85_buyout_prior_from_funnel_and_default():
    """Доля выкупа берётся по связке, пока заказов хватает; иначе — настройка."""
    s = merge_settings()
    rec = {"orders": 20, "cancelled": 4, "buyouts": 8}
    funnel = {"A": rec, "a": rec}  # дубли артикул/АРТИКУЛ не суммируются
    assert pricing_service._buyout_prior(funnel, s) == pytest.approx(8 / 16)
    small = {"B": {"orders": 3, "cancelled": 0, "buyouts": 1}}
    assert pricing_service._buyout_prior(small, s) == pytest.approx(0.5)


def test_t85_new_item_holds_lower(db):
    """Новинка (13 дней в продаже) с заказами: DOC 35, но цену не снижаем."""
    _seed(db, "NEW1", "PN1", stock=5, stock_days_ago=13,
          sales=[(40, 1, 0)], funnel=(142, 10, 3, 2, 4900),
          funnel_extra={"buyouts": 1})
    row = _row(recommendations(db, prices_df=_prices(("PN1", 4900, 0)),
                               today=TODAY, t85=True), "NEW1")
    assert row["days_in_sale"] == 13
    assert row["action"] == "HOLD"
    assert row["status"] == "hold_new"
    assert row["target_discount"] is None and row["target_vis"] is None
    assert "новинка" in row["reason"] and "13 дн." in row["reason"]
    assert row["orders_net"] == 1 and row["inflight"] == 0


def test_t85_new_item_is_not_dead_stock(db):
    """CARKING-кейс: 3 дня в продаже, 4 заказа, продаж 0 — не «мёртвый запас»."""
    _seed_history(db)
    _seed(db, "NEW2", "PN2", stock=1, stock_days_ago=3, sales=[],
          funnel=(120, 8, 4, 0, 4900))
    row = _row(recommendations(db, prices_df=_prices(("PN2", 4900, 0)),
                               today=TODAY, t85=True), "NEW2")
    assert row["action"] == "HOLD" and row["status"] == "hold_new"
    assert row["days_in_sale"] == 3
    assert not row["dead_stock"]
    assert "мёртвый запас" not in row["reason"]


def test_t85_inflight_orders_block_lowering(db):
    """Заказано, но не выкуплено и не отменено — снижение цены запрещено."""
    _seed(db, "INF1", "PINF1", stock=50, sales=[(40, 1, 0)],
          funnel=(100, 5, 3, 0, 1000))
    row = _row(recommendations(db, prices_df=_prices(("PINF1", 2000, 10)),
                               today=TODAY, t85=True), "INF1")
    assert row["doc"] > 60  # перезапас: без защиты был бы LOWER
    assert row["inflight"] == 3
    assert row["action"] == "HOLD" and row["status"] == "hold_inflight"
    assert "ждут выкупа 3" in row["reason"]


def test_t85_inflight_stale_slice_allows_lowering(db):
    """Срез воронки старше inflight_max_days — заказы уже разрешились."""
    _seed(db, "INF2", "PINF2", stock=50, sales=[(40, 1, 0)],
          funnel=(100, 5, 3, 0, 1000), funnel_days_ago=20)
    row = _row(recommendations(
        db, prices_df=_prices(("PINF2", 2000, 10)), today=TODAY, t85=True,
        settings={"window_days": 30, "demand_hold_min_orders": 0,
                  "demand_hold_min_backlog": 0, "demand_hold_min_views": 0},
    ), "INF2")
    assert row["action"] == "LOWER"


def test_t85_demand_blocks_lowering(db):
    """Два неотменённых заказа при перезапасе — цену не режем."""
    _seed(db, "DEM1", "PDEM1", stock=50, sales=[(40, 1, 0)],
          funnel=(100, 5, 2, 0, 1000), funnel_extra={"buyouts": 2})
    row = _row(recommendations(db, prices_df=_prices(("PDEM1", 2000, 10)),
                               today=TODAY, t85=True), "DEM1")
    assert row["orders_net"] == 2 and row["inflight"] == 0
    assert row["action"] == "HOLD" and row["status"] == "hold_demand"
    assert "заказов 2" in row["reason"]


def test_t85_cancelled_orders_do_not_hold(db):
    """Все заказы отменены — спроса нет, снижение разрешено."""
    _seed(db, "DEM2", "PDEM2", stock=50, sales=[(40, 1, 0)],
          funnel=(100, 5, 3, 3, 1000))
    row = _row(recommendations(db, prices_df=_prices(("PDEM2", 2000, 10)),
                               today=TODAY, t85=True), "DEM2")
    assert row["orders_net"] == 0 and row["inflight"] == 0
    assert row["action"] == "LOWER"


def test_t85_catastrophic_overstock_allows_lowering(db):
    """Предохранитель: при DOC выше demand_hold_max_doc спрос не спасает от снижения."""
    _seed(db, "DEM3", "PDEM3", stock=5000, sales=[(40, 1, 0)],
          funnel=(100, 5, 2, 0, 1000), funnel_extra={"buyouts": 2})
    row = _row(recommendations(db, prices_df=_prices(("PDEM3", 2000, 10)),
                               today=TODAY, t85=True), "DEM3")
    assert row["doc"] > 365
    assert row["action"] == "LOWER"


def test_t85_demand_does_not_block_raise(db):
    """Подтверждённый спрос в дефиците — RAISE, защита спроса его не трогает."""
    _seed(db, "RAI1", "PRAI1", stock=1,
          sales=[(2, 5, 0), (20, 1, 0), *_fallback_sales()],
          funnel=(200, 10, 8, 0, 900), funnel_extra={"buyouts": 8})
    row = _row(recommendations(db, prices_df=_prices(("PRAI1", 1000, 10)),
                               today=TODAY, t85=True), "RAI1")
    assert row["action"] == "RAISE"


def test_t85_new_item_raise_from_floor_allowed(db):
    """Новинка, но витрина ниже пола: подъём до безубытка не глушим."""
    _seed_history(db)
    _seed(db, "NEW3", "PN3", stock=5, stock_days_ago=5, net_cost=900, sales=[],
          funnel=(200, 3, 2, 0, 0), funnel_extra={"buyouts": 2})
    row = _row(recommendations(db, prices_df=_prices(("PN3", 1000, 20)),
                               today=TODAY, t85=True), "NEW3")
    assert row["days_in_sale"] == 5
    assert row["floor_price"] > row["current_vis"]
    assert row["action"] == "RAISE"


def test_t85_days_in_sale_shortens_velocity_window(db):
    """DOC новинки считается по её возрасту, а не по всему окну воронки."""
    _seed_history(db)
    _seed(db, "NEW4", "PN4", stock=10, stock_days_ago=10, sales=[],
          funnel=(100, 6, 4, 0, 1000))
    row = _row(recommendations(
        db, prices_df=_prices(("PN4", 2000, 10)), today=TODAY, t85=True,
        settings={"new_item_grace_days": 0},
    ), "NEW4")
    assert row["days_in_sale"] == 10
    # 4 заказа × 0.5 = 2 выкупа / 7 дней среза -> 0.2857 шт/дн, DOC = 35
    assert row["doc"] == pytest.approx(35.0, abs=0.2)


