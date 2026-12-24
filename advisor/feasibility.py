"""Account evidence for an analyst's recommendations, checked without contacting the desk."""

from __future__ import annotations

from datetime import date, timedelta
from typing import NamedTuple

from . import wording
from .analytics import overlays
from .analytics.plan import option_uses
from .analytics.ticket import COMBINED, committed_to_sell, option_order
from .prompts import NOT_HELD
from .util import finite, parse_iso

QUOTES = "quotes"  # what a refusal is about when no option use could be priced at all


class Refusal(NamedTuple):
    """One recommendation the account rules out. ``code`` and ``about`` say which, and are what the
    program compares; ``text`` says it in the reader's language and is only ever shown."""

    code: str  # "equity", "options" or "replacement"
    about: str  # the tranche's id, the use of options (``overlays.NAMES``), or ``QUOTES``
    text: str


def account_facts(
    context: dict, *, max_order_pct: float | None = None, equity_orders: list | None = None
) -> dict:
    """What the account can carry before a plan chooses its contracts. Unknown is never zero."""
    coverage = context.get("coverage") or {}
    account = context.get("account") or {}
    position = context.get("reader_position")
    stamp = coverage.get("account_as_of")
    try:
        current = timedelta(0) <= parse_iso(context["as_of"]) - parse_iso(stamp) <= timedelta(minutes=15)
    except (KeyError, ValueError, TypeError, AttributeError):
        current = False
    current = current and not coverage.get("account_read_error") and bool(account)
    shares = (
        finite(position.get("shares"))
        if isinstance(position, dict)
        else 0.0
        if position == NOT_HELD
        else None
    )
    if shares is not None:
        shares = max(0.0, shares)
    held = (position.get("options_held") or []) if isinstance(position, dict) else []
    working = context.get("working_option_orders")
    options_known = bool(coverage.get("option_holdings_supported")) and working is not None
    covered = sum(max(0.0, -r["contracts"]) for r in held if r["kind"] == "call")
    protected = sum(max(0.0, r["contracts"]) for r in held if r["kind"] == "put")

    def outstanding(side: str, kind: str) -> float:
        return sum(
            max(0.0, (o.get("contracts") or 0) - (o.get("filled") or 0))
            for o in working or []
            for leg in o.get("legs") or []
            if (leg.get("side"), leg.get("intent"), leg.get("kind")) == (side, "open", kind)
        )

    # A broker-reported available count already includes the shares it reserved.
    limits = context.get("replacement_limits") or {}
    available = finite(limits.get("available_shares"))
    free = None
    if current and options_known and shares is not None:
        if available is not None:
            free = max(0.0, min(shares, available))
        elif equity_orders is not None or context.get("working_equity_orders") == []:
            free = max(
                0.0,
                shares
                - committed_to_sell(equity_orders or [])
                - overlays.LOT * (covered + outstanding("sell", "call")),
            )
    return {
        "symbol": context.get("symbol"),
        "account_as_of": stamp,
        "account_current": bool(current),
        "options_known": options_known,
        "shares": shares if current else None,
        "protectable_lots": max(0, int(shares // overlays.LOT) - int(protected + outstanding("buy", "put")))
        if current and options_known and shares is not None
        else None,
        "free_shares": free,
        "callable_lots": int(free // overlays.LOT) if free is not None else None,
        "account": {
            k: finite(account.get(k))
            for k in ("options_level", "options_buying_power", "buying_power", "equity")
        },
        "max_order_pct": max_order_pct,
        # The reader's own limits, from Settings: a figure the advice quotes from these is verified.
        "reader_limits": {k: finite(limits.get(k)) for k in ("risk_budget_pct", "position_max_pct")},
        "spot": finite((context.get("market") or {}).get("price")),
        "held_options": held,
        "working_option_orders": working,
    }


def account_problems(plan: dict, facts: dict) -> list[Refusal]:
    """Firm option choices must fit at least one lot; conditional comparisons may stay in the prose."""
    issues = []
    for kind in option_uses(plan.get("options")):
        use = wording.say(overlays.NAMES[kind])

        def reject(text: str, kind: str = kind) -> None:
            issues.append(Refusal("options", kind, text))

        if not facts["account_current"] or not facts["options_known"] or facts["shares"] is None:
            reject(wording.say("{use}：未读到当前账户、期权持仓或挂单，只能作条件比较。", use=use))
            continue
        account = facts["account"]
        level = account["options_level"]
        needed = max(overlays.NEEDS[kind], COMBINED if kind in ("put_spread", "collar") else 0)
        if level is None or level < needed:
            reject(wording.say("{use}：需要 {level} 级期权权限，当前权限不足或未知。", use=use, level=needed))
        if account["options_buying_power"] is None or not account["equity"] or facts["max_order_pct"] is None:
            reject(wording.say("{use}：期权购买力、净值或单笔上限不完整，不能确认可以下单。", use=use))
        if kind in ("protective_put", "put_spread", "collar") and not facts["protectable_lots"]:
            reject(
                wording.say(
                    "{use}：持有 {shares} 股，扣除已买和在途保护后可新增 0 张；保护按每张 100 股计算。",
                    use=use,
                    shares=f"{facts['shares']:g}",
                )
            )
        if kind in ("covered_call", "collar") and not facts["callable_lots"]:
            reject(wording.say("{use}：没有确认可用于备兑的整手正股。", use=use))
    return issues


def review_budget(budget: dict, position: dict | None) -> dict:
    """Give the reviewer explicit units. Sizing can use spot as a stand-in for an unknown cost."""
    shown = budget.copy()
    del shown["held_cost"]
    shares = budget["held_shares"]
    per_share = finite((position or {}).get("cost_basis")) if shares else None
    shown["held_cost_per_share"] = per_share
    shown["held_total_cost"] = round(shares * per_share, 2) if per_share is not None else None
    return shown


def equity_capacity(sized: dict, facts: dict) -> list[dict]:
    """Current affordability of the quoted tranches. A reference level can remain with zero shares."""
    account, cap, spot = facts["account"], facts["max_order_pct"], facts["spot"]
    power, equity = account["buying_power"], account["equity"]
    rows = []
    for entry in sized.get("entries") or []:
        if entry.get("status") in ("done", "skipped"):
            continue
        shares, value = finite(entry.get("shares")), finite(entry.get("value"))
        reason, executable = None, True
        if (
            not facts["account_current"]
            or shares is None
            or value is None
            or not equity
            or power is None
            or cap is None
        ):
            reason, executable = wording.say("当前账户或本批金额不完整，只能作为条件价位。"), None
        elif shares < 1:
            reason = wording.say("按当前仓位上限和已有持仓，该档可买 0 股。")
            executable = False
        elif value > equity * cap / 100:
            reason, executable = wording.say("本批金额超过当前单笔上限。"), False
        elif value > power:
            reason, executable = wording.say("本批金额超过当前股票购买力。"), False
        price = entry.get("price")
        rows.append(
            {
                "id": entry.get("id"),
                "price": price,
                "shares": shares,
                "value": value,
                "at_price": price is None or (spot is not None and spot <= price),
                "executable": executable,
                "reason": reason,
            }
        )
    return rows


def allowed_advice(reasons: list[Refusal], entries: list[dict], replacement: dict | None) -> dict:
    """What the account checks decide, without the balances they quote: which uses are held back,
    whether each quoted tranche can be bought now, in how many whole lots, and whether a long call
    may come first. Two readings of one account that agree on this have not changed the advice,
    however many cents apart their balances are."""
    return {
        "held_back": sorted({(reason.code, reason.about) for reason in reasons}),
        "entries": [
            [
                row["id"],
                row["executable"],
                (row["shares"] or 0) >= 1,
                int((row["shares"] or 0) // overlays.LOT),
            ]
            for row in entries
        ],
        "replacement": [
            (replacement or {}).get("preferred"),
            bool((replacement or {}).get("conditional_only")),
        ],
    }


def advice_shift(basis: dict, now: dict) -> list[str]:
    """How the advice the account allows differs between two readings, in the reader's words."""

    def subject(code: str, about: str) -> str:
        if code == "equity":
            return wording.say("正股买入 {step}", step=about)
        if code == "replacement":
            return wording.say("以长期看涨作首选")
        if about == QUOTES:
            return wording.say("缺少报价的期权做法")
        return wording.say(overlays.NAMES[about])

    said = [
        wording.say("{subject}：现在受限", subject=subject(*key))
        for key in now["held_back"]
        if key not in basis["held_back"]
    ]
    said += [
        wording.say("{subject}：现在不再受限", subject=subject(*key))
        for key in basis["held_back"]
        if key not in now["held_back"]
    ]
    before = {row[0]: row for row in basis["entries"]}
    after = {row[0]: row for row in now["entries"]}
    said += [
        wording.say("正股买入 {step}：能否买入或可买整手数变了", step=key)
        for key in dict.fromkeys([*before, *after])
        if before.get(key) != after.get(key)
    ]
    if basis["replacement"] != now["replacement"]:
        said.append(wording.say("长期看涨：能否作为首选变了"))
    return said


def card_problems(
    plan: dict, facts: dict, *, sized: dict, chain: list[dict], today: date, policy: dict | None = None
) -> list[Refusal]:
    """Check the plan card's actual contracts and sized tranches with the desk's pure ticket rules.

    This checks capacity for the next regular session; fresh quotes and confirmation still belong
    to the desk. A possible later account or an unelected whole-lot override cannot fund a play.
    """
    wanted = option_uses(plan.get("options"))
    # A priced level with zero capacity may still guide a reader, and unknown-account plans
    # can be conditional. A market buy, or a reached and sized buy, is an actual recommendation.
    issues = [
        Refusal(
            "equity",
            row["id"],
            wording.say("正股买入 {step}：{reason}", step=row["id"], reason=row["reason"]),
        )
        for row in equity_capacity(sized, facts)
        if row["executable"] is False and row["at_price"] and (row["price"] is None or row["shares"])
    ]
    if not wanted:
        return issues
    issues.extend(account_problems(plan, facts))
    if issues:
        return issues
    spot, shares, held, account = facts["spot"], facts["shares"], facts["held_options"], facts["account"]
    if not spot or not chain:
        return [
            Refusal(
                "options",
                QUOTES,
                wording.say("未读到正股和期权报价，推荐的期权做法只能作条件比较。"),
            )
        ]
    expiry = (plan.get("options") or {}).get("expiry") or None
    plays = overlays.overlays(
        chain,
        today=today,
        spot=spot,
        position={"shares": shares},
        plan=sized,
        account=account,
        scenarios=[],
        event_day=None,
        expiry=expiry,
        held=held,
        max_order_pct=facts["max_order_pct"],
        **({"policy": policy} if policy is not None else {}),
    )
    for kind in wanted:
        blocked = []
        for play in plays:
            if play["kind"] != kind:
                continue
            if kind in ("protective_put", "put_spread", "collar") and play["expiry"] != expiry:
                continue
            legs = play["legs"]
            order = {
                "contracts": play["contracts"],
                "legs": [{"contract": r["contract"], "side": r["action"], "intent": "open"} for r in legs],
                "limit_price": legs[0]["price"]
                if len(legs) == 1
                else round(sum(r["price"] * (1 if r["action"] == "buy" else -1) for r in legs), 2),
            }
            _, errors = option_order(
                facts["symbol"],
                order,
                quotes={r["contract"]: r for r in legs},
                account=account,
                shares=shares,
                free_shares=facts["free_shares"] or 0,
                held=held,
                working=facts["working_option_orders"],
                market_open=True,
                today=today,
                max_order_pct=facts["max_order_pct"],
            )
            if not errors and play["eligible"]:
                break
            blocked.extend(errors or [play["why_not"]])
        else:
            reason = wording.say("；").join(dict.fromkeys(blocked)) or wording.say(
                "当前批次的股数、到期日或挂牌报价无法组成可执行的一笔。"
            )
            use = wording.say(overlays.NAMES[kind])
            issues.append(Refusal("options", kind, wording.say("{use}：{reason}", use=use, reason=reason)))
    return issues
