"""Say in words how a server's prompt differs from the reference prompt.

Every line is a fact about the two strings. Nothing here decides pass or fail.
"""

from __future__ import annotations

import difflib
import json
import os
import re

from .reference import first_difference

# Special tokens and tags, JSON \u escapes, words, runs of whitespace, single characters.
_PIECE = re.compile(r"<\|[^<>|]+\|>|</?[A-Za-z_][\w=.-]*>|\\u[0-9a-fA-F]{4}|\w+|\s+|.", re.S)
_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")
# Ordinary spacing only: str.split() would also drop control characters such as U+001F.
_SPACING = re.compile(r"[ \t\n\r\f\v]+")
_LIMIT = 8  # lines in one explanation
_GAP = 16  # characters
# difflib is cubic on sequences full of repeats (spaces, quotes, near-identical tool schemas).
# One comparison is bounded to this many element pairs, meant to stay under about a second (not measured).
_WORK = 250_000


def _short(text: str, width: int = 60) -> str:
    return repr(text if len(text) <= width else text[:width] + "...")


def _opcodes(a: list, b: list):
    return [op for op in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op[0] != "equal"]


def _starts(parts: list[str]) -> list[int]:
    out = [0]
    for part in parts:
        out.append(out[-1] + len(part))
    return out


def _hunks(want: str, got: str) -> list[tuple[int, str, str]] | None:
    """Every place the two strings differ: (offset in the reference, reference text, server text).

    Lines are compared first, then the pieces inside the lines that changed. Differences
    with less than _GAP equal characters between them are one difference, so a rewritten
    sentence is reported once and not word by word. None if too many lines differ to compare
    within _WORK.
    """
    lines_a, lines_b = want.splitlines(keepends=True), got.splitlines(keepends=True)
    # Lines equal at both ends need no comparing; what is left in the middle is what has to fit in _WORK.
    head = next((n for n, (x, y) in enumerate(zip(lines_a, lines_b)) if x != y), min(len(lines_a), len(lines_b)))
    tail = next((n for n, (x, y) in enumerate(zip(lines_a[:head - 1:-1] if head else lines_a[::-1],
                                                 lines_b[:head - 1:-1] if head else lines_b[::-1])) if x != y),
                min(len(lines_a), len(lines_b)) - head)
    if (len(lines_a) - head - tail) * (len(lines_b) - head - tail) > _WORK:
        return None
    at_a, at_b = _starts(lines_a), _starts(lines_b)
    spans = []  # [start in want, end in want, start in got, end in got]
    blocks = []
    for _, i1, i2, j1, j2 in _opcodes(lines_a[head:len(lines_a) - tail], lines_b[head:len(lines_b) - tail]):
        i1, i2, j1, j2 = i1 + head, i2 + head, j1 + head, j2 + head
        # The same number of lines changed on both sides: compare them pair by pair.
        pairs = zip(range(i1, i2), range(j1, j2)) if i2 - i1 == j2 - j1 else ()
        blocks += [(i, i + 1, j, j + 1) for i, j in pairs if lines_a[i] != lines_b[j]] or [(i1, i2, j1, j2)]
    for i1, i2, j1, j2 in blocks:
        text_a, text_b = want[at_a[i1]:at_a[i2]], got[at_b[j1]:at_b[j2]]
        a, b = _PIECE.findall(text_a), _PIECE.findall(text_b)
        if len(a) * len(b) > _WORK:
            # Too long to compare piece by piece: one difference, trimmed to where the two texts part.
            head = len(os.path.commonprefix([text_a, text_b]))
            tail = len(os.path.commonprefix([text_a[head:][::-1], text_b[head:][::-1]]))
            spans.append([at_a[i1] + head, at_a[i2] - tail, at_b[j1] + head, at_b[j2] - tail])
            continue
        in_a, in_b = _starts(a), _starts(b)
        spans += [[at_a[i1] + in_a[p1], at_a[i1] + in_a[p2], at_b[j1] + in_b[q1], at_b[j1] + in_b[q2]]
                  for _, p1, p2, q1, q2 in _opcodes(a, b)]
    merged = []
    for span in spans:
        if merged and span[0] - merged[-1][1] < _GAP:
            merged[-1][1], merged[-1][3] = span[1], span[3]
        else:
            merged.append(span)
    return [(s[0], want[s[0]:s[1]], got[s[2]:s[3]]) for s in merged]


def _texts(message: dict) -> list[str]:
    content = message.get("content")
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [part["text"] for part in content if isinstance(part, dict) and isinstance(part.get("text"), str)]
    return []


def explain(want: str, got: str, messages: list | None = None, markers: list | tuple = (),
            generation_prompt: str | None = None, bos: str | None = None) -> list[str]:
    """Lines describing how `got` (the server's prompt) differs from `want` (the reference prompt).

    `markers` are the model's special tokens, `generation_prompt` is what the template
    appends to open the assistant's turn, `bos` is the beginning-of-sequence token.
    """
    if want == got:
        return []
    lines = []
    if generation_prompt and want.endswith(generation_prompt) and not got.endswith(generation_prompt):
        tail = got[-len(generation_prompt) - 10:]
        if got.count(generation_prompt) < want.count(generation_prompt):
            lines.append(f"generation prompt missing: the reference ends with {generation_prompt!r}, the server's prompt ends with {tail!r}")
        else:
            lines.append(f"the reference ends with the generation prompt {generation_prompt!r}, the server's prompt ends with {tail!r}")
    for marker in markers:
        if marker and marker != bos and want.count(marker) != got.count(marker):
            lines.append(f"{marker} appears {want.count(marker)} times in the reference and {got.count(marker)} in the server's prompt")
    for number, message in enumerate(messages or [], 1):
        for text in _texts(message):
            if text.strip() and text in want and text not in got:
                lines.append(f"the content of message {number} ({message.get('role')}) is in the reference prompt "
                             "but not, as written, in the server's")
    if bos and got.startswith(bos + bos) and not want.startswith(bos + bos):
        lines.insert(0, f"double BOS at position 0: the server's prompt starts with {bos!r} twice")
        got = got.removeprefix(bos) if want.startswith(bos) else got
    elif bos and want.startswith(bos) != got.startswith(bos):
        lines.insert(0, f"BOS at position 0: the reference {'has' if want.startswith(bos) else 'does not have'} {bos!r}, "
                        f"the server's prompt {'has' if got.startswith(bos) else 'does not'}")
        want, got = want.removeprefix(bos), got.removeprefix(bos)
    if want == got:  # the BOS was the whole difference
        return lines
    hunks = _hunks(want, got)
    if hunks is None:
        return lines + [str(first_difference(want, got))]

    def line(offset: int) -> int:
        return want.count("\n", 0, offset) + 1

    escaped, spacing, other = {}, [], []
    for offset, a, b in hunks:
        if _ESCAPE.search(b) and _ESCAPE.sub(lambda m: chr(int(m[1], 16)), b) == a:
            for code in _ESCAPE.findall(b):
                escaped[chr(int(code, 16))] = "\\u" + code
        elif _SPACING.sub("", a) == _SPACING.sub("", b):
            spacing.append((offset, a, b))
        else:
            other.append((offset, a, b))
    if escaped:
        lines.append("the server writes " + ", ".join(f"{json.dumps(char)} as {code}" for char, code in sorted(escaped.items())))
    if spacing:
        offset, a, b = spacing[0]
        lines.append(f"whitespace differs; first on line {line(offset)}: reference has {_short(a)}, server has {_short(b)}")
    # The same text removed in one place and added in another: it moved, as a reordered JSON key does.
    # Where a comparison cuts the separators around a key is arbitrary, so they are left out of the match.
    def core(text: str) -> str:
        return text.strip(', "')

    moved = []
    for hunk in [h for h in other if not h[2] and core(h[1])]:
        twins = [h for h in other if not h[1] and core(h[2]) == core(hunk[1])]
        if twins:
            moved.append(hunk)
            other.remove(hunk)
            other.remove(min(twins, key=lambda h: abs(h[0] - hunk[0])))
    if moved:
        offset, a, _ = moved[0]
        lines.append(f"text is in a different place in {len(moved)} case(s) (for example a reordered JSON key); "
                     f"first: {_short(core(a))} from line {line(offset)} of the reference")
    room = max(1, _LIMIT - len(lines))
    for offset, a, b in other[:room]:
        lines.append(f"line {line(offset)}: reference has {_short(a)}, server has {_short(b)}")
    if len(other) > room:
        lines.append(f"and {len(other) - room} more differences")
    return lines
