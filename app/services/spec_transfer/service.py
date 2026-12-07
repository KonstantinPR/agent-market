# -*- coding: utf-8 -*-
"""Сервис переноса WB → Ozon: поиск файлов в папке, запуск, сохранение (T-106)."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

from .ozon_template import OzonTemplate, TemplateError, load_template
from .transfer import BuildResult, TransferError, build_rows, list_profiles, load_profile
from .wb_spec import WbSpec, WbSpecError, load_wb_spec
from .writer import WriterError, copy_template, write_filled

#: Суффиксы наших результатов — их не берём в поиск исходников.
FILLED_SUFFIX = "_OZON_заполнено"
REPORT_SUFFIX = "_OZON_отчёт"

#: Имена, по которым WB-выгрузка узнаётся без чтения.
_WB_HINTS = ("одежда", "wildberries", "wb-", "wb_")


class SpecTransferError(ValueError):
    """Ошибка пользовательского сценария (папка, файлы, шаблон)."""


# ── файлы ───────────────────────────────────────────────────────────────────

def _is_source_candidate(path: Path) -> bool:
    if path.name.startswith("~$") or path.suffix.lower() != ".xlsx":
        return False
    return FILLED_SUFFIX not in path.stem and not path.name.startswith(".")


def _candidates(folder: Path) -> list[Path]:
    return sorted((p for p in folder.iterdir() if p.is_file() and _is_source_candidate(p)),
                  key=lambda p: p.name.casefold())


def _try_template(path: Path) -> Optional[OzonTemplate]:
    try:
        return load_template(path)
    except TemplateError:
        return None


def _try_source(path: Path, profile: dict[str, Any]) -> Optional[WbSpec]:
    source = profile.get("source") or {}
    try:
        return load_wb_spec(
            path,
            sheet_name=str(source.get("sheet") or "Товары"),
            required_headers=source.get("required_headers") or (),
            header_row=source.get("header_row") or None,
        )
    except WbSpecError:
        return None


def resolve_folder(raw: Any, specs_root: str) -> Path:
    """Папка спецификаций: пусто — корень; относительный путь — от корня."""
    text = str(raw or "").strip().strip('"')
    root = Path(specs_root)
    target = Path(text) if text else root
    if not target.is_absolute():
        target = root / target
    try:
        target = target.resolve()
    except OSError as exc:
        raise SpecTransferError(f"Некорректный путь: {exc}") from exc
    if not target.exists() or not target.is_dir():
        raise SpecTransferError(f"Папка не найдена: {target}")
    try:
        root_resolved = root.resolve()
    except OSError:
        root_resolved = root
    if target != root_resolved and root_resolved not in target.parents:
        raise SpecTransferError("Папка находится вне корня спецификаций")
    return target


def _find_pair(
    folder: Path,
    profile: dict[str, Any],
    template_name: str = "",
    source_name: str = "",
) -> tuple[Optional[OzonTemplate], Optional[WbSpec], list[str]]:
    notes: list[str] = []
    candidates = _candidates(folder)
    if not candidates:
        raise SpecTransferError(f"В папке нет xlsx-файлов: {folder}")

    templates: list[OzonTemplate] = []
    sources: list[WbSpec] = []
    for path in candidates:
        if template_name and path.name == template_name:
            tpl = _try_template(path)
            if tpl is None:
                raise SpecTransferError(f"Файл «{template_name}» не является шаблоном Ozon")
            templates.append(tpl)
            continue
        if source_name and path.name == source_name:
            spec = _try_source(path, profile)
            if spec is None:
                raise SpecTransferError(f"Файл «{source_name}» не является спецификацией WB")
            sources.append(spec)
            continue
        tpl = _try_template(path)
        if tpl is not None:
            templates.append(tpl)
            continue
        spec = _try_source(path, profile)
        if spec is not None:
            sources.append(spec)

    category = str((profile.get("template") or {}).get("category") or "").casefold()
    matching = [t for t in templates if t.category.casefold() == category]
    template = (matching or templates or [None])[0]
    if template is None:
        raise SpecTransferError(
            "Не найден шаблон Ozon (файл со скрытым листом configs)"
        )
    if not matching and templates:
        notes.append(
            f"Найден шаблон другой категории «{template.category}», "
            f"ожидалась «{profile.get('title')}»"
        )

    sources = [s for s in sources if s.path.resolve() != template.path.resolve()]
    if not sources:
        raise SpecTransferError("Не найдена спецификация Wildberries (лист «Товары»)")
    sources.sort(key=lambda s: (
        0 if any(h in s.path.name.casefold() for h in _WB_HINTS) else 1,
        -s.path.stat().st_mtime,
    ))
    return template, sources[0], notes


# ── сканирование ────────────────────────────────────────────────────────────

def scan(folder: Path, profile_id: str = "dzhinsy") -> dict[str, Any]:
    profile = load_profile(profile_id)
    template, source, notes = _find_pair(folder, profile)
    assert template is not None and source is not None
    status, compat_notes = template.compatibility(profile)
    notes.extend(compat_notes)
    ready = status != "incompatible"
    return {
        "folder": str(folder),
        "profile": {"id": profile.get("id"), "title": profile.get("title")},
        "template": {
            "name": template.path.name,
            "path": str(template.path),
            "category": template.category,
            "sheet": template.sheet_name,
            "first_data_row": template.first_data_row,
            "fingerprint": template.fingerprint,
            "status": status,
        },
        "source": {
            "name": source.path.name,
            "path": str(source.path),
            "sheet": source.sheet_name,
            "rows": len(source),
        },
        "ready": ready,
        "notes": notes,
        "outputs": _output_paths(template.path),
    }


def _output_paths(template_path: Path) -> dict[str, str]:
    filled = template_path.with_name(template_path.stem + FILLED_SUFFIX + ".xlsx")
    report = template_path.with_name(template_path.stem + REPORT_SUFFIX + ".txt")
    return {
        "filled": str(filled),
        "report": str(report),
        "filled_exists": filled.is_file(),
        "report_exists": report.is_file(),
    }


def output_paths(folder: Path, profile_id: str = "dzhinsy") -> dict[str, str]:
    """Пути результатов для папки (без запуска переноса)."""
    profile = load_profile(profile_id)
    template, _source, _notes = _find_pair(folder, profile)
    assert template is not None
    return _output_paths(template.path)


# ── запуск ──────────────────────────────────────────────────────────────────

def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def run(
    folder: Path,
    profile_id: str = "dzhinsy",
    template_name: str = "",
    source_name: str = "",
    include_invalid: bool = False,
    write: bool = True,
    sample_rows: int = 0,
) -> dict[str, Any]:
    """Выполнить перенос и (по умолчанию) записать xlsx + отчёт."""
    profile = load_profile(profile_id)
    template, source, notes = _find_pair(folder, profile, template_name, source_name)
    assert template is not None and source is not None

    status, compat_notes = template.compatibility(profile)
    notes.extend(compat_notes)
    if status == "incompatible":
        detail = "; ".join(compat_notes) or "структура не совпадает"
        raise SpecTransferError(f"Шаблон изменился, перенос невозможен: {detail}")

    build = build_rows(source, template, profile, include_invalid=include_invalid)
    summary = build.summary()
    report_text = build.report_text()
    if notes:
        report_text = "Примечания к шаблону:\n" + "\n".join(f"  - {n}" for n in notes) + "\n\n" + report_text

    outputs = _output_paths(template.path)
    result: dict[str, Any] = {
        "folder": str(folder),
        "profile": {"id": profile.get("id"), "title": profile.get("title")},
        "template": {
            "name": template.path.name,
            "category": template.category,
            "status": status,
            "fingerprint": template.fingerprint,
        },
        "source": {"name": source.path.name, "rows": len(source)},
        "summary": summary,
        "notes": notes,
        "report": report_text,
        "written": write and summary["written"] > 0,
        "outputs": outputs,
    }
    if sample_rows:
        result["sample"] = _sample_rows(build, sample_rows)
    if not write:
        return result

    if summary["written"] > 0:
        rows: list[dict[int, Any]] = []
        for number, row in enumerate(build.written_rows, start=1):
            values = dict(row.values)
            values[1] = number
            rows.append(values)
        try:
            write_filled(
                template.path,
                Path(outputs["filled"]),
                template.sheet_name,
                template.first_data_row,
                rows,
            )
        except WriterError as exc:
            raise SpecTransferError(f"Не удалось записать файл: {exc}") from exc
        result["outputs"]["filled_exists"] = True
    else:
        try:
            copy_template(template.path, Path(outputs["filled"]))
        except OSError as exc:
            raise SpecTransferError(f"Не удалось скопировать шаблон: {exc}") from exc
        result["outputs"]["filled_exists"] = True

    _atomic_write_text(Path(outputs["report"]), report_text)
    result["outputs"]["report_exists"] = True
    return result


def _display_header(header: str) -> str:
    """Заголовок без маркера обязательности: реальный Ozon пишет «Артикул*»."""
    return re.sub(r"\s*\*+\s*$", "", str(header or "")).strip()


def _sample_rows(build: BuildResult, limit: int) -> list[dict[str, Any]]:
    """Первые строки результата с именами колонок — для предпросмотра в UI."""
    out: list[dict[str, Any]] = []
    for row in build.written_rows[:limit]:
        values = {
            _display_header(build.template.column_header(col)): value
            for col, value in sorted(row.values.items())
            if value not in (None, "")
        }
        out.append({
            "source_row": row.source_row,
            "card": row.card_key,
            "ok": row.ok,
            "values": values,
        })
    return out


__all__ = [
    "BuildResult",
    "SpecTransferError",
    "TransferError",
    "list_profiles",
    "output_paths",
    "run",
    "scan",
    "resolve_folder",
]
