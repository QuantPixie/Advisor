"""Read-only, single-story replay of the four decision shortcuts.

The clock is local receipt of the scored version. Current watchlist tags and names and
the current importance rule are applied to the archive. Neither historical queue batches
nor the exact times of ordinary triage and gate verdicts can be recovered. A prior
decision is never a label. Apart from screening, a person judges the evidence blind.

Apart from screening, the finished batches of one model, use and policy version are one
pool. A later batch carries all of it, answers and known errors included, and asks only
about stories the pool has not seen.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from . import fact_history, newsroom, planner, reuse, sameness, wording
from .analytics.credibility import PROMO_FLAG, REHASH_FLAG, noise_reason
from .jev import Asked, Choice
from .settings import DEFAULTS
from .store import Store
from .util import iso, parse_iso

type Ask = Callable[[dict, dict], Awaitable[Asked | None]]
type Request = tuple[dict, dict]
POOLED = Store.CALIBRATION_SHARED


@dataclass(frozen=True)
class Case:
    key: str
    at: str
    title: str
    detail: str
    reference: bool | None
    calls: int
    tokens: int
    observation: bool = False
    use: str = ""
    requests: list[Request] = field(default_factory=list, repr=False)
    # Aligned with the numbered candidates in the match batches. No database IDs on the wire.
    coverage: list[list[dict]] = field(default_factory=list, repr=False)
    # The news event, whatever evidence is drawn for it later. Never part of the key.
    story: str = ""


@dataclass(frozen=True)
class Prediction:
    action: bool | None
    detail: str = ""
    reference: bool | None = None


class Pool:
    """What finished batches under one policy already asked, to carry whole into the next.

    The key binds a sample to its exact evidence, and a later summary or candidate changes it.
    The story does not, so one news event is counted once. Rows filed before stories were kept
    are known by their key, or else by the receipt and title of the version they scored, and
    are given their story when the same event is drawn again.
    """

    def __init__(self, rows: Iterable[dict] = (), sources: Iterable[dict] = ()) -> None:
        self.rows = [dict(row) for row in rows]
        # The batches that asked the model, each with its own window, for the reader to be told.
        self.sources = list(sources)
        self._keys = {row["key"]: row for row in self.rows}
        self._stories = {row["story"] for row in self.rows if row["story"]}
        self._unnamed = {(row["at"], row["title"]): row for row in self.rows if not row["story"]}

    def _row(self, case: Case) -> dict | None:
        return self._keys.get(case.key) or self._unnamed.get((case.at, case.title))

    def __contains__(self, case: Case) -> bool:
        return bool(case.story and case.story in self._stories) or self._row(case) is not None

    def claim(self, case: Case) -> bool:
        """Whether the pool has this event, naming the story of a row that had none."""
        if case not in self:
            return False
        row = self._row(case)
        if row is not None and not row["story"] and case.story and case.story not in self._stories:
            row["story"] = case.story
            self._stories.add(case.story)
            self._unnamed.pop((row["at"], row["title"]), None)
        return True


def pool(store: Store, model: str, use: str, version: str) -> Pool:
    rows = store.calibration_pool(model, use, version)
    asked = Counter(row["origin"] for row in rows)
    return Pool(rows, [run | {"cases": asked[run["id"]]} for run in store.calibration_windows(asked)])


def _encoded(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _report(row: dict) -> str:
    byline = " · ".join(filter(None, (row.get("publisher"), row.get("published_at"))))
    return "\n".join(filter(None, (byline, row["title"], row.get("summary"), row.get("content"))))


def _evidence(state: dict) -> str:
    evidence = state["prior_evidence"]
    lines = [_report(state["trigger_news"][0]), "", state["memo_at"], wording.say("备忘录中已核实的事实")]
    for entry in evidence["verified_findings"]:
        lines.append(" · ".join(filter(None, (entry["claim"], entry["source"], entry["url"]))))
    if evidence["unverified"]:
        lines.extend(["", wording.say("备忘录中未核实的事项"), *evidence["unverified"]])
    if evidence["prior_analyst_claims"]:
        lines.extend(["", wording.say("上次研判的说法（仅作背景）"), *evidence["prior_analyst_claims"]])
    return "\n".join(lines)


def _case(
    use: str,
    row: dict,
    symbol: str,
    detail: str,
    requests: list[Request],
    *,
    reference: bool | None = None,
    observation: bool = False,
    coverage: list[list[dict]] | None = None,
) -> Case:
    # Bind a replay to all evidence, including every possible second-stage comparison.
    # Estimate input at three UTF-8 bytes per token, charging for the longest possible match.
    coverage = coverage or []
    size = sum(len(_encoded(request)) for request in requests)
    if coverage:
        size += len(_encoded(sameness.relation_request(row, []))) + max(len(_encoded(g)) for g in coverage)
    key = hashlib.sha256(_encoded([use, symbol, requests, coverage, reference, observation])).hexdigest()
    return Case(
        key,
        row["at"],
        f"{symbol} · {row['title']}",
        detail,
        reference,
        len(requests) + bool(coverage),
        (size + 2) // 3,
        observation,
        use,
        requests,
        coverage,
    )


def _settled_before(store: Store, prior: dict, published_at: str) -> bool:
    """Only explicit closures before publication prove the gate had no event left to decide.

    The live plan can inherit a completed event, preserving its original settlement time.
    A due step or a branch we cannot reconstruct is insufficient historical evidence.
    """
    if prior["events"] == 0:
        return True
    if not prior["events"]:
        return False
    steps = store.calibration_settlements(prior["id"])
    if len({step["step_id"] for step in steps}) != prior["events"]:
        return False
    for step in steps:
        if not re.fullmatch(r"c[1-9][0-9]*", step["step_id"]) or step["status"] not in ("done", "skipped"):
            return False
        stamp = step["settled_at"]
        try:
            if not stamp or iso(parse_iso(stamp)) != stamp or stamp >= published_at:
                return False
        except (AttributeError, ValueError, OverflowError):
            return False
    return True


def _research(store: Store, row: dict, prior: dict, rules: dict) -> Request | None:
    memo = store.calibration_memo(prior["id"])
    if memo is None or not reuse.memo_clock(
        memo, parse_iso(row["at"]), max_hours=rules["reuse_hours"], max_chain=rules["reuse_chain"]
    ):
        return None
    state, questions = reuse.reuse_request(
        [row], memo, max_chars=rules["reuse_memo_chars"], max_news=rules["reuse_news"]
    )
    if state["prior_evidence_omitted"] or not state["prior_evidence"]["verified_findings"]:
        return None
    return state, questions


def _handled(store: Store, since: str, until: str) -> dict[str, list[dict]]:
    rows = store.calibration_handled(since, until)
    by_symbol = defaultdict(list)
    for row in rows:
        by_symbol[row["symbol"]].append(row)
    return by_symbol


def _comparison(store: Store, row: dict, symbol: str, handled: list[dict], prior: dict) -> Case | None:
    at = row["at"]
    since = iso(parse_iso(at) - sameness.LOOKBACK)
    roots = {}
    for old in handled:
        if old["published_at"] < since:
            break
        if old["handled"] >= at or old["cluster_id"] == row["cluster_id"]:
            continue
        if old["skipped_at"] and old["skipped_at"] < at:
            continue
        if (not old["reviewed_at"] or old["reviewed_at"] >= at) and old["published_at"] < prior["created_at"]:
            continue
        rank = (old["tier"], -old["body"], -old["summary_size"], old["published_at"], old["id"])
        cluster = old["cluster_id"]
        if cluster not in roots or rank < roots[cluster][0]:
            roots[cluster] = (rank, old)
    shortlist = sorted(
        (v[1] for v in roots.values()), key=lambda r: (r["published_at"], r["id"]), reverse=True
    )
    candidates, coverage = [], []
    for old in shortlist[: sameness.CANDIDATE_LIMIT]:
        members = store.calibration_cluster(old["cluster_id"], at, headline_only=True)
        earlier = next((m for m in members if m["id"] == old["id"]), None)
        if earlier is None:
            continue
        candidates.append(earlier)
        others = sorted((m for m in members if m != earlier), key=lambda m: (m["published_at"], m["id"]))
        state, _ = sameness.relation_request(row, [earlier, *reversed(others)])
        coverage.append(state["earlier_coverage"])
    batches = [(s, q) for s, q, _ in sameness.match_requests(row, candidates)]
    if not batches:
        return None
    return _case("same_story", row, symbol, _report(batches[0][0]["new_report"]), batches, coverage=coverage)


def build(
    store: Store, use: str, days: int, now: datetime, limit: int = 300, *, pool: Pool | None = None
) -> list[Case]:
    """Sample across the entire period by stable rank, one decision per distinct story.

    With a pool, the limit is how many samples to add to it: what it holds is passed over,
    and the same rank goes on from there.
    """
    if days not in (0, 7, 30, 90) or use not in ("screen", "same_story", "research", "expedite"):
        raise ValueError("window or use")
    limit = min(limit, 1000)
    if limit <= 0:
        return []
    since, until = iso(now - timedelta(days=days)) if days else "", iso(now)
    names = store.calibration_names()
    rules = DEFAULTS["analysis"] | DEFAULTS["tuning"] | store.calibration_rules()
    threshold = rules["deep_threshold"]
    fresh = timedelta(hours=rules["fresh_hours"])
    roots = store.calibration_roots(since, until, 0 if use == "screen" else threshold)
    older = iso(now - timedelta(days=days) - sameness.LOOKBACK) if days else ""
    handled = _handled(store, older, until) if use == "same_story" else {}
    selected, reserve, seen = [], [], set()
    # Enrich for important stories so that a dangerous miss has a chance to show.
    # For expedite, only use observation cases to fill unused places.
    target = round(limit * 0.6) if use == "screen" else limit
    for root in sorted(roots, key=lambda r: hashlib.sha256(r["uid"].encode()).digest()):
        at = root["at"]
        members = store.calibration_cluster(root["cluster_id"], at)
        row = next((m for m in members if m["id"] == root["id"]), None)
        if not row or row["importance"] is None or row["status"] in ("new", "archived"):
            continue
        if use == "screen":
            if noise_reason(row["title"]) or set(row["flags"]) - {PROMO_FLAG, REHASH_FLAG}:
                continue
            state, questions = newsroom.screen_request(row, members, names)
            if not questions:
                continue
            case = _case(
                use,
                row,
                ", ".join(state["companies"]),
                _report(state),
                [(state, questions)],
                reference=row["importance"] < threshold,
            )
        else:
            if row["status"] == "noise" or REHASH_FLAG in row["flags"] or row["importance"] < threshold:
                continue
            if parse_iso(at) - parse_iso(row["published_at"]) > fresh:
                continue
            lead = members[0] if use != "research" else row
            if use == "same_story" and (
                fact_history.protected(lead)
                or any(m["source"] == "sec" or (m["importance"] or 0) >= sameness.IMPORTANT for m in members)
            ):
                continue
            case = None
            for symbol in sorted(set(row["symbols"]) & names.keys()):
                prior = store.calibration_prior(symbol, at)
                if prior is None:
                    continue
                if use == "research":
                    if request := _research(store, row, prior, rules):
                        case = _case(use, row, symbol, _evidence(request[0]), [request])
                elif use == "same_story":
                    case = _comparison(store, lead, symbol, handled.get(symbol, []), prior)
                elif prior["has_plan"] and prior["created_at"] < lead["published_at"] <= at:
                    request = planner.expedite_request(symbol, [lead], prior)
                    detail = (
                        wording.say("上次研判时间")
                        + " · "
                        + prior["created_at"]
                        + "\n\n"
                        + _report(request[0]["reports"][0])
                    )
                    settled = _settled_before(store, prior, lead["published_at"])
                    case = _case(use, lead, symbol, detail, [request], observation=not settled)
                if case is not None:
                    break
        if case is None or case.key in seen:
            continue
        case = replace(case, story=hashlib.sha256(_encoded([use, root["uid"]])).hexdigest())
        if pool is not None and pool.claim(case):
            continue
        seen.add(case.key)
        group = reserve if case.reference is True or case.observation else selected
        if len(group) < limit:
            group.append(case)
        if len(selected) >= target and len(reserve) >= limit - target:
            break
    take = min(len(selected), max(target, limit - len(reserve)))
    return sorted(selected[:take] + reserve[: limit - take], key=lambda c: (c.at, c.key))


async def predict(case: Case, ask: Ask, cut: dict) -> Prediction:
    """Use a fixed cutoff for every stage. No fallback call, write or live decision."""
    if case.use != "same_story":
        state, questions = case.requests[0]
        answer = await ask(state, questions)
        if answer is None:
            return Prediction(None)
        if case.use == "screen":
            action = newsroom.screen_verdict(answer.answers, state["companies"], cut)
        elif case.use == "research":
            action = reuse.reuse_verdict(answer.answers, cut)
        else:
            action = planner.expedite_verdict(answer.answers, cut)
        return Prediction(action)

    best = None
    for index, (state, questions) in enumerate(case.requests):
        answer = await ask(state, questions)
        if answer is None or not isinstance(answer.answers.get("match"), Choice):
            return Prediction(None)
        start = index * sameness.MATCH_BATCH
        ids = list(range(start, start + len(state["earlier_reports"])))
        hit = sameness.match_verdict(answer.answers, ids, cut)
        if hit and (not best or hit[0] > best[0]):
            best = hit
    if not best:
        return Prediction(False)
    _, chosen = best
    batch, number = divmod(chosen, sameness.MATCH_BATCH)
    earlier = case.requests[batch][0]["earlier_reports"][str(number + 1)]
    # These fields have already been shaped by relation_request. Do not truncate
    # an already shaped Chinese summary a second time through the raw-summary fallback.
    report = case.requests[0][0]["new_report"]
    state, questions = sameness.relation_request(report | {"summary_zh": report["summary"]}, [])
    state["earlier_coverage"] = case.coverage[chosen]
    answer = await ask(state, questions)
    if answer is None or not isinstance(answer.answers.get("relation"), Choice):
        return Prediction(None)
    detail = "\n\n".join(map(_report, [earlier, *state["earlier_coverage"][1:]]))
    return Prediction(sameness.relation_verdict(answer.answers, cut) == "restatement", detail)
