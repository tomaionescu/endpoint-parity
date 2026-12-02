import asyncio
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
    assert len(FIXTURES) == 12
    assert {f.id for f in FIXTURES} == {p.stem for p in CLEAN.glob("*.json")}


def test_perfect_server_raises_nothing():
    verdicts = check()
    assert found(verdicts) == set()
    assert len(verdicts) == 2 * len(FIXTURES)  # every fixture, both modes


@pytest.mark.parametrize("fault, expected", [
    ("markup-in-content", {("tool-required", "nonstream", "tool.markup_in_content", "fail"),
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
    for fault in ("markup-in-content", "args-truncated", "merged-calls", "args-as-object", "wrong-finish-reason"):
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
        return [v.rule for v in sse.reassemble(raw).violations]

    stop = 'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
    hi = 'data: {"choices":[{"index":0,"delta":{"content":"hi"}}]}\n\n'
    done = "data: [DONE]\n\n"
    assert rules(hi + stop + done) == []
    assert sse.reassemble(hi + stop + done).message["content"] == "hi"
    assert rules("data: {oops\n\n" + hi + stop + done) == ["S001"]
    assert rules(hi + stop + done + hi) == ["S003"]
    assert rules(stop + hi + done) == ["S007"]
    assert rules(hi + done) == ["S008"]
    no_index = 'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"function":{"name":"f"}}]}}]}\n\n'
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
MARKUP = {"role": "assistant", "content": '<tool_call>\n{"name": "get_weather", "argum'}


# What a model can do by itself must never be a fail. Flip any outcome here and a row breaks.
@pytest.mark.parametrize("fixture, tool_choice, message, finish, expected", [
    ("tool-auto", "keep", TEXT, "stop", {("tool.not_called", "inconclusive")}),
    ("tool-auto", "required", TEXT, "stop", {("tool.not_called", "inconclusive")}),  # expect is only "likely"
    ("tool-required", "keep", TEXT, "stop", {("tool.required_missing", "fail")}),
    ("tool-required", "keep", TEXT, "length", {("tool.not_called", "inconclusive")}),
    ("tool-auto", "keep", calling("get_wether"), "tool_calls", {("tool.unknown_name", "inconclusive")}),
    ("tool-required", "keep", calling("get_wether"), "tool_calls", {("tool.unknown_name", "fail")}),
    ("tool-auto", "keep", calling(""), "tool_calls", {("tool.unknown_name", "fail")}),
    ("tool-auto", "keep", calling("get_weather", "[1]"), "tool_calls", {("tool.arguments_not_object", "inconclusive")}),
    ("tool-required", "keep", calling("get_weather", "[1]"), "tool_calls", {("tool.arguments_not_object", "fail")}),
    ("tool-auto", "keep", calling("get_weather", '{"city": "Par'), "tool_calls", {("tool.arguments_invalid_json", "fail")}),
    ("tool-auto", "keep", calling("get_weather", '{"city": "Par'), "length", {("tool.arguments_invalid_json", "inconclusive")}),
    ("tool-auto", "keep", calling("get_weather", '{"unit": "kelvin"}'), "tool_calls", {("tool.arguments_schema", "inconclusive")}),
    ("tool-auto", "keep", MARKUP, "stop", {("tool.markup_in_content", "fail")}),
    ("tool-auto", "keep", MARKUP, "length", {("tool.markup_in_content", "inconclusive")}),
    ("tool-named", "keep", calling("get_time"), "stop", set()),  # OpenAI and vLLM send "stop" here
    ("tool-named", "keep", calling("get_weather"), "tool_calls", {("tool.wrong_name", "fail")}),
    ("tool-auto", "keep", calling("get_weather"), "stop", {("finish_reason.mismatch", "warn")}),
    ("tool-result-string", "keep", calling("get_weather"), "tool_calls", {("tool.unexpected_call", "inconclusive")}),
    ("tool-result-string", "keep", {"role": "assistant", "content": "It is warm."}, "stop", {("content.missing_fact", "inconclusive")}),
    ("plain-chat", "keep", {"role": "assistant", "content": None, "reasoning_content": "hmm"}, "stop", {("content.empty", "inconclusive")}),
    ("plain-chat", "keep", {"role": "assistant", "content": ""}, "length", {("content.empty", "inconclusive")}),
])
def test_outcome_of_each_check(fixture, tool_choice, message, finish, expected):
    assert judge(fixture, message, finish, tool_choice) == expected


def test_tool_call_without_tools_offered_fails_nonstream():
    fx = BY_ID["plain-chat"]
    body = {"choices": [{"message": calling("get_weather"), "finish_reason": "tool_calls"}]}
    got = {(v.check, v.outcome) for v in evaluate(fx, {"nonstream": Attempt(fx.id, "nonstream", 200, json.dumps(body))})}
    assert ("tool.unexpected_call", "fail") in got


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
        return "data: " + json.dumps({"choices": [{"index": 0, "delta": delta}]}) + "\n\n"

    raw = ("data: " + json.dumps({"choices": "x"}) + "\n\n" + "data: " + json.dumps({"choices": [3]}) + "\n\n"
           + chunk("x") + chunk({"content": 5}) + chunk({"tool_calls": "x"}) + chunk({"tool_calls": [None]})
           + chunk({"tool_calls": [{"index": 0, "function": "x"}]})
           + chunk({"tool_calls": [{"index": 0, "id": 9, "function": {"name": "f", "arguments": {"a": 1}}}]})
           + 'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
    result = sse.reassemble(raw)
    assert [v.rule for v in result.violations] == ["S010"] * 9


def test_null_error_field_is_not_an_error_event():
    raw = 'data: {"choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":"stop"}],"error":null}\n\n' \
          'data: {"choices":[],"error":null,"usage":{"total_tokens":3}}\n\ndata: [DONE]\n\n'
    result = sse.reassemble(raw)
    assert result.error is None and result.violations == [] and result.message["content"] == "hi"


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
    def handler(request, prompt="PROMPT plain-chat", tokens=(6, 10)):
        path = request.url.path
        if path == "/props":
            return httpx.Response(200, json={"chat_template": "x"})
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": prompt})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": list(tokens)})
        return chat_ok(request)

    assert parity_run(handler, monkeypatch) == {("parity.prompt", "pass"), ("parity.tokens", "pass")}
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
