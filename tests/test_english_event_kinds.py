"""Event routing, release and decision clocks for English plans."""

from datetime import datetime, time
from types import SimpleNamespace

import pytest

from advisor import event_policy
from advisor.analytics import checkpoints, disclosures
from advisor.quarter_evidence import QuarterReader
from advisor.util import MARKET_TZ


@pytest.mark.parametrize(
    "text",
    [
        "Second-quarter fiscal 2034 results",
        "Results for the second fiscal quarter of 2034",
        "FY34 second-quarter report",
        "Fiscal 2034 2nd quarter",
        "Q2 FY2034",
        "Q2FY34",
        "2034Q2",
        "Second quarter results for 2034",
    ],
)
def test_only_the_year_attached_to_the_reporting_period_counts(text):
    point = {"what": text, "when": "Due in February 2035.", "question": "Does Q3 FY2034 guidance rise?"}
    assert checkpoints.fiscal_period(point) == "2034Q2"
    assert checkpoints.fiscal_period({"when": f"{text} earnings"}) == "2034Q2"
    assert checkpoints.fiscal_period(point | {"fiscal_period": "2032Q4"}) == "2032Q4"


@pytest.mark.parametrize(
    "text",
    [
        "Second-quarter results due on 2034-07-08",
        "Second-quarter earnings in July 2034",
        "Second quarter 2034-07-08",
        "Update on 2034-02-12, Q2",
        "July 8, 2034 second-quarter report",
        "Q2 FY2034 and third quarter of 2034",
        "Review fiscal 2034 second-quarter guidance",
        "Guidance for the second-quarter 2034",
        "First quarter of 2034 GAAP gross margin guidance",
        "Second quarter of the year",
        "Q2 FY20345",
    ],
)
def test_ambiguous_dates_and_forecasts_do_not_identify_the_report(text):
    assert not checkpoints.fiscal_period({"what": text})


def test_issuer_is_the_subject_and_matches_the_whole_name(monkeypatch):
    monkeypatch.setitem(checkpoints.ISSUERS, "ZEX", "Zexara")
    monkeypatch.setitem(checkpoints.ISSUERS, "ZEXA", "Zephyrquill")
    for who in ("Zexara", "ZEX"):
        point = {"what": f"Disclosure by {who} on debt maturities"}
        assert checkpoints.issuer(point, "FICT") == "ZEX"
        assert checkpoints.issuer(point | {"issuer": "OTHER"}, "FICT") == "OTHER"
    for who in ("Zexarate", "ZEXAB", "ZEX.A", "ZEX and ZEXA", "Zexara or Zephyrquill"):
        assert checkpoints.issuer({"what": f"Filing by {who}"}, "FICT") == "FICT"
    assert checkpoints.issuer({"what": "Compare with ZEX margins"}, "FICT") == "FICT"


@pytest.mark.parametrize(
    "title",
    [
        "Disclosure of Zexara's purchase commitments",
        "Announcement of ZEX battery testing",
        "Filing of Zexara financing terms",
        "Official disclosure of ZEX royalties",
    ],
)
def test_a_disclosed_counterparty_does_not_own_the_filing(monkeypatch, title):
    monkeypatch.setitem(checkpoints.ISSUERS, "ZEX", "Zexara")
    point = {"what": title}
    assert checkpoints.issuer(point, "FICT") == "FICT"
    assert event_policy.subject(point, "FICT")[1] == "FICT"
    assert event_policy.REPORT not in event_policy.forms_for(point, "FICT", True)
    assert checkpoints.issuer({"what": "Announcement from Zexara"}, "FICT") == "ZEX"
    assert checkpoints.issuer(point | {"issuer": "ZEX"}, "FICT") == "ZEX"


@pytest.mark.parametrize(
    "text",
    [
        "Q3 release due in the fourth quarter of 2035",
        "Expected in Q1 2035, subject to confirmation",
        "Results by Q1 2035",
        "Year-end results during the first quarter of 2035",
        "The report should land in early Q1 2035",
        "Earnings release in the first quarter of 2035",
        "First quarter 2035 semiconductor obligations disclosed with earnings",
        "Q4 results versus Q3 2035",
        "Q2-Q3 2035 results",
        "Q2 and Q3 FY35 results",
        "Zexara reports following Q1 2035",
        "Results compared with first-quarter 2035",
    ],
)
def test_publication_windows_and_comparisons_cannot_supply_the_year(text):
    point = {"what": "Year-end earnings", "when": text}
    assert not checkpoints.fiscal_period(point)
    assert not checkpoints.fiscal_period({"what": text})
    assert "2035" not in event_policy.feed_query(point, "ZEX", True)


@pytest.mark.parametrize(
    "title",
    [
        "Zexara reports first-quarter results. Second-quarter 2035 revenue may grow.",
        "Zexara announces first-quarter earnings and expects second-quarter 2035 sales of $16M.",
        "Zexara reports record results. Costs fell compared with first-quarter 2035.",
        "Zexara reports Q1 results. Second-quarter FY35 revenue outlook rises.",
        "Zexara reports record results compared with first-quarter FY35 earnings.",
    ],
)
def test_an_unrelated_dated_quarter_never_attaches_a_release_to_its_period(title):
    assert not disclosures.report_period(title)
    b = disclosures.Bundle("ZEX", "2035Q2")
    b.add("release", "Zexara", title)
    assert not b.complete("release")


def test_dual_class_name_is_not_itself_a_ticker(monkeypatch):
    monkeypatch.setitem(checkpoints.ISSUERS, "GOOGL", "Googletide")
    assert checkpoints.issuer({"what": "Googletide dividend"}, "GOOG") == "GOOG"
    assert checkpoints.issuer({"what": "GOOGL dividend"}, "GOOG") == "GOOGL"


@pytest.mark.parametrize(
    ("title", "detail", "kind"),
    [
        ("Xeno reports August-quarter results", "", "earnings"),
        ("Net income for three quarters", "Check the official results", "earnings"),
        ("Disclosure of FY2034 earnings", "", "earnings"),
        ("Financing disclosures", "Review after the earnings release", "filing"),
        ("Terms of new leases", "Update at earnings", "filing"),
        ("Project milestones", "Read formal announcements without waiting for earnings.", "filing"),
        ("Xeno copper supply", "Official regulatory documents", "filing"),
        ("Change in the fund structure", "", "filing"),
        ("Civil dispute", "The district court issues its rulings.", "court"),
        ("Customer demand", "Check the court's final documents and earnings.", "court"),
        ("Portfolio composition", "Read results from the ten largest holdings.", "holdings"),
        ("Fund risks", "Review the top 10 index constituents.", "holdings"),
        ("Software defect", "Request independent verification.", "news"),
        ("Change in the investment objective", "", "filing"),
        ("Change to the tracking objective", "", "filing"),
        ("Stock price after the rate cut", "At the time of the Fed statement", ""),
        ("Is the stock closing above $36?", "", "close"),
    ],
)
def test_route_by_the_evidence_requested(title, detail, kind):
    assert checkpoints.kind({"what": title, "when": detail}) == kind


@pytest.mark.parametrize(
    "title",
    [
        "Results of the second clinical trial",
        "July survey results",
        "Quarterly launch schedule",
        "Next quarter's expected copper supply",
        "Revenue forecast for three quarters",
        "Disclosure policy workshop",
        "Personal financial planning",
        "Profiling a startup",
        "New filing cabinets",
        "Retained earnings policy",
        "Long-term earnings power",
        "Worker earnings growth",
        "A report of a financing delay",
        "The team returned to the basketball court",
        "The state may court investors",
        "Independent director appointment",
        "Largest insider holdings",
        "Top ten competitors",
        "Nine largest constituents",
        "Closing above the parking garage",
        "Closing of the acquisition",
        "Review of the tracking objective",
        "Change in the investment team",
    ],
)
def test_nearby_words_alone_do_not_select_a_source(title):
    assert not checkpoints.kind({"what": title})


@pytest.mark.parametrize(
    "point",
    [
        {"what": "Q4 FY35 earnings", "question": "What are margins regardless of the court's decision?"},
        {"what": "Q4 2035 results", "question": "Has the court ruling affected sales?"},
        {"what": "Q4 2035 results", "question": "Do sales support top ten holdings?"},
        {"what": "Product revenue disclosure", "when": "Available with Q4 2035 results."},
        {"what": "Divisional margin disclosures", "when": "Q4 FY2035 earnings release"},
    ],
)
def test_a_financial_report_keeps_its_source_despite_incidental_evidence(point):
    assert checkpoints.kind(point) == "earnings"
    recipe = event_policy.recipe_for(point, "ZEX", True)
    assert "exhibit" in recipe.methods
    assert "court" not in recipe.methods


@pytest.mark.parametrize(
    "title",
    [
        "Merger closing under $71 per share",
        "Private placement closing at or above $16",
        "Store closing over 24 locations",
        "Financing closing above $71 million",
        "Spread closing below 65 basis points",
        "It is closing over 6%",
        "Stock closing above $71.25 per share",
        "Closing above 45 billion",
    ],
)
def test_business_closings_keep_their_news_monitor(title):
    point = {"what": title}
    assert not checkpoints.closing(point)
    assert checkpoints.kind(point) != "close"
    assert event_policy.subject(point, "ZEX")[0] != "market"
    assert event_policy.forms_for(point, "ZEX", True)
    assert event_policy.recipe_for(point, "ZEX", True)
    assert checkpoints.review_time(point, moment(6)) == moment(6)


@pytest.mark.parametrize("subject", ["The stock is", "It was", "ZEX", "Price", "Shares are"])
def test_an_explicit_price_subject_can_close_below_a_line(subject):
    assert checkpoints.closing({"what": f"{subject} closing below $71.25?"})


def test_bis_identification_does_not_use_ordinary_export_data():
    for what in ("US export restrictions", "Bureau of Industry and Security guidance"):
        point = {"what": what}
        assert event_policy.subject(point, "FICT") == ("bis", "FICT")
        assert event_policy.forms_for(point, "FICT", False)[0] == "BIS"
        assert "agency" in event_policy.recipe_for(point, "FICT", False).methods
    for what in ("Exports shrink", "US import restrictions", "UK export restrictions", "Industry survey"):
        assert event_policy.subject({"what": what}, "FICT") == ("news", "FICT")


def test_mixed_language_events_keep_the_original_readings():
    for word in ("核对", "조사", "なに"):
        point = {"what": "Disclosure of terms", "when": f"{word} second quarter of 2034"}
        assert not checkpoints.kind(point)
        assert not checkpoints.fiscal_period(point)
        assert event_policy.subject(point | {"question": "US export restrictions"}, "FICT")[0] == "news"
    assert checkpoints.fiscal_period({"what": "2034年第二季度财报"}) == "2034Q2"


def moment(day, hour=14, minute=20):
    return datetime(2034, 3, day, hour, minute, tzinfo=MARKET_TZ)


@pytest.mark.parametrize(
    "when",
    [
        "Review at 14:20 ET on the first day we can trade.",
        "Decide at 2:20 p.m. ET on our first regular trading day on which we can act.",
        "Use the next 14:20 ET trading-day check.",
        "Check manually at 14:20 on the first actionable day.",
        "The calendar suggests before the open. Decide at the next 14:20 ET check.",
    ],
)
def test_the_first_available_check_can_be_today(when):
    point = {"what": "Earnings", "when": when}
    assert checkpoints.publication_session(point) == (time(14, 20), False, False)
    assert checkpoints.after_publication(point, moment(6, 8)) == moment(6)
    assert checkpoints.after_publication(point, moment(6, 17)) == moment(7)


@pytest.mark.parametrize(
    "when",
    [
        "Review on the next trading day at 14:20 ET.",
        "Check the release at 2:20 pm Eastern on the following business day.",
        "At 14:20 ET on the next trading day, review the release.",
        "At 14:20 ET on the following trading day after the report, decide.",
        "Verify operating margins at 14:20 ET on the next business day.",
        "Results due before the open. Review the release on the next trading day at 14:20 ET.",
    ],
)
def test_a_named_hour_survives_a_day_or_subject_between_the_verb_and_hour(when):
    point = {"what": "Quarterly results", "when": when}
    assert checkpoints.publication_session(point) == (time(14, 20), True, False)
    assert checkpoints.after_publication(point, moment(6, 7)) == moment(7)
    assert checkpoints.after_publication(point, moment(6, 18)) == moment(7)


def test_the_publication_clock_cannot_replace_the_same_day_review():
    point = {"what": "Earnings", "when": "Report before the open. Review the same day at 14:20 ET."}
    assert checkpoints.after_publication(point, moment(6, 7)) == moment(6)
    assert checkpoints.publication_session(point) == (time(14, 20), False, False)


@pytest.mark.parametrize(
    ("day", "due"),
    [
        ("the next day after the call", 7),
        ("the following day after publication", 7),
        ("on the next day after the announcement", 7),
        ("the same day after publication", 6),
        ("that day after the call", 6),
    ],
)
def test_next_and_same_day_remain_distinct_before_after(day, due):
    assert checkpoints.review_time({"when": f"Review at 14:20 ET {day}."}, moment(6, 7)) == moment(due)


@pytest.mark.parametrize(
    "when",
    [
        "Check at 14:20 ET, not the next day.",
        "Review at 14:20 ET rather than the following day.",
        "Review at 14:20 ET instead of the next day.",
        "Review the announcement, which comes after the market close.",
        "Check the release published after the market close.",
        "Check the price at the market close in Tokyo.",
        "Review after the close of the acquisition.",
        "Review after the close in London.",
        "Do not review after the close.",
        "Review the statement published after the close.",
    ],
)
def test_negated_days_and_other_market_closes_do_not_move_the_review(when):
    point = {"what": "Quarterly results", "when": when}
    assert checkpoints.review_time(point, moment(6, 7)) == moment(6, 7)


def test_first_tradable_session_can_be_today():
    point = {"what": "Quarterly results", "when": "Check in the first tradable session."}
    assert checkpoints.publication_session(point) == (None, False, False)
    later = point | {"when": "Review at 14:20 the first full trading day after publication."}
    assert checkpoints.publication_session(later) == (time(14, 20), True, False)
    assert checkpoints.after_publication(later, moment(6, 8)) == moment(7)
    assert checkpoints.publication_session(point | {"when": "Check before next trading day's open."}) == (
        time(9),
        True,
        True,
    )
    uncertain = "Review at 14:20 or 16:20 in the first available session."
    assert checkpoints.publication_session(point | {"when": uncertain}) == (None, False, False)
    assert not checkpoints.publication_session(point | {"what": "Quarterly filings"})


@pytest.mark.parametrize(
    "when",
    [
        "Check immediately. Execute in the first tradable session.",
        "Review at once. Recheck at the next 14:20 ET check.",
        "Sell in the first session after publication.",
        "Do not check at the next 14:20 ET review.",
        "Review at 14:20 or 16:20.",
        "Review at 2:20 pm pt on the first trading day.",
        "Review at 14:20 CEST on the next trading day.",
        "Review at 14:20 KST on the next trading day.",
        "Review at 14:20 IST on the next trading day.",
        "Review at 14:20 Paris time on the next trading day.",
        "Review at 14:20 Taipei time on the next trading day.",
        "Review at 14:20 GMT on the next trading day.",
        "Review at 2:20 pm PT that day.",
        "Review at 14:20 only when the index rises.",
        "Release expected before the open.",
        "Check at 14:20 every trading day.",
        "Review at 14:20. Review at 17:30.",
        "Review at 14:20 ET and check again at 16:45 ET.",
        "Tentative review at 14:20 in the first regular session.",
    ],
)
def test_later_trades_and_ambiguous_clocks_do_not_delay_a_review(when):
    point = {"what": "Earnings", "when": when}
    assert not checkpoints.publication_session(point)
    assert checkpoints.after_publication(point, moment(6, 8)) == moment(6, 8)


def test_relative_review_uses_the_known_release_and_never_the_writing_day():
    due = moment(6, 8)
    same = {"when": "Check at the 2:20 p.m. market review that day."}
    next_day = {"when": "Use the assessment at your 14:20 check the following day."}
    assert checkpoints.review_time(same, due) == moment(6)
    assert checkpoints.review_time(next_day, due) == moment(7)
    assert checkpoints.review_time(same, moment(6, 17)) == moment(6, 17)
    assert checkpoints.review_time(next_day | {"review_at": "2034-03-06 12:00"}, due) == moment(6, 12, 0)
    assert checkpoints.review_time(same, None, written=due) is None
    assert checkpoints.review_time(next_day, None, written=due) is None
    for extra in ("Estimated ", "If confirmed, ", "Tentative "):
        assert checkpoints.review_time({"when": extra + same["when"]}, due) == due
    after = {"when": "Check at 14:20 on the day after publication."}
    assert checkpoints.review_time(after, due) == moment(7)
    trade = {"when": "Check at 14:20 that day and sell the next day."}
    assert checkpoints.review_time(trade, due) == moment(6)
    assert checkpoints.after_publication(trade, due) == moment(6)


def test_an_explicit_twelve_hour_clock_still_needs_a_date_and_zone():
    for clock in ("2:20 pm ET", "2:20 p.m. Eastern time", "14:20 Eastern"):
        point = {"when": f"Review on 2034-03-06 at {clock}."}
        assert checkpoints.review_time(point, None, written=moment(4)) == moment(6)
    for clock in ("2:20 pm", "14:20 p.m. Eastern", "2:20 p.m. PST", "14:20 ET if confirmed"):
        point = {"when": f"Review on 2034-03-06 at {clock}."}
        assert checkpoints.review_time(point, None, written=moment(4)) is None


def test_reviewing_fills_at_the_close_does_not_require_a_closing_price():
    point = {"when": "Check unfilled tickets at the US market close."}
    assert not checkpoints.closing(point)
    assert checkpoints.review_time(point, moment(6)) == moment(6, 16, 5)
    assert checkpoints.review_time({"when": "Do not check at market close."}, moment(6)) == moment(6)
    assert checkpoints.review_time({"when": "Check at the close of the merger."}, moment(6)) == moment(6)


@pytest.mark.parametrize(
    "private",
    [
        "your Xeno holdings",
        "our unprotected lots",
        "you still hold Xeno",
        "I'm long Xeno",
        "you are holding Xeno",
        "your IRA",
        "I have invested",
        "the reader's current cash",
        "she bought 42 lots",
        "43 sh",
        "your trial purchase",
        "your second entry",
        "after your entry",
        "first fill",
        "confirm your trades",
        "your review for trimming",
        "entry range",
        "your selling level",
        "the trailing stop",
        "your full exit",
        "unfilled tickets",
        "your per-share cost",
        "your average purchase price",
        "holding size",
        "broker number",
        "bought at 9",
        "your open positions",
        "you paid 37.60 each",
        "the reader paid 95",
        "your average is 17",
        "average of 19.50",
        "purchased 32",
        "purchased 32 at 71.50",
        "acquired at 92",
        "the remaining 72",
        "33 calls",
        "your calls",
        "your puts",
        "your options",
        "your 401(k)",
        "your Roth",
        "your unrealized gain",
        "7,600 in cash",
    ],
)
def test_trade_details_never_supply_words_or_dockets_to_a_search(private):
    words = f"Violetstone {private}"
    assert event_policy.personal(words)
    point = {"what": words, "question": words, "when": f"{words} 1:33-cv-04129"}
    point["discovery"] = f"news,search|900|{words}"
    assert not event_policy.hinted(point)
    recipe = event_policy.recipe_for(point, "FICT", True)
    assert "violetstone" not in recipe.query.lower()
    assert "04129" not in recipe.query


@pytest.mark.parametrize(
    "public",
    [
        "Xeno ETF holdings report",
        "Top ten holdings of a fund",
        "Share count after the merger",
        "Strong cash flow",
        "Investor conference",
        "The longest session",
        "The holding company",
        "Retirement funds industry analysis",
        "Accounts receivable",
        "Unit economics",
        "Annual report",
        "Group positions on emissions",
        "Xeno confirms deliveries",
        "Earnings call",
        "Court order",
        "Average selling price",
        "Fund flows",
        "First quarter revenue",
        "High entry barriers",
        "New product range",
        "Selling prices",
        "Export restrictions",
        "Lease costs",
        "Lower cost of goods sold",
        "Engine testing stopped",
        "Target market",
        "Long term capital spending",
        "Investments in fixed assets",
        "Patent trial",
        "Cancellation of production contracts",
        "New orders data",
        "Forced sale by a supplier",
        "Our Valley Hospital",
        "First sale of a Zexara product",
        "Purchase price of the acquisition",
        "Planned purchase of Zexara tools",
        "Xeno sold 21,300 vehicles",
        "Customer acquisition cost",
        "Open orders at Xeno",
        "After entry into the Japanese market",
        "Entry level models",
        "Full exit from Europe",
        "Regulator lifts the stop",
        "We still own the factory, says Zexara CEO",
        "Existing holdings of the fund",
        "Hold 26 basis points",
        "Xeno purchased 130 machines",
        "Q4 guidance for Xeno",
        "Two production sites changed hands",
        "Investment in new machinery",
    ],
)
def test_public_company_metrics_are_not_trade_details(public):
    assert not event_policy.personal(public)


@pytest.mark.parametrize(
    "query",
    [
        "Zexara first sale",
        "Zexara acquisition purchase price",
        "Zexara open orders",
        "Zexara first fill",
        "Zexara broker number",
    ],
)
def test_an_english_discovery_hint_on_a_chinese_plan_keeps_the_original_rules(query):
    for event in ({"what": "新设备"}, {"what": "Factory", "outcomes": [{"label": "发布"}]}):
        point = event | {"discovery": f"news,search|900|{query}"}
        assert event_policy.hinted(point) == query
        recipe = event_policy.recipe_for(point, "ZEX", True)
        assert (recipe.query, recipe.interval, recipe.methods) == (query, 900, ["news", "search"])
    assert not event_policy.hinted({"what": "设备", "discovery": "news,search|900|my holdings"})


def test_english_company_business_is_searched_while_reader_details_are_withheld():
    point = {"what": "First sale of Xeno equipment"}
    assert "First sale" in event_policy.recipe_for(point, "ZEX", True).query
    query = "Zexara purchased 51 at 23.40"
    point["discovery"] = f"news,search|900|{query}"
    assert query not in event_policy.recipe_for(point, "ZEX", True).query
    assert event_policy.recipe_for(point, "ZEX", True).interval == 1800
    assert "Roth" not in event_policy.recipe_for({"what": "Zexara your Roth calls expire"}, "ZEX", True).query
    payment = "Paid 48.75 for 612 units"
    assert not event_policy.hinted({"what": "Zexara update", "discovery": f"news,search|900|{payment}"})
    assert not event_policy.personal(payment)
    assert event_policy.personal("You " + payment)
    text = event_policy.recipe_for({"what": payment}, "ZEX", True).query
    assert "48" not in text and "612" not in text


def test_long_decimal_runs_are_not_share_counts_and_do_not_hide_later_counts():
    decimals = "2.2" * 6700
    assert not event_policy.personal(decimals)
    assert event_policy.personal(f"{decimals} followed by 38 calls")


def flow_point():
    return {
        "what": "ETF net flows",
        "when": "If the report is missing at this review, stay in cash.",
        "at": "2034-05-08",
        "outcomes": [
            {
                "evidence": "FICT net flow data for either day is missing at this review.",
                "then": "Remain flat and place no buy orders.",
            },
            {"evidence": "FICT net flows are positive on both days."},
        ],
    }


def test_explicit_no_buy_at_a_missing_flow_deadline():
    point = flow_point()
    assert checkpoints.missing_flow_rule(point, "FICT")
    point["when"] = "Read fund flows. A missing figure at this check halts the entry."
    point["outcomes"][0] = {
        "evidence": (
            "FICT daily net flow is nonpositive on either May 5 or 8, or either day's report "
            "is missing at this check, or the closing price is no higher than $41."
        ),
        "then": "Pause the entry, stay in cash and place no buy orders.",
    }
    point["outcomes"][1]["evidence"] = (
        "FICT daily net flows above zero on both May 5 and 8, and the closing price is above $41."
    )
    assert checkpoints.missing_flow_rule(point, "FICT")
    assert not checkpoints.missing_flow_rule(point, "OTHER")
    assert not checkpoints.missing_flow_rule(point | {"issuer": "OTHER"}, "FICT")
    assert not checkpoints.missing_flow_rule(point | {"at": None}, "FICT")
    assert not checkpoints.missing_flow_rule(point | {"what": "Operating cash flows", "when": ""}, "FICT")
    assert not checkpoints.missing_flow_rule(point | {"outcomes": point["outcomes"][::-1]}, "FICT")
    point["outcomes"][1]["evidence"] = "FICT daily net flows above zero on both May 4 and 5."
    assert not checkpoints.missing_flow_rule(point, "FICT")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("when", "Wait for the revised report."),
        ("when", "Pause entry on missing data, unless the issuer supplies an update."),
        ("when", "No missing figure at this review halts a purchase."),
        ("when", "If the report is missing next week, stay in cash."),
        ("when", "Wait a day. If the figure is missing at this review, stay in cash."),
        ("when", "Check again tomorrow. If the report is missing at this check, stay in cash."),
        ("when", "If missing, buy half. If the report is missing at this review, stay in cash."),
        ("when", "Defer any decision. If the report is missing at this review, stay in cash."),
        ("evidence", "FICT net flow data for either day is missing at the next review."),
        ("evidence", "FICT net flow data for either day is missing at this review and volume falls."),
        ("evidence", "FICT net flow data for either day is not missing at this review."),
        ("evidence", "FICT net flow is negative on both days."),
        ("evidence", "OTHER net flow data for either day is missing at this review."),
        ("then", "Stay in cash but cancel all tickets."),
        ("then", "Stay out and sell the rest."),
        ("then", "Place no buy orders until tomorrow."),
        ("then", "Pause the entry unless the call is positive."),
        ("then", "Buy on confirmation."),
        ("second", "OTHER net flows are positive on both days."),
        ("second", "FICT net flows are positive on the second day."),
        ("second", "It is not true that FICT net flows are positive on both days."),
        ("second", "FICT net flows are positive on both days and the close is above $87."),
        ("second", "FICT net flows are positive on both days or the index rises."),
        ("second", "No evidence that FICT net flows are positive on both days."),
        ("second", "It is unlikely FICT net flows are positive on both days."),
        ("second", "Neither report shows FICT net flows are positive on both days."),
        ("second", "FICT net flows are positive on both March 1 and 2."),
    ],
)
def test_a_missing_report_cannot_substitute_for_another_condition(field, value):
    point = flow_point()
    if field == "when":
        point[field] = value
    elif field == "second":
        point["outcomes"][1]["evidence"] = value
    else:
        point["outcomes"][0][field] = value
    assert not checkpoints.missing_flow_rule(point, "FICT")


def test_flow_deadline_requires_the_exact_fund_dates_and_price():
    point = flow_point()
    assert not checkpoints.missing_flow_rule(point | {"what": "ELSE ETF net flows"}, "FICT")
    assert not checkpoints.missing_flow_rule(point | {"question": "What if delayed unless revised?"}, "FICT")
    negative, positive = point["outcomes"]
    negative["evidence"] = (
        "FICT net flow is nonpositive on either March 1 or 2, or "
        "data for either day are missing at this review."
    )
    positive["evidence"] = "FICT net flows are positive on both March 1 and 26."
    assert not checkpoints.missing_flow_rule(point, "FICT")
    positive["evidence"] = "FICT net flows are positive on both March 1 and 2."
    assert checkpoints.missing_flow_rule(point, "FICT")
    negative["evidence"] = negative["evidence"][:-1] + ", or the March 2 close is at or below $45."
    positive["evidence"] = positive["evidence"][:-1] + ", and the March 2 close is above $46."
    assert not checkpoints.missing_flow_rule(point, "FICT")
    positive["evidence"] = positive["evidence"].replace("$46", "$45")
    assert checkpoints.missing_flow_rule(point, "FICT")
    negative["evidence"] = negative["evidence"].replace("March 2 close", "March 3 close")
    assert not checkpoints.missing_flow_rule(point, "FICT")


@pytest.mark.parametrize(
    ("release", "period"),
    [
        ("Zexara reports Q1 results. Q2 FY2035 revenue outlook rises.", "2035Q2"),
        ("Zexara FY34Q2 presentation. Third-quarter FY34 earnings are due in August.", "2034Q2"),
        ("Zexara reports record results compared with Q1 FY2035.", "2035Q1"),
        ("Second-quarter fiscal 2034 results. Management expects Q3 FY2034 margin to rise.", "2034Q3"),
    ],
)
def test_existing_periods_take_precedence_even_when_they_describe_a_comparison(release, period):
    assert disclosures.report_period(release) == period


def test_undated_or_prospective_headlines_do_not_fill_a_missing_period():
    assert not disclosures.report_period("Estimate for the second-quarter launch.")
    assert not disclosures.report_period("Outlook for the second-quarter 2034.")


@pytest.mark.parametrize(
    "need",
    [
        "Next quarter NAND bit shipments fall sequentially.",
        "NAND bit volume falls q/q next quarter.",
        "In the next fiscal quarter, NAND shipments in bits will be down quarter on quarter.",
        "Management expects NAND bit shipments to drop quarter-over-quarter next quarter.",
        "Next quarter, either NAND ASP or NAND bit shipments will decline sequentially.",
        "Next quarter NAND prices fall qoq or NAND bit shipments fall qoq.",
    ],
)
def test_bit_volume_can_be_a_standalone_alternative(need):
    assert disclosures.independent_volume_decline(need)


@pytest.mark.parametrize(
    "need",
    [
        "Next quarter NAND unit shipments fall sequentially.",
        "Next quarter NAND bit shipments fall year over year.",
        "This quarter NAND bit shipments fall sequentially.",
        "NAND bit shipments are down sequentially.",
        "Next quarter NAND bit shipments will decline.",
        "Next quarter DRAM bit shipments fall sequentially.",
        "Next quarter NAND bit shipments may fall sequentially.",
        "Next quarter NAND bit shipments do not fall sequentially.",
        "Next quarter NAND bit shipments decline sequentially by 9%.",
        "Next quarter NAND ASP and NAND bit shipments fall sequentially.",
        "Next quarter NAND ASP falls q/q unless NAND bit shipments fall q/q.",
        "Next quarter NAND bit shipments fall sequentially if orders shrink.",
        "核对 Next quarter NAND bit shipments fall sequentially.",
    ],
)
def test_a_direction_cannot_clear_a_more_specific_test(need):
    assert not disclosures.independent_volume_decline(need)


def test_only_the_specific_forecast_in_the_quote_establishes_the_decline():
    need = "Next quarter NAND bit shipments fall sequentially."
    point = {"what": "Earnings", "outcomes": [{"key": "a", "evidence": need}]}

    def missing(quote, other=""):
        bundle = disclosures.Bundle("XENO", "2034Q2")
        bundle.add("release", "Xeno", quote + " " + other, title="Q2 FY2034 results")
        bundle.finish(point)
        return bundle.supported(point, "a", [{"ref": "D1", "quote": quote}])

    forecast = "We expect NAND bit shipments to fall sequentially next quarter."
    assert not missing(forecast)
    assert not missing(forecast, "Higher NAND bit shipments were recorded last quarter.")
    assert not missing(forecast, "Next quarter, NAND prices will rise.")
    assert missing(forecast, "Next quarter NAND bit shipments will rise.")
    assert missing(forecast, "Higher NAND bit shipments are expected next quarter.")
    assert missing(forecast, "NAND bits are expected to grow next quarter.")
    assert missing(forecast, "Flat NAND bit volume is our forecast for next quarter.")
    assert missing("Next quarter NAND ASP will be down sequentially.")
    assert missing("Next quarter NAND bit shipments or NAND ASP will be down sequentially.")
    assert missing("Next quarter NAND bit shipments will fall.", forecast)
    assert missing("Next quarter NAND bit shipments may fall sequentially.")


# The third column records the result from 41535c1a. A date alone is not a fiscal quarter.
_RELEASES = [
    (
        "Zexara reports {ordinal} quarter fiscal 2034 results",
        "Zexara today posted record orders of 42 million crowns for the period ended {end}.",
        "{period}",
    ),
    (
        "Zexara reports {ordinal} quarter results",
        "Zexara announced financial results for its fiscal 2034 {ordinal} quarter ended {end}.",
        "{period}",
    ),
    (
        "Zephyrquill announces {ordinal} quarter results",
        "Sales for the {ordinal} quarter of 2034 rose 17 percent on improved plant utilization.",
        "{period}",
    ),
    (
        "Zephyrquill Q{q} Earnings Call",
        "Welcome to the Zephyrquill {ordinal} quarter 2034 earnings conference call.",
        "{period}",
    ),
    (
        "Violetstone announces Q{q} FY2034 results",
        "The board has approved a distribution of 17 cents for each ordinary share.",
        "{period}",
    ),
    (
        "Zexara fiscal 2034 {ordinal} quarter highlights",
        "Management expects Q{next_q} FY{next_year} operating income to exceed 63 million crowns.",
        "{period}",
    ),
    (
        "Zephyrquill releases {ordinal} fiscal quarter of 2034 results",
        "Operating costs declined by 37 million crowns from the {ordinal} quarter of 2033.",
        "{period}",
    ),
    (
        "Violetstone issues 2034 Q{q} shareholder letter",
        "The installation backlog grew by 14 percent relative to Q{q} FY2033.",
        "{period}",
    ),
    (
        "Zexara announces operating results for the three months ended {end}",
        "The board will review the results at its next scheduled meeting.",
        "",
    ),
    (
        "Violetstone reports {ordinal}-quarter fiscal year 2034 results",
        "Gross profit reached 84 million crowns following the opening of two plants.",
        "",
    ),
    (
        "Zephyrquill posts {ordinal}-quarter 2034 financial results",
        "The company shipped 37 new machines, up from 29 a year ago.",
        "",
    ),
    ("Zexara posts Q{q}FY34 earnings", "Zexara expects to launch its first orbital sensor next quarter.", ""),
]


@pytest.mark.parametrize(("title", "opening", "baseline"), _RELEASES)
@pytest.mark.parametrize(
    ("q", "ordinal", "end"),
    [
        (1, "first", "March 31, 2034"),
        (2, "second", "June 30, 2034"),
        (3, "third", "September 30, 2034"),
        (4, "fourth", "December 31, 2034"),
    ],
)
def test_original_release_periods_are_preserved_before_filling_gaps(
    title, opening, baseline, q, ordinal, end
):
    period = f"2034Q{q}"
    release = f"{title}. {opening}".format(
        q=q, ordinal=ordinal, end=end, next_q=q % 4 + 1, next_year=2034 + (q == 4)
    )
    old = baseline.format(period=period)
    expected = old or ("" if "three months ended" in title else period)
    assert disclosures.report_period(release) == expected


@pytest.mark.parametrize("what", ["第三季度财报", "Third quarter earnings"])
def test_an_undated_headline_does_not_hide_the_period_in_the_body(what):
    point = {"what": what, "fiscal_period": "2034Q3"}
    bundle = disclosures.Bundle("ZEX", checkpoints.fiscal_period(point))
    bundle.add(
        "release",
        "Zexara",
        "Zexara released financial results for its fiscal 2034 third quarter ended June 24, 2034.",
        title="Zexara reports third quarter results",
    )
    bundle.finish(point)
    assert bundle.complete("release")


@pytest.fixture
def session_reader():
    async def intraday_calendar(start, end):
        return [(moment(d, 9, 30).timestamp(), moment(d, 16, 0).timestamp()) for d in (6, 7)]

    async def shared(key, seconds, read):
        return await read()

    history = SimpleNamespace(intraday_calendar=intraday_calendar)
    app = SimpleNamespace(research=SimpleNamespace(history=history))
    return QuarterReader(SimpleNamespace(app=app, shared=shared))


@pytest.mark.parametrize(
    ("when", "hour", "minute"),
    [
        ("Review at 2 p.m. ET on the next trading day.", 14, 0),
        ("Review at 2 pm ET on the next trading day.", 14, 0),
        ("Review at 14:20 or 16:20 on the next trading day.", 9, 30),
        ("Review on the next trading day instead of the same day.", 9, 30),
        ("Read the call at 17:00 ET; review on the next trading day.", 9, 30),
        ("Review at 2 pm on the next trading day.", 14, 0),
        ("Decide around 14:20 ET the next trading day.", 9, 30),
        ("Review around 14:20 on the next trading day.", 9, 30),
        ("Review by 14:20 ET on the next trading day.", 9, 30),
        ("Review on the next trading day, not the same day.", 9, 30),
        ("Review after the call, on the next trading day at 14:20 ET.", 14, 20),
        ("At 14:20 ET on the day after the report, review it.", 14, 20),
        ("Results are due at 16:05 ET, review on the next trading day.", 9, 30),
        ("The report comes out at 16:05 ET, review the next trading day.", 9, 30),
        ("Management speaks at 17:00 ET, decide on the next trading day.", 9, 30),
        ("Read the call at 17:00 ET; decide on the next trading day.", 9, 30),
        ("Review figures released at 14:20 ET the next trading day.", 9, 30),
        ("Review it the next trading day at 14:20 p.m.", 9, 30),
        ("Results are due at 16:05 ET, review at 2 pm the next trading day.", 14, 0),
        ("Read the call at 17:00 ET; decide at 2 pm the next trading day.", 14, 0),
        ("Review at 14:20 ET on the next trading day.", 14, 20),
        ("Review the release and read the call at 17:00 ET; decide the next trading day.", 9, 30),
        ("Check the headline at 16:05 ET; decide on the next trading day.", 9, 30),
        ("Review the headline at 16:05 ET and decide the next trading day.", 9, 30),
        ("Review at 13:00 ET, after the 08:00 release. Review at 14:20 ET the next trading day.", 14, 20),
        ("Review the note at 12:40 ET and decide the following day at 15:10 ET.", 15, 10),
        ("Review the note at 12:40 ET, then decide the following day.", 9, 30),
        ("Check immediately. Review on the next trading day.", 9, 30),
    ],
)
@pytest.mark.asyncio
async def test_review_on_a_later_session_never_falls_back_to_publication(session_reader, when, hour, minute):
    published = moment(6, 7, 0)
    point = {"what": "Quarterly results", "when": when}
    session = checkpoints.publication_session(point)
    assert session
    assert await session_reader.session_time(published, *session) == moment(7, hour, minute)
    assert checkpoints.review_time(point, published) == moment(7, hour, minute)


@pytest.mark.parametrize(
    "when",
    [
        "Review after the close.",
        "Decide after the close.",
        "Review the price after the close.",
        "Check after the regular close.",
    ],
)
def test_unqualified_close_refers_to_the_regular_market(when):
    point = {"what": "Quarterly results", "when": when}
    assert checkpoints.review_time(point, moment(6, 8)) == moment(6, 16, 5)
    assert checkpoints.review_time(point, moment(6, 18)) == moment(6, 18)


def test_stated_day_and_clock_do_not_override_a_confirmed_appointment():
    when = "Review at 2 p.m. ET that day."
    assert checkpoints.review_time({"when": when}, moment(6, 8)) == moment(6, 14, 0)
    later = {"when": "Review at 14:20 ET on the next trading day."}
    assert checkpoints.review_time(later, moment(10, 8)) == moment(13)
    assert checkpoints.review_time(later | {"review_at": "2034-03-08 15:25"}, moment(6)) == moment(8, 15, 25)
    assert checkpoints.review_time(later, None, written=moment(6)) is None


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("FOMC decision after the earnings call", "fed"),
        ("Fed decision before Q2 2034 results", "fed"),
        ("CPI and Q2 earnings season", "cpi"),
        ("Nonfarm payrolls and the Q2 results", "jobs"),
        ("PCE release and Q4 earnings report", "pce"),
        ("FOMC minutes following quarterly results", "minutes"),
        ("Zexara earnings call on retail pricing", "earnings"),
    ],
)
def test_macro_sources_take_precedence_over_incidental_results(title, expected):
    point = {"what": title}
    assert checkpoints.kind(point) == expected
    assert event_policy.subject(point, "ZEX")[0] == expected


@pytest.mark.parametrize(
    "title",
    [
        "Announcement by Zexara partners",
        "Disclosure by Zexara's supplier",
        "Announcement by Zexara suppliers on capacity",
        "Disclosure from Zexara customers",
        "Filing from ZEX’s lawyers",
        "Announcement from ZEX and its partners",
    ],
)
def test_affiliates_of_a_named_company_do_not_identify_it_as_the_issuer(title, monkeypatch):
    monkeypatch.setitem(checkpoints.ISSUERS, "ZEX", "Zexara")
    assert checkpoints.issuer({"what": title}, "FICT") == "FICT"
    for suffix in ("", " on capacity", " about debt", " regarding assets", " that costs fell", ": debt"):
        assert checkpoints.issuer({"what": "Announcement by Zexara" + suffix}, "FICT") == "ZEX"
    assert checkpoints.issuer({"what": "Zexara trading update"}, "FICT") == "ZEX"


@pytest.mark.parametrize(
    "query",
    [
        "Xeno holding 1,200 through earnings",
        "Xeno bought 40 last May",
        "Xeno 1,200 at 41.20",
        "Xeno in at 41.20",
        "Xeno we hold 40 since May",
        "Xeno trim 40 at 55",
        "Xeno averages 41.20",
        "Xeno margin call at 30",
        "Xeno Roth IRA",
        "Xeno Roth",
        "Xeno IRA",
        "Xeno 401(k)",
        "Xeno long 32",
        "Xeno average near 2034.20",
        "Xeno sold 500,000 vehicles",
        "Xeno avg 41.20",
        "Xeno 41.20 basis",
        "Xeno entry 41.20",
        "Xeno 41.20 breakeven",
        "Xeno half 41.20",
        "Xeno owned 40",
        "Xeno buying 40",
        "Xeno selling 40",
        "Xeno reduce 40",
        "Xeno stake 1,200",
        "1,200 Xeno through earnings",
        "Xeno 12% weight",
        "Xeno exposure 12%",
        "Xeno down 12%",
        "Xeno 5k cash",
        "Xeno 45 strike May",
        "Xeno 41.20 break-even",
        "Xeno 2.7K cash",
        "Xeno stake: 14k",
        "Xeno revenue down 35% stake 500",
        "Xeno 5k cash and 25 basis points",
    ],
)
def test_a_verbatim_search_hint_cannot_export_numbers_or_retirement_details(query):
    event = {"what": "Factory upgrade"}
    hint = {"discovery": f"news,search|900|{query}"}
    assert not event_policy.hinted(event | hint)
    assert event_policy.recipe_for(event | hint, "XENO", True) == event_policy.recipe_for(event, "XENO", True)
    assert event_policy.hinted({"what": "改造", **hint}) == query


@pytest.mark.parametrize(
    "query",
    [
        "Xeno at Q3 FY2034",
        "Xeno last 10-Q",
        "Xeno last 8-K",
        "Xeno 1:33-cv-04129 last ruling",
        "Xeno last 2034 update",
        "Xeno target market",
        "Xeno opens 82 factories",
        "Xeno latest K123456",
    ],
)
def test_public_identifiers_are_not_trade_sizes(query):
    assert event_policy.hinted({"what": "Factory upgrade", "discovery": f"news,search|900|{query}"}) == query


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Q4 2034 and full-year results", "2034Q4"),
        ("Q2 2034 quarterly results", "2034Q2"),
        ("Q2 2034 revenue and margin", "2034Q2"),
        ("Q4 2034 and the full year earnings", "2034Q4"),
        ("Q4 2034 and full-year estimates", ""),
        ("Q4 2034 revenue forecast", ""),
        ("Q2 2034 margin guidance", ""),
        ("Q2 2034 revenue and margin outlook", ""),
        ("Q2 2034 and Q3 2034 results", ""),
        ("Q2 2034 and planned expansion", ""),
    ],
)
def test_periods_in_financial_titles_and_forecasts(title, expected):
    assert checkpoints.fiscal_period({"what": title}) == expected


def test_period_scan_is_bounded_but_does_not_truncate_mixed_language_events():
    prefix = "background " * 200
    assert not checkpoints.fiscal_period({"what": prefix + "Q4 2034 results"})
    assert checkpoints.fiscal_period({"what": prefix + "2034年第四季度财报"}) == "2034Q4"


@pytest.mark.parametrize(
    ("title", "when", "kind"),
    [
        ("Segment disclosure", "Q3 earnings report after the close", "earnings"),
        ("Segment revenue disclosure", "With the August earnings release", "earnings"),
        ("Segment disclosure", "Before Q3 earnings report", "filing"),
        ("Segment disclosure", "After the August earnings release", "filing"),
        ("Segment disclosure", "Not with the August earnings release", "filing"),
        ("Segment disclosure", "With clinical trial results", "filing"),
        ("Segment disclosure", "With earnings estimates", "filing"),
        ("Segment disclosure", "With Q3 2034 earnings", "earnings"),
        ("Segment disclosure", "With third-quarter 2034 financial results", "earnings"),
        ("Backlog disclosures", "In the next quarterly results", "earnings"),
        ("Backlog disclosures", "Before the next quarterly results", "filing"),
        ("Backlog disclosures", "In the next quarterly survey", "filing"),
        ("Segment disclosure", "After the third-quarter 2034 financial results", "filing"),
        ("Segment disclosure", "Not with Q3 2034 earnings", "filing"),
        ("Segment disclosure", "With Q3 2034 earnings estimates", "filing"),
        ("Segment disclosure", "With Q3 2034 clinical results", "filing"),
    ],
)
def test_segment_disclosure_requires_an_accompanying_financial_report(title, when, kind):
    assert checkpoints.kind({"what": title, "when": when}) == kind


@pytest.mark.parametrize(
    ("title", "keyword"),
    [
        ("Xeno wins 5 contracts", "contracts"),
        ("Two contracts with the Pentagon", "contracts"),
        ("Xeno paid 40 million fine", "million"),
        ("Remaining 6 lawsuits", "lawsuits"),
        ("Our price increases, says Xeno", "price"),
        ("Our sales doubled", "sales"),
        ("Two contracts awarded. Executive calls for higher rates.", "contracts"),
        ("Average of 41% growth", "growth"),
        ("Xeno paid 18 billion yuan", "billion"),
        ("Our profit rises", "profit"),
        ("Cost of 74 permits", "permits"),
        ("Average of 29 deliveries", "deliveries"),
    ],
)
def test_company_business_stays_in_searches(title, keyword):
    assert not event_policy.personal(title)
    assert keyword in event_policy.recipe_for({"what": title}, "XENO", True).query.lower()


@pytest.mark.parametrize(
    "text",
    [
        "Your price",
        "the reader's profit",
        "Your sale",
        "You paid 41.20",
        "Xeno paid 41.20",
        "Remaining 12 at 31",
        "cost of 51.20",
        "Two contracts with strike 7",
        "5 contracts expire tomorrow",
        "5 option contracts",
        "5 contracts in puts",
    ],
)
def test_reader_costs_and_derivatives_remain_private(text):
    assert event_policy.personal(text)


@pytest.mark.parametrize(
    "when",
    [
        "Review on the next trading day if it lands after the close.",
        "If published after 14:20 ET, review on the next trading day.",
        "Review at 13:40 ET on the next trading day unless delayed.",
        "Decide at 12:35 on the next trading day provided the filing arrives.",
        "Review at 16:00 ET on the next trading day.",
        "Review at 17:00 ET on the next trading day.",
        "Check at 08:45 ET on the next trading day.",
    ],
)
@pytest.mark.asyncio
async def test_conditions_and_unusable_hours_do_not_lose_the_next_session(session_reader, when):
    point = {"what": "Quarterly results", "when": when}
    session = checkpoints.publication_session(point)
    assert session == (None, True, False)
    assert await session_reader.session_time(moment(6, 16, 10), *session) == moment(7, 9, 30)


@pytest.mark.parametrize(
    ("when", "hour", "minute"),
    [
        ("Decide on release and trade the next trading day.", 8, 0),
        ("Decide on release, then buy the next trading day.", 8, 0),
        ("Review on release. Act the next trading day.", 8, 0),
        ("Review at release. The next day is a holiday.", 8, 0),
        ("Review at 14:20 ET on release day, with orders the next trading day.", 14, 20),
        ("Review at 14:20 ET on release day and sell the next day.", 14, 20),
        ("Review on release, trade the following day.", 8, 0),
        ("Decide on release, then act the next business day.", 8, 0),
        ("Review at release, with orders on the next day.", 8, 0),
        ("Review on release. The company reports again the next day.", 8, 0),
        ("Decide on release; buy on the next day.", 8, 0),
        ("Check immediately and sell on the next trading day.", 8, 0),
        ("Review at 14:20 ET if the results are final.", 8, 0),
        ("If posted after 14:20 ET, decide when released.", 8, 0),
        ("Check at 14:20 ET unless the call is delayed.", 8, 0),
        ("Check and act at 10:45 on release day.", 10, 45),
        ("Check on release and act at 10:45 the next day.", 8, 0),
        ("Check that day if open, otherwise the following day.", 8, 0),
        ("Check immediately. The next day brings a review of supplier terms.", 8, 0),
    ],
)
def test_dates_on_trades_or_unrelated_clauses_cannot_delay_dated_reviews(when, hour, minute):
    point = {"what": "Quarterly results", "when": when}
    assert checkpoints.review_time(point, moment(6, 8, 0)) == moment(6, hour, minute)
    session = checkpoints.publication_session(point)
    assert not session or not session[1]


@pytest.mark.parametrize(
    ("title", "when", "expected"),
    [
        ("Q2 2034 earnings", "Same day as the FOMC decision", "earnings"),
        ("Q2 2034 results", "CPI is due the same morning", "earnings"),
        ("Quarterly results", "After the Fed decision at 14:00 ET", "earnings"),
        ("Second-quarter 2034 earnings call", "The jobs report is the day before", "earnings"),
        ("Q3 earnings release", "Before the PCE update", "earnings"),
        ("Q2 2034 earnings and the Fed statement", "After the call", "fed"),
        ("Q3 earnings and CPI", "During August", "cpi"),
        ("PCE before the earnings release", "During August", "pce"),
        ("FOMC minutes after Q2 earnings", "After the close", "minutes"),
        ("Unemployment rate ahead of the Q2 earnings call", "Tuesday", "jobs"),
    ],
)
def test_only_macro_words_in_a_report_title_override_the_report(title, when, expected):
    point = {"what": title, "when": when}
    assert checkpoints.kind(point) == expected
    assert event_policy.subject(point, "XENO")[0] == expected


@pytest.mark.parametrize(
    "query",
    [
        "Xeno wins 19 contracts through competitive bidding",
        "Xeno government contracts through FY2034",
        "Xeno 3 contracts include cash incentives",
        "Xeno 4 contracts for entry gates",
        "Xeno revenue 7 billion first half",
        "Xeno 11 percent revenue growth through June",
        "Xeno down payment rules for 16 stores",
        "Xeno cash flow increases 24%",
        "Xeno sells 24k pumps through distributors",
        "Xeno 37 machine deliveries in first half",
        "Xeno product sales through July",
        "Xeno 43% volume growth despite inventory draw down",
        "Xeno half year guidance raised 17 percent",
        "Xeno cash flow guidance raised 8%",
        "Xeno exposure guidance for FY2034",
        "Xeno stake in refinery project guidance",
        "Xeno entry barriers under Section 227",
        "Xeno Rule 137 exposure limits",
        "Xeno 6 compliance filings through June",
        "Xeno cross border cash reporting regulation",
        "Xeno phase 3 study on radiation exposure",
        "Xeno phase 2 trial cash reimbursement",
        "Xeno study entry criteria for 83 volunteers",
        "Xeno 18 sites through clinical network",
        "Xeno average selling prices",
        "Xeno signs 21 cash management contracts",
        "Xeno revenue growth of 9% through May",
        "Xeno revenue down 11%",
        "Xeno product deliveries down 31%",
        "Xeno regulation 83 cash transaction limits",
        "Xeno enrollment exceeds 78 through April",
        "Xeno operating margin rises 17 basis points",
    ],
)
def test_public_business_hints_keep_unrelated_counts_and_common_words(query):
    point = {"what": "Business update", "discovery": f"news,search|900|{query}"}
    assert event_policy.hinted(point) == query
    assert event_policy.recipe_for(point, "XENO", True).query == query
