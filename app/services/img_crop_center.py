# -*- coding: utf-8 -*-
"""«Кроп изображений → от центра»: силуэт ищется заливкой от середины кадра.

Третий режим. Обычный кроп ищет рамку от краёв кадра и ломается, когда по
краям не белый фон: стена, потолок, пол, руки, посторонние предметы. Здесь
наоборот — начинаем с модели и идём наружу:

1. берём точку в кадре — середина по горизонтали, 1/3 сверху (обычно это
   лицо/грудь модели, то есть заведомо «не фон»);
2. заливкой расходимся по не-белым пикселям: это модель и одежда;
3. заливка упирается в почти белый фон — там силуэт заканчивается (голова,
   руки по бокам, ноги внизу);
4. берём прямоугольник силуэта и вписываем его в белую канву категории с
   запасом: по бокам и сверху/снизу он настраивается отдельно, потому что у
   кадра в полный рост именно вертикальный запас решает, насколько близко
   голова и обувь к краям. Всё, что было за пределами силуэта (стена, потолок,
   посторонние предметы), в кадр не попадает.

Нейросеть (``img_cutout``) даёт более точную маску, но этот режим заметно
быстрее (заливка вместо инференса) и не требует модели. Он же страхует, если
u2net не поставился.

Ограничение эвристики: белая одежда считается фоном (она «почти белая»),
поэтому силуэт может обрезаться по ней. Для таких кадров есть режим u2net.
"""

from __future__ import annotations

import io
import logging
import zipfile
from typing import Optional, Sequence

import numpy as np
from PIL import Image, ImageOps

from app.services import img_cropper as crop_service
from app.services import img_cutout as cutout_service

log = logging.getLogger(__name__)

#: Пиксель считается белым фоном, если все каналы не ниже этого порога.
#: 232 выбрано по реальным кадрам: чище отделяет модель от стены, но не
#: «съедает» светло-серые детали одежды. При 245 заливка утекает в стену.
BACKGROUND_MIN = 232
#: Чувствительность к белому по умолчанию, %: 232/255 ≈ 9 %. Чем выше
#: значение, тем более серый пиксель всё ещё считается фоном. Это нужно,
#: например, когда пол чуть серый — иначе заливка принимает его за силуэт
#: и граница кадра уходит в пол.
DEFAULT_WHITE_SENS = 9
MAX_WHITE_SENS = 30
#: Рабочее разрешение заливки: больше — точнее, но медленнее (Python-цикл).
WORK_MAX_SIDE = 900
#: Сид: ровно 1/3 высоты, середина по горизонтали.
SEED_Y_FRACTION = 1.0 / 3.0
#: Доли кадра, при которых bbox считается провалом эвристики.
MIN_SUBJECT_FRACTION = 0.02
MAX_SUBJECT_FRACTION = 0.95


def _work_image(img: Image.Image) -> Image.Image:
    """Уменьшить кадр для заливки: на полном разрешении Python-цикл слишком долог."""
    width, height = img.size
    scale = WORK_MAX_SIDE / float(max(width, height))
    if scale >= 1.0:
        return img
    return img.resize(
        (max(1, int(width * scale)), max(1, int(height * scale))), Image.BILINEAR
    )


def white_threshold(sensitivity: Optional[float]) -> int:
    """Чувствительность к белому (0…30 %) → минимальная яркость канала.

    0 % — только чистый белый (255), 9 % — прежний порог 232, 30 % — уже
    заметно серый (178) считается фоном. ``None`` и нечисло дают значение
    по умолчанию, поэтому старые вызовы ведут себя как раньше.
    """
    try:
        value = DEFAULT_WHITE_SENS if sensitivity is None else float(sensitivity)
    except (TypeError, ValueError):
        value = DEFAULT_WHITE_SENS
    value = min(max(value, 0.0), float(MAX_WHITE_SENS))
    return int(round(255.0 * (1.0 - value / 100.0)))


def white_thresholds(
    sensitivity: Optional[float] = None,
    top: Optional[float] = None,
    bottom: Optional[float] = None,
) -> tuple[int, int]:
    """Пороги для верха и низа кадра; отсутствующее значение берётся из базового."""
    base = DEFAULT_WHITE_SENS if sensitivity is None else sensitivity
    hi = base if top is None else top
    lo = base if bottom is None else bottom
    return white_threshold(hi), white_threshold(lo)


def background_mask(
    rgb: np.ndarray,
    threshold: int = BACKGROUND_MIN,
    *,
    threshold_bottom: Optional[int] = None,
) -> np.ndarray:
    """Маска фона: почти белые пиксели (все каналы ≥ порога).

    ``threshold`` относится к верхнему краю кадра, ``threshold_bottom`` — к
    нижнему; между ними порог меняется линейно. Так чувствительность сверху
    и снизу можно крутить независимо: серый пол внизу станет фоном, а потолок
    вверху останется частью кадра, если его порог оставить строгим.
    """
    minimum = rgb[:, :, :3].min(axis=2)
    if threshold_bottom is None or int(threshold_bottom) == int(threshold):
        return minimum >= int(threshold)
    height = minimum.shape[0]
    row_threshold = np.linspace(
        float(threshold), float(threshold_bottom), height, dtype=np.float32
    )[:, None]
    return minimum >= row_threshold


def seed_point(subject: np.ndarray) -> Optional[tuple[int, int]]:
    """Точка старта заливки: центр по горизонтали, 1/3 сверху.

    Если она попала на белое (модель смещена или одета в белое), ищем
    ближайший не-белый пиксель в окне до четверти кадра.
    """
    height, width = subject.shape[:2]
    cx = width // 2
    cy = int(height * SEED_Y_FRACTION)
    if subject[cy, cx]:
        return cx, cy
    rx = max(1, width // 4)
    ry = max(1, height // 4)
    y0, y1 = max(0, cy - ry), min(height, cy + ry + 1)
    x0, x1 = max(0, cx - rx), min(width, cx + rx + 1)
    ys, xs = np.nonzero(subject[y0:y1, x0:x1])
    if not len(ys):
        return None
    k = int(np.argmin((ys + y0 - cy) ** 2 + (xs + x0 - cx) ** 2))
    return int(xs[k] + x0), int(ys[k] + y0)


def fill_bbox(subject: np.ndarray, seed: tuple[int, int]) -> Optional[tuple[int, int, int, int]]:
    """Связная область от ``seed`` по маске ``subject`` и её bbox.

    Заливка построчная (scanline): находим сплошной отрезок строки, помечаем
    его и ставим в очередь соседние отрезки сверху/снизу. Так на 900 px
    уходит ~0.1 с на кадр вместо секунд при обходе по пикселям.
    """
    height, width = subject.shape[:2]
    cx, cy = seed
    if not (0 <= cx < width and 0 <= cy < height) or not subject[cy, cx]:
        return None

    seen = np.zeros_like(subject, dtype=bool)
    stack: list[tuple[int, int]] = [(cx, cy)]
    min_x, min_y, max_x, max_y = cx, cy, cx, cy

    while stack:
        x, y = stack.pop()
        if seen[y, x]:
            continue
        left = x
        while left > 0 and subject[y, left - 1] and not seen[y, left - 1]:
            left -= 1
        right = x
        while right + 1 < width and subject[y, right + 1] and not seen[y, right + 1]:
            right += 1
        seen[y, left:right + 1] = True
        min_x, max_x = min(min_x, left), max(max_x, right)
        min_y, max_y = min(min_y, y), max(max_y, y)

        for ny in (y - 1, y + 1):
            if ny < 0 or ny >= height:
                continue
            row = subject[ny, left:right + 1] & ~seen[ny, left:right + 1]
            xs = np.nonzero(row)[0]
            if not len(xs):
                continue
            starts = np.split(xs, np.nonzero(np.diff(xs) > 1)[0] + 1)
            for part in starts:
                stack.append((left + int(part[0]), ny))

    return min_x, min_y, max_x + 1, max_y + 1


def subject_box(
    img: Image.Image,
    *,
    white_sens: Optional[float] = None,
    white_sens_top: Optional[float] = None,
    white_sens_bottom: Optional[float] = None,
) -> Optional[tuple[int, int, int, int]]:
    """bbox силуэта в координатах исходного кадра (эвристика от центра).

    ``white_sens`` — общая чувствительность к белому, %, ``white_sens_top`` и
    ``white_sens_bottom`` — отдельно для верха и низа кадра. По умолчанию все
    три ``None``, то есть порог 232 как и раньше.
    """
    work = _work_image(img)
    rgb = np.asarray(work, dtype=np.uint8)
    top_threshold, bottom_threshold = white_thresholds(
        white_sens, white_sens_top, white_sens_bottom
    )
    subject = ~background_mask(
        rgb, top_threshold, threshold_bottom=bottom_threshold
    )
    seed = seed_point(subject)
    if seed is None:
        return None
    box = fill_bbox(subject, seed)
    if box is None:
        return None
    work_w, work_h = work.size
    area = ((box[2] - box[0]) * (box[3] - box[1])) / float(work_w * work_h)
    if not (MIN_SUBJECT_FRACTION <= area <= MAX_SUBJECT_FRACTION):
        log.info("Эвристика от центра: подозрительный силуэт (%.1f%% кадра)", area * 100)
        return None
    scale_x = img.width / float(work_w)
    scale_y = img.height / float(work_h)
    return (
        max(0, int(round(box[0] * scale_x))),
        max(0, int(round(box[1] * scale_y))),
        min(img.width, int(round(box[2] * scale_x))),
        min(img.height, int(round(box[3] * scale_y))),
    )


def center_crop_image(
    img: Image.Image,
    type_clothes: str,
    margin: float = cutout_service.DEFAULT_MARGIN,
    margin_y: Optional[float] = None,
    margin_top: Optional[float] = None,
    margin_bottom: Optional[float] = None,
    *,
    white_sens: Optional[float] = None,
    white_sens_top: Optional[float] = None,
    white_sens_bottom: Optional[float] = None,
) -> Image.Image:
    """Обрезать кадр по силуэту, найденному от центра, и вписать в канву.

    ``margin`` — поле по бокам, ``margin_top``/``margin_bottom`` — сверху и
    снизу (``None`` — как ``margin_y``, а без него — как ``margin``). Верх и
    низ задаются раздельно: голова и обувь могут стоять на разном удалении
    от краёв. ``white_sens*`` — насколько серый пиксель ещё считается белым
    фоном при поиске силуэта (см. ``background_mask``).
    """
    params = crop_service.params_for(type_clothes)
    fixed = ImageOps.exif_transpose(img) or img
    if fixed.mode != "RGB":
        fixed = fixed.convert("RGB")

    box = subject_box(
        fixed,
        white_sens=white_sens,
        white_sens_top=white_sens_top,
        white_sens_bottom=white_sens_bottom,
    )
    if box is None or box[2] - box[0] < 8 or box[3] - box[1] < 8:
        log.info("Эвристика от центра не нашла силуэт — обычный кроп")
        return crop_service.crop_image(fixed, type_clothes)

    rgb = fixed.crop(box)
    # Кроп прямоугольный: всё внутри рамки — это модель и её белый фон.
    alpha = Image.new("L", rgb.size, 255)
    return cutout_service.compose_on_canvas(
        rgb, alpha, params, margin, margin_y, margin_top, margin_bottom
    )


def _to_jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def center_crop_images(
    items: Sequence[tuple[str, bytes]],
    type_clothes: str,
    margin: float = cutout_service.DEFAULT_MARGIN,
    margin_y: Optional[float] = None,
    margin_top: Optional[float] = None,
    margin_bottom: Optional[float] = None,
    *,
    white_sens: Optional[float] = None,
    white_sens_top: Optional[float] = None,
    white_sens_bottom: Optional[float] = None,
) -> io.BytesIO:
    """Обработать пары ``(имя_файла, байты)`` и вернуть ZIP с JPEG-ами."""
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in items:
            with Image.open(io.BytesIO(data)) as im:
                out = center_crop_image(
                    im, type_clothes, margin, margin_y, margin_top, margin_bottom,
                    white_sens=white_sens, white_sens_top=white_sens_top,
                    white_sens_bottom=white_sens_bottom,
                )
            stem = name.rsplit(".", 1)[0] if "." in name else name
            zf.writestr(f"{stem}.JPG", _to_jpeg(out))
    zbuf.seek(0)
    return zbuf
