"""Simulated alarm rates of the decision rule of `parity compare`: how often it alarms when nothing changed, and how
often it sees a drop. No network; nothing here is measured.

    uv run python tools/rate_sim.py [--rounds 2000]

A comparison alarms when any of the five check classes has a stratified p below stats.THRESHOLD (stats.stratified,
the function compare uses). The strata per class are those of the core fixtures. Every sample is counted, so a
class's size does not shrink when another class fails, as call.valid's does in a real run.

(a) Nothing changed: each stratum of each class gets a pass probability drawn uniformly from (0, 1), shared by
    both sides.
(b) The same with drift: each side's probability in each stratum is moved on the logit scale by its own normal draw
    with standard deviation tau, as if a run's server state changed the rates a little.
(c) Power: one class's probability drops in every stratum; the share of comparisons in which that class alarms.
    The last two lines are call.valid as a real run counts it: only the samples whose call was made, here 0.7 of
    them on both sides.
"""

import argparse
import math
import random
from collections import Counter

from endpoint_parity import stats
from endpoint_parity.cli import CORE
from endpoint_parity.fixture import load_dir

SIZES = Counter(name for fx in load_dir(CORE) for mode in fx.modes
                for name in stats.classify(fx.expect["tool_call"], mode, True, set()))


def passes(rng: random.Random, p: float, n: int) -> int:
    return sum(rng.random() < p for _ in range(n))


def shifted(rng: random.Random, p: float, tau: float) -> float:
    if tau == 0 or not 0 < p < 1:
        return p
    return 1 / (1 + math.exp(-(math.log(p / (1 - p)) + rng.gauss(0, tau))))


def alarms(rng: random.Random, probabilities: dict[str, list[tuple[float, float]]], samples: int) -> bool:
    """One simulated comparison; each stratum is (baseline pass probability, target pass probability)."""
    found = False
    for strata in probabilities.values():
        rows = [(passes(rng, a, samples), samples, passes(rng, b, samples), samples) for a, b in strata]
        found = stats.stratified(rows) < stats.THRESHOLD or found  # every class is drawn, so rounds stay comparable
    return found


def false_alarms(rng: random.Random, rounds: int, samples: int, tau: float) -> int:
    hits = 0
    for _ in range(rounds):
        probabilities = {}
        for name, size in SIZES.items():
            shared = [rng.random() for _ in range(size)]
            probabilities[name] = [(shifted(rng, p, tau), shifted(rng, p, tau)) for p in shared]
        hits += alarms(rng, probabilities, samples)
    return hits


def power(rng: random.Random, rounds: int, samples: int, name: str, before: float, after: float) -> float:
    return sum(alarms(rng, {name: [(before, after)] * SIZES[name]}, samples) for _ in range(rounds)) / rounds


def gated_power(rng: random.Random, rounds: int, samples: int, made: float, before: float, after: float) -> float:
    """call.valid's power when each side makes the call with probability `made`: only made calls are counted."""
    hits = 0
    for _ in range(rounds):
        rows = []
        for _ in range(SIZES["call.valid"]):
            n_a, n_b = passes(rng, made, samples), passes(rng, made, samples)
            rows.append((passes(rng, before, n_a), n_a, passes(rng, after, n_b), n_b))
        hits += stats.stratified(rows) < stats.THRESHOLD
    return hits / rounds


def main(rounds: int) -> None:
    rng = random.Random(20261205)
    sizes = ", ".join(f"{name} {SIZES[name]}" for name in stats.FAILS)
    print(f"Threshold {stats.THRESHOLD:g} per class; strata per class: {sizes}; {rounds} comparisons per line.")
    print("(a) false-alarm rate, nothing changed, pass probabilities uniform on (0, 1):")
    for samples in (10, 20):
        hits = false_alarms(rng, rounds, samples, 0)
        print(f"    samples {samples}: {hits / rounds:.4f} ({hits} of {rounds})")
    print("(b) false-alarm rate with drift, a logit shift per side and stratum, standard deviation tau:")
    for tau in (0, 0.3, 0.6):
        for samples in (10, 20):
            hits = false_alarms(rng, rounds, samples, tau)
            print(f"    tau {tau}, samples {samples}: {hits / rounds:.4f} ({hits} of {rounds})")
    print("(c) power: one class drops in every stratum; share of comparisons in which it alarms:")
    for before, after in ((0.95, 0.85), (1.0, 0.95)):
        for samples in (10, 20):
            shares = ", ".join(f"{name} {power(rng, rounds, samples, name, before, after):.2f}" for name in stats.FAILS)
            print(f"    {before} to {after}, samples {samples}: {shares}")
    for samples in (10, 20):
        share = gated_power(rng, rounds, samples, 0.7, 0.95, 0.85)
        print(f"    0.95 to 0.85, samples {samples}, call.made passing 0.7 on both sides: call.valid {share:.2f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rounds", type=int, default=2000)
    main(parser.parse_args().rounds)
