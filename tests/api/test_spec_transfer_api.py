# -*- coding: utf-8 -*-
"""T-106: API переноса спецификации (/api/spec-transfer/*)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.services import storage_settings
from tests.spec_transfer_fixtures import make_template, make_wb_spec


@pytest.fixture()
def specs_root(tmp_path, monkeypatch):
    root = tmp_path / "specs"
    folder = root / "OZON" / "001_04.12.2026"
    folder.mkdir(parents=True)
    make_template(folder / "Джинсы_04.12.2026.xlsx")
    make_wb_spec(folder / "Одежда-2026-12-04.xlsx")
    (root / "WB").mkdir()
    monkeypatch.setattr(storage_settings, "specs_root", lambda db=None: str(root))
    return root, folder


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_profiles_list(client, specs_root):
    resp = client.get("/api/spec-transfer/profiles")
    assert resp.status_code == 200
    profiles = resp.json()["profiles"]
    assert any(p["id"] == "dzhinsy" and p["title"] == "Джинсы" for p in profiles)


def test_folders_navigation(client, specs_root):
    root, folder = specs_root
    resp = client.get("/api/spec-transfer/folders", params={"path": ""})
    assert resp.status_code == 200
    data = resp.json()
    assert data["folder"] == str(root.resolve())
    assert {f["name"] for f in data["folders"]} == {"OZON", "WB"}
    assert data["parent"] is None

    resp = client.get("/api/spec-transfer/folders", params={"path": str(folder)})
    body = resp.json()
    names = {f["name"] for f in body["files"]}
    assert names == {"Джинсы_04.12.2026.xlsx", "Одежда-2026-12-04.xlsx"}
    assert body["parent"] == "OZON"


def test_folder_outside_root_is_rejected(client, specs_root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    resp = client.get("/api/spec-transfer/folders", params={"path": str(outside)})
    assert resp.status_code == 400
    assert "вне корня" in resp.json()["detail"]


def test_scan_preview_build_and_download(client, specs_root):
    _root, folder = specs_root
    template = folder / "Джинсы_04.12.2026.xlsx"
    before = _sha(template)
    payload = {"folder": str(folder), "profile": "dzhinsy"}

    scan = client.post("/api/spec-transfer/scan", json=payload)
    assert scan.status_code == 200
    info = scan.json()
    assert info["ready"] is True
    assert info["template"]["name"] == template.name
    assert info["source"]["name"] == "Одежда-2026-12-04.xlsx"
    assert info["source"]["rows"] == 3

    preview = client.post("/api/spec-transfer/preview", json=payload)
    assert preview.status_code == 200
    body = preview.json()
    assert body["summary"]["written"] == 3
    assert len(body["sample"]) == 3
    assert body["outputs"]["filled_exists"] is False

    build = client.post("/api/spec-transfer/build", json=payload)
    assert build.status_code == 200
    built = build.json()
    assert built["written"] is True
    assert Path(built["outputs"]["filled"]).is_file()
    assert Path(built["outputs"]["report"]).is_file()
    assert _sha(template) == before

    filled = client.get("/api/spec-transfer/download",
                        params={"folder": str(folder), "kind": "filled"})
    assert filled.status_code == 200
    assert filled.content[:2] == b"PK"
    assert "spreadsheetml" in filled.headers["content-type"]
    assert "attachment" in filled.headers["content-disposition"]

    report = client.get("/api/spec-transfer/download",
                        params={"folder": str(folder), "kind": "report"})
    assert report.status_code == 200
    assert "Перенос спецификации" in report.text
    assert "Карточек: 2" in report.text


def test_download_missing_result_is_404(client, specs_root):
    _root, folder = specs_root
    resp = client.get("/api/spec-transfer/download",
                      params={"folder": str(folder), "kind": "filled"})
    assert resp.status_code == 404
    assert "сначала выполните перенос" in resp.json()["detail"]


def test_invalid_profile_and_folder(client, specs_root):
    _root, folder = specs_root
    bad_profile = client.post("/api/spec-transfer/scan",
                              json={"folder": str(folder), "profile": "../evil"})
    assert bad_profile.status_code == 400

    missing = client.post("/api/spec-transfer/scan",
                          json={"folder": str(folder / "нет")})
    assert missing.status_code == 400
    assert "не найдена" in missing.json()["detail"].lower()


def test_scan_without_files_returns_400(client, specs_root):
    root, _folder = specs_root
    resp = client.post("/api/spec-transfer/scan", json={"folder": str(root / "WB")})
    assert resp.status_code == 400
    assert "xlsx" in resp.json()["detail"].lower()
