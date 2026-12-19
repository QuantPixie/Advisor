"""Local community copies and a minimal, read-only projection of observed account history."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import wording
from .prompts import MAX_CHARS, SYSTEM, revised
from .util import finite

if TYPE_CHECKING:
    from .engine import Engine
    from .store import Store


class CommunityError(ValueError):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


class CommunityInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Percent = Annotated[float, Field(ge=-1_000_000, le=1_000_000)]


class Holding(CommunityInput):
    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,14}$")
    weight: Percent


class Point(CommunityInput):
    day: str
    pct: Percent


class Snapshot(CommunityInput):
    day: str
    holdings: list[Holding] = Field(max_length=100)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len({row.symbol for row in self.holdings}) != len(self.holdings):
            raise ValueError("duplicate symbol")
        return self


def calendar_day(value: str) -> date:
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("invalid date")
    return day


class Portfolio(CommunityInput):
    source: Literal["paper", "live", "manual", "demo"]
    measure: Literal["equity", "return"]
    points: list[Point] = Field(max_length=366)
    snapshots: list[Snapshot] = Field(max_length=366)

    @model_validator(mode="after")
    def chronological(self) -> Self:
        if not (self.points or self.snapshots):
            raise ValueError("no observations")
        if self.points and (len(self.points) < 2 or self.points[0].pct != 0):
            raise ValueError("invalid baseline")
        for rows in (self.points, self.snapshots):
            days = [calendar_day(row.day) for row in rows]
            if days != sorted(set(days)):
                raise ValueError("invalid dates")
        return self


class Bundle(CommunityInput):
    format: Literal["quantpixie.community.v1"]
    prompts: dict[str, str]
    portfolio: Portfolio | None

    @model_validator(mode="after")
    def allowed(self) -> Self:
        from .settings import MASK

        if not (self.prompts or self.portfolio):
            raise ValueError("empty copy")
        for name, text in self.prompts.items():
            if (
                name not in SYSTEM
                or not text.strip()
                or len(text) > MAX_CHARS
                or "\x00" in text
                or text.strip().startswith(MASK)
            ):
                raise ValueError("invalid wording")
            revised(name, text)
        return self


class Copy(CommunityInput):
    title: str = Field(min_length=1, max_length=100)
    bundle: Bundle


def save_copy(store: Store, body: dict) -> dict:
    try:
        item = Copy.model_validate(body)
        title = item.title.strip()
        if not title or "\x00" in title:
            raise ValueError("missing title")
        bundle = json.dumps(
            item.bundle.model_dump(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        key = hashlib.sha256(f"{title}\x00{bundle}".encode()).hexdigest()
    except ValueError as error:
        raise CommunityError(
            400, wording.say("社区副本格式不正确，请检查标题、提示词和持仓记录。")
        ) from error
    return store.save_community_item(key, title, bundle)


def _preview(points: list[dict]) -> list[dict]:
    """Keep both endpoints and each interval's low and high, including one-day spikes."""
    intervals = 23  # at most 48 original observations, in their original order
    if len(points) <= 2 * intervals + 2:
        return points
    interior = len(points) - 2
    rows = [points[0]]
    for part in range(intervals):
        start = 1 + part * interior // intervals
        stop = 1 + (part + 1) * interior // intervals
        values = [(points[i]["pct"], i) for i in range(start, stop)]
        for index in sorted({min(values)[1], max(values)[1]}):
            rows.append(points[index])
    return [*rows, points[-1]]


def library(store: Store) -> list[dict]:
    """A small, optional index. The detail view still reads every original observation."""
    items = []
    for row in store.community_index():
        portfolio = None
        if row["source_kind"]:
            portfolio = {
                "source": row["source_kind"],
                "measure": row["measure"],
                "preview": _preview(json.loads(row["chart_points"])),
                "snapshots": row["snapshot_count"],
                "last_snapshot": row["last_snapshot"],
            }
        item = {key: row[key] for key in ("id", "title", "created_at")}
        item["summary"] = {"tasks": json.loads(row["task_names"]), "portfolio": portfolio}
        items.append(item)
    return items


def item_of(store: Store, key: str) -> dict:
    item = store.community_item(key)
    if item is None:
        raise CommunityError(404, wording.say("没有找到这份社区副本。"))
    return item


def undo_available(engine: Engine) -> dict | None:
    undo = engine.store.community_undo()
    if undo and all(engine.settings["prompts"].get(k) == v for k, v in undo["after"].items()):
        return undo
    return None


def change(engine: Engine, patch: dict, undo: dict | None, message: str) -> dict:
    engine.settings.community_prompts(patch, undo, message)
    engine.llm.instruct(engine.settings["prompts"])
    engine.hub.publish("settings", {"data_mode": engine.research.data_mode, "sections": ["prompts"]})
    return {"applied": list(patch), "can_undo": undo is not None}


def apply(engine: Engine, key: str, body: dict) -> dict:
    # No await between checking the reader's preview and committing the entire selection.
    item = item_of(engine.store, key)
    before = body.get("before")
    try:
        texts = Bundle.model_validate(item["bundle"]).prompts
        if (
            body.keys() != {"before"}
            or not isinstance(before, dict)
            or not before
            or not before.keys() <= texts.keys()
            or not all(isinstance(v, str) for v in before.values())
        ):
            raise ValueError("invalid selection")
        patch = {name: revised(name, texts[name]) for name in before}
    except ValueError as error:
        raise CommunityError(400, wording.say("请选择副本中有效的提示词。")) from error
    if any(engine.llm.wording(name) != text for name, text in before.items()):
        raise CommunityError(409, wording.say("预览后提示词已更改，请刷新后重新确认。"))
    # A repeated click must not consume the last useful undo record or rebase an older custom wording.
    patch = {name: v for name, v in patch.items() if (v["text"] or SYSTEM[name].text) != before[name]}
    if not patch:
        return {"applied": [], "can_undo": undo_available(engine) is not None}
    previous = {name: engine.settings["prompts"][name] for name in patch}
    undo = {"before": previous, "after": patch}
    return change(engine, patch, undo, wording.say("已应用社区副本中的 {count} 条提示词。", count=len(patch)))


def undo_last(engine: Engine) -> dict:
    undo = undo_available(engine)
    if not undo:
        raise CommunityError(409, wording.say("没有可撤销的应用记录，或提示词已被修改。"))
    # Restore the exact base too, including for a wording edited against an older built-in version.
    patch = undo["before"]
    return change(engine, patch, None, wording.say("已撤销上次应用的 {count} 条提示词。", count=len(patch)))


def account_key(broker: str, account: dict) -> str:
    scope = json.dumps([broker, account["id"], account["paper"]])
    return hashlib.sha256(scope.encode()).hexdigest()


def weights(day: str, positions: list[dict], equity: float) -> list[dict] | None:
    # An unpriced holding is not a zero weight. Omit the entire breakdown, retaining the equity.
    rows = []
    for position in positions:
        shares = float(position["shares"])
        if not shares:
            continue
        value = finite(position.get("market_value"))
        if value is None:
            price = finite(position.get("price"))
            if price is None:
                return None
            value = price * shares
        # Some brokers report an unsigned market value even on the short side.
        signed = -abs(value) if shares < 0 else value
        rows.append({"symbol": position["symbol"], "weight": round(signed / equity * 100, 6)})
    try:
        snapshot = Snapshot(day=day, holdings=rows)
    except ValidationError:
        return None
    return sorted(snapshot.model_dump()["holdings"], key=lambda row: row["symbol"])


def observe(store: Store, broker: str, account: dict, positions: list[dict], day: str) -> None:
    equity = finite(account.get("equity"))
    if equity is not None and equity > 0:
        store.save_portfolio_day(account_key(broker, account), day, equity, weights(day, positions, equity))


def portfolio(engine: Engine, start: str, end: str) -> dict[str, Any]:
    try:
        if calendar_day(start) > calendar_day(end):
            raise ValueError("reversed dates")
    except ValueError as error:
        raise CommunityError(400, wording.say("请选择有效的起止日期。")) from error
    broker, account = engine.research.broker, engine.research.account
    if not broker or not account:
        raise CommunityError(404, wording.say("尚未读取到当前券商账户。"))
    rows = engine.store.portfolio_days(account_key(broker.name, account), start, end)
    snapshots = [{"day": r["day"], "holdings": r["weights"]} for r in rows if r["weights"] is not None]
    if len(rows) < 2 and not snapshots:
        raise CommunityError(404, wording.say("这段时间没有可展示的本地快照，净值曲线至少需要两天记录。"))
    points = []
    if len(rows) >= 2:
        base = rows[0]["equity"]
        points = [{"day": r["day"], "pct": round((r["equity"] / base - 1) * 100, 6)} for r in rows]
    try:
        return Portfolio(
            source="demo" if broker.name == "demo" else "paper" if account["paper"] else "live",
            measure="equity",
            points=points,
            snapshots=snapshots,
        ).model_dump()
    except ValidationError as error:
        raise CommunityError(
            400, wording.say("记录超过 366 天或净值变化超出范围，请缩短日期区间。")
        ) from error
