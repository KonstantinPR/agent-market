# -*- coding: utf-8 -*-
"""Синтетические xlsx для тестов T-106 (перенос спецификации WB → Ozon).

openpyxl здесь не используется: тесты должны проверять именно собственный
ридер/писатель, а синтетические файлы — быть маленькими и предсказуемыми.
"""
from __future__ import annotations

import base64
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from app.services.spec_transfer.transfer import load_profile

_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"


@dataclass
class SheetSpec:
    name: str
    rows: list[list[Any]]
    state: str = "visible"
    validations: int = 0


def _col_letters(index: int) -> str:
    letters = ""
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


def _cell_xml(ref: str, value: Any, shared: dict[str, int], strings: list[str]) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return f'<c r="{ref}" t="b"><v>{int(value)}</v></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"><v>{value}</v></c>'
    text = str(value)
    index = shared.get(text)
    if index is None:
        index = len(strings)
        shared[text] = index
        strings.append(text)
    return f'<c r="{ref}" t="s"><v>{index}</v></c>'


def write_xlsx(
    path: str | Path,
    sheets: Iterable[SheetSpec],
    defined_names: Iterable[tuple[str, str]] = (),
) -> Path:
    """Собрать минимальную книгу: листы, общий пул строк, defined names."""
    target = Path(path)
    sheets = list(sheets)
    shared: dict[str, int] = {}
    strings: list[str] = []
    sheet_xmls: list[str] = []

    for sheet in sheets:
        body = []
        for row_idx, values in enumerate(sheet.rows, start=1):
            cells = "".join(
                _cell_xml(f"{_col_letters(col)}{row_idx}", value, shared, strings)
                for col, value in enumerate(values, start=1)
            )
            if cells:
                body.append(f'<row r="{row_idx}">{cells}</row>')
        xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<worksheet xmlns="{_NS_MAIN}">'
            f'<dimension ref="A1"/>'
            f'<sheetData>{"".join(body)}</sheetData>'
        )
        if sheet.validations:
            items = "".join(
                '<dataValidation type="list" allowBlank="true" sqref="A5:A100"/>'
                for _ in range(sheet.validations)
            )
            xml += f'<dataValidations count="{sheet.validations}">{items}</dataValidations>'
        xml += "</worksheet>"
        sheet_xmls.append(xml)

    sheet_nodes = []
    rel_nodes = []
    content_nodes = []
    for idx, sheet in enumerate(sheets, start=1):
        state = f' state="{sheet.state}"' if sheet.state != "visible" else ""
        sheet_nodes.append(
            f'<sheet name="{_escape(sheet.name)}" sheetId="{idx}"{state} r:id="rId{idx}"/>'
        )
        rel_nodes.append(
            f'<Relationship Id="rId{idx}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{idx}.xml"/>'
        )
        content_nodes.append(
            f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )

    defined = ""
    names = list(defined_names)
    if names:
        defined = "<definedNames>" + "".join(
            f'<definedName name="{_escape(name)}">{_escape(ref)}</definedName>'
            for name, ref in names
        ) + "</definedNames>"
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{_NS_MAIN}" xmlns:r="{_NS_REL}">'
        f'<sheets>{"".join(sheet_nodes)}</sheets>{defined}</workbook>'
    )

    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="{_NS_MAIN}" count="{len(strings)}" uniqueCount="{len(strings)}">'
        + "".join(f'<si><t xml:space="preserve">{_escape(text)}</t></si>' for text in strings)
        + "</sst>"
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{_NS_CT}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        + "".join(content_nodes)
        + "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_NS_PKG_REL}">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_NS_PKG_REL}">'
        + "".join(rel_nodes)
        + '<Relationship Id="rIdShared" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
        'Target="sharedStrings.xml"/>'
        "</Relationships>"
    )

    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook_xml)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/sharedStrings.xml", shared_xml)
        for idx, xml in enumerate(sheet_xmls, start=1):
            archive.writestr(f"xl/worksheets/sheet{idx}.xml", xml)
    return target


def _escape(text: Any) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# ── шаблон Ozon ─────────────────────────────────────────────────────────────

#: Словари непустых атрибутов: имя → (значения, max_values, collection).
_DICTIONARIES: dict[str, tuple[list[str], int, bool]] = {
    "Цвет товара": (["Чёрный", "Синий", "Голубой"], 3, True),
    "Российский размер": ([str(n) for n in range(34, 54, 2)], 1, False),
    "Тип": (["Джинсы"], 1, False),
    "Пол": (["Мужской", "Женский"], 1, False),
    "Нужен код маркировки": (["Да", "Нет"], 1, False),
    "ТН ВЭД коды ЕАЭС": (["6204623100 - Брюки, комбинезоны женские"], 1, False),
    "Страна-изготовитель": (["Китай", "Россия"], 1, False),
    "Материал": (["Хлопок", "Спандекс", "Полиэстер"], 3, True),
    "Сезон": (["Демисезон", "Лето"], 1, False),
    "Вид застежки": (["Молния", "Пуговицы"], 2, True),
    "Модель": (["капри", "клеш", "зауженные", "прямые"], 1, False),
    "Тип посадки": (["Высокая", "Средняя"], 1, False),
    "Тип ростовки": (["Стандарт", "Укороченный"], 1, False),
    "Рост модели на фото": (["170 см", "173 см"], 1, False),
}

#: Колонки шаблона в порядке листа.
TEMPLATE_HEADERS: list[str] = [
    "№",
    "Артикул",
    "Название товара",
    "Предельная цена, руб.",
    "Зачёркнутая цена, руб.",
    "НДС, %",
    "Штрихкод (Серийный номер / EAN)",
    "ТН ВЭД коды ЕАЭС",
    "Вес в упаковке, г",
    "Ширина упаковки, мм",
    "Высота упаковки, мм",
    "Длина упаковки, мм",
    "Бренд в одежде и обуви",
    "Объединить на одной карточке",
    "Цвет товара",
    "Российский размер",
    "Размер производителя",
    "Тип",
    "Пол",
    "Нужен код маркировки",
    "Страна-изготовитель",
    "Состав материала",
    "Материал",
    "Сезон",
    "Вид застежки",
    "Модель",
    "Тип посадки",
    "Тип ростовки",
    "Рост модели на фото",
    "Ссылка на главное фото",
    "Размер джинсов",
    "Аннотация",
    "Артикул фото",
]


def template_info(category: str = "Джинсы") -> dict[str, Any]:
    profile = load_profile("dzhinsy")
    ids = (profile.get("template") or {}).get("attribute_ids") or {}
    attributes: dict[str, Any] = {}
    names = list(dict.fromkeys(list(_DICTIONARIES) + list(ids)))
    for idx, name in enumerate(names, start=1):
        values, max_values, collection = _DICTIONARIES.get(name, ([], 0, False))
        attr = {
            "ID": int(ids.get(name) or idx),
            "Name": name,
            "Type": "String",
            "IsCollection": collection,
            "MaxValueCount": max_values,
            "IsRequired": name in (profile.get("required_targets") or []),
        }
        if values:
            attr["LookupData"] = {
                "Values": {str(i): {"Value": v} for i, v in enumerate(values, start=1)},
                "OrderedValueIDs": [str(i) for i in range(1, len(values) + 1)],
            }
        attributes[str(idx)] = attr
    return {
        "name": category,
        "attributes": attributes,
        "additional_column_by_name": {"list_name": "Шаблон"},
    }


def make_template(
    path: str | Path,
    category: str = "Джинсы",
    headers: Optional[list[str]] = None,
    fingerprint_extra: str = "",
) -> Path:
    """Пустой шаблон Ozon: шапка в строке 2, данные с 5-й, скрытый configs."""
    target = Path(path)
    headers = list(headers or TEMPLATE_HEADERS)
    profile = load_profile("dzhinsy")
    required = set(profile.get("required_targets") or [])

    title = [""] * len(headers)
    markers = [""] * len(headers)
    hints = [""] * len(headers)
    for idx, name in enumerate(headers):
        if name:
            title[idx] = name
            markers[idx] = "Обязательное поле" if name in required else ""
            hints[idx] = "Подсказка по заполнению"
    rows = [
        ["Шаблон импорта Ozon"],
        title,
        markers,
        hints,
        [1, "СТАРАЯ СТРОКА"],
    ]

    info = template_info(category)
    if fingerprint_extra:
        info["comment"] = fingerprint_extra
    encoded = base64.b64encode(
        json.dumps(info, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    configs = SheetSpec(
        name="configs",
        state="hidden",
        rows=[
            ["LIST_NAME", "Шаблон"],
            ["PRODUCTS_TITLE_ROW_INDEX", 2],
            ["PRODUCTS_FIRST_DATA_ROW_INDEX", 5],
            ["XLS_TEMPLATE_INFO_BASE64", encoded],
        ],
    )
    sheet = SheetSpec(name="Шаблон", rows=rows, validations=2)
    return write_xlsx(
        target,
        [sheet, configs],
        defined_names=[("name5", "configs!$A$1")],
    )


# ── спецификация WB ─────────────────────────────────────────────────────────

WB_HEADERS: list[str] = [
    "Артикул продавца",
    "Баркоды",
    "Размер",
    "Рос. размер",
    "Цвет",
    "Цена",
    "Бренд",
    "Наименование",
    "Фото",
    "КИЗ",
    "Вес товара с упаковкой (г)",
    "Пол",
    "Состав",
    "Вид застежки",
    "Тип посадки",
    "Тип ростовки",
    "Страна производства",
    "ТНВЭД",
    "Сезон",
    "Рост модели на фото",
    "Особенности модели",
    "Ширина упаковки",
    "Высота упаковки",
    "Длина упаковки",
    "Описание",
]


def wb_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "Артикул продавца": "JZA-ONE-BLUE",
        "Баркоды": "2000000000012",
        "Размер": "29",
        "Рос. размер": "42",
        "Цвет": "Синий",
        "Цена": 4900,
        "Бренд": "BrandA",
        "Наименование": "Джинсы женские клеш",
        "Фото": "https://example.test/photo.webp",
        "КИЗ": "Нужен",
        "Вес товара с упаковкой (г)": 450,
        "Пол": "Женский",
        "Состав": "98% хлопок;2% спандекс",
        "Вид застежки": "молния;пуговица",
        "Тип посадки": "Высокая",
        "Тип ростовки": "Стандарт",
        "Страна производства": "Китай",
        "ТНВЭД": "6204623100",
        "Сезон": "Демисезон",
        "Рост модели на фото": 173,
        "Особенности модели": "",
        "Ширина упаковки": 20,
        "Высота упаковки": 5,
        "Длина упаковки": 30,
        "Описание": "Описание товара пример",
    }
    row.update(overrides)
    return row


def default_wb_rows() -> list[dict[str, Any]]:
    return [
        wb_row(),
        wb_row(**{
            "Баркоды": "2000000000029",
            "Размер": "30",
            "Фото": "https://example.test/photo2.webp",
        }),
        wb_row(**{
            "Артикул продавца": "JZA-TWO-BLACK",
            "Баркоды": "2000000000037",
            "Размер": "XS",
            "Рос. размер": "40",
            "Цвет": "Чёрный",
            "Цена": 3990,
            "Бренд": "BrandB",
            "Наименование": "Джинсы прямые",
            "Фото": "",
            "КИЗ": "Нет",
            "Вес товара с упаковкой (г)": 500,
            "Пол": "Мужской",
            "Состав": "100% хлопок",
            "Вид застежки": "пуговица",
            "Тип посадки": "Средняя",
            "Тип ростовки": "Укороченный",
            "Страна производства": "Россия",
            "Сезон": "Лето",
            "Рост модели на фото": 170,
            "Ширина упаковки": 18,
            "Высота упаковки": 4,
            "Длина упаковки": 28,
        }),
    ]


def make_wb_spec(
    path: str | Path,
    rows: Optional[list[dict[str, Any]]] = None,
) -> Path:
    """Спецификация WB: две служебные строки, шапка в 3-й, данные с 4-й."""
    target = Path(path)
    records = default_wb_rows() if rows is None else rows
    table: list[list[Any]] = [
        ["Выгрузка Wildberries"],
        ["Служебная информация"],
        list(WB_HEADERS),
    ]
    for record in records:
        table.append([record.get(name) for name in WB_HEADERS])
    table.append(["Итого", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""])
    return write_xlsx(target, [SheetSpec(name="Товары", rows=table)])
