"""Write hand-made, well-formed answers for the core fixtures into zoo/transcripts/clean.

They stand in for a perfect server until transcripts recorded from real runtimes
replace them (`parity check --record`). Run: python tools/synth_transcripts.py
"""

import json
from pathlib import Path


def call(i, name, **args):
    return {"id": f"call_zoo_{i}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


ANSWERS = {
    "plain-chat": "A clear daytime sky is blue.",
    "system-prompt": "Paris.",
    "tool-auto": [call(0, "get_weather", city="Paris")],
    "tool-required": [call(0, "get_weather", city="Berlin", unit="celsius")],
    "tool-named": [call(0, "get_time", city="Lisbon")],
    "tool-nested-args": [call(0, "create_event", title="Design review",
                              start={"date": "2027-01-14", "time": "10:30"},
                              attendees=[{"name": "Ana", "email": "ana@example.com"},
                                         {"name": "Luc", "email": "luc@example.com"}])],
    "tool-unicode-args": [call(0, "get_weather", city='Zürich "Altstadt" 東京')],
    "tool-result-string": "It is 22 °C and clear in Paris.",
    "tool-result-parts": "It is 22 °C and clear in Paris.",
    "tool-parallel": [call(0, "get_weather", city="Paris"), call(1, "get_weather", city="Rome")],
    "tool-description-html-chars": [call(0, "search", query="llama.cpp release notes")],
    "tool-history-nested-args": "It is 22 °C in Paris with a 9 km/h wind.",
    "tool-history-reasoning": "It is 22 °C in Paris.",
}

out = Path(__file__).parent.parent / "zoo" / "transcripts" / "clean"
out.mkdir(parents=True, exist_ok=True)
for fixture, answer in ANSWERS.items():
    text = isinstance(answer, str)
    message = {"role": "assistant", "content": answer if text else None}
    if not text:
        message["tool_calls"] = answer
    body = {"id": "chatcmpl-zoo", "object": "chat.completion", "model": "zoo",
            "choices": [{"index": 0, "message": message, "finish_reason": "stop" if text else "tool_calls"}]}
    transcript = {"fixture": fixture, "source": "synthetic", "nonstream": body, "stream": None}
    (out / f"{fixture}.json").write_text(json.dumps(transcript, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"wrote {len(ANSWERS)} transcripts to {out}")
