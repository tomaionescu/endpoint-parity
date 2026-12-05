# Week 3 findings: triage

Measured on 2026-12-02 on a MacBook Pro (Apple M5 Pro, 48 GB).

- Model: Qwen 3.5 4B. The plan named the 27B model; it was not downloaded, so nothing here is about it.
- Servers: llama.cpp 1.1.0 (Homebrew) with `Qwen3.5-4B-Q4_K_M.gguf`; Ollama 0.40.19 with `qwen3.5:4b`.
- Reference: tokenizer files and chat template from `Qwen/Qwen3.5-4B`, transformers 5.25.0.

Triage answers one question: when the chat route returns no usable tool call,
did the server lose it, or did the model not write it?

## 1. The plan's method, replay, is weaker than planned

The plan was: send the reference prompt to the server's raw completion route,
and if the model writes a well-formed call there, blame the server.

That only works if the raw run is the same generation as the chat run. At
`temperature: 0`, `seed: 0` it often is not:

- **Ollama** gives different output for the identical request depending on what ran before it (section 4).
- **llama.cpp** was repeatable when requests were sent one at a time (three non-streamed, three streamed and three raw runs of two fixtures: identical). An independent reviewer, sending requests concurrently as the tool does, saw 2 of 6 identical raw requests diverge, and saw the reasoning text of a chat answer differ from the raw run on 1 of 12 fixtures.

So two generations that agree with each other do not prove a third one took the
same path. Replay is kept, but only as the second kind of evidence below.

Raw routes: llama.cpp `POST /completion`; Ollama `POST /api/generate` with
`"raw": true`. Ollama's `/v1/completions` is not raw: it counted 318 prompt
tokens for a 309-token prompt and returned empty text.

## 2. What triage does now

**Evidence 1: the answer itself (`triage.content`).** When a server fails to
parse a call, the model's text usually stays in `content`. The tool parses that
text with a parser for the layout the model's template teaches. A well-formed,
schema-valid call to an offered tool, in exactly the template's layout and with
nothing after it, means the server returned a call as text: `serving`. Anything
else is `model`. No
second request is made, so repeatability does not matter, and it works on any
server.

**Evidence 2: replay (`triage.replay`).** Used only when every mode's answer
has broken arguments or no call, and nothing to read in `content`. One raw
completion of the reference prompt. It counts only if its reasoning text is
word for word the chat answer's reasoning text. Otherwise the verdict is `skipped`.

Not triaged, on purpose:

- `tool_choice: none`, or a fixture that expects a text answer: call-shaped text is then a correct answer.
- A forced `tool_choice` that the server ignored: forcing is the server's job whatever the model writes.
- A call to a different offered tool: no parser renames a call.
- An answer cut off by `max_tokens`: it is unfinished, not lost.

## 3. It attributes a real serving fault correctly

llama.cpp's `--skip-chat-parsing` option turns off its output parser. A server
started with it is a real, reproducible serving fault.

| Server | Chat-route result | Triage |
|---|---|---|
| llama.cpp, default | 12 of 12 fixtures pass | none (nothing to triage) |
| llama.cpp, `--skip-chat-parsing` | 7 fixtures fail; 6 have call markup in `content` | `serving` on all 6, in both modes, from the answer itself |
| Ollama | 1 fixture fails (`tool-named`, forced `tool_choice` ignored) | none (not triaged, see above) |

The seventh failure on the faulty server is also `tool-named`.

The faulty server's answers are saved in
`zoo/transcripts/llamacpp-1.1.0-skip-chat-parsing-qwen3.5-4b-q4_k_m`.

Limits of this evidence:

- It is one fault, switched on deliberately, on one model.
- Text cannot prove everything. A model can spell `<tool_call>` as ordinary characters instead of its special token, and a server is then right not to parse it. A reviewer made the healthy llama.cpp do this by asking the model to decode such text. Triage skips fixtures that expect a text answer for this reason; on a fixture that expects a call the risk remains and is not measured.
- After identical reasoning the chat route and the raw route can still differ: llama.cpp constrains the chat route's call with a grammar and the raw route has none (seen by a reviewer: `True` raw, `true` in chat). A replay verdict says the two are separate runs.
- Replay (evidence 2) has never met a real fault. It is tested only against a mock server.
- How often would replay be usable? Sending each tool fixture once to the chat route and once to the raw route, one request at a time: on llama.cpp the reasoning text was identical on 10 of 10 fixtures; on Ollama on 3 of 10. On Ollama replay would mostly answer `skipped`. Its chat prompt also differs from the reference prompt (week 2), which alone can change the generation.

## 4. Ollama does not give the same answer to the same request

Request: the `plain-chat` fixture, non-streamed, `temperature: 0`, `seed: 0`,
`max_tokens: 1024`. Nothing else was using Ollama. Three rounds each, identical
in every round:

| What ran before | Completion tokens | Result |
|---|---|---|
| Nothing (model just loaded) | 751 | answers |
| The same request, once or more | 1024 | hits the token limit, no answer |
| A different request (`system-prompt`), then the same request any number of times | 956 | answers, with different text |

So on this setup the output depends on the state the server is in, not only on
the request.

This explains the week-1 observation that the non-streamed and the streamed
`plain-chat` answers differed. It was the order of the requests, not streaming.

What I have not done: found the cause, tested another model or the GGUF runner
in Ollama (`qwen3.5:4b` runs on its MLX runner), or searched Ollama's issue
tracker for an existing report.

Consequence for this tool: a single run of a fixture on Ollama is one sample
from several possible outputs. Results near a limit (here `max_tokens`) flip
between runs. The rate statistics planned for weeks 9 and 10 are needed before
any Ollama result near a limit can be called stable.

## 5. Review

Two rounds of independent review, each finding reproduced by a second reviewer
before I acted on it: 30 confirmed in the first round, 7 in the second, none
rejected. The first round is why replay was demoted (section 1). All 37 are
fixed and covered by tests. I then broke the code in 49 ways, one at a time;
the tests caught 48, and a test was added for the one they missed.

## 6. Not done this week

- Qwen 3.5 27B (a 17.5 GB download).
- Comparing the arguments of a call the chat route did return with what the model wrote.
- Parsers for tool-call formats other than the two used inside `<tool_call>` blocks (`<function=...>` with `<parameter=...>`, and a JSON object). For other model families triage is `skipped`.
