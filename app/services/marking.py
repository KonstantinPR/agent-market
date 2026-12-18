# -*- coding: utf-8 -*-
"""T-116: GTIN каталога и коды маркировки «Честный знак».

GTIN — идентификатор товара (8/12/13/14 цифр, у нас хранится как 14 цифр
с ведущими нулями), один на товар или размер. Код маркировки (КМ) — уникален
на каждую единицу: ``01<GTIN>21<серийник>⟨GS⟩91<код проверки>⟨GS⟩92<крипто⟩``.
Фирма присылает КМ построчно по 3 строки на код; склейка идёт через GS (0x1D) —
именно такой байтовый ряд кодируется в Data Matrix.

Ничего не пишет в сеть: только нормализация/валидация GTIN и утилиты для
бэкфилла и разбора кодов.
"""
from __future__ import annotations

import os
import re
from io import BytesIO
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.services import article_tokens as article_tokens_service

#: GS (Group Separator) — разделитель application identifier в коде маркировки.
GS = "\x1d"
GTIN_LEN = 14

#: Пока путь шаблона фирмы фиксированный; позже — настройка личного кабинета
#: (как и остальные ссылки). Env-переменная позволяет не править код при смене
#: компьютера/шаблона.
DEFAULT_TEMPLATE = Path(
    r"C:\Users\1\Desktop\Новая папка (15)"
    r"\Прудников_одежда (2) (1) 1032_191026.xlsx"
)
TEMPLATE_ENV = "AGENT_MARKET_MARKING_TEMPLATE"

#: Лист шаблона заявки и колонки, которые разрешено заполнять. Остальные
#: (D/F/W/X/Y) — формулы и «не редактировать», их сохраняем как есть.
REQUEST_SHEET = "ОДЕЖДА v1.6"
REQUEST_DATA_START = 16
REQUEST_INPUT_COLS = (1, 2, 3, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15,
                      16, 17, 18, 19, 20, 21, 22)


def normalize_gtin(value) -> str:
    """Ячейка Excel/текст → GTIN из 14 цифр с ведущими нулями.

    Числа из Excel приходят как ``4670630636090.0``; хвост ``.0`` и
    нецифровые разделители (пробелы, дефисы) убираются. Короткий код
    дополняется слева нулями: GTIN-13 ``4607063063609`` есть тот же
    GTIN-14 ``04607063063609`` (контрольная цифра при этом не меняется).
    """
    s = str(value if value is not None else "").strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    digits = re.sub(r"\D", "", s)
    if not digits:
        return ""
    if len(digits) < GTIN_LEN:
        digits = digits.zfill(GTIN_LEN)
    return digits[:GTIN_LEN]


def check_digit(prefix: str) -> str:
    """Контрольная цифра GTIN: веса 3,1 справа налево по всем цифрам префикса."""
    total = 0
    for i, ch in enumerate(reversed(prefix)):
        if not ch.isdigit():
            return ""
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return str((10 - total % 10) % 10)


def is_valid_gtin(value) -> bool:
    digits = normalize_gtin(value)
    return len(digits) == GTIN_LEN and check_digit(digits[:-1]) == digits[-1]


def split_code_lines(raw: str) -> list[str]:
    """Текст файла фирмы → список полныхКМ.

    Формат «3 строки на код» (``01…21…`` / ``91…`` / ``92…``) склеивается
    через GS. Одиночные строки (один код на строку) пропускаются как есть —
    так можно печатать и коды, уже склеенные где-то ещё.
    """
    lines = [ln.strip() for ln in str(raw or "").replace("\r", "\n").split("\n")]
    lines = [ln for ln in lines if ln]
    out: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if (ln.startswith("01") and len(ln) >= 18
                and i + 2 < len(lines)
                and lines[i + 1].startswith("91")
                and lines[i + 2].startswith("92")):
            out.append(GS.join((ln, lines[i + 1], lines[i + 2])))
            i += 3
        else:
            out.append(ln)
            i += 1
    return out


def parse_code(raw: str) -> dict:
    """Полный КМ → ``{full, gtin, serial, check, crypto, valid}``."""
    full = str(raw or "").strip()
    parts = full.split(GS)
    out = {"full": full, "gtin": "", "serial": "", "check": "", "crypto": "", "valid": False}
    if len(parts) != 3:
        # Уже склеенный код без GS: всё равно попробуем вытащить GTIN из 01.
        one = parts[0]
        if one.startswith("01") and len(one) >= 16:
            out["gtin"] = one[2:16]
        out["valid"] = is_valid_gtin(out["gtin"])
        return out
    ai01, ai91, ai92 = parts
    if not (ai01.startswith("01") and ai91.startswith("91") and ai92.startswith("92")):
        return out
    out.update({
        "gtin": ai01[2:16],
        "serial": ai01[18:] if ai01[16:18] == "21" else "",
        "check": ai91[2:],
        "crypto": ai92[2:],
        "valid": is_valid_gtin(ai01[2:16]),
    })
    return out


def effective_gtin(db: Session, article: str, size: str = "") -> str:
    """GTIN размера, иначе GTIN товара (приоритет как у barcode)."""
    srow = db.query(models.ProductSize).filter_by(
        article=article, size=size or "").first()
    if srow is not None and (srow.gtin or "").strip():
        return srow.gtin
    prod = db.get(models.Product, article)
    return (prod.gtin if prod is not None else "") or ""


def backfill_gtin(db: Session, only_empty: bool = True) -> dict:
    """Заполнить пустые GTIN из валидных 12/13-цифровых баркодов.

    Существующие значения не трогаются: GTIN, заданный вручную или импортом,
    важнее догадки по баркоду карточки.
    """
    counts = {"sizes": 0, "products": 0, "unchanged": 0}
    for srow in db.query(models.ProductSize).all():
        if only_empty and (srow.gtin or "").strip():
            counts["unchanged"] += 1
            continue
        cand = normalize_gtin(srow.barcode)
        if cand and is_valid_gtin(cand):
            srow.gtin = cand
            counts["sizes"] += 1
        else:
            counts["unchanged"] += 1
    for prod in db.query(models.Product).all():
        if only_empty and (prod.gtin or "").strip():
            counts["unchanged"] += 1
            continue
        cand = normalize_gtin(prod.barcode)
        if cand and is_valid_gtin(cand):
            prod.gtin = cand
            counts["products"] += 1
        else:
            counts["unchanged"] += 1
    db.commit()
    return counts


def template_path() -> Path:
    """Путь к шаблону фирмы (env → фиксированный путь; позже настройка ЛК)."""
    custom = (os.environ.get(TEMPLATE_ENV) or "").strip()
    return Path(custom) if custom else DEFAULT_TEMPLATE


def _canonical_article(db: Session, article: str) -> str:
    """Артикул склада может быть алиасом WB/Ozon — резолвим в каталог."""
    arts, _ = article_tokens_service.resolve_articles(db, [article])
    if arts:
        return sorted(arts)[0]
    return article


def request_rows(db: Session, doc_id: int) -> list[dict]:
    """Строки прихода → данные для заявки фирмы.

    GTIN берём по размеру с фолбэком на товар; недостающие атрибуты (вид
    товара, ТНВЭД, пол, страна, РД) остаются пустыми — пользователь заполнит
    их в скачанном Excel или позже в настройках кабинета.
    """
    doc = db.get(models.WarehouseDoc, doc_id)
    if doc is None:
        raise ValueError("Документ прихода не найден")
    if doc.doc_type != "receipt":
        raise ValueError("Заявка ЧЗ строится только по приходу")
    out: list[dict] = []
    for it in doc.items:
        art = _canonical_article(db, it.article)
        prod = db.get(models.Product, art)
        out.append({
            "doc_id": doc_id,
            "article": art,
            "source_article": it.article,
            "name": it.name or (prod.name if prod else "") or art,
            "size": it.size or "",
            "barcode": it.barcode or (prod.barcode if prod else "") or "",
            "quantity": int(it.quantity or 0),
            "price": float(it.price or 0),
            "gtin": effective_gtin(db, art, it.size or ""),
            "brand": (prod.brand if prod else "") or "",
            "composition": (prod.composition if prod else "") or "",
        })
    return out


def build_request_xlsx(db: Session, doc_id: int) -> BytesIO:
    """Копия живого шаблона фирмы, заполненная по оприходованному товару.

    Сохраняются все 4 листа, справочники, пример и формулы: openpyxl грузит
    книгу как есть, мы чистим только вводимые ячейки строк данных и пишем
    известные значения. GTIN — текстом, чтобы не потерять ведущий ноль.
    """
    from openpyxl import load_workbook

    path = template_path()
    if not path.is_file():
        raise FileNotFoundError(f"Шаблон заявки ЧЗ не найден: {path}")
    rows = request_rows(db, doc_id)
    wb = load_workbook(path)
    ws = wb[REQUEST_SHEET]

    for idx, r in enumerate(rows):
        excel_row = REQUEST_DATA_START + idx
        # В шаблоне строка 16 — заполненный пример: убираем его вводимые
        # ячейки, иначе в заявку попал бы чужой товар и чужие коды ТНВЭД.
        for col in REQUEST_INPUT_COLS:
            ws.cell(row=excel_row, column=col).value = None

        def put(col: int, value, *, text: bool = False):
            cell = ws.cell(row=excel_row, column=col)
            if value in (None, ""):
                return
            cell.value = value
            if text:
                cell.number_format = "@"

        put(1, r["barcode"], text=True)       # БАРКОД (если требуется)
        put(2, r["gtin"], text=True)          # GTIN — ведущие нули
        put(3, r["quantity"])                 # КОЛИЧЕСТВО
        put(7, r["brand"] or "Без товарного знака")
        put(8, "Артикул")                     # только формулировка, по шаблону
        put(9, r["article"], text=True)       # ЗНАЧЕНИЕ артикула
        # J(10) вид товара, K(11) цвет, L(12) пол, M(13) тип размера — пусто
        put(14, r["size"], text=True)         # ЗНАЧЕНИЕ размера
        put(15, r["composition"])             # СОСТАВ (есть в каталоге)
        # P(16) ТНВЭД, Q(17) регламент, R(18) страна, T..V (РД) — пусто
        put(19, r["price"] or None)           # ЦЕНА ДЛЯ УПД (необязательно)

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def create_batches(db: Session, doc_id: int) -> list[models.MarkingBatch]:
    """Явно по кнопке: по одной партии на GTIN из прихода.

    Повторное нажатие не дублирует партии — ищем существующую по (doc, gtin).
    """
    rows = request_rows(db, doc_id)
    grouped: dict[str, int] = {}
    for r in rows:
        if not r["gtin"]:
            continue
        grouped[r["gtin"]] = grouped.get(r["gtin"], 0) + r["quantity"]
    out: list[models.MarkingBatch] = []
    for gtin, qty in sorted(grouped.items()):
        batch = db.execute(
            select(models.MarkingBatch).where(
                models.MarkingBatch.doc_id == doc_id,
                models.MarkingBatch.gtin == gtin,
            )
        ).scalar_one_or_none()
        if batch is None:
            batch = models.MarkingBatch(doc_id=doc_id, gtin=gtin,
                                        quantity=qty, note=f"Приход №{doc_id}")
            db.add(batch)
        else:
            batch.quantity = qty
        out.append(batch)
    db.commit()
    for b in out:
        db.refresh(b)
    return out


def read_codes_file(name: str, data: bytes) -> str:
    """Файл кодов фирмы → текст. CSV читаем построчно, без разделителей:
    внутри КМ встречаются ``,`` ``;`` ``"`` ``+`` ``/`` ``=``."""
    low = (name or "").lower()
    if low.endswith((".xlsx", ".xlsm")):
        import pandas as pd

        df = pd.read_excel(BytesIO(data), header=None, dtype=str)
        return "\n".join(
            str(v).strip() for v in df.iloc[:, 0].tolist()
            if v is not None and str(v).strip() and str(v).strip().lower() != "nan"
        )
    return data.decode("utf-8-sig", errors="replace")


def import_codes(db: Session, raw: str, source_file: str = "") -> dict:
    """Коды фирмы → БД (партию НЕ создаём — только кнопка).

    Идемпотентно по полному КМ: повторная загрузка того же файла не дублирует
    строки. Невалидные (>14 цифр GTIN с плохой контрольной цифрой) пропускаем.
    """
    existing = set(db.execute(select(models.MarkingCode.code)).scalars().all())
    res = {"added": 0, "duplicates": 0, "invalid": 0, "by_gtin": {}}
    for full in split_code_lines(raw):
        parsed = parse_code(full)
        if not parsed["valid"] or len(full) > 500:
            res["invalid"] += 1
            continue
        if full in existing:
            res["duplicates"] += 1
            continue
        db.add(models.MarkingCode(
            code=full, gtin=parsed["gtin"], serial=parsed["serial"],
            check_code=parsed["check"], crypto=parsed["crypto"],
            source_file=(source_file or "")[:300],
        ))
        existing.add(full)
        res["added"] += 1
        gtin = parsed["gtin"]
        res["by_gtin"][gtin] = res["by_gtin"].get(gtin, 0) + 1
    db.commit()
    return res


def attach_codes(db: Session, batch_id: int) -> dict:
    """Привязать свободные коды с GTIN партии (явная кнопка, не при импорте)."""
    batch = db.get(models.MarkingBatch, batch_id)
    if batch is None:
        raise ValueError("Партия не найдена")
    free = db.execute(
        select(models.MarkingCode).where(
            models.MarkingCode.batch_id.is_(None),
            models.MarkingCode.gtin == batch.gtin,
        ).order_by(models.MarkingCode.id)
    ).scalars().all()
    need = max(0, int(batch.quantity or 0) - len(batch.codes))
    attached = 0
    for row in free:
        if attached >= need:
            break
        row.batch_id = batch.id
        attached += 1
    db.commit()
    return {
        "attached": attached,
        "in_batch": len(batch.codes) + attached,
        "need": need,
        "free_left": max(0, len(free) - attached),
    }


def codes_for_print(db: Session, batch_id: Optional[int] = None,
                    gtin: str = "", limit: int = 5000) -> list[str]:
    """Коды на печать: из партии или свободные по GTIN."""
    q = select(models.MarkingCode.code)
    if batch_id:
        q = q.where(models.MarkingCode.batch_id == batch_id)
    else:
        q = q.where(models.MarkingCode.batch_id.is_(None))
    if gtin:
        q = q.where(models.MarkingCode.gtin == gtin)
    q = q.order_by(models.MarkingCode.id).limit(max(1, min(int(limit), 20000)))
    return list(db.execute(q).scalars().all())
