"""Atomically switch the reviewed library. Quotes and candles update independently.

The directory with original files is never a web root. The reader and the
optional publisher both require the same catalog of reviewed documents.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from advisor.analytics import relative
from advisor.research import CHART_INTERVALS, INTRADAY

from .disclosure import check_document
from .performance import check_assessment
from .presentation import chart, pulse, read, write
from .projection import SYMBOLS
from .results import PAGE, assembled, check_record

DOCUMENT = re.compile(
    r"(?:index|pulse|results-[1-9][0-9]?|(?:zh|en)-(?:home|defaults|scorecard|stock-(?:NVDA|AAPL|TSLA)|report-[1-9][0-9]{0,8})"
    r"|chart-(?:NVDA|AAPL|TSLA)-(?:(?:1m|5m|15m|30m|1h|4h)(?:-ext)?|1d|1w|1mo)"
    r"|(?:(?:en|zh)-)?(?:news|stories)-[0-9]{1,5})"
)
DIGEST = re.compile(r"[a-f0-9]{64}")
MAX_BYTES = 2**21
TTL = 900


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fixed(name: str) -> bool:
    return bool(DOCUMENT.fullmatch(name)) and name != "pulse" and not name.startswith("chart-")


def expected(index: dict) -> set[str]:
    """One sealed set, including all article buckets, languages and report references."""
    active = index["symbols"]
    if (
        not active
        or active != [s for s in SYMBOLS if s in active]
        or set(index["reports"]) != set(active)
        or any(type(n) is not int or n < 0 for n in index["reports"].values())
        or index["batches"] != [f"news-{i}" for i in range(len(index["batches"]))]
    ):
        raise ValueError("bad presentation index")
    count = sum(index["reports"].values())
    if count > 40000:
        raise ValueError("review display capacity")
    if "held" in index:
        held = index["held"]
        if (
            not isinstance(held, dict)
            or held.keys() != {"news", "reports", "since"}
            or any(type(v) is not int or v < 0 for v in held.values())
            or not 0 < held["since"] <= index["asof"]
            or not 0 < held["news"] + held["reports"]
            or held["reports"] > 40000
            or held["news"] > 320000
        ):
            raise ValueError("invalid review counts")
    ids = index.get("report_ids", list(range(1, count + 1)))
    if "report_ids" in index and (
        "held" not in index
        or not isinstance(ids, list)
        or len(ids) != count
        or any(type(n) is not int or not 0 < n <= 40000 for n in ids)
        or ids != sorted(set(ids))
        or not ids
        or ids[-1] - count not in range(1, index["held"]["reports"] + 1)
    ):
        raise ValueError("invalid report directory")
    result = {"index", *index["batches"]}
    result.update(f"stories-{n}" for n in index["buckets"] if type(n) is int and 0 <= n < 128)
    if len(result) != 1 + len(index["batches"]) + len(index["buckets"]):
        raise ValueError("bad news directory")
    if "languages" in index:
        if index["languages"] != ["en", "zh"]:
            raise ValueError("both translated views are required")
        originals = result - {"index"}
        result.update(f"{lang}-{key}" for lang in index["languages"] for key in originals)
    if "result_parts" in index:
        parts = index["result_parts"]
        if type(parts) is not int or not 0 < parts == (count - 1) // PAGE:
            raise ValueError("invalid result page count")
        result.update(f"results-{i}" for i in range(1, parts + 1))
    for lang in ("en", "zh"):
        result.update(f"{lang}-{k}" for k in ("home", "defaults", "scorecard"))
        result.update(f"{lang}-stock-{s}" for s in active)
        result.update(f"{lang}-report-{i}" for i in ids)
    return result


def seal(staging: Path, directory: Path) -> dict:
    """Make a new generation reachable in one rename, only after it is complete."""
    library = directory / "library"
    library.mkdir(exist_ok=True, mode=0o700)
    index = read(staging, "index")
    if "held" in index and "languages" not in index:
        raise ValueError("item review requires both languages")
    manifest = {"asof": index["asof"], "symbols": index["symbols"], "files": {}}
    history: dict[str, list[dict]] = {"zh": [], "en": []}
    records, parts, assessments = {}, {}, {}
    for name in sorted(expected(index)):
        if not fixed(name):
            raise ValueError("unexpected document")
        file = staging / (name + ".json")
        if file.is_symlink() or not 0 < file.stat().st_size <= MAX_BYTES:
            raise ValueError("invalid presentation file")
        contents = file.read_bytes()
        if name.startswith("results-"):
            parts[int(name[8:])] = json.loads(contents)
        if name.startswith(("zh-", "en-", "stories-")):
            value = json.loads(contents)
            check_document(name, value)
            if name.endswith("-scorecard") and "record" in value:
                records[name[:2]] = value["record"]
            if name.endswith("-scorecard") and "assessment" in value:
                assessments[name[:2]] = value["assessment"]
            if "-report-" in name:
                row = {k: value.get(k) for k in ("id", "symbol", "created_at", "stance")}
                if (view := (value.get("analysis") or {}).get("outlook")) is not None:
                    study = (value.get("context") or {}).get("study") or {}
                    row.update(
                        prediction=relative.prediction(view), update=study.get("changes") == ["evidence"]
                    )
                history[name[:2]].append(row)
        key = digest(contents)
        saved = library / (key + ".json")
        if not saved.exists() or digest(saved.read_bytes()) != key:
            with tempfile.NamedTemporaryFile(dir=library, delete=False) as target:
                target.write(contents)
            os.replace(target.name, saved)
        manifest["files"][name] = key
    if records or parts or assessments:
        if set(records) != {"zh", "en"} or records["zh"] != records["en"]:
            raise ValueError("inconsistent research records")
        record = assembled(records["zh"], [parts[i] for i in sorted(parts)])
        if record["asof"] != index["asof"]:
            raise ValueError("record belongs to another edition")
        for reports in history.values():
            check_record(record, reports)
        if assessments:
            if set(assessments) != {"en", "zh"} or assessments["en"] != assessments["zh"]:
                raise ValueError("inconsistent research assessments")
            check_assessment(assessments["zh"], record["rows"])
    write(directory, "current", manifest)
    (directory / "review.json").unlink(missing_ok=True)
    # Unlisted records cannot be served. Let in-flight reads finish, then prune
    # only files created by this function. Never walk the source directory.
    kept = set(manifest["files"].values())
    for item in library.glob("*.json"):
        if DIGEST.fullmatch(item.stem) and item.stem not in kept and time.time() - item.stat().st_mtime > TTL:
            item.unlink()
    return manifest


def pending_review(directory: Path, current: dict, now: int) -> int | None:
    """A recent, edition-bound review notice is not a fresh research timestamp."""
    try:
        marker = read(directory, "review")
    except FileNotFoundError:
        return None
    if (
        isinstance(marker, dict)
        and set(marker) == {"at", "index"}
        and marker["index"] == current["files"]["index"]
        and type(marker["at"]) is int
        and now - TTL <= marker["at"] <= now + 30
        and marker["at"] >= current["asof"]
    ):
        return marker["at"]
    return None


def mark_review(directory: Path) -> bool:
    """Renew only the previously verified bilingual edition during content review.

    Called from a trusted offline process, never by the timer that reads quotes.
    A missing or withdrawn edition, broken document or expired market feed
    cannot be revived by a translation job. Never copy the rejected content.
    """
    if not (directory / "current.json").is_file():
        return False
    catalog = read(directory, "current")
    files = catalog.get("files", {})
    if not files:
        return False
    library = directory / "library"

    def verified(name: str):
        key = files[name]
        if not DIGEST.fullmatch(key):
            raise ValueError("invalid document name")
        path = library / (key + ".json")
        if path.is_symlink() or not 0 < path.stat().st_size <= MAX_BYTES:
            raise ValueError("invalid prior file")
        data = path.read_bytes()
        if digest(data) != key:
            raise ValueError("broken prior publication seal")
        return json.loads(data)

    index = verified("index")
    if "languages" not in index:
        return False
    if (
        expected(index) != set(files)
        or catalog["asof"] != index["asof"]
        or catalog["symbols"] != index["symbols"]
    ):
        raise ValueError("incomplete prior edition")
    for name in sorted(files.keys() - {"index"}):
        check_document(name, verified(name))
    now = int(time.time())
    pulse_data = read(directory, "pulse")
    if (
        not now - TTL <= pulse_data["asof"] <= now + 30
        or set(pulse_data["ticks"]) != {*index["symbols"], "SPY"}
        or catalog != read(directory, "current")
    ):
        return False
    write(directory, "review", {"at": now, "index": files["index"]})
    return True


def resolve(directory: Path, name: str, now: int) -> Path | None:
    if not DOCUMENT.fullmatch(name):
        return None
    current = read(directory, "current")
    if not now - TTL <= current["asof"] <= now + 30 and not pending_review(directory, current, now):
        return None
    latest = read(directory, "pulse")
    if not now - TTL <= latest["asof"] <= now + 30 or set(latest["ticks"]) != {*current["symbols"], "SPY"}:
        return None
    if fixed(name):
        key = current["files"].get(name)
        if key and DIGEST.fullmatch(key):
            return directory / "library" / (key + ".json")
        return None
    if name.startswith("chart-") and name.split("-")[1] not in current["symbols"]:
        return None
    return directory / (name + ".json")


def follow(source: Path, output: Path) -> None:
    """No network, models or database. Skip unchanged files, including in closed sessions."""
    seen: dict[str, int] = {}
    while True:
        try:
            stamp = (source / "pulse.json").stat().st_mtime_ns
            if stamp != seen.get("pulse"):
                value = pulse(source)
                write(output, "pulse", value)
                seen["pulse"] = stamp
            for symbol in SYMBOLS:
                for interval in CHART_INTERVALS:
                    for extended in (False, True) if interval in INTRADAY else (False,):
                        name = f"chart-{symbol}-{interval}" + ("-ext" if extended else "")
                        try:
                            stamp = (source / (name + ".json")).stat().st_mtime_ns
                            if seen.get(name) != stamp:
                                write(output, name, chart(source, symbol, interval, extended))
                                seen[name] = stamp
                        except (OSError, ValueError, KeyError, TypeError):
                            continue
        except (OSError, ValueError, TypeError, KeyError):
            # A withdrawn or damaged feed must not keep the previous set active.
            (output / "pulse.json").unlink(missing_ok=True)
            seen.pop("pulse", None)
        time.sleep(0.35)
