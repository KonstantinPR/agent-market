# -*- coding: utf-8 -*-
"""Разбор Excel-шаблона Ozon (T-106).

Шаблон Ozon — обычная книга, но все правила импорта (список колонок, словари
значений, обязательность) лежат не в шапке, а в скрытых листах:

* ``configs`` — параметры книги и base64-JSON с описанием категории
  (``attributes``: ID, имя, тип, словарь значений, обязательность);
* ``validation`` — колонки допустимых значений для выпадающих списков
  (они подключены к листу через defined names ``name5``, ``name11``…).

Публичный API модуля:

* :func:`load_template` — прочитать шаблон и вернуть :class:`OzonTemplate`;
* :class:`OzonTemplate` — колонки, атрибуты, словари, отпечаток структуры;
* :class:`TemplateError` — файл не является шаблоном Ozon нужной категории
  либо структура несовместима.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .xlsx_lite import Sheet, Workbook, XlsxError, normalize_header, read_workbook

#: Служебное имя скрытого листа с настройками шаблона.
CONFIGS_SHEET = "configs"

#: Признак обязательного поля в строке подсказок (строка 3 шаблона).
_REQUIRED_MARK = "обязательное поле"


class TemplateError(ValueError):
    """Шаблон не подходит для переноса."""


def _norm(text: Any) -> str:
    """Нормализация имени/значения: регистр, ё, пробелы."""
    value = str(text or "").replace("ё", "е").replace("Ё", "Е")
    value = re.sub(r"\s+", " ", value).strip().casefold()
    return value


@dataclass(frozen=True)
class OzonAttribute:
    """Атрибут категории Ozon и его словарь значений."""

    id: int
    name: str
    type: str
    collection: bool
    max_values: int
    required: bool
    values: tuple[str, ...] = ()
    _index: dict[str, str] = field(default_factory=dict, repr=False, compare=False)

    def canonical(self, value: Any) -> Optional[str]:
        """Найти каноническое значение словаря (без учёта регистра/ё)."""
        if not self.values:
            return str(value).strip() if value is not None else None
        key = _norm(value)
        if not key:
            return None
        return self._index.get(key)


def _build_attribute(razdel: dict[str, Any]) -> OzonAttribute:
    lookup = razdel.get("LookupData") or {}
    raw_values = lookup.get("Values") or {}
    ordered = lookup.get("OrderedValueIDs") or []
    values: list[str] = []
    seen: set[str] = set()
    for value_id in ordered:
        item = raw_values.get(str(value_id))
        if not item:
            continue
        text = str(item.get("Value") or "").strip()
        if text and text not in seen:
            seen.add(text)
            values.append(text)
    if not values:
        for item in raw_values.values():
            text = str((item or {}).get("Value") or "").strip()
            if text and text not in seen:
                seen.add(text)
                values.append(text)
    index = {_norm(v): v for v in values}
    return OzonAttribute(
        id=int(razdel.get("ID") or 0),
        name=str(razdel.get("Name") or "").strip(),
        type=str(razdel.get("Type") or ""),
        collection=bool(razdel.get("IsCollection")),
        max_values=int(razdel.get("MaxValueCount") or 0),
        required=bool(razdel.get("IsRequired")),
        values=tuple(values),
        _index=index,
    )


@dataclass
class OzonTemplate:
    """Прочитанный шаблон: лист товаров, колонки и словари категории."""

    path: Path
    sheet_name: str
    category: str
    title_row: int
    first_data_row: int
    headers: dict[str, int]
    header_texts: dict[int, str]
    required_columns: frozenset[str]
    attributes: dict[str, OzonAttribute]
    column_attributes: dict[int, OzonAttribute]
    sheet_names: list[str]
    visible_sheets: list[str]
    fingerprint: str
    template_info: dict[str, Any]
    configs: dict[str, str]

    # ── поиск колонок/атрибутов ─────────────────────────────────────────────

    def column(self, name: Any) -> Optional[int]:
        return self.headers.get(normalize_header(name))

    def attribute(self, name: Any) -> Optional[OzonAttribute]:
        attr = self.attributes.get(normalize_header(name))
        if attr is not None:
            return attr
        col = self.column(name)
        return self.column_attributes.get(col) if col else None

    def column_header(self, col: int) -> str:
        return self.header_texts.get(col, "")

    def is_required(self, name: Any) -> bool:
        return normalize_header(name) in self.required_columns

    def max_values(self, name: Any) -> int:
        attr = self.attribute(name)
        return attr.max_values if attr else 0

    def canonical(self, name: Any, value: Any) -> Optional[str]:
        attr = self.attribute(name)
        if attr is None:
            return str(value).strip() if value is not None else None
        return attr.canonical(value)

    # ── совместимость ───────────────────────────────────────────────────────

    def compatibility(self, profile: dict[str, Any]) -> tuple[str, list[str]]:
        """Сверить шаблон с профилем переноса.

        Возвращает ``(status, notes)``:

        * ``ok`` — отпечаток совпал;
        * ``updated`` — структура совместима, но шаблон обновился;
        * ``incompatible`` — перенос невозможен.
        """
        notes: list[str] = []
        expected = profile.get("template") or {}
        expected_name = str(expected.get("category") or "").strip()
        if expected_name and _norm(expected_name) != _norm(self.category):
            notes.append(
                f"Категория шаблона «{self.category}», ожидалась «{expected_name}»"
            )
            return "incompatible", notes

        missing: list[str] = []
        for target in profile.get("required_targets") or []:
            if self.column(target) is None:
                missing.append(str(target))
        if missing:
            notes.append(
                "В шаблоне нет колонок: " + ", ".join(f"«{m}»" for m in missing)
            )
            return "incompatible", notes

        ids = expected.get("attribute_ids") or {}
        for name, expected_id in ids.items():
            attr = self.attribute(name)
            if attr is None:
                notes.append(f"Нет атрибута «{name}» — пропущен")
                continue
            if str(attr.id) != str(expected_id):
                notes.append(
                    f"Атрибут «{name}»: ID {attr.id}, ожидался {expected_id}"
                )
        expected_fp = str(expected.get("fingerprint") or "").strip()
        if expected_fp and expected_fp != self.fingerprint:
            notes.append("Отпечаток структуры шаблона отличается от сохранённого")
        if notes:
            notes.insert(0, "Шаблон обновился, структура совместима")
            return "updated", notes
        return "ok", notes


# ── чтение configs ──────────────────────────────────────────────────────────

def _config_rows(sheet: Sheet) -> dict[str, str]:
    """Пары «ключ → значение» из листа configs (ключ в A, значение в B…)."""
    out: dict[str, str] = {}
    for row in sheet.rows:
        if not row:
            continue
        key = str(row[0] or "").strip()
        if not key:
            continue
        parts = [str(v) for v in row[1:] if v not in (None, "")]
        out[key] = "".join(parts)
    return out


def _decode_template_info(configs: dict[str, str], path: Path) -> dict[str, Any]:
    raw = configs.get("XLS_TEMPLATE_INFO_BASE64") or ""
    if not raw:
        raise TemplateError(
            f"{path.name}: в листе configs нет XLS_TEMPLATE_INFO_BASE64 — "
            "это не шаблон Ozon"
        )
    try:
        decoded = base64.b64decode(raw)
        data = json.loads(decoded)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise TemplateError(
            f"{path.name}: не удалось разобрать описание шаблона Ozon: {exc}"
        ) from exc
    if not isinstance(data, dict) or "attributes" not in data:
        raise TemplateError(
            f"{path.name}: в описании шаблона нет списка атрибутов"
        )
    return data


def _pick_sheet(workbook: Workbook, configs: dict[str, str], info: dict[str, Any]) -> Sheet:
    """Лист товаров: из additional_column_by_name.list_name, иначе первый видимый."""
    names: list[str] = []
    list_name = str((info.get("additional_column_by_name") or {}).get("list_name") or "")
    if list_name:
        names.append(list_name)
    names.append(str(configs.get("LIST_NAME") or ""))
    for name in names:
        sheet = workbook.sheet(name) if name else None
        if sheet is not None and sheet.state == "visible":
            return sheet
    for sheet in workbook.sheets:
        if sheet.state != "visible":
            continue
        if normalize_header(sheet.name) in {"validation", "info", "configs"}:
            continue
        if sheet.name.endswith("_validation"):
            continue
        return sheet
    raise TemplateError("В шаблоне нет видимого листа с товарами")


def _fingerprint(
    category: str,
    title_row: int,
    first_data_row: int,
    columns: list[tuple[str, str]],
    sheet_names: list[str],
) -> str:
    """Устойчивый отпечаток структуры шаблона (sha256 канонического JSON)."""
    payload = {
        "category": category,
        "title_row": title_row,
        "first_data_row": first_data_row,
        "columns": columns,
        "sheets": sorted(sheet_names),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_template(path: str | Path) -> OzonTemplate:
    """Прочитать шаблон Ozon и подготовить карту колонок/словарей."""
    p = Path(path)
    try:
        workbook = read_workbook(p)
    except XlsxError as exc:
        raise TemplateError(str(exc)) from exc

    configs_sheet = workbook.sheet(CONFIGS_SHEET)
    if configs_sheet is None:
        raise TemplateError(
            f"{p.name}: нет скрытого листа «configs» — это не шаблон Ozon"
        )
    configs = _config_rows(configs_sheet)
    info = _decode_template_info(configs, p)

    sheet = _pick_sheet(workbook, configs, info)
    try:
        title_row = int(configs.get("PRODUCTS_TITLE_ROW_INDEX") or 2)
        first_data_row = int(configs.get("PRODUCTS_FIRST_DATA_ROW_INDEX") or 5)
    except ValueError as exc:
        raise TemplateError(f"{p.name}: некорректные индексы строк в configs") from exc
    if title_row < 1 or first_data_row <= title_row:
        raise TemplateError(f"{p.name}: некорректные индексы строк в configs")

    headers: dict[str, int] = {}
    header_texts: dict[int, str] = {}
    for idx, value in enumerate(sheet.row_values(title_row), start=1):
        text = str(value or "").strip()
        if not text:
            continue
        header_texts[idx] = text
        name = normalize_header(text)
        if name and name not in headers:
            headers[name] = idx
    if "артикул" not in headers:
        raise TemplateError(
            f"{p.name}: на листе «{sheet.name}» нет колонки «Артикул» — "
            "структура шаблона не распознана"
        )

    required_columns: set[str] = set()
    for idx, value in enumerate(sheet.row_values(title_row + 1), start=1):
        if idx not in header_texts:
            continue
        if _REQUIRED_MARK in str(value or "").casefold():
            required_columns.add(normalize_header(header_texts[idx]))

    attributes: dict[str, OzonAttribute] = {}
    for raw_attr in (info.get("attributes") or {}).values():
        if not isinstance(raw_attr, dict):
            continue
        attr = _build_attribute(raw_attr)
        if attr.name:
            attributes[normalize_header(attr.name)] = attr

    column_attributes: dict[int, OzonAttribute] = {}
    columns: list[tuple[str, str]] = []
    for idx, text in sorted(header_texts.items()):
        attr = attributes.get(normalize_header(text))
        if attr is not None:
            column_attributes[idx] = attr
        columns.append([normalize_header(text), str(attr.id) if attr else ""])  # type: ignore[arg-type]

    category = str(info.get("name") or "").strip()
    if not category:
        raise TemplateError(f"{p.name}: в описании шаблона нет названия категории")

    return OzonTemplate(
        path=p,
        sheet_name=sheet.name,
        category=category,
        title_row=title_row,
        first_data_row=first_data_row,
        headers=headers,
        header_texts=header_texts,
        required_columns=frozenset(required_columns),
        attributes=attributes,
        column_attributes=column_attributes,
        sheet_names=list(workbook.sheet_names),
        visible_sheets=[s.name for s in workbook.sheets if s.state == "visible"],
        fingerprint=_fingerprint(
            category,
            title_row,
            first_data_row,
            [tuple(c) for c in columns],  # type: ignore[misc]
            workbook.sheet_names,
        ),
        template_info=info,
        configs=configs,
    )
