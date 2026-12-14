# -*- coding: utf-8 -*-
"""«Кроп изображений → от центра»: силуэт заливкой, без нейросети."""

import io
import zipfile

import numpy as np
from PIL import Image, ImageDraw

from app.services import img_crop_center as c
from app.services import img_cropper as cropper

CANVAS = (2250, 3000)


def _scene(w=600, h=900, box=(250, 100, 450, 800), extra=None):
    im = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle(box, fill=(40, 50, 60))
    if extra:
        draw.rectangle(extra, fill=(30, 30, 30))
    return im


def _dark_bbox(img):
    a = np.asarray(img.convert("L"))
    ys, xs = np.nonzero(a < 200)
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def _white_corners(img, size=6):
    a = np.asarray(img)
    return (
        a[:size, :size].min() == 255
        and a[:size, -size:].min() == 255
        and a[-size:, :size].min() == 255
        and a[-size:, -size:].min() == 255
    )


# ------------------------------------------------------------------ маска


def test_background_mask_is_near_white():
    rgb = np.array([
        [[255, 255, 255], [240, 238, 236], [231, 231, 231]],
        [[200, 200, 200], [250, 250, 250], [0, 0, 0]],
    ], dtype=np.uint8)
    mask = c.background_mask(rgb)
    assert mask.tolist() == [[True, True, False], [False, True, False]]


def test_white_sens_maps_percent_to_background_threshold():
    """9 % — прежний порог 232, больше % — порог ниже, 0 % — только 255."""
    assert c.white_threshold(None) == 232
    assert c.white_threshold(9) == 232
    assert c.white_threshold(0) == 255
    assert c.white_threshold(20) == 204
    assert c.white_threshold(99) == c.white_threshold(c.MAX_WHITE_SENS)


def test_background_mask_threshold_varies_from_top_to_bottom():
    rgb = np.full((10, 2, 3), 220, dtype=np.uint8)
    mask = c.background_mask(rgb, 232, threshold_bottom=200)
    assert not mask[0].any()        # сверху 220 < 232 → не фон
    assert mask[-1].all()           # снизу 220 ≥ 200 → фон
    assert mask[5:].all()           # и в нижней половине уже фон


def test_seed_point_is_one_third_height():
    subject = np.zeros((900, 600), dtype=bool)
    subject[200:800, 250:450] = True
    assert c.seed_point(subject) == (300, 300)


def test_seed_point_moves_to_nearest_subject():
    subject = np.zeros((900, 600), dtype=bool)
    subject[280:320, 340:360] = True       # справа от центра
    x, y = c.seed_point(subject)
    assert subject[y, x]
    assert 340 <= x < 360 and 280 <= y < 320


def test_seed_point_without_subject_is_none():
    assert c.seed_point(np.zeros((900, 600), dtype=bool)) is None


# ------------------------------------------------------------------ силуэт


def test_subject_box_finds_model():
    im = _scene()
    box = c.subject_box(im)
    assert box is not None
    left, top, right, bottom = box
    assert abs(left - 250) <= 2 and abs(top - 100) <= 2
    assert abs(right - 451) <= 2 and abs(bottom - 801) <= 2


def test_bottom_white_sens_keeps_gray_floor_out_of_subject():
    """Пол 222 при пороге 232 — часть силуэта; при 20 % снизу — уже фон."""
    im = Image.new("RGB", (600, 900), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((250, 100, 450, 560), fill=(40, 50, 60))
    d.rectangle((0, 560, 600, 899), fill=(222, 222, 222))
    _x0, _y0, _x1, bottom = c.subject_box(im)
    assert bottom == 900
    left, top, right, bottom = c.subject_box(im, white_sens_bottom=20)
    assert (left, top, right, bottom) == (250, 100, 451, 560)


def test_top_white_sens_keeps_gray_ceiling_out_of_subject():
    """Серый потолок вверху уходит из bbox, если поднять чувствительность сверху."""
    im = Image.new("RGB", (600, 900), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, 600, 299), fill=(228, 228, 228))
    d.rectangle((250, 300, 450, 700), fill=(40, 50, 60))
    _x0, top, _x1, _bottom = c.subject_box(im)
    assert top == 0
    left, top, right, bottom = c.subject_box(im, white_sens_top=20)
    assert (left, top, right, bottom) == (250, 300, 451, 701)


def test_foreign_object_outside_subject_is_ignored():
    im = _scene(extra=(520, 20, 580, 80))   # посторонний предмет вверху справа
    left, top, right, bottom = c.subject_box(im)
    assert right <= 460 and top >= 95


def test_subject_box_follows_both_legs():
    """Ноги врозь: заливка от ноги проходит через верх и охватывает обе."""
    im = Image.new("RGB", (600, 900), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((200, 100, 400, 160), fill=(40, 50, 60))   # торс
    d.rectangle((200, 160, 250, 800), fill=(40, 50, 60))   # левая нога
    d.rectangle((350, 160, 400, 800), fill=(40, 50, 60))   # правая нога
    left, top, right, bottom = c.subject_box(im)
    assert left <= 205 and right >= 396
    assert top <= 105 and bottom >= 795


def test_subject_box_all_dark_frame_is_rejected():
    im = Image.new("RGB", (600, 900), (10, 10, 10))
    assert c.subject_box(im) is None


def test_subject_box_white_frame_is_rejected():
    im = Image.new("RGB", (600, 900), (255, 255, 255))
    assert c.subject_box(im) is None


# ------------------------------------------------------------------ канва


def test_center_crop_puts_subject_on_white_canvas():
    out = c.center_crop_image(_scene(), "Одежда по пояс", 6)
    assert out.size == CANVAS
    assert _white_corners(out)


def test_center_crop_margin_is_percentage_of_canvas_side():
    """Запас 6 % → силуэт 88 % высоты, 20 % → 60 % (bbox без лишнего отступа)."""
    for margin, expected in ((6, 0.88), (20, 0.60)):
        out = c.center_crop_image(_scene(), "Одежда по пояс", margin)
        _x0, y0, _x1, y1 = _dark_bbox(out)
        ratio = (y1 - y0 + 1) / out.height
        assert abs(ratio - expected) < 0.01, f"margin={margin}: {ratio:.3f}"


def test_center_crop_vertical_margin_is_separate():
    """Вертикальный запас не зависит от бокового: 2 % → модель 96 % высоты."""
    out = c.center_crop_image(_scene(), "Одежда по пояс", 6, 2)
    _x0, y0, _x1, y1 = _dark_bbox(out)
    assert abs((y1 - y0 + 1) / out.height - 0.96) < 0.01
    assert _white_corners(out)


def test_center_crop_top_and_bottom_are_independent():
    """Верх и низ задаются раздельно: 2 % сверху, 10 % снизу."""
    out = c.center_crop_image(
        _scene(), "Одежда по пояс", 6, margin_top=2, margin_bottom=10
    )
    _x0, y0, _x1, y1 = _dark_bbox(out)
    assert abs(y0 / out.height - 0.02) < 0.01, f"сверху {y0}"
    assert abs((out.height - 1 - y1) / out.height - 0.10) < 0.01
    assert abs((y1 - y0 + 1) / out.height - 0.88) < 0.01
    assert _white_corners(out)


def test_center_crop_applies_white_sens_to_detected_frame():
    """Поднятая чувствительность снизу убирает серый пол из итогового кадра."""
    im = Image.new("RGB", (600, 900), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((250, 100, 450, 560), fill=(40, 50, 60))
    d.rectangle((0, 560, 600, 899), fill=(222, 222, 222))
    point = (CANVAS[0] // 2, 2750)       # без настройки сюда попадает пол
    plain = c.center_crop_image(im, "Одежда по пояс", 6)
    tuned = c.center_crop_image(im, "Одежда по пояс", 6, white_sens_bottom=20)
    assert plain.getpixel(point)[0] >= 200      # пол остался в рамке
    assert tuned.getpixel(point)[0] < 100       # рамка сжалась до модели
    assert _white_corners(tuned)


def test_center_crop_keeps_foreign_object_out():
    im = _scene(extra=(520, 20, 580, 80))
    out = c.center_crop_image(im, "Одежда по пояс", 6)
    x0, _y0, x1, _y1 = _dark_bbox(out)
    assert (x1 - x0 + 1) / out.width < 0.5      # только модель, без предмета


def test_center_crop_white_frame_falls_back_to_plain_crop():
    im = Image.new("RGB", (600, 900), (255, 255, 255))
    out = c.center_crop_image(im, "Одежда по пояс", 6)
    assert np.array_equal(np.asarray(out), np.asarray(cropper.crop_image(im, "Одежда по пояс")))


def test_center_crop_images_returns_zip_with_jpeg():
    buf = io.BytesIO()
    _scene().save(buf, format="PNG")
    out = c.center_crop_images([("photo.png", buf.getvalue())], "Одежда по пояс", 6)
    z = zipfile.ZipFile(out)
    assert z.namelist() == ["photo.JPG"]
    im = Image.open(io.BytesIO(z.read("photo.JPG")))
    assert im.mode == "RGB"
    assert im.size == CANVAS
