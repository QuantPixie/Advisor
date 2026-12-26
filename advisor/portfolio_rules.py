"""Pure rules for individually authorised, long-only, staged regular-session plans."""

from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .analytics import intraday_fills
from .portfolio_feed import UNIT, Bounds, Offer, Program, canonical, digest
from .util import MARKET_TZ, finite, parse_iso

# These constants form part of the text confirmed by the reader. Changing any
# execution rule also requires changing the version in portfolio_feed.
CANCEL_AFTER = 1.0
WINDOW = 1.0
GRACE = 20
PREPARE = 1.25
CONFLICT = 60
RECEIPT_WAIT = 6
TERMINAL = intraday_fills.TERMINAL
FINAL = {"closed", "miss", "manual"}


class Funds(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    capital: int = Field(ge=1, le=10**8)
    reserve_usd: int = Field(ge=0, le=10**9)
    loss_limit: int = Field(ge=1, le=10**8)

    @model_validator(mode="after")
    def consistent(self):
        if self.loss_limit > self.capital:
            raise ValueError("loss limit")
        return self


def terms(account: str, scope: dict, funding: dict) -> str:
    return digest(
        canonical([account, scope, funding, CANCEL_AFTER, WINDOW, GRACE, CONFLICT, PREPARE, RECEIPT_WAIT])
    )


def commitment(c: dict) -> Fraction:
    return Fraction(c["offer"]["budget_units"], UNIT * c["divisor"])


def assigned(rows: list[dict], key: str, day: str, account: str) -> list[dict]:
    return [r for r in rows if r["account_id"] == account and r["strategy"] == key and r["day"] == day]


def exposure(rows: list[dict], at: float, day: str) -> dict:
    risk = Fraction()
    realised = 0.0
    unrealised = 0.0
    priced = True
    held = 0
    loss = 0.0
    for row in rows:
        c = row["context"]
        if row["day"] == day:
            realised += c.get("pnl", 0)
            loss += max(0.0, -c.get("pnl", 0))
        if row["state"] not in FINAL:
            risk += commitment(c)
            held += c.get("left", 0)
            if c.get("left"):
                if c.get("mark") and c.get("mark_at") and 0 <= at - c["mark_at"] <= 60:
                    change = (c["mark"] - c["basis"]) * c["left"]
                    unrealised += change
                    loss += max(0.0, -change)
                else:
                    priced = False
    return dict(
        reserved=float(risk),
        shares=held,
        realised=round(realised, 6),
        loss=round(loss, 6) if priced else None,
        unrealised=round(unrealised, 6) if priced else None,
    )


def risk_ok(
    grant: dict, today: list[dict], opened: list[dict], rule: Bounds, c: dict, *, initial: bool, at: float
) -> bool:
    """Check the signed reservation, not just the next child. Never shrink it to fit."""
    budget = grant["funding"]
    own = [r for r in opened if r["strategy"] == grant["strategy"]]
    if any(r["day"] != c["day"] or r["state"] == "blocked" for r in own):
        return False
    used = sum((commitment(r["context"]) for r in own), Fraction())
    if used + (commitment(c) if initial else 0) > budget["capital"]:
        return False
    completed = assigned(today, grant["strategy"], c["day"], grant["account_id"])
    # Do not allow a new grant to reset the day's used loss or number of opportunities.
    draw = sum(max(0, -r["context"].get("pnl", 0)) for r in completed)
    for r in own:
        x = r["context"]
        if x.get("left"):
            # A missing or stale price cannot reduce risk and reopen a buy gate.
            chosen = c if x["offer"]["id"] == c["offer"]["id"] else x
            if not chosen.get("mark") or not chosen.get("mark_at") or not 0 <= at - chosen["mark_at"] <= 60:
                return False
            draw += max(0, x["basis"] - chosen["mark"]) * x["left"]
    starts = sum(
        1 for r in completed if r["context"]["offer"]["group"] == rule.code and r["context"]["children"]
    )
    return draw < budget["loss_limit"] and (not initial or starts < rule.daily)


def new_context(grant: dict, p: Program, item: Offer, boot: str, day: str) -> dict:
    rule = p.group(item.group)
    cap = next(g.shares for g in p.profile.groups if g.code == rule.code)
    start, close = p.schedule(item, datetime.fromisoformat(day).date())
    return dict(
        day=day,
        account_id=grant["account_id"],
        paper=False,
        boot=boot,
        offer=item.model_dump(),
        divisor=rule.divisor,
        share_cap=cap,
        close=close,
        open=start,
        exit_start=item.exit - rule.lead,
        exit_last=min(close - p.contract.close_buffer - 1, item.exit + rule.sell_window),
        bought=0,
        sold=0,
        left=0,
        spent=0.0,
        basis=0.0,
        proceeds=0.0,
        pnl=0.0,
        children=[],
        next_buy=item.decision,
        stop=0.0,
        target=0.0,
        issue="",
        mark=None,
    )


def determine(c: dict, r: Bounds, ask: float) -> None:
    """Freeze ceiling, share goal and protective thresholds on the first quote."""
    base = c["offer"]["reference"] if r.pricing == "reference" else ask
    top = math.floor(base * (10000 + r.ceiling_bp) / 100 + (0 if r.pricing == "reference" else 1.0e-8))
    if top < 100:
        raise ValueError("price")
    shares = int(commitment(c) * 100 // top)
    if c["share_cap"] is not None:
        shares = min(shares, c["share_cap"])
    if shares < 1:
        raise ValueError("no whole share")
    limit = top / 100
    c.update(
        ceiling=limit,
        goal=shares,
        stop=math.floor(limit * (10000 - r.stop_bp) / 100) / 100 if r.stop_bp else 0.0,
        target=math.ceil(limit * (10000 + r.target_bp) / 100) / 100 if r.target_bp else 0.0,
    )


def book(q: dict | None, r: Bounds, at: float) -> tuple[float, float, float]:
    q = q or {}
    bid, ask = finite(q.get("bid")), finite(q.get("ask"))
    if (
        q.get("quote_feed") != "sip"
        or q.get("quote_regular") is not True
        or not bid
        or not ask
        or not 0 < bid < ask
        or not q.get("quote_at")
        or min(finite(q.get("bid_size")) or 0, finite(q.get("ask_size")) or 0) < 1
    ):
        raise ValueError("book")
    date = parse_iso(q["quote_at"])
    instant = date.timestamp()
    if (
        not 0 <= at - instant <= r.decision_age
        or date.astimezone(MARKET_TZ).date() != datetime.fromtimestamp(at, MARKET_TZ).date()
    ):
        raise ValueError("stale")
    return bid, ask, instant


class Slot(NamedTuple):
    kind: str
    at: float
    end: float

    @property
    def id(self) -> str:
        return f"{self.kind}/{self.at:.6f}"


def latest(c: dict) -> dict | None:
    children = c["children"]
    if children and children[-1]["status"] not in TERMINAL:
        return children[-1]
    return None


def _sell_end(c: dict, r: Bounds, due: float) -> float:
    # Only an unscheduled trigger has no lead time to check the
    # account. Keep all subsequent deadlines on their original grid.
    extra = PREPARE if due == c["exit_start"] and c.get("trigger") else 0.0
    return min(due + r.sell_every, due + WINDOW + extra)


def fallback_end(c: dict) -> float:
    return min(c["exit_last"] + WINDOW + GRACE, c["close"] - 3)


def while_pending(c: dict, at: float) -> None:
    """Remember elapsed windows without guessing what the working order will fill."""
    end = fallback_end(c)
    if at >= end:
        c["fallback_expired"] = True
    k = latest(c)
    if not k or k["kind"] == "fallback":
        return
    due = c.get("next_sell", c["exit_start"])
    if k["side"] == "buy" and not c.get("done_buying"):
        due = min(due, c["next_buy"])
    if at >= due + WINDOW:
        c["pending_through"] = max(c.get("pending_through", 0), min(at, end))


def miss(c: dict, r: Bounds, slot: Slot, reason: str) -> None:
    """Spend one unsent buy or sell slice and keep why. The cursor means it is recorded only once."""
    if slot.kind == "buy":
        c["next_buy"] = slot.at + r.buy_every
    elif slot.kind == "sell":
        c["next_sell"] = slot.at + r.sell_every
    else:
        return
    c["missed"] = [*c.get("missed", []), dict(kind=slot.kind, at=slot.at, reason=reason)]


def expire(c: dict, r: Bounds, at: float) -> None:
    """Record every slice whose window closed with nothing sent while it was still wanted.

    A working child decides first: its receipt may leave nothing more to buy or to sell.
    """
    if latest(c):
        while_pending(c, at)
        return
    at = max(at, c.pop("pending_through", 0))
    if at >= fallback_end(c):
        c["fallback_expired"] = True
    before = len(c.get("missed", []))
    if c["bought"] and not c.get("trigger") and not c.get("done_buying"):
        end = min(c["offer"]["decision"] + r.buy_count * r.buy_every, c["exit_start"])
        while (
            c["bought"] < c["goal"]
            and (due := c["next_buy"]) < end
            and at >= (closed := min(due + WINDOW, c["exit_start"]))
        ):
            miss(c, r, Slot("buy", due, closed), "window")
    if c["left"] and not any(k["kind"] == "fallback" for k in c["children"]):
        while (due := max(c.get("next_sell", c["exit_start"]), c["exit_start"])) <= c["exit_last"] and at >= (
            closed := _sell_end(c, r, due)
        ):
            miss(c, r, Slot("sell", due, closed), "window")
    if len(c.get("missed", [])) > before:
        c["issue"] = "window"


def next_slot(c: dict, r: Bounds, at: float, buying: bool) -> Slot | None:
    """Skip missed intervals. A restart or suspension never restores an unsent buy."""
    if latest(c) or c.get("fallback_expired"):
        return None
    first = c["offer"]["decision"]
    if buying and at < c["exit_start"] and not c.get("trigger") and not c.get("done_buying"):
        when = max(c["next_buy"], first + max(0, math.floor((at - first) / r.buy_every)) * r.buy_every)
        if at >= when + WINDOW:
            when += r.buy_every
        if (
            c["bought"] < c.get("goal", 1)
            and when < first + r.buy_count * r.buy_every
            and when < c["exit_start"]
            and (c["bought"] or when == first)
        ):
            return Slot("buy", when, min(when + WINDOW, c["exit_start"]))
    if c["left"]:
        start = c["exit_start"]
        last = c["exit_last"]
        when = max(
            c.get("next_sell", start), start + max(0, math.floor((at - start) / r.sell_every)) * r.sell_every
        )

        if at >= _sell_end(c, r, when):
            when += r.sell_every
        if when <= last:
            return Slot("sell", when, _sell_end(c, r, when))
        if not any(k["kind"] == "fallback" for k in c["children"]):
            return Slot("fallback", last + WINDOW, fallback_end(c))
    return None


def prior(c: dict, buying: bool) -> dict | None:
    side = "buy" if buying else "sell"
    return next((k for k in reversed(c["children"]) if k["side"] == side and k["filled"]), None)


def quantity(c: dict, r: Bounds, slot: Slot, q: dict, at: float, volume: int) -> dict:
    """A ticket is determined by the current book and receipts, never by the publisher."""
    bid, ask, stamp = book(q, r, at)
    if not c["open"] <= stamp < c["close"]:
        raise ValueError("hours")
    c.update(mark=bid, mark_at=stamp)
    buying = slot.kind == "buy"
    side = "buy" if buying else "sell"
    size = c["left"]
    extra = {}
    if buying:
        if not c["children"]:
            determine(c, r, ask)
        if bid <= c["stop"] or (ask / bid - 1) * 10000 > r.spread_bp + 1.0e-7:
            raise ValueError("spread or stop")
        top = c["ceiling"]
        if r.pricing == "ask":
            top = min(top, math.floor(ask * (10000 + r.clip_bp) / 100 + 1.0e-8) / 100)
        limit = math.floor(top * 100 / (1 + r.buffer_bp / 10000) + 1.0e-7) / 100
        if ask > limit + 1.0e-8:
            raise ValueError("ceiling")
        size = c["goal"] - c["bought"]
        extra = dict(limit_price=limit)
    if slot.kind != "fallback":
        level = next(level for level in reversed(r.levels) if ask * 100 + 1.0e-7 >= level.from_cents)
        depth = q["ask_size" if buying else "bid_size"]
        size = min(size, level.shares, int(depth * r.depth_pct // 100))
        prev = prior(c, buying)
        if prev:
            size = min(size, volume * r.volume_pct // 100)
        if c["children"] and stamp <= c["children"][-1]["settled"]:
            raise ValueError("unchanged")
    if size <= 0:
        raise ValueError("depth")
    if buying and Decimal(str(c["spent"])) + size * Decimal(str(extra["limit_price"])) > commitment(c):
        raise ValueError("budget")
    return dict(side=side, type="limit" if buying else "market", shares=size, time_in_force="day", **extra)


def claim(c: dict, r: Bounds, slot: Slot, ticket: dict, ident: str, stamp: float, volume: int) -> None:
    if latest(c) or not slot.at <= stamp < slot.end or any(k["slot"] == slot.id for k in c["children"]):
        raise ValueError("spent")
    buying = slot.kind == "buy"
    if buying:
        c["next_buy"] = slot.at + r.buy_every
    else:
        c["next_sell"] = slot.at + r.sell_every
        c["done_buying"] = True
    c["children"].append(
        dict(
            slot=slot.id,
            kind=slot.kind,
            client=ident,
            order=None,
            sent=stamp,
            side=ticket["side"],
            qty=ticket["shares"],
            limit=ticket.get("limit_price"),
            filled=0,
            average=None,
            status="pending",
            cancel=None,
            volume=volume,
            quote_at=c["mark_at"],
        )
    )


def reconcile(c: dict, symbol: str, receipt: dict, at: float) -> None:
    """Apply one cumulative reading of the original child. No broker positions as inputs."""
    k = latest(c)
    if not k:
        raise ValueError("no working child")
    n = intraday_fills._executed(receipt, symbol, k["side"], k["qty"])
    status = receipt["status"]
    average = finite(receipt.get("average")) if n else None
    if (
        receipt.get("client_order_id") != k["client"]
        or (k["order"] and receipt["id"] != k["order"])
        or any(x["order"] == receipt["id"] for x in c["children"][:-1])
        or receipt.get("type") != ("limit" if k["side"] == "buy" else "market")
        or receipt.get("order_class") != "simple"
        or receipt.get("legs")
        or receipt.get("time_in_force") != "day"
        or receipt.get("stop_price") is not None
        or receipt.get("limit_price") != k["limit"]
        or receipt.get("shares") != k["qty"]
        or n < k["filled"]
        or (n == k["filled"] and average != k["average"])
        or (n and (not average or (k["limit"] and average > k["limit"] + 1.0e-7)))
        or (n > k["filled"] and k["filled"] and n * average <= k["average"] * k["filled"])
    ):
        raise ValueError("inconsistent child")
    k.update(order=receipt["id"], status=status, filled=n, average=average)
    if n and "first_fill" not in c:
        # A print while our buy was only resting cannot trigger an exit.
        filled_at = receipt.get("filled_at")
        when = parse_iso(filled_at).timestamp() if filled_at else at
        c["first_fill"] = when if k["sent"] <= when <= at else at
    if status in TERMINAL:
        k["settled"] = at
    account(c)


def rejected(c: dict, at: float) -> None:
    k = latest(c)
    if not k or k["filled"] or k["order"]:
        raise ValueError("rejection")
    k.update(status="rejected", settled=at)
    if k["side"] == "buy":
        c["done_buying"] = True
    account(c)


def account(c: dict) -> None:
    trades = c["children"]
    quantities = {"buy": 0, "sell": 0}
    amounts = {"buy": Decimal(0), "sell": Decimal(0)}
    for k in trades:
        quantities[k["side"]] += k["filled"]
        amounts[k["side"]] += k["filled"] * Decimal(str(k["average"] or 0))
    bought, sold = quantities.values()
    cost, proceeds = amounts.values()
    basis = cost / bought if bought else Decimal(0)
    if not 0 <= sold <= bought <= c["goal"] or cost > commitment(c):
        raise ValueError("impossible position")
    c.update(
        bought=bought,
        sold=sold,
        left=bought - sold,
        basis=float(basis),
        spent=float(cost),
        proceeds=float(proceeds),
        pnl=float(proceeds - basis * sold),
    )


def outcome(c: dict) -> str:
    if k := latest(c):
        return "entry" if k["side"] == "buy" else "exiting"
    if not c["left"]:
        return "closed" if c["bought"] else "miss"
    if c["children"][-1]["kind"] == "fallback":
        return "blocked"
    return "holding"


def matching(c: dict, snapshot, *, cancelling: bool = False) -> bool:
    """A new position must have zero baseline and no other claimant. Exact equality thereafter."""
    own = latest(c) if cancelling else None
    p = snapshot.position
    allowed = []
    if own:
        allowed = [
            o
            for o in snapshot.working
            if o.get("id") == own["order"]
            and o.get("client_order_id") == own["client"]
            and o.get("side") == own["side"]
            and o.get("shares") == own["qty"]
            and o.get("filled") == own["filled"]
            and o.get("symbol") == c["offer"]["symbol"]
            and not o.get("legs")
            and o.get("status") not in TERMINAL | {"pending_replace", "pending_cancel", "replaced"}
        ]
        if len(allowed) != 1:
            return False
    return (
        not snapshot.options
        and not p["short"]
        and not p["covering"]
        and p["shares"] == c["left"]
        and snapshot.working == allowed
        and ((own and own["side"] == "sell") or p["sellable"] == c["left"])
    )


def crossed(c: dict, reason: str, at: float, r: Bounds) -> None:
    if reason not in ("stop", "target") or c.get("trigger") or at >= c["exit_start"]:
        return
    c.update(
        trigger=reason,
        triggered_at=at,
        done_buying=True,
        exit_start=at,
        exit_last=min(c["exit_last"], at + r.sell_window),
    )
