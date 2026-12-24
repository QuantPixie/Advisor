"""A quick read of one stock for the reader who carries out their own plan.

When the reader acts in person - the team's default trader - they want the gist in seconds: what is new,
which step or event of the plan it touches, and what the plan says to do now. A small model writes
that from the plan in force, the quote and the latest material stories (task ``brief``). It is said on
the page and kept nowhere: it is not advice and changes nothing (invariant 13). Prices, steps and what
is due come from the rules and the plan; the model only words them, and is told to add nothing.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from .analytics import cite
from .analytics import plan as plan_rules

if TYPE_CHECKING:
    from .engine import Engine

NEWS_DAYS = 3
NEWS_LIMIT = 10


class BriefPoint(BaseModel):
    text: str = Field(description="One sentence: what happened")
    bears_on: str = Field(
        "", description="The id of the plan step or event it bears on; leave it empty when it bears on none"
    )


class Brief(BaseModel):
    points: list[BriefPoint] = Field(description="At most three points")
    now: str = Field(description="One sentence: what the plan in force calls for at this moment")


def material(engine: Engine, symbol: str) -> dict[str, Any] | None:
    """What the brief is written from: the plan in force, what is due, the quote and recent news."""
    advisory = engine.store.latest_advisory(symbol)
    plan = ((advisory or {}).get("analysis") or {}).get("plan")
    if not advisory or not plan or "stop" not in plan:
        return None
    states = engine.store.plan_states(advisory["id"])
    quote = engine.research.quote(symbol) or {}
    news = engine.store.news_by_ids(engine.material_news(symbol, days=NEWS_DAYS, limit=NEWS_LIMIT))
    return {
        "symbol": symbol,
        "plan_written_at": advisory["created_at"],
        "stance": advisory["stance"],
        "headline": cite.plain(advisory["headline"]),
        "plan_summary": cite.plain(plan.get("summary") or ""),
        "steps": [
            {
                "id": step["id"],
                "kind": step["kind"],
                "price": step.get("price"),
                "status": (states.get(step["id"]) or {}).get("status", "waiting"),
            }
            for step in plan_rules.steps(plan)
            if step["kind"] != "checkpoint"
        ],
        "events": [
            {
                "id": event["id"],
                "what": event.get("what") or "",
                "status": (states.get(event["id"]) or {}).get("status", "waiting"),
                "outcomes": [row.get("label") or row["key"] for row in event["outcomes"]],
            }
            for event in plan_rules.events(plan)
        ],
        "due_now": [
            item["label"]
            for item in engine.planner.pending()
            if item["symbol"] == symbol and item["status"] == "due"
        ],
        "price": quote.get("price"),
        "change_pct": quote.get("change_pct"),
        "news": [
            {
                "published_at": row["published_at"],
                "after_plan": row["published_at"] > advisory["created_at"],
                "importance": row["importance"],
                "title": row["title"],
                "summary": row["summary_zh"] or row["summary"][:400],
            }
            for row in news
        ],
    }


async def brief(engine: Engine, symbol: str) -> dict[str, Any] | None:
    """The quick read of one stock, or None where it has no plan to read it against."""
    given = material(engine, symbol)
    if given is None:
        return None
    answer, cost = await engine.llm.answer(
        Brief, task="brief", research=False, user=json.dumps(given, ensure_ascii=False, default=str)
    )
    known = {step["id"] for step in given["steps"]} | {event["id"] for event in given["events"]}
    return {
        "symbol": symbol,
        "points": [
            {"text": point.text, "bears_on": point.bears_on if point.bears_on in known else ""}
            for point in answer.points[:3]
        ],
        "now": answer.now,
        "due_now": given["due_now"],
        "price": given["price"],
        "news": len(given["news"]),
        "model": cost.model,
    }
