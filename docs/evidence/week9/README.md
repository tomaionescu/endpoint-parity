# Week 9 repeat runs

Repeat runs of `parity sample` against one server with nothing changed, made with
`tools/aa_rate.py` to see how often `parity compare` alarms. The results are in
[DESIGN.md, Measured false-alarm behaviour](../../../DESIGN.md#measured-false-alarm-behaviour).

Two folders, one per arm. Each holds 12 run files (`run-0.json` to `run-11.json`)
and `summary.json`.

- `aa-llamacpp-qwen3.5-4b`: the core fixtures as they are.
- `aa-llamacpp-qwen3.5-4b-max-tokens-180`: every fixture's `max_tokens` set to
  180, so that answers are cut off and more strata pass only part of the time.
  The fixture hashes in these files differ from those of a normal run.

Measured on 2026-12-05 on one Mac with Apple Silicon: llama.cpp build b12774,
Qwen 3.5 4B Q4_K_M, 4 slots (`-c 16384` over 4 slots is 4096 tokens per slot,
the `n_ctx` in the run files). The server was started afresh before every run.

## Commands

```bash
uv run python tools/aa_rate.py --server-cmd "llama-server -m path/to/Qwen3.5-4B-Q4_K_M.gguf --port 8081 --jinja -c 16384 -np 4" \
    --base-url http://127.0.0.1:8081/v1 --model qwen --runs 12 --samples 10 --temperature 0.7 --concurrency 4 \
    --out docs/evidence/week9/aa-llamacpp-qwen3.5-4b
uv run python tools/aa_rate.py --server-cmd "llama-server -m path/to/Qwen3.5-4B-Q4_K_M.gguf --port 8081 --jinja -c 16384 -np 4" \
    --base-url http://127.0.0.1:8081/v1 --model qwen --runs 12 --samples 10 --temperature 0.7 --concurrency 4 \
    --max-tokens 180 --out docs/evidence/week9/aa-llamacpp-qwen3.5-4b-max-tokens-180
```

## Why the files say tool_version 0.1.0

The run files were written before the version was raised to 0.2.0, by an
earlier state of this code that was never committed. The measurement was not
repeated with the code as released. The file format is the same. One
rule that changes what a file records was changed since: a streamed 200 without
a single chunk now fails `answered`. No such answer occurred; `answered` passed
260 of 260 in all 24 runs. `parity compare` refuses two files of different tool
versions, so these files cannot be compared with files written by 0.2.0.

## Recompute a summary

```bash
uv run python tools/aa_rate.py --summarise-only docs/evidence/week9/aa-llamacpp-qwen3.5-4b
```

This rewrites `summary.json` from the run files. Both summaries here were
recomputed this way with the current code.

## The known change

Every normal run as the baseline against every cut run with a different seed
base as the target. The token cap changes the fixture hashes, so `parity compare`
refuses these pairs; this script copies the baseline's hashes into the target
first. It is a check of the test, not a command for users. Run it from the repository
root: save it as a file and run it with `uv run python`.

```python
import json
from itertools import product
from pathlib import Path

from endpoint_parity import stats


def runs(name):
    return [json.loads(path.read_text()) for path in Path("docs/evidence/week9", name).glob("run-*.json")]


normal, cut = runs("aa-llamacpp-qwen3.5-4b"), runs("aa-llamacpp-qwen3.5-4b-max-tokens-180")
for a, b in product(normal, cut):
    if a["seed_base"] != b["seed_base"]:  # equal seed bases overlap and cannot be compared
        result = stats.compare(a, {**b, "fixtures": a["fixtures"]})
        print(a["seed_base"], b["seed_base"], [name for name, c in result.classes.items() if c.alarm])
```

## Not kept

The server logs (`run-K.log`) were not kept.
