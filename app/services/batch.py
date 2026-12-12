# -*- coding: utf-8 -*-
"""Массовые действия по связкам: «Запустить» у кнопки связки.

Один запуск прогоняет выбранные действия по списку связок в правильном порядке:

    обновление данных → акции WB → пересчёт автопилота → отправка коррекции
    цен → шаблон мин. цены автоакций → аналитика → детализации → упаковочный
    лист

Связки обрабатываются по очереди, главная — первой (чтобы зависимые связки,
когда включён follow_main, успели увидеть свежую рекомендацию главной). Каждое
действие идёт под своей схемой связки и со своими ключами — status quo
активной связки запроса (кука agent_cabinet) здесь не используется.

Разрушающее действие одно — «отправить коррекцию цен» (реальная запись в API
маркетплейса). Оно отмечается в реестре ACTIONS флагом write и в UI выключено
по умолчанию; /api/batch/preview показывает, сколько изменений уйдёт по каждой
связке, до подтверждения.

Живой прогресс задания держится в памяти процесса (как refresh-задания):
фоновая нить пишет job_state, UI опрашивает GET /api/batch/{job_id}. Сводка
каждого прогона и снимок его шагов пишутся в public.batch_runs — по ним меню
«Массовые действия» показывает «Последнюю загрузку», и её подробности
переживают перезапуск сервера.
"""
import json
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import models
from app.config import BASE_DIR
from app.database import SessionLocal
from app.providers import factory as provider_factory
from app.services import analytics_disk as analytics_disk_service
from app.services import cabinets as cabinet_service
from app.services import packing as packing_service
from app.services import pricing as pricing_service
from app.services import pricing_ozon as pricing_ozon_service
from app.services import refresh as refresh_service
from app.services.cabinets import apply_search_path, pin_search_path
from app.services.window import parse_window

#: Действия пайплайна в порядке выполнения. write — реальная запись в API
#: маркетплейса (требует подтверждения), mp — на каких маркетплейсах применимо.
ACTIONS = [
    {"id": "refresh", "label": "Обновить данные", "write": False},
    {"id": "promotions", "label": "Обновить акции WB", "write": False, "mp": ("wb",)},
    {"id": "recalc", "label": "Пересчитать автопилот", "write": False},
    {"id": "apply", "label": "Отправить коррекцию цен", "write": True},
    {"id": "minpromo", "label": "Мин. цены автоакций", "write": False, "mp": ("wb",)},
    {"id": "analytics", "label": "Обновить аналитику на диск", "write": False},
    {"id": "detail_check", "label": "Проверить пропущенные детализации",
     "write": False, "mp": ("wb",)},
    {"id": "packing", "label": "Упаковочный лист на диск", "write": False,
     "mp": ("wb",)},
]

_ACTION_BY_ID = {a["id"]: a for a in ACTIONS}

SCOPES = ("all", "active", "main")

_LOCK = threading.Lock()
_JOBS: dict = {}

#: Сгенерированные шаблоны мин. цены: job_id -> {cab_id: путь к .xlsx}
_MINPROMO_DIR = BASE_DIR / "data" / "batch"


def _now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


# ------------------------------------------------------------ история в БД
# Строки прогонов лежат в public.batch_runs (модель BatchRun объявлена со
# schema="public"): воркер батча переключает search_path на схему связки,
# поэтому неквалифицированная запись могла бы уйти в чужую схему.

def _json_list(raw: Optional[str]) -> list:
    try:
        data = json.loads(raw or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat(sep=" ", timespec="seconds") if dt else None


def _create_run(job: dict) -> int:
    """Заводит строку прогона в public.batch_runs и возвращает её id.

    id выдаёт sequence БД: он не сбрасывается при перезапуске сервера, в
    отличие от прежнего счётчика в памяти, и не сталкивается с историей.
    """
    db = SessionLocal()
    try:
        row = models.BatchRun(
            status="running", scope=job["scope"],
            actions=json.dumps(job["actions"], ensure_ascii=False))
        db.add(row)
        db.commit()
        return int(row.id)
    finally:
        db.close()


def _prune_runs(db: Session, keep: int = 200) -> None:
    db.execute(text(
        "DELETE FROM public.batch_runs WHERE id NOT IN ("
        "SELECT id FROM public.batch_runs ORDER BY id DESC LIMIT :n)"), {"n": keep})


def _persist_finish(job: dict, status: str, finished_at: str,
                    snapshot: dict) -> None:
    """Сохраняет итог прогона. Сбой истории не должен ронять сам прогон."""
    db = SessionLocal()
    try:
        row = db.get(models.BatchRun, job["id"])
        if row is None:
            return
        row.status = status
        row.finished_at = datetime.fromisoformat(finished_at)
        row.ok = int(job["ok"])
        row.failed = int(job["failed"])
        row.payload = json.dumps(snapshot, ensure_ascii=False)
        _prune_runs(db)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
    finally:
        db.close()


def _load_run(job_id: int) -> Optional[dict]:
    """Снимок прогона из БД (None, если строки нет)."""
    db = SessionLocal()
    try:
        row = db.get(models.BatchRun, job_id)
        if row is None:
            return None
        try:
            data = json.loads(row.payload or "{}")
        except (TypeError, json.JSONDecodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault("id", row.id)
        data.setdefault("scope", row.scope)
        data.setdefault("actions", _json_list(row.actions))
        data.setdefault("started_at", _iso(row.started_at))
        data.setdefault("finished_at", _iso(row.finished_at))
        data.setdefault("ok", int(row.ok or 0))
        data.setdefault("failed", int(row.failed or 0))
        data.setdefault("steps", [])
        data.setdefault("cabs", [])
        if row.status == "running":
            # Строка осталась в running — сервер перезапустили до финиша.
            data["status"] = "interrupted"
            if not data["steps"]:
                data["steps"] = [{
                    "action": "", "label": "Прогон прерван", "cab_id": None,
                    "status": "failed", "rows": 0, "note": "",
                    "error": "Сервер был перезапущен до завершения прогона",
                }]
                data["failed"] = 1
        else:
            data["status"] = row.status
        return data
    finally:
        db.close()


def history(db: Session, limit: int = 5) -> list:
    """Последние прогоны для меню «Массовые действия» (сводка без payload)."""
    rows = db.execute(
        select(models.BatchRun).order_by(models.BatchRun.id.desc()).limit(limit)
    ).scalars().all()
    out = []
    for r in rows:
        try:
            data = json.loads(r.payload or "{}")
        except (TypeError, json.JSONDecodeError):
            data = {}
        steps = data.get("steps") if isinstance(data, dict) else None
        out.append({
            "id": r.id, "status": r.status, "scope": r.scope,
            "actions": _json_list(r.actions),
            "started_at": _iso(r.started_at),
            "finished_at": _iso(r.finished_at),
            "ok": int(r.ok or 0), "failed": int(r.failed or 0),
            "total": len(steps) if isinstance(steps, list) else 0,
        })
    return out


# --------------------------------------------------------------- реестр/скоп

def actions_public() -> list:
    """Описание действий для UI (порядок, подписи, что необратимо)."""
    return [{"id": a["id"], "label": a["label"], "write": bool(a["write"])}
            for a in ACTIONS]


def _normalize_actions(actions) -> list:
    if not actions:
        return []
    out = []
    for a in actions:
        aid = str(a).strip()
        if aid in _ACTION_BY_ID and aid not in out:
            out.append(aid)
    # Порядок — как в реестре (refresh → recalc → apply → minpromo).
    return [a["id"] for a in ACTIONS if a["id"] in out]


def _resolve_cabinets(db: Session, user, scope: str) -> list:
    """Список связок запуска: все включённые с ключами / активная / главная.

    Главная связка ставится первой (зависимые следуют за ней при follow_main).
    """
    scope = scope if scope in SCOPES else "all"
    if scope == "active":
        info = cabinet_service.resolve_active(db, None, user)
        links = [info] if info else []
    elif scope == "main":
        info = cabinet_service.resolve_main(db, user)
        links = [info] if info else []
    else:
        links = []
        for c in cabinet_service.list_cabinets(db, user):
            if not c.enabled:
                continue
            info = cabinet_service.info_by_id(db, c.id, user)
            if info is None or not info.creds_for(info.marketplace):
                continue  # без ключей нельзя: провайдер уйдёт на .env-продавца
            links.append(info)
    main = cabinet_service.resolve_main(db, user)
    if main is not None and len(links) > 1:
        order = {info.id: i for i, info in enumerate(links)}
        links.sort(key=lambda i: (0 if i.id == main.id else 1, order.get(i.id, 0)))
    return links


def _cab_dict(info) -> dict:
    return {
        "id": info.id, "name": info.name, "owner": info.owner(),
        "marketplace": info.marketplace,
    }


# ------------------------------------------------------------ выборки/расчёт

def _mp_label(mp: str) -> str:
    return {"wb": "WB", "ozon": "Ozon"}.get(mp or "", (mp or "").upper())


def _settings(db: Session, info) -> dict:
    return cabinet_service.get_pricing_settings(db, info.id) or {}


def _recalc(db: Session, info, settings: dict) -> dict:
    """Рекомендации автопилота связки (read-only) по её маркетплейсу."""
    if info.marketplace == "ozon":
        return pricing_ozon_service.recommendations_ozon(db, settings)
    prices_df, _u, _s = pricing_service.resolve_prices(db)
    main_map = pricing_service.main_influence_map(db, settings)
    return pricing_service.recommendations(
        db, settings, prices_df=prices_df, main_map=main_map)


def _is_candidate(row: dict) -> bool:
    return row.get("action") in ("RAISE", "LOWER", "HALVE")


def _provider_for(info):
    if info.marketplace == "ozon":
        return provider_factory.get_oz_provider(
            credentials=info.creds_for("ozon") or None)
    return provider_factory.get_wb_provider(
        credentials=info.creds_for("wb") or None)


def candidates_count(db: Session, info, settings: Optional[dict] = None) -> int:
    """Сколько изменений уйдёт при «отправить коррекцию цен» по связке."""
    settings = settings if settings is not None else _settings(db, info)
    # apply принудительно показывает и «мёртвые» товары (HALVE) — как сам apply.
    ss = dict(pricing_service.merge_settings(settings))
    ss["show_zero"] = True
    rec = _recalc(db, info, ss)
    return sum(1 for r in (rec.get("rows") or []) if _is_candidate(r))


# ------------------------------------------------------------------ preview

def preview(db: Session, user, actions, scope: str) -> dict:
    """Предпросмотр без записи: сколько изменений уйдёт по каждой связке."""
    acts = _normalize_actions(actions)
    links = _resolve_cabinets(db, user, scope)
    out = []
    for info in links:
        row = _cab_dict(info)
        row["counts"] = {}
        if any(a in ("recalc", "apply", "minpromo") for a in acts):
            try:
                apply_search_path(db, info.schema)
                db._active_info = info
                settings = _settings(db, info)
                n = candidates_count(db, info, settings)
                for a in acts:
                    if a in ("recalc", "apply", "minpromo"):
                        row["counts"][a] = n
            except Exception as e:  # noqa: BLE001
                row["error"] = str(e)[:200]
        out.append(row)
    return {"cabs": out, "actions": acts, "scope": scope}


# ----------------------------------------------------------------- состояние

def _add_step(job: dict, cab: dict, action: str, label: str,
              substeps_plan: Optional[list] = None) -> dict:
    step = {"action": action, "label": label, "cab_id": cab["id"], "status": "pending",
            "rows": 0, "note": "", "error": ""}
    if substeps_plan:
        step["substeps_plan"] = substeps_plan
    cab["steps"].append(step)
    job["steps"].append(step)
    return step


def _flat_label(cab: dict, action_label: str) -> str:
    return f'{cab["owner"]} · {action_label}'


#: Поля под-этапа обновления, которые показываем в модалке (без служебных).
_SUBSTEP_KEYS = ("kind", "label", "status", "rows", "db_rows", "window", "note", "error")


def _refresh_substeps(step: dict) -> Optional[list]:
    """Под-этапы вложенного обновления (карточки/остатки/цены/…) для шага refresh.

    Берутся ЖИВЫЕ из refresh-задания: пока идёт прогон, статус этапа меняется
    (pending→running→ok/failed). Если задания ещё нет (шаг не начался), отдаём
    заранее известный план — весь список этапов серыми «ожидание». None — если
    шаг не refresh и плана нет.
    """
    jid = step.get("refresh_job_id")
    if jid:
        st = refresh_service.job_state(jid)
        if st:
            return [{k: s.get(k) for k in _SUBSTEP_KEYS} for s in st.get("steps", [])]
    plan = step.get("substeps_plan")
    if plan:
        return [dict(s) for s in plan]
    return None


def _step_out(step: dict) -> dict:
    out = dict(step)
    out.pop("substeps_plan", None)  # служебное — наружу не отдаём
    out.pop("refresh_job_id", None)
    subs = _refresh_substeps(step)
    if subs is not None:
        out["substeps"] = subs
    if step.get("details"):
        out["details"] = step["details"]
    return out


def _state(job: dict) -> dict:
    return {
        "id": job["id"], "status": job["status"], "scope": job["scope"],
        "actions": job["actions"], "started_at": job["started_at"],
        "finished_at": job["finished_at"], "ok": job["ok"], "failed": job["failed"],
        "include_detail": bool(job.get("include_detail")),
        "date_from": job.get("date_from"),
        "date_to": job.get("date_to"),
        "steps": [_step_out(s) for s in job["steps"]],
        "cabs": [{"id": c["id"], "name": c["name"], "owner": c["owner"],
                  "marketplace": c["marketplace"], "status": c["status"],
                  "error": c.get("error", ""),
                  "steps": [_step_out(s) for s in c["steps"]]} for c in job["cabs"]],
    }


def job_state(job_id: int) -> Optional[dict]:
    job = _JOBS.get(job_id)
    if job is not None:
        return _state(job)
    # Прогон мог завершиться до перезапуска сервера — отдаём снимок из БД.
    return _load_run(job_id)


def active_jobs() -> list:
    return sorted(
        [{"id": j["id"], "status": j["status"], "scope": j["scope"],
          "actions": j["actions"], "started_at": j["started_at"],
          "finished_at": j["finished_at"], "ok": j["ok"], "failed": j["failed"]}
         for j in _JOBS.values()],
        key=lambda j: j["id"], reverse=True)[:20]


# --------------------------------------------------------------------- запуск

def run(actions, scope: str = "all", include_detail: bool = False,
        confirmed: bool = False, date_from=None, date_to=None,
        per_cab: Optional[dict] = None) -> dict:
    """Ставим массовый прогон в фоновой поток. Возвращает {job_id, needs_confirm}."""
    acts = _normalize_actions(actions)
    if not acts:
        return {"job_id": None, "rejected": "Не выбрано ни одного действия"}
    if "apply" in acts and not confirmed:
        return {"job_id": None, "needs_confirm": True,
                "rejected": "Применить цены требует подтверждения"}
    job = {
        "id": None, "status": "running", "scope": scope, "actions": acts,
        "include_detail": bool(include_detail),
        "date_from": date_from, "date_to": date_to,
        "started_at": _now(), "finished_at": None, "ok": 0, "failed": 0,
        "steps": [], "cabs": [],
    }
    try:
        job["id"] = _create_run(job)
    except Exception as e:  # noqa: BLE001 - сбой записи прогона не роняет UI
        return {"job_id": None,
                "rejected": f"Не удалось сохранить прогон: {str(e)[:200]}"}
    job_id = job["id"]
    with _LOCK:
        _JOBS[job_id] = job
    threading.Thread(
        target=_worker,
        args=(job_id, acts, scope, bool(include_detail), date_from, date_to, per_cab),
        daemon=True).start()
    return {"job_id": job_id}


def _failed_plan_from_job(data: dict) -> dict[int, dict]:
    """План догрузки: только упавшие шаги по связкам из сохранённого прогона."""
    per_cab: dict[int, dict] = {}
    for cab in (data.get("cabs") or []):
        try:
            cab_id = int(cab.get("id"))
        except (TypeError, ValueError):
            continue
        failed_actions = []
        refresh_kinds = None
        for st in (cab.get("steps") or []):
            if st.get("status") != "failed":
                continue
            aid = st.get("action")
            if aid not in _ACTION_BY_ID:
                continue
            if aid == "refresh":
                # Догружаем только упавшие под-шаги автоподгрузки (карточки/остатки/цены/...).
                kinds = []
                for ss in (st.get("substeps") or []):
                    if ss.get("status") == "failed" and ss.get("kind"):
                        kinds.append(ss["kind"])
                # Фолбэк: берём упавшие виды из последнего refresh этой связки.
                if not kinds:
                    for p in refresh_service.failed_steps_last():
                        if p.get("cab_id") == cab_id and p.get("api") == cab.get("marketplace"):
                            kinds = list(p.get("kinds") or [])
                            break
                refresh_kinds = kinds or None
            if aid not in failed_actions:
                failed_actions.append(aid)
        if failed_actions:
            item: dict = {"actions": failed_actions}
            if refresh_kinds is not None:
                item["refresh_kinds"] = refresh_kinds
            per_cab[cab_id] = item
    return per_cab


def retry_failed(job_id: Optional[int] = None, confirmed: bool = False) -> dict:
    """Догрузка: новый прогон только по упавшим шагам выбранного/последнего batch-прогона."""
    data = None
    if job_id is not None:
        data = job_state(int(job_id))
    else:
        # последний прогон с ошибками
        with _LOCK:
            candidates = sorted(_JOBS.values(), key=lambda j: j["id"], reverse=True)
        for j in candidates:
            if int(j.get("failed") or 0) > 0 and j.get("finished_at"):
                data = _state(j)
                break
        if data is None:
            # из БД
            db = SessionLocal()
            try:
                rows = db.execute(
                    select(models.BatchRun).order_by(models.BatchRun.id.desc()).limit(20)
                ).scalars().all()
                for r in rows:
                    if int(r.failed or 0) > 0:
                        try:
                            data = json.loads(r.payload or "{}")
                        except (TypeError, json.JSONDecodeError):
                            data = None
                        if data:
                            break
            finally:
                db.close()
    if not data:
        return {"job_id": None, "rejected": "Не найден прогон для догрузки"}
    if not data.get("finished_at") and data.get("status") == "running":
        return {"job_id": None, "rejected": "Прогон ещё выполняется"}
    per_cab = _failed_plan_from_job(data)
    if not per_cab:
        return {"job_id": None, "rejected": "Неуспешных шагов нет"}
    acts: list[str] = []
    for v in per_cab.values():
        for a in v.get("actions") or []:
            if a not in acts:
                acts.append(a)
    acts = _normalize_actions(acts)
    if "apply" in acts and not confirmed:
        return {"job_id": None, "needs_confirm": True,
                "rejected": "Применить цены требует подтверждения",
                "actions": acts,
                "cabs": len(per_cab)}
    scope = data.get("scope") or "all"
    include_detail = bool(data.get("include_detail"))
    date_from = data.get("date_from")
    date_to = data.get("date_to")
    # per_cab ключи должны быть int
    per_cab_int = {int(k): v for k, v in per_cab.items()}
    return run(acts, scope=scope, include_detail=include_detail,
               confirmed=confirmed, date_from=date_from, date_to=date_to,
               per_cab=per_cab_int)

def _run_step(job: dict, step: dict, fn) -> None:
    step["status"] = "running"
    try:
        note, rows = fn()
        step["status"] = "ok"
        step["note"] = note or ""
        step["rows"] = int(rows or 0)
        job["ok"] += 1
    except Exception as e:  # noqa: BLE001 — сбой одной связки не роняет прогон
        step["status"] = "failed"
        step["error"] = str(e)[:300]
        job["failed"] += 1


def _wait_refresh(job_id: int, timeout_s: int = 1800) -> dict:
    import time
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        st = refresh_service.job_state(job_id)
        if st is None:
            return {"ok": 0, "failed": 0, "note": "задание обновления потеряно"}
        if st.get("status") == "done":
            return {"ok": int(st.get("ok", 0)), "failed": int(st.get("failed", 0)),
                    "note": ""}
        time.sleep(1.0)
    return {"ok": 0, "failed": 1, "note": "обновление не завершилось за 30 мин"}


def _do_refresh(info, include_detail: bool, step: dict,
                kinds: Optional[list] = None) -> tuple:
    res = refresh_service.start_refresh(
        info.marketplace, include_detail=include_detail, cab_id=info.id,
        kinds=kinds)
    if not res.get("job_id"):
        return (res.get("rejected") or "Нечего обновлять", 0)
    # Ссылку на свежий связки автоподгрузки: job_state() покажет их под
    # под-шаги (карточки/остатки/цены/…) при обработке прогона в главном.
    step["refresh_job_id"] = res["job_id"]
    r = _wait_refresh(res["job_id"])
    note = f"шагов ок: {r['ok']}, с ошибкой: {r['failed']}"
    if r.get("note"):
        note += " — " + r["note"]
    if r["failed"] and not r["ok"]:
        raise RuntimeError(note)
    return (note, r["ok"])

def _do_recalc(db: Session, info, settings: dict) -> tuple:
    rec = _recalc(db, info, settings)
    rows = rec.get("rows") or []
    n = sum(1 for r in rows if _is_candidate(r))
    return (f"строк: {len(rows)}, к изменению: {n}", len(rows))


def _do_apply(db: Session, info, settings: dict) -> tuple:
    prov = _provider_for(info)
    if info.marketplace == "ozon":
        res = pricing_ozon_service.apply_recommendations_ozon(
            db, settings=settings, provider=prov)
    else:
        prices_df, _u, _s = pricing_service.resolve_prices(db)
        main_map = pricing_service.main_influence_map(db, settings)
        res = pricing_service.apply_recommendations(
            db, settings=settings, prices_df=prices_df, provider=prov,
            main_map=main_map)
    pushed = int(res.get("pushed", 0) or 0)
    return (res.get("note") or f"отправлено изменений: {pushed}", pushed)


def _do_minpromo(db: Session, info, settings: dict, job_id: int) -> tuple:
    if info.marketplace != "wb":
        return ("только для WB — пропущено", 0)
    rec = _recalc(db, info, settings)
    rows = rec.get("rows") or []
    s = rec.get("settings") or pricing_service.merge_settings(settings)
    buf, count, total = pricing_service.minpromo_template(rows, s)
    pricing_service.record_minpromo_export(db, rows, s)
    out_dir = _MINPROMO_DIR / f"job{job_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"minpromo_{info.id}.xlsx"
    with open(path, "wb") as fh:
        fh.write(buf.getvalue())
    return (f"строк в шаблоне: {count} из {total}", count)


def _do_analytics(db: Session, info, date_from, date_to) -> tuple:
    """Перезапись Excel-отчётов Прибыльности связки в её папку Dropbox."""
    res = analytics_disk_service.write_reports(db, info, date_from, date_to)
    files = ", ".join(res["files"])
    return (f"{res['folder']} · файлов: {len(res['files'])} ({files})", res["rows"])


def _do_detail_check(db: Session, info, date_from, date_to, step: dict) -> tuple:
    """Сверить отчёты WB о продажах с базой и догрузить пропущенные.

    Окно проверки — как в шапке (С/По). Пропущенные отчёты грузятся одним
    запросом окон (пагинация rrdId внутри сервера). Список периодов кладём в
    step["details"], чтобы модалка показала, за какие периоды отчётов не было.
    """
    if info.marketplace != "wb":
        return ("только для WB — пропущено", 0)
    gaps = refresh_service.wb_detail_gaps(
        db, date_from=date_from, date_to=date_to)
    missing = gaps.get("missing") or []
    step["details"] = [
        {"report_id": m["report_id"], "date_from": m["date_from"],
         "date_to": m["date_to"], "downloaded": False}
        for m in missing
    ]
    if not missing:
        return (f"все отчёты загружены ({gaps.get('available', 0)})", 0)
    refresh_service.pull_wb_detail(
        db, from_=date.fromisoformat(gaps["from"]),
        to_=date.fromisoformat(gaps["to"]), write_db=True)
    for d in step["details"]:
        d["downloaded"] = True
    return (
        f"догружено отчётов: {len(missing)} · период "
        f"{gaps['from']}…{gaps['to']}", len(missing))


def _do_packing(db: Session, info, date_from, date_to) -> tuple:
    """Упаковочный лист связки → Excel на Google Drive (ОБЩИЕ/АНАЛИТИКА).

    Черновик считается под search_path связки (её продажи), поэтому у каждой
    WB-связки свой файл с кодом в имени. Остатки не списываются — только файл.
    """
    if info.marketplace != "wb":
        return ("только для WB — пропущено", 0)
    from_, to_ = parse_window(date_from, date_to)
    draft = packing_service.build_draft(db, date_from=from_, date_to=to_)
    res = packing_service.export_draft_to_analytics(db, draft, info)
    return (
        f"{res['file']} · строк: {res['rows']} · {res['folder']}",
        res["rows"],
    )


def _do_promotions(db: Session, info) -> tuple:
    """Обновляет календарь акций WB и номенклатуру (потолок скидки).

    Это те же данные, что кнопка «Обновить акции WB» в разделе
    Прибыльность → Автопилот цен: regular-акции + planDiscount по
    номенклатурам. Автоакции (у которых endpoint номенклатуры отвечает 422)
    пропускаются самим refresh-сервисом. Нужны, чтобы R19/потолок скидки и
    шаблон мин. цены автоакций считались по актуальным условиям акции.
    """
    if info.marketplace != "wb":
        return ("только для WB — пропущено", 0)
    res = refresh_service.pull_wb_promotions(db, write_db=True)
    note = (f"акций: {res.get('count', 0)}, строк номенклатуры: {res.get('promo_nom_rows', 0)}"
            f" · окно {res.get('window', '')}")
    return (note, int(res.get('promo_nom_rows', 0) or res.get('count', 0) or 0))


def minpromo_path(job_id: int, cab_id: int) -> Optional[Path]:
    job = _JOBS.get(job_id)
    if job is not None:
        for c in job["cabs"]:
            if c["id"] == cab_id:
                return c.get("minpromo_path")
    # Прогон уже не в памяти (сервер перезапускали) — шаблон мог остаться на диске.
    path = _MINPROMO_DIR / f"job{job_id}" / f"minpromo_{cab_id}.xlsx"
    return path if path.exists() else None


def _reset_search_path(db: Session) -> None:
    """Возвращает search_path сессии к дефолту и фиксирует это в соединении.

    `pin_search_path` вешает after_begin-listener, который заново ставит схему
    связки на старте каждой транзакции. Просто `RESET search_path` без commit'а
    откатывается при закрытии сессии, и соединение уходит в пул с чужой схемой
    (следующий запрос увидит таблицы связки вместо public).
    """
    try:
        db.rollback()
    except Exception:  # noqa: BLE001
        pass
    try:
        db.execute(text("RESET search_path"))
        db.commit()
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


def _refresh_plan(info, include_detail: bool, date_from, date_to,
                  kinds: Optional[list] = None) -> list:
    """План под-этапов обновления для связки — чтобы показать их заранее.

    ``kinds`` ограничивает план упавшими видами при догрузке: запускаются
    ровно они, поэтому и в плане не должно быть лишних под-этапов.
    """
    try:
        plan = refresh_service.plan_substeps(
            info.marketplace, include_detail, date_from, date_to)
    except Exception:  # noqa: BLE001 — план не критичен для прогона
        return []
    if kinds:
        wanted = set(kinds)
        plan = [s for s in plan if s.get("kind") in wanted]
    return plan


def _prefill_plan(job: dict, links: list, acts: list, include_detail: bool,
                  date_from=None, date_to=None,
                  per_cab: Optional[dict] = None) -> None:
    """Предсоздаёт все связки и все выбранные действия со статусом «ожидание».

    Модалка сразу показывает весь план: что будет происходить по каждой связке,
    а также под-этапы обновления (карточки/остатки/цены/…) серыми. Живой прогон
    потом меняет статусы этих же шагов.

    ``per_cab`` (догрузка упавших шагов) ограничивает набор действий и видов
    обновления конкретной связки — ровно то, что будет запущено.
    """
    per_cab = per_cab or {}
    for info in links:
        cab_plan = per_cab.get(info.id) or {}
        cab_acts = [a for a in (cab_plan.get("actions") or acts)
                    if a in _ACTION_BY_ID]
        cab = _cab_dict(info)
        cab["status"] = "pending"
        cab["steps"] = []
        cab["minpromo_path"] = None
        job["cabs"].append(cab)
        for aid in cab_acts:
            label = _ACTION_BY_ID[aid]["label"]
            plan = (_refresh_plan(
                info, include_detail, date_from, date_to,
                kinds=cab_plan.get("refresh_kinds"))
                if aid == "refresh" else None)
            _add_step(job, cab, aid, _flat_label(cab, label),
                      substeps_plan=plan)


def _worker(job_id: int, acts: list, scope: str, include_detail: bool,
            date_from=None, date_to=None,
            per_cab: Optional[dict] = None) -> None:
    job = _JOBS[job_id]
    db = SessionLocal()
    try:
        user = cabinet_service.seed_user(db)
        links = _resolve_cabinets(db, user, scope)
        if per_cab:
            wanted = {int(k) for k in per_cab.keys()}
            links = [info for info in links if info.id in wanted]

        # Предсоздать весь план: по связке и по выбранные действия в статусе
        # «ожидает». Главный сразу отображает, что будет происходить; когда
        # прогон дойдёт потом меняем это на шаги.
        _prefill_plan(job, links, acts, include_detail, date_from, date_to,
                      per_cab=per_cab)

        for info in links:
            cab = next(c for c in job["cabs"] if c["id"] == info.id)
            cab["status"] = "running"

            def _step_of(action_id: str) -> dict:
                return next(s for s in cab["steps"] if s["action"] == action_id)

            pinned = False
            cab_plan = (per_cab or {}).get(info.id) or {}
            cab_acts = [a for a in (cab_plan.get("actions") or acts) if a in _ACTION_BY_ID]
            try:
                apply_search_path(db, info.schema)
                pin_search_path(db, info.schema)
                pinned = True
            except Exception as e:  # noqa: BLE001
                for aid in cab_acts:
                    st = next((x for x in cab["steps"] if x["action"] == aid), None)
                    if not st:
                        continue
                    st["status"] = "failed"
                    st["error"] = f"Не удалось подключить схему: {e}"[:300]
                    job["failed"] += 1
                cab["status"] = "failed"
                db.rollback()
                continue

            db._active_info = info
            try:
                settings = _settings(db, info)
                for aid in cab_acts:
                    step = next((x for x in cab["steps"] if x["action"] == aid), None)
                    if not step:
                        continue
                    if aid == "refresh":
                        kinds = cab_plan.get("refresh_kinds")
                        _run_step(
                            job, step,
                            lambda k=kinds: _do_refresh(
                                info, include_detail, step, kinds=k))
                    elif aid == "promotions":
                        _run_step(job, step, lambda: _do_promotions(db, info))
                    elif aid == "recalc":
                        _run_step(job, step, lambda: _do_recalc(db, info, settings))
                    elif aid == "apply":
                        _run_step(job, step, lambda: _do_apply(db, info, settings))
                    elif aid == "minpromo":
                        _run_step(
                            job, step,
                            lambda: _do_minpromo(db, info, settings, job_id))
                        if step["status"] == "ok":
                            cab["minpromo_path"] = str(
                                _MINPROMO_DIR / f"job{job_id}" / f"minpromo_{info.id}.xlsx")
                    elif aid == "analytics":
                        _run_step(
                            job, step,
                            lambda: _do_analytics(db, info, date_from, date_to))
                    elif aid == "detail_check":
                        _run_step(
                            job, step,
                            lambda: _do_detail_check(
                                db, info, date_from, date_to, step))
                    elif aid == "packing":
                        _run_step(
                            job, step,
                            lambda: _do_packing(db, info, date_from, date_to))
            except Exception as e:  # noqa: BLE001
                cab["status"] = "failed"
                cab.setdefault("error", str(e)[:300])
            else:
                cab["status"] = ("failed"
                                 if any(s["status"] == "failed" for s in cab["steps"])
                                 else "done")
            finally:
                if pinned:
                    _reset_search_path(db)
    except Exception as e:  # noqa: BLE001 — непредвиденный сбой не должен молча давать «done»
        msg = str(e)[:300]
        for cab in job["cabs"]:
            for step in cab["steps"]:
                if step.get("status") in ("pending", "running"):
                    step["status"] = "failed"
                    step["error"] = msg
                    job["failed"] += 1
        if not job["steps"]:
            job["steps"].append({
                "action": "", "label": "Прогон прерван", "cab_id": None,
                "status": "failed", "rows": 0, "note": "", "error": msg,
            })
            job["failed"] += 1
    finally:
        _reset_search_path(db)
        db.close()
        # Статус фиксируем по смене поля и шаги: чтобы увидел «done»
        # только после обработки уже лежит в БД (готово для истории).
        finished_at = _now()
        snapshot = _state(job)
        snapshot["status"] = "done"
        snapshot["finished_at"] = finished_at
        _persist_finish(job, "done", finished_at, snapshot)
        job["status"] = "done"
        job["finished_at"] = finished_at
