"""How well a fund holds, and what a fund is: read from what it files, never taken from its name.

A company is scored on whether its business can carry a mistaken entry back
(``fundamentals.holdability``). A fund has no business. What carries it back is what it holds, and
what can keep it from coming back is how it is built: a product that resets a multiple every day
does not return to its price when what it tracks does. So a fund is scored on four things - what it
holds, how it is built, how large it is, how it has swung - with the two a company shares weighing
what they weigh for a company, and its build sets the best grade it can have whatever the rest adds
up to. A grade must never rest on a fact nobody could read: what is not known caps the grade instead
of earning half marks into a good one.

The facts are the SEC's and the market source's, read by rule:

- ``portfolio`` reads a registered fund's latest portfolio report (Form N-PORT): net assets, what is
  held and how concentrated, what its derivatives carry, the options it has written, what it owes.
- ``trust`` reads what a commodity or crypto trust reports the way a company does (it files no
  portfolio report): whether it holds the thing itself or contracts on it.
- ``holdability`` scores either with the price history, and says what a recovery would rest on.
"""

from __future__ import annotations

import io
import re
from datetime import date
from typing import Any
from xml.etree import ElementTree

from .. import wording
from ..util import clamp, finite, usd_said
from .fundamentals import GRADES

ASSET, BUILD, SIZE, SWINGS = "持有的资产", "产品结构", "规模与流动性", "波动与回撤"
WEIGHTS = {ASSET: 30, BUILD: 30, SIZE: 20, SWINGS: 20}
ORDER = "ABCDE"
# The most a fund capped at a grade may score, so that the score never says more than the grade.
CEILING = {"B": 79, "C": 64, "D": 49, "E": 34}

# N-PORT asset categories. Equity and debt are held; the derivatives that carry a fund's exposure
# are those on equities, commodities and "other". Rate and currency contracts hedge a bond fund or a
# foreign one and say nothing of leverage, so they are left out.
EQUITY = frozenset({"EC", "EP"})
DEBT = frozenset({"DBT", "STIV", "ABS-MBS", "ABS-CBDO", "ABS-O", "ABS-APCP", "LON"})
# Debt that is paid back at its date. A mortgage pool is paid down long before the date it states.
BULLET = frozenset({"DBT", "STIV", "LON"})
CARRYING = frozenset({"DE", "DCO", "DO"})
GOVERNMENT = frozenset({"UST", "USGA", "USGSE"})
# The SEC's industry codes a commodity or crypto trust files under (most under the first). The code
# only says where to look: ``trust`` decides, from what the registrant reports.
TRUST_SICS = frozenset({"6221", "6199"})

CARRIED = 0.25  # derivatives' notional from this share of net assets: they are the exposure, not a hedge
GEARED = 1.5  # exposure from this multiple of net assets is leverage
SHORT = -0.5  # net exposure from here down is a bet against
WRITTEN_PCT = 0.5  # options written, by value, from this share of net assets: an income strategy
NOTES_PCT = 5.0  # structured notes from this share: the same, bought ready-made
BORROWED_PCT = 5.0
LONG_DATED_YEARS = 10.0
SMALL, MIDDLING, LARGE = 5e7, 2.5e8, 1e9  # net assets: under the first a fund is often wound up
THIN_DOLLARS = 1e6  # a day's trading under this is thin
YOUNG_SESSIONS = 200  # listed for less than this has not been through a fall
DEEP, RUINOUS = -60.0, -85.0  # a fall that takes +150% to make good, and one that takes sevenfold
STALE_DAYS = 200  # a quarterly report is public sixty days after its quarter: older than this is behind
RECENT_DAYS = 400  # a trust's facts this close to its newest are the trust as it is

# A build's name is corroboration, and only for a fund whose report already shows derivatives
# carrying it: "Short-Term" and "Ultra Short Bond" never get this far.
AGAINST = re.compile(r"\b(?:inverse|bear|ultrashort|short)\b(?![ -](?:term|duration|maturity))", re.I)
MULTIPLE = re.compile(r"\b(?:1\.[1-9]\d*|[2-9](?:\.\d+)?)x\b|\bultra(?:pro)?\b|\bleveraged\b|\bbull\b", re.I)

# A trust's company facts that only a pool trading contracts reports. (Not the number of
# "contracts" it owns: a trust that holds coins reports how many under that name.)
CONTRACT_TAGS = (
    "UnrealizedGainLossOnDerivatives",
    "UnrealizedGainLossOnDerivativesAndCommodityContracts",
    "UnrealizedGainLossOnCommodityContracts",
    "GainLossOnSaleOfCommodityContracts",
    "GainLossOnDerivativeInstrumentsNetPretax",
    "DerivativeGainLossOnDerivativeNet",
    "MarginDepositAssets",
    "GoodFaithAndMarginDepositsWithBrokerDealers",
)
NET_ASSET_TAGS = ("AssetsNet", "FairValueNetAssetLiability", "PartnersCapital", "StockholdersEquity")
# What a business reports and a trust has none of: staff, premises, goodwill. A broker in contracts
# files under a trust's industry code and trades them too; it is a company all the same.
BUSINESS_TAGS = (
    "LaborAndRelatedExpense",
    "SalariesAndWages",
    "ShareBasedCompensation",
    "PropertyPlantAndEquipmentNet",
    "OperatingLeaseLiability",
    "Goodwill",
)
EXPENSE_TAGS = (
    "InvestmentCompanyExpenseRatioAfterIncentiveAllocation",
    "InvestmentCompanyExpenseRatioIncludingIncentiveFee",
    "InvestmentCompanyExpenseRatioIncludingVoluntaryFeeWaiver",
    "InvestmentCompanyExpenseRatioBeforeIncentiveAllocation",
)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _holding(element: ElementTree.Element) -> dict[str, Any]:
    fields = {_local(child.tag): child for child in element}

    def said(name: str, conditional: str, attribute: str) -> str:
        if (node := fields.get(name)) is not None and node.text:
            return node.text.strip()
        return (fields[conditional].get(attribute) or "") if conditional in fields else ""

    row: dict[str, Any] = {
        "pct": finite(getattr(fields.get("pctVal"), "text", None)) or 0.0,
        "category": said("assetCat", "assetConditional", "assetCat"),
        "issuer": said("issuerCat", "issuerConditional", "issuerCat"),
        "derivative": "",
        "notional": 0.0,
        "written": False,
        "matures": None,
    }
    if (debt := fields.get("debtSec")) is not None:
        row["matures"] = next((child.text for child in debt if _local(child.tag) == "maturityDt"), None)
    info = fields.get("derivativeInfo")
    contract = next(iter(info), None) if info is not None else None
    if contract is not None:
        terms = {_local(child.tag): (child.text or "").strip() for child in contract}
        row["derivative"] = _local(contract.tag)
        row["written"] = terms.get("writtenOrPur") == "Written"
        notional = finite(terms.get("notionalAmt")) or 0.0
        # Filers sign a short differently: in the notional, in the balance, or as the payoff.
        against = (
            notional < 0
            or (finite(getattr(fields.get("balance"), "text", None)) or 0.0) < 0
            or terms.get("payOffProf") == "Short"
        )
        row["notional"] = -abs(notional) if against else abs(notional)
    return row


def portfolio(document: bytes) -> dict[str, Any] | None:
    """What a fund's portfolio report (the primary document of a Form N-PORT) says of it, as figures a
    rule can go by. None for a document that is no such report or names no net assets.

    Shares are percent of net assets as the fund reported them; the derivatives' figures are multiples
    of net assets, signed (a short is negative)."""
    general: dict[str, str] = {}
    totals: dict[str, float | None] = {}
    rows: list[dict[str, Any]] = []
    try:
        for _, element in ElementTree.iterparse(io.BytesIO(document), events=("end",)):
            name = _local(element.tag)
            if name == "genInfo":
                general = {_local(child.tag): (child.text or "").strip() for child in element}
            elif name == "fundInfo":
                totals = {_local(child.tag): finite(child.text) for child in element}
            elif name == "invstOrSec":
                rows.append(_holding(element))
                element.clear()
    except ElementTree.ParseError:
        return None
    net_assets, as_of = totals.get("netAssets"), general.get("repPdDate") or None
    # A unit investment trust (the oldest index ETFs) is no series of anything: it files under its own name.
    name = next(
        (said for key in ("seriesName", "regName") if (said := general.get(key)) and said.upper() != "N/A"),
        "",
    )
    if not net_assets or net_assets <= 0 or not name:
        return None

    held = [row for row in rows if not row["derivative"]]
    equities = sorted((row["pct"] for row in held if row["category"] in EQUITY), reverse=True)
    debts = [row for row in held if row["category"] in DEBT]
    carrying = [row for row in rows if row["derivative"] and row["category"] in CARRYING]
    options = [row for row in rows if row["derivative"] == "optionSwaptionWarrantDeriv"]
    debt_pct = sum(row["pct"] for row in debts)
    dated = []
    for row in debts:
        if row["category"] not in BULLET:
            continue
        try:
            dated.append((row["pct"], (date.fromisoformat(row["matures"]) - date.fromisoformat(as_of)).days))
        except (TypeError, ValueError):
            continue
    weight = sum(pct for pct, _ in dated)
    borrowed = sum(totals.get(key) or 0.0 for key in ("amtPayOneYrBanksBorr", "amtPayAftOneYrBanksBorr"))
    return {
        "series": general.get("seriesId") or "",
        "name": name,
        "as_of": as_of,
        "net_assets": round(net_assets),
        "holdings": len(held),
        "equity_pct": round(sum(equities), 1),
        "equity_count": len(equities),
        "top10_pct": round(sum(equities[:10]), 1),
        "largest_pct": round(equities[0], 1) if equities else 0.0,
        "debt_pct": round(debt_pct, 1),
        "debt_count": len(debts),
        "government_pct": round(sum(row["pct"] for row in debts if row["issuer"] in GOVERNMENT), 1),
        # Only where most of the debt carries a date: an average over a corner of it says nothing.
        "maturity_years": round(sum(pct * max(days, 0) for pct, days in dated) / weight / 365.25, 1)
        if weight > 0 and weight >= debt_pct / 2
        else None,
        "funds_pct": round(sum(row["pct"] for row in held if row["issuer"] == "RF"), 1),
        "notes_pct": round(sum(row["pct"] for row in held if row["category"] == "SN"), 1),
        "derivative_net": round(sum(row["notional"] for row in carrying) / net_assets, 2),
        "derivative_gross": round(sum(abs(row["notional"]) for row in carrying) / net_assets, 2),
        "options_pct": round(sum(abs(row["pct"]) for row in options), 1),
        "written_pct": round(sum(abs(row["pct"]) for row in options if row["written"]), 1),
        "borrowed_pct": round(borrowed / net_assets * 100, 1),
    }


def trust(facts: dict[str, Any], *, shared: bool = False) -> dict[str, Any] | None:
    """What a commodity or crypto trust is, from the company facts it reports: ``holds`` is
    ``crypto`` or ``commodity`` (the thing itself), ``asset`` (one thing held directly, which the
    facts do not name), ``contracts`` (futures on it) or ``unknown``. None where the facts show
    neither an investment that is the whole of the net assets nor contracts: that is no trust of
    this kind, whatever industry code it files under.

    ``shared`` is a registrant with several products under one set of accounts: its facts are all of
    them together, and say nothing of one."""
    reported = ((facts or {}).get("facts") or {}).get("us-gaap") or {}
    latest: dict[str, tuple[str, float]] = {}
    for tag, entry in reported.items():
        points = [
            (item["end"], value)
            for items in (entry.get("units") or {}).values()
            for item in items
            if item.get("end") and (value := finite(item.get("val"))) is not None
        ]
        if points:
            latest[tag] = max(points)
    if not latest:
        return None
    # The day its net assets were last counted is the day the rest is read by: a fact much older than
    # that is the trust as it was.
    worth = [
        (latest[tag][0], -order, latest[tag][1]) for order, tag in enumerate(NET_ASSET_TAGS) if tag in latest
    ]
    newest, _, net_assets = (
        max(worth) if worth and not shared else (max(day for day, _ in latest.values()), 0, None)
    )
    current = {
        tag: value
        for tag, (day, value) in latest.items()
        if abs((date.fromisoformat(newest) - date.fromisoformat(day)).days) <= RECENT_DAYS
    }
    invested = current.get("InvestmentOwnedPercentOfNetAssets")
    if invested is None and net_assets and (owned := current.get("InvestmentOwnedAtFairValue")) is not None:
        invested = owned / net_assets
    contracts = any(tag in current for tag in CONTRACT_TAGS)
    whole = invested is not None and invested >= 0.95
    if not (whole or contracts or shared) or any(tag in current for tag in BUSINESS_TAGS):
        return None
    holds = (
        "unknown"
        if shared
        else "contracts"
        if contracts
        else "crypto"
        if "CryptoAssetFairValue" in current
        else "commodity"
        if any(tag.startswith("InvestmentInPhysicalCommodities") for tag in current)
        else "asset"
    )
    expenses = next((current[tag] for tag in EXPENSE_TAGS if tag in current), None)
    return {
        "holds": holds,
        "as_of": newest,
        "net_assets": None if shared else net_assets,
        "expense_ratio_pct": round(expenses * 100, 2) if expenses is not None and not shared else None,
    }


def _priced(market: dict[str, Any] | None) -> str | None:
    """What a year of prices alone says of a build. A theme fund moves two and three times the market
    in a sell-off, so a multiple counts only where the fund is the market's shadow as well."""
    relative = (market or {}).get("relative") or {}
    beta, together = relative.get("beta_1y"), relative.get("correlation_1y")
    if beta is None or together is None:
        return None
    if together <= -0.9:
        return "inverse"
    return "leveraged" if together >= 0.97 and beta >= 1.7 else None


def build(report: dict[str, Any], market: dict[str, Any] | None = None) -> str:
    """How a registered fund is built, from its portfolio report: ``plain`` (it holds what it tracks),
    ``overlay`` (and sells options on it), ``options`` (its exposure is made of options),
    ``contracts`` (of futures or swaps, once over), ``leveraged``, ``inverse`` or ``borrowed``.

    The report's own figures decide a multiple or a short where they show one. Where derivatives
    carry the fund and the figures do not say how far (filers report a swap's notional in ways that
    do not add up), its registered name or a year of prices may: never either without the report."""
    if report["derivative_gross"] >= CARRIED:
        exposure = report["equity_pct"] / 100 + report["derivative_net"]
        name, priced = report.get("name") or "", _priced(market)
        if report["derivative_net"] <= SHORT or AGAINST.search(name) or priced == "inverse":
            return "inverse"
        if exposure >= GEARED or MULTIPLE.search(name) or priced == "leveraged":
            return "leveraged"
        return "contracts"
    if report["written_pct"] >= WRITTEN_PCT or report["notes_pct"] >= NOTES_PCT or report["options_pct"] >= 2:
        return "overlay" if report["equity_pct"] >= 50 else "options"
    return "borrowed" if report["borrowed_pct"] >= BORROWED_PCT else "plain"


def _asset(report: dict[str, Any] | None, held: dict[str, Any] | None, built: str) -> tuple[Any, ...]:
    """The first factor: (score or None, what it was scored on, what a recovery rests on, the best
    grade and why, or None)."""
    if held is not None:
        if held["holds"] == "unknown":
            return (
                None,
                wording.say("发行人把多只产品合并申报，规则读不出这一只持有什么"),
                wording.say("回本靠什么，规则从申报里读不出来"),
                ("C", wording.say("产品结构读不出来，评级最高到 C")),
            )
        if held["holds"] == "contracts":
            return (
                10,
                wording.say("持有的是商品期货合约，不是商品本身"),
                wording.say("回本靠商品涨价，还要先补上合约换月的成本"),
                ("C", wording.say("靠商品期货合约取得敞口，评级最高到 C")),
            )
        thing = {"crypto": wording.say("加密资产"), "commodity": wording.say("实物商品")}.get(
            held["holds"], wording.say("资产")
        )
        return (
            12,
            wording.say("只持有一种{thing}，没有利息、分红或盈利", thing=thing),
            wording.say("没有现金流，回本只看以后有人愿意出更高的价"),
            ("C", wording.say("只持有一种没有现金流的资产，评级最高到 C")),
        )
    if report is None:
        return None, "", wording.say("回本靠什么，要读到持仓报告才能说"), None
    if built in ("leveraged", "inverse"):
        return (
            6,
            wording.say("敞口来自互换和期货，持仓表上主要是现金和抵押品"),
            wording.say("每天重置倍数：标的回到原价，它也可能回不来"),
            None,
        )
    if built in ("contracts", "options"):
        return (
            12,
            wording.say("敞口来自衍生品或期权，持仓表上主要是现金和抵押品"),
            wording.say("回本靠标的上涨，还要先补上合约换月或期权的成本"),
            None,
        )
    count, top, largest = report["equity_count"], report["top10_pct"], report["largest_pct"]
    if report["equity_pct"] >= 60:
        figures = {"count": count, "top": f"{top:.0f}"}
        if largest >= 50:
            return (
                4,
                wording.say("最大一只持仓占 {largest}%", largest=f"{largest:.0f}"),
                wording.say("回本几乎只看一家公司"),
                ("C", wording.say("几乎只押一家公司，评级最高到 C")),
            )
        if count >= 200 and top <= 45:
            return (
                30,
                wording.say("持有 {count} 只股票，前十大占 {top}%：分散的一篮子", **figures),
                wording.say("回本靠成分公司的盈利，指数会自己换掉掉队的公司"),
                None,
            )
        if count >= 80 and top <= 65:
            return (
                24,
                wording.say("持有 {count} 只股票，前十大占 {top}%：较分散", **figures),
                wording.say("回本靠成分公司的盈利；持仓偏向少数大公司，它们不回来，基金也难回来"),
                None,
            )
        if count >= 20:
            return (
                18,
                wording.say("持有 {count} 只股票，前十大占 {top}%：集中在少数公司或一个行业", **figures),
                wording.say("回本要看这少数公司或这一个行业，等它们回来可能要很多年"),
                # However calm its prices have been: one industry can stay down for a decade.
                ("B", wording.say("持仓集中在少数公司或一个行业，评级最高到 B")),
            )
        return (
            10,
            wording.say("只持有 {count} 只股票，前十大占 {top}%：高度集中", **figures),
            wording.say("回本只看这几家公司"),
            ("B", wording.say("持仓集中在少数公司或一个行业，评级最高到 B")),
        )
    if report["debt_pct"] >= 60:
        years, share = report["maturity_years"], report["government_pct"] / report["debt_pct"]
        public = share >= 0.5
        issuer = (
            wording.say("美国国债和机构债")
            if share >= 0.8
            else wording.say("国债、机构债和公司债")
            if public
            else wording.say("公司债等信用债")
        )
        if years is None:
            return (
                24 if public else 20,
                wording.say("持有 {count} 只债券，以{issuer}为主", count=report["debt_count"], issuer=issuer),
                wording.say("回本靠利息和到期还本"),
                None,
            )
        figures = {"issuer": issuer, "years": f"{years:.1f}"}
        if years > LONG_DATED_YEARS:
            return (
                20 if public else 16,
                wording.say("以{issuer}为主，平均剩余期限约 {years} 年：利率上行时跌幅接近股票", **figures),
                wording.say("回本靠利息慢慢补；基金不到期，利率不降，价格可以很多年不回来"),
                ("B", wording.say("长期限债券基金没有到期日把本金带回来，评级最高到 B")),
            )
        if years <= 1 and public:
            return (
                30,
                wording.say("以{issuer}为主，平均剩余期限约 {years} 年：接近现金", **figures),
                wording.say("几乎不跌，收益来自短期利息"),
                None,
            )
        return (
            28 if public else 24 if report["debt_count"] >= 100 else 18,
            wording.say("以{issuer}为主，平均剩余期限约 {years} 年", **figures),
            wording.say("回本靠利息和到期还本；利率不降，价格可以几年不回来"),
            None,
        )
    if report["funds_pct"] >= 50:
        return (
            20,
            wording.say("持有的主要是其他基金，分散度要看那些基金"),
            wording.say("回本靠它持有的那些基金"),
            None,
        )
    spread = report["holdings"]
    return (
        24 if spread >= 200 else 18 if spread >= 50 else 10,
        wording.say("股票、债券和其他资产混合，共 {count} 项持仓", count=spread),
        wording.say("回本靠它持有的各类资产"),
        None,
    )


def _built(report: dict[str, Any] | None, held: dict[str, Any] | None, built: str) -> tuple[Any, ...]:
    """The second factor: (score or None, what it was scored on, the best grade and why or None,
    a warning or None)."""
    daily = wording.say("每日重置的杠杆或反向产品：标的回到原价，它也可能回不来，不适合拿着等")
    table: dict[str, tuple[Any, ...]] = {
        "plain": (30, wording.say("直接持有资产，不加杠杆，不用衍生品取得敞口"), None, None),
        "direct": (30, wording.say("信托直接持有资产本身，不加杠杆"), None, None),
        "overlay": (
            20,
            wording.say("持有股票并卖出期权换收入：上涨被封顶，下跌照跌"),
            ("B", wording.say("卖出期权的收益策略上涨被封顶，评级最高到 B")),
            None,
        ),
        "options": (
            10,
            wording.say("用期权合成敞口，实际风险在期权合约里"),
            ("C", wording.say("敞口由期权合成，规则读不出真实风险，评级最高到 C")),
            None,
        ),
        "contracts": (
            12,
            wording.say("用期货或互换取得敞口：有换月和融资成本，长期会落后于标的"),
            ("C", wording.say("靠期货或互换取得敞口，评级最高到 C")),
            None,
        ),
        "borrowed": (
            12,
            wording.say(
                "基金借了钱投资（约为净资产的 {share}%）：下跌时亏得更快",
                share=f"{(report or {}).get('borrowed_pct', 0):.0f}",
            ),
            ("C", wording.say("基金自身有借款杠杆，评级最高到 C")),
            None,
        ),
        "leveraged": (0, wording.say("每日重置的杠杆产品"), ("E", daily), daily),
        "inverse": (0, wording.say("每日重置的反向产品"), ("E", daily), daily),
    }
    if built in table:
        return table[built]
    if held is not None:  # a registrant's accounts for several products at once
        return None, wording.say("发行人把多只产品合并申报，规则读不出这一只的结构"), None, None
    return (
        None,
        wording.say("没有读到这只基金的持仓报告，结构未知"),
        ("C", wording.say("产品结构没有核实，评级最高到 C")),
        None,
    )


def holdability(product: dict[str, Any] | None, market: dict[str, Any] | None) -> dict[str, Any]:
    """Score 0-100 and grade a fund: bought and fallen, can it be held until it comes back?

    ``product`` is what the fund was found to be (``Research.product``): its portfolio ``report`` or
    what its ``trust`` reports, either of which may be missing. The shape is a company's
    (``fundamentals.holdability``), with three things more: ``kind``, ``basis`` (what a recovery
    would rest on, by rule) and ``ceiling`` (the best grade its build allows and why, where that is
    what decided the grade)."""
    product = product or {}
    report, held = product.get("report"), product.get("trust")
    factors: list[dict[str, Any]] = []
    warnings: list[str] = []
    caps: list[tuple[str, str]] = []
    unknown = False

    def add(name: str, score: float | None, note: str) -> None:
        nonlocal unknown
        cap = WEIGHTS[name]
        unknown = unknown or score is None
        factors.append(
            {
                "name": name,
                "score": round(cap / 2 if score is None else clamp(score, 0, cap)),
                "max": cap,
                "note": (
                    note if score is not None else wording.say("{why}，按半分计", why=note) if note else ""
                )
                or wording.say("数据不足，按半分计"),
            }
        )

    built = (
        build(report, market)
        if report is not None
        else {"contracts": "contracts", "unknown": "unknown"}.get(held["holds"], "direct")
        if held is not None
        else "unknown"
    )
    score, note, basis, cap = _asset(report, held, built)
    add(ASSET, score, note)
    if cap:
        caps.append(cap)
    score, note, cap, warning = _built(report, held, built)
    add(BUILD, score, note)
    if cap:
        caps.append(cap)
    if warning:
        warnings.append(warning)
    priced = _priced(market) if built == "unknown" else None
    if priced:
        seen = (
            wording.say("过去一年它几乎是大盘的反向影子，像反向产品；没有持仓报告可以核实")
            if priced == "inverse"
            else wording.say("过去一年它几乎是大盘的倍数影子，像杠杆产品；没有持仓报告可以核实")
        )
        caps.append(("D", seen))
        warnings.append(seen)

    net_assets = (report or held or {}).get("net_assets")
    traded = ((market or {}).get("liquidity") or {}).get("dollar_volume_20d")
    if net_assets is None:
        add(SIZE, None, "")
    else:
        size = (
            20 if net_assets >= LARGE else 15 if net_assets >= MIDDLING else 8 if net_assets >= SMALL else 0
        )
        worth = wording.say("净资产约 {amount}", amount=usd_said(net_assets))
        if traded is not None and traded < THIN_DOLLARS:
            size = min(size, 10)
            worth = wording.say(
                "{worth}，日均成交约 {traded}：成交清淡", worth=worth, traded=usd_said(traded)
            )
            warnings.append(wording.say("成交清淡，买卖价差可能很大，急着卖时要让价"))
        add(SIZE, size, worth)
        if net_assets < SMALL:
            small = wording.say("基金规模很小，这类基金常被清盘；清盘按当时净值退钱，等于替你在低位卖出")
            caps.append(("D", small))
            warnings.append(small)

    measured, falls = (market or {}).get("volatility") or {}, (market or {}).get("drawdown") or {}
    volatility = measured.get("hv_long_pct") or measured.get("hv60_pct")
    deepest = falls.get("max_pct") if falls.get("max_pct") is not None else falls.get("max_1y_pct")
    if volatility is None or deepest is None:
        add(SWINGS, None, "")
    else:
        # A short or a quiet history has not shown its worst: twice a year's swing is the least a
        # full fall has been, and the deeper of that and the fall on record is what is scored.
        depth = max(-deepest, 2 * volatility)
        calm = 10 * clamp((60 - volatility) / 45, 0, 1)
        shallow = 10 * clamp((70 - depth) / 55, 0, 1)
        add(
            SWINGS,
            calm + shallow,
            wording.say(
                "长期年化波动 {volatility}%，有记录以来最深回撤 {drawdown}%",
                volatility=f"{volatility:.0f}",
                drawdown=f"{deepest:.0f}",
            ),
        )
        fallen = {"drawdown": f"{deepest:.0f}"}
        if deepest <= RUINOUS:
            ruin = wording.say("它跌掉过 {drawdown}%：回本要涨好几倍，评级为 E", **fallen)
            caps.append(("E", ruin))
            warnings.append(ruin)
        elif deepest <= DEEP:
            # A basket of companies that fell this far is hard to hold; one thing with no cash flow,
            # or a product built of contracts, that fell this far has nothing pulling it back.
            basket = built in ("plain", "overlay") and held is None
            deep = (
                wording.say("它跌掉过 {drawdown}%，回本要涨一倍半以上，评级最高到 C", **fallen)
                if basket
                else wording.say("它跌掉过 {drawdown}%，又没有盈利或利息把它拉回来，评级最高到 D", **fallen)
            )
            caps.append(("C" if basket else "D", deep))
            warnings.append(deep)
    sessions = (market or {}).get("history_sessions")
    if sessions is not None and sessions < YOUNG_SESSIONS:
        caps.append(("C", wording.say("上市不满一年，还没有经历过一轮完整的下跌，评级最高到 C")))

    as_of = (report or {}).get("as_of")
    if as_of and (date.today() - date.fromisoformat(as_of)).days > STALE_DAYS:
        warnings.append(wording.say("能读到的最新持仓报告是 {day} 的，之后的变化不在评分里", day=as_of))

    total = sum(factor["score"] for factor in factors)
    _, grade, _ = next(row for row in GRADES if total >= row[0])
    ceiling = None
    if caps:
        worst, reason = max(caps, key=lambda cap: ORDER.index(cap[0]))
        if ORDER.index(worst) > ORDER.index(grade):
            grade, total, ceiling = worst, min(total, CEILING[worst]), {"grade": worst, "reason": reason}
    label = next(row[2] for row in GRADES if row[1] == grade)
    return {
        "score": total,
        "grade": grade,
        "label": label,
        "factors": factors,
        "warnings": warnings,
        "data_complete": not unknown,
        "kind": "fund",
        "basis": basis,
        "ceiling": ceiling,
        "product": {
            "name": product.get("name") or (report or {}).get("name"),
            "built": built,
            "as_of": as_of or (held or {}).get("as_of"),
            "net_assets": net_assets,
            "expense_ratio_pct": (held or {}).get("expense_ratio_pct"),
        },
    }
