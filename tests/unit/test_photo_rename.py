# -*- coding: utf-8 -*-
"""«Размножить имена» → переименование фото в папке (T-113)."""

import pytest

from app.services import photo_rename as svc


@pytest.fixture(autouse=True)
def journal(tmp_path, monkeypatch):
    """Журнал — во временном файле, чтобы не трогать data/ приложения."""
    path = tmp_path / "rename_journal.json"
    monkeypatch.setattr(svc, "JOURNAL_PATH", path)
    return path


def _photo(folder, name, data=b"x"):
    path = folder / name
    path.write_bytes(data)
    return path


def test_natural_key_numeric_order():
    names = ["IMG_10.JPG", "IMG_2.JPG", "IMG_1.JPG"]
    assert sorted(names, key=svc.natural_key) == ["IMG_1.JPG", "IMG_2.JPG", "IMG_10.JPG"]


def test_natural_key_mixed_case_and_types():
    names = ["b2", "A10", "a9", "B1"]
    assert sorted(names, key=svc.natural_key) == ["a9", "A10", "B1", "b2"]


def test_target_name_keeps_native_suffix():
    assert svc.target_name("ART-1.JPG", ".jpeg") == "ART-1.jpeg"
    assert svc.target_name("ART-1.JPG", ".png") == "ART-1.png"
    assert svc.target_name("  ART-1.JPG ", ".jpg") == "ART-1.jpg"


def test_normalize_folder_strips_quotes(tmp_path):
    raw = '  "%s"  ' % tmp_path
    assert svc.normalize_folder(raw) == tmp_path
    assert svc.normalize_folder("") is None
    assert svc.normalize_folder(None) is None


def test_build_plan_happy_path(tmp_path):
    _photo(tmp_path, "IMG_10.JPG")
    _photo(tmp_path, "IMG_2.JPG")
    plan = svc.build_plan(str(tmp_path), ["A-1.JPG", "B-1.JPG"])
    assert plan["photos_count"] == 2
    assert plan["names_count"] == 2
    assert [p["from"] for p in plan["pairs"]] == ["IMG_2.JPG", "IMG_10.JPG"]
    assert [p["to"] for p in plan["pairs"]] == ["A-1.JPG", "B-1.JPG"]
    assert plan["can_apply"] is True
    assert svc.plan_messages(plan) == []


def test_build_plan_skips_non_images_and_subfolders(tmp_path):
    _photo(tmp_path, "IMG_1.JPG")
    _photo(tmp_path, "notes.txt")
    (tmp_path / "Готовые").mkdir()
    plan = svc.build_plan(str(tmp_path), ["A-1.JPG"])
    assert plan["photos_count"] == 1
    assert plan["skipped_files"] == 1
    assert plan["subfolders"] == 1
    assert plan["can_apply"] is True


def test_build_plan_more_photos_than_names(tmp_path):
    _photo(tmp_path, "IMG_1.JPG")
    _photo(tmp_path, "IMG_2.JPG")
    plan = svc.build_plan(str(tmp_path), ["A-1.JPG"])
    assert plan["extra_photos"] == ["IMG_2.JPG"]
    assert plan["can_apply"] is False
    msg = " ".join(svc.plan_messages(plan))
    assert "Фото больше, чем имён" in msg and "IMG_2.JPG" in msg


def test_build_plan_more_names_than_photos(tmp_path):
    _photo(tmp_path, "IMG_1.JPG")
    plan = svc.build_plan(str(tmp_path), ["A-1.JPG", "A-2.JPG"])
    assert plan["missing_names"] == ["A-2.JPG"]
    assert plan["can_apply"] is False
    assert "Имён больше, чем фото" in " ".join(svc.plan_messages(plan))


def test_build_plan_invalid_name(tmp_path):
    _photo(tmp_path, "IMG_1.JPG")
    plan = svc.build_plan(str(tmp_path), ["A?1.JPG"])
    assert plan["invalid_names"] and "запрещённые символы" in plan["invalid_names"][0]["reason"]
    assert plan["can_apply"] is False


def test_build_plan_reserved_windows_name(tmp_path):
    _photo(tmp_path, "IMG_1.JPG")
    plan = svc.build_plan(str(tmp_path), ["CON.JPG"])
    assert plan["invalid_names"]
    assert "зарезервированное" in plan["invalid_names"][0]["reason"]


def test_build_plan_duplicate_targets(tmp_path):
    _photo(tmp_path, "IMG_1.JPG")
    _photo(tmp_path, "IMG_2.JPG")
    plan = svc.build_plan(str(tmp_path), ["A-1.JPG", "a-1.jpg"])
    assert plan["conflicts"]
    assert plan["can_apply"] is False


def test_build_plan_target_is_foreign_entry(tmp_path):
    _photo(tmp_path, "IMG_1.JPG")
    (tmp_path / "A-1.jpg").mkdir()  # не фото, но имя занято
    plan = svc.build_plan(str(tmp_path), ["A-1.JPG"])
    assert plan["conflicts"]
    assert "уже есть в папке" in plan["conflicts"][0]
    assert plan["can_apply"] is False


def test_build_plan_missing_folder(tmp_path):
    plan = svc.build_plan(str(tmp_path / "нет"), ["A-1.JPG"])
    assert plan["can_apply"] is False
    assert "Папка не найдена" in plan["errors"][0]


def test_build_plan_empty_folder(tmp_path):
    plan = svc.build_plan(str(tmp_path), ["A-1.JPG"])
    assert plan["can_apply"] is False
    assert any("нет изображений" in e for e in plan["errors"])


def test_build_plan_already_renamed_is_noop(tmp_path):
    _photo(tmp_path, "A-1.jpg")
    _photo(tmp_path, "A-2.jpg")
    plan = svc.build_plan(str(tmp_path), ["A-1.JPG", "A-2.JPG"])
    assert plan["unchanged"] == 2
    assert plan["already_renamed"] is True
    assert plan["can_apply"] is False


def test_apply_renames_in_place(tmp_path):
    first = _photo(tmp_path, "IMG_1.JPG", b"one")
    second = _photo(tmp_path, "IMG_2.JPG", b"two")
    res = svc.apply_plan(str(tmp_path), ["A-1.JPG", "A-2.JPG"])
    assert res["ok"] is True and res["renamed"] == 2 and res["journal_saved"] is True
    assert not first.exists() and not second.exists()
    assert (tmp_path / "A-1.jpg").read_bytes() == b"one"
    assert (tmp_path / "A-2.jpg").read_bytes() == b"two"
    assert svc.can_undo(tmp_path) is True


def test_apply_swap_uses_two_phase(tmp_path):
    _photo(tmp_path, "ART-1.JPG", b"one")
    _photo(tmp_path, "ART-2.JPG", b"two")
    res = svc.apply_plan(str(tmp_path), ["ART-2.JPG", "ART-1.JPG"])
    assert res["ok"] is True
    assert (tmp_path / "ART-1.JPG").read_bytes() == b"two"
    assert (tmp_path / "ART-2.JPG").read_bytes() == b"one"


def test_apply_refuses_on_count_mismatch(tmp_path):
    _photo(tmp_path, "IMG_1.JPG")
    _photo(tmp_path, "IMG_2.JPG")
    res = svc.apply_plan(str(tmp_path), ["A-1.JPG"])
    assert res["ok"] is False
    assert res["renamed"] == 0
    assert (tmp_path / "IMG_1.JPG").exists() and (tmp_path / "IMG_2.JPG").exists()


def test_apply_refuses_on_conflict(tmp_path):
    _photo(tmp_path, "IMG_1.JPG")
    (tmp_path / "A-1.jpg").mkdir()
    res = svc.apply_plan(str(tmp_path), ["A-1.JPG"])
    assert res["ok"] is False and (tmp_path / "IMG_1.JPG").exists()


def test_apply_rolls_back_on_move_error(tmp_path, monkeypatch):
    _photo(tmp_path, "IMG_1.JPG", b"one")
    _photo(tmp_path, "IMG_2.JPG", b"two")
    real = svc._move

    def flaky(src, dst):
        if dst.name == "A-2.JPG":
            raise OSError("файл занят")
        return real(src, dst)

    monkeypatch.setattr(svc, "_move", flaky)
    res = svc.apply_plan(str(tmp_path), ["A-1.JPG", "A-2.JPG"])
    assert res["ok"] is False
    assert res["rolled_back"] is True
    assert "файл занят" in res["errors"][0]
    assert (tmp_path / "IMG_1.JPG").read_bytes() == b"one"
    assert (tmp_path / "IMG_2.JPG").read_bytes() == b"two"
    assert not (tmp_path / "A-1.jpg").exists()


def test_undo_restores_previous_names(tmp_path):
    _photo(tmp_path, "IMG_1.JPG", b"one")
    assert svc.apply_plan(str(tmp_path), ["A-1.JPG"])["ok"] is True
    res = svc.undo(str(tmp_path))
    assert res["ok"] is True and res["restored"] == 1
    assert (tmp_path / "IMG_1.JPG").read_bytes() == b"one"
    assert svc.can_undo(tmp_path) is False
    assert "Нет истории" in svc.undo(str(tmp_path))["errors"][0]


def test_undo_blocked_when_name_taken(tmp_path):
    _photo(tmp_path, "IMG_1.JPG", b"one")
    assert svc.apply_plan(str(tmp_path), ["A-1.JPG"])["ok"] is True
    _photo(tmp_path, "IMG_1.JPG", b"new")
    res = svc.undo(str(tmp_path))
    assert res["ok"] is False
    assert "уже занято" in " ".join(res["errors"])


def test_undo_without_journal(tmp_path):
    _photo(tmp_path, "IMG_1.JPG")
    res = svc.undo(str(tmp_path))
    assert res["ok"] is False and "Нет истории" in res["errors"][0]


def test_journal_only_keeps_own_folder(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    _photo(tmp_path, "IMG_1.JPG")
    _photo(other, "IMG_1.JPG")
    assert svc.apply_plan(str(tmp_path), ["A-1.JPG"])["ok"] is True
    assert svc.can_undo(tmp_path) is True
    assert svc.can_undo(other) is False
