"""How `parity bisect` does on a planted regression: N trials, each with the regression at another made-up release.

    uv run python tools/bisect_trials.py --good "llama-server -m FILE --port 8081 --jinja" \\
        --bad "llama-server -m FILE --port 8081 --jinja --chat-template-file PLANTED.jinja" \\
        --base-url http://127.0.0.1:8081/v1 --model NAME --out DIR -- --reference DIR --prompt-only

Each trial draws the first bad release from `--releases` made-up ones (seeded, never the first), runs
`parity bisect` with tools/planted.py as the server command, and compares the release bisect names with the one
planted. What follows `--` goes to `parity bisect` as it is. DIR/summary.json, also printed: per trial the planted
and the named release, the releases run, the requests and the seconds; and the totals."""

import argparse
import json
import random
import shlex
import sys
from pathlib import Path

from endpoint_parity import cli

PLANTED = Path(__file__).with_name("planted.py")


def main(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--good", required=True, help="the server command without the regression")
    parser.add_argument("--bad", required=True, help="the server command with it")
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--releases", type=int, default=64)
    parser.add_argument("--trials", type=int, default=10)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("rest", nargs="*", help="after --: more options for parity bisect")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    names = [f"r{i:03d}" for i in range(args.releases)]
    (out / "releases.txt").write_text("\n".join(names) + "\n", encoding="utf-8")
    rng = random.Random(args.seed)
    trials = []
    for k in range(args.trials):
        planted = rng.randrange(1, args.releases)
        command = shlex.join([sys.executable, str(PLANTED), "{release}", "--first-bad", names[planted],
                              "--good", args.good, "--bad", args.bad])
        code = cli.main(["bisect", "--releases", str(out / "releases.txt"), "--server-cmd", command, "--base-url", args.base_url,
                         "--model", args.model, "--out", str(out / f"trial-{k}"), *args.rest])
        report = json.loads((out / f"trial-{k}" / "bisect.json").read_text(encoding="utf-8")) if code in (0, 1) else None
        named = sorted({names[row["first_after"]] for row in report["changes"]}) if report else []
        trials.append({"planted": names[planted], "named": named, "right": named == [names[planted]], "exit_code": code,
                       "releases_run": len(report["probes"]) if report else None,
                       "requests": report["requests"] if report else None, "seconds": report["seconds"] if report else None})
        print(f"trial {k}: planted {names[planted]}, named {named}", flush=True)
    done = [t for t in trials if t["releases_run"] is not None]
    summary = {"releases": args.releases, "trials": trials, "right": sum(t["right"] for t in trials),
               "releases_run": [t["releases_run"] for t in done], "requests": sum(t["requests"] for t in done),
               "seconds": round(sum(t["seconds"] for t in done), 1)}
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return summary


if __name__ == "__main__":
    main()
