"""Pytest plugin that runs parsimonious's own test suite with the native engine enabled:

    python -m pytest -p tests.upstream_plugin --pyargs parsimonious.tests
"""

import pytest

import parsimonious_native


@pytest.fixture(autouse=True)
def _native_engine():
    parsimonious_native.enable()
    yield
    parsimonious_native.disable()
