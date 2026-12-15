"""The two chat requests can disagree even when each answer passes its own checks."""

import json
from dataclasses import replace
from decimal import InvalidOperation, localcontext

import pytest
from hypothesis import given, settings, strategies as st

from endpoint_parity import sse, zoo
from endpoint_parity.checks import Attempt, evaluate
from endpoint_parity.cli import CORE, main
from endpoint_parity.fixture import load

PARALLEL = load(CORE / "tool-parallel.yaml")
# Two functions with the same permissive schema, so a change can leave both calls valid.
FX = replace(PARALLEL, tools=[{"type": "function", "function": {"name": name}} for name in ("f", "g")],
             expect={"tool_call": "likely"})


def body(calls, prefix="id", finish="tool_calls"):
    entries = [{"id": f"{prefix}{i}", "type": "function", "function": {"name": name, "arguments": args}}
               for i, (name, args) in enumerate(calls)]
    message = {"role": "assistant", "content": None, "tool_calls": entries}
    return {"choices": [{"index": 0, "message": message, "finish_reason": finish}]}


def paired(left, right, finish="tool_calls"):
    return evaluate(FX, {
        "nonstream": Attempt(FX.id, "nonstream", 200, json.dumps(body(left))),
        "stream": Attempt(FX.id, "stream", 200, zoo.to_stream(body(right, "new", finish))),
    })


def differences(left, right):
    verdicts = paired([("f", left)], [("f", right)])
    assert [v.outcome for v in verdicts if v.mode != "both"] == ["pass", "pass"]
    return [(v.check, v.outcome) for v in verdicts if v.mode == "both"]


def test_repeated_name_keeps_multiplicity_and_reports_no_values():
    a, b = ("f", '{"city":"Paris"}'), ("f", '{"city":"Rome"}')
    assert all(v.outcome == "pass" for v in paired([a, b, a], [b, a, a]))
    verdicts = paired([a, b, a], [b, a, b])
    assert [v.outcome for v in verdicts] == ["pass", "pass", "inconclusive"]
    row = verdicts[-1]
    assert (row.mode, row.check) == ("both", "stream.arguments_differ")
    assert "Paris" not in row.detail and "Rome" not in row.detail and "1 of 3" in row.detail


def test_the_same_arguments_under_different_names_are_not_a_match():
    a, b = '{"q":1}', '{"q":2}'
    got = paired([("f", a), ("g", b)], [("f", b), ("g", a)])
    assert [v.check for v in got if v.mode == "both"] == ["stream.arguments_differ"]


@pytest.mark.parametrize("a, b", [
    ('{"a":[null,false,1,{}],"b":"é"}', r'{ "b": "\u00e9", "a": [null, false, 1e0, {}] }'),
    ('{"a":{"x":2,"y":0}}', '{"a":{"y":-0.00,"x":2.000}}'),
    ('{"a":1e310}', '{"a":10e309}'),
])
def test_same_json_value(a, b):
    assert differences(a, b) == []


@pytest.mark.parametrize("a, b", [
    ('{"a":true}', '{"a":1}'),
    ('{"a":[false]}', '{"a":[0.0]}'),
    ('{"a":{}}', '{"a":[]}'),
    ('{"a":null}', '{}'),
    ('{"a":[1,2]}', '{"a":[2,1]}'),
    ('{"a":"1"}', '{"a":1}'),
    ('{"a":9007199254740992.0}', '{"a":9007199254740993.0}'),
    ('{"a":1e310}', '{"a":2e310}'),
])
def test_changed_json_value(a, b):
    assert differences(a, b) == [("stream.arguments_differ", "inconclusive")]


@pytest.mark.parametrize("other", ['{"x":{"a":1,"a":2}}', r'{"x":{"a":1,"\u0061":2}}'])
def test_duplicate_member_does_not_silently_use_last_value(other):
    for a, b in [(other, other), (other, '{"x":{"a":2}}'), ('{"x":{"a":1}}', other)]:
        assert differences(a, b) == [("stream.arguments_uncompared", "inconclusive")]


def test_numeric_limit_is_not_a_server_failure():
    assert differences('{"x":1e999999999999999999999}', '{"x":0}') == [
        ("stream.arguments_uncompared", "inconclusive")]


def test_numeric_limit_with_decimal_traps_disabled():
    number = '{"x":1e999999999999999999999}'
    with localcontext() as ctx:
        ctx.traps[InvalidOperation] = False  # Decimal then returns NaN for an unsupported exponent.
        assert differences(number, number) == [("stream.arguments_uncompared", "inconclusive")]


def test_do_not_diagnose_an_argument_difference_when_a_prior_check_explains_it():
    left = [("f", "{}")]
    for invalid in ['{"x":', '[]', '{"x":NaN}']:
        assert not any(v.mode == "both" for v in paired(left, [("f", invalid)]))
    assert not any(v.mode == "both" for v in paired(left, [("f", '{"x":1}')], "length"))
    assert [v.check for v in paired(left, [("g", "{}")]) if v.mode == "both"] == ["stream.shape_differs"]


def test_completed_calls_with_a_warning_still_compare_in_either_request_order():
    left = Attempt(FX.id, "nonstream", 200, json.dumps(body([("f", "{}")], finish="stop")))
    right = Attempt(FX.id, "stream", 200, zoo.to_stream(body([("f", '{"x":1}')])))
    for pair in [(left, right), (right, left)]:
        rows = evaluate(FX, {a.mode: a for a in pair})
        assert any(v.check == "finish_reason.mismatch" and v.outcome == "warn" for v in rows)
        assert [v.check for v in rows if v.mode == "both"] == ["stream.arguments_differ"]


@given(st.lists(st.tuples(st.sampled_from(["f", "g"]), st.integers(0, 4)), min_size=1, max_size=10))
@settings(derandomize=True, deadline=None)
def test_permutations_and_one_changed_call(cases):
    calls = [(name, json.dumps({"item": x})) for name, x in cases]
    assert all(v.outcome == "pass" for v in paired(calls, list(reversed(calls))))
    changed = list(reversed(calls))
    changed[0] = (changed[0][0], '{"item":-1}')
    assert [v.check for v in paired(calls, changed) if v.mode == "both"] == ["stream.arguments_differ"]


def test_cli_reports_a_duplicated_city_without_failing_the_server(tmp_path):
    a, b = ("get_weather", '{"city":"Paris"}'), ("get_weather", '{"city":"Rome"}')
    transcript = {"fixture": PARALLEL.id, "nonstream": body([a, b]), "stream": zoo.to_stream(body([a, a]))}
    (tmp_path / f"{PARALLEL.id}.json").write_text(json.dumps(transcript))
    with zoo.running(tmp_path) as url:
        assert main(["check", "--base-url", url, "--model", "zoo", "--only", PARALLEL.id,
                     "--out", str(tmp_path)]) == 0
    rows = json.loads((tmp_path / "run.json").read_text())["verdicts"]
    assert [(v["mode"], v["check"], v["outcome"]) for v in rows] == [
        ("nonstream", "ok", "pass"), ("stream", "ok", "pass"),
        ("both", "stream.arguments_differ", "inconclusive")]
    assert "stream.arguments_differ" in (tmp_path / "report.md").read_text()


def test_fragmented_arguments_are_rebuilt_without_splitting_the_stream_twice(monkeypatch):
    args = json.dumps({"city": "x" * 9000})
    raw = zoo.to_stream(body([("f", args)])).removesuffix("data: [DONE]\n\n")
    split = sse.data_events
    reads = []

    def observe(text):
        reads.append(len(text))
        return split(text)

    monkeypatch.setattr(sse, "data_events", observe)
    result = sse.reassemble(raw)
    assert result.message["tool_calls"][0]["function"]["arguments"] == args
    assert [(v.rule, v.event) for v in result.violations] == [("S002", len(split(raw)))]
    assert len(reads) <= 1
