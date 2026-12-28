"""Observations from the reviewed display library. No private plan state, triggers or receipts."""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

from advisor.analytics import outlook, relative, track
from advisor.util import MARKET_OPEN, finite, market_day, parse_iso

from .plan_observations import InvalidSteps, minute_open, observe, observed_levels
from .results import results


def _day(at: int):
    return market_day(datetime.fromtimestamp(at, UTC))


def _entry(at: int) -> int | None:
    """The first complete scheduled regular minute strictly after a public confirmation."""
    first = _day(at)
    for close in track.scheduled_closes(first, first + timedelta(days=16)):
        opening = datetime.combine(close.date(), MARKET_OPEN, close.tzinfo)
        minute = max(int(opening.timestamp()), (at // 60 + 1) * 60)
        if minute + 60 <= close.timestamp():
            return minute
    return None


class Tape:
    """Use only a captured, unadjusted SIP series. Never substitute the chart or a delayed quote."""

    def __init__(self, tape: dict, asof: int):
        self.data: dict[str, Any] = {}
        self.times: dict[str, list] = {}
        source = tape.get("source") or {}
        if not (
            source.get("feed") == "sip"
            and source.get("adjustment") == "raw"
            and all(type(n) is int for n in (tape.get("start"), tape.get("through"), source.get("asof")))
            and 0 < tape["start"] < tape["through"] <= source["asof"] <= asof
            and _day(tape["through"]) < _day(asof)
            and isinstance(tape.get("splits"), dict)
        ):
            return
        self.data = tape
        for symbol, bars in tape.get("bars", {}).items():
            times = [bar[0] for bar in bars if isinstance(bar, list) and bar and type(bar[0]) is int]
            if len(times) == len(bars) and times == sorted(times):
                self.times[symbol] = times

    def _bars(self, symbol: str, start: int, end: int) -> list:
        times = self.times.get(symbol, [])
        return self.data.get("bars", {}).get(symbol, [])[bisect_left(times, start) : bisect_left(times, end)]

    def _clear(self, symbol: str, written: int) -> bool:
        # Only the most recent split is known. A plan written before that date cannot be compared.
        split = self.data.get("splits", {}).get(symbol)
        if written < self.data.get("start", written + 1):
            return False
        try:
            return split is None or _day(written) > date.fromisoformat(split)
        except (TypeError, ValueError):
            return False

    def minute(self, row: dict) -> dict | None:
        """A secondary, unadjusted price comparison. Never claim execution or blend into five-close scores."""
        if not row["confirmed"] or not row["windows"] or not row["windows"][0]:
            return None
        minute = _entry(row["confirmed"])
        end = row["windows"][0][1]
        if not minute or not self.data or end > _day(self.data["through"]).isoformat():
            return None
        moves = []
        for symbol in (row["symbol"], "SPY"):
            bars = self._bars(symbol, minute, minute + 60)
            if not self._clear(symbol, minute) or not (opening := minute_open(bars, minute)):
                return None
            close = (self.data.get("closes", {}).get(symbol) or {}).get(end)
            if type(close) not in (int, float):
                return None
            move = track.change(close, opening)
            if finite(move) is None:
                return None
            moves.append(move)
        return {"start": minute, "to": end, **track.returns(*moves)}

    def plan(self, plan: dict, row: dict, replaced: int | None, asof: int) -> dict:
        written, symbol = row["written"], row["symbol"]
        start = written if row["confirmed"] is None else row["confirmed"]
        until = min(replaced or asof, asof)
        source = self.data.get("source")
        if source and self.data["through"] < until and (not start or start < until):
            if self.data["through"] > written and self.data["through"] > (start or written):
                until = self.data["through"]
            else:
                source = None
        bars = self._bars(symbol, written // 60 * 60, until)
        clear = self._clear(symbol, written)
        result = observe(
            plan,
            bars,
            start,
            until,
            written=written,
            interval=60,
            source=source,
            splits=[] if clear else None,
            closes=self.data.get("closes", {}).get(symbol),
        )
        levels = (
            observed_levels(plan, bars, start, until, 60)
            if source and clear and start and start < until <= source["asof"]
            else {}
        )
        # "reason" is a translation key elsewhere in the archive. These are protocol codes.
        for step in result["entries"]:
            step["gap_code"] = step.pop("reason")
            if step["status"] == "conditional" and step["id"] in levels:
                step["price_at"] = levels[step["id"]]
        return result


def _unavailable(plan: dict, reason: str) -> dict:
    entries = [*(plan.get("entries") or []), *((plan.get("later") or {}).get("entries") or [])]
    return {
        "window": [None, None],
        "interval": 60,
        "stop": "unclear",
        "gap_code": reason,
        "entries": [
            {"price": finite(e.get("price")), "status": "unknown", "gap_code": reason} for e in entries
        ],
    }


def build(
    reports: list[dict],
    daily: dict,
    asof: int,
    receipt: dict,
    tape: dict,
    *,
    interrupted: set[int] | None = None,
) -> tuple[dict, dict, dict]:
    ledger, metadata, by_symbol = [], {}, defaultdict(list)
    for report in reports:
        view = report["analysis"].get("outlook")
        study = report["context"].get("study") or {}
        ledger.append(
            {
                **{k: report[k] for k in ("id", "symbol", "created_at", "stance")},
                "prediction": relative.prediction(view),
                "update": study.get("changes") == ["evidence"],
            }
        )
        metadata[report["id"]] = {
            "comparable": study.get("comparable") is True,
            "sector": ((report["context"].get("wider") or {}).get("sector") or {}).get("symbol"),
            "event": ((view or {}).get("shock") or {}).get("kind") or report["trigger"],
            "origins": [doc for r in report["context"].get("news", []) if (doc := outlook.origin(r))],
        }
        by_symbol[report["symbol"]].append(report)

    record = results(ledger, daily, asof, receipt)
    summaries: dict[str, dict] = {}
    details = {}
    lookup = {row["id"]: row for row in record["rows"]}
    raw = Tape(tape, asof)
    for entries in by_symbol.values():
        entries.sort(key=lambda r: (r["created_at"], r["id"]))
        for i, report in enumerate(entries):
            row = lookup[report["id"]]
            successor = entries[i + 1] if i + 1 < len(entries) else None
            hidden = row["id"] in (interrupted or set())
            if hidden:
                successor = None
            replaced = int(parse_iso(successor["created_at"]).timestamp()) if successor else None
            analysis = report["analysis"]
            if "prediction" not in row and analysis.get("outlook"):
                analysis = analysis | {"outlook": None}
            plan = analysis.get("plan") or {}
            try:
                observed_plan = (
                    _unavailable(plan, "version_hidden") if hidden else raw.plan(plan, row, replaced, asof)
                )
            except InvalidSteps:
                observed_plan = _unavailable(plan, "plan_unclear")
            details[row["id"]] = {
                "confirmed": row["confirmed"],
                "replaced": replaced,
                "next": successor["id"] if successor else None,
                "gap": outlook.gap(analysis, report.get("price")),
                "plan": observed_plan,
                "minute": raw.minute(row),
            }
    for name in ("history", "forward"):
        cohort = [
            r | metadata[r["id"]] for r in record["rows"] if (r["confirmed"] is None) == (name == "history")
        ]
        summaries[name] = {}
        for symbol in ("all", *by_symbol):
            current = [r for r in cohort if symbol == "all" or r["symbol"] == symbol]
            scores, observed = relative.evaluate(current, daily, asof)
            statuses = Counter(
                entry["status"] for r in current for entry in details[r["id"]]["plan"]["entries"]
            )
            scores["plan_lines"] = dict(statuses)
            scores["superseded"] = sum(details[r["id"]]["replaced"] is not None for r in current)
            scores["minute_n"] = sum(details[r["id"]]["minute"] is not None for r in current)
            summaries[name][symbol] = scores
            if symbol == "all":
                for number, values in observed.items():
                    details[number]["returns"] = values
    return record, summaries, details


def check_assessment(assessment: dict, rows: list[dict]) -> None:
    """Reconcile every cohort and symbol to the full ledger, including continuation pages."""

    def require(ok: bool) -> None:
        if not ok:
            raise ValueError("inconsistent research assessment")

    def counts(items: dict, keys: str, bound: int) -> None:
        require(all(type(items.get(k)) is int and 0 <= items[k] <= bound for k in keys.split()))

    def check_pair(pair: dict, size: int) -> None:
        counts(pair, "n incomparable", size)
        require(pair["incomparable"] + pair["n"] <= size)
        counts(pair, "judged", pair["n"])
        for side in ("baseline", "direction"):
            counts(pair[side], "right", pair["judged"])

    def check_score(score: dict, size: int) -> None:
        counts(score, "n", size)
        counts(score, "abstained ties judged covered stock_covered sector_n", score["n"])
        counts(score, "right", score["judged"])
        require(score["judged"] + max(score["abstained"], score["ties"]) <= score["n"])
        brier = score["brier"]
        require((type(brier) in (int, float) and 0 <= brier <= 1) if score["n"] else brier is None)
        check_pair(score["paired"], score["n"])

    require(isinstance(assessment, dict) and set(assessment) == {"history", "forward"})
    symbols = {r["symbol"] for r in rows}
    for name, groups in assessment.items():
        require(set(groups) == {"all", *symbols})
        for symbol, value in groups.items():
            members = [
                r
                for r in rows
                if (r["confirmed"] is None) == (name == "history") and symbol in ("all", r["symbol"])
            ]
            size = len(members)
            require(value["version"] == outlook.VERSION and value["n"] == size)
            counts(
                value,
                "missing unconfirmed delayed updates eligible abstained conflicts windows "
                "pending gaps superseded minute_n",
                size,
            )
            eligible = [r for r in members if "prediction" in r and r["confirmed"] != 0]
            require(value["missing"] == sum("prediction" not in r for r in members))
            require(value["unconfirmed"] == sum(r["confirmed"] == 0 for r in members))
            require(
                value["eligible"] == len(eligible) and value["updates"] == sum(r["update"] for r in eligible)
            )
            require(value["abstained"] == sum(r["prediction"][0] == 50 for r in eligible))
            require(value["windows"] + value["conflicts"] <= len(eligible))
            require(value["pending"] + value["gaps"] + value["last"]["n"] == value["windows"])
            for key in ("first", "last", "runs", "spaced"):
                check_score(value[key], len(eligible))
            scored = value["last"]["n"]
            require(sum(b["n"] for b in value["bands"]) == scored)
            for key in ("symbols", "events", "months"):
                require(sum(s["n"] for s in value[key].values()) == scored)
                for score in value[key].values():
                    check_score(score, scored)
            points = value["checkpoints"]
            require({str(k) for k in points} == {"1", "3", "5"})
            for pair in points.values():
                check_pair(pair, value["windows"])
            require((points.get("5") or points.get(5)) == value["last"]["paired"])
