# Week 10 evidence: gpt-oss

The outputs behind [docs/week10-findings.md](../../week10-findings.md), sections 3 and 5.

Measured on 2026-12-05 on one Mac with Apple Silicon: llama.cpp 1.1.0 build b12774,
`gpt-oss-20b-MXFP4.gguf` from `ggml-org/gpt-oss-20b-GGUF` (sha256 `27cd6c43...35901`),
openai-harmony 0.0.8, transformers 5.25.0. `path/to/...` stands for a folder on the machine.

Every folder holds the `report.md` and `run.json` that `parity check --out` writes. The `run.json`
files say `tool_version` 0.2.0: they were written with the week-10 code before the version number
was raised to 0.3.0.

| File or folder | What it is | Command |
|---|---|---|
| `harmony-vs-hf-template.json` | The harmony library against the gpt-oss chat template, no server | `uv run --extra reference --extra harmony python tools/harmony_vs_template.py path/to/gpt-oss-tokenizer-files docs/evidence/week10/harmony-vs-hf-template.json` |
| `llamacpp-harmony-prompt-only` | Prompt parity on llama.cpp, harmony as the reference | `uv run --extra harmony parity check --base-url http://127.0.0.1:8081/v1 --model gpt-oss-20b --reference harmony --prompt-only --out docs/evidence/week10/llamacpp-harmony-prompt-only` |
| `llamacpp-hf-template-prompt-only` | Prompt parity on llama.cpp, the chat template as the reference | `uv run --extra reference parity check --base-url http://127.0.0.1:8081/v1 --model gpt-oss-20b --reference path/to/gpt-oss-tokenizer-files --prompt-only --out docs/evidence/week10/llamacpp-hf-template-prompt-only` |
| `llamacpp-harmony-edge` | The edge fixture `tool-call-last` | `uv run --extra harmony parity check --base-url http://127.0.0.1:8081/v1 --model gpt-oss-20b --reference harmony --fixtures src/endpoint_parity/fixtures/edge --out docs/evidence/week10/llamacpp-harmony-edge` |
| `llamacpp-harmony` | The full run, chat requests and prompt parity; its answers are `zoo/transcripts/llamacpp-b12774-gpt-oss-20b-mxfp4` | `uv run --extra harmony parity check --base-url http://127.0.0.1:8081/v1 --model gpt-oss-20b --reference harmony --out docs/evidence/week10/llamacpp-harmony --record zoo/transcripts/llamacpp-b12774-gpt-oss-20b-mxfp4` |
| `planted-template` | A newline planted after the generation prompt of the template, on a second server; `template.diff` is the change | `uv run --extra harmony parity check --base-url http://127.0.0.1:8082/v1 --model gpt-oss-20b --reference harmony --prompt-only --out docs/evidence/week10/planted-template` |
| `props-template.diff` | The Hugging Face chat template against the one llama.cpp reports in `GET /props` | `diff -u` of the two files |
| `tool-choice/gpt-oss-20b.txt` | The `tool-named` request with each `tool_choice`, seeds 0, 1 and 2, and the `/apply-template` prompts | `uv run python docs/evidence/week10/tool-choice/tool_choice.py http://127.0.0.1:8081` |
| `tool-choice/qwen3.5-4b.txt` | The same against Qwen 3.5 4B (`Qwen3.5-4B-Q4_K_M.gguf`) on the same build | `uv run python docs/evidence/week10/tool-choice/tool_choice.py http://127.0.0.1:8083 qwen3.5-4b` |

The servers:

```bash
llama-server -m path/to/gpt-oss-20b-MXFP4.gguf --port 8081 --jinja -c 16384 -np 1
llama-server -m path/to/gpt-oss-20b-MXFP4.gguf --port 8082 --jinja -c 16384 -np 1 --chat-template-file planted.jinja
```

`planted.jinja` is the template from `GET /props` on port 8081 with `template.diff` applied.
For `tool-choice`, the servers were started with a name for the model, so that no file path is in the answers:

```bash
llama-server -m path/to/gpt-oss-20b-MXFP4.gguf --alias gpt-oss-20b --port 8081 --jinja -c 16384 -np 1
llama-server -m path/to/Qwen3.5-4B-Q4_K_M.gguf --alias qwen3.5-4b --port 8083 --jinja -c 16384 -np 1
```

The prompt token counts of section 5 were sent by hand and are not saved here.
