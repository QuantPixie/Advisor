"""Offline paired evaluation for two independently saved runs. No model, account or provider access.

Create the lock before observing outcomes. Only anonymous case keys and numerical calls are retained.
The lock detects accidental changes, it does not prove when a third party first saw either answer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from advisor.analytics import relative, track
from advisor.schemas import BULLISHNESS
from advisor.util import market_day, parse_iso

VERSION = "advice-v1_vs_outlook-v1"
FIELDS = ("symbol", "mode", "trigger", "cutoff", "material")


def digest(value):
    data = json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _cases(rows):
    cases = {}
    for r in rows:
        key = r["case"]
        if not isinstance(key, str) or not key.strip() or key in cases:
            raise ValueError("missing or duplicate case")
        cases[key] = r
    return cases


def _time(stamp):
    if not isinstance(stamp, str) or datetime.fromisoformat(stamp).tzinfo is None:
        raise ValueError("require a timestamp with offset")
    return parse_iso(stamp)


def _pair(before, after, locked):
    if not before or not after:
        return "old_missing" if not before else "new_missing"
    for key in FIELDS:
        if not before.get(key) or before[key] != after.get(key):
            return key
    if not re.fullmatch(r"[0-9a-f]{64}", before["material"]):
        return "material"
    if before.get("stance") not in BULLISHNESS or after.get("prediction") is None:
        return "no_call"
    relative.validate(after["prediction"])
    cutoff = _time(before["cutoff"])
    a, b = sorted(_time(r["written"]) for r in (before, after))
    if a < cutoff or b > locked:
        return "clock"
    day = market_day(a)
    close = next(end for end in track.scheduled_closes(day, day + timedelta(days=16)) if end > a)
    if b >= close:
        return "different_window"
    if locked >= close:
        return "late_lock"
    # Both reports must already exist, with the same next close. Do not give the slower run
    # an earlier action time. No numerical probability is ever attributed to the earlier advice.
    return {
        "symbol": before["symbol"],
        "stance": before["stance"],
        "written": int(b.timestamp()),
        "prediction": after["prediction"],
        "event": after["trigger"],
        "origins": [before["material"]],
        "update": after.get("update") is True,
    }


def freeze(old, new, locked):
    """Match on exact input and trigger, before taking any prices. Keep all exclusion counts."""
    before, after = _cases(old), _cases(new)
    reasons, rows = Counter(), []
    modes = {row.get("mode") for row in (*old, *new)}
    if len(modes) > 1 or modes - {"live", "simulated"}:
        raise ValueError("one data mode per comparison")
    for key in sorted(before.keys() | after.keys()):
        result = _pair(before.get(key), after.get(key), locked)
        if isinstance(result, str):
            reasons[result] += 1
        else:
            rows.append(result | {"id": len(rows) + 1})
    body = {
        "protocol": VERSION,
        "locked": int(locked.timestamp()),
        "rows": rows,
        "excluded": dict(reasons),
        "inputs": digest([old, new]),
    }
    return {"body": body, "digest": digest(body)}


def score(archive, bars, asof):
    body = archive["body"]
    if archive.get("digest") != digest(body) or body["protocol"] != VERSION or body["locked"] > asof:
        raise ValueError("wrong or modified comparison lock")
    result, _ = relative.evaluate(body["rows"], bars, asof)
    return {
        "protocol": VERSION,
        "locked": body["locked"],
        "asof": asof,
        "excluded": body["excluded"],
        "scores": result,
    }


def _unique(pairs):
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("ambiguous JSON")
    return dict(pairs)


def _read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=_unique)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, args in (("freeze", ("old", "new", "lock")), ("score", ("lock", "bars"))):
        p = commands.add_parser(name)
        for arg in args:
            p.add_argument(arg, type=Path)
    options = parser.parse_args()
    now = datetime.now(UTC)
    if options.command == "freeze":
        result = freeze(_read(options.old), _read(options.new), now)
        with os.fdopen(os.open(options.lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            json.dump(result, out, allow_nan=False)
        print(json.dumps({"paired": len(result["body"]["rows"]), "excluded": result["body"]["excluded"]}))
    else:
        record = _read(options.bars)
        print(
            json.dumps(
                score(_read(options.lock), record["settled"], min(int(now.timestamp()), record["asof"])),
                allow_nan=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
