"""Source claims used as historical evidence. A shared topic alone never establishes identity."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

# Explicit, finite vocabulary. Unrecognised material stays visible and never filters a story.
ACTIONS = {
    "departed": r"\bresign(?:ed|s|ation)?\b|\bstepped down\b|辞职|辞任|卸任",
    "rescinded": r"\b(?:rescind|withdraw|revoke)(?:s|n|ed)?\b.{0,50}\bresignation\b|"
    r"\bwithdrew\b.{0,50}\bresignation\b|\bresignation (?:was )?(?:rescinded|withdrawn)\b|"
    r"撤回.{0,12}辞[职任]|撤销.{0,12}辞[职任]|辞[职任].{0,10}(?:撤销|撤回)",
    "returned": r"\breinstat(?:ed|ement)\b|\breturn(?:s|ed) as\b|复职|恢复职务|重新出任",
    "appointed": r"\bappoint(?:s|ed|ment)\b|任命|获委任",
    "compensation": r"\b(?:compensation|compensatory|remuneration|salary|bonus|pay package|"
    r"equity awards?|incentive awards?|unvested (?:equity|awards?))\b|薪酬|薪资|年薪|股权奖励",
    "filed": r"\b(?:filed (?:a |the )?(?:lawsuit|complaint)|sued)\b|提起诉讼|起诉",
    "settled": r"\b(?:settled|settlement)\b|达成和解",
    "dismissed": r"\bdismissed\b|驳回诉讼",
}
STAGES = {name: re.compile(pattern, re.I) for name, pattern in ACTIONS.items()}
RECALL = re.compile(
    r"\b(?:previously|earlier|previous|prior|last year|had resigned)\b|此前|先前|之前|曾经|回顾|去年", re.I
)
DENIED = re.compile(r"\b(?:denies|denied|not|never|false)\b|否认|并未|并无|未曾|没有|不实", re.I)
UNCERTAIN = re.compile(
    r"\b(?:may|could|rumou?r|reportedly|expected|if|would|plans? to|might|will)\b|"
    r"传闻|可能|拟|预计|计划|将于",
    re.I,
)
PERSON = re.compile(
    r"(?<![a-zA-Z])([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?\s+[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?)(?![a-zA-Z])"
)
NAME_NOISE = {
    "chief",
    "officer",
    "board",
    "securities",
    "company",
    "executive",
    "item",
    "current",
    "report",
    "press",
    "release",
    "agreement",
    "director",
    "president",
    "corporation",
    "financial",
    "proxy",
    "group",
    "reuters",
    "according",
    "form",
    "compensation",
    "committee",
    "resignation",
    "appointment",
    "departure",
}
DATE = re.compile(r"(?<!\d)(20\d{2})[-年/](\d{1,2})[-月/](\d{1,2})日?(?!\d)")
EN_DATE = re.compile(r"\b([A-Z][a-z]{2,8}) (\d{1,2}),? (20\d\d)\b")
CASE = re.compile(r"\b(?:\d+:)?\d{2,4}-[a-z]{1,4}-\d{3,8}\b", re.I)
ROLE = {
    "ceo": r"(?<![a-z])CEO(?![a-z])|chief executive officer|首席执行官",
    "cfo": r"(?<![a-z])CFO(?![a-z])|chief financial officer|首席财务官",
    "director": r"\bdirector\b|董事(?!会)",
}
CORRECTION = re.compile(r"^\s*[\[(]?\s*(?:correc(?:tion|ted|ts?)\b|clarification\b|更正|勘误|更正声明)", re.I)
RETRACTION = re.compile(
    r"^\s*[\[(]?\s*(?:retract(?:ion|ed)\b|withdrawn\b|kill(?: notice)?\b|撤稿|撤回报道)", re.I
)
WIRE = re.compile(
    r"(?:according to|reported by|via|originally (?:published|reported) by|据|援引|来源[：:])\s*"
    r"(Reuters|路透社?|Associated Press|美联社|Bloomberg|彭博社?)",
    re.I,
)
WIRES = {
    "reuters": "Reuters",
    "路透": "Reuters",
    "associated press": "Associated Press",
    "美联社": "Associated Press",
    "bloomberg": "Bloomberg",
    "彭博": "Bloomberg",
}


def is_502(article: dict) -> bool:
    title = article["title"]
    return (
        article["source"] == "sec"
        and "8-K" in title
        and (
            any(label in title for label in ("5.02", "董事或高管变动", "change of directors or officers"))
            or bool(_item_body(article.get("content") or ""))
        )
    )


def says_no_more(article: dict[str, Any], other: dict[str, Any]) -> bool:
    """Whether everything an article says is in this other one as well, under the same headline."""
    return article["title"] == other["title"] and all(
        not article.get(text) or article[text] == other.get(text) for text in ("summary", "content")
    )


def protected(article: dict[str, Any]) -> bool:
    """Do not let a retraction, a lifecycle change or mixed coverage inherit a headline's verdict."""
    text = " ".join(article.get(k) or "" for k in ("title", "summary", "content"))
    return (
        revision_kind(article["title"]) != "updated"
        or bool(RECALL.search(text) and any(pattern.search(text) for pattern in STAGES.values()))
        or bool(STAGES["rescinded"].search(text))
        or bool(re.search(r"10[- ]?Q(?![a-z])", text, re.I))
        or sum(bool(pattern.search(text)) for pattern in STAGES.values()) > 1
        or bool(DENIED.search(text) and any(pattern.search(text) for pattern in STAGES.values()))
    )


def origin(article: dict[str, Any]) -> str:
    text = " ".join((article.get(k) or "")[:3000] for k in ("title", "summary", "content"))[:3000]
    attributed = WIRE.search(text)
    publisher = attributed[1] if attributed else article.get("publisher") or ""
    return next((label for key, label in WIRES.items() if key in publisher.lower()), publisher.strip())


def revision_kind(title: str) -> str:
    if RETRACTION.search(title):
        return "withdrawn"
    if CORRECTION.search(title):
        return "corrected"
    return "updated"


def _occurred(text: str) -> str | None:
    # A publication date, a fiscal period and a day of reporting are not an event date.
    if re.search(
        r"\b(?:reported|published|filed on|disclosed|announced|period ended)\b|披露|报道|发布|宣布|截至",
        text,
        re.I,
    ):
        return None
    dates = list(DATE.finditer(text))
    english = list(EN_DATE.finditer(text))
    if len(dates) + len(english) != 1:
        return None
    try:
        if dates:
            return date(*map(int, dates[0].groups())).isoformat()
        month, day, year = english[0].groups()
        return datetime.strptime(f"{month[:3]} {day} {year}", "%b %d %Y").date().isoformat()
    except ValueError:
        return None


def fingerprint(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def digest(article: dict[str, Any]) -> str:
    return fingerprint(
        "\x00".join(article.get(key) or "" for key in ("title", "summary", "content", "published_at"))
    )


def publication_origin(article: dict[str, Any]) -> str:
    try:
        url = urlsplit(article.get("url") or "")
    except ValueError:
        return ""
    return f"{url.netloc.lower()}{url.path}".rstrip("/") if url.netloc and url.path.strip("/") else ""


def source_count(articles: list[dict[str, Any]]) -> int:
    """Upper bound on independent reporting. An attributed wire, shared URL or copied body counts once."""
    groups: list[set[str]] = []
    for article in articles:
        name = article.get("origin") or origin(article)
        if not name:
            continue
        group = {"publisher:" + name.casefold()}
        if link := publication_origin(article):
            group.add("url:" + link)
        if body := article.get("body_hash"):
            group.add("body:" + body)
        for other in groups.copy():
            if not group.isdisjoint(other):
                group.update(other)
                groups.remove(other)
        groups.append(group)
    return len(groups)


def _item_body(text: str) -> str:
    sections = re.split(r"\bItem\s+(\d\.\d\d)\b", text, flags=re.I)
    body = " ".join(sections[i + 1] for i in range(1, len(sections) - 1, 2) if sections[i] == "5.02")
    return re.sub(
        r"Departure of Directors.{0,250}?Compensatory Arrangements of Certain Officers\.?",
        "",
        body,
        flags=re.I | re.S,
    ).strip(" .:\n")


def sec_502(text: str) -> str:
    """Distinguish the operative item from its omnibus heading and recitals of earlier events."""
    body = _item_body(text)
    if not body:
        return "unknown"
    pay = bool(
        re.search(
            r"^\s*\(e\)|(?:approved|adopted|amended|entered into|awarded|granted)"
            r".{0,140}(?:compensation|bonus|salary|award|incentive|employment agreement)|"
            r"(?:salary|bonus)\s+(?:was|of|increased)",
            body,
            re.I | re.S,
        )
    )
    person = any(
        re.search(
            r"\b(?:resigned|appointed|reinstated|retired|stepped down|"
            r"was elected|will resign|will retire|was terminated)\b",
            sentence,
            re.I,
        )
        and not RECALL.search(sentence)
        and not DENIED.search(sentence)
        for sentence in re.split(r"(?<=[.;])\s+", body)
    )
    if pay and person:
        return "mixed"
    if pay:
        return "compensation"
    return "personnel" if person else "unknown"


def _identity(sentence: str) -> tuple[str, str]:
    names = {
        name.casefold()
        for name in PERSON.findall(sentence)
        if not NAME_NOISE.intersection(name.lower().split())
    }
    if match := re.search(
        r"(?:接受|首席执行官|CEO|宣布|^)([\u4e00-\u9fff]{2,4})(?:于|已|辞职|辞任|复职)", sentence
    ):
        names.add(match[1])
    roles = [key for key, pattern in ROLE.items() if re.search(pattern, sentence, re.I)]
    return next(iter(names)) if len(names) == 1 else "", roles[0] if len(roles) == 1 else ""


def claims(article: dict[str, Any]) -> list[tuple]:
    """One row per action. A statement can contain both a new fact and a historical recital."""
    rows = []
    filing = article["source"] == "sec"
    fields = [article["title"], article.get("summary") or "", article.get("content") or ""]
    if filing and "8-K" in article["title"]:
        # The generated metadata only says which broad item applies. It is never operative text.
        fields = [_item_body(fields[2])]
    elif filing and "10-Q" in article["title"]:
        fields = [article["title"]]
    seen = set()
    for field in fields:
        for sentence in re.split(
            r"(?<=[。！？;；])|(?<=，)(?=此前|先前|现已|本次|同时)|(?<=[.!?])\s+|[\r\n]+", field
        ):
            sentence = sentence.strip()
            if not sentence or sentence in seen:
                continue
            seen.add(sentence)
            stages = [stage for stage, pattern in STAGES.items() if pattern.search(sentence)]
            if "rescinded" in stages and "departed" in stages:
                stages.remove("departed")
            if re.search(r"10[- ]?Q(?![a-z])", sentence, re.I):
                if re.search(r"NT 10|delay|late fil|延期|延迟", sentence, re.I):
                    stages.append("delayed")
                elif re.search(r"\bfiled\b|\bsubmits?\b|提交|递交|^SEC 10-Q", sentence, re.I):
                    stages.append("submitted")
            if not stages:
                continue
            name, role = _identity(sentence)
            day = _occurred(sentence)
            for stage in stages:
                if stage in {"filed", "dismissed", "settled"}:
                    case = CASE.search(sentence)
                    topic = "case:" + case[0].lower() if case else ""
                elif stage in {"delayed", "submitted"}:
                    period = re.search(r"20\d\d[- ]?Q[1-4]|Q[1-4][- ]?20\d\d", sentence, re.I)
                    key = article.get("report_period") or (period[0].upper() if period else "")
                    topic = "10-Q:" + key if key else "10-Q"
                    day = None
                else:
                    topic = "pay" if stage == "compensation" else "office"
                rows.append(
                    (
                        topic,
                        name,
                        role,
                        stage,
                        sentence[:600],
                        day,
                        bool(UNCERTAIN.search(sentence)),
                        bool(RECALL.search(sentence)),
                        bool(DENIED.search(sentence)),
                    )
                )
                if len(rows) >= 40:
                    return rows
    return rows or [("", "", "", "report", article["title"][:600], None, True, False, False)]


def _compatible(row: dict, prior: dict) -> bool:
    if row["topic"] not in ("office", "pay"):
        return True
    if row["role"] and prior["role"] and row["role"] != prior["role"]:
        return False
    if row["person"] and prior["person"]:
        if row["person"].isascii() == prior["person"].isascii():
            return row["person"] == prior["person"]
    if row["role"] and prior["role"]:
        return row["role"] == prior["role"]
    # A unique earlier, unnamed role is a possible antecedent for an explicit historical reference.
    return bool(row["recall"] and row["person"] and prior["role"])


def _relation(row: dict, candidates: list[dict]) -> tuple[str, dict | None]:
    same = [old for old in candidates if old["stage"] == row["stage"]]
    if row["occurred_on"]:
        same = [old for old in same if old["occurred_on"] == row["occurred_on"]]
    prior = same[-1] if same else None
    if row["revision"] in ("withdrawn", "corrected"):
        return row["revision"], prior
    if row["revision"] == "updated" and row["stage"] == "report":
        return "updated", None
    if row["uncertain"] or row["multi_company"]:
        return "uncertain", prior
    if prior and prior["denied"] != row["denied"]:
        return "contradiction", prior
    if row["denied"]:
        return "uncertain", prior
    if prior and (
        row["occurred_on"]
        or row["recall"]
        or row["topic"].startswith("case:")
        or row["topic"].startswith("10-Q:")
    ):
        return "restatement", prior
    if row["recall"]:
        return "uncertain", None
    if candidates and row["stage"] != candidates[-1]["stage"]:
        if row["topic"] == "10-Q" and (row["stage"] != "submitted" or candidates[-1]["stage"] != "delayed"):
            return "uncertain", None
        return "development", candidates[-1]
    if row["revision"] == "updated" and row["source"] != "sec":
        return "updated", prior
    if prior and not row["occurred_on"]:
        return "uncertain", prior
    return "first_seen", None


def describe(rows: list[dict], selected: set[int], uses: dict[int, list[int]]) -> list[dict]:
    """Reconstruct what was knowable at the cutoff. Do not promote historical recitals to current facts."""
    topics: dict[str, list[dict]] = defaultdict(list)
    versions: dict[int, dict] = {}
    previous: dict[int, dict] = {}
    affected: dict[int, set[int]] = defaultdict(set)
    result = []
    for row in rows:
        news_id, version = row["news_id"], row["version_id"]
        if news_id in versions and versions[news_id]["version_id"] != version:
            previous[news_id] = versions[news_id]
            affected[news_id].update(uses.get(versions[news_id]["version_id"], []))
        versions[news_id] = row
        if version in selected:
            candidates = [
                old
                for old in topics[row["topic"]]
                if old["news_id"] != news_id
                and versions[old["news_id"]]["version_id"] == old["version_id"]
                and _compatible(row, old)
            ]
            # Never choose between multiple office holders merely because one report came later.
            weak = (
                row["topic"] in {"office", "pay"}
                and not row["role"]
                and any(old["person"] != row["person"] for old in candidates)
            )
            if weak and len({(item["role"], item["person"]) for item in candidates}) > 1:
                candidates = []
            relation, prior = _relation(row, candidates)
            changed = previous.get(news_id)
            prior = prior or changed
            latest = candidates[-1] if candidates and relation == "restatement" else row
            disclosed = None
            if relation == "restatement" and prior:
                disclosed = min(
                    old["published_at"]
                    for old in candidates
                    if old["stage"] == row["stage"] and old["occurred_on"] == prior["occurred_on"]
                )
            elif relation in ("first_seen", "development") and not row["recall"]:
                disclosed = row["published_at"]
            ids = {
                i
                for record in (row, prior, changed, latest)
                if record
                for i in uses.get(record["version_id"], [])
            }
            ids.update(affected[news_id])
            review = (
                relation in ("withdrawn", "corrected", "contradiction")
                or bool(affected[news_id])
                or bool(prior and relation == "development" and uses.get(prior["version_id"]))
            )
            result.append(
                row
                | {
                    "relation": relation,
                    "prior_news_id": prior["news_id"] if prior else None,
                    "prior_claim": prior["claim"] if prior else None,
                    "prior_url": prior["url"] if prior else None,
                    "identity_uncertain": weak and bool(candidates),
                    "latest_stage": latest["stage"],
                    "latest_news_id": latest["news_id"],
                    "later_claim": latest["claim"] if latest is not row and latest != prior else None,
                    "first_disclosed_at": disclosed,
                    "advisory_ids": sorted(ids),
                    "needs_review": review,
                }
            )
        if (
            row["topic"]
            and not any(row[key] for key in ("uncertain", "multi_company", "denied", "recall"))
            and row["revision"] != "withdrawn"
        ):
            topics[row["topic"]].append(row)
    return sorted(result, key=lambda r: (r["received_at"], r["version_id"]), reverse=True)


def material(facts: list[dict]) -> list[dict]:
    """Give the model the source and chronology, omitting index keys and redundant fields."""
    keys = (
        "news_id",
        "version_id",
        "claim",
        "stage",
        "occurred_on",
        "published_at",
        "received_at",
        "first_disclosed_at",
        "origin",
        "url",
        "relation",
        "prior_news_id",
        "prior_claim",
        "prior_url",
        "later_claim",
        "latest_stage",
        "identity_uncertain",
        "advisory_ids",
        "needs_review",
        "sec_item",
        "denied",
        "recall",
        "legacy",
    )
    return [
        {key: row[key] for key in keys if row[key]}
        for row in facts
        if row["stage"] != "report" or row["sec_item"] or row["revision"] != "initial"
    ]
