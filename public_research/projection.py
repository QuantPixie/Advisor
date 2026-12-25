"""Read only the selected research fields. The projection needs no network or signing key."""

import argparse
import json
import math
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

SYMBOLS = ("NVDA", "AAPL", "TSLA")  # Fixed, independent of what the reader holds or does.
COMPANIES = {"NVDA": ("NVIDIA", "英伟达"), "AAPL": ("Apple", "苹果"), "TSLA": ("Tesla", "特斯拉")}
# What stands for the title of a report where its own had to go. No translator is asked for these.
UNTITLED = {
    s: (f"{english} research update", f"{chinese}研判更新") for s, (english, chinese) in COMPANIES.items()
}
BIASES = ("up", "down", "sideways", "volatile")
PRICED = ("not_yet", "partly", "mostly", "unclear")
EVENTS = (
    "earnings",
    "guidance",
    "mna",
    "product",
    "contract",
    "regulatory",
    "legal",
    "management",
    "financing",
    "analyst",
    "macro",
    "market_move",
    "opinion",
    "other",
)
DAY = 86400
DAYS = 30

# Never open the dashboard's settings or account tables. Do not deserialize an advisory
# or an account-dependent action. Only the enumerated scalar paths below may leave SQL.
COLUMNS = {
    "watchlist": {"symbol"},
    "advisories": {"id", "created_at", "symbol", "conviction", "analysis", "context"},
    "news_symbols": {"news_id", "symbol"},
    "news": {"id", "published_at", "event_type"},
}


def _allow(op: int, arg: str, column: str, database: str, source: str | None) -> int:
    if source is None:
        if op == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if op == sqlite3.SQLITE_READ and database == "main" and column in COLUMNS.get(arg, ()):
            return sqlite3.SQLITE_OK
        if op == sqlite3.SQLITE_FUNCTION and column in {"date", "max", "count", "json_extract", "unixepoch"}:
            return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


# The maximum id is the last saved report of that UTC day. No exact issue time, id,
# headline, model prose, order intent, price or budget crosses the query boundary.
REPORT = """
SELECT unixepoch(date(created_at)), json_extract(analysis,'$.short_term.bias'), conviction,
       json_extract(analysis,'$.manipulation.risk'),
       json_extract(context,'$.holdability.grade'), json_extract(context,'$.holdability.score'),
       json_extract(analysis,'$.short_term.range_pct'), json_extract(analysis,'$.short_term.window_days'),
       json_extract(analysis,'$.long_term.potential'), json_extract(analysis,'$.event.priced_in'),
       json_extract(analysis,'$.scenarios[0].name'), json_extract(analysis,'$.scenarios[0].probability'),
       json_extract(analysis,'$.scenarios[1].name'), json_extract(analysis,'$.scenarios[1].probability'),
       json_extract(analysis,'$.scenarios[2].name'), json_extract(analysis,'$.scenarios[2].probability')
FROM advisories
WHERE id IN (
    SELECT max(id) FROM advisories
    WHERE symbol=? AND created_at>=? AND unixepoch(created_at)<=?
          AND json_extract(context,'$.data_mode')='live'
    GROUP BY date(created_at)
)
ORDER BY 1 DESC
"""

NEWS = """
SELECT unixepoch(date(n.published_at)), n.event_type, count(n.id)
FROM news_symbols s JOIN news n ON n.id=s.news_id
WHERE s.symbol=? AND n.published_at>=? AND unixepoch(n.published_at)<=?
GROUP BY date(n.published_at), n.event_type
ORDER BY 1 DESC, 3 DESC, 2
"""


def _bounded(value: int, low: int = 0, high: int = 100) -> bool:
    return type(value) is int and low <= value <= high


def _summary(row: tuple, first: int, last: int) -> list | None:
    day, bias, conviction, risk, grade, score, move, window, potential, priced, *pairs = row
    chances = dict(zip(pairs[::2], pairs[1::2], strict=True))
    if not (
        _bounded(day, first, last)
        and day % DAY == 0
        and bias in BIASES
        and grade in ("A", "B", "C", "D", "E")
        and priced in PRICED
        and type(move) in (float, int)
        and math.isfinite(move)
        and 0.1 <= move <= 100
        and _bounded(window, 1, 30)
        and chances.keys() == {"乐观", "基准", "悲观"}
        and all(_bounded(n) for n in (conviction, risk, score, potential, *chances.values()))
        and sum(chances.values()) == 100
    ):
        return None
    return [
        day,
        bias,
        conviction,
        risk,
        grade,
        score,
        round(move * 10),
        window,
        potential,
        priced,
        chances["乐观"],
        chances["基准"],
        chances["悲观"],
    ]


def _news(rows: sqlite3.Cursor, first: int, last: int) -> list:
    # Only totals and the most common known category. Unclassified news does
    # not vote for a category. No article identifiers, headlines or links.
    days: dict[int, list] = {}
    for day, kind, n in rows:
        if not _bounded(day, first, last) or day % DAY or not _bounded(n, 1, 100000):
            raise ValueError("invalid news count")
        cell = days.setdefault(day, [day, 0, 0, None])
        cell[1] += n
        if cell[1] > 100000:
            raise ValueError("invalid total")
        if kind in EVENTS:
            cell[2] += n
            cell[3] = cell[3] or kind
    return list(days.values())


def snapshot(path: Path, now: int) -> dict:
    last = now - now % DAY
    first = last - (DAYS - 1) * DAY
    since = datetime.fromtimestamp(first, UTC).date().isoformat()
    stocks = []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        db.set_authorizer(_allow)
        for symbol in SYMBOLS:
            if not db.execute("SELECT 1 FROM watchlist WHERE symbol=?", (symbol,)).fetchone():
                continue  # Never fill an empty seat from the rest of the watchlist.
            args = (symbol, since, now)
            reports = [item for row in db.execute(REPORT, args) if (item := _summary(row, first, last))]
            if reports:
                stocks.append([symbol, reports, _news(db.execute(NEWS, args), first, last)])
    return {"v": 1, "asof": now, "stocks": stocks}


def valid(data: dict, now: int) -> bool:
    """Check the entire wire shape again before allowing any network access."""
    if not (
        type(data) is dict
        and data.keys() == {"v", "asof", "stocks"}
        and _bounded(data["v"], 1, 1)
        and _bounded(data["asof"], now - 120, now + 30)
        and type(data["stocks"]) is list
    ):
        return False
    last = data["asof"] - data["asof"] % DAY
    first = last - (DAYS - 1) * DAY
    seen = set()
    for item in data["stocks"]:
        if type(item) is not list or len(item) != 3:
            return False
        symbol, reports, counts = item
        if symbol not in SYMBOLS or symbol in seen:
            return False
        seen.add(symbol)
        if not (type(reports) is list and reports and type(counts) is list):
            return False
        for rows, width in [(reports, 13), (counts, 4)]:
            previous = last + DAY
            for row in rows:
                if not (
                    type(row) is list
                    and len(row) == width
                    and _bounded(row[0], first, previous - 1)
                    and row[0] % DAY == 0
                ):
                    return False
                previous = row[0]
        for (
            _,
            bias,
            conviction,
            risk,
            grade,
            score,
            move,
            window,
            potential,
            priced,
            bull,
            base,
            bear,
        ) in reports:
            if not (
                bias in BIASES
                and grade in ("A", "B", "C", "D", "E")
                and priced in PRICED
                and _bounded(move, 1, 1000)
                and _bounded(window, 1, 30)
                and all(_bounded(n) for n in (conviction, risk, score, potential, bull, base, bear))
                and bull + base + bear == 100
            ):
                return False
        for _, total, tagged, kind in counts:
            if not (
                _bounded(total, 1, 100000)
                and _bounded(tagged, 0, total)
                and (kind in EVENTS if tagged else kind is None)
            ):
                return False
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    data = snapshot(args.db, int(time.time()))
    if not valid(data, int(time.time())):
        raise ValueError("invalid research projection")
    print(json.dumps(data, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
