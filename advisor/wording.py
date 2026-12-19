"""The reader's language: what this service says to them, in the language they chose.

The words in the code are Chinese and stay so. ``say`` hands a sentence back exactly as it is written
while Chinese is chosen, so nothing the Chinese reader sees depends on this module. In another language
it looks the sentence up, by the Chinese itself, in that language's table beside this file
(``wording.en.json``); what the table does not have is said in Chinese, never left out.

A sentence with values in it is one entry, each value a named slot::

    say("{symbol} 不在自选中", symbol=symbol)       # "{symbol} is not on the watchlist"

so another language may put its slots in another order, and ``{count|order|orders}`` writes a word
by the number in a slot: the first when it is 1, the second otherwise.

One language is in force for the whole process (``use``), as one reader's setting: the service has
one reader, and what it writes for them - a label, an alert, a refusal - is written in the language
in force at that moment. The dashboard's own text has a table of its own (``web/i18n/``), looked up
by the page (``web/js/i18n.js``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from functools import cache
from pathlib import Path
from typing import Any

SOURCE = "zh"  # the language the code is written in: it needs no table
LANGUAGES: dict[str, str] = {"zh": "中文", "en": "English"}  # each named in itself, for whoever looks for it
PLURAL = re.compile(r"\{(\w+)\|([^{}|]*)\|([^{}|]*)\}")

_language = SOURCE
_table: Mapping[str, str] = {}


@cache
def table(language: str) -> Mapping[str, str]:
    """A language's sentences, by the Chinese they stand for. Read once, and empty for Chinese."""
    if language == SOURCE:
        return {}
    return json.loads(Path(__file__).with_suffix(f".{language}.json").read_text(encoding="utf-8"))


def use(language: str) -> str:
    """Say everything in ``language`` from now on; one that is not known is taken to be Chinese."""
    global _language, _table
    _language = language if language in LANGUAGES else SOURCE
    _table = table(_language)
    return _language


def language() -> str:
    """The language in force."""
    return _language


def say(text: str, **values: Any) -> str:
    """``text`` in the reader's language, its slots filled from ``values``."""
    words = _table.get(text, text)
    if not values:
        return words
    counted = PLURAL.sub(lambda slot: slot[2] if values[slot[1]] == 1 else slot[3], words)
    return counted.format(**values)


def labels[Key](names: Mapping[Key, str]) -> dict[Key, str]:
    """A set of fixed labels (stances, alert levels, ...) in the reader's language, under the same keys."""
    return {key: say(label) for key, label in names.items()}


def joined(items: Iterable[str]) -> str:
    """Several items in one run of text, listed the way the language in force lists them: 甲、乙 or "a, b"."""
    return say("、").join(items)
