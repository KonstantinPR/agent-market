# -*- coding: utf-8 -*-
"""Конвертеры значений WB → Ozon для профилей переноса (T-106).

Профиль — декларативный JSON: для каждой колонки Ozon указан источник в WB,
конвертер и необязательные алиасы. Здесь собраны сами конвертеры. Все
проверки значений, зависящих от словаря Ozon, делаются по словарю шаблона:
если значения нет в справочнике, подставлять «похожее» нельзя — это ошибка
строки, а не молчаливая порча импорта.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .ozon_template import OzonTemplate
from .xlsx_lite import normalize_header


class ConversionError(ValueError):
    """Значение WB не удалось привести к формату Ozon."""

    def __init__(self, message: str, field: str = ""):
        super().__init__(message)
        self.field = field


@dataclass
class ConvertContext:
    template: OzonTemplate
    profile: dict[str, Any]
    #: Значения строки WB по нормализованным именам колонок.
    source_values: dict[str, Any]
    card_key: str
    field: dict[str, Any]


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).replace("\u00a0", " ").strip()


def _dictionary(template: OzonTemplate, target: str, value: Any, field: dict[str, Any]) -> str:
    attr = template.attribute(target)
    text = _text(value)
    if attr is None:
        return text
    aliases = {
        str(k).casefold(): str(v)
        for k, v in (field.get("aliases") or {}).items()
    }
    if text.casefold() in aliases:
        text = aliases[text.casefold()]
    found = attr.canonical(text)
    if found is None:
        raise ConversionError(
            f"«{text}» нет в справочнике Ozon «{attr.name}»", target
        )
    return found


def _split_multi(value: Any) -> list[str]:
    text = _text(value)
    if not text:
        return []
    parts = re.split(r"[;]+", text)
    return [p.strip() for p in parts if p.strip() and p.strip() != "-"]


def _join_multi(values: list[str]) -> str:
    return ";".join(values)


# ── отдельные конвертеры ────────────────────────────────────────────────────

def conv_text(raw: Any, ctx: ConvertContext) -> str:
    return _text(raw)


def conv_number(raw: Any, ctx: ConvertContext) -> Optional[int | float]:
    text = _text(raw).replace(",", ".").replace(" ", "")
    if not text:
        return None
    try:
        number = float(text)
    except ValueError as exc:
        raise ConversionError(f"не число: «{text}»", ctx.field.get("target", "")) from exc
    if number.is_integer():
        return int(number)
    return round(number, 3)


def conv_cm_to_mm(raw: Any, ctx: ConvertContext) -> Optional[int]:
    number = conv_number(raw, ctx)
    if number is None:
        return None
    return int(round(float(number) * 10))


def conv_offer_id(raw: Any, ctx: ConvertContext) -> str:
    size_source = str(ctx.field.get("size_source") or "Размер")
    size = _text(ctx.source_values.get(normalize_header(size_source)))
    sep = str(ctx.field.get("separator") or "-")
    if not ctx.card_key:
        raise ConversionError("пустой артикул продавца", ctx.field.get("target", ""))
    if not size:
        raise ConversionError("пустой размер — артикул не собрать", ctx.field.get("target", ""))
    return f"{ctx.card_key}{sep}{size}"


def conv_card_key(raw: Any, ctx: ConvertContext) -> str:
    return ctx.card_key


def conv_dictionary(raw: Any, ctx: ConvertContext) -> str:
    target = str(ctx.field.get("target") or "")
    return _dictionary(ctx.template, target, raw, ctx.field)


def conv_dictionary_multi(raw: Any, ctx: ConvertContext) -> Optional[str]:
    target = str(ctx.field.get("target") or "")
    parts = _split_multi(raw)
    if not parts:
        return None
    result = [_dictionary(ctx.template, target, p, ctx.field) for p in parts]
    # Дубликаты убираем, порядок сохраняем.
    ordered: list[str] = []
    for item in result:
        if item not in ordered:
            ordered.append(item)
    attr = ctx.template.attribute(target)
    limit = attr.max_values if attr else 0
    if limit and len(ordered) > limit:
        raise ConversionError(
            f"значений больше допустимого ({len(ordered)} > {limit})", target
        )
    return _join_multi(ordered)


def conv_russian_size(raw: Any, ctx: ConvertContext) -> Optional[str]:
    target = str(ctx.field.get("target") or "Российский размер")
    text = _text(raw)
    if not text:
        return None
    numbers = re.findall(r"\d+", text)
    if not numbers:
        return _dictionary(ctx.template, target, text, ctx.field)
    out: list[str] = []
    for number in numbers:
        canonical = _dictionary(ctx.template, target, number, ctx.field)
        if canonical not in out:
            out.append(canonical)
    return _join_multi(out)


def conv_tnved(raw: Any, ctx: ConvertContext) -> Optional[str]:
    target = str(ctx.field.get("target") or "ТН ВЭД коды ЕАЭС")
    attr = ctx.template.attribute(target)
    text = _text(raw)
    if not text:
        return None
    code = re.sub(r"\D", "", text.split(" ")[0])
    if attr is not None and attr.values:
        if not code:
            raise ConversionError(f"не разобрать код ТН ВЭД: «{text}»", target)
        for value in attr.values:
            head = value.split(" - ", 1)[0].strip()
            if head == code:
                return value
        raise ConversionError(f"код ТН ВЭД {code} отсутствует в справочнике Ozon", target)
    return text


def conv_marking(raw: Any, ctx: ConvertContext) -> Optional[str]:
    text = _text(raw).casefold()
    target = str(ctx.field.get("target") or "Нужен код маркировки")
    if not text:
        return None
    if text in {"нужен", "да", "требуется", "1", "true"}:
        return "Да"
    if text in {"не нужен", "нет", "0", "false"}:
        return "Нет"
    raise ConversionError(f"непонятное значение маркировки: «{_text(raw)}»", target)


def conv_height_cm(raw: Any, ctx: ConvertContext) -> Optional[str]:
    target = str(ctx.field.get("target") or "")
    text = _text(raw)
    if not text:
        return None
    attr = ctx.template.attribute(target)
    if attr is not None and attr.values:
        canonical = attr.canonical(text)
        if canonical is not None:
            return canonical
        if re.fullmatch(r"\d{2,3}(?:[.,]\d+)?", text):
            canonical = attr.canonical(text + " см")
            if canonical is not None:
                return canonical
    return text


def conv_model(raw: Any, ctx: ConvertContext) -> Optional[str]:
    target = str(ctx.field.get("target") or "Модель")
    text = _text(raw).casefold()
    if not text:
        return None
    for keyword, value in (ctx.field.get("keywords") or {}).items():
        if str(keyword).casefold() in text:
            return _dictionary(ctx.template, target, value, ctx.field)
    return None


def conv_closure(raw: Any, ctx: ConvertContext) -> Optional[str]:
    return conv_dictionary_multi(raw, ctx)


def conv_material(raw: Any, ctx: ConvertContext) -> Optional[str]:
    """Состав WB «98% хлопок;2% спандекс» → материалы из справочника Ozon."""
    target = str(ctx.field.get("target") or "Материал")
    text = _text(raw)
    if not text:
        return None
    parts = [p for p in re.split(r"[;,]", text) if p.strip()]
    materials: list[str] = []
    for part in parts:
        name = re.sub(r"^\s*\d+(?:[.,]\d+)?\s*%\s*", "", part).strip()
        name = re.sub(r"\s*\d+(?:[.,]\d+)?\s*%\s*$", "", name).strip()
        if not name:
            continue
        canonical = _dictionary(ctx.template, target, name, ctx.field)
        if canonical not in materials:
            materials.append(canonical)
    if not materials:
        return None
    attr = ctx.template.attribute(target)
    limit = attr.max_values if attr else 0
    if limit and len(materials) > limit:
        raise ConversionError(
            f"материалов больше допустимого ({len(materials)} > {limit})", target
        )
    return _join_multi(materials)


def conv_composition(raw: Any, ctx: ConvertContext) -> str:
    return _text(raw)


#: Реестр доступных конвертеров (имя из JSON → функция).
CONVERTERS: dict[str, Callable[[Any, ConvertContext], Any]] = {
    "text": conv_text,
    "number": conv_number,
    "cm_to_mm": conv_cm_to_mm,
    "offer_id": conv_offer_id,
    "card_key": conv_card_key,
    "dictionary": conv_dictionary,
    "dictionary_multi": conv_dictionary_multi,
    "russian_size": conv_russian_size,
    "tnved": conv_tnved,
    "marking": conv_marking,
    "height_cm": conv_height_cm,
    "model": conv_model,
    "material": conv_material,
    "composition": conv_composition,
}


def convert(field: dict[str, Any], raw: Any, ctx: ConvertContext) -> Any:
    """Применить конвертер из описания поля."""
    name = str(field.get("converter") or "text")
    func = CONVERTERS.get(name)
    if func is None:
        raise ConversionError(f"неизвестный конвертер «{name}»", field.get("target", ""))
    return func(raw, ctx)
