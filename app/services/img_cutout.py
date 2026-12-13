# -*- coding: utf-8 -*-
"""«Кроп изображений → вырезание модели»: u2net отделяет силуэт от фона.

Модель u2net (ONNX, вход 320×320) запускается через onnxruntime. Пакет
``rembg`` не используется: он требует Python ≥ 3.11 и numpy ≥ 2.3, а сервер
работает на Python 3.9 / numpy 1.24. Здесь та же модель, но только инференс —
без pymatting, scikit-image и прочих зависимостей rembg.

Зачем это нужно: при съёмке на белом фоне он не всегда влезает в кадр — по
краям остаются стена, потолок, пол, руки, посторонние предметы. Простой кроп
такие кадры не спасает, потому что «лишнее» может быть темнее самой модели.
Нейросеть же находит именно силуэт, поэтому на канву попадает только он.

Пайплайн одного фото:

1. u2net → маска силуэта (модель + одежда), без учёта того, что вокруг;
2. bbox по маске + небольшой запас, кроп RGB и альфы;
3. вписывание в канву категории (пропорции — из ``img_cropper``) так, чтобы
   вокруг силуэта осталось ``margin`` процентов свободного поля.

Если маска пустая или, наоборот, покрывает почти весь кадр (сеть не нашла
силуэт), фото обрабатывается обычным кропом: лучше рабочая картинка, чем
пустая канва.

Модель лежит в ``settings.seg_model_dir`` (по умолчанию ``~/.u2net``) и при
первом запуске скачивается один раз (``MODEL_URL``, ~176 МБ).
"""

from __future__ import annotations

import io
import logging
import os
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from app.config import settings
from app.services import img_cropper as crop_service

log = logging.getLogger(__name__)

#: Откуда брать u2net: релиз rembg (файл модели, а не пакет).
MODEL_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net.onnx"
MODEL_FILENAME = "u2net.onnx"
#: Вход u2net фиксирован — 320×320, как в оригинале.
INPUT_SIZE = 320
#: Свободное поле вокруг силуэта на канве, % стороны канвы.
DEFAULT_MARGIN = 6
#: Поле сверху и снизу по умолчанию: у вертикальных кадров высота ограничивает
#: масштаб, поэтому именно оно решает, насколько близко голова и обувь к краям.
DEFAULT_MARGIN_Y = 5
MAX_MARGIN = 25
#: Нормировка входа (ImageNet), как в rembg.
_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(3, 1, 1)
_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(3, 1, 1)
MASK_THRESHOLD = 0.5
#: Маска меньше/больше этих долей кадра считается провалом сегментации.
EMPTY_MASK_FRACTION = 0.004
FULL_MASK_FRACTION = 0.97
#: u2net отдаёт маску 320×320: после растягивания до 3000 px её плавный
#: переход превращается в «дымку» шириной 10–20 px. Контрастная кривая вокруг
#: 0.5 сужает переход до 1–3 px, а лёгкое размытие убирает ступеньки.
EDGE_SHARPNESS = 8.0
EDGE_FEATHER = 0.7


class CutoutError(RuntimeError):
    """Модель недоступна: нет файла, не скачалась или нет onnxruntime."""


_session = None
_session_lock = threading.Lock()


def model_dir() -> Path:
    """Папка с моделью: ``seg_model_dir`` из настроек или ``~/.u2net``."""
    raw = str(getattr(settings, "seg_model_dir", "") or "").strip()
    return Path(raw) if raw else Path.home() / ".u2net"


def model_path() -> Path:
    return model_dir() / MODEL_FILENAME


def ensure_model(*, download: bool = True, timeout: int = 600) -> Path:
    """Путь к модели; при отсутствии — скачать один раз.

    Скачивание — во временный ``*.part`` с последующим ``os.replace``, чтобы
    оборванная загрузка не оставила «половину» модели, которую onnxruntime
    потом не откроет.
    """
    path = model_path()
    if path.is_file() and path.stat().st_size > 0:
        return path
    if not download:
        raise CutoutError(f"Модель u2net не найдена: {path}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        log.info("Скачиваю u2net: %s → %s", MODEL_URL, path)
        with urllib.request.urlopen(MODEL_URL, timeout=timeout) as resp, open(tmp, "wb") as fh:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
        os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001 - сеть/диск/таймаут — всё в одну ошибку
        try:
            path.with_suffix(path.suffix + ".part").unlink()
        except OSError:
            pass
        raise CutoutError(
            f"Не удалось скачать модель u2net в {path}: {exc}. "
            f"Скачайте {MODEL_URL} вручную и положите в {path.parent}."
        ) from exc
    return path


def _get_session():
    """onnxruntime-сессия u2net (кэшируется, создаётся один раз)."""
    global _session
    if _session is not None:
        return _session
    with _session_lock:
        if _session is not None:
            return _session
        try:
            import onnxruntime as ort
        except ImportError as exc:  # pragma: no cover - зависит от окружения
            raise CutoutError(
                "Не установлен onnxruntime: нужен пакет onnxruntime==1.19.2."
            ) from exc
        path = ensure_model()
        try:
            _session = ort.InferenceSession(
                str(path), providers=["CPUExecutionProvider"]
            )
        except Exception as exc:  # noqa: BLE001 - битый файл/несовместимая модель
            raise CutoutError(f"Не удалось открыть модель {path}: {exc}") from exc
        return _session


def segment_mask(img: Image.Image) -> np.ndarray:
    """Маска силуэта 0..1 размером с ``img`` (u2net, min-max нормировка)."""
    sess = _get_session()
    fixed = ImageOps.exif_transpose(img) or img
    if fixed.mode != "RGB":
        fixed = fixed.convert("RGB")

    small = fixed.resize((INPUT_SIZE, INPUT_SIZE), Image.LANCZOS)
    arr = np.asarray(small, dtype=np.float32) / 255.0
    batch = ((arr.transpose(2, 0, 1) - _MEAN) / _STD)[None].astype(np.float32)
    inp = sess.get_inputs()[0].name
    pred = sess.run(None, {inp: batch})[0][0, 0]

    lo = float(pred.min())
    hi = float(pred.max())
    if hi > lo:
        mask = (pred - lo) / (hi - lo)
    else:
        mask = np.zeros_like(pred)
    full = Image.fromarray((mask * 255).astype(np.uint8)).resize(
        fixed.size, Image.LANCZOS
    )
    return np.asarray(full, dtype=np.float32) / 255.0


def subject_box(
    mask: np.ndarray,
    *,
    threshold: float = MASK_THRESHOLD,
    pad: float = 0.02,
) -> Optional[tuple[int, int, int, int]]:
    """bbox силуэта ``(left, top, right, bottom)`` + запас, обрезанный по кадру."""
    ys, xs = np.nonzero(mask > threshold)
    if not len(ys):
        return None
    h, w = mask.shape[:2]
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    pad_x = int(round((x1 - x0) * pad))
    pad_y = int(round((y1 - y0) * pad))
    return (
        max(0, x0 - pad_x),
        max(0, y0 - pad_y),
        min(w, x1 + pad_x),
        min(h, y1 + pad_y),
    )


def _clamp_margin(margin: float) -> float:
    try:
        value = float(margin)
    except (TypeError, ValueError):
        value = DEFAULT_MARGIN
    return min(max(value, 0.0), float(MAX_MARGIN)) / 100.0


def _vertical_margins(
    margin: float,
    margin_y: Optional[float] = None,
    margin_top: Optional[float] = None,
    margin_bottom: Optional[float] = None,
) -> tuple[float, float]:
    """Поля сверху и снизу в долях высоты канвы.

    Приоритет: ``margin_top``/``margin_bottom`` (раздельные поля) → ``margin_y``
    (одинаковое вертикальное поле) → ``margin`` (старое поведение). ``None``
    означает «не задано», поэтому 0 — это осознанный ноль, а не отсутствие.
    """
    base = margin if margin_y is None else margin_y
    top = base if margin_top is None else margin_top
    bottom = base if margin_bottom is None else margin_bottom
    return _clamp_margin(top), _clamp_margin(bottom)


def _sharpen_alpha(alpha: Image.Image) -> Image.Image:
    """Сузить мягкий переход маски и добавить лёгкое сглаживание.

    Маска u2net приходит с 320×320, поэтому её край — не линия, а градиент.
    После растягивания до размеров кадра он и даёт «размытые границы».
    Кривая вокруг 0.5 оставляет от градиента 1–3 px, поэтому силуэт выглядит
    чётким, но без ступенек и без жёсткого «вырезания ножницами».
    """
    arr = np.asarray(alpha, dtype=np.float32) / 255.0
    arr = np.clip((arr - 0.5) * EDGE_SHARPNESS + 0.5, 0.0, 1.0)
    sharp = Image.fromarray((arr * 255).astype(np.uint8), "L")
    return sharp.filter(ImageFilter.GaussianBlur(EDGE_FEATHER))


def compose_on_canvas(
    rgb: Image.Image,
    alpha: Image.Image,
    params: crop_service.CropParams,
    margin: float = DEFAULT_MARGIN,
    margin_y: Optional[float] = None,
    margin_top: Optional[float] = None,
    margin_bottom: Optional[float] = None,
) -> Image.Image:
    """Вписать вырезанный силуэт в белую канву.

    ``margin`` — поле слева и справа, % стороны канвы; ``margin_top`` и
    ``margin_bottom`` — поле над головой и под обувью, % высоты канвы.
    ``margin_y`` — старое общее вертикальное поле: используется, только если
    соответствующий край не задан отдельно. Разделять верх и низ нужно потому,
    что у кадра «в полный рост» масштаб ограничивает высота: только
    вертикальное поле задаёт, насколько близко голова и обувь к краям.
    """
    canvas_w = params.white_block_width
    canvas_h = params.white_block_height
    free_x = _clamp_margin(margin)
    free_top, free_bottom = _vertical_margins(
        margin, margin_y, margin_top, margin_bottom
    )
    limit_w = max(1, int(round(canvas_w * (1.0 - 2.0 * free_x))))
    band_top = int(round(canvas_h * free_top))
    band_bottom = int(round(canvas_h * (1.0 - free_bottom)))
    band_top = min(max(band_top, 0), canvas_h - 1)
    band_bottom = min(max(band_bottom, band_top + 1), canvas_h)
    limit_h = band_bottom - band_top

    width, height = rgb.size
    scale = min(limit_w / width, limit_h / height)
    new_w = max(1, int(round(width * scale)))
    new_h = max(1, int(round(height * scale)))

    if (new_w, new_h) != (width, height):
        rgb = rgb.resize((new_w, new_h), Image.LANCZOS)
        alpha = alpha.resize((new_w, new_h), Image.LANCZOS)
    # Переход сужается уже в масштабе канвы: до уменьшения он был бы
    # «размазан» интерполяцией вместе с фото.
    alpha = _sharpen_alpha(alpha)

    canvas = Image.new("RGB", (canvas_w, canvas_h), (255, 255, 255))
    # Внутри полосы между заданными полями силуэт стоит по центру: при
    # ограничении по высоте полоса равна высоте силуэта, и поля получаются
    # ровно такими, как заданы; при ограничении по ширине остаток делится
    # поровну между верхом и низом.
    y = band_top + (limit_h - new_h) // 2
    canvas.paste(rgb, ((canvas_w - new_w) // 2, y), alpha)
    return canvas


def cutout_image(
    img: Image.Image,
    type_clothes: str,
    margin: float = DEFAULT_MARGIN,
    mask: Optional[np.ndarray] = None,
    margin_y: Optional[float] = None,
    margin_top: Optional[float] = None,
    margin_bottom: Optional[float] = None,
) -> Image.Image:
    """Вырезать силуэт и вернуть фото на белой канве категории.

    ``mask`` нужен тестам: без него маска считается моделью.
    ``margin_top``/``margin_bottom`` — поле над головой и под обувью
    (по умолчанию оба как ``margin_y``, а без него — как ``margin``).
    """
    params = crop_service.params_for(type_clothes)
    fixed = ImageOps.exif_transpose(img) or img
    if fixed.mode != "RGB":
        fixed = fixed.convert("RGB")

    if mask is None:
        mask = segment_mask(fixed)
    mask = np.clip(np.asarray(mask, dtype=np.float32), 0.0, 1.0)
    if mask.shape[:2] != (fixed.height, fixed.width):
        resized = Image.fromarray((mask * 255).astype(np.uint8)).resize(
            fixed.size, Image.LANCZOS
        )
        mask = np.asarray(resized, dtype=np.float32) / 255.0

    filled = float((mask > MASK_THRESHOLD).mean())
    box = subject_box(mask)
    if box is None or filled < EMPTY_MASK_FRACTION or filled > FULL_MASK_FRACTION:
        log.info(
            "u2net не нашёл силуэт (%.2f%% кадра) — обычный кроп", filled * 100
        )
        return crop_service.crop_image(fixed, type_clothes)

    rgb = fixed.crop(box)
    alpha = Image.fromarray((mask * 255).astype(np.uint8), "L").crop(box)
    return compose_on_canvas(
        rgb, alpha, params, margin, margin_y, margin_top, margin_bottom
    )


def _to_jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def cutout_images(
    items: Sequence[tuple[str, bytes]],
    type_clothes: str,
    margin: float = DEFAULT_MARGIN,
    margin_y: Optional[float] = None,
    margin_top: Optional[float] = None,
    margin_bottom: Optional[float] = None,
) -> io.BytesIO:
    """Обработать пары ``(имя_файла, байты)`` и вернуть ZIP с JPEG-ами."""
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in items:
            with Image.open(io.BytesIO(data)) as im:
                out = cutout_image(
                    im, type_clothes, margin, margin_y=margin_y,
                    margin_top=margin_top, margin_bottom=margin_bottom,
                )
            stem = name.rsplit(".", 1)[0] if "." in name else name
            zf.writestr(f"{stem}.JPG", _to_jpeg(out))
    zbuf.seek(0)
    return zbuf
