"""Bilingual, fictional plans. A phrase can require review but cannot authorise an order."""

from datetime import datetime
from types import SimpleNamespace

import pytest

from advisor import checkpoint_evidence, closing_stop, event_policy, event_watch, watch_draft
from advisor.analytics import checkpoints, market_checks, plan, position_checks, sale_words
from advisor.analytics.disclosures import Bundle
from advisor.checkpoint_reviews import BY_PERSON, Reviews
from advisor.event_consistency import event_problems
from advisor.exit_consistency import exit_problems
from advisor.util import MARKET_TZ


def blocked(text, kind="stop", *, basis="touch", after=(), field="why", pct=25):
    row = dict(id="s1", price=95, why=text if field == "why" else "", basis=basis, after=after, sell_pct=pct)
    if kind == "buy":
        return bool(exit_problems({"stance": "buy"}, {}, {"entries": [row]}))
    if kind == "sell":
        return bool(exit_problems({}, {}, {"later": {"sells": [row | {"after": ["c1.a"]}]}}))
    written = {"stop": row} if kind == "stop" else {"targets": [row]}
    judgment = {
        "if_wrong": {"exit_condition": text if field == "condition" else ""},
        "action": {"holders": text if field == "holders" else ""},
    }
    return bool(exit_problems(judgment, {}, written))


@pytest.mark.parametrize(
    ("zh", "en", "kwargs"),
    [
        ("收盘低于95美元清仓", "Exit if the closing price is below 95 dollars.", {"field": "condition"}),
        (
            "仅退出交易仓，保留底仓",
            "Sell the trading lot if it closes below $95, keep the core position.",
            {},
        ),
        ("不卖底仓", "Do not sell the core position.", {"kind": "sell"}),
        ("保留长期仓", "The long-term holdings remain untouched.", {"kind": "sell"}),
        ("只卖这一批", "Exit only this tranche.", {}),
        ("须人工确认", "Wait for the reader's approval.", {"kind": "sell"}),
        ("不得自动卖出", "Never sell automatically.", {}),
        ("仅提醒", "Review only.", {}),
        ("卖出可卖持仓的25%", "Sell 25% of the available shares.", {"kind": "target"}),
        ("卖出可卖持仓的25%", "Reduce by one-quarter of the sellable position.", {"kind": "sell"}),
        (
            "冲高后收盘回落至其下",
            "Take profit only if it fails to hold the level at the close.",
            {"kind": "target", "basis": "close"},
        ),
        (
            "连续两日收盘跌破95",
            "Sell if it closes below $95 for two consecutive sessions.",
            {"basis": "close"},
        ),
        ("连续两日收盘跌破95", "Exit on 2 consecutive closes below $95.", {"basis": "close"}),
        ("跌破95美元且盈利下滑", "Exit below 95 dollars and earnings weaken.", {"field": "condition"}),
        ("放量跌破95", "Exit below 95.00 on heavy volume.", {}),
        ("周线收盘跌破95", "Weekly close below 95 dollars.", {"basis": "close"}),
        (
            "跌破95且盈利恶化且融资失败才卖出",
            "Both conditions must hold before selling.",
            {"after": ["c1.a", "c2.a"]},
        ),
        ("仅在90至95美元才买", "Buy only within the $90–$95 range.", {"kind": "buy"}),
    ],
)
def test_constraints_survive_a_change_of_language(zh, en, kwargs):
    assert blocked(zh, **kwargs)
    assert blocked(en.upper(), **kwargs)


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Sell all the shares if the price touches $95.", "stop"),
        ("Exit below $95 or if earnings and margins weaken.", "stop"),
        ("Sell 25% of the entire holding.", "target"),
        ("Sell the full position.", "sell"),
        ("Buy using a ladder of limit orders from $90 to $95.", "buy"),
    ],
)
def test_unconditional_instructions_and_alternatives(text, kind):
    assert not blocked(text, kind)


def test_terms_of_one_line_do_not_change_a_neighbouring_line():
    assert not blocked("Touch $95 and sell, close below $80 and exit.", field="condition")
    assert not blocked("Previous close was $95. Wait for the close below $80.", field="condition")
    assert not blocked("Close below $95 and exit.", basis="close")
    assert blocked("Exit if earnings weaken and it closes below $95.", basis="close")


def test_no_claim_that_an_adverse_branch_excludes_a_named_exit():
    for term in ("delisting", "trading halt", "violation", "license revocation", "restatement"):
        judgment = {"if_wrong": {"exit_condition": "Exit on a confirmed " + term}}
        outcome = {"key": "a", "label": "Timely filing with concerns"}
        event = {"id": "e1", "question": "Did the filing confirm a " + term + "?", "outcomes": [outcome]}
        draft = {"entries": [{"after": ["e1.a"]}], "events": [event]}
        assert event_problems(judgment, draft)
        outcome["label"] += ", but no confirmed " + term
        assert not event_problems(judgment, draft)
        outcome["label"] = "Clean filing"
        assert not event_problems(judgment, draft)


@pytest.mark.parametrize(
    "text",
    [
        "Observe only",
        "Sell 50% of all shares",
        "Sell 25 percent of available holdings",
        "Trim the tactical lots",
        "Do not sell yet",
        "Reduce by 15 percent",
    ],
)
def test_review_does_not_guess_a_quantity_or_a_denominator(text):
    assert not plan.review_terms_match(text, 25)
    assert plan.review_terms_match(text, 0)
    assert plan.review_terms_match("Sell 25 percent of the current holding.", 25)


def test_a_full_exit_blocks_a_split_but_a_negated_exit_does_not():
    assert position_checks.priority_exit("CLOSE OUT THE FULL POSITION")
    assert not position_checks.priority_exit("Do not sell all remaining shares.")
    assert position_checks.priority_exit("Do not sell the calls. Exit the entire position.")
    assert not position_checks.priority_exit("Sell the trading lot.")
    assert not plan.goes_on({"then": "Carry on as planned, scale out."})
    assert plan.goes_on({"then": "Carry on as planned, do not scale out."})
    assert plan.comes_back({"label": "Defer the sale", "then": "Keep the position."})
    assert plan.comes_back({"label": "Cancel", "then": "Cancel orders and check again."})
    assert not plan.comes_back({"label": "Hold", "then": "Do not check again."})


def question(text):
    return dict(
        what="Exit review",
        question=text,
        when="Each trading day",
        outcomes=[
            dict(key="a", label="Confirm", evidence="The reader confirms the sale.", then="Sell all shares."),
            dict(key="b", label="Hold", evidence="The reader chooses to hold.", then="Keep the position."),
        ],
    )


@pytest.mark.parametrize("amount", ["$95", "95.00", "95 dollars", "USD 95"])
def test_a_price_can_only_bring_a_question_to_the_reader(amount):
    point = question(f"Should we exit if TEST closes below {amount}?")
    rule = market_checks.recurring(point, "TEST")
    assert rule.asks and rule.requires == "held" and rule.basis == "close" and rule.value == 95
    assert not rule.outcome(point, 90)
    rule = market_checks.recurring(
        question(f"If the stock trades at or above {amount}, should we sell?"), "TEST"
    )
    assert rule.asks and rule.op == "≥" and rule.basis == "touch"
    assert market_checks.on_price({"question": f"Did the stock close below {amount}?"}, "TEST")
    assert not market_checks.on_price({"question": "Did revenue fall below 95 dollars?"}, "TEST")


@pytest.mark.parametrize(
    "text",
    [
        "Should we exit if OTHER closes below $95?",
        "Should we exit if TEST closes below $95 on heavy volume?",
        "Should we exit if TEST does not close below $95?",
        "Should we exit if TEST closes below $95 twice?",
        "Should we exit if TEST closes below $95 or under the moving average?",
    ],
)
def test_unknown_price_qualifiers_are_not_discarded(text):
    assert not market_checks.recurring(question(text), "TEST")
    point = question("Should we exit if TEST closes below $95?")
    point["check"] = {"metric": "price", "op": "below", "value": 95}
    assert not market_checks.recurring(point, "TEST")


def test_a_sale_draft_requires_a_complete_affirmative_action():
    assert sale_words.sale({"label": "Confirm", "then": "Sell 25% of the position."}) == (25, False)
    assert sale_words.sale({"then": "Sell all unprotected shares."}) == (100, True)
    assert sale_words.sale({"then": "Sell all shares."}, "Exit the trading lot?") == (None, False)
    assert sale_words.sale({"then": "Exit only the trading lot."}) == (None, False)
    for then in (
        "Do not sell the core position.",
        "Sell if it closes below $95.",
        "Sell the calls.",
        "Consider selling.",
    ):
        assert sale_words.sale({"then": then}) is None
    assert sale_words.sale({"label": "Hold", "then": "Sell all shares."}) is None


def safe(when, approving=False, check=None):
    point = question("Did demand improve?") | {"id": "c1", "what": "Earnings", "when": when}
    point["outcomes"] = [dict(key="a", then="Hold"), dict(key="b", then="Review")]
    point["check"] = check
    app = SimpleNamespace(
        _current=lambda *args: True,
        planner=SimpleNamespace(source_watched=lambda *args: False),
        store=SimpleNamespace(review_has_order=lambda *args: False, plan_states=lambda *args: {}),
    )
    advisory = {"id": 1, "symbol": "TEST", "analysis": {"plan": {"checkpoints": [point]}}}
    return Reviews._safe(app, advisory, point, "a", approving=approving)


@pytest.mark.parametrize(
    "when",
    [
        "The reader must approve.",
        "Require human confirmation.",
        "Review manually.",
        "Never auto-apply.",
    ],
)
def test_reader_decision_is_not_silently_replaced(when):
    assert not safe(when)
    assert safe(when, approving=True)
    assert safe("Check the earnings release.")


def test_an_english_qualifier_keeps_a_structured_price_from_settling_by_itself():
    check = {"metric": "price", "op": "below", "value": 95}
    when = "The stock closes below $95 for two consecutive sessions."
    assert not safe(when, check=check)
    assert safe(when, check=check, approving=True)


def test_incomplete_two_quarter_rule_needs_a_reader():
    assert not safe("Check two consecutive fiscal quarters.")
    assert not safe("Weak margins for 2 quarters in a row.")
    assert safe("Check two consecutive fiscal quarters.", approving=True)
    assert safe("Check the quarter just reported.")


def test_legacy_close_review_never_infers_a_split():
    def levels(text):
        return position_checks.levels({"analysis": {"plan": {"summary": text}}}, {})

    text = "Manual review only if the close is at or below $95."
    (line,) = levels(text)
    assert (line["basis"], line["price"], line["sell_pct"]) == ("close", 95, 0)
    assert not levels("No " + text)
    assert not levels(text + " Wait for volume confirmation.")


def test_retained_chinese_question_and_new_english_exit_use_the_same_terms():
    judgment = {"if_wrong": {"exit_condition": "Exit if a delisting is confirmed."}}
    outcome = {"key": "a", "label": "披露有问题"}
    draft = {
        "events": [{"id": "e1", "question": "是否确认退市？", "outcomes": [outcome]}],
        "entries": [{"after": ["e1.a"]}],
    }
    assert event_problems(judgment, draft)
    outcome["label"] += "但不涉及退市"
    assert not event_problems(judgment, draft)


def test_earnings_response_needs_stop_history_not_a_new_order():
    def needed(then):
        return closing_stop.needed({"what": "Quarterly earnings", "outcomes": [{"then": then}]})

    assert needed("Add only if the stop at $95 was not hit.")
    assert needed("Add only if the stop was not hit.")
    assert needed("Check the stop at $95 on the close.")
    assert not needed("Stop monitoring the release.")
    assert not needed("Do not stop tracking the call.")


def test_explicit_eastern_review_clock_and_unambiguous_quarter():
    due = datetime(2031, 1, 3, 15, 30, tzinfo=MARKET_TZ)
    prior = due.replace(day=2)
    assert checkpoints.review_time({"when": "Review on 2031-01-03 at 15:30 ET."}, prior) == due
    for when in ("Do not review on 2031-01-03 at 15:30 ET.", "Review on 2031-01-03 at 15:30 PST."):
        assert checkpoints.review_time({"when": when}, prior) == prior
    point = {"what": "Q1 FY2031 results", "when": "Review at 15:30 ET on the next trading day."}
    assert checkpoints.fiscal_period(point) == "2031Q1"
    assert checkpoints.publication_session(point) == (due.time(), True, False)
    assert checkpoints.after_publication(point, prior) == due
    assert (
        checkpoints.publication_session(
            point | {"when": "Do not review at 15:30 ET on the next trading day."}
        )
        is None
    )
    assert not checkpoints.fiscal_period({"what": "No quarterly report"})


@pytest.mark.parametrize(
    ("zh", "en", "kind"),
    [
        ("就业报告", "Jobs report", "jobs"),
        ("点阵图", "Dot plot", "fed"),
        ("法院裁定", "Court ruling", "court"),
        ("净流入", "Net inflows", "flows"),
        ("前十大成分", "Top ten constituents", "holdings"),
        ("电话会", "Quarterly conference call", "earnings"),
        ("披露", "Official disclosure", "filing"),
        ("官方声明", "Official statement", "news"),
    ],
)
def test_route_by_subject_only(zh, en, kind):
    assert checkpoints.kind({"what": zh}) == checkpoints.kind({"what": en}) == kind
    assert not checkpoints.kind({"what": "Product launch", "outcomes": [{"then": en}]})


@pytest.mark.parametrize(
    ("subject", "quote"),
    [
        ("Lease obligations", "The lease payments increased."),
        ("Fund structure", "A change in the index."),
        ("Liquidation", "A forced sale was approved."),
        ("Acquisition", "We announced a merger."),
    ],
)
def test_an_explicit_subject_cannot_be_answered_by_an_unrelated_filing(subject, quote):
    point = {"what": subject, "source": {"form": "8-K"}}
    assert checkpoints.qualifying_filing(point, {"form": "8-K", "text": quote})
    assert not checkpoints.qualifying_filing(point, {"form": "8-K", "text": "A new director."})
    assert not checkpoints.qualifying_filing(point, {"form": "10-Q", "text": quote})


def unsupported(kind, what, need="", readings=None):
    b = Bundle("TEST")
    quote = "The company released the figures today."
    b.add(kind, "Example", quote, title="Q1 2031 results", publisher="Example")
    b.readings.update(readings or {})
    point = {"what": what, "outcomes": [dict(key="a", evidence=need)]}
    b.finish(point)
    return b.supported(point, "a", [{"ref": "D1", "quote": quote}])


@pytest.mark.parametrize(
    ("kind", "what", "need"),
    [
        ("fed", "Fed rate decision", "A 25 basis point rate cut."),
        ("fed", "FOMC", "Compare with the previous dot plot."),
        ("jobs", "Jobs report", "Confirm the fund structure is unleveraged."),
        ("cpi", "Core CPI", "Above market consensus."),
        ("cpi", "Core CPI", "Monthly change."),
        ("report", "Official statement", "Two separate news outlets confirm the event."),
        ("release", "Earnings", "Full earnings call and release."),
        ("release", "Earnings", "Check the prepared remarks."),
        ("release", "Earnings", "NAND bit shipments declined."),
        ("release", "Earnings", "GAAP gross margin or contract prices declined."),
    ],
)
def test_an_unrelated_quote_does_not_clear_a_missing_requirement(kind, what, need):
    assert unsupported(kind, what, need)
    assert not unsupported(kind, what)


def test_flow_comparison_and_publication_rules():
    readings = {"fund_flows": {"days": [{"net_flow": 1}, {"net_flow": 2}]}, "official_close": {"price": 94}}
    assert unsupported("report", "Fund flows", "The closing price is above 95 dollars.", readings)
    assert not unsupported("report", "Fund flows", "The closing price is above $90.", readings)
    assert unsupported("report", "Fund flows", "Net outflows or the stock closes at or below $90.", readings)
    assert unsupported("report", "Fund flows", "Net outflows or the stock closes at or below $95.")
    b = Bundle("TEST")
    assert b.missing_publication(
        {"what": "Earnings", "when": "Review after the full release and earnings call."}
    )
    assert not b.missing_publication({"what": "Earnings", "when": "Review after the release or the call."})
    assert checkpoint_evidence.OFFICIAL_ONLY.search("Do not use a third-party transcript.")
    assert not checkpoint_evidence.OFFICIAL_ONLY.search("A third-party transcript is acceptable.")


def test_do_not_publish_the_readers_position_or_order_details():
    for phrase in (
        "Outstanding limit orders",
        "core holding",
        "brokerage account",
        "cash balance",
        "buying power",
    ):
        assert event_policy.personal(phrase)
    assert not event_policy.personal("court order")


def test_beyond_source_can_explain_in_english_but_never_become_reachable():
    checks = {
        "items": [dict(id="q", ask="Confirmed?", where=["report"], absent="unknown")],
        "else": "unknown",
        "table": [dict(when={"q": "yes"}, outcome="a")],
        "beyond": [dict(outcome="b", why="The filing cannot establish the market reaction.")],
    }
    assert event_watch.validated_checks(checks, {"a", "b"}) == checks
    for why in ("", "   ", "1234", "?"):
        with pytest.raises(ValueError):
            event_watch.validated_checks(checks | {"beyond": [dict(outcome="b", why=why)]}, {"a", "b"})
    with pytest.raises(ValueError):
        event_watch.validated_checks(checks | {"table": [dict(when={"q": "yes"}, outcome="b")]}, {"a", "b"})


def test_extended_hours_are_not_inferred_from_a_prohibition_or_report_time():
    def extended(then):
        advance = {"side": "buy", "shares": 1, "limit_price": 95}
        row = {"key": "a", "then": then, "acts": [{"advance": advance}]}
        return watch_draft.draft({"outcomes": [row]}, [], 95)["extended"]

    assert extended("Buy in pre-market trading.")
    assert not extended("Do not sell after hours.")
    assert not extended("After-hours release. Buy at the open.")


@pytest.mark.parametrize(
    ("kind", "text", "restricted", "terms"),
    [
        ("stop", "Below $95 and we move into cash pending a fresh risk review.", False, {}),
        ("stop", "Reduce that position to zero if the bid slips through $95.", False, {}),
        ("stop", "Keep long-term exposure to the theme via peers after we exit here.", False, {}),
        ("stop", "Sell both core and trading shares in the first liquid session.", False, {}),
        ("stop", "Sell the core and trading lots alike if our stop is hit.", False, {}),
        ("stop", "At the stop, exit both the trading shares and the core stake.", False, {}),
        ("stop", "If the bid slips below the stop and the sale fills, pause the buyback plan.", False, {}),
        ("stop", "Give up the position below $95 and move the name to our watchlist.", False, {}),
        ("stop", "Below $95 and the investment case no longer holds.", False, {}),
        ("stop", "Below $95 and wait for the new product cycle to play out.", False, {}),
        ("stop", "Exit below $95 while liquidity is good.", False, {}),
        ("stop", "Pull the plug below $95 plus ordinary slippage.", False, {}),
        ("stop", "No further manual review is required for this sale.", False, {}),
        ("stop", "This stop does not require a separate human sign-off.", False, {}),
        ("stop", "Proceed without any further manual confirmation.", False, {}),
        ("stop", "Do not exit on weaker guidance alone.", False, {}),
        ("stop", "The reader confirms in advance that the stop takes priority over targets.", False, {}),
        ("stop", "A manual review is not necessary for this price line.", False, {}),
        (
            "target",
            "Sell at $95 and simultaneously cancel any stale bids.",
            False,
            {"after": ["c1.a", "c2.a"]},
        ),
        ("target", "At the same time, take down the remaining orders.", False, {"after": ["c1.a", "c2.a"]}),
        ("stop", "If the shares slip below $95 and guidance deteriorates, sell.", True, {}),
        ("stop", "Exit on a break below $95 and a cut to the earnings outlook.", True, {}),
        ("stop", "Exit if it trades under $95 and the VIX climbs above 35.", True, {}),
        ("stop", "Sell below the stop and earnings estimates fall.", True, {}),
        ("stop", "Exit below $95 and operating margins contract for a second quarter.", True, {}),
        ("stop", "Exit below $95 and volume exceeds twice the trailing average.", True, {}),
        ("stop", "Exit if shares break $95 and remain below that level for three sessions.", True, {}),
        ("stop", "Exit if the stock trades below $95 and fails to reclaim it by Friday.", True, {}),
        ("stop", "Exit only if it trades below $95 and stays there through the next session.", True, {}),
        ("stop", "Exit if the shares trade below $95 and hold below that level for two hours.", True, {}),
        ("stop", "Exit if forward guidance is cut and the stock trades below $95.", True, {}),
        ("stop", "Never automatically exit on this signal.", True, {}),
        ("stop", "Do not trade automatically on a price spike.", True, {}),
        ("stop", "Ask the user to confirm the order before routing it.", True, {}),
        ("stop", "Exit the most recent tranche, not the full holding.", True, {}),
        ("stop", "Sell only that batch on a breach of the line.", True, {}),
        ("stop", "Trim the newly added shares and preserve our long-term stake.", True, {}),
        ("stop", "Sell the stock only after the daily close confirms the break.", True, {}),
        (
            "target",
            "Enable the target only if the events occur simultaneously.",
            True,
            {"after": ["c1.a", "c2.a"]},
        ),
        ("buy", "Only add when the stock trades between $91 and $95.", True, {}),
    ],
)
def test_exit_conditions_are_distinct_from_actions_and_consequences(kind, text, restricted, terms):
    assert blocked(text, kind, **terms) == restricted


@pytest.mark.parametrize(
    ("text", "restricted"),
    [
        ("At $95 or higher, use the exchange close and the unadjusted daily bar.", False),
        ("The yield at or below 4.2% is taken from the previous trading day series.", False),
        ("The stock is between USD 90 and USD 95. Source: yesterday's tape.", False),
        ("The reader sees the moving average and volume on the chart.", False),
        ("A close of $95 or lower is sufficient.", False),
        ("Does it close below $95 and volume rise above last week's average?", True),
        ("The close is below $95 or the index is at or below 4500.", True),
        ("Is the opening price above $95?", True),
        ("Prices below yesterday's close count.", True),
        ("The close is below $95 and the reader approves the sale.", True),
    ],
)
def test_recurring_price_has_another_predicate_only_when_the_evidence_requires_one(text, restricted):
    point = {
        "what": "Closing price",
        "question": "Did the stock close below $95?",
        "outcomes": [{"evidence": text}, {"evidence": "All other cases."}],
    }
    assert market_checks.needs_review(point) == restricted


@pytest.mark.parametrize(
    "phrase", ["beat and raise", "HBM and NAND", "volume rises", "前日の closes", "시장 volume"]
)
def test_mixed_language_does_not_route_a_retained_plan_to_the_english_parser(phrase):
    point = {
        "what": "收盘价核查",
        "when": "每日收盘后",
        "question": "股价是否低于95美元？" + phrase,
        "check": {"metric": "price", "op": "below", "value": 95},
        "outcomes": [{"evidence": "收盘价低于95美元。"}, {"evidence": "其他。"}],
    }
    assert not market_checks.needs_review(point)
    assert market_checks.recurring(point, "TEST").basis == "close"
    assert sale_words.sale({"label": "确认卖出", "then": "执行 sell 步骤，卖出全部持仓。"}) == (100, False)
    mixed = question("Should we exit if TEST closes below $95?")
    mixed["outcomes"][0]["label"] = "读者确认"
    assert not market_checks.recurring(mixed, "TEST")


def test_references_to_the_options_market_do_not_change_the_denominator():
    assert plan.review_terms_match("Sell 25% when the short-term position in puts unwinds.", 25)
    assert plan.review_terms_match("Trim 25%. Do not sell another share at this level.", 25)
    assert not plan.review_terms_match("Trim 25% of our trading sleeve.", 25)
    assert not plan.review_terms_match("Sell only the tactical shares.", 25)
    assert plan.goes_on({"then": "Carry on as planned. A better outlook is not a reason to add."})
    assert not plan.goes_on({"then": "Carry on as planned, but add to the position."})


def test_reports_on_public_accounts_and_positions_may_be_search_terms():
    for text in ("Share count after repurchases", "Accounts receivable", "Competitors' positions on AI"):
        assert not event_policy.personal(text)
    assert event_policy.personal("My brokerage account")


def test_quarter_headlines_and_rate_decisions_without_an_earnings_or_fomc_label():
    for what in ("First-quarter report", "Fourth quarter results", "Third-quarter results"):
        assert checkpoints.kind({"what": what}) == "earnings"
    for what in ("Fed meeting", "Fed decision", "Fed statement", "Federal Reserve rate decision"):
        assert checkpoints.kind({"what": what}) == "fed"
    assert not checkpoints.kind({"what": "Federal Reserve stress test"})


@pytest.mark.parametrize(
    ("kind", "clipped", "missing"),
    [
        ("call", False, False),
        ("remarks", False, False),
        ("call", True, True),
        ("partial_call", False, True),
    ],
)
def test_an_english_reference_to_prepared_remarks_accepts_a_complete_main_call(kind, clipped, missing):
    point = {"what": "Earnings", "outcomes": [{"key": "a", "evidence": "Check the prepared remarks."}]}
    release = "The company reported record orders."
    b = Bundle("TEST")
    b.add("release", "Example", release, title="Q1 2031 results")
    b.add(kind, "Example", "Opening remarks on orders.", title="Q1 2031 results", clipped=clipped)
    b.finish(point)
    assert any("预备讲稿" in gap for gap in b.gaps) == missing
    assert bool(b.supported(point, "a", [{"ref": "D1", "quote": release}])) == missing
    if kind == "call" and not clipped:
        point["outcomes"][0]["evidence"] = "核对预备讲稿。"
        b.finish(point)
        assert any("预备讲稿" in gap for gap in b.gaps)


# Sentences written after the rules, to see what the cues take in by mistake and what they let through.
@pytest.mark.parametrize(
    ("kind", "text", "terms"),
    [
        ("stop", "Under $95 the setup has failed. Close the position and come back after the print.", {}),
        ("stop", "We exit at $95 because that is where the breakout failed in October.", {}),
        (
            "stop",
            "A fall through $95 takes out both the gap and the 100-day average, so nothing is left to "
            "defend.",
            {},
        ),
        ("stop", "If $95 gives way, sell the lot and write off the trade.", {}),
        ("stop", "Loses $95 and the bull case goes with it.", {}),
        (
            "stop",
            "Break of $95: sell all shares, cancel the unfilled buys and review the case at the next "
            "earnings.",
            {},
        ),
        ("stop", "Sell all remaining shares at $95 and cancel any open buy orders.", {}),
        ("stop", "The stop stays at $95, which is about 2.5 average daily ranges under the entry.", {}),
        (
            "stop",
            "A drop below $95 would put the shares under the post-earnings low and the 50-day average, "
            "so we would be out.",
            {},
        ),
        (
            "stop",
            "Below $95 momentum funds and other fast money tend to sell, so do not wait for a bounce.",
            {},
        ),
        (
            "stop",
            "Exit in full below $95. Reassess only after the next quarterly report and with fresh evidence.",
            {},
        ),
        ("stop", "Stop out below $95; the rest of the watchlist is unaffected.", {}),
        ("stop", "Falls below $95 and through the gap: exit.", {}),
        ("stop", "Exit if it trades below $95 and move on.", {}),
        (
            "stop",
            "The market is paying 28 times earnings above $95 and only 22 times below it, so the line "
            "matters.",
            {},
        ),
        ("stop", "The full position is closed below $95, and the freed cash goes back to the reserve.", {}),
        ("stop", "Long-term holders should still respect the $95 stop.", {"field": "holders"}),
        (
            "stop",
            "If you own it, keep it with a hard stop at $95; no further confirmation is needed.",
            {"field": "holders"},
        ),
        (
            "stop",
            "Hold through earnings. Below $95 the trade is over, whatever management says.",
            {"field": "holders"},
        ),
        (
            "stop",
            "The thesis fails if the price breaks $95 or if management cuts capex guidance and gross "
            "margin falls.",
            {"field": "condition"},
        ),
        ("stop", "We are wrong if the stock closes below $95.", {"field": "condition", "basis": "close"}),
        (
            "stop",
            "We are wrong below $95, or if two hyperscalers cut capex in the same quarter.",
            {"field": "condition"},
        ),
        ("stop", "Get out below $95 whether or not the news explains it.", {}),
        ("stop", "Leave at $95 with a market order. Speed matters more than price here.", {}),
        ("stop", "It breaks $95 and the trade is done.", {}),
        (
            "target",
            "Sell a third at $95, where the stock ran into sellers in both July and September.",
            {"pct": 33},
        ),
        ("target", "Take a quarter off at $95 and move the stop up to cost.", {}),
        ("target", "Hits $95 and we trim a quarter; the remaining shares keep the original stop.", {}),
        ("target", "Above $95 the risk and reward are balanced, so bank a quarter of the holding.", {}),
        (
            "target",
            "Sell 25% of the total holding when price reaches $95 and keep the balance for the "
            "year-end target.",
            {},
        ),
        ("target", "First trim at $95. Second trim at $110 if the guidance raise is confirmed.", {}),
        ("target", "Trim 25% at $95 to lock in part of the gain ahead of the Fed meeting.", {}),
        ("target", "Reduce by a quarter at $95 and review the rest after earnings.", {}),
        ("target", "Sell 25% at $95. The trading volume there has been heavy in the past.", {}),
        ("target", "Trim into $95 and do not chase it higher.", {}),
        ("buy", "Buy half the planned size at $95, just above the 200-day average.", {}),
        ("buy", "The entry at $95 only works if the stop at $88 is respected.", {}),
        ("buy", "Add at $95 after a pullback of roughly 6% from the high.", {}),
        ("buy", "Between $90 and $95 the shares trade under 20 times forward earnings, so start there.", {}),
        ("sell", "A confirmed restatement ends the case. Sell everything the same day.", {}),
        ("sell", "Sell the entire holding, including the long-term shares, if the merger is blocked.", {}),
        ("sell", "Cut the position in half when guidance comes in below $30 billion.", {}),
        ("sell", "This outcome was approved by the reader in advance, so the sale goes ahead.", {}),
        ("stop", "Sell everything below $95 if it gets there.", {}),
        ("stop", "Sell at $95 if the stock falls that far.", {}),
        ("stop", "Out below $95 if the price drops to that level.", {}),
        ("stop", "The stop at $95 ends the trade below the November low.", {}),
        ("stop", "At $95 the reader has already decided to leave.", {}),
        ("stop", "Below $95 the market has turned against the trade; exit.", {}),
        ("stop", "Sell below $95 and the company has one less claim on the budget.", {}),
        ("stop", "Exit below $95 and the position is reduced to zero.", {}),
        ("stop", "Sell under $95, and if the sector is also weak do not look for a re-entry.", {}),
        ("stop", "Sell under $95. If the sector is also weak, do not look for a re-entry.", {}),
        (
            "stop",
            "Below $95 the company is worth less than its cash and buildings, but the trade has failed "
            "all the same.",
            {},
        ),
        (
            "stop",
            "The average cost is $95 and the average holding time is short, so the stop sits at cost.",
            {},
        ),
        ("stop", "Under $95 management's promises no longer matter: sell.", {}),
        (
            "stop",
            "The board owns shares at $95, which did not stop the fall last year; use it as the stop.",
            {},
        ),
        ("stop", "Settle for a small loss at $95.", {}),
        ("stop", "Selling at $95 settles the matter.", {}),
        ("stop", "The decline ends the uptrend below $95, so sell.", {}),
        ("target", "Sell a quarter the first time it hits $95, only once.", {}),
        (
            "target",
            "Trim a quarter at $95. The company has raised guidance twice, which is already in the price.",
            {},
        ),
        ("target", "The shares are available at 20 times earnings below $95; above it, trim a quarter.", {}),
        ("target", "Sell 25% at $95 and leave the free cash for the next entry.", {}),
        ("target", "At $95 sell 25%; the market is up a lot by then in any case.", {}),
        ("target", "Trim 25% at $95 while the market is rising, since the premium is richest then.", {}),
        ("buy", "Buy at $95 if it pulls back that far.", {}),
        ("buy", "Buy at $95, the level where the board bought back shares.", {}),
        ("sell", "Sell everything if the company withdraws its guidance.", {}),
        ("sell", "The reader has agreed to this in advance, so sell all shares.", {}),
    ],
)
def test_a_plain_instruction_can_be_carried_out_as_written(kind, text, terms):
    assert not blocked(text, kind, **terms)


@pytest.mark.parametrize(
    ("kind", "text", "terms"),
    [
        ("stop", "Exit below $95, but only when the weakness is confirmed by falling estimates.", {}),
        ("stop", "Sell under $95 if the sector is also breaking down.", {}),
        ("stop", "Get out if it slips below $95 and management has withdrawn guidance.", {}),
        ("stop", "Sell if the price is below $95 and the 50-day average has turned down.", {}),
        ("stop", "Sell on a daily close under $95.", {}),
        ("stop", "Sell if it ends the day below $95.", {}),
        ("stop", "Sell once it has closed below $95 two days running.", {"basis": "close"}),
        ("stop", "The reader has to sign off before we sell at $95.", {}),
        ("stop", "At $95 ask the reader whether to sell.", {}),
        ("stop", "Treat $95 as an alert, not an automatic sale.", {}),
        ("stop", "Only the swing portion is sold below $95; the core stays.", {}),
        ("stop", "Below $95 sell the shares bought in this round and leave the core alone.", {}),
        ("target", "Sell 25% of the sellable quantity at $95.", {}),
        ("target", "Sell a quarter of the unprotected shares at $95.", {}),
        ("target", "Sell only if it fails to hold above $95 at the close.", {}),
        ("target", "Take profit when it tags $95 intraday but closes back under it.", {"basis": "close"}),
        ("buy", "Enter only inside the $90 to $95 band.", {}),
        ("buy", "Buy only while it trades between $90 and $95.", {}),
        ("sell", "Sell the tactical sleeve and keep the core untouched.", {}),
        ("sell", "Wait for the reader to approve this sale.", {}),
        ("sell", "Sell 25% of the available shares.", {"pct": 25}),
        ("stop", "Sell below $95, but only after the 10-Q is out.", {}),
        ("stop", "Exit when it trades under $95 and the company has cut its outlook.", {}),
        ("stop", "Leave under $95 if management has withdrawn guidance.", {}),
        ("stop", "Leave under $95 if peers are also falling.", {}),
        ("stop", "At $95 the reader needs to sign off on the sale.", {}),
        ("stop", "This is a reminder at $95 and not an automatic order.", {}),
        ("stop", "Sell if the stock settles below $95.", {}),
        ("stop", "Exit when it finishes the session under $95.", {}),
        ("target", "Sell 25% of the quantity available to sell at $95.", {}),
        ("target", "Trim 25% of the shares that are free at $95.", {}),
        ("target", "Sell 25% if the price cannot hold $95 into the close.", {}),
        ("target", "Sell a quarter if it settles below $95 after touching it.", {"pct": 25}),
    ],
)
def test_an_instruction_with_a_condition_of_its_own_is_never_a_bare_price_line(kind, text, terms):
    assert blocked(text, kind, **terms)


def moment(day, hour, minute=0):
    return datetime(2031, 1, day, hour, minute, tzinfo=MARKET_TZ)


@pytest.mark.parametrize(
    ("when", "early", "late"),
    [  # published before the open, and after the close, of the same day
        ("公司发布 8-K 公告后的第一个交易日开盘前", moment(7, 9), moment(7, 9)),
        (
            "Review before the open on the first trading day after the company files its 8-K.",
            moment(7, 9),
            moment(7, 9),
        ),
        ("Reviewed at 9:00 a.m. ET the following morning", moment(7, 9), moment(7, 9)),
        (
            "Results are expected after the close on 5 Nov; review at 3:30 p.m. ET on the next trading day "
            "once the call Q&A is out.",
            moment(7, 15, 30),
            moment(7, 15, 30),
        ),
        ("Review before the open", moment(6, 9), moment(7, 9)),
        ("16:00 release. Review at 15:30 ET", moment(6, 15, 30), moment(7, 15, 30)),
        ("Review as soon as the outcome is published", moment(6, 8), moment(6, 16, 10)),
        (
            "The filing is reviewed immediately; the sale waits for the next trading day.",
            moment(6, 8),
            moment(6, 16, 10),
        ),
        ("Review at 15:30 GMT on the next trading day.", moment(6, 8), moment(6, 16, 10)),
    ],
)
def test_a_review_waits_for_the_hour_its_wording_names_and_for_no_other(when, early, late):
    assert checkpoints.after_publication({"when": when}, moment(6, 8)) == early
    assert checkpoints.after_publication({"when": when}, moment(6, 16, 10)) == late


@pytest.mark.parametrize(
    ("when", "due"),
    [
        ("收盘后复核", moment(6, 16, 5)),
        ("Review after the market close", moment(6, 16, 5)),
        ("Released after the close; review at once", moment(6, 16, 5)),
        ("Review after the close of the merger", moment(6, 15, 30)),
    ],
)
def test_after_the_close_is_an_hour_and_the_close_of_a_deal_is_not(when, due):
    assert checkpoints.review_time({"when": when}, moment(6, 15, 30)) == due


def delayed(when, evidence):
    return {
        "what": "Q3 FY2031 results",
        "when": when,
        "question": "Did the reaction hold?",
        "outcomes": [{"key": "a", "evidence": evidence}, {"key": "b", "evidence": "All other cases."}],
    }


@pytest.mark.parametrize(
    ("when", "days"),
    [
        ("At 15:30 ET, ten calendar days after the results", 10),
        ("At 15:30 ET on the first trading day at least 10 calendar days after the results", 10),
        ("At 15:30 ET on the first trading day 10 or more calendar days after the results", 10),
        ("At 15:30 London time on the first trading day at least 10 calendar days after the results", 0),
        ("At 15:30 ET on the day of the results", 0),
        ("At 15:30 ET, within 10 calendar days after the results", 0),
        ("At 15:30 ET, no more than ten calendar days after the results", 0),
        ("At 15:30 ET in the first 10 calendar days after the results", 0),
    ],
)
def test_a_delay_counted_from_the_results_is_recognised_in_english(when, days):
    found = market_checks.after_results(delayed(when, "The stock is below its 50-day moving average."))
    assert (found.days if found else 0) == days


@pytest.mark.parametrize(
    "text",
    [
        "This is checked manually.",
        "The outcome is left to the reader.",
        "To be verified by the user before it counts.",
        "The reader decides which reading applies.",
        "Compare the two tables by hand.",
        "The reader's confirmation is needed.",
    ],
)
def test_a_judgment_left_to_a_person_is_only_ever_proposed(text):
    assert BY_PERSON.search(text) and not safe(text) and safe(text, approving=True)


@pytest.mark.parametrize(
    "text",
    [
        "Read the reader letter the company published.",
        "The user count is in the release.",
        "Manual labour costs are disclosed in the filing.",
        "The human capital section is unchanged.",
        "Approved by the board.",
    ],
)
def test_readers_and_users_a_document_speaks_of_are_not_the_one_who_decides(text):
    assert not BY_PERSON.search(text) and safe(text)
