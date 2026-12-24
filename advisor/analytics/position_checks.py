"""Read-only price triggers and proposed allocations. A holding is a total, never a lot label.

Existing plans are immutable. Recover only explicit thresholds from their own action text, never
from news, discussion, model evidence or previous plans. Only the two unambiguous percentage
conventions below can yield an allocation. No review is an executable step.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime

from ..util import cents, finite, market_day, parse_iso
from . import market_checks, plan
from .market_checks import timely
from .overlays import LOT
from .ticket import CLOSED, committed_to_sell

_AMOUNT = r"[$＄]?\d{1,6}(?:\.\d{1,4})?(?:美元|美金)?"
_TOUCH = re.compile(rf"(?:触及|涨至|升至|上触|达到)(?P<prices>{_AMOUNT}(?:[、和与]{_AMOUNT}){{0,5}})")
_CLOSE = re.compile(
    rf"收盘(?:价)?(?:不高于|≤)(?P<price>{_AMOUNT})(?:时)?(?:只作|仅作|只做|仅做)?(?:人工|手动)?(?:复核|核对)"
)
_PORTIONS = re.compile(
    r"(?:依次|分别)?(?:手动|人工)?(?:卖出|减持|减仓)(?:届时|当时)(?:全部|总)?持仓的?(\d{1,2})[%％]"
    r"((?:、剩余(?:总)?持仓的?\d{1,2}[%％])*)"
)
_INITIAL = re.compile(r"各(?:卖出|减持)首次(?:触发|减仓)前(?:总|全部)持仓的?(\d{1,2})[%％]")
_REVIEW = re.compile(r"核对|复核|核查|交易仓|底仓|独立长期仓|分仓|人工|手动|各卖出首次")
_KEEP = r"(?:[，,](?:其余(?:留作底仓|长期持有|保留为底仓|继续持有)|保留其余底仓))?(?:\[d:position\])?"
_PAIR = re.compile(
    rf"(?:未触发全退条件时[，,])?(?:反弹|股价)?(?:首次)?触及({_AMOUNT})(?:时)?"
    r"(?:手动|人工)?(?:卖出|减持|减仓)(?:届时|当时)(?:全部|总)?持仓的?(\d{1,2})[%％]"
    rf"[，,、](?:随后|再)?(?:首次)?触及({_AMOUNT})(?:时)?(?:后人工确认保留长期底仓[，,]再)?"
    r"(?:手动|人工)?(?:卖出|减持|减仓)剩余(?:总)?持仓的?(\d{1,2})[%％]" + _KEEP
)
_UNCERTAIN = re.compile(
    r"不(?:再|得|要)?(?:卖|减)|取消|撤销|放弃|除非|假设|例如|回落|突破后|站稳|同时|且|回踩|成交量"
)


def _amount(text: str) -> float:
    return cents(float(re.search(r"\d+(?:\.\d+)?", text)[0]))


def _legacy(analysis: dict) -> list[dict]:
    written = analysis["plan"]
    later = written.get("later") or {}
    occupied = {
        s["price"]
        for s in (
            written.get("stop"),
            *written.get("targets", []),
            *later.get("targets", []),
            *later.get("stops", []),
        )
        if s
    }
    found: dict[float, dict] = {}
    conditional: set[float] = set()
    ladders: set[tuple] = set()
    for text in (
        written.get("summary"),
        (analysis.get("action") or {}).get("holders"),
        (analysis.get("if_wrong") or {}).get("exit_condition"),
    ):
        if not isinstance(text, str):
            continue
        # A whole review instruction can restore a missing alert, never a split or an order.
        if seen := re.fullmatch(
            r"(?:manual )?(?:review|check|alert) only (?:if|when) (?:the )?"
            r"(?:close|closing price)(?: is)? (?:at or below|no higher than|≤) "
            r"(?:\$|USD )?(\d{1,6}(?:\.\d{1,4})?)(?: dollars?| USD)?[.]?",
            " ".join(text.split()),
            re.I,
        ):
            price = _amount(seen[1])
            if price > 0 and price not in occupied:
                found[price] = dict(kind="review_down", price=price, basis="close", sell_pct=0)
        for clause in re.split("[；;。！!?\n]", re.sub(r"\s+", "", text[:6000])):
            if not _REVIEW.search(clause):
                continue
            # Older writers used either a list of thresholds followed by the portions or
            # a separate verb for each sale. Require the entire clause and both bases.
            if pair := _PAIR.fullmatch(clause):
                a, first, b, second = pair.groups()
                clause = f"触及{a}、{b}分别手动卖出届时持仓的{first}%、剩余持仓的{second}%"
            for m in _CLOSE.finditer(clause):
                price = _amount(m["price"])
                lead = re.split("[，,]", clause[: m.start()])[-1]
                if price > 0 and price not in occupied and not re.search(r"取消|不再|撤销|放弃", lead):
                    found[price] = dict(kind="review_down", price=price, basis="close", sell_pct=0)
            for touch in _TOUCH.finditer(clause):
                prices = [_amount(p) for p in re.findall(_AMOUNT, touch["prices"])]
                if not prices or min(prices) <= 0 or sorted(set(prices)) != prices:
                    continue
                prefix, tail = clause[: touch.start()], clause[touch.end() :]
                if re.search(r"(?:未|不|不再|不能|跌至|下跌|未能)$", prefix) or _UNCERTAIN.search(clause):
                    continue
                if re.search(r"启用后|方案已启用|没有独立长期仓", clause):
                    conditional.update(prices)
                portions, initial = _PORTIONS.search(tail), _INITIAL.search(tail)
                shares: list[int] = []
                # A complete, ordered instruction in a single clause. Other conditions in prose
                # are only observations. A model cannot add an executable step through this path.
                if re.fullmatch(
                    r"(?:未触发全退条件时[，,])?(?:反弹|股价)?", prefix
                ) and not occupied.intersection(prices):
                    if (
                        portions
                        and not initial
                        and re.fullmatch(
                            r"(?:时)?(?:分别)?(?:人工|手动)?(?:核对|复核)?(?:后|(?:交易仓|短线仓)[与和及]底仓)?"
                            r"(?:[，,]确认不动底仓后)?[，,]?",
                            tail[: portions.start()],
                        )
                    ):
                        shares = [int(p) for p in re.findall(r"\d+(?=[%％])", portions[0])]
                    elif initial and not portions and tail[: initial.start()] in ("时", "", "时，"):
                        shares = [int(initial[1])] * len(prices)
                    end = portions or initial
                    if end and not re.fullmatch(_KEEP, tail[end.end() :]):
                        shares = []
                if (
                    len(shares) != len(prices)
                    or not all(shares)
                    or (initial and sum(shares) >= 100)
                    or len(re.findall("[%％]", tail)) != (1 if initial else len(shares))
                ):
                    shares = [0] * len(prices)
                if any(shares):
                    ladders.add((tuple(prices), tuple(shares), bool(initial)))
                for price, pct in zip(prices, shares, strict=True):
                    if price in occupied:
                        continue
                    row = dict(
                        kind="review_up",
                        price=price,
                        basis="touch",
                        sell_pct=pct,
                        denominator="initial" if initial else "remaining",
                    )
                    if price in found and found[price] != row:
                        row["sell_pct"] = 0
                    found[price] = row
    for price in conditional.intersection(found):
        # The broker reports a total. Never sell a supposed short-term lot inferred from it.
        found[price].update(entry_guard=True, sell_pct=0)
    # A contradiction at either level invalidates the forecast for the whole holding.
    priced = {r["price"] for r in found.values() if r["sell_pct"]}
    if len(ladders) != 1 or any(set(prices) != priced for prices, _, _ in ladders):
        for row in found.values():
            row["sell_pct"] = 0
    return [
        row | {"id": f"v{i}", "legacy": True, "why": "", "after": []}
        for i, row in enumerate(list(found.values())[: plan.MAX_LATER], 1)
    ]


def levels(advisory: dict, table: dict) -> list[dict]:
    """Live, separate from the steps and any advance confirmations. Never revive a retired line."""
    written = advisory["analysis"]["plan"]
    if "price_checks" in written:
        return table.get("price_checks") or []
    rows = _legacy(advisory["analysis"])
    if not rows:
        return []
    # A structured question at the same price may require a previous fill. Never also
    # present the price alone as a distinct, unconditional finding from the old summary.
    symbol = advisory.get("symbol")
    covered = {
        rule.value
        for point in written.get("checkpoints", [])
        if symbol
        and (rule := market_checks.recurring(point, symbol))
        and rule.basis == "touch"
        and rule.requires in {"sold", "bought", "pending_buy"}
    }
    if any(row["sell_pct"] and row["price"] in covered for row in rows):
        for row in rows:
            row["sell_pct"] = 0  # removing an earlier rung cannot promote a later sale
    result = []
    for row in rows:
        if row["kind"] == "review_up" and row["price"] in covered:
            continue
        if row.get("entry_guard"):
            entries = (written.get("later") or {}).get("entries", [])
            gates = {(tuple(e.get("after") or []), tuple(e.get("until") or [])) for e in entries}
            if written.get("entries") or len(gates) != 1 or not table.get("entries"):
                continue
            after, until = gates.pop()
            if not after or {e["id"] for e in entries}.isdisjoint(t["id"] for t in table["entries"]):
                continue
            row.update(after=list(after), until=list(until))
        result.append(row)
    return result


def carry(previous: dict, analysis: dict, states: dict, kept: dict) -> None:
    """Follow the same sale on a replacement plan. Never carry forward a preview or an approval.

    A fresh analysis may change the wording, reorder the rows, or make a legacy instruction
    structured. The entire live ladder, including its conditions and denominators, must match.
    A partial receipt remains a partial receipt, even if the new plan sees fewer shares.
    """
    if not any(sid.startswith("v") for sid in states):
        return

    def ladder(record: dict, steps: dict) -> dict:
        written = record["plan"]
        table = plan.table(written, plan.happened(written, steps))
        result = {}
        for line in levels({"analysis": record}, table):
            if not line["sell_pct"]:
                continue
            key = (
                line["kind"],
                line["price"],
                line["basis"],
                line["sell_pct"],
                line.get("denominator", "remaining"),
                tuple(line.get("after", ())),
                tuple(line.get("until", ())),
            )
            if key in result:
                return {}
            result[key] = line["id"]
        return result

    old, new = ladder(previous, states), ladder(analysis, kept)
    if new.keys() != old.keys():
        return
    for key, sid in new.items():
        state = states.get(old[key], {})
        verdict = state.get("verdict") or {}
        if verdict.get("client_order_id") or state.get("status") == "skipped":
            kept[sid] = {name: state.get(name) for name in ("status", "due_at", "settled_at", "verdict")}


def digest(*items: object) -> str:
    return hashlib.sha256(json.dumps(items, sort_keys=True, default=str).encode()).hexdigest()


def active_since(advisory: dict, condition: dict, states: dict) -> str | None:
    """An observation must follow both the plan and the decision which made its line live."""
    if not condition.get("after"):
        return advisory["created_at"]
    stamps = []
    for ref in condition["after"]:
        point, _, expected = ref.partition(".")
        state = states.get(point, {})
        if (
            state.get("status") not in {"done", "due"}
            or (state.get("verdict") or {}).get("answer") != expected
            or (condition.get("entry_guard") and (state.get("verdict") or {}).get("by") != "你")
        ):
            continue
        if at := state.get("settled_at") or state.get("told_at") or state.get("due_at"):
            stamps.append(at)
    return max(advisory["created_at"], min(stamps)) if stamps else None


def at_price(line: dict, quote: dict, now: datetime, *, closed: bool = False) -> bool:
    if line["basis"] == "close":
        # No fallback to an after-hours print. The session close must be explicit.
        if not closed or not quote.get("close") or not quote.get("as_of"):
            return False
        if not timely(quote["as_of"], now, 24 * 3600) or market_day(parse_iso(quote["as_of"])) != market_day(
            now
        ):
            return False
    elif not timely(quote.get("as_of"), now):
        return False
    price = finite(plan.judged_by(line, quote))
    return bool(price and price > 0 and plan.reached(line, price=price, session_closed=closed))


def inventory(
    held: float, available: float | None, working: list[dict], options: list[dict], now: datetime
) -> dict:
    """Use the tighter of broker availability and reservations. Report puts as contracts, not lots sold."""
    if finite(held) is None or (available is not None and finite(available) is None):
        raise ValueError("Invalid inventory")
    if any(
        entry.get("side") not in {"buy", "sell"}
        or (
            entry["side"] == "sell"
            and (
                (finite(entry.get("shares")) or 0) <= 0
                or finite(entry.get("filled", 0)) is None
                or not 0 <= entry.get("filled", 0) <= entry["shares"]
            )
        )
        for order in working
        for entry in (order, *(order.get("legs") or []))
    ):
        raise ValueError("Incomplete working order")
    if any(o.get("kind") not in {"call", "put"} or not finite(o.get("contracts")) for o in options):
        raise ValueError("Incomplete option position")
    long = max(0.0, held)
    reserved = committed_to_sell(working)
    calls = sum(-min(0, o["contracts"]) * LOT for o in options if o["kind"] == "call")
    puts = [
        o
        for o in options
        if o["kind"] == "put" and o["contracts"] > 0 and (o.get("expiry") or "") >= str(market_day(now))
    ]
    free = max(0.0, min(long - reserved - calls, available if available is not None else long))
    return {
        "held": long,
        "sellable": free,
        "committed": reserved,
        "covered_calls": calls,
        "puts": sum(o["contracts"] for o in puts),
        "put_expiry": min((o["expiry"] for o in puts), default=None),
        "options_key": digest(
            sorted(
                (str(o.get("symbol")), o["kind"], str(o.get("expiry")), str(o.get("strike")), o["contracts"])
                for o in options
            )
        ),
    }


def open_buys(working: list[dict]) -> dict:
    """Remaining exposure to working entries, not an instruction to withdraw them.

    Never count a protective sell or assume an order with no share quantity buys zero.
    A broker may show a notional order, or a child order that only closes a short.
    """
    entries = [o for o in working if o.get("side") == "buy" and o.get("status") not in CLOSED]
    remaining = 0.0
    for order in entries:
        qty, filled = finite(order.get("shares")), finite(order.get("filled"))
        if not qty or filled is None or not 0 <= filled <= qty or order.get("order_class") == "oco":
            return {"count": len(entries), "remaining": None}
        remaining += qty - filled
    return {"count": len(entries), "remaining": remaining}


def priority_exit(text: str) -> bool:
    """Only a veto. Prose can never supply a quantity for liquidation or cancel an order."""
    text = re.sub(
        r"\b(?:not|never|don['’]t|avoid|defer|postpone|cancel) "
        r"(?:selling|liquidating|exiting|sell|exit|liquidate|close out)\b",
        "",
        text or "",
        flags=re.I,
    )
    return bool(
        re.search(
            r"(?:退出|卖出|清掉|平掉)(?:全部|所有)(?:剩余)?(?:正股|股票|持仓|仓位)"
            r"|(?:全部|所有)(?:剩余)?(?:正股|股票|持仓|仓位)(?:全部|一并)?(?:退出|卖出|清仓)"
            r"|(?:立即|直接|执行|手动|确认后)(?:全退|清仓|全部退出|全部卖出)"
            r"|\b(?:liquidate|exit|sell|close out) (?:the )?(?:(?:entire|full|whole) (?:position|holding)|"
            r"all (?:remaining )?(?:shares|holdings)|everything)\b|\b(?:exit fully|liquidate immediately)\b",
            text or "",
            re.I,
        )
    )


def allocation(lines: list[dict], line: dict, states: dict, book: dict, binding: str) -> dict:
    """Successive cuts use the later actual position. Never infer a fill from a change in shares."""
    if not line["sell_pct"] or line["basis"] != "touch" or line["kind"] != "review_up":
        return {"phase": "observed"}
    ladder = sorted(
        (
            level
            for level in lines
            if level["kind"] == "review_up" and level["basis"] == "touch" and level["sell_pct"]
        ),
        key=lambda level: level["price"],
    )
    index = ladder.index(line)
    held = initial = book["held"]
    for step in ladder[:index]:
        state = states.get(step["id"]) or {}
        prior = state.get("verdict") or {}
        if state.get("status") == "skipped" or prior.get("phase") in {
            "ended",
            "partial_end",
            "dismissed",
            "changed",
            "flat",
            "blocked_prior",
        }:
            return {"phase": "blocked_prior", "prior_price": step["price"]}
        if not prior.get("client_order_id") or prior.get("phase") != "filled":
            return {"phase": "prior", "prior_price": step["price"]}
        if prior.get("binding") != binding:
            return {"phase": "changed"}
        if step is ladder[0]:
            initial = prior["held"]
        if step is ladder[index - 1] and abs(held - prior["remaining"]) > 0.000001:
            return {"phase": "reconciling"}
    remaining, first, basis = held, 0, held
    for step in ladder[index:]:
        base = initial if step.get("denominator") == "initial" else remaining
        shares = math.floor(base * step["sell_pct"] / 100)
        if step is line:
            first, basis = shares, base
        remaining -= shares
    if remaining < 0 or first < 1:
        return {"phase": "too_small"}
    return {
        "phase": "ready" if first <= book["sellable"] else "reserved",
        "shares": first,
        "basis_shares": basis,
        "remaining": held - first,
        "core": remaining,
        "trading": held - remaining,
        "unmatched_puts": max(0, book["puts"] - math.floor((held - first) / LOT)),
    }
