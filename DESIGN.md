# Design of endpoint-parity 0.5.0

This file says how the tool decides, which sources each decision rests on, what
was measured and with which command, and what the plan asked for that does not
exist yet. Paths are relative to the repository. Where this file and the code
disagree, the code is right and this file is wrong.

All numbers in section 7, except the WATCH.md dates and gaps (2026-12-02), the week-11 test counts, the 0.5.0 numbers (2026-12-06) and the Unreleased numbers (2026-12-08), were produced on 2026-12-05 on one Mac with Apple
Silicon and Python 3.14.7 (the test suite also on 3.10.4; at 0.1.0 on 3.10.21). The ones that need
a server used llama.cpp build b12774 and Qwen 3.5 4B (Q4_K_M GGUF), except the week-10 rows, which
used gpt-oss-20b (MXFP4 GGUF). The week-11 numbers (section 10, and the 0.4.0 test counts in section 7)
were produced on 2026-12-06 on the same machine with Python 3.14.7. They used official llama.cpp builds
b12774 to b13024 and Ollama releases v0.17.4 to v0.40.21, with the models named in section 10.
Numbers quoted from the weekly findings documents are marked with the document
they come from; they were not re-run for this file.

## 1. What the tool decides

For each fixture, the tool sends one conversation to an OpenAI-compatible
endpoint, once in each mode the fixture lists (non-streamed and streamed by
default; prompt-only fixtures send none), and reads the raw answer. It
decides three things. First, whether the answer is broken for a client: a
stream or body that breaks the OpenAI API description, a tool call left as
text, arguments that are not JSON. Second, with `--reference`, whether the
server built the same prompt as the model's own chat template, with no text
generated. Third, with `--reference`, when a tool call is missing, whether the
server lost it or the model never wrote it. Each finding is a verdict with one
of five outcomes, and the worst outcome decides the exit code, except for the setup problems in section 2 that exit with 2.

The path of one fixture, `tool-parallel`:

```
src/endpoint_parity/fixtures/core/tool-parallel.yaml
  -> request body: messages, tools, max_tokens 1024 (this fixture sets no tool_choice),
     temperature 0, seed 0                              fixture.py   Fixture.body
  -> POST {base_url}/chat/completions, non-streamed, then streamed
     (429 and 5xx retried, at most 3 attempts;
      a timeout is not retried)                         runner.py    _send
  -> raw answer kept as text                            checks.py    Attempt.raw
  -> stream: split into data events, rebuilt into one
     message, every broken rule recorded                sse.py       data_events, reassemble
     non-stream: strict JSON parse                      checks.py    _parse_nonstream
  -> message checks, then non-stream against stream     checks.py    _message_checks, evaluate
  -> with --reference: prompt parity, then triage       parity.py    check; triage.py check
  -> verdicts: (fixture, mode, check, outcome, detail)
  -> report (every verdict that is not pass); with
     --out also report.md and run.json                  cli.py       markdown, check
  -> exit code 2 for a setup problem (including every
     answered request rejected) or no answer at all;
     otherwise 1 if any verdict is fail, else 0         cli.py       check
```

## 2. Oracles

An oracle is the thing an answer is compared with. The tool uses eight, of very
different strength.

| Oracle | What it compares | What it can prove | What it cannot prove | Outcomes it may produce |
|---|---|---|---|---|
| The OpenAI API description (`openai/openai-openapi` at commit `d3b6c98`), as a spec oracle for streams and response shapes | Each raw chunk and the rebuilt stream; the non-streamed body; `tool_calls` and `arguments` types | That the stream or body breaks a rule the description states, or cannot be put back together | That any real client breaks on it. Three rules (S007, S008, S009) are inferred, not stated, and a server could dispute them | `fail` |
| The source code of a named client at a fixed commit, as a compat oracle | The same chunks, against shapes a named client version mishandles | That this client version, in the helper named, mishandles a stream the description allows | Anything about other clients or other versions. Whether the user enables strict tools | `warn` |
| The model's own chat template (through transformers), or mistral-common, as a differential oracle for prompts | The prompt text the server builds, and on llama.cpp its token ids, against the reference | That the serving layer builds a different prompt. No text is generated, so the model is not involved | That the difference changes what the model answers (see KNOWN-BUGS.md, "Not measured") | `pass`, `warn`, `fail`, `skipped` |
| OpenAI's harmony library (`openai-harmony`) for gpt-oss, `--reference harmony`, as a second differential oracle for prompts | The same as the row above; the server's `Current date:` line is adopted, not compared | That the server's prompt differs from what the harmony library renders | That the server is wrong: as this tool drives them, OpenAI's own chat template differs from the library in four ways (KNOWN-BUGS.md), and a server that follows the template fails on them | `pass`, `warn`, `fail`, `skipped` |
| The fixture's own expectations (`expect.tool_call`, `expect.tool_name`, `expect.content_contains`, the tool's JSON Schema), as a weak oracle | The returned message against what a sensible answer would contain | Only a failure where the request leaves the model no choice: a forced `tool_choice` ignored, a call although no tools were offered | That the server is at fault in any other case: a model can decline, call another tool or break the schema by itself | `inconclusive`; `fail` only where the request left no choice: a forced `tool_choice`, a call when no tools were offered, or a call with no usable name |
| Non-streamed against streamed answer of the same request | Tool names and counts, then arguments for matching names on completed calls | The two generations contain different calls | That a streaming parser is broken (markup in `content` is reported by the checks above) | `inconclusive` |
| The answer's own `content`, read by the reference parser (`triage.content`) | Tool-call markup the server left in `content`, against the layout the model's template teaches | That the model wrote a well-formed, schema-valid call and the server returned it as text | Anything about formats the parser does not read (only `<tool_call>` layouts) | `fail`, `inconclusive`, `skipped` |
| A raw replay of the reference prompt (`triage.replay`) | One raw completion, where the server neither builds the prompt nor parses the output, against the chat answer | That, after reasoning word for word identical to the chat answer, the model wrote a well-formed call the chat answer does not have | That the chat run took the same path after the reasoning. The two are separate runs | `fail`, `warn`, `inconclusive`, `skipped` |

When the names and counts match, both answers finish with `tool_calls` or
`stop`, and both pass or only warn, compare the counts of each (tool name,
argument object) pair. Call IDs and call order can vary between generations.
Argument equality follows [RFC 6902 section 4.6](https://www.rfc-editor.org/rfc/rfc6902.html#section-4.6).
Object order is irrelevant, array order matters, booleans differ from numbers
and numbers compare by value. Parse the original decimals again to avoid
rounding two different values to one float. A repeated object key has
[no portable interpretation](https://www.rfc-editor.org/rfc/rfc8259.html#section-4),
so report the comparison as unavailable. Neither finding prints argument values.

### Every check the tool emits

Outcomes as the code assigns them. "Forced" means `tool_choice` is `required`
or names a function. "Truncated" means `finish_reason` is `length`.

| Check | Where | Outcome |
|---|---|---|
| `transport` | checks.py | `skipped`: network error, timeout, or a 429 or 5xx (other than a final 500) still there after 3 attempts |
| `http.rejected` | checks.py | `fail`: any status other than 200 for a valid request, including a 500 that survived the retries |
| `stream.error_event` | checks.py | `fail`: an `{"error": ...}` object inside the stream |
| `stream.S001` to `stream.S004` and `stream.S007` to `stream.S011` | checks.py, sse.py | `fail` (9 spec rules, section 5) |
| `stream.C001` to `stream.C010` | checks.py, sse.py | `warn` (compat rules, section 5) |
| `response.shape` | checks.py | `fail`: body not strict JSON, no `choices[0].message`, `tool_calls` not a list of objects, or `function` not an object |
| `tool.markup_in_content` | checks.py | `fail`; `inconclusive` if truncated |
| `tool.unknown_name` | checks.py | `fail` if the name is missing or blank (only spaces counts as blank), or not offered and forced; otherwise `inconclusive` |
| `tool.missing_id` | checks.py | `warn` |
| `tool.arguments_not_string` | checks.py | `fail` |
| `tool.arguments_invalid_json` | checks.py | `fail`; `inconclusive` if truncated, this is the call that was being written when the answer ended, and the text is the start of valid JSON; always `inconclusive` when Python's parser hits its own limits (numbers over 4,300 digits, deep nesting) |
| `tool.arguments_not_object` | checks.py | `fail` if forced, otherwise `inconclusive` |
| `tool.arguments_schema` | checks.py | `inconclusive` (subset of JSON Schema: type, enum, required, properties, items) |
| `finish_reason.mismatch` | checks.py | `warn`: calls present and `finish_reason` not `tool_calls`, `length` or absent; `stop` is accepted when `tool_choice` names a function |
| `tool.unexpected_call` | checks.py | `fail` if no tools were offered, otherwise `inconclusive` |
| `tool.required_missing` | checks.py | `fail`: `expect.tool_call: required`, forced, not truncated, no call and no markup |
| `tool.not_called` | checks.py | `inconclusive`: a call was expected and none came, in every other case |
| `tool.wrong_name` | checks.py | `tool_choice` names a function: `fail` when any call goes to another offered tool, also beside a call to the named one (since 0.4.0; before, only when the named tool was missing). Otherwise `inconclusive` when the expected tool is missing and every call is to an offered tool |
| `content.empty` | checks.py | `inconclusive` |
| `content.missing_fact` | checks.py | `inconclusive` |
| `stream.shape_differs` | checks.py | `inconclusive`, mode `both` |
| `stream.arguments_differ` | checks.py | `inconclusive`, mode `both`, matching names but different argument values or counts for a value |
| `stream.arguments_uncompared` | checks.py | `inconclusive`, mode `both`, repeated object key or comparison limit |
| `ok` | checks.py | `pass`: the mode produced no other verdict |
| `parity.no_render_route` | parity.py | `skipped`, one verdict for fixture `(all)` |
| `parity.reference_error` | parity.py | `skipped`: the reference template, mistral-common or the harmony reference refused the conversation |
| `parity.render_failed` | parity.py | `skipped`: the render route answered with an error |
| `parity.no_token_route` | parity.py | `skipped`: a token-id reference on a server other than llama.cpp |
| `parity.prompt` | parity.py | `pass`, `warn` or `fail` (section 3) |
| `parity.tokenize_failed` | parity.py | `skipped` |
| `parity.tokens` | parity.py | `pass` or `fail` |
| `parity.date_adopted` | parity.py | `skipped`, one verdict for fixture `(all)`, when the harmony reference was rendered with the date of the server's prompt; `warn` when that date is more than one day from today |
| `triage.content` | triage.py | `fail`, `inconclusive` or `skipped` (section 4) |
| `triage.replay` | triage.py | `fail`, `warn`, `inconclusive` or `skipped` (section 4) |

The outcome order, worst first, is `fail`, `warn`, `inconclusive`, `skipped`,
`pass` (`OUTCOMES` in checks.py). `worst()` takes the first of these that
occurs. The report counts fixtures by their worst outcome and lists every
verdict that is not `pass`; a fixture with only `pass` verdicts gets one `pass`
line. report.md and run.json are written only with `--out`.

`skipped` means two things in the code. For a chat request it means no usable
answer came back. For prompt parity and triage it means the check could not run
or does not apply, for example a server with no render route.

### Exit codes

| Code | When (cli.py, `check`) |
|---|---|
| 2 | Checked first. Invalid command-line arguments (for example `--concurrency 0`); a fixture file is invalid; `--only` matched nothing; `--reference-options` is not a JSON object, sets a key the tool sets itself, is given with a `mistral:` reference, or sets anything but `reasoning_effort` (`low`, `medium` or `high`) for `harmony`; the `harmony` extra is not installed or its vocabulary cannot be loaded; `--prompt-only` without `--reference`; the reference cannot be loaded or has no chat template; every fixture is prompt-only and there is no reference; every verdict that is not `skipped` is `http.rejected` (wrong URL, model name or key); every verdict is `skipped` |
| 1 | The worst verdict is `fail`. This includes `parity.*` and `triage.*` verdicts |
| 0 | Anything else. A run whose worst outcome is `warn` or `inconclusive` exits 0 |

## 3. Prompt parity

Prompt parity runs only with `--reference` (parity.py, `check`).

The server kind is found once by prompt parity, and once more by triage if a
replay runs (`detect`). The base URL loses a trailing
`/v1`. Then `GET /props` with a `chat_template` key means llama.cpp, and
`GET /api/version` with a `version` key means Ollama. Anything else gives one
`parity.no_render_route` verdict, `skipped`. The template text in `/props` is
not compared by the code.

| Server | Prompt route | Token route | What is compared |
|---|---|---|---|
| llama.cpp | `POST /apply-template`, read `prompt` | `POST /tokenize` with `parse_special: true` | Text, then token ids |
| Ollama | `POST /v1/chat/completions` with the undocumented field `_debug_render_only: true`, read `_debug_info.rendered_template` | none | Text only |
| any other | none | none | Nothing: `skipped` |

For each fixture with a transformers reference:

1. The reference renders the conversation with the model's chat template,
   with `tokenize=False` and the generation prompt added. A conversation whose
   last message is an assistant message without tool calls is a prefill, and
   is continued instead (reference.py, `Reference.prompt`). String arguments of
   past tool calls are decoded to objects first, because templates iterate over
   them (`normalise`).
2. The server builds its prompt for the same request body the chat route gets.
3. The two strings are compared exactly (`compare_prompts`).
   - Equal: `pass`.
   - `warn` only if both hold: the two strings have exactly the same characters
     in a different order, and they are equal after the keys of every embedded
     JSON object are sorted. Only objects written exactly as `json.dumps` writes
     them are sorted, so that sorting cannot hide a change of escaping, spacing
     or number spelling.
   - Anything else: `fail`, with lines from explain.py that say what differs
     ("generation prompt missing", a special token count, a message whose
     content is missing, a BOS at position 0, `<` written as `\u003c`,
     whitespace, moved text). explain.py decides nothing; it only words the
     difference.
4. Only on llama.cpp and only after a text `pass`, the server's own token ids for
   its prompt (`add_special: false`) are compared with the reference
   tokenizer's ids (`add_special_tokens=False`). A `warn` on the text never gets
   a token check, and Ollama never does.

`--reference-options` (for example `{"enable_thinking": false}`) go to the
reference and to the render route: as `chat_template_kwargs` on llama.cpp, and
on Ollama only `enable_thinking: false`, sent as `reasoning_effort: "none"`. Any
other option makes Ollama's render `skipped`. The chat requests never carry
these options.

The mistral-common adapter (`--reference mistral:v3`, reference.py
`MistralReference`) has no prompt text, so it compares token ids only. The
accepted names are `v1`, `v2`, `v3`, `v3-tekken` and `v7`, or a tokenizer file
whose name carries its version; a file named only `tokenizer.model` is refused
because the library would read it as v1. It needs llama.cpp: the server's
prompt from `/apply-template` is tokenized with `add_special: true`, because
llama.cpp adds the BOS itself when it generates. mistral-common refuses tool-call
ids that are not exactly 9 letters or digits, and reasoning in a past assistant
message, so 4 of the 13 core fixtures are `parity.reference_error`. Three
fixtures in `src/endpoint_parity/fixtures/mistral` cover tool results in
Mistral's id form and a prefilled answer. A wrong version name does not always
show: docs/week7-findings.md reports `v2` giving the same ids as `v3` on 10 of
12 conversations.

The harmony adapter (`--reference harmony`, reference.py `HarmonyReference`) renders a fixture with
OpenAI's `openai-harmony` library: a system message with the library's defaults and the reasoning
effort, the first `system` or `developer` message and the tools as the developer message, past calls
on the `commentary` channel with content type `<|constrain|>json`, tool results from `functions.NAME`
to `assistant`. It has prompt text, so it takes the text path above. Its token ids are the ids the
library rendered in its `o200k_harmony` encoding, not the text encoded again, so marker text that a
user typed stays text. The library writes no date unless given one, and the
Hugging Face template always writes today's. So when the server's prompt has a `Current date:
YYYY-MM-DD` line, the reference is rendered again with that date (parity.py, `check`), and one
`parity.date_adopted` line says so. A prefill, a system message after the first, an assistant
message with both text and calls, and a tool result with no earlier call or with an id that no
earlier call has raise, and give
`parity.reference_error`. Triage cannot read a gpt-oss call left as text (`call_layout` is
none), so it reports `skipped`. Measured against llama.cpp in docs/week10-findings.md.

The bug zoo serves only `/chat/completions`, so prompt parity cannot run against
it.

## 4. Triage logic

Triage runs after prompt parity, only with `--reference` (runner.py, `run`;
triage.py, `check`). For each fixture:

1. Skip the fixture, with no verdict, if `tool_choice` is `none`, no tools are
   offered, or `expect.tool_call` is `none`. Call-shaped text is then a correct
   answer.
2. Collect `marked`: `tool.markup_in_content` verdicts with outcome `fail`. A
   truncated answer gives `inconclusive` there, so it is never marked.
3. Decide `replay`: every mode that was sent has a `tool.arguments_invalid_json`
   or `tool.not_called` verdict (any outcome), nothing is marked, and every
   mode's answer ended by itself (`finish_reason` `stop` or `tool_calls`).
4. If neither, no verdict. So an ignored forced `tool_choice`
   (`tool.required_missing`), a call to another offered tool, with a named
   `tool_choice` also beside a call to the named one (`tool.wrong_name`)
   and an answer cut off by `max_tokens` are not triaged, each on purpose
   (docs/week3-findings.md, section 2).
5. If the reference has no parser for the model's layout, one `skipped`
   verdict. This is always the case with a mistral-common reference.
6. `triage.content`, once per marked mode: read `content` with the reference
   parser. A well-formed call gives `fail` with a detail starting `serving:`.
   Anything else gives `inconclusive` with a detail starting `model:`.
7. `triage.replay`, when `replay` holds:
   - `skipped` if `--reference-options` were given (the chat prompt was then
     built without them, so the reference prompt is not the chat prompt);
   - `skipped` if the non-streamed answer has no `reasoning_content` or
     `reasoning` text;
   - `skipped` if the server is neither llama.cpp nor Ollama;
   - otherwise one raw completion of the reference prompt, `temperature: 0`,
     `seed: 0`, the fixture's `max_tokens`. llama.cpp: `POST /completion` with
     `cache_prompt: false`. Ollama: `POST /api/generate` with `raw: true`.
8. The raw text is judged in this order (`judge_replay`):
   - no `</think>`: `inconclusive`, the model never finished thinking;
   - text before `</think>` not equal to the chat reasoning (both stripped):
     `skipped`, different generations;
   - the raw run did not end by itself: `inconclusive`;
   - no well-formed call: `inconclusive`, detail starting `model:`;
   - a well-formed call: `fail` if a replayed chat verdict was `fail`,
     otherwise `warn`, detail starting `serving:` and saying the two are
     separate runs.
9. Any exception inside triage gives `skipped`; triage never removes other
   verdicts.

The gate on identical reasoning text exists because two runs at temperature 0
are often not the same generation. docs/week3-findings.md reports Ollama giving
different output for the same request depending on what ran before it, and
llama.cpp diverging on 2 of 6 identical raw requests sent concurrently. If the
reasoning matches word for word, the two runs at least took the same path up to
the call. Even then the call itself can differ: llama.cpp constrains the chat
route's call with a grammar and the raw route has none. That is why the replay
verdict says "separate runs" and why `triage.content`, which needs no second
request, is the first kind of evidence.

Layouts parsed (reference.py, `parse_tool_calls`). The layout is read from the
template: it must contain `<tool_call>`, then `<function=` means the
`function` layout and `"arguments"` means the `json` layout.

- `function`: `<tool_call>\n<function=NAME>\n<parameter=KEY>\nVALUE\n</parameter>\n...</function>\n</tool_call>`. A value is decoded as JSON unless the tool's schema wants a string.
- `json`: `<tool_call>\n{"name": ..., "arguments": {...}}\n</tool_call>`.
- Mistral, Llama, DeepSeek and GLM layouts are not parsed.

Only the text after the first `</think>` is read. Text over 20,000 characters is
refused. A call is well formed (triage.py, `well_formed_call`) when the parser
reports no problem, at least one call is found, nothing but whitespace follows
the first `<tool_call>` apart from the blocks, every name is an offered tool,
the arguments pass the schema subset, and the expected tool name, if set, is
among the calls.

docs/week3-findings.md reports one real case: llama.cpp started with
`--skip-chat-parsing` (its output parser off) left calls as text on 6 fixtures,
and `triage.content` said `serving` on all 6 in both modes. Replay has only been
tested against a mock server.

## 5. Stream rules

The full table with links to the exact lines is
[docs/stream-rules.md](docs/stream-rules.md), generated from sse.py by
tools/rules_table.py. Short form:

| Rule | The stream is wrong when | Severity | Source |
|---|---|---|---|
| S001 | a data line is not JSON | spec | API description, stated |
| S002 | the stream ended without `data: [DONE]` | spec | API description, stated |
| S003 | data arrived after `data: [DONE]` | spec | API description, stated |
| S004 | a tool-call delta has no integer `index` | spec | API description, stated |
| S007 | content or tool-call data arrived after `finish_reason` | spec | API description, inferred: tokens after the stop reason contradict it |
| S008 | the stream ended without a `finish_reason` | spec | API description, inferred: the non-streamed response has one |
| S009 | one tool-call index received two different ids or names | spec | API description, inferred: `index` is the only key of a call |
| S010 | a chunk field has the wrong JSON type | spec | API description, stated |
| S011 | a chunk's `object` is not `chat.completion.chunk` | spec | API description, stated |
| C001 | a call's `function.name` was sent again on a later delta | compat | openai-python 3.62.2, langchain-core 1.8.5: name concatenated |
| C002 | a call's `id` was sent again on a later delta | compat | openai-python 3.62.2: id concatenated |
| C003 | tool-call indexes do not arrive as 0, 1, 2, ... | compat | openai-python 3.62.2 raises IndexError; openai-node 7.68.0 rejects when an index is skipped |
| C004 | a tool-call delta has no `function` object | compat | langchain-openai 1.8.5, `@ai-sdk/openai` 4.0.128, openai-node 7.68.0, openai-python 3.62.2, LiteLLM 1.112.1 |
| C005 | no delta of a call carries `type` | compat | openai-node 7.68.0 fails; openai-python 3.62.2 emits no argument events |
| C006 | the first delta of a call has a function object with no name, or a blank one (no function object at all is C004) | compat | `@ai-sdk/openai` 4.0.128 |
| C007 | no delta of a call carries an id | compat | LiteLLM 1.112.1 `stream_chunk_builder` drops the call |
| C008 | a call's id arrived after its first delta | compat | `@ai-sdk/openai` 4.0.128 keeps its own id |
| C009 | the deltas of two calls are interleaved | compat | openai-node 7.68.0, openai-python 3.62.2: early `arguments.done` events |
| C010 | no delta carries `role` | compat | openai-node 7.68.0: "missing role for choice 0" |

There is no S005 or S006; the numbers are unused.

The two severities answer different questions. A spec rule says the stream
breaks the API description or cannot be rebuilt, so every client is at risk and
the server is at fault. A compat rule says the stream is allowed, but a named
client version mishandles it. Making compat rules failures would blame servers
that follow the description for a client's bug. So `evaluate` in checks.py maps
a compat violation to `warn`, and `check` in cli.py returns 1 only when the
worst verdict is `fail`. A compat warning cannot change the exit code.

The client claims were rerun with `tools/client_check.py` against the real
libraries talking to the bug zoo: 18 of the 19 client sources, on the plain
streaming helper without tools (docs/evidence/stream-compat/client-check.txt).
The "with strict tools", `runTools` and blank-name parts of some claims were
reproduced only during the week-6 research (docs/week6-findings.md, section 3).

How the reader treats the bytes (sse.py, `data_events` and `reassemble`):

- One leading byte order mark is removed. CRLF, CR and LF line ends all work.
- A bare `data` line is a data line with an empty value. Comments (`: ping`) and
  other fields are ignored.
- An event with no blank line after it is never dispatched, as the event-stream
  format says, so a stream that ends `data: [DONE]\n` is `S002`.
- `NaN`, `Infinity` and `-Infinity` outside strings are not JSON (`strict_json`).
- `null` is read as "not sent" for every field.
- Choices with an index other than 0 are skipped; fixtures never ask for more
  than one choice.
- Not enforced: top-level `id`, `created` and `model` on every chunk, and the
  presence of `choices` and `delta`. A chunk without them is read as empty.

## 6. Statistics

Built in week 9: `parity sample` writes a sample file, and `parity compare`
tests two sample files against each other (cli.py, `sample_cmd` and
`compare_cmd`; runner.py, `sample`; stats.py). No network is used by
`compare`.

### Sampling design

A run sends every fixture that has a chat request, in each mode it lists,
`--samples` times (default 10), at `--temperature` (default 0.7). With the 13
core fixtures in two modes, the default run is 13 x 2 x 10 = 260 requests.
Prompt-only fixtures are skipped, and there is no `--reference`, so a sample
has no prompt parity or triage verdicts.

- Fixtures x seeds. Each request gets a seed of its own: the seed base plus a
  counter over the requests in fixture order. The seed base is drawn at random
  unless `--seed-base` is given, and printed. The request body is the one
  `parity check` sends, with this temperature and seed in place of 0 and 0.
- Shuffled send order. The list of requests is shuffled with the seed base as
  the shuffle's seed, so that a drift during the run does not line up with
  fixtures (runner.py, `_sample`).
- Each mode on its own. A sample is evaluated as one mode of one request, so
  the paired name and argument comparisons never appear.
- Why not temperature 0. Repeats at temperature 0 are near copies, not
  samples: `sample` refuses a temperature that is not a finite number above 0
  (cli.py). On llama.cpp five repeat runs at temperature 0 gave the same
  verdicts (section 7). Where repeats at temperature 0 do differ, as on Ollama
  (docs/week3-findings.md, section 4), they differ with what ran before, not
  by a draw that can be repeated.
- What is kept per request: fixture, mode, seed, `answered`, the verdicts that
  are not `pass` as `[check, outcome]`, a 16-character hash of the answer's
  content and tool calls, and `finish_reason`. No raw answer. `answered` is
  `true`, `false` for a timeout, a network error or a streamed 200 without one
  JSON object in its data events, and `null` for overload: a 429 or a 5xx
  other than 500 that three attempts did not get past.
- What is kept per run: the tool version, the base URL without user name and
  password, the model name, temperature, seed base, samples per stratum, start
  time, a sha256 per fixture of what it sends and expects (not the model, seed
  or stream setting; runner.py, `digest`), each fixture's `expect.tool_call`,
  and what the server says about itself. For llama.cpp that is `build_info`,
  the base name of the model file, `total_slots`, `n_ctx` and the sha256 of its
  chat template; for Ollama the version; for anything else nothing
  (runner.py, `_server`).

The plan's 40 fixtures x 5 paraphrases became 13 fixtures x seeds. No
paraphrases were written; repeat samples of one fixture come from distinct
seeds at a temperature above 0.

### The five classes

A sample passes, fails or is not counted in each class it belongs to
(stats.py, `FAILS` and `classify`). Its check ids decide; the outcome of a
verdict is not read, so `inconclusive` fails a class as `fail` does.

| Class | Fixtures that feed it | Strata (core set) | Fails when the sample has | Counted when |
|---|---|---|---|---|
| `answered` | all 13, both modes | 26 | `answered` false, or `http.rejected`, `response.shape`, `stream.error_event` | `answered` is not `null` |
| `call.made` | the 7 with `expect.tool_call` `required` or `likely`: tool-auto, tool-description-html-chars, tool-named, tool-nested-args, tool-parallel, tool-required, tool-unicode-args; both modes | 14 | `tool.not_called`, `tool.required_missing`, `tool.markup_in_content` | `answered` passed |
| `call.valid` | the same 7, both modes | 14 | `tool.unknown_name`, `tool.wrong_name`, `tool.arguments_not_string`, `tool.arguments_invalid_json`, `tool.arguments_not_object`, `tool.arguments_schema` | `call.made` passed |
| `text.answer` | the 6 with `expect.tool_call` `none`: plain-chat, system-prompt, tool-history-nested-args, tool-history-reasoning, tool-result-parts, tool-result-string; both modes | 12 | `tool.unexpected_call`, `content.empty`, `content.missing_fact`, `tool.markup_in_content` | `answered` passed |
| `stream.spec` | all 13, streamed mode only | 13 | `stream.S001` to `stream.S004`, `stream.S007` to `stream.S011` | `answered` passed |

In no class: `ok`, `transport` (`answered` is read from the sample's own
field), `stream.shape_differs`, `stream.arguments_differ`,
`stream.arguments_uncompared`, `tool.missing_id`, `finish_reason.mismatch`
and the compat warnings `stream.C001` to `stream.C010` (`NO_CLASS`). A test
checks that every check id the code can emit is in a class or in that list
(tests/test_stats.py).

At the default of 10 samples, `call.made` has 140 samples a side, `text.answer`
120, `stream.spec` 130 and `answered` 260. `call.valid` has as many as
`call.made` passed.

### The test

The test is exact, conditional and stratified (stats.py, `stratified`). A
stratum is one fixture in one mode. In each stratum each side has a pass count
of a counted total.

- Null hypothesis: within each stratum, every counted sample of either side
  passes independently with the same probability. That probability may differ
  from stratum to stratum, is equal on the two sides, and is constant within a
  run.
- Statistic: T, the target's passes summed over the strata.
- Distribution: given each stratum's margins (both counted totals and the
  passes of both sides together), the target's passes in a stratum are
  hypergeometric under the null, and independent between strata. T's null
  distribution is the convolution of these, computed exactly. A stratum with
  no counted sample on one side, or with every sample passing or every one
  failing, adds nothing.
- One-sided: p = P(T <= observed). Only a target that passes less often can
  alarm.
- Threshold: a class alarms when p < 0.05 / 5 = 0.01 (Bonferroni over the five
  classes). The comparison alarms when any class does. `compare` exits 1 on an
  alarm, 0 without one, and 2 when the files cannot be read or compared or
  `--out` cannot be written.

Why stratified and not the pooled Fisher test the roadmap planned. With 13
fixtures, the samples of one fixture share a pass rate and different fixtures
have different rates. The stratified test conditions on each stratum's margins,
so those differences drop out. The roadmap expected the pooled test to be
optimistic because samples of one fixture are correlated. Under the model
above that is the wrong way round: when rates differ between strata and are
equal on the two sides, a pooled count varies less than a binomial count with
the pooled rate, so the pooled test is conservative. It alarms less often than
its threshold says and loses power. The pooled test also mixes strata in
different shares when the counted totals differ between the sides, as they do
in `call.valid`, which counts only made calls.

### When two files cannot be compared

`compare` exits 2 and names the reasons (stats.py, `problem` and
`reasons_not_comparable`):

- a file is not a sample file (`kind` is not `samples`), or is malformed: no
  results; fixtures, expect or server not an object; a temperature that is not
  a finite number above 0; a result that is not an object; seeds that are not
  distinct integers; a result whose fixture is missing from fixtures or
  expect; a mode other than `nonstream` or `stream`; a result whose
  `answered`, `answer` or `verdicts` is missing or of the wrong type; a stratum
  without the number of samples the header says; or anything else that stops
  the tally;
- the tool versions differ;
- the temperatures differ;
- the samples per stratum differ;
- a fixture is missing on one side or its hash differs;
- the seed ranges of the two sides overlap;
- on either side, more than 5 percent of a class's samples were lost to
  overload.

A different model name, base URL or server block does not stop the
comparison. Those differences are listed in the report.

### The report

One row per class: pass and counted per side, rates, not counted per side, p
and alarm. Then "Strata worth a look": the strata whose own one-sided p, from
the same test on that stratum alone, is below 0.01. These p-values are not
corrected for the number of strata, so one of them alone is weak evidence; a
stratum can be listed in a class that does not alarm, and a class can alarm
with no stratum listed. Then the server fields that differ, and the number of
strata in which every sample gave the same answer hash on each side: many such
strata mean the samples are near copies.

### What the test cannot see

- Opposite changes cancel. T sums over strata, so a class that gets worse in
  some fixtures and better in others can show nothing.
- A target that gets better never alarms.
- Run-to-run drift breaks the null hypothesis. If the pass rates move between
  the two runs for a reason that is not the change under test (a restart, other
  load on the machine), the test sees that as a difference. In the simulation
  below, a logit shift per side and stratum with standard deviation tau gave
  these false-alarm rates (`uv run python tools/rate_sim.py`):

  | tau | 10 samples | 20 samples |
  |---|---|---|
  | 0 | 0.0375 (75 of 2000) | 0.0310 (62 of 2000) |
  | 0.3 | 0.0540 (108 of 2000) | 0.0865 (173 of 2000) |
  | 0.6 | 0.1350 (270 of 2000) | 0.2385 (477 of 2000) |

  The tau 0 row is the nothing-changed case of the next section, drawn again:
  0.0375 and 0.0325 at 10 samples (0.0310 and 0.0360 at 20) are two estimates
  of one rate, each with a standard error of about 0.004.

  More samples make it worse: the test sees the drift more clearly. The
  shuffled send order guards against drift within a run lining up with
  fixtures, not against drift between runs.
- A change confined to a few fixtures is diluted by the others.
- An `inconclusive` verdict counts as a failure. A change in how long the model
  thinks before it answers can alarm as a `call.made` or `text.answer` change.
- `call.valid` is counted only on made calls, so when `call.made` drops,
  `call.valid` has fewer samples and less power.

### Simulated false alarms and power

`tools/rate_sim.py` simulates the decision rule of `compare`, with
`stats.stratified` and the strata of the core fixtures, 2000 comparisons per
line. Nothing in it is measured. Its assumptions: every sample is counted (no
gating, except in the last two lines), and with nothing changed each stratum's pass
probability is drawn uniformly from (0, 1) and shared by both sides.

Nothing changed, any class alarming: 0.0325 (65 of 2000) at 10 samples and
0.0360 (72 of 2000) at 20, below the 0.05 the Bonferroni threshold allows.

Power: one class drops in every stratum, share of comparisons in which that
class alarms.

| Drop | Samples | `answered` | `call.made` | `call.valid` | `text.answer` | `stream.spec` |
|---|---|---|---|---|---|---|
| 0.95 to 0.85 | 10 | 0.92 | 0.63 | 0.63 | 0.54 | 0.58 |
| 0.95 to 0.85 | 20 | 1.00 | 0.95 | 0.95 | 0.90 | 0.92 |
| 1.0 to 0.95 | 10 | 0.98 | 0.53 | 0.57 | 0.40 | 0.47 |
| 1.0 to 0.95 | 20 | 1.00 | 0.99 | 0.99 | 0.95 | 0.98 |

`call.made` and `call.valid` have the same 14 strata here, so their columns are
two draws of one simulation; where they differ the difference is noise
(standard error about 0.01 per figure).

With gating as a real run counts it, `call.made` passing 0.7 on both sides and
`call.valid` dropping from 0.95 to 0.85: 0.41 at 10 samples, 0.81 at 20.

`tools/aa_rate.py` measures the false-alarm rate on a real server. It starts
the server command afresh for each run, waits until `/health` answers 200 (`/v1/models` when `/health` answers 404),
samples the core fixtures with seed base 100000 x (k + 1) for run k, stops the
whole process group, and checks that nothing answers before the next start.
Its summary counts the alarming pairs of runs. It takes every ordered pair:
the test is one-sided, so run i against run j and run j against run i are two
different comparisons, and 12 runs give 132. It also counts the alarming pairs
with run 0 as baseline and with run 0 as target. Per class it counts the strata where
every sample of every run passed or every one failed (a class with only such
strata cannot alarm), and it gives a check of run-to-run drift: the summed
chi-square statistic of the runs x (pass, fail) table of each stratum, against
2000 shuffles of the samples between runs within each stratum.

### Measured false-alarm behaviour

Measured on 2026-12-05 on one Mac with `tools/aa_rate.py`: llama.cpp build
b12774, Qwen 3.5 4B Q4_K_M, 4 slots (`-c 16384 -np 4`), temperature 0.7, 10
samples, the 13 core fixtures, so 260 requests per run, at concurrency 4. The
server was started afresh before every run. There were two arms of 12 runs.
"Normal" used the fixtures as they are. "Answers cut" set every fixture's
`max_tokens` to 180 (`--max-tokens 180`), so that more strata pass only part of
the time. In each arm every ordered pair of runs was compared, 132 comparisons.
Commands, run files and summaries are in
[docs/evidence/week9](docs/evidence/week9/README.md). The run files say
`tool_version` 0.1.0: they were written before the version was raised, by an
earlier state of the code that is not in the repository's history. The
measurement was not repeated with the released code. The file format is the same.
The one rule change that affects what a file records is that a streamed 200
without a chunk now fails `answered`; no such answer occurred (`answered`
passed 260 of 260 in all 24 runs). The summaries were recomputed with the
current code (`--summarise-only`).

A stratum varies when, over the 12 runs of an arm, some of its samples passed
and some failed. A class with no such stratum cannot alarm.

| Arm | Runs | Requests per run | Ordered comparisons | Alarms | Class of the alarms | Run 0 as baseline | Run 0 as target | Strata that vary | Drift check p |
|---|---|---|---|---|---|---|---|---|---|
| Normal | 12 | 260 | 132 | 2 | `call.made`: baseline run 11 against targets 1 and 2 (p 0.0026 and 0.0088) | 0 of 11 | 0 of 11 | `answered` 0 of 26, `call.made` 5 of 14, `call.valid` 4 of 14, `text.answer` 3 of 12, `stream.spec` 0 of 13 | `call.made` 0.055, `call.valid` 0.058, `text.answer` 0.641 |
| Answers cut | 12 | 260 | 132 | 4 | `text.answer`, all with run 0 as target: baselines 3, 4, 5 and 7 (p 0.0046 to 0.0051) | 0 of 11 | 4 of 11 | `answered` 0 of 26, `call.made` 12 of 14, `call.valid` 8 of 14, `text.answer` 4 of 12, `stream.spec` 0 of 13 | `call.made` 0.651, `call.valid` 0.593, `text.answer` 0.099 |

The drift check has nothing to test in `answered` and `stream.spec`, where no
stratum varies. Pass counts per run, normal arm: `call.made` 126 to 137 of 140,
`text.answer` 115 to 120 of 120, `stream.spec` 130 of 130 and `answered` 260 of
260 in every run. Answers cut: `call.made` 97 to 106 of 140, `text.answer` 80
to 87 of 120 (run 0 has the 80), `stream.spec` and `answered` as in the normal
arm. Wall time: 5330 s for the normal arm (375 to 538 s per run), 3534 s for the
cut arm (243 to 347 s).

Together, 6 of 264 ordered comparisons alarm (2.3 percent). The comparisons
share runs and are not independent, so 2.3 percent is a description, not an estimate
with an error bar. The roadmap's criterion was "20 A/A runs, at most one rate
alarm". What was run is 12 runs per arm. The nearest equivalent, one fixed
baseline (run 0) against the 11 other runs, gave 0 alarms in both arms. The
other direction, run 0 as the target, gave 0 of 11 in the normal arm and 4 of 11
in the cut arm.

A known change (a request setting, not a server change). Each normal run as the baseline against each cut run with a
different seed base as the target: 132 comparisons. The token cap changes the
fixture hashes, so `compare` refuses these pairs; a script copied the baseline's
hashes into the target first (docs/evidence/week9/README.md). This is not a
command a user can run. All 132 alarm, each on `call.made`, `call.valid` and
`text.answer`; the largest p of these is 7e-6 (`call.made`). The change is large
(`call.made` about 130 against about 100 of 140), so this says nothing about
small changes.

How to read this:

- 6 of 264 is below the 0.05 the threshold allows. It does not confirm the
  simulated 0.0325: the 264 comparisons come from 24 runs, all 6 alarms involve
  one run in each arm (run 11 as the baseline in the normal arm, run 0 as the
  target in the cut arm), and in the simulation every stratum varies, where
  here two classes could not alarm.
- Few strata vary in the normal arm. `answered` and `stream.spec` could not
  alarm there at all, and the other three classes rested on 3 to 5 strata.
- The drift check does not reject "no drift" (lowest p 0.055, for `call.made`
  in the normal arm, the class of that arm's two alarms). That is close to
  0.05, six p-values were looked at, and with only 3 to 12 varying strata per
  class the check is weak, so drift is not ruled out.
- One unlucky run can alarm against many others. The cut arm's run 0 has the
  lowest `text.answer` count (80 of 120) and alarms as the target against 4 of
  the 11 other runs. A single comparison that alarms should be repeated with
  fresh samples before it is believed.
- One model, one server, one machine, one day.

### The pooled arithmetic the roadmap used

The roadmap planned a two-sided Fisher exact test on pass counts pooled per
class, at 0.05 / 5 = 0.01. This is its arithmetic, from
`uv run python tools/power.py` (a calculator; nothing measured). The script
checks itself against 5/5 against 0/5 = 2/252.

| Baseline | Target | Two-sided p |
|---|---|---|
| 5/5 | 0/5 | 0.0079 |
| 20/20 | 10/20 | 0.00044 |
| 20/20 | 15/20 | 0.047 |
| 100/100 | 92/100 | 0.0068 |
| 100/100 | 76/100 | 2.5e-08 |
| 200/200 | 184/200 | 2.2e-05 |

At threshold 0.01, with a perfect baseline:

| Samples a side | Highest target count that still alarms | p there | Does not alarm at |
|---|---|---|---|
| 100 | 92/100 | 0.0068 | 93/100 |
| 200 | 192/200 | 0.0073 | 193/200 |
| 400 | 392/400 | 0.0075 | 393/400 |

So per-fixture testing cannot work: with 5 samples a side the best possible p is
0.0079, far above the plan's per-fixture threshold of about 0.0005 (100
fixtures, Benjamini-Hochberg at q = 0.05). With 200 samples a
class, a drop of 4 points from a perfect baseline (200/200 to 192/200) alarms
and smaller drops are missed. The plan estimated 200 samples as 40 tool fixtures
times 5 variants. The core set has 13 fixtures, of which 7 expect a tool
call, so `call.made` has 140 samples a side at the default of 10.

### What a single `parity check` run can say

Every chat request of `parity check` is sent once per mode at
`temperature: 0`, `seed: 0` (fixture.py). A run is one sample per fixture and
mode. Spec-rule failures and prompt parity are statements about that answer and
that prompt; prompt parity generates no text, so it does not vary with the
model. A model-dependent result, such as `tool.not_called` or `content.empty`,
says nothing about a rate. docs/week3-findings.md, section 4, shows why this
matters: on Ollama 0.40.19 the same `plain-chat` request at temperature 0 gave
751 completion tokens and an answer when the model was fresh, 1024 tokens and no
answer after the same request, and 956 tokens with different text after another
request. A result near a limit can flip between runs on that server. The A/A
runs in section 7 found identical verdicts on llama.cpp; that does not carry
over to Ollama. For a rate, use `parity sample` and `parity compare`.

## 7. Measured numbers

Measured on 2026-12-05. Server for the A/A runs and the unmodified control of
the planted fault: `llama-server -m Qwen3.5-4B-Q4_K_M.gguf --port 8081 --jinja -c 8192`.
The planted fault itself ran on a second server on port 8082 (command below). Default
concurrency (2) and timeout (120 s). The repeat runs for `compare` used another
server command, given in their rows, with concurrency 4.
The week-10 rows used `llama-server -m gpt-oss-20b-MXFP4.gguf --port 8081 --jinja -c 16384 -np 1`
(llama.cpp 1.1.0, build b12774), the planted one a second server on port 8082.

| What | Result | Command | Evidence |
|---|---|---|---|
| A/A runs, chat only | 5 runs. Each: 26 requests, all to `/v1/chat/completions`; 26 verdicts, all `pass`; 0 stream spec failures; 0 compat warnings. The other 4 runs had the same verdicts as the first (fixture, mode, check and outcome; the detail text is not compared) | `uv run --extra reference python tools/aa_runs.py http://127.0.0.1:8081/v1 qwen 5` | docs/evidence/week8/aa-llamacpp-qwen3.5-4b.json |
| A/A runs, with `--reference` | 5 runs. Each: 53 requests (26 chat, 13 `/apply-template`, 13 `/tokenize`, 1 `/props`); 52 verdicts, all `pass` (26 `ok`, 13 `parity.prompt`, 13 `parity.tokens`); 0 spec failures; 0 warnings. The other 4 runs had the same verdicts as the first | `uv run --extra reference python tools/aa_runs.py http://127.0.0.1:8081/v1 qwen 5 path/to/tokenizer-files` | docs/evidence/week8/aa-llamacpp-qwen3.5-4b-reference.json |
| A/A alarm count | 0 alarms of any kind in 10 runs (the two rows above) | as above | as above |
| Requests for a full run | 26 (chat only); 53 (with `--reference`, llama.cpp, no triage needed) | as above | as above |
| Wall time of the requests and checks of a full run, chat only | 44.8, 50.9, 101.2, 56.9, 57.0 s. The 101.2 s run is not explained; other work was running on the machine at the time, so wall time here is noisy | as above | docs/evidence/week8/aa-llamacpp-qwen3.5-4b.json |
| The same, with `--reference` | 77.7, 92.8, 87.2, 80.7, 78.1 s. The tokenizer is loaded once before the timer starts, so a `parity check --reference` run takes longer by that load, which was not timed | as above | docs/evidence/week8/aa-llamacpp-qwen3.5-4b-reference.json |
| Planted template fault | Exit code 1; `parity.prompt` fails on 13 of 13 fixtures, caught by the text comparison. The token-id step did not run, because text is compared first. The same command against the unmodified server (port 8081): exit code 0, 0 failures | see below | docs/evidence/week8/planted-template/ (report.md, run.json, template.diff) |
| Zoo detection | 32 faults on every saved answer they change, 64 transcripts: 1193 of 1193 cases react as they should. Per class below. 2.8 s. At 0.2.0: 31 faults, 51 transcripts, 906 of 906, 2.1 s | `uv run python tools/zoo_matrix.py` | printed table; docs/week7-findings.md, section 3 |
| Zoo demo | `parity check` against `parity zoo --transcripts zoo/transcripts/clean --fault merged-calls`: exit code 1 in 0.3 s, environment already installed. `uv sync` on a fresh clone was not timed | `uv run parity zoo --transcripts zoo/transcripts/clean --fault merged-calls`, then `uv run parity check --base-url http://127.0.0.1:8089/v1 --model zoo` | none |
| Stream checker throughput | Median time per 10,000 chunks: clean set 28.5 ms (13 streams, 92 chunks); llama.cpp 1.1.0 27.8 ms (13 streams, 1,724 chunks); llama.cpp with `--skip-chat-parsing` 27.0 ms (12 streams, 1,839 chunks); Ollama 0.40.19 25.7 ms (13 streams, 2,137 chunks). So 25.7 to 28.5 ms, about 350,000 to 389,000 chunks per second. The checker only, no network | `uv run python tools/bench_stream.py` | printed |
| Tests | 1056 tests at Unreleased (2026-12-08), on Python 3.14.7 with the same extras: 1038 passed and 18 skipped without `PARITY_REFERENCE_DIR` (85 s); 1056 passed with it set to the Qwen 3.5 4B files (87 s). On Python 3.10.4: 1034 passed and 22 skipped without it. tests/test_properties.py with the explore profile: 441 passed. 1014 tests at 0.5.0 (2026-12-06), on Python 3.14.7 with the same extras: 1014 passed with `PARITY_REFERENCE_DIR` set (86 s); 996 passed and 18 skipped without it (84 s). tests/test_properties.py with the explore profile: 441 passed (49 s). On Python 3.10.4: 1010 passed and 4 skipped with the tokenizer files, 992 passed and 22 skipped without. On the Homebrew Python 3.14.10: 1014 passed. In CI (Linux and macOS, Python 3.10 and 3.14) 0.5.0 gave 996 passed and 18 skipped on each of the four jobs. 1009 tests at 0.4.0 (2026-12-06), on Python 3.14.7 with the `reference`, `mistral` and `harmony` extras: 1009 passed with `PARITY_REFERENCE_DIR` set to the Qwen 3.5 4B tokenizer files (87 s); 991 passed and 18 skipped without it (85 s). tests/test_properties.py with the explore profile: 441 passed (75 s). On Python 3.10.4: 1005 passed and 4 skipped with the tokenizer files, 987 passed and 22 skipped without. CI had not run 0.4.0 when this row was written. 949 tests at 0.3.0, on Python 3.14.7 with the `reference`, `mistral` and `harmony` extras: 949 passed with `PARITY_REFERENCE_DIR` set to the Qwen 3.5 tokenizer files (57 s); 931 passed and 18 skipped without it (51 s). tests/test_properties.py with the explore profile: 441 passed (62.1 s). On Python 3.10.4: 945 passed and 4 skipped with the tokenizer files, 927 passed and 22 skipped without. In CI (Linux and macOS, Python 3.10 and 3.14) 0.3.0 gave 931 passed and 18 skipped on each of the four jobs. At 0.2.0: 812 tests; 794 passed and 18 skipped without tokenizer files on 3.14.7; on 3.10.4, 808 passed and 4 skipped with the tokenizer files, 790 passed and 22 skipped without (the 4 need the limit on the length of a number that Python added in 3.10.7); CI ran 0.2.0 green on its four jobs (Linux and macOS, Python 3.10 and 3.14); the counts in the CI logs were not read. At 0.1.0 the suite had 594 tests: 576 passed and 18 skipped on Python 3.10.21 and 3.14.7, with the same counts in CI on Linux and macOS. The runs with tokenizer files and the explore profile were on macOS only | `uv run --extra reference --extra mistral --extra harmony pytest -q`; for the explore profile `HYPOTHESIS_PROFILE=explore uv run --extra reference --extra mistral --extra harmony pytest -q tests/test_properties.py` | printed |
| Repeat runs for `compare`, normal | 12 runs, each on a freshly started server, 260 requests each, 5330 s in total (375 to 538 s per run). 2 of 132 ordered comparisons alarm, both on `call.made`. Run 0 as baseline: 0 of 11; as target: 0 of 11. Section 6, "Measured false-alarm behaviour" | `uv run python tools/aa_rate.py --server-cmd "llama-server -m path/to/Qwen3.5-4B-Q4_K_M.gguf --port 8081 --jinja -c 16384 -np 4" --base-url http://127.0.0.1:8081/v1 --model qwen --runs 12 --samples 10 --temperature 0.7 --concurrency 4 --out DIR` | docs/evidence/week9/aa-llamacpp-qwen3.5-4b |
| Repeat runs for `compare`, answers cut | 12 runs as above with every `max_tokens` set to 180, 3534 s in total (243 to 347 s per run). 4 of 132 ordered comparisons alarm, all on `text.answer` and all with run 0 as target. Run 0 as baseline: 0 of 11; as target: 4 of 11 | the same with `--max-tokens 180` | docs/evidence/week9/aa-llamacpp-qwen3.5-4b-max-tokens-180 |
| A known change (a request setting, not a server change) seen by `compare` | Normal runs as baseline against cut runs as target, 132 pairs with different seed bases: all 132 alarm on `call.made`, `call.valid` and `text.answer`; largest p 7e-6 | a script, in docs/evidence/week9/README.md | docs/evidence/week9 |
| The watch's time to detect | Not measurable | none | WATCH.md |
| Week 10: harmony against the gpt-oss chat template, no server | 7 of 14 fixtures (13 core, 1 edge) give the same text, 7 differ, 0 reference errors | `uv run --extra reference --extra harmony python tools/harmony_vs_template.py path/to/gpt-oss-tokenizer-files OUT.json` | docs/evidence/week10/harmony-vs-hf-template.json |
| Week 10: gpt-oss prompt parity on llama.cpp, `--reference harmony` | 7 of 13 pass, 6 fail; `parity.tokens` ran and passed on the 7; one `parity.date_adopted` line, `skipped` | `uv run --extra harmony parity check --base-url http://127.0.0.1:8081/v1 --model gpt-oss-20b --reference harmony --prompt-only` | docs/evidence/week10/llamacpp-harmony-prompt-only |
| Week 10: the same, `--reference` the chat template | 12 of 13 pass, `parity.tokens` passed on the 12; `tool-result-parts` fails | `uv run --extra reference parity check ... --reference path/to/gpt-oss-tokenizer-files --prompt-only` | docs/evidence/week10/llamacpp-hf-template-prompt-only |
| Week 10: gpt-oss full run, `--reference harmony` | Exit code 1. 24 `ok`; `tool-named` fails `tool.wrong_name` in both modes (10 of 10 again in 5 repeat runs of that fixture, not saved); prompt parity as above. No markup, empty content or stream verdict. 43.2 s wall time on a second run (not saved) | `uv run --extra harmony parity check --base-url http://127.0.0.1:8081/v1 --model gpt-oss-20b --reference harmony` | docs/evidence/week10/llamacpp-harmony |
| Week 10: planted template fault, gpt-oss | A newline after the final `<\|start\|>assistant`: `parity.prompt` fails on 13 of 13, including the 7 that pass with the stock template | as above, against port 8082 with `--chat-template-file` | docs/evidence/week10/planted-template |
| Week 10: `usage.prompt_tokens` against `/tokenize` of the `/apply-template` prompt | Equal on 3 of 3 fixtures (81, 148, 191 tokens), with `add_special` false and true | by hand, docs/week10-findings.md section 5 | none |
| Week 10: `tool-named` with each `tool_choice`, gpt-oss and Qwen 3.5 4B | 6 choices, seeds 0, 1 and 2, temperature 0, non-streamed. gpt-oss: named `get_time` called `get_weather` on 3 of 3 seeds, as `required` did; text for absent, `auto` and `none`. Qwen 3.5 4B: `get_weather` and `get_time` for `required` and both named choices. On both, `/apply-template` gives one prompt for `auto`, `required` and named | `uv run python docs/evidence/week10/tool-choice/tool_choice.py http://127.0.0.1:8081` | docs/evidence/week10/tool-choice |
| Week 10: zoo fault `harmony-in-content` | `parity check` exits 1, `tool.markup_in_content` on 7 fixtures in both modes | `uv run parity zoo --transcripts zoo/transcripts/clean --fault harmony-in-content`, then `uv run parity check --base-url http://127.0.0.1:8089/v1 --model zoo` | none |
| 0.5.0: zoo demo from the built wheel, empty folder | Exit code 1 and `stream.S009` | `uvx --from WHEEL parity zoo --fault merged-calls`, then `uvx --from WHEEL parity check --base-url http://127.0.0.1:8089/v1 --model zoo` | none |
| 0.5.0: the `prompt` set on llama.cpp b13024 (official release, macOS), Qwen 3.5 4B | 14 pass, 2 fail, exit code 1: `unicode-system` in `parity.tokens` only (text equal), `tool-without-parameters-key` in `parity.prompt`. The same without `--reference-options` | `uv run --extra reference parity check --base-url http://127.0.0.1:8081/v1 --model qwen3.5-4b --fixtures prompt --reference path/to/tokenizer-files --reference-options '{"enable_thinking": false}' --prompt-only` | docs/evidence/week12/llamacpp-b13024-qwen3.5-4b |
| 0.5.0: the same with Qwen 3.5 0.8B and its own tokenizer files | 14 pass, the same 2 fail | the same | docs/evidence/week12/llamacpp-b13024-qwen3.5-0.8b |

The planted fault: line 148 of the Qwen 3.5 chat template, which writes the
generation prompt, loses one newline.

```bash
sed '148s/assistant\\n/assistant/' path/to/tokenizer-files/chat_template.jinja > planted.jinja
llama-server -m Qwen3.5-4B-Q4_K_M.gguf --port 8082 --jinja -c 8192 --chat-template-file planted.jinja
uv run --extra reference parity check --base-url http://127.0.0.1:8082/v1 --model qwen --reference path/to/tokenizer-files --prompt-only --out docs/evidence/week8/planted-template
```

Two things about this result. The planted newline fault was caught by the text
comparison on 13 of 13 fixtures. The token-id step did not run, because text is
compared first and the token ids are compared only after a text `pass`
(parity.py, `check`). So the roadmap's wording "caught by token parity" is met
only at the text level. That the token-id step can catch what the text step
cannot see is shown in docs/week7-findings.md, section 5: on llama.cpp 1.1.0
with Mistral 7B Instruct v0.3 and Mistral's template, the server's prompt text
equalled the text transformers builds on all 11 conversations, apart from the
leading `<s>`, yet its token ids equalled mistral-common's on 0 of 11 (1 to 6
extra tokens). The token ids there were compared with the mistral-common
reference, which has no text step. And the explanation line starts with
"generation prompt missing" although the generation prompt is there and lacks
one newline. explain.py says "missing" whenever the reference ends with the generation
prompt, the server's prompt does not, and the server's prompt contains it fewer
times than the reference. The same line then
quotes both endings, which is correct.

Zoo detection per class. The class of each fault is the dictionary it sits in
(src/endpoint_parity/zoo.py: `SPEC_FAULTS`, `COMPAT_FAULTS`, `LEGAL`, and the seven
others in `FAULTS`). The counts are the sums of the printed table's rows for the
faults of that class.

| Class | Faults | What the checker must do | Cases changed | Right reactions |
|---|---|---|---|---|
| Spec violation | 9 | add `stream.Sxxx` as `fail` | 442 | 442 |
| Client-compat shape | 10 | add `stream.Cxxx` as `warn` and no new `fail` | 271 | 271 |
| Legal variation | 6 | change no verdict | 340 | 340 |
| Other response faults | 7 | add the named check (6 as `fail`, `wrong-finish-reason` as `warn`) | 140 | 140 |
| Total | 32 | | 1193 | 1193 |

A fault that leaves a transcript's events unchanged is not counted for it, and
`wrong-finish-reason` is not counted where `tool_choice` names a function
(tools/zoo_matrix.py). The matrix runs the checks without a reference, so it does
not test prompt parity or triage.

The A/A runs: 10 were done, where the roadmap asked for 20. They used one server
(llama.cpp) and one model, at temperature 0. Ollama was not measured this week,
and the week-3 observation in section 6 is the reason not to generalise. The
plan's target of "at most one rate alarm in 20" is about the rate test of
section 6, whose repeat runs are reported there under "Measured false-alarm
behaviour"; these runs count spec failures and compat warnings only.

The watch's time to detect cannot be measured. tools/watch.py is run by hand
and nothing schedules it. All six rows of WATCH.md were checked on 2026-12-02
between 23:53 and 23:54 as a backfill: five old releases and 0.40.19, the current one at the time. The gaps between the
"Published" and "Checked" columns (6 to 278 days) are not detection latency.

## 8. Alternatives rejected

Only decisions with a real alternative are listed.

| Chosen | Rejected | Why | Where |
|---|---|---|---|
| A hand-written event-stream reader | The OpenAI SDK | The SDK hides the chunks, and the bugs this tool looks for live in single chunks | src/endpoint_parity/sse.py |
| Two severities: spec rules fail, compat rules warn | One strict profile that fails everything a client mishandles | A strict profile would blame servers that follow the API description | sse.py; docs/week6-findings.md |
| C005 (no `type`) and C007 (no id) stay warnings | Spec failures | The chunk description requires neither field. The streamed call does lack a field the non-streamed description requires. The rebuilt call fills in `type` itself; a missing id stays empty | docs/week6-findings.md, section 7 |
| `null` read as "not sent" for every field | `null` as a wrong type (S010) where the description does not allow it | Kept "by decision" after review; no further reason is written | sse.py; docs/week6-findings.md, sections 7 and 8 |
| Top-level `id`, `created`, `model` not enforced | Enforcing them, as the description requires | No client examined needed them | docs/week6-findings.md, section 6 |
| `inconclusive` as an outcome of its own | Reporting model-dependent findings as `fail` | A model can decline a tool, break a schema or think until `max_tokens`; that is not evidence of a server bug | src/endpoint_parity/checks.py |
| Prompt text first, token ids second, and the report says which ran | Token ids only | Ollama has no token route. A text difference can be explained in words. Token ids then catch a tokenizer that splits the same text differently | parity.py; docs/week7-findings.md, section 5 |
| Key order of JSON objects is `warn` | `fail` | The JSON is equivalent, and nothing measured shows the order changes the model's answer | parity.py; docs/week2-findings.md |
| Sort only objects written as `json.dumps` writes them | Sort every JSON object before comparing | Sorting must not hide a change of escaping, spacing or number spelling | parity.py, `sort_json_objects` |
| Ollama prompt parity through `_debug_render_only` | No prompt parity on Ollama (the plan assumed no render route) | The field returns the prompt without generating. Risk accepted: it is undocumented and can disappear | parity.py; docs/week2-findings.md |
| `usage.prompt_tokens` not used as a check | A token-count proxy for servers with no render route | On 8 prompts that differed only in JSON key order, 6 had the same count; an equal count proves nothing. It was not measured on other kinds of difference | docs/week2-findings.md, section 6 |
| `triage.content` first, replay second | Replay as the main method (the plan) | Raw and chat runs at temperature 0 are often not the same generation; reading the answer's own text needs no second request | triage.py; docs/week3-findings.md, sections 1 and 2 |
| Replay counts only with word-for-word identical reasoning, else `skipped` | Accepting any raw run | Two generations that agree with each other do not prove a third took the same path | triage.py, `judge_replay` |
| Ollama's raw route is `/api/generate` with `raw: true` | `/v1/completions` | `/v1/completions` is not raw: it counted 318 prompt tokens for a 309-token prompt and returned empty text | triage.py; docs/week3-findings.md |
| Some failures are not triaged (ignored forced `tool_choice`, wrong offered tool, cut-off answer) | Triaging every missing call | Forcing is the server's job; no parser renames a call; a cut-off answer is unfinished, not lost | docs/week3-findings.md, section 2 |
| A conversation ending in an assistant tool call lives in `src/endpoint_parity/fixtures/edge` (tool-call-last.yaml) | Keeping it in the core set | The template, transformers, llama.cpp and Ollama each do something different; no answer is agreed | docs/week4-findings.md |
| Old Ollama releases render with a 115 KB random-weight stand-in model | Real Qwen 3.5 weights | Old releases cannot load today's files and the registry refuses to serve them; the renderer is chosen by configuration, not weights | tools/watch.py; docs/week4-findings.md |
| The "end of one call leaks into the next" pattern (`tail-leaked`) fails through `tool.arguments_invalid_json` | A stream spec rule, as the roadmap asked | Every delta is well formed; only the content is wrong | docs/week7-findings.md, section 3 |
| Broken arguments are `inconclusive` only if truncated, only for the call being written last, and only if the text is the start of valid JSON | Every broken argument under `finish_reason: length` is `inconclusive` | Two values in a row or text that starts wrong would not be repaired by more tokens; the old rule could excuse the wrong call | checks.py, `cut_off`; docs/week7-findings.md |
| A chunk or body Python cannot read is a failure | `inconclusive`, as for arguments | Nothing in it can be checked; for arguments the rest of the answer still can | checks.py, `_parse_nonstream`; docs/week7-findings.md, section 8 |
| `NaN` and `Infinity` are not JSON | Python's lenient parser | `JSON.parse` in a client rejects them | sse.py, `strict_json` |
| mistral-common reference: token ids only; a bare `tokenizer.model` refused | Accepting that file | The library would read it as v1; mistral-common has no prompt text | reference.py, `MistralReference` |
| 429 and 5xx retried and reported `skipped`; a 500 that survives the retries is `fail` | Counting overload as a conformance failure | Overload is the network's fault; a persistent 500 is the server's answer | src/endpoint_parity/runner.py, `_send` |
| A request that timed out is not retried, so `--timeout` bounds the wait for it (since 0.6.0; before, a timeout was retried up to 3 times) | Retrying a timeout like a 5xx | `--timeout` said "seconds per request", but a hung server cost three timeouts and two waits per request (about 6 minutes each at the default 120 s). Whether a retry after a timeout ever gets an answer was not measured | src/endpoint_parity/runner.py, `_send` |
| A stream cut after its first bytes is judged on what arrived (since 0.6.0; before, it was `skipped` as a transport error) | Skipping it | The server answered and then broke the stream; a server that cuts every stream would otherwise pass. A cut before the first byte is still a transport error | src/endpoint_parity/runner.py, `_once` |
| A mock server that replays saved answers and injects faults | Live servers in the tests | It tests the checker itself, runs without a model, and simulates load bugs a laptop cannot produce | src/endpoint_parity/zoo.py; tools/zoo_matrix.py |
| The diff explainer bounds its work (250,000 element pairs) | An exact diff always | An exact diff took minutes on repetitive tool definitions; the bound is meant to keep one comparison under about a second (an estimate, not measured) | src/endpoint_parity/explain.py; INCIDENTS.md |
| An exact stratified test per class, strata fixture x mode | A pooled Fisher exact test per class (the roadmap) | Samples of one fixture share a pass rate. Pooling over fixtures with different rates makes the test conservative and costs power, and in `call.valid`, where the counted totals differ between the sides, it mixes strata in different shares. Conditioning on each stratum's margins removes both | src/endpoint_parity/stats.py, `stratified`; section 6 |
| The stratified test | A sign test on clusters, one sign per fixture | The call classes are fed by 7 fixtures. A one-sided sign test on 7 reaches p = 1/128, about 0.008, only when all 7 fixtures drop and none ties; in every other case it cannot alarm at 0.01. It also ignores how large each drop is | section 6 |
| One-sided: only a target that passes less often alarms | Two-sided | A regression is a drop. A two-sided test at the same threshold spends half of it on improvements and sees less of a drop | stats.py, `stratified` |
| Distinct seeds on the two sides; overlapping seed ranges cannot be compared | The same seeds on both sides | The same seeds make the two sides near copies, so a quiet result would prove nothing | stats.py, `reasons_not_comparable` |
| A timeout or network error fails `answered`; only overload (429 or a 5xx other than 500 after the retries) is not counted | Counting timeouts as not counted | A client sees a timeout as no answer. Not counting it would drop the sample from every class, so a server that hangs more often would look no worse. Overload above 5 percent of a class stops the comparison instead | runner.py, `_sample`; stats.py, `OVERLOAD_LIMIT` |

## 9. Plan versus repository

The plan is the 12-step roadmap; its steps are called weeks. This table covers weeks 1 to 12 and most of the
list of what the repository must contain.

| Planned | In the repository on 2026-12-06 |
|---|---|
| Week 1: fixture format, runner, 10 fixtures against llama.cpp, zoo skeleton | Done: 13 core fixtures, runner, zoo |
| Fixtures: about 60 (fallback 40) | 33 files: 13 core, 1 edge, 3 Mistral, 16 prompt (the prompt-only set of 0.5.0). Still below the fallback |
| Runner with a token budget | No token budget. Concurrency limit and retries exist |
| Results in SQLite, data model with `minefield_trap_id` | Not built. Output is report.md and run.json. No trap ids are emitted |
| Week 2: string and token parity for llama.cpp against transformers | Done |
| Week 2: does vLLM's render route run without weights | Answered from vLLM's source: yes. Not run. No vLLM support in the tool |
| Week 2: does `prompt_tokens` track the reference count | Answered: too loose to be a check. Not built in |
| Week 3: replay triage on Ollama using raw mode | Built, then made the second kind of evidence. Replay has never met a real fault. On Ollama the reasoning matched on 3 of 10 fixtures (docs/week3-findings.md), so replay would mostly be `skipped` there |
| Week 3: Qwen 3.5 27B running locally | Not done. Qwen 3.5 4B was used everywhere |
| Models: Qwen 3.5 27B, gpt-oss-20b, a Gemma 4 build | gpt-oss-20b done on llama.cpp only, one GGUF file, one build, one day (docs/week10-findings.md). Qwen 3.5 27B and Gemma 4: not done. Also used: Qwen 3.5 4B, one Mistral 7B Instruct v0.3 GGUF file, and a random-weight stand-in for old Ollama releases |
| Week 4 and acceptance test 1: Ollama #14493 reproduced or refuted on 27B, on the issue's release and the current one | Done on 4B and on the stand-in, releases 0.17.4, 0.17.5, 0.17.6, 0.17.7 and 0.40.19. The penalties claim was tested only on 0.40.19's runners, not the runner the issue blames |
| Week 4: diff explainer | Done |
| Week 5: first public result, with an upstream comment or issue if new | docs/week5-writeup.md is a draft in this repository; it was not posted anywhere else. No upstream comment or issue was posted |
| Week 5: upstream watch running (a scheduled workflow for llama.cpp and Ollama) | tools/watch.py exists and is run by hand. macOS only, Ollama only, prompt parity only. 6 rows, all checked on 2026-12-02 as a backfill. Nothing is scheduled |
| Week 6: stream state machine with two severities | Done: 9 spec rules, 10 compat rules, 19 client sources |
| Week 7: property tests, zoo injections, mistral-common adapter | Done: 14 properties, 31 faults (32 since week 10), `--reference mistral:...` |
| Week 8: DESIGN.md with measured numbers | This file |
| Week 8: limitations | [LIMITATIONS.md](LIMITATIONS.md) |
| Week 8: v0.1.0 release | The first release was 0.1.0. The current version is 0.7.0. A wheel builds, and the repository is public with a `v0.1.0` tag. Not on PyPI. Since 0.5.0 the wheel holds the clean zoo answers (13 files), not the four recorded server sets, so the zoo demo runs from the wheel without a clone. Checked from a locally built wheel, from the wheel of the v0.5.0 release and with `uvx --from git+https://github.com/tomaionescu/endpoint-parity@v0.5.0` on 2026-12-06; the `uvx` form again on 2026-12-08 (exit code 1 and `stream.S009`) |
| Acceptance: zero spec-violation alarms in 5 A/A runs | Met on llama.cpp with Qwen 3.5 4B: 0 in 10. Not run on Ollama |
| Acceptance 2: a planted template fault caught by token parity on llama.cpp with real weights | The planted newline fault was caught on 13 of 13 fixtures by the text comparison. The token-id step did not run, because text is compared first, so "caught by token parity" is met only at the text level (section 7). Since 0.5.0 there is one real difference found only by the token-id step: on llama.cpp b13024 the `prompt` fixture `unicode-system` has equal text and different token ids, because llama.cpp does not apply the model's NFC normalizer ([docs/prompt-set-findings.md](docs/prompt-set-findings.md), L1). That is not a planted fault, so the planted fault is still caught at text level only |
| Acceptance 3: zoo streaming faults all caught, legal streams warn only | Done: 906 of 906 at 0.2.0, 1193 of 1193 at 0.3.0 |
| Triage measured on the zoo: share of injected serving bugs called "serving" | Not measured. The zoo matrix runs without a reference |
| Measured: A/A alarm counts over 20 runs | For `parity check`: 10 runs, one server, one model, 0 alarms. For the rate test: 12 runs in each of two arms, one server, one model. With run 0 as the fixed baseline, 0 of 11 comparisons alarm in both arms; over every ordered pair, 2 and 4 of 132 (section 6, "Measured false-alarm behaviour") |
| Measured: zoo detection per bug class, requests and wall time, chunk throughput | Done (section 7) |
| Measured: the watch's time to detect | Not measurable (section 7) |
| User can copy a workflow YAML example | Done as a GitHub Action (`action.yml`), with the usage in README.md. A self-test workflow runs it against the bug zoo; that workflow ran green on GitHub on [pull request 1](https://github.com/tomaionescu/endpoint-parity/pull/1), where the Action posted its comment. Never run with a real model server, from a fork or from another repository |
| Tests: unit tests for oracles, property tests, the zoo as an integration suite | Present: tests/test_parity.py, tests/test_properties.py; the zoo table is compared with docs/week7-findings.md by a test |
| Tests: acceptance tests pinned by version and template hash | Partly. Recorded answers from pinned server versions are replayed by the tests. Tests with real tokenizer files skip without `PARITY_REFERENCE_DIR`. No template hash is pinned |
| CI on Linux and macOS | .github/workflows/ci.yml exists (Linux and macOS, Python 3.10 and 3.14). It runs the test suite on each push, without tokenizer files. Its first run failed on Python 3.14.4, where two tests assumed a parser limit that version does not have (INCIDENTS.md). `.github/workflows/real-server.yml` runs prompt parity and a planted bisection against a llama.cpp release build with Qwen 3.5 0.8B on Linux. It ran green on GitHub on 2026-12-06 (Linux, Python 3.14): 13 of 13 prompts equal with thinking off and with thinking on, 13 of 13 different without an option, and the planted release named in 3 of 3 trials with 6 of 16 releases run each |
| README section on how this differs from Minefield, with the trap ids the tool emits | The section exists. No trap ids |
| KNOWN-BUGS.md, WATCH.md, INCIDENTS.md | Present |
| vLLM, GLM-5.1, Kimi, gpt-oss with harmony, Gemma | gpt-oss with harmony: done on llama.cpp (`--reference harmony`); not run on Ollama or vLLM. vLLM, GLM-5.1, Kimi, Gemma: not done |
| Statistics layer and `compare` (weeks 9 and 10) | Built in week 9: `parity sample`, `parity compare`, an exact stratified test per check class at 0.05 / 5, a simulation of false alarms and power (tools/rate_sim.py) and a repeat-run protocol on a freshly started server (tools/aa_rate.py), measured on llama.cpp with Qwen 3.5 4B (section 6). The plan's 40 fixtures x 5 paraphrases became 13 fixtures x seeds: no paraphrases were written, and each request gets its own seed at a temperature above 0. The plan's pooled Fisher test was replaced by the stratified test (section 6) |
| Week 10 work outside the plan | The Action's self-test workflow; the zoo fault `harmony-in-content`; recorded gpt-oss answers |
| Week 11: bisection across llama.cpp and Ollama releases | Done: `parity bisect` (section 10). Run on 139 official llama.cpp releases (a named `tool_choice` with Qwen 3.5 4B fixed from b12999, the release of upstream PR 33701; with gpt-oss-20b both ends fail) and on 87 official Ollama releases (two fixes located, at 0.17.6 and 0.20.0). The real bisections ran on macOS only; on Linux a workflow bisects a planted regression on a llama.cpp release build (3 of 3 trials right on 2026-12-06) |
| Bisection: a planted regression found, with steps, requests and the right release over 10 trials | Done: 10 of 10 trials named the planted release, 8 of 64 releases run per trial, 138 to 190 requests per trial (section 10) |
| Bisection: releases that cannot be run | Stepped over to the nearest runnable release; a release that did not run a key's check is stepped over for that key. A change next to them is bracketed and exits 1. Tested against the bug zoo only; no real release failed to start in the three real bisections of week 11 or the two of 0.5.0 |
| Bisection: checks on generated text | Only with `--on`; no repeats per release (`--repeat` not built). The one real case was checked against the upstream commit |
| Week 11 work outside the plan | `src/endpoint_parity/server.py` (moved out of tools/aa_rate.py); `tools/release.py`, `tools/planted.py`, `tools/bisect_trials.py`; the stricter `tool.wrong_name`; two workflows, `.github/workflows/real-server.yml` (ran green on 2026-12-06) and `.github/workflows/release.yml` (runs on a version tag) |
| Week 12: Show HN, written review, decision | Review and decision: [docs/week12-review.md](docs/week12-review.md). None of the plan's three conditions for a paid version is met, so the project stays open source at about 2 hours a week. Show HN: not posted when this was written |
| Work after the plan (0.5.0) | `parity zoo` without `--transcripts`, with the clean answers in the wheel; `--fixtures NAME` for the sets that come with the tool; the `prompt` set of 16 prompt-only fixtures, run on llama.cpp b13024 (Qwen 3.5 4B and 0.8B) and bisected over 139 llama.cpp and 87 Ollama releases ([docs/prompt-set-findings.md](docs/prompt-set-findings.md)); a CI job `wheel` and a `prompt` step and manual trigger in `.github/workflows/real-server.yml` (both ran green on GitHub on 2026-12-06; the manual trigger has not been used); CONTRIBUTING.md and SECURITY.md |
| Still not done after week 12 | Qwen 3.5 27B and Gemma 4; vLLM and SGLang; gpt-oss on Ollama; about 60 fixtures (33 files now); results in SQLite and trap ids; a scheduled watch; triage of a gpt-oss call left as text; a PyPI release; repeats, parallel probes and resume for `parity bisect` |

## 10. Bisection across releases

`parity bisect` (src/endpoint_parity/bisect.py, `bisect_cmd` in cli.py) finds the
release at which a check starts or stops failing. The releases come from a file,
oldest first, one per line (`#` starts a comment, also after a name). The server command holds
`{release}`; it is split into arguments without a shell and `{release}` is
replaced in each argument. Every release that is needed gets a fresh server
(src/endpoint_parity/server.py, `running`), the fixtures run as in `parity check`,
and the server and everything it started are stopped. SIGTERM, SIGHUP, Ctrl-C and SIGQUIT (`Ctrl-\`) stop the server and
exit (`server.signals`); a signal the process was started to ignore (nohup, a background job) stays ignored.

### The decision rule

1. Run the first and the last release. If either cannot be run, exit 2: both ends are needed.
2. Take every counted failing key (fixture, mode, check) that only one end has. Only the last fails it:
   `appears`. Only the first fails it: `disappears`, a fix.
   A key that fails at one end and was not run at the other is not located: it goes to `unchecked` in
   `bisect.json` and to a "Not located:" line in `bisect.md`.
3. For each key, binary search over the releases between (`search`). A release is "like the last" when the
   key's failing state equals the last release's. A release that did not run the key's check says nothing about
   it and is stepped over for that key (`state`). Each release is run once and cached, however many keys need it.
4. Group the keys into one row per (last release before, first release after, direction) (`locate`).

The rule assumes that each key changes once between the two ends. A key that flips more than once gets one
of its flips named; `bisect.md` says so under the table. A key that fails at both ends, or at neither, is not
looked for, even if it changes in between.

### What is counted, and why

By default: checks that start with `parity.`, and the 9 stream spec rules (`stream.S001` to `S004`,
`S007` to `S011`; `stats.FAILS["stream.spec"]`). Prompt parity generates no text, and a spec rule is about
how the server streams, so both should give the same verdict on the same build each time. Of the spec rules, `S004`, `S009` and part of
`S010` can only fire on a streamed tool call, so they are as repeatable as the model's decision to call a tool. Checks on what the
model wrote (`tool.*`, `content.*`) are counted only with `--on PREFIX` (repeatable; it replaces the default).
Each build gets `temperature: 0` and `seed: 0`, but two builds can write different text for reasons that have
nothing to do with the check, so such a bisection is only as repeatable as the model.

### Releases that cannot be run

A release is "not run" when its server command exits, is not found, or does not answer within 900 s
(`server.STARTUP`), or when no request got an answer that could be checked (every verdict `skipped`, or
every answered one `http.rejected`; `usable`). The search then tries the nearest release on either side of
the middle that can be run. If none between two releases can be run, the row brackets them and `bisect.md`
says how many between could not be run. A server that already answers at the URL before the command starts
is an error (exit 2), not a release that could not be run: its verdicts would be someone else's.

A release that was run can still not have run one key's check. A check counts as run on a release only if there
is a verdict for it: for `parity.` checks a verdict of that exact check that is not `skipped` (the token
comparison runs only after the text passed); for other checks, the fixture's request in that mode got an answer,
with no `transport`, `http.rejected`, `response.shape`, `stream.error_event` or `skipped` verdict (`state`).
Such a release is stepped over for that key, as one that does not start, and can leave the row bracketed.
Before the week-11 review a check that was not run read as one that passes, so a build that rejected one fixture
could be named as the release that fixed it (INCIDENTS.md). A `tool.` check still does not fail when the model
made no call; that is the repeatability of the model, above.

### Exit codes

| Code | When (cli.py, `bisect_cmd`) |
|---|---|
| 2 | Bad arguments; no `{release}` in the server command; the releases file is missing, names fewer than two releases or one twice; `--prompt-only` without `--reference`; `--out` already holds a bisection (`bisect.json` or `probes/`); something already answers at the URL; an end could not be run; nothing to locate (both ends fail the same counted checks) |
| 1 | A change could only be bracketed: the releases between could not be run or did not run its check |
| 0 | Every change lies between two neighbouring releases |

### Output

`--out` gets `bisect.md`, `bisect.json` (tool version, base URL without user name and password, model,
releases, counted checks, changes, `unchecked` (the keys that could not be located), one probe per release run with its failing keys, requests and seconds,
and the totals), and per release `probes/NNN-RELEASE.json` (the verdicts) and `probes/NNN-RELEASE.log` (the
server's output). Requests are counted by an httpx hook (`runner.run(on_request=...)`): every request the
checker sends, retries and render and tokenize calls included, not the readiness polls.

### Alternatives rejected

| Chosen | Rejected | Why | Where |
|---|---|---|---|
| The tool runs the search and judges each release by the counted checks | A git-bisect style loop where the user marks each release good or bad | A person marking releases makes the number of steps and the verdicts hard to repeat; the checks already give a verdict per release | bisect.py |
| Official release builds, downloaded and checked against GitHub's digest | Bisecting commits by building from source | A build from source needs a toolchain and a build per step; an official build needs neither (the time saved was not measured). Release granularity was enough in the one case checked: the llama.cpp release b12999 is the fix commit itself. A change between two releases can only be bracketed | tools/release.py |
| One run per release, and checks on generated text only with `--on` | A bisection for noisy checks that repeats each release and decides by rate | Not built. The default checks generate no text. A noisy check would need `parity sample` per release and a rule for a release that is neither clearly good nor bad | LIMITATIONS.md, "Bisection" |

### Measured

Measured on 2026-12-06 on one Mac with Apple Silicon, Python 3.14.7, first with the week-11 code before the review
and again with the fixed code. The results were the same; the timings below and the evidence are from the second
run, in which the release builds were already in the cache. Evidence and the full commands are in
[docs/evidence/week11/README.md](docs/evidence/week11/README.md); the findings in
[docs/week11-findings.md](docs/week11-findings.md).

| What | Result | Command | Evidence |
|---|---|---|---|
| Planted regression, 10 trials | Homebrew llama.cpp 1.1.0 build b12774, Qwen 3.5 4B; the bad server uses the template without the newline after the final `<\|im_start\|>assistant`. 64 made-up releases, first bad drawn with seed 0. 10 of 10 trials named the planted release. 8 of 64 releases run per trial (2 ends and 6). 138 to 190 requests per trial (27 for a good release, 14 for a bad one, whose text differs so the token step does not run), 1653 in total. 9.2 to 11.5 s per trial, 95.4 s in total, model file already in the page cache | `uv run --extra reference python tools/bisect_trials.py --good "..." --bad "..." --base-url http://127.0.0.1:8081/v1 --model qwen3.5-4b --out DIR -- --reference path/to/qwen-tokenizer-files --prompt-only` | docs/evidence/week11/planted |
| llama.cpp, named `tool_choice`, Qwen 3.5 4B | 139 releases b12774 to b13024. 9 run, 18 requests, 121.6 s (the first run, with 7 downloads: 146.9 s). `tool-named` `tool.wrong_name`, both modes, disappears between b12997 and b12999. Upstream PR 33701 was merged as commit `66f43d51f`; GitHub's compare API says b12999 is that commit and b12997 is 2 commits behind it (the other is a UI change, #32929). There is no b12998 | `uv run parity bisect --releases docs/evidence/week11/llamacpp-releases.txt --server-cmd "python tools/release.py llamacpp {release} --cache path/to/cache -- -m path/to/Qwen3.5-4B-Q4_K_M.gguf --alias qwen3.5-4b --port 8081 --jinja -c 16384 -np 2" --base-url http://127.0.0.1:8081/v1 --model qwen3.5-4b --only tool-named --on tool. --out OUT` | docs/evidence/week11/llamacpp-tool-named |
| llama.cpp, the same with gpt-oss-20b (MXFP4) | Both ends fail `tool.wrong_name` in both modes (got `['get_weather']`): nothing to locate, exit code 2. 2 releases run, 4 requests, 10.7 s. The week-10 fault is still there on b13024 | the same with `-m path/to/gpt-oss-20b-MXFP4.gguf --alias gpt-oss-20b -np 1` and `--model gpt-oss-20b` | docs/evidence/week11/llamacpp-gpt-oss-tool-named |
| Ollama, prompt parity of the Qwen 3.5 renderer | 87 releases v0.17.4 to v0.40.21, the random-weight stand-in with `RENDERER qwen3.5`. 11 run, 165 requests, 14.7 s with the releases cached (the first run, with downloads: 117.0 s). Counted failures: 11 at v0.17.4 and v0.17.5, 3 from v0.17.6 to v0.19.0, 2 from v0.20.0 on. Two rows: 8 fixtures' `parity.prompt` disappears between v0.17.5 and v0.17.6 (issue 14493, found by hand in week 4); `tool-nested-args` `parity.prompt` disappears between v0.19.0 and v0.20.0 | `uv run --extra reference parity bisect --releases docs/evidence/week11/ollama-releases.txt --server-cmd "python tools/release.py ollama {release} --cache path/to/cache --port 11500 --model standin --modelfile docs/evidence/week11/ollama-standin/Modelfile" --base-url http://127.0.0.1:11500/v1 --model standin --reference path/to/qwen-tokenizer-files --prompt-only --out OUT` | docs/evidence/week11/ollama-qwen |
| 0.5.0: llama.cpp, the `prompt` set, Qwen 3.5 4B | 139 releases b12774 to b13024. Both ends fail the same 2 checks: nothing to locate, exit code 2. 2 releases run, 64 requests, 3.5 s | the llama.cpp command above with `--fixtures prompt --reference path/to/qwen-tokenizer-files --prompt-only` in place of `--only tool-named --on tool.` | docs/evidence/week12/llamacpp-bisect |
| 0.5.0: Ollama, the `prompt` set, stand-in model | 87 releases v0.17.4 to v0.40.21. 14 run, 252 requests, 70.2 s (some releases downloaded during the run). Counted failures: 12 at v0.17.4 and v0.17.5, 4 from v0.17.6 to v0.40.16, 3 from v0.40.17 on. Two rows: 8 fixtures' `parity.prompt` disappears between v0.17.5 and v0.17.6; `tool-schema-keywords` `parity.prompt` disappears between v0.40.16 and v0.40.17. Of the 30 commits between those two tags only upstream PR 19686 touches `api/types.go`, and the v0.40.17 release notes describe the change | the Ollama command above with `--fixtures prompt` | docs/evidence/week12/ollama-bisect |
| The bug zoo behind tools/planted.py, 20 releases, `no-done` from r13 | 7 releases run, `stream.S002` on 13 streamed fixtures appears between r12 and r13, 182 requests in 3.9 s, exit code 0 | the example in README.md, "Find the release that changed a check" | none |

In none of the five real bisections (three of week 11, two of 0.5.0) did a release fail to start, and `unchecked` is empty in all five, so
stepping over a release that cannot be run or did not run a check is tested against the bug zoo only
(tests/test_bisect.py).
