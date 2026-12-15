"""Rate statistics: pass counts per check class, baseline run against target run, with exact tests. No network.

A sample is one request in one mode, sent at a temperature above 0 with its own seed (`parity sample`).
Its verdicts put it in up to five check classes, where it passes, fails or is not counted.
A stratum is one fixture in one mode. Within a stratum the samples of both sides are treated as exchangeable;
across strata nothing is pooled except through the stratified test below.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from math import comb, isfinite

from . import sse

# The checks that fail a sample in each class. A check in no class (warnings, `ok`, `transport`, which
# `answered` reads from the sample's own field, comparisons that need both modes) changes nothing.
FAILS = {
    "answered": frozenset({"http.rejected", "response.shape", "stream.error_event"}),
    "call.made": frozenset({"tool.not_called", "tool.required_missing", "tool.markup_in_content"}),
    "call.valid": frozenset({"tool.unknown_name", "tool.wrong_name", "tool.arguments_not_string",
                             "tool.arguments_invalid_json", "tool.arguments_not_object", "tool.arguments_schema"}),
    "text.answer": frozenset({"tool.unexpected_call", "content.empty", "content.missing_fact", "tool.markup_in_content"}),
    "stream.spec": frozenset(f"stream.{rule}" for rule, (severity, _) in sse.RULES.items() if severity == "spec"),
}
NO_CLASS = frozenset({"ok", "transport", "stream.shape_differs", "stream.arguments_differ",
                      "stream.arguments_uncompared", "tool.missing_id", "finish_reason.mismatch"}
                     | {f"stream.{rule}" for rule, (severity, _) in sse.RULES.items() if severity == "compat"})
THRESHOLD = 0.05 / len(FAILS)  # Bonferroni over the five classes
OVERLOAD_LIMIT = 0.05  # share of a class's samples lost to overload above which a side is not compared


class NotComparable(ValueError):
    pass


def fisher(passed_a: int, n_a: int, passed_b: int, n_b: int) -> float:
    """Two-sided p-value for `passed_a` of `n_a` against `passed_b` of `n_b`."""
    passed, total = passed_a + passed_b, n_a + n_b

    def probability(x: int) -> float:
        return comb(n_a, x) * comb(n_b, passed - x) / comb(total, passed)

    observed = probability(passed_a)
    return sum(probability(x) for x in range(max(0, passed - n_b), min(n_a, passed) + 1) if probability(x) <= observed * (1 + 1e-9))


@lru_cache(maxsize=4096)
def _hypergeometric(passed: int, base_n: int, target_n: int) -> tuple[int, tuple[float, ...]]:
    """The fewest target passes the margins allow, and the probability of each count from there up."""
    low, high = max(0, passed - base_n), min(target_n, passed)
    whole = comb(base_n + target_n, passed)
    return low, tuple(comb(target_n, x) * comb(base_n, passed - x) / whole for x in range(low, high + 1))


def stratified(strata: list[tuple[int, int, int, int]]) -> float:
    """One-sided p-value that the target passes less often: P(T <= observed), T = target passes summed over strata.

    Each stratum is (base_pass, base_n, target_pass, target_n). Given its margins, a stratum's target passes are
    hypergeometric; T's null distribution is their convolution. A stratum with an empty side contributes nothing.
    """
    observed, tables = 0, []
    for base_pass, base_n, target_pass, target_n in strata:
        if base_n and target_n:
            low, pmf = _hypergeometric(base_pass + target_pass, base_n, target_n)
            observed += target_pass - low
            if len(pmf) > 1:
                tables.append(pmf)
    # Floats, not fractions: every term is a positive product or sum and nothing is subtracted, so the relative error
    # stays tiny (1e-15 against fractions on 1,500 simulated class tables), and fractions were 16 times slower there.
    dist = [1.0]
    for pmf in tables:
        # A sum above the observed one never comes back down, so the distribution is cut there.
        size = min(len(dist) + len(pmf) - 1, observed + 1)
        dist = [sum(dist[i] * pmf[t - i] for i in range(max(0, t - len(pmf) + 1), min(t, len(dist) - 1) + 1))
                for t in range(size)]
    return min(1.0, sum(dist))


def classify(tool_call: str, mode: str, answered: bool | None, checks: set) -> dict[str, bool | None]:
    """Pass (True), fail (False) or not counted (None) in each class the sample belongs to.

    `tool_call` is the fixture's expect.tool_call; `answered` is None when the request ended as overload.
    """
    def gated(gate: bool | None, name: str) -> bool | None:
        return None if gate is not True else not checks & FAILS[name]

    out = {"answered": None if answered is None else answered and not checks & FAILS["answered"]}
    if tool_call in ("required", "likely"):
        out["call.made"] = gated(out["answered"], "call.made")
        out["call.valid"] = gated(out["call.made"], "call.valid")
    else:
        out["text.answer"] = gated(out["answered"], "text.answer")
    if mode == "stream":
        out["stream.spec"] = gated(out["answered"], "stream.spec")
    return out


def tally(samples: dict) -> dict[str, dict[tuple[str, str], list[int]]]:
    """For each class and stratum (fixture, mode): [passed, counted, not counted, not counted because of overload]."""
    out: dict[str, dict] = {name: {} for name in FAILS}
    for result in samples["results"]:
        checks = {check for check, _ in result["verdicts"]}
        stratum = (result["fixture"], result["mode"])
        for name, passed in classify(samples["expect"][result["fixture"]], result["mode"], result["answered"], checks).items():
            row = out[name].setdefault(stratum, [0, 0, 0, 0])
            if passed is None:
                row[2] += 1
                row[3] += result["answered"] is None
            else:
                row[0] += passed
                row[1] += 1
    return out


def class_total(rows: dict) -> list[int]:
    return [sum(column) for column in zip(*rows.values())] if rows else [0, 0, 0, 0]


def same_answers(samples: dict) -> list[int]:
    """[strata in which every sample gave the same answer, strata]. Many of the first means the samples are near copies."""
    hashes: dict[tuple, set] = {}
    for result in samples["results"]:
        hashes.setdefault((result["fixture"], result["mode"]), set()).add(result["answer"])
    return [sum(len(h) == 1 and None not in h for h in hashes.values()), len(hashes)]


def _seeds(samples: dict) -> tuple[int, int]:
    seeds = [result["seed"] for result in samples["results"]]
    return min(seeds), max(seeds)


def problem(samples: dict) -> str | None:
    """Why a file cannot be one side of a comparison, or None. Only hand-edited, merged or foreign files fail here."""
    if samples.get("kind") != "samples":
        return f"is not a sample file (kind {samples.get('kind')!r})"
    results, fixtures, expect, n = samples.get("results"), samples.get("fixtures"), samples.get("expect"), samples.get("samples")
    if not isinstance(results, list) or not results:
        return "is malformed: it has no results"
    if not all(isinstance(value, dict) for value in (fixtures, expect, samples.get("server"))):
        return "is malformed: fixtures, expect or server is not an object"
    temperature = samples.get("temperature")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not isfinite(temperature) or temperature <= 0:
        return f"is malformed: the temperature {temperature!r} is not a finite number above 0"
    if not all(isinstance(r, dict) for r in results):
        return "is malformed: a result is not an object"
    seeds = [r.get("seed") for r in results]
    if not all(isinstance(seed, int) and not isinstance(seed, bool) for seed in seeds) or len(set(seeds)) < len(seeds):
        return "is malformed: the seeds are not distinct integers"
    for r in results:
        if r.get("fixture") not in fixtures or r.get("fixture") not in expect:
            return f"is malformed: fixture {r.get('fixture')!r} is not in its fixtures and expect"
        if r.get("mode") not in ("nonstream", "stream"):
            return f"is malformed: mode {r.get('mode')!r}"
        if not {"answered", "answer"} <= set(r) or r["answered"] not in (True, False, None) \
                or not isinstance(r["answer"], (str, type(None))) or not isinstance(r.get("verdicts"), list):
            return "is malformed: a result's answered, answer or verdicts is missing or has the wrong type"
    counts = Counter((r["fixture"], r["mode"]) for r in results)
    if any(count != n for count in counts.values()):
        return f"is malformed: a stratum does not have the {n!r} samples its header says"
    return None


def reasons_not_comparable(baseline: dict, target: dict, tallies: tuple) -> list[str]:
    """For two well-formed sample files (see problem())."""
    reasons = []
    for key, what in (("tool_version", "tool versions"), ("temperature", "temperatures"), ("samples", "samples per stratum")):
        if baseline[key] != target[key]:
            reasons.append(f"the {what} differ: {baseline[key]!r} against {target[key]!r}")
    a, b = baseline["fixtures"], target["fixtures"]
    changed = sorted(i for i in set(a) | set(b) if a.get(i) != b.get(i))
    if changed:
        reasons.append("the fixtures differ (missing on one side or changed): " + ", ".join(changed))
    (a_low, a_high), (b_low, b_high) = _seeds(baseline), _seeds(target)
    if a_low <= b_high and b_low <= a_high:
        # The same seeds make the two sides near copies, so a quiet result would prove nothing.
        reasons.append(f"the seed ranges overlap: {a_low}..{a_high} and {b_low}..{b_high}; sample again with another --seed-base")
    for side, rows in zip(("baseline", "target"), tallies):
        for name, strata in rows.items():
            counted, not_counted, overload = class_total(strata)[1:]
            whole = counted + not_counted
            if whole and overload / whole > OVERLOAD_LIMIT:
                reasons.append(f"{overload} of {whole} {side} samples in {name} were lost to overload (429 or 5xx), "
                               f"more than {OVERLOAD_LIMIT:.0%}")
                break
    return reasons


def public_url(url: str) -> str:
    """The URL without a user name and password, in every form httpx accepts, for files and reports; never raises."""
    return re.sub(r"^((?:[A-Za-z][A-Za-z0-9+.-]*:)?//)?[^/?#]*@", r"\1", url)


def differences(baseline: dict, target: dict) -> list:
    """[key, baseline value, target value] for the model, the endpoint and each server field that differ."""
    a, b = baseline["server"], target["server"]
    urls = [public_url(s["base_url"]) if isinstance(s.get("base_url"), str) else s.get("base_url") for s in (baseline, target)]
    rows = [["model", baseline.get("model"), target.get("model")], ["base_url", *urls]]  # files of 0.1.0 may hold a password
    rows += [[key, a.get(key), b.get(key)] for key in sorted(set(a) | set(b))]
    return [row for row in rows if row[1] != row[2]]


@dataclass
class ClassResult:
    baseline: list[int]  # passed, counted, not counted, not counted because of overload
    target: list[int]
    p: float
    alarm: bool
    # [fixture, mode, baseline passed, baseline counted, target passed, target counted, own p]; not corrected for the number of strata
    worth_a_look: list = field(default_factory=list)


@dataclass
class Comparison:
    classes: dict[str, ClassResult]
    same_answers: dict[str, list[int]]
    server_differences: list  # [key, baseline value, target value]

    @property
    def alarm(self) -> bool:
        return any(c.alarm for c in self.classes.values())

    def to_dict(self) -> dict:
        return {**asdict(self), "threshold": THRESHOLD, "alarm": self.alarm}


def compare(baseline: dict, target: dict) -> Comparison:
    try:
        reasons = [f"the {side} {why}" for side, samples in (("baseline", baseline), ("target", target))
                   if (why := problem(samples))]
        if not reasons:
            tallies = (tally(baseline), tally(target))
            reasons = reasons_not_comparable(baseline, target, tallies)
            same = {"baseline": same_answers(baseline), "target": same_answers(target)}
            found = differences(baseline, target)
    except (KeyError, TypeError, AttributeError, ValueError) as err:  # what problem() does not look at, such as a verdict's shape
        raise NotComparable(f"a sample file is malformed: {type(err).__name__}: {err}") from err
    if reasons:
        raise NotComparable("; ".join(reasons))
    a, b = tallies
    classes = {}
    for name in FAILS:
        strata = sorted(set(a[name]) | set(b[name]))
        rows = [(*a[name].get(s, [0, 0])[:2], *b[name].get(s, [0, 0])[:2]) for s in strata]
        p = stratified(rows)
        own = [stratified([row]) for row in rows]
        look = [[*s, *row, q] for s, row, q in zip(strata, rows, own) if q < THRESHOLD]
        classes[name] = ClassResult(class_total(a[name]), class_total(b[name]), p, p < THRESHOLD, look)
    return Comparison(classes, same, found)


def _rate(passed: int, counted: int) -> str:
    return f"{passed / counted:.0%}" if counted else "-"


CLOSING = ("No alarm is not proof that nothing got worse. A class alarms only when the target fails more often than "
           "the baseline by more than these sample sizes can tell from chance. A change confined to a few fixtures is "
           "diluted by the others, so a real regression can go unseen. The test assumes that pass rates do not drift "
           "between the two runs for other reasons, so an alarm can also come from such drift: repeat it with fresh "
           "samples.")


def markdown(result: Comparison, baseline_name: str, target_name: str) -> str:
    lines = [
        f"# Endpoint Parity comparison\n\nBaseline `{baseline_name}`, target `{target_name}`. A class alarms when the "
        f"one-sided p that the target passes less often is below {THRESHOLD:.2g} (0.05 over {len(FAILS)} classes).\n",
        "| Class | Baseline pass/counted | Rate | Target pass/counted | Rate | Not counted (baseline, target) | p | Alarm |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, c in result.classes.items():
        lines.append(f"| {name} | {c.baseline[0]}/{c.baseline[1]} | {_rate(*c.baseline[:2])} | {c.target[0]}/{c.target[1]} "
                     f"| {_rate(*c.target[:2])} | {c.baseline[2]}, {c.target[2]} | {c.p:.2g} | {'**yes**' if c.alarm else 'no'} |")
    look = [(name, row) for name, c in result.classes.items() for row in c.worth_a_look]
    if look:
        lines += ["\n## Strata worth a look\n",
                  f"Strata whose own one-sided p is below {THRESHOLD:.2g}. These p-values are not corrected for the "
                  "number of strata, so one of them alone is weak evidence.\n",
                  "| Class | Fixture | Mode | Baseline | Target | p |", "|---|---|---|---|---|---|"]
        lines += [f"| {name} | {f} | {m} | {bp}/{bn} | {tp}/{tn} | {p:.2g} |" for name, (f, m, bp, bn, tp, tn, p) in look]
    if result.server_differences:
        lines += ["\n## Server\n", "An alarm says the two runs differ; these are the differences this tool can see.\n",
                  "| Field | Baseline | Target |", "|---|---|---|"]
        lines += [f"| {key} | {a} | {b} |" for key, a, b in result.server_differences]
    same = result.same_answers
    lines.append(f"\nStrata in which every sample gave the same answer: {same['baseline'][0]} of {same['baseline'][1]} "
                 f"in the baseline, {same['target'][0]} of {same['target'][1]} in the target.\n")
    lines.append(CLOSING)
    return "\n".join(lines) + "\n"
