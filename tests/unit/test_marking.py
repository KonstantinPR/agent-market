# -*- coding: utf-8 -*-
"""T-116: GTIN и разбор кодов маркировки «Честный знак»."""
from datetime import date

from openpyxl import Workbook, load_workbook

from app import models
from app.services import marking

GTIN = "04670630636090"
SERIAL = "5LcFWqhXYe:XY"
CHECK = "EE12"
CRYPTO = "nJjYsEmycZ+vKSpUiOOz+UOVn9cFEnjk8uO5f4Tx1ho="


def test_normalize_gtin_from_excel_number_and_short_code():
    assert marking.normalize_gtin("4670630636090.0") == GTIN
    assert marking.normalize_gtin(" 4670-6306-36090 ") == GTIN
    assert marking.normalize_gtin(4670630636090) == GTIN
    assert marking.normalize_gtin(None) == ""


def test_check_digit_and_validation():
    assert marking.check_digit(GTIN[:-1]) == GTIN[-1]
    assert marking.is_valid_gtin(GTIN) is True
    assert marking.is_valid_gtin("04670630636091") is False
    assert marking.is_valid_gtin("") is False


def test_split_code_lines_joins_triplets_with_gs():
    raw = "\n".join([
        "01" + GTIN + "21" + SERIAL,
        "91" + CHECK,
        "92" + CRYPTO,
    ])
    codes = marking.split_code_lines(raw)
    assert len(codes) == 1
    assert codes[0].count(marking.GS) == 2
    assert codes[0].startswith("01" + GTIN + "21" + SERIAL)


def test_split_code_lines_keeps_single_line_codes():
    raw = "0104607063063609001\n" + "91" + CHECK + "\n"
    codes = marking.split_code_lines(raw)
    assert codes == ["0104607063063609001", "91" + CHECK]


def test_parse_code_extracts_application_identifiers():
    full = marking.GS.join([
        "01" + GTIN + "21" + SERIAL,
        "91" + CHECK,
        "92" + CRYPTO,
    ])
    parsed = marking.parse_code(full)
    assert parsed["gtin"] == GTIN
    assert parsed["serial"] == SERIAL
    assert parsed["check"] == CHECK
    assert parsed["crypto"] == CRYPTO
    assert parsed["valid"] is True


def test_parse_code_without_gs_still_finds_gtin():
    parsed = marking.parse_code("01" + GTIN + "21" + SERIAL)
    assert parsed["gtin"] == GTIN
    assert parsed["serial"] == ""


def test_effective_gtin_size_falls_back_to_product(db):
    db.add_all([
        models.Product(article="A-1", name="Товар", barcode="2001", gtin=GTIN),
        models.ProductSize(article="A-1", size="46", barcode="3001"),
        models.ProductSize(article="A-1", size="48", barcode="3002",
                           gtin="04607063063610"),
    ])
    db.commit()
    assert marking.effective_gtin(db, "A-1", "46") == GTIN
    assert marking.effective_gtin(db, "A-1", "48") == "04607063063610"
    assert marking.effective_gtin(db, "NOPE") == ""


def test_backfill_gtin_keeps_existing_values(db):
    db.add_all([
        models.Product(article="A-1", name="1", barcode=GTIN[1:]),
        models.Product(article="A-2", name="2", barcode="2002", gtin="12345678901234"),
        models.ProductSize(article="A-1", size="46", barcode=GTIN[1:]),
    ])
    db.commit()
    res = marking.backfill_gtin(db)
    assert res["products"] == 1
    assert res["sizes"] == 1
    assert db.get(models.Product, "A-1").gtin == GTIN
    assert db.get(models.Product, "A-2").gtin == "12345678901234"
    assert db.query(models.ProductSize).one().gtin == GTIN


def _receipt(db):
    cp = models.Counterparty(name="Инвентаризация")
    db.add(cp)
    db.flush()
    doc = models.WarehouseDoc(doc_type="receipt", doc_num="ИНВ-1",
                              doc_date=date(2026, 12, 18), counterparty_id=cp.id)
    doc.items.append(models.WarehouseDocItem(
        article="A-1", name="Галстук", barcode="2001", size="46",
        quantity=10, price=350.0))
    db.add(doc)
    db.commit()
    return doc


def test_request_rows_uses_size_gtin_fallback(db):
    db.add_all([
        models.Product(article="A-1", name="Галстук", brand="Бренд",
                       barcode="2001", gtin=GTIN, composition="полиэстер 100%"),
        models.ProductSize(article="A-1", size="46", barcode="3001"),
    ])
    doc = _receipt(db)
    rows = marking.request_rows(db, doc.id)
    assert len(rows) == 1
    assert rows[0]["gtin"] == GTIN
    assert rows[0]["article"] == "A-1"
    assert rows[0]["quantity"] == 10
    assert rows[0]["composition"] == "полиэстер 100%"


def test_build_request_xlsx_keeps_template_and_writes_gtin_as_text(db, tmp_path, monkeypatch):
    db.add(models.Product(article="A-1", name="Галстук", gtin=GTIN,
                          composition="полиэстер 100%"))
    doc = _receipt(db)
    wb = Workbook()
    ws = wb.active
    ws.title = marking.REQUEST_SHEET
    ws.cell(row=16, column=2, value="04600000000000")  # пример — должен исчезнуть
    ws.cell(row=16, column=10, value="ГАЛСТУК")
    ws.cell(row=16, column=4, value="=IF(J16=\"\",\"\",1)")  # формула — остаётся
    wb.create_sheet("СПРАВОЧНИК ВИД ТОВАРА")
    tpl = tmp_path / "template.xlsx"
    wb.save(tpl)
    monkeypatch.setenv(marking.TEMPLATE_ENV, str(tpl))

    buf = marking.build_request_xlsx(db, doc.id)
    result = load_workbook(buf)
    assert result.sheetnames == [marking.REQUEST_SHEET, "СПРАВОЧНИК ВИД ТОВАРА"]
    ws = result[marking.REQUEST_SHEET]
    assert ws.cell(row=16, column=2).value == GTIN
    assert ws.cell(row=16, column=2).number_format == "@"
    assert ws.cell(row=16, column=3).value == 10
    assert ws.cell(row=16, column=8).value == "Артикул"
    assert ws.cell(row=16, column=9).value == "A-1"
    assert ws.cell(row=16, column=10).value is None  # пример из шаблона убран
    assert ws.cell(row=16, column=4).value == '=IF(J16="","",1)'


def test_create_batches_is_idempotent_and_import_attaches_explicitly(db):
    db.add(models.Product(article="A-1", name="Галстук", gtin=GTIN))
    doc = _receipt(db)
    batches = marking.create_batches(db, doc.id)
    assert len(batches) == 1
    assert batches[0].gtin == GTIN
    assert batches[0].quantity == 10
    assert len(marking.create_batches(db, doc.id)) == 1

    raw = "\n".join([
        "01" + GTIN + "21" + SERIAL,
        "91" + CHECK,
        "92" + CRYPTO,
    ])
    res = marking.import_codes(db, raw, source_file="codes.csv")
    assert res["added"] == 1
    assert marking.import_codes(db, raw)["duplicates"] == 1
    assert db.query(models.MarkingCode).one().batch_id is None

    attached = marking.attach_codes(db, batches[0].id)
    assert attached["attached"] == 1
    assert attached["in_batch"] == 1
    assert marking.codes_for_print(db, batch_id=batches[0].id) == [
        marking.GS.join(raw.splitlines())]
