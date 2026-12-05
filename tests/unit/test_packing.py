# -*- coding: utf-8 -*-
from datetime import date
from pathlib import Path

import pandas as pd

from app import models
from app.services import packing, storage_settings


def _setup_stock(db, tmp_path, monkeypatch):
    root = tmp_path / "stock"
    root.mkdir()
    monkeypatch.setattr(storage_settings, "stock_root", lambda db=None: str(root))
    monkeypatch.setattr(packing, "STOCK_FILE_NAME", "OSTATKI.xlsx")
    monkeypatch.setattr(packing, "ORIGINAL_DIR_NAME", "ORIGINAL")
    df = pd.DataFrame([
        {"Артикул": "A1", "Размер": "42", "Штрихкод": "111", "Остаток": 5, "Наименование": "Товар A1"},
        {"Артикул": "A1", "Размер": "44", "Штрихкод": "222", "Остаток": 1, "Наименование": "Товар A1"},
    ])
    path = root / "OSTATKI.xlsx"
    df.to_excel(path, index=False)
    return root, path


def test_stock_column_aliases_kolvo_sht():
    df = pd.DataFrame([{"Артикул товара": "A1", "Размер": "42", "Кол-во шт.": 3}])
    col = packing._find_col(df, packing._STOCK_COLS["qty"])
    assert col == "Кол-во шт."


def test_packing_draft_commit_revert(db, tmp_path, monkeypatch):
    root, stock_path = _setup_stock(db, tmp_path, monkeypatch)

    def fake_replenish(*args, **kwargs):
        return {"rows": [
            {"article": "A1", "name": "Товар A1", "size": "42", "barcode": "111",
             "to_sort": 3, "margin": 1200.5, "margin_gross": 1800.0, "wb_net": 4},
            {"article": "A1", "name": "Товар A1", "size": "44", "barcode": "222",
             "to_sort": 2, "margin": 1200.5, "margin_gross": 1800.0, "wb_net": 1},
        ], "meta": {}}

    monkeypatch.setattr(packing.replenish_service, "replenish_rows", fake_replenish)

    draft = packing.build_draft(db, date_from=date(2026, 1, 1), date_to=date(2026, 1, 31))
    assert draft["count"] == 2
    by_size = {i["size"]: i for i in draft["items"]}
    assert by_size["42"]["need_qty"] == 3
    assert by_size["42"]["available_qty"] == 5
    assert by_size["42"]["pack_qty"] == 3
    assert by_size["44"]["available_qty"] == 1
    assert by_size["44"]["pack_qty"] == 1
    # Экономика: маржа/прибыль артикульные, продано — нетто по размеру.
    assert by_size["42"]["margin"] == 1200.5
    assert by_size["42"]["margin_gross"] == 1800.0
    assert by_size["42"]["sells"] == 4
    assert by_size["44"]["sells"] == 1

    res = packing.commit_draft(db, draft)
    assert res["ok"] is True
    assert Path(res["backup_file"]).exists()
    assert Path(res["packing_file"]).exists()
    assert (root / "ORIGINAL").exists()

    after = pd.read_excel(stock_path)
    qty = {str(r["Размер"]): int(r["Остаток"]) for _, r in after.iterrows()}
    assert qty["42"] == 2
    assert qty["44"] == 0

    hist = packing.list_packing_lists(db)
    assert len(hist) == 1
    assert hist[0]["status"] == "committed"

    rev = packing.revert_packing_list(db, res["id"])
    assert rev["ok"] is True
    restored = pd.read_excel(stock_path)
    qty2 = {str(r["Размер"]): int(r["Остаток"]) for _, r in restored.iterrows()}
    assert qty2["42"] == 5
    assert qty2["44"] == 1
    pl = db.get(models.PackingList, res["id"])
    assert pl.status == "reverted"


def test_packing_revert_blocked_when_stock_changed(db, tmp_path, monkeypatch):
    root, stock_path = _setup_stock(db, tmp_path, monkeypatch)
    monkeypatch.setattr(packing.replenish_service, "replenish_rows", lambda *a, **k: {"rows": [
        {"article": "A1", "name": "Товар A1", "size": "42", "barcode": "111", "to_sort": 1},
    ], "meta": {}})
    draft = packing.build_draft(db, date_from=date(2026, 1, 1), date_to=date(2026, 1, 31))
    res = packing.commit_draft(db, draft)
    df = pd.read_excel(stock_path)
    df.loc[df["Размер"] == 42, "Остаток"] = 99
    df.to_excel(stock_path, index=False)
    try:
        packing.revert_packing_list(db, res["id"])
        assert False, "expected PackingError"
    except packing.PackingError as e:
        assert "изменился" in str(e).lower()


def test_allocate_by_priority_weights():
    codes = ["ip_prudnikov_wb", "oo_joinco", "ip_prudnikov"]
    w = packing.DEFAULT_CABINET_WEIGHTS
    assert packing.allocate_by_priority(1, codes, w) == {
        "ip_prudnikov_wb": 0, "oo_joinco": 0, "ip_prudnikov": 1,
    }
    assert packing.allocate_by_priority(3, codes, w) == {
        "ip_prudnikov_wb": 1, "oo_joinco": 1, "ip_prudnikov": 1,
    }
    assert packing.allocate_by_priority(5, codes, w) == {
        "ip_prudnikov_wb": 1, "oo_joinco": 2, "ip_prudnikov": 2,
    }


def test_normalize_allocation_caps_to_pack_qty():
    codes = ["ip_prudnikov_wb", "oo_joinco", "ip_prudnikov"]
    alloc = {"ip_prudnikov_wb": 3, "oo_joinco": 3, "ip_prudnikov": 3}
    norm = packing.normalize_allocation(alloc, codes, 5)
    assert sum(norm.values()) == 5
    assert norm["ip_prudnikov_wb"] <= 3 and norm["oo_joinco"] <= 3 and norm["ip_prudnikov"] <= 3


def test_export_draft_frame_columns_and_visibility():
    draft = {
        "date_to": "2026-11-30",
        "cabinets": [
            {"code": "ip_prudnikov_wb", "name": "ИП WB"},
            {"code": "oo_joinco", "name": "ООО"},
        ],
        "items": [{
            "article": "A1", "name": "Товар A1", "size": "42", "barcode": "111",
            "need_qty": 3, "available_qty": 5, "pack_qty": 2,
            "margin": 1200.5, "margin_gross": 1800.0, "sells": 4,
            "allocation": {"ip_prudnikov_wb": 1, "oo_joinco": 1},
            "status": "partial",
        }],
    }
    df = packing.export_draft_frame(draft)
    assert list(df.columns) == [
        "Артикул", "Наименование", "Размер", "Штрихкод", "Нужно", "В наличии",
        "В упаковку", "Продано шт.", "Прибыль", "Маржа до себестоимости",
        "В ИП WB", "В ООО", "Статус",
    ]
    assert df.iloc[0]["Артикул"] == "A1"
    assert df.iloc[0]["В ИП WB"] == 1
    assert df.iloc[0]["Продано шт."] == 4
    assert df.iloc[0]["Прибыль"] == 1200.5
    sub = packing.export_draft_frame(draft, "article,pack_qty,cab_oo_joinco")
    assert list(sub.columns) == ["Артикул", "В упаковку", "В ООО"]


def test_export_draft_to_analytics_writes_and_archives(tmp_path):
    class _Info:
        code = "ip_prudnikov_wb"

    draft = {
        "date_from": "2026-11-01", "date_to": "2026-11-30",
        "cabinets": [{"code": "ip_prudnikov_wb", "name": "ИП WB"}],
        "items": [{
            "article": "A1", "name": "Товар A1", "size": "42", "barcode": "111",
            "need_qty": 3, "available_qty": 5, "pack_qty": 2,
            "margin": 100.0, "margin_gross": 150.0, "sells": 4,
            "allocation": {"ip_prudnikov_wb": 2}, "status": "ok",
        }],
    }
    res = packing.export_draft_to_analytics(
        None, draft, _Info(), root=str(tmp_path))
    folder = tmp_path / "ОБЩИЕ" / "АНАЛИТИКА"
    assert res["file"] == "Упаковочный лист (ip_prudnikov_wb).xlsx"
    assert res["folder"] == str(folder)
    assert res["rows"] == 1
    path = folder / res["file"]
    assert path.exists()
    df = pd.read_excel(path, sheet_name="Упаковочный лист")
    assert "Прибыль" in df.columns and "Маржа до себестоимости" in df.columns
    assert "Продано шт." in df.columns

    # Повторная запись: прежняя версия уходит в ARCHIVE с тем же именем.
    packing.export_draft_to_analytics(None, draft, _Info(), root=str(tmp_path))
    archive = folder / "ARCHIVE" / "Упаковочный лист (ip_prudnikov_wb)_archive.xlsx"
    assert archive.exists()
    assert path.exists()


def test_build_draft_passes_articles_to_replenish(db, tmp_path, monkeypatch):
    _setup_stock(db, tmp_path, monkeypatch)
    seen = {}

    def fake_replenish(*args, **kwargs):
        seen.update(kwargs)
        return {"rows": [], "meta": {}}

    monkeypatch.setattr(packing.replenish_service, "replenish_rows", fake_replenish)
    packing.build_draft(
        db, date_from=date(2026, 1, 1), date_to=date(2026, 1, 31),
        articles={"A1"},
    )
    assert seen["articles"] == {"A1"}
