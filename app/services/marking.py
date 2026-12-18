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

import re

from sqlalchemy.orm import Session

from app import models

#: GS (Group Separator) — разделитель application identifier в коде маркировки.
GS = "\x1d"
GTIN_LEN = 14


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
