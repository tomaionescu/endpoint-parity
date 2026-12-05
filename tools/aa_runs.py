"""Run the core fixtures several times against one endpoint and say what a run costs and whether the runs agree.

    uv run --extra reference python tools/aa_runs.py http://127.0.0.1:8081/v1 MODEL 5 [path/to/tokenizer-files]

An A/A run: nothing changes between runs, so every difference between them is noise of the server or the model,
and every spec failure of the stream checker is a false alarm or a real server bug to look at.
The last field counts the first run too: 5 means the other 4 runs had the same verdict lines as the first.
The API key, if the endpoint needs one, is read from PARITY_API_KEY.
Prints one JSON object.
"""

import asyncio
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

from endpoint_parity.cli import CORE
from endpoint_parity.fixture import load_dir
from endpoint_parity.runner import public_url, run

REQUESTS = Counter()
_send = httpx.AsyncClient.send


async def counted(self, request, **kwargs):
    REQUESTS[request.url.path] += 1
    return await _send(self, request, **kwargs)


httpx.AsyncClient.send = counted  # the runner makes its own client; this counts what it really sends


def main(base_url: str, model: str, runs: int, reference_dir: str | None) -> dict:
    reference = None
    if reference_dir:
        from endpoint_parity.reference import Reference
        reference = Reference(Path(reference_dir))
    fixtures = load_dir(CORE)
    out = {"base_url": public_url(base_url), "model": model, "fixtures": len(fixtures), "reference": bool(reference), "runs": []}
    seen = []
    for _ in range(runs):
        REQUESTS.clear()
        started = time.monotonic()
        verdicts = asyncio.run(run(fixtures, base_url, model, api_key=os.environ.get("PARITY_API_KEY"), reference=reference))
        seen.append(sorted((v.fixture, v.mode, v.check, v.outcome) for v in verdicts))  # not the detail text: it quotes the model
        out["runs"].append({
            "seconds": round(time.monotonic() - started, 1),
            "requests": sum(REQUESTS.values()),
            "requests_by_route": dict(sorted(REQUESTS.items())),
            "outcomes": dict(sorted(Counter(v.outcome for v in verdicts).items())),
            "stream_spec_failures": sum(v.check.startswith("stream.S") for v in verdicts),
            "stream_compat_warnings": sum(v.check.startswith("stream.C") for v in verdicts),
            "not_pass": sorted(f"{v.fixture} {v.mode} {v.check} {v.outcome}" for v in verdicts if v.outcome != "pass"),
        })
    out["runs_with_the_same_verdicts_as_the_first"] = sum(s == seen[0] for s in seen)
    return out


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4] if len(sys.argv) > 4 else None), indent=1))
