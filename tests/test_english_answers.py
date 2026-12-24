"""What an answer in English has the reader do: nothing, a sale of so much, or a look at the price again.

All companies, prices and sentences are made up.
"""

import time

import pytest

from advisor.analytics import plan, position_checks, sale_words
from advisor.exit_consistency import exit_problems

GOES_ON = """
Carry on as planned.
Carry on as planned. Keep the $95 stop and both targets.
Carry on as planned. The $95 stop and both targets stay in place.
Carry on as planned, with the stop and targets unchanged.
Carry on as planned and keep the remaining buy steps [r1].
Carry on as planned. No change to the position.
Carry on as planned. This alone is no reason to buy or sell.
Carry on as planned; a single month of weaker sales does not count.
Carry on as planned. Don't sell or add because of this report.
Carry on as planned without adding or selling.
Carry on as planned. The buy orders remain valid until January 15.
Carry on as planned. Neither buy nor sell on the headline.
Carry on as planned. A guidance cut by a rival is not evidence against this case.
Carry on as planned once the exchange confirms the closing price.
Carry on as planned, taking no action on the preliminary numbers.
Carry on as planned; the $120 target still applies to half the position.
Carry on as planned with the same number of shares and the same exit levels.
Carry on as planned, but remember that the stop is based on the close.
Carry on as planned. Never sell solely on a U.S. payroll surprise [r1].
Carry on as planned. If the offering is not approved keep all shares.
Carry on as planned. Do not change the stop (currently $93).
Carry on as planned. No action is needed — wait for the close.
Carry on as planned. The order has already been verified.
Carry on as planned. The existing orders do not require your approval.
Carry on as planned. You do not need to confirm anything.
Carry on as planned. A price cut by a rival does not change the case.
Carry on as planned. A dividend cut would be another matter.
Carry on as planned. The rate cut was expected.
""".strip().splitlines()
ASKS = """
Carry on as planned, but sell half at the open.
Carry on as planned. Raise the stop to $100.
Carry on as planned with the stop raised to $100.
Carry on as planned. The stop moves to $100.
Carry on as planned. The remaining buy orders are canceled.
Carry on as planned with half the position.
Carry on as planned. Keep only half of the shares.
Carry on as planned after selling a third.
Carry on as planned, trimming a third into strength.
Carry on as planned — a 20% reduction at the close.
Carry on as planned with a new limit order for 50 shares at $88.
Carry on as planned. You must confirm the sale yourself.
Carry on as planned. Your approval of the revised buy order is required by noon.
Carry on as planned. Leave the stop alone, but double the size of the next buy.
Carry on as planned. By Friday's close, only half of today's shares should remain.
Carry on as planned. If it is not approved sell half.
Carry on as planned. If the offer is confirmed exit the position.
Carry on as planned. If it is not back above $95 cancel the remaining orders.
Carry on as planned. Don't wait, sell the rest.
Carry on as planned. Do not forget to sell half.
Carry on as planned. Never forget to sell half at the U.S. open [r1].
Carry on as planned. Do not neglect to raise the target.
Carry on as planned. There is no reason to delay selling half today.
Carry on as planned. Do not buy or sell the shares and cancel the remaining bids.
Carry on as planned. No action is needed now — cut exposure by 25% at the close.
Carry on as planned. If it is not approved sell 25%.
Carry on as planned. Maintain only 40% of the original position.
Carry on as planned. Keep holding after selling a quarter.
Carry on as planned. Verify the existing order before noon.
Carry on as planned. Have the resting orders canceled before noon.
Carry on as planned. Hold the position; the stop is to be moved to $91.
Carry on as planned. Renew the hedge before expiry.
Carry on as planned. Call the broker to verify settlement.
Carry on as planned. Remember to lower the bid before noon.
Carry on as planned. It is time to lower the bid.
Carry on as planned. Your existing orders require confirmation.
Carry on as planned. The existing stop still needs your approval.
Carry on as planned. At the open lower the bid to $88.
Carry on as planned. Tomorrow cut the stake in two.
Carry on as planned. Do not miss the open order.
Carry on as planned. Do not let the hedge lapse.
Carry on as planned. No changes except a tighter stop.
Carry on as planned. Nothing changes apart from the stop, which goes to $96.
Carry on as planned. The renewal form must be signed by noon.
Carry on as planned. Check the status of the resting orders.
Carry on as planned. The resting order awaits your confirmation.
Carry on as planned. The remaining shares must be tendered by Friday.
Carry on as planned. At the next open cut leverage by a fifth.
Carry on as planned. By Tuesday roll expiring options forward [r2].
Carry on as planned. After earnings hedge the downside.
Carry on as planned. Check the broker's open orders by noon.
Carry on as planned. Keep just a fifth of the shares.
Carry on as planned. There is no need to carry the position into the vote.
""".strip().splitlines()


@pytest.mark.parametrize("then", GOES_ON)
def test_a_plan_that_goes_on_may_say_what_stays_as_it_is(then):
    assert plan.goes_on({"then": then})


@pytest.mark.parametrize("then", ASKS)
def test_anything_asked_beside_it_is_told_to_the_reader(then):
    assert not plan.goes_on({"then": then})


@pytest.mark.parametrize(
    ("label", "then"),
    [
        ("Hold", ""),
        ("Not yet", ""),
        ("Don't sell yet", "Keep the position."),
        ("Close below support, pause purchases", "Stop all open buys and review. Don't sell on this break."),
        ("Confirm", "Cancel the remaining buys and review again at the next close."),
        ("Support reclaimed", "Hold without adding. Keep the closing stop and both targets."),
        ("Case intact", "Don't add. Check the next 10-Q for inventories and keep the exit rules in force."),
        ("Margins hold up", "Leave the position unchanged. Continue with the remaining profit-taking steps."),
        ("Payments within limits", "Staged payment is no reason to chase the price or bring orders back."),
        ("Cut to guidance", "Hold and wait for the call."),
        ("Recovery under way", "Let it run and bring this level back to my attention on a pullback."),
        ("Demand intact", "Nothing changes."),
        ("Trim", "Sell a quarter now, and ask again at the next close."),
        ("Hold", "Do not stop monitoring this price."),
        ("Uncertain", "Keep the alert active, but pause purchases."),
        ("Confirmed", "Keep this alert in place and cancel the remaining bids."),
        ("Defer the sale", "Hold all shares."),
        ("Unclear", "Sell half, if the stock falls below $90."),
        ("Unclear", "Do not sell unless margins deteriorate."),
        ("Hold", "No change since the last review. Ask again next Friday."),
        ("Hold", "Stop buying, and ask me again at $90."),
        ("Hold", "Do not treat this as the final review."),
        ("Trim", "Sell a quarter. The last review was in May, so ask again at the next close."),
        ("Hold", "Hold unless already sold."),
        # That one look is over says nothing of the next.
        ("Hold", "The first review is complete. Recheck this level tomorrow."),
        ("Hold", "This check is done. Return to this price next month."),
        ("Hold", "The review is over. Ask me again if the stock does not recover."),
        ("Hold", "Do not keep the alert switched off."),
        ("Hold", "The old alert is closed, but the price should still be watched."),
        ("Hold", "No recheck until Monday."),
        ("Hold", "The alert is off for this session only; resume tomorrow."),
    ],
)
def test_a_price_is_watched_again_after_an_answer_that_leaves_things_as_they_are(label, then):
    assert plan.comes_back({"key": "a", "label": label, "then": then})


@pytest.mark.parametrize(
    ("label", "then"),
    [
        ("Exit", ""),
        ("Confirm exit", "Sell the entire position."),
        ("Thesis broken", "The position should be closed."),
        ("Margins still falling", "Trim a third of the position and lower the target to $120."),
        # How things are is no instruction, whatever words it has in common with one.
        ("Spending stays in check", "Drop the $90 manual review and switch to selling on a close below $88."),
        ("Entry conditions unmet", "Stay out, add nothing and end this entry plan."),
        ("Don't exit", "No further review of this price."),
        ("Keep the position", "Hold all shares and permanently disable this alert."),
        ("Case intact", "Keep the shares but stop asking me about this price."),
        ("Retire this line", "Keep the shares. This price no longer needs a review."),
        ("No adjustment", "The shares can stay. This is my final review of this level, so disable it."),
        ("Hold", "This alert should be disabled immediately."),
        ("Hold", "This is the last review of this price."),
        ("Hold", "Do not ask me about this level again."),
        ("No action", "Retire this price trigger."),
        ("Trim", "Sell 25% and never ask me again."),
        ("Sell 20%", ""),
        ("Decision reached", "Proceed with the full exit."),
        ("Hold", "Keep this alert off."),
        ("Hold", "This is the final review."),
        ("Trim", "Sell a quarter. The last review found nothing new."),
    ],
)
def test_a_price_is_done_with_after_an_answer_that_settles_it(label, then):
    assert not plan.comes_back({"key": "a", "label": label, "then": then})


SALES = [
    # What follows from the answer, its name, what was asked, and the share of the holding in percent.
    ("Sell 25% of the position.", "Confirm", "", 25),
    ("On the next trading day at 2:40 p.m. Eastern, sell half of what is still held.", "Orders fade", "", 50),
    ("Sell half of the shares still held and keep the $90 closing stop on the rest.", "Trim", "", 50),
    ("Trim the position by a quarter.", "", "", 25),
    ("Halve the position.", "", "", 50),
    ("Take profits on half the position.", "", "", 50),
    ("On confirmation, exit the entire position by hand. Don't buy back.", "", "", 100),
    ("Exit the entire remaining position and cancel all open buy orders.", "Contract lost", "", 100),
    ("If you still hold shares, sell everything at the next open.", "", "", 100),
    ("Exit the position.", "", "Should we exit if ACME closes below $95?", 100),
    ("", "Sell half", "", 50),
    ("Half the position should be sold.", "", "", 50),
    ("Do not delay, sell half.", "", "", 50),
    ("If you own shares, sell a quarter now.", "", "", 25),
    ("Sell a quarter of the shares. Keep the rest.", "", "", 25),
    ("If you still hold shares.", "Sell 30%", "", 30),
    ("Do not add, and sell half.", "", "", 50),
    ("Exit the entire holding.", "", "Did revenue fall 40%?", 100),
    # A sale whose size is not beyond doubt is the reader's to fill in.
    ("Sell some shares.", "", "", None),
    ("Reduce the holding to 30%.", "", "", None),
    ("Sell 100 shares.", "", "", None),
    ("Sell all shares.", "", "Exit the trading lot?", None),
    ("Exit the position.", "", "Should we sell half if ACME closes below $95?", None),
    ("Exit the entire holding.", "", "Should 40% of the position be sold?", None),
    ("Sell 25%.", "Confirm", "Should we sell only the shares purchased this week?", None),
    ("Sell a quarter.", "Sell half", "", None),
    ("Sell 25% of the remaining 25%.", "", "", None),
    ("Sell 25% now and sell 25% at the close.", "", "", None),
    ("Sell half of what remains of the first tranche.", "", "", None),
    ("Sell all shares except the latest purchase.", "", "", None),
    ("Sell everything, but retain the core.", "", "", None),
    ("Sell the position down to 25%.", "", "", None),
    ("Sell a third at the profit target.", "", "Has ACME reached its $140 target?", None),
    ("Carry on as planned.", "Sell half", "", None),
    ("Keep the stop on the rest.", "Sell half", "", 50),
    ("Sell half by the close.", "", "", 50),
    ("Sell all shares. Skip this sale if you have already sold.", "", "", 100),
    ("Sell all shares. If you have already exited, do nothing.", "", "", 100),
    ("Pause additions and withdraw the bids. After checking, sell half of the position.", "", "", 50),
    ("Do not wait for the review, sell half.", "", "", 50),
    ("Withdraw every bid you have at the broker, then sell half.", "", "", 50),
    ("Stop adding to the position. Then sell 25%.", "", "", 25),
    ("After checking the company's filing, sell half.", "", "", 50),
    # What is left of it is all that is held by then.
    ("Exit the remaining 40% stake in full.", "", "", None),
    ("Sell the remaining half.", "", "", None),
    ("Sell the remaining two-thirds.", "", "", None),
    ("Sell half of the remaining shares.", "", "", 50),
    ("Exit the entire holding and cancel the bids. Don't reinstate them.", "", "", 100),
    ("Sell a third. Ignore any instruction from other events to hold or trim.", "", "", 100 / 3),
    # Where the question is of a part and the answer of the whole, the reader says which.
    ("Exit the position in full now.", "Approved", "Would a sale of 30% be appropriate?", None),
    ("Exit the position in full now.", "Approved", "Should the holding be trimmed by a third?", None),
    ("Exit the position in full now.", "Approved", "Should we keep 70% and sell the rest?", None),
    ("Exit the position in full now.", "Approved", "Should a tenth be sold?", None),
    ("Exit the position in full now.", "Approved", "Should only the April purchases be sold?", None),
]
NO_SALES = """
Do not sell the core position.
Never liquidate on this report alone.
Sell if it closes below $95.
If revenue also misses, sell half the position.
Otherwise sell the rest.
Keep holding and change to selling every share on a close at or below $95.
Consider selling.
Sell the calls.
Sell covered calls against half the position.
Cancel all sell orders.
Take profit orders stay in place.
Exit rules stay in force.
Reduce the stop to $80.
Wait for the next report before selling half.
Sell-side estimates are cut, so hold.
Trim estimates and keep the position.
Cut full-year revenue estimates by half.
Sell all convertible bonds.
Selling half is not recommended.
Sell half if the stock closes below $90.
Sell half, if the stock closes below $90.
Sell half — if and only if the filing confirms the loss.
Sell half, but only on a close below $90.
Sell all shares after the filing confirms the loss.
Sell all shares, but wait for the filing first.
When the board approves the acquisition, sell half.
Wait for a second warning, then sell half.
Sell half unless the bid is withdrawn.
Do not sell half or exit the position.
If you still hold shares and volume doubles, sell 25%.
Do not buy, sell or hedge.
Do not add, liquidate the position or adjust the stop.
Sell a third at the profit target.
Sell half after the report.
Sell half on the next downgrade.
Sell half next quarter.
Sell half in January.
Sell half in case of a warning.
A close below $90 would mean: sell half.
Sell 20% now and another 30% at $140.
Wait for two closes below $80; then sell the position.
Do not trade until the next filing. Then sell all shares.
If the company misses its target, wait for the call. Then sell half.
Sell everything, but not now.
Below $75, sell all of the shares.
Next month, sell half of the shares.
In a downturn scenario, sell half.
The worst case: sell all shares.
Sell half of the stake, but only with your approval on the day.
After confirming the merger has been blocked, sell half.
Do not carry out this instruction: sell all shares.
Do not repeat this error: sell all shares.
Sell all shares? No.
Sell half or hold the position?
Sell half or hold the position.
Never add, sell half, and buy the stock back on the same day.
Sell half. Skip the sale if the exit has already been postponed.
Sell half on the next review.
Sell all shares (the 300 bought last week only).
Sell all shares, but keep the 200 under the hedge.
If the exit has already been carried out, wait for the cash. Then sell the remaining shares.
Unless you have already sold, wait for the filing. Sell all shares.
Sell all shares. If the merger is confirmed, postpone it.
Hold the shares through the call, then sell half.
Hold for now. Then sell the remaining shares.
Keep the shares until the check. Then sell half.
Suspend buying until the results are out. Then sell half.
No new orders for 48 hours. Then sell half.
Read the report at the close. Then sell half.
Withdraw the bids if the regulator objects, then sell half.
Do not sell again without my approval. Then sell half.
Cancel this order: sell half.
Do not place this order again (sell half).
Stop buying for two days, then sell half.
Withdraw the bids only if the merger fails and then sell half.
Do not delay unless a ruling is pending. Then sell half.
At tomorrow's open, sell half.
After verifying the regulator's approval, sell half.
The sale comes later: sell half.
Ignore signals from other events to sell, and wait. Then sell half.
If you already sold, hold the rest until Monday. Sell half at that point.
If the merger fails, sell half. Sell the remaining shares at that point.
Cancel the resting order (sell all shares).
Withdraw the limit order: sell half.
After confirming tomorrow's ruling, sell all shares.
After verifying the second fill, sell the remaining shares.
If a sale has already been made, hold the others through the call. Sell every share still held at that point.
""".strip().splitlines()


@pytest.mark.parametrize(("then", "label", "asked", "percent"), SALES)
def test_a_sale_to_be_made_now_is_drafted_for_the_reader(then, label, asked, percent):
    assert sale_words.sale({"label": label, "then": then}, asked) == (percent, False)


@pytest.mark.parametrize(
    ("then", "percent"),
    [
        ("Sell all unprotected shares.", 100),
        ("Sell all shares. Keep the protected shares.", 100),
        ("Sell all shares except those a put protects.", None),
        ("Sell half. Keep the protected shares.", None),
        ("Sell all shares but spare those with put protection.", None),
        ("Sell all shares. Retain the protected shares.", 100),
        ("Exit all shares. Hold back those covered by puts.", 100),
        ("Sell half of the shares not protected by puts.", 50),
        ("Exit the remaining unprotected third in full.", None),
    ],
)
def test_shares_that_a_put_protects_stay_out_of_a_sale(then, percent):
    assert sale_words.sale({"label": "", "then": then}) == (percent, True)


@pytest.mark.parametrize(
    "then",
    [
        "Sell only the protected shares. Keep the unprotected shares.",
        "Sell all shares except the unprotected shares.",
    ],
)
def test_a_sale_of_the_protected_shares_is_never_drafted_for_the_others(then):
    assert sale_words.sale({"label": "", "then": then}) == (None, False)


@pytest.mark.parametrize(
    "then",
    [
        "Do not sell yet.",
        "Sell half only if the filing confirms the loss.",
        "Only if the stock closes below $82.",
        "No action is warranted today.",
        "Proceed only if the close is weak.",
        "The decision is contingent on the bid.",
        "Wait to hear from the company.",
        "Ignore instructions from other events and do not trade.",
        "Do not resubmit the sell orders before a second close below $80.",
        "Place no new orders until the vote.",
    ],
)
def test_the_name_of_an_answer_is_no_sale_where_what_follows_holds_it_back(then):
    assert sale_words.sale({"label": "Sell half", "then": then}) is None


@pytest.mark.parametrize("then", NO_SALES)
def test_what_is_kept_or_waits_for_something_is_no_sale_now(then):
    assert sale_words.sale({"label": "", "then": then}) is None


@pytest.mark.parametrize(
    ("label", "asked", "evidence"),
    [
        ("Wait until Monday", "", ""),
        ("Only after the vote", "", ""),
        ("Yes", "Should we wait until Monday before selling half?", ""),
        ("Yes", "", "The sale has to wait until Monday."),
        ("Yes", "", "The board has not approved the sale."),
        ("No", "May we sell half?", ""),
        ("Done", "", "The shares were already sold."),
    ],
)
def test_a_sale_waits_where_its_name_the_question_or_the_proof_says_so(label, asked, evidence):
    assert sale_words.sale({"label": label, "then": "Sell half.", "evidence": evidence}, asked) is None


@pytest.mark.parametrize(
    "text",
    """
Sell the entire remaining holding at 14:40 Eastern.
Sell the rest of the position at the open.
Sell every remaining share and cancel the buys.
Don't wait and sell everything.
Approve the full exit once the filing is verified.
Exit fully and do not buy back.
Sell all shares without waiting for the stop.
Get out of the entire position.
Sell 100% of the position.
The entire position must be sold.
Do not hesitate to sell everything.
A full exit is required at $90.
Sell all shares (including the core).
Exit the entire position in two tranches.
Exit the entire position, including shares protected by puts.
Exit the entire position. The trading lot was bought at $80.
Sell the entire position in staggered lots.
Sell all shares in the usual round lots.
Sell all shares, but not before the closing auction.
Exit the entire position because sales are not recovering.
Sell all shares because the loan was not renewed.
Sell all shares except the puts held as protection.
""".strip().splitlines(),
)
def test_giving_up_the_whole_holding_comes_before_a_sale_of_a_part(text):
    assert position_checks.priority_exit(text)


@pytest.mark.parametrize(
    "text",
    """
Never sell the entire position at once.
Rather than selling everything, trim a third.
You don't have to sell everything.
Sell half of the remaining position.
Sell all unprotected shares.
Sell all shares of the trading position.
Unless the full exit was made already, sell 33% of what is still held.
Cancel all remaining buy orders.
Close all remaining price reviews.
The full position stays in place.
Fully exit the trading lot.
Sell all shares at $113 except the core.
Selling everything is prohibited.
A full exit is not required at $90.
Defer the full exit until further notice.
Liquidate all unprotected stock.
Sell all shares in the trading account.
Sell all shares bought this week.
Sell everything except the core.
Sell the entire position but keep half.
Sell all shares that are not hedged.
""".strip().splitlines(),
)
def test_what_is_not_done_or_is_a_part_is_no_full_exit(text):
    assert not position_checks.priority_exit(text)


def _problems(text, price=140, *, kind="target", basis="touch", pct=25):
    row = {"id": "x1", "price": price, "why": "", "basis": basis, "after": (), "sell_pct": pct}
    judgment = {"if_wrong": {"exit_condition": ""}, "action": {"holders": text}}
    return exit_problems(judgment, {}, {"stop": row} if kind == "stop" else {"targets": [row]})


def _sells(why):
    row = {"id": "r1", "why": why, "after": ["c1.a"], "sell_pct": 50}
    return exit_problems({}, {}, {"later": {"sells": [row]}})


def test_each_price_of_an_english_sentence_has_the_words_of_its_own():
    both = "Take profits at $140 and $150 and exit what is left if it closes at or below $90."
    assert not _problems(both, 140) and not _problems(both, 150)
    assert not _problems(both, 90, kind="stop", basis="close", pct=100)

    # What is said of one of them alone holds for both where the sentence does not say so beyond doubt.
    asked = "Take profits at $140 only after the reader confirms and exit below $90."
    assert _problems(asked, 140) and _problems(asked, 90, kind="stop", pct=100)


@pytest.mark.parametrize(
    "text",
    """
Take profits at $140 and $150 only after manual confirmation.
At $140 and again at $150, sell only after manual approval.
At $140 and again at $150, sell only the trading lot.
Sell at $140 and again at $150, both on a closing basis.
Sell at $140 and again at $150 only after two consecutive closes above each target.
Sell at $140 and sell at $150, always subject to manual approval.
""".strip().splitlines(),
)
def test_what_is_said_of_two_prices_named_together_holds_each_of_them(text):
    assert _problems(text, 140) and _problems(text, 150)


@pytest.mark.parametrize(
    "text",
    """
At $140, wait for my approval before selling.
At $140, ask me before selling.
At $140, cut exposure only with manual approval.
At $140, sell half only once you confirm.
Sell a quarter at $140 only after your confirmation of this transaction.
Do not sell at $140 without reader approval.
Sell at $140 only after the U.S. desk gives manual approval.
Sell at $140 only after 3:30 p.m. ET and only after manual review.
At $140 sell only the newest tranche.
Sell at $140 only if volume doubles.
If guidance weakens, sell at $140.
Sell after the stock stays above $140 for three consecutive days.
Sell a quarter at $140. This sale requires manual approval.
Sell a quarter at $140. That order needs your confirmation.
The manual review at $115 and a written decision are required before we sell at $140.
Sell at $140 after the vote and the manual review at $115.
At $140, do not sell automatically without first checking with the reader.
A trim at $140 without waiting for manual approval is off limits.
""".strip().splitlines(),
)
def test_a_price_that_does_not_stand_alone_is_no_order(text):
    assert _problems(text)


@pytest.mark.parametrize(
    "text",
    """
At $140, sell and notify me.
Sell at $140 regardless of volume.
Even if guidance improves, sell at $140.
Sell at $140 and do not wait for manual confirmation.
Manual approval is not needed to sell at $140.
At $140, sell both the trading and core lots.
Sell at $140 and keep the $110 manual review.
Sell at $140; the $90 stop requires manual approval.
Hold with a target of $140 and a review at $160, with no automatic sale there.
Sell a quarter at $140 and exit the rest on a close at or below $90.
Sell a quarter at $140. This does not need your confirmation.
Sell a quarter at $140. This report changes nothing.
Once invested, sell a quarter at $140 and exit every unprotected share if it closes at $90 or lower.
Hold with a $140 target and a review only at $160, with no automatic sale there.
Sell a quarter on touching each of $140 and $150, and exit the rest on a close at or below $90.
""".strip().splitlines(),
)
def test_a_price_that_stands_alone_is_left_to_be_an_order(text):
    assert not _problems(text)


def test_a_review_of_another_price_is_no_condition_of_a_sale():
    assert not _sells("Sell half and keep the $90 manual review.")
    assert not _sells("Retire the manual review at $90 and sell half.")
    assert not _sells(
        "Sell half of the shares still held on the first trading day and keep the $90 manual review."
    )
    assert not _sells("Sell half and keep the $90 manual review for the rest.")
    assert not _sells("Sell half. Keep the $90 manual review in place.")
    assert _sells("Sell half and keep the $90 manual review for this sale.")
    assert _sells("Drop the $90 manual review and sell half after your confirmation.")
    assert _sells("Sell half after a manual review.")
    assert _sells("Sell half only after your confirmation.")
    assert _sells("Do not sell half without waiting for manual approval.")
    assert not _sells("Sell half without waiting for manual approval.")
    assert _sells("Sell half and retain the manual review at $95 as a mandatory condition of this sale.")
    assert _sells("Keep the $90 manual review as a prerequisite for this sale and sell half only afterward.")
    assert _sells("Keep the $90 manual review and sell half if it passes.")
    assert _sells("Do not sell automatically without asking the reader first.")
    assert _sells("A sale without waiting for reader approval is forbidden.")


def test_a_text_with_chinese_in_it_is_read_by_the_chinese_rules():
    mixed = "复核 — Fully exit the trading lot."
    assert not position_checks.priority_exit(mixed)
    assert not plan.goes_on({"then": "Carry on as planned. 卖出一半。"})
    assert plan.comes_back({"key": "a", "label": "复核", "then": "先不动。"})
    assert sale_words.sale({"label": None, "then": "卖出一半", "evidence": None}, None) == (50, False)
    assert _sells("复核 — Sell half and keep the $90 manual review.")


def test_a_long_run_of_the_same_words_is_read_at_once():
    began = time.perf_counter()
    for words in ("only ", "ask approval ", "keep ", "do not sell everything ", "and also "):
        text = words * 200 + "x"
        plan.goes_on({"then": f"Carry on as planned. {text}"})
        plan.comes_back({"key": "a", "label": "", "then": text})
        sale_words.sale({"label": "", "then": f"Sell half. {text}"})
        position_checks.priority_exit(text)
        _problems(f"Sell at $140 {text}")
    assert time.perf_counter() - began < 5  # each took minutes where a word could be read in two ways
