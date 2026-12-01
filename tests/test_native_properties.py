"""Property-based equivalence: random grammars on random text, compared across engines.

Run more examples with ``pytest --hypothesis-profile=thorough``.
"""

from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from parsimonious.exceptions import BadGrammar, UndefinedLabel, VisitationError
from parsimonious.expressions import Literal, Lookahead, OneOf, Quantifier, Regex, Sequence
from parsimonious.grammar import Grammar, rule_grammar
from tests.equivalence import assert_equivalent, using

ALPHABET = "abc \n\té😀"
text_strategy = st.text(alphabet=ALPHABET, max_size=14)

# Regex terminals, including features only the regex module has (they run there either way).
REGEXES = [
    "a+", "[ab]*", "b?", r"\w+", r"\s+", ".", "é+", "😀", "[^a]", r"(?<=a)b", r"(a|b)\1",
    "c$", "^a", r"\bab", "a*?", "(?i)A", "[abc]{2,3}", "a++", r"\p{L}+", "", r"(?=a)",
]
LITERALS = ["a", "b", "ab", "abc", " ", "é", "😀", "\\n", ""]


@st.composite
def expression_source(draw, rule_names, depth):
    leaf = depth <= 0 or draw(st.integers(0, 3)) == 0
    if leaf:
        kind = draw(st.sampled_from(["literal", "regex", "ref"]))
        if kind == "literal":
            return '"%s"' % draw(st.sampled_from(LITERALS))
        if kind == "regex":
            flags = draw(st.sampled_from(["", "i", "m", "s"]))
            return '~r"%s"%s' % (draw(st.sampled_from(REGEXES)), flags)
        return draw(st.sampled_from(rule_names))
    kind = draw(st.sampled_from(["seq", "choice", "look", "not", "quant"]))
    sub = expression_source(rule_names, depth - 1)
    if kind == "seq":
        return "(%s)" % " ".join(draw(st.lists(sub, min_size=2, max_size=3)))
    if kind == "choice":
        return "(%s)" % " / ".join(draw(st.lists(sub, min_size=2, max_size=3)))
    if kind == "look":
        return "&%s" % draw(sub)
    if kind == "not":
        return "!%s" % draw(sub)
    suffix = draw(st.sampled_from(["?", "*", "+", "{2}", "{1,3}", "{,2}", "{2,}", "{0}"]))
    return "(%s)%s" % (draw(sub), suffix)


@st.composite
def grammars(draw):
    names = ["r%d" % i for i in range(draw(st.integers(1, 4)))]
    rules = ["%s = %s" % (name, draw(expression_source(names, 3))) for name in names]
    source = "\n".join(rules)
    try:
        with using("python"):
            return Grammar(source), source
    except (BadGrammar, UndefinedLabel, VisitationError):
        assume(False)


common = settings(deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])


@common
@given(grammar_and_source=grammars(), text=text_strategy, method=st.sampled_from(["parse", "match"]))
def test_random_grammars_on_random_text(grammar_and_source, text, method):
    grammar, _ = grammar_and_source
    assert_equivalent(grammar.default_rule, text, method=method)


@common
@given(grammar_and_source=grammars(), text=text_strategy, data=st.data())
def test_random_rules_and_positions(grammar_and_source, text, data):
    grammar, _ = grammar_and_source
    rule = data.draw(st.sampled_from(sorted(grammar)))
    pos = data.draw(st.integers(0, len(text)))
    assert_equivalent(grammar[rule], text, pos=pos, method="match")


@common
@given(grammar_and_source=grammars())
def test_random_grammars_parse_their_own_source(grammar_and_source):
    # Grammar sources are a good, structured input for the grammar-of-grammars.
    _, source = grammar_and_source
    assert_equivalent(rule_grammar.default_rule, source)


@st.composite
def built_expressions(draw, depth=3):
    """Expressions built directly, including shapes the rule syntax can't express."""
    if depth <= 0 or draw(st.integers(0, 3)) == 0:
        if draw(st.booleans()):
            return Literal(draw(st.sampled_from(["a", "b", "ab", "", "é"])), name=draw(st.sampled_from(["", "lit"])))
        return Regex(draw(st.sampled_from(["a*", "[ab]", "b+", "é?"])), name=draw(st.sampled_from(["", "re"])))
    sub = built_expressions(depth - 1)
    kind = draw(st.sampled_from(["seq", "choice", "look", "quant"]))
    name = draw(st.sampled_from(["", "rule"]))
    if kind == "seq":
        return Sequence(*draw(st.lists(sub, max_size=3)), name=name)
    if kind == "choice":
        return OneOf(*draw(st.lists(sub, min_size=1, max_size=3)), name=name)
    if kind == "look":
        return Lookahead(draw(sub), negative=draw(st.booleans()), name=name)
    low = draw(st.integers(0, 3))
    high = draw(st.one_of(st.just(float("inf")), st.integers(low, 4)))
    return Quantifier(draw(sub), min=low, max=high, name=name)


@common
@given(expr=built_expressions(), text=st.text(alphabet="abé ", max_size=10), data=st.data())
def test_directly_built_expressions(expr, text, data):
    pos = data.draw(st.integers(0, len(text)))
    assert_equivalent(expr, text, pos=pos, method="match")
    assert_equivalent(expr, text, pos=pos, method="parse")


@st.composite
def shared_expressions(draw):
    """One subexpression object reachable along several paths, to exercise memo sharing."""
    shared = draw(built_expressions(depth=2))
    branches = [Sequence(shared, Literal(c)) for c in draw(st.lists(st.sampled_from("abé"), min_size=1, max_size=3))]
    return OneOf(*branches, Sequence(Quantifier(shared, min=0, max=2), shared))


@common
@given(expr=shared_expressions(), text=st.text(alphabet="abé", max_size=8))
def test_shared_subexpressions(expr, text):
    assert_equivalent(expr, text, method="match")
