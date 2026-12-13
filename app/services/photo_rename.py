# -*- coding: utf-8 -*-
"""«Размножить имена → переименовать фото в папке».

Генератор на вкладке уже умеет делать имена ``<артикул>-<n>.JPG``. Здесь —
вторая половина: взять папку с фото, сопоставить их с этими именами один к
одному и переименовать файлы **на месте**.

Почему это отдельный сервис, а не «просто os.rename в цикле»:

- порядок фото должен быть предсказуемым — естественная сортировка, как в
  Проводнике (``IMG_2`` раньше ``IMG_10``), а не лексикографическая;
- расширение остаётся родным: ``photo.jpeg`` → ``ART-1.jpeg``, потому что
  список имён всегда оканчивается на ``.JPG``, а PNG с таким расширением
  станет «битым»;
- имена проверяются до операции: количество, дубликаты без учёта регистра,
  запрещённые символы, зарезервированные имена Windows, длина пути, занятые
  цели. При любой проблеме файлы не трогаются;
- переименование идёт в два прохода через временные имена: иначе обмен
  ``A↔B`` или цепочка ``A→B, B→C`` ломается о существующую цель;
- при ошибке на любом файле всё откатывается, а успешная операция пишется в
  журнал ``data/rename/journal.json`` (не в папку с фото — чтобы файл не уехал
  в облачную синхронизацию) и её можно отменить.

Журнал хранит только имена файлов и путь папки; никаких секретов.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Optional, Sequence

from app.config import BASE_DIR

log = logging.getLogger(__name__)

#: Что считаем фотографией при переименовании (как в ретуши).
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
#: Журнал последних операций — вне папки с фото (data/ в .gitignore).
JOURNAL_PATH = BASE_DIR / "data" / "rename" / "journal.json"
JOURNAL_LIMIT = 50
#: Ограничения Windows на имя и полный путь.
MAX_NAME_LEN = 255
MAX_PATH_LEN = 259
RESERVED_BASENAMES = (
    {"con", "prn", "aux", "nul"}
    | {"com%d" % i for i in range(1, 10)}
    | {"lpt%d" % i for i in range(1, 10)}
)
INVALID_CHARS = set('<>:"/\\|?*')

_LOCK = threading.RLock()


def natural_key(name: str) -> list:
    """Ключ естественной сортировки: ``IMG_2`` раньше ``IMG_10``.

    Части-цифры сравниваются как числа, остальное — без учёта регистра.
    Кортежи одной формы, поэтому смешанные имена не падают при сравнении.
    """
    return [
        (0, int(part), "") if part.isdigit() else (1, 0, part.casefold())
        for part in re.split(r"(\d+)", name)
    ]


def normalize_folder(raw: object) -> Optional[Path]:
    """Путь из UI: убрать кавычки/пробелы, раскрыть ``~``; пусто → ``None``."""
    text = str(raw or "").strip().strip('"').strip("'").strip()
    if not text:
        return None
    return Path(text).expanduser()


def list_photos(folder: Path) -> tuple[list[Path], int, int]:
    """Фото верхнего уровня в порядке естественной сортировки.

    Возвращает ``(фото, пропущено_файлов, подпапок)``. В подпапки не заходим:
    переименование в заданной папке не должно задевать «Готовые» и архивы.
    """
    photos: list[Path] = []
    skipped = 0
    dirs = 0
    for entry in folder.iterdir():
        try:
            if entry.is_dir():
                dirs += 1
            elif entry.is_file() and entry.suffix.lower() in IMAGE_EXT:
                photos.append(entry)
            else:
                skipped += 1
        except OSError:
            skipped += 1
    photos.sort(key=lambda p: natural_key(p.name))
    return photos, skipped, dirs


def target_name(raw_name: str, suffix: str) -> str:
    """Имя из списка + родное расширение исходника.

    ``Path(...).stem`` отбрасывает расширение из списка (``.JPG``), поэтому
    ``photo.jpeg`` получает ``ART-1.jpeg``, а не поддельный ``.JPG``.
    """
    return Path(str(raw_name).strip()).stem + suffix


def _target_problem(name: str, folder: Path) -> str:
    """Причина, по которой Windows не примет такое имя (пустая строка — ок)."""
    if not name or name in (".", ".."):
        return "пустое имя"
    if len(name) > MAX_NAME_LEN:
        return "слишком длинное имя (> %d)" % MAX_NAME_LEN
    if "/" in name or "\\" in name:
        return "имя содержит путь"
    bad = sorted({c for c in name if c in INVALID_CHARS or ord(c) < 32})
    if bad:
        return "запрещённые символы: " + " ".join(repr(c) for c in bad)
    if name.endswith("."):
        return "точка в конце имени"
    suffix = Path(name).suffix
    stem = name[:-len(suffix)] if suffix else name
    if stem != stem.rstrip(" .") or not stem.strip():
        return "пробел или точка в конце имени"
    if name.split(".")[0].strip().casefold() in RESERVED_BASENAMES:
        return "зарезервированное имя Windows"
    if len(str(folder / name)) > MAX_PATH_LEN:
        return "слишком длинный путь"
    return ""


def _folder_key(folder: Path) -> str:
    """Ключ папки для журнала (Windows не различает регистр в путях)."""
    return os.path.normcase(str(folder.resolve()))


# ------------------------------------------------------------------ журнал


def _load_journal() -> list:
    try:
        data = json.loads(JOURNAL_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _save_journal(entries: list) -> bool:
    try:
        JOURNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = JOURNAL_PATH.with_name(JOURNAL_PATH.name + ".tmp")
        tmp.write_text(
            json.dumps(entries, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        os.replace(tmp, JOURNAL_PATH)
        return True
    except OSError as exc:
        log.warning("Не удалось сохранить журнал переименований: %s", exc)
        return False


def _journal_last(folder: Path) -> Optional[dict]:
    key = _folder_key(folder)
    for entry in reversed(_load_journal()):
        if os.path.normcase(str(entry.get("folder") or "")) == key:
            return entry
    return None


def _journal_add(folder: Path, mapping: list) -> bool:
    entries = _load_journal()
    entries.append({
        "id": uuid.uuid4().hex[:12],
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "folder": str(folder.resolve()),
        "mapping": mapping,
    })
    return _save_journal(entries[-JOURNAL_LIMIT:])


def _journal_remove(entry: dict) -> None:
    entries = [e for e in _load_journal() if e.get("id") != entry.get("id")]
    _save_journal(entries)


def can_undo(folder: Optional[Path]) -> bool:
    """Можно ли вернуть прежние имена: последняя запись журнала ещё в силе."""
    if folder is None or not folder.is_dir():
        return False
    entry = _journal_last(folder)
    if not entry:
        return False
    for old, new in entry.get("mapping") or []:
        if old == new:
            continue
        if not (folder / str(new)).is_file():
            return False
        if (folder / str(old)).exists():
            return False
    return True


# -------------------------------------------------------------------- план


def _empty_plan(raw_folder: object = "") -> dict:
    return {
        "folder": str(raw_folder or ""),
        "photos_count": 0,
        "names_count": 0,
        "pairs": [],
        "extra_photos": [],
        "missing_names": [],
        "invalid_names": [],
        "conflicts": [],
        "errors": [],
        "unchanged": 0,
        "already_renamed": False,
        "can_apply": False,
        "can_undo": False,
        "skipped_files": 0,
        "subfolders": 0,
    }


def build_plan(raw_folder: object, names: Sequence[str]) -> dict:
    """Что и как будет переименовано — без единого изменения на диске.

    Возвращает словарь для UI: пары «было → станет», расхождения, конфликты и
    флаг ``can_apply``. Переименование выполняется только при ``can_apply``.
    """
    plan = _empty_plan(raw_folder)
    folder = normalize_folder(raw_folder)
    if folder is None:
        plan["errors"].append("Укажите папку с фото")
        return plan
    plan["folder"] = str(folder)
    if not folder.is_dir():
        plan["errors"].append("Папка не найдена: %s" % folder)
        return plan

    try:
        photos, skipped, dirs = list_photos(folder)
    except OSError as exc:
        plan["errors"].append("Не удалось прочитать папку: %s" % exc)
        return plan

    clean_names = [str(n).strip() for n in names if str(n).strip()]
    plan.update(
        photos_count=len(photos),
        names_count=len(clean_names),
        skipped_files=skipped,
        subfolders=dirs,
    )
    plan["can_undo"] = can_undo(folder)
    if not clean_names:
        plan["errors"].append("Не переданы имена для переименования")
        return plan
    if not photos:
        plan["errors"].append("В папке нет изображений (JPG, PNG, WEBP)")
        return plan

    count = min(len(photos), len(clean_names))
    pairs = []
    for index in range(count):
        photo = photos[index]
        name = target_name(clean_names[index], photo.suffix)
        pairs.append({
            "from": photo.name,
            "to": name,
            "changed": photo.name != name,
        })
    plan["pairs"] = pairs
    if len(clean_names) > len(photos):
        plan["missing_names"] = clean_names[len(photos):]
    if len(photos) > len(clean_names):
        plan["extra_photos"] = [p.name for p in photos[len(clean_names):]]
    plan["unchanged"] = sum(1 for p in pairs if not p["changed"])

    try:
        existing = {entry.name.casefold(): entry.name for entry in folder.iterdir()}
    except OSError as exc:
        plan["errors"].append("Не удалось прочитать папку: %s" % exc)
        return plan
    sources = {p.name.casefold() for p in photos}
    targets: dict[str, str] = {}
    for pair in pairs:
        name = pair["to"]
        problem = _target_problem(name, folder)
        if problem:
            plan["invalid_names"].append({
                "file": pair["from"], "name": name, "reason": problem,
            })
            continue
        key = name.casefold()
        if key in targets:
            plan["conflicts"].append(
                "«%s»: имя повторяется (уже у «%s»)" % (name, targets[key])
            )
            continue
        targets[key] = pair["from"]
        if key in existing and key not in sources:
            plan["conflicts"].append(
                "«%s»: уже есть в папке («%s»)" % (name, existing[key])
            )

    plan["already_renamed"] = bool(pairs) and (
        plan["unchanged"] == len(pairs)
        and not plan["missing_names"]
        and not plan["extra_photos"]
        and not plan["invalid_names"]
        and not plan["conflicts"]
    )
    plan["can_apply"] = bool(
        pairs
        and not plan["errors"]
        and not plan["missing_names"]
        and not plan["extra_photos"]
        and not plan["invalid_names"]
        and not plan["conflicts"]
        and not plan["already_renamed"]
    )
    return plan


def plan_messages(plan: dict) -> list[str]:
    """Короткие причины, по которым ``can_apply`` выключен (для API/UI)."""
    messages: list[str] = list(plan.get("errors") or [])
    photos = int(plan.get("photos_count") or 0)
    names = int(plan.get("names_count") or 0)
    if plan.get("extra_photos") or plan.get("missing_names"):
        if photos > names:
            messages.append(
                "Фото больше, чем имён: %d фото и %d имён — лишние: %s"
                % (photos, names, ", ".join(plan["extra_photos"]))
            )
        else:
            messages.append(
                "Имён больше, чем фото: %d фото и %d имён — без фото остались: %s"
                % (photos, names, ", ".join(plan["missing_names"]))
            )
    for item in plan.get("invalid_names") or []:
        messages.append("«%s» → «%s»: %s" % (
            item.get("file", ""), item.get("name", ""), item.get("reason", ""),
        ))
    messages.extend(plan.get("conflicts") or [])
    return messages


# ------------------------------------------------------------- переименование


def _move(src: Path, dst: Path) -> None:
    """Отдельная обёртка: в тестах подменяется, чтобы проверить откат."""
    src.rename(dst)


def _rollback(finals: list, moved: list) -> list[str]:
    """Вернуть файлы туда, где они были до операции. Возвращает ошибки."""
    errors: list[str] = []
    for tmp, dst in reversed(finals):
        try:
            if dst.exists() and not tmp.exists():
                _move(dst, tmp)
        except OSError as exc:
            errors.append("откат «%s»: %s" % (dst.name, exc))
    for src, tmp in reversed(moved):
        try:
            if tmp.exists() and not src.exists():
                _move(tmp, src)
        except OSError as exc:
            errors.append("откат «%s»: %s" % (tmp.name, exc))
    return errors


def _rename_pairs(folder: Path, pairs: list) -> dict:
    """Двухфазное переименование ``[(старое, новое)]`` с откатом при ошибке.

    Первый проход уводит все исходники на уникальные временные имена, второй —
    на целевые. Так неважно, что цель одного файла сейчас занята другим
    исходником (обмен ``A↔B`` и цепочки работают).
    """
    token = uuid.uuid4().hex[:8]
    moved: list[tuple[Path, Path]] = []
    finals: list[tuple[Path, Path]] = []
    try:
        for index, (old, _new) in enumerate(pairs):
            src = folder / old
            tmp = folder / (".__rename_%s_%d%s" % (token, index, src.suffix))
            _move(src, tmp)
            moved.append((src, tmp))
        for (old, new), (src, tmp) in zip(pairs, moved):
            _move(tmp, folder / new)
            finals.append((tmp, folder / new))
    except OSError as exc:
        errors = ["Не удалось переименовать: %s" % exc]
        errors.extend(_rollback(finals, moved))
        return {"renamed": 0, "errors": errors, "rolled_back": len(errors) == 1}
    return {"renamed": len(pairs), "errors": [], "rolled_back": False}


def apply_plan(raw_folder: object, names: Sequence[str]) -> dict:
    """Переименовать фото по именам. План пересчитывается здесь же.

    Ничего не меняет, если план не готов (расхождение количества, конфликты,
    запрещённые имена): так UI не может обойти проверки повторным запросом.
    """
    with _LOCK:
        folder = normalize_folder(raw_folder)
        plan = build_plan(raw_folder, names)
        if folder is None or not plan["can_apply"]:
            return {
                "ok": False,
                "renamed": 0,
                "rolled_back": False,
                "errors": plan_messages(plan) or ["Переименование невозможно"],
                "journal_saved": False,
                "can_undo": bool(plan.get("can_undo")),
            }
        active = [
            (p["from"], p["to"]) for p in plan["pairs"] if p["changed"]
        ]
        result = _rename_pairs(folder, active)
        if result["errors"]:
            return {
                "ok": False,
                "renamed": result["renamed"],
                "rolled_back": result["rolled_back"],
                "errors": result["errors"],
                "journal_saved": False,
                "can_undo": can_undo(folder),
            }
        saved = _journal_add(folder, [[old, new] for old, new in active])
        log.info(
            "Переименовано %d фото в %s (журнал: %s)",
            result["renamed"], folder, "да" if saved else "нет",
        )
        return {
            "ok": True,
            "renamed": result["renamed"],
            "rolled_back": False,
            "errors": [],
            "journal_saved": saved,
            "can_undo": saved,
        }


def undo(raw_folder: object) -> dict:
    """Вернуть имена из последней записи журнала этой папки."""
    with _LOCK:
        folder = normalize_folder(raw_folder)
        if folder is None:
            return {"ok": False, "restored": 0, "errors": ["Укажите папку с фото"]}
        if not folder.is_dir():
            return {
                "ok": False, "restored": 0,
                "errors": ["Папка не найдена: %s" % folder],
            }
        entry = _journal_last(folder)
        if not entry:
            return {
                "ok": False, "restored": 0,
                "errors": ["Нет истории переименований для этой папки"],
            }
        active = [
            (str(new), str(old))
            for old, new in (entry.get("mapping") or [])
            if str(old) != str(new)
        ]
        errors = []
        for new, old in active:
            if not (folder / new).is_file():
                errors.append("Нет файла «%s» — отмена невозможна" % new)
            elif (folder / old).exists():
                errors.append("Имя «%s» уже занято" % old)
        if errors:
            return {"ok": False, "restored": 0, "errors": errors}
        result = _rename_pairs(folder, active)
        if result["errors"]:
            return {
                "ok": False,
                "restored": 0,
                "rolled_back": result["rolled_back"],
                "errors": result["errors"],
            }
        _journal_remove(entry)
        log.info("Отменено переименование %d фото в %s", result["renamed"], folder)
        return {"ok": True, "restored": result["renamed"], "errors": []}
