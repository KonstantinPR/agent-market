# -*- coding: utf-8 -*-
"""API массовых действий по связкам (/api/batch*).

Проверяются: реестр действий, обязательное подтверждение разрушающей
коррекции цен, пропуск связок без ключей в предпросмотре и полный прогон
обновления с ожиданием фонового задания.
"""
import time

import pytest
from sqlalchemy import text

from app import models
from app.database import Base, engine
from app.services import batch as batch_service
from app.services import cabinet_migrate
from app.services import cabinets as cabinet_service
from app.services import secrets

SCHEMA = "cab_batch_test"


def _mk_company(db, name="Фирма масс"):
    user = cabinet_service.seed_user(db)
    c = models.Company(user_id=user.id, name=name, enabled=True, position=9)
    db.add(c)
    db.commit()
    db.refresh(c)
    return c


def _mk_cab(db, code, schema=SCHEMA, marketplace="wb", creds="", name="Связка"):
    user = cabinet_service.seed_user(db)
    company = _mk_company(db)
    c = models.Cabinet(user_id=user.id, company_id=company.id, code=code, name=name,
                       schema=schema, marketplace=marketplace, creds=creds,
                       enabled=True, position=9)
    db.add(c)
    db.commit()
    db.refresh(c)
    return c


def _drop_schema():
    with engine.begin() as conn:
        conn.execute(text(f'drop schema if exists "{SCHEMA}" cascade'))
        Base.metadata.create_all(conn, checkfirst=True)


@pytest.fixture(autouse=True)
def _clean_batch_jobs():
    with batch_service._LOCK:
        batch_service._JOBS.clear()
    yield
    with batch_service._LOCK:
        batch_service._JOBS.clear()


def _wait_batch(job_id, timeout=40):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = batch_service.job_state(job_id)
        if st and st["status"] == "done":
            return st
        time.sleep(0.1)
    raise AssertionError(f"batch job {job_id} не завершился")


def test_batch_actions_endpoint(api_client):
    r = api_client.get("/api/batch/actions")
    assert r.status_code == 200
    body = r.json()
    assert [a["id"] for a in body["actions"]] == [
        "refresh", "promotions", "recalc", "apply", "minpromo", "analytics",
        "detail_check", "packing"]
    assert set(body["scopes"]) == {"all", "active", "main"}


def test_batch_run_rejects_empty_actions(api_client):
    r = api_client.post("/api/batch/run", json={"actions": []})
    assert r.status_code == 400


def test_batch_run_apply_needs_confirmation(api_client, db):
    _mk_cab(db, "b-conf", creds=secrets.encrypt({"wb": {"standard": "t"}}))
    r = api_client.post("/api/batch/run", json={"actions": ["apply"], "scope": "all"})
    assert r.status_code == 409
    assert "подтверд" in r.json()["detail"].lower()


def test_batch_preview_skips_cabs_without_keys(api_client, db):
    _mk_cab(db, "b-nokeys", creds="")
    r = api_client.post("/api/batch/preview",
                        json={"actions": ["recalc"], "scope": "all"})
    assert r.status_code == 200
    assert r.json()["cabs"] == []


def test_batch_state_unknown_404(api_client):
    assert api_client.get("/api/batch/99999").status_code == 404


def test_batch_minpromo_unknown_404(api_client):
    assert api_client.get("/api/batch/99999/minpromo/1").status_code == 404


def test_batch_run_detail_check_reports_missing_periods(
        db_engine, api_client, db, patch_factory, monkeypatch):
    """Прогон «проверить пропущенные детализации»: находит пропуски и догружает."""
    from app.services import refresh as refresh_service

    _drop_schema()
    c = _mk_cab(db, "b-gaps", marketplace="wb",
                creds=secrets.encrypt({"wb": {"standard": "x", "finance": "y"}}))
    cabinet_migrate.ensure_cabinet_schemas(engine, [c])

    monkeypatch.setattr(
        refresh_service, "wb_detail_gaps",
        lambda db, date_from=None, date_to=None, **kw: {
            "from": "2026-08-01", "to": "2026-09-30", "period": "weekly",
            "available": 9, "downloaded": 8,
            "missing": [{"report_id": "777", "date_from": "2026-08-01",
                         "date_to": "2026-08-07", "create_date": ""}],
            "checked_from": "2026-08-01", "checked_to": "2026-09-30"})
    pulled = []
    monkeypatch.setattr(refresh_service, "pull_wb_detail",
                        lambda *a, **kw: pulled.append(kw))

    r = api_client.post("/api/batch/run", json={
        "actions": ["detail_check"], "scope": "all",
        "date_from": "2026-08-01", "date_to": "2026-09-30"})
    assert r.status_code == 200, r.text
    st = _wait_batch(r.json()["job_id"])
    assert st["status"] == "done"
    assert st["ok"] == 1 and st["failed"] == 0, st["steps"]

    step = st["steps"][0]
    assert step["action"] == "detail_check"
    assert step["status"] == "ok"
    assert "догружено отчётов: 1" in step["note"]
    assert step["details"][0]["report_id"] == "777"
    assert step["details"][0]["downloaded"] is True
    # подробности видны и в разрезе по кабинетам
    assert st["cabs"][0]["steps"][0]["details"][0]["report_id"] == "777"
    assert pulled, "пропущенный отчёт не был догружен"

    db.rollback()
    _drop_schema()
    engine.dispose()


def test_batch_run_refresh_completes(db_engine, api_client, db, patch_factory):
    _drop_schema()
    c = _mk_cab(db, "b-run", marketplace="wb",
                creds=secrets.encrypt({"wb": {"standard": "x", "finance": "y"}}))
    cabinet_migrate.ensure_cabinet_schemas(engine, [c])

    r = api_client.post("/api/batch/run", json={"actions": ["refresh"], "scope": "all"})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert job_id

    st = _wait_batch(job_id)
    assert st["status"] == "done"
    assert st["ok"] == 1 and st["failed"] == 0, st["steps"]
    step = st["steps"][0]
    assert step["action"] == "refresh"
    assert step["status"] == "ok"
    assert step["cab_id"] == c.id
    # подробный прогресс: под-этапы вложенного обновления (цены/остатки/…)
    assert step.get("substeps"), "нет под-этапов обновления"
    labels = [s["label"] for s in step["substeps"]]
    assert "Цены" in labels and "Остатки" in labels
    assert all(s["status"] == "ok" for s in step["substeps"])
    # разрез по кабинетам тоже несёт под-этапы
    assert st["cabs"][0]["steps"][0]["substeps"]

    # состояние и список заданий доступны через API
    r2 = api_client.get(f"/api/batch/{job_id}")
    assert r2.status_code == 200 and r2.json()["status"] == "done"
    ids = [j["id"] for j in api_client.get("/api/batch").json()["jobs"]]
    assert job_id in ids

    db.rollback()  # снять ACCESS SHARE, иначе DROP SCHEMA ждёт нашу транзакцию
    _drop_schema()
    # Воркеры (batch и вложенный refresh) пиннят search_path на своей сессии;
    # соединения возвращаются в пул со схемой связки. Сброс пула не даёт
    # «протечь» search_path в последующие тесты того же процесса.
    engine.dispose()


def test_batch_history_empty(api_client):
    r = api_client.get("/api/batch/history")
    assert r.status_code == 200
    assert r.json()["runs"] == []


def test_batch_run_is_persisted_and_survives_memory_loss(
        db_engine, api_client, db, patch_factory):
    """Прогон пишется в public.batch_runs: подробности доступны без _JOBS."""
    _drop_schema()
    c = _mk_cab(db, "b-hist", marketplace="wb",
                creds=secrets.encrypt({"wb": {"standard": "x", "finance": "y"}}))
    cabinet_migrate.ensure_cabinet_schemas(engine, [c])

    r = api_client.post("/api/batch/run", json={"actions": ["refresh"], "scope": "all"})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    st = _wait_batch(job_id)
    assert st["status"] == "done"

    runs = api_client.get("/api/batch/history?limit=5").json()["runs"]
    assert runs and runs[0]["id"] == job_id
    assert runs[0]["status"] == "done"
    assert runs[0]["ok"] == 1 and runs[0]["failed"] == 0
    assert runs[0]["actions"] == ["refresh"]
    assert runs[0]["total"] >= 1
    assert runs[0]["finished_at"]

    # имитируем перезапуск сервера: задания в памяти больше нет, а подробности
    # и шаги (включая под-этапы обновления) должны остаться
    with batch_service._LOCK:
        batch_service._JOBS.pop(job_id, None)
    hist = api_client.get(f"/api/batch/{job_id}")
    assert hist.status_code == 200
    body = hist.json()
    assert body["status"] == "done"
    assert [s["action"] for s in body["steps"]] == ["refresh"]
    assert body["steps"][0]["status"] == "ok"
    assert body["steps"][0]["substeps"], "под-этапы не сохранились в снимок"

    db.rollback()
    _drop_schema()
    engine.dispose()


def test_batch_history_interrupted_run(api_client, db):
    """Строка осталась в running (сервер упал) — показываем как прерванную."""
    row = models.BatchRun(status="running", scope="all",
                          actions='["refresh"]', ok=0, failed=0, payload="{}")
    db.add(row)
    db.commit()
    db.refresh(row)

    st = api_client.get(f"/api/batch/{row.id}").json()
    assert st["status"] == "interrupted"
    assert st["steps"][0]["label"] == "Прогон прерван"

    runs = api_client.get("/api/batch/history").json()["runs"]
    assert runs[0]["id"] == row.id and runs[0]["status"] == "running"
