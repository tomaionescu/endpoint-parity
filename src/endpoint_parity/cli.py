"""Command line: `parity check` runs the fixtures, `parity zoo` starts the mock server."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from pathlib import Path

from . import __version__, zoo
from .checks import OUTCOMES, Verdict, worst
from .fixture import FixtureError, load_dir
from .runner import run

CORE = Path(__file__).parent / "fixtures" / "core"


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
            detail = v.detail.replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {fixture} | {v.outcome} | {v.mode} | {v.check} | {detail} |")
    return "\n".join(lines) + "\n"


def check(args: argparse.Namespace) -> int:
    try:
        fixtures = load_dir(Path(args.fixtures))
    except FixtureError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    if args.only:
        fixtures = [f for f in fixtures if f.id in args.only]
        if not fixtures:
            print(f"error: no fixture named {args.only}", file=sys.stderr)
            return 2
    reference = None
    if args.prompt_only and not args.reference:
        print("error: --prompt-only needs --reference", file=sys.stderr)
        return 2
    if args.reference:
        from .reference import MistralReference, Reference
        try:
            options = json.loads(args.reference_options) if args.reference_options else {}
            if not isinstance(options, dict):
                raise ValueError("--reference-options must be a JSON object")
            if args.reference.startswith("mistral:"):
                if options:
                    raise ValueError("a mistral reference takes no --reference-options")
                reference = MistralReference(args.reference.removeprefix("mistral:"))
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
    report = markdown(verdicts, args.base_url, args.model)
    print(report)
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.md").write_text(report, encoding="utf-8")
        run_json = {"tool_version": __version__, "base_url": args.base_url, "model": args.model,
                    "verdicts": [v.to_dict() for v in verdicts]}
        (out / "run.json").write_text(json.dumps(run_json, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    result = worst(verdicts)
    if result == "fail":
        return 1
    # Nothing was actually checked if every request died on the network.
    return 2 if all(v.outcome == "skipped" for v in verdicts) else 0


def serve_zoo(args: argparse.Namespace) -> int:
    server = zoo.make_server(Path(args.transcripts), args.fault, args.port)
    print(f"bug zoo on http://127.0.0.1:{server.server_address[1]}/v1 (fault: {args.fault or 'none'}), Ctrl-C to stop")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="parity", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    c = sub.add_parser("check", help="run the fixtures against an endpoint you own")
    c.add_argument("--base-url", required=True, help="for example http://localhost:8080/v1")
    c.add_argument("--model", required=True)
    c.add_argument("--fixtures", default=str(CORE), help="directory of .yaml fixtures")
    c.add_argument("--only", action="append", help="run only this fixture id (repeatable)")
    c.add_argument("--api-key-env", default="PARITY_API_KEY", help="environment variable holding the API key")
    c.add_argument("--concurrency", type=int, default=2)
    c.add_argument("--timeout", type=float, default=120.0, help="seconds per request")
    c.add_argument("--out", help="directory for report.md and run.json")
    c.add_argument("--reference", help="directory with the model's tokenizer files, or mistral:v3 (v1, v2, v3, v3-tekken, v7 or a tokenizer file named with its version) "
                   "for Mistral's own tokenizer; turns on prompt parity")
    c.add_argument("--reference-options", help='JSON object of chat-template options, for example \'{"enable_thinking": false}\'')
    c.add_argument("--prompt-only", action="store_true", help="send no chat request; only compare prompts (needs --reference)")
    c.add_argument("--record", help="directory to save raw answers as bug-zoo transcripts")
    c.set_defaults(func=check)

    z = sub.add_parser("zoo", help="start the mock server that replays transcripts and injects bugs")
    z.add_argument("--transcripts", required=True, help="directory of transcript .json files")
    z.add_argument("--fault", choices=sorted(zoo.FAULTS))
    z.add_argument("--port", type=int, default=8089)
    z.set_defaults(func=serve_zoo)

    args = parser.parse_args(argv)
    if getattr(args, "concurrency", 1) < 1:
        parser.error("--concurrency must be at least 1")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
