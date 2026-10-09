"""The line model and the normalisation the edit cascade matches on
(INTERFACES.md section 21, stage 2).

A file is a list of `Line`s, each a body plus the terminator it had, so the
cascade can match on bodies and write back exactly the terminators the file
used. Normalisation turns a body into what the model most plausibly meant
when it typed it: trailing whitespace dropped, smart quotes straightened,
interior tabs collapsed, and indentation measured in columns with a tab
worth one indentation unit of the file, so a block copied with tabs into a
space-indented file (or re-indented by a level) still lines up.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

DEFAULT_UNIT = 4
_EOL_RE = re.compile(r"\r\n|\r|\n")
#: Characters a model substitutes for ASCII while copying: curly double and
#: single quotes, and the non-breaking space.
SMART_CHARS = str.maketrans({
    "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
    " ": " ",
})
_INTERIOR_TABS = re.compile(r"[ \t]*\t[ \t]*")   # any whitespace run that holds a tab becomes one space


@dataclass(slots=True)
class Line:
    body: str   # the text without its terminator
    eol: str    # "\r\n", "\n", "\r", or "" for a last line that has none


def split_lines(text: str) -> list[Line]:
    """`text` as lines with their own terminators; "" is no lines at all, and
    a final line without a terminator keeps `eol=""`."""
    out: list[Line] = []
    pos = 0
    for match in _EOL_RE.finditer(text):
        out.append(Line(text[pos:match.start()], match.group()))
        pos = match.end()
    if pos < len(text):
        out.append(Line(text[pos:], ""))
    return out


def join_lines(lines: list[Line]) -> str:
    return "".join(line.body + line.eol for line in lines)


def line_number(text: str, pos: int) -> int:
    """The 1-based line that offset `pos` of `text` falls on."""
    return len(_EOL_RE.findall(text, 0, pos)) + 1


def dominant_eol(lines: list[Line]) -> str:
    """The terminator most lines use; LF when the file has none."""
    counts = Counter(line.eol for line in lines if line.eol)
    if not counts:
        return "\n"
    return max(counts, key=lambda eol: (counts[eol], eol == "\n"))


def uniform_eol(lines: list[Line]) -> str | None:
    """The one terminator every terminated line uses, or None when mixed."""
    kinds = {line.eol for line in lines if line.eol}
    return kinds.pop() if len(kinds) == 1 else None


def with_eol(text: str, eol: str) -> str:
    """`text` with every terminator rewritten to `eol`."""
    return _EOL_RE.sub(eol, text)


# --- indentation ------------------------------------------------------------------------

def leading_ws(body: str) -> str:
    return body[:len(body) - len(body.lstrip(" \t"))]


def uses_tabs(bodies: list[str]) -> bool:
    """True when more indented lines start with a tab than with spaces."""
    tabs = spaces = 0
    for body in bodies:
        ws = leading_ws(body)
        if not ws or not body.strip():
            continue
        if ws[0] == "\t":
            tabs += 1
        else:
            spaces += 1
    return tabs > spaces


def indent_unit(bodies: list[str]) -> int:
    """The indentation step of space-indented lines: the most common
    positive difference between consecutive non-blank lines, smallest on a
    tie; `DEFAULT_UNIT` when there is nothing to measure."""
    steps: Counter[int] = Counter()
    previous: int | None = None
    for body in bodies:
        if not body.strip():
            continue
        ws = leading_ws(body)
        if "\t" in ws:
            previous = None
            continue
        if previous is not None and len(ws) > previous:
            steps[len(ws) - previous] += 1
        previous = len(ws)
    if not steps:
        return DEFAULT_UNIT
    return min(steps, key=lambda step: (-steps[step], step))


def columns(ws: str, unit: int) -> int:
    """Leading whitespace as columns, a tab counting as `unit`."""
    return sum(unit if ch == "\t" else 1 for ch in ws)


def render_indent(cols: int, *, unit: int, tabs: bool) -> str:
    cols = max(cols, 0)
    if tabs and unit > 0:
        return "\t" * (cols // unit) + " " * (cols % unit)
    return " " * cols


# --- normalised form --------------------------------------------------------------------

@dataclass(slots=True)
class Norm:
    cols: int    # indentation in columns; 0 for a blank line
    body: str    # stripped both sides, quotes straightened, interior tabs collapsed to one space
    blank: bool


def normalise(bodies: list[str], unit: int) -> list[Norm]:
    out: list[Norm] = []
    for body in bodies:
        stripped = body.strip(" \t\f\v")
        if not stripped:
            out.append(Norm(0, "", True))
            continue
        core = _INTERIOR_TABS.sub(" ", stripped.translate(SMART_CHARS))
        out.append(Norm(columns(leading_ws(body), unit), core, False))
    return out


def first_text(norms: list[Norm]) -> int:
    """Index of the first non-blank normalised line, or -1."""
    for i, norm in enumerate(norms):
        if not norm.blank:
            return i
    return -1


def reindent(bodies: list[str], *, delta: int, unit: int, tabs: bool) -> list[str]:
    """`bodies` shifted by `delta` columns and rendered in the target's
    indentation style; blank lines come back empty."""
    out: list[str] = []
    for body in bodies:
        if not body.strip():
            out.append("")
            continue
        ws = leading_ws(body)
        out.append(render_indent(columns(ws, unit) + delta, unit=unit, tabs=tabs) + body[len(ws):])
    return out
