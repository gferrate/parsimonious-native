"""Compare parsimonious's own engine with the native one on realistic grammars and sizes.

Run from the repository root after building the extension (``maturin develop --release``)::

    python -m benchmarks.bench_engines            # all grammars
    python -m benchmarks.bench_engines json sql   # a subset
    python -m benchmarks.bench_engines --quick    # fewer repetitions
"""

import argparse
import random
import statistics
import time

import parsimonious_native
from parsimonious.grammar import Grammar
from tests.grammars import GRAMMARS, generate


def _valid(name, rng):
    """A generated document that parses (the generators sometimes produce invalid ones)."""
    parsimonious_native.disable()
    while True:
        text = generate(name, rng)
        try:
            GRAMMARS[name].parse(text)
            return text
        except Exception:  # noqa: BLE001
            continue


def document(name, size, rng):
    """A valid document of roughly ``size`` characters for grammar ``name``."""
    joiners = {"json": ",", "csv": "\n", "ini": "\n", "sexpr": " ", "arithmetic": " + "}
    if name in ("sql", "url"):
        return _valid(name, rng)  # Single-statement languages: no size scaling.
    parts, total = [], 0
    while total < size:
        part = _valid(name, rng).rstrip("\n") if name == "ini" else _valid(name, rng)
        parts.append(part)
        total += len(part)
    text = joiners[name].join(parts)
    return "[" + text + "]" if name == "json" else text


def set_engine(name):
    if name == "native":
        parsimonious_native.enable(strict=True)
    else:
        parsimonious_native.disable()


def time_parse(expr, text, engine_name, repeat):
    set_engine(engine_name)
    expr.parse(text)  # Warm up (and compile, for the native engine).
    samples = []
    for _ in range(repeat):
        start = time.perf_counter()
        expr.parse(text)
        samples.append(time.perf_counter() - start)
    return statistics.median(samples)


def fmt(seconds):
    if seconds < 1e-3:
        return "%.1f µs" % (seconds * 1e6)
    if seconds < 1:
        return "%.2f ms" % (seconds * 1e3)
    return "%.2f s" % seconds


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("grammars", nargs="*", default=sorted(GRAMMARS))
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    rng = random.Random(0)
    sizes = [100, 5_000, 100_000]
    print("| grammar | input | python | native | speedup |")
    print("|---|---:|---:|---:|---:|")
    for name in args.grammars:
        grammar = GRAMMARS[name]
        for size in sizes if name not in ("sql", "url") else [None]:
            text = document(name, size or 0, rng)
            repeat = max(3, min(200, int(20_000 / max(len(text), 1)))) // (4 if args.quick else 1) or 1
            python = time_parse(grammar.default_rule, text, "python", repeat)
            native = time_parse(grammar.default_rule, text, "native", repeat)
            print("| %s | %s chars | %s | %s | %.1fx |" % (name, format(len(text), ","), fmt(python), fmt(native), python / native))

    source = "\n".join(str(g) for g in GRAMMARS.values())
    for engine_name in ("python", "native"):
        set_engine(engine_name)
        Grammar(source)
    timings = {}
    for engine_name in ("python", "native"):
        set_engine(engine_name)
        start = time.perf_counter()
        for _ in range(5 if args.quick else 20):
            Grammar(source)
        timings[engine_name] = (time.perf_counter() - start) / (5 if args.quick else 20)
    print("| Grammar() construction | %s rules | %s | %s | %.1fx |" % (
        source.count("\n") + 1, fmt(timings["python"]), fmt(timings["native"]), timings["python"] / timings["native"]))
    parsimonious_native.disable()


if __name__ == "__main__":
    main()
