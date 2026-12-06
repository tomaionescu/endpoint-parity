# Known differences and bugs

What this tool has shown so far, each with the fixture that shows it and the
upstream report if there is one. Checked on 2026-12-03; the gpt-oss rows on 2026-12-05; the rows changed in week 11 on 2026-12-06. "Open" and
"closed" are the upstream issue's state on that day.

A row here is something measured on one model on one machine: Qwen 3.5 4B,
or where the row says so, one GGUF file of Mistral 7B Instruct v0.3, of gpt-oss-20b or of Qwen 3.5 0.8B. It is not
a claim about other models or other files.

## Ollama

| What | Shown by | Releases | Upstream |
|---|---|---|---|
| `tool_choice` naming a function is accepted and ignored: the answer is plain text | fixture `tool-named`, chat checks | 0.40.19 | [17921](https://github.com/ollama/ollama/issues/17921), open. Ollama's documentation lists `tool_choice` as unsupported. |
| The same request at `temperature: 0` gives different output depending on what ran before (MLX runner) | [week 3](docs/week3-findings.md) | 0.40.19 | [16860](https://github.com/ollama/ollama/issues/16860), closed 2026-06-26; a maintainer explains it by prompt caching |
| Tool-call format in the prompt, and past calls, in a JSON layout instead of the model's | `--prompt-only`, most tool fixtures | 0.17.4, 0.17.5; fixed in 0.17.6 (`parity bisect` over 87 releases, v0.17.4 to v0.40.21, names 0.17.6 too; [week 11](docs/week11-findings.md)) | [14493](https://github.com/ollama/ollama/issues/14493), open |
| Reasoning not closed with `</think>` before a past tool call (thinking on) | fixture `tool-history-reasoning` | 0.17.4, 0.17.5; fixed in 0.17.6 (bisected in week 11, as the row above) | 14493 |
| With thinking off, the `<think>` block the template writes before an assistant tool-call turn that follows the last user message is left out, with or without reasoning in it | fixtures `tool-history-reasoning`, `tool-result-string`, `tool-result-parts` with `--reference-options '{"enable_thinking": false}'` | 0.40.19 | no issue found; open PR [18358](https://github.com/ollama/ollama/pull/18358) would make the renderer always write the block |
| Past reasoning is read only from the message field `reasoning`; sent as `reasoning_content` it is dropped | [week 4](docs/week4-findings.md) | 0.40.19 | [18534](https://github.com/ollama/ollama/issues/18534), open; fix proposed in PR 18635 |
| A conversation that ends with an assistant tool call gets no `<\|im_end\|>` and no new assistant turn | fixture `edge/tool-call-last` | every release tested, 0.17.4 to 0.40.19 | 14493 ("bug 4"). Servers disagree about this request; llama.cpp refuses it. |
| `<`, `>`, `&` in a tool definition become `\u003c`, `\u003e`, `\u0026` in the prompt | fixture `tool-description-html-chars` | 0.17.4 to 0.40.19 (source unchanged on `main` at a80c70c30) | no open issue found. PR [18237](https://github.com/ollama/ollama/pull/18237) for the same escaping in `api/types.go` was closed on 2026-09-04: the ordered-map library calls `json.Marshal` on values. [19877](https://github.com/ollama/ollama/issues/19877) is the output side of another renderer. Draft report: [docs/upstream](docs/upstream/ollama-new-issue-qwen35-escaping.md) |
| Object and list arguments of a past tool call are written without spaces, and escaped as above | fixture `tool-history-nested-args` | escaped: 0.17.4 to 0.40.19; without spaces: 0.17.6 to 0.40.19 (source unchanged on `main` at a80c70c30) | no open issue found; see PR 18237 above |
| The keys of a nested object in a past tool call's arguments are sorted alphabetically; the template keeps the client's order | no fixture yet (`tool-history-nested-args` happens to use sorted keys); [key-order.json](docs/evidence/ollama-escaping/key-order.json) | 0.40.19 | no report found |
| A nested `required` list inside a tool definition is dropped from the prompt | fixture `tool-nested-args`, [WATCH.md](WATCH.md) | 0.17.4 to 0.19.0; fixed in 0.20.0 (bisected, [week 11](docs/week11-findings.md)) | no report looked for (fixed) |
| JSON keys of tool definitions in a different order than the template (`required` before `properties`) | every tool fixture, as `warn` (inside a `fail` on 0.17.4 and 0.17.5) | 0.17.4 to 0.40.19 | not reported; not known to matter |

## llama.cpp

| What | Shown by | Releases | Upstream |
|---|---|---|---|
| Qwen 3.5: nothing found. All 13 core prompts equal the template's, text and token ids | `--reference` | 1.1.0 | |
| Qwen 3.5 0.8B (`ggml-org/Qwen3.5-0.8B-GGUF`, Q4_0): a difference of defaults, not a rendering fault. The model's chat template turns thinking off unless `enable_thinking` is true (the 4B template is the other way round), and the model card says the 0.8B model runs in non-thinking mode by default. llama.cpp with no option renders the generation prompt with thinking on (`<\|im_start\|>assistant\n<think>\n`); the template alone writes `<think>\n\n</think>\n\n`. With `--reference-options '{"enable_thinking": false}'` or `'{"enable_thinking": true}'` the option is sent to the server too, and all 13 prompts are equal, text and token ids | `parity check --prompt-only --reference`, 13 of 13 fail without `--reference-options`; [week 11](docs/week11-findings.md) | b13024 (official release, macOS) | not reported. The open llama.cpp issue [33743](https://github.com/ggml-org/llama.cpp/issues/33743) (2026-12-04, about another model's template) says the server passes `enable_thinking=true` whenever the request gives none, which would explain this; no issue about this model's default was found (searched 2026-12-06). Whether the default is intended is not known |
| Mistral 7B Instruct v0.3, a GGUF file from 2024 (bartowski, Q4_K_M), started with Mistral's chat template: the prompt has 1 to 6 extra space tokens (id 29473), one after each control token that is followed by a space. The output changed in 2 of 3 prompts tried | `--reference mistral:v3`, 11 of 11 fixtures; [week 7](docs/week7-findings.md) | 1.1.0 (build 12774) | not an open llama.cpp bug. Since PR [31986](https://github.com/ggml-org/llama.cpp/pull/31986) (merged 2026-11-25, in this build) the tokenizer acts on the `prepend_scheme` setting, which llama.cpp reads from the model file; converters write it since 2026-10-22, and this file is from 2024. `--override-kv tokenizer.ggml.metaspace.prepend_scheme=str:first` gives the reference ids on 11 of 11. Not reported to the converter; a note is drafted in [docs/upstream](docs/upstream/bartowski-mistral-7b-v0.3-gguf.md) |
| The same file as downloaded: its built-in template has user and assistant turns only. Tool definitions are left out of the prompt without an error; a conversation with a tool result gets HTTP 400 | `--reference mistral:v3`, 0 of 9 core fixtures | 1.1.0 | not a llama.cpp bug: the template comes from the file. A question about function calling on the file's page (2025-03-31) has no answer |
| Mistral 7B Instruct v0.3, prefilled answer: the start of the assistant's answer is appended to the prompt with no space (`[/INST]The`); Mistral's tokenizer and template put one (`[/INST] The`). With the `prepend_scheme` override one token differs (`The` for `▁The`); without it that token is equal (the added space hides the difference) and the fixture fails on the extra space token after `[INST]` instead. The chat route runs the same prompt | fixture `mistral/mistral-prefill`; [prefill.json](docs/evidence/mistral/prefill.json) | 1.1.0 | no report found (title searches for "prefill" in issues and pull requests). Not measured: whether the answer changes. One fixture on one model |
| With `--skip-chat-parsing` the tool call comes back as text in `content` | triage, [week 3](docs/week3-findings.md) | 1.1.0 | not a bug: the flag turns the output parser off |
| gpt-oss-20b (`ggml-org/gpt-oss-20b-GGUF`, MXFP4): a `tool_choice` that names a function is not applied. A call is forced, but to any offered tool: every answer to the one `tool-named` request called `get_weather` when `get_time` was named (one request at `temperature: 0`, repeated; 5 answers saved). The prompt is the same as with `auto`. In the source, the gpt-oss parser builds its grammar from every tool and does not read the named one | fixture `tool-named`, chat checks; [week 10](docs/week10-findings.md#why-tool-named-gets-the-wrong-tool) | 1.1.0 (build 12774); still present on build b13024 (2026-12-06, [week 11](docs/week11-findings.md)); the parser file is unchanged on `master` on 2026-12-05 | no issue of its own found. [33134](https://github.com/ggml-org/llama.cpp/issues/33134) (closed) is the same fault for Qwen 3.5, fixed in the qwen3-coder parser by PR [33701](https://github.com/ggml-org/llama.cpp/pull/33701), whose description names gpt-oss among the parsers that "use the same `foreach_function` loop". Not reported by this project. Qwen 3.5 4B on this build also ignored the name ([saved](docs/evidence/week10/tool-choice/qwen3.5-4b.txt)); that half is fixed from b12999, which `parity bisect` located and which matches PR 33701 ([week 11](docs/week11-findings.md)) |
| gpt-oss-20b: a tool result sent as a list of text parts is written as their joined text, as a JSON string; the chat template, rendered through transformers, writes the list as JSON | fixture `tool-result-parts`, `--reference` the template; [week 10](docs/week10-findings.md#prompt-parity-both-references) | 1.1.0 (build 12774) | not reported. Not shown to be a fault: OpenAI's harmony library also writes the joined text, without quotes |

## OpenAI references for gpt-oss

OpenAI's harmony library (`openai-harmony` 0.0.8), given the messages this tool's adapter builds from
a chat request, and the gpt-oss chat template on Hugging Face (`openai/gpt-oss-20b`, sha256
`a4c9919c...8146`), rendered through transformers 5.25.0, give different text for the same
conversation. Both come from OpenAI. No server is involved: `tools/harmony_vs_template.py` compares the two directly, on 7 of
the 14 core and edge fixtures they differ ([week 10](docs/week10-findings.md#3-harmony-against-the-hugging-face-template)).
With the GGUF file measured, llama.cpp's prompt equals the template's on 12 of 13 fixtures, so
`--reference harmony` reports these as `fail` on 6 core fixtures.
They are not shown to be a server bug.

| What | First line that differs, harmony then the template | Fixtures |
|---|---|---|
| The developer message: the template writes `\n\n` before `<\|end\|>` | line 9 of `system-prompt`: `...at most five words.<\|end\|><\|start\|>user...`; `...at most five words.` | 1 |
| Past tool calls: the template writes the content type `json`. The adapter gives harmony the content type `<\|constrain\|>json`, as the cookbook's rendered examples show it; the library writes whatever type it is given, so this row is a difference between the template and the cookbook, not the library's own choice | line 19 of `tool-history-reasoning`: `...commentary <\|constrain\|>json<\|message\|>...`; `...commentary json<\|message\|>...` | 5 |
| Tool results: the template writes them through `tojson`, so a string result gets quotes and escaped inner quotes, and a list of parts is written as JSON | line 21 of `tool-result-string`: `...<\|message\|>{"temperature_c": 22, "sky": "clear"}<\|end\|>...`; `...<\|message\|>"{\"temperature_c\": 22, ...}"<\|end\|>...` | 4 |
| Nested tool parameters: the template leaves out the field descriptions and runs the fields together; harmony writes each field on its own line | line 18 of `tool-nested-args`: `    // YYYY-MM-DD`; `date: ` | 2 |

The fixture counts overlap: a fixture can show more than one difference. Not reported to OpenAI.

One library version, one template file, 14 fixtures. Part of each difference may come from this tool's mapping or from transformers, not from OpenAI's files.

## Not measured

- Whether any prompt difference above changes what the model answers, beyond the two cases in [the week 5 write-up](docs/week5-writeup.md) and the three Mistral prompts of [week 7](docs/week7-findings.md).
- vLLM, SGLang, any hosted provider.
- gpt-oss on Ollama, and any gpt-oss file other than the one above.
- Mistral models on Ollama, and any Mistral GGUF file other than the one above.
