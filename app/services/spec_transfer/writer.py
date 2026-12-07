# -*- coding: utf-8 -*-
"""Точечная запись заполненного шаблона Ozon (T-106).

Почему не openpyxl: шаблон Ozon несёт 45 data validation и 36 defined names;
round-trip openpyxl их сохраняет, но переписывает стили (файл растёт с 218 до
328 КБ). Здесь меняются только два XML внутри zip:

* ``xl/worksheets/sheet1.xml`` — строки данных (шапка и правила остаются);
* ``xl/sharedStrings.xml`` — новые строки дописываются в общий пул.

Запись атомарная: рядом создаётся ``*.tmp-<pid>`` и подменяет цель через
``os.replace``. После записи выполняется самопроверка: книга читается обратно,
значения сверяются, проверяются data validation и defined names.
"""
from __future__ import annotations

import os
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any, Iterable
from xml.sax.saxutils import escape

from .xlsx_lite import (
    XlsxError,
    col_letters,
    read_shared_strings,
    read_sheet_infos,
    read_workbook,
)

_SHARED_PATH = "xl/sharedStrings.xml"
_ROW_RE = re.compile(r"<row\b[^>]*\br=\"(\d+)\"[^>]*>.*?</row>|<row\b[^>]*\br=\"(\d+)\"[^>]*/>", re.S)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_SST_TAG_RE = re.compile(r"<sst\b[^>]*>", re.S)


class WriterError(ValueError):
    """Не удалось безопасно записать результат."""


def _xml_text(value: Any) -> str:
    text = "" if value is None else str(value)
    text = _CONTROL_RE.sub("", text)
    return escape(text, {'"': "&quot;"})


def _cell_xml(
    col: int,
    row: int,
    value: Any,
    shared: dict[str, int],
    new_strings: list[str],
    base_index: int,
) -> str:
    ref = f"{col_letters(col)}{row}"
    style = 5 if col in (4, 5) else (7 if col == 10 else 4)
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = int(value) if float(value).is_integer() else float(value)
        return f'<c r="{ref}" s="{style}"><v>{number}</v></c>'
    text = "" if value is None else str(value)
    if text == "":
        return ""
    index = shared.get(text)
    if index is None:
        index = base_index + len(new_strings)
        shared[text] = index
        new_strings.append(text)
    return f'<c r="{ref}" s="{style}" t="s"><v>{index}</v></c>'


def _row_xml(
    row: int,
    values: dict[int, Any],
    shared: dict[str, int],
    new_strings: list[str],
    base_index: int,
) -> str:
    cells = "".join(
        _cell_xml(col, row, values[col], shared, new_strings, base_index)
        for col in sorted(values)
        if values[col] not in (None, "")
    )
    return f'<row r="{row}" ht="20" customHeight="1">{cells}</row>'


def _replace_sheet_data(xml: str, first_data_row: int, rows: list[dict[int, Any]],
                        shared: dict[str, int], new_strings: list[str],
                        base_index: int) -> str:
    start = xml.find("<sheetData>")
    end = xml.find("</sheetData>")
    if start < 0 or end < 0:
        raise WriterError("В листе нет <sheetData> — структура шаблона не распознана")
    start += len("<sheetData>")
    body = xml[start:end]

    kept: list[str] = []
    for match in _ROW_RE.finditer(body):
        row_number = int(match.group(1) or match.group(2))
        if row_number < first_data_row:
            kept.append(match.group(0))

    generated = [
        _row_xml(first_data_row + offset, values, shared, new_strings, base_index)
        for offset, values in enumerate(rows)
    ]
    return xml[:start] + "".join(kept + generated) + xml[end:]


_SST_TAG_RE = re.compile(r"<sst\b[^>]*>", re.S)


def _set_sst_attr(xml: str, name: str, value: int) -> str:
    match = _SST_TAG_RE.search(xml)
    if not match:
        return xml
    tag = re.sub(rf'\b{name}="[^"]*"', f'{name}="{value}"', match.group(0), count=1)
    return xml[: match.start()] + tag + xml[match.end():]


def _patch_shared_strings(xml: str, new_strings: list[str], string_cells: int) -> str:
    if "</sst>" not in xml:
        raise WriterError("В sharedStrings.xml нет закрывающего </sst>")
    if new_strings:
        additions = "".join(
            f'<si><t xml:space="preserve">{_xml_text(text)}</t></si>'
            for text in new_strings
        )
        xml = xml.replace("</sst>", additions + "</sst>", 1)
    # count — сколько ячеек ссылается на пул, uniqueCount — сколько в нём строк.
    # Считаем по факту: в шаблонах Ozon эти атрибуты бывают неточными.
    xml = _set_sst_attr(xml, "count", string_cells)
    xml = _set_sst_attr(xml, "uniqueCount", xml.count("<si>"))
    return xml


def _sheet_path(template: Path, sheet_name: str) -> str:
    infos = read_sheet_infos(template)
    wanted = sheet_name.casefold()
    for info in infos:
        if info["name"].casefold() == wanted:
            return info["path"]
    raise WriterError(f"В шаблоне нет листа «{sheet_name}»")


def write_filled(
    template_path: str | Path,
    dest_path: str | Path,
    sheet_name: str,
    first_data_row: int,
    rows: Iterable[dict[int, Any]],
) -> Path:
    """Записать строки в копию шаблона и вернуть путь к результату."""
    template = Path(template_path)
    dest = Path(dest_path)
    if not template.is_file():
        raise WriterError(f"Шаблон не найден: {template}")
    if dest.resolve() == template.resolve():
        raise WriterError("Нельзя перезаписывать исходный шаблон")

    rows = list(rows)
    sheet_path = _sheet_path(template, sheet_name)
    try:
        shared_list = read_shared_strings(template)
    except XlsxError as exc:
        raise WriterError(str(exc)) from exc
    shared: dict[str, int] = {}
    for index, text in enumerate(shared_list):
        shared.setdefault(text, index)
    new_strings: list[str] = []

    with zipfile.ZipFile(template) as archive:
        try:
            sheet_xml = archive.read(sheet_path).decode("utf-8")
            shared_xml = archive.read(_SHARED_PATH).decode("utf-8")
            workbook_xml = archive.read("xl/workbook.xml").decode("utf-8")
        except KeyError as exc:
            raise WriterError(f"В шаблоне нет {exc}") from exc
        expected = {
            "validations": sheet_xml.count("<dataValidation "),
            "defined_names": workbook_xml.count("<definedName"),
        }

        new_sheet_xml = _replace_sheet_data(
            sheet_xml, first_data_row, rows, shared, new_strings, len(shared_list)
        )
        string_cells = new_sheet_xml.count('t="s"')
        for info in archive.infolist():
            if (
                info.filename.startswith("xl/worksheets/")
                and info.filename.endswith(".xml")
                and info.filename != sheet_path
            ):
                string_cells += archive.read(info.filename).decode("utf-8").count('t="s"')
        new_shared_xml = _patch_shared_strings(shared_xml, new_strings, string_cells)

        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + f".tmp-{os.getpid()}")
        try:
            with zipfile.ZipFile(tmp, "w") as out:
                for info in archive.infolist():
                    data = archive.read(info.filename)
                    if info.filename == sheet_path:
                        data = new_sheet_xml.encode("utf-8")
                    elif info.filename == _SHARED_PATH:
                        data = new_shared_xml.encode("utf-8")
                    out.writestr(info, data)
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    _verify(dest, sheet_name, first_data_row, rows, expected)
    return dest


def _verify(
    dest: Path,
    sheet_name: str,
    first_data_row: int,
    rows: list[dict[int, Any]],
    expected: dict[str, int],
) -> None:
    """Прочитать результат обратно и сверить значения и структуру."""
    try:
        workbook = read_workbook(dest)
    except XlsxError as exc:
        raise WriterError(f"Записанный файл не читается: {exc}") from exc
    sheet = workbook.sheet(sheet_name)
    if sheet is None:
        raise WriterError("После записи пропал лист шаблона")

    for offset, values in enumerate(rows):
        row_number = first_data_row + offset
        for col, value in values.items():
            if value in (None, ""):
                continue
            actual = sheet.cell(row_number, col)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    matches = abs(float(actual) - float(value)) < 1e-6
                except (TypeError, ValueError):
                    matches = False
            else:
                matches = str(actual) == str(value)
            if not matches:
                raise WriterError(
                    f"Самопроверка не прошла: {col_letters(col)}{row_number} "
                    f"= {actual!r}, ожидалось {value!r}"
                )

    with zipfile.ZipFile(dest) as archive:
        sheet_xml = archive.read(_sheet_path(dest, sheet_name)).decode("utf-8")
        workbook_xml = archive.read("xl/workbook.xml").decode("utf-8")
    validations = sheet_xml.count("<dataValidation ")
    if validations != expected["validations"]:
        raise WriterError(
            f"После записи осталось {validations} data validation "
            f"вместо {expected['validations']}"
        )
    names = workbook_xml.count("<definedName")
    if names != expected["defined_names"]:
        raise WriterError(
            f"После записи осталось {names} defined names "
            f"вместо {expected['defined_names']}"
        )
    if "<sheetData>" not in sheet_xml:
        raise WriterError("После записи в листе нет sheetData")


def copy_template(template: str | Path, dest: str | Path) -> Path:
    """Скопировать шаблон без изменений (для случая «нет валидных строк»)."""
    source = Path(template)
    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + f".tmp-{os.getpid()}")
    shutil.copy2(source, tmp)
    os.replace(tmp, target)
    return target
