"""Who is talking, how many agree, and whether a headline smells like a setup.

Three rule-based jobs that run before any model sees an article: rank the publisher,
drop obvious noise, and cluster retellings of one event. ``manipulation_signals`` then
turns market structure and filing history into an explicit list of red and green flags.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .. import fact_history, wording
from ..util import clamp

TIER_LABELS = {1: "监管披露", 2: "权威媒体", 3: "财经媒体", 4: "来源不明"}
NEWSROOMS = (
    "reuters",
    "bloomberg",
    "wall street journal",
    "wsj",
    "financial times",
    "cnbc",
    "associated press",
    "ap news",
    "barron",
    "barrons.com",
    "new york times",
    "economist",
    "nikkei",
    "marketwatch",
    "the information",
    "axios",
    "washington post",
    "dow jones",
)
FINANCIAL_MEDIA = (
    "benzinga",
    "yahoo",
    "seeking alpha",
    "investor's business daily",
    "investors.com",
    "thestreet",
    "motley fool",
    "zacks",
    "tipranks",
    "investing.com",
    "marketbeat",
    "nasdaq",
    "morningstar",
    "business insider",
    "fortune",
    "forbes",
    "techcrunch",
    "the verge",
    "investopedia",
    "kiplinger",
    "24/7 wall",
    "insider monkey",
    "fiscal.ai",
    "quiver",
    "quiverquant.com",
    "gurufocus",
    "simply wall",
    "trefis",
    "tradingview",
    "stocktwits",
)
WIRES = (
    "pr newswire",
    "prnewswire",
    "globenewswire",
    "globe newswire",
    "business wire",
    "businesswire",
    "accesswire",
    "access newswire",
    "newsfile",
    "newsfilecorp.com",
)

NOISE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "律所征集广告",
        re.compile(
            r"class action|shareholder alert|investor alert|investors? (who|that) (lost|suffered)|"
            r"lead plaintiff|securities (fraud|litigation) (lawsuit|investigation)|law (firm|offices)|"
            r"deadline (alert|reminder)|"
            r"encourages? .*(investors|shareholders)|on behalf of .*(investors|shareholders)|"
            r"(lost|losses?) (money|in excess)",
            re.IGNORECASE,
        ),
    ),
    (
        "荐股软文",
        re.compile(
            r"^\d+ (\w+ ){0,3}(stocks?|reasons?|things)\b|stocks? to (buy|watch|sell|own)|"
            r"should you (buy|sell)|"
            r"better (buy|stock)|(too late|time) to buy|millionaire|if you('d| had) invested|"
            r"once-in-a-(generation|lifetime)|\b(top|best) \d* ?\w* ?stocks?\b|how to buy|"
            r"prediction:|(could|will) (make|turn) .* (rich|\$)",
            re.IGNORECASE,
        ),
    ),
    (
        "行业报告广告",
        re.compile(
            r"market (size|share)? ?(to reach|worth|report|forecast|outlook \d{4})|\bCAGR\b|"
            r"research and ?markets",
            re.IGNORECASE,
        ),
    ),
)

STOPWORDS = frozenset(
    "a an and are as at be by for from has have in into is it its new of on or says that the this to was "
    "will with stock stocks shares share inc corp company today why what how after amid over".split()
)
CLUSTER_SIMILARITY = 0.55
PROMO_FLAG = "推广话术"  # set by triage when the wording reads like a stock promotion
REHASH_FLAG = "旧闻重述"  # set by triage when a story only retells old news
JEV_UNRELATED = "Jev：没有关于所列公司的新事实"


def _registered(address: str) -> str:
    """The domain an address stands under. Whatever name its owner puts in front of that says nothing."""
    parts = address.split(".")
    national = len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "net", "org", "gov")
    return ".".join(parts[-3 if national else -2 :])


def _address(name: str) -> bool:
    """Any name in one piece with a dot in it is taken for a web address."""
    return "." in name and not re.search(r"\s", name)


def _one_of(name: str, outlets: tuple[str, ...]) -> bool:
    """Whether a publisher is one of these. Anybody can register an address with a known name in it, so
    an address has to be the outlet's own: the one listed, or its name and nothing else."""
    name = name.strip().rstrip(".")
    if not _address(name):
        return any(outlet in name for outlet in outlets)
    domain = _registered(name)
    return any(
        domain == (outlet if _address(outlet) else re.sub(r"\W", "", outlet) + ".com") for outlet in outlets
    )


def publisher_tier(source: str, publisher: str) -> tuple[int, bool]:
    """(credibility tier 1-4, whether the company itself is the author)."""
    name = publisher.lower()
    if source == "sec":
        return 1, True
    if source == "agency":  # a public authority's own release, found by the event monitors
        return 1, False
    if source in ("rtpr", "ir") or _one_of(name, WIRES):
        return 3, True
    if _one_of(name, NEWSROOMS):
        return 2, False
    if _one_of(name, FINANCIAL_MEDIA):
        return 3, False
    return 4, False


def noise_reason(title: str) -> str | None:
    """Name of the rule that marks a headline as noise, if any."""
    return next((label for label, pattern in NOISE_RULES if pattern.search(title)), None)


def flags_said(story: dict[str, Any]) -> dict[str, Any]:
    """A story as a page shows it. Its flags (a noise rule's name, ``PROMO_FLAG``, ``REHASH_FLAG``)
    are kept in Chinese with it and compared as they are; here they are said in the reader's
    language."""
    return story | {"flags": [wording.say(flag) for flag in story.get("flags") or []]}


def title_tokens(title: str) -> frozenset[str]:
    return frozenset(
        word for word in re.findall(r"[a-z0-9]+", title.lower()) if len(word) > 1 and word not in STOPWORDS
    )


def title_similarity(tokens: frozenset[str], other: frozenset[str]) -> float:
    """The same title-overlap test in the newsroom and dated replays."""
    if len(tokens) < 3:
        return 0.0
    shared = len(tokens & other)
    return shared / (len(tokens) + len(other) - shared)


# Normalise a few high-confidence paraphrases before measuring overlap. Do not erase
# negation, single digits, signs, units or the order of parties and amounts.
_REWORDINGS = (
    (re.compile(r"\brating on watch (negative|positive)\b"), r"rating on \1 watch"),
    (re.compile(r"\b(?:call(?:s|ed)? off|abandon(?:s|ed)?|scrap(?:s|ped)?)\b"), "abandon"),
    (re.compile(r"\b(?:raise[sd]?|lift(?:s|ed)?|boost(?:s|ed)?)\b"), "raise"),
    (re.compile(r"\b(?:cut[s]?|lower(?:s|ed)?|reduce[sd]?)\b"), "lower"),
    (re.compile(r"\bre-elect"), "reelect"),
    (re.compile(r"\b(?:end(?:s|ed)?|terminate[sd]?) (?=merger talks\b)"), "abandon"),
)
_INCIDENTAL = frozenset("the a an its is are has have inc corp says said reports".split())


def _wording(title: str) -> str:
    title = title.casefold().replace("−", "-")
    for pattern, replacement in _REWORDINGS:
        title = pattern.sub(replacement, title)
    return title


def _claim(text: str) -> list[str]:
    return [
        word
        for word in re.findall(r"[+-]?\d+(?:[.,/]\d+)*|[^\W\d_]+|[%$€£¥]", text)
        if word not in _INCIDENTAL
    ]


def _same_claim(title: str, other: str, ticker: str) -> bool:
    # A generic SEC form label may include an issuer ticker in the press version.
    if other.startswith("sec 8-k") and not title.startswith("sec 8-k"):
        label = _claim(other.removeprefix("sec 8-k"))
        words = [w for w in _claim(title) if w not in ("sec", "filing")]
        return words == label or words == [ticker, *label]
    return _claim(title) == _claim(other)


def find_cluster(
    title: str,
    candidates: list[dict[str, Any]],
    threshold: float = CLUSTER_SIMILARITY,
    *,
    compatible: Callable[[dict], bool] | None = None,
) -> int | None:
    """Cluster id of an earlier article that tells the same story, if one exists."""
    prefix = re.match(r"[A-Z]{1,5}\b", title)
    ticker = prefix[0].casefold() if prefix else ""
    title = _wording(title)
    tokens = title_tokens(title)
    if len(tokens) < 3:
        return None
    best_id, best_score = None, threshold
    for candidate in candidates:
        other = _wording(candidate["title"])
        score = title_similarity(tokens, title_tokens(other))
        if (
            score >= best_score
            and _same_claim(title, other, ticker)
            and (compatible is None or compatible(candidate))
        ):
            best_id, best_score = candidate["cluster_id"] or candidate["id"], score
    return best_id


def manipulation_signals(
    *,
    articles: list[dict[str, Any]],
    market: dict[str, Any] | None,
    market_cap: float | None,
    run_up: dict[str, Any] | None,
    filings: dict[str, Any] | None,
    has_filing_nearby: bool,
    unexplained_move: bool = False,
) -> dict[str, Any]:
    """Rule-based estimate (0-100) of how likely the story is being used to move the price."""
    red: list[dict[str, Any]] = []
    green: list[dict[str, Any]] = []

    def flag(points: int, label: str) -> None:
        (red if points > 0 else green).append({"label": label, "points": points})

    tiers = [article["tier"] for article in articles]
    publishers = {article["publisher"].lower() for article in articles if article["publisher"]}
    origins = fact_history.source_count(articles)
    first_party = [publisher_tier(article["source"], article["publisher"])[1] for article in articles]
    filing_backed = has_filing_nearby or any(a["tier"] == 1 and a["source"] != "agency" for a in articles)
    if articles:
        best_tier = min(tiers)
        if 2 in tiers:
            flag(-12, wording.say("有权威媒体报道"))
        elif best_tier == 4:
            flag(18, wording.say("只有来源不明或非主流渠道在报道"))
        elif best_tier == 3 and all(first_party):
            flag(12, wording.say("只有公司自己发布的通稿，没有独立媒体跟进"))
        elif best_tier == 3:
            flag(6, wording.say("仅财经自媒体报道，尚无权威媒体跟进"))
        if origins >= 3:
            flag(-8, wording.say("按可识别的转载关系合并后有 {count} 个来源", count=origins))
        elif origins <= 1 and best_tier >= 3:
            flag(10, wording.say("单一来源，未经交叉印证"))
        if any(PROMO_FLAG in (article.get("flags") or []) for article in articles):
            flag(15, wording.say("措辞带有明显推广色彩"))
    if unexplained_move:
        flag(15, wording.say("股价异动但找不到对应的公开消息"))
    if filing_backed:
        flag(-18, wording.say("有 SEC 披露文件印证"))

    if run_up:
        sigmas, volume_ratio = run_up.get("sigmas"), run_up.get("volume_ratio")
        if sigmas is not None and abs(sigmas) >= 2:
            moved = {"sessions": run_up["sessions"], "change": f"{run_up['return_pct']:+.1f}"}
            flag(12, wording.say("消息发布前 {sessions} 个交易日股价已异动 {change}%", **moved))
        if volume_ratio is not None and volume_ratio >= 2.5:
            flag(8, wording.say("消息发布前成交量放大至平时的 {ratio} 倍", ratio=f"{volume_ratio:.1f}"))

    price = (market or {}).get("price")
    dollar_volume = ((market or {}).get("liquidity") or {}).get("dollar_volume_20d")
    if market_cap is not None:
        if market_cap < 3e8:
            flag(15, wording.say("微盘股，少量资金即可影响股价"))
        elif market_cap < 2e9:
            flag(6, wording.say("小盘股，股价更容易被消息带动"))
        elif market_cap >= 5e10:
            flag(-10, wording.say("超大盘股，单条消息难以操纵"))
        elif market_cap >= 1e10:
            flag(-5, wording.say("大盘股，流动性充足"))
    if price is not None and price < 5:
        flag(8, wording.say("低价股"))
    if dollar_volume is not None and dollar_volume < 5e6:
        flag(8, wording.say("日均成交额很低"))

    if filings:
        if filings.get("offering_filings_90d"):
            flag(10, wording.say("近 90 天有融资或增发申报，公司有动机抬高股价"))
        if (filings.get("insider_sale_notices_90d") or 0) >= 3:
            flag(5, wording.say("近期内部人密集申报拟减持"))
        if filings.get("late_filings_90d"):
            flag(8, wording.say("近期延迟提交定期报告"))

    score = int(clamp(25 + sum(item["points"] for item in red + green), 0, 100))
    return {
        "score": score,
        "level": risk_level(score),
        "red_flags": red,
        "green_flags": green,
        "publishers": len(publishers),
        "origin_groups": origins,
        "best_tier": min(tiers) if tiers else None,
        "filing_backed": filing_backed,
    }


def risk_level(score: int) -> str:
    return "低" if score < 30 else "中" if score < 55 else "较高" if score < 75 else "高"
