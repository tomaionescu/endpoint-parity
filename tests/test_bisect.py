"""`parity bisect`: the search, the grouping of changes, and whole runs against the bug zoo with a planted regression."""

import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from math import ceil, log2
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

import endpoint_parity
from endpoint_parity import bisect, cli, server, stats, zoo
from endpoint_parity.checks import Verdict
from endpoint_parity.cli import main

ROOT = Path(__file__).parent.parent
CLEAN = ROOT / "zoo" / "transcripts" / "clean"
FAULT = "no-done"  # a spec violation, so counted by default
KEY = "stream.S002"


@pytest.fixture(autouse=True)
def no_signal_left_over(monkeypatch):
    # A signal a test raised must not make the next test's holding() exit.
    monkeypatch.setattr(server, "_raised", [])
    monkeypatch.setattr(server, "_held", None)


@st.composite
def lines(draw):
    n = draw(st.integers(2, 200))
    first_after = draw(st.integers(1, n - 1))
    broken = draw(st.sets(st.integers(1, n - 2), max_size=6)) if n > 2 else set()
    return n, first_after, broken


@given(lines())
def test_search_brackets_the_change_and_runs_few_releases(line):
    n, first_after, broken = line
    asked = []

    def like_last(i):
        asked.append(i)
        return None if i in broken else i >= first_after

    a, b = bisect.search(n, like_last)
    assert a < first_after <= b and a not in broken and b not in broken
    assert all(i in broken for i in range(a + 1, b))  # neighbours, or only releases that could not be run between
    assert 0 not in asked and n - 1 not in asked  # the ends are known before the search
    runnable = [i for i in asked if i not in broken]
    assert len(runnable) == len(set(runnable)) <= ceil(log2(n)) + len(broken)


def test_search_without_broken_releases_is_plain_binary_search():
    for n in range(2, 70):
        for first_after in range(1, n):
            asked = []
            assert bisect.search(n, lambda i: asked.append(i) or i >= first_after) == (first_after - 1, first_after)
            assert len(asked) <= ceil(log2(n - 1)) if n > 2 else not asked


def release(fails=(), passes=()):
    return [Verdict(*key, "fail") for key in fails] + [Verdict(*key, "pass") for key in passes]


def test_locate_groups_checks_by_boundary_and_direction():
    a, b, c = ("f", "stream", "stream.S002"), ("f", "stream", "stream.S003"), ("g", "render", "parity.prompt")
    ok = ("f", "stream", "ok")
    line = [{c}, {c}, {c}, {a, b}, {a, b}, {a, b}, {a, b}, {a}]  # a and b appear at 3, c disappears at 3, b disappears at 7
    run = []

    def probe(i):
        run.append(i)
        return release(line[i], [ok] + ([] if c in line[i] else [c]))

    assert bisect.locate(len(line), probe) == ([
        {"change": "appears", "last_before": 2, "first_after": 3, "keys": [a]},
        {"change": "disappears", "last_before": 2, "first_after": 3, "keys": [c]},
    ], [])  # b fails at neither end, so it is not looked for
    assert run == [0, 7, 3, 1, 2, 3, 1, 2]  # locate asks again for each key; bisect() keeps a release's verdicts
    assert bisect.locate(4, lambda i: release(passes=[ok])) == ([], [])


def test_locate_sorts_rows_by_boundary_and_sets_apart_keys_not_run_at_one_end():
    late, early = ("a", "stream", "stream.S003"), ("z", "stream", "stream.S002")
    lost, new = ("m", "stream", "stream.S001"), ("b", "stream", "stream.S004")  # not run at the last, not run at the first

    def probe(i):
        verdicts = release([late] * (i >= 6) + [early] * (i >= 2), [("a", "stream", "ok"), ("z", "stream", "ok")])
        verdicts += release([lost], [("m", "stream", "ok")]) if i < 7 else [Verdict("m", "stream", "transport", "skipped")]
        return verdicts + (release([new], [("b", "stream", "ok")]) if i else [Verdict("b", "stream", "transport", "skipped")])

    assert bisect.locate(8, probe) == ([
        {"change": "appears", "last_before": 1, "first_after": 2, "keys": [early]},  # z sorts after a, its change comes first
        {"change": "appears", "last_before": 5, "first_after": 6, "keys": [late]},
    ], [new, lost])


def test_state_says_whether_a_release_fails_passes_or_did_not_run_a_check():
    V = Verdict
    prompt, tokens = ("f", "render", "parity.prompt"), ("f", "render", "parity.tokens")
    assert bisect.state([V("f", "render", "parity.prompt", "fail")], prompt, None) is True
    assert bisect.state([V("f", "render", "parity.prompt", "pass")], prompt, None) is False
    assert bisect.state([V("f", "render", "parity.prompt", "warn")], prompt, None) is False
    assert bisect.state([V("f", "render", "parity.prompt", "warn")], tokens, None) is None  # tokens are compared only after the text passed
    assert bisect.state([V("f", "render", "parity.prompt", "skipped")], prompt, None) is None
    assert bisect.state([V("f", "render", "parity.render_failed", "skipped")], prompt, None) is None
    assert bisect.state([V("g", "render", "parity.prompt", "pass")], prompt, None) is None  # another fixture's

    chat = ("f", "stream", KEY)
    ok = V("f", "stream", "ok", "pass")
    assert bisect.state([ok, V("f", "stream", KEY, "fail")], chat, None) is True
    assert bisect.state([ok], chat, None) is False
    assert bisect.state([ok, V("f", "stream", "stream.S001", "fail")], chat, None) is False
    for unanswered in ("transport", "http.rejected", "response.shape", "stream.error_event"):
        assert bisect.state([ok, V("f", "stream", unanswered, "fail")], chat, None) is None, unanswered
    assert bisect.state([ok, V("f", "stream", "content.empty", "skipped")], chat, None) is None
    assert bisect.state([V("f", "nonstream", "ok", "pass")], chat, None) is None  # no verdict for the mode
    assert bisect.state([V("g", "stream", "ok", "pass")], chat, None) is None
    assert bisect.state([], chat, None) is None

    both = ("f", "both", "tool.wrong_name")
    nonstream = V("f", "nonstream", "ok", "pass")
    assert bisect.state([nonstream, ok], both, ["tool."]) is False
    assert bisect.state([nonstream], both, ["tool."]) is None
    assert bisect.state([ok], both, ["tool."]) is None
    assert bisect.state([nonstream, ok, V("f", "stream", "transport", "skipped")], both, ["tool."]) is None
    assert bisect.state([nonstream, ok, V("f", "both", "tool.wrong_name", "fail")], both, ["tool."]) is True


def test_counted_by_default_are_parity_and_stream_spec_checks():
    verdicts = [Verdict("f", "stream", "stream.S002", "fail"), Verdict("f", "stream", "stream.C001", "fail"),
                Verdict("f", "", "parity.prompt", "fail"), Verdict("f", "nonstream", "tool.wrong_name", "fail"),
                Verdict("g", "", "parity.tokens", "pass"), Verdict("g", "stream", "stream.S001", "warn")]
    assert bisect.failing(verdicts, None) == {("f", "stream", "stream.S002"), ("f", "", "parity.prompt")}
    assert bisect.failing(verdicts, ["tool."]) == {("f", "nonstream", "tool.wrong_name")}
    assert bisect.failing(verdicts, ["tool.", "stream.C"]) == {("f", "nonstream", "tool.wrong_name"), ("f", "stream", "stream.C001")}


def test_a_release_where_nothing_was_checked_is_not_usable():
    assert not bisect.usable([]) and not bisect.usable([Verdict("f", "stream", "transport", "skipped")])
    assert not bisect.usable([Verdict("f", "stream", "http.rejected", "fail"), Verdict("g", "stream", "transport", "skipped")])
    assert bisect.usable([Verdict("f", "stream", "http.rejected", "fail"), Verdict("g", "stream", "ok", "pass")])


@pytest.mark.parametrize("text, error", [("only\n", "at least two"), ("# a\n\n", "at least two"), ("a\nb\na\n", "twice")])
def test_a_releases_file_needs_two_different_names(tmp_path, text, error):
    (tmp_path / "r.txt").write_text(text)
    with pytest.raises(ValueError, match=error):
        bisect.read_releases(tmp_path / "r.txt")


def test_a_releases_file_skips_comments_and_blank_lines(tmp_path):
    (tmp_path / "r.txt").write_text("# oldest first\nv1 \n\n  v2\n#v3\nv 4\n")
    assert bisect.read_releases(tmp_path / "r.txt") == ["v1", "v2", "v 4"]
    (tmp_path / "r.txt").write_text("v1 # oldest\nv2")
    assert bisect.read_releases(tmp_path / "r.txt") == ["v1", "v2"]


def test_markdown_escapes_reasons_and_lists_the_releases_in_order():
    report = {
        "base_url": "http://x/v1", "model": "m", "releases": ["a", "b", "c", "d"], "requests": 6, "seconds": 1.5,
        "unchecked": [("f", "stream", KEY)],
        "changes": [{"change": "appears", "last_before": 0, "first_after": 2, "keys": [("g", "stream", KEY)]}],
        "probes": [{"index": 3, "release": "d", "failing": [("g", "stream", KEY)], "reason": None},
                   {"index": 0, "release": "a", "failing": [], "reason": None},
                   {"index": 1, "release": "b", "failing": None, "reason": "exit | code\n3"},
                   {"index": 2, "release": "c", "failing": [("g", "stream", KEY)], "reason": None}],
    }
    text = bisect.markdown(report)
    assert "4 releases from `a` to `d`; 3 were run, 1 could not be, 6 requests in 1.5 s." in text
    assert "Not located: f stream stream.S002. " in text
    assert "| appears | `a` | `c` (1 between could not be run) | g stream stream.S002 |" in text
    assert "| `b` | not run: exit \\| code 3 |  |" in text
    assert [line.split("`")[1] for line in text.splitlines() if line.startswith("| `")] == ["a", "b", "c", "d"]
    report["changes"] = []
    assert "fail the same counted checks where both ran them: there is nothing to locate" in bisect.markdown(report)
    report["unchecked"] = []
    assert "fail the same counted checks: there is nothing to locate" in bisect.markdown(report)


# --- the signal handling of server.py ---

def test_a_signal_is_raised_again_once_then_forgotten():
    with pytest.raises(SystemExit):
        server._exit(signal.SIGTERM, None)  # as if Python had ignored this exit in a __del__
    with pytest.raises(SystemExit) as exit_:
        with server.holding():
            pass
    assert exit_.value.code == 128 + signal.SIGTERM
    with server.holding():  # the next server of this process starts with a clean slate
        pass


def test_signals_handles_sigquit_and_leaves_an_ignored_signal_ignored():
    handled = (signal.SIGTERM, signal.SIGINT, signal.SIGQUIT)
    before = {sig: signal.getsignal(sig) for sig in handled}
    outer = signal.signal(signal.SIGHUP, signal.SIG_IGN)  # as under nohup
    try:
        with server.signals():
            assert all(signal.getsignal(sig) is server._exit for sig in handled)
            assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
        assert {sig: signal.getsignal(sig) for sig in handled} == before
    finally:
        signal.signal(signal.SIGHUP, outer)


# --- whole runs with the server stubbed: each release's verdicts are made up ---

@pytest.fixture
def stubbed(tmp_path, monkeypatch):
    """`go(names, verdicts_of, *options)` runs main() bisect; release R answers verdicts_of(R). No server starts."""
    started, calls = [], []

    @contextmanager
    def running(command, base_url, log):
        started.append(command[-1])
        yield

    async def run(fixtures, base_url, model, **kwargs):
        calls.append((base_url, model, kwargs))
        await kwargs["on_request"](None)
        return go.verdicts_of(started[-1])

    def go(names, verdicts_of, *options, out="out"):
        go.verdicts_of = verdicts_of
        (tmp_path / "releases.txt").write_text("\n".join(names) + "\n")
        return main(["bisect", "--releases", str(tmp_path / "releases.txt"), "--server-cmd", "serve {release}",
                     "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--out", str(tmp_path / out), *options])

    monkeypatch.setattr(server, "running", running)
    monkeypatch.setattr(cli, "run", run)
    return go, started, calls


def test_a_check_that_stops_running_is_not_a_check_that_disappears(stubbed, tmp_path):
    """The reviewer's case: f fails S002 up to r4, then the server rejects f's request."""
    go, started, calls = stubbed

    def verdicts_of(name):
        f = [Verdict("f", "stream", "ok", "pass"), Verdict("f", "stream", KEY, "fail")] if int(name[1:]) < 5 \
            else [Verdict("f", "stream", "http.rejected", "fail")]
        return [Verdict("g", "stream", "ok", "pass"), *f]

    assert go([f"r{i}" for i in range(8)], verdicts_of) == 2
    result = report(tmp_path / "out")
    assert result["changes"] == [] and result["unchecked"] == [["f", "stream", KEY]] and started == ["r0", "r7"]
    text = (tmp_path / "out" / "bisect.md").read_text()
    assert "Not located: f stream stream.S002." in text and "where both ran them" in text


def test_tokens_not_compared_at_one_end_are_not_located(stubbed, tmp_path):
    go, started, calls = stubbed

    def verdicts_of(name):
        if int(name[1:]) < 6:
            return [Verdict("f", "render", "parity.prompt", "pass"), Verdict("f", "render", "parity.tokens", "fail")]
        return [Verdict("f", "render", "parity.prompt", "warn")]  # the text differs, so the tokens are not compared

    assert go([f"b{i}" for i in range(8)], verdicts_of) == 2
    result = report(tmp_path / "out")
    assert result["changes"] == [] and result["unchecked"] == [["f", "render", "parity.tokens"]]


def test_a_middle_release_that_did_not_run_the_check_is_stepped_over(stubbed, tmp_path):
    go, started, calls = stubbed

    def verdicts_of(name):
        i = int(name[1:])
        if i == 2:
            return [Verdict("g", "stream", "ok", "pass"), Verdict("f", "stream", "http.rejected", "fail")]
        return [Verdict("g", "stream", "ok", "pass"), Verdict("f", "stream", "ok", "pass")] + [Verdict("f", "stream", KEY, "fail")] * (i >= 3)

    assert go([f"r{i}" for i in range(6)], verdicts_of) == 1  # r2 sits at the boundary: bracketed
    result = report(tmp_path / "out")
    assert result["changes"] == [{"change": "appears", "last_before": 1, "first_after": 3, "keys": [["f", "stream", KEY]]}]
    assert started == ["r0", "r5", "r2", "r1", "r3"]
    assert [p["failing"] is not None for p in result["probes"]] == [True] * 5  # r2 was run; it just did not run the check


def test_one_bracketed_row_among_located_ones_exits_1(stubbed, tmp_path):
    go, started, calls = stubbed

    def verdicts_of(name):
        i = int(name[1:])
        f = [Verdict("f", "stream", "http.rejected", "fail")] if i == 2 else \
            [Verdict("f", "stream", "ok", "pass")] + [Verdict("f", "stream", KEY, "fail")] * (i >= 3)
        return f + [Verdict("g", "stream", "ok", "pass")] + [Verdict("g", "stream", KEY, "fail")] * (i >= 4)

    assert go([f"r{i}" for i in range(6)], verdicts_of) == 1  # g is located exactly, f only bracketed: not every row is
    assert [(row["last_before"], row["first_after"], row["keys"]) for row in report(tmp_path / "out")["changes"]] == [
        (1, 3, [["f", "stream", KEY]]), (3, 4, [["g", "stream", KEY]])]


def test_bisect_passes_the_run_options_through(stubbed, tmp_path, monkeypatch):
    from endpoint_parity import reference

    class Reference:
        tokenizer = SimpleNamespace(chat_template="x")

        def __init__(self, path, **options):
            self.path, self.options = path, options

    monkeypatch.setattr(reference, "Reference", Reference)
    monkeypatch.setenv("BISECT_TEST_KEY", "sekret")
    go, started, calls = stubbed
    go(["a", "b"], lambda name: [Verdict("f", "render", "parity.prompt", "pass")], "--api-key-env", "BISECT_TEST_KEY",
       "--concurrency", "3", "--timeout", "7.5", "--reference", str(tmp_path), "--reference-options", '{"enable_thinking": false}',
       "--prompt-only")
    assert len(calls) == 2
    for base_url, model, kwargs in calls:
        assert (base_url, model) == ("http://127.0.0.1:9/v1", "m")
        used = kwargs.pop("reference")
        assert isinstance(used, Reference) and used.path == tmp_path and used.options == {"enable_thinking": False}
        assert callable(kwargs.pop("on_request"))
        assert kwargs == {"api_key": "sekret", "concurrency": 3, "timeout": 7.5, "prompt_only": True}


def test_an_out_that_holds_a_bisection_is_refused_and_left_alone(stubbed, tmp_path, capsys):
    go, started, calls = stubbed
    appears = lambda name: [Verdict("f", "stream", "ok", "pass")] + [Verdict("f", "stream", KEY, "fail")] * (name == "b")
    assert go(["a", "b"], appears) == 0
    files = {p: p.read_bytes() for p in (tmp_path / "out").rglob("*") if p.is_file()}
    started.clear()
    assert go(["a", "b"], lambda name: [Verdict("f", "stream", "ok", "pass")]) == 2
    assert "choose a new --out" in capsys.readouterr().err and started == []
    assert {p: p.read_bytes() for p in (tmp_path / "out").rglob("*") if p.is_file()} == files
    (tmp_path / "half" / "probes").mkdir(parents=True)  # a run that ended before its report
    assert go(["a", "b"], appears, out="half") == 2 and started == []
    assert "choose a new --out" in capsys.readouterr().err


def test_a_release_name_with_a_space_stays_one_argument(tmp_path, monkeypatch):
    seen = []

    class Running:
        def __init__(self, command, base_url, log):
            seen.append(command)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    async def check(on_request):
        return [Verdict("f", "stream", "ok", "pass"), Verdict("f", "", "parity.prompt", "fail" if len(seen) > 1 else "pass")]

    monkeypatch.setattr(server, "running", Running)
    result = bisect.bisect(["v 1", "v 2"], "serve --tag '{release}' x{release}y", "http://x/v1", "m", tmp_path, check)
    assert seen == [["serve", "--tag", "v 1", "xv 1y"], ["serve", "--tag", "v 2", "xv 2y"]]
    assert result["changes"] == [{"change": "appears", "last_before": 0, "first_after": 1, "keys": [("f", "", "parity.prompt")]}]
    assert sorted(p.name for p in (tmp_path / "probes").iterdir()) == ["000-v_1.json", "000-v_1.log", "001-v_2.json", "001-v_2.log"]


# --- whole runs: the bug zoo behind tools/planted.py ---

@pytest.fixture
def line(tmp_path, monkeypatch):
    """bisect arguments for N made-up releases whose server is the zoo, with FAULT from `first_bad` on."""
    monkeypatch.setenv("PYTHONPATH", str(Path(endpoint_parity.__file__).parent.parent))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}/v1"
    zoo = [sys.executable, "-u", "-m", "endpoint_parity.cli", "zoo", "--transcripts", str(CLEAN), "--port", str(port)]

    def arguments(n, first_bad, broken=(), bad_fault=FAULT, good_fault=None, extra=(), out="out", routed=None):
        names = [f"r{i:02d}" for i in range(n)]
        (tmp_path / "releases.txt").write_text("\n".join(names) + "\n")
        command = [sys.executable, str(ROOT / "tools" / "planted.py"), "{release}", "--first-bad", names[first_bad] if first_bad < n else "z",
                   "--good", shlex.join(zoo + (["--fault", good_fault] if good_fault else [])),
                   "--bad", shlex.join(zoo + ["--fault", bad_fault])]
        for i in broken:
            command += ["--broken", names[i]]
        if routed:  # {index: shell command}: those releases run their own command, the others planted.py
            script = "case $1 in " + " ".join(f"{names[i]}) exec {cmd};;" for i, cmd in routed.items()) + " esac; exec " \
                     + shlex.join(command[:2] + command[3:]) + ' "$1"'
            command = ["sh", "-c", script, "sh", "{release}"]
        return ["bisect", "--releases", str(tmp_path / "releases.txt"), "--server-cmd", shlex.join(command),
                "--base-url", url.replace("http://", "http://user:hunter2@"), "--model", "zoo", "--out", str(tmp_path / out), *extra]

    return arguments, url, tmp_path / "out"


def report(out):
    return json.loads((out / "bisect.json").read_text())


def test_bisect_names_the_planted_release(line, capsys, monkeypatch):
    arguments, url, out = line
    real, started = server.running, []
    monkeypatch.setattr(server, "running", lambda command, base_url, log: started.append(tuple(command)) or real(command, base_url, log))
    assert main(arguments(20, 13)) == 0
    result = report(out)
    assert [(row["change"], row["last_before"], row["first_after"]) for row in result["changes"]] == [("appears", 12, 13)]
    assert result["changes"][0]["keys"] and all(key[2] == KEY for key in result["changes"][0]["keys"])
    assert 2 < len(result["probes"]) <= 2 + ceil(log2(19)) and {12, 13} <= {p["index"] for p in result["probes"]}
    assert len(started) == len(set(started)) == len(result["probes"])  # each release's server started once
    assert result["requests"] == sum(p["requests"] for p in result["probes"]) > 0 and all(p["requests"] for p in result["probes"])
    assert result["counted"] == ["parity.", *sorted(stats.FAILS["stream.spec"])] and result["unchecked"] == []
    assert not server.ready(url)  # the last server was stopped
    text = (out / "bisect.md").read_text()
    assert "| appears | `r12` | `r13` |" in text and text in capsys.readouterr().out
    assert not [p for p in out.rglob("*") if p.is_file() and "hunter2" in p.read_text()]
    assert "bug zoo on" in (out / "probes" / "013-r13.log").read_text()
    assert any(v["check"] == KEY for v in json.loads((out / "probes" / "013-r13.json").read_text()))


def test_bisect_names_the_release_that_fixed_a_check(line):
    arguments, url, out = line
    assert main(arguments(9, 4, bad_fault="crlf", good_fault=FAULT)) == 0  # crlf is legal: the fault is gone from r04 on
    assert [(row["change"], row["last_before"], row["first_after"]) for row in report(out)["changes"]] == [("disappears", 3, 4)]


def test_releases_that_do_not_start_are_stepped_over(line):
    arguments, url, out = line
    assert main(arguments(9, 6, broken=[4, 7])) == 0
    result = report(out)
    assert [(row["last_before"], row["first_after"]) for row in result["changes"]] == [(5, 6)]
    skipped = [p for p in result["probes"] if p["failing"] is None]
    assert [p["index"] for p in skipped] == [4] and "exited with code 3" in skipped[0]["reason"]
    text = (out / "bisect.md").read_text()
    assert "not run: the server command exited with code 3" in text and "; 5 were run, 1 could not be, " in text


def test_releases_that_answer_nothing_checkable_or_not_in_time_are_stepped_over(line, monkeypatch, tmp_path):
    arguments, url, out = line
    monkeypatch.setattr(server, "STARTUP", 2)
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "no-such-fixture.json").write_text("{}")  # the zoo starts, and has no answer for any fixture
    port = url.rsplit(":", 1)[1].removesuffix("/v1")
    empty = shlex.join([sys.executable, "-u", "-m", "endpoint_parity.cli", "zoo", "--transcripts", str(tmp_path / "empty"), "--port", port])
    assert main(arguments(5, 4, routed={1: "sleep 60", 2: empty})) == 0
    result = report(out)
    assert [(row["last_before"], row["first_after"]) for row in result["changes"]] == [(3, 4)]
    probes = {p["index"]: p for p in result["probes"]}
    assert sorted(probes) == [0, 1, 2, 3, 4] and probes[1]["failing"] is None and probes[2]["failing"] is None
    assert "did not answer within 2 seconds" in probes[1]["reason"]
    assert "no request got an answer" in probes[2]["reason"] and probes[2]["requests"] > 0


def test_every_request_is_counted_once_and_a_servers_stderr_reaches_its_log(line):
    arguments, url, out = line
    boom = shlex.join(["sh", "-c", "echo boom-on-stderr >&2; exit 3"])
    assert main(arguments(5, 4, routed={2: boom}, extra=["--only", "plain-chat"])) == 0
    result = report(out)
    assert [(p["index"], p["requests"]) for p in result["probes"]] == [(0, 2), (1, 2), (2, 0), (3, 2), (4, 2)]  # one per mode
    assert result["requests"] == 8
    assert "boom-on-stderr" in (out / "probes" / "002-r02.log").read_text()


def test_a_change_next_to_releases_that_do_not_start_is_bracketed_and_exits_1(line):
    arguments, url, out = line
    assert main(arguments(9, 5, broken=[4, 5])) == 1
    result = report(out)
    assert [(row["last_before"], row["first_after"]) for row in result["changes"]] == [(3, 6)]
    assert "`r06` (2 between could not be run)" in (out / "bisect.md").read_text()


def test_nothing_to_locate_exits_2_and_says_so(line, capsys):
    arguments, url, out = line
    assert main(arguments(5, 99)) == 2
    assert report(out)["changes"] == [] and len(report(out)["probes"]) == 2
    assert "nothing to locate" in capsys.readouterr().out


def test_both_ends_failing_the_same_check_is_nothing_to_locate(line):
    arguments, url, out = line
    assert main(arguments(5, 0)) == 2
    assert report(out)["changes"] == [] and report(out)["unchecked"] == [] and len(report(out)["probes"]) == 2


def test_a_change_only_in_checks_that_are_not_counted_is_nothing_to_locate(line):
    arguments, url, out = line
    assert main(arguments(5, 3, bad_fault="no-id", out="1")) == 2  # a client-compat warning, never a failure
    assert main(arguments(5, 3, extra=["--on", "parity."], out="2")) == 2
    assert main(arguments(5, 3, extra=["--on", "stream.S"], out="3")) == 0


def test_an_end_that_does_not_start_is_an_error(line, capsys):
    arguments, url, out = line
    assert main(arguments(5, 3, broken=[4])) == 2
    assert "release r04 could not be run (the server command exited with code 3 " in capsys.readouterr().err
    assert not (out / "bisect.json").exists()


def test_setup_errors_exit_2_before_any_server_starts(line, capsys, tmp_path):
    arguments, url, out = line
    args = arguments(5, 3)
    at = args.index("--server-cmd") + 1
    assert main(args[:at] + ["server-without-the-placeholder"] + args[at + 1:]) == 2
    assert "{release}" in capsys.readouterr().err
    assert main(args[:at] + ["no-such-server-binary {release}"] + args[at + 1:]) == 2  # FileNotFoundError at the first end
    assert "could not be run" in capsys.readouterr().err
    at = args.index("--releases") + 1
    assert main(args[:at] + [str(tmp_path / "missing.txt")] + args[at + 1:]) == 2
    assert main(args + ["--prompt-only"]) == 2
    assert "--prompt-only needs --reference" in capsys.readouterr().err
    assert not out.exists() or not any(out.glob("bisect.*"))


def test_a_server_already_on_the_port_is_an_error_not_a_skipped_release(line, capsys):
    arguments, url, out = line
    port = int(url.rsplit(":", 1)[1].removesuffix("/v1"))
    running = zoo.make_server(CLEAN, port=port)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    try:
        assert main(arguments(5, 3)) == 2
        error = capsys.readouterr().err
        assert "already answers" in error and "hunter2" not in error
    finally:
        running.shutdown()
        running.server_close()


def test_a_server_that_appears_mid_run_is_an_error_not_a_skipped_release(line, capsys, monkeypatch):
    arguments, url, out = line
    port = int(url.rsplit(":", 1)[1].removesuffix("/v1"))
    real, started, foreign = server.running, [], []

    def running(command, base_url, log):
        started.append(command)
        if len(started) == 3:  # both ends ran and were stopped; now something else takes the port
            foreign.append(zoo.make_server(CLEAN, port=port))
            threading.Thread(target=foreign[0].serve_forever, daemon=True).start()
        return real(command, base_url, log)

    monkeypatch.setattr(server, "running", running)
    try:
        assert main(arguments(5, 3)) == 2
        error = capsys.readouterr().err
        assert "already answers" in error and "hunter2" not in error and len(started) == 3
        assert not (out / "bisect.json").exists()
    finally:
        for running_server in foreign:
            running_server.shutdown()
            running_server.server_close()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT])
def test_bisect_stops_the_server_when_it_is_killed(tmp_path, sig):
    pid_file = tmp_path / "server.pid"
    serve = shlex.join([sys.executable, "-c", "import os, pathlib, sys, time; p = pathlib.Path(sys.argv[1]); "
                        "p.with_suffix('.tmp').write_text(str(os.getpid())); os.replace(p.with_suffix('.tmp'), p); time.sleep(60)",
                        str(pid_file), "{release}"])
    (tmp_path / "releases.txt").write_text("a\nb\n")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "PYTHONPATH": str(Path(endpoint_parity.__file__).parent.parent)}
    script = subprocess.Popen([sys.executable, "-m", "endpoint_parity.cli", "bisect", "--releases", str(tmp_path / "releases.txt"),
                               "--server-cmd", serve, "--base-url", f"http://127.0.0.1:{port}/v1", "--model", "m",
                               "--out", str(tmp_path / "out")], env=env)
    pid = None
    try:
        deadline = time.monotonic() + 30
        while not pid_file.exists():  # the server is up, and bisect waits for it to answer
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
