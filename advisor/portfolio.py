"""Inventory, display and admission for parallel intraday mandates. No broker access."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from pathlib import Path

from . import alert_calendar, wording
from . import intraday_portfolio as feeds
from . import portfolio_feed as wire
from . import portfolio_rules as rules
from .store import Store
from .util import EXTENDED_OPEN, MARKET_TZ, finite, iso, market_day, parse_iso


@dataclass(frozen=True)
class Candidate:
    grant: dict
    program: wire.Program
    item: wire.Offer
    roster: str
    stamp: float

    def seed(self, boot: str, day: str) -> dict:
        g = self.grant
        return dict(
            id=uuid.uuid4().hex,
            strategy=g["strategy"],
            grant_id=g["id"],
            account_id=g["account_id"],
            day=day,
            signal=self.item.id,
            symbol=self.item.symbol,
            context=rules.new_context(g, self.program, self.item, boot, day),
        )


def locked(g: dict) -> wire.Program:
    context = g["context"]
    p = wire.Program(
        feeds.Profile.model_validate_json(wire.canonical(context["profile"])),
        wire.Contract.model_validate_json(wire.canonical(context["contract"])),
        context["revision"],
    )
    if (
        p.contract.key != g["strategy"]
        or g["paper"]
        or not g["account_id"]
        or g["terms"] != rules.terms(g["account_id"], context, g["funding"])
        or rules.Funds.model_validate(g["funding"]).capital > p.profile.capital
    ):
        raise ValueError("mandate")
    return p


def _sentences(*parts: str) -> str:
    separator = "" if wording.language() == wording.SOURCE else " "
    return separator.join(part.strip() for part in parts if part)


def alert_text(row: dict) -> tuple[str, str]:
    c = row["context"]
    if row["state"] == "blocked":
        status = wording.say("需立即接管")
    elif row["state"] == "miss":
        status = wording.say("未入场")
    elif c.get("issue") or (c.get("guard_gap") and row["state"] != "closed"):
        status = wording.say("执行异常")
    elif row["state"] == "closed":
        status = wording.say("已平仓")
    else:
        status = wording.say("系统跟踪中")
    title = wording.say(
        "{status}｜并行策略 {key} · {symbol}", status=status, key=row["strategy"], symbol=row["symbol"]
    )
    states = {
        "entry": wording.say("已发出一笔分批买单，正在核对回执。"),
        "holding": wording.say("系统正在跟踪已成交数量、保护条件和退出时间。"),
        "cancelling": wording.say("已请求撤销本批余单，正在等待原订单的最终回执。"),
        "exiting": wording.say("已发出分批退出委托，正在核对回执。"),
        "closed": wording.say("原始成交回执已确认平仓。"),
        "blocked": wording.say("仍有未核清的风险，请立即到券商核对订单和持仓。"),
        "miss": wording.say("未入场。请到日内交易台的并行策略记录核对原因。"),
    }
    message = states.get(row["state"], "")
    if c["children"] and c["children"][-1]["kind"] == "fallback" and row["state"] == "exiting":
        message = wording.say("已发出唯一一次兜底市价卖单，正在核对原单成交。")
    reasons = {
        "book": wording.say("下单时刻的实时盘口一直是锁盘或交叉盘，没有有效的买卖报价，未发出委托。"),
        "stale": wording.say("下单时刻没有足够新的实时报价，未发出委托。"),
        "spread": wording.say("下单时刻买卖价差过宽或已低于止损线，未发出委托。"),
        "ceiling": wording.say("下单时刻卖一价已高于授权限价，未发出委托。"),
        "depth": wording.say("下单时刻盘口挂单量不足，未发出委托。"),
        "power": wording.say("可用资金不足或无法核实，未发出委托。"),
        "empty": wording.say("本批订单已结束，未成交。"),
        "partial": wording.say("本批订单已结束，仅部分成交。"),
        "unsettled": wording.say("原订单的最终回执仍未核清。"),
        "cancel_blocked": wording.say("无法安全撤单，请核实原委托是否仍在生效。"),
        "refused": wording.say("本批委托未获接受。"),
        "residual": wording.say("退出后仍有余股待核实。"),
        "suspended": wording.say("交易权限或执行时段已结束。"),
        "checks": wording.say("本批未通过执行检查。"),
        "conflict": wording.say("其他策略已占用这只股票。"),
        "late": wording.say("已错过首次入场时间。"),
        "window": wording.say("已错过本批的下单时间窗。"),
    }
    if issue := c.get("issue"):
        if issue == "empty" and c["children"] and c["children"][-1]["status"] == "rejected":
            issue = "refused"
        if issue != "guard":
            message += reasons.get(issue, wording.say("本批执行异常。"))
        if row["state"] not in ("miss", "blocked") and issue != "guard":
            message += wording.say("请立即到日内交易台的并行策略记录核对本批回执。")
    return title, message + "\n" + receipt_summary(row)


def receipt_summary(row: dict) -> str:
    """Use the same validated child receipts in the dashboard and the alert."""
    c = row["context"]
    parts = [
        wording.say(
            "原回执累计买入 {bought} 股，卖出 {sold} 股，差额 {left} 股。",
            bought=c["bought"],
            sold=c["sold"],
            left=c["left"],
        )
    ]
    if row["state"] in rules.FINAL:
        return parts[0].strip()
    if c.get("guard_gap"):
        parts.append(wording.say("保护监测曾中断，本轮已停止追加买入。"))
        if row["state"] != "blocked":
            parts.append(wording.say("请立即评估是否需要接管。"))
    if row["state"] == "blocked" or c.get("guard_gap"):
        if pending := rules.latest(c):
            outstanding = pending["qty"] - pending["filled"]
            parts.append(
                wording.say(
                    "最后一批尚有 {qty} 股未确认最终结果，可能继续成交，请勿重复下单。",
                    qty=outstanding,
                )
                if outstanding > 0
                else wording.say("最后一批仍缺终态回执，请勿重复下单。")
            )
        elif row["state"] == "blocked":
            parts.append(wording.say("本计划原单已全部结束。差额未计其他交易，不能作为可卖数量。"))
    return _sentences(*parts)


def _entry_final(c: dict) -> bool:
    """A stopped entry with a live buy still has no final quantity."""
    if not c["bought"] or (c["bought"] < c["goal"] and not c.get("done_buying")):
        return False
    pending = rules.latest(c)
    return not pending or pending["side"] != "buy"


def _unsent(slices: list[dict]) -> str:
    """Name the slices one check found missed, so that each is told of once and none is lost."""
    said = []
    for kind in dict.fromkeys(s["kind"] for s in slices):
        times = ", ".join(
            f"{datetime.fromtimestamp(s['at'], MARKET_TZ):%H:%M:%S}" for s in slices if s["kind"] == kind
        )
        said.append(
            wording.say("未发出的买入批次（美东时间）{times}。", times=times)
            if kind == "buy"
            else wording.say("未发出的退出批次（美东时间）{times}。", times=times)
        )
    return _sentences(*said)


def alert(before: dict, row: dict) -> dict:
    """Record every change, but push only results and new exceptions."""
    old, c, state = before["context"], row["context"], row["state"]
    entered = _entry_final(c) and not _entry_final(old)
    child = c["children"][-1] if c["children"] else None
    previous = old["children"][-1] if old["children"] else None
    fallback = bool(child and child["kind"] == "fallback" and state == "exiting")
    status = child["status"] if child and child != previous else None
    issue = c.get("issue") if c.get("issue") != old.get("issue") else None
    # The same reason again is still another slice. Each one is on file once.
    missed = c.get("missed", [])[len(old.get("missed", [])) :]
    failed_check = missed or (issue and issue not in ("guard", "partial", "empty"))
    unexpected_cancel = status == "canceled" and not child.get("cancel")
    problem = (
        state == "blocked"
        or (c.get("guard_gap") and not old.get("guard_gap"))
        or (fallback and (not previous or previous["client"] != child["client"]))
        or failed_check
        or unexpected_cancel
        or status in ("rejected", "expired")
    )
    result = entered or state in ("closed", "miss")
    level = "urgent" if problem else "notice" if result else "info"
    if state == "blocked":
        stands = wording.say("需立即接管")
    elif state == "miss":
        stands = wording.say("未入场")
    elif problem:
        stands = wording.say("执行异常")
    elif state == "closed":
        stands = wording.say("已平仓")
    else:
        stands = wording.say("系统跟踪中")
    title = wording.say(
        "{status}｜并行策略 {key} · {symbol}", status=stands, key=row["strategy"], symbol=row["symbol"]
    )
    states = {
        "cancelling": wording.say("已请求撤销本批余单，正在等待原订单的最终回执。"),
        "closed": wording.say("原始成交回执已确认平仓。"),
        "blocked": wording.say("仍有未核清的风险，请立即到券商核对订单和持仓。"),
        "miss": wording.say("未能入场，请查看原因。"),
    }
    message = states.get(state, "")
    if state == "holding" and not entered and not problem:
        message = wording.say("系统正在跟踪已成交数量、保护条件和退出时间。")
    elif fallback:
        message = wording.say("已发出唯一一次兜底市价卖单，正在核对原单成交。")
    elif child and state in ("entry", "exiting"):
        qty, filled = child["qty"], child["filled"]
        message = (
            wording.say("本批买入委托 {qty} 股，已成交 {filled} 股，等待最终回执。", qty=qty, filled=filled)
            if state == "entry"
            else wording.say(
                "本批卖出委托 {qty} 股，已成交 {filled} 股，等待最终回执。", qty=qty, filled=filled
            )
        )
    entry = ""
    if entered:
        entry = wording.say(
            "建仓结束，目标 {goal} 股，实际成交 {bought} 股，买入均价 {basis} 美元。",
            goal=c["goal"],
            bought=c["bought"],
            basis=f"{c['basis']:.4f}".removesuffix("00"),
        )
    reasons = {
        "book": wording.say("下单时刻的实时盘口一直是锁盘或交叉盘，没有有效的买卖报价，未发出委托。"),
        "stale": wording.say("下单时刻没有足够新的实时报价，未发出委托。"),
        "spread": wording.say("下单时刻买卖价差过宽或已低于止损线，未发出委托。"),
        "ceiling": wording.say("下单时刻卖一价已高于授权限价，未发出委托。"),
        "depth": wording.say("盘口挂单量或新增成交量不足，未发出委托。"),
        "power": wording.say("可用资金不足或无法核实，未发出委托。"),
        "window": wording.say("已错过本批的下单时间窗，本批未发出委托。"),
        "late": wording.say("已错过首次入场时间，本轮不再买入。"),
        "conflict": wording.say("其他策略已占用这只股票，本轮不再买入。"),
    }
    failures = {
        "unsettled": wording.say("原订单的最终回执仍未核清。"),
        "cancel_blocked": wording.say("无法安全撤单，请核实原委托是否仍在生效。"),
        "refused": wording.say("本批委托未获接受。"),
        "residual": wording.say("退出后仍有余股待核实。"),
        "suspended": wording.say("交易权限或执行时段已结束。"),
        "checks": wording.say("本批未通过执行检查。"),
    }
    reason = reasons.get(issue, "")
    if status == "rejected":
        reason = wording.say("券商拒绝了本批委托。")
    elif status == "expired":
        reason = wording.say("本批委托已到期。")
    elif unexpected_cancel:
        reason = wording.say("本批委托已撤销，交易台未发出撤单请求。")
    elif status == "canceled":
        reason = wording.say("本批未成交部分已撤销，实际成交 {filled} 股。", filled=child["filled"])
    elif issue in failures:
        reason = _sentences(
            failures[issue],
            wording.say("请立即到日内交易台的并行策略记录核对本批回执。")
            if state not in ("miss", "blocked")
            else "",
        )
    elif missed:
        reason = ""  # said with the slices below
    elif failed_check and not reason and state != "blocked":
        reason = wording.say("有检查或成交未按计划完成，请立即核查。")
    if missed:
        told = reasons | failures
        codes = [code for code in dict.fromkeys(s["reason"] for s in missed) if code != issue or not reason]
        reason = _sentences(reason, *(told.get(code, failures["checks"]) for code in codes), _unsent(missed))
    summary = "" if entered and state == "holding" and not c.get("guard_gap") else receipt_summary(row)
    notice: dict = dict(level=level, title=title, body=_sentences(entry, message, reason, summary))
    if not problem and (entered or state == "closed"):
        notice["trade_result"] = True
    return notice


def pending_misses(row: dict) -> bool:
    c = row["context"]
    return len(c.get("missed", ())) > c.get("reported_misses", 0)


def record_misses(store: Store, before: dict, row: dict) -> dict | None:
    """Include any misses saved before a previous check was interrupted."""
    if not pending_misses(row):
        return None
    c = row["context"]
    old = before["context"] | {"missed": c["missed"][: c.get("reported_misses", 0)]}
    notice = alert(before | {"context": old}, row)
    if ident := store.portfolio_missed_alert(row, notice):
        return dict(notice, alert_id=ident, portfolio_id=row["id"], symbol="", advisory_id=None)
    return None


def recheck_blocked(store: Store, row: dict, now: datetime) -> dict | None:
    """An ongoing block first recorded on a day off needs a fresh check, never a replay of the order."""
    if row["state"] != "blocked" or alert_calendar.day_off(market_day(now)):
        return None
    ident = row["id"]
    last = store.last_portfolio_alert(ident)
    if not last or last["level"] != "urgent":
        return None
    deliveries = last["deliveries"]
    # A Friday connection failure can leave every channel due on Saturday. Do not
    # repeat a successful or ambiguous send on another channel.
    if not (
        ("held" in deliveries and alert_calendar.day_off(market_day(parse_iso(last["created_at"]))))
        or set(deliveries.values()) == {"skipped"}
    ):
        return None
    with store.transaction():
        if store.portfolio_position(ident) != row or store.last_portfolio_alert(ident) != last:
            return None
        title, body = alert_text(row)
        notice = dict(level="urgent", portfolio_id=ident, title=title, body=body)
        alert_id = store.add_alert(dict(notice, created_at=iso(now)))
        return dict(notice, alert_id=alert_id, symbol="", advisory_id=None)


def display(row: dict) -> dict:
    c = row["context"]
    return {k: row[k] for k in ("id", "strategy", "day", "state", "symbol", "updated_at", "version")} | {
        "account": row["account_id"][-4:],
        "group": c["offer"]["group"],
        "decision": c["offer"]["decision"],
        "budget": float(rules.commitment(c)),
        "reserved": 0 if row["state"] in rules.FINAL else float(rules.commitment(c)),
        "receipt_summary": (
            receipt_summary(row)
            if row["state"] == "blocked" or (c.get("guard_gap") and row["state"] not in rules.FINAL)
            else None
        ),
        **{
            k: c.get(k)
            for k in (
                "issue",
                "children",
                "goal",
                "bought",
                "sold",
                "left",
                "basis",
                "spent",
                "proceeds",
                "pnl",
                "mark",
                "mark_at",
                "stop",
                "target",
                "trigger",
                "evidence",
                "exit_start",
                "exit_last",
                "guard_gap",
            )
        },
    }


class Board:
    def __init__(
        self, store: Store, root: Path, started: datetime, clock: Callable[[], datetime] | None = None
    ):
        self.clock = clock
        self.store = store
        self.root = root
        self.boot = uuid.uuid4().hex
        self.started = started.timestamp()
        self._seen: dict[tuple, str] = {}
        self._stamps: dict[tuple, float] = {}

    def priority(self) -> dict:
        known = [
            feeds.WATCH,
            *feeds.installed(self.root),
            *(g["track"] for g in self.store.intraday_tracks()),
        ]
        for row in [*self.store.portfolio_grants(), *self.store.portfolio_open()]:
            if row["strategy"] not in known:
                known.append(row["strategy"])
        return self.store.portfolio_priority(known)

    def rank(self, keys: list[str], revision: int) -> bool:
        order = self.priority()
        return (
            set(keys) == set(order["keys"])
            and len(keys) == len(order["keys"])
            and revision == order["revision"]
            and self.store.portfolio_rank(revision, keys)
        )

    def view(self, now: datetime) -> dict:
        day = str(market_day(now))
        priorities = self.priority()
        grants = {g["strategy"]: g for g in self.store.portfolio_grants()}
        rows = self.store.portfolio_today(day) + [r for r in self.store.portfolio_open() if r["day"] != day]
        strategies = []
        for key in priorities["keys"]:
            if "." in key:
                grant = self.store.intraday_track(key)
                if grant:
                    run = self.store.intraday_active(key)
                    done = [
                        r["context"]["pnl"] for r in self.store.intraday_closed(day, key, grant["run_id"])
                    ]
                    current = self.store.intraday_busy(key)
                    strategies.append(
                        dict(
                            key=key,
                            native=True,
                            name=run["spec"]["strategy"]["name"],
                            run_id=run["id"],
                            member=grant["member"],
                            revision=grant["revision"],
                            funding=grant["funding"],
                            signed=bool(grant["automatic"]),
                            account=grant["account_id"][-4:],
                            paper=bool(grant["paper"]),
                            closed=len(done),
                            realised=round(sum(done), 6),
                            loss=round(sum(max(0, -x) for x in done), 6),
                            symbol=current["symbol"] if current else None,
                        )
                    )
                continue
            if key == feeds.WATCH:
                run = self.store.intraday_active()
                past = [
                    v["context"]["pnl"]
                    for v in self.store.intraday_closed(day, "", run["id"] if run else "")
                    if not run or v["run_id"] == run["id"]
                ]
                pending = self.store.intraday_busy()
                strategies.append(
                    dict(
                        key=key,
                        legacy=True,
                        watching=bool(run),
                        name=(run["spec"].get("strategy") or {}).get("name") if run else None,
                        funding=run and run["funding"],
                        signed=bool(self.store.intraday_mandate()),
                        closed=len(past),
                        realised=round(sum(past), 6),
                        loss=round(sum(max(0.0, -x) for x in past), 6),
                        symbol=pending["symbol"] if pending else None,
                    )
                )
                continue
            g = grants.get(key)
            profile = None
            revision = None
            verified = False
            session = False
            roster_status = None
            contract = None
            stale = True
            try:
                observation = feeds.status(self.root, key)
                profile = observation["profile"]
                stale = observation["stale"]
                p = wire.program(self.root, key, now)
                revision = p.revision
                contract = p.contract.model_dump(mode="json")
                verified = not g or p.terms() == locked(g).terms()
                wire.bulletin(self.root, p, now, clock=self.clock)
                session = True
            except wire.RosterPending as pending:
                if verified and g and not g["paused_at"]:
                    roster_status = self._roster_issue(key, pending)
            except (ValueError, OSError, KeyError, OverflowError):
                pass
            mine = [r for r in rows if r["strategy"] == key]
            signing = (
                {
                    "id": g["id"],
                    "account": g["account_id"][-4:],
                    "funding": g["funding"],
                    "paused": bool(g["paused_at"]),
                    "revision": g["context"]["revision"],
                    "signed": g["signed_at"],
                    "expires": g["context"]["contract"]["valid_until"],
                    "profile": g["context"]["profile"],
                    "contract": g["context"]["contract"],
                }
                if g
                else None
            )
            strategies.append(
                dict(
                    key=key,
                    legacy=False,
                    profile=profile,
                    stale=stale,
                    verified=verified,
                    revision=revision,
                    contract=contract,
                    available=session,
                    roster_status=roster_status,
                    grant=signing,
                    exposure=rules.exposure(mine, now.timestamp(), day),
                    total=len(mine),
                    open=[display(r) for r in mine if r["state"] not in rules.FINAL],
                    recent=[display(r) for r in reversed(mine) if r["state"] in rules.FINAL][:12],
                )
            )
        return {
            "priority": priorities,
            "strategies": strategies,
            "day": day,
            "time": now.isoformat(),
            "rules": dict(
                cancel=rules.CANCEL_AFTER, grace=rules.GRACE, window=rules.WINDOW, conflict=rules.CONFLICT
            ),
        }

    def _roster_issue(self, key: str, wait: wire.RosterPending) -> str:
        """Diagnose a handoff without locking a roster or allowing any buys."""
        prior = self.store.portfolio_latest_session(key)
        local = wait.checked
        if any(row["strategy"] == key for row in self.store.portfolio_open()):
            return "roster_open"
        if prior and (
            prior["day"] >= str(local.date())
            or prior["day"] > wait.day
            or (
                prior["day"] == wait.day
                and (prior["revision"], prior["roster"]) != (wait.revision, wait.roster)
            )
            or wait.written < self._stamps.get((prior["day"], key), 0)
        ):
            return "replay"
        if wait.day == str(local.date()) and local.timestamp() - wait.frozen > wire.MAX_AGE:
            return "binding"
        return "waiting" if alert_calendar.day_off(local.date()) or local.time() < EXTENDED_OPEN else "roster"

    def candidates(self, now: datetime, models: bool) -> tuple[list[Candidate], dict[str, str]]:
        grants = [g for g in self.store.portfolio_grants() if not g["paused_at"]]
        if not grants:
            return [], {}
        day = str(market_day(now))
        taken = {(r["strategy"], r["signal"]) for r in self.store.portfolio_today(day)}
        active = []
        unavailable = {}
        self._seen = {k: v for k, v in self._seen.items() if k[0] == day}
        for grant in grants:
            key = grant["strategy"]
            stage = "program"
            try:
                p = wire.program(self.root, key, now)
                stage = "terms"
                if p.terms() != locked(grant).terms():
                    raise wire.Unavailable("terms")
                if not models and any(r.uses_model for r in p.contract.groups):
                    raise wire.Unavailable("model")
                stage = "packet"
                frame = wire.bulletin(self.root, p, now, clock=self.clock)
                if frame.written < self._stamps.get((day, key), 0) or not self.store.portfolio_session(
                    key, day, p.revision, frame.roster
                ):
                    raise wire.Unavailable("replay")
                self._stamps[day, key] = frame.written
                start = max(self.started, parse_iso(grant["signed_at"]).timestamp())
                for item in frame.offers:
                    if (key, item.id) in taken or item.observed < start:
                        continue
                    token = (day, key, item.id)
                    identity = wire.digest(wire.canonical(item.model_dump()))
                    if self._seen.setdefault(token, identity) != identity:
                        raise wire.Unavailable("offer")
                    active.append(Candidate(grant, p, item, frame.roster, frame.written))
            except (OSError, ValueError, KeyError, OverflowError) as error:
                if isinstance(error, wire.RosterPending):
                    stage = self._roster_issue(key, error)
                elif isinstance(error, wire.Unavailable):
                    stage = str(error)
                elif isinstance(error, feeds.Replaced):
                    stage = "replaced"
                elif isinstance(error, OSError):
                    stage = "file"
                unavailable[key] = stage
                active = [a for a in active if a.grant["strategy"] != key]
        if active:
            ordering = self.priority()["keys"]
            active.sort(
                key=lambda x: (ordering.index(x.grant["strategy"]), x.item.decision, x.item.symbol, x.item.id)
            )
        return active, unavailable

    def funds(
        self,
        account: dict,
        *,
        own_watch: str = "",
        except_symbol: str = "",
        decision: int | None = None,
    ) -> Fraction:
        """Available power is already net of working orders. Hold back unspent commitments.

        Do not free an in-flight child or a slot awaiting a terminal receipt. The reserve
        against the rest of the account is shared, so use the strictest signed amount.
        """
        power = finite(account.get("buying_power"))
        if power is None:
            return Fraction(-1)
        if any(
            row["account_id"] == account["id"]
            and bool(row["paper"]) == bool(account.get("paper"))
            and (row["request"].get("side") != "sell" or row["request"].get("legs"))
            for row in self.store.unresolved_orders()
        ):
            return Fraction(-1)
        grants = [*self.store.portfolio_grants(), *self.store.intraday_tracks()]
        reserve = max(
            (
                g["funding"]["reserve_usd"]
                for g in grants
                if g["account_id"] == account["id"] and bool(g["paper"]) == bool(account.get("paper"))
            ),
            default=0,
        )
        watch = self.store.intraday_active()
        if watch and watch.get("funding"):
            reserve = max(reserve, watch["funding"]["reserve_usd"])
        free = Fraction(str(power)) - Fraction(str(reserve))
        for row in self.store.intraday_positions():
            if row["state"] != "armed" or row["symbol"] == own_watch:
                continue
            c = row["context"]
            competing = (
                row["symbol"] == except_symbol
                and c.get("mandate_id")
                and decision is not None
                and abs(c["due"] - decision) <= rules.CONFLICT
            )
            if (
                c["account_id"] == account["id"]
                and bool(c["paper"]) == bool(account.get("paper"))
                and not competing
            ):
                free -= c["ticket"]["shares"] * Fraction(str(c["ticket"]["limit_price"]))
        for row in self.store.portfolio_open():
            if row["account_id"] != account["id"] or row["symbol"] == except_symbol:
                continue
            c = row["context"]
            free -= max(0, rules.commitment(c) - Fraction(str(c["spent"])))
        return free

    def ready(self, candidate: Candidate, account: dict, now: datetime) -> bool:
        grant = candidate.grant
        day = str(market_day(now))
        if (
            account.get("id") != grant["account_id"]
            or account.get("paper") is not False
            or not -rules.WINDOW < candidate.item.decision - now.timestamp() <= rules.CONFLICT
            or not 0 <= now.timestamp() - candidate.stamp <= wire.MAX_AGE
        ):
            return False
        c = candidate.seed(self.boot, day)["context"]
        return rules.risk_ok(
            grant,
            self.store.portfolio_today(day),
            self.store.portfolio_open(),
            candidate.program.group(candidate.item.group),
            c,
            initial=True,
            at=now.timestamp(),
        ) and rules.commitment(c) <= self.funds(
            account, except_symbol=candidate.item.symbol, decision=candidate.item.decision
        )

    def _pending_watch(self, name: str, at: float) -> dict | None:
        for key in self.priority()["keys"]:
            if key != feeds.WATCH and "." not in key:
                continue
            row = self.store.intraday_pending_idea("" if key == feeds.WATCH else key)
            if row and row["symbol"] == name and abs(row["context"]["due"] - at) <= rules.CONFLICT:
                return row
        return None

    def watch_winner(self, name: str, due: int) -> str | None:
        row = self.store.intraday_owner(name) or self._pending_watch(name, due)
        return row["context"].get("track", feeds.WATCH) if row else None

    def preferred(self, items: list[Candidate], name: str, account: dict, now: datetime) -> str | None:
        """Compare unsent nominations only. A manual approval or committed holding always wins."""
        occupied = self.store.portfolio_owner(name)
        if occupied:
            return occupied["strategy"]
        watch = self.store.intraday_owner(name) or self._pending_watch(name, now.timestamp())
        watch_key = watch["context"].get("track", feeds.WATCH) if watch else feeds.WATCH
        rival = False
        if watch and watch["symbol"] == name:
            c = watch["context"]
            if watch["state"] not in ("armed", "idea") or not c.get("mandate_id"):
                return watch_key
            rival = abs(c["due"] - now.timestamp()) <= rules.CONFLICT
            if not rival and watch["state"] == "armed":
                return watch_key
        ranks = self.priority()["keys"]
        for candidate in items:
            key = candidate.grant["strategy"]
            if name != candidate.item.symbol or (
                rival
                and watch
                and abs(watch["context"]["due"] - candidate.item.decision) <= rules.CONFLICT
                and ranks.index(watch_key) < ranks.index(key)
            ):
                continue
            if self.ready(candidate, account, now):
                return key
        return watch_key if rival else None
