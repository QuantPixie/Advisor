"""Long-term value from SEC XBRL facts, and the "can I sit through being wrong" rating.

``extract`` distils the raw company facts into trailing-twelve-month figures, ``valuation``
adds price-dependent ratios, and ``holdability`` scores how safely a mistaken entry could be
held until the business pulls the price back. ``trends`` reads the same facts quarter by quarter:
a level says where the business stands, and only the change from one quarter to the next says
which way it is going.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import date
from itertools import pairwise
from typing import Any

from .. import wording
from ..util import clamp, rounded, usd_said

FLOWS: dict[str, tuple[str, ...]] = {
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "RevenuesNetOfInterestExpense",
    ),
    "gross_profit": ("GrossProfit",),
    "cost_of_revenue": ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"),
    "operating_income": ("OperatingIncomeLoss",),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "operating_cash_flow": (
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
    "diluted_shares": ("WeightedAverageNumberOfDilutedSharesOutstanding",),
}
BALANCES: dict[str, tuple[str, ...]] = {
    "cash": (
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    ),
    "short_investments": (
        "ShortTermInvestments",
        "MarketableSecuritiesCurrent",
        "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
        "DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent",
    ),
    "cash_and_investments": ("CashCashEquivalentsAndShortTermInvestments",),
    "long_debt": ("LongTermDebtNoncurrent", "LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"),
    "short_debt": ("LongTermDebtCurrent", "ShortTermBorrowings", "DebtCurrent", "CommercialPaper"),
    "equity": (
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    ),
    "current_assets": ("AssetsCurrent",),
    "current_liabilities": ("LiabilitiesCurrent",),
}
# Balances read quarter by quarter, for how fast stock turns and customers pay (``trends``).
POINTS: dict[str, tuple[str, ...]] = {
    "inventory": ("InventoryNet",),
    "receivables": ("AccountsReceivableNetCurrent", "ReceivablesNetCurrent"),
    "assets": ("Assets",),
    "goodwill": ("Goodwill",),
}
SHARE_UNITS = ("shares",)
STALE_BALANCE_DAYS = 200

# --- what counts as a change worth a look (``trends``) -------------------------------------------
# Every comparison is with the same quarter a year earlier, so that a seasonal business is compared
# with itself. The lines below are where looking starts, not findings: nobody has measured what
# follows a quarter that crosses them, and nothing but the page and the analyst's reading uses them.
TREND_QUARTERS = 6  # how many quarters are shown
BALANCE_SLACK_DAYS = 7  # a balance this close to a quarter's end is that quarter's
SMALL_REVENUE_TTM = 100e6  # under this a year, or
SMALL_REVENUE_QUARTER = 15e6  # under this in the quarter compared with, a percentage says little
THIN_INVENTORY_PCT = 5.0  # inventory under this share of a year's sales: not a business that stocks
# Goodwill up in one quarter by this share of what the company owned: a business large enough to
# change what the next year is compared with was bought. (Assets alone do not say so: a company
# whose profits soar adds a quarter to them in a season without buying anything.)
MERGED_GOODWILL_PCT = 10.0
SLOWER_DAYS_PCT, SLOWER_DAYS = 10.0, 5.0  # days of inventory up by both on a year earlier
LATER_DAYS_PCT, LATER_DAYS = 15.0, 7.0  # days to collect up by both on a year earlier
# Days of inventory up on the quarter before by the first, and their comparison with a year earlier
# worse by the second: a build that the same season last year did not see. It is how a turn shows
# while sales still soar and the days are still fewer than a year ago.
RISING_PCT, RISING_PP = 5.0, 5.0
SLOWING_PP, SLOWING_SHARE = 5.0, 0.2  # growth down by the larger of these, a share of what it was
NARROWER_PP = 1.5  # gross margin down by this many points on a year earlier
# Quarters in a row before a change is said to be one, whichever it is. One quarter is in the table
# for whoever reads it; naming it would be naming every write-down and every odd mix of sales.
LASTING = 2
SEEN_ENOUGH = 8  # earlier quarters to compare with before "it has done this before" is worth saying
NOTABLE = {
    "inventory_slower": "库存周转变慢",
    "inventory_rising": "库存天数在回升",
    "collection_slower": "收款变慢",
    "growth_slowing": "增长在放慢",
    "margin_narrower": "毛利率比去年同季低",
}

GRADES = (
    (80, "A", "可安心长持"),
    (65, "B", "可长期持有"),
    (50, "C", "有条件持有"),
    (35, "D", "不宜死扛"),
    (0, "E", "不可长持"),
)
POSITION_CAP_PCT = {"A": 10.0, "B": 7.0, "C": 4.0, "D": 2.0, "E": 1.0}


def _days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def _facts(taxonomy: dict[str, Any], tags: tuple[str, ...], units: tuple[str, ...]) -> list[dict[str, Any]]:
    """Facts for the tag a company uses today.

    Companies change tags over the years, so the most recently reported one wins; when several
    are current (banks tag both total and fee revenue) the larger figure is the broader concept.
    """

    def recency(rows: list[dict[str, Any]]) -> tuple[str, float]:
        latest = max(rows, key=lambda row: row["end"])
        return latest["end"], abs(float(latest["val"]))

    candidates = []
    for tag in tags:
        reported = taxonomy.get(tag, {}).get("units", {})
        if rows := next((reported[unit] for unit in units if unit in reported), []):
            candidates.append(rows)
    return max(candidates, key=recency, default=[])


def _quarterly(rows: list[dict[str, Any]]) -> dict[str, float]:
    """Quarter-end -> single-quarter value, deriving missing quarters from year-to-date totals, and a
    fourth quarter nobody reported alone from its year less the three quarters before it."""
    periods: dict[tuple[str, str], float] = {}
    for row in sorted(rows, key=lambda item: item.get("filed", "")):
        if row.get("start"):
            periods[row["start"], row["end"]] = float(row["val"])  # later filings restate earlier ones
    quarters = {end: value for (start, end), value in periods.items() if 80 <= _days(start, end) <= 100}
    by_start: dict[str, list[tuple[str, float]]] = {}
    for (start, end), value in periods.items():
        by_start.setdefault(start, []).append((end, value))
    for cumulative in by_start.values():
        cumulative.sort()
        for (previous_end, previous_value), (end, value) in pairwise(cumulative):
            if end not in quarters and 80 <= _days(previous_end, end) <= 100:
                quarters[end] = value - previous_value
    for (start, end), value in periods.items():
        if end in quarters or not 340 <= _days(start, end) <= 380:
            continue
        # A year whose first three quarters were each reported alone: the fourth is what is left.
        within = sorted(day for day in quarters if start < day < end)
        if len(within) == 3 and all(
            80 <= _days(earlier, later) <= 100 for earlier, later in pairwise([start, *within, end])
        ):
            quarters[end] = value - sum(quarters[day] for day in within)
    return dict(sorted(quarters.items()))


def _points(rows: list[dict[str, Any]]) -> dict[str, float]:
    """Day -> a balance as it was last filed for that day. A balance is a moment, not a period: it has
    no start, and is never differenced or summed as revenue is."""
    points: dict[str, float] = {}
    for row in sorted(rows, key=lambda item: item.get("filed", "")):
        if not row.get("start"):
            points[row["end"]] = float(row["val"])
    return points


def _at(points: dict[str, float], day: str | None) -> float | None:
    """The balance at ``day``, or at the day nearest it when that is within a week."""
    if day is None or not points:
        return None
    nearest = min(points, key=lambda other: abs(_days(other, day)))
    return points[nearest] if abs(_days(nearest, day)) <= BALANCE_SLACK_DAYS else None


def _trailing_year(quarters: dict[str, float], rows: list[dict[str, Any]]) -> float | None:
    ends = list(quarters)[-4:]
    if len(ends) == 4 and 250 <= _days(ends[0], ends[-1]) <= 300:
        return sum(quarters[end] for end in ends)
    annual = [row for row in rows if row.get("start") and 340 <= _days(row["start"], row["end"]) <= 380]
    return float(max(annual, key=lambda row: row["end"])["val"]) if annual else None


def _year_ago(quarters: dict[str, float], end: str) -> float | None:
    return next((value for other, value in quarters.items() if 350 <= _days(other, end) <= 380), None)


def _share_count(rows: list[dict[str, Any]]) -> tuple[float | None, float | None]:
    """Latest weighted share count and the same-length period a year earlier.

    Share counts are averages, not flows, so they must never be differenced like revenue.
    """
    rows = [row for row in rows if row.get("start")]
    if not rows:
        return None, None
    latest = max(rows, key=lambda row: (row["end"], -_days(row["start"], row["end"])))
    span = _days(latest["start"], latest["end"])
    base = next(
        (
            float(row["val"])
            for row in rows
            if 350 <= _days(row["end"], latest["end"]) <= 380
            and abs(_days(row["start"], row["end"]) - span) <= 15
        ),
        None,
    )
    return float(latest["val"]), base


def _ratio_pct(part: float | None, whole: float | None) -> float | None:
    return part / whole * 100 if part is not None and whole else None


def trends(
    quarters: dict[str, dict[str, float]],
    points: dict[str, dict[str, float]],
    *,
    filed: str | None = None,
    today: date | None = None,
    shown_quarters: int = TREND_QUARTERS,
) -> dict[str, Any]:
    """Which way the business has been going: its last quarters one by one, each against the same
    quarter a year earlier, and the changes that have lasted (``notable``).

    ``quarters`` are single-quarter flows by quarter end (revenue, gross profit, cost of revenue,
    operating income), ``points`` balances by day (inventory, receivables, assets, goodwill). A change
    is named only where its figures are all there and comparable; where they are not, ``skipped`` says
    why, so that silence is never read as "nothing has changed". What is named is a question to look
    into - stock may be built ahead of a launch, customers may pay late because they are larger - and
    never a verdict: nothing in the rules acts on it.
    """
    revenue = quarters["revenue"]
    ends = list(revenue)
    if len(ends) < 5:
        return {"available": False, "reason": wording.say("单季数据不足五个季度，算不出同比")}
    place = {end: index for index, end in enumerate(ends)}
    latest = ends[-1]

    def before(end: str) -> str | None:
        """The quarter just before ``end``, where the series is unbroken there."""
        earlier = ends[place[end] - 1] if place[end] else None
        return earlier if earlier and 80 <= _days(earlier, end) <= 100 else None

    def year_before(end: str) -> str | None:
        return next((other for other in ends if 350 <= _days(other, end) <= 380), None)

    def days_of(balance: dict[str, float], flow: float | None, end: str) -> float | None:
        """Days of ``flow`` that the balance, averaged over the quarter, comes to."""
        opening = before(end)
        first, last = _at(balance, opening), _at(balance, end)
        if first is None or last is None or opening is None or not flow or flow <= 0:
            return None
        return (first + last) / 2 / flow * _days(opening, end)

    year = sum(revenue[end] for end in ends[-4:])
    stock = _at(points["inventory"], latest)
    stocked = stock is not None and year > 0 and stock / year * 100 >= THIN_INVENTORY_PCT
    skipped: list[str] = []
    if stock is not None and not stocked:
        skipped.append(wording.say("库存不到一年营收的 5%，不算库存天数"))

    measured: dict[str, dict[str, float | None]] = {}
    for end in ends:
        sales = revenue[end]
        gross, cost = quarters["gross_profit"].get(end), quarters["cost_of_revenue"].get(end)
        if gross is None and cost is not None:
            gross = sales - cost
        if cost is None and gross is not None:
            cost = sales - gross
        profit = quarters["operating_income"].get(end)
        measured[end] = {
            "gross_margin": _ratio_pct(gross, sales) if sales > 0 else None,
            "operating_margin": _ratio_pct(profit, sales) if sales > 0 else None,
            "inventory_days": days_of(points["inventory"], cost, end) if stocked else None,
            "receivable_days": days_of(points["receivables"], sales, end),
        }

    def growth(end: str | None) -> float | None:
        base = revenue.get(year_before(end) or "") if end else None
        return _ratio_pct(revenue[end] - base, abs(base)) if end and base else None

    def pair(end: str, measure: str) -> tuple[float, float] | None:
        """A measure in ``end`` and in the same quarter a year earlier, when both are known."""
        now, then = measured[end][measure], (measured.get(year_before(end) or "") or {}).get(measure)
        return (now, then) if now is not None and then is not None else None

    def moved(end: str, measure: str) -> float | None:
        both = pair(end, measure)
        return both[0] - both[1] if both else None

    def risen(end: str, measure: str) -> float | None:
        """How much larger a measure is than a year earlier, in percent."""
        both = pair(end, measure)
        return (both[0] / both[1] - 1) * 100 if both and both[1] > 0 else None

    def lasting(holds: Callable[[str], bool]) -> tuple[int, str | None]:
        """How many quarters in a row, up to the latest, ``holds`` is true of, and the first of them."""
        count, since, expected = 0, None, latest
        for end in reversed(ends):
            if end != expected or not holds(end):
                break
            count, since, expected = count + 1, end, before(end)
        return count, since

    def longer(measure: str, by_pct: float, by_days: float) -> dict[str, Any] | None:
        """A count of days that has stood well above its year-earlier self for quarters in a row."""

        def holds(end: str) -> bool:
            rise, change = risen(end, measure), moved(end, measure)
            return rise is not None and change is not None and rise >= by_pct and change >= by_days

        count, since = lasting(holds)
        both, rise = pair(latest, measure), risen(latest, measure)
        if count < LASTING or not both or rise is None or since is None:
            return None
        # A business whose stock swings with its cycle has done this before; one that has not is
        # the stranger case. So: of the quarters before this began, in how many it rose by more.
        earlier = [past for end in ends if end < since and (past := risen(end, measure)) is not None]
        return {
            "since": since,
            "quarters": count,
            "now": f"{both[0]:.0f}",
            "then": f"{both[1]:.0f}",
            "seen": len(earlier),
            "larger": sum(past > rise for past in earlier),
        }

    def rising(end: str) -> bool:
        """Stock that turns slower than a quarter ago, and by more than the season explains."""
        earlier = before(end)
        now, was = measured[end]["inventory_days"], measured[earlier]["inventory_days"] if earlier else None
        rise, rose = risen(end, "inventory_days"), risen(earlier, "inventory_days") if earlier else None
        return (
            now is not None
            and was is not None
            and rise is not None
            and rose is not None
            and was > 0
            and (now / was - 1) * 100 >= RISING_PCT
            and rise - rose >= RISING_PP
        )

    def slowing(end: str) -> bool:
        now, was = growth(end), growth(before(end))
        return (
            now is not None
            and was is not None
            and was > 0
            and was - now >= max(SLOWING_PP, SLOWING_SHARE * was)
        )

    def narrower(end: str) -> bool:
        change = moved(end, "gross_margin")
        return change is not None and change <= -NARROWER_PP

    notable: list[dict[str, Any]] = []

    def add(key: str, since: str | None, count: int, detail: str) -> None:
        notable.append(
            {
                "key": key,
                "label": wording.say(NOTABLE[key]),
                "since": since,
                "quarters": count,
                "detail": detail,
            }
        )

    age = _days(latest, (today or date.today()).isoformat())
    base = revenue.get(year_before(latest) or "")
    merged = [
        end
        for end in ends[-5:]
        if (owned := _at(points["assets"], before(end)))
        and (paid := _at(points["goodwill"], end)) is not None
        and (carried := _at(points["goodwill"], before(end))) is not None
        and owned > 0
        and (paid - carried) / owned * 100 >= MERGED_GOODWILL_PCT
    ]
    if age > STALE_BALANCE_DAYS:
        skipped.append(wording.say("最近一个季度已经是 {days} 天前的，不据此提示变化", days=age))
    elif year < SMALL_REVENUE_TTM or (base is not None and abs(base) < SMALL_REVENUE_QUARTER):
        skipped.append(wording.say("营收基数还小，同比的百分数说明不了什么，不据此提示变化"))
    elif merged:
        skipped.append(
            wording.say(
                "截至 {day} 的那个季度商誉大增，多半并入了别的业务；之后一年的同比不可比，不据此提示变化",
                day=merged[-1],
            )
        )
    else:
        if found := longer("inventory_days", SLOWER_DAYS_PCT, SLOWER_DAYS):
            add(
                "inventory_slower",
                found["since"],
                found["quarters"],
                wording.say(
                    "库存天数 {now} 天，去年同季 {then} 天；此前可比的 {seen} 个季度里，"
                    "有 {larger} 个季度同比升得比这更多",
                    **{key: found[key] for key in ("now", "then", "seen", "larger")},
                )
                if found["seen"] >= SEEN_ENOUGH
                else wording.say(
                    "库存天数 {now} 天，去年同季 {then} 天", now=found["now"], then=found["then"]
                ),
            )
        else:
            count, since = lasting(rising)
            run = [measured[end]["inventory_days"] for end in ends[-3:]]
            if count >= LASTING and None not in run:
                add(
                    "inventory_rising",
                    since,
                    count,
                    wording.say(
                        "库存天数近三个季度依次是 {first}、{second}、{third} 天，"
                        "和去年同季相比也一季比一季高",
                        first=f"{run[0]:.0f}",
                        second=f"{run[1]:.0f}",
                        third=f"{run[2]:.0f}",
                    ),
                )
        if found := longer("receivable_days", LATER_DAYS_PCT, LATER_DAYS):
            add(
                "collection_slower",
                found["since"],
                found["quarters"],
                wording.say(
                    "应收账款周转 {now} 天，去年同季 {then} 天；此前可比的 {seen} 个季度里，"
                    "有 {larger} 个季度同比升得比这更多",
                    **{key: found[key] for key in ("now", "then", "seen", "larger")},
                )
                if found["seen"] >= SEEN_ENOUGH
                else wording.say(
                    "应收账款周转 {now} 天，去年同季 {then} 天", now=found["now"], then=found["then"]
                ),
            )
        count, since = lasting(slowing)
        run = [growth(end) for end in ends[-3:]]
        if count >= LASTING and None not in run:
            add(
                "growth_slowing",
                since,
                count,
                wording.say(
                    "营收同比增速近三个季度依次是 {first}%、{second}%、{third}%",
                    first=f"{run[0]:.1f}",
                    second=f"{run[1]:.1f}",
                    third=f"{run[2]:.1f}",
                ),
            )
        count, since = lasting(narrower)
        both = pair(latest, "gross_margin")
        if both and count >= LASTING:
            add(
                "margin_narrower",
                since,
                count,
                wording.say(
                    "单季毛利率 {now}%，去年同季 {then}%", now=f"{both[0]:.1f}", then=f"{both[1]:.1f}"
                ),
            )

    def shown(end: str) -> dict[str, Any]:
        row = measured[end]
        return {
            "end": end,
            "revenue_yoy_pct": rounded(growth(end), 1),
            "gross_margin_pct": rounded(row["gross_margin"], 1),
            "gross_margin_yoy_pp": rounded(moved(end, "gross_margin"), 1),
            "operating_margin_pct": rounded(row["operating_margin"], 1),
            "operating_margin_yoy_pp": rounded(moved(end, "operating_margin"), 1),
            "inventory_days": rounded(row["inventory_days"], 0),
            "inventory_days_yoy_pct": rounded(risen(end, "inventory_days"), 1),
            "receivable_days": rounded(row["receivable_days"], 0),
            "receivable_days_yoy_pct": rounded(risen(end, "receivable_days"), 1),
        }

    return {
        "available": True,
        "filed": filed,  # when the latest quarter was first reported: what is new, and since when
        "quarters": [shown(end) for end in ends[-shown_quarters:]],
        "notable": notable,
        "skipped": skipped,
    }


def extract(
    company_facts: dict[str, Any], *, today: date | None = None, trend_quarters: int = TREND_QUARTERS
) -> dict[str, Any]:
    """Distil raw SEC company facts into the handful of numbers that describe the business, and
    the way its last quarters have been going (``trends``)."""
    taxonomy = company_facts.get("facts", {}).get("us-gaap", {})
    revenue_rows = _facts(taxonomy, FLOWS["revenue"], ("USD",))
    if not revenue_rows:
        foreign = "ifrs-full" in company_facts.get("facts", {})
        return {
            "available": False,
            "reason": wording.say("外国发行人按 IFRS 披露，暂不支持自动提取")
            if foreign
            else wording.say("SEC 没有可用的财务数据"),
        }

    flows = {
        name: _facts(taxonomy, tags, SHARE_UNITS if name == "diluted_shares" else ("USD",))
        for name, tags in FLOWS.items()
    }
    quarters = {name: _quarterly(rows) for name, rows in flows.items()}
    ttm = {
        name: _trailing_year(quarters[name], rows) for name, rows in flows.items() if name != "diluted_shares"
    }
    revenue_quarters = quarters["revenue"]
    latest_end = max(revenue_quarters, default=max(row["end"] for row in revenue_rows))

    balances: dict[str, float | None] = {}
    balance_day = max(
        (row["end"] for row in _facts(taxonomy, BALANCES["equity"], ("USD",))), default=latest_end
    )
    for name, tags in BALANCES.items():
        latest = max(_facts(taxonomy, tags, ("USD",)), key=lambda row: row["end"], default=None)
        fresh = latest is not None and _days(latest["end"], balance_day) <= STALE_BALANCE_DAYS
        balances[name] = float(latest["val"]) if fresh else None

    liquid = max(
        (balances["cash"] or 0) + (balances["short_investments"] or 0), balances["cash_and_investments"] or 0
    )
    debt = (balances["long_debt"] or 0) + (balances["short_debt"] or 0)
    free_cash_flow = (
        None if ttm["operating_cash_flow"] is None else (ttm["operating_cash_flow"] - (ttm["capex"] or 0))
    )
    shares, share_base = _share_count(flows["diluted_shares"])
    if shares is None:
        cover = company_facts.get("facts", {}).get("dei", {}).get("EntityCommonStockSharesOutstanding", {})
        cover_rows = cover.get("units", {}).get("shares", [])
        shares = float(max(cover_rows, key=lambda row: row["end"])["val"]) if cover_rows else None
    revenue_base = _year_ago(revenue_quarters, latest_end) if revenue_quarters else None
    burning = free_cash_flow is not None and free_cash_flow < 0
    reported = [row["filed"] for row in revenue_rows if row["end"] == latest_end and row.get("filed")]

    return {
        "available": True,
        "period_end": latest_end,
        "revenue_ttm": ttm["revenue"],
        "revenue_yoy_pct": rounded(
            _ratio_pct(revenue_quarters[latest_end] - revenue_base, abs(revenue_base)), 1
        )
        if revenue_base
        else None,
        "gross_margin_pct": rounded(_ratio_pct(ttm["gross_profit"], ttm["revenue"]), 1),
        "operating_margin_pct": rounded(_ratio_pct(ttm["operating_income"], ttm["revenue"]), 1),
        "net_margin_pct": rounded(_ratio_pct(ttm["net_income"], ttm["revenue"]), 1),
        "net_income_ttm": ttm["net_income"],
        "operating_cash_flow_ttm": ttm["operating_cash_flow"],
        "free_cash_flow_ttm": free_cash_flow,
        "cash": liquid or None,
        "debt": debt,
        "net_cash": liquid - debt if liquid else None,
        "equity": balances["equity"],
        "current_ratio": rounded(balances["current_assets"] / balances["current_liabilities"], 2)
        if balances["current_assets"] and balances["current_liabilities"]
        else None,
        "shares": shares,
        "share_change_yoy_pct": rounded(_ratio_pct(shares - share_base, share_base), 1)
        if shares and share_base
        else None,
        "runway_months": rounded(liquid / (-free_cash_flow / 12), 0) if burning and liquid else None,
        "revenue_quarters": [
            {"end": end, "value": value} for end, value in list(revenue_quarters.items())[-8:]
        ],
        "net_income_quarters": [
            {"end": end, "value": value} for end, value in list(quarters["net_income"].items())[-8:]
        ],
        "trends": trends(
            quarters,
            {name: _points(_facts(taxonomy, tags, ("USD",))) for name, tags in POINTS.items()},
            filed=min(reported, default=None),
            shown_quarters=trend_quarters,
            today=today,
        ),
    }


def valuation(fundamentals: dict[str, Any], price: float | None) -> dict[str, Any]:
    """Price-dependent ratios; recomputed on every quote so they never go stale."""
    shares = fundamentals.get("shares") if fundamentals.get("available") else None
    if not shares or not price:
        return {"market_cap": None, "pe": None, "ps": None, "pb": None, "fcf_yield_pct": None}
    market_cap = shares * price
    earnings, sales = fundamentals.get("net_income_ttm"), fundamentals.get("revenue_ttm")
    equity, cash_flow = fundamentals.get("equity"), fundamentals.get("free_cash_flow_ttm")
    return {
        "market_cap": round(market_cap),
        "pe": rounded(market_cap / earnings, 1) if earnings and earnings > 0 else None,
        "ps": rounded(market_cap / sales, 1) if sales and sales > 0 else None,
        "pb": rounded(market_cap / equity, 1) if equity and equity > 0 else None,
        "fcf_yield_pct": rounded(cash_flow / market_cap * 100, 1) if cash_flow is not None else None,
    }


def holdability(
    fundamentals: dict[str, Any], ratios: dict[str, Any], market: dict[str, Any] | None
) -> dict[str, Any]:
    """Score 0-100: if this position goes wrong, can the business carry it back?

    Five factors, each capped. Missing data earns half credit and is reported, because
    "we cannot tell" must not masquerade as either safety or danger.

    A fund has no business to be scored on: one is rated on what it holds and how it is built
    (``funds.holdability``), and here only where nothing of it could be read.
    """
    if fundamentals.get("fund"):
        from . import funds  # it takes the grades from here

        return funds.holdability(None, market)
    factors: list[dict[str, Any]] = []
    warnings: list[str] = []
    unknown: set[str] = set()  # the factors whose figure was not known

    def add(name: str, score: float | None, cap: int, note: str) -> None:
        """One factor. ``note`` says what its figure was; where it was not known, the words for too
        little data do."""
        if score is None:
            unknown.add(name)
        factors.append(
            {
                "name": name,
                "score": round(cap / 2 if score is None else clamp(score, 0, cap)),
                "max": cap,
                "note": note if score is not None else wording.say("数据不足，按半分计"),
            }
        )

    known = fundamentals.get("available", False)
    net_income = fundamentals.get("net_income_ttm") if known else None
    cash_flow = fundamentals.get("free_cash_flow_ttm") if known else None
    margin = fundamentals.get("operating_margin_pct") if known else None
    if net_income is None and cash_flow is None:
        add("盈利能力", None, 25, "")
    else:
        profitable = (net_income or 0) > 0
        cash_positive = (
            profitable if cash_flow is None else cash_flow > 0
        )  # no cash-flow data: trust earnings
        earning = 10 * profitable + 10 * cash_positive + 5 * ((margin or 0) > 10)
        add(
            "盈利能力",
            earning,
            25,
            wording.say("盈利且有自由现金流")
            if earning >= 20
            else wording.say("盈利或现金流有一项为负")
            if earning >= 10
            else wording.say("持续亏损、现金流为负"),
        )
        if earning < 10:
            warnings.append(wording.say("公司仍在亏损，股价回升要靠融资或业务兑现"))

    net_cash, runway = (
        (fundamentals.get("net_cash"), fundamentals.get("runway_months")) if known else (None, None)
    )
    if net_cash is None:
        add("资产负债", None, 25, "")
    elif runway is not None:
        months = round(runway)
        lasting = wording.say("按当前烧钱速度现金可支撑约 {months} 个月", months=months)
        add("资产负债", 25 * clamp(runway / 36, 0, 1), 25, lasting)
        if runway < 18:
            warnings.append(wording.say("现金跑道仅约 {months} 个月，存在增发稀释压力", months=months))
    else:
        cash_flow_from_operations = fundamentals.get("operating_cash_flow_ttm") or 0
        years_to_repay = -net_cash / cash_flow_from_operations if cash_flow_from_operations > 0 else None
        if net_cash >= 0:
            add("资产负债", 25, 25, wording.say("现金多于有息负债（净现金）"))
        elif years_to_repay is None:
            add("资产负债", 3, 25, wording.say("有净负债且经营现金流为负"))
            warnings.append(wording.say("有净负债而经营现金流为负，偿债依赖再融资"))
        else:
            score = (
                22 if years_to_repay <= 1 else 18 if years_to_repay <= 3 else 11 if years_to_repay <= 6 else 5
            )
            repaid = wording.say("净负债约为 {years} 年的经营现金流", years=f"{years_to_repay:.1f}")
            add("资产负债", score, 25, repaid)

    dilution = fundamentals.get("share_change_yoy_pct") if known else None
    add(
        "股本稀释",
        None
        if dilution is None
        else 10
        if dilution <= 2
        else 6
        if dilution <= 8
        else 2
        if dilution <= 20
        else 0,
        10,
        "" if dilution is None else wording.say("股本同比 {change}%", change=f"{dilution:+.1f}"),
    )
    if dilution is not None and dilution > 20:
        warnings.append(wording.say("过去一年股本扩张 {growth}%，老股东被持续稀释", growth=f"{dilution:.0f}"))

    market_cap, price = ratios.get("market_cap"), (market or {}).get("price")
    size = (
        None
        if market_cap is None
        else (20 if market_cap >= 10e9 else 14 if market_cap >= 2e9 else 7 if market_cap >= 3e8 else 0)
    )
    worth = "" if market_cap is None else wording.say("市值约 {amount}", amount=usd_said(market_cap))
    add("规模与流动性", size, 20, worth)
    if market_cap is not None and market_cap < 3e8:
        warnings.append(wording.say("微盘股：流动性差，容易被少量资金拉抬或砸盘"))
    if price is not None and price < 5:
        warnings.append(wording.say("股价低于 5 美元，属于高风险低价股"))

    volatility = ((market or {}).get("volatility") or {}).get("hv60_pct")
    drawdown = ((market or {}).get("drawdown") or {}).get("max_1y_pct")
    if volatility is None or drawdown is None:
        add("波动与回撤", None, 20, "")
    else:
        calm = 10 if volatility < 30 else 6 if volatility < 50 else 3 if volatility < 80 else 0
        shallow = 10 if drawdown > -25 else 6 if drawdown > -40 else 3 if drawdown > -60 else 0
        swings = {"volatility": f"{volatility:.0f}", "drawdown": f"{drawdown:.0f}"}
        add(
            "波动与回撤",
            calm + shallow,
            20,
            wording.say("年化波动 {volatility}%，近一年最大回撤 {drawdown}%", **swings),
        )

    score = sum(factor["score"] for factor in factors)
    _, grade, label = next(row for row in GRADES if score >= row[0])
    return {
        "score": score,
        "grade": grade,
        "label": label,
        "factors": factors,
        "warnings": warnings,
        "data_complete": not any(factor["name"] in unknown for factor in factors),
    }


def position_cap_pct(
    grade: str,
    volatility_pct: float | None,
    manipulation_risk: int,
    *,
    most_pct: float | None = None,
    at_risk_pct: float | None = None,
    budget_pct: float | None = None,
    room_pct: float | None = None,
    rules: dict | None = None,
    receipt: dict | None = None,
) -> float:
    """Rule-based ceiling for one position as a share of the portfolio.

    The table is the ceiling where nothing ends the loss. A plan with a stop under what is paid does
    end it (``at_risk_pct``: how far under, as a share of the price): there the reader's own ceiling
    for the soundest company (``most_pct``) stands in for the table's, graded down as the table is.

    The reader's risk budget has the last word wherever a stop says what a position can lose: no
    ceiling, the table's own included, is past the position whose stop would cost the account
    ``budget_pct`` of itself - a stop far under the price makes for a small position, whatever the
    grade. ``room_pct`` is what the budget for the whole account still leaves for one more stop
    (``stress.portfolio``; None: the reader set no such budget): the less of the two is what this
    stock may cost. Without a stop, a whole-account budget still limits the table using the
    assumed decline for an unstopped position.
    """
    from ..tuning import DEFAULTS

    policy = DEFAULTS if rules is None else rules
    caps = {level: policy[f"base_cap_{level.lower()}_pct"] for level in POSITION_CAP_PCT}
    cap = caps[grade]
    within_budget = None
    if budget_pct and at_risk_pct and at_risk_pct > 0:
        allowed = budget_pct if room_pct is None else min(budget_pct, max(room_pct, 0.0))
        within_budget = allowed / at_risk_pct * 100  # the position whose stop costs all that is allowed
        if most_pct:
            cap = max(cap, most_pct * cap / caps["A"])
        cap = min(cap, within_budget)
    elif room_pct is not None:
        assumed = policy["stress_unstopped_pct"] / 100
        stressed = 1 - (1 - assumed) * (1 - policy["stress_gap_pct"] / 100)
        within_budget = max(room_pct, 0.0) / stressed
        cap = min(cap, within_budget)
    vol_factor = (
        policy["volatile_factor"]
        if volatility_pct is not None and volatility_pct > policy["volatile_above_pct"]
        else 1
    )
    risk_factor = policy["manipulation_factor"] if manipulation_risk >= policy["manipulation_from"] else 1
    result = round(max(cap * vol_factor * risk_factor, policy["minimum_cap_pct"]), 1)
    if within_budget is not None:
        # Brought down to a tenth, never up: the least ceiling the rules know is no leave to pass the budget.
        result = min(result, math.floor(within_budget * 10 + 1e-9) / 10)
    if receipt is not None:
        receipt.update(
            grade=grade,
            before_discounts_pct=cap,
            volatility_pct=volatility_pct,
            volatility_threshold_pct=policy["volatile_above_pct"],
            volatility_factor=vol_factor,
            manipulation_factor=risk_factor,
            risk_budget_ceiling_pct=within_budget,
            at_risk_pct=at_risk_pct,
            portfolio_room_pct=room_pct,
            held_to_budget=within_budget is not None and cap >= within_budget,
            minimum_cap_pct=policy["minimum_cap_pct"],
        )
    return result
