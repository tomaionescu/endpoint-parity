"""Command line: `parity check` runs the fixtures, `parity sample` and `parity compare` measure pass rates,
`parity bisect` finds the release where a check changed, `parity zoo` starts the mock server."""

from __future__ import annotations

import argparse
import asyncio
import errno
import json
import math
import os
import random
import sys
from collections import Counter
from pathlib import Path

import httpx

from . import __version__, stats, zoo
from .checks import OUTCOMES, Verdict, worst
from .fixture import FixtureError, load_dir
from .runner import public_url, run, sample

CORE = Path(__file__).parent / "fixtures" / "core"


def pack(name: str) -> Path:
    """A directory of fixtures, or the name of a set that comes with the tool: core, edge, mistral, prompt."""
    shipped = CORE.parent / name
    return shipped if not Path(name).is_dir() and name.isalpha() and shipped.is_dir() else Path(name)


# The clean recorded answers: inside an installed wheel, or in the repository this file is run from.
CLEAN = next((p for p in (Path(__file__).parent / "zoo_clean", Path(__file__).parents[2] / "zoo" / "transcripts" / "clean") if p.is_dir()), None)


def markdown(verdicts: list[Verdict], base_url: str, model: str) -> str:
    by_fixture: dict[str, list[Verdict]] = {}
    for v in verdicts:
        by_fixture.setdefault(v.fixture, []).append(v)
    real = [vs for fixture, vs in by_fixture.items() if fixture != "(all)"]  # "(all)" carries run-wide notices
    totals = Counter(worst(vs) for vs in real)
    lines = [
        f"# Endpoint Parity report\n\nEndpoint `{base_url}`, model `{model}`, {len(real)} fixtures.\n",
        "  ".join(f"**{totals[o]} {o}**" for o in OUTCOMES if totals[o]) + "\n",
        "| Fixture | Result | Mode | Check | Detail |", "|---|---|---|---|---|",
    ]
    for fixture, vs in sorted(by_fixture.items()):
        shown = [v for v in vs if v.outcome != "pass"] or [Verdict(fixture, "", "", "pass")]
        for v in sorted(shown, key=lambda v: OUTCOMES.index(v.outcome)):
            detail = " ".join(v.detail.replace("|", "\\|").splitlines())
            lines.append(f"| {fixture} | {v.outcome} | {v.mode} | {v.check} | {detail} |")
    return "\n".join(lines) + "\n"


def _load(args: argparse.Namespace):
    """The fixtures and the reference the options name, or an exit code after the error was printed."""
    try:
        fixtures = load_dir(pack(args.fixtures))
    except FixtureError as err:
        print(f"error: {err} (--fixtures takes a directory or one of: core, edge, mistral, prompt)", file=sys.stderr)
        return 2
    if _unknown(args.only, fixtures):
        return 2
    if args.only:
        fixtures = [f for f in fixtures if f.id in args.only]
    reference = None
    if args.prompt_only and not args.reference:
        print("error: --prompt-only needs --reference", file=sys.stderr)
        return 2
    if args.reference:
        from .reference import HarmonyReference, MistralReference, Reference
        try:
            options = json.loads(args.reference_options) if args.reference_options else {}
            if not isinstance(options, dict):
                raise ValueError("--reference-options must be a JSON object")
            if args.reference.startswith("mistral:"):
                if options:
                    raise ValueError("a mistral reference takes no --reference-options")
                reference = MistralReference(args.reference.removeprefix("mistral:"))
            elif args.reference == "harmony":  # a directory of that name is ./harmony
                reference = HarmonyReference(**options)
            elif not Path(args.reference).is_dir():
                raise ValueError(f"no directory {args.reference} (give a directory of tokenizer files, mistral:VERSION or harmony)")
            else:
                reference = Reference(Path(args.reference), **options)
                if not reference.tokenizer.chat_template:
                    raise ValueError("the tokenizer files have no chat template")
        except (OSError, ValueError, TypeError) as err:
            print(f"error: --reference: {err}", file=sys.stderr)
            return 2
    silent = [f.id for f in fixtures if not f.modes] if reference is None else []
    if silent:
        # Such a fixture sends no chat request, so without a reference nothing would be checked or reported for it.
        print(f"{'error' if len(silent) == len(fixtures) else 'note'}: prompt-only fixtures need --reference, not run: "
              + ", ".join(silent), file=sys.stderr)
        fixtures = [f for f in fixtures if f.modes]
        if not fixtures:
            return 2
    return fixtures, reference


def _unknown(only: list[str] | None, fixtures: list) -> bool:
    """Print an error for each --only id that names no fixture: a typo next to a good id would check less than asked."""
    unknown = sorted(set(only or ()) - {f.id for f in fixtures})
    if unknown:
        print(f"error: no fixture named {', '.join(unknown)}", file=sys.stderr)
    return bool(unknown)


def check(args: argparse.Namespace) -> int:
    loaded = _load(args)
    if isinstance(loaded, int):
        return loaded
    fixtures, reference = loaded
    for option, name in (("--out", args.out), ("--record", args.record)):
        try:  # before the first request: a bad path found after the run would lose the whole run
            if name:
                Path(name).mkdir(parents=True, exist_ok=True)
                if not os.access(name, os.W_OK | os.X_OK):
                    raise PermissionError(f"{name} is not writable")
        except OSError as err:
            print(f"error: cannot write {option}: {err}", file=sys.stderr)
            return 2
    verdicts = asyncio.run(run(
        fixtures, args.base_url, args.model,
        api_key=os.environ.get(args.api_key_env),
        concurrency=args.concurrency,
        timeout=args.timeout,
        record_dir=Path(args.record) if args.record else None,
        reference=reference,
        prompt_only=args.prompt_only,
    ))
    answered = [v for v in verdicts if v.outcome != "skipped"]
    if answered and all(v.check == "http.rejected" for v in answered):
        # Wrong model name, wrong URL or a missing key: a setup problem, not 20 conformance failures.
        print(f"error: the endpoint rejected every request. First answer: {answered[0].detail}", file=sys.stderr)
        return 2
    report = markdown(verdicts, public_url(args.base_url), args.model)
    print(report)
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.md").write_text(report, encoding="utf-8")
        run_json = {"tool_version": __version__, "base_url": public_url(args.base_url), "model": args.model,
                    "verdicts": [v.to_dict() for v in verdicts]}
        (out / "run.json").write_text(json.dumps(run_json, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    if worst(verdicts) == "fail":
        return 1
    if all(v.outcome == "skipped" for v in verdicts):
        # Nothing was actually checked if every request died on the network.
        first = next((f"{v.check}: {v.detail}" for v in verdicts), "no verdict")
        print(f"error: no request got an answer, so nothing was checked. First: {first}", file=sys.stderr)
        return 2
    return 0


def sample_cmd(args: argparse.Namespace) -> int:
    if not (math.isfinite(args.temperature) and args.temperature > 0):
        print("error: --temperature must be a finite number above 0: repeats at temperature 0 are near copies, not samples", file=sys.stderr)
        return 2
    if args.samples < 1:
        print("error: --samples must be at least 1", file=sys.stderr)
        return 2
    try:
        loaded = load_dir(pack(args.fixtures))
    except FixtureError as err:
        print(f"error: {err} (--fixtures takes a directory or one of: core, edge, mistral, prompt)", file=sys.stderr)
        return 2
    if _unknown(args.only, loaded):
        return 2
    fixtures = [f for f in loaded if f.modes and (not args.only or f.id in args.only)]
    if not fixtures:
        print("error: no fixture with a chat request to sample" + (f" named {args.only}" if args.only else ""), file=sys.stderr)
        return 2
    out = Path(args.out)
    missing = [parent for parent in out.parents if not parent.exists()]  # deepest first

    def failed(message: str) -> int:
        print(message, file=sys.stderr)
        for parent in missing:  # a run that ends without an answer leaves nothing behind
            try:
                parent.rmdir()
            except OSError:
                continue  # a parent written with .. still holds a new directory; the ones below still go
        return 2

    try:  # before the first request: a bad path found after the run would lose the whole run
        if out.is_dir():
            raise IsADirectoryError(f"{out} is a directory")
        real = Path(os.path.realpath(out))  # a dangling link: probe its target and keep the link
        if real.exists() and not real.is_file():
            raise OSError(f"{out} is not a regular file")  # a FIFO or a device is not opened: that can block or end a reader's input
        out.parent.mkdir(parents=True, exist_ok=True)
        existed = real.exists()
        open(real, "a").close()
        if not existed:
            real.unlink()
    except OSError as err:
        return failed(f"error: cannot write --out: {err}")
    seed_base = random.randrange(2**30) if args.seed_base is None else args.seed_base
    print(f"seed base {seed_base}")
    samples = sample(fixtures, args.base_url, args.model, args.samples, args.temperature, seed_base,
                     api_key=os.environ.get(args.api_key_env), concurrency=args.concurrency, timeout=args.timeout)
    results = samples["results"]
    if not any(r["answered"] and ["http.rejected", "fail"] not in r["verdicts"] for r in results):
        # Wrong model name, wrong URL or a missing key: a setup problem, not a measurement.
        return failed("error: no request got an accepted answer (every one was rejected, timed out or overloaded)")
    try:
        out.write_text(json.dumps(samples, indent=1) + "\n", encoding="utf-8")  # ASCII: a lone surrogate from the server cannot break the write
    except OSError as err:
        return failed(f"error: cannot write --out: {err}")
    for name, strata in stats.tally(samples).items():
        passed, counted, not_counted, _ = stats.class_total(strata)
        print(f"{name}: {passed}/{counted} passed" + (f", {not_counted} not counted" if not_counted else ""))
    print(f"wrote {out}")
    return 0


def compare_cmd(args: argparse.Namespace) -> int:
    try:
        baseline, target = (json.loads(Path(name).read_text(encoding="utf-8")) for name in (args.baseline, args.target))
        result = stats.compare(baseline, target)
    except stats.NotComparable as err:
        print(f"error: the two files cannot be compared: {err}", file=sys.stderr)
        return 2
    except (OSError, ValueError, RecursionError) as err:
        print(f"error: cannot read a sample file: {err}", file=sys.stderr)
        return 2
    report = stats.markdown(result, args.baseline, args.target)
    print(report)
    if args.out:
        out = Path(args.out)
        try:
            out.mkdir(parents=True, exist_ok=True)
            (out / "compare.md").write_text(report, encoding="utf-8")
            (out / "compare.json").write_text(json.dumps(result.to_dict(), indent=1) + "\n", encoding="utf-8")
        except OSError as err:
            print(f"error: cannot write --out: {err}", file=sys.stderr)
            return 2
    return 1 if result.alarm else 0


def bisect_cmd(args: argparse.Namespace) -> int:
    from . import bisect
    if "{release}" not in args.server_cmd:
        print("error: --server-cmd must contain {release}, which is replaced by each release name", file=sys.stderr)
        return 2
    loaded = _load(args)
    if isinstance(loaded, int):
        return loaded
    fixtures, reference = loaded

    def one(on_request):
        return run(fixtures, args.base_url, args.model, api_key=os.environ.get(args.api_key_env), concurrency=args.concurrency,
                   timeout=args.timeout, reference=reference, prompt_only=args.prompt_only, on_request=on_request)

    out = Path(args.out)
    try:
        report = bisect.bisect(bisect.read_releases(Path(args.releases)), args.server_cmd, args.base_url, args.model, out, one, args.on)
    except (OSError, ValueError, RuntimeError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    text = bisect.markdown(report)
    print(text)
    (out / "bisect.md").write_text(text, encoding="utf-8")
    (out / "bisect.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    if not report["changes"]:
        return 2  # nothing to locate: the question was wrong, not answered
    return 0 if all(row["first_after"] - row["last_before"] == 1 for row in report["changes"]) else 1


def serve_zoo(args: argparse.Namespace) -> int:
    if not any(Path(args.transcripts).glob("*.json")):
        # Otherwise every request gets a 404, and check blames the endpoint.
        print(f"error: no transcript .json files in {args.transcripts}", file=sys.stderr)
        return 2
    try:
        server = zoo.make_server(Path(args.transcripts), args.fault, args.port, args.fault_rate)
    except (OSError, OverflowError) as err:  # OverflowError: a port above 65535
        busy = "; is a zoo still running? Pass another --port" if getattr(err, "errno", None) == errno.EADDRINUSE else ""
        print(f"error: cannot listen on 127.0.0.1:{args.port}: {getattr(err, 'strerror', None) or err}{busy}", file=sys.stderr)
        return 2
    rate = f", rate {args.fault_rate:g}" if args.fault and args.fault_rate != 1 else ""
    # Flushed: with the output sent to a file, the line would otherwise wait for a buffer that never fills.
    print(f"bug zoo on http://127.0.0.1:{server.server_address[1]}/v1 (fault: {args.fault or 'none'}{rate}), Ctrl-C to stop",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def _usable(url: str) -> bool:
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.host)


TIMEOUT_HELP = ("seconds per attempt (default 120). An answer of 429 or 5xx is tried up to 3 times; "
                "a request that timed out is not tried again")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="parity", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    c = sub.add_parser("check", help="run the fixtures against an endpoint you own",
                       description="Sends each fixture to the endpoint, non-streamed and streamed, and checks the answers; "
                                   "with --reference also compares the prompt the server builds with the model's own template. "
                                   "Exit code 0: no failure; 1: at least one failure; 2: bad arguments, no request got an "
                                   "answer, or the endpoint rejected every request (code 2 is checked first).")
    c.add_argument("--base-url", required=True, help="for example http://localhost:8080/v1")
    c.add_argument("--model", required=True)
    c.add_argument("--fixtures", default=str(CORE), help="directory of .yaml fixtures, or a set that comes with the tool: core (default), edge, mistral, prompt")
    c.add_argument("--only", action="append", help="run only this fixture id (repeatable)")
    c.add_argument("--api-key-env", default="PARITY_API_KEY", help="environment variable holding the API key")
    c.add_argument("--concurrency", type=int, default=2)
    c.add_argument("--timeout", type=float, default=120.0, help=TIMEOUT_HELP)
    c.add_argument("--out", help="directory for report.md and run.json")
    c.add_argument("--reference", help="directory with the model's tokenizer files, or mistral:v3 (v1, v2, v3, v3-tekken, v7 or a tokenizer file named with its version) "
                   "for Mistral's own tokenizer, or harmony for OpenAI's harmony renderer (gpt-oss); turns on prompt parity")
    c.add_argument("--reference-options", help='JSON object of chat-template options, for example \'{"enable_thinking": false}\'')
    c.add_argument("--prompt-only", action="store_true", help="send no chat request; only compare prompts (needs --reference)")
    c.add_argument("--record", help="directory to save raw answers as bug-zoo transcripts")
    c.set_defaults(func=check)

    s = sub.add_parser("sample", help="send every fixture many times at a temperature above 0 and save the verdicts",
                       description="Sends every fixture in every mode it lists --samples times, each request with a seed of "
                                   "its own, and writes the verdicts to a sample file for `parity compare`. Exit code 0: the "
                                   "file was written; 2: bad arguments, or no request got an accepted answer.")
    s.add_argument("--base-url", required=True, help="for example http://localhost:8080/v1")
    s.add_argument("--model", required=True)
    s.add_argument("--out", required=True, help="the sample file to write (.json)")
    s.add_argument("--samples", type=int, default=10, help="requests per fixture and mode")
    s.add_argument("--temperature", type=float, default=0.7)
    s.add_argument("--seed-base", type=int, help="seed of the first request; the others count up from it (default: random)")
    s.add_argument("--fixtures", default=str(CORE), help="directory of .yaml fixtures, or a set that comes with the tool: core (default), edge, mistral, prompt")
    s.add_argument("--only", action="append", help="sample only this fixture id (repeatable)")
    s.add_argument("--concurrency", type=int, default=2)
    s.add_argument("--timeout", type=float, default=120.0, help=TIMEOUT_HELP)
    s.add_argument("--api-key-env", default="PARITY_API_KEY", help="environment variable holding the API key")
    s.set_defaults(func=sample_cmd)

    m = sub.add_parser("compare", help="compare the pass rates of two sample files",
                       description="Says for each class of checks whether the target passes less often than the baseline, "
                                   "more than chance can explain. Exit code 0: no alarm; 1: at least one alarm; 2: the files "
                                   "cannot be read or compared, or --out cannot be written.")
    m.add_argument("baseline")
    m.add_argument("target")
    m.add_argument("--out", help="directory for compare.md and compare.json")
    m.set_defaults(func=compare_cmd)

    b = sub.add_parser("bisect", help="find the release at which a check starts or stops failing",
                       description="Runs the fixtures on the first and the last release, then binary-searches the releases between "
                                   "for every check that only one end fails. Exit code 0: every change is between two neighbouring "
                                   "releases; 1: a change could only be bracketed, the releases between could not be run or did not run its check; "
                                   "2: nothing to locate, or a setup error.")
    b.add_argument("--releases", required=True, help="file naming the releases, oldest first, one per line (# starts a comment, also after a name)")
    b.add_argument("--server-cmd", required=True, help="the command that starts the server of one release, as one string; "
                   "{release} is replaced by the release name. Run without a shell, stopped after each release")
    b.add_argument("--base-url", required=True, help="where that server answers, for example http://127.0.0.1:8081/v1")
    b.add_argument("--model", required=True)
    b.add_argument("--out", required=True, help="new or empty directory for bisect.md, bisect.json and, per release, the verdicts and the server log")
    b.add_argument("--on", action="append", help="count only checks whose name starts with this (repeatable). Default: prompt parity "
                   "and stream spec violations (of those, S004, S009 and part of S010 need a streamed tool call). A check on what the model "
                   "wrote, such as tool., is only as repeatable as the model")
    b.add_argument("--fixtures", default=str(CORE), help="directory of .yaml fixtures, or a set that comes with the tool: core (default), edge, mistral, prompt")
    b.add_argument("--only", action="append", help="run only this fixture id (repeatable)")
    b.add_argument("--api-key-env", default="PARITY_API_KEY", help="environment variable holding the API key")
    b.add_argument("--concurrency", type=int, default=2)
    b.add_argument("--timeout", type=float, default=120.0, help=TIMEOUT_HELP)
    b.add_argument("--reference", help="as for check: turns on prompt parity")
    b.add_argument("--reference-options", help="as for check")
    b.add_argument("--prompt-only", action="store_true", help="send no chat request; only compare prompts (needs --reference)")
    b.set_defaults(func=bisect_cmd)

    z = sub.add_parser("zoo", help="start the mock server that replays transcripts and injects bugs")
    z.add_argument("--transcripts", default=CLEAN and str(CLEAN), required=CLEAN is None,
                   help="directory of transcript .json files (default: the clean answers that come with the tool)")
    z.add_argument("--fault", choices=sorted(zoo.FAULTS), metavar="FAULT",
                   help="change the answers in one way. Legal streams a client must read: " + ", ".join(zoo.LEGAL)
                        + ". Legal streams some client mishandles (a warning): " + ", ".join(zoo.COMPAT_FAULTS)
                        + ". Serving bugs: " + ", ".join(sorted(set(zoo.FAULTS) - set(zoo.LEGAL) - set(zoo.COMPAT_FAULTS))))
    z.add_argument("--fault-rate", type=float, default=1.0,
                   help="share of seeds that get the fault, decided per seed (default 1: all); every `parity check` request "
                        "has seed 0, so check gets the fault on all requests or on none")
    z.add_argument("--port", type=int, default=8089)
    z.set_defaults(func=serve_zoo)

    args = parser.parse_args(argv)
    if getattr(args, "concurrency", 1) < 1:
        parser.error("--concurrency must be at least 1")
    if not 0 < getattr(args, "timeout", 1) < math.inf:  # also refuses nan
        parser.error("--timeout must be a finite number of seconds above 0")
    if not 0 <= getattr(args, "fault_rate", 1) <= 1:
        parser.error("--fault-rate must be between 0 and 1")
    if getattr(args, "base_url", None) is not None and not _usable(args.base_url):
        # Refused before anything is written: a URL that public_url cannot clean would reach the report.
        parser.error("--base-url must be an http or https URL with a host, for example http://localhost:8080/v1")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
