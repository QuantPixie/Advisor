"""Talking an analysis over with the reader: explaining a passage, answering, weighing their view.

There may be several conversations about a stock, and each begins with nothing of the others: the
analyst is told what was said in the one it is answering in, and no more. An earlier one stays as it
was, to be read or taken up again.

A conversation never changes an advisory or its plan. When the analyst concludes that the reader
has a point, it says so, and the reader may ask for a fresh analysis: that one runs the usual way,
through the same evidence and the same rules, with the reader's view on file as their own note.
"""

from __future__ import annotations

import json
from itertools import pairwise
from typing import Any, Literal

from pydantic import BaseModel, Field

from . import wording
from .analytics import cite
from .analytics import plan as plan_rules
from .dossier import Dossier
from .llm import LLM
from .prompts import NOT_HELD
from .research import Research
from .schemas import as_asked
from .store import Store
from .util import iso, market_day, pct_change, utcnow

KINDS = {"explain": "解释这段", "ask": "提问", "challenge": "我有不同看法"}
TURNS_REMEMBERED = 8
QUOTE_CHARS, TEXT_CHARS = 1200, 1500
RETOLD_TURNS, RETOLD_CHARS = 16, 1500  # how much of a conversation somebody else is told
TITLE_CHARS = 24  # how much of its opening words a conversation is known by
HOWS = ("queue", "steer")  # while an answer is in the making: wait for it, or stop it and answer this
# What the analyst is told in place of an answer that was stopped; the reader is shown what is on file.
STOPPED = "(This answer was stopped unfinished: the reader sent their next message before you had finished.)"


class Reply(BaseModel):
    text: str = Field(
        description=(
            "The answer to the reader: plain, direct language, conclusion first, at most 190 words (300 "
            "characters in Chinese), plain text"
        )
    )
    changes_view: Literal["no", "partly", "yes"] = Field(
        description="Whether what the reader said this time changes your conclusion or plan for this stock: "
        "no: unchanged / partly: adjusted in the details / yes: it has to change"
    )
    reanalyse: bool = Field(
        description=(
            "Whether you advise a fresh analysis on this basis, so that the conclusion and the plan are "
            "formally updated"
        )
    )
    remember: str = Field(
        description=(
            "One sentence, with the reader as its subject, for what they said this time that every later "
            "analysis should take into account: how they deal with this stock and how long they mean to "
            "hold it, at what price they want to add or take profits, facts they know, the risk they can "
            "bear. A passing question or an intention for this one time does not count; an empty string "
            "when there is nothing. The sentence goes into the background file at once"
        )
    )
    hand_over: str = Field(
        "",  # left out, it can only mean there is nothing to hand over
        description=(
            "The part of what the reader wants this time that you cannot do from the material you have and "
            "the dashboard's global assistant can: it can search the news library and count by outlet, read "
            "the account's fills and working orders, look at other stocks and check facts on the web, and "
            "it can draft changes to settings, prompts and the watchlist for the reader to confirm. Write "
            "it in the reader's voice as one complete sentence that can be understood apart from this "
            "conversation (with the ticker, and saying clearly what is to be looked up or changed). The "
            "system asks the reader whether to hand it to the assistant, and passes it on only if they "
            "agree. Do not hand over what the material can answer; an empty string when there is nothing"
        ),
    )


def digest(advisory: dict[str, Any]) -> dict[str, Any]:
    """An advisory as a model that talks about it is told it: what was concluded, in plain words."""
    analysis = as_asked(cite.plain_all(advisory["analysis"]))  # the markers are for the page, not for talk
    plan = analysis.get("plan") if "stop" in (analysis.get("plan") or {}) else None
    return {
        "written_at": advisory["created_at"],
        "stance": advisory["stance"],
        "conviction": advisory["conviction"],
        "price_then": advisory["price"],
        "headline": advisory["headline"],
        "summary": analysis["summary"],
        "event": analysis["event"]["what"],
        "action": analysis["action"],
        "position_cap_pct": analysis.get("position_cap_pct"),
        "plan": plan and plan_rules.outline(plan),
        "short_term": analysis["short_term"],
        "scenarios": [
            {key: scenario[key] for key in ("name", "probability", "price_low", "price_high", "narrative")}
            for scenario in analysis["scenarios"]
        ],
        "long_term": analysis["long_term"]["thesis"],
        "if_wrong": analysis["if_wrong"],
        "manipulation": analysis["manipulation"]["verdict"],
        "caveats": analysis["caveats"],
        "rules_stepped_in": analysis.get("guardrails") or None,
        "research": found_on_the_web(analysis)[:6],
    }


def found_on_the_web(analysis: dict[str, Any]) -> list[dict[str, str]]:
    """What an analysis looked up on the web and leaned on, each fact with where it came from: a
    source named in an analysis may be no outlet of the news library at all."""
    return [
        {"claim": finding["claim"], "source": finding["source"], "url": finding.get("url", "")}
        for finding in analysis.get("research") or []
    ]


class Discussion:
    def __init__(self, store: Store, llm: LLM, research: Research, dossier: Dossier) -> None:
        self._store = store
        self._llm = llm
        self._research = research
        from .tuning import DEFAULTS

        self.policy = lambda: DEFAULTS
        self._dossier = dossier

    def _room(self, setting: str) -> int:
        """The most kept of a text the model words for the reader, in their language."""
        return wording.room(int(self.policy()[setting]))

    def view(self, symbol: str, thread: int = 0) -> dict[str, Any]:
        """A conversation about one stock as the page shows it, oldest first (the one last spoken in
        unless told otherwise), and the conversations there are about that stock."""
        thread = thread or self._store.latest_discussion_thread(symbol)
        return {
            "thread": thread,
            "messages": [
                {
                    key: row[key]
                    for key in ("id", "created_at", "role", "kind", "quote", "text", "status", "model")
                }
                | {"advisory_id": row["advisory_id"], "verdict": row["verdict"]}
                for row in self._store.discussion(symbol, thread)
            ],
            "threads": self.threads(symbol),
        }

    def threads(self, symbol: str) -> list[dict[str, Any]]:
        """The conversations about one stock, newest first, each known by the words it began with:
        the passage, where it began with one to explain."""
        return [
            {key: row[key] for key in ("thread", "created_at", "turns")}
            | {
                "title": ((row["kind"] == "explain" and row["quote"]) or row["text"])[
                    : wording.room(TITLE_CHARS)
                ]
            }
            for row in self._store.discussion_threads(symbol)
        ]

    def open(
        self, symbol: str, kind: str, text: str, quote: str, thread: int = 0, how: str = "queue"
    ) -> tuple[int, list[int]]:
        """Write down what the reader said and a place for the answer; returns the answer's id and
        the answers this stopped. ``thread`` 0 opens a new conversation.

        While an answer is in the making, ``how`` says what becomes of this: "queue" answers it after
        everything before it, "steer" stops the answer in the making (it is on file as stopped, and
        the caller ends its task) and answers this at once, with what was waiting its turn after it.
        The answer's status says which: pending or queued."""
        text = " ".join(text.split())[: wording.room(TEXT_CHARS)]
        quote = quote.strip()[: wording.room(QUOTE_CHARS)]
        if kind not in KINDS:
            raise ValueError(wording.say("不认识的讨论方式"))
        if how not in HOWS:
            raise ValueError(wording.say("不认识的发送方式：{how}", how=how))
        if not (text or (kind == "explain" and quote)):
            raise ValueError(wording.say("请先写下你想说的话"))
        if thread and not self._store.discussion(symbol, thread, limit=1):
            raise ValueError(wording.say("这段对话已经不在了：换一段，或者开始一段新的"))
        rows = self._store.discussion(symbol, thread) if thread else []
        busy = any(row["status"] in ("pending", "queued") for row in rows)
        stopped: list[int] = []
        cut_short = wording.say("你发了新消息，这次回答没有答完就停下了。")
        waiting: list[tuple[dict[str, Any], dict[str, Any]]] = []
        if busy and how == "steer":
            for row in rows:
                if row["status"] == "pending":
                    self._store.settle_discussion(row["id"], status="stopped", text=cut_short)
                    stopped.append(row["id"])
            # What was waiting its turn waits on after this, so that the order on file is the order answered.
            waiting = [(before, row) for before, row in pairwise(rows) if row["status"] == "queued"]
            self._store.drop_discussion_messages([row["id"] for pair in waiting for row in pair])
        advisory = self._store.latest_advisory(symbol)
        shared = {
            "symbol": symbol,
            "thread": thread or self._store.new_discussion_thread(symbol),
            "advisory_id": advisory["id"] if advisory else None,
            "kind": kind,
        }
        # Only a passage to explain may come without words: the reader then asks this, in their language.
        self._store.add_discussion(
            {**shared, "role": "reader", "quote": quote, "text": text or wording.say("请把这段话讲明白。")}
        )
        queued = busy and how == "queue"
        answer_id = self._store.add_discussion(
            {**shared, "role": "analyst", "status": "queued" if queued else "pending"}
        )
        for said, _ in waiting:
            again = {**shared, "advisory_id": said["advisory_id"], "kind": said["kind"]}
            self._store.add_discussion(
                {**again, "role": "reader", "quote": said["quote"], "text": said["text"]}
            )
            self._store.add_discussion({**again, "role": "analyst", "status": "queued"})
        return answer_id, stopped

    def withdraw(self, symbol: str, answer_id: int) -> dict[str, Any]:
        """Take back what the reader said that is still waiting its turn; returns its conversation."""
        row = self._store.discussion_message(answer_id)
        if row is None or row["symbol"] != symbol or row["status"] != "queued":
            raise ValueError(wording.say("这条消息已经开始回答，撤不回了"))
        rows = self._store.discussion(symbol, row["thread"])
        said = next(before for before, after in pairwise(rows) if after["id"] == answer_id)
        self._store.drop_discussion_messages([said["id"], answer_id])
        return self.view(symbol, row["thread"])

    def _material(self, watch: dict[str, Any], answer_id: int) -> dict[str, Any]:
        """What the analyst is shown: its own advice, how things stand now, and the talk so far in
        the conversation it is answering in."""
        symbol = watch["symbol"]
        thread = self._store.discussion_message(answer_id)["thread"]  # type: ignore[index]
        rows = [row for row in self._store.discussion(symbol, thread) if row["id"] < answer_id]
        said = rows[-1]
        earlier = [row for row in rows[:-1] if row["status"] in ("done", "stopped") and row["text"]]
        advisory, quote = self._store.latest_advisory(symbol), self._research.quote(symbol) or {}
        advice = digest(advisory) if advisory else None
        price = quote.get("price")
        # What a conversation keeps from one turn to the next goes first - the advice, the background,
        # the talk so far - and this moment's readings and what the reader just said after it.
        return {
            "symbol": symbol,
            "company": watch.get("name") or symbol,
            "your_advice": advice or "no analysis written yet",
            "background": self._dossier.material(symbol),
            "conversation": [
                {
                    "who": "reader" if row["role"] == "reader" else "you",
                    "said": STOPPED if row["status"] == "stopped" else row["text"],
                }
                for row in earlier[-self.policy()["discussion_turns"] :]
            ],
            "as_of": iso(utcnow()),
            "now": {
                "price": price,
                "day_change_pct": quote.get("change_pct"),
                "since_advice_pct": pct_change(price, advisory["price"]) if advisory else None,
                "reader_position": self._research.position(watch, price) or NOT_HELD,
            },
            "reader_now": {
                "kind": said["kind"],
                "selected_passage": said["quote"] or None,
                "says": said["text"],
            },
        }

    async def answer(self, watch: dict[str, Any], answer_id: int) -> None:
        """Fill in the pending answer. Raises ``LLMError`` when the model cannot be reached."""
        material = self._material(watch, answer_id)
        reply, receipt = await self._llm.answer(
            Reply,
            user="Material for this discussion:\n"
            + json.dumps(material, ensure_ascii=False, separators=(",", ":")),
            task="discussion",
        )
        if (row := self._store.discussion_message(answer_id)) is None or row["status"] != "pending":
            return  # stopped by a steer, or its conversation deleted, while it was being written
        verdict = {key: getattr(reply, key) for key in ("changes_view", "reanalyse", "remember")}
        # An offer the page puts to the reader; nothing is handed to the assistant but by their click.
        verdict["hand_over"] = " ".join(reply.hand_over.split())[: self._room("discussion_handover_chars")]
        self._store.settle_discussion(
            answer_id, status="done", text=reply.text.strip(), verdict=verdict, model=receipt.model
        )
        if remembered := " ".join(reply.remember.split())[: self._room("discussion_note_chars")]:
            # How the reader holds the stock is theirs to have remembered, whether or not what they said
            # calls for a fresh analysis: the next one reads it as their own note, and the advice stays.
            self._store.add_background_notes(
                watch["symbol"], [{"kind": "user", "text": remembered, "date": market_day().isoformat()}]
            )

    def transcript(self, symbol: str, thread: int = 0) -> list[dict[str, Any]]:
        """A conversation about one stock (the one last spoken in unless told otherwise) as somebody
        else is told of it (the assistant, when the reader pins it or asks about it): who said what,
        oldest first, the last of it. An answer still in the making, or one that failed, is left out."""
        rows = self._store.discussion(symbol, thread or self._store.latest_discussion_thread(symbol))
        said = [row for row in rows if row["status"] == "done" and row["text"]]
        most = wording.room(RETOLD_CHARS)
        return [
            {"at": row["created_at"]}
            | (
                {"who": "reader", "how": row["kind"]}
                | ({"about_this_passage": row["quote"][:most]} if row["quote"] else {})
                if row["role"] == "reader"
                else {"who": "analyst"}
            )
            | {"said": row["text"][:most]}
            for row in said[-RETOLD_TURNS:]
        ]

    def grounds(self, symbol: str, answer_id: int) -> tuple[str, str]:
        """For a fresh analysis asked for after an answer: the reader's note to keep, and what was said."""
        answer = self._store.discussion_message(answer_id)
        if answer is None or (answer["symbol"], answer["role"], answer["status"]) != (
            symbol,
            "analyst",
            "done",
        ):
            raise ValueError(wording.say("没有这样一条可以据此重新研判的回答"))
        rows = self._store.discussion(symbol, answer["thread"])
        said = next(
            (row for row in reversed(rows) if row["id"] < answer_id and row["role"] == "reader"), None
        )
        view = said["text"] if said else ""
        remembered = " ".join(((answer["verdict"] or {}).get("remember") or "").split())
        note = (remembered or wording.say("读者认为：{view}", view=view))[
            : self._room("discussion_note_chars")
        ]
        most = wording.room(300)
        return note, wording.say(
            "读者在讨论中提出：{view}。你当时的回应：{reply}", view=view[:most], reply=answer["text"][:most]
        )
