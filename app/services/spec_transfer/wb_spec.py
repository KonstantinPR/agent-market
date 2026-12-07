# -*- coding: utf-8 -*-
"""Чтение спецификации Wildberries (T-106).

WB отдаёт «Одежда-*.xlsx» с листом «Товары»: сверху две строки служебных
заголовков, настоящая шапка — третья, данные — с четвёртой. Внизу файла
встречаются строки-подсказки, поэтому строки фильтруются по наличию артикула
и баркода, а не только по «непустой строке».
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from .xlsx_lite import Sheet, XlsxError, normalize_header, read_workbook

#: Сколько первых строк просматривать в поисках шапки.
_HEADER_SCAN_ROWS = 12

#: Признаки «настоящей» шапки: должны найтись оба заголовка.
_HEADER_ANCHORS = ("артикул продавца", "баркоды")

_ARTICLE_BLACKLIST = (
    "выбирается строго",
    "справочник",
    "максимальное количество",
    "единица измерения",
)


class WbSpecError(ValueError):
    """Файл не похож на спецификацию Wildberries."""


@dataclass
class WbSpec:
    path: Path
    sheet_name: str
    header_row: int
    headers: dict[str, int]
    header_texts: dict[int, str]
    rows: list[dict[str, Any]]
    sheet_names: list[str]

    def __len__(self) -> int:
        return len(self.rows)

    def value(self, row: dict[str, Any], name: str) -> Any:
        col = self.headers.get(normalize_header(name))
        return row.get(_key(col)) if col else None


def _key(col: Optional[int]) -> str:
    return f"c{col}" if col else ""


def _looks_like_header(cells: Iterable[Any]) -> bool:
    names = {normalize_header(v) for v in cells if v not in (None, "")}
    return all(anchor in names for anchor in _HEADER_ANCHORS)


def _find_header_row(sheet: Sheet) -> Optional[int]:
    for row in range(1, min(sheet.max_row, _HEADER_SCAN_ROWS) + 1):
        if _looks_like_header(sheet.row_values(row)):
            return row
    return None


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("\u00a0", " ").strip()


def _is_valid_row(values: dict[str, Any], article_col: int, barcode_col: int) -> bool:
    article = _clean_text(values.get(_key(article_col)))
    barcode = _clean_text(values.get(_key(barcode_col)))
    if not article or not barcode:
        return False
    low = article.casefold()
    if any(mark in low for mark in _ARTICLE_BLACKLIST):
        return False
    if not re.search(r"\d", barcode):
        return False
    return True


def load_wb_spec(
    path: str | Path,
    sheet_name: str = "Товары",
    required_headers: Iterable[str] = (),
    header_row: Optional[int] = None,
) -> WbSpec:
    """Прочитать лист товаров WB; шапка ищется автоматически."""
    p = Path(path)
    try:
        workbook = read_workbook(p)
    except XlsxError as exc:
        raise WbSpecError(str(exc)) from exc

    sheet: Optional[Sheet] = workbook.sheet(sheet_name)
    if sheet is None:
        # Фолбэк: первый лист, где нашлась шапка с артикулом и баркодами.
        for candidate in workbook.sheets:
            if _find_header_row(candidate) is not None:
                sheet = candidate
                break
    if sheet is None:
        raise WbSpecError(
            f"{p.name}: не найден лист «{sheet_name}» со спецификацией WB"
        )

    found_row = header_row or _find_header_row(sheet)
    if not found_row:
        raise WbSpecError(
            f"{p.name}: на листе «{sheet.name}» нет шапки с «Артикул продавца» "
            "и «Баркоды» — это не спецификация WB"
        )

    headers: dict[str, int] = {}
    header_texts: dict[int, str] = {}
    for idx, value in enumerate(sheet.row_values(found_row), start=1):
        text = _clean_text(value)
        if not text:
            continue
        header_texts[idx] = text
        name = normalize_header(text)
        if name and name not in headers:
            headers[name] = idx

    missing = [h for h in required_headers if normalize_header(h) not in headers]
    if missing:
        raise WbSpecError(
            f"{p.name}: в шапке WB нет колонок: "
            + ", ".join(f"«{m}»" for m in missing)
        )

    article_col = headers[normalize_header("Артикул продавца")]
    barcode_col = headers[normalize_header("Баркоды")]

    rows: list[dict[str, Any]] = []
    for row_idx in range(found_row + 1, sheet.max_row + 1):
        values = sheet.row_values(row_idx)
        if not values:
            continue
        record = {_key(i + 1): v for i, v in enumerate(values)}
        if _is_valid_row(record, article_col, barcode_col):
            record["_row"] = row_idx
            rows.append(record)

    if not rows:
        raise WbSpecError(
            f"{p.name}: в спецификации не найдено ни одной строки товара"
        )

    return WbSpec(
        path=p,
        sheet_name=sheet.name,
        header_row=found_row,
        headers=headers,
        header_texts=header_texts,
        rows=rows,
        sheet_names=list(workbook.sheet_names),
    )
