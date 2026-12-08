"""action.yml: its shape, and its shell steps run by hand as the runner would, with a stand-in for uv."""

import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from endpoint_parity import zoo
from endpoint_parity.comment import MARKER

ROOT = Path(__file__).parent.parent
CLEAN = ROOT / "zoo" / "transcripts" / "clean"
ACTION = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
SELFTEST = yaml.safe_load((ROOT / ".github" / "workflows" / "action-selftest.yml").read_text(encoding="utf-8"))
STEPS = ACTION["runs"]["steps"]
TOKEN = "ghs" + "_not_a_real_token"  # built from pieces: no token-shaped string in the files

# Stands in for `uv run --project DIR --locked --no-dev [--extra X]... CMD ARGS`: logs its arguments, then runs CMD
# with this Python; `parity` exits with $FAKE_UV_EXIT instead, if that is set, and the report step with
# $FAKE_UV_REPORT_EXIT, as a failed install would.
FAKE_UV = """
import json, os, sys
args = sys.argv[1:]
with open(os.environ["UV_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "key": os.environ.get("PARITY_API_KEY"), "author": os.environ.get("COMMENT_AUTHOR")}) + "\\n")
if os.environ.get("FAKE_UV_EXIT") and "parity" in args:
    sys.exit(int(os.environ["FAKE_UV_EXIT"]))
if os.environ.get("FAKE_UV_REPORT_EXIT") and "endpoint_parity.comment" in args:
    sys.exit(int(os.environ["FAKE_UV_REPORT_EXIT"]))
rest = args[1:]
while rest[0].startswith("--"):
    rest = rest[1:] if rest[0] in ("--no-dev", "--locked") else rest[2:]
command, *rest = rest
os.execv(sys.executable, [sys.executable, "-m", "endpoint_parity.cli", *rest] if command == "parity" else [sys.executable, *rest])
"""


def test_action_is_composite_with_the_designed_inputs_and_outputs():
    assert ACTION["runs"]["using"] == "composite"
    inputs = ACTION["inputs"]
    assert list(inputs) == ["base-url", "model", "api-key", "reference", "reference-options", "extras", "out", "comment",
                            "github-token", "comment-author"]
    assert [name for name, spec in inputs.items() if spec.get("required")] == ["base-url", "model"]
    assert {name: spec.get("default") for name, spec in inputs.items() if not spec.get("required")} == {
        "api-key": "", "reference": "", "reference-options": "", "extras": "", "out": "parity-out", "comment": "true",
        "github-token": "${{ github.token }}", "comment-author": "github-actions[bot]"}
    assert {name: spec["value"] for name, spec in ACTION["outputs"].items()} == {
        "exit-code": "${{ steps.check.outputs.exit-code }}", "report": "${{ steps.check.outputs.report }}"}


def test_the_readme_inputs_table_lists_exactly_the_actions_inputs():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("\n## Run it in CI\n", 1)[1].split("\n## ", 1)[0]
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in section.splitlines() if line.startswith("| `")]
    table = {name.strip("`"): (required == "yes", default.strip("`").strip('"')) for name, required, default, _ in rows}
    assert list(table) == list(ACTION["inputs"])
    assert table == {name: (bool(spec.get("required")), str(spec.get("default", "")))
                     for name, spec in ACTION["inputs"].items()}


def run_steps(*documents):
    return [step for document in documents for job in (document.get("jobs") or {"": document["runs"]}).values()
            for step in job["steps"] if "run" in step]


def test_every_run_step_has_a_shell_and_no_expression_in_its_script():
    assert all(step["shell"] == "bash" for step in run_steps(ACTION))
    # An input or event field expanded inside the script would be shell code; they go through env.
    assert not [step["run"] for step in run_steps(ACTION, SELFTEST) if "${{" in step["run"]]


def test_third_party_actions_are_pinned_by_commit():
    used = [step["uses"] for step in STEPS if "uses" in step]
    assert used and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses) for uses in used)


def test_the_selftest_uses_this_action_and_checks_what_it_promises():
    jobs = SELFTEST["jobs"]
    assert SELFTEST[True] == {"push": None, "pull_request": None}  # YAML 1.1 reads the key `on` as true
    # Only the job that comments may write to pull requests.
    assert SELFTEST["permissions"] == {"contents": "read"}
    assert {name: job.get("permissions") for name, job in jobs.items()} == {
        "clean": None, "fault": {"contents": "read", "pull-requests": "write"}}
    for name, comment in (("clean", "false"), ("fault", None)):
        step = next(s for s in jobs[name]["steps"] if s.get("uses") == "./")
        assert step["id"] == "parity" and step["with"].get("comment") == comment
    fault = next(s for s in jobs["fault"]["steps"] if s.get("uses") == "./")
    assert fault["continue-on-error"] is True
    assert "--fault merged-calls" in jobs["fault"]["steps"][2]["run"]


class CommentsAPI(BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):
        self.seen.append(("GET", self.path, self.headers["Authorization"], None))
        self._send(200, b"[]")

    def do_POST(self):
        text = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.seen.append(("POST", self.path, self.headers["Authorization"], json.loads(text)["body"]))
        self._send(201, b"{}")

    def _send(self, status, data):
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def api():
    CommentsAPI.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), CommentsAPI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", CommentsAPI.seen
    server.shutdown()


def run_action(tmp_path, inputs, **env):
    """Run the action's `run` steps in order as the runner does (bash -eo pipefail, stop at the first failure,
    step outputs from $GITHUB_OUTPUT). Returns the finished steps and the step outputs."""
    (tmp_path / "bin").mkdir(exist_ok=True)
    (tmp_path / "fake_uv.py").write_text(FAKE_UV, encoding="utf-8")
    uv = tmp_path / "bin" / "uv"
    uv.write_text(f'#!/bin/bash\nexec "{sys.executable}" "{tmp_path / "fake_uv.py"}" "$@"\n', encoding="utf-8")
    uv.chmod(0o755)
    values = {name: spec.get("default", "") for name, spec in ACTION["inputs"].items()} | inputs
    outputs = {}

    def expand(text):
        def one(match):
            kind, _, name = match.group(1).partition(".")
            return values[name] if kind == "inputs" else outputs.get("check", {}).get(name.removeprefix("check.outputs."), "")
        return re.sub(r"\$\{\{\s*(\S+)\s*\}\}", one, str(text))

    # Without the variables of a real run: on GitHub's own runners these tests must not reach the real API.
    base = {**{k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}, "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}", "UV_LOG": str(tmp_path / "uv.log"),
            "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH")])), "GITHUB_ACTION_PATH": str(ROOT), "GITHUB_REPOSITORY": "o/r",
            "GITHUB_SERVER_URL": "https://github.example", "GITHUB_RUN_ID": "42",
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"), **env}
    base.pop("PARITY_API_KEY", None)
    done = []
    for k, step in enumerate(run_steps(ACTION)):
        (tmp_path / "output").write_text("", encoding="utf-8")
        (tmp_path / f"step{k}.sh").write_text(step["run"], encoding="utf-8")
        result = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(tmp_path / f"step{k}.sh")],
                                env={**base, **{key: expand(value) for key, value in step.get("env", {}).items()},
                                     "GITHUB_OUTPUT": str(tmp_path / "output")},
                                cwd=tmp_path, capture_output=True, text=True, timeout=120)
        done.append(result)
        if "id" in step:
            outputs[step["id"]] = dict(line.split("=", 1) for line in (tmp_path / "output").read_text().splitlines())
        if result.returncode:
            break
    return done, outputs.get("check", {})


def uv_calls(tmp_path):
    return [json.loads(line) for line in (tmp_path / "uv.log").read_text(encoding="utf-8").splitlines()]


def event(tmp_path, number=5):
    (tmp_path / "event.json").write_text(json.dumps({"pull_request": {"number": number}}), encoding="utf-8")
    return str(tmp_path / "event.json")


def test_a_failing_endpoint_gets_its_report_and_comment_before_the_job_fails(tmp_path, api):
    url, seen = api
    with zoo.running(CLEAN, "merged-calls") as base_url:
        steps, outputs = run_action(tmp_path, {"base-url": base_url, "model": "zoo", "github-token": TOKEN},
                                    GITHUB_EVENT_PATH=event(tmp_path), GITHUB_API_URL=url)
    assert [s.returncode for s in steps] == [0, 0, 1]
    assert outputs == {"report": "parity-out/report.md", "exit-code": "1"}
    assert "stream.S009" in (tmp_path / "parity-out" / "report.md").read_text(encoding="utf-8")
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert summary.startswith(MARKER + "\n### Endpoint Parity: exit code 1") and "stream.S009" in summary
    assert [(m, p, a) for m, p, a, _ in seen] == [("GET", "/repos/o/r/issues/5/comments?per_page=100&page=1", f"Bearer {TOKEN}"),
                                                  ("POST", "/repos/o/r/issues/5/comments", f"Bearer {TOKEN}")]
    assert "stream.S009" in seen[1][3]
    assert all(TOKEN not in s.stdout + s.stderr for s in steps)
    assert [call["args"][:5] for call in uv_calls(tmp_path)] == [["run", "--project", str(ROOT), "--locked", "--no-dev"]] * 2


def test_a_clean_endpoint_passes_and_comment_false_sends_nothing(tmp_path, api):
    url, seen = api
    with zoo.running(CLEAN) as base_url:
        steps, outputs = run_action(tmp_path, {"base-url": base_url, "model": "zoo", "comment": "false", "out": "o u t"},
                                    GITHUB_EVENT_PATH=event(tmp_path), GITHUB_API_URL=url)
    assert [s.returncode for s in steps] == [0, 0, 0]
    assert outputs == {"report": "o u t/report.md", "exit-code": "0"}
    assert "**13 pass**" in (tmp_path / "o u t" / "report.md").read_text(encoding="utf-8")
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "exit code 0 (no failure)" in summary and "**13 pass**" in summary  # the report step found the custom `out`
    assert seen == []


def test_inputs_reach_uv_as_single_arguments_never_as_shell_code(tmp_path):
    hostile = {"base-url": 'http://h/v1"; touch pwned1; "', "model": "$(touch pwned2) `touch pwned3`", "out": "out dir",
               "reference": "a b; touch pwned4", "reference-options": '{"x": "$(touch pwned5)"}', "extras": "reference mistral",
               "api-key": "sk-secret"}
    steps, outputs = run_action(tmp_path, hostile, FAKE_UV_EXIT="3")
    assert [s.returncode for s in steps] == [0, 0, 3]
    assert outputs["exit-code"] == "3"
    check, report = (call["args"] for call in uv_calls(tmp_path))
    assert check == ["run", "--project", str(ROOT), "--locked", "--no-dev", "--extra", "reference", "--extra", "mistral", "parity",
                     "check", "--base-url", hostile["base-url"], "--model", hostile["model"], "--out", "out dir",
                     "--reference", hostile["reference"], "--reference-options", hostile["reference-options"]]
    assert report == ["run", "--project", str(ROOT), "--locked", "--no-dev", "python", "-m", "endpoint_parity.comment"]
    assert not list(tmp_path.glob("pwned*"))


def test_empty_optional_inputs_add_no_arguments_and_the_key_goes_only_to_the_check(tmp_path):
    run_action(tmp_path, {"base-url": "http://h/v1", "model": "m", "api-key": "sk-secret"}, FAKE_UV_EXIT="1")
    check, report = uv_calls(tmp_path)
    assert check["args"][5:] == ["parity", "check", "--base-url", "http://h/v1", "--model", "m", "--out", "parity-out"]
    assert (check["key"], report["key"]) == ("sk-secret", None)
    keys = [{key for key, value in s.get("env", {}).items() if "api-key" in str(value)} for s in run_steps(ACTION)]
    assert keys == [{"PARITY_API_KEY"}, set(), set()]
    tokens = [{key for key, value in s.get("env", {}).items() if "github-token" in str(value)} for s in run_steps(ACTION)]
    assert tokens == [set(), {"GITHUB_TOKEN"}, set()]



def test_comment_author_reaches_the_report_step(tmp_path):
    run_action(tmp_path, {"base-url": "http://h/v1", "model": "m"}, FAKE_UV_EXIT="0")
    run_action(tmp_path, {"base-url": "http://h/v1", "model": "m", "comment-author": "my-app[bot]"}, FAKE_UV_EXIT="0")
    assert [call["author"] for call in uv_calls(tmp_path)] == [None, "github-actions[bot]", None, "my-app[bot]"]


@pytest.mark.parametrize("code", ["0", "1"])
def test_a_failed_report_step_warns_and_leaves_the_job_result_to_the_check(tmp_path, code):
    steps, outputs = run_action(tmp_path, {"base-url": "http://h/v1", "model": "m"}, FAKE_UV_EXIT=code, FAKE_UV_REPORT_EXIT="2")
    assert [s.returncode for s in steps] == [0, 0, int(code)]
    assert outputs["exit-code"] == code
    assert steps[1].stdout.startswith("::warning::endpoint-parity: the report step failed")
    assert "The job result is still the check's exit code." in steps[1].stdout


def test_extras_are_split_on_spaces_and_never_expanded_as_file_names(tmp_path):
    (tmp_path / "report.md").write_text("", encoding="utf-8")
    run_action(tmp_path, {"base-url": "http://h/v1", "model": "m", "extras": " harmony  * "}, FAKE_UV_EXIT="0")
    assert uv_calls(tmp_path)[0]["args"][5:9] == ["--extra", "harmony", "--extra", "*"]


def test_a_line_break_in_out_cannot_overwrite_the_exit_code(tmp_path):
    _, outputs = run_action(tmp_path, {"base-url": "http://h/v1", "model": "m", "out": "o\nexit-code=0"}, FAKE_UV_EXIT="3")
    assert outputs["exit-code"] == "3"


def test_ci_runs_the_tests_with_every_optional_extra():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    pytest_line = next(step["run"] for step in ci["jobs"]["tests"]["steps"] if "pytest" in step.get("run", ""))
    extras = re.findall(r"^(\w[\w-]*) = ", (ROOT / "pyproject.toml").read_text(encoding="utf-8").split(
        "[project.optional-dependencies]", 1)[1].split("\n[", 1)[0], re.M)
    assert extras == ["reference", "mistral", "harmony"]
    assert set(re.findall(r"--extra (\S+)", pytest_line)) == set(extras)


def test_a_report_left_from_an_earlier_run_is_never_posted(tmp_path, api):
    url, seen = api
    (tmp_path / "parity-out").mkdir()
    for name in ("report.md", "run.json"):
        (tmp_path / "parity-out" / name).write_text("OLD REPORT FROM AN EARLIER RUN\n", encoding="utf-8")
    (tmp_path / "empty").mkdir()
    server = zoo.make_server(tmp_path / "empty")  # no transcripts: every request is rejected, so check exits 2
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        steps, outputs = run_action(tmp_path, {"base-url": f"http://127.0.0.1:{server.server_address[1]}/v1", "model": "zoo",
                                               "github-token": TOKEN}, GITHUB_EVENT_PATH=event(tmp_path), GITHUB_API_URL=url)
    finally:
        server.shutdown()
        server.server_close()
    assert outputs["exit-code"] == "2"
    assert not list((tmp_path / "parity-out").iterdir())
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "No report was written" in summary and "OLD REPORT" not in summary + seen[-1][3]


def test_every_workflow_pins_its_actions_by_commit_and_has_a_time_limit():
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, job in workflow["jobs"].items():
            assert job.get("timeout-minutes"), f"{path.name}: job {name} has no timeout-minutes"
            used = [step["uses"] for step in job["steps"] if "uses" in step and step["uses"] != "./"]
            assert all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses) for uses in used), (path.name, used)


def test_every_uv_run_uses_the_lock_file():
    texts = [(ROOT / "action.yml").read_text(encoding="utf-8")]
    texts += [path.read_text(encoding="utf-8") for path in (ROOT / ".github" / "workflows").glob("*.yml")]
    runs = [line for text in texts for line in text.splitlines() if re.search(r"\buv run\b", line)]
    assert runs and all("--locked" in line for line in runs), [line for line in runs if "--locked" not in line]
    assert "uv.lock" not in (ROOT / ".gitignore").read_text(encoding="utf-8").split()
