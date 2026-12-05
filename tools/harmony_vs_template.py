"""Compare two references for gpt-oss with each other: OpenAI's harmony library and the chat template on Hugging Face.

    uv run --extra reference --extra harmony python tools/harmony_vs_template.py DIR docs/evidence/week10/harmony-vs-hf-template.json

DIR holds the gpt-oss-20b tokenizer files (tokenizer.json, tokenizer_config.json, special_tokens_map.json,
chat_template.jinja). No server is involved: harmony is the reference, the template stands where a server would.
The template always writes today's date; harmony is given the same date.
"""

import hashlib
import json
import sys
from importlib.metadata import version
from pathlib import Path

from endpoint_parity.cli import CORE
from endpoint_parity.fixture import load_dir
from endpoint_parity.parity import compare_prompts
from endpoint_parity.reference import HarmonyReference, Reference


def first_line_difference(want: str, got: str) -> dict:
    a, b = want.split("\n"), got.split("\n")
    i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return {"line": i + 1, "harmony": a[i] if i < len(a) else None, "hf_template": b[i] if i < len(b) else None}


def main(directory: Path, out: Path) -> None:
    harmony, template = HarmonyReference(), Reference(directory)
    rows = {}
    for fx in load_dir(CORE) + load_dir(CORE.parent / "edge"):
        try:
            got = template.prompt(fx)
        except Exception as err:  # the template refuses the conversation
            rows[fx.id] = {"outcome": "reference_error", "side": "hf_template", "error": f"{type(err).__name__}: {err}"}
            continue
        want = harmony.prompt(fx, date=harmony.server_date(got))
        outcome, detail = compare_prompts(want, got, messages=fx.messages, **harmony.context(fx))
        rows[fx.id] = {"outcome": outcome, "explain": detail.split("; ") if detail else []}
        if outcome != "pass":
            rows[fx.id]["first_differing_line"] = first_line_difference(want, got)
    template_file = directory / "chat_template.jinja"
    result = {"what": "harmony (reference) against the Hugging Face chat template of gpt-oss-20b (in the place of a server); "
                      "two references from the same vendor, no server involved",
              "openai_harmony": version("openai-harmony"),
              "transformers": version("transformers"),
              "chat_template_sha256": hashlib.sha256(template_file.read_bytes()).hexdigest(),
              "fixtures": rows}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    for name, row in rows.items():
        print(f"{name}: {row['outcome']}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
