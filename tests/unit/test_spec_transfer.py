# -*- coding: utf-8 -*-
"""T-106: перенос спецификации WB → Ozon — юнит-тесты на синтетических xlsx."""
from __future__ import annotations

import copy
import hashlib
import re
import zipfile

import pytest

from app.services.spec_transfer import (
    SpecTransferError,
    build_rows,
    load_profile,
    load_template,
    load_wb_spec,
    output_paths,
    resolve_folder,
    run,
    scan,
    write_filled,
)
from app.services.spec_transfer.converters import (
    ConversionError,
    ConvertContext,
    convert,
)
from app.services.spec_transfer.service import FILLED_SUFFIX, REPORT_SUFFIX
from app.services.spec_transfer.xlsx_lite import normalize_header
from tests.spec_transfer_fixtures import (
    TEMPLATE_HEADERS,
    _DICTIONARIES,
    make_template,
    make_wb_spec,
    wb_row,
)


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture()
def template_path(tmp_path):
    return make_template(tmp_path / "Джинсы_04.12.2026.xlsx")


@pytest.fixture()
def wb_path(tmp_path):
    return make_wb_spec(tmp_path / "Одежда-2026-12-04.xlsx")


@pytest.fixture()
def template(template_path):
    return load_template(template_path)


def _profile_with_fingerprint(template) -> dict:
    profile = copy.deepcopy(load_profile("dzhinsy"))
    profile["template"]["fingerprint"] = template.fingerprint
    return profile


def _ctx(template, field=None, source_values=None, card_key="JZA-ONE-BLUE") -> ConvertContext:
    return ConvertContext(
        template=template,
        profile={},
        source_values=source_values or {},
        card_key=card_key,
        field=field or {},
    )


# ── чтение шаблона ──────────────────────────────────────────────────────────

def test_load_template_reads_headers_access_and_dictionaries(template):
    assert template.category == "Джинсы"
    assert template.sheet_name == "Шаблон"
    assert template.title_row == 2
    assert template.first_data_row == 5
    assert template.column("Артикул") == 2
    assert template.column("Цвет товара") == TEMPLATE_HEADERS.index("Цвет товара") + 1
    assert template.is_required("Артикул")
    assert not template.is_required("Ссылка на главное фото")

    color = template.attribute("Цвет товара")
    assert color is not None and color.id == 10096
    assert color.canonical("синий") == "Синий"

    size = template.attribute("Российский размер")
    assert size is not None and size.canonical("42") == "42"
    assert size.canonical("30") is None

    closure = template.attribute("Вид застежки")
    assert closure is not None and closure.max_values == 2 and closure.collection


def test_template_fingerprint_is_stable(template, template_path):
    again = load_template(template_path)
    assert again.fingerprint == template.fingerprint
    assert len(template.fingerprint) == 64


def test_compatibility_ok_updated_incompatible(template):
    profile = _profile_with_fingerprint(template)
    assert template.compatibility(profile) == ("ok", [])

    other = copy.deepcopy(profile)
    other["template"]["fingerprint"] = "0" * 64
    status, notes = template.compatibility(other)
    assert status == "updated"
    assert "Отпечаток" in notes[0] or "Отпечаток" in " ".join(notes)

    wrong_id = copy.deepcopy(profile)
    wrong_id["template"]["attribute_ids"]["Цвет товара"] = 1
    status, notes = template.compatibility(wrong_id)
    assert status == "updated"
    assert any("Цвет товара" in note for note in notes)

    wrong_category = copy.deepcopy(profile)
    wrong_category["template"]["category"] = "Куртки"
    status, notes = template.compatibility(wrong_category)
    assert status == "incompatible"
    assert "Куртки" in notes[0]


def test_compatibility_missing_column_is_incompatible(template_path):
    headers = [h for h in TEMPLATE_HEADERS if h != "Нужен код маркировки"]
    path = make_template(template_path.with_name("БезКолонки.xlsx"), headers=headers)
    status, notes = load_template(path).compatibility(load_profile("dzhinsy"))
    assert status == "incompatible"
    assert "Нужен код маркировки" in " ".join(notes)


# ── конвертеры ──────────────────────────────────────────────────────────────

def test_converter_offer_id_uses_card_and_size(template):
    field = {"converter": "offer_id", "target": "Артикул", "size_source": "Размер"}
    value = convert(field, None, _ctx(template, field, {"размер": "29"}))
    assert value == "JZA-ONE-BLUE-29"


def test_converter_offer_id_without_size_fails(template):
    field = {"converter": "offer_id", "target": "Артикул"}
    with pytest.raises(ConversionError) as exc:
        convert(field, None, _ctx(template, field, {}))
    assert "пустой размер" in str(exc.value)


def test_converter_number_and_cm_to_mm(template):
    assert convert({"converter": "number"}, "4 990,50", _ctx(template)) == 4990.5
    assert convert({"converter": "cm_to_mm"}, 20, _ctx(template)) == 200
    assert convert({"converter": "cm_to_mm"}, "5,5", _ctx(template)) == 55


def test_converter_russian_size_range_and_unknown(template):
    field = {"converter": "russian_size", "target": "Российский размер"}
    assert convert(field, "42-44", _ctx(template, field)) == "42;44"
    assert convert(field, "42", _ctx(template, field)) == "42"
    with pytest.raises(ConversionError) as exc:
        convert(field, "30", _ctx(template, field))
    assert "нет в справочнике" in str(exc.value)


def test_converter_dictionary_multi_aliases_and_limit(template):
    field = {
        "converter": "dictionary_multi",
        "target": "Вид застежки",
        "aliases": {"молния": "Молния", "пуговица": "Пуговицы"},
    }
    assert convert(field, "молния;пуговица", _ctx(template, field)) == "Молния;Пуговицы"
    assert convert(field, "молния;молния", _ctx(template, field)) == "Молния"
    with pytest.raises(ConversionError):
        convert(field, "молния;пуговицы;липучка", _ctx(template, field))


def test_converter_marking_tnved_height_and_model(template):
    assert convert({"converter": "marking"}, "нужен", _ctx(template)) == "Да"
    assert convert({"converter": "marking"}, "нет", _ctx(template)) == "Нет"
    with pytest.raises(ConversionError):
        convert({"converter": "marking"}, "может быть", _ctx(template))

    tnved_field = {"converter": "tnved", "target": "ТН ВЭД коды ЕАЭС"}
    tnved = convert(tnved_field, "6204623100", _ctx(template, tnved_field))
    assert tnved == "6204623100 - Брюки, комбинезоны женские"
    with pytest.raises(ConversionError):
        convert(tnved_field, "0000000000", _ctx(template, tnved_field))

    height_field = {"converter": "height_cm", "target": "Рост модели на фото"}
    assert convert(height_field, "173", _ctx(template, height_field)) == "173 см"

    model_field = {
        "converter": "model",
        "target": "Модель",
        "keywords": {"клеш": "клеш", "капри": "капри"},
    }
    assert convert(model_field, "Джинсы женские клеш", _ctx(template, model_field)) == "клеш"
    assert convert(model_field, "Джинсы обычные", _ctx(template, model_field)) is None


def test_converter_material_splits_percentages(template):
    field = {"converter": "material", "target": "Материал"}
    value = convert(field, "98% хлопок;2% спандекс", _ctx(template, field))
    assert value == "Хлопок;Спандекс"


def test_converter_unknown_dictionary_value_and_unknown_converter(template):
    field = {"converter": "dictionary", "target": "Цвет товара"}
    with pytest.raises(ConversionError) as exc:
        convert(field, "Хаки", _ctx(template, field))
    assert "Хаки" in str(exc.value)
    with pytest.raises(ConversionError):
        convert({"converter": "nope"}, "x", _ctx(template))


# ── сборка строк ────────────────────────────────────────────────────────────

def test_build_rows_groups_cards_and_fills_columns(template, wb_path):
    source = load_wb_spec(wb_path, sheet_name="Товары")
    assert len(source) == 3
    profile = load_profile("dzhinsy")
    build = build_rows(source, template, profile)

    summary = build.summary()
    assert summary["cards"] == 2
    assert summary["variants"] == 3
    assert summary["written"] == 3
    assert summary["skipped"] == 0
    assert summary["photo_missing"] == ["JZA-TWO-BLACK"]

    first = build.rows[0]
    assert first.ok and first.card_key == "JZA-ONE-BLUE"
    values = {template.column_header(col): value for col, value in first.values.items()}
    assert values["Артикул"] == "JZA-ONE-BLUE-29"
    assert values["Объединить на одной карточке"] == "JZA-ONE-BLUE"
    # T-110
    assert values["Аннотация"] == "Описание товара пример"
    assert values["Название товара"] == "Джинсы женские клеш"
    assert values["Артикул фото"] == "JZA-ONE-BLUE"
    assert values["Предельная цена, руб."] == 4900
    assert values["НДС, %"] == "Не облагается"
    assert values["Тип"] == "Джинсы"
    assert values["Цвет товара"] == "Синий"
    assert values["Российский размер"] == "42"
    assert values["Размер производителя"] == "29"
    assert values["Пол"] == "Женский"
    assert values["Нужен код маркировки"] == "Да"
    assert values["ТН ВЭД коды ЕАЭС"].startswith("6204623100")
    assert values["Вес в упаковке, г"] == 450
    assert values["Ширина упаковки, мм"] == 200
    assert values["Высота упаковки, мм"] == 50
    assert values["Длина упаковки, мм"] == 300
    assert values["Бренд в одежде и обуви"] == "BrandA"
    assert values["Материал"] == "Хлопок;Спандекс"
    assert values["Вид застежки"] == "Молния;Пуговицы"
    assert values["Модель"] == "клеш"
    assert values["Рост модели на фото"] == "173 см"
    assert values["Штрихкод (Серийный номер / EAN)"] == "2000000000012"

    report = build.report_text()
    assert "Карточек: 2" in report
    assert "Без фото WB: 1" in report
    assert "«Размер джинсов»" in report
    assert "«Особенности модели»" in report
    assert "Ошибок нет." in report


def test_build_rows_skips_bad_russian_size_with_reason(template_path, tmp_path):
    path = make_wb_spec(
        tmp_path / "Одежда-bad.xlsx",
        [wb_row(**{"Рос. размер": "30"})],
    )
    build = build_rows(
        load_wb_spec(path, sheet_name="Товары"),
        load_template(template_path),
        load_profile("dzhinsy"),
    )
    summary = build.summary()
    assert summary["variants"] == 1
    assert summary["written"] == 0
    assert summary["skipped"] == 1
    assert any("нет в справочнике Ozon" in i.message for i in build.issues)
    skipped = build.skipped_rows[0]
    assert skipped.offer_id and not skipped.ok
    assert "нет в справочнике Ozon" in build.report_text()

    included = build_rows(
        load_wb_spec(path, sheet_name="Товары"),
        load_template(template_path),
        load_profile("dzhinsy"),
        include_invalid=True,
    )
    assert included.summary()["written"] == 1


def test_build_rows_duplicate_size_is_error(template_path, tmp_path):
    rows = [
        wb_row(),
        wb_row(**{"Баркоды": "2000000000029"}),
    ]
    path = make_wb_spec(tmp_path / "Одежда-dup.xlsx", rows)
    build = build_rows(
        load_wb_spec(path, sheet_name="Товары"),
        load_template(template_path),
        load_profile("dzhinsy"),
    )
    assert build.summary()["written"] == 1
    assert any("повторяется в карточке" in i.message for i in build.issues)


def test_build_rows_requires_column_from_profile(template_path, tmp_path):
    headers = [h for h in TEMPLATE_HEADERS if h != "Нужен код маркировки"]
    path = make_template(template_path.with_name("БезМаркировки.xlsx"), headers=headers)
    with pytest.raises(ValueError) as exc:
        build_rows(
            load_wb_spec(make_wb_spec(tmp_path / "wb.xlsx"), sheet_name="Товары"),
            load_template(path),
            load_profile("dzhinsy"),
        )
    assert "Нужен код маркировки" in str(exc.value)


# ── запись ──────────────────────────────────────────────────────────────────

def test_write_filled_roundtrip(template_path, wb_path, tmp_path):
    template = load_template(template_path)
    build = build_rows(
        load_wb_spec(wb_path, sheet_name="Товары"),
        template,
        load_profile("dzhinsy"),
    )
    rows = [row.values for row in build.written_rows]
    dest = tmp_path / "out.xlsx"
    before = _sha(template_path)

    write_filled(template_path, dest, template.sheet_name, template.first_data_row, rows)
    assert _sha(template_path) == before
    assert dest.is_file()

    from app.services.spec_transfer import read_workbook

    book = read_workbook(dest)
    sheet = book.sheet("Шаблон")
    assert sheet is not None
    # Шапка и служебные строки не тронуты, данные начинаются с 5-й.
    assert sheet.cell(2, 2) == "Артикул"
    assert sheet.cell(5, 2) == "JZA-ONE-BLUE-29"
    assert sheet.cell(6, 2) == "JZA-ONE-BLUE-30"
    assert sheet.cell(7, 2) == "JZA-TWO-BLACK-XS"
    assert sheet.cell(8, 2) is None
    # Старая строка шаблона заменена.
    assert sheet.cell(5, 2) != "СТАРАЯ СТРОКА"

    with zipfile.ZipFile(dest) as archive:
        sheet_xml = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
        shared_xml = archive.read("xl/sharedStrings.xml").decode("utf-8")
        workbook_xml = archive.read("xl/workbook.xml").decode("utf-8")
    assert sheet_xml.count("<dataValidation ") == 2
    assert workbook_xml.count("<definedName ") == 1
    refs = sheet_xml.count('t="s"')
    assert int(re.search(r'count="(\d+)"', shared_xml).group(1)) >= refs
    assert int(re.search(r'uniqueCount="(\d+)"', shared_xml).group(1)) == shared_xml.count("<si>")
    assert "JZA-ONE-BLUE-29" in shared_xml


def test_write_filled_refuses_to_overwrite_template(template_path, wb_path):
    template = load_template(template_path)
    build = build_rows(
        load_wb_spec(wb_path, sheet_name="Товары"), template, load_profile("dzhinsy")
    )
    with pytest.raises(ValueError):
        write_filled(
            template_path, template_path, template.sheet_name,
            template.first_data_row, [r.values for r in build.written_rows],
        )


# ── сервис ──────────────────────────────────────────────────────────────────

def test_resolve_folder_guards_root(tmp_path):
    root = tmp_path / "specs"
    (root / "OZON" / "001").mkdir(parents=True)
    outside = tmp_path / "other"
    outside.mkdir()

    assert resolve_folder("OZON/001", str(root)) == (root / "OZON" / "001").resolve()
    assert resolve_folder("", str(root)) == root.resolve()
    with pytest.raises(SpecTransferError):
        resolve_folder(str(outside), str(root))
    with pytest.raises(SpecTransferError):
        resolve_folder("нет-такой", str(root))


def test_scan_and_run_write_outputs(tmp_path, template_path, wb_path):
    folder = tmp_path / "001"
    folder.mkdir()
    template = make_template(folder / template_path.name)
    make_wb_spec(folder / wb_path.name)
    before = _sha(template)

    info = scan(folder)
    assert info["ready"] is True
    assert info["template"]["category"] == "Джинсы"
    assert info["template"]["status"] in {"ok", "updated"}
    assert info["source"]["rows"] == 3

    preview = run(folder, write=False, sample_rows=2)
    assert preview["written"] is False
    assert preview["summary"]["written"] == 3
    assert len(preview["sample"]) == 2
    assert preview["sample"][0]["values"]["Артикул"] == "JZA-ONE-BLUE-29"
    assert all("*" not in key for key in preview["sample"][0]["values"])
    assert not preview["outputs"]["filled_exists"]

    result = run(folder, write=True)
    assert result["written"] is True
    filled = folder / (template.stem + FILLED_SUFFIX + ".xlsx")
    report = folder / (template.stem + REPORT_SUFFIX + ".txt")
    assert filled.is_file() and report.is_file()
    assert result["outputs"]["filled"] == str(filled)
    assert result["outputs"]["filled_exists"] is True
    assert _sha(template) == before
    text = report.read_text(encoding="utf-8")
    assert "Перенос спецификации Wildberries → Ozon" in text
    assert "Ошибок нет." in text

    # Повторный скан не должен принять результат за исходный шаблон.
    again = scan(folder)
    assert again["template"]["name"] == template.name
    assert again["ready"] is True
    assert output_paths(folder)["filled"] == str(filled)


def test_run_rejects_template_of_other_category(tmp_path):
    folder = tmp_path / "wrong"
    folder.mkdir()
    make_template(folder / "Куртки.xlsx", category="Куртки")
    make_wb_spec(folder / "Одежда.xlsx")
    info = scan(folder)
    assert info["ready"] is False
    assert any("Куртки" in note for note in info["notes"])
    with pytest.raises(SpecTransferError) as exc:
        run(folder, write=True)
    assert "перенос невозможен" in str(exc.value)


def test_run_requires_both_files(tmp_path):
    folder = tmp_path / "empty"
    folder.mkdir()
    make_template(folder / "Джинсы.xlsx")
    with pytest.raises(SpecTransferError) as exc:
        scan(folder)
    assert "Не найдена спецификация" in str(exc.value)


def test_profile_attribute_ids_match_template(template):
    profile = load_profile("dzhinsy")
    for name, expected in (profile["template"]["attribute_ids"]).items():
        attr = template.attribute(name)
        assert attr is not None, name
        assert attr.id == int(expected), name
    assert set(normalize_header(k) for k in _DICTIONARIES).issubset(template.attributes)


def test_preview_headers_drop_required_marker():
    """В реальном шаблоне Ozon обязательные колонки подписаны «Артикул*»."""
    from app.services.spec_transfer.service import _display_header, _sample_rows

    class _Template:
        def column_header(self, col):
            return {2: "Артикул*", 3: "Предельная цена, руб. *", 4: "Цвет товара"}[col]

    class _Row:
        source_row = 7
        card_key = "CARD"
        ok = True
        values = {2: "CARD-29", 3: 4900, 4: "Синий"}

    class _Build:
        template = _Template()
        written_rows = [_Row()]

    sample = _sample_rows(_Build(), 5)
    assert sample == [{
        "source_row": 7,
        "card": "CARD",
        "ok": True,
        "values": {"Артикул": "CARD-29", "Предельная цена, руб.": 4900, "Цвет товара": "Синий"},
    }]
    assert _display_header("Размер производителя*") == "Размер производителя"
    assert _display_header("НДС, %") == "НДС, %"
