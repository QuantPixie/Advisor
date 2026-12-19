"""Audit memo reuse and select news decisions for independent review on a local SQLite snapshot."""

import argparse
import json
import random
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path


def timestamp(value: str) -> str:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None or moment.microsecond:
        raise argparse.ArgumentTypeError("use an ISO timestamp with a timezone and whole seconds")
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def audit(db: sqlite3.Connection, since: str | None, until: str | None, sample_size: int, seed: int) -> dict:
    # One consistent view including committed WAL records, even while the service saves new work.
    db.execute("BEGIN")
    window = (since or "", until or "9999")
    reports = db.execute(
        "SELECT id, symbol, trigger, json_extract(context, '$.research.reused_from') "
        "FROM advisories WHERE created_at >= ? AND created_at < ? ORDER BY id",
        window,
    )
    saved = {}
    samples = defaultdict(list)
    for advisory_id, symbol, trigger, previous_id in reports:
        row = saved.setdefault((symbol, trigger), {"saved": 0, "reused": 0})
        row["saved"] += 1
        if previous_id is not None:
            row["reused"] += 1
            samples["saved_reuse", symbol, trigger].append(
                {"advisory_id": advisory_id, "previous_advisory_id": previous_id}
            )

    has_decisions = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'jev_decisions'"
    ).fetchone()
    outcomes = {}
    first_retained_at = None
    if has_decisions:
        first_retained_at = db.execute("SELECT MIN(at) FROM jev_decisions").fetchone()[0]
        for outcome, count in db.execute(
            "SELECT outcome, COUNT(*) FROM jev_decisions "
            "WHERE use = 'research' AND at >= ? AND at < ? GROUP BY outcome",
            window,
        ):
            outcomes[outcome] = count
        # One screen decision applies to a story; a restatement is a decision for one stock.
        for decision_id, use, news_id, symbol in db.execute(
            "SELECT id, use, news_id, symbol FROM jev_decisions WHERE outcome = 'applied' "
            "AND (use = 'screen' OR (use = 'same_story' AND note = 'restatement')) "
            "AND at >= ? AND at < ? ORDER BY id",
            window,
        ):
            samples[use, symbol, ""].append({"decision_id": decision_id, "lead_news_id": news_id})

    rng = random.Random(seed)
    review = []
    for (kind, symbol, trigger), candidates in sorted(samples.items()):
        review.append(
            {
                "kind": kind,
                "symbol": symbol or None,
                "trigger": trigger or None,
                "population": len(candidates),
                "sample": rng.sample(candidates, min(sample_size, len(candidates))),
            }
        )
    return {
        "window_utc": {"since_inclusive": since or None, "until_exclusive": until or None},
        "sample_seed": seed,
        "first_retained_jev_decision_at": first_retained_at,
        "retained_research_decisions": outcomes,
        "saved_advisories": sum(row["saved"] for row in saved.values()),
        "saved_with_reused_memo": sum(row["reused"] for row in saved.values()),
        "by_symbol_and_trigger": [
            {"symbol": symbol, "trigger": trigger, **counts}
            for (symbol, trigger), counts in sorted(saved.items())
        ],
        "review": review,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="existing Advisor SQLite file")
    parser.add_argument("--since", type=timestamp, help="inclusive ISO timestamp, e.g. 2026-12-06T00:00:00Z")
    parser.add_argument("--until", type=timestamp, help="exclusive ISO timestamp")
    parser.add_argument("--sample-size", type=int, default=5, help="maximum per group")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    if args.sample_size < 0 or (args.since and args.until and args.since >= args.until):
        parser.error("sample size must be nonnegative and the window must have a positive duration")
    try:
        uri = f"{args.database.resolve(strict=True).as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            data = audit(db, args.since, args.until, args.sample_size, args.seed)
    except (OSError, sqlite3.Error) as error:
        parser.exit(1, f"Cannot read Advisor database: {error}\n")
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
