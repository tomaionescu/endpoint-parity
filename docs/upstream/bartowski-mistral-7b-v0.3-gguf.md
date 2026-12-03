# Draft note for the page of a model file

Not posted. For the discussion page of `bartowski/Mistral-7B-Instruct-v0.3-GGUF`
on Hugging Face. To be posted by the author, in his own words, if he decides
to. Check first that the files there are still the ones from 2024-05-22, and
run a conversion before saying what a new one would contain: I only read the
converter's source.

---

Two things about these files with a current llama.cpp (build 12774), measured
on the Q4_K_M file (sha256 `1270d22c...e562b6`):

**1. The chat template in the file has no tool support.** It handles user and
assistant turns only. Tool definitions sent to `/v1/chat/completions` are left
out of the prompt without an error, and a conversation with a tool result gets
HTTP 400. Mistral's repository has a template with tools; starting the server
with it (`--chat-template-file`) works.

**2. The prompt gets extra space tokens.** With Mistral's template the prompt
text is right, but each control token that is followed by a space gets one
more token after it (id 29473):

```text
text         [INST] Reply with one short sentence ...
mistral      <s> [INST] ▁Rep ly ▁with ▁one ...
llama.cpp    <s> [INST] ▁ ▁Rep ly ▁with ▁one ...
```

11 of 11 test conversations differ from the ids of mistral-common 1.13.1 and
of transformers, by 1 to 6 tokens. In a small test the answer changed in 2 of
3 prompts at temperature 0.

llama.cpp's converter writes the tokenizer's `prepend_scheme` into the file
since 2026-10-22 (ggml-org/llama.cpp pull request 23343), and its tokenizer
acts on it since pull request 31986 (2026-11-25). These files are older and
have no `tokenizer.ggml.metaspace.prepend_scheme` key. This start gives the
same ids as Mistral's tokenizer on all 11:

```bash
llama-server -m Mistral-7B-Instruct-v0.3-Q4_K_M.gguf --jinja --chat-template-file chat_template.jinja --override-kv tokenizer.ggml.metaspace.prepend_scheme=str:first
```

A new conversion would probably fix both; I have not run one.
