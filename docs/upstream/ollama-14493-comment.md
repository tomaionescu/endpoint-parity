# Draft: comment for ollama/ollama issue 14493

Not posted. Toma posts it himself if he wants to. Before posting: read the
newest comments again, and rerun `tools/watch.py` on the newest release.

---

I compared what the `qwen3.5` renderer writes with what the chat template in
`Qwen/Qwen3.5-4B` writes, release by release, for the four bugs in the first
post. Prompts only, read with `_debug_render_only`; nothing was generated for
bugs 2 to 4, so the model cannot be the cause of a difference.

| | 0.17.4 | 0.17.5 | 0.17.6 | 0.17.7 | 0.30.7 | 0.40.19 |
|---|---|---|---|---|---|---|
| Bug 2: tool-call format in the prompt, and past calls, as JSON instead of `<function=...>` | present | present | fixed | fixed | fixed | fixed |
| Bug 3: no `</think>` before a past tool call (thinking on) | present | present | fixed | fixed | fixed | fixed |
| Bug 4: no `<\|im_end\|>` and no new assistant turn after a tool call | present | present | present | present | present | present |

Details that may help whoever picks this up:

- **Bug 4**, as the first post describes it (the last message is an assistant tool call and is treated as a prefill), is still present on 0.40.19; the line is now `model/renderers/qwen35.go` 291 on `main` at a80c70c30. It does not break the normal round trip: with a tool result after the call, every release I tested closes the turn and opens the new one. llama.cpp 1.1.0 answers a request that ends with a tool call with HTTP 400, "Cannot continue an assistant message that contains tool calls."
- **Thinking off.** With `reasoning_effort: none`, 0.40.19 leaves out the `<think>` block that transformers writes before an assistant tool-call turn that follows the last user message, with or without reasoning in it. Open PR #18358 touches this.
- **Bug 1 (penalties)** I could not test as written. On 0.40.19 both runners I could load (MLX, and a GGUF that `ollama ps` shows as `llamacpp`) apply `repeat_penalty` and `frequency_penalty`; `presence_penalty` changes the output at 100 but not at 2.0 for my prompt. The Go runner this issue blames is not in the 0.40.19 source tree, so this says nothing about 0.17.4.
- 0.17.4 to 0.17.7 also drop a nested `required` list from a tool definition; 0.30.7 does not.

What I did not test: any release between 0.17.7 and 0.30.7 or between 0.30.7 and 0.40.19; any model size other than 4B (the registry configuration of the 27B names the same renderer); whether the model answers better or worse. The old releases cannot load today's Qwen 3.5 files, so they rendered with a tiny stand-in model created with `RENDERER qwen3.5`. That shows what each release's renderer writes; it does not show which renderer the registry served in February.

So the later comments here that still see failures on current releases are probably not seeing bugs 2 or 3 as first described: on 0.30.7 and 0.40.19 the prompt has the `<function=...>` layout. The differences I still see in the prompt on 0.40.19 are smaller (escaped `<`, `>`, `&` and compact JSON in past arguments), and I did not measure any effect of them on answers.
