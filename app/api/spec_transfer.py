# -*- coding: utf-8 -*-
"""T-106: перенос спецификации Wildberries в шаблон Ozon (/api/spec-transfer/*).

Сценарий: пользователь выбирает папку внутри корня спецификаций, приложение
находит в ней шаблон Ozon и выгрузку WB, показывает предпросмотр и по команде
пишет заполненный xlsx и отчёт рядом с шаблоном.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api._common import get_db
from app.services import spec_transfer, storage_settings

router = APIRouter()

#: Идентификатор профиля — только безопасные символы (он же имя JSON-файла).
_PROFILE_RE = re.compile(r"^[a-z0-9_-]{1,64}$")


def _profile_id(payload: dict[str, Any]) -> str:
    profile_id = str(payload.get("profile") or "dzhinsy").strip()
    if not _PROFILE_RE.match(profile_id):
        raise HTTPException(status_code=400, detail="Некорректный профиль переноса")
    return profile_id


def _folder(payload: dict[str, Any], db: Session) -> Path:
    root = storage_settings.specs_root(db)
    try:
        return spec_transfer.resolve_folder(payload.get("folder"), root)
    except spec_transfer.SpecTransferError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _run(payload: dict[str, Any], db: Session, *, write: bool) -> dict[str, Any]:
    folder = _folder(payload, db)
    try:
        return spec_transfer.run(
            folder,
            profile_id=_profile_id(payload),
            template_name=str(payload.get("template") or "").strip(),
            source_name=str(payload.get("source") or "").strip(),
            include_invalid=bool(payload.get("include_invalid")),
            write=write,
            sample_rows=0 if write else 25,
        )
    except ValueError as exc:  # все ошибки сервиса — пользовательские
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/spec-transfer/profiles")
def api_spec_transfer_profiles():
    """Доступные алгоритмы переноса (v1 — «Джинсы»)."""
    return {"profiles": spec_transfer.list_profiles()}


@router.get("/spec-transfer/folders")
def api_spec_transfer_folders(
    path: str = Query("", description="Папка внутри корня спецификаций"),
    db: Session = Depends(get_db),
):
    """Подпапки и xlsx-файлы — для выбора папки в интерфейсе."""
    root = storage_settings.specs_root(db)
    try:
        folder = spec_transfer.resolve_folder(path, root)
    except spec_transfer.SpecTransferError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    items: list[dict[str, Any]] = []
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.casefold())
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Не удалось прочитать папку: {exc}") from exc

    files: list[dict[str, Any]] = []
    for entry in entries:
        try:
            if entry.is_dir():
                items.append({
                    "name": entry.name,
                    "path": str(entry),
                    "rel": os.path.relpath(str(entry), str(root)),
                })
            elif entry.is_file() and entry.suffix.lower() == ".xlsx" and not entry.name.startswith("~$"):
                files.append({
                    "name": entry.name,
                    "path": str(entry),
                    "size": entry.stat().st_size,
                })
        except OSError:
            continue

    parent = None
    try:
        if folder.resolve() != Path(root).resolve():
            parent = os.path.relpath(str(folder.parent), str(root))
    except OSError:
        parent = None

    return {
        "root": root,
        "folder": str(folder),
        "rel": os.path.relpath(str(folder), str(root)),
        "parent": parent,
        "folders": items,
        "files": files,
    }


@router.post("/spec-transfer/scan")
def api_spec_transfer_scan(payload: dict = Body(...), db: Session = Depends(get_db)):
    """Найти шаблон и спецификацию в папке, проверить совместимость."""
    folder = _folder(payload, db)
    try:
        return spec_transfer.scan(folder, profile_id=_profile_id(payload))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/spec-transfer/preview")
def api_spec_transfer_preview(payload: dict = Body(...), db: Session = Depends(get_db)):
    """Показать, что будет записано, ничего не записывая."""
    return _run(payload, db, write=False)


@router.post("/spec-transfer/build")
def api_spec_transfer_build(payload: dict = Body(...), db: Session = Depends(get_db)):
    """Заполнить шаблон и сохранить результат рядом с ним."""
    return _run(payload, db, write=True)


@router.get("/spec-transfer/download")
def api_spec_transfer_download(
    folder: str = Query("", description="Папка внутри корня спецификаций"),
    profile: str = Query("dzhinsy"),
    kind: str = Query("filled", pattern="^(filled|report)$"),
    db: Session = Depends(get_db),
):
    """Скачать заполненный шаблон или отчёт."""
    target_dir = _folder({"folder": folder}, db)
    try:
        outputs = spec_transfer.output_paths(target_dir, profile_id=profile)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    path = Path(outputs[kind])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Файл ещё не создан — сначала выполните перенос")
    media = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if kind == "filled"
        else "text/plain; charset=utf-8"
    )
    return FileResponse(path, media_type=media, filename=path.name)
