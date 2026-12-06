# The prompt-only fixture set: what it found on llama.cpp and Ollama

Measured on 2026-12-06 on one Mac with Apple Silicon, with the tool code of 0.4.0 plus the new fixtures
(the saved files say `tool_version` 0.4.0); the fixtures ship in 0.5.0. Section 1 says what the fixtures are, section 2
how they were run, sections 3 and 4 what they found, section 5 what `parity bisect` located, and section 6
what was not done. The outputs are in [docs/evidence/week12](evidence/week12/README.md). Nothing here was
reported upstream.

## 1. The 16 fixtures

The set is `src/endpoint_parity/fixtures/prompt`, chosen with `--fixtures prompt`. Each fixture has
`modes: []`: it sends no chat request, only asks the server for the prompt it builds, so it needs
`--reference`. They cover conversations that the 13 core fixtures do not hold.

| Fixture | What a server can get wrong |
|---|---|
| `multi-turn` | Three turns of plain chat: every earlier turn must be closed and one new assistant turn opened |
| `system-with-tools` | A system prompt and tools in one request, which templates merge into one system block, each in its own way |
| `user-whitespace` | User text that starts and ends with spaces and blank lines; a server that trims content changes the prompt |
| `user-content-parts` | A user message that is an array of two text parts; servers join the parts in different ways |
| `unicode-system` | Non-ASCII text in the system prompt and the user message: accents, CJK, right-to-left text, an emoji, a combining mark |
| `special-token-text` | The markers of a chat template written as plain text in the user message |
| `tool-no-parameters` | A tool that takes no arguments, declared with an empty `properties` object |
| `tool-without-parameters-key` | A tool with no `parameters` key at all, which the API allows |
| `tool-schema-keywords` | Schema keywords beyond `type` and `properties` (an enum, a default, minimum and maximum, an array of strings, a nullable type, `anyOf`, `additionalProperties`); a server that rebuilds the schema drops or reorders them |
| `tool-description-multiline` | A tool description with line breaks, double quotes, backslashes and a tab |
| `tool-many` | Six tools in an order that is not alphabetical; a server that sorts or deduplicates tools changes the prompt |
| `history-two-calls` | One past assistant turn with two tool calls and the two results, then an answer and a new question |
| `history-text-and-call` | A past assistant turn with both text and a tool call |
| `history-argument-types` | A past call whose arguments hold a float written as 1.50, a negative integer, true, null, an empty string, an empty list and an empty object; a server that parses and rewrites arguments can change their spelling |
| `tool-result-multiline` | A tool result that is plain text with line breaks, quotes and non-ASCII characters, not JSON |
| `empty-assistant-turn` | A past assistant turn whose content is an empty string |

## 2. How they were run

`path/to/...` stands for a folder on the machine.

llama.cpp: the official release b13024 (macOS arm64), once with `Qwen3.5-4B-Q4_K_M.gguf` and once with
`Qwen3.5-0.8B-Q4_0.gguf`, each against its own tokenizer files:

```bash
uv run --extra reference parity check --base-url http://127.0.0.1:8081/v1 --model qwen3.5-4b \
  --fixtures prompt --reference path/to/qwen3.5-4b-tokenizer-files \
  --reference-options '{"enable_thinking": false}' --prompt-only --out OUT
```

With the 4B model the same run without `--reference-options` gave the same result. The server command
was not saved; the reports give the endpoint and the model names `qwen3.5-4b` and `qwen`.

Bisections: the two week-11 commands of [docs/evidence/week11/README.md](evidence/week11/README.md)
(`llamacpp-tool-named` for llama.cpp, `ollama-qwen` for Ollama), with `--fixtures prompt --prompt-only
--reference path/to/qwen-tokenizer-files` and without `--only` and `--on`. The endpoints and model names in
the two `bisect.json` files are those of the week-11 commands. Ollama ran the random-weight stand-in model
with `RENDERER qwen3.5` ([Modelfile](evidence/week11/ollama-standin/Modelfile)), so its results are
about the renderer, not about a real model's files.

| Run | Releases in the list | Releases run | Requests | Seconds | Exit code |
|---|---|---|---|---|---|
| llama.cpp b13024, Qwen 3.5 4B | 1 | 1 | not saved | not saved | 1 (14 pass, 2 fail) |
| llama.cpp b13024, Qwen 3.5 0.8B | 1 | 1 | not saved | not saved | 1 (14 pass, 2 fail) |
| `parity bisect`, llama.cpp, Qwen 3.5 4B | 139, b12774 to b13024 | 2 | 64 | 3.5 | 2: both ends fail the same 2 checks |
| `parity bisect`, Ollama, stand-in | 87, v0.17.4 to v0.40.21 | 14 | 252 | 70.2, some releases downloaded during the run | 0 |

## 3. llama.cpp b13024

Both models: 14 pass, 2 fail, the same two
([4B report](evidence/week12/llamacpp-b13024-qwen3.5-4b/report.md),
[0.8B report](evidence/week12/llamacpp-b13024-qwen3.5-0.8b/report.md)). The bisection found the same two
at b12774, the first release of the list; the releases between were not run.

The 14 that pass are equal in text and token ids. Among them: leading and trailing whitespace kept, two
text parts joined as the template joins them, template markers written as plain text, schema keywords
(enum, default, minimum, maximum, anyOf, additionalProperties) kept in order, a multi-line tool
description, six tools in request order, and past calls with every JSON value type.

### L1. `unicode-system`: the text is equal, the token ids are not

```
unicode-system | fail | render | parity.tokens | first difference at 17: reference has "'Ø¨Ø§' 'ĠðŁĻĤ' 'ĠÃ©' '<|im_end|>' 'Ċ' '<|im_start|>' 'user' 'Ċ' 'O' 'Ã¹'", server has "'Ø¨Ø§' 'ĠðŁĻĤ' 'Ġe' 'Ìģ' '<|im_end|>' 'Ċ' '<|im_start|>' 'user' 'Ċ' 'O'"
```

The system prompt ends with "e" followed by U+0301, a combining acute accent. The model's
`tokenizer.json` has `"normalizer": {"type": "NFC"}`, so the reference tokenizer turns the pair into the
one token of "é". llama.cpp's tokenizer gives two tokens, "e" and the combining mark. In the source of
b13024 (commit 2ed8d0971) the generic BPE path calls no NFC normalisation (`src/llama-vocab.cpp`, lines
694 to 703).

This is the first real difference in this project that only the token-id step finds. Acceptance test 2
of the plan, a template fault caught by token parity, had been met at the text level only
([DESIGN.md, section 7](../DESIGN.md#7-measured-numbers)).

Upstream: known. llama.cpp issue [30747](https://github.com/ggml-org/llama.cpp/issues/30747), "BPE ignores
tokenizer.ggml.normalizer.nfc", is open; the fix, pull request
[30708](https://github.com/ggml-org/llama.cpp/pull/30708), was open and not merged on 2026-12-06.
Not checked: whether the GGUF files used carry the `tokenizer.ggml.normalizer.nfc` flag.

### L2. `tool-without-parameters-key`: an added `"parameters": {}`

```
tool-without-parameters-key | fail | render | parity.prompt | line 7: reference has '', server has ', "parameters": {}'
```

A tool with no `parameters` key is rendered with an added `"parameters": {}`; the model's template
renders the tool as given. In the source of b13024, `common/chat.cpp` line 737 stores a missing
`parameters` as `{}` and line 682 always writes it back
([source](https://github.com/ggml-org/llama.cpp/blob/2ed8d0971bdc7b488dd58d21fd6ce1a0dc2b5737/common/chat.cpp#L737)).
The default came with the merged pull request 18478 (2025-12-31), which made a missing key accepted
(issue 17667).

Upstream: no report about the prompt difference was found. Whether it changes any model's answers was not
measured.

## 4. Ollama, the `qwen3.5` renderer

Prompt text only: Ollama has no token route. At v0.40.21: 3 fail, 6 warn, 7 pass
([probe](evidence/week12/ollama-bisect/probes/086-v0.40.21.json)). The 6 `warn` are the key order of the
tool schema (`required` before `properties`), already in KNOWN-BUGS.md: history-text-and-call,
history-two-calls, system-with-tools, tool-description-multiline, tool-many, tool-schema-keywords.

### O1. `user-content-parts`: two text parts become two user turns

```
user-content-parts | fail | <|im_end|> appears 1 times in the reference and 2 in the server's prompt; <|im_start|> appears 2 times in the reference and 3 in the server's prompt; line 2: reference has '', server has '<|im_end|>\n<|im_start|>user\n'
```

A user message whose content is an array of two text parts is rendered as two user turns; the template
renders one. Fails in all 14 releases run, v0.17.4 to v0.40.21. Source: `openai/openai.go` appends one
message per content part
([source](https://github.com/ollama/ollama/blob/5823000cfc7ce4f4d30b291503eeedd0441a9510/openai/openai.go#L652-L665);
the file is identical at tag v0.40.21).

Upstream: intended. No issue was found. A maintainer's pull request 13523 that would have joined text
parts was closed unmerged (2025-12-18), and a comment on the merged pull request 18722 calls the split of
user text parts "intended". So this is a known, intended behaviour of the compatibility layer that makes
the prompt differ from the template's.

### O2. `tool-without-parameters-key`: empty values added

```
tool-without-parameters-key | fail | line 7: reference has '', server has ', "parameters": {"type": "", "properties": null}'
```

A tool with no `parameters` key is rendered with `"parameters": {"type": "", "properties": null}`. Fails
in all 14 releases run. Source: in `api/types.go` the parameters struct is written without `omitempty`
([source](https://github.com/ollama/ollama/blob/e0e730131950d51c7a75b4381237212d9d1652e1/api/types.go#L505-L513)).
Another renderer in the same tree (`inkling2.go`, lines 86 to 91) removes these two empty values; the
`qwen3.5` renderer does not.

Upstream: no issue about a tool without `parameters` was found. A one-line pull request 13517
(`omitempty` for `type`) was closed unmerged.

### O3. `history-argument-types`: `true` and `null` where the template writes `True` and `None`

```
history-argument-types | fail | text is in a different place in 1 case(s) (for example a reordered JSON key); first: 'required": ["value"]' from line 7 of the reference; line 48: reference has 'True', server has 'true'; line 51: reference has 'None', server has 'null'
```

Two parts. (a) In the past tool call the reference writes `True` and `None`, Ollama `true` and `null`.
Here the reference is the odd one: the Qwen 3.5 template prints argument values that are not strings,
lists or objects with `| string`, which gives Python's spelling (`chat_template.jinja`, lines 119 to 127).
llama.cpp renders `True` and `None` as the template does, so it passes there. (b) The `required` key of the
tool schema is in another place, the same key-order difference that is a `warn` on other fixtures.
Still in v0.40.21.

Upstream: the template's spelling is reported on Hugging Face, Qwen/Qwen3.5-4B
[discussion 36](https://huggingface.co/Qwen/Qwen3.5-4B/discussions/36), open, with a pull request that
changes it to `tojson`.

### O4. `tool-schema-keywords`: keywords dropped up to v0.40.16

```
v0.40.16: tool-schema-keywords | fail | line 7: reference has '', server has 'required": ["city"], "'; line 7: reference has ', "minimum": 0, "maximum": 10000, "default": 150', server has ''; line 7: reference has ', "required": ["city"], "additionalProperties": false', server has ''
v0.40.21: tool-schema-keywords | warn | same prompt except for the order of JSON keys; first difference at 207: reference has 'object", "properties": {"city": {"type": "string"}', server has 'object", "required": ["city"], "properties": {"cit'
```

Up to v0.40.16 the keywords `minimum`, `maximum`, `default` and `additionalProperties` were dropped from
the tool definition in the prompt; from v0.40.17 they are kept, and only the key order differs (`warn`).
Located by `parity bisect` (section 5).

Upstream: fixed by pull request [19686](https://github.com/ollama/ollama/pull/19686), "api: preserve
unmodeled tool schema keywords" (merged 2026-11-14). The dropping is described in the open issues 11444
and 17142.

### O5. Eight fixtures fixed from v0.17.6

8 fixtures failed up to v0.17.5 and are `pass` or `warn` from v0.17.6: history-text-and-call,
history-two-calls, system-with-tools, tool-description-multiline, tool-many, tool-no-parameters,
tool-result-multiline, user-whitespace. That is the release that fixed bugs 2 and 3 of Ollama issue
[14493](https://github.com/ollama/ollama/issues/14493), found by hand in
[week 4](week4-findings.md) and by `parity bisect` on the core set in [week 11](week11-findings.md).

## 5. What bisect located

llama.cpp, 139 releases b12774 to b13024, Qwen 3.5 4B: both ends fail the same 2 checks (L1 and L2), so
there is nothing to locate: exit code 2, 2 releases run, 64 requests, 3.5 s
([bisect.md](evidence/week12/llamacpp-bisect/bisect.md)).

Ollama, 87 releases v0.17.4 to v0.40.21: 14 releases run, 252 requests, 70.2 s, exit code 0, `unchecked`
empty ([bisect.md](evidence/week12/ollama-bisect/bisect.md)). Failing counted checks: 12 at v0.17.4 and
v0.17.5, 4 from v0.17.6 to v0.40.16, 3 from v0.40.17 on.

| Change | Last release before | First release after | Checks |
|---|---|---|---|
| disappears | v0.17.5 | v0.17.6 | `parity.prompt` of the 8 fixtures of O5 |
| disappears | v0.40.16 | v0.40.17 | `parity.prompt` of tool-schema-keywords (O4) |

v0.17.6 is the release week 4 found by hand and week 11 found with the core set.

v0.40.17 was checked independently. Of the 30 commits between the tags v0.40.16 and v0.40.17 only one
touches `api/types.go`: pull request 19686, "api: preserve unmodeled tool schema keywords" (merged
2026-11-14). The release notes of v0.40.17 say "keep JSON schema keywords Ollama doesn't model instead of
dropping them". So this is the third time `parity bisect` named a release that an upstream change
confirms, after llama.cpp b12999 ([week 11](week11-findings.md)) and Ollama v0.17.6.

## 6. What was not done

- The `prompt` set was not run with gpt-oss (the harmony reference), with the Mistral reference, or on a
  real Qwen model in Ollama; on Ollama only the stand-in was run.
- No difference here was measured for its effect on a model's answers.
- Nothing was reported upstream.
- Whether the GGUF files used carry the `tokenizer.ggml.normalizer.nfc` flag (L1) was not checked.
- No server logs are saved, and the server command of the two `parity check` runs was not saved.
- In CI the `prompt` set runs on llama.cpp b13024 with Qwen 3.5 0.8B on Linux only (the step in
  `.github/workflows/real-server.yml` ran green on GitHub on 2026-12-06: 14 pass and the same two differences).
