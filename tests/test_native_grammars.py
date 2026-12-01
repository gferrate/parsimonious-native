"""Equivalence on realistic grammars, over generated documents and mutations of them."""

import pytest

from tests.equivalence import assert_equivalent
from tests.grammars import GRAMMARS, corpus


@pytest.mark.parametrize("name", sorted(GRAMMARS))
def test_generated_documents(name):
    grammar = GRAMMARS[name]
    kinds = [assert_equivalent(grammar.default_rule, text) for text in corpus(name, 150)]
    # The corpus must exercise both successful parses and errors.
    assert "ok" in kinds and "error" in kinds, kinds


@pytest.mark.parametrize("name", sorted(GRAMMARS))
def test_every_rule_at_every_position(name):
    grammar = GRAMMARS[name]
    for text in corpus(name, 4, seed=1):
        for rule in grammar:
            for pos in range(0, len(text) + 1, max(1, len(text) // 25)):
                assert_equivalent(grammar[rule], text, pos=pos, method="match")


@pytest.mark.parametrize("name", sorted(GRAMMARS))
def test_grammar_sources_parse_identically(name):
    from parsimonious.grammar import rule_grammar

    assert_equivalent(rule_grammar.default_rule, str(GRAMMARS[name]))
