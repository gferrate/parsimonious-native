===================
parsimonious-native
===================

A native matching engine for `Parsimonious <https://github.com/erikrose/parsimonious>`_,
the PEG parser for Python, written in Rust. Switch it on at runtime and the same
grammars parse 2–3× faster, with exactly the same results.

It came out of parser bottlenecks we hit in production at Datadog, where
Parsimonious runs in a high-throughput service and parsing showed up as a large
share of CPU time.

Install
=======

::

    $ pip install parsimonious-native

It needs CPython 3.12 or newer. Wheels are prebuilt for Linux (glibc 2.28+ and
musl, x86-64 and ARM64), so they need no compiler. On other platforms pip builds
it from source, which needs a Rust toolchain (https://rustup.rs); only Linux is
tested.

It works with Parsimonious 0.11.

Usage
=====

.. code:: python

    >>> import parsimonious_native
    >>> parsimonious_native.enable()     # Parsimonious parses natively from now on
    >>> parsimonious_native.disable()    # back to Parsimonious's own engine
    >>> parsimonious_native.is_enabled()
    False

Nothing else changes: build grammars and call ``parse`` / ``match`` exactly as
before. ``enable(strict=True)`` raises ``NativeEngineUnsupported`` instead of
falling back (see below), which is handy in tests.
``parsimonious_native.unsupported_reason(expr)`` explains why an expression can't
run natively.

What is identical
=================

The native engine reimplements Parsimonious's packrat matcher (memoization,
sequences, ordered choice, repetition, lookahead, literals, error tracking and
building the parse tree) and follows it step for step, so you get:

* the same parse trees, node for node, including which ``Node`` objects are
  shared between parents;
* the same ``ParseError``, ``IncompleteParseError`` and ``LeftRecursionError``,
  with the same position, failing expression and message.

Regex terminals are still matched by each expression's own compiled ``regex``
pattern, so regex behaviour is exactly the ``regex`` module's, and
``RegexNode.match`` is the real match object.

An expression runs natively when everything reachable from it is a literal, a
regex, a sequence, an ordered choice, a lookahead or a quantifier, and the text
is a ``str``. Grammars with custom rule functions, ``TokenGrammar``, ``bytes``
input and a few edge cases (lone surrogates, unusual quantifier bounds, texts
over 4 GB) use Parsimonious's own engine automatically.

Each grammar's native form is built the first time it is used and cached. Up to
``parsimonious_native.CACHE_SIZE`` (1024) recently used starting expressions are
kept alive by the cache; ``clear_cache()`` empties it.

One intended difference: very deeply nested input that makes Parsimonious raise
``RecursionError`` parses fine natively, since the native engine grows its stack.

Because it reimplements Parsimonious's internals, ``enable()`` refuses to run on
Parsimonious versions it wasn't written against.

Performance
===========

Median parse times for valid documents, from ``python -m benchmarks.bench_engines``
(Linux, aarch64, Python 3.12):

==========  ==============  ============  ===========  =======
Grammar     Input           Parsimonious  Native       Speedup
==========  ==============  ============  ===========  =======
arithmetic  153 chars       1.07 ms       346 µs       3.1x
arithmetic  107,750 chars   1.30 s        488 ms       2.7x
csv         125 chars       187 µs        64 µs        2.9x
csv         102,374 chars   247 ms        112 ms       2.2x
ini         5,134 chars     15.2 ms       6.50 ms      2.3x
json        113 chars       352 µs        125 µs       2.8x
json        106,713 chars   368 ms        180 ms       2.0x
sexpr       103,297 chars   523 ms        241 ms       2.2x
sql         79 chars        185 µs        73 µs        2.5x
url         34 chars        42 µs         18 µs        2.4x
==========  ==============  ============  ===========  =======

What's left is mostly Python work both engines share: each regex attempt calls
the ``regex`` module (about 0.6 µs for the match itself, 0.9 µs including the
call from Rust), and each node of the parse tree is a Python object (about
0.37 µs to create and fill).

Development
===========

::

    $ python -m venv .venv && source .venv/bin/activate
    $ pip install maturin pytest hypothesis
    $ maturin develop --release
    $ python -m pytest                                         # equivalence tests
    $ python -m pytest -p tests.upstream_plugin --pyargs parsimonious.tests  # Parsimonious's suite, natively
    $ python -m pytest --hypothesis-profile=thorough tests/test_native_properties.py
    $ python -m benchmarks.bench_engines

The equivalence tests run every case on both engines and compare trees and
errors exactly: hand-written cases, property-based tests over random grammars,
text and positions, and realistic grammars (JSON, arithmetic, INI, CSV,
S-expressions, SQL, URLs) over generated and mutated documents.

CI runs all of that on Python 3.12 and 3.13 (plus the thorough property
profile), Parsimonious's own test suite with the native engine enabled, the
Rust lints and unit tests, and installs each built wheel to run the tests
against it. Version tags publish the wheels and sdist to PyPI.

The Python package lives in ``python/parsimonious_native`` and the Rust crate in
``src``. ``cargo test`` runs the Rust unit tests. They link against libpython, so
point them at an interpreter built with a shared library::

    $ export PYO3_PYTHON=$(which python)
    $ export LD_LIBRARY_PATH=$(python -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')
    $ cargo test --release

Changelog
=========

0.1.0
  * First release: a native engine for Parsimonious 0.11, switched on with
    ``enable()``. CPython 3.12+, wheels for Linux (glibc and musl, x86-64 and
    ARM64).

License
=======

MIT. The matching algorithm is a reimplementation of Parsimonious's (MIT,
Copyright Erik Rose).
