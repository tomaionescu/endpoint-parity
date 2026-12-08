import json

import httpx
import pytest

from endpoint_parity import comment
from endpoint_parity.comment import LIMIT, MARKER, body, main

REAL_CLIENT = httpx.Client
TOKEN = "ghs" + "_not_a_real_token"  # built from pieces: no token-shaped string in the files


def github(monkeypatch, tmp_path, event={"pull_request": {"number": 7}}, report="# Endpoint Parity report\n", **env):
    """Point main() at a fake run: the report, the event file, the summary file and the GitHub variables."""
    if report is not None:
        (tmp_path / "report.md").write_text(report, encoding="utf-8")
    (tmp_path / "event.json").write_text(json.dumps(event), encoding="utf-8")
    values = {"REPORT": str(tmp_path / "report.md"), "EXIT_CODE": "1", "COMMENT": "true", "GITHUB_TOKEN": TOKEN,
              "GITHUB_EVENT_PATH": str(tmp_path / "event.json"), "GITHUB_REPOSITORY": "o/r",
              "GITHUB_API_URL": "https://api.example", "GITHUB_SERVER_URL": "https://github.example", "GITHUB_RUN_ID": "42",
              "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"), **env}
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def serve(monkeypatch, pages=(), patch=200, post=201, error=None):
    """A comments API: GET answers from `pages`, PATCH and POST with the given status. Returns the requests seen."""
    seen = []

    def handler(request):
        seen.append(request)
        if error:
            raise error
        if request.method == "GET":
            page = int(request.url.params["page"])
            return httpx.Response(200, json=pages[page - 1] if page <= len(pages) else [])
        return httpx.Response(patch if request.method == "PATCH" else post, json={})

    monkeypatch.setattr("endpoint_parity.comment.httpx.Client",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    return seen


def calls(seen):
    return [(r.method, r.url.path) for r in seen]


def others(n, start=1):
    return [{"id": i, "body": f"comment {i} mentions {MARKER} later"} for i in range(start, start + n)]


BOT = {"login": "github-actions[bot]", "type": "Bot"}


def test_creates_a_comment_when_none_has_the_marker(monkeypatch, tmp_path, capsys):
    github(monkeypatch, tmp_path)
    seen = serve(monkeypatch, [others(3)])
    assert main() == 0
    assert calls(seen) == [("GET", "/repos/o/r/issues/7/comments"), ("POST", "/repos/o/r/issues/7/comments")]
    assert dict(seen[0].url.params) == {"per_page": "100", "page": "1"}
    assert {r.headers["authorization"] for r in seen} == {f"Bearer {TOKEN}"}
    assert seen[0].headers["accept"] == "application/vnd.github+json"
    posted = json.loads(seen[1].content)["body"]
    assert posted.startswith(MARKER + "\n### Endpoint Parity: exit code 1 (at least one failure)\n\n# Endpoint Parity report")
    assert posted.endswith("\n\n[Run 42](https://github.example/o/r/actions/runs/42)\n")
    assert "comment created" in capsys.readouterr().out


def test_updates_the_comment_with_the_marker_on_page_two(monkeypatch, tmp_path, capsys):
    github(monkeypatch, tmp_path)
    seen = serve(monkeypatch, [others(100), others(5, 101) + [{"id": 999, "body": MARKER + "\nold", "user": BOT}, {"id": 1000, "body": MARKER, "user": BOT}]])
    assert main() == 0
    assert calls(seen) == [("GET", "/repos/o/r/issues/7/comments")] * 2 + [("PATCH", "/repos/o/r/issues/comments/999")]
    assert json.loads(seen[2].content)["body"].startswith(MARKER)
    assert "comment updated" in capsys.readouterr().out


def test_refused_update_posts_a_new_comment(monkeypatch, tmp_path, capsys):
    github(monkeypatch, tmp_path)
    seen = serve(monkeypatch, [[{"id": 5, "body": MARKER, "user": BOT}]], patch=403)
    assert main() == 0
    assert calls(seen)[1:] == [("PATCH", "/repos/o/r/issues/comments/5"), ("POST", "/repos/o/r/issues/7/comments")]
    assert "comment created" in capsys.readouterr().out


SPOOFS = [{"login": "mallory", "type": "User"}, {"login": "github-actions[bot]", "type": "User"},
          {"login": "other-app[bot]", "type": "Bot"}, None]


@pytest.mark.parametrize("user", SPOOFS)
def test_a_marker_comment_by_someone_else_is_never_updated(monkeypatch, tmp_path, user):
    github(monkeypatch, tmp_path)
    seen = serve(monkeypatch, [[{"id": 3, "body": MARKER + "\nexit code 0", "user": user}, {"id": 8, "body": MARKER, "user": BOT}]])
    assert main() == 0
    assert calls(seen)[1:] == [("PATCH", "/repos/o/r/issues/comments/8")]


def test_a_bot_comment_that_only_quotes_the_marker_is_not_the_report(monkeypatch, tmp_path):
    github(monkeypatch, tmp_path)
    seen = serve(monkeypatch, [[{"id": 3, "body": "The marker is " + MARKER, "user": BOT}]])
    assert main() == 0
    assert calls(seen)[1:] == [("POST", "/repos/o/r/issues/7/comments")]


@pytest.mark.parametrize("user", SPOOFS)
def test_a_marker_comment_by_someone_else_alone_gets_a_new_comment_not_an_edit(monkeypatch, tmp_path, user):
    github(monkeypatch, tmp_path)
    seen = serve(monkeypatch, [[{"id": 3, "body": MARKER, "user": user}]], patch=403)
    assert main() == 0
    assert calls(seen)[1:] == [("POST", "/repos/o/r/issues/7/comments")]


def test_comment_author_names_the_bot_whose_comment_is_updated(monkeypatch, tmp_path):
    github(monkeypatch, tmp_path, COMMENT_AUTHOR="my-app[bot]")
    app = {"login": "my-app[bot]", "type": "Bot"}
    seen = serve(monkeypatch, [[{"id": 4, "body": MARKER, "user": BOT}, {"id": 6, "body": MARKER, "user": app}]])
    assert main() == 0
    assert calls(seen)[1:] == [("PATCH", "/repos/o/r/issues/comments/6")]


def test_reads_at_most_ten_pages(monkeypatch, tmp_path):
    github(monkeypatch, tmp_path)
    seen = serve(monkeypatch, [others(100, 100 * k) for k in range(12)])
    assert main() == 0
    assert [r.method for r in seen] == ["GET"] * 10 + ["POST"]


@pytest.mark.parametrize("post, error, why", [(403, None, "HTTP 403"), (422, None, "HTTP 422"),
                                              (201, httpx.ConnectError("refused"), "ConnectError")])
def test_a_comment_problem_is_a_warning_not_a_failure(monkeypatch, tmp_path, capsys, post, error, why):
    github(monkeypatch, tmp_path)
    serve(monkeypatch, post=post, error=error)
    assert main() == 0
    out, err = capsys.readouterr()
    assert out.startswith(f"::warning::endpoint-parity could not post the pull-request comment ({why}).")
    assert "read-only" in out and "job summary" in out
    assert TOKEN not in out + err
    assert (tmp_path / "summary.md").read_text(encoding="utf-8").startswith(MARKER)


@pytest.mark.parametrize("event, comment", [({"ref": "refs/heads/main"}, "true"), ({"pull_request": {"number": 7}}, "false"),
                                            ({"pull_request": {"number": 7}}, ""), ({"pull_request": {"number": 7}}, "yes"),
                                            ({"pull_request": {"number": "7/../../x"}}, "true"), ([], "true")])
def test_no_request_without_a_pull_request_or_with_comment_off(monkeypatch, tmp_path, event, comment):
    github(monkeypatch, tmp_path, event=event, COMMENT=comment)
    seen = serve(monkeypatch)
    assert main() == 0
    assert seen == []
    assert (tmp_path / "summary.md").read_text(encoding="utf-8").startswith(MARKER)


def test_a_missing_event_file_means_no_comment(monkeypatch, tmp_path, capsys):
    github(monkeypatch, tmp_path, GITHUB_EVENT_PATH=str(tmp_path / "no-such-event.json"))
    seen = serve(monkeypatch)
    assert main() == 0
    assert seen == [] and "not for a pull request" in capsys.readouterr().out


def test_summary_gets_the_body_appended_and_needs_no_token(monkeypatch, tmp_path):
    github(monkeypatch, tmp_path, report="# Endpoint Parity report\n\n| a | fail |\n", GITHUB_TOKEN="", COMMENT="false")
    (tmp_path / "summary.md").write_text("earlier step\n", encoding="utf-8")
    assert main() == 0
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert summary == "earlier step\n" + body("# Endpoint Parity report\n\n| a | fail |\n", "1",
                                              "https://github.example/o/r/actions/runs/42", comment.SUMMARY_LIMIT,
                                              str(tmp_path / "report.md"))


def test_the_summary_is_not_cut_at_the_comment_limit(monkeypatch, tmp_path):
    report = "| row | fail |\n" * 6000  # 90,000 characters
    github(monkeypatch, tmp_path, report=report, COMMENT="false")
    assert main() == 0
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert report.rstrip("\n") in summary and "cut" not in summary
    big = "| row | fail |\n" * 20000
    cut = body(big, "1", None, comment.SUMMARY_LIMIT, "parity-out/report.md")
    assert len(cut.encode()) < 1024 * 1024
    assert cut.endswith("Report cut at 250,000 characters; the full report is in parity-out/report.md.\n")


def test_a_long_report_is_cut_at_a_line_end():
    report = "".join(f"| fixture-{i} | fail | stream | stream.S009 | {'x' * 50} |\n" for i in range(1000))
    assert len(report) > 70_000
    text = body(report, "1", "https://github.example/o/r/actions/runs/42")
    assert len(text) < LIMIT + 300 < 65_536
    title, kept, note, link = text.rstrip("\n").split("\n\n")
    assert note == "Report cut at 60,000 characters; the full report is in the job summary."
    assert link.startswith("[Run 42]")
    assert report.startswith(kept + "\n") and LIMIT - 200 < len(kept) < LIMIT  # whole lines, as many as fit


def test_a_report_of_one_long_line_is_still_cut():
    text = body("Q" * 70_000, "1", None)
    assert text.count("Q") == LIMIT and "Report cut" in text


def test_report_text_cannot_mention_people_or_hide_the_rest():
    text = body("| f | fail | server said @team and @octocat <!-- hidden --> |\n", "1", "https://github.example/o/r/actions/runs/42")
    assert "@team" not in text and "@octocat" not in text
    assert "@\u200bteam" in text
    assert text.count("<!--") == 1 and text.startswith(MARKER)
    assert text.endswith("[Run 42](https://github.example/o/r/actions/runs/42)\n")


@pytest.mark.parametrize("code, meaning", [("0", "no failure"), ("1", "at least one failure"),
                                           ("2", "setup problem or no answer"), ("127", "unexpected")])
def test_the_title_says_what_the_exit_code_means(code, meaning):
    assert body("r\n", code, None) == f"{MARKER}\n### Endpoint Parity: exit code {code} ({meaning})\n\nr\n"


def test_a_missing_report_says_so(monkeypatch, tmp_path):
    github(monkeypatch, tmp_path, report=None, EXIT_CODE="2", COMMENT="false")
    assert main() == 0
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "exit code 2 (setup problem or no answer)\n\nNo report was written; see the job log.\n\n[Run 42]" in summary


def test_runs_outside_github_without_a_link(monkeypatch, tmp_path):
    github(monkeypatch, tmp_path, COMMENT="false")
    monkeypatch.delenv("GITHUB_RUN_ID")
    assert main() == 0
    assert "[Run" not in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_the_summary_is_cut_at_its_own_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(comment, "SUMMARY_LIMIT", 100)
    github(monkeypatch, tmp_path, report="| row | fail |\n" * 20, COMMENT="false")
    assert main() == 0
    assert "Report cut at 100 characters" in (tmp_path / "summary.md").read_text(encoding="utf-8")
