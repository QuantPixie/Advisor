"""The news about one stock over the last weeks, in figures.

How much of it there was, who told it, which way it leaned and how far it could be trusted: what a
reader wants to know of a stock's news as a whole before believing the next headline. How far one
story can be trusted is that story's own business (``credibility.manipulation_signals``); this is
the sum of them. Counted by story, not by article: five outlets retelling one event are one event.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from .. import wording
from ..util import MARKET_CLOSE, MARKET_TZ, parse_iso
from .credibility import PROMO_FLAG, TIER_LABELS, risk_level

DAYS = 30
MATERIAL = 60  # a story at least this important is worth the reader's attention
LEAN = 20  # a sentiment at least this far from nought leans that way


def summary(
    articles: list[dict[str, Any]],
    advisories: list[dict[str, Any]],
    days: int = DAYS,
    *,
    importance: int = MATERIAL,
    sentiment: int = LEAN,
) -> dict[str, Any]:
    """The stock's news of the last ``days`` days in figures, and one sentence that reads them.

    ``articles`` are all the articles about it in that time, as the store lists them; ``advisories``
    the analyses written in it. What the rules filtered out as noise is counted and otherwise left
    out. A story's source is its best one, its importance its highest, its lean the mean of its
    tellings that were rated.
    """
    stories: dict[Any, list[dict[str, Any]]] = {}
    for article in articles:
        if article["status"] != "noise":
            stories.setdefault(article["cluster_id"] or f"alone-{article['id']}", []).append(article)
    sources = dict.fromkeys(TIER_LABELS, 0)
    direction = {"up": 0, "flat": 0, "down": 0}
    material = corroborated = single = 0
    for told in stories.values():
        best = min(article["tier"] for article in told)
        sources[best] = sources.get(best, 0) + 1
        publishers = {article["publisher"].lower() for article in told if article["publisher"]}
        corroborated += len(publishers) >= 2
        single += len(publishers) <= 1 and best >= 3
        material += max((article["importance"] or 0) for article in told) >= importance
        rated = [article["sentiment"] for article in told if article["sentiment"] is not None]
        if rated:
            lean = sum(rated) / len(rated)
            direction["up" if lean >= sentiment else "down" if lean <= -sentiment else "flat"] += 1
    kept = [article for told in stories.values() for article in told]
    judged = [row for row in advisories if row["news_ids"]]  # the analyses a story set off
    risks = [row["analysis"]["manipulation"]["risk"] for row in judged]
    worst = max(judged, key=lambda row: row["analysis"]["manipulation"]["risk"], default=None)
    average = round(sum(risks) / len(risks)) if risks else None
    view = {
        "days": days,
        "articles": len(kept),
        "stories": len(stories),
        "material": material,
        "noise": len(articles) - len(kept),
        "weighed": sum(article["status"] == "weighed" for article in kept),
        "analysed": len(judged),
        "direction": direction,
        "sources": sources,
        "corroborated_pct": round(100 * corroborated / len(stories)) if stories else None,
        "single_source": single,
        "promotional": sum(PROMO_FLAG in (article.get("flags") or []) for article in kept),
        "risk": None
        if average is None
        else {
            "average": average,
            "level": wording.say(risk_level(average)),  # this summary is only ever shown to the reader
            "highest": {
                "id": worst["id"],  # type: ignore[index]
                "at": worst["created_at"],  # type: ignore[index]
                "headline": worst["headline"],  # type: ignore[index]
                "risk": worst["analysis"]["manipulation"]["risk"],  # type: ignore[index]
            },
        },
    }
    return view | {"reading": _reading(view)}


def _reading(view: dict[str, Any]) -> str:
    """The figures in a sentence or two, for the reader who will not study them."""
    if not view["stories"]:
        return wording.say("近 {days} 天没有采集到这只股票的新闻。", days=view["days"])
    trusted = (view["sources"][1] + view["sources"][2]) / view["stories"]
    parts = [
        wording.say("多数事件有监管披露或权威媒体的报道")
        if trusted >= 0.6
        else wording.say("多数事件只见于财经媒体或来源不明的渠道")
        if trusted <= 0.3
        else wording.say("有权威来源的事件和没有的各占一部分"),
        wording.say("{share}% 的事件有两家以上在报", share=view["corroborated_pct"]),
    ]
    if view["promotional"]:
        parts.append(wording.say("{count} 篇措辞带推广色彩，看到利好先核对出处", count=view["promotional"]))
    if view["risk"]:
        parts.append(
            wording.say(
                "由新闻触发的 {count} 次研判给出的操纵风险平均 {average}（{level}）",
                count=view["analysed"],
                average=view["risk"]["average"],
                level=view["risk"]["level"],
            )
        )
    return wording.say("；").join(parts) + wording.say("。")


def hours(move: dict[str, Any]) -> tuple[datetime, datetime]:
    """A large move's hours: from the close of the session before it to its own close. What was made
    public in them is what the move could have answered."""

    def closed(day: str) -> datetime:
        return datetime.combine(date.fromisoformat(day), time(MARKET_CLOSE.hour), tzinfo=MARKET_TZ)

    return closed(move["previous"]), closed(move["day"])


def explained(
    moves: list[dict[str, Any]],
    *,
    disclosures: list[dict[str, Any]],
    news: list[dict[str, Any]],
    covered_from: str | None,
) -> list[dict[str, Any]]:
    """Each large move with what was made public before it, if anything was found.

    A filing accepted or a material story published in a move's ``hours`` is ``found`` and named.
    Where nothing is on file the answer depends on whether anything could have been: from
    ``covered_from`` on - since this stock's news has been collected and its filings on file reach
    back - it is ``none_found``: nothing was found, which is not to say there was nothing. Before
    that it is ``unknown``. That is all it says: what was on file. Which way the price went
    afterwards is nothing it knows.

    ``news`` has to hold whatever is on file for each move's own hours (``Analyst.moves`` asks for
    them move by move): a list cut short somewhere else would turn "found" into "none found".
    """
    told = []
    for move in moves:
        opened, shut = hours(move)
        filed = next((row for row in disclosures if opened < parse_iso(row["at"]) <= shut), None)
        story = max(
            (
                row
                for row in news
                if (row.get("importance") or 0) >= MATERIAL
                and opened < parse_iso(row["published_at"]) <= shut
            ),
            key=lambda row: row["importance"],
            default=None,
        )
        if filed or story:
            what = filed["what"] if filed else (story["summary_zh"] or story["title"])
            told.append(move | {"disclosure": "found", "what": what})
        elif covered_from and opened >= parse_iso(covered_from):
            told.append(move | {"disclosure": "none_found", "what": None})
        else:
            told.append(move | {"disclosure": "unknown", "what": None})
    return told
