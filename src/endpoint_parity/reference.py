"""The reference prompt: what the model's own tokenizer files say a request should become.

Uses the transformers library with the tokenizer and chat template the model's
authors published. Needs the optional `reference` extra; no weights, no GPU.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from datetime import date as _date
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


# A function-style block ends at </function></tool_call>, so a value may itself contain "</tool_call>".
_BLOCK = re.compile(r"<tool_call>\n(<function=.*?</function>|.*?)\n</tool_call>", re.S)
# Exactly the line breaks the template writes; a parameter ends where the next one starts or the body ends.
_FUNCTION = re.compile(r"<function=([^>\s]+)>\n(.*)</function>", re.S)
_PARAMETER = re.compile(r"<parameter=([^>\s]+)>\n(.*?)\n</parameter>\n(?=<parameter=|\Z)", re.S)
# Templates write these values with Python's str().
_PYTHON = {"True": True, "False": False, "None": None}


def _not_json(name: str):
    raise ValueError(f"{name} is not JSON")  # Python's json accepts NaN and Infinity


def _wants_string(schema) -> bool:
    if not isinstance(schema, dict):
        return False
    kind = schema.get("type")
    return kind == "string" or (isinstance(kind, list) and "string" in kind) or (
        kind is None and bool(schema.get("enum")) and all(isinstance(x, str) for x in schema["enum"]))


def parse_tool_calls(text: str, tools: list, layout: str) -> tuple[list[dict], list[str]]:
    """Read the tool calls a model wrote as text. Returns (calls, problems).

    Each call is {"name": str, "arguments": dict}. `layout` is what the model's template
    teaches inside <tool_call> blocks: "function" (<function=name> with <parameter=key>
    blocks) or "json" (an object with "name" and "arguments"). Nothing else is accepted:
    a call in a layout the template did not teach is the model's mistake.
    shortcut: other families (Mistral, Llama, DeepSeek, GLM) are not parsed, add them when a fixture model needs one.
    """
    if "</think>" in text:
        text = text.split("</think>", 1)[1]  # a call the model only thought about is not a call
    if len(text) > 20_000:
        # shortcut: the patterns below are quadratic on unclosed blocks, replace them with a str.find scan if a real call can be longer.
        return [], ["the text is too long to read for tool calls"]
    schemas = {t["function"]["name"]: t["function"].get("parameters") or {} for t in tools or []}
    calls, problems = [], []
    if "tool_call>" in _BLOCK.sub("", text):
        problems.append("a <tool_call> block is not closed")
    for body in _BLOCK.findall(text):
        try:
            if layout == "function":
                function = _FUNCTION.fullmatch(body)
                if not function:
                    raise ValueError
                name = function[1]
                properties = (schemas.get(name) or {}).get("properties") or {}
                arguments = {}
                for key, value in _PARAMETER.findall(function[2]):
                    # The text does not say whether 22 is a number or a string; the tool's schema does.
                    if not _wants_string(properties.get(key)):
                        try:
                            value = _PYTHON[value] if value in _PYTHON else json.loads(value, parse_constant=_not_json)
                        except (ValueError, RecursionError):
                            pass
                    arguments[key] = value
                if _PARAMETER.sub("", function[2]):
                    problems.append(f"text outside the parameters of the call to {name!r}")
            else:
                call = json.loads(body, parse_constant=_not_json)
                name, arguments = call["name"], call["arguments"]
                if not isinstance(name, str) or not isinstance(arguments, dict):
                    raise TypeError
        except (ValueError, KeyError, TypeError, RecursionError):
            problems.append(f"a <tool_call> block that is not a call in the template's layout: {body.strip()[:60]!r}")
            continue
        calls.append({"name": name, "arguments": arguments})
    return calls, problems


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
        # The call layout this template teaches, if parse_tool_calls can read it.
        template = str(self.tokenizer.chat_template or "")
        self.call_layout = None
        if "<tool_call>" in template:
            self.call_layout = "function" if "<function=" in template else "json" if '"arguments"' in template else None

    def prompt(self, fx: Fixture, **overrides) -> str:
        # A final assistant message is a prefill: servers continue it instead of opening a new turn.
        # One that holds a tool call is finished: llama.cpp refuses to continue it, transformers refuses
        # when its content is null and otherwise continues the text and leaves the call out.
        last = fx.messages[-1]
        prefill = last.get("role") == "assistant" and not last.get("tool_calls")
        settings = {"add_generation_prompt": not prefill, "continue_final_message": prefill, **overrides}
        return self.tokenizer.apply_chat_template(
            normalise(fx.messages), tools=fx.tools or None, tokenize=False, **settings, **self.template_options)

    def context(self, fx: Fixture) -> dict:
        """What explain() needs to word a difference: special tokens, BOS and the generation prompt."""
        generation_prompt = None
        try:
            closed = self.prompt(fx, add_generation_prompt=False, continue_final_message=False)
            opened = self.prompt(fx, add_generation_prompt=True, continue_final_message=False)
            if opened.startswith(closed):
                generation_prompt = opened[len(closed):] or None
        except Exception:  # the wording gets less specific, the verdict does not change
            pass
        return {"markers": sorted(self.tokenizer.get_added_vocab()), "bos": self.tokenizer.bos_token,
                "generation_prompt": generation_prompt}

    def tokens(self, text: str) -> list[int]:
        # The template already wrote every special token, so none are added here.
        return self.tokenizer(text, add_special_tokens=False)["input_ids"]

    def show(self, tokens: list[int]) -> str:
        return " ".join(repr(piece) for piece in self.tokenizer.convert_ids_to_tokens(tokens))


class MistralReference:
    """Mistral's own tokenizer, mistral-common, as the reference. It gives token ids, not a prompt string.

    Mistral trains its models on these ids; the Jinja templates published next to the weights are
    written to match them. So a server is compared by the ids its own tokenizer makes of its prompt.
    """

    template_options: dict = {}
    # shortcut: triage cannot read Mistral's [TOOL_CALLS] layout, add it when a Mistral server returns a call as text.
    call_layout = None
    VERSIONS = {"v1": ("v1", {}), "v2": ("v2", {}), "v3": ("v3", {}), "v3-tekken": ("v3", {"is_tekken": True}),
                "v7": ("v7", {})}

    def __init__(self, name: str):
        try:
            from mistral_common.tokens.tokenizers.mistral import MistralTokenizer
        except ImportError as err:
            raise ValueError("a mistral reference needs the mistral extra: pip install 'endpoint-parity[mistral]'") from err
        if name in self.VERSIONS:
            maker, options = self.VERSIONS[name]
            self.tokenizer = getattr(MistralTokenizer, maker)(**options)
        elif Path(name).is_file():
            if Path(name).suffix == ".model":
                # mistral-common takes the version from the file name and reads a bare tokenizer.model as v1.
                raise ValueError(f"mistral:{name}: the file name has no version, so it would be read as v1; "
                                 f"give the version (mistral:v3) or a file named like tokenizer.model.v3")
            try:
                self.tokenizer = MistralTokenizer.from_file(name)
            except Exception as err:  # the library raises its own types for a file it cannot read
                raise ValueError(f"mistral:{name}: {type(err).__name__}: {err}") from err
        else:
            raise ValueError(f"mistral:{name} is neither a tokenizer file nor one of {', '.join(self.VERSIONS)}")

    def ids(self, fx: Fixture) -> list[int]:
        from mistral_common.protocol.instruct.request import ChatCompletionRequest
        last = fx.messages[-1]
        prefill = last.get("role") == "assistant" and not last.get("tool_calls")  # as Reference.prompt does
        request = ChatCompletionRequest.from_openai(messages=copy.deepcopy(fx.messages), tools=copy.deepcopy(fx.tools) or None,
                                                    continue_final_message=prefill)
        return self.tokenizer.encode_chat_completion(request).tokens

    def show(self, tokens: list[int]) -> str:
        def piece(token: int) -> str:
            try:
                return repr(self.tokenizer.instruct_tokenizer.tokenizer.id_to_piece(token))
            except Exception:  # a server id the reference vocabulary does not have (another model's tokenizer)
                return f"<id {token}>"
        return " ".join(piece(token) for token in tokens)


def _harmony_text(content) -> str:
    """A message's content as harmony takes it: text only."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list) and all(isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str)
                                         for p in content):
        return "".join(p["text"] for p in content)
    raise ValueError("harmony takes text content only")


class HarmonyReference:
    """OpenAI's harmony renderer (openai-harmony) as the reference for gpt-oss. Text first, then token ids."""

    # shortcut: triage cannot read a harmony call left as text, add it when a server is seen doing that.
    call_layout = None
    EFFORTS = ("low", "medium", "high")
    _DATE = re.compile(r"\nCurrent date: (\d{4}-\d{2}-\d{2})\n")

    def __init__(self, reasoning_effort: str = "medium"):
        try:
            import openai_harmony
        except ImportError as err:
            raise ValueError("a harmony reference needs the harmony extra: pip install 'endpoint-parity[harmony]'") from err
        if reasoning_effort not in self.EFFORTS:
            raise ValueError(f"reasoning_effort must be one of {', '.join(self.EFFORTS)}, not {reasoning_effort!r}")
        self.h = openai_harmony
        self.effort = reasoning_effort
        self._ids = {}  # rendered text -> the ids harmony rendered it as
        # Sent to llama.cpp's render route as chat_template_kwargs; medium is both sides' default.
        self.template_options = {} if reasoning_effort == "medium" else {"reasoning_effort": reasoning_effort}
        try:
            self.encoding = openai_harmony.load_harmony_encoding(openai_harmony.HarmonyEncodingName.HARMONY_GPT_OSS)
        except Exception as err:  # HarmonyError when the vocabulary cannot be downloaded or read
            raise ValueError("harmony: cannot load the o200k vocabulary (downloaded once, 3.6 MB, or read from "
                             f"$TIKTOKEN_ENCODINGS_BASE): {err}") from err

    def prompt(self, fx: Fixture, date: str | None = None) -> str:
        h = self.h
        system = h.SystemContent.new().with_reasoning_effort(h.ReasoningEffort(self.effort.capitalize()))
        if date:
            system = system.with_conversation_start_date(date)
        out = [h.Message.from_role_and_content(h.Role.SYSTEM, system)]
        messages = fx.messages
        developer, instructions = h.DeveloperContent.new(), messages[0].get("role") in ("system", "developer")
        if instructions:  # what harmony calls the developer message is the API's system prompt
            developer = developer.with_instructions(_harmony_text(messages[0].get("content")))
            messages = messages[1:]
        if fx.tools:
            developer = developer.with_function_tools([
                h.ToolDescription.new(t["function"]["name"], t["function"].get("description") or "", t["function"].get("parameters"))
                for t in fx.tools])
        if instructions or fx.tools:
            out.append(h.Message.from_role_and_content(h.Role.DEVELOPER, developer))
        names, last = {}, None  # tool_call_id -> function name; the last call's name
        for at, message in enumerate(messages):
            role, text = message.get("role"), _harmony_text(message.get("content"))
            if role == "user":
                out.append(h.Message.from_role_and_content(h.Role.USER, text))
            elif role == "assistant":
                calls = message.get("tool_calls") or []
                if text and calls:
                    raise ValueError("an assistant message with both text and tool calls has no single harmony channel")
                if not calls and at == len(messages) - 1:
                    raise ValueError("harmony cannot continue a final assistant message (a prefill)")
                reasoning = message.get("reasoning_content") or message.get("reasoning") or message.get("thinking")
                if reasoning:
                    out.append(h.Message.from_role_and_content(h.Role.ASSISTANT, reasoning).with_channel("analysis"))
                for call in calls:
                    last, arguments = call["function"]["name"], call["function"]["arguments"]
                    names[call.get("id")] = last
                    if not isinstance(arguments, str):
                        arguments = json.dumps(arguments, ensure_ascii=False)
                    # The arguments as sent: harmony's content is text. <|constrain|>json as in the cookbook's rendered calls.
                    out.append(h.Message.from_role_and_content(h.Role.ASSISTANT, arguments).with_channel("commentary")
                               .with_recipient("functions." + last).with_content_type("<|constrain|>json"))
                if not calls:
                    out.append(h.Message.from_role_and_content(h.Role.ASSISTANT, text).with_channel("final"))
            elif role == "tool":
                call_id = message.get("tool_call_id")
                name = last if call_id is None else names.get(call_id)
                if name is None:
                    raise ValueError("a tool message with no earlier tool call" + ("" if call_id is None else f" of id {call_id!r}"))
                out.append(h.Message.from_author_and_content(h.Author.new(h.Role.TOOL, "functions." + name), text)
                           .with_channel("commentary").with_recipient("assistant"))
            else:
                raise ValueError(f"a {role!r} message after the first message has no place in harmony")
        ids = self.encoding.render_conversation_for_completion(h.Conversation.from_messages(out), h.Role.ASSISTANT)
        text = self.encoding.decode_utf8(ids)
        self._ids[text] = ids
        return text

    def server_date(self, prompt: str) -> str | None:
        """The date in the server's system message, if it is a real date."""
        found = self._DATE.search(prompt.split("<|end|>", 1)[0])
        try:
            return found and _date.fromisoformat(found[1]).isoformat()
        except ValueError:
            return None

    def context(self, fx: Fixture) -> dict:
        return {"markers": sorted(self.encoding.special_tokens_set), "bos": None, "generation_prompt": "<|start|>assistant"}

    def tokens(self, text: str) -> list[int]:
        # The rendered ids, not the text encoded again: a user who types "<|end|>" gets it as text, not as the marker.
        return self._ids.get(text) or self.encoding.encode(text, allowed_special="all")

    def show(self, tokens: list[int]) -> str:
        def piece(token: int) -> str:
            try:
                return repr(self.encoding.decode([token]))
            except Exception:  # an id outside the vocabulary
                return f"<id {token}>"
        return " ".join(piece(token) for token in tokens)

