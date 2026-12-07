# -*- coding: utf-8 -*-
"""Минимальный читатель xlsx на zip + XML (T-106).

Зачем не openpyxl: спецификация Wildberries приходит с такой книгой стилей,
на которой openpyxl падает (``TypeError: Fill() takes no arguments``), а нам
нужны только имена листов, шапки и значения ячеек. Здесь — ровно это, без
стилей, формул и дат: числа, строки (shared/inline), булевы значения.

Читатель не претендует на полный OOXML: поддерживаются книги, которые
экспортируют Wildberries и Ozon (обычный ``sheetN.xml`` + ``sharedStrings``).
"""
from __future__ import annotations

import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from xml.etree import ElementTree as ET

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


class XlsxError(ValueError):
    """Файл не похож на xlsx или повреждён."""


def _q(tag: str) -> str:
    return f"{{{NS_MAIN}}}{tag}"


def _attr(node: ET.Element, name: str) -> str:
    return node.get(name) or ""


def col_index(letters: str) -> int:
    """``A`` → 1, ``AB`` → 28."""
    n = 0
    for ch in letters.upper():
        if not ("A" <= ch <= "Z"):
            raise XlsxError(f"Некорректная ссылка на столбец: {letters!r}")
        n = n * 26 + (ord(ch) - ord("A") + 1)
    return n


def col_letters(index: int) -> str:
    """1 → ``A``, 28 → ``AB``."""
    if index < 1:
        raise XlsxError(f"Некорректный номер столбца: {index}")
    letters = ""
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


def _text_of(node: ET.Element) -> str:
    """Текст узла ``<si>``/``<is>``: все ``<t>``, включая rich-text ``<r>``."""
    parts = []
    for t in node.iter(_q("t")):
        parts.append(t.text or "")
    return "".join(parts)


def _read_shared_strings(archive: zipfile.ZipFile) -> list[str]:
    try:
        raw = archive.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = ET.fromstring(raw)
    return [_text_of(si) for si in root.findall(_q("si"))]


def _read_workbook_sheets(archive: zipfile.ZipFile) -> list[dict[str, str]]:
    """Листы книги: имя, состояние, путь XML внутри архива."""
    try:
        root = ET.fromstring(archive.read("xl/workbook.xml"))
    except KeyError as exc:
        raise XlsxError("В архиве нет xl/workbook.xml — это не xlsx-файл") from exc

    rels: dict[str, str] = {}
    try:
        rel_root = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    except KeyError:
        rel_root = None
    if rel_root is not None:
        for rel in rel_root.findall(f"{{{NS_PKG_REL}}}Relationship"):
            rid = _attr(rel, "Id")
            target = _attr(rel, "Target")
            if not rid or not target:
                continue
            if target.startswith("/"):
                path = target.lstrip("/")
            else:
                path = posixpath.normpath(posixpath.join("xl", target))
            rels[rid] = path

    out: list[dict[str, str]] = []
    sheets_node = root.find(_q("sheets"))
    if sheets_node is None:
        return out
    for sheet in sheets_node.findall(_q("sheet")):
        name = _attr(sheet, "name")
        rid = sheet.get(f"{{{NS_REL}}}id") or ""
        state = _attr(sheet, "state") or "visible"
        path = rels.get(rid)
        if not path:
            # Фолбэк по порядку: sheet1.xml, sheet2.xml…
            path = f"xl/worksheets/sheet{len(out) + 1}.xml"
        out.append({"name": name, "state": state, "path": path})
    return out


def _parse_cell(
    cell: ET.Element,
    shared: list[str],
) -> Any:
    ctype = _attr(cell, "t")
    if ctype == "inlineStr":
        is_node = cell.find(_q("is"))
        return _text_of(is_node) if is_node is not None else None

    v_node = cell.find(_q("v"))
    if v_node is None or v_node.text is None:
        return None
    raw = v_node.text

    if ctype == "s":
        try:
            return shared[int(raw)]
        except (ValueError, IndexError):
            return None
    if ctype in ("str", "e"):
        return raw
    if ctype == "b":
        return raw not in ("0", "", "false", "False")
    if ctype == "d":
        return raw
    # Число. Целые (штрихкоды, размеры) отдаём int, чтобы не было «29.0».
    try:
        number = float(raw)
    except ValueError:
        return raw
    if number.is_integer() and "e" not in raw.lower() and "." not in raw:
        return int(number)
    if number.is_integer() and abs(number) < 1e15:
        return int(number)
    return number


def _parse_sheet(
    xml: bytes,
    shared: list[str],
) -> list[list[Any]]:
    root = ET.fromstring(xml)
    data_node = root.find(_q("sheetData"))
    if data_node is None:
        return []

    rows: list[list[Any]] = []
    for row in data_node.findall(_q("row")):
        values: list[Any] = []
        next_col = 1
        for cell in row.findall(_q("c")):
            ref = _attr(cell, "r")
            match = _CELL_REF_RE.match(ref) if ref else None
            if match:
                col = col_index(match.group(1))
            else:
                col = next_col
            while len(values) < col:
                values.append(None)
            values[col - 1] = _parse_cell(cell, shared)
            next_col = col + 1
        rows.append(values)
    return rows


@dataclass
class Sheet:
    name: str
    state: str
    rows: list[list[Any]] = field(default_factory=list)

    @property
    def max_row(self) -> int:
        return len(self.rows)

    @property
    def max_col(self) -> int:
        return max((len(r) for r in self.rows), default=0)

    def cell(self, row: int, col: int) -> Any:
        """Значение по 1-based координатам; вне листа — ``None``."""
        if row < 1 or col < 1 or row > len(self.rows):
            return None
        values = self.rows[row - 1]
        return values[col - 1] if col <= len(values) else None

    def row_values(self, row: int) -> list[Any]:
        if row < 1 or row > len(self.rows):
            return []
        return list(self.rows[row - 1])

    def header_row(self, row: int) -> dict[str, int]:
        """Шапка: нормализованное имя → номер столбца (1-based).

        Пустые ячейки пропускаются, дубликаты имён получают первый столбец.
        """
        out: dict[str, int] = {}
        for idx, value in enumerate(self.row_values(row), start=1):
            name = normalize_header(value)
            if name and name not in out:
                out[name] = idx
        return out


@dataclass
class Workbook:
    path: Path
    sheets: list[Sheet]

    def sheet(self, name: str) -> Optional[Sheet]:
        wanted = name.strip().lower()
        for sheet in self.sheets:
            if sheet.name.strip().lower() == wanted:
                return sheet
        return None

    @property
    def first(self) -> Sheet:
        if not self.sheets:
            raise XlsxError("В книге нет листов")
        return self.sheets[0]

    @property
    def sheet_names(self) -> list[str]:
        return [s.name for s in self.sheets]


#: Общепринятые замены в шапках WB/Ozon, чтобы сравнивать имена без сюрпризов.
_HEADER_TRANSLATION = str.maketrans({
    "\u00a0": " ",  # NBSP
    "ё": "е",
    "Ё": "Е",
})


def normalize_header(value: Any) -> str:
    """Имя колонки для сравнения: без переносов, ``*``, лишних пробелов."""
    text = str(value or "").translate(_HEADER_TRANSLATION)
    text = re.sub(r"\s+", " ", text).strip()
    text = text.rstrip("*").strip()
    return text.lower()


def read_sheet_infos(path: str | Path) -> list[dict[str, str]]:
    """Пути XML листов книги (для точечной правки zip, T-106)."""
    p = Path(path)
    if not p.is_file():
        raise XlsxError(f"Файл не найден: {p}")
    try:
        with zipfile.ZipFile(p) as archive:
            return _read_workbook_sheets(archive)
    except zipfile.BadZipFile as exc:
        raise XlsxError(f"Файл не является xlsx (ZIP): {p.name}") from exc


def read_shared_strings(path: str | Path) -> list[str]:
    """Общий пул строк книги (индекс = значение ``t="s"``)."""
    p = Path(path)
    if not p.is_file():
        raise XlsxError(f"Файл не найден: {p}")
    try:
        with zipfile.ZipFile(p) as archive:
            return _read_shared_strings(archive)
    except zipfile.BadZipFile as exc:
        raise XlsxError(f"Файл не является xlsx (ZIP): {p.name}") from exc


def read_workbook(path: str | Path) -> Workbook:
    """Прочитать книгу целиком (без стилей и формул)."""
    p = Path(path)
    if not p.is_file():
        raise XlsxError(f"Файл не найден: {p}")
    try:
        with zipfile.ZipFile(p) as archive:
            shared = _read_shared_strings(archive)
            infos = _read_workbook_sheets(archive)
            sheets: list[Sheet] = []
            for info in infos:
                try:
                    xml = archive.read(info["path"])
                except KeyError as exc:
                    raise XlsxError(
                        f"В архиве нет листа {info['name']!r} ({info['path']})"
                    ) from exc
                sheets.append(Sheet(
                    name=info["name"],
                    state=info["state"],
                    rows=_parse_sheet(xml, shared),
                ))
    except zipfile.BadZipFile as exc:
        raise XlsxError(f"Файл не является xlsx (ZIP): {p.name}") from exc
    if not sheets:
        raise XlsxError(f"В книге нет листов: {p.name}")
    return Workbook(path=p, sheets=sheets)
