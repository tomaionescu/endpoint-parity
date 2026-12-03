# Known differences and bugs

What this tool has shown so far, each with the fixture that shows it and the
upstream report if there is one. Checked on 2026-12-03. "Open" and "closed"
are the upstream issue's state on that day.

A row here is something measured on one model family (Qwen 3.5, 4B) on one
machine. It is not a claim about other models.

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
| Nothing found: all 13 core prompts equal the template's, text and token ids | `--reference` | 1.1.0 | |
| With `--skip-chat-parsing` the tool call comes back as text in `content` | triage, [week 3](docs/week3-findings.md) | 1.1.0 | not a bug: the flag turns the output parser off |

## Not measured

- Whether any prompt difference above changes what the model answers, beyond the two cases in [the week 5 write-up](docs/week5-writeup.md).
- vLLM, SGLang, any hosted provider.
