"""The displayed research record, independent of account values and paper trading.

Only the publisher can observe a commit acknowledgement. The renderer reads a
private snapshot of those receipts, if enabled. A receipt dates a directional
call (symbol, timestamp and stance), never a later translation or a trade.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from advisor.analytics import relative, track
from advisor.research import BENCHMARK
from advisor.schemas import BULLISHNESS
from advisor.util import finite, market_day, parse_iso

from .projection import SYMBOLS

PAGE = 1024


def identity(row: dict) -> str:
    """Public sequence numbers can change when a withheld report is restored."""
    if row["symbol"] not in SYMBOLS or row["stance"] not in BULLISHNESS or type(row["written"]) is not int:
        raise ValueError("invalid public call")
    key = f"{row['symbol']}:{row['written']}:{row['stance']}"
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def receipts(folder: Path | None) -> dict:
    """Only fingerprints and timestamps. A corrupt record must never restart the clock."""
    if folder is None:
        return {}
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("provide an owner-only receipt directory")
    path = folder / "confirmed.json"
    if not path.exists():
        raise ValueError("missing receipt file, restore the publication log")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("invalid receipt file")
    try:
        record = json.loads(path.read_bytes())
    except ValueError as error:
        raise ValueError("invalid publication receipts") from error
    if not (
        isinstance(record, dict)
        and record.keys() in ({"since", "confirmed", "last"}, {"since", "confirmed", "last", "predictions"})
        and type(record["since"]) is int
        and record["since"] > 0
        and isinstance(record["confirmed"], dict)
        and isinstance(record["last"], dict)
        and record["confirmed"].keys() <= record["last"].keys()
        and isinstance(record.get("predictions", {}), dict)
        and record.get("predictions", {}).keys() <= record["last"].keys()
        and all(
            isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v)
            for v in record.get("predictions", {}).values()
        )
        and all(type(at) is int and at >= record["since"] for at in record["confirmed"].values())
        and all(
            re.fullmatch("[a-f0-9]{64}", key) and isinstance(code, str) and re.fullmatch("[+?0-]{3}", code)
            for key, code in record["last"].items()
        )
    ):
        raise ValueError("invalid publication receipts")
    return record


def _save(folder: Path, record: dict) -> None:
    target = folder / "confirmed.json"
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as temp:
        try:
            temp.write(json.dumps(record, separators=(",", ":")).encode())
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            os.replace(temp.name, target)
            directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def activate(folder: Path, at: int) -> None:
    """A separate operation. Neither rendering nor updating can create or reset a log."""
    if type(at) is not int or at <= 0:
        raise ValueError("invalid activation time")
    folder.mkdir(mode=0o700, exist_ok=False)
    _save(folder, {"since": at, "confirmed": {}, "last": {}})


def _score(window: list | None) -> str:
    if not window or window[4] or window[2] is None or window[3] is None:
        return "?"
    return "-" if window[2] < window[3] else "+" if window[2] > window[3] else "0"


def _forecast(row: dict, record: dict) -> str | None:
    """The original receipt identity also binds the numerical forecast, including an absent one."""
    key = identity(row)
    known = record.get("predictions", {}).get(key)
    mark = None
    if "prediction" in row:
        relative.validate(row["prediction"])
        if type(row.get("update")) is not bool:
            raise ValueError("invalid review kind")
        data = [*row["prediction"], row["update"]]
        mark = hashlib.sha256(json.dumps(data, separators=(",", ":")).encode("ascii")).hexdigest()
    if key in record.get("last", {}) and known != mark:
        raise ValueError("cannot amend an acknowledged forecast")
    return mark


def check_receipts(rows: list[dict], record: dict) -> None:
    """An edition can wait while another commits. Verify the new log before sending any file."""
    for row in rows:
        if row["confirmed"] and record["confirmed"].get(identity(row)) != row["confirmed"]:
            raise ValueError("publication log does not match the sealed receipts")
        _forecast(row, record)


def acknowledge(folder: Path, rows: list[dict], at: int) -> None:
    """One writer, after a successful commit only. First confirmations never move."""
    record = receipts(folder)
    known, last = record["confirmed"], record["last"]
    if at < max(known.values(), default=record["since"]):
        raise ValueError("publication clock moved backwards")
    keys = Counter(identity(row) for row in rows)
    changed = False
    for row in rows:
        key = identity(row)
        if keys[key] != 1:
            continue  # no reliable way to distinguish these after a public renumbering
        if mark := _forecast(row, record):
            record.setdefault("predictions", {})[key] = mark
        if row["written"] > at:
            raise ValueError("publication predates report")
        if record["since"] < row["written"] and key not in known:
            known[key] = at
            changed = True
        # Retain an already published comparison through a subsequent data gap.
        before = last.get(key, "???")
        current = "".join(_score(w) for w in row["windows"]) or "???"
        after = "".join(old if new == "?" else new for old, new in zip(before, current, strict=True))
        if last.get(key) != after:
            last[key] = after
            changed = True
    if changed:
        _save(folder, record)


def _absent(receipt: dict, visible: set[str]) -> dict:
    """Cohort totals only, with no way to reopen a withdrawn report."""
    result = {}
    last = receipt.get("last", {})
    for basis in ("history", "forward"):
        codes = [
            last[key]
            for key in last.keys() - visible
            if (key in receipt["confirmed"]) == (basis == "forward")
        ]
        result[basis] = {
            "total": len(codes),
            "paired": [sum(code[i] != "?" for code in codes) for i in range(len(track.HORIZONS))],
            "behind": [sum(code[i] == "-" for code in codes) for i in range(len(track.HORIZONS))],
        }
    return result


def _unambiguous(bars: list) -> list:
    """One positive close per day. Treat conflicting or invalid prints as holes."""
    counts = Counter(row[0] for row in bars if row)
    return [
        row
        for row in bars
        if len(row) >= 5
        and counts[row[0]] == 1
        and not isinstance(row[4], bool)
        and (finite(row[4]) or 0) > 0
    ]


def results(ledger: list[dict], daily: dict[str, list], asof: int, receipt: dict) -> dict[str, Any]:
    """One row per visible report across the full reviewed archive, without a latest-quote filter.

    confirmed is null for pre-tracking history, zero until confirmed, or the first
    observed acknowledgement. Never fill an unknown publication time from created_at.
    """
    since, confirmed = receipt.get("since"), receipt.get("confirmed", {})
    if since and max(confirmed.values(), default=since) > asof:
        raise ValueError("future publication receipt")
    rows = [
        {
            "id": entry["id"],
            "symbol": entry["symbol"],
            "written": int(parse_iso(entry["created_at"]).timestamp()),
            "stance": entry["stance"],
        }
        for entry in ledger
    ]
    keys = Counter(identity(row) for row in rows)
    today = market_day(datetime.fromtimestamp(asof, UTC))
    first = min((market_day(parse_iso(row["created_at"])) for row in ledger), default=today)
    closes = track.scheduled_closes(first, today)
    daily = {symbol: _unambiguous(bars) for symbol, bars in daily.items()}
    visible = set()
    for row, entry in zip(rows, ledger, strict=True):
        key = identity(row)
        # A renderer upgrade must not add a forecast to a call first published without one.
        absent_at_first = key in receipt.get("last", {}) and key not in receipt.get("predictions", {})
        if entry.get("prediction") is not None and not absent_at_first:
            row.update(prediction=entry["prediction"], update=entry.get("update", False))
        _forecast(row, receipt)
        visible.add(key)
        at = None
        if since and row["written"] > since:
            at = confirmed.get(key, 0) if keys[key] == 1 else 0
            if at and at < row["written"]:
                raise ValueError("invalid publication time")
        row["confirmed"] = at
        if at == 0:
            row["windows"] = []
            continue
        spans = track.aged(
            daily.get(row["symbol"], []),
            daily.get(BENCHMARK, []),
            datetime.fromtimestamp(at or row["written"], UTC),
            closes=closes,
            raw=True,
        )
        # A compact tuple for each of 5/20/60 sessions. Keep raw returns so
        # that rounding in the table cannot turn a narrow loss into a tie.
        row["windows"] = [
            None
            if span is None or span.get("no_calendar")
            else [
                span["from"],
                span["to"],
                span["return_pct"],
                span["benchmark_pct"],
                bool(span.get("interior_gap")),
            ]
            for span in spans.values()
        ]
    return {
        "since": since,
        "asof": asof,
        "absent": _absent(receipt, visible),
        "rows": rows,
    }


def pages(record: dict) -> list[dict]:
    rows = record["rows"]
    return [record | {"rows": rows[i : i + PAGE]} for i in range(0, max(1, len(rows)), PAGE)]


def assembled(first: dict, parts: list[dict]) -> dict:
    """Reject a mixed edition, including an extra field in a continuation."""
    rows = list(first["rows"])
    for part in parts:
        if (part | {"rows": []}) != (first | {"rows": []}) or len(rows) % PAGE or not rows:
            raise ValueError("inconsistent result pages")
        if not isinstance(part.get("rows"), list) or not 0 < len(part["rows"]) <= PAGE:
            raise ValueError("invalid result page")
        rows.extend(part["rows"])
    return first | {"rows": rows}


def check_record(record: dict, reports: list[dict]) -> None:
    """A complete one-to-one projection, with no model prose or private fields."""
    if record.keys() != {"since", "asof", "absent", "rows"}:
        raise ValueError("unexpected research record")
    since, asof, absent = record["since"], record["asof"], record["absent"]
    if not (
        type(asof) is int
        and asof > 0
        and isinstance(absent, dict)
        and absent.keys() == {"history", "forward"}
        and (since is None or (type(since) is int and 0 < since <= asof))
        and isinstance(record["rows"], list)
    ):
        raise ValueError("invalid research record")
    for counts in absent.values():
        if not (
            isinstance(counts, dict)
            and counts.keys() == {"total", "paired", "behind"}
            and type(counts["total"]) is int
            and counts["total"] >= 0
            and (since or not counts["total"])
            and all(isinstance(counts[k], list) and len(counts[k]) == 3 for k in ("paired", "behind"))
            and all(
                type(n) is int and type(m) is int and 0 <= m <= n <= counts["total"]
                for n, m in zip(counts["paired"], counts["behind"], strict=True)
            )
        ):
            raise ValueError("invalid withdrawn counts")
    expected = {report["id"]: report for report in reports}
    if len(expected) != len(reports):
        raise ValueError("duplicate research report")
    for row in record["rows"]:
        keys = {"id", "symbol", "written", "stance", "confirmed", "windows"}
        if row.keys() not in (keys, keys | {"prediction", "update"}):
            raise ValueError("unexpected result fields")
        _forecast(row, {})
        identity(row)
        report = expected.pop(row["id"], None)
        if not (
            type(row["id"]) is int
            and report
            and report["stance"] == row["stance"]
            and report["symbol"] == row["symbol"]
            and report.get("prediction") == row.get("prediction")
            and report.get("update", False) == row.get("update", False)
            and int(parse_iso(report["created_at"]).timestamp()) == row["written"]
            and 0 < row["written"] <= asof
        ):
            raise ValueError("result does not match its report")
        at, windows = row["confirmed"], row["windows"]
        if since and row["written"] > since:
            if type(at) is not int or (at != 0 and not row["written"] <= at <= asof):
                raise ValueError("invalid publication time")
        elif at is not None:
            raise ValueError("historical report cannot be a forward call")
        if not isinstance(windows, list) or len(windows) != (0 if at == 0 else len(track.HORIZONS)):
            raise ValueError("invalid horizon count")
        for window in windows:
            if window is None:
                continue
            if not isinstance(window, list) or len(window) != 5:
                raise ValueError("invalid return window")
            start, end, gain, benchmark, gap = window
            if not (
                type(gap) is bool
                and isinstance(start, str)
                and isinstance(end, str)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", start)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", end)
                and date.fromisoformat(start) < date.fromisoformat(end)
                and all(
                    p is None or (type(p) in (int, float) and math.isfinite(p)) for p in (gain, benchmark)
                )
            ):
                raise ValueError("invalid return window")
    if expected:
        raise ValueError("missing research result")
