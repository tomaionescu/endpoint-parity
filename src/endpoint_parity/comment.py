"""Run by action.yml after `parity check`: writes the report to the job summary and posts or updates one comment
on the pull request. Never fails the step: the step after it fails the job on the check's exit code."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx

MARKER = "<!-- endpoint-parity -->"
LIMIT = 60_000  # characters; GitHub's comment limit (said to be 65,536) is not in its docs
SUMMARY_LIMIT = 250_000  # characters: even at 4 bytes each, under the 1 MiB a step summary may have
MEANING = {"0": "no failure", "1": "at least one failure", "2": "setup problem or no answer"}


def body(report: str | None, exit_code: str, run_url: str | None, limit: int = LIMIT, rest: str = "the job summary") -> str:
    parts = [f"{MARKER}\n### Endpoint Parity: exit code {exit_code} ({MEANING.get(exit_code, 'unexpected')})"]
    if report is None:
        parts.append("No report was written; see the job log.")
    else:
        # Verdict details quote the server: a public comment must not mention people or open a comment that hides the rest.
        report = report.replace("@", "@\u200b").replace("<!--", "<\u200b!--")
        if len(report) > limit:
            report = report[: report.rfind("\n", 0, limit) + 1 or limit]
            parts += [report.rstrip("\n"), f"Report cut at {limit:,} characters; the full report is in {rest}."]
        else:
            parts.append(report.rstrip("\n"))
    if run_url:
        parts.append(f"[Run {run_url.rsplit('/', 1)[-1]}]({run_url})")
    return "\n\n".join(parts) + "\n"  # blank lines: a link right under the table would become a table row


def ours(comment: dict, author: str) -> bool:
    """A marker comment written by the Action's own bot: anyone can post a comment that starts with MARKER."""
    user = comment.get("user") or {}
    return (comment.get("body") or "").startswith(MARKER) and user.get("type") == "Bot" and user.get("login") == author


def upsert(client: httpx.Client, api: str, repo: str, number: int, text: str, author: str = "github-actions[bot]") -> str:
    """Update the first marker comment `author` wrote, or post a new one. Raises httpx.HTTPError."""
    issues = f"{api.rstrip('/')}/repos/{repo}/issues"
    for page in range(1, 11):
        comments = client.get(f"{issues}/{number}/comments", params={"per_page": 100, "page": page}).raise_for_status().json()
        old = next((c["id"] for c in comments if ours(c, author)), None)
        if old is not None:
            if client.patch(f"{issues}/comments/{old}", json={"body": text}).is_success:
                return "updated"
            break  # this token may not edit it: post a new one
        if len(comments) < 100:
            break
    client.post(f"{issues}/{number}/comments", json={"body": text}).raise_for_status()
    return "created"


def main() -> int:
    env = os.environ
    path = Path(env.get("REPORT", "parity-out/report.md"))
    report = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
    code = env.get("EXIT_CODE", "")
    parts = [env.get(name) for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID")]
    run_url = "{}/{}/actions/runs/{}".format(*parts) if all(parts) else None
    if env.get("GITHUB_STEP_SUMMARY"):  # needs no token, so it also works on a pull request from a fork
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write(body(report, code, run_url, SUMMARY_LIMIT, str(path)))
    if env.get("COMMENT") != "true":
        return 0
    try:
        number = int(json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))["pull_request"]["number"])
    except (KeyError, TypeError, ValueError, OSError):
        print("endpoint-parity: this run is not for a pull request, so no comment")
        return 0
    headers = {"Authorization": f"Bearer {env.get('GITHUB_TOKEN', '')}", "Accept": "application/vnd.github+json"}
    try:
        with httpx.Client(headers=headers, timeout=30) as client:
            done = upsert(client, env.get("GITHUB_API_URL", "https://api.github.com"), env["GITHUB_REPOSITORY"], number,
                          body(report, code, run_url), env.get("COMMENT_AUTHOR") or "github-actions[bot]")
    except Exception as err:  # a comment problem never changes the job result; the message never carries the token
        why = f"HTTP {err.response.status_code}" if isinstance(err, httpx.HTTPStatusError) else type(err).__name__
        print(f"::warning::endpoint-parity could not post the pull-request comment ({why}). This is normal for a pull "
              "request from a fork, where the token is read-only. The report is in the job summary.")
        return 0
    print(f"endpoint-parity: pull-request comment {done}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
