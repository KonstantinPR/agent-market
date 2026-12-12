"""Автопилот скидок Wildberries.

По каждому товару собираются сигналы (скорость продаж и тренд/сезонность,
остатки/DOC, unit-экономика из истории продаж, воронка продаж, текущая цена
и скидка WB, докупаемость) и по правилам R1-R10 формируется целевая скидка.
Применение — через WbProvider.update_prices (POST upload/task), меняется только
скидка (базовая цена price не трогается).

Цена никогда не опускается ниже floor_price (break-even по unit-экономике).
"""
import json
import math
import re
from datetime import date, datetime, timedelta
from typing import Optional

import pandas as pd
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app import models
from app.providers import factory as provider_factory
from app.services import excel_io
from app.services import promo_limits as promo_limits_service
from app.services.article_groups import article_token, prefix_group
from app.services.cabinets import provider_credentials, run_per_link


def _cab_provider(db=None):
    """Провайдер WB с creds активного кабинета (иначе из .env).

    Contextvar активной связки виден не всегда (эндпоинт в другом треде
    threadpool, чем get_db) — тогда читаем связку из сессии, чтобы не уйти
    молча на .env-ключ другого продавца (см. `cabinets.provider_credentials`).
    """
    creds = provider_credentials(db, "wb")
    return provider_factory.get_wb_provider(credentials=creds or None)

DEAD_STOCK_PRICE_BASE = 500.0
DEAD_STOCK_DAYS_MAX = 180.0

PRICING_DEFAULTS = {
    "window_days": 14,
    "target_doc": 30,
    "doc_low": 14,
    "doc_high": 60,
    "floor_margin_pct": 10.0,
    "max_discount_pct": 50.0,
    "max_raise_pct": 15.0,
    "max_drop_pct": 15.0,
    # R18: мягкость снижения цены. Во сколько раз делить расчётную дельту
    # LOWER (1 — как раньше, 4 — снижение в 4 раза мягче). Повышения цены
    # от этого параметра не зависят; минимальный шаг (min_delta_pp) не
    # смягчается — правило «коррекция обязательна» и защита от флапа целы.
    "lower_soften": 4.0,
    "min_delta_pp": 1.0,
    "cooldown_days": 3,
    "season_adj": True,
    "season_damp": 0.5,
    "min_days_with_sales": 5,
    "hot_conv_pct": 1.5,
    "hot_backlog_factor": 2.0,
    "return_penalty": 0.3,
    "dead_stock_days": 7,
    # T-78 (R4): потолок скидки для МЁРТВОГО ЗАПАСА (продаж нет ≥ dead_stock_days,
    # v_proj ≤ 0). Общий max_discount_pct считается от базовой цены, а витринная
    # скидка WB (автоакция) может быть уже выше него — тогда потолок запрещал
    # снижение, и обязательный шаг разворачивался в RAISE: цену непродающегося
    # товара поднимали на 1 п.п. Мёртвым разрешаем идти глубже общего потолка, но
    # не глубже dead_max_discount_pct и никогда ниже пола floor_price; шаг за
    # проход по-прежнему ограничен max_drop_pct.
    "dead_max_discount_pct": 80.0,
    "low_conv_pct": 0.7,
    "fallback_window_days": 90,
    # «Рейтинг по отзывам» из воронки продаж (1..5): чем выше рейтинг — тем
    # меньше скидку мы даём при снижении (ценный товар). От 0 = нет данных
    # ограничений нет.
    "min_rating_reviews": 4.0,
    "raise_pct_replenishable": 10.0,
    # Ценность товара (value из каталога) относительно себестоимости: чем больше
    # value превышает net_cost (value/net_cost), тем ценнее товар — тем меньше
    # скидка при LOWER. Порог value_ratio_low = при значении ≤ себестоимости
    # ограничений нет (1.0), value_ratio_high = при таком отношении и выше скидку
    # не увеличиваем вовсе (0.0); между порогами — линейно.
    "value_ratio_low": 1.0,
    "value_ratio_high": 4.0,
    # T-95: ориентир доходности капитала (депозит). Сигнал «неинтересный товар»
    # и цель мягкого снижения для переоценённых товаров без спроса. 20% годовых —
    # ориентир банковского депозита; 40% — целевая маржа при перегреве цены.
    "deposit_annual_pct": 20.0,
    # T-95: если витрина/полная себестоимость >= порога и спрос слабый/продаж нет,
    # защита «ценный товар» не блокирует снижение; цель — маржа ~2× депозитного
    # ориентира (но не ниже пола). 0 = выключить правило.
    # Полная себестоимость = закупка + комиссия МП + логистика + хранение + прочие удержания/штрафы.
    "overprice_ratio_gate": 10.0,
    "overprice_target_margin_pct": 40.0,
    # T-95: разрешать R19 опускать скидку НИЖЕ плана WB (т.е. снижать цену ниже
    # рекомендации акции) только для переоценённых/низкодоходных товаров.
    # По умолчанию выкл.: план WB остаётся жёстким потолком скидки.
    "promo_plan_allow_below_unprofitable": False,
    "promo_plan_below_max_pp": 2.0,
    # T-14: качественные гейты для RAISE. Рейтинг здесь — «Рейтинг по отзывам»
    # из воронки продаж (1..5): низкий рейтинг не даёт поднимать цену.
    "min_rating_for_raise": 4.2,
    "min_conv_buyout_for_raise": 40.0,
    "max_cancel_ratio_for_raise": 0.2,
    "max_return_rate_for_raise": 15.0,
    # T-14: strong signals → bolder RAISE
    "strong_rating": 4.5,
    "strong_buyout_conv": 60.0,
    "strong_return_rate": 5.0,
    "strong_margin_pct": 30.0,
    "raise_boost_pct": 25.0,
    # T-21: нулевые/мёртвые товары + противовес автоскидкам WB
    "show_zero": False,
    "dead_min_discount": 1.0,
    "prefer_raise": True,
    "prefer_raise_bias": 0.15,
    # «Режим кассы»: срочность продаж. Один коэффициент со знаком:
    #   > 0 — срочно нужны деньги (кассовый разрыв): снижаем охотнее и глубже,
    #         зоны DOC сдвигаются в сторону снижения, шаг роста цены гасится;
    #   < 0 — деньги есть, продажи притормаживаем: поднимаем охотнее, снижение
    #         мягче (усиливает противовес prefer_raise);
    #   0 — нейтрально (текущее поведение). Диапазон −2..+2.
    "cash_flow_bias": 0.0,
    # T-24: какие параметры влияют на решение (панель-чекбоксы в UI);
    # выключенный фактор не меняет цену на основании своего сигнала.
    "use_inventory": True,
    "use_sales": True,
    "use_orders": True,
    "use_margin": True,
    "use_replenishable": True,
    "use_season": True,
    "use_reviews": True,
    "use_quality": False,
    "use_returns": False,
    # Версия расчёта: "new" — правила R1-R10 (рекомендуется), "old" — порт
    # старой эвристики из finance/price_module (НЕ рекомендуется, только для
    # сравнения результатов; общие стражи безопасности действуют в обеих).
    "mode": "new",
    # T-31: акции WB (Календарь акций). promo_enabled = «разгружать акцией».
    #
    # ВАЖНО, что делает это правило. WB отбирает товары в автоакции САМ (для
    # «хитов» — товары с ≥1 заказом за месяц, для «Новинок» — добавленные за
    # 10 дней), а /promotions/nomenclatures на автоакциях отдаёт 422 — список
    # кандидатов нам недоступен. Поэтому «выполнить план участия» выбором
    # товаров НЕВОЗМОЖЕН, и ranging-лестница не является нашей целью:
    # participationRate — это доля НАШИХ товаров в акции (её считает WB от
    # своего пула in_promo_total + not_in_promo_total), а не порог скидки.
    #
    # Что правило делает на самом деле: помогает продать залежалое дёшево,
    # освобождая капитал. Отбор — score «жертвенности»: чем дольше нет
    # продаж, чем дешевле резать (себестоимость/цена) и чем больше лежит —
    # тем лучше кандидат. Шаг вниз — promo_push_pct, ограничен суммарно
    # max_drop_pct (общий лимит падения скидки за проход) и promo_max_beyond_floor_pp
    # относительно порога безубытка. (2) T-41 (R19): не уходить ниже скидки,
    # рекомендованной акцией WB (planDiscount из nomenclatures; только
    # regular-акции) — финальный потолок.
    "promo_enabled": False,
    "promo_push_pct": 2.0,
    "promo_max_beyond_floor_pp": 5.0,
    # Сколько товаров максимум разгружать за один проход (вместо старой
    # арифметики «сколько нужно для participation» — она считалась от
    # len(rows), т.е. от всех наших товаров, а WB считает от своего пула).
    "promo_max_rows": 30,
    # Порог «залежалось»: нет продаж N дней. Товары свежее этого порога
    # разгрузкой не трогаем, даже если формально набрали score.
    "promo_min_stale_days": 30,
    # Защита живых товаров: сбыт быстрее N шт/дн разгрузка не трогает.
    "promo_protect_velocity": 0.5,
    # T-32 (R12): подтверждённый спрос поднимает цену вопреки зоне DOC.
    # Сигналы спроса (выкупы/корзина/рейтинг/конверсия) при наборе
    # demand_min_signals из 4 перекрывают «обычный» шаг по остатку и дают
    # RAISE на demand_raise_pct %, но только пока DOC ≤ demand_raise_max_doc
    # (в глубоком перезапасе не поднимаем — там товар не распродаётся).
    "demand_raise": True,
    "demand_min_buyouts": 3,
    "demand_min_backlog": 5,
    "demand_min_rating": 4.5,
    "demand_min_conv_pct": 1.0,
    "demand_min_signals": 2,
    "demand_raise_pct": 15.0,
    "demand_raise_max_doc": 120.0,
    # T-46 (R20): градиент силы спроса для R12. Чем выше конверсия заказов
    # (orders/views) и чем больше «в корзине, но не куплено» относительно
    # просмотров (backlog/views, backlog = adds−orders), тем сильнее подъём:
    # от demand_raise_pct (спрос едва подтверждён) до demand_raise_pct_max
    # (очень сильный спрос). Ниже порогов *_low_pct компонента = 0, выше
    # *_high_pct = 1; вес заказов выше, чем «в корзине» (сделка весомее интереса).
    # demand_boost_min_orders — объёмный предохранитель: при меньшем числе
    # заказов шкала пропорционально гасится (малая выборка не разгоняет цену).
    "demand_raise_pct_max": 25.0,
    "demand_conv_low_pct": 2.0,
    "demand_conv_high_pct": 7.0,
    "demand_cart_low_pct": 3.0,
    "demand_cart_high_pct": 12.0,
    "demand_boost_min_orders": 3,
    # T-32 (R13): скорость продаж из воронки, если по строке Sales за окно
    # пусто (нет выручки), но в воронке есть активность. T-85: по умолчанию
    # считаем по заказам с учётом отмен (orders_net), а не только по выкупам —
    # иначе новинка без выкупов выглядит «мёртвой», а DOC завышается в разы.
    # velocity_basis: orders_net (заказы−отмены × доля выкупа) | orders |
    # buyouts | legacy (старое поле funnel_velocity_field).
    "velocity_from_funnel": True,
    "funnel_velocity_field": "buyouts",
    "velocity_basis": "orders_net",
    # T-85 (R22): ожидаемая доля выкупа от неотменённых заказов, если по связке
    # ещё нельзя оценить её по факту (нужно orders_buyout_prior_min_orders).
    # На кабинете 5 факт ≈ 90 / 169 ≈ 53 %, поэтому 0.5 — осторожная оценка.
    "orders_buyout_prior": 0.5,
    "orders_buyout_prior_min_orders": 10,
    # T-85 (R23): «дней в продаже» — от первого остатка на складе. Пока товар
    # новее порога, цену не двигаем: статистики мало, а скидка «съедает»
    # маржу, которую товар ещё может принести по текущей цене.
    "new_item_grace_days": 21,
    # T-85 (R24): спрос останавливает снижение цены. Заказы/корзина/конверсия
    # означают, что покупатели уже готовы платить текущую цену; снижать её
    # сразу после заказа — терять маржу и обесценивать покупку для покупателя.
    "demand_hold_min_orders": 2,
    "demand_hold_min_backlog": 5,
    "demand_hold_min_views": 20,
    # Предохранитель от «вечного удержания»: при катастрофическом перезапасе
    # (DOC выше порога) спрос уже не оправдывает простой — снижение разрешено.
    "demand_hold_max_doc": 365.0,
    # T-85 (R24): заказы «в пути» (заказано, но ещё не выкуплено и не
    # отменено). Пока они не разрешились, цену не снижаем: покупатель уже
    # заплатил по текущей цене, а выкуп/отмена вот-вот произойдут.
    "protect_inflight_orders": True,
    "inflight_max_days": 14,
    # T-32/T-82 (R14): нет unit-экономики, но есть остаток и себестоимость.
    # Включено — пол безубытка считается по формуле
    # (себестоимость + логистика + хранение + услуги) / (1 − комиссия − маржа),
    # где недостающие цифры берутся из средних по связке (см. econ_lookback_days
    # и no_econ_*), решение (мёртвый/перезапас → LOWER) принимается по нему
    # вместо SKIP. Выключено — прежний SKIP skipped_no_ratio.
    # net_cost<=0 → SKIP всегда.
    "no_econ_floor": True,
    # T-82: за какое окно считать средние комиссию/логистику/хранение/услуги по
    # связке для строк без собственной unit-экономики. 14 дней решения слишком
    # мало (на кабинете 5 — 29 артикулов), 90 дней дают устойчивые медианы.
    "econ_lookback_days": 90,
    # T-82: константы на случай, когда в связке вообще нет продаж (нет из чего
    # считать средние). Комиссия — % от цены, остальное — ₽/шт.
    "no_econ_comm_pct": 20.0,
    "no_econ_logistics": 120.0,
    "no_econ_storage": 0.0,
    "no_econ_services": 20.0,
    # T-81 (R14): себестоимость не заведена в каталоге — пол по R14 посчитать
    # нечем, и товар уходил в SKIP skipped_no_ratio (живой случай: 36 платьев
    # JZA* с остатком и без продаж). Оцениваем себестоимость по средней
    # себестоимости соседей по иерархии: группа товаров → наименование →
    # префикс артикула до первого дефиса. Оценка НЕ пишется в каталог: живёт
    # только в этом прогоне и помечается в строке net_cost_est/cost_source/
    # cost_peers. Синтетический пол не уходит в «Минимальные цены» и
    # «Мин. цена автоакций». estimate_cost_min_peers — сколько соседей с
    # себестоимостью нужно, чтобы средней можно было верить.
    "estimate_missing_cost": True,
    "estimate_cost_min_peers": 3,
    # T-32 (R15): ценность остатка (qty × net_cost) — колонка и вес при
    # приоритизации (100×100 ₽ ≠ 1000×100 ₽).
    "stock_value_weight": True,
    # T-33 (R16): межсвязочное влияние. Если у пользователя выбрана «главная
    # связка» (users.main_cabinet_id), остальные связки подстраиваются под её
    # свежую рекомендацию: при RAISE главной локальная цена поднимается как
    # минимум на половину (main_influence_pct) от относительного изменения
    # витринной цены главной, но не против локального спроса. Влияют только
    # повышения главной (её снижения игнорируются). follow_main=0 — выключить.
    "follow_main": True,
    "main_influence_pct": 50.0,
    # T-48: минимальная цена автоакций WB — НЕ фактическая цена, а граница, ниже
    # которой WB не должен опускать цену в автоакциях («Цены и скидки» → «Обновить
    # через Excel» → «Минимальные цены и блокировки для автоакций»). Действует
    # 30 дней с момента обновления; WB API метода для неё нет, поэтому доставка
    # — экспорт файла в шаблоне кабинета.
    "minpromo_mode": "floor_reserve",   # floor | floor_reserve | current_minus | formula
    "minpromo_reserve_pct": 5.0,        # запас над полом безубыточности, %
    "minpromo_drop_pct": 15.0,          # «от текущей цены −N%», %
    "minpromo_buyout": 1.0,             # коэф. выкупа: логистика/коэффициент в формуле
    "minpromo_tax_pct": 0.0,            # налог на прибыль, % (только режим formula)
    "minpromo_ads_pct": 0.0,            # доля рекламы в выручке, % (только режим formula)
    "minpromo_margin_pct": 0.0,         # целевая маржа, % (только режим formula)
    "minpromo_round": 1.0,              # шаг округления вверх: 1 / 10 / 50 / 100 ₽
    "minpromo_block": False,            # заблокировать снижение скидки автоакцией
    "minpromo_block_days": 30.0,        # 7 | 30 | 0 (бессрочно)
    "minpromo_min_pct": 20.0,           # нижняя граница, % от текущей цены
    "minpromo_max_pct": 80.0,           # верхняя граница, % от текущей цены
    # T-76 (R20): сохранение выгодных акций WB при повышении цены. Акция
    # автоучастия держит товар, пока витрина ≤ «плановой цены» (порог «до N ₽»).
    # Автопилот не поднимает цену выше этого порога, если повышение выбило бы
    # товар из акции; выходит только из наименее выгодных (низкий порог).
    # gap — запас под порогом, % (5% → цена не выше 95% порога). Убыточную цену
    # (маржа при цели < promo_keep_min_margin_pct) не сохраняем.
    "promo_keep_enabled": True,
    "promo_keep_gap_pct": 5.0,
    "promo_keep_min_margin_pct": 0.0,
    "promo_keep_warn_days": 7.0,        # с какого возраста порогов предупреждать
    "promo_keep_expire_days": 30.0,     # старше — пороги не применяются
}


def merge_settings(payload=None) -> dict:
    """Склеивает параметры из запроса с дефолтами (только известные ключи).

    date_from/date_to — строки ISO (период анализа из шапки), пропускаются
    как есть; применяются в recommendations() поверх window_days.
    """
    out = dict(PRICING_DEFAULTS)
    payload = dict(payload or {})
    # T-82: старое имя настройки (пол = себестоимость × (1 + маржа)) — это тот
    # же флаг «считать пол без unit-экономики», просто формула теперь полная.
    if "no_econ_floor" not in payload and "no_econ_cost_floor" in payload:
        payload["no_econ_floor"] = payload["no_econ_cost_floor"]
    for key, value in payload.items():
        if key in ("date_from", "date_to") and value:
            try:
                date.fromisoformat(str(value)[:10])
            except (TypeError, ValueError):
                continue
            out[key] = str(value)[:10]
            continue
        if key not in out:
            continue
        if isinstance(out[key], bool):
            out[key] = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "on", "yes")
        elif isinstance(out[key], str):
            out[key] = value if isinstance(value, str) else out[key]
        else:
            try:
                out[key] = float(value)
            except (TypeError, ValueError):
                continue
    return out


# --- T-81: оценка себестоимости по соседям -----------------------------------
# У товара без себестоимости в каталоге пол безубытка (R14) посчитать нечем, и
# он уходил в SKIP skipped_no_ratio. Здесь считается средняя себестоимость
# соседей по трём ступеням: группа товаров (PREFIXES_ART_DICT) → наименование →
# префикс артикула до первого дефиса. Оценка используется ТОЛЬКО в этом прогоне.
COST_SOURCE_LABELS = {
    "group": "группа",
    "name": "наименование",
    "prefix": "префикс артикула",
}


def _norm_name(name) -> str:
    """Наименование для сравнения: без регистра, лишних пробелов и ёлочек."""
    return " ".join(str(name or "").lower().split())


def _mean(values) -> float:
    values = list(values)
    return sum(values) / len(values) if values else 0.0


def estimate_missing_costs(products: dict, s: dict) -> tuple[dict, dict]:
    """Средняя себестоимость соседей для товаров, у которых net_cost = 0.

    products: article -> {"name": str, "net_cost": float, ...} (весь каталог,
    а не только видимые строки — соседи нужны именно из каталога).

    Возвращает ``(est, miss)``:
      est  — article -> {"cost", "source", "basis", "peers"} (оценка удалась);
      miss — article -> диагностика по всем ступеням (оценки нет) — она уходит
             в «Причину» SKIP, чтобы было видно, чего не хватило.

    Ступени перебираются по порядку, побеждает первая, где набралось не меньше
    ``estimate_cost_min_peers`` товаров с известной себестоимостью. Оценка
    округляется до копеек и в каталог не пишется.
    """
    min_peers = max(1, int(_num(s.get("estimate_cost_min_peers"), 3)))
    known = []
    for art, prod in products.items():
        cost = _num(prod.get("net_cost"))
        if cost > 0:
            known.append((cost, _norm_name(prod.get("name")),
                          prefix_group(art), article_token(art)))
    by_group: dict = {}
    by_name: dict = {}
    by_prefix: dict = {}
    for cost, name, grp, token in known:
        by_group.setdefault(grp, []).append(cost)
        if name:
            by_name.setdefault(name, []).append(cost)
        if token:
            by_prefix.setdefault(token, []).append(cost)

    est: dict = {}
    miss: dict = {}
    for art, prod in products.items():
        if _num(prod.get("net_cost")) > 0:
            continue
        name = _norm_name(prod.get("name"))
        grp = prefix_group(art)
        token = article_token(art)
        candidates = (
            ("group", grp, by_group.get(grp) or []),
            ("name", name, by_name.get(name) or []),
            ("prefix", token, by_prefix.get(token) or []),
        )
        for source, basis, peers in candidates:
            if basis and len(peers) >= min_peers:
                est[art] = {"cost": round(_mean(peers), 2), "source": source,
                            "basis": basis, "peers": len(peers)}
                break
        else:
            miss[art] = {
                "group": grp, "group_peers": len(by_group.get(grp) or []),
                "name": name, "name_peers": len(by_name.get(name) or []),
                "prefix": token, "prefix_peers": len(by_prefix.get(token) or []),
                "min_peers": min_peers,
            }
    return est, miss


def project_velocity(v_now: float, v_prev: float, season_adj: bool = True, damp: float = 0.5) -> float:
    """Скорость с учётом текущего тренда (momentum-сезонность).

    Единая точка проекции скорости: позже сюда же можно подставить
    недельный индекс или сравнение год-к-году без изменения правил.
    """
    if not season_adj or v_now <= 0:
        return float(v_now)
    if v_prev <= 0:
        return float(v_now)
    g = max(0.5, min(2.0, v_now / v_prev))
    return float(v_now * (g ** damp))


def _funnel_velocity(fl: dict, s: dict, prior: float,
                     days_in_sale: Optional[int], funnel_days: int) -> float:
    """T-85 (R13/R22): скорость из воронки с учётом заказов и дней в продаже.

    Раньше знаменателем было всё календарное окно среза воронки, а числителем —
    только выкупы. Для новинки это завышало DOC в разы: 1 выкуп / 30 дней = 0.03
    шт/дн при том, что товар в продаже 13 дней. Теперь:

        basis = orders_net (заказы − отмены) | orders (сырые заказы) | buyouts
        count = max(buyouts, basis × orders_buyout_prior)   # выкуп — факт, заказ — ожидание
        days  = min(дней_в_продаже, дней_среза), но не меньше 1
        v     = count / days

    ``max`` не даёт «потерять» уже случившиеся выкупы, если доля выкупа по
    связке ниже фактической. ``velocity_basis = "legacy"`` возвращает прежнее
    поведение (``funnel_velocity_field / дней_среза``).
    """
    basis = str(s.get("velocity_basis") or "orders_net").strip().lower()
    buyouts = max(int(fl.get("buyouts") or 0), 0)
    orders = max(int(fl.get("orders") or 0), 0)
    cancelled = max(int(fl.get("cancelled") or 0), 0)
    if basis == "legacy":
        # Прежнее поведение: выкупы (или выбранное поле) / всё окно среза.
        count = _num(fl.get(str(s.get("funnel_velocity_field") or "buyouts")))
        if count <= 0 or funnel_days <= 0:
            return 0.0
        return count / funnel_days
    if basis == "buyouts":
        count = float(buyouts)
    elif basis == "orders":
        count = max(float(buyouts), orders * prior)
    else:  # orders_net — по умолчанию
        count = max(float(buyouts), max(orders - cancelled, 0) * prior)
    if count <= 0:
        return 0.0
    days = funnel_days
    if days_in_sale is not None:
        item_days = max(int(days_in_sale), 1)
        days = min(item_days, funnel_days) if funnel_days > 0 else item_days
    if days <= 0:
        return 0.0
    return count / days


def _buyout_prior(funnel: dict, s: dict) -> float:
    """T-85 (R22): доля выкупа от неотменённых заказов по свежему срезу связки.

    Срез воронки хранит записи под двумя ключами (артикул и АРТИКУЛ), поэтому
    перед суммированием дубли убираем по id. Если заказов мало или выкупов ещё
    нет (заказы «в пути»), возвращаем настройку ``orders_buyout_prior``.
    """
    default = _clamp(_num(s.get("orders_buyout_prior"), 0.5), 0.05, 1.0)
    seen: dict = {}
    for rec in funnel.values():
        seen[id(rec)] = rec
    orders_net = sum(max(int(r.get("orders") or 0) - int(r.get("cancelled") or 0), 0)
                     for r in seen.values())
    buyouts = sum(max(int(r.get("buyouts") or 0), 0) for r in seen.values())
    min_orders = int(_num(s.get("orders_buyout_prior_min_orders"), 10))
    if orders_net < max(min_orders, 1) or buyouts <= 0:
        return default
    return _clamp(buyouts / orders_net, 0.1, 1.0)


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


def _num(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _cash_flow_bias(s: dict) -> float:
    """«Режим кассы»: >0 — срочно нужны деньги (снижаем охотнее), <0 — деньги
    есть (поднимаем/придерживаем), 0 — нейтрально. Диапазон −2..+2."""
    return _clamp(_num(s.get("cash_flow_bias"), 0.0), -2.0, 2.0)


def _bias_shift(s: dict) -> float:
    """Итоговый сдвиг зон DOC: противовес автоскидкам (prefer_raise) вверх,
    режим кассы (cash_flow_bias) — в обратную сторону. Ограничен −0.5..+1.0,
    чтобы зоны не вырождались."""
    pref = _num(s.get("prefer_raise_bias")) if s.get("prefer_raise") else 0.0
    return _clamp(pref - 0.6 * _cash_flow_bias(s), -0.5, 1.0)


def _damp_raise_settings(s: dict) -> dict:
    """При срочности (cash_flow_bias>0) гасит величину шага роста цены.

    Возвращает копию настроек с уменьшенными «растущими» процентами (или тот же
    объект, если срочность не задана). Повышение цены при этом не выключается —
    только становится осторожнее."""
    urgency = _cash_flow_bias(s)
    scale = _clamp(1.0 - 0.4 * max(0.0, urgency), 0.4, 1.0)
    if scale >= 1.0:
        return s
    out = dict(s)
    for key in ("max_raise_pct", "raise_pct_replenishable",
                "demand_raise_pct", "demand_raise_pct_max"):
        out[key] = _num(out.get(key)) * scale
    return out


def _wb_id(db: Session) -> int:
    return db.execute(
        select(models.Marketplace.id).where(models.Marketplace.code == "wb")
    ).scalar_one()


def load_prices_from_db(
    db: Session, marketplace: str = "wb"
) -> tuple[Optional[pd.DataFrame], Optional[datetime]]:
    """Цены из локального снимка price_snapshots вместо живого API WB.

    Зачем: `WbProvider.get_prices()` тянет ~9 страниц discounts-prices-api
    (лимит 5 запросов/мин, ~8 с на ответ) — 80-145 с на каждый пересчёт, при том
    что CPU приложения в это время простаивает (замер: 0.1 ядра из 24). Те же
    значения уже лежат в БД: refresh.pull_wb_prices -> sync.upsert_price_snapshots.

    В снимке по строке на РАЗМЕР (83 608 строк на 8361 карточку), а расчёт
    оперирует nmID, поэтому размеры сворачиваем в одну цену на карточку.
    Сверено с живым API на 8361 карточке: цены совпали на 100 %, скидки на 99.6 %.

    Возвращает (DataFrame в формате get_prices(), updated_at снимка).
    DataFrame пустой, если снимка нет — вызывающий решает, идти ли в сеть.
    """
    rows = db.execute(
        select(
            models.PriceSnapshot.nm_id,
            models.PriceSnapshot.article,
            models.PriceSnapshot.price,
            models.PriceSnapshot.discounted_price,
            models.PriceSnapshot.discount,
        ).where(models.PriceSnapshot.marketplace == marketplace)
    ).all()
    if not rows:
        return None, None
    updated_at = db.execute(
        select(func.max(models.PriceSnapshot.updated_at)).where(
            models.PriceSnapshot.marketplace == marketplace
        )
    ).scalar()

    df = pd.DataFrame(
        rows, columns=["nm_id", "vendorCode", "price", "discountedPrice", "discount"]
    )
    for col in ("nm_id", "vendorCode"):
        df[col] = df[col].fillna("").astype(str).str.strip()
    for col in ("price", "discountedPrice", "discount"):
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    df = df[df["nm_id"] != ""]
    if df.empty:
        return None, updated_at
    # По строке на размер — сворачиваем в одну цену на карточку (max), чтобы
    # результат не зависел от порядка строк, как это было у «последней строки».
    df = df.sort_values("price").drop_duplicates(subset="nm_id", keep="last")
    return df.rename(columns={"nm_id": "nmID"}), updated_at


def resolve_prices(
    db: Session,
    provider=None,
    allow_network: bool = True,
) -> tuple[Optional[pd.DataFrame], Optional[datetime], str]:
    """Цены для расчёта: снимок из БД, а если его нет — живой API WB.

    Снимок — основной источник: расчёт не должен ждать 80-145 с сети. Сеть
    остаётся запасным путём, чтобы не сломать расчёт на пустой БД (например,
    в тестах, где price_snapshots очищается, или до первого обновления цен).

    Возвращает (DataFrame, updated_at снимка, источник "db" | "wb_api").
    """
    df, updated_at = load_prices_from_db(db)
    if df is not None and not df.empty:
        return df, updated_at, "db"
    if not allow_network:
        return None, None, "db"
    prov = provider or _cab_provider(db)
    return prov.get_prices(), None, "wb_api"


def _normalize_prices(prices_df: Optional[pd.DataFrame]) -> dict:
    """nmID -> {price, discount}. Терпим к разным наборам колонок провайдера."""
    out: dict = {}
    if prices_df is None or prices_df.empty:
        return out
    for row in prices_df.to_dict("records"):
        nm = str(row.get("nmID", row.get("nm_id", ""))).strip()
        if not nm:
            continue
        price = _num(row.get("price"))
        if price <= 0:
            continue
        discount = _num(row.get("discount"))
        if "discountedPrice" in row and discount == 0:
            disc_price = _num(row.get("discountedPrice"))
            if price > disc_price > 0:
                discount = (price - disc_price) / price * 100
        out[nm] = {"price": price, "discount": max(0.0, min(discount, 100.0))}
    return out


def _funnel_slice(db: Session, date_from: date, date_to: date) -> tuple[dict, int, Optional[date]]:
    """Последний срез воронки, пересекающий окно [date_from, date_to].

    Воронка WB — снимок за период (не по дням), поэтому берём одну (максимально
    свежую) запись среза и не суммируем срезы. Возвращает
    (метрики, дней_в_срезе, дата_конца_среза).
    Метрики — расширенный набор (рейтинги, выкупы, конверсии, остатки WB, WB Клуб,
    вишлисты). Ключи — и как в БД, и в верхнем регистре (артикулы продуктов могут
    отличаться регистром от воронки/детализации). Дней_в_срезе нужен для R13
    (скорость из воронки), дата_конца — для R24 (насколько свежи «заказы в пути»).
    """
    snap = db.execute(
        select(models.FunnelMetric.date_from, models.FunnelMetric.date_to)
        .where(
            models.FunnelMetric.date_from <= date_to,
            models.FunnelMetric.date_to >= date_from,
        )
        .order_by(models.FunnelMetric.date_to.desc())
    ).first()
    out: dict = {}
    if snap is None:
        return out, 0, None
    from_d, to_d = snap.date_from, snap.date_to
    q = (
        select(
            models.FunnelMetric.article,
            func.sum(models.FunnelMetric.views).label("views"),
            func.sum(models.FunnelMetric.adds).label("adds"),
            func.sum(models.FunnelMetric.orders).label("orders"),
            func.sum(models.FunnelMetric.cancelled).label("cancelled"),
            func.max(models.FunnelMetric.avg_price).label("avg_price"),
            func.sum(models.FunnelMetric.buyouts).label("buyouts"),
            func.max(models.FunnelMetric.product_rating).label("product_rating"),
            func.max(models.FunnelMetric.feedback_rating).label("feedback_rating"),
            func.max(models.FunnelMetric.conv_to_cart_percent).label("conv_to_cart_percent"),
            func.max(models.FunnelMetric.conv_cart_to_order_percent).label("conv_cart_to_order_percent"),
            func.max(models.FunnelMetric.conv_buyout_percent).label("conv_buyout_percent"),
            func.max(models.FunnelMetric.add_to_wishlist).label("add_to_wishlist"),
            func.max(models.FunnelMetric.share_order_percent).label("share_order_percent"),
            func.max(models.FunnelMetric.avg_orders_per_day).label("avg_orders_per_day"),
            func.max(models.FunnelMetric.stock_wb).label("stock_wb"),
            func.max(models.FunnelMetric.cancel_sum).label("cancel_sum"),
            func.max(models.FunnelMetric.wb_club_buyout_percent).label("wb_club_buyout_percent"),
            func.max(models.FunnelMetric.subject_name).label("subject_name"),
            func.max(models.FunnelMetric.brand_name).label("brand_name"),
        )
        .where(models.FunnelMetric.date_from == from_d, models.FunnelMetric.date_to == to_d)
        .group_by(models.FunnelMetric.article)
    )
    for r in db.execute(q):
        rec = {
            "views": int(r.views or 0),
            "adds": int(r.adds or 0),
            "orders": int(r.orders or 0),
            "cancelled": int(r.cancelled or 0),
            "avg_price": _num(r.avg_price),
            "buyouts": int(r.buyouts or 0),
            "product_rating": _num(r.product_rating),
            "feedback_rating": _num(r.feedback_rating),
            "conv_buyout_percent": _num(r.conv_buyout_percent),
            "conv_to_cart_percent": _num(r.conv_to_cart_percent),
            "conv_cart_to_order_percent": _num(r.conv_cart_to_order_percent),
            "add_to_wishlist": int(r.add_to_wishlist or 0),
            "share_order_percent": _num(r.share_order_percent),
            "avg_orders_per_day": _num(r.avg_orders_per_day),
            "stock_wb": int(r.stock_wb or 0),
            "cancel_sum": _num(r.cancel_sum),
            "wb_club_buyout_percent": _num(r.wb_club_buyout_percent),
            "subject_name": str(r.subject_name or ""),
            "brand_name": str(r.brand_name or ""),
        }
        art = str(r.article).strip()
        out[art] = rec
        out[art.upper()] = rec
    return out, (to_d - from_d).days + 1, to_d


def _detail_metrics(db: Session, date_from: date, date_to: date) -> dict:
    """Фактические деньги из детализации продаж WB за окно (по артикулам).

    Использует margin_detail_dataframe: возвраты, маржа/шт, комиссия, логистика,
    хранение, средний чек, выручка/шт. При отсутствии детализации возвращает {}.
    """
    from app.services.margin import margin_detail_dataframe

    try:
        dframe = margin_detail_dataframe(db, date_from=date_from, date_to=date_to)
    except Exception:  # noqa: BLE001
        # необязательный источник: откат обязателен, иначе оборванная транзакция
        # уронит все последующие запросы расчёта (InFailedSqlTransaction)
        db.rollback()
        return {}
    if dframe is None or dframe.empty:
        return {}
    out: dict = {}
    for row in dframe.to_dict("records"):
        art = str(row.get("article", "")).strip()
        if not art:
            continue
        rec = {
            "return_rate": _num(row.get("return_rate")),
            # T-86: суммы за окно — те же цифры, что в «Детализации продаж WB».
            # margin_gross — маржа до себестоимости, margin — прибыль после неё.
            "margin": _num(row.get("margin")),
            "margin_gross": _num(row.get("margin_gross")),
            "margin_pct": _num(row.get("margin_pct")),
            "margin_per_one": _num(row.get("margin_per_one")),
            "income_per_one": _num(row.get("income_per_one")),
            "revenue_per_one": _num(row.get("revenue_per_one")),
            "commission_per_one": _num(row.get("commission_per_one")),
            "logistics_per_one": _num(row.get("logistics_per_one")),
            "storage_per_one": _num(row.get("storage_per_one")),
            "detail_sells": int(row.get("sells") or 0),
            "detail_returns_qty": int(row.get("returns_qty") or 0),
        }
        out[art] = rec
        out[art.upper()] = rec
    return out


def _latest_stock(db: Session, wb_mp: int) -> dict:
    """Остаток WB на складе (on-hand) по последнему срезу стоков.

    Без «в пути»: товары, едущие на склад, в остаток не входят (см. _latest_in_way).
    """
    latest = db.scalar(
        select(func.max(models.Stock.date))
        .where(models.Stock.marketplace_id == wb_mp)
    )
    if latest is None:
        return {}
    q = (
        select(
            models.Stock.article,
            func.sum(models.Stock.quantity).label("qty"),
        )
        .where(models.Stock.date == latest, models.Stock.marketplace_id == wb_mp)
        .group_by(models.Stock.article)
    )
    out: dict = {}
    for art, qty in db.execute(q):
        val = int(qty or 0)
        out[str(art)] = val
        out[str(art).upper()] = val
    return out


def _latest_in_way(db: Session, wb_mp: int) -> dict:
    """«В пути» WB по последнему срезу стоков (inWayToClient + inWayFromClient)."""
    latest = db.scalar(
        select(func.max(models.Stock.date))
        .where(models.Stock.marketplace_id == wb_mp)
    )
    if latest is None:
        return {}
    q = (
        select(
            models.Stock.article,
            func.sum(models.Stock.in_way).label("qty"),
        )
        .where(models.Stock.date == latest, models.Stock.marketplace_id == wb_mp)
        .group_by(models.Stock.article)
    )
    out: dict = {}
    for art, qty in db.execute(q):
        val = int(qty or 0)
        out[str(art)] = val
        out[str(art).upper()] = val
    return out


def _first_stock_dates(db: Session, wb_mp: int) -> dict:
    """T-85: дата первого остатка (>0) по артикулу — от неё считаем «дней в продаже».

    Историю стоков WB хранит с какого-то момента, поэтому для старых товаров
    значение — нижняя граница («не меньше N дней»), а для новинок — реальный
    возраст. Этого достаточно: защита новинок включается только при N < порога.
    """
    q = (
        select(models.Stock.article, func.min(models.Stock.date))
        .where(models.Stock.marketplace_id == wb_mp,
               models.Stock.quantity > 0)
        .group_by(models.Stock.article)
    )
    out: dict = {}
    for art, d in db.execute(q):
        if d is None:
            continue
        out[str(art)] = d
        out[str(art).upper()] = d
    return out


def _unit_economics(rows: pd.DataFrame) -> Optional[dict]:
    """Приводит unit-экономику по суммам sales (колонки: revenue, commission, ...).

    T-94: расходы WB делятся на проданные штуки (expense_qty), служебные строки
    детализации с quantity=0 в расходы не попадают.
    """
    if rows is None or rows.empty:
        return None
    revenue = _num(rows["revenue"].sum())
    qty = max(_num(rows["qty"].sum()), 0)
    expense_qty = (_num(rows["expense_qty"].sum())
                   if "expense_qty" in rows.columns else qty)
    if revenue <= 0 or qty <= 0 or expense_qty <= 0:
        return None
    comm = abs(_num(rows["commission"].sum()))
    comm_rate = min(0.5, comm / revenue)
    sold = rows if "expense_qty" not in rows.columns else rows[rows["expense_qty"] > 0]
    logistics_unit = abs(_num(sold["logistics"].sum())) / expense_qty
    storage_unit = abs(_num(sold["storage"].sum())) / expense_qty
    other_unit = abs(_num(sold["services"].sum())) / expense_qty
    return {
        "comm_rate": comm_rate,
        "logistics_unit": logistics_unit,
        "storage_unit": storage_unit,
        "other_unit": other_unit,
        "qty": qty,
        "qty_sold": expense_qty,
    }


def _median(values) -> float:
    values = sorted(float(v) for v in values if v is not None)
    if not values:
        return 0.0
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def _econ_fallback(db: Session, s: dict, today: Optional[date] = None) -> dict:
    """T-82: средняя unit-экономика связки для строк без собственных продаж.

    Раньше пол для таких строк считался как «себестоимость × (1 + маржа)» —
    без комиссии маркетплейса, логистики, хранения и услуг, т.е. заведомо ниже
    безубытка (150 ₽ себестоимости → пол 165 ₽ при реальных расходах ещё
    ~130 ₽/шт). Теперь недостающие цифры берутся из истории связки: по каждому
    артикулу с продажами за `econ_lookback_days` считаются комиссия (доля от
    выручки), логистика/хранение/услуги на единицу, и берётся МЕДИАНА по
    артикулам — она устойчива к тяжёлым/дешёвым выбросам.

    Если продаж в связке нет вовсе — константы no_econ_* (source="settings").
    """
    days = max(7, int(_num(s.get("econ_lookback_days"), 90)))
    wb_mp = _wb_id(db)
    last = db.scalar(
        select(func.max(models.Sale.date)).where(
            models.Sale.marketplace_id == wb_mp,
            models.Sale.source != "detail",
        )
    )
    anchor = min(today or date.today(), last) if last is not None else None
    stats = {"source": "settings", "articles": 0, "units": 0, "lookback": days}
    if anchor is not None:
        date_from = anchor - timedelta(days=days - 1)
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
                func.sum(func.abs(models.Sale.commission)).label("commission"),
                func.sum(case(
                    (models.Sale.quantity > 0, func.abs(models.Sale.logistics)), else_=0,
                )).label("logistics"),
                func.sum(case(
                    (models.Sale.quantity > 0, func.abs(models.Sale.storage)), else_=0,
                )).label("storage"),
                func.sum(case(
                    (models.Sale.quantity > 0, func.abs(models.Sale.services)), else_=0,
                )).label("services"),
            )
            .where(
                models.Sale.marketplace_id == wb_mp,
                models.Sale.source != "detail",
                models.Sale.date >= date_from,
                models.Sale.date <= anchor,
            )
            .group_by(models.Sale.article)
        )
        rates, logs, stores, others, units = [], [], [], [], 0
        for r in db.execute(q):
            qty = _num(r.qty)
            expense_qty = _num(r.expense_qty)
            revenue = _num(r.revenue)
            if qty <= 0 or revenue <= 0 or expense_qty <= 0:
                continue
            units += int(qty)
            rates.append(min(0.5, _num(r.commission) / revenue))
            logs.append(_num(r.logistics) / expense_qty)
            stores.append(_num(r.storage) / expense_qty)
            others.append(_num(r.services) / expense_qty)
        if rates:
            stats.update({
                "source": "cabinet",
                "comm_rate": min(0.5, _median(rates)),
                "logistics_unit": max(0.0, _median(logs)),
                "storage_unit": max(0.0, _median(stores)),
                "other_unit": max(0.0, _median(others)),
                "articles": len(rates),
                "units": units,
            })
    if stats["source"] == "settings":
        stats.update({
            "comm_rate": min(0.5, _num(s.get("no_econ_comm_pct"), 20.0) / 100),
            "logistics_unit": max(0.0, _num(s.get("no_econ_logistics"), 120.0)),
            "storage_unit": max(0.0, _num(s.get("no_econ_storage"), 0.0)),
            "other_unit": max(0.0, _num(s.get("no_econ_services"), 20.0)),
        })
    return stats


def _canon_article(value) -> str:
    """Канонический артикул для сопоставления строк связок (регистр/пробелы)."""
    return str(value or "").strip().upper()


TRIP_LOOKBACK_DAYS = 180
TRIP_MIN_UNITS = 3
TRIP_MIN_GROUP_ARTICLES = 2


def _detail_trip_stats(db: Session, today: date) -> dict:
    """T-99: логистика детализации в разрезе «покатушек» (доставка + возврат).

    Логистика в WB ложится на товар при каждой доставке и при каждом возврате,
    поэтому опора на число поездок, а не только на проданные штуки. Собираем
    нетто-продажи и стоимость одной поездки по детализации за 180 дней, затем
    медиану по артикулу и по связке (article_token). При нулевых счётчиках в
    выгрузке считаем одной поездкой каждую проданную штуку — так дешёвый пол
    не появляется там, где WB вообще не прислал числа доставок.
    """
    d0 = today - timedelta(days=TRIP_LOOKBACK_DAYS - 1)
    doc_type = func.lower(func.coalesce(models.WbDetailRow.doc_type_name, ""))
    ret_doc = or_(doc_type.like("%возврат%"), doc_type.like("%return%"))
    goods_row = or_(
        ret_doc,
        doc_type.like("%продаж%"),
        doc_type.like("%sale%"),
        func.abs(func.coalesce(models.WbDetailRow.retail_amount, 0.0)) >= 0.005,
        func.abs(func.coalesce(models.WbDetailRow.for_pay, 0.0)) >= 0.005,
    )
    qty = func.coalesce(models.WbDetailRow.quantity, 0)
    signed_qty = case((ret_doc, -qty), else_=qty)
    q = select(
        func.upper(func.trim(models.WbDetailRow.article)).label("article"),
        func.sum(func.abs(func.coalesce(models.WbDetailRow.delivery_service, 0.0)))
        .label("logistics"),
        func.sum(
            func.coalesce(models.WbDetailRow.delivery_count, 0)
            + func.coalesce(models.WbDetailRow.return_delivery_count, 0)
        ).label("trips"),
        func.sum(case((goods_row, signed_qty), else_=0)).label("sells"),
    ).where(
        models.WbDetailRow.sale_dt >= d0,
        func.trim(models.WbDetailRow.article) != "",
    ).group_by("article")

    by_article: dict = {}
    groups: dict = {}
    cabinet: list = []
    for r in db.execute(q):
        art = str(r.article or "").strip().upper()
        sells = int(_num(r.sells))
        logistics = abs(_num(r.logistics))
        if not art or sells <= 0 or logistics <= 0:
            continue
        trips = int(_num(r.trips))
        if trips <= 0:
            trips = sells
        stats = {
            "logistics": logistics,
            "sells": sells,
            "trips": trips,
            "logistics_unit": logistics / sells,
            "cost_per_trip": logistics / trips,
            "trips_per_unit": trips / sells,
        }
        by_article[art] = stats
        groups.setdefault(article_token(art) or art, []).append(stats)
        cabinet.append(stats)

    def _summary(items: list) -> Optional[dict]:
        if not items:
            return None
        units = sum(int(i["sells"]) for i in items)
        if units < TRIP_MIN_UNITS:
            return None
        return {
            "logistics_unit": max(0.0, _median([i["logistics_unit"] for i in items])),
            "cost_per_trip": max(0.0, _median([i["cost_per_trip"] for i in items])),
            "trips_per_unit": max(0.0, _median([i["trips_per_unit"] for i in items])),
            "articles": len(items),
            "units": units,
            "trips": sum(int(i["trips"]) for i in items),
            "lookback": TRIP_LOOKBACK_DAYS,
        }

    by_group = {}
    for group, items in groups.items():
        if len(items) >= TRIP_MIN_GROUP_ARTICLES:
            summary = _summary(items)
            if summary is not None:
                by_group[group] = summary
    return {"by_article": by_article, "by_group": by_group, "cabinet": _summary(cabinet)}


def _reason_add(r: dict, note: str) -> None:
    """Дописывает пометку к причине, не теряя прежний текст."""
    old = (r.get("reason") or "").rstrip(". ")
    r["reason"] = (old + ". " if old else "") + note


def build_main_map(
    db: Session,
    main_info,
    settings=None,
    only_articles: Optional[set] = None,
) -> dict:
    """Карта влияния главной связки: canon(article) -> Δ% витринной цены.

    Считает свежую рекомендацию главной связки (read-only) под её собственной
    схемой и берёт только строки с action=RAISE: Δ = (target_vis−current_vis)/
    current_vis×100. Пустая карта при отсутствии главной, ошибке или её данных —
    влияние просто не применяется (расчёт зависимой связки не должен падать).

    only_articles — ограничить расчёт пересечением артикулов (дешевле).
    """
    if main_info is None:
        return {}
    out: dict = {}
    only = {_canon_article(a) for a in only_articles} if only_articles else None

    def _fn(db2, info):  # noqa: ARG001
        try:
            rec = recommendations(db2, settings, only_articles=only)
        except Exception:  # noqa: BLE001 — влияние не критично для расчёта
            return
        for r in rec.get("rows") or []:
            if r.get("action") != "RAISE":
                continue
            cur = _num(r.get("current_vis"))
            tgt = _num(r.get("target_vis"))
            if cur > 0 and tgt > cur:
                art = _canon_article(r.get("article"))
                if art:
                    out[art] = (tgt - cur) / cur * 100.0

    run_per_link(db, [main_info], _fn)
    return out


def main_influence_map(db: Session, settings=None,
                       only_articles: Optional[set] = None) -> dict:
    """Карта влияния главной связки для текущего пользователя/сессии.

    Пустая, если follow_main выключен, главная не задана, главная совпадает с
    активной связкой, или при любой ошибке — влияние не должно ломать расчёт
    зависимой связки. Настройки главной берутся её собственные (follow_main у
    неё принудительно снят, чтобы не было рекурсии).
    """
    s = merge_settings(settings)
    if not bool(s.get("follow_main", True)):
        return {}
    try:
        from app.services import cabinets as cabinet_service
        main = cabinet_service.resolve_main(db)
        if main is None:
            return {}
        active = cabinet_service.db_active_info(db)
        if active is not None and active.id == main.id:
            return {}
        ms = dict(cabinet_service.get_pricing_settings(db, main.id) or {})
        ms["follow_main"] = False
        return build_main_map(db, main, settings=ms, only_articles=only_articles)
    except Exception:  # noqa: BLE001
        return {}


def apply_main_influence(rows: list, main_map: dict, s: dict) -> int:
    """T-33 (R16): подтягивает строки зависимой связки к главной на половину.

    Если главная поднимает цену товара (Δ>0 против её же текущей), локальная
    витринная цена поднимается как минимум на main_influence_pct% от Δ. Правила:
      * влияют только ПОВЫШЕНИЯ главной (её снижения игнорируются);
      * локально цена не опускается: если локальный расчёт и так поднимает
        сильнее (например, горячий спрос) — не трогаем;
      * пол безубыточности (floor_price) соблюдается;
      * выше базовой цены не поднять — если скидка уже 0%, строка помечается
        skipped_no_headroom (автопилот базовую цену не меняет);
      * влияние применяется поверх min_delta_pp (иначе мелкие половинки глохнут).
    Возвращает число фактически изменённых строк.
    """
    if not main_map or not bool(s.get("follow_main", True)):
        return 0
    k = _num(s.get("main_influence_pct"), 50.0) / 100.0
    if k <= 0:
        return 0
    max_disc = _num(s.get("max_discount_pct"), 100.0)
    touched = 0
    for r in rows:
        # T-85 (R23): новинку не двигаем — повышение от главной связки тоже.
        # Иначе R16 обходил бы грейс-период и поднимал цену на шумной выборке.
        if r.get("status") == "hold_new":
            continue
        d_pct = main_map.get(_canon_article(r.get("article")))
        if not d_pct or d_pct <= 0:
            continue
        price = _num(r.get("price"))
        cur_vis = _num(r.get("current_vis"))
        if price <= 0 or cur_vis <= 0:
            continue
        need_vis = cur_vis * (1 + d_pct * k / 100.0)
        tgt_vis = _num(r.get("target_vis"), cur_vis)
        if tgt_vis >= need_vis - 1e-9:
            continue  # локальный расчёт уже поднимает не ниже требуемого
        need_vis = min(need_vis, price)  # выше базовой цены скидка < 0 невозможна
        if need_vis <= cur_vis + 1e-9:
            # Скидка уже 0%: поднять цену нечем (базовая цена автопилотом не меняется).
            r["influenced_by_main"] = True
            r["main_delta_pct"] = round(d_pct, 2)
            r["action"] = "RAISE"
            r["status"] = "skipped_no_headroom"
            _reason_add(r, "влияние главной связки: скидка уже 0%, повышение невозможно")
            continue
        lo = _num(r.get("floor_price"))
        if lo and need_vis < lo:
            need_vis = lo  # пол только усиливает; на повышении не мешает
        new_disc = _clamp((1 - need_vis / price) * 100.0, 0.0, max_disc)
        cur_disc = _num(r.get("current_discount"))
        if new_disc >= cur_disc - 1e-9:
            continue  # лимит/пол съели шаг — фактического изменения нет
        new_vis = price * (1 - new_disc / 100.0)
        _reason_add(r, f"влияние главной связки: +{d_pct * k:.1f}% → {new_vis:.0f} ₽")
        r["action"] = "RAISE"
        r["status"] = "suggested"
        r["target_discount"] = round(new_disc, 1)
        r["target_vis"] = round(new_vis, 2)
        r["delta_discount"] = round(new_disc - cur_disc, 1)
        if all(key in r for key in ("comm_rate", "logistics_unit", "storage_unit",
                                    "other_unit", "net_cost")):
            r["margin_pct_at_target"] = _margin_pct(r["target_vis"], r)
        r["influenced_by_main"] = True
        r["main_delta_pct"] = round(d_pct, 2)
        touched += 1
    return touched


def recommendations(
    db: Session,
    settings=None,
    prices_df: Optional[pd.DataFrame] = None,
    provider=None,
    today: Optional[date] = None,
    only_articles: Optional[set] = None,
    main_map: Optional[dict] = None,
) -> dict:
    """Read-only расчёт рекомендаций по правилам R1-R10.

    only_articles — если задан, считать только эти товары (для main_map главной
    связки: нужны лишь пересекающиеся артикулы). main_map — заранее посчитанное
    влияние главной связки (article -> Δ% витринной цены, T-33/R16); при None
    влияние не применяется (вызывающий сам решает, строить ли его).
    """
    s = merge_settings(settings)
    mode = "old" if str(s.get("mode") or "").strip().lower() in ("old", "legacy") else "new"
    s["mode"] = mode
    today = today or date.today()
    wb_mp = _wb_id(db)
    W = int(s["window_days"])
    fallback_days = int(s["fallback_window_days"])

    # Период анализа: явные date_from/date_to из шапки (или дефолт window_days).
    req_from = req_to = None
    for key in ("date_from", "date_to"):
        raw = s.get(key)
        if isinstance(raw, str) and raw:
            try:
                parsed = date.fromisoformat(raw[:10])
            except ValueError:
                continue
            if key == "date_from":
                req_from = parsed
            else:
                req_to = min(parsed, today)
    if req_from is None or req_to is None:
        req_from = req_from if req_from is not None else today - timedelta(days=W - 1)
        req_to = req_to if req_to is not None else today
    if req_to < req_from:
        req_to = req_from

    min_date = db.scalar(
        select(func.min(models.Sale.date)).where(models.Sale.marketplace_id == wb_mp)
    )
    if min_date is None:
        return {"rows": [], "settings": s, "note": "Нет данных о продажах WB."}
    span = (today - min_date).days + 1
    cover = min((req_to - req_from).days + 1, span)
    if cover < int(s["min_days_with_sales"]):
        return {
            "rows": [], "settings": s,
            "note": f"Мало истории продаж WB (покрыто {cover} дн. из {W}). "
                    f"Нужно ≥ {int(s['min_days_with_sales'])} дн. — сначала тяните данные (Обновить WB).",
        }

    # Окно анализа якорим на самые свежие данные запрошенного периода.
    now_to = req_to
    now_from = now_to - timedelta(days=cover - 1)
    prev_to = now_from - timedelta(days=1)
    prev_from = now_to - timedelta(days=2 * cover - 1)

    sales_range_from = today - timedelta(days=fallback_days - 1)
    q = (
        select(
            models.Sale.date,
            models.Sale.article,
            func.sum(case(
                (models.Sale.quantity < 0, models.Sale.quantity),
                else_=models.Sale.quantity - models.Sale.returns_qty,
            )).label("qty"),
            func.sum(models.Sale.quantity).label("qty_sold"),
            func.sum(case(
                (models.Sale.quantity > 0, models.Sale.quantity), else_=0,
            )).label("expense_qty"),
            func.sum(models.Sale.returns_qty).label("ret"),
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
        .where(
            models.Sale.marketplace_id == wb_mp,
            models.Sale.source != "detail",
            models.Sale.date >= sales_range_from,
            models.Sale.date <= today,
        )
        .group_by(models.Sale.date, models.Sale.article)
    )
    rows_df = pd.DataFrame([{
        "date": r.date, "article": str(r.article).strip().upper(),
        "qty": int(r.qty or 0),
        "qty_sold": int(r.qty_sold or 0),
        "expense_qty": int(r.expense_qty or 0), "ret": int(r.ret or 0),
        "revenue": _num(r.revenue), "commission": _num(r.commission),
        "logistics": _num(r.logistics), "storage": _num(r.storage),
        "services": _num(r.services),
    } for r in db.execute(q)])

    last_sale = db.execute(
        select(models.Sale.article, func.max(models.Sale.date).label("d"))
        .where(models.Sale.marketplace_id == wb_mp)
        .group_by(models.Sale.article)
    )
    last_sale_ago = {str(art).upper(): (today - d).days for art, d in last_sale}

    funnel, funnel_days, funnel_to = _funnel_slice(db, now_from, now_to)
    detail = _detail_metrics(db, now_from, now_to)
    stock = _latest_stock(db, wb_mp)
    in_way = _latest_in_way(db, wb_mp)
    # T-85: «дней в продаже» и ожидаемая доля выкупа по связке.
    first_stock = _first_stock_dates(db, wb_mp)
    buyout_prior = _buyout_prior(funnel, s)
    funnel_age = (today - funnel_to).days if funnel_to is not None else None
    nm_map = {
        str(r.nm_id).strip(): str(r.article).strip().upper()
        for r in db.execute(select(models.NmArticle.nm_id, models.NmArticle.article))
    }
    prices = _normalize_prices(prices_df)

    # Базас автопилота — только WB-карточки: article -> nmID. Товары без
    # nm-карты (каталог Ozon/не-WB) из расчёта исключаются полностью.
    art_to_nm: dict = {}
    for nm, art in nm_map.items():
        if art not in art_to_nm:
            art_to_nm[art] = nm

    products = {}
    volume_by_article: dict = {}
    for r in db.execute(select(
            models.Product.article, models.Product.name,
            models.Product.net_cost, models.Product.replenishable,
            models.Product.volume_l,
            models.Product.value, models.Product.supplier,
    ).order_by(models.Product.article)):
        art = str(r.article).strip().upper()
        products[art] = {
            "name": r.name or "",
            "net_cost": _num(r.net_cost),
            "replenishable": bool(r.replenishable),
            "value": _num(r.value),
            "supplier": (r.supplier or ""),
        }
        volume_by_article[art] = _num(r.volume_l)

    # T-81: себестоимость не заведена — оцениваем по средней себестоимости
    # соседей (группа → наименование → префикс артикула). Оценка не пишется в
    # каталог: подставляется в f["net_cost"] только на этот прогон.
    est_cost, est_miss = {}, {}
    if bool(s.get("estimate_missing_cost", True)):
        est_cost, est_miss = estimate_missing_costs(products, s)

    # T-82: средние комиссия/логистика/хранение/услуги по связке — для строк без
    # собственной unit-экономики. Считаются один раз на прогон.
    econ_fb = _econ_fallback(db, s, today) if bool(s.get("no_econ_floor", True)) else None
    # T-99: логистика детализации (доставки/возвраты) за 180 дн. — для пола.
    trip_stats = _detail_trip_stats(db, today)

    now_df = rows_df[(rows_df["date"] >= now_from)] if not rows_df.empty else rows_df
    prev_df = rows_df[(rows_df["date"] >= prev_from) & (rows_df["date"] <= prev_to)] if not rows_df.empty else rows_df
    fallback_df = rows_df

    # Старая модель: глобальный k_norma_revenue как в count_norma_revenue()
    # (clear_sells / (clear_sells − expenses) × 1.5; при нулевой выручке — 3).
    legacy_k_norma = None
    if mode == "old" and not rows_df.empty:
        clear = _num(rows_df["revenue"].sum())
        expenses = (_num(rows_df["commission"].sum()) + _num(rows_df["logistics"].sum())
                    + _num(rows_df["storage"].sum()) + _num(rows_df["services"].sum()))
        revenue = clear - expenses
        if clear > 0 and revenue > 0:
            legacy_k_norma = (clear / revenue) * 1.5

    # Товары с хоть каким-то «сигналом жизни»: продажи в окне, остаток > 0,
    # просмотры/заказы в воронке, продажи/возвраты в детализации.
    # Всё остальное — «мёртвые»: скрываются по умолчанию (show_zero=False).
    has_life: set = set()
    if not now_df.empty:
        has_life |= {str(a) for a in now_df[now_df["qty"] > 0]["article"]}
    has_life |= {
        a for a, v in funnel.items()
        if int(v.get("views") or 0) > 0 or int(v.get("orders") or 0) > 0
    }
    has_life |= {
        a for a, v in detail.items()
        if int(v.get("detail_sells") or 0) > 0 or int(v.get("detail_returns_qty") or 0) > 0
    }
    has_life |= {a for a, v in stock.items() if _num(v) > 0}
    # Товар с нулевым складом, но идущий «в пути» — живой: не прячем как мёртвый.
    has_life |= {a for a, v in in_way.items() if _num(v) > 0}

    # Область по умолчанию: товары с движением за последние 2 года видны в
    # автопилоте даже без сигналов текущего окна. «Живыми» они при этом не
    # становятся — решение по ним принимает _decide_dead (мёртвый запас).
    movement_2y: set = set()
    for (art,) in db.execute(
        select(models.WbDetailRow.article)
        .where(
            models.WbDetailRow.article != "",
            models.WbDetailRow.sale_dt.isnot(None),
            models.WbDetailRow.sale_dt >= today - timedelta(days=730),
        )
        .distinct()
    ):
        a = str(art or "").strip().upper()
        if a:
            movement_2y.add(a)
    visible = has_life | movement_2y

    show_zero = bool(s["show_zero"])
    use_season = bool(s.get("use_season", True))
    use_sales = bool(s.get("use_sales", True))
    hidden_dead = 0
    non_wb = 0
    out_rows = []
    for art, prod in products.items():
        if only_articles is not None and art not in only_articles:
            continue
        nm_id = art_to_nm.get(art)
        if nm_id is None:
            non_wb += 1
            continue
        if art not in visible and not show_zero:
            hidden_dead += 1
            continue
        if nm_id not in prices:
            out_rows.append(_row_skip(art, prod, nm_id,
                                      "нет карточки/цен WB (нет nmID в списке цен)",
                                      est_cost.get(art)))
            continue
        pr = prices[nm_id]
        price = pr["price"]
        cur_disc = pr["discount"]
        cur_vis = price * (1 - cur_disc / 100)

        art_now = now_df[now_df["article"] == art] if not now_df.empty else now_df
        art_prev = prev_df[prev_df["article"] == art] if not prev_df.empty else prev_df
        art_fb = fallback_df[fallback_df["article"] == art] if not fallback_df.empty else fallback_df

        s_now = _num(art_now["qty"].sum()) if not art_now.empty else 0.0
        s_prev = _num(art_prev["qty"].sum()) if not art_prev.empty else 0.0
        v_now = s_now / cover
        v_prev = s_prev / cover
        v_proj = project_velocity(v_now, v_prev,
                                  use_season and bool(s["season_adj"]),
                                  _num(s["season_damp"]))
        if not use_sales:
            v_proj = 0.0

        ue = _unit_economics(art_fb)
        fl = funnel.get(art, {})
        dl = detail.get(art, {})
        # T-85 (R23): сколько дней товар в продаже — от первого остатка на складе.
        first_d = first_stock.get(art)
        days_in_sale = max((today - first_d).days, 0) if first_d is not None else None
        # R13/T-85: нет строк продаж в окне, но воронка показывает активность —
        # берём скорость из среза воронки, чтобы товар не объявлялся «мёртвым
        # запасом» (иначе живые товары дешевеют). Считаем по заказам с учётом
        # отмен и дней в продаже (см. _funnel_velocity).
        if (use_sales and v_proj <= 0 and bool(s.get("velocity_from_funnel", True))
                and fl):
            fv = _funnel_velocity(fl, s, buyout_prior, days_in_sale, funnel_days)
            if fv > 0:
                v_proj = fv
        f = {
            "article": art, "name": prod["name"], "replenishable": prod["replenishable"],
            "nm_id": nm_id, "price": price, "current_discount": cur_disc,
            "current_vis": cur_vis, "stock": stock.get(art),
            "in_way": in_way.get(art),
            "velocity": v_now, "v_proj": v_proj, "trend": (v_now / v_prev) if v_prev > 0 else 1.0,
            "last_sale_days_ago": last_sale_ago.get(art, 9999),
            # T-85: возраст товара (дней в продаже) и «заказы в пути» — заказано,
            # но ещё не выкуплено и не отменено. Оба сигнала гасят снижение цены.
            "days_in_sale": days_in_sale,
            "orders_net": max(int(fl.get("orders", 0)) - int(fl.get("cancelled", 0)), 0),
            "inflight": max(int(fl.get("orders", 0)) - int(fl.get("buyouts", 0))
                            - int(fl.get("cancelled", 0)), 0),
            "funnel_age_days": funnel_age,
            "avg_price": _num(fl.get("avg_price")),
            "adds": int(fl.get("adds", 0)),
            "orders": int(fl.get("orders", 0)),
            "cancelled": int(fl.get("cancelled", 0)),
            "views": int(fl.get("views", 0)),
            "buyouts": int(fl.get("buyouts", 0)),
            "product_rating": _num(fl.get("product_rating")),
            "feedback_rating": _num(fl.get("feedback_rating")),
            "conv_buyout_percent": _num(fl.get("conv_buyout_percent")),
            "conv_to_cart_percent": _num(fl.get("conv_to_cart_percent")),
            "conv_cart_to_order_percent": _num(fl.get("conv_cart_to_order_percent")),
            "add_to_wishlist": int(fl.get("add_to_wishlist", 0)),
            "share_order_percent": _num(fl.get("share_order_percent")),
            "avg_orders_per_day": _num(fl.get("avg_orders_per_day")),
            "stock_wb": int(fl.get("stock_wb", 0)),
            "cancel_sum": _num(fl.get("cancel_sum")),
            "wb_club_buyout_percent": _num(fl.get("wb_club_buyout_percent")),
            "return_rate": _num(dl.get("return_rate")),
            # T-86: суммы за окно из детализации — как в «Детализации продаж WB».
            "margin": _num(dl.get("margin")),
            "margin_gross": _num(dl.get("margin_gross")),
            "margin_pct": _num(dl.get("margin_pct")),
            "margin_per_one": _num(dl.get("margin_per_one")),
            "income_per_one": _num(dl.get("income_per_one")),
            "revenue_per_one": _num(dl.get("revenue_per_one")),
            "commission_per_one": _num(dl.get("commission_per_one")),
            "logistics_per_one": _num(dl.get("logistics_per_one")),
            "storage_per_one": _num(dl.get("storage_per_one")),
            "detail_sells": int(dl.get("detail_sells", 0)),
            "detail_returns_qty": int(dl.get("detail_returns_qty", 0)),
            "detail_known": bool(dl),
            "funnel_known": bool(fl),
            "net_cost": prod["net_cost"],
            "net_cost_catalog": prod["net_cost"],
            "net_cost_est": False,
            "cost_source": None,
            "cost_basis": "",
            "cost_peers": 0,
            "cost_miss": est_miss.get(art),
            "floor_source": None,
            "value": prod.get("value", 0.0),
            "supplier": prod.get("supplier", ""),
            "sells_net": s_now, "cover_days": cover,
            "comm_rate": None, "logistics_unit": 0.0, "storage_unit": 0.0,
            "other_unit": 0.0, "floor_price": None,
        }
        est = est_cost.get(art)
        if est:
            f["net_cost"] = est["cost"]
            f["net_cost_est"] = True
            f["cost_source"] = est["source"]
            f["cost_basis"] = est["basis"]
            f["cost_peers"] = int(est["peers"])
        qty_sold = int(art_now["qty_sold"].sum()) if not art_now.empty else 0
        ret_now = int(art_now["ret"].sum()) if not art_now.empty else 0
        pena = ret_now + f["cancelled"]
        f["returns_ratio"] = pena / qty_sold if qty_sold > 0 else 0.0

        econ = None
        econ_src = None
        if ue is not None:
            econ, econ_src = dict(ue), "unit_econ"
        elif econ_fb is not None:
            # T-82: своей unit-экономики нет — берём средние связки (или
            # константы настроек, если продаж в связке нет вовсе). Пол считается
            # той же формулой, что и по собственным данным: иначе он заведомо
            # ниже безубытка (комиссия/логистика/услуги не учтены).
            econ, econ_src = dict(econ_fb), econ_fb["source"]
        if econ is not None:
            econ["base_source"] = econ_src
            own_trip = trip_stats["by_article"].get(art)
            if own_trip is not None and int(own_trip["sells"]) >= TRIP_MIN_UNITS:
                econ.update({
                    "logistics_unit": own_trip["logistics_unit"],
                    "cost_per_trip": own_trip["cost_per_trip"],
                    "trips_per_unit": own_trip["trips_per_unit"],
                    "trip_sells": own_trip["sells"],
                    "trip_count": own_trip["trips"],
                    "trip_lookback": TRIP_LOOKBACK_DAYS,
                })
                econ_src = "unit_trips"
            else:
                group = article_token(art) or art
                grp_trip = trip_stats["by_group"].get(group)
                if grp_trip is not None:
                    econ.update({
                        "logistics_unit": grp_trip["logistics_unit"],
                        "cost_per_trip": grp_trip["cost_per_trip"],
                        "trips_per_unit": grp_trip["trips_per_unit"],
                        "trip_sells": grp_trip["units"],
                        "trip_count": grp_trip["trips"],
                        "trip_articles": grp_trip["articles"],
                        "trip_group": group,
                        "trip_lookback": TRIP_LOOKBACK_DAYS,
                    })
                    econ_src = "group_trips"
            f["comm_rate"] = econ["comm_rate"]
            f["logistics_unit"] = econ["logistics_unit"]
            f["storage_unit"] = econ["storage_unit"]
            f["other_unit"] = econ["other_unit"]
            denom = 1 - econ["comm_rate"] - _num(s["floor_margin_pct"]) / 100
            # Себестоимости нет вовсе (и оценка соседей не удалась) — безубыток
            # не посчитать: пол не выдумываем, строка уйдёт в SKIP.
            if denom > 0.05 and f["net_cost"] > 0:
                floor = (econ["logistics_unit"] + econ["storage_unit"]
                         + econ["other_unit"] + f["net_cost"]) / denom
                f["floor_price"] = max(0.0, floor)
                f["floor_source"] = econ_src
                f["floor_basis"] = {
                    "comm_rate": econ["comm_rate"],
                    "logistics_unit": econ["logistics_unit"],
                    "storage_unit": econ["storage_unit"],
                    "other_unit": econ["other_unit"],
                    "articles": int(econ.get("articles") or 0),
                    "units": int(econ.get("units") or 0),
                    "lookback": int(econ.get("lookback") or 0),
                    "base_source": econ.get("base_source"),
                    "cost_per_trip": float(econ.get("cost_per_trip") or 0.0),
                    "trips_per_unit": float(econ.get("trips_per_unit") or 0.0),
                    "trip_sells": int(econ.get("trip_sells") or 0),
                    "trip_count": int(econ.get("trip_count") or 0),
                    "trip_articles": int(econ.get("trip_articles") or 0),
                    "trip_group": econ.get("trip_group"),
                    "trip_lookback": int(econ.get("trip_lookback") or 0),
                }

        if mode == "old":
            out_rows.append(_decide_legacy(f, s, legacy_k_norma))
        else:
            row = _decide_dead(f, s) if art not in has_life else _decide(f, s)
            # T-85 (R23–R25): новизна и живой спрос гасят изменение цены.
            out_rows.append(_apply_demand_guards(row, f, s))

    for r in out_rows:
        if r.get("target_discount") is not None and r.get("current_discount") is not None:
            r["delta_discount"] = round(r["target_discount"] - r["current_discount"], 1)
        else:
            r["delta_discount"] = None

    # Режим кассы: при срочности (cash_flow_bias>0) ослабляем «мягкость» снижения
    # (режем цену ближе к расчётной), при «деньги есть» (<0) — усиливаем мягкость.
    _urgency = _cash_flow_bias(s)
    if _urgency > 0:
        s["lower_soften"] = max(1.0, _num(s.get("lower_soften"), 1.0) / (1 + _urgency))
    elif _urgency < 0:
        s["lower_soften"] = min(8.0, _num(s.get("lower_soften"), 1.0) * (1 - 0.5 * _urgency))

    # R18: мягкость снижения — LOWER делим на lower_soften, RAISE не трогаем.
    # Идёт ДО акций, чтобы добор участия (promo_push_pct) добавлялся к уже
    # смягчённой скидке и акция добирала свой уровень как задумано.
    soften_lower(out_rows, s)

    # T-31: акции WB — инфо-поля по каждой строке + R11 «добор участия».
    _promo_pass(out_rows, _active_promotions(db), s, volume_by_article)

    # T-33 (R16): межсвязочное влияние главной связки — ПОСЛЕ акций, чтобы быть
    # финальным словом (главная важнее локального добора в акцию).
    if main_map:
        apply_main_influence(out_rows, main_map, s)

    # T-41 (R19): потолок по рекомендации акции WB (regular, planDiscount).
    # Финальное правило: идёт после push (R11), смягчения (R18) и главной
    # связки (R16) — ничто не должно увести цену ниже, чем просит WB.
    promo_plan_apply(out_rows, _promo_plan_map(db), s)

    # T-76 (R20): сохранить выгодные акции WB при повышении цены. Акция держит
    # товар, пока витрина ≤ «плановой цены» («до N ₽»); не поднимаем цену выше
    # порога сохранённой акции, выходим только из наименее выгодных.
    promo_limit_apply(out_rows, _promo_limit_map(db, s), s)

    # T-48: минимальная цена автоакций WB (граница автоскидок маркетплейса).
    # Считается от готового floor_price / витрины, поэтому идёт последним.
    for r in out_rows:
        r["minpromo_price"] = minpromo_price(r, s)

    # T-81: подробный трейс в «Причину» — входные цифры, ограничения, результат.
    # Идёт после всех правил (акции, главная связка, R19/R20), чтобы цифры были
    # финальными. SKIP без данных и без пола не засоряем: их причина самодостаточна.
    for r in out_rows:
        if r.get("reason") and r.get("status") not in TRACE_SKIP_STATUSES:
            r["reason"] = r["reason"] + _reason_trace(r, s)

    # T-64: кулдаун показываем сразу в таблице, а не только при применении —
    # иначе «решений: 89», а «Применить» отправляет 0 строк.
    cooldown_n = mark_cooldown(
        out_rows, _recent_applied(db, int(_num(s["cooldown_days"])), today),
        s["cooldown_days"])

    annual_known = [r for r in out_rows if r.get("annual_yield_pct") is not None]
    deposit_pct = _num(s.get("deposit_annual_pct"), 20.0)
    annual_low = [r for r in annual_known
                  if float(r.get("annual_yield_pct") or 0) < deposit_pct]
    avg_annual_yield = (round(sum(float(r.get("annual_yield_pct") or 0) for r in annual_known) / len(annual_known), 1)
                        if annual_known else None)
    firm_yield_below = bool(annual_known) and avg_annual_yield is not None and avg_annual_yield < deposit_pct
    return {
        "rows": out_rows,
        "settings": s,
        "note": "",
        "total": len(out_rows),
        "actionable": sum(1 for r in out_rows if r["action"] in ("RAISE", "LOWER", "HALVE")
                          and r["status"] == "suggested"),
        "cooldown": cooldown_n,
        "hidden_dead": hidden_dead,
        "non_wb": non_wb,
        # T-81: сколько строк без себестоимости в каталоге и у скольких она
        # оценена по соседям — для предупреждения и кнопки в UI.
        "no_cost": sum(1 for r in out_rows if _num(r.get("net_cost_catalog")) <= 0),
        "cost_estimated": sum(1 for r in out_rows if r.get("net_cost_est")),
        "annual_yield_known": len(annual_known),
        "annual_yield_low": len(annual_low),
        "annual_yield_avg": avg_annual_yield,
        "annual_yield_firm_below_deposit": firm_yield_below,
        "deposit_annual_pct": deposit_pct,
        "as_of": str(today),
        "date_from": str(now_from),
        "date_to": str(now_to),
        "window_days": cover,
    }


ENRICHED_KEYS = {
    "buyouts", "product_rating", "feedback_rating", "conv_buyout_percent",
    "conv_to_cart_percent", "conv_cart_to_order_percent", "add_to_wishlist",
    "share_order_percent", "avg_orders_per_day", "stock_wb", "cancel_sum",
    "wb_club_buyout_percent", "return_rate", "margin_pct", "margin_per_one",
    "income_per_one", "revenue_per_one", "commission_per_one",
    "logistics_per_one", "storage_per_one", "detail_sells", "detail_returns_qty",
}


def _row_skip(art, prod, nm_id, reason, est=None):
    est = est or {}
    return {
        "article": art, "name": prod["name"],
        "replenishable": prod["replenishable"], "nm_id": nm_id or "",
        "price": 0.0, "current_discount": 0.0, "current_vis": 0.0,
        "avg_price": 0.0, "stock": None, "doc": None, "stock_value": 0.0,
        "velocity": 0.0, "v_proj": 0.0, "conv_pct": None, "backlog": 0,
        "net_cost": est.get("cost", _num(prod["net_cost"])),
        "net_cost_catalog": _num(prod["net_cost"]),
        "net_cost_est": bool(est),
        "cost_source": est.get("source"),
        "cost_basis": est.get("basis", ""),
        "cost_peers": int(_num(est.get("peers"))),
        "floor_source": None, "floor_price": None,
        "value": _num(prod.get("value")), "supplier": (prod.get("supplier") or ""),
        "max_discount_item": None, "action": "SKIP", "status": "skipped_no_data",
        "reason": reason, "target_discount": None, "target_vis": None,
        "margin_pct_at_target": None,
        **_enriched({}),
    }


def _opt(value) -> Optional[float]:
    """float-значение или None (для Nullable-метрик вроде рейтинга)."""
    try:
        f_val = float(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(f_val):
        return None
    return f_val


def _enriched(f: dict) -> dict:
    """Новые колонки T-13: из воронки (funnel) и детализации (margin_detail)."""
    return {
        "buyouts": int(f.get("buyouts") or 0),
        "product_rating": _opt(f.get("product_rating", float("nan"))),
        "feedback_rating": _opt(f.get("feedback_rating", float("nan"))),
        "conv_buyout_percent": _num(f.get("conv_buyout_percent")),
        "conv_to_cart_percent": _num(f.get("conv_to_cart_percent")),
        "conv_cart_to_order_percent": _num(f.get("conv_cart_to_order_percent")),
        "views": int(f.get("views") or 0),
        "adds": int(f.get("adds") or 0),
        "orders": int(f.get("orders") or 0),
        "cancelled": int(f.get("cancelled") or 0),
        "add_to_wishlist": int(f.get("add_to_wishlist") or 0),
        "share_order_percent": _num(f.get("share_order_percent")),
        "avg_orders_per_day": _num(f.get("avg_orders_per_day")),
        "stock_wb": int(f.get("stock_wb") or 0),
        "in_way": int(f.get("in_way") or 0),
        "cancel_sum": _num(f.get("cancel_sum")),
        "wb_club_buyout_percent": _num(f.get("wb_club_buyout_percent")),
        "return_rate": _num(f.get("return_rate")),
        # T-86: суммы за окно из детализации (те же цифры, что на вкладке
        # «Детализация продаж WB»): маржа до себестоимости и прибыль после неё.
        "margin": _num(f.get("margin")),
        "margin_gross": _num(f.get("margin_gross")),
        "margin_pct": _num(f.get("margin_pct")),
        "margin_per_one": _num(f.get("margin_per_one")),
        "income_per_one": _num(f.get("income_per_one")),
        "revenue_per_one": _num(f.get("revenue_per_one")),
        "commission_per_one": _num(f.get("commission_per_one")),
        "logistics_per_one": _num(f.get("logistics_per_one")),
        "storage_per_one": _num(f.get("storage_per_one")),
        "detail_sells": int(f.get("detail_sells") or 0),
        "detail_returns_qty": int(f.get("detail_returns_qty") or 0),
        # T-85: «дней в продаже» (от первого остатка) и заказы, которые ещё не
        # разрешились: невыкупленные (в пути) и за вычетом отмен.
        "days_in_sale": (None if f.get("days_in_sale") is None
                         else int(_num(f.get("days_in_sale")))),
        "orders_net": max(int(f.get("orders") or 0) - int(f.get("cancelled") or 0), 0),
        "inflight": max(int(f.get("orders") or 0) - int(f.get("buyouts") or 0)
                        - int(f.get("cancelled") or 0), 0),
    }


# --- T-81: подробная «Причина» ----------------------------------------------
# Строка решения объясняет ЧТО произошло, трейс ниже — ПОЧЕМУ: входные цифры
# (пол и его источник, витрина, остаток, скорость), ограничения (потолок
# скидки) и результат (цель, дельта, маржа). Считается после всех правил.
TRACE_SKIP_STATUSES = {"skipped_no_data", "skipped_no_ratio"}


def _floor_source_text(r: dict, s: dict) -> str:
    """Откуда взялся пол строки: своя unit-экономика, средние связки или оценка.

    T-82: пол всегда собирается по одной формуле
    (себестоимость + логистика + хранение + услуги) / (1 − комиссия − маржа),
    поэтому в текст пишутся сами слагаемые — видно, из чего вышла цифра.
    """
    src = r.get("floor_source")
    margin = _num(s.get("floor_margin_pct"))
    basis = r.get("floor_basis") or {}
    cost = _num(r.get("net_cost"))

    def _parts(b: dict) -> str:
        return (f"себестоимость {cost:.0f} ₽ + логистика "
                f"{_num(b.get('logistics_unit')):.0f} + хранение "
                f"{_num(b.get('storage_unit')):.0f} + услуги "
                f"{_num(b.get('other_unit')):.0f}; комиссия "
                f"{_num(b.get('comm_rate')) * 100:.0f}%, маржа {margin:.0f}%")

    def _cost_note() -> str:
        """T-82: отдельно помечаем, что сама себестоимость — оценка по соседям."""
        if not r.get("net_cost_est"):
            return ""
        label = COST_SOURCE_LABELS.get(r.get("cost_source"), "соседи")
        return (f"; себестоимость — оценка по соседям ({label} "
                f"«{r.get('cost_basis') or '—'}», "
                f"{int(_num(r.get('cost_peers')))} тов.)")

    if src == "unit_econ":
        return "unit-экономика строки: " + _parts(basis) + _cost_note()
    if src in ("unit_trips", "group_trips"):
        trips = (f"; доставка {_num(basis.get('cost_per_trip')):.0f} ₽ × "
                 f"{_num(basis.get('trips_per_unit')):.2f}/шт "
                 f"({int(_num(basis.get('trip_count')))} покатушек, "
                 f"{int(_num(basis.get('trip_sells')))} шт за "
                 f"{int(_num(basis.get('trip_lookback')))} дн.)")
        if src == "unit_trips":
            return "покатушки строки: " + _parts(basis) + trips + _cost_note()
        return (_parts(basis) + trips
                + f"; логистика по связке «{basis.get('trip_group') or '—'}» "
                  f"({int(_num(basis.get('trip_articles')))} тов.)"
                + _cost_note())
    if src == "cabinet":
        days = int(_num(basis.get("lookback")))
        arts = int(_num(basis.get("articles")))
        return (_parts(basis) + f"; средние по связке за {days} дн., {arts} тов."
                + _cost_note())
    if src == "settings":
        return (_parts(basis) + "; значения по умолчанию (в связке нет продаж)"
                + _cost_note())
    if src == "est_cost":
        label = COST_SOURCE_LABELS.get(r.get("cost_source"), "соседи")
        peers = int(_num(r.get("cost_peers")))
        return (f"оценка себестоимости {cost:.0f} ₽ × (1 + {margin:.0f}%) — "
                f"без комиссии и логистики, {label} «{r.get('cost_basis') or '—'}», "
                f"{peers} тов.")
    if src == "net_cost":
        return f"себестоимость {cost:.0f} ₽ × (1 + {margin:.0f}%)"
    return "пол не рассчитан"


def _reason_trace(r: dict, s: dict) -> str:
    """Хвост «Причины» с входными цифрами, ограничениями и результатом."""
    parts = []
    floor = _num(r.get("floor_price"))
    if floor > 0:
        parts.append(f"пол {floor:.0f} ₽ ({_floor_source_text(r, s)})")
    else:
        parts.append("пол не рассчитан")
    price = _num(r.get("price"))
    cur_vis = _num(r.get("current_vis"))
    if price > 0:
        parts.append(f"витрина {cur_vis:.0f} ₽ (база {price:.0f} ₽, "
                     f"скидка {_num(r.get('current_discount')):.1f}%)")
    cap = (r.get("dead_max_discount_item") if r.get("dead_stock")
           else r.get("max_discount_item"))
    if cap is not None:
        parts.append(f"потолок скидки {_num(cap):.1f}%")
    if r.get("stock") is not None:
        doc = r.get("doc")
        tail = f", DOC {_num(doc):.0f} дн." if doc is not None else ""
        parts.append(f"остаток {int(_num(r.get('stock')))} шт, "
                     f"скорость {_num(r.get('v_proj')):.2f} шт/дн{tail}")
    # T-85: возраст товара и заказы — из-за них цена может удерживаться.
    days = r.get("days_in_sale")
    if days is not None:
        parts.append(f"в продаже {int(_num(days))} дн.")
    orders = int(_num(r.get("orders")))
    if orders > 0 or int(_num(r.get("cancelled"))) > 0:
        parts.append(f"заказов {orders} (отмен {int(_num(r.get('cancelled')))}, "
                     f"ждут выкупа {int(_num(r.get('inflight')))})")
    backlog = max(int(_num(r.get("adds"))) - orders, 0)
    if backlog > 0:
        parts.append(f"в корзине {backlog}")
    target_vis = r.get("target_vis")
    target_disc = r.get("target_discount")
    if target_vis is not None and target_disc is not None:
        delta = r.get("delta_discount")
        dtxt = f", Δ{_num(delta):+.1f} п.п." if delta is not None else ""
        parts.append(f"цель {_num(target_vis):.0f} ₽ "
                     f"(скидка {_num(target_disc):.1f}%{dtxt})")
        margin = r.get("margin_pct_at_target")
        if margin is not None:
            parts.append(f"маржа {_num(margin):.1f}%")
    else:
        parts.append(f"итог {r.get('action') or '—'} / {r.get('status') or '—'}")
    if r.get("promo_plan_pct") is not None and r.get("promo_cap_applied"):
        parts.append(f"план акции WB {float(r.get('promo_plan_pct') or 0):.1f}%")
    if r.get("promo_plan_below_applied"):
        parts.append("T-95: скидка ниже плана WB (риск потери акции)")
    if r.get("promo_limit_applied"):
        parts.append(f"R20: цена ограничена порогом акции {float(r.get('promo_limit_price') or 0):.0f} ₽")
    ay = r.get("annual_yield_pct")
    if ay is not None:
        dep = _num(s.get("deposit_annual_pct"), 20.0)
        flag = " ⚠ ниже депозита" if float(ay) < dep else ""
        parts.append(f"доходность капитала ~{float(ay):.1f}%/год{flag}, ориентир {dep:.0f}%")
    return " · расчёт: " + "; ".join(parts)


# --- T-48: минимальная цена автоакций WB -------------------------------------
# Не «наша» цена, а пол, ниже которого WB не должен опускать в автоакции. Считается
# на каждую строку и живёт в колонке minpromo_price; доставляется в WB файлом
# (API метода у WB нет), поэтому отдельного «применения» в кулдауне автопилота
# это значение не участвует.
MINPROMO_BLOCK_LABELS = {
    7.0: "на 7 дней",
    30.0: "на 30 дней",
    0.0: "бессрочно",
}
MINPROMO_ROUND_STEPS = (1.0, 10.0, 50.0, 100.0)
MINPROMO_ROWS_LIMIT = 100_000  # лимит WB на изменений в одном шаблоне
MINPROMO_JOURNAL_LIMIT = 1_000  # сколько строк шаблона писать в журнал решений


def _ceil_step(value: float, step) -> float:
    """Округление вверх до кратного шагу (step<=1 — до целого рубля)."""
    step = _num(step, 1.0)
    if step <= 1.0:
        return float(math.ceil(round(value, 6)))
    return float(math.ceil(round(value / step, 6)) * step)


def minpromo_floor_basis(row: dict, s: dict) -> float:
    """База расчёта «по полам»: пол безубытка строки (T-82).

    Пол теперь считается и без собственной unit-экономики — по средним связки
    (комиссия/логистика/хранение/услуги), поэтому это настоящая граница
    безубытка, а не «себестоимость × (1 + маржа)». Такая граница защищает от
    продажи ниже закупки, поэтому в «Мин. цену автоакций» она уходит (T-82).
    """
    floor = _num(row.get("floor_price"))
    return floor if floor > 0 else 0.0


def minpromo_price(row: dict, s: dict) -> Optional[float]:
    """Минимальная цена автоакций WB для строки (None — считать не из чего).

    После расчёта по выбранному режиму значение зажимается в границы
    [current_vis × minpromo_min_pct%, current_vis × maxpromo_max_pct%],
    чтобы пол не «уходил» слишком близко к себестоимости (нет скидки)
    или слишком далеко (опасно низкая цена). Если значение упёрлось
    в границу — в строку пишется minpromo_bound для UI-маркера ⚠.
    """
    mode = str(s.get("minpromo_mode") or "floor_reserve")
    if mode == "current_minus":
        base = _num(row.get("current_vis")) * (1 - _num(s.get("minpromo_drop_pct")) / 100)
    elif mode == "formula":
        # (себестоимость + логистика/выкуп + хранение + услуги) / (1 − комиссия −
        # налог − реклама − маржа); знаменатель > 0,05 как в поле безубытка.
        buyout = max(0.01, _num(s.get("minpromo_buyout")))
        denom = (1 - _num(row.get("comm_rate"))
                 - _num(s.get("minpromo_tax_pct")) / 100
                 - _num(s.get("minpromo_ads_pct")) / 100
                 - _num(s.get("minpromo_margin_pct")) / 100)
        base = (((_num(row.get("net_cost"))
                 + _num(row.get("logistics_unit")) / buyout
                 + _num(row.get("storage_unit"))
                 + _num(row.get("other_unit"))) / denom)
                if denom > 0.05 else 0.0)
    elif mode == "floor":
        base = minpromo_floor_basis(row, s)
    else:  # floor_reserve — режим по умолчанию
        base = minpromo_floor_basis(row, s) * (1 + _num(s.get("minpromo_reserve_pct")) / 100)
    if base is None or base <= 0:
        return None
    # Sanity-границы: не ниже minpromo_min_pct и не выше maxpromo_max_pct от
    # текущей витринной цены. Обе границы ≥ 0; если текущая цена неизвестна
    # (0) — не зажимаем (нет точки отсчёта).
    row["minpromo_bound"] = None
    cur = _num(row.get("current_vis"))
    if cur > 0:
        lo = cur * max(0.0, _num(s.get("minpromo_min_pct"))) / 100.0
        hi = cur * max(0.0, _num(s.get("minpromo_max_pct"))) / 100.0
        if hi > 0 and lo > hi:  # защита от перепутанных настроек
            lo, hi = hi, lo
        if lo > 0 and base < lo:
            base = lo
            row["minpromo_bound"] = "min"
        elif hi > 0 and base > hi:
            base = hi
            row["minpromo_bound"] = "max"
    return _ceil_step(base, s.get("minpromo_round"))


def minpromo_block_label(s: dict) -> str:
    """Подпись блокировки для шаблона WB («» — блокировку не ставим)."""
    if not s.get("minpromo_block"):
        return ""
    days = _num(s.get("minpromo_block_days"), 30.0)
    return MINPROMO_BLOCK_LABELS.get(days, MINPROMO_BLOCK_LABELS[30.0])


def minpromo_template(rows: list, s: dict):
    """Файл «Минимальные цены и блокировки для автоакций» (.xlsx) в формате WB.

    WB не публикует метод API для этой функции — только Excel-шаблон в личном
    кабинете, поэтому здесь формируется готовый файл для ручной загрузки.
    Возвращает (BytesIO, число строк в файле, всего кандидатов).
    """
    block = minpromo_block_label(s)
    nm_col, price_col, block_col = [], [], []
    total = 0
    for r in rows:
        price = r.get("minpromo_price")
        try:
            nm = int(r.get("nm_id") or 0)
        except (TypeError, ValueError):
            nm = 0
        if nm <= 0 or price is None:
            continue
        total += 1
        if len(nm_col) >= MINPROMO_ROWS_LIMIT:
            continue
        nm_col.append(nm)
        # WB принимает только целые цены; ниже 100 ₽ не ставим (как в apply-min).
        price_col.append(max(100, int(math.ceil(_num(price) - 1e-9))))
        block_col.append(block)
    df = pd.DataFrame({
        "Артикул WB": nm_col,
        "Новая минимальная цена для применения скидки по автоакции": price_col,
        "Новая блокировка применения скидки по автоакции": block_col,
    })
    return excel_io.df_to_excel_stream(df, sheet_name="Мин. цены автоакций"), len(df), total


def record_minpromo_export(db: Session, rows: list, s: dict) -> int:
    """Журнал: шаблон автоакций выгружен (applied_at=None — в WB ещё не загружен).

    Журнал — аудит и источник даты «когда выгружали» для 30-дневного напоминания,
    поэтому пишется не на каждую строку файла, а ограниченно: файл может быть
    на 100 000 строк (лимит WB), журнала такого размера никто не читает.
    """
    now = datetime.now()
    block = minpromo_block_label(s) or "без блокировки"
    n = 0
    for r in rows[:MINPROMO_JOURNAL_LIMIT]:
        price = r.get("minpromo_price")
        if price is None:
            continue
        db.add(models.PriceChange(
            article=r["article"], name=str(r.get("name") or ""),
            nm_id=str(r.get("nm_id") or ""),
            marketplace="wb",
            calculated_at=now, applied_at=None,
            before_price=float(r.get("current_vis") or 0),
            after_price=None,
            before_discount=float(r.get("current_discount") or 0),
            after_discount=None,
            action="MINPRICE", status="exported",
            reason=f"шаблон автоакций: мин. цена {int(price)} ₽, {block}",
        ))
        n += 1
    db.commit()
    return n


def minpromo_last_export(db: Session) -> Optional[datetime]:
    """Момент последней выгрузки шаблона автоакций (None — ещё не выгружали)."""
    return db.execute(
        select(func.max(models.PriceChange.calculated_at)).where(
            models.PriceChange.action == "MINPRICE",
            models.PriceChange.status == "exported",
        )
    ).scalar_one_or_none()


#: Записи одного нажатия «Применить» идут с общим applied_at; допуск на
#: погрешность часов/дробных секунд группировки «пачки».
_LAST_APPLY_TOL_SECONDS = 5


def last_apply_summary(db: Session, marketplace: Optional[str] = None,
                       top: int = 10) -> Optional[dict]:
    """Сводка последнего применения автопилота по активной связке.

    «Пачка» — записи журнала с одинаковым applied_at (одно нажатие «Применить»).
    marketplace (wb/ozon) фильтрует журнал; None — все. Возвращает None, если
    применений ещё не было.
    """
    q = select(models.PriceChange).where(
        models.PriceChange.applied_at.is_not(None),
        models.PriceChange.status == "applied",
    )
    if marketplace:
        q = q.where(models.PriceChange.marketplace == marketplace)
    last_at = db.execute(
        select(func.max(models.PriceChange.applied_at)).where(
            models.PriceChange.applied_at.is_not(None),
            models.PriceChange.status == "applied",
            *([models.PriceChange.marketplace == marketplace] if marketplace else []),
        )
    ).scalar_one_or_none()
    if last_at is None:
        return None
    q = q.where(
        models.PriceChange.applied_at >= last_at - timedelta(seconds=_LAST_APPLY_TOL_SECONDS)
    ).order_by(models.PriceChange.applied_at.desc())
    rows = db.execute(q).scalars().all()
    if not rows:
        return None

    n = len(rows)
    action_counts: dict = {}
    sum_before_d = sum_after_d = 0.0
    cnt_d = 0
    sum_before_p = sum_after_p = 0.0
    cnt_p = 0
    for r in rows:
        action_counts[r.action] = action_counts.get(r.action, 0) + 1
        if r.before_discount is not None and r.after_discount is not None:
            sum_before_d += float(r.before_discount)
            sum_after_d += float(r.after_discount)
            cnt_d += 1
        if r.before_price is not None and r.after_price is not None:
            sum_before_p += float(r.before_price)
            sum_after_p += float(r.after_price)
            cnt_p += 1

    def _avg(total, cnt):
        return round(total / cnt, 2) if cnt else None

    arts = [{"article": r.article, "nm_id": r.nm_id, "action": r.action,
             "before_price": float(r.before_price or 0),
             "after_price": (float(r.after_price) if r.after_price is not None else None),
             "before_discount": float(r.before_discount or 0),
             "after_discount": (float(r.after_discount) if r.after_discount is not None else None)}
            for r in rows[:top]]
    marketplaces = sorted({r.marketplace for r in rows if r.marketplace})
    return {
        "applied_at": str(last_at),
        "marketplace": (marketplaces[0] if len(marketplaces) == 1
                        else ("mixed" if marketplaces else None)),
        "marketplaces": marketplaces,
        "count": n,
        "actions": action_counts,
        "avg_before_discount": _avg(sum_before_d, cnt_d),
        "avg_after_discount": _avg(sum_after_d, cnt_d),
        "avg_before_price": _avg(sum_before_p, cnt_p),
        "avg_after_price": _avg(sum_after_p, cnt_p),
        "articles": arts,
        "articles_total": n,
        "top": top,
    }


def apply_history(db: Session, marketplace: Optional[str] = None,
                  runs: int = 2, limit: int = 2000) -> list:
    """Снимки последних применений автопилота — по одному на «Применить» (T-101).

    «Пачка» — записи журнала с общим applied_at (см. ``_LAST_APPLY_TOL_SECONDS``).
    Возвращает применённые строки каждого применения: что было и стало по цене
    витрины и скидке, решение и причину. UI рисует по ним «Историю изменений»
    вместо журнала решений.
    """
    runs = max(1, min(int(runs or 1), 5))
    limit = max(1, min(int(limit or 1), 5000))
    cond = [
        models.PriceChange.applied_at.is_not(None),
        models.PriceChange.status == "applied",
    ]
    if marketplace in ("wb", "ozon"):
        cond.append(models.PriceChange.marketplace == marketplace)

    stamps = db.execute(
        select(models.PriceChange.applied_at).where(*cond)
        .order_by(models.PriceChange.applied_at.desc())
    ).scalars().all()
    batches: list = []
    for at in stamps:
        if at is None:
            continue
        if any(abs((at - b).total_seconds()) <= _LAST_APPLY_TOL_SECONDS
               for b in batches):
            continue
        batches.append(at)
        if len(batches) >= runs:
            break

    def _avg(total, cnt):
        return round(total / cnt, 2) if cnt else None

    out = []
    for at in batches:
        rows = db.execute(
            select(models.PriceChange).where(
                *cond,
                models.PriceChange.applied_at
                >= at - timedelta(seconds=_LAST_APPLY_TOL_SECONDS),
                models.PriceChange.applied_at
                <= at + timedelta(seconds=_LAST_APPLY_TOL_SECONDS),
            ).order_by(models.PriceChange.article)
        ).scalars().all()
        action_counts: dict = {}
        sum_before_p = sum_after_p = 0.0
        cnt_p = 0
        sum_before_d = sum_after_d = 0.0
        cnt_d = 0
        # Старые записи журнала (до T-101) не хранили наименование — добираем
        # его из каталога, чтобы снимок был читаемым и для прошлых применений.
        missing = [r.article for r in rows if r.article and not (r.name or "")]
        names: dict = {}
        if missing:
            names = dict(db.execute(
                select(models.Product.article, models.Product.name)
                .where(models.Product.article.in_(missing))
            ).all())
        for r in rows:
            action_counts[r.action] = action_counts.get(r.action, 0) + 1
            if r.before_price is not None and r.after_price is not None:
                sum_before_p += float(r.before_price)
                sum_after_p += float(r.after_price)
                cnt_p += 1
            if r.before_discount is not None and r.after_discount is not None:
                sum_before_d += float(r.before_discount)
                sum_after_d += float(r.after_discount)
                cnt_d += 1
        articles = [
            {
                "article": r.article,
                "name": r.name or names.get(r.article, "") or "",
                "nm_id": r.nm_id or "",
                "marketplace": r.marketplace or "",
                "action": r.action,
                "before_price": float(r.before_price or 0),
                "after_price": (float(r.after_price)
                                if r.after_price is not None else None),
                "before_discount": float(r.before_discount or 0),
                "after_discount": (float(r.after_discount)
                                   if r.after_discount is not None else None),
                "reason": r.reason or "",
                "applied_at": str(r.applied_at) if r.applied_at else None,
            }
            for r in rows[:limit]
        ]
        out.append({
            "applied_at": str(at),
            "marketplaces": sorted({r.marketplace for r in rows if r.marketplace}),
            "count": len(rows),
            "actions": action_counts,
            "avg_before_price": _avg(sum_before_p, cnt_p),
            "avg_after_price": _avg(sum_after_p, cnt_p),
            "avg_before_discount": _avg(sum_before_d, cnt_d),
            "avg_after_discount": _avg(sum_after_d, cnt_d),
            "articles": articles,
            "articles_total": len(rows),
            "limit": limit,
        })
    return out


def _base_row(f: dict) -> dict:
    return {
        "article": f["article"], "name": f["name"], "replenishable": f["replenishable"],
        "nm_id": f["nm_id"], "price": f["price"], "current_discount": f["current_discount"],
        "current_vis": f["current_vis"], "avg_price": f["avg_price"], "eff": None,
        "stock": f["stock"], "velocity": f["velocity"], "v_proj": f["v_proj"],
        "stock_value": round(_num(f.get("stock")) * _num(f.get("net_cost")), 2),
        "full_unit_cost": None, "annual_yield_pct": None, "unprofitable_annual": False,
        "doc": None, "conv_pct": None, "backlog": 0, "net_cost": f["net_cost"],
        # T-81: себестоимость из каталога и признак её оценки по соседям.
        "net_cost_catalog": _num(f.get("net_cost_catalog", f["net_cost"])),
        "net_cost_est": bool(f.get("net_cost_est")),
        "cost_source": f.get("cost_source"),
        "cost_basis": f.get("cost_basis", ""),
        "cost_peers": int(_num(f.get("cost_peers"))),
        "floor_source": f.get("floor_source"),
        # T-82: из чего сложился пол (комиссия/логистика/хранение/услуги и по
        # скольким артикулам связки взяты средние) — для «Причины» и тултипа.
        "floor_basis": f.get("floor_basis"),
        # Дней с последней продажи — основной сигнал «жертвенности» для R11
        # (разгрузки). 9999 = продаж не было вовсе. Покрытие 100 % (в отличие
        # от margin_per_one — детализация есть только у ~50 товаров).
        # (не `or 9999`: продажа сегодня = 0 дней, и `or` превращал бы её
        #  в «никогда не продавался» — товар считался бы мёртвым в R4
        #  и максимально залежавшим в R11)
        "last_sale_days_ago": (9999 if f.get("last_sale_days_ago") is None
                               else int(_num(f.get("last_sale_days_ago")))),
        "value": _num(f.get("value")), "supplier": (f.get("supplier") or ""),
        "comm_rate": f["comm_rate"], "floor_price": f["floor_price"],
        "minpromo_price": None, "minpromo_bound": None,
        "logistics_unit": _num(f.get("logistics_unit")),
        "storage_unit": _num(f.get("storage_unit")),
        "other_unit": _num(f.get("other_unit")),
        "max_discount_item": None, "trend": round(f["trend"], 2),
        "action": "HOLD", "status": "hold", "reason": "",
        "target_discount": None, "target_vis": None, "margin_pct_at_target": None,
        **_enriched(f),
    }


def _raise_quality_gate(f: dict, s: dict) -> Optional[str]:
    """Блокировка RAISE, если сигналы качества запрещают повышение.

    Возвращает текст причины или None (повышать можно).
    Сигналы с нулевым значением трактуются как «нет данных» и не блокируют.
    """
    rating = f.get("feedback_rating", 0)
    if rating > 0 and rating < _num(s["min_rating_for_raise"]):
        return f"рейтинг по отзывам {rating:.1f} — качество не позволяет поднимать цену"
    buyout = f.get("conv_buyout_percent", 0)
    if buyout > 0 and buyout < _num(s["min_conv_buyout_for_raise"]):
        return f"конверсия выкупа {buyout:.1f}% — низкая выкупаемость"
    orders = f.get("orders", 0)
    if orders > 0:
        cancel_ratio = f.get("cancelled", 0) / orders
        if cancel_ratio > _num(s["max_cancel_ratio_for_raise"]):
            return f"отмены {cancel_ratio:.0%} от заказов — спрос мыльный"
    if f.get("detail_known") and f.get("return_rate", 0) > _num(s["max_return_rate_for_raise"]):
        return f"возвраты {f['return_rate']:.1f}% — брак/неликвид"
    return None


def _raise_boost(f: dict, s: dict) -> float:
    """Множитель uplift при сильных сигналах качества (≥2 из 4).

    Возвращает 1.0 при недостатке данных или слабых сигналах.
    """
    strong = 0
    if f.get("feedback_rating", 0) >= _num(s["strong_rating"]):
        strong += 1
    if f.get("conv_buyout_percent", 0) >= _num(s["strong_buyout_conv"]):
        strong += 1
    if f.get("detail_known") and f.get("return_rate", 0) <= _num(s["strong_return_rate"]):
        strong += 1
    if f.get("detail_known") and f.get("margin_pct", 0) >= _num(s["strong_margin_pct"]):
        strong += 1
    return (1 + _num(s["raise_boost_pct"]) / 100) if strong >= 2 else 1.0


def _demand_hot(f: dict, s: dict, doc: float) -> Optional[str]:
    """R12: подтверждённый спрос по сигналам воронки.

    Считает сигналы из 4 групп — выкупы, «в корзине» (adds−orders), рейтинг
    отзывов, конверсия заказов. Возвращает текст-причину, если набрано не меньше
    demand_min_signals групп И DOC не выше demand_raise_max_doc; иначе None.
    Нулевой порог отключает соответствующую группу (0 = «нет данных» не считаем).
    """
    doc_cap = _num(s.get("demand_raise_max_doc"), 0.0)
    if doc_cap > 0 and doc > doc_cap:
        return None
    signals: list = []

    def hit(threshold, value, text):
        thr = _num(threshold)
        if thr > 0 and value >= thr:
            signals.append(text)

    buyouts = int(f.get("buyouts") or 0)
    hit(s.get("demand_min_buyouts"), buyouts, f"выкупы {buyouts}")
    backlog = max(int(f.get("adds") or 0) - int(f.get("orders") or 0), 0)
    hit(s.get("demand_min_backlog"), backlog, f"в корзине {backlog}")
    rating = _num(f.get("feedback_rating"))
    hit(s.get("demand_min_rating"), rating, f"рейтинг {rating:.1f}")
    views = int(f.get("views") or 0)
    conv = (int(f.get("orders") or 0) / views * 100) if views > 0 else 0.0
    hit(s.get("demand_min_conv_pct"), conv, f"конверсия {conv:.1f}%")

    need = int(_num(s.get("demand_min_signals"), 2))
    if len(signals) < max(need, 1):
        return None
    return ", ".join(signals)


def _demand_strength(f: dict, s: dict) -> float:
    """R20 (T-32): сила спроса 0..1 по «Заказам» и «В корзине».

    Две нормированные компоненты (0 ниже нижнего порога, 1 при высоком):
    конверсия заказов ``orders/views`` (вес 0.65 — сделка весомее) и
    «в корзине, но не куплено» относительно просмотров (``backlog/views``,
    вес 0.35). При числе заказов ниже ``demand_boost_min_orders» шкала
    пропорционально гасится — малая выборка не должна разгонять цену.
    Результат используется в R12 для выбора величины подъёма между
    ``demand_raise_pct`` и ``demand_raise_pct_max``.
    """
    views = int(f.get("views") or 0)
    if views <= 0:
        return 0.0
    orders = int(f.get("orders") or 0)
    backlog = max(int(f.get("adds") or 0) - orders, 0)
    conv = orders / views * 100
    cart = backlog / views * 100

    def norm(value, lo, hi):
        lo, hi = _num(lo), _num(hi)
        if hi <= lo:
            return 1.0 if value >= hi else 0.0
        return _clamp((value - lo) / (hi - lo), 0.0, 1.0)

    order_n = norm(conv, s.get("demand_conv_low_pct"), s.get("demand_conv_high_pct"))
    cart_n = norm(cart, s.get("demand_cart_low_pct"), s.get("demand_cart_high_pct"))
    strength = 0.65 * order_n + 0.35 * cart_n
    min_orders = int(_num(s.get("demand_boost_min_orders"), 3))
    if min_orders > 0:
        strength *= _clamp(orders / min_orders, 0.0, 1.0)
    return round(_clamp(strength, 0.0, 1.0), 3)


def _promo_cap_pct(description) -> Optional[float]:
    """Бустинг WB из описания акции («промо-скидка не более N%») → N, %.

    Возвращает None, если бустинг не указан. Это надбавка/скидка WB поверх
    нашей цены, а не наша собственная — справочная цифра в UI (колонка
    «Бустинг WB, %»); автопилот свой потолок считает от безубытка.
    """
    desc = description or ""
    m = re.search(r"не более\s*(\d+(?:[.,]\d+)?)\s*%", desc, re.I)
    if m:
        return float(m.group(1).replace(",", "."))
    m = re.search(r"до\s*(\d+(?:[.,]\d+)?)\s*%", desc, re.I)
    if m:
        return float(m.group(1).replace(",", "."))
    return None


def _parse_ranging(raw) -> list:
    """ranging_json (строка JSON или list) → [{'rate': %, 'boost': %, 'condition': str}]."""
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    tiers = []
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            rate = _num(item.get("participationRate"))
            if rate <= 0:
                continue
            tiers.append({
                "rate": rate,
                "boost": _num(item.get("boost")),
                "condition": str(item.get("condition") or "").strip(),
            })
    return sorted(tiers, key=lambda t: t["rate"])


def _active_promotions(db: Session) -> list:
    """Текущие активные акции WB (доступные для участия = по умолчанию)."""
    now = datetime.utcnow()
    rows = db.execute(
        select(models.Promotion)
        .where(models.Promotion.starts_at <= now,
               models.Promotion.ends_at >= now)
        .order_by(models.Promotion.ends_at.asc())
    ).scalars().all()
    out = []
    for p in rows:
        cap = _promo_cap_pct(p.description)
        out.append({
            "id": p.promo_id,
            "name": p.name or "",
            "participation": _num(p.participation_percent),
            "cap": round(cap, 1) if cap is not None else None,
            "tiers": _parse_ranging(p.ranging_json),
            # WB считает участие от СВОЕГО пула: сколько наших товаров уже
            # впустил (in) и сколько откинул (not). Проверено: participation
            # ≈ in / (in + not). Раньше мы делили на число всех своих товаров
            # и получали завышенное «сколько нужно».
            "in_total": int(p.in_promo_total or 0),
            "not_total": int(p.not_in_promo_total or 0),
            "adv_type": p.adv_type or "",
        })
    return out


def _sacrifice_score(r) -> tuple:
    """(score, confidence) — насколько товар годен для разгрузки. Больше = лучше.

    Три сигнала, подобранных под доступность данных, а не под идеал:

    1. Дней с последней продажи — основной вес. Покрытие 100 % (в отличие от
       margin_per_one, который заполнен лишь у ~50 товаров, и от doc — у 12 %
       кандидатов). Насыщаем на 365 днях, иначе «никогда не продавался» (9999)
       перевешивает всё остальное и товар вроде бы всегда побеждает.
    2. Себестоимость / цена — ниже значит дешевле резать. Покрытие 100 %.
    3. Остаток — больше значит больше капитала лежит. Свой склад; если его нет,
       берём остаток WB и понижаем уверенность.

    confidence = "partial", если хотя бы один сигнал взят фолбэком или
    «никогда не продавался»: такую строку отбирать можно, но в UI это видно.
    """
    score = 0.0
    partial = False

    stale = _num(r.get("last_sale_days_ago"), 9999.0)
    score += min(stale, 365.0) / 365.0
    if stale >= 9999:
        # Продаж нет вовсе — но это же и описание новинки, у которой просто
        # ещё не было данных. Помечаем: оценка по неполным данным.
        partial = True

    price, net = _num(r.get("price")), r.get("net_cost")
    if price > 0 and net is not None:
        score += max(0.0, 0.6 - max(0.0, _num(net) / price))
    else:
        partial = True

    stock = r.get("stock")
    if stock is None:
        stock = r.get("stock_wb")
        if stock is not None:
            partial = True
    if stock is None:
        partial = True
    else:
        score += min(max(0.0, _num(stock)), 200.0) / 200.0

    return score, ("partial" if partial else "full")


def _promo_pass(rows: list, promos: list, s: dict, volume_by_article: dict) -> None:
    """R11: разгрузка склада через акции WB.

    ЧТО ПРАВИЛО ДЕЛАЕТ. Помогает продать залежалое дёшево, освобождая капитал.

    ЧЕГО ОНО НЕ ДЕЛАЕТ (и раньше делало неверно). «Дотянуть participation до
    следующего тира» выбором товаров невозможно: WB отбирает товары в
    автоакции сам (для «хитов» — с ≥1 заказом за последний месяц, для
    «Новинок» — добавленные за 10 дней), а /promotions/nomenclatures на
    автоакциях отдаёт 422, то есть список кандидатов нам недоступен.
    participationRate в ranging — это ДОЛЯ НАШИХ товаров в акции (WB считает
    её от своего пула in_promo_total + not_in_promo_total), а не порог скидки.
    Поэтому поля participation/tier/need — справочные и НЕ являются целью.

    Отбор кандидатов — score «жертвенности» (см. _sacrifice_score): дольше
    без продаж + дешевле резать (себестоимость/цена) + больше лежит на складе.
    Шаг вниз — promo_push_pct. Потолки, все обязательные:
      * суммарно не глубже max_drop_pct относительно текущей скидки (общий
        лимит падения; раньше НЕ проверялся, из-за чего разгрузка могла
        сложиться с шагом R4 и выйти за него);
      * не глубже promo_max_beyond_floor_pp ниже порога безубытка;
      * не глубже max_discount_pct / 99.
    """
    empty_info = {
        "promo_count": 0, "promo_names": "", "promo_part_pct": 0,
        "promo_tier_pct": None, "promo_tier_boost": None,
        "promo_need_rows": None,
        "promo_cap_pct": None, "promo_push_applied": False,
        "promo_delta_discount": 0.0,
        "promo_score": None, "promo_score_confidence": None,
        "promo_plan_pct": None, "promo_cap_applied": False,
    }
    if not promos:
        for r in rows:
            r.update(empty_info)
        return

    # Названия: WB отдаёт несколько promo_id на одно действие («Осенние скидки»
    # по карточкам/цвету), поэтому дубли схлопываем — иначе колонка врёт.
    uniq, seen = [], set()
    for p in promos:
        nm = p["name"].strip()
        if not nm or nm in seen:
            continue
        seen.add(nm)
        uniq.append(nm)
    names = ", ".join(uniq[:3])
    if len(uniq) > 3:
        names += "…"
    max_part = max((p["participation"] for p in promos), default=0.0)
    cap = max((p["cap"] for p in promos if p["cap"] is not None), default=None)

    # Акция с наибольшим НЕдобором участия — самый понятный кандидат на роль
    # «места, где буст ещё не взят». Справочно, не цель правила.
    best, best_next = None, None
    for p in promos:
        nxt = next((t for t in p["tiers"] if t["rate"] > p["participation"]), None)
        if nxt is None:
            continue
        if best_next is None or nxt["rate"] < best_next["rate"]:
            best, best_next = p, nxt

    tier_rate = best_next["rate"] if best_next else None

    # Сколько товаров WB ждёт до следующего буста — от ЕГО пула, не от
    # len(rows). Справочная цифра: повлиять на неё выбором товаров нельзя.
    need_rows = None
    if best is not None and tier_rate is not None:
        pool = _num(best.get("in_total")) + _num(best.get("not_total"))
        if pool > 0:
            need_rows = max(0, int(math.ceil(tier_rate / 100 * pool))
                            - int(_num(best.get("in_total"))))

    for r in rows:
        r.update({
            "promo_count": len(promos), "promo_names": names,
            "promo_part_pct": round(max_part, 1), "promo_cap_pct": cap,
            "promo_tier_pct": tier_rate,
            "promo_tier_boost": best_next["boost"] if best_next else None,
            "promo_need_rows": need_rows,
            "promo_push_applied": False,
            "promo_delta_discount": 0.0,
            "promo_score": None,
            "promo_score_confidence": None,
        })

    if not s.get("promo_enabled") or not rows:
        return

    push = _num(s.get("promo_push_pct"))
    beyond = _num(s.get("promo_max_beyond_floor_pp"))
    max_disc = _num(s.get("max_discount_pct"), 100.0)
    max_drop = _num(s.get("max_drop_pct"), 100.0)
    min_delta = _num(s.get("min_delta_pp"))
    max_rows = int(_num(s.get("promo_max_rows"), 30))
    min_stale = _num(s.get("promo_min_stale_days"), 0)
    protect_vel = _num(s.get("promo_protect_velocity"), 0.0)

    candidates = []
    for r in rows:
        if r.get("action") not in ("HOLD", "LOWER") or not r.get("nm_id"):
            continue
        # T-85: строку удержали из-за спроса/новизны/заказов в пути — разгрузка
        # акциями не должна обходить это решение и снова резать цену.
        if r.get("status") in ("hold_new", "hold_inflight", "hold_demand"):
            continue
        price = _num(r.get("price"))
        cur = _num(r.get("current_discount"))
        if price <= 0 or cur < 0:
            continue
        stock = r.get("stock")
        if stock is None:
            stock = r.get("stock_wb")
        if _num(stock) <= 0:
            continue
        # Защита живых товаров: если товар хоть как-то продаётся, разгрузка
        # его не трогает — иначе срезаем маржу у того, что и так работает.
        if protect_vel > 0 and max(_num(r.get("velocity")), _num(r.get("v_proj"))) > protect_vel:
            continue
        # «Залежалось»: продажи были недавно — кандидат не залежавшийся.
        if _num(r.get("last_sale_days_ago"), 9999) < min_stale:
            continue
        lo = _num(r.get("floor_price"))
        floor_disc = (1 - lo / price) * 100 if lo > 0 else None
        # Суммарный потолок: относительно ТЕКУЩЕЙ скидки, а не относительно
        # target. Иначе шаг R4 + шаг разгрузки складывались и выходили за
        # общий лимит падения max_drop_pct.
        # T-78: у мёртвого запаса общий потолок max_discount_pct может быть уже
        # пройден автоскидкой WB — тогда разгрузка не добавляла шаг вовсе.
        # Разрешаем тот же потолок, что и R4 (dead_max_discount_pct), не ниже пола.
        pot = max_disc
        if r.get("dead_stock"):
            pot = max(pot, min(_num(s.get("dead_max_discount_pct"), 80.0),
                               floor_disc if floor_disc is not None else 100.0))
        cap_disc = min(pot, 99.0, cur + max_drop)
        if floor_disc is not None:
            cap_disc = min(cap_disc, floor_disc + beyond)
        base_t = _num(r.get("target_discount"), cur)
        if not (cur <= base_t and base_t < cap_disc - 1e-9):
            continue
        score, confidence = _sacrifice_score(r)
        candidates.append((r, cur, base_t, cap_disc, score, confidence))

    if not candidates:
        return
    # Оценка одинакова — порядок стабильный и воспроизводимый по артикулу,
    # чтобы при равных score выбор не «прыгал» между прогонами.
    candidates.sort(key=lambda c: (-c[4], str(c[0].get("article") or "")))

    promo_name = best["name"] if best else ""
    for r, cur, base_t, cap_disc, score, confidence in candidates[:max_rows]:
        new_t = min(cap_disc, base_t + push)
        added = new_t - base_t
        if new_t - cur < min_delta - 1e-9 or added <= 1e-9:
            continue
        stale = int(min(_num(r.get("last_sale_days_ago"), 9999), 99999))
        stock_val = _num(r.get("stock") if r.get("stock") is not None else r.get("stock_wb"))
        # R4 часто уже написал те же факты («мёртвый запас: продаж нет N дн.,
        # остаток K шт»), поэтому не повторяем их — в колонке причин это
        # выглядело бы как «продаж нет 986 дн.» дважды подряд.
        prev = (r.get("reason") or "").lower()
        facts = []
        if "продаж нет" not in prev and "продаж не было" not in prev:
            facts.append(f"нет продаж {stale} дн.")
        if "остаток" not in prev:
            facts.append(f"остаток {stock_val:.0f} шт")
        price = _num(r.get("price"))
        if price > 0 and r.get("net_cost") is not None:
            facts.append(f"себестоимость {_num(r['net_cost']) / price * 100:.0f}% цены")
        note = ("разгрузка" + (": " + ", ".join(facts) if facts else "")
                + f" → +{added:.1f} п.п."
                + (f" (акция WB «{promo_name}»)" if promo_name else ""))
        if r["action"] == "HOLD":
            r["action"] = "LOWER"
            r["status"] = "suggested"
            r["reason"] = note
        else:
            r["status"] = "suggested"
            reason = (r.get("reason") or "").rstrip(".")
            r["reason"] = ((reason + ". ") if reason else "") + note
        r["promo_delta_discount"] = round(added, 2)
        r["promo_score"] = round(score, 3)
        r["promo_score_confidence"] = confidence
        r["target_discount"] = round(new_t, 1)
        r["target_vis"] = round(_num(r["price"]) * (1 - new_t / 100), 2)
        r["delta_discount"] = round(new_t - cur, 1)
        if all(k in r for k in ("comm_rate", "logistics_unit", "storage_unit",
                                "other_unit", "net_cost")):
            r["margin_pct_at_target"] = _margin_pct(r["target_vis"], r)
        r["promo_push_applied"] = True


def _promo_plan_map(db) -> dict:
    """nm_id → максимальная рекомендованная WB скидка (planDiscount), %.

    T-41 / R19. Источник — wb_promo_nomenclatures (GET /calendar/promotions/
    nomenclatures), только regular-акции: у автоакций endpoint отвечает 422 и
    per-product требований WB не отдаёт. Берём активные акции (starts_at/ends_at
    покрывают текущий момент) и по каждому товару — максимум planDiscount среди
    участников (inAction=true) и подходящих кандидатов (inAction=false).
    """
    if db is None:
        return {}
    now = datetime.utcnow()
    try:
        rows = db.execute(
            select(
                models.PromoNomenclature.nm_id,
                func.max(models.PromoNomenclature.plan_discount).label("cap"),
            )
            .join(models.Promotion,
                  models.Promotion.promo_id == models.PromoNomenclature.promo_id)
            .where(
                models.Promotion.adv_type == "regular",
                models.Promotion.starts_at <= now,
                models.Promotion.ends_at >= now,
            )
            .group_by(models.PromoNomenclature.nm_id)
        ).all()
    except Exception:  # noqa: BLE001 — нет таблицы/колонки не должен ронять расчёт
        return {}
    return {str(nm): _num(cap) for nm, cap in rows if nm}


def promo_plan_apply(rows: list, plan_map: dict, s: dict) -> int:
    """R19: не уходить ниже скидки, рекомендованной акцией WB (regular).

    Финальный потолок — вызывается ПОСЛЕ push (R11), смягчения (R18) и влияния
    главной связки (R16), чтобы ничто не увело цену ниже рекомендации WB.
    Правило работает только при promo_enabled; инфо-поле promo_plan_pct
    («WB просит скидку») заполняется всегда, когда для товара есть данные.

    effective_cap = max(cap, current_discount): потолок лишь предотвращает
    УГЛУБЛЕНИЕ скидки, но никогда не заставляет повышать цену — товар, уже
    сидящий глубже рекомендации WB, остаётся как есть. Возвращает число строк,
    у которых целевая скидка была ограничена.
    """
    for r in rows:
        r.setdefault("promo_plan_pct", None)
        r.setdefault("promo_cap_applied", False)
    if not plan_map:
        return 0
    for r in rows:
        nm = str(r.get("nm_id") or "")
        cap = plan_map.get(nm)
        if not nm or cap is None:
            continue
        r["promo_plan_pct"] = round(cap, 1)
        if not s.get("promo_enabled"):
            continue
        tgt = r.get("target_discount")
        if tgt is None:
            continue
        tgt = _num(tgt)
        cur = _num(r.get("current_discount"))
        effective_cap = max(cap, cur)
        if tgt <= effective_cap + 1e-9:
            continue
        price = _num(r.get("price"))

        allow_below = bool(s.get("promo_plan_allow_below_unprofitable", False))
        below_max_pp = max(0.0, _num(s.get("promo_plan_below_max_pp"), 2.0))
        overprice_gate = _num(s.get("overprice_ratio_gate"), 10.0)
        vis = _num(r.get("current_vis")) or _num(r.get("target_vis")) or price
        full_cost = _full_unit_cost(r, vis=vis)
        ratio = (vis / full_cost) if full_cost else 0.0
        weak = (int(_num(r.get("orders")) or 0) <= 0 and _num(r.get("v_proj")) <= 0)
        allow_exc = allow_below and overprice_gate > 0 and ratio >= overprice_gate and weak
        if allow_exc:
            relaxed_cap = min(100.0, effective_cap + below_max_pp)
            new_disc = round(min(tgt, relaxed_cap), 1)
            if new_disc <= effective_cap + 1e-9:
                continue
            r["target_discount"] = new_disc
            if price > 0:
                r["target_vis"] = round(price * (1 - new_disc / 100), 2)
            r["delta_discount"] = round(new_disc - cur, 1)
            if all(k in r for k in ("comm_rate", "logistics_unit", "storage_unit",
                                    "other_unit", "net_cost")):
                r["margin_pct_at_target"] = _margin_pct(r["target_vis"], r)
            r["promo_cap_applied"] = True
            r["promo_plan_below_applied"] = True
            reason = (r.get("reason") or "").rstrip(".")
            note = (f"план акции WB {cap:.1f}%: скидка углублена до {new_disc:.1f}% "
                    f"(T-95, дорого {ratio:.1f}× полной себестоимости, слабый спрос, лимит +{below_max_pp:.1f} п.п.; риск потери участия в акции)")
            r["reason"] = ((reason + ". ") if reason else "") + note
            continue

        new_disc = round(effective_cap, 1)
        r["target_discount"] = new_disc
        if price > 0:
            r["target_vis"] = round(price * (1 - new_disc / 100), 2)
        r["delta_discount"] = round(new_disc - cur, 1)
        if all(k in r for k in ("comm_rate", "logistics_unit", "storage_unit",
                                "other_unit", "net_cost")):
            r["margin_pct_at_target"] = _margin_pct(r["target_vis"], r)
        r["promo_cap_applied"] = True
        if r.get("action") in ("LOWER", "HALVE"):
            r["status"] = "suggested"
            reason = (r.get("reason") or "").rstrip(".")
            note = (f"потолок акции WB: скидка ограничена планом WB "
                    f"{new_disc:.1f}% (углубить ниже плана нельзя; повысить цену можно)")
            r["reason"] = ((reason + ". ") if reason else "") + note
    return sum(1 for r in rows if r.get("promo_cap_applied"))


def _promo_limit_map(db, s: dict) -> dict:
    """nm_id → пороги участия в акциях WB «до N ₽» (плановая цена).

    T-76 / R20. Источники — `wb_promo_limits` (Excel ЛК, включая автоакции) и
    `wb_promo_nomenclatures` (API regular-акций, только inAction). Строки
    старше ``promo_keep_expire_days`` не применяются: в ЛК дата загрузки живёт
    30 дней, после чего порог считается недействительным.
    """
    if db is None:
        return {}
    expire = _num(s.get("promo_keep_expire_days", 30.0))
    try:
        return promo_limits_service.limits_map(db, expire_days=expire)
    except Exception:  # noqa: BLE001 — нет таблицы не должен ронять расчёт
        return {}


def promo_limit_apply(rows: list, limits: dict, s: dict) -> int:
    """R20: не выбивать товар из выгодных акций WB повышением цены.

    Участие в акции живо, пока витринная цена ≤ «плановой цены» (порог «до N ₽»,
    planPrice). Если Excel ЛК сообщает участие напрямую (колонка «Товар уже
    участвует в акции», поле ``in_action``), порог учитывается только при
    ``in_action is not False``: товар, которого в акции нет, сохранять не нужно.
    ``in_action=None`` (колонки не было) → участие считается только по цене.

    Правило ограничивает только ПОВЫШЕНИЕ: целевая цена не поднимается выше
    самого низкого порога, который ещё проходит с запасом
    ``promo_keep_gap_pct`` (по умолчанию 5%). Так товар остаётся в акциях с
    высокими порогами и выходит только из наименее выгодных (низких).

    Исключение: если цена на пороге убыточна (маржа при цели <
    ``promo_keep_min_margin_pct``), акция не сохраняется — повышение идёт как
    решил автопилот.

    Инфо-поля строки заполняются всегда, даже при выключенном правиле:
    ``promo_limit_total`` (загружено порогов), ``promo_limit_count`` (акций,
    где товар участвует сейчас), ``promo_limit_price`` (порог, который держим),
    ``promo_limit_keep`` (акций сохраняется при целевой цене),
    ``promo_limit_applied``, ``promo_limit_age_days``, ``promo_limit_source``.
    Возвращает число строк, у которых повышение было ограничено.
    """
    for r in rows:
        r.setdefault("promo_limit_total", 0)
        r.setdefault("promo_limit_count", 0)
        r.setdefault("promo_limit_price", None)
        r.setdefault("promo_limit_keep", 0)
        r.setdefault("promo_limit_applied", False)
        r.setdefault("promo_limit_age_days", None)
        r.setdefault("promo_limit_source", "")
    if not limits:
        return 0

    gap = _clamp(_num(s.get("promo_keep_gap_pct", 5.0)), 0.0, 90.0)
    min_margin = _num(s.get("promo_keep_min_margin_pct", 0.0))
    warn_days = _num(s.get("promo_keep_warn_days", 7.0))
    enabled = bool(s.get("promo_keep_enabled", True))
    econ_keys = ("comm_rate", "logistics_unit", "storage_unit",
                 "other_unit", "net_cost")

    for r in rows:
        nm = str(r.get("nm_id") or "")
        items = limits.get(nm) or []
        if not nm or not items:
            continue
        cur = _num(r.get("current_vis"))
        prices_all = sorted({round(_num(i.get("plan_price")), 2) for i in items
                             if _num(i.get("plan_price")) > 0})
        # Активные пороги: товар либо точно участвует (in_action=True), либо
        # файл ЛК не сообщает участие (None → считаем по цене).
        prices = sorted({round(_num(i.get("plan_price")), 2) for i in items
                         if _num(i.get("plan_price")) > 0
                         and i.get("in_action") is not False})
        if cur <= 0 or not prices_all:
            continue
        participating = [p for p in prices if p >= cur - 1e-9]
        r["promo_limit_total"] = len(prices_all)
        r["promo_limit_count"] = len(participating)
        if not participating:
            # Текущая цена уже выше всех порогов — сохранять нечего.
            r["promo_limit_keep"] = 0
            continue

        # Порог, который держим: минимальный из проходящих с запасом gap.
        # band/floor_cap не дают опустить границу ниже текущей цены.
        base = max(participating)
        floor_cap = max(base * (1 - gap / 100.0), cur)
        keep_band = [p for p in prices if p >= floor_cap - 1e-9]
        if not keep_band:
            continue
        cap = min(keep_band)
        r["promo_limit_price"] = round(cap, 2)
        srcs = {i.get("source") or "" for i in items
                if round(_num(i.get("plan_price")), 2) == cap
                and i.get("in_action") is not False}
        srcs.discard("")
        r["promo_limit_source"] = ("excel+api" if len(srcs) > 1
                                   else (next(iter(srcs)) if srcs else ""))
        ages = [i.get("age_days") for i in items
                if round(_num(i.get("plan_price")), 2) == cap
                and i.get("in_action") is not False
                and i.get("age_days") is not None]
        r["promo_limit_age_days"] = max(ages) if ages else None

        tgt = _num(r.get("target_vis"))
        if tgt is not None and tgt > 0:
            kept = [p for p in prices if p >= tgt - 1e-9]
            r["promo_limit_keep"] = len(kept)
        if not enabled or tgt is None or tgt <= cap + 1e-9:
            continue

        # Исключение: сохранение акции не должно делать цену убыточной.
        if all(k in r for k in econ_keys):
            margin = _margin_pct(cap, r)
            if margin is not None and margin < min_margin - 1e-9:
                continue

        price = _num(r.get("price"))
        cur_disc = _num(r.get("current_discount"))
        if cur_disc is None:
            cur_disc = 0.0
        r["target_vis"] = round(cap, 2)
        if price > 0:
            r["target_discount"] = round(
                _clamp((1 - cap / price) * 100, 0.0, 100.0), 1)
        if r.get("target_discount") is not None:
            r["delta_discount"] = round(_num(r["target_discount"]) - cur_disc, 1)
        if all(k in r for k in econ_keys):
            r["margin_pct_at_target"] = _margin_pct(cap, r)
        r["promo_limit_applied"] = True
        r["promo_limit_keep"] = sum(1 for p in prices if p >= cap - 1e-9)

        reason = (r.get("reason") or "").rstrip(".")
        note = (f"сохранены акции WB: цена не выше порога {cap:,.2f} ₽ "
                f"(остаётся акций: {r['promo_limit_keep']})").replace(",", " ")
        if r["promo_limit_age_days"] is not None and \
                warn_days > 0 and r["promo_limit_age_days"] > warn_days:
            note += (f"; порогам {r['promo_limit_age_days']} дн. — "
                     "обновите Excel из ЛК")
        new_disc = _num(r.get("target_discount"))
        if new_disc is None or new_disc <= cur_disc + 1e-9:
            # Повышение целиком съедено порогом — решение становится «держать».
            r["action"] = "HOLD"
            r["status"] = "hold"
            r["reason"] = ((reason + ". ") if reason else "") + note + \
                " — повышение отложено"
        else:
            if r.get("action") in ("RAISE", "HOLD"):
                r["status"] = "suggested"
            r["reason"] = ((reason + ". ") if reason else "") + note
    return sum(1 for r in rows if r.get("promo_limit_applied"))


def _decide_dead(f: dict, s: dict) -> dict:
    """Мёртвый товар (нет ни одного сигнала) с живой карточкой WB: скидка пополам.

    Каждый прогон «Применить» делит текущую скидку на 2 (50→25→12→6→3→1), пока
    шаг не станет меньше min_delta_pp или не упрётся в dead_min_discount.
    Это мягкий «противовес» автоскидкам WB: цена постепенно восстанавливается.
    """
    base = _base_row(f)
    base["eff"] = min(f["current_vis"], f["avg_price"]) if f["avg_price"] > 0 else f["current_vis"]
    cur = f["current_discount"]
    price = f["price"]
    floor_min = _num(s["dead_min_discount"])
    half = math.floor(cur / 2) if cur > 0 else 0
    target = max(min(half, cur), floor_min)
    if target >= cur or cur - target < _num(s["min_delta_pp"]):
        base.update(action="HOLD", status="hold",
                    reason=f"мёртвый товар: скидка уже минимальна ({cur:.1f}%)")
        return base
    target_vis = price * (1 - target / 100) if price > 0 else 0.0
    base.update(action="HALVE", status="suggested",
                reason=f"мёртвый товар (нет продаж, остатков и активности): скидка ÷2 "
                       f"{cur:.0f}%→{target:.0f}%, до мин. {floor_min:.0f}%",
                target_discount=round(_clamp(target, 0, 100), 1),
                target_vis=round(target_vis, 2),
                margin_pct_at_target=_margin_pct(target_vis, f))
    return base


def _rating_discount_scale(fb_rating, threshold) -> float:
    """Множитель снижения скидки по рейтингу по отзывам (воронка, 1..5).

    Чем выше рейтинг — тем меньше скидка при LOWER (товар ценный).
    0/нет данных или рейтинг ≤ порога → 1.0 (без ограничений),
    5.0 → 0.0 (скидку не увеличиваем вовсе), между порогом и 5 — линейно.
    """
    r = _num(fb_rating)
    th = _num(threshold)
    if r <= 0 or r <= th:
        return 1.0
    if r >= 5.0:
        return 0.0
    denom = 5.0 - th
    return (5.0 - r) / denom if denom > 0 else 0.0


def _value_discount_scale(value, net_cost, s) -> float:
    """Множитель снижения скидки по отношению «ценность/себестоимость».

    value (pure_value из каталога) и net_cost (себестоимость): чем больше
    ценность превышает себестоимость (value/net_cost), тем ценнее товар — тем
    меньше скидка при LOWER. Нет данных (value ≤ 0 или net_cost ≤ 0) или
    value ≤ себестоимости → 1.0 (без ограничений); при отношении
    ≥ ``value_ratio_high`` → 0.0 (скидку не увеличиваем вовсе); между порогами
    ``value_ratio_low`` и ``value_ratio_high`` — линейно.
    """
    v = _num(value)
    c = _num(net_cost)
    if v <= 0 or c <= 0:
        return 1.0
    lo = _num(s.get("value_ratio_low", 1.0))
    hi = _num(s.get("value_ratio_high", 4.0))
    if hi <= lo:
        return 1.0
    r = v / c
    if r <= lo:
        return 1.0
    if r >= hi:
        return 0.0
    return (hi - r) / (hi - lo)


def _valued_item_reason(f: dict, rating_scale: float, value_scale: float) -> str:
    """Пояснение ветки «ценный товар»: какие именно факторы заглушили LOWER."""
    parts = []
    if rating_scale <= 0.01:
        parts.append(f"высокий рейтинг по отзывам {_num(f.get('feedback_rating')):.1f}")
    if value_scale <= 0.01:
        v = _num(f.get("value"))
        c = _num(f.get("net_cost"))
        if v > 0 and c > 0:
            parts.append(f"ценность {v / c:.1f}× себестоимости")
        else:
            parts.append("высокая ценность")
    return "ценный товар (" + "; ".join(parts) + ") — скидку не увеличиваем"


def _overprice_pressure(f: dict, s: dict, rating_scale: float, value_scale: float) -> Optional[dict]:
    """T-95: переоценённый товар без спроса — value-protection не должен залипать.

    Срабатывает, когда витрина/себестоимость >= overprice_ratio_gate, при этом
    продаж/заказов мало и/или товар мёртвый/без спроса. Возвращает контекст для
    мягкого LOWER до целевой маржи (overprice_target_margin_pct), но не ниже пола.
    """
    gate = _num(s.get("overprice_ratio_gate"), 10.0)
    if gate <= 0:
        return None
    price = _num(f.get("price")) or _num(f.get("current_vis"))
    full_cost = _full_unit_cost(f, vis=price)
    if price <= 0 or full_cost is None or full_cost <= 0:
        return None
    ratio = price / full_cost
    if ratio < gate - 1e-9:
        return None

    stock = _num(f.get("stock"))
    orders = int(_num(f.get("orders")) or 0)
    views = int(_num(f.get("views")) or 0)
    v_proj = _num(f.get("v_proj"))
    adds = int(_num(f.get("adds")) or 0)
    last_sale = _num(f.get("last_sale_days_ago"))
    dead_days = _effective_dead_stock_days(f, s)
    weak_demand = (orders <= 0 and views < 50) or (v_proj <= 0 and last_sale >= dead_days)
    # Если товар реально горячий — не давим. Нужен именно «дорого и не берут».
    hot = bool(_demand_hot(f, s, _num(f.get("doc"))))
    if hot or not weak_demand:
        return None
    if stock is not None and stock <= 0:
        return None

    target_margin = _num(s.get("overprice_target_margin_pct"), 40.0)
    target_margin = max(target_margin, _num(s.get("deposit_annual_pct"), 20.0) * 2)
    return {
        "ratio": ratio,
        "gate": gate,
        "target_margin_pct": target_margin,
        "dead_days": dead_days,
        "orders": orders,
        "views": views,
        "adds": adds,
        "rating_scale": rating_scale,
        "value_scale": value_scale,
    }


def _effective_dead_stock_days(f: dict, s: dict) -> float:
    days = _num(s.get("dead_stock_days"), 7.0)
    price = _num(f.get("price")) or _num(f.get("current_vis"))
    if price <= 0:
        return days
    return min(DEAD_STOCK_DAYS_MAX, days * max(1.0, price / DEAD_STOCK_PRICE_BASE))


def _half_discount_guard(cur_disc: float, new_disc: float, factual: float, net_cost: float) -> float:
    """R: при RAISE (скидку уменьшаем) никогда не режем её более чем пополам.

    Исключение — фактическая цена продажи опустилась ниже себестоимости: тогда
    повышаем свободно (иначе продолжаем отдавать товар в убыток).
    """
    if factual >= net_cost:
        return max(new_disc, cur_disc / 2.0)
    return new_disc


def _mandatory_step(base: dict, f: dict, s: dict, direction: str, reason: str,
                    max_disc_item: Optional[float] = None) -> dict:
    """R: если есть остаток — изменение скидки обязательно, HOLD не выдаём.

    Ставим минимальный шаг в заданном направлении (max(min_delta_pp, 1 п.п.))
    с уважением к капсам (floor, max_discount_item, минимальная цена WB) и к правилу
    «скидку при RAISE не режем более чем пополам».

    Разворот направления (T-78) допустим только тогда, когда снижение упёрлось
    в ПОЛ — цена уже на границе убыточности, и подъём защищает от продажи в
    минус. Если снижение блокирует ПОТОЛОК скидки (WB уже дал витринную скидку
    выше общего потолка), разворот в RAISE запрещён: поднимать цену товару,
    который и так не продаётся, бессмысленно. В этом случае — HOLD со статусом
    ``hold_cap`` и понятной причиной.

    ``max_disc_item`` — перекрыть потолок скидки для этой строки (R4 передаёт
    потолок мёртвого запаса, см. dead_max_discount_pct).
    """
    step = max(_num(s["min_delta_pp"], 1.0), 1.0)
    price = f["price"]
    if price <= 0:
        return base
    cur_disc = f["current_discount"]
    cur_vis = f["current_vis"]
    eff = min(cur_vis, f["avg_price"]) if f["avg_price"] > 0 else cur_vis
    net_cost = _num(f.get("net_cost"))
    factual = f["avg_price"] if f["avg_price"] > 0 else eff
    if max_disc_item is None:
        max_disc_item = base.get("max_discount_item")
    if max_disc_item is None:
        max_disc_item = _num(s["max_discount_pct"])
    suffix = f" — коррекция скидки обязательна (есть остаток {f['stock']} шт)"

    def try_lower():
        target_vis = max(price * (1 - (cur_disc + step) / 100),
                         _num(f["floor_price"]),
                         price * (1 - max_disc_item / 100))
        target_vis = min(target_vis, cur_vis)
        new_disc = (1 - target_vis / price) * 100 if price > 0 else cur_disc
        if new_disc > cur_disc + 1e-9:
            return new_disc, target_vis
        return None, None

    def try_raise():
        new_disc = max(cur_disc - step, 0.0)
        new_disc = _half_discount_guard(cur_disc, new_disc, factual, net_cost)
        if new_disc < cur_disc - 1e-9:
            return new_disc, price * (1 - new_disc / 100)
        return None, None

    def lower_blocked_by_floor() -> bool:
        """Снижение не прошло из-за пола (цена на границе/ниже убытка), не из-за потолка."""
        floor_vis = _num(f["floor_price"])
        return floor_vis > 0 and cur_vis <= floor_vis + 1e-9

    def emit(action, nd, tv):
        base.update(action=action, status="suggested", reason=reason + suffix,
                    target_discount=round(_clamp(nd, 0, 100), 1),
                    target_vis=round(tv, 2),
                    margin_pct_at_target=_margin_pct(tv, f))

    if direction == "RAISE":
        nd, tv = try_raise()
        if nd is not None:
            emit("RAISE", nd, tv)
            return base
        nd, tv = try_lower()
        if nd is not None:
            emit("LOWER", nd, tv)
        return base
    nd, tv = try_lower()
    if nd is not None:
        emit("LOWER", nd, tv)
        return base
    if not lower_blocked_by_floor():
        # T-78: потолок скидки блокирует снижение — вверх не разворачиваемся.
        base.update(
            action="HOLD", status="hold_cap",
            reason=(reason.rstrip(".") +
                    f" — снижать некуда: скидка {cur_disc:.0f}% уже не ниже потолка "
                    f"{max_disc_item:.0f}%, пол {_num(f['floor_price']):.0f} ₽; "
                    "повышение цены не предлагаем"))
        return base
    nd, tv = try_raise()
    if nd is not None:
        emit("RAISE", nd, tv)
    return base


def _hold_row(r: dict, status: str, note: str) -> dict:
    """T-85: превращает решение в HOLD, сохраняя исходный расчёт в причине.

    Целевые поля обнуляются, чтобы «Применить» не отправил цену, а метка
    мёртвого запаса снимается: снижения не будет, и потолок мёртвых не нужен.
    """
    prev = (r.get("reason") or "").strip().rstrip(".")
    r["action"] = "HOLD"
    r["status"] = status
    r["reason"] = note if not prev else f"{note} · расчёт без этой защиты: {prev}"
    r["target_discount"] = None
    r["target_vis"] = None
    r["margin_pct_at_target"] = None
    r["dead_stock"] = False
    return r


def _demand_hold_reason(r: dict, f: dict, s: dict) -> Optional[str]:
    """T-85 (R25): почему снижение остановлено спросом (None — спроса нет).

    Сигналы — заказы за вычетом отмен, «в корзине» и высокая конверсия при
    заметных просмотрах. Предохранитель ``demand_hold_max_doc``: если товар
    лежит мёртвым грузом дольше порога, спрос уже не оправдывает простой.
    """
    max_doc = _num(s.get("demand_hold_max_doc"), 0.0)
    doc = r.get("doc")
    if max_doc > 0 and doc is not None and _num(doc) > max_doc:
        return None

    def hit(threshold, value) -> bool:
        thr = int(_num(threshold))
        return thr > 0 and value >= thr

    orders_net = int(f.get("orders_net") or 0)
    backlog = max(int(f.get("adds") or 0) - int(f.get("orders") or 0), 0)
    views = int(f.get("views") or 0)
    # Отменённые заказы спросом не считаются: покупатель передумал.
    conv = (orders_net / views * 100) if views > 0 else 0.0

    parts = []
    if hit(s.get("demand_hold_min_orders"), orders_net):
        parts.append(f"заказов {orders_net}")
    if hit(s.get("demand_hold_min_backlog"), backlog):
        parts.append(f"в корзине {backlog}")
    if hit(s.get("demand_hold_min_views"), views) and \
            conv >= _num(s.get("hot_conv_pct"), 1.5):
        parts.append(f"конверсия {conv:.1f}% при {views} просмотрах")
    return ", ".join(parts) if parts else None


def _apply_demand_guards(r: dict, f: dict, s: dict) -> dict:
    """T-85 (R23–R25): новизна и живой спрос останавливают изменение цены.

    Пост-обработка результата ``_decide``/``_decide_dead``: проверки живут в
    одном месте и не дублируются в каждой ветке дерева решений.

    * **R23 «новинка»** — товар в продаже меньше ``new_item_grace_days`` дней.
      Заказов ещё мало, статистика шумная: и снижать, и поднимать нечем
      подтвердить. Исключение — RAISE из-за цены НИЖЕ пола: это не про спрос,
      а про убыток.
    * **R24 «ждут выкупа»** — ``inflight > 0``: заказано, но ещё не выкуплено и
      не отменено. Покупатель оформил по текущей цене; снижение обесценивает
      его покупку и срезает маржу. Защита действует, пока срез воронки свежий
      (``inflight_max_days``).
    * **R25 «есть спрос»** — заказы, корзина или высокая конверсия: товар
      покупают по текущей цене, снижать её значит отдавать маржу бесплатно.
    """
    action = r.get("action")
    if action not in ("LOWER", "RAISE"):
        return r

    floor = _num(f.get("floor_price"))
    below_floor = floor > 0 and floor > _num(f.get("current_vis")) + 1e-9

    days = f.get("days_in_sale")
    grace = int(_num(s.get("new_item_grace_days"), 0))
    if days is not None and grace > 0 and int(days) < grace:
        if action == "LOWER" or not below_floor:
            return _hold_row(
                r, "hold_new",
                f"новинка: в продаже {int(days)} дн. из {grace} — статистики мало, "
                "цену не двигаем")
        return r

    if action != "LOWER":
        return r

    inflight = int(f.get("inflight") or 0)
    max_age = int(_num(s.get("inflight_max_days"), 0))
    age = f.get("funnel_age_days")
    fresh = max_age <= 0 or age is None or int(age) <= max_age
    if bool(s.get("protect_inflight_orders", True)) and inflight > 0 and fresh:
        return _hold_row(
            r, "hold_inflight",
            f"ждут выкупа {inflight} заказ(ов) — покупатель уже оформил по текущей "
            "цене, снижать не будем")

    why = _demand_hold_reason(r, f, s)
    if why:
        return _hold_row(r, "hold_demand", f"есть спрос ({why}) — цену не снижаем")
    return r


def _no_ratio_reason(f: dict, s: dict) -> str:
    """Почему без unit-экономики и пола товар пропускается (R14, T-81).

    Пишет все входные цифры: были ли продажи, что в каталоге, чего не хватило
    оценке по соседям — чтобы «Причина» объясняла решение без похода в код.
    """
    parts = ["нет unit-экономики: продаж/доходов за окно нет — "
             "безубыток по факту не посчитать"]
    cost = _num(f.get("net_cost"))
    catalog = _num(f.get("net_cost_catalog"))
    if cost > 0:
        parts.append(f"себестоимость {cost:.0f} ₽ есть, но пол по ней выключен "
                     "(«no_econ_floor»)")
    elif catalog <= 0:
        parts.append("в каталоге себестоимость не указана (0 ₽)")
        miss = f.get("cost_miss") or {}
        if miss:
            parts.append(
                "оценка по соседям не удалась: "
                f"группа {miss.get('group')} — {miss.get('group_peers')} тов. "
                f"с себестоимостью (нужно ≥ {miss.get('min_peers')}); "
                f"наименование «{miss.get('name')}» — {miss.get('name_peers')}; "
                f"префикс {miss.get('prefix')} — {miss.get('prefix_peers')}")
            parts.append("заполните себестоимость в каталоге товаров")
        elif not bool(s.get("estimate_missing_cost", True)):
            parts.append("оценка по соседям выключена («Себестоимость по соседям»)")
    return "; ".join(parts)


def _decide(f: dict, s: dict) -> dict:
    price = f["price"]
    cur_disc = f["current_discount"]
    cur_vis = f["current_vis"]
    stock = f["stock"]
    v_proj = f["v_proj"]
    eff = min(cur_vis, f["avg_price"]) if f["avg_price"] > 0 else cur_vis
    # Фактическая цена продажи (есть данные о продаже — avg_price, иначе витрина).
    factual = f["avg_price"] if f["avg_price"] > 0 else eff
    floor = f["floor_price"]
    base = _base_row(f)
    base["eff"] = eff
    # R12/T-46: сила спроса 0..1 (заказы + «в корзине») — масштабирует подъём.
    base["demand_strength"] = _demand_strength(f, s)

    # T-24: включаемые пользователем факторы решения (панель-чекбоксы в UI).
    # Выключенный фактор не участвует в правилах; его данные остаются в колонках.
    use_inv = bool(s.get("use_inventory", True))
    use_sales = bool(s.get("use_sales", True))
    use_orders = bool(s.get("use_orders", True))
    use_margin = bool(s.get("use_margin", True))
    use_repl = bool(s.get("use_replenishable", True))
    use_season = bool(s.get("use_season", True))
    use_reviews = bool(s.get("use_reviews", True))
    use_quality = bool(s.get("use_quality", False))
    use_returns = bool(s.get("use_returns", False))

    # Предпочтение «поднимать, а не опускать» (противовес автоскидкам WB):
    # зона дефицита шире (док_ло выше), зона перезапаса уже (док_хай выше),
    # шаг снижения мягче. «Режим кассы» (cash_flow_bias) сдвигает то же самое в
    # обратную сторону: >0 — срочно нужны деньги, <0 — придержать и поднять.
    bias = _bias_shift(s)
    doc_low = _num(s["doc_low"]) * (1 + bias)
    doc_high = _num(s["doc_high"]) * (1 + bias)
    max_drop = _num(s["max_drop_pct"]) * (1 - bias)
    # Срочность гасит величину шага роста цены (товар «придерживаем»).
    s = _damp_raise_settings(s)
    # Рейтинг по отзывам (ценный товар): ограничивает скидку при LOWER.
    rating_scale = (_rating_discount_scale(f.get("feedback_rating"), s.get("min_rating_reviews", 4.0))
                    if use_reviews else 1.0)
    # Ценность (value) относительно себестоимости: тоже тормозит LOWER.
    value_scale = _value_discount_scale(f.get("value"), f.get("net_cost"), s)
    # Оба фактора «ценного товара» объединяются в один множитель снижения.
    item_scale = rating_scale * value_scale
    overprice = _overprice_pressure(f, s, rating_scale, value_scale)

    if use_inv and stock is None:
        base.update(action="SKIP", status="skipped_no_stock",
                    reason="нет данных об остатках (вытяните WB Остатки)")
        return base
    if use_inv and stock <= 0:
        floor_val = _num(f.get("floor_price")) or _num(floor)
        price_val = f["price"]
        cur_disc = f["current_discount"]
        cur_vis = f["current_vis"]
        if use_margin and floor_val > 0 and price_val > 0 and cur_vis < floor_val:
            floor_disc = max(0.0, (1 - floor_val / price_val) * 100)
            target_disc = max(0.0, min(cur_disc / 2.0, floor_disc))
            if cur_disc - target_disc >= _num(s["min_delta_pp"]):
                target_vis = price_val * (1 - target_disc / 100)
                base.update(
                    action="RAISE", status="suggested",
                    reason=(f"распродан (остаток 0), но витрина {cur_vis:.0f} ₽ ниже пола "
                            f"{floor_val:.0f} ₽ — режем скидку вдвое "
                            f"({cur_disc:.0f}%→{target_disc:.0f}%)"),
                    target_discount=round(_clamp(target_disc, 0, 100), 1),
                    target_vis=round(target_vis, 2),
                    margin_pct_at_target=_margin_pct(target_vis, f),
                )
                return base
        base.update(action="HOLD", status="hold", reason="распродан (остаток 0)")
        return base

    if use_margin:
        if f["comm_rate"] is None or floor is None:
            # R14: unit-экономики нет (нет продаж/доходов за окно), но остаток
            # есть. T-82: пол уже посчитан по средним связки (кабинетная
            # комиссия/логистика/хранение/услуги) — сюда попадаем только при
            # выключенном no_econ_floor или без единой цифры расходов. Старый
            # фолбэк «себестоимость × (1 + маржа)» убран: он не учитывал
            # комиссию, логистику и услуги и давал заведомо убыточный пол.
            base.update(action="SKIP", status="skipped_no_ratio",
                        reason=_no_ratio_reason(f, s))
            return base
        max_disc_item = min(_num(s["max_discount_pct"]), (1 - floor / price) * 100 if price > 0 else 0)
    else:
        # без поля безубыточности ниже опускаться нельзя лишь до потолка max_discount_pct
        max_disc_item = _num(s["max_discount_pct"])
    base["max_discount_item"] = round(max_disc_item, 1)
    # T-78: пол безубыточности теперь виден в строке. Раньше floor_price
    # оставался None, потому что _base_row() собирается ДО расчёта пола по
    # unit-экономике/cost_floor — в таблице нельзя было понять, где пол.
    if _num(floor) > 0:
        base["floor_price"] = round(_num(floor), 2)
        # T-81: откуда пол (unit-экономика / каталог / оценка соседей) — в UI и причине.
        base["floor_source"] = f.get("floor_source")
    # T-78 (R4): потолок скидки для мёртвого запаса. Общий max_discount_pct
    # считается от базовой цены; у товара с автоскидкой WB витринная скидка уже
    # выше него, и потолок запрещал снижение. Для мёртвых берём более щедрый
    # потолок (dead_max_discount_pct), но никогда ниже пола: скидка до пола —
    # это (1 − floor/price)×100. Если пол неизвестен или выше цены — расширять
    # нечем (снижать всё равно нельзя, пол блокирует), остаёмся на общем потолке.
    floor_val = _num(floor)
    if price > 0 and floor_val > 0:
        floor_disc = max((1 - floor_val / price) * 100, 0.0)
        dead_cap = max(max_disc_item, min(_num(s["dead_max_discount_pct"]), floor_disc))
    else:
        dead_cap = max_disc_item
    base["dead_max_discount_item"] = round(dead_cap, 1)

    doc = stock / v_proj if v_proj > 0 and stock is not None else float("inf")
    base["doc"] = round(doc, 1) if doc != float("inf") else None
    conv = (f["orders"] / f["views"] * 100) if f["views"] > 0 else 0.0
    base["conv_pct"] = round(conv, 2)
    backlog = max(f["adds"] - f["orders"], 0)
    base["backlog"] = backlog

    # T-95: годовая доходность капитала (прибыль/шт × оборот в год) / полная себестоимость.
    # Ориентир: банковский депозит ~20% годовых.
    full_cost = _full_unit_cost(f, vis=cur_vis)
    if full_cost and full_cost > 0:
        profit_per_one = _num(f.get("margin_per_one"))
        if profit_per_one == 0 and _num(f.get("v_proj")) > 0:
            profit_per_one = (cur_vis * (1 - _num(f.get("comm_rate")))
                              - _num(f.get("logistics_unit")) - _num(f.get("storage_unit"))
                              - _num(f.get("other_unit")) - _num(f.get("net_cost")))
        annual_profit = profit_per_one * max(0.0, _num(f.get("v_proj"))) * 365.0
        annual_yield = round(annual_profit / full_cost * 100.0, 1)
        base["full_unit_cost"] = round(full_cost, 2)
        base["annual_yield_pct"] = annual_yield
        base["unprofitable_annual"] = annual_yield < _num(s.get("deposit_annual_pct"), 20.0)

    # R3: пена возвратов/отмен (фактор «Возвраты/отмены», по умолчанию выкл.)
    if use_returns and f["returns_ratio"] > _num(s["return_penalty"]):
        base.update(action="SKIP", status="skipped_returns",
                    reason=f"высокая доля возвратов/отмен ({f['returns_ratio']:.0%}) — спрос мыльный, не трогаем")
        return base

    hot_backlog = use_orders and f["adds"] > 0 and f["adds"] >= _num(s["hot_backlog_factor"]) * max(f["orders"], 0)

    # R9: много в корзинах, но не покупают (фактор «Заказы и конверсия»)
    if use_orders and hot_backlog and conv < _num(s["low_conv_pct"]):
        base.update(action="SKIP", status="skipped_carts",
                    reason="много в корзинах, но конверсия низкая — цена тормозит сделку, решить вне автопилота")
        return base

    hot_demand = use_orders and (conv >= _num(s["hot_conv_pct"]) or hot_backlog)
    # докупаемость участвует, только пока включён фактор
    repl = use_repl and f["replenishable"]

    # R4: мёртвый запас (фактор «Продажи»)
    if use_sales and v_proj <= 0:
        dead_days = _effective_dead_stock_days(f, s)
        base["dead_stock_days"] = round(dead_days, 1)
        if f["last_sale_days_ago"] >= dead_days:
            if item_scale <= 0.01 and not overprice:
                return _mandatory_step(
                    base, f, s, "LOWER",
                    _valued_item_reason(f, rating_scale, value_scale),
                    max_disc_item=dead_cap)
            # T-78: цель — от ТЕКУЩЕЙ витрины (прогрессивное снижение). Раньше
            # считали от eff (фактической цены прошлых продаж): дойдя до неё,
            # мёртвый товар двигался дальше только по 1 п.п. за проход, а если
            # витринная скидка уже была выше общего потолка — цель оказывалась
            # ВЫШЕ текущей цены и шаг разворачивался в RAISE. Теперь снижаем на
            # max_drop_pct за проход до пола или до потолка мёртвых; min(cur_vis)
            # стоит последним, чтобы потолок не мог поднять цену.
            target_vis = max(_num(floor),
                             cur_vis * (1 - max_drop * item_scale / 100),
                             price * (1 - dead_cap / 100))
            target_vis = min(target_vis, cur_vis)
            new_disc = (1 - target_vis / price) * 100 if price > 0 else cur_disc
            base["dead_stock"] = True
            reason = (f"мёртвый запас: продаж нет {f['last_sale_days_ago']} дн. "
                      f"(порог {dead_days:.0f} дн. для цены {price:.0f} ₽), "
                      f"остаток {stock} шт")
            if overprice:
                reason += (f" · T-95: цена {overprice['ratio']:.1f}× полной себестоимости "
                           f"(закупка+комиссия+логистика+хранение+удержания) при слабом спросе, "
                           f"цель маржа ≥{overprice['target_margin_pct']:.0f}%")
            if floor_val > cur_vis + 1e-9:
                # пол выше витрины: снижать некуда (уже торгуем в убыток) —
                # обязательный шаг развернётся в RAISE, объясняем это в причине
                reason += (f" · пол {floor_val:.0f} ₽ выше витрины "
                           f"{cur_vis:.0f} ₽ — снижать нельзя, поднимаем цену "
                           "до безубыточности")
            elif cur_disc > max_disc_item + 1e-9 and dead_cap > max_disc_item + 1e-9:
                reason += (f" · скидка {cur_disc:.0f}% уже выше общего потолка "
                           f"{max_disc_item:.0f}% — снижаем до потолка мёртвых "
                           f"{dead_cap:.0f}%")
            if new_disc - cur_disc >= _num(s["min_delta_pp"]):
                base.update(action="LOWER", status="suggested",
                            reason=reason,
                            target_discount=round(_clamp(new_disc, 0, 100), 1),
                            target_vis=round(target_vis, 2),
                            margin_pct_at_target=_margin_pct(target_vis, f))
                return base
            else:
                return _mandatory_step(base, f, s, "LOWER", reason,
                                       max_disc_item=dead_cap)
        return _mandatory_step(
            base, f, s, "LOWER",
            f"продаж нет ({f['last_sale_days_ago']} дн. < порог {dead_days:.0f} дн.)")

    if not use_sales:
        if stock is None or stock <= 0:
            base.update(action="HOLD", status="hold",
                        reason="продажи не влияют (фактор выключен) — нет сигнала для изменения цены")
        else:
            return _mandatory_step(
                base, f, s,
                "LOWER" if doc >= _num(s["target_doc"]) else "RAISE",
                "продажи не влияют (фактор выключен)")
        return base
    if not use_inv:
        if stock is None or stock <= 0:
            base.update(action="HOLD", status="hold",
                        reason="остаток не влияет (фактор выключен) — нет сигнала для изменения цены")
        else:
            return _mandatory_step(
                base, f, s,
                "LOWER" if doc >= _num(s["target_doc"]) else "RAISE",
                "остаток не влияет (фактор выключен)")
        return base

    # R12: подтверждённый спрос поднимает цену вопреки зоне DOC (в норме и
    # перезапасе), пока DOC не выше demand_raise_max_doc. Обходим «половинный
    # кап» (_half_discount_guard), иначе рост цены почти незаметен. В дефиците
    # (doc < doc_low) работает нижестоящая логика с качественными гейтами T-14.
    if (use_orders and bool(s.get("demand_raise", True)) and price > 0
            and doc >= doc_low):
        demand_reason = _demand_hot(f, s, doc)
        if demand_reason:
            # T-46: подъём растёт с силой спроса — от demand_raise_pct (спрос
            # едва подтверждён) до demand_raise_pct_max (очень сильный спрос).
            base_raise = _num(s.get("demand_raise_pct"), 15.0)
            cap = _num(s.get("demand_raise_pct_max"), base_raise)
            strength = _num(base.get("demand_strength"))
            raise_pct = base_raise + max(0.0, cap - base_raise) * strength
            target_vis = min(price, cur_vis * (1 + raise_pct / 100))
            new_disc = (1 - target_vis / price) * 100
            if cur_disc - new_disc >= _num(s["min_delta_pp"]):
                base.update(action="RAISE", status="suggested",
                            reason=f"устойчивый спрос ({demand_reason}) — поднимаем цену "
                                   f"на {raise_pct:.0f}% (сила спроса {strength:.2f})",
                            target_discount=round(_clamp(new_disc, 0, 100), 1),
                            target_vis=round(price * (1 - new_disc / 100), 2),
                            margin_pct_at_target=_margin_pct(price * (1 - new_disc / 100), f))
                return base

    if doc < doc_low:
        if hot_demand:
            gate = _raise_quality_gate(f, s) if use_quality else None
            if gate:
                base.update(action="SKIP", status="skipped_quality", reason=gate)
                return base
            boost = _raise_boost(f, s) if use_quality else 1.0
            raise_pct = (_num(s["raise_pct_replenishable"]) if repl else _num(s["max_raise_pct"])) * boost
            target_vis = min(price, cur_vis * (1 + raise_pct / 100))
            new_disc = (1 - target_vis / price) * 100 if price > 0 else cur_disc
            new_disc = _half_discount_guard(cur_disc, new_disc, factual, _num(f["net_cost"]))
            target_vis = price * (1 - new_disc / 100) if price > 0 else target_vis
            if cur_disc - new_disc >= _num(s["min_delta_pp"]):
                base.update(action="RAISE", status="suggested",
                            reason=f"дефицит (DOC={doc:.0f} дн.) и горячий спрос "
                                   f"(conv={conv:.1f}% / в корзинах {backlog})"
                                   + (" · сильные сигналы" if boost > 1 else ""),
                            target_discount=round(_clamp(new_disc, 0, 100), 1),
                            target_vis=round(target_vis, 2),
                            margin_pct_at_target=_margin_pct(target_vis, f))
            else:
                return _mandatory_step(
                    base, f, s, "RAISE", f"дефицит (DOC={doc:.0f} дн.) и горячий спрос")
            return base
        if not repl:
            gate = _raise_quality_gate(f, s) if use_quality else None
            if gate:
                base.update(action="SKIP", status="skipped_quality", reason=gate)
                return base
            boost = _raise_boost(f, s) if use_quality else 1.0
            target_vis = min(price, cur_vis * (1 + _num(s["max_raise_pct"]) * boost / 100))
            new_disc = (1 - target_vis / price) * 100 if price > 0 else cur_disc
            new_disc = _half_discount_guard(cur_disc, new_disc, factual, _num(f["net_cost"]))
            target_vis = price * (1 - new_disc / 100) if price > 0 else target_vis
            if cur_disc - new_disc >= _num(s["min_delta_pp"]):
                base.update(action="RAISE", status="suggested",
                            reason=f"дефицит (DOC={doc:.0f} дн.), товар не докупается — последние единицы"
                                   + (" · сильные сигналы" if boost > 1 else ""),
                            target_discount=round(_clamp(new_disc, 0, 100), 1),
                            target_vis=round(target_vis, 2),
                            margin_pct_at_target=_margin_pct(target_vis, f))
            else:
                return _mandatory_step(
                    base, f, s, "RAISE", f"дефицит (DOC={doc:.0f} дн.), товар не докупается")
            return base
        return _mandatory_step(
            base, f, s, "RAISE", f"дефицит (DOC={doc:.0f} дн., товар докупаемый) — темп важнее")

    if doc >= doc_high:
        if item_scale <= 0.01 and not overprice:
            return _mandatory_step(
                base, f, s, "LOWER",
                _valued_item_reason(f, rating_scale, value_scale))
        if overprice:
            op_target = _target_vis_for_margin(f, overprice["target_margin_pct"])
            if op_target is not None and op_target > 0:
                target_vis = max(_num(floor), min(cur_vis, op_target),
                                 price * (1 - max_disc_item / 100))
                target_vis = min(target_vis, cur_vis)
                new_disc = (1 - target_vis / price) * 100 if price > 0 else cur_disc
                if new_disc - cur_disc >= _num(s["min_delta_pp"]):
                    base.update(action="LOWER", status="suggested",
                                reason=f"перезапас (DOC={doc:.0f} дн.) · T-95: цена "
                                       f"{overprice['ratio']:.1f}× полной себестоимости при слабом спросе, "
                                       f"цель маржа ≥{overprice['target_margin_pct']:.0f}%",
                                target_discount=round(_clamp(new_disc, 0, 100), 1),
                                target_vis=round(target_vis, 2),
                                margin_pct_at_target=_margin_pct(target_vis, f))
                    return base
        k = 0.5
        if use_orders and conv < 1.0:
            k *= 0.8
        if use_season:
            if f["trend"] < 1.0:
                k *= 0.8
            elif f["trend"] > 1.0:
                k *= 1.2
        k = _clamp(k, 0.2, 1.2)
        factor = max(1 - max_drop * item_scale / 100, (_num(s["target_doc"]) / doc) ** k)
        target_vis = max(_num(floor), eff * factor, price * (1 - max_disc_item / 100))
        target_vis = min(target_vis, cur_vis)
        new_disc = (1 - target_vis / price) * 100 if price > 0 else cur_disc
        if new_disc - cur_disc >= _num(s["min_delta_pp"]):
            trend_note = ""
            if use_season and bool(s["season_adj"]) and f["trend"] != 1.0:
                trend_note = " · тренд " + ("растёт ↓" if f["trend"] > 1 else "падает ↑")
            base.update(action="LOWER", status="suggested",
                        reason=f"перезапас (DOC={doc:.0f} дн.), целевые {_num(s['target_doc']):.0f} дн." + trend_note,
                        target_discount=round(_clamp(new_disc, 0, 100), 1),
                        target_vis=round(target_vis, 2),
                        margin_pct_at_target=_margin_pct(target_vis, f))
        else:
            return _mandatory_step(
                base, f, s, "LOWER",
                f"перезапас (DOC={doc:.0f} дн.), целевые {_num(s['target_doc']):.0f} дн.")
        return base

    return _mandatory_step(
        base, f, s,
        "LOWER" if doc >= _num(s["target_doc"]) else "RAISE",
        f"нормальные остатки (DOC={doc:.0f} дн.), целевые {_num(s['target_doc']):.0f} дн.")


# ----------------------------------------------------------------------
# «Старая версия» коррекции скидки — порт finance/price_module.discount().
# Режим НЕ рекомендуется: эвристика на взвешенных k-коэффициентах вместо
# правил R1-R10, переносится для сравнения результатов. Общие стражи этого
# автопилота (пол безубыточности floor_price, кламп 0..100, потолок
# max_discount_pct) действуют и здесь, чтобы Apply не увёл витринную цену
# ниже точки убытка.

DEFAULT_NET_COST = 500.0
DEFAULT_PURE_VALUE = DEFAULT_NET_COST * 1.2  # 600


def _legacy_k_is_sell(pure_sells_qt: float, net_cost: float, pure_value: float) -> float:
    """price_module.k_is_sell: чем больше чистых продаж — тем больше скидка.

    Пороги масштабируются на k_net_cost = sqrt(550 / ((pure_value + net_cost) / 2)).
    """
    if not net_cost:
        net_cost = DEFAULT_NET_COST
    if not pure_value:
        pure_value = DEFAULT_PURE_VALUE
    k_nc = (((DEFAULT_NET_COST + DEFAULT_PURE_VALUE) * 0.5) / ((pure_value + net_cost) * 0.5)) ** 0.5
    if pure_sells_qt > 50 * k_nc:
        return 0.60
    if pure_sells_qt > 20 * k_nc:
        return 0.70
    if pure_sells_qt > 10 * k_nc:
        return 0.80
    if pure_sells_qt > 5 * k_nc:
        return 0.85
    if pure_sells_qt > 3 * k_nc:
        return 0.90
    if pure_sells_qt > 2 * k_nc:
        return 0.95
    if pure_sells_qt > 1 * k_nc:
        return 0.98
    if pure_sells_qt >= 1:
        return 0.99
    return 1.01


def _legacy_k_cost(cost: float, price_disc: float, k_norma_revenue: float) -> float:
    """price_module.k_cost: лестница по отношению скидочной цены к затратам.

    k = sqrt(DEFAULT_NET_COST / cost), снизу клампится в 1 (как в старой
    системе): у цены у самой себестоимости k < 1 — модель поднимает цену
    (защита от убытка); у дорогого товара k = 1 и скидка растёт.
    """
    if not cost:
        cost = DEFAULT_NET_COST
    k = (DEFAULT_NET_COST / cost) ** 0.5
    if k < 1:
        k = 1
    if price_disc <= cost / 4:
        return 0.50
    if price_disc <= cost / 2:
        return 0.60
    if price_disc <= cost:
        return 0.70
    if price_disc <= cost * k:
        return 0.80
    if price_disc <= cost * ((0.50 * k_norma_revenue) * k):
        return 0.85
    if price_disc <= cost * ((0.60 * k_norma_revenue) * k):
        return 0.89
    if price_disc <= cost * ((0.70 * k_norma_revenue) * k):
        return 0.91
    if price_disc <= cost * ((0.80 * k_norma_revenue) * k):
        return 0.93
    if price_disc <= cost * ((0.90 * k_norma_revenue) * k):
        return 0.95
    if price_disc <= cost * ((0.92 * k_norma_revenue) * k):
        return 0.97
    if price_disc <= cost * ((0.96 * k_norma_revenue) * k):
        return 0.98
    if price_disc <= cost * ((0.97 * k_norma_revenue) * k):
        return 0.985
    if price_disc <= cost * ((0.98 * k_norma_revenue) * k):
        return 0.99
    if price_disc <= cost * ((0.99 * k_norma_revenue) * k):
        return 0.995
    if price_disc >= cost * ((5 * k_norma_revenue) * k):
        return 1.20
    if price_disc >= cost * ((2.5 * k_norma_revenue) * k):
        return 1.10
    if price_disc >= cost * ((2 * k_norma_revenue) * k):
        return 1.06
    if price_disc >= cost * ((1.5 * k_norma_revenue) * k):
        return 1.05
    if price_disc >= cost * ((1.25 * k_norma_revenue) * k):
        return 1.04
    if price_disc >= cost * ((1.15 * k_norma_revenue) * k):
        return 1.03
    if price_disc >= cost * ((1.1 * k_norma_revenue) * k):
        return 1.02
    if price_disc > cost * ((1.05 * k_norma_revenue) * k):
        return 1.01
    if price_disc > cost * ((k_norma_revenue) * k):
        return 1.0
    return 1.0


def _legacy_k_qt_full(qt: float, volume: float = 1.0) -> float:
    """price_module.k_qt_full: объём остатка шт × объём единицы.

    В новой системе объём единицы отсутствует — proxy volume = 1 (фактически
    отрабатывает «объём остатка в штуках»).
    """
    k_volume = 2.0
    v_all = qt * volume
    if v_all < 1:
        return 0.96
    if v_all < 1 * k_volume:
        return 0.95
    if v_all <= 1 * k_volume:
        return 0.96
    if v_all <= 2 * k_volume:
        return 0.97
    if v_all <= 3 * k_volume:
        return 0.98
    if v_all <= 5 * k_volume:
        return 0.99
    if v_all <= 10 * k_volume:
        return 1.0
    if 10 * k_volume < v_all <= 20 * k_volume:
        return 1.01
    if 20 * k_volume < v_all <= 50 * k_volume:
        return 1.03
    if 50 * k_volume < v_all <= 70 * k_volume:
        return 1.06
    if 70 * k_volume < v_all <= 100 * k_volume:
        return 1.09
    if v_all > 100 * k_volume:
        return 1.12
    return 1.0


def _legacy_k_logistic(log_rub: float, net_cost: float) -> float:
    """price_module.k_logistic (ветка to_rub == 0 — раздельной логистики продажи нет).

    Высокая логистика/шт — повод поднять цену (защита от «покатушек»).
    """
    if not log_rub:
        return 1.0
    if not net_cost:
        net_cost = DEFAULT_NET_COST
    if log_rub >= net_cost * 2:
        return 0.90
    if log_rub >= net_cost:
        return 0.95
    if log_rub >= net_cost / 2:
        return 0.97
    if log_rub >= net_cost / 4:
        return 0.98
    return 1.0


def _decide_legacy(f: dict, s: dict, k_norma_revenue: Optional[float] = None) -> dict:
    """«Старая версия» корректировки скидки (порт finance price_module.discount()).

    Режим НЕ рекомендуется: работает по взвешенным k-коэффициентам старой
    системы (k_is_sell×2, k_logistic×1, k_net_cost×3, k_pure_value×1,
    k_qt_full×1) вместо правил R1-R10. Выход тот же контракт (action/status/
    target_discount/target_vis/reason), что и у новой версии, поэтому Apply,
    кулдаун и журнал меняться не должны.
    """
    base = _base_row(f)

    price = _num(f["price"])
    cur_disc = _num(f["current_discount"])
    cur_vis = _num(f["current_vis"])
    net_cost = _num(f.get("net_cost"))
    if net_cost <= 0:
        net_cost = DEFAULT_NET_COST
    pure_value = net_cost * 1.2
    price_disc = cur_vis  # старая система брала скидочную цену из отчёта WB
    pure_sells_qt = _num(f.get("sells_net"))
    cover = max(int(_num(f.get("cover_days"), 0)), 1)
    smooth_days = (cover / 7.0) ** 0.25
    if k_norma_revenue is None:
        k_norma_revenue = 3.0

    k_is_sell = _legacy_k_is_sell(pure_sells_qt, net_cost, pure_value)
    k_logistic = _legacy_k_logistic(_num(f.get("logistics_unit")), net_cost)
    k_net_cost = _legacy_k_cost(net_cost, price_disc, k_norma_revenue)
    k_pure_value = _legacy_k_cost(pure_value, price_disc, k_norma_revenue)
    stock = f.get("stock")
    k_qt_full = _legacy_k_qt_full(_num(stock)) if stock is not None else 1.0

    k_discount = (k_is_sell * 2 + k_logistic * 1 + k_net_cost * 3
                  + k_pure_value * 1 + k_qt_full * 1) / 8.0

    # n_discount(price_disc, k_discount, price, k_delta=1)
    if price > 0:
        raw = (1 - price_disc / (price * k_discount ** 1)) * 100
        if raw < 0:
            raw = 0.0
    else:
        raw = 0.0
    default_changing = cur_disc / 4.0 if cur_disc > 0 else 0.0
    n_discount = raw
    if n_discount <= 0:
        n_discount = default_changing
    n_delta = round((cur_disc - n_discount) / smooth_days, 2)
    n_discount = round(cur_disc - n_delta, 2)
    if n_discount <= 0:
        n_discount = 0.0
    # reset_if_null: остаток распродан — скидку почти снимаем (цена восстанавливается).
    if stock is not None and stock <= 0:
        n_discount = default_changing

    target_discount = _clamp(n_discount, 0.0, _num(s["max_discount_pct"], 100.0))
    target_vis = price * (1 - target_discount / 100) if price > 0 else 0.0

    # Общий страж: пол безубыточности (всегда).
    if target_vis and price > 0:
        lo = _num(f.get("floor_price"))
        if lo and cur_vis > lo:
            target_vis = max(target_vis, lo)
            target_discount = (1 - target_vis / price) * 100
    target_discount = _clamp(target_discount, 0.0, 100.0)
    if price > 0:
        target_vis = price * (1 - target_discount / 100)
    else:
        target_vis = 0.0

    v_proj = _num(f["v_proj"])
    if v_proj > 0 and stock is not None:
        base["doc"] = round(stock / v_proj, 1)
    base["conv_pct"] = round((f["orders"] / f["views"] * 100), 2) if f["views"] > 0 else 0.0
    base["backlog"] = max(f["adds"] - f["orders"], 0)
    base["eff"] = min(cur_vis, f["avg_price"]) if f["avg_price"] > 0 else cur_vis
    base["max_discount_item"] = round(min(_num(s["max_discount_pct"]), 100.0), 1)

    if target_discount < cur_disc - 1e-9:
        action, status = "RAISE", "suggested"
    elif target_discount > cur_disc + 1e-9:
        action, status = "LOWER", "suggested"
    else:
        base.update(action="HOLD", status="hold",
                    reason=f"старая модель: без изменений (k={k_discount:.3f})")
        return base
    base.update(
        action=action, status=status,
        reason=(f"старая модель коррекции скидки (k={k_discount:.3f}, "
                f"k_is_sell={k_is_sell:.2f}, k_logistic={k_logistic:.2f}, "
                f"k_net_cost={k_net_cost:.2f}, k_pure_value={k_pure_value:.2f}, "
                f"k_qt_full={k_qt_full:.2f}, n_disc={n_discount:.1f}%, "
                f"сглаживание {smooth_days:.2f} дн)"),
        target_discount=round(target_discount, 1),
        target_vis=round(target_vis, 2),
        margin_pct_at_target=_margin_pct(target_vis, f),
    )
    return base


def soften_lower(rows: list, s: dict) -> int:
    """R18: снижение цены — в lower_soften раз мягче; повышения не трогаем.

    Дельта LOWER (target_discount − current_discount) делится на lower_soften,
    но никогда не ужимается ниже min_delta_pp: минимальный шаг (правило
    «коррекция обязательна») и защита от флапа остаются как есть. Вызывается
    после решений, ДО акций (чтобы добор участия шёл поверх смягчённой скидки)
    и до влияния главной связки. Возвращает число смягчённых строк.

    T-78: мёртвый запас (R4) не смягчаем. Его шаг — max_drop_pct за проход
    (≈12.75%), и смягчение ÷4 превращало его в 1.15 п.п.: до потолка мёртвых
    пришлось бы ползти месяцами, а товар не продаётся годами.
    """
    soften = _num(s.get("lower_soften"), 1.0)
    if soften <= 1.0:
        return 0
    min_delta = _num(s.get("min_delta_pp"), 1.0)
    n = 0
    for r in rows:
        if r.get("action") != "LOWER":
            continue
        if r.get("dead_stock"):
            continue  # T-78: шаг мёртвого запаса не смягчаем
        price = _num(r.get("price"))
        cur = _num(r.get("current_discount"))
        tgt = _num(r.get("target_discount"))
        if price <= 0 or tgt - cur <= min_delta + 1e-9:
            continue  # минимальный шаг не смягчаем
        new_disc = max(cur + (tgt - cur) / soften, cur + min_delta)
        new_disc = _clamp(new_disc, 0, 100)
        if abs(new_disc - tgt) < 1e-9:
            continue
        new_vis = price * (1 - new_disc / 100)
        r["target_discount"] = round(new_disc, 1)
        r["target_vis"] = round(new_vis, 2)
        r["delta_discount"] = round(new_disc - cur, 1)
        r["margin_pct_at_target"] = _margin_pct(new_vis, r)
        n += 1
    return n


def _margin_pct(target_vis: float, f: dict) -> Optional[float]:
    """Ожидаемая маржа при целевой витринной цене, % от цены."""
    if f["comm_rate"] is None or target_vis <= 0:
        return None
    unit = (target_vis * (1 - f["comm_rate"])
            - f["logistics_unit"] - f["storage_unit"] - f["other_unit"] - f["net_cost"])
    return round(unit / target_vis * 100, 1)


def _full_unit_cost(f: dict, vis: Optional[float] = None) -> Optional[float]:
    """T-95: полная себестоимость единицы = себестоимость + все расходы МП.

    Включает: net_cost (закупка/себестоимость каталога), логистика, хранение,
    прочие удержания/штрафы (other_unit), комиссия МП от цены продажи.
    Если vis не задан, берётся current_vis/target_vis/price.
    """
    comm = f.get("comm_rate")
    if comm is None:
        return None
    if vis is None:
        vis = _num(f.get("current_vis")) or _num(f.get("target_vis")) or _num(f.get("price"))
    vis = _num(vis)
    fixed = (_num(f.get("net_cost"))
             + _num(f.get("logistics_unit"))
             + _num(f.get("storage_unit"))
             + _num(f.get("other_unit")))
    total = fixed + vis * _num(comm)
    return total if total > 0 else None


def _target_vis_for_margin(f: dict, target_margin_pct: float) -> Optional[float]:
    """Витринная цена, дающая целевую маржу %, или None если недостижима."""
    comm = f.get("comm_rate")
    if comm is None:
        return None
    denom = (1 - _num(comm) - _num(target_margin_pct) / 100.0)
    if denom <= 0.01:
        return None
    costs = (_num(f.get("logistics_unit"))
             + _num(f.get("storage_unit"))
             + _num(f.get("other_unit"))
             + _num(f.get("net_cost")))
    vis = costs / denom
    return vis if vis > 0 else None


def _recent_applied(db: Session, cooldown_days: int,
                    today: Optional[date] = None) -> set:
    """Статьи, которые менялись в последние cooldown_days (журнал status=applied).

    RAISE/LOWER/HALVE — те же действия, что участвуют в кулдауне при применении.
    MIN (минимальные цены) не блокирует следующие шаги автопилота (T-33).
    """
    today = today or date.today()
    cooldown_from = today - timedelta(days=int(cooldown_days))
    return set(db.scalars(
        select(models.PriceChange.article).where(
            models.PriceChange.status == "applied",
            models.PriceChange.action.in_(("RAISE", "LOWER", "HALVE")),
            models.PriceChange.applied_at >= cooldown_from,
        )
    ).all())


def mark_cooldown(rows: list, applied_past: set, cooldown_days: int) -> int:
    """Помечает строки, которые «Применить» всё равно пропустит по кулдауну.

    Кулдаун раньше проверялся только на применении: таблица показывала
    «решений: 89», а нажатие «Применить в WB» отправляло 0 строк — все статьи
    уже менялись в последние cooldown_days (T-64). Теперь статус и причина
    видны сразу в таблице, а счётчик решений их не учитывает.

    HALVE (деление скидки у мёртвых) в кулдауне не тонет — как в _pushed_items.
    """
    n = 0
    days = int(_num(cooldown_days, PRICING_DEFAULTS["cooldown_days"]))
    for r in rows:
        if r.get("status") != "suggested":
            continue
        if r.get("action") not in ("RAISE", "LOWER"):
            continue
        if r.get("article") in applied_past:
            r["status"] = "skipped_cooldown"
            r["reason"] = (r.get("reason") or "") + (
                f" — кулдаун {days} дн. после предыдущего изменения")
            n += 1
    return n


def _nothing_applied_note(rows: list, s: dict) -> str:
    """Текст «ничего не применено» с причиной: кулдаун / hold-skip (T-64)."""
    days = int(_num(s.get("cooldown_days"), PRICING_DEFAULTS["cooldown_days"]))
    cd = sum(1 for r in rows if r.get("status") == "skipped_cooldown")
    if cd:
        return (f"Ничего не применено: {cd} строк в кулдауне {days} дн. "
                "(повторное изменение цены — после его окончания; кулдаун "
                "настраивается в параметрах автопилота).")
    return "Ничего не применено: среди строк нет изменений (hold/skip или в кулдауне)."


def _pushed_items(rows: list, s: dict, applied_past: set) -> list:
    items = []
    for r in rows:
        if r["action"] not in ("RAISE", "LOWER", "HALVE"):
            continue
        # HALVE (мёртвые товары) не тонет в кулдауне: делим скидку на каждом
        # прогоне «Применить», пока есть шаг.
        if r["action"] != "HALVE" and r["article"] in applied_past:
            # recommendations() уже мог пометить строку — не дублируем причину.
            if r.get("status") != "skipped_cooldown":
                r["status"] = "skipped_cooldown"
                r["reason"] = (r.get("reason") or "") + (
                    f" — кулдаун {int(s['cooldown_days'])} дн. "
                    "после предыдущего изменения")
            continue
        try:
            nm = int(r["nm_id"])
        except (ValueError, TypeError):
            nm = r["nm_id"]
        if not isinstance(nm, int) or nm <= 0:
            # upload/task требует числовой nmID: без WB-карты из задачи исключаем
            r["status"] = "skipped_no_nm"
            r["reason"] += " — нет nm-карты WB, в задачу изменения цен не включён"
            continue
        # upload/task принимает только целые price и discount (0..99): иначе 400.
        items.append({
            "nmID": nm,
            "price": max(100, int(float(r["price"] or 0))),
            "discount": max(0, min(99, int(float(r["target_discount"] or 0)))),
        })
    return items


def _record(db: Session, rows: list, applied_at: Optional[datetime], error: Optional[str] = None):
    for r in rows:
        is_applied = (r["action"] in ("RAISE", "LOWER", "HALVE", "MIN")
                      and r.get("status") == "applied"
                      and error is None)
        db.add(models.PriceChange(
            article=r["article"], name=str(r.get("name") or ""),
            nm_id=str(r.get("nm_id") or ""),
            marketplace="wb",
            calculated_at=datetime.now(), applied_at=applied_at if is_applied else None,
            before_price=_wb_vis(r.get("price"), r.get("current_discount")),
            after_price=(_wb_vis(r.get("price"), r.get("target_discount"))
                         if is_applied else None),
            before_discount=float(r.get("current_discount") or 0),
            after_discount=float(r.get("target_discount")) if is_applied else None,
            action=r.get("action") or "",
            status=(r.get("status") or "") if not error else "error",
            reason=str(error)[:500] if error else (r.get("reason", "") or "")[:500],
        ))
    db.commit()


def _wb_vis(price, discount) -> float:
    """Витринная цена WB = базовая × (1 − скидка%). Базовая цена не меняется."""
    base = _num(price)
    if base <= 0:
        return 0.0
    return round(base * (1 - _num(discount) / 100.0), 2)


def apply_recommendations(
    db: Session,
    settings=None,
    prices_df: Optional[pd.DataFrame] = None,
    provider=None,
    today: Optional[date] = None,
    main_map: Optional[dict] = None,
) -> dict:
    """Расчёт + применение скидок через WbProvider.update_prices + журнал PriceChange."""
    s = merge_settings(settings)
    # Мёртвые товары скрыты от UI, но применение обязано их обработать
    # (HALVE — шаг «скидка ÷2» идёт каждый прогон).
    rec_settings = merge_settings(s)
    rec_settings["show_zero"] = True
    rec = recommendations(db, rec_settings, prices_df=prices_df, provider=provider,
                          today=today, main_map=main_map)
    rows = rec["rows"]
    today = today or date.today()

    # Кулдаун — только по изменениям скидки (RAISE/LOWER/HALVE). MIN (минимальные
    # цены, T-33) не должен блокировать последующие шаги автопилота.
    applied_past = _recent_applied(db, int(s["cooldown_days"]), today)

    items = _pushed_items(rows, s, applied_past)
    now = datetime.now()
    prov = provider or _cab_provider(db)

    if not items:
        _record(db, rows, applied_at=now)
        return {"applied": [], "rows": rows, "pushed": 0,
                "note": _nothing_applied_note(rows, s)}

    try:
        result = prov.update_prices(items)
    except Exception as exc:  # noqa: BLE001
        _record(db, rows, applied_at=now, error=str(exc))
        raise

    for r in rows:
        if r["action"] in ("RAISE", "LOWER", "HALVE") and r["status"] == "suggested":
            r["status"] = "applied"

    _record(db, rows, applied_at=now)
    applied_ids = [r["article"] for r in rows if r["status"] == "applied"]
    note = f"Применено изменений: {len(applied_ids)}."
    n_halve = sum(1 for r in rows
                  if r["action"] == "HALVE" and r["status"] == "applied")
    if n_halve:
        note += f" Из них деление скидки пополам у мёртвых: {n_halve}."
    return {"applied": applied_ids, "rows": rows, "pushed": len(items),
            "task_id": result.get("task_id") if isinstance(result, dict) else None,
            "note": note}


def apply_rows(
    db: Session,
    rows: list,
    settings=None,
    provider=None,
    today: Optional[date] = None,
) -> dict:
    """Применяет скидки ровно для переданных строк — видимых в таблице автопилота.

    Используется кнопкой «Применить в WB»: сервер НЕ пересчитывает рекомендации,
    а отправляет на API WB то, что пользователь видит в таблице (с учётом фильтров
    поиска и скрытых колонок). Строки — row-объекты из recommendations():
    article, nm_id, price, current_discount, target_discount, action, status, reason.
    Кулдаун работает как обычно.
    """
    s = merge_settings(settings or {})
    today = today or date.today()
    rows = [dict(r) for r in rows]
    now = datetime.now()

    applied_past = _recent_applied(db, int(s["cooldown_days"]), today)
    items = _pushed_items(rows, s, applied_past)
    prov = provider or _cab_provider(db)

    if not items:
        _record(db, rows, applied_at=now)
        return {"applied": [], "rows": rows, "pushed": 0,
                "note": _nothing_applied_note(rows, s)}

    try:
        result = prov.update_prices(items)
    except Exception as exc:  # noqa: BLE001
        _record(db, rows, applied_at=now, error=str(exc))
        raise

    for r in rows:
        if r["action"] in ("RAISE", "LOWER", "HALVE") and r["status"] == "suggested":
            r["status"] = "applied"

    _record(db, rows, applied_at=now)
    applied_ids = [r["article"] for r in rows if r["status"] == "applied"]
    note = f"Применено изменений: {len(applied_ids)} (из видимых в таблице: {len(rows)})."
    return {"applied": applied_ids, "rows": rows, "pushed": len(items),
            "task_id": result.get("task_id") if isinstance(result, dict) else None,
            "note": note}


def apply_min_prices(
    db: Session,
    rows: Optional[list] = None,
    settings=None,
    provider=None,
    today: Optional[date] = None,
) -> dict:
    """T-33: минимальные (break-even) цены — price=floor_price, discount=0.

    Отправляются только строки, у которых текущая витринная цена ниже пола
    безубыточности (profit ≥ 0 уже не выполняется). rows=None → пересчитываются
    рекомендации (show_zero=True, чтобы не пропустить убыточные нулевые). Порог
    WB (priceLimits.minPrice) применяется как кламп ИСТИННОЙ минимальной цены:
    итог = max(пол, мин. цена WB). Пишет журнал price_changes с action=MIN
    (не участвует в кулдауне автопилота).
    """
    s = merge_settings(settings or {})
    if rows is None:
        rec_settings = merge_settings(s)
        rec_settings["show_zero"] = True
        prices_df, _u, _src = resolve_prices(db, provider=provider, allow_network=True)
        rows = recommendations(
            db, rec_settings, prices_df=prices_df, provider=provider, today=today,
        ).get("rows") or []
    rows = [dict(r) for r in rows]

    targets, no_nm = [], 0
    estimated = 0
    for r in rows:
        floor = _num(r.get("floor_price"))
        cur_vis = _num(r.get("current_vis"))
        if floor <= 0 or cur_vis <= 0 or cur_vis >= floor - 1e-9:
            continue  # цена не ниже пола — товар и так безубыточен
        # T-82: пол теперь всегда настоящий безубыток (себестоимость + логистика
        # + хранение + услуги + комиссия + маржа), поэтому отправляем и строки,
        # где цифры расходов взяты из средних связки. Их число пишем в итог,
        # чтобы решение было осознанным.
        try:
            nm = int(r.get("nm_id"))
        except (TypeError, ValueError):
            nm = 0
        if nm <= 0:
            no_nm += 1
            continue
        if r.get("floor_source") != "unit_econ":
            estimated += 1
        r["nm_id"] = nm
        r["_min_price"] = max(100.0, float(floor))
        targets.append(r)

    if not targets:
        return {"applied": [], "pushed": 0, "skipped": no_nm,
                "note": "Нет товаров с ценой ниже безубыточного минимума."}

    prov = provider or _cab_provider(db)
    items = [{"nmID": r["nm_id"], "price": r["_min_price"], "discount": 0}
             for r in targets]
    get_min = getattr(prov, "get_min_prices", None)
    if callable(get_min):
        try:
            wb_min = get_min([it["nmID"] for it in items]) or {}
        except Exception:  # noqa: BLE001 — клампинг по WB пропускается
            wb_min = {}
        for it in items:
            wb = _num((wb_min or {}).get(str(it["nmID"])))
            if wb > 0:
                it["price"] = max(it["price"], wb)

    # upload/task принимает только целые price и discount (0..99).
    for it in items:
        p = float(it["price"] or 0)
        it["price"] = max(100, int(math.ceil(p - 1e-9)))

    now = datetime.now()
    try:
        result = prov.update_prices(items)
    except Exception as exc:  # noqa: BLE001
        for r in targets:
            r["action"] = "MIN"
            r["status"] = "error"
            r["reason"] = f"минимальная цена: {exc}"
        _record(db, targets, applied_at=None, error=str(exc))
        raise

    by_nm = {it["nmID"]: it["price"] for it in items}
    for r in targets:
        sent = by_nm.get(r["nm_id"], r["_min_price"])
        r["action"] = "MIN"
        r["status"] = "applied"
        r["target_discount"] = 0.0
        r["target_vis"] = round(sent, 2)
        r["reason"] = (f"минимальная цена (безубыток): {sent:.0f} ₽ (пол "
                       f"{_num(r.get('floor_price')):.0f} ₽), скидка 0%")
        r["delta_discount"] = round(0.0 - _num(r.get("current_discount")), 1)
    _record(db, targets, applied_at=now)
    applied_ids = [r["article"] for r in targets]
    note = f"Минимальные цены отправлено: {len(items)}."
    if no_nm:
        note += f" Пропущено без nm_id: {no_nm}."
    if estimated:
        note += (f" Из них с оценённым полом (средние связки): {estimated}.")
    return {"applied": applied_ids, "pushed": len(items), "skipped": no_nm,
            "task_id": result.get("task_id") if isinstance(result, dict) else None,
            "note": note}