"""The words of the dashboard's pages, read from their source the way the page itself finds them.

``advisor/web/js/i18n.js`` puts a page into the reader's language as it is drawn: the text of a
template is looked up where it stands when the module takes its ``html`` from there, and a string
made in script is looked up when it wears ``t``. This module reads the same modules without running
them and says, for every text in Chinese, what it is called in the table (its key) and whether the
page would look it up at all - so that a test can hold the table to the pages. It follows ``i18n.js``
rule for rule (``texts`` there is ``spans`` here, ``entry`` is ``key_of``): change one, and change
the other.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from dataclasses import dataclass
from glob import glob
from pathlib import Path

PAGES = Path(__file__).resolve().parent.parent / "advisor" / "web" / "js"
# Chinese as a reader meets it: the characters, and the punctuation only Chinese text is set with.
CHINESE = re.compile(r"[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]")
HOLE = "\ufffc"  # stands for a value, as in i18n.js
BLANKS = " \t\r\n"
# Where a slash begins a regular expression and not a division: after these, or at the start of an expression.
REGEX_MAY_FOLLOW = frozenset("(,=:[!&|?{};+-*%<>~^")
REGEX_KEYWORDS = frozenset({"return", "typeof", "case", "in", "of", "void", "delete", "do", "else"})
MEANING = re.compile(r'\s*,\s*"([^"\\]+)"\s*\)')  # the second argument of t("持仓", "one stock")
IMPORT = re.compile(r'import\s*\{([^}]*)\}\s*from\s*"[./]*(i18n|lib)\.js"')  # what comes from where


@dataclass(frozen=True)
class Text:
    """One text of a page. ``found``: ``markup`` (in a template of a module that takes ``html`` from
    i18n.js, where the page looks it up itself), ``worn`` (a string in script that wears ``t``) or
    ``bare`` (anything else, which is shown as written whatever the language)."""

    module: str
    line: int
    key: str
    found: str


def key_of(text: str) -> str:
    """What a text is called in the table: blanks trimmed and run together, each value a numbered slot."""
    body = re.sub(f"[{BLANKS}]+", " ", text.strip(BLANKS))
    slots = itertools.count()
    return re.sub(HOLE, lambda _: f"{{{next(slots)}}}", body)


def spans(whole: str) -> Iterator[tuple[int, int]]:
    """Where a template's own text is, as htm reads it: each run between tags, each quoted attribute value."""
    start, tag, quote = 0, False, ""
    for index in range(len(whole) + 1):
        char = whole[index] if index < len(whole) else ""
        if not tag:
            if char == "<" or index == len(whole):
                yield start, index
                tag = True
        elif quote:
            if char == quote:
                yield start, index
                quote = ""
        elif char and char in "\"'":
            quote, start = char, index + 1
        elif char == ">":
            tag, start = False, index + 1


class Module:
    """One page module, read once: every Chinese text in it, comments left out.

    ``looked_up``: its templates are (it takes ``html`` from i18n.js). ``converted``: all it says is
    in the reader's language - it says its words through i18n.js, and no template of it is htm's own.
    """

    def __init__(self, name: str, source: str) -> None:
        self.name = name
        self.source = source
        self.texts: list[Text] = []
        taken = {origin: set(re.findall(r"\w+", names)) for names, origin in IMPORT.findall(source)}
        self.looked_up = "html" in taken.get("i18n", ())
        self.converted = "i18n" in taken and "html" not in taken.get("lib", ())
        self._code(0, inside_template=False)

    def _add(self, index: int, text: str, found: str) -> None:
        if not CHINESE.search(text):
            return
        # The page looks a text up as the script reads it, escapes resolved: one written with an
        # escape would never be found under the key that is read here.
        if "\\" in text and found != "bare":
            raise ValueError(f"{self.name}: an escape in a text the page looks up: {text!r}")
        self.texts.append(Text(self.name, self.source.count("\n", 0, index) + 1, key_of(text), found))

    def _code(self, index: int, inside_template: bool) -> int:
        """Read script from ``index``; inside ``${ }``, stop after the brace that closes it."""
        source, size = self.source, len(self.source)
        depth = 0
        last, word, adjacent, called = "", "", False, ""  # called: the name right before the last "("
        while index < size:
            char = source[index]
            following = source[index + 1 : index + 2]
            if char == "/" and following == "/":
                end = source.find("\n", index)
                index = size if end < 0 else end
            elif char == "/" and following == "*":
                end = source.find("*/", index + 2)
                index = size if end < 0 else end + 2
            elif char in "\"'":
                end = index + 1
                while end < size and source[end] != char:
                    end += 2 if source[end] == "\\" else 1
                worn = last == "(" and called == "t"
                # t("持仓", "one stock"): which of the word's meanings, where it has two
                meaning = MEANING.match(source, end + 1) if worn else None
                text = source[index + 1 : end]
                self._add(index, f"{text} «{meaning[1]}»" if meaning else text, "worn" if worn else "bare")
                index, last, adjacent = end + 1, char, False
            elif char == "`":
                index = self._template(index, word if adjacent else "")
                last, adjacent = "`", False
            elif char == "/" and (
                not last or last in REGEX_MAY_FOLLOW or (last.isalnum() and word in REGEX_KEYWORDS)
            ):
                end, in_class = index + 1, False
                while end < size and source[end] != "\n" and (in_class or source[end] != "/"):
                    in_class = source[end] == "[" or (in_class and source[end] != "]")
                    end += 2 if source[end] == "\\" else 1
                index, last, adjacent = end + 1, "/", False
            elif char.isalnum() or char in "_$":
                start = index
                while index < size and (source[index].isalnum() or source[index] in "_$"):
                    index += 1
                word, last, adjacent = source[start:index], source[index - 1], True
            else:
                if char == "{":
                    depth += 1
                elif char == "}":
                    if depth == 0 and inside_template:
                        return index + 1
                    depth -= 1
                elif char == "(":
                    called = word if adjacent else ""
                if not char.isspace():
                    last = char
                adjacent = False
                index += 1
        return index

    def _template(self, index: int, tag: str) -> int:
        """Read a template literal: its static text with a HOLE for each value, the values as script."""
        source, size = self.source, len(self.source)
        opened = index
        index += 1
        pieces: list[str] = []
        places: list[int] = []  # where in the source each character of ``pieces`` stands
        while index < size and source[index] != "`":
            if source.startswith("${", index):
                pieces.append(HOLE)
                places.append(index)
                index = self._code(index + 2, inside_template=True)
            else:
                step = 2 if source[index] == "\\" else 1
                pieces.append(source[index : index + step])
                places.extend([index] * step)
                index += step
        whole = "".join(pieces)
        if tag != "html":
            self._add(opened, whole, "worn" if tag == "t" else "bare")
        else:
            if self.looked_up and "<!--" in whole:
                raise ValueError(f"{self.name}: a comment in a template, which i18n.js does not read around")
            for start, end in spans(whole):
                text = whole[start:end]
                first = start + len(text) - len(text.lstrip(BLANKS))  # the line its words begin on
                found = "markup" if self.looked_up else "bare"
                self._add(places[first] if first < len(places) else opened, text, found)
        return index + 1


def modules() -> dict[str, Module]:
    """Every module of the pages, by its path under ``web/js``."""
    found = {}
    for path in map(Path, sorted(glob(str(PAGES / "**" / "*.js"), recursive=True))):
        name = path.relative_to(PAGES).as_posix()
        found[name] = Module(name, path.read_text(encoding="utf-8"))
    return found
