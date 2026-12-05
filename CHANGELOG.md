# Changelog

## 0.1.0 (2026-12-05)

The first numbered version. It is a git tag, not a PyPI package; install it from a clone.

What it does:

- `parity check`: 13 core fixtures sent non-streamed and streamed to an OpenAI-compatible endpoint, with a Markdown report, a `run.json` and an exit code.
- Stream checks on the raw chunks: 9 rules that fail a run (`S001` to `S004` and `S007` to `S011`) and 10 warnings that name the client library that mishandles the stream (`C001` to `C010`). See [docs/stream-rules.md](docs/stream-rules.md).
- Prompt parity with `--reference`: the prompt the server builds is compared with the one the model's own chat template builds. Text and token ids on llama.cpp, text on Ollama. `--reference mistral:v3` compares token ids with mistral-common on llama.cpp.
- Triage of a missing tool call into a serving fault or a model fault, from the answer's text or one raw replay.
- `parity zoo`: a mock server that replays saved answers (51 in four sets ship with the repository) and can apply 31 known changes to them.
- `tools/watch.py`: one row of prompt parity per Ollama release, run by hand.

What it does not do is in [LIMITATIONS.md](LIMITATIONS.md). How it decides, and what was measured, is in [DESIGN.md](DESIGN.md).
