"""Evidence for conditions on two *reported* quarters. No estimates or trailing-year proxies.

Only a complete match can yield a numerical verdict. A change in a margin never establishes
what caused it. A fixed sample is counted by issuer, never by ticker or share class.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ..util import finite
from . import checkpoints, fundamentals


@dataclass(frozen=True)
class Requirement:
    metric: str
    threshold: float = 0
    first_month: str = ""
    second_month: str = ""


def needs_pair(point: dict) -> bool:
    """A possible two-quarter test without a complete numerical rule still requires the reader."""
    return bool(
        re.search(
            r"\b(?:(?:two|2) (?:consecutive|successive|straight) (?:fiscal |reported )?quarters|"
            r"(?:two|2) (?:fiscal )?quarters in a row)\b",
            checkpoints.criteria(point),
            re.I,
        )
    )


def requirement(point: dict) -> Requirement | None:
    """Only the explicit two-quarter, two-outcome patterns. No interpretation of a trade."""
    if any(point.get(k) for k in ("at", "check", "source", "slower")) or len(point.get("outcomes", [])) != 2:
        return None
    first, other = [re.sub(r"\s+", "", o.get("evidence") or "") for o in point["outcomes"]]
    when = re.sub(r"\s+", "", point.get("when") or "")
    if not re.search(r"连续(?:两|2)(?:个|份)?财?季", first) or not re.search(
        r"每季|逐季|每轮季度|每次正式财报", when
    ):
        return None
    if checkpoints.kind(point) == "holdings":
        if (
            "首次买入" in when
            and "固定" in when
            and "前十大" in when
            and all(
                x in first
                for x in (
                    "至少六家",
                    "单季净利润",
                    "单季经营活动现金流",
                    "低于上年同期",
                    "经营利润",
                    "持续恶化",
                )
            )
            and "不超过五家" in other
        ):
            return Requirement("constituents")
        return None
    if (
        checkpoints.kind(point) != "earnings"
        or "GAAP" not in first
        or re.search(r"非GAAP|non-?GAAP", first, re.I)
    ):
        return None
    dates = re.findall(r"(20\d\d)年(\d{1,2})月", when)
    months = [f"{year}-{int(month):02}" for year, month in dates if 1 <= int(month) <= 12]
    bounds = set(re.findall(r"(?<![\d.])(\d{1,2}(?:\.\d{1,4})?)\s*[%％]", first + " " + other))
    if len(bounds) != 1 or not months or "低于" not in first or "达到或超过" not in other:
        return None
    value = float(next(iter(bounds)))
    if value <= 0 or re.search(r"并且还|另须|同时还|除非|累计同比|TTM|预测|预计", first + other):
        return None
    if (
        all(x in first for x in ("营收", "低于各自上年同期", "营业成本", "毛利率", "严格低于"))
        and "营收同比持平或增长" in other
        and "毛利率" in other
        and len(months) == 2
    ):
        return Requirement("gross_margin", value, *months)
    if (
        all(x in first for x in ("营业利润率", "管理层", "客户流失", "竞争力下降"))
        and "营业利润率" in other
        and "暂时性" in other
        and "随后一个季度" in when
    ):
        return Requirement("operating_margin", value, months[0])
    return None


def pair(raw: dict, reports: list[dict], rule: Requirement, accessions: set[str]) -> list[dict]:
    """Use the same YTD de-accumulation and Q4 derivation as the fundamentals page.

    Take only USD facts from this issuer's accepted annual and quarterly reports. Keep
    each comparison unrounded, including at the exact percentage boundary.
    """
    if len(reports) != 2:
        return []
    starts = [r["end"] for r in reports]
    if not 80 <= (date.fromisoformat(starts[1]) - date.fromisoformat(starts[0])).days <= 100:
        return []
    if starts[0][:7] < rule.first_month or starts[1][:7] < rule.second_month:
        return []
    metrics = {
        "constituents": ("net_income", "operating_cash_flow", "operating_income"),
        "gross_margin": ("revenue", "cost_of_revenue"),
        "operating_margin": ("revenue", "operating_income"),
    }[rule.metric]
    taxonomy = raw.get("facts", {}).get("us-gaap", {})
    quarters = {}
    periods = {d["accession"]: set() for d in reports}
    for name in metrics:
        rows = [
            row
            for row in fundamentals._facts(taxonomy, fundamentals.FLOWS[name], ("USD",))
            if row.get("accn") in accessions
            and row.get("form") in {"10-Q", "10-K", "10-Q/A", "10-K/A"}
            and row.get("end")
            and row["end"] <= starts[-1]
            and finite(row.get("val")) is not None
        ]
        if not all(
            any(r["end"] == end and r["accn"] == doc["accession"] for r in rows)
            for end, doc in zip(starts, reports, strict=True)
        ):
            return []
        for row in rows:
            if (
                row.get("accn") in periods
                and row.get("fp") in {"FY", "Q1", "Q2", "Q3", "Q4"}
                and row.get("fy")
            ):
                q = row["fp"] if row["fp"] != "FY" else "Q4"
                periods[row["accn"]].add(f"{int(row['fy'])}{q}")
        quarters[name] = fundamentals._quarterly(rows)
    result = []
    for doc in reports:
        end = doc["end"]
        if any(finite(q.get(end)) is None for q in quarters.values()):
            return []
        row = doc | {name: q[end] for name, q in quarters.items()}
        if len(periods[doc["accession"]]) == 1:
            row["period"] = next(iter(periods[doc["accession"]]))
        yoy = (
            metrics
            if rule.metric == "constituents"
            else ("revenue",)
            if rule.metric == "gross_margin"
            else ()
        )
        for name in yoy:
            prior = fundamentals._year_ago(quarters[name], end)
            if finite(prior) is None:
                return []
            row[name + "_prior"] = prior
            row[name + "_down"] = row[name] < prior
        if rule.metric == "constituents":
            row["below"] = row["net_income_down"] and row["operating_cash_flow_down"]
        else:
            revenue = Decimal(str(row["revenue"]))
            if revenue <= 0:
                return []
            profit = (
                revenue - Decimal(str(row["cost_of_revenue"]))
                if rule.metric == "gross_margin"
                else Decimal(str(row["operating_income"]))
            )
            row["margin_pct"] = float(100 * profit / revenue)
            row["below"] = 100 * profit < Decimal(str(rule.threshold)) * revenue
        result.append(row)
    return result


def conclude(rule: Requirement, companies: list[dict]) -> dict:
    """Numerical support only. An unresolved alternative needs more evidence, never a default 'no'."""
    count = 10 if rule.metric == "constituents" else 1
    if (
        len(companies) != count
        or len({int(c["cik"]) for c in companies}) != count
        or any(len(c["quarters"]) != 2 for c in companies)
    ):
        return {}
    data = {"metric": rule.metric, "threshold": rule.threshold, "companies": companies}
    if count == 10:
        weaker = [c for c in companies if all(q["below"] for q in c["quarters"])]
        confirmed = [c for c in weaker if all(q["operating_income_down"] for q in c["quarters"])]
        return data | {
            "declines": len(weaker),
            "confirmed": len(confirmed),
            "met": True if len(confirmed) >= 6 else False if len(weaker) < 6 else None,
        }
    rows = companies[0]["quarters"]
    if rule.metric == "gross_margin":
        return data | {"met": all(q["below"] and q["revenue_down"] for q in rows)}
    return data | {"met": None if all(q["below"] for q in rows) else False}
