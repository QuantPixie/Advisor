"""The assistant: what its tools read, what it may propose, and that only the reader's click acts."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pagetext import CHINESE

from advisor import wording
from advisor.api import create_app
from advisor.assistant import (
    ANSWER_CHARS,
    CALLS_PER_ANSWER,
    CHAIN_ROWS,
    KEY_VARIABLE,
    ROBINHOOD,
    Answer,
    Assistant,
)
from advisor.config import Config
from advisor.engine import Engine
from advisor.llm import DASHBOARD, READ_PAGE, Job, LLMError, Receipt, _claude_arguments
from advisor.narration import tell
from advisor.opencodex import OpencodexError
from advisor.prompts import SYSTEM
from advisor.sources import SourceError
from advisor.team import ACTIVITY_PER_ROLE
from advisor.util import iso, utcnow
from tests.conftest import article


def config(tmp_path: Path) -> Config:
    return Config(
        host="127.0.0.1", port=0, data_dir=tmp_path, password="", public_url="http://advisor.test", demo=True
    )


class Model:
    """Stands in for the model behind the assistant: it uses the tools a test tells it to, then answers."""

    def __init__(self, assistant: Assistant) -> None:
        self._assistant = assistant
        self.uses: list[tuple[str, dict[str, Any]]] = []  # the tools the next answer calls, in order
        self.found: list[tuple[str, bool]] = []  # what each of them gave back, and whether it failed
        self.says = "查过了。"
        self.fails: Exception | None = None
        self.advice: tuple[dict[str, str], ...] = ()
        self.shown: list[str] = []  # the material each answer started from
        self.offered: list[
            dict[str, Any]
        ] = []  # the tools the last answer was offered, as the model is told them

    async def answer(self, schema: type, *, user: str, task: str, tools: Any = None, **_: Any) -> Any:
        assert schema is Answer and task == "assistant" and tools is not None
        self.shown.append(user)
        self.offered = tools.specs
        for name, asked in self.uses:
            self.found.append(await self._assistant._called(tools, name, asked))
        if self.fails:
            raise self.fails
        answer = Answer(text=self.says, follow_ups=["接下来呢？", " "])
        for opinion in self.advice:
            tell("ask", opinion["question"], who=opinion["advisor"])
        return answer, Receipt("fake:model · medium", (), 1.0, 4321, advice=self.advice)


@pytest.fixture
async def engine(tmp_path, monkeypatch) -> Engine:
    engine = Engine(config(tmp_path))
    llm = type(engine.llm)
    monkeypatch.setattr(llm, "ready", property(lambda self: True))
    monkeypatch.setattr(llm, "can_use_tools", property(lambda self: True))

    async def lookup(symbol: str) -> dict[str, str] | None:
        return {"NVDA": {"cik": "0000000001", "name": "NVIDIA CORP"}, "AMD": {"cik": "2", "name": "AMD"}}.get(
            symbol
        )

    async def offline(*args: Any, **kwargs: Any) -> Any:
        raise SourceError("sec", "offline in tests", 503)

    monkeypatch.setattr(engine.sec, "lookup", lookup)
    monkeypatch.setattr(engine.sec, "company", offline)
    monkeypatch.setattr(engine.sec, "facts", offline)
    engine.settings.update({"sources": {"google_news": False, "sec_filings": False}})
    engine.model = Model(engine.assistant)  # type: ignore[attr-defined]
    monkeypatch.setattr(engine.llm, "answer", engine.model.answer)  # type: ignore[attr-defined]
    yield engine
    await engine.stop()


async def asked(
    engine: Engine, text: str, thread: int = 0, pins: Sequence[dict[str, Any]] = ()
) -> dict[str, Any]:
    """Say something to the assistant and wait for its answer; returns the answer as the page shows it."""
    view = engine.converse(text, thread, pins)
    answer_id = view["messages"][-1]["id"]
    for _ in range(4000):  # as soon as it is there; a busy machine is given twenty seconds
        await asyncio.sleep(0.005)
        shown = engine.assistant.view(view["thread"])["messages"][-1]
        if shown["id"] == answer_id and shown["status"] != "pending":
            return shown
    raise AssertionError("the assistant never answered")


async def test_the_tools_read_the_account_and_any_stock_and_say_what_is_being_looked_up(engine: Engine):
    engine.model.uses = [  # type: ignore[attr-defined]
        ("account", {}),
        ("stock", {"symbol": "amd"}),  # not watched: any ticker can be looked at
        ("compare", {"symbols": ["NVDA", "AMD", "NOPE1"]}),
        ("watchlist", {}),
        ("system", {}),
        ("find_symbol", {}),  # what it needs is missing
        ("stock", {"symbol": "NVDA", "depth": "deep"}),  # something it does not take
    ]
    answer = await asked(engine, "我的账户怎么样？")
    assert (answer["status"], answer["text"], answer["follow_ups"]) == ("done", "查过了。", ["接下来呢？"])
    assert answer["model"] == "fake:model · medium" and answer["tokens"] == 4321 and answer["proposals"] == []
    account, stock, compared, watching, system, *wrong = engine.model.found  # type: ignore[attr-defined]

    held = json.loads(account[0])
    assert account[1] is False and held["kind"].startswith("demo account")  # never passed off as real money
    nvda = next(row for row in held["positions"] if row["symbol"] == "NVDA")
    assert nvda["shares"] == 40.0 and nvda["cost_basis"] > 0 and nvda["weight_pct"] > 0
    assert held["equity"] > held["cash"] == 60_000.0 and held["unrealised"]["cost"] > 0

    seen = json.loads(stock[0])
    assert seen["symbol"] == "AMD" and seen["in_watchlist"] is False and seen["market"]["price"] > 0
    assert seen["dashboard_advice"] is None and "ladder" not in seen["options"]
    assert engine.store.watch("AMD") is None  # looking at a stock does not start watching it

    rows = json.loads(compared[0])
    assert [row["symbol"] for row in rows["stocks"]] == ["NVDA", "AMD"] and "NOPE1" in rows["not_found"]
    assert rows["stocks"][0]["returns_pct"]["1y"] is not None and rows["stocks"][0]["holdability"]

    assert json.loads(watching[0])["watching"] == [] and "alpaca_secret_key" not in system[0]
    assert all(failed and "arguments are wrong" in text for text, failed in wrong)
    told = [step["text"] for step in answer["steps"] if step["kind"] == "tool"]
    assert told[:3] == ["读取账户与持仓", "读取个股全貌：amd", "对比多只股票：NVDA、AMD、NOPE1"]


@pytest.mark.parametrize(("today", "count"), [(date(2026, 12, 19), 8), (date(2026, 12, 20), 9)])
async def test_an_option_chain_is_read_from_the_market_source_in_the_window_asked_for(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, today: date, count: int
):
    monkeypatch.setattr("advisor.assistant.market_day", lambda: today)
    monkeypatch.setattr("advisor.sources.demo.market_day", lambda: today)
    year_out = (today + timedelta(days=400)).isoformat()
    engine.model.uses = [  # type: ignore[attr-defined]
        ("option_chain", {"symbol": "nvda"}),
        (
            "option_chain",
            {"symbol": "NVDA", "expiry_to": year_out, "kind": "put", "strike_low": 100, "strike_high": 120},
        ),
        ("option_chain", {"symbol": "NVDA", "expiry_to": "next friday"}),
        ("option_chain", {"symbol": "NVDA", "kind": "straddle"}),
    ]
    answer = await asked(engine, "NVDA 的期权链怎么样？")
    near, far, *wrong = engine.model.found  # type: ignore[attr-defined]

    chain = json.loads(near[0])
    rows = [dict(zip(chain["columns"], row, strict=True)) for row in chain["contracts"]]
    assert (
        chain["quotes"] == "simulated quotes, for demonstration only"
        and chain["symbol"] == "NVDA"
        and chain["price"] > 0
    )
    assert 0 < len(rows) <= CHAIN_ROWS and {row["kind"] for row in rows} == {"call", "put"}
    assert all(
        chain["window"]["strike_low"] <= row["strike"] <= chain["window"]["strike_high"] for row in rows
    )
    assert all(today.isoformat() < row["expiry"] <= chain["window"]["expiry_to"] for row in rows)
    assert all(row["bid"] <= row["mid"] <= row["ask"] and row["iv_pct"] > 1 for row in rows)
    # The 60-day window can also reach the first monthly expiry after the eight weeklies.
    first_friday = date(2026, 12, 25)
    assert chain["left_out"] and [listed["expiry"] for listed in chain["expiries"]] == [
        (first_friday + timedelta(weeks=i)).isoformat() for i in range(count)
    ]
    assert {row["expiry"] for row in rows} == {listed["expiry"] for listed in chain["expiries"]}

    leaps = json.loads(far[0])
    rows = [dict(zip(leaps["columns"], row, strict=True)) for row in leaps["contracts"]]
    assert rows and all(row["kind"] == "put" and 100 <= row["strike"] <= 120 for row in rows)
    a_year_out = (today + timedelta(days=300)).isoformat()
    assert max(row["expiry"] for row in rows) > a_year_out and leaps["window"]["kind"] == "put"
    assert len(leaps["expiries"]) > 8 and leaps["expiries"][-1]["days"] > 300

    assert all(failed for _, failed in wrong)
    assert "YYYY-MM-DD" in wrong[0][0] and "call, put" in wrong[1][0]
    told = [step["text"] for step in answer["steps"] if step["kind"] == "tool"]
    assert told[0] == "查询期权链：nvda"
    assert engine.research.chain("NVDA") is None  # a look at a window leaves the analyses' chain as it was


async def test_an_assistant_answer_shows_the_advice_actually_received(engine: Engine):
    opinion = {"advisor": "test-advisor", "question": "估值还能支持上涨吗？", "opinion": "等待下一份财报。"}
    engine.model.advice = (opinion,)  # type: ignore[attr-defined]
    answer = await asked(engine, "帮我再判断一下估值")
    assert answer["advice"] == [opinion]
    asked_advisors = [step for step in answer["steps"] if step["kind"] == "ask"]
    assert asked_advisors == [{"kind": "ask", "who": opinion["advisor"], "text": opinion["question"]}]
    assert answer["proposals"] == []


async def test_a_conversation_is_kept_and_the_next_answer_is_shown_what_was_said(engine: Engine):
    first = await asked(engine, "帮我看看 NVDA")
    engine.model.says = "第二次回答。"  # type: ignore[attr-defined]
    second = await asked(engine, "那 AMD 呢？", first["thread"])
    assert second["thread"] == first["thread"] and second["text"] == "第二次回答。"
    material = json.loads(engine.model.shown[-1].split("\n", 1)[1])  # type: ignore[attr-defined]
    assert (
        material["reader_now"] == "那 AMD 呢？"
        and material["dashboard"]["prices"] == "simulated quotes (demo)"
    )
    assert material["conversation"] == [
        {"who": "the reader", "said": "帮我看看 NVDA"},
        {"who": "you", "said": "查过了。"},
    ]

    other = await asked(engine, "另起一个话题")  # no thread named: a new conversation
    assert other["thread"] == first["thread"] + 1
    listed = engine.assistant.view()["threads"]
    assert [(row["thread"], row["text"], row["turns"]) for row in listed] == [
        (other["thread"], "另起一个话题", 1),
        (first["thread"], "帮我看看 NVDA", 2),
    ]
    engine.assistant.drop(other["thread"])
    assert engine.assistant.view()["thread"] == first["thread"]

    with pytest.raises(ValueError, match="请先写下"):
        engine.converse("   ")
    engine.store.add_assistant(first["thread"], "assistant", status="pending")
    waiting = engine.converse("再问一个", first["thread"])[
        "messages"
    ]  # one is being answered: it waits its turn
    assert [row["status"] for row in waiting[-2:]] == ["done", "queued"] and waiting[-2]["text"] == "再问一个"
    engine.store.orphan_pending_assistant()  # as a restart would
    after = engine.assistant.view(first["thread"])["messages"]
    assert "打断" in after[-3]["text"] and "排队" in after[-1]["text"]
    assert [row["status"] for row in after[-3:]] == ["failed", "done", "failed"]


async def test_a_message_sent_while_an_answer_is_written_waits_its_turn_or_steers_it(
    engine: Engine, monkeypatch
):
    """Queued, a message is answered after what is before it; steered, the answer in the making stops,
    what it had looked up goes to the answer that replaces it, and what was queued waits on after that."""
    first = await asked(engine, "第一问")
    thread, shown, release = first["thread"], [], asyncio.Event()

    async def slow(schema: type, *, user: str, **_: Any) -> Any:
        material = json.loads(user.split("\n", 1)[1])
        shown.append(material)
        tell("call", f"查第 {len(shown)} 次")
        await release.wait()
        return Answer(text=f"答了：{material['reader_now']}", follow_ups=[]), Receipt(
            "fake:model", (), 1.0, 1
        )

    async def until(count: int) -> None:
        for _ in range(2000):
            if len(shown) >= count:
                return
            await asyncio.sleep(0.005)
        raise AssertionError(f"answer {count} never started")

    monkeypatch.setattr(engine.llm, "answer", slow)
    engine.converse("长问题", thread)
    await until(1)
    queued = engine.converse("排队的", thread, how="queue")["messages"]
    assert [row["status"] for row in queued[-3:]] == ["pending", "done", "queued"]
    steered = engine.converse("改问这个", thread, how="steer")["messages"]
    assert [(row["text"] if row["role"] == "reader" else row["status"]) for row in steered[2:]] == [
        "长问题",
        "stopped",
        "改问这个",
        "pending",
        "排队的",
        "queued",
    ]
    assert steered[3]["steps"][0]["text"] == "查第 1 次"

    await until(2)
    assert shown[1]["reader_now"] == "改问这个"
    assert shown[1]["conversation"][-2:] == [
        {"who": "the reader", "said": "长问题"},
        {
            "who": "you",
            "said": "(This answer was stopped before it was finished: the reader sent another message "
            "before it was done)",
            "looked_up_before_stopping": ["查第 1 次"],
        },
    ]
    release.set()
    await until(3)  # the steer is answered, and the queued message is taken up by itself
    assert shown[2]["reader_now"] == "排队的" and shown[2]["conversation"][-1]["said"] == "答了：改问这个"
    for _ in range(2000):
        rows = engine.assistant.view(thread)["messages"]
        if rows[-1]["status"] == "done":
            break
        await asyncio.sleep(0.005)
    assert [row["status"] for row in rows[3::2]] == ["stopped", "done", "done"] and rows[-1][
        "text"
    ] == "答了：排队的"

    release.clear()
    engine.converse("又一个", thread)
    await until(4)
    waiting = engine.converse("算了", thread)["messages"][-1]
    with pytest.raises(ValueError, match="撤不回"):
        engine.assistant.withdraw(rows[-1]["id"])  # answered already
    assert engine.assistant.withdraw(waiting["id"])["messages"][-1]["status"] == "pending"
    release.set()


async def test_the_news_library_is_searched_by_publisher_counted_whole_and_read_story_by_story(
    engine: Engine,
):
    """The rule: what an outlet published, and how much of it was good or bad news, is counted over
    the whole library - never off the newest page of a listing."""
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")

    def told(uid: str, title: str, hours_ago: int, **more: Any) -> int:
        when = iso(utcnow() - timedelta(hours=hours_ago))
        return engine.store.add_news(article(uid, title, published_at=when, **{"status": "triaged"} | more))

    briefing = {"publisher": "Crypto Briefing", "tier": 4}
    won = {"importance": 70, "sentiment": 60, "content": "The whole text."}
    first = told("a", "Nvidia wins order", 5, **won, **briefing)
    told("b", "Nvidia faces probe", 4, importance=40, sentiment=-55, **briefing)
    told("c", "Nvidia holds event", 3, importance=10, sentiment=0, publisher="crypto briefing", tier=4)
    told("d", "Nvidia wins order, sources say", 2, importance=70, sentiment=50, tier=2, cluster_id=first)
    told("e", "Buy NVDA now!!!", 1, status="noise", **briefing)
    told("f", "Tesla recall", 1, symbols=["TSLA"], sentiment=-80, **briefing)
    before = engine.store.query("SELECT id, status, importance, sentiment FROM news ORDER BY id")

    engine.model.uses = [  # type: ignore[attr-defined]
        ("news_tally", {"symbol": "nvda", "publisher": "crypto briefing"}),
        ("news_tally", {"symbol": "NVDA", "include_filtered": True}),
        ("news", {"symbol": "NVDA", "publisher": "Crypto Briefing", "direction": "negative"}),
        ("news", {"symbol": "NVDA", "query": "briefing", "limit": 2}),  # the outlet's name is searched too
        ("news", {"symbol": "NVDA", "query": "briefing", "limit": 2, "offset": 2}),
        ("story", {"news_id": first}),
        ("story", {"news_id": 99999}),
        ("news_tally", {"symbol": "AMD"}),  # not watched: the library holds nothing of it
    ]
    answer = await asked(engine, "Crypto Briefing 对 NVDA 发了多少利空、多少利多？")
    found = engine.model.found  # type: ignore[attr-defined]
    theirs, everyone, bad, page, rest, story = (json.loads(text) for text, _ in found[:6])

    counted = {key: theirs["all"][key] for key in ("articles", "positive", "negative", "neutral", "material")}
    assert counted == {"articles": 3, "positive": 1, "negative": 1, "neutral": 1, "material": 1}
    (outlet,) = theirs["by_publisher"]  # one outlet, however its name was capitalised
    assert outlet["publisher"].lower() == "crypto briefing" and outlet["articles"] == 3
    assert (everyone["all"]["articles"], everyone["all"]["unrated"]) == (5, 1)  # what the rules filtered, too
    assert [(row["publisher"].lower(), row["articles"]) for row in everyone["by_publisher"]] == [
        ("crypto briefing", 4),
        ("reuters", 1),
    ]

    assert [row["title"] for row in bad["news"]] == ["Nvidia faces probe"] and bad["more"] is False
    assert [row["title"] for row in page["news"]] == ["Nvidia holds event", "Nvidia faces probe"]
    assert page["more"] is True and [row["id"] for row in rest["news"]] == [first] and rest["more"] is False
    assert page["news"][0]["source_grade"] == "来源不明" and page["news"][0]["status"] == "graded"

    assert (story["title"], story["text"]) == ("Nvidia wins order", "The whole text.")
    assert [other["publisher"] for other in story["also_told_by"]] == ["Reuters"]
    trust = story["how_far_to_trust_it"]
    assert trust["publishers"] == 2 and trust["measured_at"].startswith("now") and trust["level"]
    assert story["analyses_it_set_off"] == []
    assert [failed for _, failed in found[6:]] == [True, True]
    assert "no story with this id" in found[6][0] and "not on the watchlist" in found[7][0]

    told_steps = [step["text"] for step in answer["steps"] if step["kind"] == "tool"]
    assert told_steps[0] == "统计新闻库：nvda、crypto briefing" and told_steps[5] == "读一条新闻"
    # Looking changes nothing.
    assert engine.store.query("SELECT id, status, importance, sentiment FROM news ORDER BY id") == before
    assert answer["proposals"] == []


async def test_a_pinned_discussion_is_shown_to_the_answer_as_it_stands_until_it_is_unpinned(engine: Engine):
    """The rule: what the reader pins is background for the answer, read afresh each time, and no
    more than that - the question is still what the reader says to the assistant."""
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    shared = {"symbol": "NVDA", "advisory_id": None, "kind": "ask"}
    engine.store.add_discussion(
        {**shared, "role": "reader", "quote": "第二批定在 100", "text": "为什么是这个价位？"}
    )
    pending = engine.store.add_discussion({**shared, "role": "analyst", "status": "pending"})

    def shown() -> dict[str, Any]:
        return json.loads(engine.model.shown[-1].split("\n", 1)[1])  # type: ignore[attr-defined]

    first = await asked(engine, "接着刚才和分析师说的", pins=[{"kind": "discussion", "symbol": "nvda"}])
    (pinned,) = shown()["pinned_by_reader"]
    assert "NVDA" in pinned["what"] and "reader_now" in pinned["what"]
    (said,) = pinned["talk"]  # the answer still in the making is no part of it
    assert (said["who"], said["how"], said["about_this_passage"], said["said"]) == (
        "reader",
        "ask",
        "第二批定在 100",
        "为什么是这个价位？",
    )
    view = engine.assistant.view(first["thread"])
    # Kept as the conversation it is: a pin that names none is the one last spoken in.
    pin = {"kind": "discussion", "symbol": "NVDA", "thread": 1, "title": "为什么是这个价位？"}
    assert view["pins"] == [pin] and view["messages"][0]["pins"] == [pin]

    # As it stands: the analyst has answered since, and the next question sees that.
    engine.store.settle_discussion(pending, status="done", text="因为那里是支撑位。", model="m")
    await asked(engine, "那你怎么看？", first["thread"], pins=view["pins"])
    assert [row["who"] for row in shown()["pinned_by_reader"][0]["talk"]] == ["reader", "analyst"]
    assert shown()["reader_now"] == "那你怎么看？"

    # Unpinned: the next question goes without it, and the conversation no longer carries it.
    await asked(engine, "换个话题", first["thread"])
    assert "pinned_by_reader" not in shown() and engine.assistant.view(first["thread"])["pins"] == []

    # Only a conversation that is there can be pinned, and each only once.
    for missing in (
        {"kind": "discussion", "symbol": "AMD"},
        {"kind": "order", "symbol": "NVDA"},
        {"kind": "discussion", "symbol": "NVDA", "thread": 7},
    ):
        with pytest.raises(ValueError, match="不在了"):
            engine.converse("x", 0, [missing])
    await asked(engine, "再来", pins=[pin, {"kind": "discussion", "symbol": " nvda "}])
    assert engine.assistant.view()["pins"] == [pin]

    # Another conversation about the same stock is another pin, and each is shown as itself.
    engine.store.add_discussion({**shared, "thread": 2, "role": "reader", "text": "财报是哪天？"})
    other = {"kind": "discussion", "symbol": "NVDA", "thread": 2}
    await asked(engine, "两段都看看", pins=[pin, other])
    assert engine.assistant.view()["pins"] == [pin, other | {"title": "财报是哪天？"}]
    assert [[row["said"] for row in told["talk"]] for told in shown()["pinned_by_reader"]] == [
        ["为什么是这个价位？", "因为那里是支撑位。"],
        ["财报是哪天？"],
    ]

    # Without a pin the conversations are there to be read, one at a time, and reading changes nothing.
    engine.model.uses = [  # type: ignore[attr-defined]
        ("discussion", {"symbol": "nvda"}),
        ("discussion", {"symbol": "NVDA", "thread": 1}),
        ("discussion", {"symbol": "AMD"}),
        ("discussion", {"symbol": "NVDA", "thread": 7}),
    ]
    await asked(engine, "我和分析师聊过什么？")
    latest, first, *nothing = engine.model.found  # type: ignore[attr-defined]
    assert json.loads(latest[0])["thread"] == 2 and all(failed for _, failed in nothing)
    assert [row["thread"] for row in json.loads(latest[0])["conversations"]] == [2, 1]
    assert [row["who"] for row in json.loads(first[0])["talk"]] == ["reader", "analyst"]
    assert len(engine.store.discussion("NVDA", 1)) == 2 and len(engine.store.discussion("NVDA", 2)) == 1


def test_a_question_comes_over_the_api_with_what_the_reader_pinned(tmp_path, monkeypatch):
    with TestClient(create_app(config(tmp_path))) as client:
        engine = client.app.state.engine
        llm = type(engine.llm)
        monkeypatch.setattr(llm, "ready", property(lambda self: True))
        monkeypatch.setattr(llm, "can_use_tools", property(lambda self: True))
        monkeypatch.setattr(engine.llm, "answer", Model(engine.assistant).answer)
        engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
        engine.store.add_discussion({"symbol": "NVDA", "role": "reader", "kind": "ask", "text": "为什么？"})
        pin = {"kind": "discussion", "symbol": "NVDA", "thread": 1}
        view = client.post("/api/assistant", json={"text": "接着说", "pins": [pin]}).json()
        pin |= {"title": "为什么？"}
        assert view["pins"] == [pin] and view["messages"][0]["pins"] == [pin]
        gone = client.post("/api/assistant", json={"text": "x", "pins": [pin | {"symbol": "AMD"}]})
        assert gone.status_code == 409 and "不在了" in gone.json()["detail"]


async def test_the_longest_prompt_is_read_whole_before_a_change_to_it_is_drawn_up(engine: Engine):
    ours = SYSTEM["analyst"].text
    assert len(ours) > ANSWER_CHARS  # longer than any other tool's answer may be
    engine.model.uses = [("prompt", {"name": "analyst"})]  # type: ignore[attr-defined]
    await asked(engine, "研判的提示词是怎么写的？")
    [(text, failed)] = engine.model.found  # type: ignore[attr-defined]
    assert not failed and "The content is too long" not in text
    read = json.loads(text)  # cut short, it would not be whole JSON
    assert read["in_force"] == ours and read["state"] == "builtin"


async def test_a_prompt_changes_only_when_the_reader_applies_what_was_proposed(engine: Engine):
    ours = SYSTEM["analyst"].text
    passage = "Grasp the main issue."
    engine.model.uses = [  # type: ignore[attr-defined]
        ("prompt", {"name": "analyst"}),
        (
            "propose_prompt",
            {"name": "analyst", "change": "append", "text": "我只做长线。", "reason": "读者只做长线"},
        ),
        (
            "propose_prompt",
            {"name": "analyst", "change": "replace", "find": "不存在的一段", "text": "x", "reason": "r"},
        ),
        ("propose_prompt", {"name": "triage", "change": "restore", "reason": "恢复"}),  # it is ours already
        ("propose_prompt", {"name": "analyst", "change": "rewrite", "text": "-x", "reason": "r"}),
        (
            "propose_prompt",
            {"name": "analyst", "change": "replace", "find": passage, "text": "先抓主线。", "reason": "r"},
        ),
    ]
    answer = await asked(engine, "让研判更偏长线")
    read, proposed, missing, same, unusable, replaced = engine.model.found  # type: ignore[attr-defined]
    assert json.loads(read[0])["in_force"] == ours and json.loads(read[0])["before_changing_it"]
    assert not proposed[1] and "do not say that it has been changed" in proposed[0]
    assert (missing[1], same[1], unusable[1], replaced[1]) == (True, True, True, False)
    assert "character for character" in missing[0] and "the same as" in same[0] and "不能以" in unusable[0]

    added, swapped = answer["proposals"]
    assert (added["kind"], added["status"], added["title"]) == ("prompt", "open", "修改提示词“研判”")
    assert (
        added["before"] == ours
        and added["after"] == f"{ours}\n\n我只做长线。"
        and added["reason"] == "读者只做长线"
    )
    assert engine.llm.wording("analyst") == ours  # proposing changed nothing

    shown = await engine.assistant.apply(added["id"])
    assert engine.llm.wording("analyst") == f"{ours}\n\n我只做长线。"
    assert engine.llm.prompts()["analyst"]["state"] == "added"
    assert shown["proposals"][0]["status"] == "applied" and "生效" in shown["proposals"][0]["outcome"]
    assert "按助理的提议" in engine.store.activity(1)[0]["message"]

    # The other one was drawn up against a wording that is no longer in force: it is not applied blind.
    with pytest.raises(ValueError, match="又改过了"):
        await engine.assistant.apply(swapped["id"])
    with pytest.raises(ValueError, match="没有这样一条"):
        await engine.assistant.apply(added["id"])  # once
    assert engine.assistant.dismiss(swapped["id"])["proposals"][1]["status"] == "dismissed"
    with pytest.raises(ValueError, match="没有这样一条"):
        engine.assistant.dismiss("999-1")

    # The next answer is told what became of what it proposed.
    await asked(engine, "改好了吗", answer["thread"])
    earlier = json.loads(engine.model.shown[-1].split("\n", 1)[1])["conversation"][1]  # type: ignore[attr-defined]
    assert earlier["you_proposed"] == ["修改提示词“研判” (applied)", "修改提示词“研判” (dismissed)"]


async def test_the_watchlist_and_a_fresh_analysis_wait_for_the_reader_too(engine: Engine):
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    engine.model.uses = [  # type: ignore[attr-defined]
        (
            "propose_watchlist",
            {"add": ["amd", "NVDA", "NOPE1"], "remove": ["TSLA"], "reason": "同行里估值更低"},
        ),
        ("propose_analysis", {"symbol": "AMD", "note": "x"}),  # not watched yet
        (
            "propose_analysis",
            {"symbol": "NVDA", "note": "财报后毛利率下滑", "remember": "读者打算拿三年以上"},
        ),
    ]
    answer = await asked(engine, "选一只同行")
    watchlist, stranger, _ = engine.model.found  # type: ignore[attr-defined]
    assert (
        "AMD drafted" in watchlist[0]
        and "NVDA is already on the watchlist" in watchlist[0]
        and "TSLA is not on the watchlist" in watchlist[0]
    )
    assert stranger[1] and "not on the watchlist" in stranger[0]
    watch, analyse = answer["proposals"]
    assert (watch["kind"], watch["symbol"], watch["name"]) == ("watch", "AMD", "AMD")
    assert engine.store.watch("AMD") is None and engine.job_state("NVDA") is None

    await engine.assistant.apply(watch["id"])
    assert engine.store.watch("AMD")["name"] == "AMD"
    await engine.assistant.apply(analyse["id"])
    assert engine.job_state("NVDA") == "queued" and engine._queue["NVDA"]["trigger"] == "discussion"
    assert "毛利率" in engine._queue["NVDA"]["note"]
    notes = engine.store.background("NVDA")["notes"]
    assert [(note["kind"], note["text"]) for note in notes] == [("user", "读者打算拿三年以上")]


async def test_a_setting_is_named_as_the_page_names_it_and_changes_only_when_the_reader_applies(
    engine: Engine, monkeypatch
):
    engine.model.uses = [  # type: ignore[attr-defined]
        ("system", {}),
        ("propose_setting", {"setting": "plan.risk_budget_pct", "value": "8", "reason": "读者愿意多担一点"}),
        ("propose_setting", {"setting": "plan.risk_budget_pct", "value": "5", "reason": "r"}),  # it is 5 now
        ("propose_setting", {"setting": "plan.risk_budget_pct", "value": "0.1", "reason": "r"}),
        ("propose_setting", {"setting": "trading.standing_on_model", "value": "on", "reason": "r"}),
        ("propose_setting", {"setting": "plan.act_days", "value": "thu, tue", "reason": "只有这两天有空"}),
        ("propose_setting", {"setting": "alerts.min_importance", "value": "70", "reason": "少打扰一点"}),
        ("propose_setting", {"setting": "alerts.daily_model_budget_usd", "value": "5.25", "reason": "提醒"}),
    ]
    answer = await asked(engine, "把风险预算调到 8%，我只有周二周四能操作")
    system, proposed, same, low, switch, *_ = engine.model.found  # type: ignore[attr-defined]

    # A setting is read out as the reader will find it on the page, never by our own name for it alone.
    told = json.loads(system[0])
    budget = next(row for row in told["preferences"] if row["name"] == "plan.risk_budget_pct")
    assert budget["on_the_page"].startswith(
        "设置 → 计划与节点 → 一只股票最多让账户亏多少 → 单只股票的风险预算"
    )
    assert (budget["now"], budget["may_be"]) == (5.0, "0.5–100")
    assert "访问与下单" in told["trading"]["on_the_page"] and told["trading"]["enabled"] is False
    assert "plan_rules" not in told and "alpaca_secret_key" not in system[0]

    assert (
        not proposed[1]
        and "设置 → 计划与节点" in proposed[0]
        and "do not say that it has been changed" in proposed[0]
    )
    assert (same[1], low[1], switch[1]) == (True, True, True)
    assert "is already 5" in same[0] and "0.5 到 100" in low[0]
    assert "没有这样一项" in switch[0]  # what lets an order be sent is not the assistant's to propose

    budget, days, quieter, reminder = answer["proposals"]
    assert (budget["kind"], budget["title"]) == ("setting", "把“单只股票的风险预算（净值的 %）”改为 8")
    assert (budget["where"], budget["was"], budget["becomes"]) == (
        "设置 → 计划与节点 → 一只股票最多让账户亏多少",
        "5",
        "8",
    )
    assert "止损位" in budget["about"]  # the card says what the setting does in our words, not the model's
    assert (days["was"], days["becomes"]) == ("周一、周二、周三、周四、周五", "周二、周四")
    assert engine.settings["plan"]["risk_budget_pct"] == 5.0  # proposing changed nothing

    heard: list[tuple[str, dict]] = []
    publish = engine.hub.publish
    monkeypatch.setattr(
        engine.hub, "publish", lambda kind, data=None: (heard.append((kind, data)), publish(kind, data))
    )
    shown = await engine.assistant.apply(budget["id"])
    assert engine.settings["plan"]["risk_budget_pct"] == 8.0
    assert engine.store.load_settings()["plan"] == {"risk_budget_pct": 8.0}  # kept as the one override it is
    assert shown["proposals"][0]["status"] == "applied" and "立即生效" in shown["proposals"][0]["outcome"]
    # The pages hear of it: an open Settings page takes the new value, a plan card works its risk out again.
    assert ("settings", {"data_mode": "simulated", "sections": ["plan"]}) in heard and ("plan", {}) in heard
    assert "按助理的提议：把“单只股票的风险预算" in engine.store.activity(1)[0]["message"]

    # Changed by hand since it was drawn up: what the reader saw on the card no longer holds.
    engine.apply_settings({"plan": {"act_days": ["mon"]}})
    with pytest.raises(ValueError, match="又改过了"):
        await engine.assistant.apply(days["id"])
    assert engine.settings["plan"]["act_days"] == ["mon"]
    await engine.assistant.apply(quieter["id"])
    assert engine.settings["alerts"]["min_importance"] == 70
    models = dict(engine.settings["llm"])
    assert engine.settings["alerts"]["daily_model_budget_usd"] == 0
    assert "可在模型页设置暂停" in reminder["about"]
    assert not engine.settings["alerts"]["pause_routine"]
    await engine.assistant.apply(reminder["id"])
    assert engine.settings["alerts"]["daily_model_budget_usd"] == 5.25
    assert engine.settings["llm"] == models
    with pytest.raises(ValueError, match="没有这样一条"):
        await engine.assistant.apply(budget["id"])  # once


async def test_advanced_sizing_changes_only_after_apply(engine: Engine):
    from advisor.analytics.fundamentals import position_cap_pct

    def cap():
        return position_cap_pct(
            "A",
            79.5,
            6,
            most_pct=40,
            at_risk_pct=22.62,
            budget_pct=50,
            rules=engine.settings["tuning"],
        )

    engine.model.uses = [
        ("propose_setting", {"setting": "tuning.volatile_factor", "value": "0.75", "reason": "换用新折扣"}),
        ("propose_setting", {"setting": "trading.standing", "value": "on", "reason": "不可改"}),
    ]
    old_cap = cap()
    answer = await asked(engine, "把高波动系数改为 0.75")
    [proposal] = answer["proposals"]
    assert old_cap == cap() == 24
    assert "tuning" not in engine.store.load_settings()
    await engine.assistant.apply(proposal["id"])
    assert cap() == 30
    assert engine.store.load_settings()["tuning"] == {"volatile_factor": 0.75}
    assert not engine.settings["trading"]["standing"]


async def test_the_reader_is_told_in_their_language_and_the_model_in_ours(engine: Engine, monkeypatch):
    """What an answer looked up, a proposal's card, what applying it did and the activity log are the
    reader's: written in the language in force, a proposal when it is drawn up and kept so. What a tool
    answers is the model's and stays as it is. The English is the test's own: what is tested is which
    sentences are looked up, each whole, not how the table words them."""
    english = {
        "、": ", ",
        "{label}：{subject}": "{label}: {subject}",
        "对比多只股票": "Comparing stocks",
        "提议增减自选股": "Proposing watchlist changes",
        "拟一处提示词修改": "Drafting a change to a prompt",
        "把 {symbol} 加入自选": "Add {symbol} to the watchlist",
        "修改提示词“{title}”": "Reword the prompt “{title}”",
        "研判": "Analysis",
        "已恢复内置版本，从下一次调用起生效": "Restored to the built-in version; in force from the next call",
        "按助理的提议：{title}（{outcome}）": "As the assistant proposed: {title}. {outcome}",
        "设置 → 访问与下单（只能由读者自己在页面上改）": (
            "Settings → Access and orders (only the reader can change these, on the page)"
        ),
        "重新研判 {symbol}": "Analyse {symbol} again",
        "读者与助理讨论后提出：{note}": "The reader raised with the assistant: {note}",
    }
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    ours, added = SYSTEM["analyst"].text, {"name": "analyst", "change": "append", "text": "我只做长线。"}

    async def analysed_again() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        """The assistant reads how things stand and proposes analysing NVDA again, which the reader applies:
        what the system tool answered, the system tool as the model was told it, and the proposal."""
        engine.model.uses = [  # type: ignore[attr-defined]
            ("system", {}),
            ("propose_analysis", {"symbol": "NVDA", "note": "毛利率下滑"}),
        ]
        reply = await asked(engine, "毛利率在下滑，要不要重新研判")
        told = json.loads(engine.model.found[-2][0])  # type: ignore[attr-defined]
        system_tool = next(spec for spec in engine.model.offered if spec["name"] == "system")  # type: ignore[attr-defined]
        (proposal,) = reply["proposals"]
        await engine.assistant.apply(proposal["id"])
        return told, system_tool, proposal

    # In Chinese, each outcome reads as it always has: one sentence, as the reader knows it.
    engine.model.uses = [("propose_prompt", added | {"reason": "r"})]  # type: ignore[attr-defined]
    first = await asked(engine, "让研判更偏长线")
    shown = await engine.assistant.apply(first["proposals"][0]["id"])
    assert shown["proposals"][0]["outcome"] == "已加上补充，从下一次调用起生效"
    assert engine.store.activity(1)[0]["message"] == (
        "按助理的提议：修改提示词“研判”（已加上补充，从下一次调用起生效）"
    )

    # The analysis it proposes is set off by a note the queue shows the reader.
    told, system_tool, analyse = await analysed_again()
    assert told["trading"]["on_the_page"] == "设置 → 访问与下单（只能由读者自己在页面上改）"
    assert analyse["title"] == "重新研判 NVDA"
    # Taken out of the queue: a stock already waiting keeps the note it was first queued with.
    assert engine._queue.pop("NVDA")["note"] == "读者与助理讨论后提出：毛利率下滑"

    wording.use("en")
    engine.model.uses = [  # type: ignore[attr-defined]
        ("compare", {"symbols": ["NVDA", "AMD"]}),
        ("propose_watchlist", {"add": ["amd"], "reason": "同行里估值更低"}),
        ("propose_prompt", {"name": "analyst", "change": "restore", "reason": "r"}),
    ]
    answer = await asked(engine, "选一只同行，再把研判的提示词恢复原样")
    assert [step["text"] for step in answer["steps"] if step["kind"] == "tool"] == [
        "Comparing stocks: NVDA, AMD",
        "Proposing watchlist changes",
        "Drafting a change to a prompt: analyst",
    ]
    drafted = engine.model.found[-2]  # type: ignore[attr-defined]
    assert drafted[0].startswith("AMD drafted")  # what the model is answered is ours
    watch, restore = answer["proposals"]
    assert (watch["title"], restore["title"]) == ("Add AMD to the watchlist", "Reword the prompt “Analysis”")

    shown = await engine.assistant.apply(restore["id"])
    assert engine.llm.wording("analyst") == ours
    assert shown["proposals"][1]["outcome"] == "Restored to the built-in version; in force from the next call"
    assert engine.store.activity(1)[0]["message"] == (
        "As the assistant proposed: Reword the prompt “Analysis”. "
        "Restored to the built-in version; in force from the next call"
    )

    # Where the reader changes a setting, and why an analysis was set off, are said in the reader's words
    # (the model names the place to them, the queue shows the note); what a tool does is told as ours.
    told, system_tool, analyse = await analysed_again()
    assert (
        told["trading"]["on_the_page"]
        == "Settings → Access and orders (only the reader can change these, on the page)"
    )
    assert system_tool["description"].startswith("The state and settings of the dashboard now")
    assert analyse["title"] == "Analyse NVDA again"
    assert engine._queue["NVDA"]["note"] == "The reader raised with the assistant: 毛利率下滑"

    # Kept as it was written: the reader who goes back to Chinese finds the card as it was drawn up.
    wording.use(wording.SOURCE)
    kept = engine.assistant.view(answer["thread"])["messages"][-1]["proposals"]
    assert [made["title"] for made in kept] == ["Add AMD to the watchlist", "Reword the prompt “Analysis”"]


async def test_an_english_reader_is_served_by_tools_that_answer_in_english(engine: Engine):
    engine.apply_settings({"reader": {"language": "en"}})
    engine.store.add_watch("NVDA", "NVIDIA CORP", "0000000001")
    found: dict[str, str] = {}
    async with engine.assistant.session(0, lambda note: None) as door:

        async def looked_up(name: str, **given: Any) -> Any:
            text, failed = await engine.assistant._called(door, name, given)
            assert not failed, (name, given, text[:200])
            found[f"{name} {given}"] = text
            return json.loads(text)

        # The groups of settings are named as the page names them, and are asked for by those names.
        groups = (await looked_up("system"))["advanced_groups"]
        assert len(groups) == 5 and "Evidence and data" in groups
        for group in [*groups, "fixed"]:
            assert await looked_up("tuning_settings", group=group)
        await looked_up("stock", symbol="NVDA")
        await looked_up("compare", symbols=["NVDA", "AMD", "NOPE1"])
        for name in ("account", "watchlist", "team", "prompts"):
            await looked_up(name)
    assert {asked: runs for asked, text in found.items() if (runs := CHINESE.findall(text))} == {}


async def test_the_team_is_told_whole_on_a_busy_day_and_without_opencodex(engine: Engine, monkeypatch):
    """English is the longest it gets: every task saying it has no model, and every role a full log."""
    engine.apply_settings({"reader": {"language": "en"}})

    async def missing() -> str:
        raise OpencodexError("There is no opencodex on this machine: " + "x" * 160)

    monkeypatch.setattr(engine.llm.opencodex, "ensure", missing)
    for area in ("assistant", "news", "analysis", "trade"):
        for _ in range(ACTIVITY_PER_ROLE):
            engine.store.log(area, "x" * 900)
    async with engine.assistant.session(0, lambda note: None) as door:
        text, failed = await engine.assistant._called(door, "team", {})
    told = json.loads(text)  # cut short, it would not be whole JSON
    assert not failed and told["on_the_page"] and told["decisions"]["uses"]
    assert all(row["problem"] for role in told["roles"] for row in role["models"])
    assert [len(told["activity"][role]) for role in ("lead", "researcher", "planner", "trader")] == [6] * 4


def test_the_tools_are_open_to_one_answer_and_only_while_it_is_in_the_making(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        assistant = client.app.state.engine.assistant
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        assert client.post("/mcp/tools", json=call).status_code == 401
        assert (
            client.post("/mcp/tools", json=call, headers={"Authorization": "Bearer guess"}).status_code == 401
        )

        notes: list[dict] = []

        async def through_the_door() -> tuple[str, list[str], dict]:
            async with assistant.session(7, notes.append) as door:
                key = door.environment[KEY_VARIABLE]
                assert door.server["url"].endswith("/mcp/tools") and key not in json.dumps(door.server)
                listed = await assistant.respond(door, call)
                names = [tool["name"] for tool in listed["result"]["tools"]]
                assert tuple(names) == door.names
                for _ in range(CALLS_PER_ANSWER):
                    await assistant._called(door, "prompts", {})
                spent = await assistant.respond(
                    door, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "prompts"}}
                )
                return key, names, spent["result"]

        key, names, spent = asyncio.run(through_the_door())
        assert {"account", "stock", "compare", "news", "propose_prompt", "propose_watchlist"} <= set(names)
        assert {"news_tally", "story", "discussion"} <= set(names)
        assert not any("order" in name and name != "orders" for name in names)  # nothing that trades
        assert spent["isError"] and "can make no more" in spent["content"][0]["text"]
        assert notes[0] == {"kind": "tool", "text": "查看提示词清单"}
        # The answer is given: its key opens nothing any more.
        assert (
            client.post("/mcp/tools", json=call, headers={"Authorization": f"Bearer {key}"}).status_code
            == 401
        )


async def test_an_answer_that_fails_says_so_and_keeps_what_it_did(engine: Engine):
    engine.model.uses = [("account", {})]  # type: ignore[attr-defined]
    engine.model.fails = LLMError("claude-opus-5-5 超过了时间上限")  # type: ignore[attr-defined]
    answer = await asked(engine, "查一下账户")
    assert answer["status"] == "failed" and "超过了时间上限" in answer["text"]
    assert [step["text"] for step in answer["steps"]] == ["读取账户与持仓"] and answer["seconds"] >= 0
    assert engine.assistant._doors == {} and engine.assistant._progress == {}


async def test_signing_in_to_robinhood_puts_its_reading_tools_in_the_assistants_hands(engine: Engine):
    class SignedIn:
        connected = True
        asked: list[tuple[str, dict]] = []  # noqa: RUF012 - one stand-in, one list

        async def offered(self) -> list[dict]:
            schema = {"type": "object", "properties": {}}
            return [
                {"name": "get_portfolio", "description": "Portfolio and buying power", "inputSchema": schema}
            ]

        async def call(self, tool: str, arguments: dict) -> str:
            self.asked.append((tool, arguments))
            return '{"equity": "1234.50"}'

        async def close(self) -> None: ...

    engine.connections.robinhood = SignedIn()  # type: ignore[assignment]
    engine.model.uses = [(f"{ROBINHOOD}get_portfolio", {"account_number": "1"})]  # type: ignore[attr-defined]
    answer = await asked(engine, "Robinhood 账户里有多少钱")
    assert engine.model.found == [('{"equity": "1234.50"}', False)]  # type: ignore[attr-defined]
    assert SignedIn.asked == [("get_portfolio", {"account_number": "1"})]
    assert answer["steps"][0]["text"] == "查 Robinhood（get_portfolio）"
    async with engine.assistant.session(1, lambda note: None) as door:
        passed = next(spec for spec in door.specs if spec["name"] == f"{ROBINHOOD}get_portfolio")
    assert passed["description"].startswith("[The reader's Robinhood account and market data]")


def test_the_assistant_says_why_it_cannot_answer_on_a_channel_without_tools(tmp_path, monkeypatch):
    with TestClient(create_app(config(tmp_path))) as client:
        llm = type(client.app.state.engine.llm)
        monkeypatch.setattr(llm, "ready", property(lambda self: True))
        monkeypatch.setattr(llm, "can_use_tools", property(lambda self: False))
        assert "opencodex" in client.get("/api/assistant").json()["unready"]
        refused = client.post("/api/assistant", json={"text": "你好"})
        assert refused.status_code == 409 and "opencodex" in refused.json()["detail"]
        assert client.post("/api/assistant/proposals/1-1").status_code == 400
        assert client.delete("/api/assistant/proposals/x").status_code == 400


def test_a_run_with_the_dashboards_tools_is_given_them_the_web_and_nothing_else():
    door = SimpleNamespace(
        server={"type": "http", "url": "http://127.0.0.1:8600/mcp/tools"}, names=("account", "propose_prompt")
    )
    pages = {"type": "http", "url": "http://127.0.0.1:8600/mcp/pages"}
    job = Job("assistant", "anthropic/claude-opus-5-5", "medium", True, door)
    arguments = _claude_arguments("system", {"type": "object"}, job, pages=pages)
    option = dict(pairwise(arguments))
    assert option["--tools"] == "WebSearch"  # of Claude Code's own tools, the search and no other
    assert option["--allowedTools"] == (
        f"WebSearch,{READ_PAGE},mcp__{DASHBOARD}__account,mcp__{DASHBOARD}__propose_prompt"
    )
    assert json.loads(option["--mcp-config"]) == {"mcpServers": {"pages": pages, DASHBOARD: door.server}}
    assert "--strict-mcp-config" in arguments and "--agents" not in arguments

    # Told not to search this time (a second try that only repairs the answer's structure): the tools stay.
    offline = _claude_arguments("system", {"type": "object"}, job._replace(research=False), pages=pages)
    option = dict(pairwise(offline))
    assert option["--tools"] == "" and option["--allowedTools"].startswith(f"mcp__{DASHBOARD}__account")
    assert list(json.loads(option["--mcp-config"])["mcpServers"]) == [DASHBOARD]


async def test_event_recipe_from_chat_needs_application_and_keeps_order_authority_separate(engine: Engine):
    engine.settings.update(
        {
            "events": {"enabled": True, "paid": True, "brave_api_key": "demo-only-key"},
            "sources": {"google_news": True},
        }
    )
    engine.model.uses = [  # type: ignore[attr-defined]
        ("event_monitors", {}),
        (
            "propose_event_monitor",
            {
                "what": "US CPI",
                "methods": ["news", "agency", "search"],
                "interval": 1800,
                "query": "US CPI BLS",
                "reason": "官方发布配合新闻覆盖",
            },
        ),
        (
            "propose_event_monitor",
            {"what": "bad", "methods": ["news", "search"], "query": "buy 100 shares", "reason": "x"},
        ),
    ]
    answer = await asked(engine, "盯一下美国 CPI，告诉我每天多少钱")
    current, proposed, bad = engine.model.found  # type: ignore[attr-defined]
    assert not current[1] and not proposed[1] and bad[1]
    assert json.loads(proposed[0])["estimate"]["daily_usd"] == 0.24
    (made,) = answer["proposals"]
    assert made["kind"] == "event_monitor" and "demo-only-key" not in str(made)
    assert not engine.store.monitors()
    engine.settings.update({"events": {"daily_cents": 400}})
    with pytest.raises(ValueError, match="预算"):
        await engine.assistant.apply(made["id"])
    engine.settings.update({"events": {"daily_cents": 500}})
    result = await engine.assistant.apply(made["id"])
    assert result["proposals"][0]["status"] == "applied"
    (saved,) = engine.store.monitors()
    assert not saved["automatic"] and saved["spec"]["recipe"]["interval"] == 1800
    assert not engine.settings["trading"]["enabled"] and not engine.store.event_watches()
    with pytest.raises(ValueError):
        await engine.assistant.apply(made["id"])
