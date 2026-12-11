"""Расширенный поиск «*» в app/services/common.py."""
import re

from app.services import common
from app.services.common import (
    like_col, like_groups, like_match, like_re, like_to_regex, like_to_sql,
)


class TestLikeToSql:
    def test_star_becomes_percent(self):
        assert like_to_sql("тику*12") == "%тику%12%"

    def test_empty_query_is_match_all(self):
        assert like_to_sql("") == "%%"
        assert like_to_sql(None) == "%%"

    def test_leading_trailing_stars(self):
        # каждая «*» даёт «%»; «%%abc%%» — то же, что «%abc%»
        assert like_to_sql("*abc*") == "%%abc%%"

    def test_percent_is_literal(self):
        assert like_to_sql("100%") == "%100\\%%"
        assert "\\%" in like_to_sql("100%")

    def test_underscore_is_literal(self):
        assert like_to_sql("а_б") == "%а\\_б%"

    def test_backslash_is_literal(self):
        assert like_to_sql("a\\b") == "%a\\\\b%"

    def test_regular_chars_unescaped(self):
        assert like_to_sql("abc-123") == "%abc-123%"

    def test_trims_query(self):
        assert like_to_sql("  abc  ") == "%abc%"

    def test_escape_char_is_backslash(self):
        assert common.LIKE_ESCAPE == "\\"


class TestLikeToSqlAnchors:
    def test_both_anchors(self):
        assert like_to_sql("^S*N30$") == "S%N30"

    def test_leading_anchor_only(self):
        # хвост не заякорен — обрамляющий «%» остаётся (двойной «%» безвреден)
        assert like_to_sql("^S*") == "S%%"

    def test_trailing_anchor_only(self):
        assert like_to_sql("*N30$") == "%%N30"

    def test_no_anchors_unchanged(self):
        assert like_to_sql("S*N30") == "%S%N30%"

    def test_dollar_inside_is_literal(self):
        assert like_to_sql("$5") == "%$5%"

    def test_caret_inside_is_literal(self):
        assert like_to_sql("a^b") == "%a^b%"

    def test_anchor_only_query_is_match_all(self):
        assert like_to_sql("^") == "%%"
        assert like_to_sql("$") == "%%"
        assert like_to_sql("^$") == "%%"

    def test_anchors_with_specials(self):
        assert like_to_sql("^100%$") == "100\\%"
        assert like_to_sql("^а_б$") == "а\\_б"


class TestLikeToRegexAnchors:
    def test_both_anchors(self):
        assert like_to_regex("^S*N30$") == "\\As.*n30\\Z"

    def test_leading_anchor_only(self):
        assert like_to_regex("^S*") == "\\As.*"

    def test_trailing_anchor_only(self):
        assert like_to_regex("*N30$") == ".*n30\\Z"

    def test_anchor_only_query(self):
        assert like_to_regex("^") == ""
        assert like_to_regex("^$") == ""

    def test_dollar_inside_is_literal(self):
        assert like_to_regex("$5") == "\\$5"


class TestLikeToRegex:
    def test_star_becomes_dotstar(self):
        assert like_to_regex("abc*12") == "abc.*12"

    def test_query_is_lowercased(self):
        assert like_to_regex("ABC") == "abc"

    def test_regex_metachars_escaped(self):
        assert like_to_regex("a.b") == "a\\.b"
        assert like_to_regex("a(b)c") == "a\\(b\\)c"
        assert like_to_regex("c++") == "c\\+\\+"

    def test_percent_is_literal(self):
        assert like_to_regex("100%") == "100%"

    def test_underscore_is_literal(self):
        assert like_to_regex("a_b") == "a_b"

    def test_empty_query(self):
        assert like_to_regex("") == ""


class TestLikeRe:
    def test_compiles_and_matches(self):
        r = like_re("Тику*12")
        assert r.search("артикул-1-12-blue")
        assert r.search("новыйАртикул12-1")
        assert not r.search("сова12")

    def test_order_matters(self):
        r = like_re("abc*12*xyz")
        assert r.search("ABC12XYZ")
        assert not r.search("xyz12abc")

    def test_empty_query_is_none(self):
        assert like_re("") is None
        assert like_re(None) is None

    def test_uses_search_semantics(self):
        # как и раньше (art_check.search): подстрока без якорей
        assert like_re("12").search("артикул-12")


class TestLikeMatch:
    def test_user_example(self):
        assert like_match("артикул-1-12-blue", "тику*12")
        assert like_match("новыйАртикул12-1", "тику*12")
        assert not like_match("сова12", "тику*12")

    def test_multiple_stars_ordered(self):
        assert like_match("01597-300-5-GREEN", "01597*GREEN")
        assert not like_match("GREEN-01597", "01597*GREEN")

    def test_star_matches_empty_string(self):
        assert like_match("ac", "a*c")
        assert like_match("abc", "a*c")

    def test_case_insensitive(self):
        assert like_match("TIE-CORE-BLACK", "tie*black")
        assert like_match("tie-core-black", "TIE*BLACK")

    def test_percent_is_literal(self):
        assert like_match("100% хлопок", "100%")
        assert not like_match("1000 символов", "100%")

    def test_underscore_is_literal(self):
        assert like_match("юбка_шорты", "юбка_шорты")
        assert not like_match("юбкаXшорты", "юбка_шорты")

    def test_regex_metachars_are_literal(self):
        assert like_match("a.b", "a.b")
        assert not like_match("aXb", "a.b")

    def test_empty_query_matches_everything(self):
        assert like_match("что угодно", "")
        assert like_match("что угодно", "   ")
        assert like_match("что угодно", None)

    def test_falsy_inputs_do_not_raise(self):
        assert not like_match(None, "abc")
        assert not like_match("", "abc")


class TestLikeMatchAnchors:
    def test_anchor_user_example(self):
        assert like_match("SK-MI-N30", "^S*N30$")
        assert not like_match("SK-MI-N30-2", "^S*N30$")
        assert like_match("SK-MI-N30-2", "N30")

    def test_start_anchor(self):
        assert like_match("SK-MI-N30", "^s")
        assert not like_match("XSK-MI-N30", "^s")

    def test_end_anchor(self):
        assert like_match("SK-MI-N30", "n30$")
        assert not like_match("SK-MI-N30-2", "n30$")

    def test_star_inside_anchors(self):
        assert like_match("sk035-n30-mink-white", "S*N30*MINK")
        assert not like_match("sk035-n30-mink-white", "^s*N30*mink$")

    def test_anchors_survive_specials(self):
        assert like_match("100%", "^100%$")
        assert like_match("юбка_шорты", "^юбка_шорты$")

    def test_empty_body_is_no_filter(self):
        for q in ("^", "$", "^$"):
            assert like_match("что угодно", q)


class TestLikeCol:
    def test_compiles_to_escaped_ilike(self):
        from sqlalchemy import column
        expr = like_col(column("article"), "100%")
        sql = str(expr.compile(compile_kwargs={"literal_binds": True}))
        # литеральный «%» обязан быть экранирован и явно escape-нут
        assert "ESCAPE" in sql.upper()
        # фактический SQL: lower('%100\%%') ESCAPE '\'
        assert "%100\\%%" in sql

    def test_star_is_percent_wildcard(self):
        from sqlalchemy import column
        expr = like_col(column("article"), "а*б")
        sql = str(expr.compile(compile_kwargs={"literal_binds": True}))
        assert "%а%б%" in sql


class TestNoOldHelpers:
    def test_common_has_no_like_pattern(self):
        # старое имя конфликтует с удалённым sync.like_pattern
        assert not hasattr(common, "like_pattern")

    def test_sync_no_longer_exports_like_pattern(self):
        from app.services import sync
        assert not hasattr(sync, "like_pattern")

    def test_regex_cache_bounded(self):
        src = open("app/static/app.js", encoding="utf-8").read()
        m = re.search(r"if \(_LIKE_RE_CACHE\.size > (\d+)\)", src)
        assert m, "кэш в app.js должен быть ограничен"
        assert int(m.group(1)) == 200


class TestLikeGroups:
    """T-111: разбор «И» (пробел) и «ИЛИ» (or/или) на условия."""

    def test_user_example_splits_into_and_groups(self):
        q = "^SK or ^SH * MUTON$ or H32 or N30$ or PERO"
        assert like_groups(q) == [
            ["^SK", "^SH"],
            ["MUTON$", "H32", "N30$", "PERO"],
        ]

    def test_or_is_case_insensitive_and_cyrillic(self):
        assert like_groups("^sk OR ^sh") == [["^sk", "^sh"]]
        assert like_groups("^sk или ^sh") == [["^sk", "^sh"]]

    def test_space_is_and(self):
        assert like_groups("sk muton$") == [["sk"], ["muton$"]]

    def test_explicit_and_words_are_skipped(self):
        assert like_groups("sk AND muton$") == [["sk"], ["muton$"]]
        assert like_groups("sk и muton$") == [["sk"], ["muton$"]]

    def test_quotes_keep_phrase_together(self):
        assert like_groups('"black white" or "red green"') == [
            ["black white", "red green"]]

    def test_empty_query(self):
        assert like_groups("") == []
        assert like_groups("   ") == []
        assert like_groups(None) == []

    def test_dangling_or_is_ignored(self):
        assert like_groups("or ^SK") == [["^SK"]]
        assert like_groups("^SK or") == [["^SK"]]


class TestLikeMatchOrAnd:
    QUERY = "^SK or ^SH * MUTON$ or H32 or N30$ or PERO"

    def test_user_example_matches(self):
        for art in ("SK004A-N30", "SK-KOROLEVA-H32MUTON-MILK", "SK035-MUTON"):
            assert like_match(art, self.QUERY), art

    def test_user_example_rejects(self):
        for art in ("SK-IZABELLA2-N30-COLDWHITE", "SK-MONICA-N30-MINK-WHITE"):
            assert not like_match(art, self.QUERY), art

    def test_second_prefix_and_pero(self):
        assert like_match("SH030-PERO-BLACK", self.QUERY)
        assert not like_match("XX-PERO", self.QUERY)

    def test_star_alternative_matches_anything(self):
        assert like_match("abc", "abc or *")
        assert like_match("что угодно", "abc or *")
        # одиночная «*» как условие «И» ничего не добавляет, но «abc» остаётся
        assert like_match("abc", "abc *")
        assert not like_match("что угодно", "abc *")
        assert like_match("что угодно", "abc or ^")

    def test_case_insensitive(self):
        assert like_match("sk004a-n30", self.QUERY.lower())

    def test_space_means_and(self):
        assert like_match("sk035-muton", "sk muton")
        assert not like_match("sk035", "sk muton")

    def test_quoted_phrase(self):
        assert like_match("юбка шорты", '"юбка шорты"')
        assert not like_match("юбка-шорты", '"юбка шорты"')

    def test_single_pattern_still_works(self):
        assert like_match("SK-MI-N30", "^S*N30$")
        assert not like_match("SK-MI-N30-2", "^S*N30$")


class TestLikeToRegexOrAnd:
    def test_user_example_regex(self):
        rx = re.compile(like_to_regex(TestLikeMatchOrAnd.QUERY), re.IGNORECASE)
        assert rx.search("SK004A-N30")
        assert rx.search("SK-KOROLEVA-H32MUTON-MILK")
        assert not rx.search("SK-IZABELLA2-N30-COLDWHITE")

    def test_groups_become_lookaheads(self):
        src = like_to_regex("a or b")
        assert src.startswith("(?=(?:")
        assert like_to_regex("a b").count("(?=(?:") == 2

    def test_single_alternative_unchanged(self):
        assert like_to_regex("^S*N30$") == "\\As.*n30\\Z"
        assert like_to_regex("") == ""


class TestLikeColOrAnd:
    def test_example_sql_has_or_and_and(self):
        from sqlalchemy import column
        expr = like_col(column("article"), "^SK or ^SH * MUTON$ or N30$")
        sql = str(expr.compile(compile_kwargs={"literal_binds": True}))
        assert " OR " in sql
        assert " AND " in sql

    def test_single_pattern_sql_is_plain_ilike(self):
        from sqlalchemy import column
        expr = like_col(column("article"), "100%")
        sql = str(expr.compile(compile_kwargs={"literal_binds": True}))
        assert " AND " not in sql and " OR " not in sql
        assert "%100\\%%" in sql

    def test_star_alternative_makes_group_always_true(self):
        from sqlalchemy import column
        expr = like_col(column("article"), "abc or *")
        sql = str(expr.compile(compile_kwargs={"literal_binds": True}))
        # альтернатива «*» покрывает всё: ограничения по «abc» не остаётся
        assert "%abc%" not in sql
        assert " OR " not in sql
