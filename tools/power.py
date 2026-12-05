"""The arithmetic behind the planned rate check: what a two-sided Fisher exact test can see at a given sample size.

    python tools/power.py

Nothing here is measured. It is the calculation DESIGN.md quotes.
"""

from math import comb


def fisher(passed_a: int, n_a: int, passed_b: int, n_b: int) -> float:
    """Two-sided p-value for `passed_a` of `n_a` against `passed_b` of `n_b`."""
    passed, total = passed_a + passed_b, n_a + n_b

    def probability(x: int) -> float:
        return comb(n_a, x) * comb(n_b, passed - x) / comb(total, passed)

    observed = probability(passed_a)
    return sum(probability(x) for x in range(max(0, passed - n_b), min(n_a, passed) + 1) if probability(x) <= observed * (1 + 1e-9))


def largest_alarming_count(n: int, threshold: float) -> int:
    """The largest pass count on the second side that still alarms, when the first side passes n of n; -1 if none does."""
    return max((k for k in range(n) if fisher(n, n, k, n) < threshold), default=-1)


if __name__ == "__main__":
    assert abs(fisher(5, 5, 0, 5) - 2 / 252) < 1e-12  # the smallest case, checked by hand
    assert largest_alarming_count(4, 0.01) == -1 and largest_alarming_count(5, 0.01) == 0
    for a, n, b in ((5, 5, 0), (20, 20, 10), (20, 20, 15), (100, 100, 92), (100, 100, 76), (200, 200, 184)):
        print(f"{a}/{n} against {b}/{n}: p = {fisher(a, n, b, n):.2g}")
    for n in (100, 200, 400):
        k = largest_alarming_count(n, 0.01)
        print(f"{n} a side, threshold 0.01: {n}/{n} against {k}/{n} alarms (p = {fisher(n, n, k, n):.2g}), {k + 1}/{n} does not")
