"""The reference prompt: what the model's own tokenizer files say a request should become.

Uses the transformers library with the tokenizer and chat template the model's
authors published. Needs the optional `reference` extra; no weights, no GPU.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path

from .fixture import Fixture


@dataclass
class Difference:
    """First place where two sequences differ, with what each side has there."""

    index: int
    expected: str
    actual: str

    def __str__(self) -> str:
        return f"first difference at {self.index}: reference has {self.expected!r}, server has {self.actual!r}"


def first_difference(expected, actual, context: int = 40, show=lambda part: part) -> Difference | None:
    """Compare two strings or two token lists. `show` turns a slice into text for the report."""
    if expected == actual:
        return None
    i = next((k for k, (a, b) in enumerate(zip(expected, actual)) if a != b), min(len(expected), len(actual)))
    start = max(0, i - context // 4)
    return Difference(i, show(expected[start : i + context]), show(actual[start : i + context]))


def normalise(messages: list) -> list:
    """Bring OpenAI-format messages to what chat templates are written for.

    The API sends tool-call arguments as a JSON string; templates iterate over them
    as a mapping. vLLM and llama.cpp make the same conversion before rendering.
    """
    messages = copy.deepcopy(messages)
    for message in messages:
        for call in message.get("tool_calls") or []:
            arguments = call.get("function", {}).get("arguments")
            if isinstance(arguments, str):
                try:
                    call["function"]["arguments"] = json.loads(arguments)
                except json.JSONDecodeError:
                    pass
    return messages


class Reference:
    def __init__(self, directory: Path, **template_options):
        try:
            from transformers import AutoTokenizer
        except ImportError as err:
            raise ValueError("prompt parity needs the reference extra: pip install 'endpoint-parity[reference]'") from err
        reserved = sorted({"conversation", "tools", "add_generation_prompt", "continue_final_message", "tokenize"}
                          & template_options.keys())
        if reserved:
            raise ValueError(f"reference options cannot set {', '.join(reserved)}: the tool sets these itself")
        self.tokenizer = AutoTokenizer.from_pretrained(str(directory), local_files_only=True)
        # For example enable_thinking=False; also sent to the server's render route.
        self.template_options = template_options

    def prompt(self, fx: Fixture) -> str:
        # A final assistant message is a prefill: servers continue it instead of opening a new turn.
        prefill = fx.messages[-1].get("role") == "assistant"
        return self.tokenizer.apply_chat_template(
            normalise(fx.messages),
            tools=fx.tools or None,
            add_generation_prompt=not prefill,
            continue_final_message=prefill,
            tokenize=False,
            **self.template_options,
        )

    def tokens(self, text: str) -> list[int]:
        # The template already wrote every special token, so none are added here.
        return self.tokenizer(text, add_special_tokens=False)["input_ids"]

    def show(self, tokens: list[int]) -> str:
        return " ".join(repr(piece) for piece in self.tokenizer.convert_ids_to_tokens(tokens))
