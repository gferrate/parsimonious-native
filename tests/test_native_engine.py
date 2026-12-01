"""Switching the engine on and off, fallback, caching, and robustness."""

import copy
import gc
import json
import pickle
import random
import threading

import pytest

import parsimonious_native
from parsimonious.expressions import Expression, Literal, Quantifier, Sequence
from parsimonious.grammar import Grammar, TokenGrammar
from tests.equivalence import outcome, assert_equivalent, assert_same_tree, using
from tests.grammars import ARITHMETIC, JSON, corpus
from parsimonious.utils import Token
from parsimonious_native import NativeEngineUnsupported


def test_enable_and_disable_swap_expression_match():
    with using("python"):
        original = Expression.match
        assert not parsimonious_native.is_enabled()
        assert Expression.match is original is parsimonious_native._original_match
        parsimonious_native.enable()
        assert parsimonious_native.is_enabled()
        parsimonious_native.enable()  # Idempotent.
        assert parsimonious_native.is_enabled()
        parsimonious_native.disable()
        assert not parsimonious_native.is_enabled()
        assert Expression.match is parsimonious_native._original_match


def test_refuses_unsupported_parsimonious_versions(monkeypatch):
    monkeypatch.setattr(parsimonious_native, "_distribution_version", lambda name: "0.12.0")
    with using("python"):
        with pytest.raises(RuntimeError, match="supports parsimonious 0.11.x, not 0.12.0"):
            parsimonious_native.enable()
        assert not parsimonious_native.is_enabled()


def test_parsimonious_engine_never_touches_the_cache():
    parsimonious_native.clear_cache()
    expr = Sequence(Literal("a"), Literal("b"))
    with using("python"):
        expr.parse("ab")
    assert id(expr) not in parsimonious_native._cache


custom = Grammar(
    """
    greeting = "hi" bang
    """,
    bang=lambda text, pos: pos + 1 if text[pos : pos + 1] == "!" else None,
)


@pytest.mark.parametrize(
    "expr, text, pos",
    [
        (custom.default_rule, "hi!", 0),  # custom rule function
        (TokenGrammar('a = "x"').default_rule, [Token("x")], 0),  # token list input
        (Literal(b"x"), b"x", 0),  # bytes
        (Literal("a"), "a", 5),  # pos past the end
        (Literal("a"), "a", -1),  # negative pos
        (Literal("a"), "a\ud800", 0),  # lone surrogate in the text
        (Literal("\ud800"), "\ud800x", 0),  # lone surrogate in a literal
        (Quantifier(Literal("a"), min=1.5), "aa", 0),  # non-integral bound
        (Quantifier(Literal("a"), min=0, max=-1), "a", 0),
        (Quantifier(Literal("a"), min=0, max=float("nan")), "a", 0),
        (Quantifier(Literal("a"), min=float("inf")), "a", 0),
        (Quantifier(Literal("a"), min=0, max=2**70), "aaa", 0),
    ],
)
def test_unsupported_cases_fall_back_or_raise(expr, text, pos):
    with using("python"):
        expected_kind, expected = outcome(lambda: expr.match(text, pos))
    with using("auto"):
        actual_kind, actual = outcome(lambda: expr.match(text, pos))
    assert actual_kind == expected_kind
    if expected_kind == "ok":
        assert_same_tree(expected, actual)
    else:
        assert (type(actual), actual.pos, actual.expr) == (type(expected), expected.pos, expected.expr)
    with using("native"):
        with pytest.raises(NativeEngineUnsupported):
            expr.match(text, pos)


def test_unsupported_reason():
    assert parsimonious_native.unsupported_reason(JSON.default_rule) is None
    assert "not supported natively" in parsimonious_native.unsupported_reason(custom.default_rule)


@pytest.mark.parametrize("method", [pickle, copy])
def test_grammars_stay_picklable_and_copyable_after_native_parses(method):
    text = '{"a": [1, 2, {"b": null}]}'
    with using("native"):
        expected = JSON.parse(text)
        if method is pickle:
            restored = pickle.loads(pickle.dumps(JSON))
        else:
            restored = copy.deepcopy(JSON)
        assert str(restored.parse(text)) == str(expected)


def test_very_deep_nesting_does_not_crash():
    depth = 20000
    text = "(" * depth + "1" + ")" * depth
    with using("native"):
        node = ARITHMETIC.parse(text)
    assert (node.start, node.end) == (0, len(text))
    with using("python"):
        with pytest.raises(RecursionError):
            ARITHMETIC.parse(text)


def test_large_input_uses_the_sparse_memo_and_still_matches():
    rng = random.Random(7)
    items = [{"id": i, "name": rng.choice(["alpha", "béta", "😀"]), "tags": list(range(i % 5))} for i in range(4000)]
    text = json.dumps(items)
    compiled = parsimonious_native._compiled(JSON.default_rule)
    assert len(compiled._exprs) * (len(text) + 1) > 1 << 22, "input should exceed the dense memo limit"
    assert_equivalent(JSON.default_rule, text)


def test_repeated_parses_of_varying_sizes_reuse_buffers_correctly():
    texts = corpus("json", 40, seed=3) + corpus("arithmetic", 40, seed=3)
    random.Random(1).shuffle(texts)
    for text in texts * 3:
        assert_equivalent(JSON.default_rule, text)
        assert_equivalent(ARITHMETIC.default_rule, text)


def test_concurrent_parses_from_many_threads():
    texts = corpus("json", 60, seed=4)
    with using("python"):
        expected = []
        for text in texts:
            try:
                expected.append(JSON.parse(text))
            except Exception as error:  # noqa: BLE001
                expected.append(type(error))
    failures = []

    def worker(offset):
        for i in range(len(texts)):
            j = (i + offset) % len(texts)
            try:
                node = JSON.parse(texts[j])
                assert_same_tree(expected[j], node)
            except AssertionError as error:
                failures.append(error)
            except Exception as error:  # noqa: BLE001
                if type(error) is not expected[j]:
                    failures.append(error)

    with using("native"):
        threads = [threading.Thread(target=worker, args=(k * 7,)) for k in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert not failures, failures[:3]


def test_the_cache_is_bounded_and_can_be_cleared(monkeypatch):
    def live_sequences():
        gc.collect()
        return sum(1 for obj in gc.get_objects() if type(obj) is Sequence)

    monkeypatch.setattr(parsimonious_native, "CACHE_SIZE", 20)
    parsimonious_native.clear_cache()
    before = live_sequences()
    with using("native"):
        for i in range(300):
            Grammar('a = "x" b\nb = ~"[0-9]+"').parse("x%d" % i)
    assert len(parsimonious_native._cache) <= 20
    assert live_sequences() - before <= 20 * 2  # At most the cached grammars stay alive.
    parsimonious_native.clear_cache()
    assert live_sequences() - before < 5


def test_shallow_copies_report_themselves_as_the_root():
    original = Sequence(Literal("a"), Literal("b"), name="pair")
    with using("native"):
        original.parse("ab")
        duplicate = copy.copy(original)
        assert duplicate.parse("ab").expr is duplicate
        assert original.parse("ab").expr is original
