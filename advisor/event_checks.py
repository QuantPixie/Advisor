"""What a finding of the monitors means for the plan in force, asked before any full analysis.

A finding is filed as an article of its own and judged by the newsroom. Then a small model holds it
against the plan here: it leaves the plan alone, says how an awaited event turned out, or calls for a new
analysis (``Engine.follow_up``). The same goes for a page that a web check of a move brought in and that is
worth an analysis, though it is about none of the plan's events. What a feed brought and the newsroom finds
worth an analysis has that question in the analysis itself, by the rule for all news, and is only brought
forward. The answer is kept with the finding. Nobody is alerted from here, and no order is sent: a plan one
of whose events has an order or a signed watch on it is left to those, unless what was found is worth an
analysis by itself.

What waits here is known by its uid. The number of an article that is deleted may be given to another.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from . import wording
from .fact_history import says_no_more
from .store import MONITORED
from .util import iso, parse_iso, utcnow

if TYPE_CHECKING:
    from .engine import Engine

log = logging.getLogger("advisor")

WAIT = timedelta(minutes=5)  # for the newsroom's own judgment of a story, which usually takes seconds
COLLECT = timedelta(minutes=15)  # for the newsroom to collect a filing and judge it
GIVEN_UP = timedelta(minutes=30)  # after this a finding is no longer said to be under way
SPACING = 60  # seconds between two questions about one stock. What is found meanwhile shares the next.
NO_EVENT = frozenset({""})  # stands for the monitors of a page that is about none of the plan's events


def it_happened(bearing: dict[str, Any]) -> str:
    return wording.say(
        "计划里的“{what}”已有结果：{label}。{reason}",
        what=bearing["what"],
        label=bearing["label"],
        reason=bearing["reason"],
    )


class PlanChecks:
    def __init__(self, app: Engine) -> None:
        self.app = app
        self.store = app.store
        # An article, or a filing by the uid the newsroom will give it, and the stock it was found for:
        # until when it waits to be judged.
        self._expected: dict[tuple[str, str], datetime] = {}
        self._waiting: dict[str, list[str]] = {}
        self._busy: set[str] = set()

    # --- from the monitors and the newsroom ---------------------------------------------

    def confirmed(self, news_id: int, symbol: str) -> None:
        """A monitor is sure of this story. It is taken up as soon as the newsroom has judged it."""
        row = self.store.news(news_id)
        if row and row["status"] == "new":
            self._expected[row["uid"], symbol] = utcnow() + WAIT
        elif row:
            self.take(row, [symbol])

    def asked_anew(self, symbol: str, row: dict[str, Any]) -> None:
        """The question about this news left it open: what a monitor found of it waits on."""
        if self._followed(symbol, row):
            self.confirmed(row["id"], symbol)

    def expected(self, uid: str, symbol: str) -> None:
        """The same for a filing the newsroom has yet to collect."""
        self._expected[uid, symbol] = utcnow() + COLLECT

    def brought_again(self, news_id: int, symbol: str) -> None:
        """A web check of a move came upon a page that is on file already, perhaps for another stock. If the
        newsroom has judged it, it will not say so again."""
        row = self.store.news(news_id)
        if row and row["status"] != "new" and symbol in self._unclaimed(row):
            self.take(row, [symbol])

    def judged(self, judged: dict[str, Any]) -> None:
        """The newsroom has made up its mind about an article."""
        if not self._expected and judged["source"] not in MONITORED:
            return
        row = self.store.news(judged["id"])
        if row is None:
            return
        symbols = [symbol for uid, symbol in self._expected if uid == row["uid"]]
        for symbol in symbols:
            del self._expected[row["uid"], symbol]
        if row["source"] in MONITORED:
            # One that is judged late has been given up here. Now that it can be asked about, it is.
            symbols = [*(symbols or self.store.reopen_finding(row["id"])), *self._unclaimed(row)]
        self.take(row, list(dict.fromkeys(symbols)))

    def overdue(self) -> None:
        """A story nobody has judged in time is held against the plan as it stands."""
        now = utcnow()
        for (uid, symbol), until in list(self._expected.items()):
            if until > now:
                continue
            del self._expected[uid, symbol]
            if row := self.store.news_of(uid):
                self.take(row, [symbol])
        self.store.forgo_checks(iso(now - GIVEN_UP), wording.say("没能对照计划，线索已保留。"))

    def forget(self, symbol: str) -> None:
        """The reader has stopped following this stock."""
        self._waiting.pop(symbol, None)
        self._expected = {key: until for key, until in self._expected.items() if key[1] != symbol}

    def resume(self) -> None:
        """After a restart: what was waiting for an answer asks again, an analysis that was called for and
        not written since is called for again, and what was being searched is over."""
        self.store.forgo_lookups(wording.say("服务重启，这次联网查证没有完成。"))
        now, fresh = utcnow(), timedelta(hours=self.app.settings["analysis"]["fresh_hours"])
        for found in self.store.findings(iso(now - fresh), limit=-1):
            symbol, result = found["symbol"], found["result"]
            row = self.store.news(found["news_id"]) if found["news_id"] else None
            if result == "checking" and found["at"] >= iso(now - GIVEN_UP):
                if row:
                    self.confirmed(row["id"], symbol)
                elif found["source"] in ("sec", "exhibit"):
                    self.expected("sec:" + found["doc_key"][:20], symbol)
            elif found["owed"] and row and self._followed(symbol, row, result):
                self._call(symbol, [row["id"]], found["note"], uncapped=found["owed"] > 1)
        for page in self.store.pages_owed(iso(now - fresh)):
            if self.app.discovery.active:
                self._call(page["symbol"], [page["news_id"]], page["note"], uncapped=page["owed"] > 1)
        for row in self.store.unread_pages(iso(now - fresh)):
            self.take(row, self._unclaimed(row))

    # --- the answer ---------------------------------------------------------------------

    async def _bearing(self, symbol: str, leads: list[dict[str, Any]], **how: Any) -> dict[str, Any] | None:
        try:
            return await self.app.planner.weigh(symbol, leads, **how)
        except Exception as error:
            log.exception("weighing what was found about %s against its plan failed", symbol)
            self.store.log_error(
                "event_monitor",
                wording.say(
                    "{symbol} 新闻与计划对照失败（{kind}）", symbol=symbol, kind=type(error).__name__
                ),
            )
            return None

    def _followed(self, symbol: str, row: dict[str, Any], result: str = "checking") -> frozenset[str]:
        """The monitors that found this article, with this result so far, and that the reader still has
        running. None of them for an article that is gone, or a stock that is no longer followed."""
        discovery, now = self.app.discovery, self.store.news_of(row["uid"])
        if now is None or not (discovery.active and self.store.watch(symbol)):
            return frozenset()
        return self.store.still_followed(symbol, now["id"], discovery.config["automatic"], result) or (
            NO_EVENT if symbol in self._unclaimed(now) else frozenset()
        )

    def _unclaimed(self, row: dict[str, Any]) -> list[str]:
        """The stocks this page of a monitor is worth an analysis for, without being about an event of
        their plans, and where nobody has made anything of it. One that was removed since has lost it."""
        if row["source"] not in MONITORED or not self.app.earns_analysis(row):
            return []
        linked = self.store.known_news_symbols([row["uid"]]).get(row["uid"], ())
        return [
            symbol
            for symbol in row["symbols"]
            if symbol in linked
            and self.store.watch(symbol)
            and self._read(symbol, row) is None
            and not self.store.handed_on(symbol, row["id"])
        ]

    def _read(self, symbol: str, row: dict[str, Any]) -> str | None:
        """What became of an article that has been read for this stock. One on several stocks, of which some
        may be gone by now, says that it was read, and not for which of them."""
        if row["symbols"] != [symbol]:
            return None
        if row["status"] == "weighed":
            return row["plan_note"]
        return wording.say("之前的研判已经处理过这条消息。") if row["status"] == "analyzed" else None

    def pledged(self, symbol: str) -> bool:
        """Whether an order or a signed watch hangs on an event of the plan in force."""
        current = self.app.planner._current(symbol)
        return bool(current) and any(
            self.store.review_has_order(current[0]["id"], point["id"])
            or self.app.planner.source_watched(current[0]["id"], point["id"])
            for point in current[1]["checkpoints"]
        )

    def settled(
        self,
        symbol: str,
        news_ids: list[int],
        result: str,
        note: str = "",
        *,
        over: tuple[str, ...] = (),
        event: str = "",
        uncapped: bool = False,
    ) -> bool:
        """Keep what these articles meant with every finding of them (``Store.settle_finding``)."""
        kept = self.store.settle_finding(
            symbol, news_ids, result, note, over=over, event=event, uncapped=uncapped
        )
        if kept:
            self.app.hub.publish("event_monitor", {"symbol": symbol})
        return kept > 0

    def came_true(self, symbol: str, news_ids: list[int], event: str, note: str, *, alone: bool) -> None:
        """An event has its outcome: that is what was found for it came to. A story that was found for
        others and was ``alone`` in the question has it as well, for no other could have said it. What else
        was found is read by the analysis that follows, which is the plan's own business. Where nothing
        was found for the event, that says why it is called for."""
        kept = self.settled(symbol, news_ids, "outcome", note, event=event)
        if not kept and alone:
            kept = self.settled(symbol, news_ids, "outcome", note)
        self.settled(symbol, news_ids, "rethink", "" if kept else note, over=("checking",), uncapped=True)

    def take(self, row: dict[str, Any], symbols: list[str]) -> None:
        by_itself = self.app.newsworthy(row) if row["source"] not in MONITORED else []
        for symbol in symbols:
            if not self._followed(symbol, row):  # stopped since: from here on it is ordinary news
                self._stopped(symbol, row)
            elif symbol in by_itself:
                # It has an analysis of its own, asked for once more where a restart has lost that. An
                # awaited event does not wait for the rest of the story. A new plan can end an order on
                # file, so where one hangs on an event it does.
                delay = None if self.pledged(symbol) else 0
                self.app.request_analysis(symbol, trigger="news", news_ids=[row["id"]], delay=delay)
            else:
                self._waiting.setdefault(symbol, []).append(row["uid"])
                if symbol not in self._busy:
                    self._busy.add(symbol)
                    self.app._spawn(self._rounds(symbol))

    def _stopped(self, symbol: str, row: dict[str, Any]) -> None:
        if now := self.store.news_of(row["uid"]):
            self.settled(symbol, [now["id"]], "", wording.say("监测已停止，没有对照计划。"))

    async def _rounds(self, symbol: str) -> None:
        try:
            while uids := self._waiting.pop(symbol, None):
                await self._check(symbol, uids)
                await asyncio.sleep(SPACING)
        finally:
            self._busy.discard(symbol)

    def _before(self, symbol: str, row: dict[str, Any]) -> str | None:
        """Why this article leaves the plan alone, where one that says as much was answered already. What
        that one came to stays with it: this one may have been found for another event."""
        since = parse_iso(row["published_at"]) - timedelta(hours=self.app.settings["tuning"]["cluster_hours"])
        told = self.store.told_before(symbol, row, iso(since))
        told = [row, *(other for other in told if says_no_more(row, other))]
        if known := self.store.finding_result(symbol, [other["id"] for other in told]):
            return known["note"] if known["result"] == "none" else wording.say("是已处理消息的复述。")
        return next((note for other in told if (note := self._read(symbol, other)) is not None), None)

    async def _check(self, symbol: str, uids: list[str]) -> None:
        """One question for what was found for the same events, since an answer settles one of them."""
        pledged, weighs = self.pledged(symbol), self.app.settings["analysis"]["weigh_news"]
        asked: dict[frozenset[str], list[dict[str, Any]]] = {}
        for row in filter(None, map(self.store.news_of, dict.fromkeys(uids))):
            found, worth = [row["id"]], self.app.earns_analysis(row)
            if (before := self._before(symbol, row)) is not None:
                self.settled(symbol, found, "none", before, over=("checking",))
                self._weighed(found, before)
            elif not (monitors := self._followed(symbol, row)):
                self._stopped(symbol, row)
            elif pledged and not worth:
                note = wording.say("计划里有预授权订单或已签授权，到点按原条件判断，不提前改动。")
                self.settled(symbol, found, "", note)
            elif weighs:
                asked.setdefault(monitors, []).append(row)
            elif worth:  # news is analysed without being held against the plan first
                self._again(symbol, found)
            else:
                self.settled(symbol, found, "")
        for rows in asked.values():
            await self._ask(symbol, rows)

    async def _ask(self, symbol: str, rows: list[dict[str, Any]]) -> None:
        leads: list[dict[str, Any]] = []
        for row in sorted(rows, key=lambda row: -len(row["summary"] + row["content"])):
            if not any(says_no_more(row, other) for other in leads):
                leads.append(row)

        def wanted() -> bool:
            return all(self._followed(symbol, row) for row in rows)

        bearing = await self._bearing(symbol, leads, lead=wanted) if wanted() else None
        leads = [lead for lead in leads if self.store.as_read(lead)]
        answered = [
            row
            for row in rows
            if self.store.as_read(row) and any(row is lead or says_no_more(row, lead) for lead in leads)
        ]
        for row in rows:
            if row not in answered:  # a feed has revised it, or what stood for it, so it is asked about anew
                self.confirmed(row["id"], symbol)
        found = [row["id"] for row in answered]
        if bearing is None:
            self._unanswered(symbol, answered)
            return
        effect, reason, uncapped = bearing["effect"], bearing["reason"], bool(bearing.get("uncapped"))
        if effect == "outcome":
            reason, uncapped = it_happened(bearing), True
            self.came_true(symbol, found, bearing["what"], reason, alone=len(leads) == 1)
        else:
            self.settled(symbol, found, effect, reason, uncapped=uncapped)
        if effect == "none":
            self.app._checked(symbol, len(found), reason)
            self._weighed(found, reason)
        elif effect in ("outcome", "rethink"):
            # Where the plan has moved on because of it, or an order the reader confirmed hangs on the
            # answer, the analysis that follows is the plan's own business.
            self._call(symbol, found, reason, uncapped=uncapped)

    def _weighed(self, news_ids: list[int], reason: str) -> None:
        """The plan stands, and the news list says why. What a feed brought is marked by its own question
        alone."""
        rows = self.store.news_by_ids(news_ids)
        own = [r["id"] for r in rows if r["source"] in MONITORED and r["status"] != "analyzed"]
        if own:
            self.store.weigh_news(own, reason)
            self.app.hub.publish("news", {"count": len(own)})

    def _unanswered(self, symbol: str, rows: list[dict[str, Any]]) -> None:
        """What is over is left. The rest is asked about once more without it. Where nothing is over, no
        model could say: what is worth an analysis has one, like any news, and the rest stays on the page."""
        left = [row for row in rows if self._followed(symbol, row)]
        for row in rows:
            if row not in left:
                self._stopped(symbol, row)
        if len(left) < len(rows):
            if left:
                self._waiting.setdefault(symbol, []).extend(row["uid"] for row in left)
            return
        worth = [row["id"] for row in rows if self.app.earns_analysis(row)]
        if worth:
            self._again(symbol, worth)
        self.settled(
            symbol,
            [row["id"] for row in rows if row["id"] not in worth],
            "",
            wording.say("没能对照计划，线索已保留。"),
        )

    def _again(self, symbol: str, news_ids: list[int]) -> None:
        self.settled(symbol, news_ids, "rethink")
        self._call(symbol, news_ids)

    def _call(self, symbol: str, news_ids: list[int], note: str = "", *, uncapped: bool = False) -> None:
        """Have the plan written anew. That can end an order on file, so where one hangs on an event it is
        not brought forward."""
        if self.store.watch(symbol):
            wait = self.app.settings["analysis"]["debounce_seconds"] if self.pledged(symbol) else 0
            self.app.follow_up(symbol, news_ids, note=note, uncapped=uncapped, delay=wait)

    def written(self, symbol: str, news_ids: list[int]) -> None:
        """An analysis that read these articles is on file: what was found of their stories owes none. Where
        that was during the analysis, and a feed brought the article, this is its answer."""
        news = [row["id"] for row in self.store.news_by_ids(news_ids) if row["source"] not in MONITORED]
        self.settled(symbol, news, "rethink", over=("checking",))
        self.store.findings_read(symbol, news_ids)
