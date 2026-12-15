"""The statistics layer: the stratified test, the check classes, `parity sample`, `parity compare`, the zoo's fault
rate and the A/A tools."""

import asyncio
import base64
import importlib.util
import json
import math
import os
import random
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from dataclasses import replace
from fractions import Fraction
from itertools import combinations, permutations, product
from math import comb, prod
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import endpoint_parity
from endpoint_parity import checks, cli, runner, server, sse, stats, zoo
from endpoint_parity.cli import CORE, main
from endpoint_parity.fixture import load_dir

settings.register_profile("default", deadline=None, max_examples=100, derandomize=True, database=None)
settings.register_profile("explore", deadline=None, max_examples=3000, database=None)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))

ROOT = Path(__file__).parent.parent
CLEAN = ROOT / "zoo" / "transcripts" / "clean"
FIXTURES = load_dir(CORE)


def tool(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def no_signal_left_over(monkeypatch):
    # A signal a test raised must not make the next test's holding() exit.
    monkeypatch.setattr(server, "_raised", [])
    monkeypatch.setattr(server, "_held", None)


# --- the stratified test ---

def by_listing(strata) -> Fraction:
    """P(T <= observed) by listing every way to deal each stratum's pooled outcomes out to the two sides."""
    totals, observed = [], 0
    for base_pass, base_n, target_pass, target_n in strata:
        outcomes = [1] * (base_pass + target_pass) + [0] * (base_n + target_n - base_pass - target_pass)
        totals.append([sum(outcomes[i] for i in chosen) for chosen in combinations(range(base_n + target_n), target_n)])
        observed += target_pass
    hits = sum(sum(deal) <= observed for deal in product(*totals))
    return Fraction(hits, prod(len(t) for t in totals))


def lower_tail(base_pass, base_n, target_pass, target_n) -> Fraction:
    """The hypergeometric lower tail, summed the way fisher() sums its terms."""
    passed = base_pass + target_pass
    return sum(Fraction(comb(target_n, x) * comb(base_n, passed - x), comb(base_n + target_n, passed))
               for x in range(max(0, passed - base_n), target_pass + 1))


STRATUM = st.tuples(st.integers(0, 4), st.integers(0, 4)).flatmap(
    lambda n: st.tuples(st.integers(0, n[0]), st.just(n[0]), st.integers(0, n[1]), st.just(n[1])))
STRATA = st.lists(STRATUM, min_size=1, max_size=3)


def close(p: float, exact: Fraction) -> bool:
    return abs(p - float(exact)) <= 1e-12 * max(1.0, float(exact))


def test_the_smallest_case_by_hand():
    assert close(stats.stratified([(5, 5, 0, 5)]), Fraction(1, 252))
    assert abs(stats.fisher(5, 5, 0, 5) - 2 / 252) < 1e-12  # the two-sided test moved from tools/power.py


@pytest.mark.parametrize("strata", [
    [(3, 4, 1, 4)], [(2, 3, 0, 2), (1, 2, 2, 3)], [(4, 4, 2, 4), (0, 3, 1, 3), (2, 2, 1, 2)], [(1, 3, 3, 3), (2, 4, 0, 1)],
])
def test_stratified_matches_listing_every_deal(strata):
    assert close(stats.stratified(strata), by_listing(strata))


@given(STRATA)
def test_stratified_matches_listing_every_deal_on_any_small_strata(strata):
    assert close(stats.stratified(strata), by_listing(strata))


def test_one_stratum_is_the_hypergeometric_lower_tail():
    for base_n, target_n in ((1, 1), (5, 5), (7, 3), (10, 12)):
        for base_pass in range(base_n + 1):
            for target_pass in range(target_n + 1):
                assert close(stats.stratified([(base_pass, base_n, target_pass, target_n)]),
                             lower_tail(base_pass, base_n, target_pass, target_n))


@given(STRATA)
def test_failures_and_swapped_sides_give_the_same_upper_tail(strata):
    """P(target failures <= observed) and P(baseline passes <= observed) are both P(T >= observed)."""
    failures = [(bn - bp, bn, tn - tp, tn) for bp, bn, tp, tn in strata]
    swapped = [(tp, tn, bp, bn) for bp, bn, tp, tn in strata]
    assert stats.stratified(failures) == pytest.approx(stats.stratified(swapped), rel=1e-12)


@given(STRATA, st.randoms(use_true_random=False))
def test_order_of_strata_and_degenerate_or_empty_strata_change_nothing(strata, rng):
    p = stats.stratified(strata)
    shuffled = list(strata)
    rng.shuffle(shuffled)
    assert stats.stratified(shuffled) == pytest.approx(p, rel=1e-12)
    assert stats.stratified(strata + [(4, 4, 6, 6), (0, 3, 0, 2), (0, 0, 2, 5), (3, 3, 0, 0)]) == pytest.approx(p, rel=1e-12)


def test_every_stratum_degenerate_gives_one():
    assert stats.stratified([(5, 5, 5, 5), (0, 3, 0, 4), (2, 2, 3, 3), (0, 0, 1, 4)]) == 1.0
    assert stats.stratified([]) == 1.0


@given(STRATA, st.data())
def test_one_more_target_pass_with_the_same_margins_never_lowers_p(strata, data):
    at = data.draw(st.integers(0, len(strata) - 1))
    bp, bn, tp, tn = strata[at]
    if bp == 0 or tp == tn:
        return
    moved = strata[:at] + [(bp - 1, bn, tp + 1, tn)] + strata[at + 1:]
    assert stats.stratified(moved) >= stats.stratified(strata) - 1e-12


def test_target_worse_is_the_tail_that_alarms():
    worse, better = [(10, 10, 4, 10)] * 3, [(4, 10, 10, 10)] * 3
    assert stats.stratified(worse) < stats.THRESHOLD < stats.stratified(better)


def test_threshold_is_bonferroni_over_five_classes():
    assert len(stats.FAILS) == 5 and stats.THRESHOLD == pytest.approx(0.01)


SIZES = Counter(name for fx in FIXTURES for mode in fx.modes for name in stats.classify(fx.expect["tool_call"], mode, True, set()))


def test_class_sizes_of_the_core_fixtures():
    assert SIZES == {"answered": 26, "call.made": 14, "call.valid": 14, "text.answer": 12, "stream.spec": 13}


def test_each_class_alarms_in_about_one_percent_when_nothing_changed():
    """1,000 simulated comparisons, samples 10, a pass probability per stratum uniform on (0, 1) and the same for
    both sides. The expected count per class is at most 10 (the test is exact and conservative); the bound of 20
    is more than three standard deviations above that. Seeded, so it cannot flake, and the counts are fixed: 28
    alarms in 28 comparisons. A rule of p < 0.02 gives 62 comparisons with an alarm, p < 0.001 gives 5 alarms."""
    rng = random.Random(9)
    alarms, comparisons = Counter(), 0
    for _ in range(1000):
        any_alarm = False
        for name, size in SIZES.items():
            rows = []
            for p in (rng.random() for _ in range(size)):
                rows.append((sum(rng.random() < p for _ in range(10)), 10, sum(rng.random() < p for _ in range(10)), 10))
            hit = stats.stratified(rows) < stats.THRESHOLD
            alarms[name] += hit
            any_alarm = any_alarm or hit
        comparisons += any_alarm
    assert all(alarms[name] <= 20 for name in SIZES), alarms
    assert comparisons <= 45, comparisons  # 0.05 family-wise would be 50
    assert sum(alarms.values()) >= 15, alarms  # a test that (almost) never alarms would pass the bounds above too


# --- check classes ---

def emitted_check_ids() -> set[str]:
    """Every check id evaluate() can emit: the literals at its call sites, and the stream rules."""
    source = Path(checks.__file__).read_text(encoding="utf-8")
    sites = re.findall(r'(?:(?<!def )\badd\(|Verdict\(fx\.id, [^,]+, )([^,)]+)', source)
    # No id is built another way; `check` is the parameter of add() itself.
    assert set(site for site in sites if not site.startswith('"')) == {'f"stream.{v.rule}"', "check"}
    return {site.strip('"') for site in sites if site.startswith('"')} | {f"stream.{rule}" for rule in sse.RULES}


def test_every_check_is_in_a_class_or_deliberately_in_none():
    emitted = emitted_check_ids()
    in_classes = set().union(*stats.FAILS.values())
    assert in_classes | stats.NO_CLASS == emitted
    assert not in_classes & stats.NO_CLASS
    assert {c for c in emitted if c.startswith("stream.S")} == stats.FAILS["stream.spec"]


def test_the_check_classes_written_out():
    """The tests above derive from FAILS itself; this pins which check fails which class."""
    assert {name: checks for name, checks in stats.FAILS.items() if name != "stream.spec"} == {
        "answered": {"http.rejected", "response.shape", "stream.error_event"},
        "call.made": {"tool.not_called", "tool.required_missing", "tool.markup_in_content"},
        "call.valid": {"tool.unknown_name", "tool.wrong_name", "tool.arguments_not_string", "tool.arguments_invalid_json",
                       "tool.arguments_not_object", "tool.arguments_schema"},
        "text.answer": {"tool.unexpected_call", "content.empty", "content.missing_fact", "tool.markup_in_content"},
    }
    assert stats.NO_CLASS == {"ok", "transport", "stream.shape_differs", "stream.arguments_differ",
                              "stream.arguments_uncompared", "tool.missing_id", "finish_reason.mismatch"} \
        | {f"stream.C{n:03}" for n in range(1, 11)}


def which(name: str) -> tuple[str, str]:
    """A fixture kind and mode whose samples belong to the class."""
    return ("none" if name == "text.answer" else "required"), "stream"


@pytest.mark.parametrize("name, check", [(name, check) for name in stats.FAILS for check in sorted(stats.FAILS[name])])
def test_each_check_of_a_class_fails_it_and_overload_is_not_counted(name, check):
    tool_call, mode = which(name)
    assert stats.classify(tool_call, mode, True, set())[name] is True
    assert stats.classify(tool_call, mode, True, {check})[name] is False
    assert stats.classify(tool_call, mode, None, {check})[name] is None
    assert stats.classify(tool_call, mode, None, set())[name] is None


@pytest.mark.parametrize("check", sorted(stats.NO_CLASS))
def test_a_check_in_no_class_fails_nothing(check):
    for tool_call in ("required", "likely", "none"):
        for mode in ("nonstream", "stream"):
            assert all(stats.classify(tool_call, mode, True, {check}).values())


@pytest.mark.parametrize("name", list(stats.FAILS))
def test_a_class_is_counted_only_when_its_gate_passed(name):
    tool_call, mode = which(name)
    if name != "answered":
        assert stats.classify(tool_call, mode, False, set())[name] is None  # timeout or connection error
        assert stats.classify(tool_call, mode, True, {"http.rejected"})[name] is None
    if name == "call.valid":
        assert stats.classify(tool_call, mode, True, {"tool.not_called", "tool.arguments_schema"})[name] is None


def test_answered_fails_on_timeout_and_is_not_counted_on_overload():
    assert stats.classify("none", "nonstream", False, set())["answered"] is False
    assert stats.classify("none", "nonstream", None, set())["answered"] is None


def test_class_membership():
    assert set(stats.classify("required", "nonstream", True, set())) == {"answered", "call.made", "call.valid"}
    assert set(stats.classify("likely", "stream", True, set())) == {"answered", "call.made", "call.valid", "stream.spec"}
    assert set(stats.classify("none", "nonstream", True, set())) == {"answered", "text.answer"}
    plain = next(fx for fx in FIXTURES if fx.id == "plain-chat")
    assert not plain.tools and plain.expect["tool_call"] == "none"  # a fixture with no tools and no expect.tool_call


# --- sample files and compare, without a server ---

def made_up(seed_base: int, rates: dict, samples: int = 10, seed: int = 0, **changes) -> dict:
    """A sample file: rates[(fixture, mode)] is the probability that a sample's call is made."""
    rng = random.Random(seed)
    results, k = [], 0
    for (fixture, mode), rate in rates.items():
        for _ in range(samples):
            made = rng.random() < rate
            results.append({"fixture": fixture, "mode": mode, "seed": seed_base + k, "answered": True,
                            "verdicts": [] if made else [["tool.not_called", "inconclusive"]],
                            "answer": "a" if made else "b", "finish_reason": "stop"})
            k += 1
    fixtures = sorted({fixture for fixture, _ in rates})
    return {"kind": "samples", "tool_version": endpoint_parity.__version__, "base_url": "x", "model": "m",
            "temperature": 0.7, "seed_base": seed_base, "samples": samples, "started": "",
            "fixtures": {f: "hash-" + f for f in fixtures}, "expect": {f: "required" for f in fixtures},
            "server": {}, "results": results, **changes}


RATES = {(f"f{i}", mode): 1.0 for i in range(4) for mode in ("nonstream", "stream")}


def test_compare_tallies_classes_and_strata():
    result = stats.compare(made_up(0, RATES), made_up(1000, {key: 0.3 for key in RATES}))
    made = result.classes["call.made"]
    assert made.baseline == [80, 80, 0, 0] and made.target[1] == 80 and made.alarm
    assert result.classes["call.valid"].target[1] == made.target[0]  # counted only when the call was made
    assert all(row[2] == 10 for row in made.worth_a_look) and len(made.worth_a_look) >= 4
    assert result.same_answers == {"baseline": [8, 8], "target": [0, 8]}
    assert not any(c.alarm for name, c in result.classes.items() if name != "call.made")


def counted_run(seed_base: int, passes: dict) -> dict:
    """A sample file with exactly passes[(fixture, mode)] calls made of 10 in each stratum."""
    samples = made_up(seed_base, {key: 1.0 for key in passes})
    for result in samples["results"]:
        key = (result["fixture"], result["mode"])
        if passes[key] <= 0:
            result["verdicts"] = [["tool.not_called", "inconclusive"]]
        passes[key] -= 1
    return samples


def test_strata_worth_a_look_go_by_their_own_p_not_the_class_p():
    keys = list(RATES)
    # Every stratum drops a little: the class alarms, but no stratum on its own is below the threshold.
    result = stats.compare(counted_run(0, {key: 10 for key in keys}), counted_run(1000, {key: 8 for key in keys}))
    assert result.classes["call.made"].alarm and result.classes["call.made"].worth_a_look == []
    # One stratum drops a lot and the others improve: that stratum is listed, though the class does not alarm.
    result = stats.compare(counted_run(0, {key: 10 if key == keys[0] else 3 for key in keys}),
                           counted_run(1000, {key: 3 if key == keys[0] else 10 for key in keys}))
    made = result.classes["call.made"]
    assert not made.alarm and [row[:2] for row in made.worth_a_look] == [list(keys[0])]
    # The cutoff itself: 10/10 against 4/10 has p 0.0054 and is listed, 10/10 against 5/10 has p 0.016 and is not.
    result = stats.compare(counted_run(0, {key: 10 for key in keys}),
                           counted_run(1000, {key: {keys[0]: 4, keys[1]: 5}.get(key, 10) for key in keys}))
    assert [row[:2] for row in result.classes["call.made"].worth_a_look] == [list(keys[0])]


def test_a_p_equal_to_the_threshold_does_not_alarm(monkeypatch):
    a, b = counted_run(0, {key: 10 for key in RATES}), counted_run(1000, {key: 7 for key in RATES})
    p = stats.compare(a, b).classes["call.made"].p
    monkeypatch.setattr(stats, "THRESHOLD", p)
    assert not stats.compare(a, b).classes["call.made"].alarm
    monkeypatch.setattr(stats, "THRESHOLD", math.nextafter(p, 1))
    assert stats.compare(a, b).classes["call.made"].alarm


def test_compare_alarms_in_at_most_one_percent_when_nothing_changed():
    """The same, through compare() on made-up files: 3,000 pairs drawn from one call rate per stratum. Only call.made
    can alarm (the other classes always pass), so at most 30 alarms are expected; seeded, there are 20. Alarming at
    p < 0.02 gives 37, a two-sided test 49."""
    rng = random.Random(11)
    alarms = 0
    for k in range(3000):
        rates = {key: rng.random() for key in RATES}
        alarms += stats.compare(made_up(0, rates, seed=2 * k), made_up(1000, rates, seed=2 * k + 1)).alarm
    assert 10 <= alarms <= 30, alarms


def test_a_better_target_does_not_alarm():
    assert not stats.compare(made_up(0, {key: 0.3 for key in RATES}), made_up(1000, RATES)).alarm


@pytest.mark.parametrize("change, reason", [
    ({"kind": "run"}, "not a sample file"),
    ({"tool_version": "0.0.1"}, "tool versions differ"),
    ({"temperature": 0.9}, "temperatures differ"),
    ({"samples": 12}, "samples per stratum differ"),
    ({"fixtures": {"f0": "other", "f1": "hash-f1", "f2": "hash-f2", "f3": "hash-f3"}}, "fixtures differ (missing on one side or changed): f0"),
])
def test_files_that_cannot_be_compared(change, reason):
    with pytest.raises(stats.NotComparable, match=re.escape(reason)):
        stats.compare(made_up(0, RATES), made_up(1000, RATES, **change))


def test_overlapping_seeds_cannot_be_compared():
    with pytest.raises(stats.NotComparable, match="seed ranges overlap"):
        stats.compare(made_up(0, RATES), made_up(79, RATES))
    stats.compare(made_up(0, RATES), made_up(80, RATES))  # 0..79 and 80..159 touch but do not overlap


def overloaded(seed_base: int, count: int, rate: float = 1.0) -> dict:
    samples = made_up(seed_base, {key: rate for key in RATES})
    for result in samples["results"][:count]:
        result["answered"], result["verdicts"] = None, [["transport", "skipped"]]
    return samples


@pytest.mark.parametrize("side", ["baseline", "target"])
def test_too_much_overload_cannot_be_compared(side):
    def pair(count: int) -> tuple[dict, dict]:
        return (overloaded(0, count), made_up(1000, RATES)) if side == "baseline" else (made_up(0, RATES), overloaded(1000, count))
    stats.compare(*pair(4))  # 4 of 80: 5 percent is still compared
    with pytest.raises(stats.NotComparable, match=f"5 of 80 {side} samples in answered were lost to overload") as error:
        stats.compare(*pair(5))
    assert str(error.value).count("lost to overload") == 1  # one reason per side, not one per class


def test_a_stratum_at_the_threshold_is_not_worth_a_look(monkeypatch):
    monkeypatch.setattr(stats, "stratified", lambda rows: stats.THRESHOLD)
    result = stats.compare(made_up(0, RATES), made_up(1000, RATES))
    assert not any(c.alarm or c.worth_a_look for c in result.classes.values())


def test_overload_share_is_of_every_sample_of_the_class():
    """A class gated by another counts few samples; overload is still a share of all of them, here 4 of 80 in
    call.valid, not 4 of the made calls plus 4."""
    target = overloaded(1000, 4, 0.5)
    valid = stats.tally(target)["call.valid"]
    assert stats.class_total(valid)[1] < 60
    stats.compare(made_up(0, {key: 0.5 for key in RATES}), target)


def test_a_malformed_file_is_not_comparable():
    with pytest.raises(stats.NotComparable, match="malformed"):
        stats.compare(made_up(0, RATES), {**made_up(1000, RATES), "results": [{"fixture": "f0"}]})


def ghost(samples: dict) -> None:
    samples["expect"]["ghost"] = "required"
    for result in samples["results"][:10]:
        result["fixture"] = "ghost"


@pytest.mark.parametrize("change", [
    lambda s: s["results"][0].pop("answer"),
    lambda s: s["results"][0].update(answer=["x"]),
    lambda s: s.update(server=["llama"]),
    lambda s: s.update(server="llama"),
    lambda s: s.update(results=[]),
    ghost,  # in expect, not in fixtures
    lambda s: [result.update(seed=s["seed_base"]) for result in s["results"]],  # repeated seeds, no overlap
    lambda s: [result.update(seed=float(result["seed"])) for result in s["results"]],
    lambda s: s["results"][0].update(mode="both"),
    lambda s: s.update(temperature=0),
    lambda s: s.update(temperature=float("nan")),
    lambda s: s.update(samples=99),  # 10 per stratum
    lambda s: s["results"][0].update(answered="yes"),
    lambda s: s.update(temperature=True),
    lambda s: s.update(temperature=float("inf")),
    lambda s: s.update(samples=5),  # 10 per stratum, as in a merged file
    lambda s: s["results"][1].update(seed=s["results"][0]["seed"]),
    lambda s: s["expect"].pop("f0"),
    lambda s: s["results"][0].update(verdicts="x"),
], ids=["no answer", "answer list", "server list", "server string", "no results", "fixture not listed",
        "repeated seeds", "float seeds", "mode both", "temperature 0", "temperature nan", "samples 99", "answered yes",
        "temperature true", "temperature inf", "samples 5", "one repeated seed", "fixture not in expect", "verdicts string"])
def test_a_file_of_the_wrong_shape_on_both_sides_is_not_comparable(change):
    baseline, target = made_up(0, RATES), made_up(1000, RATES)
    change(baseline)
    change(target)
    with pytest.raises(stats.NotComparable, match="the baseline is malformed"):
        stats.compare(baseline, target)


def test_report_names_alarms_strata_and_server_differences():
    a = made_up(0, RATES, server={"server": "llama.cpp", "build_info": "b1"})
    b = made_up(1000, {key: 0.3 for key in RATES}, server={"server": "llama.cpp", "build_info": "b2"})
    report = stats.markdown(stats.compare(a, b), "a.json", "b.json")
    assert re.search(r"\| call\.made \| 80/80 \| 100% \| \d+/80 \| \d+% \| 0, 0 \| [^|]+ \| \*\*yes\*\* \|", report)
    assert "## Strata worth a look" in report and "not corrected for the number of strata" in report
    assert "| build_info | b1 | b2 |" in report and "these are the differences this tool can see" in report
    assert report.rstrip().endswith(stats.CLOSING)
    assert "## Server" not in stats.markdown(stats.compare(made_up(0, RATES), made_up(1000, RATES)), "a", "b")


def test_report_shows_another_model_and_endpoint():
    target = made_up(1000, {key: 0.3 for key in RATES}, model="other-model", base_url="http://elsewhere/v1")
    report = stats.markdown(stats.compare(made_up(0, RATES), target), "a.json", "b.json")
    assert "| model | m | other-model |" in report and "| base_url | x | http://elsewhere/v1 |" in report


def test_compare_writes_no_user_name_or_password_from_a_sample_file(tmp_path, capsys):
    """Files written before the base URL was cleaned can hold one."""
    for name, seed_base, host in (("a", 0, "a"), ("b", 1000, "b")):
        (tmp_path / f"{name}.json").write_text(json.dumps(made_up(seed_base, RATES, base_url=f"http://user:hunter2@{host}/v1")))
    assert main(["compare", str(tmp_path / "a.json"), str(tmp_path / "b.json"), "--out", str(tmp_path / "cmp")]) == 0
    report = (tmp_path / "cmp" / "compare.md").read_text()
    assert "| base_url | http://a/v1 | http://b/v1 |" in report
    assert not any("hunter2" in text for text in (report, (tmp_path / "cmp" / "compare.json").read_text(), capsys.readouterr().out))


def test_strata_without_an_answer_are_not_counted_as_the_same_answer():
    samples = made_up(0, RATES)
    for result in samples["results"][:10]:
        result["answered"], result["answer"] = False, None
    assert stats.same_answers(samples) == [7, 8]


# --- sampling against the bug zoo ---

def test_fixture_body_keeps_todays_defaults():
    body = FIXTURES[0].body("m", stream=False)
    assert body["temperature"] == 0 and body["seed"] == 0
    assert FIXTURES[0].body("m", stream=True, temperature=0.7, seed=5)["seed"] == 5
    assert FIXTURES[0].body("m", stream=True, temperature=0.7, seed=5)["temperature"] == 0.7


def test_fixture_hash_covers_what_is_sent_and_expected_only():
    fx = next(f for f in FIXTURES if f.id == "tool-required")
    assert runner.digest(fx) == runner.digest(replace(fx, description="other words"))
    for change in ({"max_tokens": 5}, {"modes": ("stream",)}, {"expect": {**fx.expect, "tool_call": "likely"}},
                   {"tool_choice": "auto"}, {"messages": fx.messages[:0]}, {"tools": []}):
        assert runner.digest(replace(fx, **change)) != runner.digest(fx), change


def test_sample_sends_every_request_with_a_seed_of_its_own_in_a_shuffled_order():
    fixtures = [fx for fx in FIXTURES if fx.id in ("plain-chat", "tool-required")] + [replace(FIXTURES[0], id="silent", modes=())]
    with zoo.running(CLEAN) as url:
        samples = runner.sample(fixtures, url, "zoo", 5, 0.7, 4242, concurrency=4)
    seeds = [r["seed"] for r in samples["results"]]
    assert sorted(seeds) == list(range(4242, 4242 + 20))
    assert seeds != sorted(seeds)
    plan = [(fx.id, mode, 4242 + k) for k, (fx, mode) in enumerate((fx, mode) for fx in fixtures[:2] for mode in fx.modes for _ in range(5))]
    random.Random(4242).shuffle(plan)
    assert [(r["fixture"], r["mode"], r["seed"]) for r in samples["results"]] == plan
    assert set(samples["fixtures"]) == set(samples["expect"]) == {"plain-chat", "tool-required"}  # no request, no entry
    assert samples["kind"] == "samples" and samples["temperature"] == 0.7 and samples["server"] == {}
    assert all(set(r) == {"fixture", "mode", "seed", "answered", "verdicts", "answer", "finish_reason"} for r in samples["results"])
    assert all(r["answered"] is True and r["verdicts"] == [] and len(r["answer"]) == 16 for r in samples["results"])


def test_each_mode_is_evaluated_on_its_own():
    with zoo.running(CLEAN, "markup-in-content", 0.5) as url:
        samples = runner.sample([fx for fx in FIXTURES if fx.id == "tool-required"], url, "zoo", 20, 0.7, 0)
    paired = {"stream.shape_differs", "stream.arguments_differ", "stream.arguments_uncompared"}
    assert not any(check in paired for r in samples["results"] for check, _ in r["verdicts"])


def test_the_seed_reaches_the_server_and_decides_the_fault():
    with zoo.running(CLEAN, "no-done", 0.5) as url:
        samples = runner.sample([fx for fx in FIXTURES if fx.id == "tool-required"], url, "zoo", 30, 0.7, 700)
    stream = [r for r in samples["results"] if r["mode"] == "stream"]
    assert all((["stream.S002", "fail"] in r["verdicts"]) == zoo.applies(0.5, r["seed"]) for r in stream)
    assert 5 < sum(zoo.applies(0.5, r["seed"]) for r in stream) < 25


def answer_of(status, raw=None, error=None):
    def handler(request):
        if error:
            raise error
        return httpx.Response(status, content=raw or b'{"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}')
    return handler


def mock_client(monkeypatch, handler) -> None:
    real = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient", lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs))


@pytest.mark.parametrize("handler, answered, verdicts, tally", [
    (answer_of(200), True, [], [1, 1, 0, 0]),
    (answer_of(500), True, [["http.rejected", "fail"]], [0, 1, 0, 0]),
    (answer_of(404), True, [["http.rejected", "fail"]], [0, 1, 0, 0]),
    (answer_of(429), None, [["transport", "skipped"]], [0, 0, 1, 1]),
    (answer_of(503), None, [["transport", "skipped"]], [0, 0, 1, 1]),
    (answer_of(0, error=httpx.ConnectError("refused")), False, [["transport", "skipped"]], [0, 1, 0, 0]),
    (answer_of(0, error=httpx.ReadTimeout("slow")), False, [["transport", "skipped"]], [0, 1, 0, 0]),
    # answered, and fails the answered class as response.shape
    (answer_of(200, b"<html>hi</html>"), True, [["response.shape", "fail"]], [0, 1, 0, 0]),
])
def test_answered_tells_overload_from_no_answer(monkeypatch, handler, answered, verdicts, tally):
    monkeypatch.setattr(runner, "RETRIES", 1)
    mock_client(monkeypatch, handler)
    plain = replace(next(fx for fx in FIXTURES if fx.id == "plain-chat"), modes=("nonstream",))
    samples = runner.sample([plain], "http://x/v1", "m", 1, 0.7, 0)
    assert {r["answered"] for r in samples["results"]} == {answered}
    assert [r["verdicts"] for r in samples["results"]] == [verdicts]
    assert stats.class_total(stats.tally(samples)["answered"]) == tally
    if answered is not True:
        assert all(r["answer"] is None and r["finish_reason"] is None for r in samples["results"])


ROLE_ONLY = 'data: {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"role": "assistant"}}]}\n\n'


@pytest.mark.parametrize("raw, answered", [
    ("", False), ("<html>hi</html>", False), ("data: [DONE]\n\n", False), ("data: <html>\n\ndata: [1]\n\n", False),
    (ROLE_ONLY, True),  # cut after the role chunk: answered, and the empty answer fails text.answer
    ("data: <html>\n\n" + ROLE_ONLY, True),  # any data event decides, not only the first
])
def test_a_streamed_200_without_a_chunk_is_not_answered(monkeypatch, raw, answered):
    mock_client(monkeypatch, lambda request: httpx.Response(200, content=raw.encode()))
    plain = replace(next(fx for fx in FIXTURES if fx.id == "plain-chat"), modes=("stream",))
    samples = runner.sample([plain], "http://x/v1", "m", 2, 0.7, 0)
    assert [r["answered"] for r in samples["results"]] == [answered] * 2
    tallies = stats.tally(samples)
    assert stats.class_total(tallies["answered"])[:2] == ([2, 2] if answered else [0, 2])
    assert stats.class_total(tallies["text.answer"])[:2] == ([0, 2] if answered else [0, 0])
    assert all((r["answer"] is None) is (not answered) for r in samples["results"])


@pytest.mark.parametrize("status", [404, 500])
def test_a_streamed_rejection_without_a_chunk_is_answered(monkeypatch, status):
    """answered is false only for a timeout, a network error or a streamed 200 without a chunk."""
    mock_client(monkeypatch, lambda request: httpx.Response(status, content=b""))
    plain = replace(next(fx for fx in FIXTURES if fx.id == "plain-chat"), modes=("stream",))
    results = runner.sample([plain], "http://x/v1", "m", 2, 0.7, 0)["results"]
    assert [(r["answered"], r["verdicts"]) for r in results] == [(True, [["http.rejected", "fail"]])] * 2


def chat_handler(seen: list):
    """Records every request; answers the chat route, 404 to the rest."""
    def handler(request):
        seen.append(request)
        if request.url.path.endswith("/chat/completions"):
            return answer_of(200)(request)
        return httpx.Response(404)
    return handler


def test_sample_sends_its_temperature_and_each_seed(monkeypatch, tmp_path):
    seen = []
    mock_client(monkeypatch, chat_handler(seen))
    out = tmp_path / "s.json"
    assert main(["sample", "--base-url", "http://x/v1", "--model", "m", "--out", str(out), "--only", "plain-chat",
                 "--samples", "3", "--temperature", "0.7", "--seed-base", "40"]) == 0
    bodies = [json.loads(r.content) for r in seen if r.url.path.endswith("/chat/completions")]
    assert {body["temperature"] for body in bodies} == {0.7} and sorted(body["stream"] for body in bodies) == [False] * 3 + [True] * 3
    results = json.loads(out.read_text())["results"]
    assert sorted((body["seed"], body["stream"]) for body in bodies) == sorted((r["seed"], r["mode"] == "stream") for r in results)


def test_sample_sends_the_api_key_with_every_request(monkeypatch, tmp_path):
    seen = []
    mock_client(monkeypatch, chat_handler(seen))
    monkeypatch.setenv("PARITY_API_KEY", "k")
    assert main(["sample", "--base-url", "http://x/v1", "--model", "m", "--out", str(tmp_path / "s.json"),
                 "--only", "plain-chat", "--samples", "1"]) == 0
    assert any(not r.url.path.endswith("/chat/completions") for r in seen)  # the server probes too
    assert seen and all(r.headers.get("Authorization") == "Bearer k" for r in seen)


def test_sample_sends_the_user_name_and_password_of_the_base_url(monkeypatch, tmp_path):
    seen = []
    mock_client(monkeypatch, chat_handler(seen))
    out = tmp_path / "s.json"
    assert main(["sample", "--base-url", "http://user:hunter2@x/v1", "--model", "m", "--out", str(out),
                 "--only", "plain-chat", "--samples", "1"]) == 0
    assert any(r.url.path.endswith("/chat/completions") for r in seen)
    assert all(r.headers.get("Authorization") == "Basic " + base64.b64encode(b"user:hunter2").decode() for r in seen)
    assert json.loads(out.read_text())["base_url"] == "http://x/v1"


def test_answer_hash_covers_the_name_and_arguments_of_each_call():
    fx = next(f for f in FIXTURES if f.id == "tool-required")

    def answer(mode: str, name: str, arguments: str) -> str | None:
        call = {"id": "c", "type": "function", "function": {"name": name, "arguments": arguments}}
        if mode == "nonstream":
            raw = json.dumps({"choices": [{"message": {"content": None, "tool_calls": [call]}, "finish_reason": "tool_calls"}]})
        else:
            chunk = {"object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [{"index": 0, **call}]},
                                  "finish_reason": "tool_calls"}]}
            raw = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
        return runner._answer(fx, checks.Attempt(fx.id, mode, 200, raw))[0]

    for mode in ("nonstream", "stream"):
        hashes = {answer(mode, *call) for call in (("get_weather", '{"city": "Berlin"}'), ("get_weather", '{"city": "Paris"}'),
                                                   ("get_time", '{"city": "Berlin"}'))}
        assert len(hashes) == 3 and None not in hashes, mode


@pytest.mark.parametrize("model_path", ["/Users/someone/models/qwen.gguf", "C:\\Users\\someone\\models\\qwen.gguf"])
def test_server_block_keeps_only_the_base_name_of_the_model_file(model_path):
    props = {"build_info": "b7000-abc", "model_path": model_path, "total_slots": 4,
             "default_generation_settings": {"n_ctx": 16384}, "chat_template": "{{ messages }}"}

    def handler(request):
        if request.url.path == "/props":
            return httpx.Response(200, json=props)
        return httpx.Response(404)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await runner._server(client, "http://x/v1")

    block = asyncio.run(go())
    assert block == {"server": "llama.cpp", "build_info": "b7000-abc", "model_file": "qwen.gguf", "total_slots": 4,
                     "n_ctx": 16384, "chat_template_sha256": runner.hashlib.sha256(b"{{ messages }}").hexdigest()}
    assert "someone" not in json.dumps(block)


def test_server_block_for_ollama_and_for_anything_else():
    async def go(handler):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await runner._server(client, "http://x/v1")

    ollama = lambda r: httpx.Response(200, json={"version": "0.40.19"}) if r.url.path == "/api/version" else httpx.Response(404)
    assert asyncio.run(go(ollama)) == {"server": "ollama", "version": "0.40.19"}
    assert asyncio.run(go(lambda r: httpx.Response(200, content=b"not json"))) == {}


# --- the command line, end to end against the zoo ---

def sample_cli(tmp_path, name: str, seed_base: int, fault=None, rate=1.0, *extra) -> tuple[int, Path]:
    out = tmp_path / f"{name}.json"
    with zoo.running(CLEAN, fault, rate) as url:
        code = main(["sample", "--base-url", url, "--model", "zoo", "--out", str(out), "--seed-base", str(seed_base),
                     "--concurrency", "8", *extra])
    return code, out


def test_a_tool_call_returned_as_text_alarms_call_made_only(tmp_path, capsys):
    assert sample_cli(tmp_path, "clean", 1000)[0] == 0
    assert sample_cli(tmp_path, "faulty", 5000, "markup-in-content", 0.4)[0] == 0
    out = capsys.readouterr().out
    assert "seed base 5000" in out and re.search(r"call\.made: \d+/140 passed", out)
    assert main(["compare", str(tmp_path / "clean.json"), str(tmp_path / "faulty.json"), "--out", str(tmp_path / "cmp")]) == 1
    result = json.loads((tmp_path / "cmp" / "compare.json").read_text())
    assert [name for name, c in result["classes"].items() if c["alarm"]] == ["call.made"]
    assert "| call.made |" in (tmp_path / "cmp" / "compare.md").read_text()


def test_the_same_fault_rate_on_both_sides_does_not_alarm(tmp_path):
    sample_cli(tmp_path, "a", 1000, "markup-in-content", 0.4)
    sample_cli(tmp_path, "b", 9000, "markup-in-content", 0.4)
    assert main(["compare", str(tmp_path / "a.json"), str(tmp_path / "b.json")]) == 0


@pytest.fixture
def small(tmp_path):
    """A quick baseline: two fixtures, three samples."""
    return sample_cli(tmp_path, "base", 0, None, 1.0, "--only", "tool-required", "--only", "plain-chat", "--samples", "3")[1]


def test_compare_refuses_overlapping_seeds(tmp_path, small, capsys):
    _, other = sample_cli(tmp_path, "other", 5, None, 1.0, "--only", "tool-required", "--only", "plain-chat", "--samples", "3")
    assert main(["compare", str(small), str(other)]) == 2
    assert "seed ranges overlap" in capsys.readouterr().err


def test_compare_refuses_a_changed_fixture(tmp_path, small, capsys):
    changed = tmp_path / "fixtures"
    changed.mkdir()
    for fx in ("tool-required", "plain-chat"):
        text = (CORE / f"{fx}.yaml").read_text(encoding="utf-8")
        (changed / f"{fx}.yaml").write_text(text + ("max_tokens: 512\n" if fx == "plain-chat" else ""), encoding="utf-8")
    _, other = sample_cli(tmp_path, "other", 500, None, 1.0, "--fixtures", str(changed), "--samples", "3")
    assert main(["compare", str(small), str(other)]) == 2
    err = capsys.readouterr().err
    assert "fixtures differ" in err and "plain-chat" in err and "tool-required" not in err


def test_compare_refuses_another_temperature(tmp_path, small, capsys):
    _, other = sample_cli(tmp_path, "other", 500, None, 1.0, "--only", "tool-required", "--only", "plain-chat",
                          "--samples", "3", "--temperature", "0.8")
    assert main(["compare", str(small), str(other)]) == 2
    assert "temperatures differ" in capsys.readouterr().err


def test_compare_refuses_another_tool_version(tmp_path, small, capsys):
    other = tmp_path / "other.json"
    other.write_text(json.dumps({**json.loads(small.read_text()), "tool_version": "0.0.9", "seed_base": 500,
                                 "results": [{**r, "seed": r["seed"] + 500} for r in json.loads(small.read_text())["results"]]}))
    assert main(["compare", str(small), str(other)]) == 2
    assert "tool versions differ" in capsys.readouterr().err


def test_compare_exits_2_on_a_file_it_cannot_read(tmp_path, small, capsys):
    assert main(["compare", str(small), str(tmp_path / "missing.json")]) == 2
    (tmp_path / "bad.json").write_text("{")
    assert main(["compare", str(small), str(tmp_path / "bad.json")]) == 2


def test_sample_refuses_temperature_zero_and_no_samples(tmp_path, capsys):
    # Port 9 refuses at once, so a guard that let the run start would fail here quickly, not hang.
    base = ["sample", "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--out", str(tmp_path / "x.json"), "--only", "plain-chat"]
    assert main(base + ["--temperature", "0", "--samples", "1"]) == 2
    assert "near copies" in capsys.readouterr().err
    assert main(base + ["--samples", "0"]) == 2
    assert "--samples must be at least 1" in capsys.readouterr().err
    for temperature in ("inf", "nan"):
        assert main(base + ["--temperature", temperature]) == 2
        assert "finite number above 0" in capsys.readouterr().err
    assert not (tmp_path / "x.json").exists()


@pytest.mark.parametrize("where", ["a directory", "under a file", "a fifo", "a link to a fifo", "a device"])
def test_sample_checks_out_before_it_sends_a_request(tmp_path, capsys, monkeypatch, where):
    (tmp_path / "file").write_text("")
    os.mkfifo(tmp_path / "fifo")  # opening it to write would block until a reader comes, and a reader would see it end early
    (tmp_path / "link").symlink_to(tmp_path / "fifo")
    out = {"a directory": tmp_path, "under a file": tmp_path / "file" / "s.json", "a fifo": tmp_path / "fifo",
           "a link to a fifo": tmp_path / "link", "a device": Path(os.devnull)}[where]
    monkeypatch.setattr(cli, "sample", lambda *args, **kwargs: pytest.fail("a request was sent"))
    assert main(["sample", "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--out", str(out), "--only", "plain-chat"]) == 2
    assert "cannot write --out" in capsys.readouterr().err
    assert (tmp_path / "fifo").is_fifo()


def out_case(tmp_path, case: str) -> Path:
    if case == "an existing file":
        (tmp_path / "s.json").write_text("PRECIOUS")
    elif case == "a dangling link":
        (tmp_path / "s.json").symlink_to(tmp_path / "elsewhere.json")
    return tmp_path / "new1" / "new2" / "s.json" if case == "new directories" else tmp_path / "s.json"


@pytest.mark.parametrize("case", ["an existing file", "new directories", "a dangling link"])
def test_a_sample_run_that_exits_2_leaves_out_as_it_was(tmp_path, capsys, monkeypatch, case):
    out = out_case(tmp_path, case)
    before = sorted(tmp_path.rglob("*"))
    monkeypatch.setattr(cli, "sample", lambda *args, **kwargs: {"results": []})  # no request got an answer
    assert main(["sample", "--base-url", "http://x/v1", "--model", "m", "--out", str(out), "--only", "plain-chat"]) == 2
    assert sorted(tmp_path.rglob("*")) == before
    assert case != "an existing file" or out.read_text() == "PRECIOUS"


@pytest.mark.parametrize("case", ["new directories", "a dangling link"])
def test_sample_writes_out_in_new_directories_and_through_a_link(tmp_path, capsys, monkeypatch, case):
    out = out_case(tmp_path, case)
    monkeypatch.setattr(cli, "sample", lambda *args, **kwargs: made_up(0, RATES))
    assert main(["sample", "--base-url", "http://x/v1", "--model", "m", "--out", str(out), "--only", "plain-chat"]) == 0
    assert json.loads(Path(os.path.realpath(out)).read_text())["kind"] == "samples"
    assert out.is_symlink() is (case == "a dangling link")


def test_a_sample_run_whose_last_write_fails_leaves_no_new_directories(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "sample", lambda *args, **kwargs: made_up(0, RATES))
    monkeypatch.setattr(Path, "write_text", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full")))
    assert main(["sample", "--base-url", "http://x/v1", "--model", "m", "--out", str(tmp_path / "new1" / "s.json"),
                 "--only", "plain-chat"]) == 2
    assert "disk full" in capsys.readouterr().err and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("out", ["new1/../s.json", "new1/new2/../../s.json", "new1/new2/../s.json"])
def test_a_sample_run_that_exits_2_removes_new_directories_named_with_dots(tmp_path, capsys, monkeypatch, out):
    monkeypatch.setattr(cli, "sample", lambda *args, **kwargs: {"results": []})
    assert main(["sample", "--base-url", "http://x/v1", "--model", "m", "--out", str(tmp_path / out), "--only", "plain-chat"]) == 2
    assert list(tmp_path.iterdir()) == []


def test_compare_exits_2_when_it_cannot_write_out(tmp_path, capsys):
    for name, seed_base in (("a", 0), ("b", 1000)):
        (tmp_path / f"{name}.json").write_text(json.dumps(made_up(seed_base, RATES)))
    (tmp_path / "file").write_text("")
    assert main(["compare", str(tmp_path / "a.json"), str(tmp_path / "b.json"), "--out", str(tmp_path / "file")]) == 2
    assert "cannot write --out" in capsys.readouterr().err


def test_compare_exits_2_not_1_on_a_malformed_file(tmp_path, capsys):
    (tmp_path / "a.json").write_text(json.dumps(made_up(0, RATES)))
    target = made_up(1000, RATES)
    del target["results"][0]["answer"]
    (tmp_path / "b.json").write_text(json.dumps(target))
    assert main(["compare", str(tmp_path / "a.json"), str(tmp_path / "b.json")]) == 2
    assert "the target is malformed" in capsys.readouterr().err


def test_no_user_name_or_password_from_the_base_url_is_written(tmp_path, capsys):
    with zoo.running(CLEAN) as url:
        secret = url.replace("http://", "http://user:hunter2@")
        assert main(["sample", "--base-url", secret, "--model", "zoo", "--out", str(tmp_path / "s.json"), "--only", "plain-chat",
                     "--samples", "1"]) == 0
        assert main(["check", "--base-url", secret, "--model", "zoo", "--only", "plain-chat", "--out", str(tmp_path / "check")]) == 0
    written = [(tmp_path / name).read_text() for name in ("s.json", "check/run.json", "check/report.md")]
    assert not any("hunter2" in text for text in written + [capsys.readouterr().out])
    assert json.loads(written[0])["base_url"] == json.loads(written[1])["base_url"] == url and f"`{url}`" in written[2]


@pytest.mark.parametrize("url, public", [
    ("https://u:p@ss@host:8/v1?x=1", "https://host:8/v1?x=1"), ("not a url", "not a url"),
    ("//u:p@h/v1", "//h/v1"), ("u:p@localhost:8080/v1", "localhost:8080/v1"), ("HTTP://u:p@[::1]:8/v1", "HTTP://[::1]:8/v1"),
    ("http://u:p%40x@h", "http://h"), ("http://h?x=a@b", "http://h?x=a@b"), ("http://h#x@y", "http://h#x@y"),
    ("http://h/v1/x@y", "http://h/v1/x@y"),  # an @ after the authority is not a user name
])
def test_public_url_drops_only_the_user_name_and_password(url, public):
    assert stats.public_url(url) == public


@pytest.mark.parametrize("command", ["check", "sample"])
@pytest.mark.parametrize("url", ["//user:hunter2@127.0.0.1:9/v1", " http://user:hunter2@127.0.0.1:9/v1",
                                 "http://user:hunter2/x@127.0.0.1:9/v1", "ftp://user:hunter2@127.0.0.1:9/v1",
                                 "http://user:hunter2@/v1"])
def test_a_base_url_httpx_cannot_use_is_refused_before_anything_is_written(tmp_path, capsys, command, url):
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as exit_:
        main([command, "--base-url", url, "--model", "m", "--out", str(out), "--only", "plain-chat"])
    assert exit_.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert "--base-url must be an http or https URL" in captured.err and "hunter2" not in captured.out + captured.err


def test_sample_exits_2_when_every_request_is_rejected(tmp_path, capsys):
    with zoo.running(tmp_path) as url:  # an empty directory: 404 for everything
        assert main(["sample", "--base-url", url, "--model", "zoo", "--out", str(tmp_path / "x.json"), "--samples", "1"]) == 2
    assert "no request got an accepted answer" in capsys.readouterr().err and not (tmp_path / "x.json").exists()


def test_sample_draws_and_records_a_seed_base(tmp_path, capsys, monkeypatch):
    drawn = []
    monkeypatch.setattr(cli, "random", type("R", (), {"randrange": staticmethod(lambda n: drawn.append(n) or 123457)}))
    out = tmp_path / "x.json"
    with zoo.running(CLEAN) as url:
        assert main(["sample", "--base-url", url, "--model", "zoo", "--out", str(out), "--only", "plain-chat", "--samples", "1"]) == 0
    assert drawn == [2**30] and json.loads(out.read_text())["seed_base"] == 123457
    assert "seed base 123457" in capsys.readouterr().out


# --- the zoo's fault rate ---

def test_fault_rate_zero_applies_nothing_and_one_everything():
    assert not any(zoo.applies(0, seed) for seed in range(200))
    assert all(zoo.applies(1, seed) for seed in range(10000))  # reaches seeds whose draw is above 0.995, such as 468
    with zoo.running(CLEAN, "no-done", 0) as url:
        assert not [v for v in asyncio.run(runner.run(FIXTURES, url, "zoo")) if v.outcome != "pass"]
    with zoo.running(CLEAN, "no-done", 1) as url:
        verdicts = asyncio.run(runner.run(FIXTURES, url, "zoo"))
    assert {v.check for v in verdicts if v.outcome != "pass"} == {"stream.S002"}
    assert sum(v.check == "stream.S002" for v in verdicts) == len(FIXTURES)


def test_fault_rate_half_is_reproducible_and_hits_about_half():
    hits = [zoo.applies(0.5, seed) for seed in range(200)]
    assert hits == [zoo.applies(0.5, seed) for seed in range(200)]
    assert 80 <= sum(hits) <= 120
    assert zoo.applies(0.5, None) == zoo.applies(0.5, 0)  # no seed in the request counts as seed 0


def test_fault_rate_outside_zero_to_one_is_refused():
    with pytest.raises(SystemExit) as exit_info:
        main(["zoo", "--transcripts", str(CLEAN), "--fault-rate", "1.5"])
    assert exit_info.value.code == 2
    with pytest.raises(ValueError):
        zoo.make_server(CLEAN, "no-done", fault_rate=-0.1)


def test_fault_rate_help_says_the_decision_is_per_seed(capsys):
    with pytest.raises(SystemExit):
        main(["zoo", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "decided per seed" in text and "seed 0" in text


def test_the_zoo_command_passes_its_fault_rate(monkeypatch):
    made, real = [], zoo.make_server
    monkeypatch.setattr(zoo, "make_server", lambda *args: made.append(real(*args)) or made[-1])
    thread = threading.Thread(target=main, args=(["zoo", "--transcripts", str(CLEAN), "--fault", "no-done",
                                                  "--fault-rate", "0.5", "--port", "0"],), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not made:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    try:
        url = f"http://127.0.0.1:{made[0].server_address[1]}/v1"
        samples = runner.sample([fx for fx in FIXTURES if fx.id == "tool-required"], url, "zoo", 30, 0.7, 700)
    finally:
        made[0].shutdown()
        thread.join(10)
        made[0].server_close()
    stream = [r for r in samples["results"] if r["mode"] == "stream"]
    assert all((["stream.S002", "fail"] in r["verdicts"]) == zoo.applies(0.5, r["seed"]) for r in stream)
    assert 5 < sum(zoo.applies(0.5, r["seed"]) for r in stream) < 25


def test_zoo_answers_400_to_a_body_that_is_not_an_object():
    with zoo.running(CLEAN) as url:
        for fixture in ("no-such-fixture", "plain-chat"):
            for body in (b"[1]", b'"s"', b"null"):
                response = httpx.post(url + "/chat/completions", content=body, headers={"X-Parity-Fixture": fixture})
                assert response.status_code == 400, (fixture, body)


# --- tools/aa_rate.py ---

def test_summary_counts_pairs_and_degenerate_strata(tmp_path):
    aa = tool("aa_rate")
    rates = {("f0", "stream"): 1.0, ("f1", "stream"): 0.5, ("f2", "nonstream"): 0.0}
    runs = [made_up(100000 * (k + 1), rates, seed=k) for k in range(3)]
    summary = aa.summarise(runs, shuffles=200)
    assert summary["pairs"] == 6 and summary["run_0_as_baseline"]["pairs"] == summary["run_0_as_target"]["pairs"] == 2
    assert sorted((pair["baseline"], pair["target"]) for pair in summary["pair_results"]) == list(permutations(range(3), 2))
    assert summary["not_comparable_pairs"] == 0 and summary["alarming_pairs"] == 0
    made = summary["classes"]["call.made"]
    assert (made["strata"], made["degenerate"]) == (3, 2)  # f0 always passes, f2 never does
    assert summary["classes"]["answered"]["degenerate"] == 3
    assert [run["requests"] for run in summary["runs"]] == [30, 30, 30]


def test_homogeneity_finds_drift_between_runs():
    aa = tool("aa_rate")
    rates = [{(f"f{i}", "stream"): 0.2 if k % 2 else 0.8 for i in range(5)} for k in range(6)]
    runs = [made_up(100000 * (k + 1), rates[k], seed=k) for k in range(6)]
    assert aa.summarise(runs, shuffles=500)["classes"]["call.made"]["homogeneity"]["p"] < 0.01


def test_homogeneity_without_drift_gives_p_spread_over_zero_to_one():
    aa = tool("aa_rate")
    ps = []
    for seed in range(20):
        runs = [made_up(100000 * (k + 1), {(f"f{i}", "stream"): 0.5 for i in range(5)}, seed=100 * seed + k) for k in range(6)]
        ps.append(aa.summarise(runs, shuffles=200)["classes"]["call.made"]["homogeneity"]["p"])
    # Under no drift p is about uniform: about 10 of 20 below 0.5, about 1 below 0.05. Seeded, so it cannot flake.
    assert 5 <= sum(p < 0.5 for p in ps) <= 15 and sum(p < 0.05 for p in ps) <= 3, ps


def test_summary_counts_alarming_pairs_per_class_and_with_run_0_as_baseline():
    aa = tool("aa_rate")
    degraded = made_up(300000, {key: 0.3 for key in RATES}, seed=2)
    for result in degraded["results"]:
        if not result["verdicts"]:  # every call that was made breaks its schema
            result["verdicts"] = [["tool.arguments_schema", "inconclusive"]]
    runs = [made_up(100000, RATES), made_up(200000, RATES, seed=1), degraded]
    summary = aa.summarise(runs, shuffles=20)
    # One-sided: the degraded run alarms as target (0 and 1 against 2), not as baseline.
    assert summary["alarming_pairs"] == 2 and summary["run_0_as_baseline"] == {"pairs": 2, "alarming": 1}
    assert summary["run_0_as_target"] == {"pairs": 2, "alarming": 0}
    assert {name: c["alarming_pairs"] for name, c in summary["classes"].items()} == \
        {"answered": 0, "call.made": 2, "call.valid": 2, "text.answer": 0, "stream.spec": 0}
    summary = aa.summarise([degraded, *runs[:2]], shuffles=20)
    assert summary["run_0_as_baseline"] == {"pairs": 2, "alarming": 0} and summary["run_0_as_target"] == {"pairs": 2, "alarming": 2}


def exact_homogeneity_p(aa, tables) -> float:
    """The share of every way to deal each stratum's passes out to its samples that reaches the observed statistic."""
    observed, sums = sum(aa.chi_square(table) for table in tables), []
    for table in tables:
        runs = [run for run, (_, n) in enumerate(table) for _ in range(n)]
        sums.append([aa.chi_square([[sum(runs[i] == run for i in chosen), n] for run, (_, n) in enumerate(table)])
                     for chosen in combinations(range(len(runs)), sum(p for p, _ in table))])
    return sum(sum(deal) >= observed - 1e-9 for deal in product(*sums)) / prod(len(s) for s in sums)


def test_homogeneity_counts_ties_as_reaching_the_statistic():
    """Few samples make many shuffles tie with the observed statistic; dropping the ties gives about 0.14 here."""
    aa = tool("aa_rate")
    tables = [[[2, 3], [0, 3], [1, 2]], [[1, 2], [2, 2]]]
    exact = exact_homogeneity_p(aa, tables)
    assert exact == pytest.approx(0.3571, abs=1e-3)
    assert aa.homogeneity(tables, 20000, random.Random(1))["p"] == pytest.approx(exact, abs=0.01)


def test_homogeneity_p_is_never_zero():
    aa = tool("aa_rate")
    tables = [[[10, 10], [0, 10]]] * 3  # no shuffle reaches this
    assert aa.homogeneity(tables, 200, random.Random(0))["p"] == pytest.approx(1 / 201)


def test_chi_square_is_pearsons():
    aa = tool("aa_rate")
    # share 10/24: (3 - 4.17)^2 / 2.43 + (7 - 4.17)^2 / 2.43 + (0 - 1.67)^2 / 0.97, pass and fail cells together
    assert aa.chi_square([[3, 10], [7, 10], [0, 4]]) == pytest.approx(6.72, abs=0.005)


def test_homogeneity_shuffle_keeps_each_runs_sample_count():
    aa = tool("aa_rate")
    tables = [[[3, 10], [7, 10], [0, 4]], [[5, 5], [5, 5]], [[0, 0], [2, 6]]]
    assert aa.chi_square(tables[1]) is None and aa.chi_square(tables[2]) is None  # every sample passed; one run only
    exact = aa.homogeneity(tables, 0, random.Random(0))
    assert exact["strata_used"] == 1 and exact["statistic"] == pytest.approx(aa.chi_square(tables[0]), abs=1e-3)
    original = aa.chi_square
    seen = []
    aa.chi_square = lambda table: seen.append(table) or original(table)
    try:
        aa.homogeneity(tables + [[[9, 10], [9, 10], [0, 1]]], 20, random.Random(0))  # nearly full: a bad deal shows
    finally:
        aa.chi_square = original
    passes = {(10, 10, 4): 10, (5, 5): 10, (0, 6): 2, (10, 10, 1): 18}  # each stratum's pass total, which a shuffle deals out again
    assert all(sum(p for p, _ in table) == passes[tuple(n for _, n in table)] for table in seen)
    assert all(p <= n for table in seen for p, n in table)


def test_summarise_only_reads_run_files(tmp_path, capsys):
    aa = tool("aa_rate")
    for k in range(3):
        run = made_up(100000 * (k + 1), RATES, seed=k)
        (tmp_path / f"run-{k}.json").write_text(json.dumps({**run, "seconds": 1.5}))
    summary = aa.main(["--summarise-only", str(tmp_path)])
    assert json.loads((tmp_path / "summary.json").read_text()) == summary
    assert summary["runs"][0] == {"run": 0, "requests": 80, "seconds": 1.5}


def test_load_runs_goes_by_run_number(tmp_path):
    aa = tool("aa_rate")
    for k in range(12):
        (tmp_path / f"run-{k}.json").write_text(json.dumps({"seed_base": k}))
    assert [run["seed_base"] for run in aa.load_runs(tmp_path)] == list(range(12))  # not 0, 1, 10, 11, 2, ...


@pytest.mark.parametrize("health, models, answer", [(200, 404, True), (503, 200, False), (404, 200, True), (404, 404, False),
                                                    (500, 200, False)])
def test_ready_goes_by_health_and_asks_models_only_without_it(monkeypatch, health, models, answer):
    """llama-server answers /v1/models with 200 while /health still says 503 during the model load."""
    aa = tool("aa_rate")
    monkeypatch.setattr(server.httpx, "get", lambda url, timeout: httpx.Response(health if url.endswith("/health") else models))
    assert aa.ready("http://x/v1") is answer


def free_port() -> int:
    # The port is free when this returns, not when the server binds it; a rare race we accept (never seen so far).
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def zoo_server(monkeypatch):
    """The bug zoo as the server command, on a free port."""
    monkeypatch.setenv("PYTHONPATH", str(Path(endpoint_parity.__file__).parent.parent))
    port = free_port()
    command = shlex.join([sys.executable, "-u", "-m", "endpoint_parity.cli", "zoo", "--transcripts", str(CLEAN), "--port", str(port)])
    return command, f"http://127.0.0.1:{port}/v1"


def test_aa_rate_starts_and_stops_a_fresh_server_for_every_run(tmp_path, zoo_server, monkeypatch):
    aa = tool("aa_rate")
    command, url = zoo_server
    seen = []
    real = aa.runner.sample

    def sample(*args, **kwargs):
        seen.append(aa.ready(url))
        return real(*args, **kwargs)

    monkeypatch.setattr(aa.runner, "sample", sample)
    summary = aa.main(["--server-cmd", command, "--base-url", url, "--model", "zoo", "--runs", "2", "--samples", "2",
                       "--max-tokens", "64", "--out", str(tmp_path)])
    assert seen == [True, True] and not aa.ready(url)
    assert summary["pairs"] == 2 and summary["alarming_pairs"] == 0
    runs = aa.load_runs(tmp_path)
    assert [run["seed_base"] for run in runs] == [100000, 200000]
    assert runs[0]["fixtures"] != {fx.id: runner.digest(fx) for fx in FIXTURES}  # max_tokens replaced, so the hashes differ
    assert "bug zoo on" in (tmp_path / "run-0.log").read_text()


def test_aa_rate_stops_the_server_on_an_error(tmp_path, zoo_server, monkeypatch):
    aa = tool("aa_rate")
    command, url = zoo_server

    def interrupted(*args, **kwargs):
        assert aa.ready(url)
        raise KeyboardInterrupt

    monkeypatch.setattr(aa.runner, "sample", interrupted)
    with pytest.raises(KeyboardInterrupt):
        aa.main(["--server-cmd", command, "--base-url", url, "--model", "zoo", "--runs", "2", "--out", str(tmp_path)])
    assert not aa.ready(url)


def test_aa_rate_stops_a_server_started_through_a_wrapper(tmp_path, zoo_server):
    """The server is a child of sh: killing only the leader would leave it answering, and once sh is reaped the group
    holds only a zombie, for which macOS answers killpg with EPERM."""
    aa = tool("aa_rate")
    command, url = zoo_server
    summary = aa.main(["--server-cmd", shlex.join(["sh", "-c", command + "; true"]), "--base-url", url, "--model", "zoo",
                       "--runs", "2", "--samples", "1", "--max-tokens", "64", "--out", str(tmp_path)])
    assert summary["pairs"] == 2 and not aa.ready(url)


def test_aa_rate_stop_fails_when_something_still_answers(monkeypatch):
    aa = tool("aa_rate")
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(server, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda seconds: None))
    monkeypatch.setattr(server, "ready", lambda url: True)  # another server on the same port
    with pytest.raises(RuntimeError, match=r"something still answers at http://127\.0\.0\.1:9/v1 after") as error:
        aa.stop(process, "http://user:hunter2@127.0.0.1:9/v1")
    assert "hunter2" not in str(error.value) and process.poll() is not None


def test_aa_runs_writes_the_url_without_its_password(monkeypatch):
    monkeypatch.setattr(httpx.AsyncClient, "send", httpx.AsyncClient.send)  # aa_runs wraps it on import; put it back after
    aa = tool("aa_runs")

    async def run(*args, **kwargs):
        return []

    monkeypatch.setattr(aa, "run", run)
    assert aa.main("http://user:hunter2@127.0.0.1:9/v1", "m", 1, None)["base_url"] == "http://127.0.0.1:9/v1"


def test_aa_rate_restores_the_signal_handlers(tmp_path, monkeypatch):
    aa = tool("aa_rate")
    before = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    during = []
    runs = [made_up(100000 * (k + 1), RATES, seed=k) for k in range(2)]
    monkeypatch.setattr(aa, "measure", lambda args: during.append(signal.getsignal(signal.SIGTERM)) or runs)
    args = ["--server-cmd", "x", "--base-url", "http://x/v1", "--model", "m", "--out", str(tmp_path)]
    aa.main(args)
    monkeypatch.setattr(aa, "measure", lambda args: during.append(signal.getsignal(signal.SIGHUP)) or 1 / 0)
    with pytest.raises(ZeroDivisionError):
        aa.main(args)
    assert during == [aa._exit, aa._exit]
    assert {sig: signal.getsignal(sig) for sig in before} == before


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
@pytest.mark.parametrize("when", ["the server starts", "the server stops"])
def test_a_signal_while_the_server_starts_or_stops_waits_until_it_is_stopped(tmp_path, zoo_server, monkeypatch, when, sig):
    """A server slow to stop would be left running if the signal cut stop() short or came before the try that stops it."""
    aa = tool("aa_rate")
    command, url = zoo_server
    started, stopped = [], []

    class Popen(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            started.append(self.pid)
            if when == "the server starts":
                os.kill(os.getpid(), sig)

    def stop(process, base_url):
        if when == "the server stops":
            os.kill(os.getpid(), sig)
            os.kill(os.getpid(), signal.SIGINT)  # a second Ctrl-C or kill while stop() waits is held too
        real_stop(process, base_url)
        stopped.append(process.pid)

    real_stop = aa.stop
    monkeypatch.setattr(server.subprocess, "Popen", Popen)
    monkeypatch.setattr(server, "stop", stop)
    # A SIGINT that is not held fails this test; pytest's own handler would stop the whole session instead.
    outer = signal.signal(signal.SIGINT, lambda *args: pytest.fail("SIGINT was not held"))
    try:
        with pytest.raises(SystemExit) as exit_:
            aa.main(["--server-cmd", command, "--base-url", url, "--model", "zoo", "--runs", "2", "--samples", "1",
                     "--max-tokens", "64", "--out", str(tmp_path)])
        assert exit_.value.code == 128 + sig and stopped == started[:1] and not aa.ready(url)
    finally:
        signal.signal(signal.SIGINT, outer)
        for pid in started:
            try:
                os.killpg(pid, signal.SIGKILL)  # only after a failure is anything left
            except (ProcessLookupError, PermissionError):
                pass


def test_a_server_command_that_does_not_exist_raises_file_not_found(tmp_path):
    aa = tool("aa_rate")
    with pytest.raises(FileNotFoundError):
        aa.main(["--server-cmd", "no-such-server-binary", "--base-url", f"http://127.0.0.1:{free_port()}/v1", "--model", "m",
                 "--out", str(tmp_path)])


@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
def test_a_signal_whose_exit_python_ignores_still_stops_the_run(tmp_path, zoo_server, monkeypatch):
    """A signal can land in a __del__ or a weakref callback; Python prints the SystemExit there and goes on."""
    aa = tool("aa_rate")
    command, url = zoo_server
    real = aa.runner.sample

    class Dropped:
        def __del__(self):
            aa._exit(signal.SIGTERM, None)

    def sample(*args, **kwargs):
        Dropped()
        return real(*args, **kwargs)

    monkeypatch.setattr(aa.runner, "sample", sample)
    with pytest.raises(SystemExit) as exit_:
        aa.main(["--server-cmd", command, "--base-url", url, "--model", "zoo", "--runs", "2", "--samples", "1",
                 "--max-tokens", "64", "--out", str(tmp_path)])
    assert exit_.value.code == 128 + signal.SIGTERM and not aa.ready(url) and not (tmp_path / "run-0.json").exists()


def test_stop_takes_eperm_from_killpg_as_an_empty_group(monkeypatch):
    """macOS answers killpg with EPERM when the group holds only zombies, as after a wrapper shell was reaped."""
    aa = tool("aa_rate")
    sent = []

    def killpg(pid, sig):
        sent.append(sig)
        if sig == signal.SIGKILL:
            raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(server.os, "killpg", killpg)
    monkeypatch.setattr(server, "ready", lambda url: False)
    aa.stop(type("Process", (), {"pid": 1234567, "wait": lambda self, grace: 0})(), "http://x/v1")
    assert sent == [signal.SIGTERM, signal.SIGKILL]


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_aa_rate_stops_the_server_when_it_is_killed(tmp_path, sig):
    pid_file = tmp_path / "server.pid"
    server = shlex.join([sys.executable, "-c", f"import os, pathlib, time; pathlib.Path({str(pid_file)!r} + '.tmp').write_text(str(os.getpid())); "
                         f"os.replace({str(pid_file)!r} + '.tmp', {str(pid_file)!r}); time.sleep(60)"])
    env = {**os.environ, "PYTHONPATH": str(Path(endpoint_parity.__file__).parent.parent)}
    script = subprocess.Popen([sys.executable, str(ROOT / "tools" / "aa_rate.py"), "--server-cmd", server, "--base-url",
                               f"http://127.0.0.1:{free_port()}/v1", "--model", "m", "--out", str(tmp_path / "out")], env=env)
    pid = None
    try:
        deadline = time.monotonic() + 30
        while not pid_file.exists():  # the server is up, and aa_rate waits for it to answer
            assert script.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        pid = int(pid_file.read_text())
        script.send_signal(sig)
        assert script.wait(60) == 128 + sig
        deadline = time.monotonic() + 10
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            assert time.monotonic() < deadline, "the server still runs"
            time.sleep(0.05)
    finally:
        script.kill()
        if pid is not None:
            try:
                os.killpg(pid, signal.SIGKILL)  # only after a failure is anything left
            except (ProcessLookupError, PermissionError):
                pass


def test_aa_rate_refuses_to_sample_a_server_that_already_runs(tmp_path, zoo_server):
    aa = tool("aa_rate")
    command, url = zoo_server
    port = int(url.rsplit(":", 1)[1].removesuffix("/v1"))
    server = zoo.make_server(CLEAN, port=port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(RuntimeError, match="already answers") as error:
            aa.main(["--server-cmd", command, "--base-url", url.replace("http://", "http://user:hunter2@"), "--model", "zoo",
                     "--runs", "2", "--out", str(tmp_path)])
        assert "hunter2" not in str(error.value) and url in str(error.value)  # the error names the server without its password
    finally:
        server.shutdown()
        server.server_close()


# --- tools/rate_sim.py ---

def test_rate_sim_responds_to_drift_drops_and_gating(capsys):
    sim = tool("rate_sim")
    still, drift = sim.false_alarms(random.Random(1), 200, 10, 0), sim.false_alarms(random.Random(1), 200, 10, 0.6)
    assert drift >= 2 * still + 10, (still, drift)  # each side drifts on its own; one shared draw would change nothing
    assert sim.power(random.Random(2), 20, 10, "answered", 1.0, 0.5) == 1.0
    gated = sim.gated_power(random.Random(3), 200, 10, 0.7, 0.95, 0.85)
    assert gated < sim.power(random.Random(3), 200, 10, "call.valid", 0.95, 0.85) - 0.1
    sim.main(10)
    assert "call.made passing 0.7 on both sides: call.valid" in capsys.readouterr().out


def test_gated_power_counts_only_the_made_calls_of_each_side(monkeypatch):
    """As compare does: each side's call.valid counts the calls that side made, drawn on its own."""
    sim = tool("rate_sim")
    rows = []
    monkeypatch.setattr(sim.stats, "stratified", lambda strata: rows.extend(strata) or 1.0)
    sim.gated_power(random.Random(4), 20, 10, 0.7, 0.95, 0.85)
    assert len(rows) == 20 * SIZES["call.valid"] and all(p <= n <= 10 for row in rows for p, n in (row[:2], row[2:]))
    assert any(n_a < 10 for _, n_a, _, _ in rows) and any(n_b < 10 for _, _, _, n_b in rows)
    assert any(n_a != n_b for _, n_a, _, n_b in rows)
