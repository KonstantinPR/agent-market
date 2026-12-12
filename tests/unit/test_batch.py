# -*- coding: utf-8 -*-
"""Юнит-тесты сервиса массовых действий (без БД и сети)."""
from app.services import analytics_disk as analytics_disk_service
from app.services import batch as batch_service
from app.services import refresh as refresh_service


class _Info:
    def __init__(self, id, name, marketplace, owner):
        self.id = id
        self.name = name
        self.marketplace = marketplace
        self.schema = "cab_%d" % id
        self._owner = owner

    def owner(self):
        return self._owner


def _mk_job(job_id, steps):
    return {"id": job_id, "status": "running", "scope": "all", "actions": ["refresh"],
            "started_at": "", "finished_at": None, "ok": 0, "failed": 0,
            "steps": steps, "cabs": [
                {"id": 1, "name": "Связка", "owner": "Фирма", "marketplace": "wb",
                 "status": "running", "steps": steps}]}


def test_actions_public_order_and_write_flag():
    acts = batch_service.actions_public()
    assert [a["id"] for a in acts] == [
        "refresh", "promotions", "recalc", "apply", "minpromo", "analytics",
        "detail_check", "packing"]
    by = {a["id"]: a for a in acts}
    assert by["apply"]["write"] is True
    assert by["refresh"]["write"] is False
    assert by["promotions"]["write"] is False
    assert by["analytics"]["write"] is False
    assert by["detail_check"]["write"] is False
    assert by["packing"]["write"] is False
    assert all(a["label"] for a in acts)


def test_packing_is_wb_only_and_last():
    assert batch_service._ACTION_BY_ID["packing"].get("mp") == ("wb",)
    assert batch_service._normalize_actions(
        ["packing", "refresh"]) == ["refresh", "packing"]


def test_do_packing_builds_draft_and_writes_file(monkeypatch):
    seen = {}

    def _build(db, **kw):
        seen.update(kw)
        return {"items": [1, 2]}

    monkeypatch.setattr(batch_service.packing_service, "build_draft", _build)
    monkeypatch.setattr(
        batch_service.packing_service, "export_draft_to_analytics",
        lambda db, draft, info, root=None: {
            "folder": "E:/Мой диск/ОБЩИЕ/АНАЛИТИКА",
            "file": "Упаковочный лист (ip_prudnikov_wb).xlsx",
            "rows": len(draft["items"])})
    info = _Info(1, "Связка", "wb", "Фирма")
    note, rows = batch_service._do_packing(
        None, info, "2026-09-01", "2026-09-30")
    assert rows == 2
    assert "Упаковочный лист (ip_prudnikov_wb).xlsx" in note
    assert "АНАЛИТИКА" in note
    # В build_draft уходят разобранные даты и окно по умолчанию.
    assert str(seen["date_from"]) == "2026-09-01"
    assert str(seen["date_to"]) == "2026-09-30"


def test_do_packing_skips_ozon():
    info = _Info(2, "Связка Ozon", "ozon", "Фирма")
    note, rows = batch_service._do_packing(
        None, info, "2026-09-01", "2026-09-30")
    assert rows == 0
    assert "только для WB" in note


def test_detail_check_is_wb_only_and_last():
    assert batch_service._ACTION_BY_ID["detail_check"].get("mp") == ("wb",)
    assert batch_service._normalize_actions(
        ["detail_check", "refresh"]) == ["refresh", "detail_check"]


def test_promotions_is_wb_only_and_before_recalc():
    assert batch_service._ACTION_BY_ID["promotions"].get("mp") == ("wb",)
    assert batch_service._normalize_actions(
        ["recalc", "promotions", "refresh"]) == ["refresh", "promotions", "recalc"]


def test_minpromo_is_wb_only():
    assert batch_service._ACTION_BY_ID["minpromo"].get("mp") == ("wb",)


def test_analytics_action_is_available_for_all_mps():
    assert batch_service._ACTION_BY_ID["analytics"].get("mp") is None


def test_normalize_actions_dedup_unknown_and_order():
    assert batch_service._normalize_actions(None) == []
    assert batch_service._normalize_actions([]) == []
    assert batch_service._normalize_actions(["recalc", "refresh", "recalc"]) == ["refresh", "recalc"]
    assert batch_service._normalize_actions(["bogus", "apply"]) == ["apply"]
    # порядок задаёт реестр, а не порядок во входе
    assert batch_service._normalize_actions(
        ["minpromo", "apply", "refresh", "recalc"]) == [
        "refresh", "recalc", "apply", "minpromo"]
    assert batch_service._normalize_actions(
        ["analytics", "refresh"]) == ["refresh", "analytics"]


def test_normalize_actions_trims_and_stringifies():
    assert batch_service._normalize_actions([" refresh ", 5, "apply"]) == ["refresh", "apply"]


def test_is_candidate():
    for a in ("RAISE", "LOWER", "HALVE"):
        assert batch_service._is_candidate({"action": a}) is True
    for a in ("KEEP", "", None, "RAISE ", "raise"):
        assert batch_service._is_candidate({"action": a}) is False


def test_run_rejects_empty_actions():
    res = batch_service.run([])
    assert res["job_id"] is None
    assert res.get("rejected")


def test_run_apply_requires_confirmation():
    res = batch_service.run(["apply"])
    assert res["job_id"] is None
    assert res.get("needs_confirm") is True


def test_do_analytics_reports_folder_and_files(monkeypatch):
    monkeypatch.setattr(
        analytics_disk_service, "write_reports",
        lambda db, info, f, t: {"folder": "E:/Мой диск/X/WB",
                                "files": ["margin_funnel.xlsx", "margin_detail.xlsx"],
                                "rows": 12})
    note, rows = batch_service._do_analytics(
        db=None, info=None, date_from="2026-09-01", date_to="2026-09-10")
    assert rows == 12
    assert "файлов: 2" in note
    assert "margin_funnel.xlsx" in note and "margin_detail.xlsx" in note


def test_do_detail_check_no_gaps_reports_all_loaded(monkeypatch):
    monkeypatch.setattr(
        refresh_service, "wb_detail_gaps",
        lambda db, date_from=None, date_to=None, **kw: {
            "from": "2026-09-01", "to": "2026-09-30", "available": 4,
            "downloaded": 4, "missing": []})
    called = []
    monkeypatch.setattr(refresh_service, "pull_wb_detail",
                        lambda *a, **kw: called.append(1))
    info = _Info(1, "Связка", "wb", "Фирма")
    step = {}
    note, rows = batch_service._do_detail_check(
        db=None, info=info, date_from="2026-09-01", date_to="2026-09-30",
        step=step)
    assert rows == 0
    assert "все отчёты загружены" in note
    assert step["details"] == []
    assert called == []


def test_do_detail_check_downloads_missing(monkeypatch):
    monkeypatch.setattr(
        refresh_service, "wb_detail_gaps",
        lambda db, date_from=None, date_to=None, **kw: {
            "from": "2026-08-01", "to": "2026-09-30", "available": 9,
            "downloaded": 7, "missing": [
                {"report_id": "111", "date_from": "2026-08-01",
                 "date_to": "2026-08-07", "create_date": ""},
                {"report_id": "222", "date_from": "2026-08-08",
                 "date_to": "2026-08-14", "create_date": ""}]})
    calls = {}

    def _pull(db, from_=None, to_=None, write_db=True):
        calls["from"] = from_
        calls["to"] = to_
        calls["write_db"] = write_db

    monkeypatch.setattr(refresh_service, "pull_wb_detail", _pull)
    info = _Info(1, "Связка", "wb", "Фирма")
    step = {}
    note, rows = batch_service._do_detail_check(
        db=None, info=info, date_from="2026-08-01", date_to="2026-09-30",
        step=step)
    assert rows == 2
    assert "догружено отчётов: 2" in note
    assert calls["from"].isoformat() == "2026-08-01"
    assert calls["to"].isoformat() == "2026-09-30"
    assert calls["write_db"] is True
    assert len(step["details"]) == 2
    assert all(d["downloaded"] for d in step["details"])


def test_do_detail_check_skips_non_wb(monkeypatch):
    def _boom(*a, **kw):
        raise AssertionError("для Ozon проверка не должна вызываться")

    monkeypatch.setattr(refresh_service, "wb_detail_gaps", _boom)
    info = _Info(2, "Ozon", "ozon", "Фирма")
    step = {}
    note, rows = batch_service._do_detail_check(
        db=None, info=info, date_from=None, date_to=None, step=step)
    assert rows == 0
    assert "только для WB" in note
    assert "details" not in step


def test_job_state_attaches_live_refresh_substeps(monkeypatch):
    monkeypatch.setitem(refresh_service._JOBS, 991, {
        "id": 991, "status": "running", "api": "wb", "cab_id": 1, "cab_name": "Связка",
        "include_detail": False, "date_from": None, "date_to": None,
        "started_at": "", "finished_at": None, "ok": 1, "failed": 0,
        "steps": [
            {"kind": "prices", "label": "Цены", "status": "running", "rows": 5,
             "db_rows": 5, "window": "", "note": "", "error": ""},
            {"kind": "stock", "label": "Остатки", "status": "ok", "rows": 3,
             "db_rows": 3, "window": "", "note": "", "error": ""},
        ]})
    step = {"action": "refresh", "label": "Фирма · Обновить данные", "cab_id": 1,
            "status": "running", "rows": 0, "note": "", "error": "",
            "refresh_job_id": 991}
    monkeypatch.setitem(batch_service._JOBS, 7, _mk_job(7, [step]))

    st = batch_service.job_state(7)
    subs = st["steps"][0]["substeps"]
    assert [s["label"] for s in subs] == ["Цены", "Остатки"]
    assert subs[0]["status"] == "running" and subs[1]["rows"] == 3
    # под-этапы продублированы и в разрезе кабинетов
    assert st["cabs"][0]["steps"][0]["substeps"][1]["label"] == "Остатки"
    # служебные поля refresh-шага в под-этапы не протекают
    assert "kind" in subs[0] and "cab_id" not in subs[0]


def test_job_state_without_refresh_has_no_substeps(monkeypatch):
    step = {"action": "recalc", "label": "Фирма · Пересчитать автопилот", "cab_id": 1,
            "status": "ok", "rows": 4, "note": "", "error": ""}
    monkeypatch.setitem(batch_service._JOBS, 8, _mk_job(8, [step]))

    st = batch_service.job_state(8)
    assert "substeps" not in st["steps"][0]


def test_job_state_missing_refresh_job_has_no_substeps(monkeypatch):
    step = {"action": "refresh", "label": "Фирма · Обновить данные", "cab_id": 1,
            "status": "running", "rows": 0, "note": "", "error": "",
            "refresh_job_id": 999999}
    monkeypatch.setitem(batch_service._JOBS, 9, _mk_job(9, [step]))

    st = batch_service.job_state(9)
    assert "substeps" not in st["steps"][0]


def test_job_state_shows_prefilled_refresh_plan(monkeypatch):
    plan = refresh_service.plan_substeps("wb", False)
    step = {"action": "refresh", "label": "Фирма · Обновить данные", "cab_id": 1,
            "status": "pending", "rows": 0, "note": "", "error": "",
            "substeps_plan": plan}
    monkeypatch.setitem(batch_service._JOBS, 10, _mk_job(10, [step]))

    st = batch_service.job_state(10)
    subs = st["steps"][0]["substeps"]
    assert [s["label"] for s in subs][:3] == [
        "Карточки товара", "Остатки", "Воронка продаж"]
    assert all(s["status"] == "pending" for s in subs)
    # служебный план наружу не вытекает
    assert "substeps_plan" not in st["steps"][0]


def test_plan_substeps_wb_and_ozon_kinds():
    wb = refresh_service.plan_substeps("wb", True)
    kinds = [s["kind"] for s in wb]
    assert kinds[:6] == ["cards", "stock", "funnel", "prices", "storage", "promotions"]
    assert "detail" in kinds and "storage_charges" in kinds
    oz = refresh_service.plan_substeps("ozon", False)
    assert [s["kind"] for s in oz] == [
        "cards", "stock", "prices", "realization", "cashflow", "placement"]
    assert all(s["status"] == "pending" for s in oz)


def test_prefill_plan_lists_all_actions_and_cabs():
    job = {"id": 1, "status": "running", "scope": "all",
           "actions": ["refresh", "recalc", "analytics"],
           "started_at": "", "finished_at": None, "ok": 0, "failed": 0,
           "steps": [], "cabs": []}
    links = [
        _Info(1, "Связка WB", "wb", "ООО «Джоинс»"),
        _Info(2, "Связка Ozon", "ozon", "ИП Прудников"),
    ]
    acts = ["refresh", "recalc", "analytics"]

    batch_service._prefill_plan(job, links, acts, include_detail=False,
                                date_from=None, date_to=None)

    # все связки и все действия видны сразу, со статусом «ожидание»
    assert [c["id"] for c in job["cabs"]] == [1, 2]
    assert all(c["status"] == "pending" for c in job["cabs"])
    for cab in job["cabs"]:
        assert [s["action"] for s in cab["steps"]] == acts
        assert all(s["status"] == "pending" for s in cab["steps"])
    # плоский список шагов тоже полон (2 связки × 3 действия)
    assert len(job["steps"]) == 6
    # под-этапы обновления предзаполнены и отличаются по маркетплейсу
    wb_refresh = job["cabs"][0]["steps"][0]
    oz_refresh = job["cabs"][1]["steps"][0]
    assert [s["label"] for s in wb_refresh["substeps_plan"]][:2] == [
        "Карточки товара", "Остатки"]
    assert "Реализация" in [s["label"] for s in oz_refresh["substeps_plan"]]
    # у не-refresh шагов плана под-этапов нет
    assert "substeps_plan" not in job["cabs"][0]["steps"][1]


def test_prefill_plan_retry_only_failed_actions_and_kinds():
    """Догрузка (per_cab): в плане только упавшие действия и виды обновления."""
    job = {"id": 1, "status": "running", "scope": "all",
           "actions": ["refresh", "recalc"],
           "started_at": "", "finished_at": None, "ok": 0, "failed": 0,
           "steps": [], "cabs": []}
    links = [
        _Info(1, "Связка WB", "wb", "ООО «Джоинс»"),
        _Info(2, "Связка Ozon", "ozon", "ИП Прудников"),
    ]
    per_cab = {
        1: {"actions": ["refresh"], "refresh_kinds": ["cards", "stock"]},
        2: {"actions": ["recalc"]},
    }

    batch_service._prefill_plan(job, links, ["refresh", "recalc"],
                                include_detail=False, per_cab=per_cab)

    assert [c["id"] for c in job["cabs"]] == [1, 2]
    assert [s["action"] for s in job["cabs"][0]["steps"]] == ["refresh"]
    assert [s["action"] for s in job["cabs"][1]["steps"]] == ["recalc"]
    kinds = [s["kind"] for s in job["cabs"][0]["steps"][0]["substeps_plan"]]
    assert kinds == ["cards", "stock"]
