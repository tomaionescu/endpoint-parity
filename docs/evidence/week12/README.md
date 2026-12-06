# Week 12 evidence: the prompt-only fixture set

The outputs behind [docs/prompt-set-findings.md](../../prompt-set-findings.md).

Measured on 2026-12-06 on one Mac with Apple Silicon. llama.cpp is the official macOS arm64 release
build, Ollama the official `ollama-darwin.tgz` releases, both fetched by `tools/release.py`. Models:
`Qwen3.5-4B-Q4_K_M.gguf`, `Qwen3.5-0.8B-Q4_0.gguf`, and for Ollama the random-weight stand-in of week 4
with `RENDERER qwen3.5` ([Modelfile](../week11/ollama-standin/Modelfile)). `path/to/...` stands for a
folder on the machine.

The files were written with the tool code of 0.4.0 plus the new fixtures and say `tool_version` 0.4.0.
No server logs are saved: the `probes/*.log` files that bisect writes are left out, because they hold
local paths. The command of the llama.cpp server for the two check runs was not saved.

| Folder | What it shows | Command |
|---|---|---|
| `llamacpp-b13024-qwen3.5-4b/` | llama.cpp b13024 with Qwen 3.5 4B: 14 pass, 2 fail (`unicode-system` in `parity.tokens`, `tool-without-parameters-key` in `parity.prompt`), exit code 1. `report.md` and `run.json` | `uv run --extra reference parity check --base-url http://127.0.0.1:8081/v1 --model qwen3.5-4b --fixtures prompt --reference path/to/qwen3.5-4b-tokenizer-files --reference-options '{"enable_thinking": false}' --prompt-only --out OUT` |
| `llamacpp-b13024-qwen3.5-0.8b/` | The same with Qwen 3.5 0.8B and its own tokenizer files: 14 pass, the same 2 fail | the same with `--model qwen` and the 0.8B tokenizer files |
| `llamacpp-bisect/` | `parity bisect` over the 139 llama.cpp releases b12774 to b13024, Qwen 3.5 4B: both ends fail the same 2 checks, nothing to locate, exit code 2. 2 releases run, 64 requests, 3.5 s. `bisect.md`, `bisect.json`, and the verdicts of the two ends in `probes/` | the `llamacpp-tool-named` command of [week 11](../week11/README.md) with `--fixtures prompt --reference path/to/qwen-tokenizer-files --prompt-only` in place of `--only tool-named --on tool.` |
| `ollama-bisect/` | `parity bisect` over the 87 Ollama releases v0.17.4 to v0.40.21, stand-in model: exit code 0, 14 releases run, 252 requests, 70.2 s (some releases were downloaded during the run). Two rows: 8 fixtures fixed between v0.17.5 and v0.17.6, `tool-schema-keywords` fixed between v0.40.16 and v0.40.17. `unchecked` is empty. `bisect.md`, `bisect.json`, and the verdicts of each release run in `probes/` | the `ollama-qwen` command of [week 11](../week11/README.md) with `--fixtures prompt` |

The release lists are the week-11 files `docs/evidence/week11/llamacpp-releases.txt` and
`docs/evidence/week11/ollama-releases.txt`.
