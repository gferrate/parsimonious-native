"""Helpers that run the same match on both engines and assert identical outcomes."""

from contextlib import contextmanager

import parsimonious_native
from parsimonious.exceptions import ParseError
from parsimonious.nodes import RegexNode


@contextmanager
def using(name):
    """Run with parsimonious's own engine ("python"), the native engine falling back when
    needed ("auto"), or the native engine only ("native", raising when it can't run)."""
    was_enabled, was_strict = parsimonious_native.is_enabled(), parsimonious_native._strict
    if name == "python":
        parsimonious_native.disable()
    else:
        parsimonious_native.enable(strict=name == "native")
    try:
        yield
    finally:
        if was_enabled:
            parsimonious_native.enable(strict=was_strict)
        else:
            parsimonious_native.disable()


def outcome(call):
    try:
        return "ok", call()
    except ParseError as error:
        return "error", error
    except RecursionError as error:
        return "recursion", error


def _str(error):
    try:
        return str(error)
    except Exception as exc:  # e.g. an error with no expression; must fail the same way
        return "<str() raised %s>" % type(exc).__name__


def _describe_error(error):
    return (
        type(error),
        error.pos,
        error.expr,  # compared by identity below
        _str(error),
        error.line() if error.pos >= 0 else None,
        error.column() if error.pos >= 0 else None,
    )


def assert_same_tree(expected, actual):
    """Assert two parse trees are identical, including which nodes are shared objects."""
    python_to_native = {}
    stack = [(expected, actual, ())]
    while stack:
        a, b, path = stack.pop()
        where = "at child path %r" % (path,)
        if id(a) in python_to_native:
            assert python_to_native[id(a)] is b, "node sharing differs " + where
            continue
        python_to_native[id(a)] = b
        assert type(a) is type(b), where
        assert a.expr is b.expr, where
        assert a.full_text is b.full_text or a.full_text == b.full_text, where
        assert (a.start, a.end) == (b.start, b.end), where
        assert len(a.children) == len(b.children), where
        if type(a) is RegexNode:
            assert a.match.span() == b.match.span(), where
            assert a.match.groups() == b.match.groups(), where
            assert a.match.groupdict() == b.match.groupdict(), where
        stack.extend((ca, cb, path + (i,)) for i, (ca, cb) in enumerate(zip(a.children, b.children)))
    assert len(set(map(id, python_to_native.values()))) == len(python_to_native), "native shares nodes Python doesn't"


def assert_equivalent(expr, text, pos=0, method="parse"):
    """Run ``expr.<method>(text, pos)`` on both engines and assert identical outcomes.

    Returns the Python engine's outcome kind ("ok", "error" or "recursion").
    """
    call = lambda: getattr(expr, method)(text, pos)  # noqa: E731
    with using("python"):
        expected_kind, expected = outcome(call)
    with using("native"):
        actual_kind, actual = outcome(call)
    if expected_kind == "recursion":
        # The native engine grows its stack instead of hitting Python's recursion limit.
        return expected_kind
    assert expected_kind == actual_kind, "python: %r, native: %r" % (expected, actual)
    if expected_kind == "ok":
        assert_same_tree(expected, actual)
    else:
        e, a = _describe_error(expected), _describe_error(actual)
        assert e[0] is a[0], (expected, actual)
        assert e[1] == a[1], ("error pos", expected, actual)
        assert e[2] is a[2], ("error expr", expected.expr, actual.expr)
        assert e[3:] == a[3:], (str(expected), str(actual))
    return expected_kind
