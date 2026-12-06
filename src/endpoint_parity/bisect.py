"""`parity bisect`: finds the release at which a check starts, or stops, failing.

The releases are given oldest first. The first and the last are run, and every failing check that only one of
them has is a change to locate. Each is located by binary search over the releases between, a fresh server per
release; a release is run once however many changes need it. The search assumes that a check changes once
between the two ends: a check that flips back and forth gets one of its flips named, not all of them.
A release on which a check was not run (the request got no answer that could be checked, or the token
comparison was not reached because the text already differed) says nothing about that check: it is stepped
over for it, like a release that does not start.
Counted by default are prompt parity, which needs no generated text, and the spec violations of a stream.
Two of those, S004 and S009, and part of S010, can only fire on a streamed tool call, so they are as
repeatable as the model's decision to call a tool.
"""

from __future__ import annotations

import asyncio
import json
import re
import shlex
import time
from pathlib import Path

from . import __version__, server, stats
from .checks import Verdict

Key = tuple[str, str, str]  # fixture, mode, check


def counted(check: str, on: list[str] | None) -> bool:
    if on:
        return any(check.startswith(prefix) for prefix in on)
    return check.startswith("parity.") or check in stats.FAILS["stream.spec"]


def failing(verdicts: list[Verdict], on: list[str] | None) -> frozenset[Key]:
    return frozenset((v.fixture, v.mode, v.check) for v in verdicts if v.outcome == "fail" and counted(v.check, on))


UNANSWERED = frozenset({"transport", "http.rejected", "response.shape", "stream.error_event"})


def state(verdicts: list[Verdict], key: Key, on: list[str] | None) -> bool | None:
    """Does this release fail the check (True), pass it (False), or was the check not run on it (None)?"""
    fixture, mode, check = key
    if key in failing(verdicts, on):
        return True
    mine = [v for v in verdicts if v.fixture == fixture]
    if check.startswith("parity."):
        # The token comparison runs only after the text passed; a render the server refused compares nothing.
        return False if any(v.check == check and v.outcome != "skipped" for v in mine) else None
    for one in ("nonstream", "stream") if mode == "both" else (mode,):
        answers = [v for v in mine if v.mode == one]
        if not answers or any(v.outcome == "skipped" or v.check in UNANSWERED for v in answers):
            return None
    return False


def usable(verdicts: list[Verdict]) -> bool:
    """False when no request got an answer, or the server refused them all: nothing was checked on this release."""
    answered = [v for v in verdicts if v.outcome != "skipped"]
    return bool(answered) and not all(v.check == "http.rejected" for v in answered)


def search(n: int, like_last) -> tuple[int, int]:
    """`like_last(i)` says whether release i behaves like release n-1 (True), like release 0 (False), or could not be
    run (None). Returns (a, b): a is the last release like the first, b the first like the last. They are neighbours
    unless every release between them could not be run."""
    low, high = 0, n - 1
    while high - low > 1:
        middle = (low + high) // 2
        for i in sorted(range(low + 1, high), key=lambda i: (abs(i - middle), i)):
            state = like_last(i)
            if state is not None:
                break
        else:
            break
        if state:
            high = i
        else:
            low = i
    return low, high


def locate(n: int, probe, on: list[str] | None = None) -> tuple[list[dict], list[Key]]:
    """`probe(i)` returns the verdicts of release i, or None. One row per boundary and direction, keys grouped;
    and the keys that fail at one end and were not run at the other, which cannot be located."""
    first, last = probe(0), probe(n - 1)
    rows: dict[tuple, list[Key]] = {}
    unchecked = []
    for key in sorted(failing(first, on) ^ failing(last, on)):
        there = state(last, key, on)
        if None in (there, state(first, key, on)):
            unchecked.append(key)
            continue

        def like_last(i: int, key=key, there=there):
            verdicts = probe(i)
            now = None if verdicts is None else state(verdicts, key, on)
            return None if now is None else now == there

        rows.setdefault((*search(n, like_last), "appears" if there else "disappears"), []).append(key)
    changes = [{"change": change, "last_before": a, "first_after": b, "keys": keys} for (a, b, change), keys in sorted(rows.items())]
    return changes, unchecked


def read_releases(path: Path) -> list[str]:
    lines = [line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines()]
    releases = [line for line in lines if line]
    if len(releases) < 2:
        raise ValueError("the releases file must name at least two releases, oldest first, one per line")
    if len(set(releases)) != len(releases):
        raise ValueError("the releases file names a release twice")
    return releases


def markdown(report: dict) -> str:
    releases = report["releases"]
    run = [p for p in report["probes"] if p["failing"] is not None]
    lines = [
        "# Endpoint Parity bisection\n",
        f"Endpoint `{report['base_url']}`, model `{report['model']}`. {len(releases)} releases from `{releases[0]}` to "
        f"`{releases[-1]}`; {len(run)} were run, {len(report['probes']) - len(run)} could not be, "
        f"{report['requests']} requests in {report['seconds']} s.\n",
    ]
    if report["unchecked"]:
        keys = ", ".join(f"{fixture} {mode} {check}" for fixture, mode, check in report["unchecked"])
        lines.append(f"Not located: {keys}. These fail at one end and were not run at the other, so the two ends cannot be compared for them.\n")
    if not report["changes"]:
        lines.append("The first and the last release fail the same counted checks" +
                     (" where both ran them" if report["unchecked"] else "") + ": there is nothing to locate.\n")
    else:
        lines += ["| Change | Last release before | First release after | Checks |", "|---|---|---|---|"]
        for row in report["changes"]:
            a, b = row["last_before"], row["first_after"]
            between = "" if b - a == 1 else f" ({b - a - 1} between could not be run)"
            keys = "<br>".join(f"{fixture} {mode} {check}".replace("  ", " ") for fixture, mode, check in row["keys"])
            lines.append(f"| {row['change']} | `{releases[a]}` | `{releases[b]}`{between} | {keys} |")
        lines.append("\nEach row assumes its checks change once between the two ends. "
                     "Both releases of a row were run, and ran the row's checks.\n")
    lines += ["| Release | Result | Failing counted checks |", "|---|---|---|"]
    for p in sorted(report["probes"], key=lambda p: p["index"]):
        result = "run" if p["failing"] is not None else f"not run: {p['reason']}".replace("|", "\\|").replace("\n", " ")
        lines.append(f"| `{p['release']}` | {result} | {len(p['failing']) if p['failing'] is not None else ''} |")
    return "\n".join(lines) + "\n"


def bisect(releases: list[str], server_cmd: str, base_url: str, model: str, out: Path, check, on: list[str] | None = None) -> dict:
    """`check(on_request)` is a coroutine function that runs the fixtures and returns the verdicts."""
    probes: dict[int, dict] = {}
    seen: dict[int, list[Verdict] | None] = {}
    template = shlex.split(server_cmd)
    if (out / "bisect.json").exists() or (out / "probes").exists():
        raise ValueError(f"{out} already holds a bisection; choose a new --out")  # a failed rerun would leave the old report standing
    (out / "probes").mkdir(parents=True)
    started = time.monotonic()

    def probe(i: int) -> list[Verdict] | None:
        if i not in probes:
            seen[i] = None
            name = f"{i:03d}-" + re.sub(r"[^A-Za-z0-9._-]", "_", releases[i])
            record = probes[i] = {"index": i, "release": releases[i], "failing": None, "reason": None, "requests": 0}
            began = time.monotonic()

            async def count(request) -> None:
                record["requests"] += 1

            try:
                # Replaced in each argument after the split, so a release name with a space stays one argument.
                command = [part.replace("{release}", releases[i]) for part in template]
                with open(out / "probes" / f"{name}.log", "wb") as log, server.running(command, base_url, log):
                    verdicts = asyncio.run(check(count))
            except (server.NotStarted, OSError) as err:  # this release does not start here; its neighbours may
                record["reason"] = str(err)
            else:
                (out / "probes" / f"{name}.json").write_text(
                    json.dumps([v.to_dict() for v in verdicts], indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
                if usable(verdicts):
                    seen[i] = verdicts
                    record["failing"] = sorted(failing(verdicts, on))
                else:
                    record["reason"] = "no request got an answer that could be checked"
            record["seconds"] = round(time.monotonic() - began, 1)
            print(f"{releases[i]}: " + (record["reason"] or f"{len(record['failing'])} failing"), flush=True)
        return seen[i]

    with server.signals():
        for end in (0, len(releases) - 1):
            if probe(end) is None:
                raise ValueError(f"release {releases[end]} could not be run ({probes[end]['reason']}); "
                                 "both ends are needed. Its server log is in " + str(out / "probes"))
        changes, unchecked = locate(len(releases), probe, on)
    return {
        "tool_version": __version__, "base_url": stats.public_url(base_url), "model": model, "releases": releases,
        "counted": on or ["parity.", *sorted(stats.FAILS["stream.spec"])],
        "changes": changes, "unchecked": unchecked, "probes": [probes[i] for i in sorted(probes)],
        "requests": sum(p["requests"] for p in probes.values()), "seconds": round(time.monotonic() - started, 1),
    }
