# Known differences and bugs

What this tool has shown so far, each with the fixture that shows it and the
upstream report if there is one. Checked on 2026-12-03. "Open" and "closed"
are the upstream issue's state on that day.

A row here is something measured on one model on one machine: Qwen 3.5 4B,
or where the row says so, one GGUF file of Mistral 7B Instruct v0.3. It is not
a claim about other models or other files.

## Ollama

| What | Shown by | Releases | Upstream |
|---|---|---|---|
| `tool_choice` naming a function is accepted and ignored: the answer is plain text | fixture `tool-named`, chat checks | 0.40.19 | [17921](https://github.com/ollama/ollama/issues/17921), open. Ollama's documentation lists `tool_choice` as unsupported. |
| The same request at `temperature: 0` gives different output depending on what ran before (MLX runner) | [week 3](docs/week3-findings.md) | 0.40.19 | [16860](https://github.com/ollama/ollama/issues/16860), closed 2026-06-26; a maintainer explains it by prompt caching |
| Tool-call format in the prompt, and past calls, in a JSON layout instead of the model's | `--prompt-only`, most tool fixtures | 0.17.4, 0.17.5; fixed in 0.17.6 | [14493](https://github.com/ollama/ollama/issues/14493), open |
| Reasoning not closed with `</think>` before a past tool call (thinking on) | fixture `tool-history-reasoning` | 0.17.4, 0.17.5; fixed in 0.17.6 | 14493 |
| With thinking off, the `<think>` block the template writes before an assistant tool-call turn that follows the last user message is left out, with or without reasoning in it | fixtures `tool-history-reasoning`, `tool-result-string`, `tool-result-parts` with `--reference-options '{"enable_thinking": false}'` | 0.40.19 | no issue found; open PR [18358](https://github.com/ollama/ollama/pull/18358) would make the renderer always write the block |
| Past reasoning is read only from the message field `reasoning`; sent as `reasoning_content` it is dropped | [week 4](docs/week4-findings.md) | 0.40.19 | [18534](https://github.com/ollama/ollama/issues/18534), open; fix proposed in PR 18635 |
| A conversation that ends with an assistant tool call gets no `<\|im_end\|>` and no new assistant turn | fixture `edge/tool-call-last` | every release tested, 0.17.4 to 0.40.19 | 14493 ("bug 4"). Servers disagree about this request; llama.cpp refuses it. |
| `<`, `>`, `&` in a tool definition become `\u003c`, `\u003e`, `\u0026` in the prompt | fixture `tool-description-html-chars` | 0.17.4 to 0.40.19 (source unchanged on `main` at a80c70c30) | no open issue found. PR [18237](https://github.com/ollama/ollama/pull/18237) for the same escaping in `api/types.go` was closed on 2026-09-04: the ordered-map library calls `json.Marshal` on values. [19877](https://github.com/ollama/ollama/issues/19877) is the output side of another renderer. Draft report: [docs/upstream](docs/upstream/ollama-new-issue-qwen35-escaping.md) |
| Object and list arguments of a past tool call are written without spaces, and escaped as above | fixture `tool-history-nested-args` | escaped: 0.17.4 to 0.40.19; without spaces: 0.17.6 to 0.40.19 (source unchanged on `main` at a80c70c30) | no open issue found; see PR 18237 above |
| The keys of a nested object in a past tool call's arguments are sorted alphabetically; the template keeps the client's order | no fixture yet (`tool-history-nested-args` happens to use sorted keys); [key-order.json](docs/evidence/ollama-escaping/key-order.json) | 0.40.19 | no report found |
| A nested `required` list inside a tool definition is dropped from the prompt | fixture `tool-nested-args`, [WATCH.md](WATCH.md) | 0.17.4 to 0.17.7; not in 0.30.7 | no report looked for (fixed) |
| JSON keys of tool definitions in a different order than the template (`required` before `properties`) | every tool fixture, as `warn` (inside a `fail` on 0.17.4 and 0.17.5) | 0.17.4 to 0.40.19 | not reported; not known to matter |

## llama.cpp

| What | Shown by | Releases | Upstream |
|---|---|---|---|
| Qwen 3.5: nothing found. All 13 core prompts equal the template's, text and token ids | `--reference` | 1.1.0 | |
| Mistral 7B Instruct v0.3, a GGUF file from 2024 (bartowski, Q4_K_M), started with Mistral's chat template: the prompt has 1 to 6 extra space tokens (id 29473), one after each control token that is followed by a space. The output changed in 2 of 3 prompts tried | `--reference mistral:v3`, 11 of 11 fixtures; [week 7](docs/week7-findings.md) | 1.1.0 (build 12774) | not an open llama.cpp bug. Since PR [31986](https://github.com/ggml-org/llama.cpp/pull/31986) (merged 2026-11-25, in this build) the tokenizer acts on the `prepend_scheme` setting, which llama.cpp reads from the model file; converters write it since 2026-10-22, and this file is from 2024. `--override-kv tokenizer.ggml.metaspace.prepend_scheme=str:first` gives the reference ids on 11 of 11. Not reported to the converter; a note is drafted in [docs/upstream](docs/upstream/bartowski-mistral-7b-v0.3-gguf.md) |
| The same file as downloaded: its built-in template has user and assistant turns only. Tool definitions are left out of the prompt without an error; a conversation with a tool result gets HTTP 400 | `--reference mistral:v3`, 0 of 9 core fixtures | 1.1.0 | not a llama.cpp bug: the template comes from the file. A question about function calling on the file's page (2025-03-31) has no answer |
| Mistral 7B Instruct v0.3, prefilled answer: the start of the assistant's answer is appended to the prompt with no space (`[/INST]The`); Mistral's tokenizer and template put one (`[/INST] The`). With the `prepend_scheme` override one token differs (`The` for `▁The`); without it that token is equal (the added space hides the difference) and the fixture fails on the extra space token after `[INST]` instead. The chat route runs the same prompt | fixture `mistral/mistral-prefill`; [prefill.json](docs/evidence/mistral/prefill.json) | 1.1.0 | no report found (title searches for "prefill" in issues and pull requests). Not measured: whether the answer changes. One fixture on one model |
| With `--skip-chat-parsing` the tool call comes back as text in `content` | triage, [week 3](docs/week3-findings.md) | 1.1.0 | not a bug: the flag turns the output parser off |

## Not measured

- Whether any prompt difference above changes what the model answers, beyond the two cases in [the week 5 write-up](docs/week5-writeup.md) and the three Mistral prompts of [week 7](docs/week7-findings.md).
- vLLM, SGLang, any hosted provider.
- Mistral models on Ollama, and any Mistral GGUF file other than the one above.
