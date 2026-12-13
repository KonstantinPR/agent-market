# -*- coding: utf-8 -*-
"""«Кроп изображений → вырезание модели»: u2net на белую канву."""

import io
import types
import zipfile

import numpy as np
import pytest
from PIL import Image, ImageDraw

from app.config import settings
from app.services import img_cropper as cropper
from app.services import img_cutout as c

CANVAS = (2250, 3000)


class _FakeSession:
    """Заглушка onnxruntime-сессии: маска-прямоугольник по центру кадра."""

    def __init__(self, box=(0.30, 0.10, 0.70, 0.90)):
        self.box = box

    def get_inputs(self):
        return [types.SimpleNamespace(name="input.1")]

    def run(self, _outputs, _feeds):  # noqa: D401 - сигнатура onnxruntime
        arr = np.zeros((1, 1, c.INPUT_SIZE, c.INPUT_SIZE), dtype=np.float32)
        left, top, right, bottom = [int(v * c.INPUT_SIZE) for v in self.box]
        arr[:, :, top:bottom, left:right] = 5.0
        return [arr]


class _Resp:
    def __init__(self, data: bytes):
        self._buf = io.BytesIO(data)

    def read(self, size=-1):
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _img(w=400, h=800):
    im = Image.new("RGB", (w, h), (255, 255, 255))
    for x in range(w // 3, w * 2 // 3):
        for y in range(h // 5, h * 4 // 5):
            im.putpixel((x, y), (30, 40, 60))
    return im


def _png(im):
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _rect_mask(w, h, box=None):
    mask = np.zeros((h, w), dtype=np.float32)
    left, top, right, bottom = box or (w // 3, h // 5, w * 2 // 3, h * 4 // 5)
    mask[top:bottom, left:right] = 1.0
    return mask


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


# ------------------------------------------------------------------ модель


def test_model_path_uses_setting(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "seg_model_dir", str(tmp_path))
    assert c.model_path() == tmp_path / c.MODEL_FILENAME


def test_ensure_model_keeps_existing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "seg_model_dir", str(tmp_path))
    path = tmp_path / c.MODEL_FILENAME
    path.write_bytes(b"model")

    def _boom(*_a, **_kw):
        raise AssertionError("скачивание не нужно, файл уже есть")

    monkeypatch.setattr(c.urllib.request, "urlopen", _boom)
    assert c.ensure_model() == path


def test_ensure_model_offline_without_file_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "seg_model_dir", str(tmp_path))
    with pytest.raises(c.CutoutError):
        c.ensure_model(download=False)


def test_ensure_model_downloads_atomically(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "seg_model_dir", str(tmp_path))
    monkeypatch.setattr(
        c.urllib.request, "urlopen", lambda url, timeout=None: _Resp(b"weights")
    )
    path = c.ensure_model()
    assert path.read_bytes() == b"weights"
    assert not (tmp_path / (c.MODEL_FILENAME + ".part")).exists()


def test_ensure_model_download_error_is_cutout_error(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "seg_model_dir", str(tmp_path))

    def _fail(*_a, **_kw):
        raise OSError("no network")

    monkeypatch.setattr(c.urllib.request, "urlopen", _fail)
    with pytest.raises(c.CutoutError) as exc:
        c.ensure_model()
    assert "u2net" in str(exc.value)


# ------------------------------------------------------------------ маска


def test_segment_mask_resizes_to_image(monkeypatch):
    monkeypatch.setattr(c, "_session", _FakeSession())
    im = _img(200, 400)
    mask = c.segment_mask(im)
    assert mask.shape == (400, 200)
    assert 0.0 <= float(mask.min()) and float(mask.max()) <= 1.0
    assert mask[200, 100] > 0.9          # центр — силуэт
    assert mask[2, 2] < 0.1              # угол — фон


def test_segment_mask_flat_output_is_empty(monkeypatch):
    class _Flat(_FakeSession):
        def run(self, _outputs, _feeds):
            return [np.full((1, 1, c.INPUT_SIZE, c.INPUT_SIZE), 7.0, dtype=np.float32)]

    monkeypatch.setattr(c, "_session", _Flat())
    assert float(c.segment_mask(_img(120, 240)).max()) == 0.0


def test_subject_box_pads_and_clips():
    mask = np.zeros((100, 200), dtype=np.float32)
    mask[20:60, 50:120] = 1.0
    left, top, right, bottom = c.subject_box(mask, pad=0.1)
    assert left < 50 and top < 20 and right > 120 and bottom > 60
    assert (left, top) >= (0, 0)
    assert (right, bottom) <= (200, 100)


def test_subject_box_empty_mask_is_none():
    assert c.subject_box(np.zeros((10, 10), dtype=np.float32)) is None


# ------------------------------------------------------------------ канва


def test_cutout_image_puts_subject_on_white_canvas():
    im = _img()
    out = c.cutout_image(im, "Одежда по пояс", mask=_rect_mask(*im.size))
    assert out.size == CANVAS
    assert _white_corners(out)


def test_cutout_margin_shrinks_subject():
    im = _img()
    mask = _rect_mask(*im.size)
    small = c.cutout_image(im, "Одежда по пояс", margin=0, mask=mask)
    big = c.cutout_image(im, "Одежда по пояс", margin=20, mask=mask)
    x0, y0, x1, y1 = _dark_bbox(small)
    bx0, by0, bx1, by1 = _dark_bbox(big)
    assert (bx1 - bx0) < (x1 - x0) and (by1 - by0) < (y1 - y0)
    assert _white_corners(big)


def test_cutout_margin_is_percentage_of_canvas_side():
    """20 % запаса = силуэт ~58 % высоты канвы, 6 % — ~85 % (плюс 2 % к bbox)."""
    im = _img()
    mask = _rect_mask(*im.size)
    for margin, expected in ((6, 0.846), (20, 0.577)):
        out = c.cutout_image(im, "Одежда по пояс", margin=margin, mask=mask)
        _x0, y0, _x1, y1 = _dark_bbox(out)
        ratio = (y1 - y0 + 1) / out.height
        assert abs(ratio - expected) < 0.01, f"margin={margin}: {ratio:.3f}"


def test_cutout_vertical_margin_is_separate():
    """Поле сверху/снизу задаётся отдельно: 0 % — модель почти вплотную к краям."""
    im = _img()
    mask = _rect_mask(*im.size)
    tall = c.cutout_image(im, "Одежда по пояс", margin=25, margin_y=0, mask=mask)
    _x0, y0, _x1, y1 = _dark_bbox(tall)
    ratio = (y1 - y0 + 1) / tall.height
    assert abs(ratio - 1 / 1.04) < 0.01, f"margin_y=0: {ratio:.3f}"
    assert _white_corners(tall)

    short = c.cutout_image(im, "Одежда по пояс", margin=0, margin_y=25, mask=mask)
    _bx0, by0, _bx1, by1 = _dark_bbox(short)
    assert (by1 - by0 + 1) / short.height < 0.55


def _canvas_gaps(out):
    """Отступы сверху и снизу от края канвы до тёмного силуэта, px."""
    ys, _xs = np.nonzero(np.asarray(out.convert("L")) < 128)
    return int(ys.min()), int(out.height - 1 - ys.max())


def test_compose_top_and_bottom_margins_are_independent():
    """3 % сверху и 12 % снизу дают ровно такие отступы на канве."""
    params = cropper.params_for("Одежда по пояс")
    rgb = Image.new("RGB", (400, 2400), (10, 10, 10))
    alpha = Image.new("L", (400, 2400), 255)
    out = c.compose_on_canvas(
        rgb, alpha, params, 6, margin_top=3, margin_bottom=12
    )
    top, bottom = _canvas_gaps(out)
    assert abs(top - round(out.height * 0.03)) <= 3, f"сверху {top}"
    assert abs(bottom - round(out.height * 0.12)) <= 3, f"снизу {bottom}"


def test_compose_margin_top_overrides_only_top():
    """Верх задан отдельно, низ падает на старое общее значение margin_y."""
    params = cropper.params_for("Одежда по пояс")
    rgb = Image.new("RGB", (400, 2400), (10, 10, 10))
    alpha = Image.new("L", (400, 2400), 255)
    out = c.compose_on_canvas(
        rgb, alpha, params, 6, margin_y=8, margin_top=2
    )
    top, bottom = _canvas_gaps(out)
    assert abs(top - round(out.height * 0.02)) <= 3, f"сверху {top}"
    assert abs(bottom - round(out.height * 0.08)) <= 3, f"снизу {bottom}"


def test_compose_legacy_margin_y_stays_symmetric():
    """Старый margin_y без раздельных полей — одинаковый отступ сверху и снизу."""
    params = cropper.params_for("Одежда по пояс")
    rgb = Image.new("RGB", (400, 2400), (10, 10, 10))
    alpha = Image.new("L", (400, 2400), 255)
    out = c.compose_on_canvas(rgb, alpha, params, 6, 8)
    top, bottom = _canvas_gaps(out)
    assert abs(top - round(out.height * 0.08)) <= 3
    assert abs(top - bottom) <= 2


def _ramp_mask(w, h, slope=6, left=100, right=300):
    """Маска с плавным краем, как у u2net после растягивания с 320×320."""
    x = np.arange(w, dtype=np.float32)
    ramp = np.minimum(np.clip((x - left) / slope, 0, 1),
                      np.clip((right - x) / slope, 0, 1))
    return np.repeat(ramp[None, :], h, axis=0)


def test_cutout_edge_is_sharp_not_smudged():
    """Плавный край маски сужается до считанных пикселей на канве."""
    im = Image.new("RGB", (400, 800), (255, 255, 255))
    ImageDraw.Draw(im).rectangle((60, 100, 339, 699), fill=(20, 20, 20))
    out = c.cutout_image(im, "Модель в полный рост", 6, mask=_ramp_mask(400, 800))
    lum = np.asarray(out.convert("L"))
    ys, _xs = np.nonzero(lum < 200)
    row = lum[(ys.min() + ys.max()) // 2]
    soft = int(((row > 40) & (row < 215)).sum())
    assert soft <= 8, f"переход края слишком широкий: {soft} px"


def test_cutout_margin_is_clamped():
    im = _img()
    mask = _rect_mask(*im.size)
    too_big = c.cutout_image(im, "Одежда по пояс", margin=500, mask=mask)
    clamp = c.cutout_image(im, "Одежда по пояс", margin=c.MAX_MARGIN, mask=mask)
    assert np.array_equal(np.asarray(too_big), np.asarray(clamp))


def test_cutout_empty_mask_falls_back_to_plain_crop():
    im = _img()
    out = c.cutout_image(im, "Одежда по пояс", mask=np.zeros((im.height, im.width), np.float32))
    assert np.array_equal(np.asarray(out), np.asarray(cropper.crop_image(im, "Одежда по пояс")))


def test_cutout_full_mask_falls_back_to_plain_crop():
    im = _img()
    out = c.cutout_image(im, "Одежда по пояс", mask=np.ones((im.height, im.width), np.float32))
    assert np.array_equal(np.asarray(out), np.asarray(cropper.crop_image(im, "Одежда по пояс")))


def test_cutout_images_returns_zip_with_jpeg(monkeypatch):
    def _fake_mask(_img):
        return _rect_mask(_img.width, _img.height)

    monkeypatch.setattr(c, "segment_mask", _fake_mask)
    buf = c.cutout_images([("photo.png", _png(_img()))], "Одежда по пояс", 6)
    z = zipfile.ZipFile(buf)
    assert z.namelist() == ["photo.JPG"]
    out = Image.open(io.BytesIO(z.read("photo.JPG")))
    assert out.mode == "RGB"
    assert out.size == CANVAS
