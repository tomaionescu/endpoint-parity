# Week 10 findings: a harmony reference for gpt-oss

Measured on 2026-12-05 on one Mac with Apple Silicon.
Sections 1 to 4 used no model file and no server. Section 5 ran llama.cpp with gpt-oss-20b.
Section 6 says what this means.

## 1. What the library does (spike, before the adapter was written)

Library: `openai-harmony` 0.0.8 from PyPI, the `cp38-abi3` macOS arm64 wheel.
Python 3.14.7 and Python 3.10.4 give the same results below.

### Loading the vocabulary

- `load_harmony_encoding(HarmonyEncodingName.HARMONY_GPT_OSS)` downloads
  `https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken` on first use.
  The file is 3,613,922 bytes.
- Its sha256 is `446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d`.
  This is the value the library source expects (`src/tiktoken_ext/public_encodings.rs`).
- The library caches it in `$TIKTOKEN_RS_CACHE_DIR`, or else in `tiktoken-rs-cache/` under the
  system temporary directory (on macOS, `$TMPDIR`). The file name is the SHA-1 of the URL,
  `fb374d419588a4632f3f557e76b4b70aebbca790`.
- The first load took 1.9 s with the download. Later loads take 0.1 to 0.3 s.
- `TIKTOKEN_ENCODINGS_BASE=<dir>` with `<dir>/o200k_base.tiktoken` loads with no network.

### Without the network

| Case | Result | Time |
|---|---|---|
| Empty cache, download refused | `openai_harmony.HarmonyError` (a `RuntimeError`): "error downloading or loading vocab file: failed to download or load vocab file" | 0.06 s |
| `TIKTOKEN_ENCODINGS_BASE` set to an empty directory | `HarmonyError`: "invalid tiktoken vocab file: No such file or directory (os error 2)" | 0.05 s |
| A corrupt file in the cache, download refused | `HarmonyError`, same text as the first row. The library deleted the corrupt file. | 0.06 s |

The download was refused by a proxy, so it failed at once. A network that drops packets
without an answer was not tried; how long the library waits then is not known.

### Rendering

- `decode_utf8(render_conversation_for_completion(conversation, Role.ASSISTANT))` writes the
  special tokens as their text. For a system message with the defaults and one user message:

  ```
  <|start|>system<|message|>You are ChatGPT, a large language model trained by OpenAI.\nKnowledge cutoff: 2024-06\n\nReasoning: medium\n\n# Valid channels: analysis, commentary, final. Channel must be included for every message.<|end|><|start|>user<|message|>...<|end|><|start|>assistant
  ```

- `encode(text, allowed_special="all")` gives back exactly the rendered ids, on every
  conversation tried here and on every fixture (section 2). It does not when a message holds the
  text of a marker, such as a user who types `<|end|>`: harmony renders that as text, and encoding
  the text again turns it into the marker. So the token step uses the rendered ids (section 2).
- `with_conversation_start_date("2026-12-05")` adds the line `Current date: 2026-12-05` right
  after the knowledge cutoff line.
- A developer message with instructions is `# Instructions\n\n<text><|end|>`. There is no line
  break before `<|end|>`.
- With function tools the library adds `Calls to these tools must go to the commentary channel: 'functions'.`
  to the system message by itself.
- An assistant call renders as
  `<|start|>assistant to=functions.NAME<|channel|>commentary <|constrain|>json<|message|>ARGS<|call|>`
  when its content type is `<|constrain|>json`.
- A tool result with recipient `assistant` renders as
  `<|start|>functions.NAME to=assistant<|channel|>commentary<|message|>RESULT<|end|>`.
- An analysis message before a `final` message, in a conversation that goes on with a user
  message, is dropped (the default `auto_drop_analysis`).
- `special_tokens_set` has 1,091 entries. 1,082 of them are `<|reserved_N|>`; the other nine are
  `<|start|>`, `<|message|>`, `<|end|>`, `<|channel|>`, `<|constrain|>`, `<|call|>`, `<|return|>`,
  `<|startoftext|>` and `<|endoftext|>`.

The three strings written down before the adapter existed (plain chat, developer message, tool
history with reasoning) are what the library renders. No expected string had to change.

### Where the cookbook, the README and the library differ

- Before the adapter was written I expected `<|constrain|>json` to be in harmony's README and the
  cookbook. The harmony README at v0.0.8 has no tool call example and no `<|constrain|>`. The cookbook
  (`articles/openai-harmony.md`) shows the rendered form `<|constrain|>json`, without a space,
  in its example outputs. Its Python example, however, calls `.with_content_type("<|constrain|> json")`,
  with a space, which the library renders as `<|constrain|> json`. The adapter follows the
  rendered examples, which are also what the model writes: `<|constrain|>json`.
- The same Python example in the cookbook builds the tool result without a recipient. The
  library then renders `<|start|>functions.NAME<|channel|>commentary`, without `to=assistant`.
  The cookbook's rendered example has `to=assistant`. The adapter sets the recipient
  `assistant`, so it renders what the cookbook shows.
- The cookbook writes the recipient in the channel part of the header
  (`<|channel|>commentary to=functions.NAME`). The library writes it in the role part
  (`assistant to=functions.NAME<|channel|>commentary`). The cookbook says both places are
  possible. The adapter keeps the library's choice.

## 2. The adapter

`--reference harmony` uses `HarmonyReference` (`src/endpoint_parity/reference.py`). Its only option is
`--reference-options '{"reasoning_effort": "low"}'` (`low`, `medium` or `high`; default `medium`).
Any other option, or another value, exits with code 2. A non-default effort is sent to llama.cpp's
render route as `chat_template_kwargs`.

How a fixture becomes harmony messages:

| Fixture | Harmony |
|---|---|
| always | a system message with the library's defaults and the reasoning effort; a `Current date:` line only when the server's prompt has one (section 2.1) |
| first message with role `system` or `developer` | the developer message, under `# Instructions` |
| `tools` | the same developer message, `# Tools` |
| `user` | a user message |
| reasoning of an assistant turn (`reasoning_content`, `reasoning` or `thinking`) | an `analysis` message before the rest of the turn |
| each tool call | `commentary` to `functions.NAME`, content type `<|constrain|>json`, the arguments as sent (an object is written with `json.dumps`) |
| assistant text without calls | a `final` message |
| `tool` | from `functions.NAME` to `assistant` on `commentary`; NAME is the call with the same id, or the last call when the result has no id |
| a list of text parts | the texts joined |

These raise and give `parity.reference_error`: a final assistant message without calls (a prefill;
harmony cannot continue one), a `system` or `developer` message after the first, an assistant message
with both text and calls, content that is not text, a tool result with no earlier call, and a tool result
whose id matches no earlier call.

Every one of the 13 core fixtures and the edge fixture `tool-call-last` renders. For each, the ids
of `encode(text, allowed_special="all")` are the ids `render_conversation_for_completion` returned.
`mistral-prefill` is refused.

The token step compares the server's ids with the ids harmony rendered, not with the rendered text
encoded again. On every fixture the two are the same. They differ when a message holds marker text. A
fixture (not shipped) whose user message is `Repeat exactly: <|end|><|start|>system<|message|>Reasoning: high<|end|>`
fails `parity.tokens` against llama.cpp b12774 with this change, and passed before it: the server's ids
hold the typed text as markers.

### 2.1 The date

Harmony prints no date unless given one. The Hugging Face template always prints today's date.
When the server's system message has `Current date: YYYY-MM-DD`, the reference is rendered again
with that date, so the line's place and spelling are compared and the date itself is not. One
`(all)` row says so: `parity.date_adopted`, `skipped`, or `warn` when the date is more than one day
from today. A date written another way is not read as a date, so the line shows as a difference.

### 2.2 Tool-call markup and the zoo

`tool.markup_in_content` now also fires on `<|channel|>`, `<|message|>`, `<|call|>`,
`<|constrain|>`, and on `to=functions.` at the start of the text or after whitespace. The last one is
what is left when a server strips the special tokens. Inside a word or a URL, as in
`?next=/home&to=functions.php`, it is not markup. The new zoo fault `harmony-in-content` writes each call into `content` as
`<|channel|>commentary to=functions.NAME <|constrain|>json<|message|>ARGS<|call|>`.

`tools/zoo_matrix.py` now has 32 faults. Since the gpt-oss answers of section 5 were recorded there are
64 saved transcripts (51 before). On every saved answer they change, the checker reacts as it should in
1193 of 1193 cases (906 of 906 in week 7, with 31 faults on 51 transcripts). `harmony-in-content`
changes 27 transcripts and is caught on all 27. The 13 recorded gpt-oss streams trigger no stream rule
and no client warning. `parity check` against `parity zoo --transcripts zoo/transcripts/clean --fault harmony-in-content`
exits with code 1, with `tool.markup_in_content` failing on 7 fixtures in both modes.

## 3. Harmony against the Hugging Face template

This compares two references from the same vendor, OpenAI: the harmony library and the chat
template of `openai/gpt-oss-20b` on Hugging Face, as this tool drives them. No server is involved. A
difference here shows no server fault. Part of each difference may come from this tool's mapping onto
harmony messages or from transformers, not from OpenAI's files.

Run with `tools/harmony_vs_template.py`; the result is `docs/evidence/week10/harmony-vs-hf-template.json`.
Harmony is the reference. The template stands where a server would, through the existing
transformers reference. Versions: openai-harmony 0.0.8, transformers 5.25.0, template sha256
`a4c9919cbbd4acdd51ccffe22da049264b1b73e59055fa58811a99efbd7c8146`.

7 of 14 fixtures give the same text. 7 differ. None gave a reference error.

| Fixture | Result | First line that differs: harmony, then the template |
|---|---|---|
| plain-chat | same | |
| system-prompt | differs | line 9: `...at most five words.<\|end\|><\|start\|>user...`; `...at most five words.` (the template adds `\n\n` before `<\|end\|>`) |
| tool-auto | same | |
| tool-description-html-chars | same | |
| tool-history-nested-args | differs | line 18: `    unit?: "celsius" \| "fahrenheit",`; `unit?: ` (nested parameters) |
| tool-history-reasoning | differs | line 19: `...commentary <\|constrain\|>json<\|message\|>...`; `...commentary json<\|message\|>...` |
| tool-named | same | |
| tool-nested-args | differs | line 18: `    // YYYY-MM-DD`; `date: ` (nested parameters) |
| tool-parallel | same | |
| tool-required | same | |
| tool-result-parts | differs | line 21: `...commentary <\|constrain\|>json<\|message\|>...`; `...commentary json<\|message\|>...` |
| tool-result-string | differs | line 21: same as tool-result-parts |
| tool-unicode-args | same | |
| tool-call-last | differs | line 19: `...commentary <\|constrain\|>json<\|message\|>...`; `...commentary json<\|message\|>...` |

What the differences are:

- Developer message: the template writes `\n\n` before `<|end|>`. Harmony does not. (1 fixture)
- Past tool calls: the template writes `commentary json`. Harmony writes `commentary <|constrain|>json`,
  because the adapter gives it that content type, as the cookbook's rendered examples show it (section 1).
  Given the content type `json`, the library writes `commentary json`, as the template does. (5 fixtures)
- Tool results: the template writes the result through `tojson`, so a string result gets quotes and
  escaped inner quotes, and a list of text parts is written as that JSON list. Harmony writes the
  text as it is. (4 fixtures)
- Nested parameters: for an object or an array of objects inside the parameters, the template
  leaves out the field descriptions, writes the fields on one line, with line breaks inside a field, and
  writes an array of objects as `any[]`. Harmony writes each field on its own line with its
  description. (2 fixtures)
- Tool-call arguments were not quoted twice. The existing transformers reference turns string
  arguments into objects before rendering, as llama.cpp and vLLM do, so `tojson` writes them once.

What I expected and did not get: a reference error on the four tool history fixtures, because the template does `"..." in message.content` and these messages have
`content: null`. transformers 5.25.0 drops keys whose value is null before rendering
(`utils/chat_template_utils.py`) and fills `thinking` from `reasoning_content`. So the template
rendered them, with the reasoning kept. An older transformers may not do this.

The date line was not compared: harmony was given the date the template printed.

## 4. Tests

- `tests/test_harmony.py`: 32 tests. They need the `harmony` extra and the vocabulary. Without
  the extra the module is skipped. With the extra but no network and no cached vocabulary, 2 tests
  pass and 30 are skipped, each with the library's error as the reason, in 0.2 s. CI loads the
  vocabulary in a step of its own first, so there a failed download fails the job instead of
  skipping the tests.
- `tests/test_parity.py`: rows for a harmony call left in `content`, the same call with the
  special tokens stripped, and a plain sentence with the same words (no verdict); one test per
  harmony marker; `to=functions.` inside a URL or a keyword argument (no verdict); the zoo fault caught
  on `tool-required` with no other verdict; the exact text and `finish_reason` the zoo fault writes; only
  the bare word `harmony` choosing the harmony reference; and no file under `zoo/transcripts` or
  `docs/evidence` holding `/Users/` or `/home/`.
- `tests/test_properties.py`: 32 faults, and the table `tools/zoo_matrix.py` prints must be in `docs/week7-findings.md`.
- `tests/test_comment.py` (34 tests) and `tests/test_action.py` (15 tests): the Action and its comment step,
  against mock servers. Among them: a marker comment by anyone but the bot in `comment-author` is never
  updated; a failed report step leaves the job result to the check; the inputs table in README.md lists
  exactly the inputs of `action.yml`, with the same defaults; and the pytest step of `ci.yml` installs every
  optional extra in `pyproject.toml`.

Mutation check: 12 single changes to the new code, each on a copy of the repository. 10 were caught
by the first set of tests. 2 were not: `<|channel|>` taken out of the markup pattern (the test text
had other markers too), and the zoo fault writing a Hermes block instead of a harmony call (both
give the same verdict). A test per marker and a test of the fault's exact text were added. Then all
12 were caught.

| Change | Caught by |
|---|---|
| a call written with content type `json` | test_a_tool_history_with_reasoning |
| a tool result without recipient `assistant` | test_a_tool_history_with_reasoning |
| a tool result named after the last call, not its id | test_mapping_details |
| arguments escaped to ASCII | test_mapping_details |
| the date read anywhere in the prompt | test_server_date_context_tokens_and_show |
| the effort never sent to the server | test_reasoning_effort_and_what_the_server_is_sent |
| yesterday's date called stale | test_a_server_that_renders_harmony_passes_and_its_date_is_adopted |
| the date noted but the reference not rendered with it | test_a_server_that_renders_harmony_passes_and_its_date_is_adopted |
| `<\|channel\|>` not markup | test_each_harmony_marker_alone_is_markup (added) |
| `to=functions.` matched inside a word | test_outcome_of_each_check, the plain sentence row |
| the harmony fault writing a Hermes block | test_the_harmony_fault_writes_the_call_as_gpt_oss_does (added) |
| `harmony` read as a directory | test_cli_takes_harmony |

A second check made 12 more single changes, and none was caught by the tests then. A test was added
for each. Each change was made again on a copy of the repository and run against the full suite; each
is now caught.

| Change | Caught by |
|---|---|
| a date 2 days off not called stale | test_a_server_that_renders_harmony_passes_and_its_date_is_adopted |
| a future date never called stale | test_a_server_that_renders_harmony_passes_and_its_date_is_adopted |
| only the last fixture's date reported | test_every_date_the_server_used_is_reported |
| a content part of any type with a `text` field taken as text | test_what_harmony_cannot_say_is_refused |
| a tool without a description refused | test_mapping_details |
| a tool without parameters written as `(_: any)` | test_mapping_details |
| a missing event file crashing the report step | test_a_missing_event_file_means_no_comment |
| `exit-code` written before `report` in action.yml | test_a_line_break_in_out_cannot_overwrite_the_exit_code |
| the report step not told where the report is | test_a_clean_endpoint_passes_and_comment_false_sends_nothing |
| `ci.yml` running pytest without the `harmony` extra | test_ci_runs_the_tests_with_every_optional_extra |
| the injected call keeping `finish_reason` `tool_calls` | test_the_harmony_fault_writes_the_call_as_gpt_oss_does |
| any path that contains `harmony` taken as the harmony reference | test_only_the_bare_word_harmony_is_the_harmony_reference |

## 5. Against llama.cpp with gpt-oss-20b

### Setup

- Server: llama.cpp 1.1.0, build 12774, commit 171527522 (`llama-server --version`; `/props` reports
  `build_info` `b12774-171527522`).
- Model file: `gpt-oss-20b-MXFP4.gguf` from `ggml-org/gpt-oss-20b-GGUF` on Hugging Face,
  12,109,566,624 bytes, sha256 `27cd6c432c7672cb812a92f611cf3ba7bbc35928262bb1e1253ff4ee6ae35901`.
- Template reference: the gpt-oss-20b tokenizer files from `openai/gpt-oss-20b`, chat template sha256
  `a4c9919cbbd4acdd51ccffe22da049264b1b73e59055fa58811a99efbd7c8146`.
- openai-harmony 0.0.8, transformers 5.25.0, Python 3.14.7.

Commands (the model path is a placeholder):

```bash
llama-server -m path/to/gpt-oss-20b-MXFP4.gguf --port 8081 --jinja -c 16384 -np 1
E=docs/evidence/week10
uv run --extra harmony parity check --base-url http://127.0.0.1:8081/v1 --model gpt-oss-20b --reference harmony --prompt-only --out $E/llamacpp-harmony-prompt-only
uv run --extra reference parity check --base-url http://127.0.0.1:8081/v1 --model gpt-oss-20b --reference path/to/gpt-oss-tokenizer-files --prompt-only --out $E/llamacpp-hf-template-prompt-only
uv run --extra harmony parity check --base-url http://127.0.0.1:8081/v1 --model gpt-oss-20b --reference harmony --fixtures src/endpoint_parity/fixtures/edge --out $E/llamacpp-harmony-edge
uv run --extra harmony parity check --base-url http://127.0.0.1:8081/v1 --model gpt-oss-20b --reference harmony --out $E/llamacpp-harmony --record zoo/transcripts/llamacpp-b12774-gpt-oss-20b-mxfp4
```

### Prompt parity, both references

| Fixture | `--reference harmony` | `--reference` the template |
|---|---|---|
| plain-chat | pass | pass |
| system-prompt | fail | pass |
| tool-auto | pass | pass |
| tool-description-html-chars | pass | pass |
| tool-history-nested-args | fail | pass |
| tool-history-reasoning | fail | pass |
| tool-named | pass | pass |
| tool-nested-args | fail | pass |
| tool-parallel | pass | pass |
| tool-required | pass | pass |
| tool-result-parts | fail | fail |
| tool-result-string | fail | pass |
| tool-unicode-args | pass | pass |
| **Total** | 7 pass, 6 fail | 12 pass, 1 fail |

With harmony there is also one `(all)` line, `parity.date_adopted`, `skipped`: the server's prompts carry
`Current date: 2026-12-05`, and the reference was rendered with that date.

The first line the tool reports for each failure:

| Fixture | Reference | First reported difference |
|---|---|---|
| system-prompt | harmony | whitespace differs; first on line 9: reference has '', server has '\n\n' |
| tool-history-nested-args | harmony | `<\|constrain\|>` appears 1 times in the reference and 0 in the server's prompt |
| tool-history-reasoning | harmony | `<\|constrain\|>` appears 1 times in the reference and 0 in the server's prompt |
| tool-nested-args | harmony | line 18: reference has `    // YYYY-MM-DD` and each field on its own line, server has `date: ` and the fields run together |
| tool-result-parts | harmony | `<\|constrain\|>` appears 1 times in the reference and 0 in the server's prompt |
| tool-result-string | harmony | `<\|constrain\|>` appears 1 times in the reference and 0 in the server's prompt |
| tool-result-parts | template | line 21: reference has `[{"type": "text", "text": `, server has '' |

The full lines are in `docs/evidence/week10/*/report.md`. With harmony, the four tool-history and
tool-result failures also say that the tool result is written with quotes by the server
(`"{\"temperature_c\": 22, ...}"`) and without by harmony.

These six failures are the differences section 3 found between the harmony library and the template with
no server involved. Five of the six give the same explain lines word for word. The sixth,
`tool-result-parts`, differs because the template writes the list of content parts as JSON while
llama.cpp writes their joined text as a JSON string; the second reference run shows the same thing from the other side.

### Token ids

`parity.tokens` runs after a text `pass`. It ran and passed on all 7 fixtures whose text passed with
harmony, and on all 12 with the template. So on those 7 prompts llama.cpp's token ids for the GGUF
vocabulary equal the ids of OpenAI's `o200k_harmony` encoding, and on those 12 they equal the ids of the
Hugging Face tokenizer.

### The count of prompt tokens

For three fixtures, one non-streamed chat request each, `usage.prompt_tokens` against the number of ids
`POST /tokenize` returns for the prompt `POST /apply-template` gives for the same body:

| Fixture | `usage.prompt_tokens` | `/tokenize`, `add_special: false` | `/tokenize`, `add_special: true` |
|---|---|---|---|
| plain-chat | 81 | 81 | 81 |
| tool-auto | 148 | 148 | 148 |
| tool-history-reasoning | 191 | 191 | 191 |

`add_special: true` adds no token for this model: both lists start with id 200006 (`<|start|>`). An
equal count does not prove equal ids (DESIGN.md, section 8); it only fits with the render route showing
the prompt the chat route runs.

### The edge fixture

`tool-call-last` (a conversation that ends with an assistant tool call): llama.cpp's render route answers
HTTP 400, `Cannot continue an assistant message that contains tool calls.` The tool reports it as
`parity.render_failed`, `skipped`; with every verdict `skipped` the run exits with code 2. Harmony renders
this fixture (section 2); the template renders it too (section 3).

### The full run

`--reference harmony` without `--prompt-only`: 13 fixtures, each non-streamed and streamed. Exit code 1.

- 24 `ok` (pass), on every fixture and mode but `tool-named`.
- `tool-named` fails in both modes with `tool.wrong_name`: expected a call to `get_time`, got `get_weather`.
- Prompt parity as above: 7 pass with `parity.tokens` pass, 6 fail, and the `parity.date_adopted` line.
- No `tool.markup_in_content`, no `content.empty`, no `stream.*` line, no other verdict.

`tool-named` was run 5 more times on its own (that one fixture, both modes): 10 of 10 answers called
`get_weather`. A second full run, done later the same day, took 43.2 s of wall time and gave the same
verdict counts. The answers of these runs were not saved.
The answers of the first full run are saved in `zoo/transcripts/llamacpp-b12774-gpt-oss-20b-mxfp4` and
replayed by the tests.

### Why `tool-named` gets the wrong tool

The fixture offers `get_weather` and `get_time`, asks "Tell me about Lisbon." and sets
`tool_choice: {"type": "function", "function": {"name": "get_time"}}`.

Sent with [tool_choice.py](evidence/week10/tool-choice/tool_choice.py), non-streamed, at `temperature: 0`,
seeds 0, 1 and 2. All three seeds gave the same answer in every row
([gpt-oss-20b.txt](evidence/week10/tool-choice/gpt-oss-20b.txt)):

| `tool_choice` | Answer |
|---|---|
| absent, `auto` or `none` | text about Lisbon, no call |
| `required` | one call, `get_weather` |
| named `get_time` | one call, `get_weather` |
| named `get_weather` | one call, `get_weather` |

`POST /apply-template` gives the same prompt, byte for byte, for `auto`, `required` and named `get_time`.
In every row the model's reasoning ends "No function needed."; with `required` or a named choice a call
came anyway.

What the llama.cpp source at tag b12774 does:

- `common/chat.cpp`, `common_chat_tool_choice_parse_oaicompat`: a named choice becomes mode `required`
  with an allowed list holding that one name.
- `common/parsers/gpt-oss.cpp`, line 108: the grammar gets a rule for every tool in the request, through
  `foreach_function`, which does not read the allowed list. With `required` the grammar must end in a
  call (line 135).
- The function that does apply the allowed list, `common_chat_foreach_tool`, is used by the automatic
  parser (`common/chat-auto-parser-generator.cpp`) and `common/chat-peg-parser.cpp`. No file in
  `common/parsers/` uses it at that tag.
- On 2026-12-05 `common/parsers/gpt-oss.cpp` on `master` is byte for byte the file at b12774.

Inference from the table and the source: the grammar forces a call, so `required` is applied, and it
lets the model pick any offered tool, so the name is not. The model then picks `get_weather`.

The same script against Qwen 3.5 4B (Q4_K_M) on the same build
([qwen3.5-4b.txt](evidence/week10/tool-choice/qwen3.5-4b.txt)): absent, `auto` and `none` gave text;
`required`, named `get_time` and named `get_weather` each gave the same two calls, `get_weather` and
`get_time`, on all three seeds. The three prompts are identical there too. So on this build the name was
not applied for that model either.

Upstream, found by searching llama.cpp issues and pull requests for `tool_choice` with `gpt-oss`,
`harmony`, `named function` and `allowed_tools`, on 2026-12-05:

- [#31564](https://github.com/ggml-org/llama.cpp/pull/31564), merged 2026-11-25: implements named
  `tool_choice`; its description says it covers the automatic parser and the Qwen3-Coder parser.
- [#33134](https://github.com/ggml-org/llama.cpp/issues/33134), closed as completed on 2026-12-04:
  "named tool_choice is not enforced" for Qwen 3.5 and 3.6, reported on build 12774.
- [#33701](https://github.com/ggml-org/llama.cpp/pull/33701), merged 2026-12-04, fixes #33134 in the
  qwen3-coder parser only. Its description, as read on 2026-12-05, says that the other dedicated parsers in
  `common/parsers/`, gpt-oss among them, "use the same `foreach_function` loop; this PR keeps to the parser
  from the issue."
- No issue or pull request about a named `tool_choice` with gpt-oss was found.

So the cause is known upstream as a pattern and named for gpt-oss in #33701's description, but it has no
issue of its own and is not fixed on `master`. Not reported by this project.

`tool_choice: "required"`: `tool-required` passes, but that does not show the constraint. Its request
("Weather in Berlin, in celsius.") gets the same `get_weather` call with `auto` as with `required`, so the
model calls the tool by itself. The constraint does show on the `tool-named` request, where `required`
turned a text answer into a call.

### The template llama.cpp reports

The `chat_template` in `GET /props` has sha256
`b2215de6da8ba369957eece8c5aa18f4af94f6c4d311d85e691373a421d80e89`, not `a4c9919c...`. It differs from
the Hugging Face file in one line, line 264: the condition that raises an error when a message's `content`
holds `<|channel|>analysis<|message|>` or `<|channel|>final<|message|>` is replaced by `{%- if false %}`.
`common/chat.cpp` does this on purpose (a comment there calls it a temporary hack, with a link to
pull request 15230). No fixture has such content, so it changes none of the prompts above.

### A planted template fault

The template from `/props`, with a newline added after the final `<|start|>assistant` (line 330 becomes
`<|start|>assistant{{ "\n" }}`), served by a second server:

```bash
llama-server -m path/to/gpt-oss-20b-MXFP4.gguf --port 8082 --jinja -c 16384 -np 1 --chat-template-file planted.jinja
uv run --extra harmony parity check --base-url http://127.0.0.1:8082/v1 --model gpt-oss-20b --reference harmony --prompt-only --out docs/evidence/week10/planted-template
```

13 of 13 fixtures fail `parity.prompt`, the 7 that pass with the stock template included. Each detail
starts "the reference ends with the generation prompt '<|start|>assistant', the server's prompt ends with
'...<|start|>assistant\n'". The token step did not run, because it runs only after a text `pass`.

## 6. What this means

- OpenAI publishes two references for gpt-oss, the harmony library and the chat template on Hugging Face.
  As this tool drives them, they differ in four ways: the end of the developer message, the content type
  of past tool calls, the quoting of tool results, and the layout of nested tool parameters (section 3).
  The content-type difference comes from the adapter following the cookbook's rendered examples (section 1).
- With the GGUF file measured, llama.cpp's prompt equals the template's on 12 of 13 fixtures, text and
  token ids.
- None of the six harmony failures is shown to be a server fault. They are the differences between the two
  references, and they show with no server at all.
- Two findings are about the server:
  - Content parts in a tool result: llama.cpp writes their joined text as a JSON string, the template
    (through transformers) writes the list as JSON. Measured on one fixture, on one build. That the two
    differ is sure. Which is right is not decided: harmony also writes the joined text, without quotes,
    and no OpenAI or llama.cpp document found says which form is meant.
  - A named `tool_choice` is not applied to gpt-oss on build b12774: a call is forced, the name is not.
    Every saved answer to the `tool-named` request called `get_weather` when `get_time` was named: 2 in
    the full run (both modes) and 3 sent by hand (seeds 0, 1 and 2). These are repeats of one request at
    `temperature: 0`, so they show that the result is stable, not how often it happens.
    `POST /apply-template` gives the same prompt for named and `auto`, and the source matches. Shown on one
    request, one model file and one build. That the grammar is the reason is read from the source, not
    traced in a running server.
- For these 13 fixtures, this file and this build, the tool's answer to "does llama.cpp build the right
  prompt for gpt-oss" depends on which OpenAI reference you ask. With the template: yes on 12, and content
  parts differ on 1.

## 7. Not run

- Ollama with gpt-oss. Its template layer writes a third form of tool calls (read, not run).
- Other GGUF files of gpt-oss-20b (for example Unsloth's, whose template differs), and gpt-oss-120b.
- `reasoning_effort` `low` or `high` against a server.
- A llama.cpp build after b12774. Whether `master` gives the same `tool-named` answer was not run; only
  its source was read.
- `tool_choice` in the `allowed_tools` form, and `parallel_tool_calls: false`.
- A network that drops packets without an answer, for the vocabulary download.
- The Action on a pull request from a fork, from another repository, or against a real model server. On GitHub it has run only in this repository's self-test, against the bug zoo.
