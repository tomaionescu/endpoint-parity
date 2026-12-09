# Results, in the order they were measured

## First real run

Ollama 0.40.19 with `qwen3.5:4b`, on 2026-12-02, on the 10 fixtures of week 1:
8 fixtures pass, 1 is inconclusive, 1 fails. The raw answers are saved in
`zoo/transcripts/ollama-0.40.19-qwen3.5-4b` and replayed by the tests. Answers
for 3 more fixtures were added later; replaying all 13 today gives 11 pass,
1 inconclusive, 1 fail.

- `tool-named` fails: the request sets `tool_choice` to a named function, and
  Ollama answers 200 with plain text. Ollama's documentation lists `tool_choice`
  as unsupported, so this is a known limit, not a new bug. The point is that the
  setting is accepted silently.
- `plain-chat` is inconclusive: the model spent all 1024 tokens reasoning and
  returned no content.

The answers in `zoo/transcripts/clean` are hand-made and stand for a perfect server.

## First prompt-parity result

Qwen 3.5 4B on 2026-12-02, details in [docs/week2-findings.md](week2-findings.md):

- llama.cpp b12774 (Homebrew 1.1.0): all 12 prompts identical to the reference, text and token ids.
- Ollama 0.40.19: tool definitions have their JSON keys reordered (`warn`); `<`, `>`
  and `&` in a tool description become `\u003c`, `\u003e`, `\u0026` (`fail`); past
  tool-call arguments are written without spaces (`fail`).

Whether these differences change what the model answers is not measured.

## First triage result

Same model and date, details in [docs/week3-findings.md](week3-findings.md):

- llama.cpp started with `--skip-chat-parsing` (its output parser off): 6 fixtures
  come back with the call as text, and triage reports `serving` on all 6.
- llama.cpp with default settings: 12 of 12 pass, no triage line.
- Ollama gave three different answers to one identical request at
  `temperature: 0`, depending on what ran before it. One run on Ollama is one sample.

## A reported issue, tested on old and current releases

Ollama issue [14493](https://github.com/ollama/ollama/issues/14493), details in [docs/week4-findings.md](week4-findings.md):

- Two of its prompt bugs (wrong tool-call layout, reasoning not closed before a
  call) reproduce on 0.17.4 and 0.17.5 and are fixed from 0.17.6 on, with
  thinking on. With thinking off, 0.40.19 still drops past reasoning. In week 11,
  `parity bisect` over 87 releases named 0.17.6 again ([docs/week11-findings.md](week11-findings.md)).
- The third (no new assistant turn) is still in 0.40.19, but only for a
  conversation that ends with a tool call. With a tool result after the call,
  every release tested opens the new turn.
- Penalties are applied by both runners of 0.40.19. The runner the issue blames
  is no longer in that release, so this does not test the original claim.

## Stream rules with two severities

Details in [docs/week6-findings.md](week6-findings.md).

- A spec rule fails the run: the stream breaks the OpenAI API description or cannot be put back together.
- A compat rule only warns: the stream is allowed, but a named client mishandles it. The warning names the client and its version and links the source lines, for example `stream.C001` for a function name sent twice, which openai-python 3.62.2 joins into `get_weatherget_weather`.
- Clients examined: openai-python, openai-node, the Vercel AI SDK, LangChain, LiteLLM (seven packages; six are behind a rule). `tools/client_check.py` reruns 18 of the 19 claims against the real library, on its plain streaming helper; the findings say what that leaves out.
- Validating 10,000 chunks takes 25.7 to 28.5 ms (recorded and hand-made streams) on one Mac with Apple Silicon, with Python 3.14 (`uv run python tools/bench_stream.py`, 2026-12-05).
- The recorded Ollama 0.40.19 and llama.cpp b12774 streams trigger no compat warning.
