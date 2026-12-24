"""What a piece of work says while it is under way, for a reader who would otherwise wait in the dark.

An analysis is several model runs: research on the web, then the judgment, perhaps advisors in
between, and it takes minutes. Whoever starts such work wraps it in ``narrated``; everything inside
``tell``s what it is doing: a task begun, a model starting on a step of it, a search, a page read, an
advisor asked, and the words of the answer as the model writes them. ``Progress`` keeps what has been
said, so that a page opened halfway can catch up, and passes each change on.

Nothing here decides anything. A note is a courtesy to the reader: work that nobody listens to runs
exactly as it did, and a listener that fails never fails the work it listens to.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import Any

from .util import iso, utcnow

log = logging.getLogger("advisor")
# A note is {"kind", "text", ...}. Kinds: "stage" (what the system itself is doing), "task" (a task
# has begun; text is its name), "call" (a model starts on a step of it; "model"), "search", "read",
# "ask" (an advisor; "who"), and "say": more of what the model is writing, to add to what came before
# ("fresh": in place of what came before, as when the answer begins after the model's thinking).
Note = dict[str, Any]
STEPS_KEPT = 80
STEP_CHARS = 900  # of a step's text: a query, an address, the question put to an advisor (in English)
WRITING_KEPT = 1600  # characters of what a model is writing that are kept and shown
SAY_SECONDS = 0.25  # what is being written is passed on this often at most
CODE_CHARS = 24  # a value no longer than this, in plain letters without a space, is a code and not prose

_listener: ContextVar[Callable[[Note], None] | None] = ContextVar("advisor_narration", default=None)


@contextlib.contextmanager
def narrated(listener: Callable[[Note], None]) -> Iterator[None]:
    """Whatever runs inside this block tells ``listener`` what it is doing as it goes."""
    token = _listener.set(listener)
    try:
        yield
    finally:
        _listener.reset(token)


@contextlib.contextmanager
def unheard() -> Iterator[None]:
    """Whatever runs inside this block tells nobody: for work done beside the work a reader follows,
    whose notes would arrive mixed up with it."""
    token = _listener.set(None)
    try:
        yield
    finally:
        _listener.reset(token)


def listening() -> bool:
    """Whether anybody would hear a note now: asking a model to speak as it writes is only worth it then."""
    return _listener.get() is not None


def tell(kind: str, text: str = "", **more: Any) -> None:
    """Pass a note to whoever is listening to the work this is part of."""
    listener = _listener.get()
    if listener is None:
        return
    try:
        listener({"kind": kind, "text": text, **more})
    except Exception:  # a courtesy to the reader must never become the work's own failure
        log.debug("a note about work under way could not be passed on", exc_info=True)


class Prose:
    """The words of a JSON answer while it is being written: its string values, without the structure.

    Fed the answer piece by piece, it gives back what there is to read in each piece, one value to a
    line. Keys, numbers and punctuation are not for reading; neither are the codes among the values
    (an enum, a ticker, a date) nor links, so a value is passed on only once it reads as prose: it has
    a space or a character beyond ASCII in it, or it has grown longer than a code would be.
    """

    def __init__(self) -> None:
        self._nesting: list[str] = []  # the objects and arrays we are inside of
        self._naming = False  # whether the next string is a key
        self._string: str | None = None  # None outside a string; else "key", "held", "flowing" or "skipped"
        self._held = ""  # the start of a value not yet known to be prose
        self._escape = ""  # an escape sequence that is still arriving
        self._high = 0  # the first half of a character written as two \u escapes

    def feed(self, piece: str) -> str:
        out: list[str] = []
        for char in piece:
            if self._string is None:
                self._between(char)
            elif self._escape:
                self._escaped(char, out)
            elif char == "\\":
                self._escape = char
            elif char == '"':
                if self._string == "flowing":
                    out.append("\n")
                self._string = None
            else:
                self._take(char, out)
        return "".join(out)

    def _between(self, char: str) -> None:
        if char == '"':
            self._string, self._held = "key" if self._naming else "held", ""
        elif char in "{[":
            self._nesting.append(char)
            self._naming = char == "{"
        elif char in "}]":
            if self._nesting:
                self._nesting.pop()
            self._naming = False
        elif char == ":":
            self._naming = False
        elif char == ",":
            self._naming = self._nesting[-1:] == ["{"]

    def _escaped(self, char: str, out: list[str]) -> None:
        self._escape += char
        if self._escape[1] != "u":
            self._escape = ""
            self._take({"n": "\n", "t": " ", "r": "", "b": "", "f": ""}.get(char, char), out)
        elif len(self._escape) == 6:
            digits, self._escape = self._escape[2:], ""
            try:
                code = int(digits, 16)
            except ValueError:
                return
            if 0xD800 <= code < 0xDC00:  # half a character: the other half follows in its own escape
                self._high = code
                return
            if 0xDC00 <= code < 0xE000:
                code = 0x10000 + ((self._high - 0xD800) << 10) + (code - 0xDC00) if self._high else 0
            self._high = 0
            if code:
                self._take(chr(code), out)

    def _take(self, char: str, out: list[str]) -> None:
        if self._string == "flowing":
            out.append(char)
        elif self._string == "held":
            self._held += char
            if self._held.startswith(("http://", "https://")):
                self._string = "skipped"
            elif char.isspace() or ord(char) > 127 or len(self._held) > CODE_CHARS:
                out.append(self._held)
                self._string = "flowing"


class Progress:
    """What one piece of work has said so far: its steps, and the last of what a model is writing.

    ``publish`` is given each change: ``{"step": ..., "writing": ...}`` for a new step, and
    ``{"writing": ...}`` for more writing, the whole of what is kept each time, so that a change which
    never arrives is made good by the next one. Writing comes a few characters at a time and is
    passed on a few times a second, never more.
    """

    def __init__(self, publish: Callable[[dict[str, Any]], None]) -> None:
        self._publish = publish
        self._started = iso(utcnow())
        self._steps: list[Note] = []
        self._count = 0
        self._writing = ""
        self._sent = 0.0
        self._later: asyncio.TimerHandle | None = None

    def hear(self, note: Note) -> None:
        text = str(note.get("text") or "")
        if note.get("kind") == "say":
            self._writing = (text if note.get("fresh") else self._writing + text)[-WRITING_KEPT:]
            wait = self._sent + SAY_SECONDS - time.monotonic()
            if wait <= 0:
                self._say()
            elif self._later is None:  # held back for now: it still goes out, a moment later
                self._later = asyncio.get_running_loop().call_later(wait, self._say)
            return
        step = {**note, "text": text[:STEP_CHARS], "n": self._count, "at": iso(utcnow())}
        self._count += 1
        self._steps = [*self._steps, step][-STEPS_KEPT:]
        if step["kind"] in ("task", "call"):  # another model starts: what the last one wrote is done with
            self._writing = ""
        self._publish({"step": step, "writing": self._writing})

    def _say(self) -> None:
        self.close()
        self._sent = time.monotonic()
        self._publish({"writing": self._writing})

    def close(self) -> None:
        """Nothing more will be said: whatever was waiting to be passed on is dropped."""
        if self._later is not None:
            self._later.cancel()
            self._later = None

    def view(self) -> dict[str, Any]:
        return {"started_at": self._started, "steps": self._steps, "writing": self._writing}
