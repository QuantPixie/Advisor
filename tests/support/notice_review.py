"""Score an independently enumerated, manually reviewed set. Never fetch a URL."""

import argparse
import csv
import json
from datetime import date
from math import sqrt
from pathlib import Path
from urllib.parse import urlsplit

FIELDS = ["url", "expected", "observed", "reviewer", "reviewed_on", "example"]


def rate(errors, total):
    interval = None
    if total:
        z = 1.959963984540054
        p = errors / total
        center = errors + z * z / 2
        radius = z * sqrt(errors * (1 - p) + z * z / 4)
        interval = [round((center + sign * radius) / (total + z * z), 6) for sign in (-1, 1)]
    return {"count": errors, "n": total, "wilson95": interval}


def score(path):
    seen = set()
    dates = []
    wrong = missed = 0
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        if rows.fieldnames != FIELDS:
            raise ValueError("Unexpected review columns")
        for i, row in enumerate(rows, 2):
            if row["example"] == "yes":
                continue
            if row["example"] != "no" or None in row or not all(v and v.strip() for v in row.values()):
                raise ValueError(f"Incomplete review on line {i}")
            url = urlsplit(row["url"])
            if (
                url.scheme != "https"
                or not url.hostname
                or "." not in url.hostname
                or url.username is not None
                or url.fragment
                or url.query
                or url.port
                or row["url"] in seen
                or row["expected"] == "MISSING"
            ):
                raise ValueError(f"Invalid or repeated document on line {i}")
            seen.add(row["url"])
            dates.append(date.fromisoformat(row["reviewed_on"]))
            if row["observed"] == "MISSING":
                missed += 1
            elif row["observed"] != row["expected"]:
                wrong += 1
    n = len(seen)
    return {
        "n": n,
        "review_start": min(dates).isoformat() if n else None,
        "review_end": max(dates).isoformat() if n else None,
        "wrong": rate(wrong, n - missed),
        "missed": rate(missed, n),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path)
    print(json.dumps(score(parser.parse_args().sample), indent=2))
