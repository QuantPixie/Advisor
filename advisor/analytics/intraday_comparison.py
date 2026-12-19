"""Compare pre-existing runs. Splitting a curve never makes an order or triggers a model call."""

from __future__ import annotations

import itertools
import json
import math
import statistics


def common_test(run: dict) -> dict:
    """Require the same observation tape, signal, fill model, risk and cost rules."""
    spec, info = run["spec"], run["context"]
    presentation = {"name", "steps", "weighted_tokens", "decisions", "astras", "reserve_usd"}
    return {
        "start": spec["start"],
        "end": spec["end"],
        "execution": spec["execution"],
        "fill_policy": info.get("fill_policy"),
        "constraints": {k: v for k, v in spec["strategy"].items() if k not in presentation},
        "market": info["source"],
        "tape": info.get("tape"),
        "version": info["policy"]["version"],
    }


def comparable(selected: dict, recent: list[dict]) -> list[dict]:
    if (
        "parallel" in selected["spec"]
        or selected["state"] != "complete"
        or not selected["context"].get("tape")
    ):
        return []
    spec = common_test(selected)
    seen = set()
    rows = []
    for run in [selected, *recent]:
        if "parallel" in run["spec"] or run["state"] != "complete" or common_test(run) != spec:
            continue
        s, info = run["spec"]["strategy"], run["context"]
        workflow = json.dumps([s["steps"], info["policy"]], sort_keys=True)
        if workflow in seen:
            continue
        seen.add(workflow)
        rows.append(
            {
                "id": run["id"],
                "name": s["name"],
                "steps": s["steps"],
                "metrics": info["metrics"],
                "tail": info["tail"],
                "trades": info["counts"].get("closed", 0),
                "usage": info["usage"],
                "model": info["policy"].get("decision"),
            }
        )
    return rows if len(rows) > 1 else []


def selection_risk(series: list[list[float]]) -> dict | None:
    """CSCV with ten contiguous blocks. Average tied winners within each of 252 splits.

    This is a rank statistic for a specific set of trials. It cannot account for discarded
    variants, human selection outside the lab or information learned before the time split.
    """
    if len(series) < 4 or len(series[0]) < 100 or len({len(s) for s in series}) != 1:
        return None
    n = len(series[0])
    paths = set(map(tuple, series))
    if len(paths) < 4 or any(sum(x != 0 for x in s) < 20 for s in paths):
        return None
    edges = [k * (n // 10) + min(n % 10, k) for k in range(11)]
    blocks = []
    for s in sorted(paths):
        spans = [s[a:b] for a, b in itertools.pairwise(edges)]
        blocks.append([(len(v), math.fsum(v), math.fsum(x * x for x in v)) for v in spans])

    def score(row: list, subset: tuple) -> float | None:
        size, total, raw = (math.fsum(v) for v in zip(*(row[i] for i in subset), strict=True))
        v = raw - total * total / size
        if v <= 0:
            return None
        return total / size * math.sqrt(252 * (size - 1) / v)

    folds = list(itertools.combinations(range(10), 5))
    results = [[score(row, fold) for row in blocks] for fold in folds]
    if any(v is None for split in results for v in split):
        return None
    risk = []
    losing = []
    held = []
    # Lexicographic order pairs each five-block selection with its complement in reverse.
    for fit, test in zip(results, reversed(results), strict=True):
        best = max(fit)
        out = [test[i] for i, x in enumerate(fit) if math.isclose(x, best, abs_tol=1e-12)]

        def low(v: float, test: list = test) -> bool:
            midrank = sum(x < v for x in test) + (1 + test.count(v)) / 2
            return midrank <= (len(test) + 1) / 2

        risk.append(statistics.mean(low(v) for v in out))
        losing.append(statistics.mean(v <= 0 for v in out))
        held.append(statistics.mean(out))
    return {
        "splits": len(folds),
        "paths": len(paths),
        "pbo": round(statistics.mean(risk), 4),
        "nonpositive": round(statistics.mean(losing), 4),
        "median_test": round(statistics.median(held), 4),
    }
