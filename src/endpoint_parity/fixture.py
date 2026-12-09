"""Fixture files: one YAML file describes one request and what a correct server returns."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

MODES = ("nonstream", "stream")
TOOL_CALL = ("required", "likely", "none")
_KEYS = {"id", "description", "messages", "tools", "tool_choice", "max_tokens", "modes", "expect"}
_EXPECT_KEYS = {"tool_call", "tool_name", "content_contains"}


class FixtureError(ValueError):
    pass


@dataclass(frozen=True)
class Fixture:
    id: str
    description: str
    messages: list
    tools: list
    tool_choice: object
    max_tokens: int
    modes: tuple
    # tool_call: "required" (no call is a failure when tool_choice forces one and the
    # answer was not cut off, else inconclusive; see checks.py), "likely" (no call is
    # inconclusive, the model may decline) or "none" (the answer is text).
    expect: dict

    def body(self, model: str, stream: bool, temperature: float = 0, seed: int = 0) -> dict:
        body = {
            "model": model,
            "messages": self.messages,
            "max_tokens": self.max_tokens,
            "temperature": temperature,
            "seed": seed,
            "stream": stream,
        }
        if self.tools:
            body["tools"] = self.tools
        if self.tool_choice is not None:
            body["tool_choice"] = self.tool_choice
        return body

    def tool_schema(self, name: str) -> dict | None:
        for tool in self.tools:
            if tool["function"]["name"] == name:
                return tool["function"].get("parameters")
        return None


def load(path: Path) -> Fixture:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise FixtureError(f"{path}: not a mapping")
    unknown = set(raw) - _KEYS
    if unknown:
        raise FixtureError(f"{path}: unknown keys {sorted(unknown)}")
    for key in ("id", "description", "messages"):
        if not raw.get(key):
            raise FixtureError(f"{path}: missing {key}")
    if raw["id"] != path.stem:
        raise FixtureError(f"{path}: id {raw['id']!r} must match the file name")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", raw["id"]):  # ids go into report tables and file names
        raise FixtureError(f"{path}: id {raw['id']!r} may only have letters, digits, '.', '_' and '-'")
    tools = raw.get("tools") or []
    for tool in tools:
        if tool.get("type") != "function" or not tool.get("function", {}).get("name"):
            raise FixtureError(f"{path}: every tool needs type 'function' and a function name")
    expect = dict(raw.get("expect") or {})
    unknown = set(expect) - _EXPECT_KEYS
    if unknown:
        raise FixtureError(f"{path}: unknown expect keys {sorted(unknown)}")
    expect.setdefault("tool_call", "none")
    if expect["tool_call"] not in TOOL_CALL:
        raise FixtureError(f"{path}: expect.tool_call must be one of {TOOL_CALL}")
    if expect["tool_call"] != "none" and not tools:
        raise FixtureError(f"{path}: expects a tool call but offers no tools")
    # An empty list means prompt parity only: no chat request is sent.
    modes = MODES if raw.get("modes") is None else tuple(raw["modes"])
    if set(modes) - set(MODES):
        raise FixtureError(f"{path}: modes must be a subset of {MODES}")
    return Fixture(
        id=raw["id"],
        description=raw["description"],
        messages=raw["messages"],
        tools=tools,
        tool_choice=raw.get("tool_choice"),
        max_tokens=int(raw.get("max_tokens", 1024)),
        modes=modes,
        expect=expect,
    )


def load_dir(directory: Path) -> list[Fixture]:
    paths = sorted(directory.glob("*.yaml"))
    if not paths:
        raise FixtureError(f"{directory}: no .yaml fixtures found")
    fixtures = []
    for path in paths:
        try:
            fixtures.append(load(path))
        except FixtureError:
            raise
        except (yaml.YAMLError, OSError, UnicodeDecodeError, AttributeError, TypeError, ValueError, KeyError, RecursionError) as err:
            raise FixtureError(f"{path}: malformed fixture: {err}") from err
    return fixtures
