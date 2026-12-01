"""A native matching engine for parsimonious, switched on at runtime.

    import parsimonious_native

    parsimonious_native.enable()   # parse natively from now on
    parsimonious_native.disable()  # back to parsimonious's own engine

While enabled, ``Expression.match`` (and so ``parse``) runs a Rust reimplementation of
parsimonious's packrat matcher. Results are identical to parsimonious's: the same parse
trees, down to which ``Node`` objects are shared, and the same ``ParseError``,
``IncompleteParseError`` and ``LeftRecursionError`` with the same position, failing
expression and message. Regex terminals are still matched by each ``Regex``'s own
compiled pattern, so regex behaviour is the ``regex`` module's, and ``RegexNode.match`` is
the real match object.

An expression runs natively when everything reachable from it is a ``Literal``, ``Regex``,
``Sequence``, ``OneOf``, ``Lookahead`` or ``Quantifier`` and the text is a ``str``.
Anything else (custom rule functions, ``TokenGrammar``, ``bytes`` input, lone surrogates,
unusual quantifier bounds, texts over 4 GB) uses parsimonious's own engine. Pass
``strict=True`` to :func:`enable` to raise :class:`NativeEngineUnsupported` instead, which
is handy in tests.

The compiled form of each grammar is built on first use and cached, relying on expression
trees being immutable once built. The cache keeps up to :data:`CACHE_SIZE` recently used
starting expressions alive; :func:`clear_cache` empties it.

One intended difference: very deeply nested input that makes parsimonious raise
``RecursionError`` parses fine natively, since the native engine grows its stack.

This package reimplements parsimonious's internals, so it only enables itself on the
parsimonious versions it was written against (:data:`SUPPORTED_PARSIMONIOUS`).
"""

from importlib.metadata import version as _distribution_version

from parsimonious import expressions as _expressions
from parsimonious.exceptions import LeftRecursionError, ParseError, ParsimoniousError
from parsimonious.expressions import Literal, Lookahead, OneOf, Quantifier, Regex, Sequence
from parsimonious.nodes import Node, RegexNode

from parsimonious_native import _native

__all__ = [
    "CACHE_SIZE",
    "SUPPORTED_PARSIMONIOUS",
    "NativeEngineUnsupported",
    "clear_cache",
    "disable",
    "enable",
    "is_enabled",
    "unsupported_reason",
]

#: parsimonious versions whose matching semantics this package reproduces.
SUPPORTED_PARSIMONIOUS = ("0.11.",)

#: How many starting expressions keep a compiled form cached.
CACHE_SIZE = 1024

# Quantifier bounds above this fall back to Python, so they fit a machine word anywhere.
_MAX_BOUND = 2**31 - 1

_original_match = _expressions.Expression.match
_strict = False


class NativeEngineUnsupported(ParsimoniousError):
    """Raised in strict mode when an expression or text can't run natively."""


def enable(strict=False):
    """Route ``Expression.match`` (and ``parse``) through the native engine.

    :arg strict: raise :class:`NativeEngineUnsupported` instead of falling back to
        parsimonious's own engine when something can't run natively.
    :raises RuntimeError: on a parsimonious version this package doesn't support.
    """
    global _strict
    installed = _distribution_version("parsimonious")
    if not installed.startswith(SUPPORTED_PARSIMONIOUS):
        raise RuntimeError(
            "parsimonious_native supports parsimonious %s, not %s"
            % (" or ".join(v + "x" for v in SUPPORTED_PARSIMONIOUS), installed)
        )
    _strict = bool(strict)
    _expressions.Expression.match = _native_match


def disable():
    """Go back to parsimonious's own engine."""
    _expressions.Expression.match = _original_match


def is_enabled():
    """Return whether the native engine is in use."""
    return _expressions.Expression.match is _native_match


def unsupported_reason(expr):
    """Return why ``expr`` can't run natively, or ``None`` if it can."""
    compiled = _compiled(expr)
    return compiled if isinstance(compiled, str) else None


def clear_cache():
    """Forget every compiled grammar."""
    _cache.clear()


def _native_match(self, text, pos=0):
    """Replacement for ``Expression.match``: native when possible, else the original."""
    if type(text) is str and 0 <= pos <= len(text):
        compiled = _compiled(self)
        if not isinstance(compiled, str):
            node = compiled.match(text, pos)
            if node is not _FALLBACK:
                return node
        elif _strict:
            raise NativeEngineUnsupported(compiled)
    elif _strict:
        raise NativeEngineUnsupported("only str text and 0 <= pos <= len(text) run natively")
    return _original_match(self, text, pos)


_native_match.__doc__ = _original_match.__doc__

# Returned by _CompiledExpression.match when this particular text has to use parsimonious.
_FALLBACK = object()


class _CompiledExpression:
    """A root expression and everything reachable from it, loaded into the native engine."""

    __slots__ = ["_grammar", "_exprs"]

    def __init__(self, grammar, exprs):
        self._grammar = grammar
        self._exprs = exprs  # _exprs[0] is the root.

    def match(self, text, pos):
        status, payload = self._grammar.match(text, pos, self._exprs)
        if status == 0:
            return payload
        if status == 1:
            error_pos, error_index = payload
            raise ParseError(text, error_pos, self._exprs[error_index] if error_index >= 0 else None)
        if status == 2:
            raise LeftRecursionError(text, pos=-1, expr=self._exprs[payload])
        if _strict:
            raise NativeEngineUnsupported("this text can't be matched natively")
        return _FALLBACK


# id(root) -> (root, compiled form or the reason it can't run natively). Holding the root
# keeps its id from being reused by another object while the entry exists.
_cache = {}


def _compiled(expr):
    entry = _cache.get(id(expr))
    if entry is not None and entry[0] is expr:
        return entry[1]
    compiled = _compile(expr)
    if len(_cache) >= CACHE_SIZE:
        # Evict the oldest entry (dicts keep insertion order). Racing threads may evict
        # twice or insert the same root twice, which is harmless.
        try:
            del _cache[next(iter(_cache))]
        except (KeyError, StopIteration, RuntimeError):
            pass
    _cache[id(expr)] = (expr, compiled)
    return compiled


def _bound(value, allow_infinity):
    """Return ``value`` as an int if the native engine can use it as a quantifier bound."""
    if allow_infinity and value == float("inf"):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(value)
    if not 0 <= value <= _MAX_BOUND or value != int(value):  # Also rejects nan and infinities.
        raise ValueError(value)
    return int(value)


def _compile(root):
    """Load ``root`` into the native engine, or return why it can't run there."""
    exprs, index = [], {}
    stack = [root]
    while stack:
        e = stack.pop()
        if id(e) in index:
            continue
        kind = type(e)
        if kind not in (Literal, Regex, Sequence, OneOf, Lookahead, Quantifier):
            return "%s is not supported natively" % kind.__name__
        if kind is Literal and not isinstance(e.literal, str):
            return "non-str literal %r" % (e.literal,)
        index[id(e)] = len(exprs)
        exprs.append(e)
        if kind is not Literal and kind is not Regex:
            stack.extend(reversed(e.members))

    builder = _native.GrammarBuilder(len(exprs))
    for i, e in enumerate(exprs):
        kind, named = type(e), bool(e.name)
        if kind is Literal:
            try:
                builder.literal(i, named, e.literal)
            except UnicodeEncodeError:
                return "literal %r isn't valid UTF-8" % (e.literal,)
        elif kind is Regex:
            builder.regex(i, named, e.re.match)
        elif kind is Sequence:
            builder.sequence(i, named, [index[id(m)] for m in e.members])
        elif kind is OneOf:
            builder.one_of(i, named, [index[id(m)] for m in e.members])
        elif kind is Lookahead:
            builder.lookahead(i, named, index[id(e.members[0])], e.negativity)
        else:
            try:
                low, high = _bound(e.min, allow_infinity=False), _bound(e.max, allow_infinity=True)
            except ValueError:
                return "quantifier bounds %r..%r are not supported natively" % (e.min, e.max)
            builder.quantifier(i, named, index[id(e.members[0])], low, high)
    node_classes = [RegexNode if type(e) is Regex else Node for e in exprs]
    return _CompiledExpression(builder.build(node_classes), exprs)
