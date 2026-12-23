"""What the events page and the team page show of the monitors: what they found and what it came to,
what waits for the reader, and which sources are silent.

It reads what is on file and decides nothing. A finding that has been waiting for its answer for a
quarter of an hour is shown without one, so that a page never says that something is still under way
when nobody is at it any more.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from . import event_policy as policy
from . import wording
from .analytics import plan as plan_rules
from .event_meter import SEARCH_LIMIT
from .event_monitor import day_start
from .store import MONITORED
from .util import MARKET_TZ, iso, market_day, parse_iso, utcnow

if TYPE_CHECKING:
    from .engine import Engine

RECENT = timedelta(days=7)
SHOWN = 30
UNDER_WAY = timedelta(minutes=15)
SILENT = timedelta(minutes=2)  # a source that answers again sooner is no fault
LAST_WORD = timedelta(minutes=30)  # how long one that is only asked now and then counts as failing
ANSWERS = ("outcome", "rethink", "none")
STATES = (*ANSWERS, "checking", "looking", "sent")  # the first that a story has reached is shown
# These notice that something happened. None of them can stand in for a source that says what.
SIGNALS = {"move", "quick", "halt", "deep"}


def _answered(step: dict[str, Any]) -> str:
    """When an event got its outcome, or nothing. One that a model gave stays open for the reader to
    change, so the step is not settled by it."""
    if step.get("status") not in ("due", "done"):
        return ""
    if (step.get("verdict") or {}).get("answer") in (None, "", "unclear"):
        return ""
    return step.get("settled_at") or step.get("told_at") or ""


def findings(app: Engine, now: datetime, symbol: str = "") -> list[dict[str, Any]]:
    """The last days' findings, newest first. The events, sources and tellings of one story on one
    stock are one finding, and so is what bears the very headline of a report the feeds brought."""
    states: dict[int, dict[str, dict[str, Any]]] = {}
    answered: set[tuple[int, str]] = set()
    stories: dict[tuple, list[dict[str, Any]]] = {}
    rows = [row for row in app.store.findings(iso(now - RECENT)) if not symbol or row["symbol"] == symbol]
    news = [row for row in rows if row["cluster_id"] and row["desk"] not in MONITORED]
    reported = {(row["symbol"], row["headline"].casefold()): row["cluster_id"] for row in news}
    for row in rows:
        state, settled = row["result"], row["settled_at"]
        if state == "sent":
            # Whoever reads the originals answers on the plan. The last thing sent there led to it.
            aid, event = row["advisory_id"], row["event_id"]
            if aid not in states:
                states[aid] = app.store.plan_states(aid)
            at = _answered(states[aid].get(event) or {})
            if (aid, event) not in answered and at and at >= row["at"]:
                state, settled = "outcome", at
                answered.add((aid, event))
        elif state in ("checking", "looking") and now - parse_iso(row["at"]) > UNDER_WAY:
            state = ""
        row |= {"state": state if state in STATES else "", "settled": settled}
        told = (row["headline"] or row["title"]).casefold()
        # A move says the same of another day in the same words.
        apart = (told, row["doc_key"] if row["source"] in SIGNALS else "")
        story = row["cluster_id"] if row["desk"] not in MONITORED else reported.get((row["symbol"], told))
        stories.setdefault((row["symbol"], story or apart), []).append(row)
    found = []
    for rows in stories.values():
        first = rows[-1]
        best = min(rows, key=lambda r: (STATES.index(r["state"]) if r["state"] else len(STATES), r["id"]))
        title, publisher = first["headline"] or first["title"], first["publisher"] or ""
        if publisher and publisher.casefold() not in title.casefold():
            title = f"{title} - {publisher}"
        seconds = None
        if best["state"] in ANSWERS and best["settled"]:
            seconds = round((parse_iso(best["settled"]) - parse_iso(best["at"])).total_seconds())
        found.append(
            {
                "id": rows[0]["id"],
                "symbol": first["symbol"],
                "what": best["what"],
                "events": len({row["what"] for row in rows}),
                "source": first["source"],
                "title": title,
                "url": first["url"] or next((row["url"] for row in rows if row["url"]), ""),
                "at": first["at"],
                "published_at": next((row["published_at"] for row in rows if row["published_at"]), None),
                "state": best["state"],
                "note": best["note"] or next((row["note"] for row in rows if row["note"]), ""),
                "seconds": seconds if seconds is None else max(0, seconds),
            }
        )
    return sorted(found, key=lambda item: (item["at"], item["id"]), reverse=True)


def decisions(app: Engine) -> list[dict[str, Any]]:
    """What an event leaves the reader to do: say how it went, or see to a step it brought in."""
    brought: dict[str, set[str]] = {}
    waiting = []
    for item in app.planner.pending():
        if item["status"] != "due":
            continue
        symbol = item["symbol"]
        if item["kind"] != "checkpoint":
            if symbol not in brought:
                current = app.planner._current(symbol)
                steps = plan_rules.steps(current[1]) if current else []
                brought[symbol] = {step["id"] for step in steps if step.get("after")}
            if item["step"] not in brought[symbol]:
                continue
        waiting.append(
            {
                "symbol": symbol,
                "step": item["step"],
                "kind": item["kind"],
                "label": item["label"],
                "advice": item.get("advice") or item.get("reading") or "",
                "due": item["due"],
            }
        )
    return waiting


def faults(monitors: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """The sources that give no answer, each with the stocks it is missed for and what still works."""
    silent: dict[str, dict[str, Any]] = {}
    for row in monitors:
        health = row["health"]
        enabled = {method["key"] for method in row["estimate"]["methods"] if method["enabled"]}
        failing = {key for key in enabled if (health.get(key) or {}).get("status") == "error"}
        for source in failing - {"deep"}:
            state = health[source]
            at, since = parse_iso(state["at"]), parse_iso(state.get("since") or state["at"])
            if at - since < SILENT or (not state.get("next") and now - at > LAST_WORD):
                continue
            fault = silent.setdefault(
                source,
                {
                    "symbols": set(),
                    "market": False,
                    "since": since,
                    "next": [],
                    "others": enabled,
                    "signed": False,
                },
            )
            if source != "halt":  # one list for the whole market
                fault["symbols"].add(row["spec"]["symbol"])
                fault["market"] |= not row["spec"]["symbol"]
            fault["since"] = min(fault["since"], since)
            fault["next"].append(state.get("next") or "")
            fault["others"] = fault["others"] & enabled - failing - SIGNALS
            fault["signed"] |= bool(row["watch_id"])
    return [
        {
            "source": source,
            "symbols": sorted(fault["symbols"] - {""}),
            "market": fault["market"],
            "since": iso(fault["since"]),
            "next": min((at for at in fault["next"] if at), default=None),
            "others": [key for key in policy.TOPICS if key in fault["others"]][:3],
            "signed": fault["signed"],
        }
        for source, fault in sorted(silent.items(), key=lambda pair: (not pair[1]["signed"], pair[0]))
    ]


def lookups(app: Engine) -> dict[str, int] | None:
    """The day's web checks: how many went out, and how many of the rest are kept back."""
    if not app.settings["events"]["native_search"]:
        return None
    spent = app.store.event_spending(str(market_day()))
    used = sum(row["calls"] for row in spent if row["source"] == "event_search")
    kept = min(app.discovery.kept(), max(0, SEARCH_LIMIT - used))
    return {"used": used, "limit": SEARCH_LIMIT, "reserved": kept}


def view(app: Engine, symbol: str = "") -> dict[str, Any]:
    """The events page, or one stock's part of it: the monitors as they are, and above them what the
    reader needs at a glance."""
    now = utcnow()
    page = _view(app, now, symbol)[0]
    if not symbol:
        page["notice_timing"] = app.store.notice_report(now)
    return page


def _view(app: Engine, now: datetime, symbol: str = "") -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The page, and all that was found today, of which it lists only the latest."""
    data = app.discovery.summary(symbol)
    live = [
        row
        for row in data["items"]
        if data["enabled"] and row["status"] == "active" and (data["automatic"] or not row["automatic"])
    ]
    found = findings(app, now, symbol)
    today = [item for item in found if item["at"] >= iso(day_start(now))]
    waiting = decisions(app)
    page = data | {
        "overview": {
            "events": len(live),
            "stocks": len({row["spec"]["symbol"] for row in live} - {""}),
            "signed": sum(bool(row["watch_id"]) for row in live),
            "found": len(today),
            "checked": sum(item["state"] in ANSWERS for item in today),
            "lookups": lookups(app),
            "faults": faults(live, now),
        },
        "decisions": [item for item in waiting if not symbol or item["symbol"] == symbol],
        "findings": found[:SHOWN],
    }
    return page, today


def filtered(app: Engine) -> list[dict[str, Any]]:
    """Today's headlines that were set aside as unrelated, for the reader to look over."""
    return app.store.filtered_findings(iso(day_start(utcnow())))


def _advanced(app: Engine, since: str) -> list[tuple[str, str]]:
    """(when, stock) of each event of a plan in force that was answered since, oldest first."""
    moved = []
    for watch in app.store.watchlist():
        if current := app.planner._current(watch["symbol"]):
            states = app.store.plan_states(current[0]["id"])
            moved += [
                (at, watch["symbol"])
                for step, state in states.items()
                if step.startswith("c") and (at := _answered(state)) and at >= since
            ]
    return sorted(moved)


def figures(app: Engine) -> dict[str, dict[str, Any]]:
    """The day's work on events, by the role that does it."""
    now = utcnow()
    data, today = _view(app, now)
    overview, checks = data["overview"], data["overview"]["lookups"]
    advanced = _advanced(app, iso(day_start(now)))
    unchanged = sum(item["state"] in ("none", "rethink") for item in today)

    def row(label: str, value: Any) -> dict[str, str]:
        return {"label": label, "value": str(value)}

    researcher = [
        row(wording.say("事件监测"), overview["events"] if data["enabled"] else wording.say("未开启")),
        row(wording.say("今日发现"), overview["found"]),
    ]
    if checks:
        researcher.append(row(wording.say("今日联网查证"), f"{checks['used']} / {checks['limit']}"))
    researcher.append(row(wording.say("来源异常"), len(overview["faults"])))
    last = ""
    if advanced:
        at, symbol = advanced[-1]
        time = parse_iso(at).astimezone(MARKET_TZ).strftime("%H:%M")
        last = wording.say("最近一次 {symbol}，美东 {time}", symbol=symbol, time=time)
    return {
        "researcher": {"figures": researcher, "detail": ""},
        "planner": {
            "figures": [
                row(wording.say("今日事件结论"), len(advanced) + unchanged),
                row(wording.say("计划进入下一步"), len(advanced)),
            ],
            "detail": last,
        },
        "trader": {
            "figures": [row(wording.say("已签署的公告授权"), len(app.store.monitored_authorizations()))],
            "detail": "",
        },
        "reader": {"figures": [row(wording.say("等你决定"), len(data["decisions"]))], "detail": ""},
    }
