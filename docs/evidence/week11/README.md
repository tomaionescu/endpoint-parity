# Week 11 evidence: bisection across releases

The outputs behind [docs/week11-findings.md](../../week11-findings.md), section 3.

Measured on 2026-12-06 on one Mac with Apple Silicon, Python 3.14.7. llama.cpp builds are the
official macOS arm64 releases, Ollama builds the official `ollama-darwin.tgz` releases, both fetched by
`tools/release.py`. Models: `Qwen3.5-4B-Q4_K_M.gguf`, `gpt-oss-20b-MXFP4.gguf`, and for Ollama the
random-weight stand-in of week 4. `path/to/...` stands for a folder on the machine.

Each bisection folder holds the `bisect.md` and `bisect.json` that `parity bisect --out` writes and, in
`probes/`, the verdicts of each release that was run. The server logs that bisect also writes
(`probes/*.log`) are left out, because they hold local paths. The files were written with the fixed
code after the week-11 review and say `tool_version` 0.4.0. An earlier run with the code before the
review gave the same results; its files were replaced. In the second run the release builds were already
in the cache, so its times are shorter than those of the first run, which included the downloads.

| File or folder | What it is | Command |
|---|---|---|
| `llamacpp-releases.txt` | The 139 llama.cpp releases b12774 to b13024 that have a macOS arm64 build, listed on 2026-12-06 | `python tools/release.py list ggml-org/llama.cpp b12774 b13024 --asset 'llama-{tag}-bin-macos-arm64.tar.gz'` |
| `ollama-releases.txt` | The 87 Ollama releases v0.17.4 to v0.40.21 that have `ollama-darwin.tgz`, release candidates left out | `python tools/release.py list ollama/ollama v0.17.4 v0.40.21 --asset ollama-darwin.tgz` |
| `planted/` | 10 trials on a planted regression: `summary.json`, `trial-K.json` (the `bisect.json` of trial K), `trial-0.md`, and `template.diff`, the change that makes the bad server | `uv run --extra reference python tools/bisect_trials.py --good "..." --bad "..." --base-url http://127.0.0.1:8081/v1 --model qwen3.5-4b --out OUT -- --reference path/to/qwen-tokenizer-files --prompt-only` (the two server commands are below) |
| `llamacpp-tool-named/` | llama.cpp, `tool-named` with Qwen 3.5 4B: the fix located between b12997 and b12999 | `uv run parity bisect --releases docs/evidence/week11/llamacpp-releases.txt --server-cmd "python tools/release.py llamacpp {release} --cache path/to/cache -- -m path/to/Qwen3.5-4B-Q4_K_M.gguf --alias qwen3.5-4b --port 8081 --jinja -c 16384 -np 2" --base-url http://127.0.0.1:8081/v1 --model qwen3.5-4b --only tool-named --on tool. --out OUT` |
| `llamacpp-gpt-oss-tool-named/` | The same with gpt-oss-20b: both ends fail, nothing to locate (exit code 2) | the same with `llamacpp-releases.txt`, `-m path/to/gpt-oss-20b-MXFP4.gguf --alias gpt-oss-20b`, `-np 1` and `--model gpt-oss-20b` |
| `ollama-qwen/` | Ollama, prompt parity of the Qwen 3.5 renderer: two fixes located, at v0.17.6 and v0.20.0 | `uv run --extra reference parity bisect --releases docs/evidence/week11/ollama-releases.txt --server-cmd "python tools/release.py ollama {release} --cache path/to/cache --port 11500 --model standin --modelfile docs/evidence/week11/ollama-standin/Modelfile" --base-url http://127.0.0.1:11500/v1 --model standin --reference path/to/qwen-tokenizer-files --prompt-only --out OUT` |
| `ollama-standin/Modelfile` | The stand-in model for Ollama: `RENDERER qwen3.5`, `PARSER qwen3.5` | none: it is an input |

`tools/release.py` imports httpx, so outside the project's environment run it as
`uv run python tools/release.py ...`. Inside `uv run parity bisect`, the `python` of the server
command is already that environment.

The Modelfile reads `./tiny.gguf`, which must lie next to it. That file is not committed; it is made by

```bash
uv run --no-project --with gguf --with numpy python tools/tiny_gguf.py tiny.gguf
```

The two server commands of `planted/`:

```bash
llama-server -m path/to/Qwen3.5-4B-Q4_K_M.gguf --alias qwen3.5-4b --port 8081 --jinja -c 16384
llama-server -m path/to/Qwen3.5-4B-Q4_K_M.gguf --alias qwen3.5-4b --port 8081 --jinja -c 16384 --chat-template-file planted.jinja
```

`planted.jinja` is the model's `chat_template.jinja` with `template.diff` applied. The server was
Homebrew llama.cpp 1.1.0, build b12774.
