"""Only synthetic research and reader details. No reviewer, account or network."""

import pytest

from public_research import english
from public_research.privacy import MASK, checked


@pytest.mark.parametrize(
    "parts",
    [
        [],
        ["  "],
        ["ACME Inc. reports at 4 p.m. Eastern. ", "U.S. sales rose 7.2% in Q4. [n2] ", "Wait."],
        ["In Q4. margin could rise. ", "Support is $43.50 [d:price]. ", "Watch $45.05."],
        ["The release says “Sales fell. Costs rose.” [r2] ", "Demand is steady."],
        ['The filing says "It is early. Stay tuned." ', "Watch $45.75; ", "do not chase."],
        ["Sales rose.[r2][r4]\n", "Profit fell!\t", "Why? ", "Details follow"],
        ["No punctuation\n", "Another note\r\n", "A third"],
    ],
)
def test_sentences_are_lossless_and_keep_quotes_and_references(parts):
    text = "".join(parts)
    assert english.sentences(text) == parts
    assert "".join(english.sentences(text)) == text


@pytest.mark.parametrize(
    "fact",
    [
        "My broker holds the stock.",
        "The reader is flat.",
        "There is no current position.",
        "Still long ABC.",
        "Short XYZ.",
        "No shares are held.",
        "No exposure yet.",
        "Still in the name.",
        "There is nothing left to sell.",
        "The weight stands at 8%.",
        "5.2% of equity.",
        "Cost per share was $77.65.",
        "Cash is negative.",
        "Keep the current core stake.",
        "The allocation is 3.25%.",
        "Position: 12.9%.",
        "Trim the remaining position by half.",
        "The remaining two lots are underwater.",
        "The original entry was $94.04.",
        "The average cost is $113.20.",
        "The fill, at $53.50, was partial.",
        "Filled at $61.25.",
        "The second tranche was completed.",
        "The stop is still live.",
        "Order #77127 remains valid.",
        "The sell ticket remains valid.",
        "The first two rungs are in.",
        "The puts are in force.",
        "Exercise the put tomorrow.",
        "Leave the GTC sell order alone.",
        "Existing bids and working orders are unchanged.",
        "Previously authorized sell orders are active.",
        "Signed off on the trade.",
        "The client prefers to avoid calls.",
        "The configured risk budget is 2%.",
        "Last discussion indicated a low risk tolerance.",
        "This exceeds available buying power.",
        "Repay the margin loan.",
        "The long put was exercised.",
        "The shares were called away.",
        "The existing hedge covers Friday.",
        "Roll the old put for a net credit.",
        "Roll the 213-strike into September.",
        "The short call at $283 caps the upside.",
        "Early assignment risk on the 210-strike call is elevated.",
        "Prefers to wait for two clean quarters.",
        "The standing preference is to avoid derivatives.",
        "The usual preference remains against averaging down.",
        "Do not chase the rebound; stay flat.",
        "Keep a flat position into the report.",
        "Exit the stock together with the put.",
        "Rely on the puts until Friday.",
        "Buy back at $63 once the shares are delivered.",
        "Check the core position and the sellable quantity.",
        "Trim first to deleverage.",
        "Shares never expire, which fits the intention to sit out a loss.",
        "XYZ270115P00050000",
        "The payoff is (62 - 53) × 310.",
        "Hold [d:reader_position] until Friday.",
        "Hold [d:account] until Friday.",
        "Value: ［ｄ：ｐｏｓｉｔｉｏｎ］.",
        "Account details at private@example.com.",
        "api_key=synthetic",
        "To\u200bken=synthetic.",
        "A\u2066ccount balance.",
        "The posi\u00adtion is small.",
        "The position is cur[r2]rently large.",
        "ac\ncount A1273.",
        "The ac\tcount is closed.",
        "My\nbroker sold it.",
        "The current\nposition is large.",
        "Account owner. Jane Doe.",
        "The entry. It was at $65.18.",
        "Order. Placed yesterday.",
        "The portfolio. Value $50,000.",
    ],
)
def test_financial_and_personal_records_hidden_even_before_the_model_vote(fact):
    assert english.redact(fact, set()) == MASK


@pytest.mark.parametrize(
    "fact",
    [
        "My average cost. About $106.03. Up 9%.",
        "The reader has a hedge. It expires on Friday. Strike $66.",
        "$94.04. That is the current basis.",
        "The limit order remains live; at $75.50.",
        "Your deal was approved. Then sell.",
        "If your funds allow it, buy at $44.",
        "If your broker approves; sell at $67.",
        "If your funds suffice; initiate a full position.",
        "If your funds suffice\ninitiate a full position.",
        "If your funds suffice; a new buy is allowed.",
        "The posi\u00adtion is small.",
        "A\u2066ccount balance.",
    ],
)
def test_redaction_preserves_independent_analysis_and_no_orphaned_facts_or_orders(fact):
    source = f"Sales rose 5%. {fact} Support is $63.50 [r2]."
    assert english.redact(source, set()) == "Sales rose 5%. Support is $63.50 [r2]."


@pytest.mark.parametrize(
    ("source", "public"),
    [
        ("Hold the existing shares without adding.", "Holders can stay invested without adding."),
        ("Hold the existing shares through pullbacks.", "Holders can stay invested through pullbacks."),
        ("Keep the existing shares", "Holders can stay invested."),
        ("Trim the existing position.", "Holders can reduce their exposure."),
        ("Sell the remaining shares at the close.", "Holders can sell what remains at the close."),
    ],
)
def test_only_exact_number_free_holder_instructions_get_fixed_replacements(source, public):
    assert english.redact(source, set()) == public
    assert english.redact(public, set()) == public
    assert checked(public) == public


@pytest.mark.parametrize(
    "source",
    [
        "Do not hold the existing shares.",
        "Hold the existing shares?",
        "Hold the existing shares without adding unless the stock falls.",
        "If cash allows, hold the existing shares.",
        "Hold the existing shares [d:position].",
        "Trim the existing position only below $16.",
        "Sell the remaining shares at the close if sales disappoint.",
        "Sell the remaining shares at the close; only if your order fails.",
    ],
)
def test_no_negation_condition_question_or_private_source_can_be_discarded_to_rewrite(source):
    assert english.redact(source, set()) == MASK


def test_public_citation_does_not_link_unrelated_sentences():
    source = "Sales rose. [r2] The current position is large. Guidance held."
    assert english.redact(source, set()) == "Sales rose. [r2] Guidance held."


def test_hidden_characters_cannot_be_trimmed_before_a_rewrite():
    assert english.redact("\x1cHold the existing shares.", set()) == MASK
    assert english.redact("\x1c", set()) == MASK


@pytest.mark.parametrize(
    "text",
    [
        "ACME Inc. announced new orders worth $5 billion. Gross margin rose 2.5%.",
        "The company sold more units. Production costs fell.",
        "The stock traded 2 million shares. The current stock price is $95.05.",
        "Holders can trim below $73.20. Non-holders can wait for confirmation.",
        "Consider an entry at $53.50 only after a close above $52.",
        "If the stock closes below $110, exit. Do not add on a rebound.",
        "A protective put can cap losses. A covered call limits upside.",
        "Long calls carry premium risk. Short puts entail assignment risk.",
        "The $70 put trades at $2.85. Open interest rose 12%.",
        "Roll Call reported the hearing. The options market expects a wide range.",
        "Hedge funds deleveraged. Services revenue is expected to remain flat.",
        "Earnings are due at 4 p.m. Eastern. The U.S. outlook is unchanged [r2].",
    ],
)
def test_public_evidence_and_generic_ideas_survive_verbatim(text):
    assert english.redact(text, set()) == text


def test_financial_fingerprints_are_local_to_the_current_report():
    source = "Cost estimate near $1,038.40."
    assert english.redact(source, {"1038.4"}) == MASK
    assert english.redact(source, set()) == source
    assert english.redact("Support is $1,038.40.", {"1038.4"}) == "Support is $1,038.40."


def test_the_actual_output_must_also_pass_the_final_check(monkeypatch):
    def reject(result):
        assert result == "Sales rose. Guidance held."
        raise ValueError("unresolved private content")

    monkeypatch.setattr(english, "checked", reject)
    assert english.redact("Sales rose. Your average cost is $64. Guidance held.", set()) == MASK
