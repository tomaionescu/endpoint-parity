import asyncio
import sys
from pathlib import Path

import pytest

from endpoint_parity import sse, zoo
from endpoint_parity.checks import schema_errors
from endpoint_parity.cli import CORE, main
from endpoint_parity.fixture import load_dir
from endpoint_parity.runner import run

CLEAN = Path(__file__).parent.parent / "zoo" / "transcripts" / "clean"
FIXTURES = load_dir(CORE)


def check(fault=None, only=None):
    fixtures = [f for f in FIXTURES if only is None or f.id in only]
    with zoo.running(CLEAN, fault) as base_url:
        return asyncio.run(run(fixtures, base_url, "zoo"))


def found(verdicts):
    return {(v.fixture, v.mode, v.check, v.outcome) for v in verdicts if v.outcome != "pass"}


def test_core_fixtures_each_have_a_clean_transcript():
    assert len(FIXTURES) == 13
    assert {f.id for f in FIXTURES} == {p.stem for p in CLEAN.glob("*.json")}


def test_perfect_server_raises_nothing():
    verdicts = check()
    assert found(verdicts) == set()
    assert len(verdicts) == 2 * len(FIXTURES)  # every fixture, both modes


@pytest.mark.parametrize("fault, expected", [
    ("markup-in-content", {("tool-required", "nonstream", "tool.markup_in_content", "fail"),
                           ("tool-required", "stream", "tool.markup_in_content", "fail")}),
    ("harmony-in-content", {("tool-required", "nonstream", "tool.markup_in_content", "fail"),
                            ("tool-required", "stream", "tool.markup_in_content", "fail")}),
    ("args-truncated", {("tool-required", "stream", "tool.arguments_invalid_json", "fail")}),
    ("no-done", {("tool-required", "stream", "stream.S002", "fail")}),
    ("args-as-object", {("tool-required", "nonstream", "tool.arguments_not_string", "fail")}),
    ("wrong-finish-reason", {("tool-required", "nonstream", "finish_reason.mismatch", "warn"),
                             ("tool-required", "stream", "finish_reason.mismatch", "warn")}),
])
def test_injected_bug_is_caught_and_nothing_else(fault, expected):
    assert found(check(fault, only={"tool-required"})) == expected


def test_merged_parallel_calls_are_caught():
    got = found(check("merged-calls", only={"tool-parallel"}))
    assert ("tool-parallel", "stream", "stream.S009", "fail") in got
    assert all(v[1] != "nonstream" for v in got)


def test_faults_leave_text_only_fixtures_alone():
    for fault in ("markup-in-content", "harmony-in-content", "args-truncated", "merged-calls", "args-as-object", "wrong-finish-reason"):
        assert found(check(fault, only={"plain-chat", "tool-result-parts"})) == set()


def test_unreachable_server_is_skipped_not_failed(monkeypatch):
    monkeypatch.setattr("endpoint_parity.runner.RETRIES", 1)
    verdicts = asyncio.run(run(FIXTURES[:1], "http://127.0.0.1:9/v1", "x"))
    assert {v.outcome for v in verdicts} == {"skipped"}


def test_cli_exit_codes(capsys):
    with zoo.running(CLEAN) as url:
        assert main(["check", "--base-url", url, "--model", "zoo"]) == 0
    with zoo.running(CLEAN, "no-done") as url:
        assert main(["check", "--base-url", url, "--model", "zoo"]) == 1
    assert "stream.S002" in capsys.readouterr().out


def test_record_then_replay(tmp_path):
    with zoo.running(CLEAN) as url:
        asyncio.run(run(FIXTURES, url, "zoo", record_dir=tmp_path))
    with zoo.running(tmp_path) as url:
        assert found(asyncio.run(run(FIXTURES, url, "zoo"))) == set()


def test_sse_parser_handles_crlf_comments_and_multiline_data():
    raw = ': ping\r\n\r\ndata: {"a":\r\ndata: 1}\r\n\r\nevent: x\r\ndata: [DONE]\r\n\r\n'
    assert sse.data_events(raw) == ['{"a":\n1}', "[DONE]"]


def test_reassemble_rules():
    def rules(raw):
        return [v.rule for v in sse.reassemble(raw).violations if v.rule.startswith("S")]  # compat rules have their own test

    stop = 'data: {"object":"chat.completion.chunk","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
    hi = 'data: {"object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"hi"}}]}\n\n'
    done = "data: [DONE]\n\n"
    assert rules(hi + stop + done) == []
    assert sse.reassemble(hi + stop + done).message["content"] == "hi"
    assert rules("data: {oops\n\n" + hi + stop + done) == ["S001"]
    assert rules(hi + stop + done + hi) == ["S003"]
    assert rules(stop + hi + done) == ["S007"]
    assert rules(hi + done) == ["S008"]
    no_index = 'data: {"object":"chat.completion.chunk","choices":[{"index":0,"delta":{"tool_calls":[{"function":{"name":"f"}}]}}]}\n\n'
    assert rules(no_index + stop + done) == ["S004"]
    error = 'data: {"error":{"message":"boom"}}\n\n'
    assert sse.reassemble(error + done).error == {"message": "boom"}


def test_schema_errors():
    schema = {"type": "object", "required": ["city"],
              "properties": {"city": {"type": "string"}, "unit": {"enum": ["c", "f"]}, "n": {"type": "integer"}}}
    assert schema_errors({"city": "Paris", "unit": "c", "n": 3}, schema) == []
    assert len(schema_errors({"unit": "k", "n": True}, schema)) == 3


def test_cli_reports_setup_error_once_when_every_request_is_rejected(tmp_path, capsys):
    with zoo.running(tmp_path) as url:  # empty directory: the zoo answers 404 to everything
        assert main(["check", "--base-url", url, "--model", "zoo"]) == 2
    captured = capsys.readouterr()
    assert "rejected every request" in captured.err and captured.out == ""


# ---- direct tests of the checks, no server -------------------------------------------------

import dataclasses
import gzip
import json

import httpx

from endpoint_parity.checks import Attempt, evaluate

BY_ID = {f.id: f for f in FIXTURES}
REAL_CLIENT = httpx.AsyncClient
RECORDED = sorted(p for p in (CLEAN.parent).iterdir() if p.name.startswith("ollama-"))


def judge(fixture, message, finish, tool_choice="keep"):
    """Evaluate one hand-written answer, sent both non-streamed and streamed."""
    fx = BY_ID[fixture]
    if tool_choice != "keep":
        fx = dataclasses.replace(fx, tool_choice=tool_choice)
    body = {"choices": [{"index": 0, "message": message, "finish_reason": finish}]}
    attempts = {"nonstream": Attempt(fx.id, "nonstream", 200, json.dumps(body)),
                "stream": Attempt(fx.id, "stream", 200, zoo.to_stream(body))}
    return {(v.check, v.outcome) for v in evaluate(fx, attempts) if v.outcome != "pass"}


def calling(name, arguments='{"city": "Paris"}'):
    return {"role": "assistant", "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": name, "arguments": arguments}}]}


TEXT = {"role": "assistant", "content": "I would rather not call a tool."}
BOTH = {"role": "assistant", "content": None, "tool_calls": [
    {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": '{"city": "Lisbon"}'}} for i, name in enumerate(("get_weather", "get_time"))]}
TWICE = {"role": "assistant", "content": None, "tool_calls": [
    {"id": f"c{i}", "type": "function", "function": {"name": "get_time", "arguments": '{"city": "Lisbon"}'}} for i in range(2)]}
MARKUP = {"role": "assistant", "content": '<tool_call>\n{"name": "get_weather", "argum'}
# A gpt-oss call as the model writes it, and what is left when a server strips the special tokens.
HARMONY = {"role": "assistant", "content": '<|channel|>commentary to=functions.get_weather <|constrain|>json<|message|>{"city": "Paris"}<|call|>'}
STRIPPED = {"role": "assistant", "content": 'commentary to=functions.get_weather json{"city": "Paris"}'}
# The same words without the markup: no verdict.
PLAIN = {"role": "assistant", "content": "It is 22 degrees. The channel, the message and the call go to functions.get_weather; auto=functions.x."}


# What a model can do by itself must never be a fail. Flip any outcome here and a row breaks.
@pytest.mark.parametrize("fixture, tool_choice, message, finish, expected", [
    ("tool-auto", "keep", TEXT, "stop", {("tool.not_called", "inconclusive")}),
    ("tool-auto", "required", TEXT, "stop", {("tool.not_called", "inconclusive")}),  # expect is only "likely"
    ("tool-required", "keep", TEXT, "stop", {("tool.required_missing", "fail")}),
    ("tool-required", "keep", TEXT, "length", {("tool.not_called", "inconclusive")}),
    ("tool-auto", "keep", calling("get_wether"), "tool_calls", {("tool.unknown_name", "inconclusive")}),
    ("tool-required", "keep", calling("get_wether"), "tool_calls", {("tool.unknown_name", "fail")}),
    ("tool-auto", "keep", calling(""), "tool_calls", {("tool.unknown_name", "fail"), ("stream.C006", "warn")}),  # no name is also a compat shape
    ("tool-auto", "keep", calling("get_weather", "[1]"), "tool_calls", {("tool.arguments_not_object", "inconclusive")}),
    ("tool-required", "keep", calling("get_weather", "[1]"), "tool_calls", {("tool.arguments_not_object", "fail")}),
    ("tool-auto", "keep", calling("get_weather", '{"city": "Par'), "tool_calls", {("tool.arguments_invalid_json", "fail")}),
    ("tool-auto", "keep", calling("get_weather", '{"city": "Par'), "length", {("tool.arguments_invalid_json", "inconclusive")}),
    ("tool-auto", "keep", calling("get_weather", '{"unit": "kelvin"}'), "tool_calls", {("tool.arguments_schema", "inconclusive")}),
    ("tool-auto", "keep", MARKUP, "stop", {("tool.markup_in_content", "fail")}),
    ("tool-auto", "keep", MARKUP, "length", {("tool.markup_in_content", "inconclusive")}),
    ("tool-auto", "keep", HARMONY, "stop", {("tool.markup_in_content", "fail")}),
    ("tool-auto", "keep", STRIPPED, "stop", {("tool.markup_in_content", "fail")}),
    ("tool-result-string", "keep", PLAIN, "stop", set()),
    ("tool-named", "keep", calling("get_time"), "stop", set()),  # OpenAI and vLLM send "stop" here
    ("tool-named", "keep", calling("get_weather"), "tool_calls", {("tool.wrong_name", "fail")}),
    ("tool-named", "keep", BOTH, "tool_calls", {("tool.wrong_name", "fail")}),  # the named tool and another one: llama.cpp before b12999
    ("tool-named", "keep", TWICE, "tool_calls", set()),  # the named tool twice is still only the named tool
    ("tool-named", "required", BOTH, "tool_calls", set()),  # not named: the wanted tool among the calls is enough
    ("tool-named", "required", calling("get_weather"), "tool_calls", {("tool.wrong_name", "inconclusive")}),
    ("tool-auto", "keep", calling("get_weather"), "stop", {("finish_reason.mismatch", "warn")}),
    ("tool-result-string", "keep", calling("get_weather"), "tool_calls", {("tool.unexpected_call", "inconclusive")}),
    ("tool-result-string", "keep", {"role": "assistant", "content": "It is warm."}, "stop", {("content.missing_fact", "inconclusive")}),
    ("plain-chat", "keep", {"role": "assistant", "content": None, "reasoning_content": "hmm"}, "stop", {("content.empty", "inconclusive")}),
    ("plain-chat", "keep", {"role": "assistant", "content": ""}, "length", {("content.empty", "inconclusive")}),
    ("tool-auto", "keep", {"role": "assistant", "content": None, "tool_calls": [{"type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Lisbon"}'}}]}, "tool_calls", {("tool.missing_id", "warn"), ("stream.C007", "warn")}),
])
def test_outcome_of_each_check(fixture, tool_choice, message, finish, expected):
    assert judge(fixture, message, finish, tool_choice) == expected


@pytest.mark.parametrize("name", ["../clean/plain-chat", "a/b", "a\\b", ".hidden", ""])
def test_zoo_refuses_a_fixture_id_outside_its_folder(name):
    assert zoo.load_transcript(CLEAN, name) is None


def test_wrong_name_says_which_tool_was_wanted_and_which_were_called():
    fx = BY_ID["tool-named"]
    body = {"choices": [{"index": 0, "message": BOTH, "finish_reason": "tool_calls"}]}
    attempts = {"nonstream": Attempt(fx.id, "nonstream", 200, json.dumps(body)), "stream": Attempt(fx.id, "stream", 200, zoo.to_stream(body))}
    detail = "expected a call to 'get_time' and to no other tool, got ['get_weather', 'get_time']"
    assert {v.mode: v.detail for v in evaluate(fx, attempts) if v.check == "tool.wrong_name"} == {"nonstream": detail, "stream": detail}


@pytest.mark.parametrize("marker", ["<|channel|>", "<|message|>", "<|call|>", "<|constrain|>", "to=functions."])
def test_each_harmony_marker_alone_is_markup(marker):
    assert judge("tool-auto", {"role": "assistant", "content": f"Paris {marker} 22"}, "stop") == {("tool.markup_in_content", "fail")}


@pytest.mark.parametrize("content", ["to=functions.get_weather {}", "Answer:\nto=functions.get_weather {}", "x\tto=functions.get_weather"])
def test_a_call_header_at_the_start_of_the_text_or_of_a_line_is_markup(content):
    assert judge("tool-auto", {"role": "assistant", "content": content}, "stop") == {("tool.markup_in_content", "fail")}


def test_the_harmony_fault_writes_the_call_as_gpt_oss_does():
    call = zoo.load_transcript(CLEAN, "tool-required")["nonstream"]["choices"][0]["message"]["tool_calls"][0]["function"]
    faulty = zoo.load_transcript(CLEAN, "tool-required", "harmony-in-content")
    assert faulty["nonstream"]["choices"][0]["message"]["content"] == (
        f"<|channel|>commentary to=functions.{call['name']} <|constrain|>json<|message|>{call['arguments']}<|call|>")
    assert faulty["nonstream"]["choices"][0]["finish_reason"] == "stop"  # a server that missed the call ends as text
    assert '"finish_reason": "stop"' in faulty["stream"] and '"tool_calls"' not in faulty["stream"]


@pytest.mark.parametrize("text", ["See https://example.com/login?next=/home&to=functions.php for the form.",
                                  "In Python: dispatch(to=functions.notify)", "auto=functions.x and into=functions.y"])
def test_to_functions_inside_ordinary_text_is_not_markup(text):
    assert judge("plain-chat", {"role": "assistant", "content": text}, "stop") == set()


def test_tool_call_without_tools_offered_fails_nonstream():
    fx = BY_ID["plain-chat"]
    body = {"choices": [{"message": calling("get_weather"), "finish_reason": "tool_calls"}]}
    got = {(v.check, v.outcome) for v in evaluate(fx, {"nonstream": Attempt(fx.id, "nonstream", 200, json.dumps(body))})}
    assert ("tool.unexpected_call", "fail") in got


@pytest.mark.parametrize("message, expected", [
    ({"role": "assistant", "content": None, "tool_calls": {}}, ("response.shape", "fail")),  # falsy, but not "no calls"
    ({"role": "assistant", "content": None, "tool_calls": ""}, ("response.shape", "fail")),
    ({"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": []}]}, ("response.shape", "fail")),
    (calling("  "), ("tool.unknown_name", "fail")),  # a blank name is no name, as in stream.C006
    ({"role": "assistant", "content": "Hello.", "tool_calls": None}, None),  # null is "no calls"
])
def test_a_falsy_wrong_shape_is_not_read_as_absent(message, expected):
    fx = BY_ID["tool-auto"]
    body = {"choices": [{"message": message, "finish_reason": "stop"}]}
    got = {(v.check, v.outcome) for v in evaluate(fx, {"nonstream": Attempt(fx.id, "nonstream", 200, json.dumps(body))})}
    assert expected in got if expected else not {g for g in got if g[1] == "fail"}


@pytest.mark.parametrize("message", [
    {"role": "assistant", "tool_calls": "oops"},
    {"role": "assistant", "tool_calls": [None]},
    {"role": "assistant", "tool_calls": [{"function": "oops"}]},
    {"role": "assistant", "tool_calls": [{"function": {"name": 7, "arguments": {"a": 1}}}]},
    {"role": "assistant", "content": ["not", "a", "string"]},
])
def test_wrongly_typed_answers_give_verdicts_not_crashes(message):
    fx = BY_ID["tool-required"]
    body = json.dumps({"choices": [{"message": message, "finish_reason": "stop"}]})
    verdicts = evaluate(fx, {"nonstream": Attempt(fx.id, "nonstream", 200, body)})
    assert verdicts and all(v.outcome in ("fail", "inconclusive", "warn") for v in verdicts)


def test_wrongly_typed_stream_chunks_are_S010_not_crashes():
    def chunk(delta):
        return "data: " + json.dumps({"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta}]}) + "\n\n"

    raw = ("data: " + json.dumps({"object": "chat.completion.chunk", "choices": "x"}) + "\n\n" + "data: " + json.dumps({"object": "chat.completion.chunk", "choices": [3]}) + "\n\n"
           + chunk("x") + chunk({"content": 5}) + chunk({"tool_calls": "x"}) + chunk({"tool_calls": [None]})
           + chunk({"tool_calls": [{"index": 0, "function": "x"}]})
           + chunk({"tool_calls": [{"index": 0, "id": 9, "function": {"name": "f", "arguments": {"a": 1}}}]})
           + 'data: {"object":"chat.completion.chunk","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
    result = sse.reassemble(raw)
    assert [v.rule for v in result.violations if v.rule.startswith("S")] == ["S010"] * 9


def test_null_error_field_is_not_an_error_event():
    raw = 'data: {"object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":"stop"}],"error":null}\n\n' \
          'data: {"object":"chat.completion.chunk","choices":[],"error":null,"usage":{"total_tokens":3}}\n\ndata: [DONE]\n\n'
    result = sse.reassemble(raw)
    assert result.error is None and [v.rule for v in result.violations] == ["C010"] and result.message["content"] == "hi"


# ---- runner behaviour through a fake transport ---------------------------------------------

def run_with(handler, monkeypatch, fixtures=None, timeout=5.0):
    real = REAL_CLIENT
    monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr("endpoint_parity.runner.RETRIES", 1)
    return asyncio.run(run(fixtures or [BY_ID["tool-required"]], "http://x/v1", "m", timeout=timeout))


def test_gzip_compressed_stream_is_decoded(monkeypatch):
    def handler(request):
        t = zoo.load_transcript(CLEAN, request.headers["X-Parity-Fixture"])
        if json.loads(request.content)["stream"]:
            return httpx.Response(200, headers={"Content-Encoding": "gzip", "Content-Type": "text/event-stream"},
                                  stream=httpx.ByteStream(gzip.compress(t["stream"].encode())))
        return httpx.Response(200, json=t["nonstream"])

    assert found(run_with(handler, monkeypatch)) == set()


def test_persistent_500_is_a_failure_but_503_is_skipped(monkeypatch):
    assert {v.outcome for v in run_with(lambda r: httpx.Response(503, text="busy"), monkeypatch)} == {"skipped"}
    got = run_with(lambda r: httpx.Response(500, text="template error"), monkeypatch)
    assert {(v.check, v.outcome) for v in got} == {("http.rejected", "fail")}


def test_request_that_never_finishes_is_cut_off_and_skipped(monkeypatch):
    async def handler(request):
        await asyncio.sleep(30)

    verdicts = run_with(handler, monkeypatch, timeout=0.2)
    assert {(v.check, v.outcome) for v in verdicts} == {("transport", "skipped")}


def test_cli_rejects_zero_concurrency_and_malformed_fixtures(tmp_path, capsys):
    with pytest.raises(SystemExit) as err:
        main(["check", "--base-url", "http://x/v1", "--model", "m", "--concurrency", "0"])
    assert err.value.code == 2
    (tmp_path / "bad.yaml").write_text("id: bad\ndescription: d\nmessages: [{role: user, content: hi}]\ntools: [3]\n")
    assert main(["check", "--base-url", "http://x/v1", "--model", "m", "--fixtures", str(tmp_path)]) == 2
    assert "malformed fixture" in capsys.readouterr().err


# ---- answers recorded from a real runtime --------------------------------------------------

def test_there_is_a_recording_from_a_real_runtime():
    assert RECORDED, "expected zoo/transcripts/ollama-*"


@pytest.mark.parametrize("directory", RECORDED, ids=lambda p: p.name)
def test_recorded_answers_replay_without_stream_or_shape_failures(directory):
    with zoo.running(directory) as url:
        verdicts = asyncio.run(run(FIXTURES, url, "replay"))
    broken = {v for v in found(verdicts) if v[2].startswith(("stream.", "response.", "tool.arguments", "tool.markup"))}
    assert broken == set()


@pytest.mark.parametrize("directory", RECORDED, ids=lambda p: p.name)
def test_stream_faults_also_bite_on_recorded_answers(directory):
    def checks(fault, fixture):
        with zoo.running(directory, fault) as url:
            return {v[2] for v in found(asyncio.run(run([BY_ID[fixture]], url, "replay"))) if v[1] == "stream"}

    assert "stream.S009" in checks("merged-calls", "tool-parallel")
    assert "tool.arguments_invalid_json" in checks("args-truncated", "tool-required")
    assert "stream.S002" in checks("no-done", "tool-required")


# ---- prompt parity -------------------------------------------------------------------------

import os

from endpoint_parity.parity import compare_prompts, sort_json_objects
from endpoint_parity.reference import first_difference, normalise


def test_compare_prompts_tells_key_order_from_real_differences():
    want = 'tools:\n{"type": "object", "properties": {"b": {"x": 1}, "a": 2}, "required": ["b"]}\n<|im_start|>assistant\n'
    reordered = 'tools:\n{"type": "object", "required": ["b"], "properties": {"a": 2, "b": {"x": 1}}}\n<|im_start|>assistant\n'
    assert compare_prompts(want, want) == ("pass", "")
    assert compare_prompts(want, reordered)[0] == "warn"
    assert compare_prompts(want, want.replace('["b"]', '["c"]'))[0] == "fail"            # a value changed
    assert compare_prompts(want, want.removesuffix("<|im_start|>assistant\n"))[0] == "fail"  # generation prompt missing
    assert compare_prompts(want, "<s>" + want)[0] == "fail"                               # extra BOS
    assert sort_json_objects("a { not json } b {\"k\": [1, {\"z\": 1, \"y\": 2}]}") == 'a { not json } b {"k": [1, {"y": 2, "z": 1}]}'


def test_first_difference_and_normalise():
    assert first_difference("abc", "abc") is None
    assert first_difference("abc", "abd").index == 2
    assert first_difference([1, 2], [1, 2, 3]).index == 2
    messages = [{"role": "assistant", "tool_calls": [{"function": {"name": "f", "arguments": '{"a": 1}'}}]}]
    assert normalise(messages)[0]["tool_calls"][0]["function"]["arguments"] == {"a": 1}
    assert messages[0]["tool_calls"][0]["function"]["arguments"] == '{"a": 1}'  # the fixture is not modified


class FakeReference:
    template_options = {}

    def prompt(self, fx):
        return "PROMPT " + fx.id

    def context(self, fx):
        return {}

    def tokens(self, text):
        return [len(word) for word in text.split()]

    def show(self, tokens):
        return str(tokens)


def parity_run(handler, monkeypatch):
    monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    fixtures = [BY_ID["plain-chat"]]
    verdicts = asyncio.run(run(fixtures, "http://x/v1", "m", reference=FakeReference()))
    return {(v.check, v.outcome) for v in verdicts if v.mode == "render"}


def chat_ok(request):
    return httpx.Response(200, json=zoo.load_transcript(CLEAN, "plain-chat")["nonstream"])


def test_parity_against_a_llamacpp_style_server(monkeypatch):
    asked = []

    def handler(request, prompt="PROMPT plain-chat", tokens=(6, 10)):
        path = request.url.path
        if path == "/props":
            return httpx.Response(200, json={"chat_template": "x"})
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": prompt})
        if path == "/tokenize":
            asked.append(json.loads(request.content))
            return httpx.Response(200, json={"tokens": list(tokens)})
        return chat_ok(request)

    assert parity_run(handler, monkeypatch) == {("parity.prompt", "pass"), ("parity.tokens", "pass")}
    # A template writes the start token itself, so the server must not add a second one.
    assert asked == [{"content": "PROMPT plain-chat", "parse_special": True, "add_special": False}]
    assert parity_run(lambda r: handler(r, tokens=(6, 9, 1)), monkeypatch) == {("parity.prompt", "pass"), ("parity.tokens", "fail")}
    assert parity_run(lambda r: handler(r, prompt="<s>PROMPT plain-chat"), monkeypatch) == {("parity.prompt", "fail")}


def test_parity_against_an_ollama_style_server_and_an_unknown_server(monkeypatch):
    def ollama(request):
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0"})
        if request.url.path == "/props":
            return httpx.Response(404)
        if json.loads(request.content).get("_debug_render_only"):
            return httpx.Response(200, json={"_debug_info": {"rendered_template": "PROMPT plain-chat"}})
        return chat_ok(request)

    assert parity_run(ollama, monkeypatch) == {("parity.prompt", "pass")}
    unknown = lambda r: chat_ok(r) if r.method == "POST" else httpx.Response(404)
    assert parity_run(unknown, monkeypatch) == {("parity.no_render_route", "skipped")}


@pytest.mark.skipif(not os.environ.get("PARITY_REFERENCE_DIR"), reason="set PARITY_REFERENCE_DIR to a tokenizer directory")
def test_real_reference_renders_every_core_fixture():
    from endpoint_parity.reference import Reference

    reference = Reference(Path(os.environ["PARITY_REFERENCE_DIR"]))
    for fx in FIXTURES:
        prompt = reference.prompt(fx)
        assert prompt and reference.tokens(prompt)


def test_only_pure_key_reordering_is_a_warning():
    assert compare_prompts('<tools>{"d": "a < b"}</tools>', '<tools>{"d": "a \\u003c b"}</tools>')[0] == "fail"  # escaping
    assert compare_prompts('x {"a": {"b": 1}} y', 'x {"a":{"b":1}} y')[0] == "fail"                              # spacing
    assert compare_prompts('{"a": 1.5, "b": 2}', '{"b": 2, "a": 1.50}')[0] == "fail"                              # number spelling
    assert compare_prompts('{"a": 1, "b": {"y": 1, "x": 2}}', '{"b": {"x": 2, "y": 1}, "a": 1}')[0] == "warn"


def test_render_requests_carry_the_key_and_the_reference_options(monkeypatch):
    seen = []

    class Options(FakeReference):
        template_options = {"enable_thinking": False}

    def server(kind):
        def handler(request):
            seen.append((request.url.path, request.headers.get("Authorization"),
                         json.loads(request.content) if request.content else None))
            path = request.url.path
            if path == "/props":
                return httpx.Response(200 if kind == "llamacpp" else 404, json={"chat_template": "x"})
            if path == "/api/version":
                return httpx.Response(200, json={"version": "0"})
            if path == "/apply-template":
                return httpx.Response(200, json={"prompt": None})  # wrong type: must be skipped, not crash
            if path == "/tokenize":
                return httpx.Response(200, json={"tokens": [{"id": 1}]})
            if json.loads(request.content).get("_debug_render_only"):
                return httpx.Response(200, json={"_debug_info": {"rendered_template": "PROMPT plain-chat"}})
            return chat_ok(request)
        return handler

    def go(kind, reference):
        seen.clear()
        monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                            lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(server(kind)), **kw))
        verdicts = asyncio.run(run([BY_ID["plain-chat"]], "http://x/v1", "m", api_key="sekret", reference=reference))
        return {(v.check, v.outcome) for v in verdicts if v.mode == "render"}

    assert go("llamacpp", Options()) == {("parity.render_failed", "skipped")}
    assert all(key == "Bearer sekret" for _, key, _ in seen)
    assert [body["chat_template_kwargs"] for path, _, body in seen if path == "/apply-template"] == [{"enable_thinking": False}]
    assert go("ollama", Options()) == {("parity.prompt", "pass")}
    assert [body["reasoning_effort"] for _, _, body in seen if body and body.get("_debug_render_only")] == ["none"]
    Options.template_options = {"something_else": 1}
    assert go("ollama", Options()) == {("parity.render_failed", "skipped")}


def test_cli_reference_setup_errors_exit_2_and_all_row_is_not_a_fixture(tmp_path, capsys):
    base = ["check", "--base-url", "http://x/v1", "--model", "m"]
    assert main(base + ["--reference", str(tmp_path / "missing")]) == 2
    assert main(base + ["--reference", str(tmp_path), "--reference-options", "[1]"]) == 2
    assert "--reference" in capsys.readouterr().err
    from endpoint_parity.checks import Verdict
    from endpoint_parity.cli import markdown
    report = markdown([Verdict("plain-chat", "nonstream", "ok", "pass"),
                       Verdict("(all)", "render", "parity.no_render_route", "skipped", "x")], "u", "m")
    assert "1 fixtures" in report and "**1 pass**" in report and "parity.no_render_route" in report


@pytest.mark.skipif(not os.environ.get("PARITY_REFERENCE_DIR"), reason="set PARITY_REFERENCE_DIR to a tokenizer directory")
def test_real_reference_continues_a_final_assistant_message():
    from endpoint_parity.reference import Reference

    directory = Path(os.environ["PARITY_REFERENCE_DIR"])
    fx = dataclasses.replace(BY_ID["plain-chat"], messages=[{"role": "user", "content": "hi"},
                                                            {"role": "assistant", "content": "Sure, the answer is"}])
    assert Reference(directory).prompt(fx).endswith("Sure, the answer is")
    with pytest.raises(ValueError):
        Reference(directory, add_generation_prompt=False)


def test_differences_that_look_like_key_order_still_fail():
    compare = compare_prompts
    # Same characters in total, but two words changed places: not a key reordering.
    assert compare('{"a": 1} yes no', '{"a": 1} no yes')[0] == "fail"
    # Same characters in total, and equal once decoded, but the escaping moved between values.
    assert compare('{"a": "\\u003c", "b": "<"}', '{"a": "<", "b": "\\u003c"}')[0] == "fail"
    # A lost final newline changes the tokens.
    assert compare("<|im_start|>assistant\n", "<|im_start|>assistant")[0] == "fail"



# --- triage ---

import dataclasses as dc

from endpoint_parity import triage
from endpoint_parity.reference import parse_tool_calls

QWEN_CALL = "<tool_call>\n<function=get_weather>\n<parameter=city>\nParis\n</parameter>\n</function>\n</tool_call>"
HERMES_CALL = '<tool_call>\n{"name": "get_weather", "arguments": {"city": "Rome"}}\n</tool_call>'
THOUGHT = "the user wants the weather"
GOOD = THOUGHT + "\n</think>\n\n" + QWEN_CALL
WEATHER = BY_ID["tool-auto"].tools


def tool(properties):
    return [{"type": "function", "function": {"name": "f", "parameters": {"type": "object", "properties": properties}}}]


def function_call(**values):
    return ("<tool_call>\n<function=f>\n" + "".join(f"<parameter={k}>\n{v}\n</parameter>\n" for k, v in values.items())
            + "</function>\n</tool_call>")


def test_parse_tool_calls_reads_only_the_layout_the_template_teaches():
    paris = [{"name": "get_weather", "arguments": {"city": "Paris"}}]
    assert parse_tool_calls(GOOD, WEATHER, "function") == (paris, [])
    assert parse_tool_calls(QWEN_CALL + "\n" + QWEN_CALL, WEATHER, "function") == (paris * 2, [])
    assert parse_tool_calls(HERMES_CALL, WEATHER, "json")[0][0]["arguments"] == {"city": "Rome"}
    # The other family's layout is the model's mistake, not a call.
    assert parse_tool_calls(HERMES_CALL, WEATHER, "function")[0] == [] and parse_tool_calls(HERMES_CALL, WEATHER, "function")[1]
    assert parse_tool_calls(QWEN_CALL, WEATHER, "json")[0] == [] and parse_tool_calls(QWEN_CALL, WEATHER, "json")[1]
    # A call the model only wrote while thinking does not count.
    assert parse_tool_calls(QWEN_CALL + "\n</think>\n\nIt is sunny.", WEATHER, "function") == ([], [])
    assert parse_tool_calls("It is sunny.", WEATHER, "function") == ([], [])


@pytest.mark.parametrize("text, layout", [
    ("<tool_call>\n<function=get_weather>\n<parameter=city>\nParis", "function"),                    # never closed
    ("<tool_call>\nget_weather(Paris)\n</tool_call>", "function"),
    (QWEN_CALL.replace("</function>", "and more\n</function>"), "function"),                          # text between parameters
    (QWEN_CALL.replace("\n", ""), "function"),                                                        # not the template's line breaks
    (QWEN_CALL.replace("=get_weather", "= get_weather "), "function"),
    ('<tool_call>\n{"name": "f", "arguments": "x"}\n</tool_call>', "json"),
    ('<tool_call>\n{"name": "f", "parameters": {}}\n</tool_call>', "json"),                           # wrong key is not zero arguments
    ('<tool_call>\n{"name": "f", "arguments": {"n": NaN}}\n</tool_call>', "json"),
    (QWEN_CALL + "\n</tool_call>", "function"),                                                       # stray closing tag
    (QWEN_CALL.replace("</function>\n", "</function>"), "function"),                                  # a line break the template writes is missing
    (QWEN_CALL.replace("<tool_call>\n", "<tool_call>\n\n"), "function"),
    (QWEN_CALL.replace("=get_weather>\n", "=get_weather>\n\n"), "function"),                         # a blank line inside the call
    (QWEN_CALL.replace("</parameter>\n", "</parameter>\n\n"), "function"),
    (QWEN_CALL + " " * 20_000, "function"),                                                            # too long to read safely
])
def test_parse_tool_calls_reports_malformed_blocks(text, layout):
    assert parse_tool_calls(text, WEATHER, layout)[1]


@pytest.mark.skipif(not hasattr(sys, "get_int_max_str_digits"), reason="this Python (before 3.10.7) reads numbers of any length")
def test_parse_tool_calls_types_values_by_the_schema():
    tools = tool({"zip": {"type": "string"}, "n": {"type": "integer"}, "on": {"type": "boolean"}, "o": {"type": "object"},
                  "e": {"enum": ["1", "2"]}, "maybe": {"type": ["string", "null"]}, "x": {"type": "number"}, "odd": 7})
    text = function_call(zip="75001", n="3", on="True", o='{"a": [1]}', e="1", maybe="123", x="NaN", odd="9" * 5000, free="4")
    assert parse_tool_calls(text, tools, "function") == ([{"name": "f", "arguments": {
        "zip": "75001", "n": 3, "on": True, "o": {"a": [1]}, "e": "1", "maybe": "123",
        "x": "NaN",          # not JSON, so it stays text and fails the schema later
        "odd": "9" * 5000,   # Python refuses to read an integer this long; it must not crash
        "free": 4}}], [])


@pytest.mark.parametrize("value", ["x</parameter>y", "a\n</tool_call>\nb", "two\n\nlines", " padded ", ""])
def test_parse_tool_calls_keeps_string_values_exactly(value):
    assert parse_tool_calls(function_call(s=value), tool({"s": {"type": "string"}}), "function") == ([{"name": "f", "arguments": {"s": value}}], [])


def test_schema_errors_accepts_a_list_of_types():
    nullable = {"type": "object", "properties": {"limit": {"type": ["integer", "null"]}}}
    assert schema_errors({"limit": None}, nullable) == [] and schema_errors({"limit": 3}, nullable) == []
    assert schema_errors({"limit": "3"}, nullable) == ["arguments.limit: expected integer or null, got str"]
    assert schema_errors({"limit": True}, nullable) != []
    assert schema_errors({"a": 1}, {"properties": {"a": 7}}) == []  # a malformed sub-schema is not checked, not a crash
    for odd in ({"required": True}, {"properties": ["a"]}, {"enum": None}, {"enum": 5}):
        assert schema_errors({"a": 1}, odd) == []
    assert schema_errors(3, {"enum": "abc"}) == []


@pytest.mark.parametrize("fixture, text, yes, word", [
    ("tool-auto", GOOD, True, "get_weather"),
    ("tool-auto", "Let me check.\n" + QWEN_CALL, True, "get_weather"),           # text before a call is allowed
    ("tool-auto", THOUGHT + "\n</think>\n\nIt is sunny.", False, "did not write"),
    ("tool-auto", GOOD + "\nDone.", False, "after a call"),
    ("tool-auto", GOOD + "\nAnd now Rome.\n" + QWEN_CALL, False, "after a call"),            # prose between two calls
    ("tool-auto", GOOD.replace("</tool_call>", ""), False, "malformed"),
    ("tool-auto", GOOD + "\n<tool_call>\nget_weather(Rome)\n</tool_call>", False, "malformed"),   # one good call does not excuse a broken one
    ("tool-auto", GOOD.replace("get_weather", "get_time"), False, "unknown tool"),
    ("tool-auto", GOOD.replace("=city", "=town"), False, "own call is wrong"),
    ("tool-auto", THOUGHT + "\n</think>\n\n" + HERMES_CALL, False, "malformed"),
    ("tool-named", GOOD, False, "not 'get_time'"),                              # the fixture wants the other tool
])
def test_only_a_well_formed_valid_call_counts(fixture, text, yes, word):
    got = triage.well_formed_call(BY_ID[fixture], text, "function")
    assert got[0] is yes and word in got[1]


@pytest.mark.parametrize("text, complete, chat_failed, outcome, word", [
    (GOOD, True, True, "fail", "serving"),
    (GOOD, True, False, "warn", "serving"),
    (GOOD, False, True, "inconclusive", "token limit"),
    (THOUGHT + " and more\n</think>\n\n" + QWEN_CALL, True, True, "skipped", "different generations"),
    (THOUGHT + " " + QWEN_CALL, True, True, "inconclusive", "never finished thinking"),
    (THOUGHT + "\n</think>\n\nIt is sunny.", True, True, "inconclusive", "did not write"),
])
def test_replay_counts_only_for_the_same_generation(text, complete, chat_failed, outcome, word):
    got = triage.judge_replay(BY_ID["tool-auto"], "function", " " + THOUGHT + "\n", text, complete, chat_failed)
    assert got[0] == outcome and word in got[1]


@pytest.mark.parametrize("kind, path, reply, text, complete", [
    ("llamacpp", "/completion", {"content": "abc", "stop_type": "eos"}, "abc", True),
    ("llamacpp", "/completion", {"content": "abc", "stop_type": "limit"}, "abc", False),
    ("llamacpp", "/completion", {"content": "abc"}, "abc", False),                    # no stop reason: not known to be finished
    ("ollama", "/api/generate", {"response": "abc", "done_reason": "stop"}, "abc", True),
    ("ollama", "/api/generate", {"response": "abc", "done_reason": "length"}, "abc", False),
    ("ollama", "/api/generate", {"response": "abc"}, "abc", False),
])
def test_raw_completion_request_and_finish_flag(kind, path, reply, text, complete):
    seen = []

    def handler(request):
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json=reply)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await triage.raw_completion(client, "http://x", kind, "m", "PROMPT", 77)

    assert asyncio.run(go()) == (text, complete)
    (sent_path, body), = seen
    assert sent_path == path and body["prompt"] == "PROMPT"
    if kind == "llamacpp":
        assert body == {"prompt": "PROMPT", "temperature": 0, "seed": 0, "n_predict": 77, "cache_prompt": False}
    else:
        assert body == {"model": "m", "prompt": "PROMPT", "raw": True, "stream": False,
                        "options": {"temperature": 0, "seed": 0, "num_predict": 77}}


def test_raw_completion_rejects_text_that_is_not_a_string():
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"content": None}))) as client:
            return await triage.raw_completion(client, "http://x", "llamacpp", "m", "P", 1)

    with pytest.raises(TypeError):
        asyncio.run(go())


class TriageReference(FakeReference):
    call_layout = "function"

    def prompt(self, fx):
        return "REFERENCE " + fx.id + "\n<think>\n"


def answer(content="", calls=None, reasoning=None, finish="stop"):
    message = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return {"id": "c", "object": "chat.completion", "model": "m", "choices": [{"index": 0, "message": message, "finish_reason": finish}]}


NO_CALL = answer("It is sunny.", reasoning=THOUGHT)
BROKEN_ARGS = answer(calls=[{"id": "call_1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": '}}],
                     reasoning=THOUGHT, finish="tool_calls")
OK_CALL = zoo.load_transcript(CLEAN, "tool-auto")["nonstream"]


def triage_run(monkeypatch, chat, raw=GOOD, stream_chat=None, props=200, reference=None, fx=None, stop_type="eos"):
    """Run one fixture: `chat` is the non-streamed answer, `stream_chat` the streamed one (default: the same)."""
    raw_calls = []

    def handler(request):
        path = request.url.path
        if path == "/props":
            return httpx.Response(props, json={"chat_template": "x"})
        if path == "/api/version":
            return httpx.Response(404)
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": "SERVER PROMPT"})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        if path == "/completion":
            raw_calls.append(json.loads(request.content))
            return raw if isinstance(raw, httpx.Response) else httpx.Response(200, json={"content": raw, "stop_type": stop_type})
        if json.loads(request.content)["stream"]:
            return httpx.Response(200, text=zoo.to_stream(stream_chat or chat))
        return httpx.Response(200, json=chat)

    monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    verdicts = asyncio.run(run([fx or BY_ID["tool-auto"]], "http://x/v1", "m", reference=reference or TriageReference()))
    return [(v.check, v.mode, v.outcome, v.detail) for v in verdicts if v.check.startswith("triage.")], raw_calls


def test_a_call_left_as_text_is_the_servers_fault_without_any_replay(monkeypatch):
    found, raw_calls = triage_run(monkeypatch, answer(GOOD))
    assert [(check, mode, outcome) for check, mode, outcome, _ in found] == [
        ("triage.content", "nonstream", "fail"), ("triage.content", "stream", "fail")]
    assert all(detail.startswith("serving") for *_, detail in found) and raw_calls == []


def test_broken_markup_in_content_is_the_models(monkeypatch):
    found, raw_calls = triage_run(monkeypatch, answer(GOOD.replace("</function>\n", "")))
    assert [(outcome, detail[:5]) for _, _, outcome, detail in found] == [("inconclusive", "model")] * 2 and raw_calls == []


def test_markup_is_not_triaged_when_the_server_was_right_to_leave_it(monkeypatch):
    none = dc.replace(BY_ID["tool-auto"], tool_choice="none", expect={"tool_call": "none"})
    assert triage_run(monkeypatch, answer(GOOD), fx=none) == ([], [])
    # Cut off by max_tokens: the chat finding is only inconclusive.
    assert triage_run(monkeypatch, answer(GOOD, finish="length")) == ([], [])
    # A text answer was expected (the user may have asked to see the syntax): call-shaped text is a correct answer.
    text_wanted = dc.replace(BY_ID["tool-auto"], expect={"tool_call": "none"})
    assert triage_run(monkeypatch, answer(GOOD), fx=text_wanted) == ([], [])


def test_triage_is_skipped_without_a_parser_for_the_template(monkeypatch):
    unparsed = TriageReference()
    unparsed.call_layout = None
    (found,), raw_calls = triage_run(monkeypatch, answer(GOOD), reference=unparsed)
    assert found[2] == "skipped" and "no reference parser" in found[3] and raw_calls == []


def test_replay_blames_the_server_only_for_the_same_generation(monkeypatch):
    (found,), raw_calls = triage_run(monkeypatch, NO_CALL)
    assert found[:3] == ("triage.replay", "replay", "warn") and found[3].startswith("serving")  # the chat finding was inconclusive
    assert len(raw_calls) == 1 and raw_calls[0]["prompt"] == "REFERENCE tool-auto\n<think>\n"   # the reference's prompt, not the server's
    (found,), _ = triage_run(monkeypatch, BROKEN_ARGS)
    assert found[2] == "fail" and found[3].startswith("serving")                                # the chat finding was a failure
    (found,), _ = triage_run(monkeypatch, NO_CALL, raw="something else\n</think>\n\n" + QWEN_CALL)
    assert found[2] == "skipped" and "different generations" in found[3]
    (found,), _ = triage_run(monkeypatch, NO_CALL, raw=THOUGHT + "\n</think>\n\nIt is sunny.")
    assert found[2] == "inconclusive" and found[3].startswith("model")
    (found,), _ = triage_run(monkeypatch, NO_CALL, stop_type="limit")
    assert found[2] == "inconclusive" and "token limit" in found[3]


def test_replay_is_skipped_when_it_cannot_be_trusted(monkeypatch):
    (found,), raw_calls = triage_run(monkeypatch, answer("It is sunny."))                        # no reasoning to compare
    assert found[2] == "skipped" and "no reasoning text" in found[3] and raw_calls == []
    (found,), raw_calls = triage_run(monkeypatch, NO_CALL, props=404)
    assert found[2] == "skipped" and "raw completion route" in found[3] and raw_calls == []
    options = TriageReference()
    options.template_options = {"enable_thinking": False}
    (found,), raw_calls = triage_run(monkeypatch, NO_CALL, reference=options)
    assert found[2] == "skipped" and "reference options" in found[3] and raw_calls == []
    for broken in (httpx.Response(500), httpx.Response(200, text="[" * 100000), httpx.Response(200, json=[1])):
        (found,), _ = triage_run(monkeypatch, NO_CALL, raw=broken)
        assert found[:3] == ("triage.replay", "replay", "skipped")


def test_no_replay_when_the_chat_route_did_return_a_call(monkeypatch):
    assert triage_run(monkeypatch, OK_CALL) == ([], [])
    # One mode got a usable call, so the chat route can return it: the other mode's finding is not replayed.
    assert triage_run(monkeypatch, NO_CALL, stream_chat=OK_CALL) == ([], [])
    # An answer cut off by max_tokens is unfinished, not lost; a raw run that finishes is another generation.
    assert triage_run(monkeypatch, answer("It is", reasoning=THOUGHT, finish="length")) == ([], [])
    assert triage_run(monkeypatch, {**BROKEN_ARGS, "choices": [{**BROKEN_ARGS["choices"][0], "finish_reason": "length"}]}) == ([], [])
    # A call to another offered tool is the model's choice; no parser renames a call.
    wrong = answer(calls=[{"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Paris"}'}}],
                   reasoning=THOUGHT, finish="tool_calls")
    auto = dc.replace(BY_ID["tool-named"], tool_choice=None)
    assert triage_run(monkeypatch, wrong, fx=auto) == ([], [])


@pytest.mark.skipif(not os.environ.get("PARITY_REFERENCE_DIR"), reason="needs the model's tokenizer files")
@pytest.mark.parametrize("schema, value", [
    ({"type": "string"}, "Paris"), ({"type": "string"}, " padded "), ({"type": "string"}, ""), ({"type": "string"}, "two\nlines"),
    ({"type": "string"}, "22"), ({"type": "string"}, '{"looks": "like json"}'), ({"type": "string"}, "été ☀"),
    ({"type": "string"}, "x</parameter>y"), ({"type": "integer"}, 22), ({"type": "number"}, 1.5), ({"type": "boolean"}, True),
    ({"type": "boolean"}, False), ({"type": "array"}, [1, "a", {"b": None}]), ({"type": "object"}, {"unit": "celsius", "wind": True}),
    ({"type": ["integer", "null"]}, None),
])
def test_parser_reads_back_what_the_real_template_writes(schema, value):
    from endpoint_parity.reference import Reference

    reference = Reference(Path(os.environ["PARITY_REFERENCE_DIR"]))
    assert reference.call_layout == "function"
    fx = dc.replace(BY_ID["tool-history-nested-args"], tools=tool({"v": schema, "w": {"type": "string"}}), messages=[
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "f", "arguments": json.dumps({"v": value, "w": "end"})}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"}])
    written = reference.prompt(fx).split("<|im_start|>assistant", 1)[1].split("<|im_end|>", 1)[0]
    assert parse_tool_calls(written, fx.tools, "function") == ([{"name": "f", "arguments": {"v": value, "w": "end"}}], [])


def test_deeply_nested_json_is_a_finding_not_a_crash(monkeypatch):
    deep = "[" * 100000

    def handler(request):
        if json.loads(request.content)["stream"]:
            return httpx.Response(200, text="data: " + deep + "\n\ndata: [DONE]\n\n")
        return httpx.Response(200, text=deep)

    monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    verdicts = asyncio.run(run([BY_ID["plain-chat"]], "http://x/v1", "m"))
    assert {v.mode for v in verdicts if v.outcome == "fail"} == {"nonstream", "stream"}


# --- explaining a prompt difference ---

from endpoint_parity import explain as explain_module
from endpoint_parity.explain import explain

EDGE = CORE.parent / "edge"
EVIDENCE = json.loads((Path(__file__).parent.parent / "docs" / "evidence" / "ollama-14493" / "prompts.json").read_text(encoding="utf-8"))
QWEN = ["<|im_start|>", "<|im_end|>", "<think>", "</think>", "<tool_call>", "</tool_call>", "<tool_response>", "</tool_response>"]
OPEN = "<|im_start|>assistant\n<think>\n"


def only(lines, *wanted):
    """Exactly one line, containing every wanted part."""
    assert len(lines) == 1 and all(part in lines[0] for part in wanted), lines
    return True


def test_explain_names_the_plans_three_examples():
    assert explain("<s>hi", "<s>hi") == []
    assert only(explain("<s>hi", "<s><s>hi", bos="<s>"), "double BOS at position 0")
    assert "does not have '<s>', the server's prompt has" in explain("hi", "<s>hi", bos="<s>")[0]
    assert "reference has '<s>', the server's prompt does not" in explain("<s>hi", "hi", bos="<s>")[0]
    assert not any("BOS" in line for line in explain("<s><s>a", "<s><s>b", bos="<s>"))  # both doubled: not the difference

    want = "<|im_start|>user\nhi<|im_end|>\n<|im_start|>assistant\n"
    lines = explain(want, want.removesuffix("<|im_start|>assistant\n"), generation_prompt="<|im_start|>assistant\n")
    assert lines[0] == ("generation prompt missing: the reference ends with '<|im_start|>assistant\\n', "
                        "the server's prompt ends with '<|im_start|>user\\nhi<|im_end|>\\n'")
    # The server opened the turn and wrote more after it: that is not "missing".
    [after] = [l for l in explain(want, want + "<think>\n", generation_prompt="<|im_start|>assistant\n") if "generation prompt" in l]
    assert after.startswith("the reference ends with the generation prompt") and after.endswith("the server's prompt ends with '>\\n<|im_start|>assistant\\n<think>\\n'")
    assert not any("generation prompt" in line for line in explain(want, want.replace("hi", "ho"), generation_prompt="<|im_start|>assistant\n"))

    messages = [{"role": "user", "content": "weather?"}, {"role": "assistant", "content": None},
                {"role": "tool", "content": '{"temperature_c": 22}'}]
    want = 'weather?<tool_response>\n{"temperature_c": 22}\n</tool_response>'
    lines = explain(want, "weather?<tool_response>\n\n</tool_response>", messages=messages)
    assert lines[0] == "the content of message 3 (tool) is in the reference prompt but not, as written, in the server's"
    parts = [{"role": "tool", "content": [{"type": "text", "text": "22 degrees"}]}]
    assert "message 1 (tool)" in explain("<r>22 degrees</r>", "<r></r>", messages=parts)[0]
    # Content the reference prompt does not hold either is not reported as missing from the server's.
    assert not any("content of message" in l for l in explain("<r>a</r>", "<r>b</r>", messages=parts))


def test_explain_tells_escaping_spacing_and_moved_text_apart():
    assert only(explain('<tools>{"d": "a < b & c"}</tools>', '<tools>{"d": "a \\u003c b \\u0026 c"}</tools>'),
                'the server writes "&" as \\u0026, "<" as \\u003c')
    assert explain('one\ntwo\nx {"a": {"b": 1}} y', 'one\ntwo\nx {"a":{"b":1}} y') == [
        "whitespace differs; first on line 3: reference has ' {\"b\": ', server has '{\"b\":'"]
    # A control character is not whitespace.
    assert "whitespace" not in explain('{"a": 1}', '{"a": 1}\x1f')[0]
    # A key moved and, far away, a value changed: two lines, one each.
    want = '{"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}\n' + "padding " * 5 + "unit celsius"
    got = '{"type": "object", "required": ["city"], "properties": {"city": {"type": "string"}}}\n' + "padding " * 5 + "unit kelvin"
    lines = explain(want, got)
    assert lines == ["text is in a different place in 1 case(s) (for example a reordered JSON key); first: "
                     "'required\": [\"city\"]' from line 1 of the reference",
                     "line 2: reference has 'celsius', server has 'kelvin'"], lines
    # Line numbers are counted in the reference, also when the server's prompt has more lines before the change.
    same = "a line that is the same in both prompts\n"
    assert explain("a\n" + same + "unit celsius", "a\nextra\nextra\n" + same + "unit kelvin")[-1] == "line 3: reference has 'celsius', server has 'kelvin'"
    # Swapped values and scrambled words did not move: the same pieces in another order are another text.
    pad = "\nsome long padding text that is equal on both sides\n"
    for want, got in (('{"a": 1, "b": 2}' + pad + "[]", "{}" + pad + '["a": 2, "b": 1]'),
                      ("The soup is (not hot)." + pad + "[]", "The soup is ()." + pad + "[hot not]")):
        assert not any("different place" in l for l in explain(want, got))
    # Two tools each had a key moved: each deletion pairs with the insertion nearest to it, and nothing is left over.
    tool = '{"name": "%s", "parameters": {"properties": {"city": {"type": "string"}}, "required": ["city"]}}'
    moved = '{"name": "%s", "parameters": {"required": ["city"], "properties": {"city": {"type": "string"}}}}'
    assert only(explain(tool % "a" + "\n" + tool % "b", moved % "a" + "\n" + moved % "b"), "different place in 2 case(s)")
    # An escape that does not decode to the reference text is not called escaping.
    assert "the server writes" not in explain('"a < b"', '"a \\u003e b"')[0]


def test_explain_counts_special_tokens_and_groups_a_rewritten_sentence():
    lines = explain("<think>\nplan\n</think>\n\n<tool_call>", "<think>\nplan<tool_call>", markers=QWEN)
    assert lines[0] == "</think> appears 1 times in the reference and 0 in the server's prompt"
    # Five changed words in one sentence are one difference, not five.
    assert only(explain("You have access to the following functions:", "You may call one or more functions now:"), "line 1")


def test_explain_is_bounded():
    want = "\n".join(f"line {i} says alpha and then some more words to keep the differences apart" for i in range(40))
    lines = explain(want, want.replace("alpha", "beta"))
    assert len(lines) == explain_module._LIMIT + 1 and lines[-1] == "and 32 more differences"
    # Lines that come first (here two special-token counts) take their share of the limit.
    lines = explain(want + "<a><b>", want.replace("alpha", "beta"), markers=["<a>", "<b>"])
    assert len(lines) == explain_module._LIMIT + 1 and lines[-1] == "and 35 more differences"
    # Too many lines to compare: the first difference only.
    many = "x\n" * 600
    assert only(explain(many + "a", "y\n" + many + "b"), "first difference at 0")
    # A long prompt with a small change in the middle is still explained: equal lines at both ends cost nothing.
    long = "".join(f"line {i}\n" for i in range(5000))
    assert explain(long, long.replace("line 2500\n", "line 2500 changed\n")) == ["line 2501: reference has '', server has ' changed'"]
    assert explain("a\nb\n", "a\nb\nc\n") == ["line 3: reference has '', server has 'c\\n'"]
    assert explain("a\nb\nc\n", "c\n") == ["line 1: reference has 'a\\nb\\n', server has ''"]
    assert explain("x\ny\nx\n", "x\n") in (["line 1: reference has 'x\\ny\\n', server has ''"], ["line 2: reference has 'y\\nx\\n', server has ''"])


def test_explain_stays_fast_on_repetitive_prompts():
    import time

    tools = "\n".join('{"name": "tool_%d", "parameters": {"properties": {"city": {"type": "string"}, "date": {"type": "string"}}, '
                      '"required": ["city", "date"]}}' % i for i in range(300))
    moved = tools.replace('"properties": {"city": {"type": "string"}, "date": {"type": "string"}}, "required": ["city", "date"]',
                          '"required": ["city", "date"], "properties": {"city": {"type": "string"}, "date": {"type": "string"}}')
    long_list = '{"hours": [' + ", ".join(map(str, range(3000))) + "]}"
    started = time.monotonic()
    assert "different place in 300 case(s)" in explain(tools, moved)[0]
    assert only(explain("a " * 4000, "b " * 4000), "line 1: reference has 'a a a")
    assert explain("\n".join(f"line {i} alpha" for i in range(400)), "\n".join(f"line {i} beta" for i in range(400)))
    assert only(explain(long_list, long_list.replace(", ", ",")), "whitespace differs; first on line 1")
    assert time.monotonic() - started < 10  # each of these took minutes before the work was bounded


def test_explain_on_the_prompts_measured_for_ollama_issue_14493():
    history, last = EVIDENCE["think-history"], EVIDENCE["call-last"]
    # Bug 3, old release: the reasoning is not closed before the call. Fixed in the current release.
    assert "</think> appears 1 times in the reference and 0 in the server's prompt" in explain(
        history["ref_genprompt"], history["ollama_old"], markers=QWEN)
    assert history["llamacpp"] == history["ref_genprompt"]
    assert compare_prompts(history["ref_genprompt"], history["ollama_new"])[0] == "warn"  # key order only
    assert history["ollama_new"].count("</think>") == 1
    # Bug 4, both releases: a conversation that ends with a tool call gets no new assistant turn.
    for server in ("ollama_old", "ollama_new"):
        lines = explain(last["ref_genprompt"], last[server], markers=QWEN, generation_prompt=OPEN)
        assert lines[0].startswith("generation prompt missing") and any(line.startswith("<|im_end|> appears 3 times") for line in lines)
    # With a tool result after the call, both releases open the new turn.
    assert history["ollama_old"].endswith(OPEN) and history["ollama_new"].endswith(OPEN)


def test_compare_prompts_explains_a_failure():
    outcome, detail = compare_prompts("<s>hi", "<s><s>hi", bos="<s>")
    assert (outcome, detail) == ("fail", "double BOS at position 0: the server's prompt starts with '<s>' twice")
    assert all(compare_prompts(a, b)[1] for a, b in [("a", "b"), ("a b", "a  b"), ("a", ""), ("", "a")])


def test_render_refusal_reports_the_servers_own_words(monkeypatch):
    def handler(request):
        if request.url.path == "/props":
            return httpx.Response(200, json={"chat_template": "x"})
        if request.url.path == "/apply-template":
            return httpx.Response(400, json={"error": {"message": "Cannot continue an assistant message that contains tool calls."}})
        return chat_ok(request)

    monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    verdicts = asyncio.run(run([BY_ID["plain-chat"]], "http://x/v1", "m", reference=FakeReference()))
    [refused] = [v for v in verdicts if v.check == "parity.render_failed"]
    assert refused.outcome == "skipped" and "HTTP 400" in refused.detail and "Cannot continue an assistant message" in refused.detail


def test_said_leaves_the_password_of_the_base_url_out():
    from endpoint_parity.parity import said

    request = httpx.Request("POST", "http://user:hunter2@x/tokenize")
    with pytest.raises(httpx.HTTPStatusError) as refused:
        httpx.Response(404, text="no such route", request=request).raise_for_status()
    assert "hunter2" in str(refused.value)  # httpx's own message carries it
    assert said(refused.value) == "HTTP 404: no such route"
    error = httpx.ConnectError("All connection attempts failed for 'http://user:hunter2@127.0.0.1:9/tokenize'")
    assert said(error) == "ConnectError: All connection attempts failed for 'http://127.0.0.1:9/tokenize'"


@pytest.mark.parametrize("refused", ["/apply-template", "/tokenize"])
@pytest.mark.parametrize("how", ["404", "no connection"])
def test_a_refused_render_or_tokenize_route_keeps_the_password_out_of_the_verdicts(monkeypatch, refused, how):
    def handler(request):
        path = request.url.path
        if path == refused:
            if how == "404":
                return httpx.Response(404, text="not here")
            raise httpx.ConnectError(f"cannot reach http://user:hunter2@x{path}", request=request)
        if path == "/props":
            return httpx.Response(200, json={"chat_template": "x"})
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": "PROMPT plain-chat"})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": [6, 10]})
        return chat_ok(request)

    monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    verdicts = asyncio.run(run([BY_ID["plain-chat"]], "http://user:hunter2@x/v1", "m", reference=FakeReference()))
    failed = "parity.render_failed" if refused == "/apply-template" else "parity.tokenize_failed"
    assert [v.check for v in verdicts if v.mode == "render"][-1] == failed
    assert not [v for v in verdicts if "hunter2" in v.detail]


def test_edge_fixture_sends_no_chat_request(monkeypatch, tmp_path):
    [fx] = load_dir(EDGE)
    assert fx.id == "tool-call-last" and fx.modes == () and fx.messages[-1]["tool_calls"]
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0"})
        if request.url.path == "/props":
            return httpx.Response(404)
        return httpx.Response(200, json={"_debug_info": {"rendered_template": "PROMPT tool-call-last"}})

    monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    verdicts = asyncio.run(run([fx], "http://x/v1", "m", reference=FakeReference(), record_dir=tmp_path))
    assert [(v.mode, v.check, v.outcome) for v in verdicts] == [("render", "parity.prompt", "pass")]
    assert paths.count("/v1/chat/completions") == 1 and list(tmp_path.iterdir()) == []  # the one request is the render
    assert asyncio.run(run([fx], "http://x/v1", "m")) == []  # without a reference there is nothing to do, and nothing is sent


def test_modes_must_still_be_known(tmp_path):
    from endpoint_parity.fixture import FixtureError, load

    path = tmp_path / "f.yaml"
    path.write_text("id: f\ndescription: d\nmessages: [{role: user, content: hi}]\nmodes: [batch]\n", encoding="utf-8")
    with pytest.raises(FixtureError):
        load(path)
    path.write_text("id: f\ndescription: d\nmessages: [{role: user, content: hi}]\n", encoding="utf-8")
    assert load(path).modes == ("nonstream", "stream")


@pytest.mark.skipif(not os.environ.get("PARITY_REFERENCE_DIR"), reason="set PARITY_REFERENCE_DIR to a tokenizer directory")
def test_real_reference_closes_a_final_tool_call_and_knows_its_generation_prompt():
    from endpoint_parity.reference import Reference

    # Thinking on, as the evidence was rendered: the 4B template has it on by default, the 0.8B one off.
    reference = Reference(Path(os.environ["PARITY_REFERENCE_DIR"]), enable_thinking=True)
    [fx] = load_dir(EDGE)
    assert reference.prompt(fx) == EVIDENCE["call-last"]["ref_genprompt"]
    assert reference.prompt(fx).endswith("</tool_call><|im_end|>\n" + OPEN)
    context = reference.context(fx)
    assert context["generation_prompt"] == OPEN and set(QWEN) <= set(context["markers"])
    assert reference.prompt(BY_ID["tool-history-reasoning"]) == EVIDENCE["think-history"]["ref_genprompt"]
    # A text prefill is still continued, and its context still names the generation prompt.
    prefill = dataclasses.replace(BY_ID["plain-chat"], messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "Sure"}])
    assert reference.prompt(prefill).endswith("Sure") and reference.context(prefill)["generation_prompt"] == OPEN


def test_prompt_only_sends_no_chat_request(monkeypatch, capsys):
    bodies = []

    def handler(request):
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0"})
        if request.url.path == "/props":
            return httpx.Response(404)
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"_debug_info": {"rendered_template": "PROMPT plain-chat"}})

    monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    verdicts = asyncio.run(run([BY_ID["plain-chat"]], "http://x/v1", "m", reference=FakeReference(), prompt_only=True))
    assert [(v.check, v.outcome) for v in verdicts] == [("parity.prompt", "pass")]
    assert len(bodies) == 1 and bodies[0]["_debug_render_only"] is True
    assert main(["check", "--base-url", "http://x/v1", "--model", "m", "--prompt-only"]) == 2
    assert "--prompt-only needs --reference" in capsys.readouterr().err


class ContextReference(FakeReference):
    def prompt(self, fx):
        return "<s>" + "".join(str(m["content"]) for m in fx.messages) + "GEN"

    def context(self, fx):
        return {"bos": "<s>", "generation_prompt": "GEN", "markers": ["<m>"]}


def test_parity_check_passes_the_fixture_and_the_reference_context_to_the_explanation(monkeypatch):
    fx = BY_ID["plain-chat"]
    text = "".join(str(m["content"]) for m in fx.messages)

    def detail(server_prompt):
        def handler(request):
            if request.url.path == "/api/version":
                return httpx.Response(200, json={"version": "0"})
            if request.url.path == "/props":
                return httpx.Response(404)
            return httpx.Response(200, json={"_debug_info": {"rendered_template": server_prompt}})

        monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                            lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
        [v] = asyncio.run(run([fx], "http://x/v1", "m", reference=ContextReference(), prompt_only=True))
        return v.detail

    assert detail("<s><s>" + text + "GEN") == "double BOS at position 0: the server's prompt starts with '<s>' twice"
    assert detail("<s>" + text).startswith("generation prompt missing: the reference ends with 'GEN'")
    assert "<m> appears 0 times in the reference and 1 in the server's prompt" in detail("<s>" + text + "<m>GEN")
    assert f"the content of message {len(fx.messages)} (user) is in the reference prompt" in detail("<s>GEN")


def test_cli_prompt_only_and_fixtures_without_modes(monkeypatch, capsys, tmp_path):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0"})
        if request.url.path == "/props":
            return httpx.Response(404)
        if json.loads(request.content).get("_debug_render_only"):
            return httpx.Response(200, json={"_debug_info": {"rendered_template": "PROMPT plain-chat"}})
        answer = zoo.load_transcript(CLEAN, "plain-chat")["nonstream"]
        return httpx.Response(200, text=zoo.to_stream(answer)) if json.loads(request.content)["stream"] else httpx.Response(200, json=answer)

    monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr("endpoint_parity.reference.Reference", lambda directory, **options: FakeReference())
    monkeypatch.setattr(FakeReference, "tokenizer", type("T", (), {"chat_template": "x"}), raising=False)
    base = ["check", "--base-url", "http://x/v1", "--model", "m", "--only", "plain-chat"]
    monkeypatch.chdir(tmp_path)
    (tmp_path / "r").mkdir()  # --reference must name a directory
    assert main(base + ["--reference", "r", "--prompt-only"]) == 0
    assert paths.count("/v1/chat/completions") == 1  # the render request only
    paths.clear()
    assert main(base + ["--reference", "r"]) == 0
    assert paths.count("/v1/chat/completions") == 3  # two chat modes and the render
    # Without a reference a fixture that sends no chat request cannot be checked: say so instead of an empty report.
    capsys.readouterr()
    assert main(["check", "--base-url", "http://x/v1", "--model", "m", "--fixtures", str(EDGE)]) == 2
    captured = capsys.readouterr()
    assert "error: prompt-only fixtures need --reference, not run: tool-call-last" in captured.err
    assert captured.out == ""  # and no empty report
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    for source in (EDGE / "tool-call-last.yaml", CORE / "plain-chat.yaml"):
        (mixed / source.name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    assert main(["check", "--base-url", "http://x/v1", "--model", "m", "--fixtures", str(mixed)]) == 0
    captured = capsys.readouterr()
    assert "note: prompt-only fixtures need --reference, not run: tool-call-last" in captured.err and "1 fixtures" in captured.out
    # A reference without a chat template is a setup error, whatever the first fixture is.
    monkeypatch.setattr(FakeReference, "tokenizer", type("T", (), {"chat_template": None}), raising=False)
    assert main(base + ["--reference", "r"]) == 2
    assert "no chat template" in capsys.readouterr().err


def test_reference_context_with_a_stub_tokenizer():
    from endpoint_parity.reference import Reference

    class Tokenizer:
        bos_token = "<s>"

        def get_added_vocab(self):
            return {"<b>": 2, "<a>": 1}

        def apply_chat_template(self, messages, add_generation_prompt, **kw):
            if kw.get("refuse"):
                raise ValueError("no")
            return "<s>" + "|".join(str(m.get("content")) for m in messages) + ("GEN" if add_generation_prompt else "")

    reference = Reference.__new__(Reference)
    reference.tokenizer, reference.template_options = Tokenizer(), {}
    assert reference.context(BY_ID["plain-chat"]) == {"markers": ["<a>", "<b>"], "bos": "<s>", "generation_prompt": "GEN"}
    reference.template_options = {"refuse": True}  # the wording gets less specific; nothing raises
    assert reference.context(BY_ID["plain-chat"])["generation_prompt"] is None
    # A final assistant message with a tool call is finished, with or without text; one with text only is a prefill.
    reference.template_options = {}
    seen = {}
    Tokenizer.apply_chat_template = lambda self, messages, **kw: seen.update(kw) or ""
    call = {"id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}
    for content in (None, "", "Let me check."):
        reference.prompt(dc.replace(BY_ID["plain-chat"], messages=[{"role": "user", "content": "hi"},
                                                                   {"role": "assistant", "content": content, "tool_calls": [call]}]))
        assert (seen["add_generation_prompt"], seen["continue_final_message"]) == (True, False)
    reference.prompt(dc.replace(BY_ID["plain-chat"], messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "Sure"}]))
    assert (seen["add_generation_prompt"], seen["continue_final_message"]) == (False, True)


def test_explain_cases_the_mutation_run_found_untested():
    # A reference that does not end with the generation prompt (a prefill): nothing is said about it.
    assert explain("abc X", "abd X", generation_prompt="GP") == ["line 1: reference has 'abc', server has 'abd'"]
    # A BOS on one side only is reported once, and not again as a text difference.
    assert explain("hello\nworld", "<s>hello\nearth", bos="<s>") == [
        "BOS at position 0: the reference does not have '<s>', the server's prompt has",
        "line 2: reference has 'world', server has 'earth'"]
    # Text removed once and added twice: the nearer addition is the move, the farther one stays a difference.
    pad = "\n".join(f"line number {i} stays the same" for i in range(4))
    lines = explain(f"{pad}\nMOVED TEXT HERE\n{pad}\nmiddle\n{pad}\nend\n",
                    f"{pad}\n{pad}\nMOVED TEXT HERE\nmiddle\n{pad}\nend\nMOVED TEXT HERE\n")
    assert len(lines) == 2 and "different place in 1 case(s)" in lines[0] and lines[1].startswith("line 16: reference has ''")


# --- the upstream watch script ---

import importlib.util

_spec = importlib.util.spec_from_file_location("watch", Path(__file__).parent.parent / "tools" / "watch.py")
watch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(watch)


def test_watch_summarises_and_compares_rows(tmp_path, monkeypatch):
    from endpoint_parity.checks import Verdict
    verdicts = [Verdict("b", "render", "parity.prompt", "warn"), Verdict("a", "render", "parity.prompt", "fail", "x"),
                Verdict("c", "render", "parity.prompt", "pass")]
    assert watch.summarise(verdicts) == ("1 fail, 1 warn, 1 pass", "a: fail; b: warn")
    assert watch.changed("a: fail; b: warn", "a: warn; c: fail") == "a: fail to warn; b: warn to pass; c: pass to fail"
    assert watch.changed("a: fail", "a: fail") == "nothing" and watch.changed("", "") == "nothing"
    monkeypatch.setattr(watch, "LOG", tmp_path / "WATCH.md")
    assert watch.rows() == []
    watch.LOG.write_text("# Upstream watch\n\n" + watch.HEADER + "| v1.2.3 | 2026-01-01 00:00 | 2026-01-02 00:00 | qwen3.5 | 1 fail | a: fail | first row |\n",
                         encoding="utf-8")
    assert watch.rows() == [["v1.2.3", "2026-01-01 00:00", "2026-01-02 00:00", "qwen3.5", "1 fail", "a: fail", "first row"]]


def test_watch_log_in_the_repository_is_readable_by_the_script():
    rows = watch.rows()
    assert [row[0] for row in rows][:4] == ["v0.17.4", "v0.17.5", "v0.17.6", "v0.17.7"] and all(len(row) == 7 for row in rows)
    last = {}  # the previous row of each renderer
    for row in rows:
        before = last.get(row[3])
        assert row[6] == ("first row" if before is None else watch.changed(before[5], row[5]))
        last[row[3]] = row
    assert watch.HEADER.splitlines()[0] in watch.LOG.read_text(encoding="utf-8")


def _watch_main(monkeypatch, tmp_path, argv, outcomes, check="parity.prompt"):
    """Run watch.main with the download, the release and the reference replaced; return its exit code."""
    from endpoint_parity.checks import Verdict
    fixtures = [f.id for f in FIXTURES]
    verdicts = [Verdict(f, "render", check, outcomes.get(f, "pass"), "why") for f in fixtures]
    monkeypatch.setattr(watch, "LOG", tmp_path / "WATCH.md")
    monkeypatch.setattr(watch, "release", lambda tag: {"tag_name": tag or "v9.9.9", "published_at": "2026-01-01T00:00:00Z", "assets": []})
    monkeypatch.setattr(watch, "fetch", lambda info, directory: directory / "ollama")
    monkeypatch.setattr(watch, "stand_in", lambda work: work / "tiny.gguf")
    monkeypatch.setattr(watch, "Reference", lambda path: None)
    monkeypatch.setattr(watch, "render_all", lambda *args: verdicts)
    monkeypatch.setattr(sys, "argv", ["watch.py", "--reference", "r", "--work", str(tmp_path / "work"), *argv])
    return watch.main()


def test_watch_main_writes_one_row_per_release_and_renderer(monkeypatch, tmp_path, capsys):
    assert _watch_main(monkeypatch, tmp_path, ["--tag", "v1.0.0"], {"tool-auto": "fail"}) == 0
    assert _watch_main(monkeypatch, tmp_path, ["--tag", "v1.0.0"], {}) == 0  # already logged: skipped
    assert "already in WATCH.md" in capsys.readouterr().out and len(watch.rows()) == 1
    assert _watch_main(monkeypatch, tmp_path, ["--tag", "v1.0.0", "--renderer", "other"], {"tool-named": "warn"}) == 0
    assert _watch_main(monkeypatch, tmp_path, ["--tag", "v1.1.0"], {}) == 0
    assert _watch_main(monkeypatch, tmp_path, ["--tag", "v1.1.0", "--again"], {}) == 0
    rows = watch.rows()
    assert [(r[0], r[3], r[4], r[6]) for r in rows] == [
        ("v1.0.0", "qwen3.5", "1 fail, 12 pass", "first row"),
        ("v1.0.0", "other", "1 warn, 12 pass", "first row"),
        ("v1.1.0", "qwen3.5", "13 pass", "tool-auto: fail to pass"),  # compared with the qwen3.5 row, not the row above
        ("v1.1.0", "qwen3.5", "13 pass", "nothing"),
    ]


def test_watch_main_writes_nothing_when_a_render_failed(monkeypatch, tmp_path, capsys):
    with pytest.raises(SystemExit, match="only 0 fixtures were rendered"):
        _watch_main(monkeypatch, tmp_path, ["--tag", "v1.0.0"], {}, check="parity.render_failed")
    assert not watch.LOG.exists() and "parity.render_failed: why" in capsys.readouterr().out


def test_watch_says_when_the_fixture_set_changed(monkeypatch, tmp_path):
    watch_log = tmp_path / "WATCH.md"
    watch_log.write_text(watch.HEADER + "| v1.0.0 | 2026-01-01 00:00 | 2026-01-02 00:00 | qwen3.5 | 1 fail, 2 pass | a: fail | first row |\n", encoding="utf-8")
    assert watch.total("1 fail, 2 pass") == 3 and watch.total("13 pass") == 13
    assert _watch_main(monkeypatch, tmp_path, ["--tag", "v1.1.0"], {}) == 0
    assert watch.rows()[-1][6] == "the fixture set changed (3 to 13 fixtures)"


def test_watch_fetch_refuses_a_wrong_checksum_and_keeps_no_partial_file(monkeypatch, tmp_path):
    def download(url, target):
        Path(target).write_bytes(b"not the release")
    monkeypatch.setattr(watch.urllib.request, "urlretrieve", download)
    info = {"tag_name": "v1.0.0", "assets": [{"name": watch.ASSET, "browser_download_url": "http://x", "digest": "sha256:" + "0" * 64}]}
    with pytest.raises(SystemExit, match="checksum"):
        watch.fetch(info, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_fixture_id_may_not_break_a_report_table(tmp_path):
    from endpoint_parity.fixture import FixtureError, load
    path = tmp_path / "a|b.yaml"
    path.write_text("id: 'a|b'\ndescription: d\nmessages: [{role: user, content: hi}]\n", encoding="utf-8")
    with pytest.raises(FixtureError, match="may only have"):
        load(path)


# --- client-compat warnings: legal streams that a named client mishandles ---

import re
import time


def stream(*deltas, finish="tool_calls"):
    """An event stream with one chunk per delta, then the finish chunk and [DONE]."""
    out = ["data: " + json.dumps({"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": d, "finish_reason": None}]}) + "\n\n" for d in deltas]
    return "".join(out) + 'data: {"object":"chat.completion.chunk","choices":[{"index":0,"delta":{},"finish_reason":"%s"}]}\n\ndata: [DONE]\n\n' % finish


def call(index=0, **fields):
    """One tool-call delta entry; name= and arguments= go into its function object."""
    fn = {k: fields.pop(k) for k in ("name", "arguments") if k in fields}
    return {"tool_calls": [{"index": index, **fields, **({"function": fn} if fn else {})}]}


def warnings(raw):
    return [v.rule for v in sse.reassemble(raw).violations]


ROLE = {"role": "assistant", "content": ""}
START = call(id="c1", type="function", name="f", arguments="")


@pytest.mark.parametrize("fault", sorted(zoo.COMPAT_FAULTS))
def test_each_compat_fault_gives_its_warning_and_the_same_message(fault):
    rule = zoo.COMPAT_FAULTS[fault][0]
    clean = sse.reassemble(zoo.load_transcript(CLEAN, "tool-parallel")["stream"])
    broken = sse.reassemble(zoo.load_transcript(CLEAN, "tool-parallel", fault)["stream"])
    assert clean.violations == []
    assert {v.rule for v in broken.violations} == {rule}
    assert len(broken.violations) == (1 if rule in ("C003", "C009", "C010") else 2)  # once per call or per stream, never once per chunk
    want = json.loads(json.dumps(clean.message))
    for tool_call in want["tool_calls"]:
        if fault == "no-id":
            tool_call["id"] = None
        if fault == "index-from-one":
            tool_call["index"] += 1
    assert broken.message == want and broken.finish_reason == clean.finish_reason


def test_compat_warning_names_the_client_links_the_source_and_never_fails(capsys):
    verdicts = check("name-repeated", only={"tool-parallel"})
    assert found(verdicts) == {("tool-parallel", "stream", "stream.C001", "warn")}
    detail = next(v.detail for v in verdicts if v.check == "stream.C001")
    assert "openai-python 3.62.2" in detail and "langchain-core 1.8.5" in detail
    assert "https://github.com/openai/openai-python/blob/d1cf8971c47a24dc5f9165f080cefa3326b479df/" in detail
    with zoo.running(CLEAN, "name-repeated") as url:
        assert main(["check", "--base-url", url, "--model", "zoo"]) == 0  # a warning is not a failure
    assert "stream.C001" in capsys.readouterr().out


def test_every_rule_has_a_source():
    assert set(sse.RULES) == set(sse.BASIS) | set(sse.COMPAT) and not set(sse.BASIS) & set(sse.COMPAT)
    assert {r for r, (severity, _) in sse.RULES.items() if severity == "spec"} == set(sse.BASIS)
    pinned = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/blob/[0-9a-f]{40}/\S+#L\d+(-L\d+)?$")
    for kind, _, url in sse.BASIS.values():
        assert kind in ("stated", "inferred") and pinned.match(url), url
    for rule, sources in sse.COMPAT.items():
        assert sources, rule
        for client, effect, url in sources:
            assert re.search(r"\d+\.\d+", client) and effect and pinned.match(url), (rule, url)
        assert all(client in sse.describe(rule) and url in sse.describe(rule) for client, _, url in sources)


def test_shapes_no_client_was_shown_to_mishandle_give_no_warning():
    whole = call(id="c1", type="function", name="f", arguments='{"a": 1}')
    assert warnings(stream(ROLE, whole)) == []  # a whole call in one delta
    assert warnings(stream({**ROLE, **whole})) == []  # role, content and the call together
    usage = 'data: {"object":"chat.completion.chunk","choices":[],"usage":{"total_tokens":3}}\n\n'
    assert warnings(stream(ROLE, START).replace("data: [DONE]", usage.strip() + "\n\ndata: [DONE]")) == []
    assert warnings(stream(ROLE, {"content": "hi"}, finish="stop")) == []
    assert warnings(stream(ROLE, START, call(arguments="{}"), call(arguments=""))) == []
    two = (ROLE, START, call(arguments="{}"), call(1, id="c2", type="function", name="g", arguments=""), call(1, arguments="{}"))
    assert warnings(stream(*two)) == []
    assert warnings(stream(ROLE, {"reasoning_content": "hm"}, START)) == []
    assert warnings('data: {"error": {"message": "boom"}}\n\ndata: [DONE]\n\n') == []  # no delta at all: nothing to say about role


def test_compat_rules_at_their_edges():
    late = call(1, id="c2", type="function", name="g", arguments="")
    assert warnings(stream(ROLE, late)) == ["C003"]  # only index 1
    assert warnings(stream(ROLE, late, START)) == ["C003"]  # 1 then 0: reported once
    assert warnings(stream(ROLE, START, call(2, id="c3", type="function", name="h", arguments=""))) == ["C003"]  # a gap
    # C006: no name key, a null name, a blank name; each on the first delta only.
    for first in (call(id="c1", type="function", arguments=""), call(id="c1", type="function", name=None, arguments=""),
                  call(id="c1", type="function", name="", arguments="")):
        assert warnings(stream(ROLE, first, call(name="f", arguments="{}"))) == ["C006"]
    assert warnings(stream(ROLE, call(id="c1", type="function", name=" ", arguments="{}"))) == ["C006"]  # whitespace only
    assert warnings(stream(ROLE, START, call(arguments="{}"))) == []  # no name on a LATER delta is normal
    # An id that never comes is C007; one that comes late is C008; never both.
    assert warnings(stream(ROLE, call(type="function", name="f", arguments="{}"))) == ["C007"]
    assert warnings(stream(ROLE, call(type="function", name="f", arguments=""), call(id="c1", arguments="{}"))) == ["C008"]
    assert warnings(stream(ROLE, call(id="", type="function", name="f", arguments="{}"))) == ["C007"]  # "" is no id
    # A type on any delta of the call is enough.
    assert warnings(stream(ROLE, call(id="c1", name="f", arguments=""), call(type="function", arguments="{}"))) == []
    # A repeated id or name with a DIFFERENT value is the spec rule, not the compat one.
    assert warnings(stream(ROLE, START, call(id="c9", arguments="{}"))) == ["S009"]
    assert warnings(stream(ROLE, START, call(id="c1", name="f", arguments="{}"))) == ["C002", "C001"]
    assert warnings(stream(ROLE, call(-1, id="c1", type="function", name="f", arguments="{}"))) == ["C003"]  # a negative index
    assert warnings(stream(ROLE, START, {"tool_calls": [{"index": 0, "function": {}}]}, call(arguments="{}"))) == []  # an empty function object is one
    # A bare continuation without a function object.
    assert warnings(stream(ROLE, START, {"tool_calls": [{"index": 0}]}, call(arguments="{}"))) == ["C004"]
    # Interleaving: 0, 1, 0 warns; 0, 0, 1, 1 does not.
    second = call(1, id="c2", type="function", name="g", arguments="")
    assert warnings(stream(ROLE, START, second, call(arguments="{}"), call(1, arguments="{}"))) == ["C009"]
    # The role may come on any delta; a role of "" is no role.
    assert warnings(stream({"content": "hi"}, {"role": "assistant"}, finish="stop")) == []
    assert warnings(stream({"role": "", "content": "hi"}, finish="stop")) == ["C010"]


def test_no_saved_transcript_or_evidence_file_holds_a_home_directory():
    root = Path(__file__).parent.parent
    files = [p for d in ("zoo/transcripts", "docs/evidence") for p in sorted((root / d).rglob("*")) if p.is_file()]
    assert len(files) > 100
    assert [str(p.relative_to(root)) for p in files if any(s in p.read_bytes() for s in (b"/Users/", b"/home/"))] == []


RECORDED_WARNINGS = {
    "clean": [],
    "llamacpp-1.1.0-qwen3.5-4b-q4_k_m": [],
    "llamacpp-1.1.0-skip-chat-parsing-qwen3.5-4b-q4_k_m": [],
    "llamacpp-b12774-gpt-oss-20b-mxfp4": [],
    "ollama-0.40.19-qwen3.5-4b": [],
}


def test_recorded_servers_and_their_compat_warnings():
    """What the recorded real streams trigger. A change here is a finding, not a formality."""
    seen = {}
    for directory in sorted(CLEAN.parent.iterdir()):
        rules = set()
        for path in sorted(directory.glob("*.json")):
            raw = zoo.load_transcript(directory, path.stem)["stream"]
            rules |= {v.rule for v in sse.reassemble(raw).violations}
        seen[directory.name] = sorted(rules)
    assert seen == RECORDED_WARNINGS


def test_ten_thousand_chunks_validate_fast():
    raw = zoo.load_transcript(CLEAN, "tool-parallel")["stream"].replace("data: [DONE]\n\n", "")
    per_stream = len(sse.data_events(raw))
    body = raw * (10_000 // per_stream + 1)
    assert len(sse.data_events(body)) >= 10_000
    started = time.perf_counter()
    result = sse.reassemble(body)
    assert time.perf_counter() - started < 2.0  # measured: about 0.02 s; the bound only catches a quadratic slip
    assert result.message["tool_calls"]


def test_rules_document_is_up_to_date():
    spec = importlib.util.spec_from_file_location("rules_table", Path(__file__).parent.parent / "tools" / "rules_table.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.OUT.read_text(encoding="utf-8") == module.table(), "run: uv run python tools/rules_table.py"


def test_interleaved_fault_keeps_every_chunk_when_the_calls_differ_in_length():
    body = {"choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "f", "arguments": json.dumps({"text": "x" * 80})}},  # the longer call first
        {"id": "b", "type": "function", "function": {"name": "g", "arguments": '{"city": "Paris"}'}}]}}]}
    clean = zoo.to_stream(body)
    mixed = zoo.FAULTS["interleaved"]({"stream": clean})["stream"]
    assert sse.reassemble(mixed).message == sse.reassemble(clean).message
    assert warnings(mixed) == ["C009"] and sorted(sse.data_events(mixed)) == sorted(sse.data_events(clean))


# --- found by the week-6 review ---

def test_object_field_must_name_a_chunk():
    plain = 'data: {"choices":[{"index":0,"delta":{"role":"assistant","content":"hi"},"finish_reason":"stop"}]}\n\n'
    wrong = plain.replace('{"choices"', '{"object":"chat.completion","choices"')
    assert warnings(plain.replace('"stop"', "null") + plain + "data: [DONE]\n\n") == ["S011"]  # missing; once per stream
    assert warnings(wrong + "data: [DONE]\n\n") == ["S011"]
    assert sse.RULES["S011"][0] == "spec" and "S011" in sse.BASIS


def test_wrong_types_are_S010_also_when_the_value_is_falsy():
    def chunk(**choice):
        return "data: " + json.dumps({"object": "chat.completion.chunk", "choices": [{"index": 0, **choice}]}) + "\n\n"

    def top(choices):
        return "data: " + json.dumps({"object": "chat.completion.chunk", "choices": choices}) + "\n\n"

    end = chunk(delta={}, finish_reason="stop") + "data: [DONE]\n\n"
    role = chunk(delta={"role": "assistant"})
    for bad in (top({}), top(0), top(False), chunk(delta=[]), chunk(delta=0), chunk(delta={"content": []}),
                chunk(delta={"content": 0}), chunk(delta={"content": False}), chunk(delta={"tool_calls": {}}),
                chunk(delta={"tool_calls": 0}), chunk(delta={}, finish_reason=0), chunk(delta={}, finish_reason=False),
                chunk(delta={"role": 0}), chunk(delta={"role": []})):
        assert warnings(role + bad + end) == ["S010"], bad
    whole = {"index": 0, "id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
    for key, value in (("id", 0), ("id", []), ("type", 0), ("type", []), ("function", []), ("function", "x"), ("function", 0)):
        # The call still has its other fields, so no warning about a missing id or type is added.
        assert warnings(role + chunk(delta={"tool_calls": [{**whole, key: value}]}) + end) == ["S010"] + (["C007"] if key == "id" else ["C005"] if key == "type" else []), (key, value)
    for key, value in (("name", []), ("name", 0), ("arguments", {}), ("arguments", 0), ("arguments", [])):
        entry = {**whole, "function": {**whole["function"], key: value}}
        assert warnings(role + chunk(delta={"tool_calls": [entry]}) + end) == ["S010"], (key, value)
    # null is read as "not sent": no S010.
    assert warnings(role + chunk(delta={"content": None, "tool_calls": None}, finish_reason=None) + end) == []


@pytest.mark.skipif(not hasattr(sys, "get_int_max_str_digits"), reason="this Python (before 3.10.7) reads numbers of any length")
def test_a_number_too_long_to_read_is_S001_not_a_crash():
    raw = 'data: {"object":"chat.completion.chunk","choices":[{"index":0,"delta":{"tool_calls":[{"index":' + "9" * 5000 + '}]}}]}\n\n'
    assert [v.rule for v in sse.reassemble(raw + "data: [DONE]\n\n").violations] == ["S001", "S008"]


def test_compat_rules_on_null_and_empty_fields():
    # A null function is no function object: C004, on a first delta and on a later one; never C006.
    assert warnings(stream(ROLE, {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": None}]},
                           call(name="f", arguments="{}"))) == ["C004"]
    assert warnings(stream(ROLE, START, {"tool_calls": [{"index": 0, "function": None}]}, call(arguments="{}"))) == ["C004"]
    # Two deltas of one call without a function object: one warning.
    assert warnings(stream(ROLE, START, {"tool_calls": [{"index": 0}]}, {"tool_calls": [{"index": 0}]}, call(arguments="{}"))) == ["C004"]
    # A type of null or "" on every delta is no type.
    for nothing in (None, ""):
        assert warnings(stream(ROLE, call(id="c1", type=nothing, name="f", arguments="{}"))) == ["C005"]
    # content: null next to a tool call is fine.
    assert warnings(stream({"role": "assistant", "content": None, **call(id="c1", type="function", name="f", arguments="{}")})) == []
    assert len(sse.COMPAT["C006"]) == 2 and "blank name" in sse.describe("C006")


def test_compat_faults_stay_legal_when_a_call_starts_in_the_finish_chunk():
    whole = {"index": 0, "id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
    def line(chunk):
        return "data: " + json.dumps({"object": "chat.completion.chunk", **chunk}) + "\n\n"
    raw = (line({"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]})
           + line({"choices": [{"index": 0, "delta": {"tool_calls": [whole]}, "finish_reason": "tool_calls"}]})
           + line({"choices": [], "usage": {"total_tokens": 3}}) + "data: [DONE]\n\n")
    assert warnings(raw) == []
    for fault, (rule, apply) in zoo.COMPAT_FAULTS.items():
        if fault not in ("no-function-key", "name-late", "id-late", "no-type", "no-id", "no-role"):
            continue  # the others need a call spread over several deltas, or two calls
        got = sse.reassemble(apply({"stream": raw})["stream"])
        assert [v.rule for v in got.violations] == [rule], fault
        assert got.finish_reason == "tool_calls" and got.message["tool_calls"][0]["function"] == whole["function"], fault


# --- a reference that gives token ids (mistral-common) ---

MISTRAL = Path(__file__).parent.parent / "src" / "endpoint_parity" / "fixtures" / "mistral"


class IdsReference:
    template_options = {}
    call_layout = None

    def ids(self, fx):
        if fx.id == "system-prompt":
            raise ValueError("no")
        return [1, 3, 7, 4]

    def show(self, tokens):
        return " ".join(f"<{t}>" for t in tokens)


def ids_run(handler, fixture="plain-chat"):
    from endpoint_parity import parity

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await parity.check(client, "http://x/v1", "m", [BY_ID[fixture]], IdsReference())
    return [(v.check, v.outcome, v.detail) for v in asyncio.run(go())]


def test_token_id_parity_against_a_llamacpp_style_server():
    asked = []

    def handler(request, tokens=(1, 3, 7, 4), status=200):
        path = request.url.path
        if path == "/props":
            return httpx.Response(200, json={"chat_template": "x"})
        if path == "/apply-template":
            return httpx.Response(status, json={"prompt": "[INST] hi[/INST]"}) if status == 200 else httpx.Response(status, text="no such role")
        asked.append(json.loads(request.content))
        return httpx.Response(200, json={"tokens": list(tokens)})

    assert ids_run(handler) == [("parity.tokens", "pass", "")]
    # The server's ids must be the ones it would run: with the BOS it adds itself, and control tokens read as such.
    assert asked == [{"content": "[INST] hi[/INST]", "parse_special": True, "add_special": True}]
    (check, outcome, detail), = ids_run(lambda r: handler(r, tokens=(1, 3, 9, 7, 4)))
    assert (check, outcome) == ("parity.tokens", "fail")
    assert detail == ("the reference has 4 tokens, the server 5; first difference at token 2: "
                      "reference has <1> <3> <7> <4>, server has <1> <3> <9> <7> <4>")
    (check, outcome, detail), = ids_run(lambda r: handler(r, tokens=(1, 3, 7)))  # the server's list is the shorter one
    assert (check, outcome) == ("parity.tokens", "fail") and "first difference at token 3" in detail
    (check, outcome, detail), = ids_run(lambda r: handler(r, status=400))
    assert (check, outcome) == ("parity.render_failed", "skipped") and "HTTP 400: no such role" in detail
    (check, outcome, detail), = ids_run(lambda r: handler(r, tokens=("x",)))  # the render route answered; this one did not
    assert (check, outcome) == ("parity.tokenize_failed", "skipped") and "not a list of integers" in detail
    (check, outcome, detail), = ids_run(handler, "system-prompt")  # the reference refuses the conversation
    assert (check, outcome) == ("parity.reference_error", "skipped") and "ValueError: no" in detail


def test_token_id_parity_needs_a_server_that_returns_ids():
    def ollama(request):
        return httpx.Response(200, json={"version": "1"}) if request.url.path == "/api/version" else httpx.Response(404)
    (check, outcome, detail), = ids_run(ollama)
    assert (check, outcome) == ("parity.no_token_route", "skipped") and "only llama.cpp" in detail


def test_mistral_reference_gives_the_ids_of_mistral_common():
    pytest.importorskip("mistral_common")
    from endpoint_parity.reference import MistralReference
    reference = MistralReference("v3")
    ids = reference.ids(BY_ID["plain-chat"])
    assert ids[:2] == [1, 3] and ids[-1] == 4 and 29473 not in ids  # <s> [INST] ... [/INST], and no lone space token
    assert reference.show(ids[:2]) == "'<s>' '[INST]'"
    with_tools = reference.show(reference.ids(BY_ID["tool-auto"]))
    assert "'[AVAILABLE_TOOLS]'" in with_tools and "'[/AVAILABLE_TOOLS]'" in with_tools
    assert reference.show([1, 10**6]) == "'<s>' <id 1000000>"  # an id of another vocabulary is shown, not a crash
    for fx in load_dir(MISTRAL):  # these exist because the core tool histories use ids Mistral refuses
        shown = reference.show(reference.ids(fx))
        assert not fx.modes
        if fx.id == "mistral-prefill":  # the answer's start is the end of the prompt: nothing closes it
            assert shown.endswith("'[/INST]' '▁The' '▁colour' '▁is'")
        else:
            assert "'[TOOL_CALLS]'" in shown and "'[TOOL_RESULTS]'" in shown
    with pytest.raises(Exception, match="length of 9"):
        reference.ids(BY_ID["tool-result-string"])
    with pytest.raises(ValueError, match="neither a tokenizer file nor one of v1, v2, v3, v3-tekken, v7"):
        MistralReference("v99")
    assert MistralReference("v3-tekken").ids(BY_ID["plain-chat"]) != ids  # another vocabulary


def test_mistral_reference_refuses_a_file_it_would_misread(tmp_path):
    pytest.importorskip("mistral_common")
    from endpoint_parity.reference import MistralReference
    bare = tmp_path / "tokenizer.model"
    bare.write_bytes(b"x")
    with pytest.raises(ValueError, match="has no version, so it would be read as v1"):
        MistralReference(str(bare))
    for name in ("tokenizer.model.v3", "tekken.json", "notes.txt"):  # not a tokenizer inside: a clear error, exit code 2
        path = tmp_path / name
        path.write_text("{}")
        with pytest.raises(ValueError, match="mistral:.*" + name):
            MistralReference(str(path))
    assert main(["check", "--base-url", "http://127.0.0.1:1/v1", "--model", "m", "--reference", f"mistral:{bare}"]) == 2


def test_cli_takes_a_mistral_reference(capsys):
    pytest.importorskip("mistral_common")
    assert main(["check", "--base-url", "http://127.0.0.1:1/v1", "--model", "m", "--reference", "mistral:v99"]) == 2
    assert "error: --reference: mistral:v99 is neither" in capsys.readouterr().err
    assert main(["check", "--base-url", "http://127.0.0.1:1/v1", "--model", "m", "--reference", "mistral:v3",
                 "--reference-options", '{"a": 1}']) == 2
    assert "takes no --reference-options" in capsys.readouterr().err


@pytest.mark.parametrize("given, chosen", [("harmony", "harmony"), ("models/harmony", "directory"),
                                           ("harmony-tokenizer", "directory"), ("./harmony", "directory")])
def test_only_the_bare_word_harmony_is_the_harmony_reference(monkeypatch, capsys, tmp_path, given, chosen):
    from endpoint_parity import reference

    monkeypatch.chdir(tmp_path)
    if chosen == "directory":
        (tmp_path / given).mkdir(parents=True)

    def pick(name):
        def make(*args, **kwargs):
            raise ValueError(f"{name} chosen")
        return make
    monkeypatch.setattr(reference, "HarmonyReference", pick("harmony"))
    monkeypatch.setattr(reference, "Reference", pick("directory"))
    assert main(["check", "--base-url", "http://127.0.0.1:1/v1", "--model", "m", "--reference", given]) == 2
    assert f"error: --reference: {chosen} chosen" in capsys.readouterr().err


def test_the_zoo_has_a_default_set_of_answers_one_per_core_fixture():
    """`parity zoo` with no --transcripts replays the clean answers; the wheel carries them (pyproject.toml, force-include)."""
    from endpoint_parity import cli

    assert sorted(p.stem for p in cli.CLEAN.glob("*.json")) == sorted(p.stem for p in cli.CORE.glob("*.yaml"))
    include = (Path(cli.__file__).parents[2] / "pyproject.toml").read_text(encoding="utf-8")
    assert '"zoo/transcripts/clean" = "endpoint_parity/zoo_clean"' in include


def test_fixtures_takes_a_directory_or_the_name_of_a_set_that_comes_with_the_tool(tmp_path, monkeypatch):
    from endpoint_parity import cli

    assert cli.pack("prompt") == CORE.parent / "prompt" and cli.pack("core") == CORE
    assert cli.pack(str(tmp_path)) == tmp_path and cli.pack("nosuchset") == Path("nosuchset") and cli.pack("") == Path("")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "prompt").mkdir()  # a directory of that name here wins over the shipped set
    assert cli.pack("prompt") == Path("prompt")


def test_every_prompt_fixture_is_prompt_only_and_loads():
    fixtures = load_dir(CORE.parent / "prompt")
    assert len(fixtures) == 16 and all(not f.modes for f in fixtures)


def test_fixtures_by_name_reaches_the_shipped_set_and_an_unknown_name_lists_the_sets(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["check", "--base-url", "http://127.0.0.1:1/v1", "--model", "m", "--fixtures", "prompt"]) == 2
    assert "empty-assistant-turn" in capsys.readouterr().err  # the prompt-only set was loaded: it needs --reference
    assert main(["check", "--base-url", "http://127.0.0.1:1/v1", "--model", "m", "--fixtures", "promt"]) == 2
    assert "one of: core, edge, mistral, prompt" in capsys.readouterr().err


def test_zoo_without_transcripts_serves_the_clean_set(monkeypatch):
    from endpoint_parity import cli

    served = []

    class Server:
        server_address = ("127.0.0.1", 0)

        def serve_forever(self):
            raise KeyboardInterrupt

    monkeypatch.setattr(cli.zoo, "make_server", lambda directory, *rest: served.append(directory) or Server())
    assert main(["zoo"]) == 0 and served == [cli.CLEAN]


# ---- retries, cut streams and setup errors -------------------------------------------------

from collections import Counter


def fake_endpoint(handler, monkeypatch, retries=None):
    """Route the runner's client to `handler` and record the back-off sleeps instead of sleeping; RETRIES stays as
    shipped unless `retries` is given."""
    sleeps = []

    async def no_sleep(seconds):
        sleeps.append(seconds)

    real = REAL_CLIENT
    monkeypatch.setattr("endpoint_parity.runner.httpx.AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    if retries is not None:
        monkeypatch.setattr("endpoint_parity.runner.RETRIES", retries)
    monkeypatch.setattr("endpoint_parity.runner.asyncio.sleep", no_sleep)
    return sleeps


def test_overload_is_retried_with_a_growing_wait(monkeypatch):
    seen = Counter()

    def handler(request):
        t = zoo.load_transcript(CLEAN, request.headers["X-Parity-Fixture"])
        stream = json.loads(request.content)["stream"]
        seen[stream] += 1
        if seen[stream] < 3:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, text=t["stream"]) if stream else httpx.Response(200, json=t["nonstream"])

    sleeps = fake_endpoint(handler, monkeypatch)
    verdicts = asyncio.run(run([BY_ID["tool-required"]], "http://x/v1", "m"))
    assert found(verdicts) == set() and seen == {False: 3, True: 3}
    assert len(sleeps) == 4 and all(0.5 <= s < 0.75 for s in sleeps[0::2]) and all(1 <= s < 1.25 for s in sleeps[1::2])


def test_overload_that_lasts_gets_3_attempts_and_is_skipped(monkeypatch):
    sent = []
    fake_endpoint(lambda request: sent.append(request) or httpx.Response(503, text="busy"), monkeypatch)
    verdicts = asyncio.run(run([BY_ID["plain-chat"]], "http://x/v1", "m"))
    assert {(v.check, v.outcome) for v in verdicts} == {("transport", "skipped")} and len(sent) == 6  # 3 per mode, as documented


def test_a_request_that_timed_out_is_not_sent_again(monkeypatch):
    sent = []

    async def handler(request):
        sent.append(request)
        await asyncio.Event().wait()  # never answers

    fake_endpoint(handler, monkeypatch)
    verdicts = asyncio.run(run([BY_ID["plain-chat"]], "http://x/v1", "m", timeout=0.2))
    assert {(v.check, v.outcome) for v in verdicts} == {("transport", "skipped")} and len(sent) == 2  # one per mode


def test_a_read_timeout_from_httpx_is_not_sent_again_either(monkeypatch):
    sent = []

    def handler(request):
        sent.append(request)
        raise httpx.ReadTimeout("timed out", request=request)  # httpx's own per-read limit, before --timeout

    fake_endpoint(handler, monkeypatch)
    verdicts = asyncio.run(run([BY_ID["plain-chat"]], "http://x/v1", "m"))
    assert {(v.check, v.outcome) for v in verdicts} == {("transport", "skipped")} and len(sent) == 2  # one per mode


class CutStream(httpx.AsyncByteStream):
    """A streamed body that ends with a broken connection after `data`."""

    def __init__(self, data: bytes, error=httpx.RemoteProtocolError):
        self.data, self.error = data, error

    async def __aiter__(self):
        if self.data:
            yield self.data
        raise self.error("peer closed connection without sending complete message body")


@pytest.mark.parametrize("error", [httpx.RemoteProtocolError, httpx.ReadError])  # a normal close, a reset
def test_a_stream_cut_after_its_first_bytes_is_judged_on_what_arrived(monkeypatch, error):
    def handler(request):
        t = zoo.load_transcript(CLEAN, "plain-chat")
        if not json.loads(request.content)["stream"]:
            return httpx.Response(200, json=t["nonstream"])
        first = t["stream"].split("\n\n", 1)[0] + "\n\n"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=CutStream(first.encode(), error))

    fake_endpoint(handler, monkeypatch)
    verdicts = asyncio.run(run([BY_ID["plain-chat"]], "http://x/v1", "m"))
    assert ("plain-chat", "stream", "stream.S002", "fail") in found(verdicts)
    assert not [v for v in verdicts if v.mode == "nonstream" and v.outcome != "pass"]


def test_a_stream_cut_before_any_byte_is_still_a_transport_error(monkeypatch):
    def handler(request):
        if not json.loads(request.content)["stream"]:
            return httpx.Response(200, json=zoo.load_transcript(CLEAN, "plain-chat")["nonstream"])
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=CutStream(b""))

    fake_endpoint(handler, monkeypatch, retries=1)
    verdicts = asyncio.run(run([BY_ID["plain-chat"]], "http://x/v1", "m"))
    assert {(v.mode, v.check, v.outcome) for v in verdicts if v.outcome != "pass"} == {("stream", "transport", "skipped")}


def test_recording_keeps_no_rejected_answer(monkeypatch, tmp_path):
    fake_endpoint(lambda request: httpx.Response(400, json={"error": {"message": "bad model"}}), monkeypatch, retries=1)
    asyncio.run(run([BY_ID["plain-chat"]], "http://x/v1", "m", record_dir=tmp_path / "rec"))
    assert not (tmp_path / "rec").exists() or not list((tmp_path / "rec").iterdir())


def test_check_exits_2_and_says_why_when_no_request_got_an_answer(monkeypatch, capsys):
    monkeypatch.setattr("endpoint_parity.runner.RETRIES", 1)
    assert main(["check", "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--only", "plain-chat", "--timeout", "2"]) == 2
    assert "error: no request got an answer" in capsys.readouterr().err


def test_a_pipe_in_a_detail_cannot_break_the_report_table():
    from endpoint_parity.checks import Verdict
    from endpoint_parity.cli import markdown

    row = markdown([Verdict("f", "stream", "x", "fail", "a|b\nc")], "http://h/v1", "m").splitlines()[-1]
    assert row == "| f | fail | stream | x | a\\|b c |"
    assert len(row.replace("\\|", "").strip("|").split("|")) == 5


def test_a_carriage_return_in_a_detail_cannot_break_the_report_table():
    from endpoint_parity.checks import Verdict
    from endpoint_parity.cli import markdown

    out = markdown([Verdict("f", "prompt", "x", "fail", "a\rb\r\nc")], "u", "m")
    assert "\r" not in out and out.count("| f |") == 1


def test_compare_and_fixtures_too_deep_to_parse_exit_2(tmp_path, capsys):
    deep, ok = tmp_path / "deep.json", tmp_path / "ok.json"
    deep.write_text("[" * 100000 + "]" * 100000, encoding="utf-8")
    ok.write_text("{}", encoding="utf-8")
    assert main(["compare", str(deep), str(ok)]) == 2
    (tmp_path / "fx").mkdir()
    (tmp_path / "fx" / "deep.yaml").write_text("id: deep\ndescription: d\nmessages: " + "[" * 5000 + "]" * 5000 + "\n")
    assert main(["check", "--base-url", "http://x/v1", "--model", "m", "--fixtures", str(tmp_path / "fx")]) == 2
    assert "malformed fixture" in capsys.readouterr().err


@pytest.mark.parametrize("option", ["--out", "--record"])
def test_check_refuses_a_directory_it_cannot_write_before_sending_anything(option, tmp_path, monkeypatch, capsys):
    from endpoint_parity import cli

    monkeypatch.setattr(cli, "run", lambda *a, **kw: pytest.fail("a request was sent"))
    (tmp_path / "afile").write_text("x", encoding="utf-8")
    base = ["check", "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--only", "plain-chat"]
    for target in (tmp_path / "afile", tmp_path / "afile" / "sub"):
        assert main([*base, option, str(target)]) == 2
        assert f"error: cannot write {option}" in capsys.readouterr().err
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    if not os.access(locked, os.W_OK):  # root can write anyway
        assert main([*base, option, str(locked)]) == 2
        assert f"error: cannot write {option}" in capsys.readouterr().err


def test_an_only_id_that_names_no_fixture_is_an_error_also_next_to_one_that_does(tmp_path, monkeypatch, capsys):
    from endpoint_parity import cli

    monkeypatch.setattr(cli, "run", lambda *a, **kw: pytest.fail("a request was sent"))
    monkeypatch.setattr(cli, "sample", lambda *a, **kw: pytest.fail("a request was sent"))
    base = ["--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--only", "plain-chat", "--only", "plain-chatt"]
    assert main(["check", *base]) == 2
    assert "no fixture named plain-chatt" in capsys.readouterr().err
    assert main(["sample", *base, "--out", str(tmp_path / "s.json")]) == 2
    assert "no fixture named plain-chatt" in capsys.readouterr().err


@pytest.mark.parametrize("command", [["check"], ["sample", "--out", "s.json"],
                                     ["bisect", "--releases", "r", "--server-cmd", "x {release}", "--out", "o"]])
@pytest.mark.parametrize("timeout", ["nan", "inf", "0", "-1"])
def test_timeout_must_be_a_finite_number_above_0(command, timeout, capsys):
    with pytest.raises(SystemExit) as err:
        main([*command, "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--timeout", timeout])
    assert err.value.code == 2 and "--timeout must be" in capsys.readouterr().err


def test_zoo_on_a_busy_port_exits_2_with_one_line(capsys):
    import socket

    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        assert main(["zoo", "--port", str(busy.getsockname()[1])]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: cannot listen on 127.0.0.1:") and "Traceback" not in err


def test_zoo_refuses_a_transcripts_directory_without_transcripts(tmp_path, monkeypatch, capsys):
    from endpoint_parity import cli

    monkeypatch.setattr(cli.zoo, "make_server", lambda *a: pytest.fail("the zoo started"))
    for directory in (tmp_path / "nosuchdir", tmp_path):
        assert main(["zoo", "--transcripts", str(directory)]) == 2
        assert "error: no transcript .json files in" in capsys.readouterr().err


@pytest.mark.parametrize("fixture", ["tool-named", "tool-required", "tool-auto"])
@pytest.mark.parametrize("name", [["get_time"], {"name": "get_time"}])
def test_a_call_name_that_is_not_a_string_fails_and_does_not_crash(fixture, name):
    message = {"role": "assistant", "content": None,
               "tool_calls": [{"id": "c1", "type": "function", "function": {"name": name, "arguments": "{}"}}]}
    assert ("tool.unknown_name", "fail") in judge(fixture, message, "tool_calls")


def test_a_reference_directory_that_does_not_exist_is_named_as_such(tmp_path, capsys):
    missing = tmp_path / "path" / "to" / "tokenizer-files"
    assert main(["check", "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--reference", str(missing), "--prompt-only"]) == 2
    assert f"error: --reference: no directory {missing} (give a directory of tokenizer files" in capsys.readouterr().err


def test_zoo_on_a_port_above_65535_exits_2_without_the_busy_hint(capsys):
    assert main(["zoo", "--port", "70000"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: cannot listen on 127.0.0.1:70000") and "zoo still running" not in err


def test_zoo_on_a_busy_port_says_a_zoo_may_still_be_running(capsys):
    import socket

    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        assert main(["zoo", "--port", str(busy.getsockname()[1])]) == 2
    assert "is a zoo still running? Pass another --port" in capsys.readouterr().err


def test_a_reference_that_is_a_file_is_not_a_directory(tmp_path, capsys):
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    assert main(["check", "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--reference",
                 str(tmp_path / "tokenizer.json"), "--prompt-only"]) == 2
    assert "error: --reference: no directory" in capsys.readouterr().err


def test_the_zoo_start_line_reaches_a_log_file_while_it_runs(tmp_path):
    import subprocess
    import time

    log = tmp_path / "zoo.log"
    with open(log, "w", encoding="utf-8") as out:  # a file, not a terminal: Python buffers stdout
        zoo_process = subprocess.Popen([sys.executable, "-m", "endpoint_parity.cli", "zoo", "--port", "0"],
                                       stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 20
        while "bug zoo on http://127.0.0.1:" not in log.read_text(encoding="utf-8") and time.monotonic() < deadline:
            assert zoo_process.poll() is None, log.read_text(encoding="utf-8")
            time.sleep(0.1)
        assert "bug zoo on http://127.0.0.1:" in log.read_text(encoding="utf-8")
    finally:
        zoo_process.terminate()
        zoo_process.wait(10)
