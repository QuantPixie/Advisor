"""The background dossier of a stock: what every analysis is handed, and how it stays short.

Each analysis adds a few notes, so the dossier would grow without bound and be paid for again on
every call. Once the notes in play pass the limit set in Settings, a consolidation pass rewrites
them into fewer: it merges what belongs together and drops only what can no longer change a
judgment. Three rules keep that from costing accuracy. Nothing is deleted: retired notes are
archived and the reader can restore any of them. Notes the reader wrote are never touched. And a
note about a day still ahead of us is not even offered for rewriting, so each one survives as it is.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from . import wording
from .llm import LLM
from .schemas import Consolidation
from .settings import Settings
from .store import Store
from .util import market_day

KEPT_MIN = 6


def _plain(text: str) -> str:
    return " ".join(str(text).split())


class Dossier:
    def __init__(self, store: Store, llm: LLM, settings: Settings) -> None:
        self._store = store
        self._llm = llm
        self._settings = settings
        self._busy: dict[str, asyncio.Lock] = {}

    def _limit(self) -> int:
        return max(
            self._settings["tuning"]["dossier_minimum_notes"],
            int(self._settings["analysis"]["dossier_notes"]),
        )

    def _brief_chars(self) -> int:
        """The hard stop for a brief, which is asked to stay near a third of it."""
        return wording.room(int(self._settings["tuning"]["brief_chars"]))

    def material(self, symbol: str) -> dict[str, Any]:
        """The dossier as the analyst reads it."""
        background = self._store.background(symbol)
        return {
            "brief": background["brief"] or None,
            "notes": [{key: note[key] for key in ("date", "kind", "text")} for note in background["notes"]],
        }

    def view(self, symbol: str) -> dict[str, Any]:
        """The dossier as the dashboard shows it: what is carried, what was retired, and its size."""
        background = self._store.background(symbol)
        return {
            **background,
            "archived": self._store.archived_background_notes(symbol),
            "carried_chars": len(background["brief"])
            + sum(len(note["text"]) for note in background["notes"]),
            "limit": self._limit(),
            "busy": symbol in self._busy and self._busy[symbol].locked(),
        }

    def learn(self, symbol: str, brief: str, notes: list[dict[str, Any]], advisory_id: int) -> None:
        """File what an analysis found out, so the next one starts from it."""
        if brief.strip():
            self._store.set_background_brief(symbol, brief[: self._brief_chars()])
        self._store.add_background_notes(symbol, notes, advisory_id)

    def _open(self, symbol: str) -> list[dict[str, Any]]:
        """The notes a consolidation may rewrite: not the reader's own, and nothing still ahead of us.

        A note dated after today is never handed over for rewriting, so no answer of the model's can
        merge it away or drop it: it leaves the dossier only once its day has passed.
        """
        today = market_day().isoformat()
        return [
            note
            for note in self._store.background(symbol)["notes"]
            if note["kind"] != "user" and note["date"] <= today
        ]

    def due(self, symbol: str) -> bool:
        return len(self._open(symbol)) > self._limit()

    async def consolidate(self, symbol: str) -> tuple[int, int]:
        """Rewrite the notes that may be rewritten into fewer; returns how many before and after."""
        async with self._busy.setdefault(symbol, asyncio.Lock()):
            background = self._store.background(symbol)
            notes = self._open(symbol)
            if len(notes) < 2:
                return len(notes), len(notes)
            rewritable = {note["id"] for note in notes}
            untouched = [note for note in background["notes"] if note["id"] not in rewritable]
            request = {
                "today": market_day().isoformat(),
                "symbol": symbol,
                "brief": background["brief"],
                "notes": [{key: note[key] for key in ("date", "kind", "text")} for note in notes],
                "ahead": [
                    {"date": note["date"], "text": note["text"]}
                    for note in untouched
                    if note["kind"] != "user"
                ],
                "reader_notes": [note["text"] for note in untouched if note["kind"] == "user"],
                "keep_at_most": max(self._settings["tuning"]["dossier_minimum_notes"], self._limit() // 2),
            }
            result = await self._llm.structured(
                Consolidation,
                task="compaction",
                user="Tidy this background file:\n" + json.dumps(request, ensure_ascii=False, indent=1),
            )
            rewritten = [
                {"date": note.date, "kind": note.kind, "text": _plain(note.text)}
                for note in result.notes
                if _plain(note.text)
            ]
            texts = {note["text"] for note in rewritten}
            staying = [note for note in notes if note["text"] in texts]  # returned word for word: it stays
            on_file = {note["text"] for note in [*untouched, *staying]}
            added = [note for note in rewritten if note["text"] not in on_file]
            self._store.consolidate_background(
                symbol,
                result.brief[: self._brief_chars()],
                [note["id"] for note in notes if note not in staying],
                added,
            )
            return len(notes), len(staying) + len(added)
