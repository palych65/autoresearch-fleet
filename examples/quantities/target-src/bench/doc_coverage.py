"""A second metric: the share of public functions whose docstring carries a doctest example that passes, in percent.
A docstring with no example, or an example that fails, does not count, so the metric can't be met with filler.

    python bench/doc_coverage.py
"""
import doctest
import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import quantities  # noqa: E402

funcs = [getattr(quantities, n) for n in quantities.__all__ if inspect.isfunction(getattr(quantities, n))]
good = 0
for fn in funcs:
    tests = doctest.DocTestFinder().find(fn)
    examples = [t for t in tests if t.examples]
    if not examples:
        continue
    runner = doctest.DocTestRunner(verbose=False)
    for t in examples:
        runner.run(t, out=lambda s: None)
    if runner.failures == 0:
        good += 1
print(f"doc_coverage: {100 * good / max(1, len(funcs)):.1f}")
