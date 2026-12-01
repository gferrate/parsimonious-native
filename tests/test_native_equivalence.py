"""Hand-written cases where the native engine must behave exactly like the Python one."""

import pytest
import regex

from parsimonious.exceptions import IncompleteParseError, LeftRecursionError, ParseError
from parsimonious.expressions import (
    Literal,
    Lookahead,
    Not,
    OneOf,
    OneOrMore,
    Optional,
    Quantifier,
    Regex,
    Sequence,
    ZeroOrMore,
)
from parsimonious.grammar import Grammar, rule_grammar
from parsimonious.nodes import RegexNode
from tests.equivalence import assert_equivalent, using


@pytest.mark.parametrize("text", ["", "a", "ab", "abc", "abcabc", "xabc", "ab c"])
@pytest.mark.parametrize("method", ["parse", "match"])
@pytest.mark.parametrize(
    "expr",
    [
        Literal("abc"),
        Literal(""),
        Regex("a*"),
        Regex("[a-c]+"),
        Sequence(Literal("a"), Literal("b")),
        Sequence(),
        OneOf(Literal("ab"), Literal("a")),
        OneOf(Literal("a"), Literal("ab")),
        Lookahead(Literal("a")),
        Not(Literal("a")),
        Optional(Literal("a")),
        ZeroOrMore(Literal("abc")),
        OneOrMore(Regex("[abc]")),
        Quantifier(Literal("a"), min=2, max=3),
        Quantifier(Regex("[a-c]"), min=0, max=2),
        Quantifier(Literal("x"), min=0, max=0),
        ZeroOrMore(Optional(Literal("a"))),  # Empty matches must not loop forever.
        OneOrMore(Lookahead(Literal("a"))),
        Sequence(ZeroOrMore(Literal("a")), Literal("abc")),
    ],
    ids=repr,
)
def test_single_expressions(expr, text, method):
    assert_equivalent(expr, text, method=method)


@pytest.mark.parametrize("pos", [0, 1, 2, 3, 4, 5, 6])
def test_positions_inside_and_at_the_end_of_the_text(pos):
    expr = Sequence(Regex("[a-z]*"), Optional(Literal("!")))
    assert_equivalent(expr, "hello!", pos=pos, method="match")
    assert_equivalent(expr, "hello!", pos=pos, method="parse")


def test_error_prefers_named_rules():
    grammar = Grammar(
        r"""
        greeting = salutation ws name punctuation
        salutation = "hello" / "hi"
        name = ~"[A-Z][a-z]+"
        punctuation = "!" / "."
        ws = ~r"\s+"
        """
    )
    for text in ["hello Bob!", "hello bob!", "hey Bob!", "hello Bob", "hello Bob!!", "hi  Al.", "", " "]:
        assert_equivalent(grammar.default_rule, text)


def test_error_on_unnamed_expressions_only():
    expr = Sequence(Literal("a"), OneOf(Literal("b"), Literal("c")))
    for text in ["", "a", "ad", "x", "ab", "ac", "abc"]:
        assert_equivalent(expr, text)


def test_incomplete_parse():
    grammar = Grammar('word = ~"[a-z]+"')
    with using("native"):
        with pytest.raises(IncompleteParseError) as error:
            grammar.parse("abc def")
    assert error.value.pos == 3
    assert_equivalent(grammar.default_rule, "abc def")


@pytest.mark.parametrize(
    "rules",
    [
        "a = a 'x' / 'x'",
        "a = b 'x' / 'x'\nb = a",
        "a = 'y' / b\nb = c 'x'\nc = a",
        "a = 'q'? a",
    ],
)
@pytest.mark.parametrize("text", ["", "x", "xx", "yx"])
def test_left_recursion(rules, text):
    grammar = Grammar(rules)
    kind = assert_equivalent(grammar.default_rule, text)
    if kind == "error":
        with using("native"):
            with pytest.raises(ParseError) as error:
                grammar.parse(text)
        if isinstance(error.value, LeftRecursionError):
            assert "Left recursion" in str(error.value)


def test_memoized_nodes_are_shared_like_in_python():
    grammar = Grammar(
        """
        top = (item "!") / (item "?") / (item ".")
        item = word ("," word)*
        word = ~"[a-z]+"
        """
    )
    for text in ["a,b,c.", "a?", "abc,def!", "a,b,", "a.b"]:
        assert_equivalent(grammar.default_rule, text)


@pytest.mark.parametrize(
    "text",
    [
        "héllo wörld",
        "日本語 テキスト",
        "emoji 😀 and 🎉 astral",
        "combining é and é",
        "mixed ascii and ünïcödé ✓",
        " nbsp em-space",
        "İstanbul ǅ ß ẞ",
    ],
)
def test_unicode_text_positions(text):
    grammar = Grammar(
        r"""
        doc = token (sep token)*
        token = ~r"[\w\-'✓😀🎉]+"
        sep = ~r"\s+"
        """
    )
    assert_equivalent(grammar.default_rule, text)
    for pos in range(len(text) + 1):
        assert_equivalent(grammar["token"], text, pos=pos, method="match")


def test_unicode_literals():
    expr = Sequence(Literal("é"), Literal("😀"), Literal("ü"))
    for text in ["é😀ü", "é😀u", "e😀ü", "é😀", "é😀üx"]:
        assert_equivalent(expr, text)


@pytest.mark.parametrize(
    "pattern, flags, texts",
    [
        (r"(?P<key>\w+)=(?P<value>\d+)", {}, ["a=1", "abc=123", "a=", "=1"]),
        (r"hello", {"ignore_case": True}, ["HeLLo", "hello", "help"]),
        (r"^\w+$", {"multiline": True}, ["abc", "abc\ndef", ""]),
        (r"a.c", {"dot_all": True}, ["abc", "a\nc", "ac"]),
        (r"\bword\b", {}, ["word", "words", "a word"]),
        (r"(?<=x)y", {}, ["xy", "y"]),  # Lookbehind sees the text before pos.
        (r"(a)\1", {}, ["aa", "ab"]),
        (r"a++b", {}, ["aab", "aa"]),
        (r"\p{Lu}\p{Ll}+", {}, ["Ångström", "abc", "Ω"]),
        (r"abc$", {}, ["abc", "abc\n", "abcd"]),
        (r"[[:alpha:]]+", {}, ["abc", "123"]),
        (r"foo\Kbar", {}, ["foobar", "foobarx", "foo"]),  # Node end is pos + span length.
        (r"(?r)a", {}, ["xa", "a", "aa"]),  # Reverse search: span can lie before pos.
    ],
)
def test_regex_semantics_are_the_regex_modules(pattern, flags, texts):
    expr = Sequence(Regex(pattern, **flags), ZeroOrMore(Regex(r"[\s\S]")))
    for text in texts:
        for pos in range(len(text) + 1):
            assert_equivalent(expr, text, pos=pos, method="match")


def test_regex_node_match_objects():
    grammar = Grammar(r'pair = ~"(?P<key>[a-z]+)=(?P<value>[0-9]+)"')
    with using("native"):
        node = grammar.parse("abc=42")
    assert type(node) is RegexNode
    assert isinstance(node.match, regex.Match)
    assert node.match.group("key") == "abc"
    assert node.match.group("value") == "42"
    assert node.match.span() == (0, 6)


def test_rule_grammar_itself_runs_natively():
    # The grammar-of-grammars parses rule definitions; it is a real-world grammar.
    sources = [
        'a = "x"',
        "greeting = ~'hi'i / 'hello'\nname = ~'[A-Z][a-z]*'",
        "a = (b / c)* d+ e? !f &g\nb = 'b'\nc = 'c'\nd = 'd'\ne = 'e'\nf = 'f'\ng = 'g'",
        "a = b{2,3} c{,4} d{5,}\nb='b'\nc='c'\nd='d'",
        "bad = = ",
        "a = 'unterminated",
    ]
    for source in sources:
        assert_equivalent(rule_grammar.default_rule, source)
        assert_equivalent(rule_grammar.default_rule, source + "\n# comment\n")


def test_grammar_compilation_matches():
    # Building a Grammar parses its rules with rule_grammar; the resulting grammars must agree.
    source = r"""
        expr = term (("+" / "-") term)*
        term = factor (("*" / "/") factor)*
        factor = number / ("(" expr ")")
        number = ~"[0-9]+"
    """
    with using("python"):
        python_grammar = Grammar(source)
    with using("native"):
        native_grammar = Grammar(source)
    assert str(python_grammar) == str(native_grammar)
