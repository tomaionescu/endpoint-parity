"""The A/A protocol for `parity compare`: sample one server many times, each run on a freshly started server, and
count how often compare alarms between runs that should not differ.

    uv run python tools/aa_rate.py --server-cmd "llama-server -m FILE --port 8081 --jinja -c 16384 -np 4" \\
        --base-url http://127.0.0.1:8081/v1 --model NAME --runs 12 --samples 10 --temperature 0.7 --out DIR
    uv run python tools/aa_rate.py --summarise-only DIR

Run k starts the server command (split like a shell line, run without a shell, in a process group of its own),
waits until GET /health answers 200 (GET /v1/models instead only when /health answers 404), samples the core
fixtures with seed base 100000 * (k + 1), writes DIR/run-K.json (the server's output goes to DIR/run-K.log), stops
the whole process group and checks that nothing answers any more before the next start. SIGTERM, SIGHUP and SIGINT
(Ctrl-C) stop the server too. POSIX only. --max-tokens N replaces every fixture's max_tokens, so that an arm whose
answers are cut off, and whose pass rates are therefore in the middle, can be measured; the fixture hashes then differ
from a normal run. The API key, if the endpoint needs one, is read from PARITY_API_KEY.

DIR/summary.json, also printed:
- every ordered pair of runs (i as baseline, j as target, i != j) with the classes that alarm: the test is one-sided,
  so i against j and j against i are two different comparisons, and 12 runs give 132; the count of alarming pairs,
  and of those with run 0 as baseline and with run 0 as target;
- per class, the strata that are degenerate (every sample of every run passes, or every one fails): a class with
  only such strata cannot alarm and says nothing;
- per class, a homogeneity check of run-to-run drift: the sum over strata of the chi-square statistic of the
  runs x (pass, fail) table, against the same sum after shuffling the samples between runs within each stratum;
- requests and seconds per run.
"""

import argparse
import json
import os
import random
import shlex
import signal
import subprocess
import time
from contextlib import contextmanager
from dataclasses import replace
from itertools import permutations
from pathlib import Path

import httpx

from endpoint_parity import runner, stats
from endpoint_parity.cli import CORE
from endpoint_parity.fixture import load_dir

STARTUP = 900  # seconds a server may take to load its model
SHUFFLES = 2000
_held: list | None = None  # while a list, SIGTERM, SIGHUP and SIGINT wait in it
_raised: list = []  # signals already raised: Python ignores the exit if it lands in a __del__ or a weakref callback


def ready(base_url: str) -> bool:
    """/health decides: llama-server answers /v1/models while it still loads the model. /v1/models only without /health."""
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        status = httpx.get(root + "/health", timeout=2).status_code
        if status == 404:
            status = httpx.get(base_url.rstrip("/") + "/models", timeout=2).status_code
    except httpx.HTTPError:
        return False
    return status == 200


def wait_ready(process: subprocess.Popen, base_url: str) -> None:
    deadline = time.monotonic() + STARTUP
    while not ready(base_url):
        if process.poll() is not None:
            raise RuntimeError(f"the server command exited with code {process.returncode} before it answered")
        if time.monotonic() > deadline:
            raise RuntimeError(f"the server did not answer within {STARTUP} seconds")
        time.sleep(0.5)


def stop(process: subprocess.Popen, base_url: str) -> None:
    """Stop the server and everything it started, then make sure nothing answers any more."""
    for sig, grace in ((signal.SIGTERM, 30), (signal.SIGKILL, 10)):
        try:
            os.killpg(process.pid, sig)  # the group: a server that starts runners of its own takes them along
        except (ProcessLookupError, PermissionError):
            break  # nothing is left in the group; macOS answers EPERM when only unreaped zombies are
        try:
            process.wait(grace)
        except subprocess.TimeoutExpired:
            pass
    deadline = time.monotonic() + 10
    while ready(base_url):
        if time.monotonic() > deadline:
            raise RuntimeError(f"something still answers at {stats.public_url(base_url)} after the server was stopped")
        time.sleep(0.2)


def measure(args: argparse.Namespace) -> list[dict]:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    fixtures = load_dir(CORE)
    if args.max_tokens:
        fixtures = [replace(fx, max_tokens=args.max_tokens) for fx in fixtures]
    runs = []
    for k in range(args.runs):
        if ready(args.base_url):
            raise RuntimeError(f"something already answers at {stats.public_url(args.base_url)}: "
                               "the run would not be on a fresh server")
        with open(out / f"run-{k}.log", "wb") as log:
            process = None
            try:
                with holding():
                    process = subprocess.Popen(shlex.split(args.server_cmd), stdout=log, stderr=subprocess.STDOUT,
                                               stdin=subprocess.DEVNULL, start_new_session=True)
                wait_ready(process, args.base_url)
                started = time.monotonic()
                run = runner.sample(fixtures, args.base_url, args.model, args.samples, args.temperature, 100000 * (k + 1),
                                    api_key=os.environ.get("PARITY_API_KEY"), concurrency=args.concurrency)
                run["seconds"] = round(time.monotonic() - started, 1)
            finally:  # also on an error or Ctrl-C: no server is left running
                with holding():
                    if process is not None:
                        stop(process, args.base_url)
        (out / f"run-{k}.json").write_text(json.dumps(run, indent=1) + "\n", encoding="utf-8")
        print(f"run {k}: {len(run['results'])} requests in {run['seconds']} s", flush=True)
        runs.append(run)
    return runs


def chi_square(table: list[list[int]]) -> float | None:
    """Chi-square statistic of a runs x (pass, fail) table given as [passed, counted] per run; None with a zero margin:
    every counted sample passed, or every one failed, or fewer than two runs have one. A run without one adds nothing."""
    passed, counted = sum(p for p, _ in table), sum(n for _, n in table)
    if passed in (0, counted) or sum(n > 0 for _, n in table) < 2:
        return None
    share = passed / counted
    return sum((p - n * share) ** 2 / (n * share * (1 - share)) for p, n in table if n)


def homogeneity(tables: list[list[list[int]]], shuffles: int, rng: random.Random) -> dict:
    """Sum of the strata's chi-square statistics, and p = (shuffles that reach it + 1) / (shuffles + 1). A shuffle deals each
    stratum's passes out to its runs again, keeping how many samples each run has there."""
    used = [table for table in tables if chi_square(table) is not None]
    observed = sum(chi_square(table) for table in used)
    labels = [[run for run, (_, n) in enumerate(table) for _ in range(n)] for table in used]
    reached = 0
    for _ in range(shuffles):
        total = 0.0
        for table, runs in zip(used, labels):
            passes = [0] * len(table)
            for run in rng.sample(runs, sum(p for p, _ in table)):
                passes[run] += 1
            total += chi_square([[p, n] for p, (_, n) in zip(passes, table)])
        reached += total >= observed - 1e-9
    # The observed arrangement counts as one of the shuffles, so p is never 0 and never too small.
    return {"statistic": round(observed, 3), "p": (reached + 1) / (shuffles + 1) if shuffles else None, "strata_used": len(used),
            "shuffles": shuffles}


def summarise(runs: list[dict], shuffles: int = SHUFFLES) -> dict:
    pairs = []
    for i, j in permutations(range(len(runs)), 2):
        try:
            result = stats.compare(runs[i], runs[j])
            pairs.append({"baseline": i, "target": j, "alarms": [name for name, c in result.classes.items() if c.alarm]})
        except stats.NotComparable as err:
            pairs.append({"baseline": i, "target": j, "not_comparable": str(err)})
    alarming = [pair for pair in pairs if pair.get("alarms")]
    tallies = [stats.tally(run) for run in runs]
    classes = {}
    for name in stats.FAILS:
        strata = sorted(set().union(*(t[name] for t in tallies)))
        tables = [[t[name].get(stratum, [0, 0])[:2] for t in tallies] for stratum in strata]
        degenerate = sum(sum(p for p, _ in table) in (0, sum(n for _, n in table)) for table in tables)
        classes[name] = {"strata": len(strata), "degenerate": degenerate,
                         "alarming_pairs": sum(name in pair.get("alarms", []) for pair in pairs),
                         "homogeneity": homogeneity(tables, shuffles, random.Random(20261205))}
    return {
        "runs": [{"run": k, "requests": len(run["results"]), "seconds": run.get("seconds")} for k, run in enumerate(runs)],
        "pairs": len(pairs), "alarming_pairs": len(alarming),
        "not_comparable_pairs": sum("not_comparable" in pair for pair in pairs),
        "run_0_as_baseline": {"pairs": len(runs) - 1, "alarming": sum(pair["baseline"] == 0 for pair in alarming)},
        "run_0_as_target": {"pairs": len(runs) - 1, "alarming": sum(pair["target"] == 0 for pair in alarming)},
        "classes": classes, "pair_results": pairs,
    }


def load_runs(directory: Path) -> list[dict]:
    paths = sorted(directory.glob("run-*.json"), key=lambda path: int(path.stem.removeprefix("run-")))
    return [json.loads(path.read_text(encoding="utf-8")) for path in paths]


def _exit(signum: int, frame) -> None:
    if _held is not None:
        _held.append(signum)
    else:
        _raised.append(signum)
        raise SystemExit(128 + signum)  # unwinds through measure()'s finally, which stops the server


@contextmanager
def holding():
    """SIGTERM, SIGHUP and SIGINT wait while the server starts or stops: they must not orphan it or cut stop() short.
    Python runs signal handlers in the main thread, so this holds whichever thread the signal reaches."""
    global _held
    _held = []
    try:
        yield
    finally:
        came, _held = _raised + _held, None  # an exit Python ignored is raised again here, where the server still gets stopped
        if came:
            raise SystemExit(128 + came[0])


def main(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--server-cmd", help="the command that starts the server, as one string")
    parser.add_argument("--base-url", help="for example http://127.0.0.1:8081/v1")
    parser.add_argument("--model")
    parser.add_argument("--runs", type=int, default=12)
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--out", help="directory for the run files and summary.json")
    parser.add_argument("--max-tokens", type=int, help="replace every fixture's max_tokens")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--summarise-only", help="recompute summary.json from the run files in this directory")
    args = parser.parse_args(argv)
    if args.summarise_only:
        directory = Path(args.summarise_only)
        runs = load_runs(directory)
    else:
        if not (args.server_cmd and args.base_url and args.model and args.out):
            parser.error("--server-cmd, --base-url, --model and --out are needed unless --summarise-only is given")
        if args.runs < 2 or args.samples < 1 or not args.temperature > 0:
            parser.error("--runs must be at least 2, --samples at least 1 and --temperature above 0")
        directory = Path(args.out)
        # The server runs in a session of its own, so a kill, a closed terminal or Ctrl-C reaches only this script.
        previous = {sig: signal.signal(sig, _exit) for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
        try:
            runs = measure(args)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    summary = summarise(runs)
    (directory / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in summary.items() if key != "pair_results"}, indent=1))
    return summary


if __name__ == "__main__":
    main()
