# -*- coding: utf-8 -*-
"""Сборка строк Ozon из спецификации WB по профилю переноса (T-106).

Модуль ничего не пишет на диск: он превращает прочитанные WB-строки в набор
значений по колонкам шаблона Ozon, проверяет обязательные поля, справочники,
уникальность артикулов и баркодов и формирует текстовый отчёт. Запись в xlsx —
в :mod:`writer`.
"""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .converters import ConversionError, ConvertContext, convert
from .ozon_template import OzonTemplate
from .wb_spec import WbSpec
from .xlsx_lite import normalize_header

PROFILES_DIR = Path(__file__).with_name("profiles")

#: Сколько примеров ошибок показывать в отчёте на одну группу.
_REPORT_EXAMPLES = 5


class TransferError(ValueError):
    """Перенос невозможен (нет профиля, колонок и т.п.)."""


@dataclass
class Issue:
    level: str  # "error" | "warning" | "info"
    message: str
    target: str = ""
    card: str = ""
    row: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "message": self.message,
            "target": self.target,
            "card": self.card,
            "row": self.row,
        }


@dataclass
class RowResult:
    source_row: int
    card_key: str
    values: dict[int, Any]
    issues: list[Issue] = field(default_factory=list)
    offer_id: str = ""
    barcode: str = ""
    size: str = ""

    @property
    def ok(self) -> bool:
        return not any(i.level == "error" for i in self.issues)


@dataclass
class CardResult:
    key: str
    rows: list[RowResult] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    has_photo: bool = False


@dataclass
class BuildResult:
    profile: dict[str, Any]
    template: OzonTemplate
    source: WbSpec
    cards: list[CardResult]
    rows: list[RowResult]
    issues: list[Issue]
    include_invalid: bool = False

    @property
    def written_rows(self) -> list[RowResult]:
        return [r for r in self.rows if r.ok or self.include_invalid]

    @property
    def skipped_rows(self) -> list[RowResult]:
        return [r for r in self.rows if not (r.ok or self.include_invalid)]

    def summary(self) -> dict[str, Any]:
        cards = len(self.cards)
        variants = len(self.rows)
        written = len(self.written_rows)
        errors = sum(1 for i in self.issues if i.level == "error")
        warnings = sum(1 for i in self.issues if i.level == "warning")
        photo_missing = [c.key for c in self.cards if not c.has_photo]
        return {
            "cards": cards,
            "variants": variants,
            "written": written,
            "skipped": variants - written,
            "errors": errors,
            "warnings": warnings,
            "photo_missing": photo_missing,
            "photo_missing_count": len(photo_missing),
        }

    def filled_counts(self) -> dict[str, int]:
        """По скольким записанным строкам заполнена каждая колонка."""
        counts: dict[str, int] = {}
        for row in self.written_rows:
            for col, value in row.values.items():
                if value not in (None, ""):
                    name = normalize_header(self.template.column_header(col))
                    counts[name] = counts.get(name, 0) + 1
        return counts

    def report_text(self) -> str:
        return _render_report(self)


# ── профиль ─────────────────────────────────────────────────────────────────

def load_profile(profile_id: str = "dzhinsy") -> dict[str, Any]:
    path = PROFILES_DIR / f"{profile_id}.json"
    if not path.is_file():
        raise TransferError(f"Профиль переноса «{profile_id}» не найден")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TransferError(f"Не удалось прочитать профиль «{profile_id}»: {exc}") from exc
    if not isinstance(data, dict) or not data.get("fields"):
        raise TransferError(f"Профиль «{profile_id}» пуст или повреждён")
    return data


def list_profiles() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for path in sorted(PROFILES_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({
            "id": str(data.get("id") or path.stem),
            "title": str(data.get("title") or path.stem),
            "category": str((data.get("template") or {}).get("category") or ""),
        })
    return out


# ── разбор строк ────────────────────────────────────────────────────────────

def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).replace("\u00a0", " ").strip()


def _source_values(source: WbSpec, row: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for col, text in source.header_texts.items():
        values[normalize_header(text)] = row.get(f"c{col}")
    return values


def _group_rows(source: WbSpec, key_header: str) -> "OrderedDict[str, list[dict[str, Any]]]":
    col = source.headers.get(normalize_header(key_header))
    if not col:
        raise TransferError(f"В спецификации WB нет колонки «{key_header}»")
    groups: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for row in source.rows:
        key = _text(row.get(f"c{col}"))
        if not key:
            continue
        groups.setdefault(key, []).append(row)
    return groups


def _field_value(
    field: dict[str, Any],
    source_values: dict[str, Any],
    card_key: str,
    template: OzonTemplate,
    profile: dict[str, Any],
) -> tuple[Any, bool]:
    """Значение поля и признак «источник пуст».

    Пустое значение — не ошибка: незаполненные необязательные поля просто
    остаются пустыми. Решение об ошибке принимает вызывающий код.
    """
    if "const" in field:
        return field["const"], False
    source = str(field.get("source") or "")
    raw = source_values.get(normalize_header(source)) if source else None
    if _text(raw) == "" and field.get("fallback_source"):
        raw = source_values.get(normalize_header(field["fallback_source"]))
        multiplier = field.get("fallback_multiplier")
        if multiplier and _text(raw) != "":
            try:
                raw = float(str(raw).replace(",", ".")) * float(multiplier)
            except (TypeError, ValueError):
                pass
    # Конвертеры без источника (offer_id, card_key) собирают значение из других
    # полей строки, поэтому пустой raw для них — норма.
    if _text(raw) == "" and source:
        return None, True
    ctx = ConvertContext(
        template=template,
        profile=profile,
        source_values=source_values,
        card_key=card_key,
        field=field,
    )
    return convert(field, raw, ctx), False


def _row_issues(
    row: RowResult,
    target_columns: dict[str, int],
    required_targets: list[str],
    non_blocking: set[str],
    template: OzonTemplate,
) -> None:
    for target in required_targets:
        if target in non_blocking:
            continue
        col = target_columns.get(target)
        value = row.values.get(col) if col else None
        if value in (None, ""):
            row.issues.append(Issue(
                "error",
                f"не заполнено обязательное поле «{target}»",
                target=target,
                card=row.card_key,
                row=row.source_row,
            ))
    # Максимальное число значений в справочниках (страховка после конвертеров).
    for target, col in target_columns.items():
        value = row.values.get(col)
        if value in (None, ""):
            continue
        limit = template.max_values(target)
        if limit and isinstance(value, str) and value.count(";") + 1 > limit:
            row.issues.append(Issue(
                "error",
                f"«{target}»: значений больше {limit}",
                target=target,
                card=row.card_key,
                row=row.source_row,
            ))


def build_rows(
    source: WbSpec,
    template: OzonTemplate,
    profile: dict[str, Any],
    include_invalid: bool = False,
) -> BuildResult:
    """Собрать строки Ozon и проверить их. Ничего не пишет на диск."""
    key_header = str(profile.get("card_key") or "Артикул продавца")
    groups = _group_rows(source, key_header)

    required_targets = [str(t) for t in (profile.get("required_targets") or [])]
    required_set = set(required_targets)

    all_issues: list[Issue] = []
    target_columns: dict[str, int] = {}
    for field_spec in profile.get("fields") or []:
        target = str(field_spec.get("target") or "")
        if not target:
            continue
        col = template.column(target)
        if col is None:
            msg = f"В шаблоне Ozon нет колонки «{target}» — поле пропущено (шаблон не содержит эту колонку)"
            issue = Issue("warning", msg, target=target)
            if target in required_set:
                raise TransferError(
                    f"В шаблоне Ozon нет обязательной колонки «{target}» — шаблон изменился, перенос невозможен"
                )
            all_issues.append(issue)
            continue
        target_columns[target] = col

    non_blocking = {str(t) for t in (profile.get("non_blocking_missing") or [])}
    cards: list[CardResult] = []
    rows: list[RowResult] = []

    barcode_seen: dict[str, RowResult] = {}
    offer_seen: dict[str, RowResult] = {}

    for card_key, group in groups.items():
        card = CardResult(key=card_key)
        photo_values = [
            _text(source.value(r, str(profile.get("photo_source") or "Фото")))
            for r in group
        ]
        card.has_photo = any(photo_values)
        if not card.has_photo:
            issue = Issue(
                "warning",
                "у товара нет фото WB — главное фото нужно догрузить в Ozon",
                target=str(profile.get("photo_target") or "Ссылка на главное фото"),
                card=card_key,
            )
            card.issues.append(issue)
            all_issues.append(issue)

        for raw_row in group:
            source_row = int(raw_row.get("_row") or 0)
            values: dict[int, Any] = {}
            row = RowResult(source_row=source_row, card_key=card_key, values=values)
            src = _source_values(source, raw_row)
            for field_spec in profile.get("fields") or []:
                target = str(field_spec.get("target") or "")
                col = target_columns[target]
                try:
                    value, empty = _field_value(field_spec, src, card_key, template, profile)
                except ConversionError as exc:
                    row.issues.append(Issue(
                        "error",
                        str(exc),
                        target=str(exc.field or target),
                        card=card_key,
                        row=source_row,
                    ))
                    continue
                if empty:
                    continue
                values[col] = value

            row.offer_id = _text(src.get(normalize_header("Артикул продавца")))
            row.barcode = _text(src.get(normalize_header("Баркоды")))
            row.size = _text(src.get(normalize_header("Размер")))
            _row_issues(row, target_columns, required_targets, non_blocking, template)

            # Уникальность артикула и баркода.
            article_col = target_columns.get("Артикул")
            offer = _text(values.get(article_col)) if article_col else ""
            if offer:
                if offer in offer_seen:
                    first = offer_seen[offer]
                    row.issues.append(Issue(
                        "error",
                        f"артикул «{offer}» повторяется (строка {first.source_row})",
                        target="Артикул",
                        card=card_key,
                        row=source_row,
                    ))
                else:
                    offer_seen[offer] = row
            if row.barcode:
                if row.barcode in barcode_seen:
                    first = barcode_seen[row.barcode]
                    row.issues.append(Issue(
                        "error",
                        f"баркод {row.barcode} повторяется (строка {first.source_row})",
                        target="Штрихкод (Серийный номер / EAN)",
                        card=card_key,
                        row=source_row,
                    ))
                else:
                    barcode_seen[row.barcode] = row
                digits = re.sub(r"\D", "", row.barcode)
                if len(digits) not in (8, 12, 13, 14):
                    row.issues.append(Issue(
                        "warning",
                        f"баркод {row.barcode}: {len(digits)} цифр (обычно 12–14)",
                        target="Штрихкод (Серийный номер / EAN)",
                        card=card_key,
                        row=source_row,
                    ))
            else:
                row.issues.append(Issue(
                    "error",
                    "пустой баркод",
                    target="Штрихкод (Серийный номер / EAN)",
                    card=card_key,
                    row=source_row,
                ))

            card.rows.append(row)
            rows.append(row)

        cards.append(card)

    # Повторы размеров внутри карточки: одинаковый base+size даёт один offer_id.
    for card in cards:
        seen_sizes: dict[str, RowResult] = {}
        for row in card.rows:
            if not row.size:
                continue
            key = row.size.casefold()
            if key in seen_sizes:
                row.issues.append(Issue(
                    "error",
                    f"размер «{row.size}» повторяется в карточке",
                    target="Размер производителя",
                    card=card.key,
                    row=row.source_row,
                ))
            else:
                seen_sizes[key] = row

    all_issues = [i for card in cards for i in card.issues]
    all_issues.extend(i for row in rows for i in row.issues)
    _add_skip_warnings(profile, source, template, all_issues)
    return BuildResult(
        profile=profile,
        template=template,
        source=source,
        cards=cards,
        rows=rows,
        issues=all_issues,
        include_invalid=include_invalid,
    )


def _add_skip_warnings(
    profile: dict[str, Any],
    source: WbSpec,
    template: OzonTemplate,
    issues: list[Issue],
) -> None:
    """Предупреждения о том, что осознанно не переносится."""
    for spec in profile.get("warnings") or []:
        kind = str(spec.get("kind") or "")
        reason = str(spec.get("reason") or "")
        if kind == "skip_target":
            target = str(spec.get("target") or "")
            if target and template.column(target) is not None:
                issues.append(Issue("warning", f"«{target}»: {reason}", target=target))
        elif kind == "skip_source":
            header = str(spec.get("source") or "")
            if header and normalize_header(header) in source.headers:
                issues.append(Issue("warning", f"«{header}»: {reason}"))


# ── отчёт ───────────────────────────────────────────────────────────────────

def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _render_report(result: BuildResult) -> str:
    summary = result.summary()
    lines: list[str] = []
    lines.append("Перенос спецификации Wildberries → Ozon")
    lines.append("")
    lines.append(f"Шаблон:       {result.template.path.name}")
    lines.append(f"Спецификация: {result.source.path.name}")
    lines.append(f"Категория:    {result.template.category}")
    lines.append("")
    lines.append(
        f"Карточек: {summary['cards']}, вариантов: {summary['variants']}, "
        f"записано строк: {summary['written']}, пропущено: {summary['skipped']}"
    )
    lines.append("")

    counts = result.filled_counts()
    lines.append("Заполнение по полям (строк с значением):")
    for field_spec in result.profile.get("fields") or []:
        target = str(field_spec.get("target") or "")
        lines.append(f"  {target}: {counts.get(normalize_header(target), 0)}")
    lines.append("")

    if summary["photo_missing"]:
        lines.append(
            f"Без фото WB: {summary['photo_missing_count']} "
            f"{_plural(summary['photo_missing_count'], 'карточка', 'карточки', 'карточек')}"
        )
        for key in summary["photo_missing"]:
            lines.append(f"  - {key}")
        lines.append("")

    warnings = [i for i in result.issues if i.level == "warning"]
    if warnings:
        lines.append("Предупреждения:")
        for issue in _dedupe_issues(warnings):
            lines.append(f"  - {issue.message}" + (f" [{issue.card}]" if issue.card else ""))
        lines.append("")

    errors = [i for i in result.issues if i.level == "error"]
    if errors:
        lines.append(f"Ошибки ({len(errors)}):")
        by_message: "OrderedDict[str, list[Issue]]" = OrderedDict()
        for issue in errors:
            by_message.setdefault(issue.message, []).append(issue)
        for message, items in by_message.items():
            rows = ", ".join(str(i.row) for i in items[:_REPORT_EXAMPLES])
            more = "" if len(items) <= _REPORT_EXAMPLES else f" и ещё {len(items) - _REPORT_EXAMPLES}"
            lines.append(f"  - {message}: строки {rows}{more}")
        lines.append("")
    else:
        lines.append("Ошибок нет.")
        lines.append("")

    if summary["skipped"]:
        lines.append(
            "Пропущенные строки (по умолчанию в файл не попадают):"
        )
        for row in result.skipped_rows[:50]:
            reasons = "; ".join(i.message for i in row.issues if i.level == "error")
            lines.append(f"  - строка {row.source_row} ({row.card_key}): {reasons}")
        if len(result.skipped_rows) > 50:
            lines.append(f"  … и ещё {len(result.skipped_rows) - 50}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _dedupe_issues(issues: Iterable[Issue]) -> list[Issue]:
    seen: set[str] = set()
    out: list[Issue] = []
    for issue in issues:
        key = issue.message + "|" + issue.card
        if key in seen:
            continue
        seen.add(key)
        out.append(issue)
    return out
