"""Общие сервисные хелперы, переиспользуемые из хендлеров и тестов."""

import re
from typing import Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app import models

#: Разделитель для escape-шаблонов LIKE/ILIKE. Одинаков на всех эндпоинтах,
#: иначе literal-«%» в артикуле снова начнёт вести себя как спецсимвол.
LIKE_ESCAPE = "\\"

_LIKE_SPECIAL = frozenset((LIKE_ESCAPE, "%", "_"))

#: Слова-разделители альтернатив (T-111): «A or B» / «A или B».
_OR_WORDS = frozenset(("or", "или"))
#: Слова-разделители условий «И»: пробел делает то же самое, но явное «and»
#: читается понятнее. Сами слова в шаблон не попадают.
_AND_WORDS = frozenset(("and", "и"))


def _split_anchors(query: Optional[str]) -> tuple[str, bool, bool]:
    """Делит запрос на тело и флаги якорей.

    ``^`` в самом начале — привязка к началу строки, ``$`` в самом конце —
    к концу. Внутри строки эти символы остаются литералами. Пустое тело
    (``""``, ``"^"``, ``"$"``, ``"^$"``) означает «фильтр не нужен».
    """
    body = str(query or "").strip()
    start = body.startswith("^")
    if start:
        body = body[1:]
    end = body.endswith("$")
    if end:
        body = body[:-1]
    return body, start, end


def like_groups(query: Optional[str]) -> list:
    """Разбирает запрос на условия «И» и альтернативы «ИЛИ» (T-111).

    Грамматика: ``группа [пробел группа …]``, где группа — альтернативы через
    ``or``/``или`` (регистр не важен). Пробел между группами — «И»; явные
    ``and``/``и`` тоже понимаются, но не обязательны. Каждая альтернатива —
    обычный шаблон со ``*``, ``^`` и ``$``.

    ``^SK or ^SH * MUTON$ or H32 or N30$ or PERO`` → две группы: начало на SK
    или SH И (конец на MUTON, или содержит H32, или конец на N30, или PERO).

    Кавычки ``"…"``/``'…'`` склеивают фразу с пробелами в одну альтернативу
    (например, для фильтра по названию). Пустые альтернативы (одинокие якоря,
    лишние ``or``) отбрасываются; пустой результат — «фильтр не нужен».
    """
    tokens = _like_tokens(query)
    groups = []
    alt = False
    for text, quoted in tokens:
        low = text.lower()
        if not quoted and low in _OR_WORDS:
            alt = bool(groups)
            continue
        if not quoted and low in _AND_WORDS:
            alt = False
            continue
        # Одинокая «*» между условиями — «что угодно», то есть пустое «И»:
        # её можно выбросить (в «a or *» она остаётся — там это «ИЛИ всё»).
        if not quoted and text == "*" and not alt:
            continue
        if groups and alt:
            groups[-1].append(text)
        else:
            groups.append([text])
        alt = False
    return groups


def _like_tokens(query: Optional[str]) -> list:
    """Токены запроса: ``(текст, в_кавычках)``; кавычки сохраняют пробелы."""
    src = str(query or "").strip()
    out = []
    i = 0
    while i < len(src):
        ch = src[i]
        if ch.isspace():
            i += 1
            continue
        if ch in ('"', "'"):
            j = i + 1
            buf = []
            while j < len(src) and src[j] != ch:
                buf.append(src[j])
                j += 1
            out.append(("".join(buf), True))
            i = j + 1
            continue
        j = i
        while j < len(src) and not src[j].isspace():
            j += 1
        out.append((src[i:j], False))
        i = j
    return out


def like_to_sql(query: Optional[str]) -> str:
    """Шаблон ILIKE для расширенного поиска (одна альтернатива).

    Семантика как в клиентском ``likeMatch``: ``*`` — любая последовательность
    символов (включая пустую), порядок кусков значим, регистр не важен.
    Остальное — буквально: ``%``, ``_`` и ``\\`` экранируются, поэтому
    «%» в артикуле больше не превращается в «что угодно».

    Якоря: ``^`` в начале запроса привязывает к началу строки, ``$`` в конце —
    к концу. ``^S*N30$`` найдёт ``SK-MI-N30``, но не ``SK-MI-N30-2``.
    Без якорей шаблон, как и раньше, обрамляется ``%`` с обеих сторон.

    Группы «И/ИЛИ» (T-111) разбирает :func:`like_groups`; для одного шаблона
    эта функция не меняется. Готовый SQL-фильтр по всем группам — :func:`like_col`.

    Возвращает шаблон, готовый для
    ``col.ilike(like_to_sql(q), escape=LIKE_ESCAPE)``.
    """
    return _alt_to_sql(query)


def _alt_to_sql(query: Optional[str]) -> str:
    body, start, end = _split_anchors(query)
    if not body:
        return "%%"
    out = []
    for ch in body:
        if ch == "*":
            out.append("%")
        elif ch in _LIKE_SPECIAL:
            out.append(LIKE_ESCAPE + ch)
        else:
            out.append(ch)
    return ("" if start else "%") + "".join(out) + ("" if end else "%")


def like_to_regex(query: Optional[str]) -> str:
    """Regex для pandas-фильтра, та же семантика, что у :func:`like_col`.

    Одна альтернатива даёт прежнюю строку (``^S*N30$`` → ``\\As.*n30\\Z``);
    группы «И/ИЛИ» склеиваются lookahead-ами: каждое условие «И» должно
    найтись в строке, внутри условия достаточно одной альтернативы.
    """
    groups = like_groups(query)
    if not groups:
        return ""
    if len(groups) == 1 and len(groups[0]) == 1:
        return _alt_to_regex(groups[0][0])
    parts = []
    for group in groups:
        alts = [_alt_to_regex(alt) for alt in group]
        # Пустая альтернатива (одни якоря, «*» или "") — «что угодно»:
        # всё условие «И» тогда истинно, в шаблон его не добавляем.
        if any(not a for a in alts):
            continue
        # Альтернатива с «^» проверяется с позиции 0; остальным нужен «.*»,
        # иначе lookahead искал бы совпадение только в начале строки.
        body = "|".join(a if a.startswith("\\A") else ".*" + a for a in alts)
        parts.append("(?=(?:%s))" % body)
    return "".join(parts)


def _alt_to_regex(query: Optional[str]) -> str:
    body, start, end = _split_anchors(query)
    if not body:
        return ""
    src = "".join(".*" if ch == "*" else re.escape(ch) for ch in body.lower())
    # \A/\Z строже, чем ^/$: не пропускают совпадение перед хвостовым переводом строки.
    return ("\\A" if start else "") + src + ("\\Z" if end else "")


def like_col(col, query: Optional[str]):
    """Колонка с расширенным поиском: ``*``, якоря и «И/ИЛИ» (T-111).

    Использовать вместо ``col.ilike(f"%{q}%")`` — так «%» и «_» из ввода
    остаются литералами, а группы «И» не смешиваются.
    """
    groups = like_groups(query)
    if not groups:
        return col.ilike("%%", escape=LIKE_ESCAPE)
    clauses = []
    for group in groups:
        patterns = [like_to_sql(a) for a in group]
        # Шаблон без букв (одни «%») — «что угодно»: условие «И» всегда
        # истинно, добавлять его в SQL не нужно.
        if any(not p.strip("%") for p in patterns):
            continue
        exprs = [col.ilike(p, escape=LIKE_ESCAPE) for p in patterns]
        clauses.append(exprs[0] if len(exprs) == 1 else or_(*exprs))
    if not clauses:
        return col.ilike("%%", escape=LIKE_ESCAPE)
    return clauses[0] if len(clauses) == 1 else and_(*clauses)


def like_re(query: Optional[str]):
    """Скомпилированный регистронезависимый regex по запросу, или None.

    Для фильтров, которые применяются к уже посчитанному выводу (не к SQL),
    чтобы агрегация не пересчитывалась под фильтр.
    """
    src = like_to_regex(query)
    return re.compile(src, re.IGNORECASE) if src else None


def like_match(value, query: Optional[str]) -> bool:
    """Расширенный поиск в Python — для in-memory фильтров."""
    rx = like_re(query)
    if rx is None:
        return True
    return bool(rx.search(str(value or "")))


def count_products_with_cost(db: Session) -> int:
    return db.query(models.Product).filter(models.Product.net_cost > 0).count()