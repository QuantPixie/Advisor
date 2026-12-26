# Placing orders

Languages: [English](orders.md) | [中文](zh/orders.md)　·　[Back to the README](../README.md)

[Single orders](#single-orders) · [Missing receipts](#missing-receipts-and-broker-approval) · [Interrupted orders](#after-an-interruption) · [Share splits](#when-a-split-may-have-changed-the-share-count) · [Batch submission](#batch-submission) · [Advance confirmation](#advance-confirmation) · [Options](#option-orders) · [Event Sniper](#event-sniper)

The [intraday desk](intraday.md) needs your advance approval for a complete plan or, separately, for recurring rules on a completed Alpaca replay. Applying a study alone only starts observation. Recurring approval allows whole-share day limit brackets, cancellation of their own unfilled or protective orders and exits of incremental shares under the signed terms, including when the page is closed. Be ready to take over. A timely fill after cancelling protection is uncertain.

Each executable strategy in **Parallel strategies** requires its own approval and funding limits. Check the triggers, slice sizes, exits and fallback before approving. Priority only affects competing future entries in the same symbol. The service monitors exits, and market sales may slip. Previewing, watching or reordering grants no authority.

## Single orders

Orders start disabled. The dashboard needs a password, a readable brokerage account, a verified
session clock and your order switch on. The [broker and data tables](sources.md) show which
checks each connection supports. The desk reads a fresh price from the **main quote source** when
eligible. Charts, news and research chains never supply execution quotes. A ticket that requires
a price is refused if one cannot be verified. For a ticket that can proceed without a price the
preview tells you that it is missing. Review it again after changing the main source.
The ticket button names the broker. Press it to check the order against the current account.
The dashboard flags unsupported terms before confirmation. The preview shows the checked order,
the account's last digits and whether it uses paper or live funds. Press "Confirm and send"
to send that order once.

- What is checked: share count, prices, exits on the right side of the entry, the limits on
  extended-hours orders, the largest single buy (25% of equity by default), and no short selling. Every
  check reads current balances, sellable shares, session status and any required quote. If the broker
  has no trading clock, the main quote source supplies it. Missing required information blocks the
  order. Shares claimed by open sales or covering calls the account has sold cannot be sold from
  here. A market buy is refused while the market is
  closed: it would fill at whatever the open brings, so no cap could be held to it.
- What the dialog tells you first, without blocking the order: that it will wait for the next open;
  that exits on a day order lapse with it at the close; that a stop triggers only in regular hours and
  promises no price; that the limit is far through the market; that a similar order is already working or
  was submitted minutes ago; and how much of the account the stock will be after a buy.
- The preview is tied to the current account and main quote connection. Changing the main quote
  requires a fresh preview. Changing brokerage accounts or trading credentials also switches
  "Submit orders from the dashboard" off until you enable it for the new account.
- A single ticket sends one order. A batch covers the orders listed for confirmation in the preview.
  Check the count and each ticket. Immediate buys go one by one and stop at the first failure,
  unknown result or request for broker approval. Check each result, including any orders left unsent.
  Orders approved in advance wait for their own conditions. Advisor records each submission in
  `orders` before sending it once. Another click, a lost response or a restart never resends it.
- For single stock orders and batches of plan buys, the desk checks open orders and the past
  ten minutes of dashboard submissions on the same account. A possible duplicate that appeared
  after preview stops that order and the rest of its batch. Earlier orders remain submitted.
  Check the original orders, then preview and confirm again if you still want another order.
  The desk cannot see orders placed elsewhere after its last broker check.

## Missing receipts and broker approval

- A submission without a broker response stays marked "Outcome unknown". A missing lookup cannot
  establish that the order failed. The dashboard checks the original receipt with the original
  account and blocks further orders for that symbol even if you switch accounts.
  Choose "Checked, broker did not receive it" on the stock page only after the original broker
  confirms non-receipt. If the order is unfilled, missing or still working, keep the block in place. The dashboard queries the broker again before accepting
  your answer. A request that never established a connection is recorded as unsent and may be tried
  again. A cancellation without a response may have taken effect.
- **Robinhood.** The dashboard supports whole-share buy and sell orders for individual stocks and ETFs,
  including market, limit, stop-market and stop-limit orders. Extended hours require a limit order.
  Attached exits, a target and stop as one order, and direct repricing are unavailable. Broker warnings
  appear before you confirm. A new
  warning found on the final check requires a fresh preview and confirmation. An order that requires
  approval in the Robinhood app appears as **Awaiting approval in the broker's app**. The dashboard checks the original
  approval ID and blocks further orders for that stock until the result is known. A missing lookup
  leaves approval pending. In a batch, an approval request stops the remaining orders and leaves its
  plan step open. An order authorized in advance stands down if the broker returns a new warning.
- A buy with both exits is sent as a bracket order; with one of them, as one-triggers-other. A drafted
  order that carries exits is good-till-cancelled, because exits last only as long as the order that
  carries them. A sale has no exits of its own; the one thing it may carry is a stop under its own
  limit, which makes it a holding's target and stop as one order (see below).
- **Every step of a plan is one order.** A buy can carry its stop and its target with it: that is one
  order. But sell orders resting at a broker each lay claim to the shares they would sell - a stop for
  everything and a target for a third cannot both rest, and two targets with a stop cannot be placed in
  one go at all (Alpaca's own documentation says as much). So a plan is split, by rule, into lines that
  each say "if" and each end in one order: a tranche's price can rest at the broker now; so can a
  plan's sale when it is the only one and does not wait for a close, and so can the one pair of sales
  that is a single order (the next point); every other sale is watched for
  here - when its price comes you are told, and one click is that order, drafted - or confirmed in
  advance and sent by the system. With orders confirmed in advance switched on, that is what the plan
  card offers first for every line, and "or rest it at the broker now" is folded under it: an order
  confirmed in advance goes out only when its price comes, ties up no buying power and no shares until
  then, can wait many days, and can go out before the open and after the close as well (see "Orders
  confirmed in advance" below). Of the orders the dashboard rests at the broker, a limit order that
  carries no stop is good till cancelled and marked for extended hours, so it fills before the open
  and after the close too; an order that carries a stop (a bracket, a target and stop as one order)
  and a stop order fill in the regular session only. A buy carries the stop only when the stop really can go with it: it
  triggers intraday and no target sells a part; with a single target that sells everything, both go
  out as a bracket. Otherwise the stop is a line of the plan by itself, and the order's reasons say why.
- **A holder's target and stop as one order.** One pair of sales can rest together, because the
  broker takes it as a single order: a stop that triggers intraday and one target that sells
  everything, both for all the shares held. Alpaca calls it "one cancels the other" (OCO): a limit
  sale at the target with the stop under it; whichever fills, the other is cancelled, so the shares
  are claimed once. When the sales a plan still has to come are exactly those two, you hold whole
  shares and the price is between them, both lines can be left with the broker: either one opens the
  same order - everything held, good till cancelled, with the reasons why the two can go together -
  and one button sends it for both. Leaving a sale with the broker does not tick its line off: the
  line reads "Resting" and stays in the plan, so when its price comes you are still told, and a
  stop still sets off a fresh analysis - the alert says the resting order should be doing the
  selling, so check before selling again. (That holds for any stop or target left with the broker,
  not only for a pair; cancel the order and the line is simply a line again.) A target that sells a
  part, a second target, or a stop that waits
  for a close stays a line of its own, as above - and so do both lines while puts the account holds
  stand in for the stop (below): the pair would sell everything held, puts or no puts. The order is checked like any other (the stop under
  the limit and under the market, no more shares than are free, regular hours only) and is confirmed
  at the moment, never in advance. It sells what is held when you place it: shares bought later are
  not in it, and it says so while tranches are still to come. The dialog also says what such an order
  is: both ends rest at once, cancelling either cancels both, and in a very fast market both may
  fill before the broker can cancel one. Afterwards each end is listed as the order it is and can be
  given another price or cancelled like any working order. The ticket builds the same order by hand:
  a limit sale with its stop switched on. Only the Alpaca adapter supports this combination.
  With another broker you can place a supported order for one side and monitor the other here.
- **Another price for a working order.** Where the broker supports repricing, you can change the price
  of a working limit or stop order. It takes the same two steps as an order: you name the price (dragged or typed
  on the chart, or in the list of working orders), the server checks it against the account as it is
  now - only a price the order already has can change, a buy is held to the per-order ceiling at its
  new price, and a stop-limit's two prices must agree - and the dialog says what changes and what you
  should know (a stop moved lower, a price that would fill or trigger at once, an order that is one of
  a pair of exits, a closed session). Your confirmation is sent once; if the order changed in the
  meantime (filled, replaced, cancelled) nothing is sent, and a change the broker did not answer is
  recorded as unknown and never resent. At the broker a change replaces the order with a new one at
  the new price: what has filled stays filled, and the order's place in the queue starts again. An
  order still queued for the open cannot be given another price: Alpaca refuses, and the dashboard
  says so and what to do instead.

## After an interruption

**If shutdown interrupts a scheduled event decision before the desk claims an order,**
the unfinished answer is discarded. On restart the service can judge the event afresh within
six hours of its scheduled time. Your own decision takes precedence. All regular checks
and the original expiry still apply. If the window closes, any unclaimed advance orders
for that event lapse and you receive an urgent alert. Check the outcome and confirm any
orders separately.

The dashboard checks its records and looks up each interrupted order
in the original account without waiting for you to open the stock page. Each interrupted
advance confirmation gets its own alert. Only an intact original database can establish
that the attempt stopped before the order was recorded for dispatch. That confirmation is spent.
While an outcome is unknown or App approval is pending, new orders for the stock are blocked.
Check the original account and avoid resubmitting. Missing or conflicting identifiers cannot
clear the block automatically. Switching accounts, a lookup miss or a long wait proves nothing.
After approval the dashboard keeps checking by the approval reference. Acceptance does not
establish a fill or mark an open step complete. If you restored a backup or lost a database
journal, keep trading off and verify the orders with your broker. Later records may be missing.

**Missing local order.** On the stock page, check unresolved orders for the advance confirmation
number, account suffix and next steps. Only ordinary stock orders with a verifiable tastytrade
account and mode, confirmed within the last 101 days, with a unique, uncontested original client
order ID qualify. With trading enabled on that account, select **I verified non-delivery with the
original broker** only after the broker confirms non-delivery. A missing fill or search result
proves nothing. The dashboard checks the account and order again. If still absent, your confirmation
records the order as unsent with an urgent alert. It never rearms or resends. A match, incomplete
search, unresolved approval or insufficient records keeps the block. Request a receipt from the
original broker and compare it with the original records.

**Following the order.** The dashboard reads the original receipt every few minutes and
whenever the account stream reports a change. For a cancellation, expiry or rejection with
verified zero fills, an urgent alert explains the result. Only a completion recorded by that
order can be undone. Price steps return to waiting and immediate actions in the original
event plan return to “needs you”. Your own marks and older steps without reliable attribution
stay as they are. Partial fills are reported without changing the step. Missing quantities
remain under review. A second interruption leaves any unfinished step change and local alert
for the next restart. Orders are never resent. Confirm again for a new automatic submission.
Once you change an order's price, follow the replacement yourself.

## Batch submission

- **The whole buy plan under one confirmation.** Where the broker supports attached stops, the
  remaining tranches of a plan can be checked and confirmed together: each rests at its price as a good-till-cancelled limit order, with the
  plan's stop attached where it can go with a buy (see the point above). They are sent one after another, each checked against the account as it is
  then; the first that does not go through ends the run, and the dialog says what became of each. The
  largest-single-buy guard applies to the total of what one confirmation covers.
- **Closing the stock position ends its local sale authorizations.** When the connected account confirms
  that the last share is gone, its untriggered stop, target and event sales can no longer submit,
  in any session. Buying the stock again requires fresh confirmation. Shares that are held but reserved
  or protected by puts still count as held. Broker orders and outstanding receipts retain their own status.

## Advance confirmation

- **Orders confirmed in advance (off by default).** Switched on under "Access and orders", this lets
  you confirm an order for one step of a plan ahead of time: when the price gets there, or a key
  date's question is answered, the system can send it to the connected broker without asking again. You can
  approve eligible steps together. Event outcomes require individual approval. A buy names its
  shares and a sale names a share of whatever is held when it fires; it is checked like any other order
  against the account as it is then (the cap, no shorting, the same account) and not sent if a check
  fails; it is sent once; it is out of service the moment you deal with the step by hand, the keys
  change or its date passes; and you can take it back at any time. A question answered by the model
  fires nothing unless you also switch on "Let the model's verdict send orders confirmed in advance".
  A question answered by a trend indicator (the price against its 50-day average, the month's return
  over the S&P 500, the sector ETF against its own 50-day average, the share of peers above theirs)
  never fires anything, and no order can be confirmed in advance for its outcome: these readings are
  new and untested, and two of them rest on a list of peers and a sector ETF you may change any day, so
  they tell you the outcome and what the plan says to do, and leave the order for you to confirm then.
  The same holds for an event the analysis named as one of these and that cannot be read as one (three
  outcomes, say): it is not handed to the model instead, and news cannot settle it either.
  A new analysis does not void it for being new. When the new plan still has the step you confirmed
  for, on the same terms, the order goes on under the new plan and you hear nothing about it beyond
  a line in the analysis's own alert. The same terms are checked by rule, never by the model: the
  same kind of line at the same price, judged the same way (on a touch or by the close); a target
  that sells the same share; a buy whose tranche has not shrunk by more than a fifth and, where the
  order takes a stop along, whose stop has not moved; for an outcome of an event, the same event at
  the same time with the same question (and indicator), still awaited, an outcome of the same name,
  and the same thing called for at once. Anything else - the line moved, the share changed, the
  question was reworded - voids the order that instant, and when in doubt it is void.
  The dashboard immediately records an urgent alert for every advance order sent, blocked or
  voided by a new plan, with the reason. On trading days these alerts bypass mute, quiet hours,
  importance thresholds and cooldowns. On New York weekends and full market holidays, including
  Sunday evening, check the dashboard for these alerts. The stock's plan lists what a new version kept and what it voided.
  Only the main quote can trigger a line. While its eligible trade stream is connected the line is
  judged from the pushed trades, and counts as reached once the price has stayed beyond it for 3
  seconds (one trade alone never counts), so it is seconds behind an order resting at the broker;
  while the stream is not connected (another program holds it, the subscription does not include
  it, the connection is down, or the market source does not push) it is judged at the "intraday
  quote refresh interval" and may be minutes late. A line confirmed by the close is always judged at
  the first refresh after the close, and by the regular session's own closing price: where the market
  source gives that price (Alpaca does), nothing that trades after the bell counts, however low or
  high, and until the source has given it the line is not judged; where a source does not give the
  close separately, the latest trade read then is taken for it, which may be a trade made after the
  close, and the confirmation says which of the two it is. The confirmation also says whether a line
  is judged from pushed prices or at the refresh at that moment. Where the price already stands beyond
  the line when you confirm, it is judged again at once against a fresh reading, and the order goes
  out then if the price is still beyond it (and, before the open or after the close, the book would
  deal at its limit; an order for the regular session only waits for the open).
  For a fill at the touch, rest the order at the broker - where a limit order without a stop fills
  before the open and after the close as well, and an order that carries a stop, or a stop order,
  in the regular session only.
  **Before the open and after the close as well.** In those hours (4:00–9:30 and 16:00–20:00 in New
  York) nothing fills but a limit order marked for extended hours: a market order, a stop order and
  an order that carries a stop do not fill there. So an order confirmed in advance for a
  line judged on a touch may be confirmed for those hours too: a buy with a price and a target are, as
  the plan gives them; a stop is not - it sells everything, and a dip in a thin market is not the fall
  it guards against - though you may switch it on. When the price comes there, what goes out is not the
  order you see for the regular session but a limit order marked for extended hours, good till
  cancelled: a buy's
  limit a little above the offer at that moment, a sale's a little below the bid (the last trade where
  the book has no price on that side; 0.3% as proposed, and
  anything from 0.05% to 2% before you confirm); where the market has already turned back over the
  limit you confirmed, it is counted from that limit, so it is never further from what you confirmed
  than that margin. A buy sent this way cannot carry its stop: the stop line needs an order confirmed
  for it separately once the buy has filled, and both the confirmation and the alert say so. Those
  hours are judged from pushed trades, odd lots among them, which must stay beyond the line for 3
  seconds as in the session. A thin stock may trade once in several minutes there, so the market
  source is also read every minute for the stocks that have such a line: the line counts as reached
  when the latest trade is beyond it and the book would deal at once - the offer no more than that
  margin above a buy's price, the bid no more than that margin under a target's, the bid at or under a
  stop's. A market source that does not push cannot be confirmed for those hours. A line confirmed by the close and an outcome of a key
  date have no moment in those hours and cannot be confirmed for them. That limit order is good till
  cancelled: unfilled, it stays at the broker and may fill in any later pre-market, regular or
  after-market session until it fills or is cancelled, even if the plan has changed by then - if you
  no longer want it, reprice or cancel it among the working orders; the confirmation is used up once
  the order is sent. Orders confirmed in advance before this existed still fire in the regular session
  only: to have one fire in those hours too, take it back and confirm it again.
  **Outside the regular session, overnight buying power only.** Before the open, after the close and
  at night the broker lends nothing on the day's leverage: a buy that works in extended hours can
  use only overnight buying power (twice at most; `regt_buying_power` on an Alpaca account). So an
  extended-hours buy placed outside the regular session is held to the overnight buying power the
  broker reports, and refused before you confirm it when that does not cover it, with both figures.
  A buy confirmed in advance for the hours around the session that costs more than the overnight
  buying power at that moment is told so when you confirm it: should its price come outside the
  regular session it is refused then, its confirmation is used up and you are told. Where the broker
  does not report the figure (moomoo, Robinhood) nothing is checked and the broker decides.
  **The night session (Alpaca only, for now).** US stocks trade at night from 20:00 to 4:00 in New
  York, Sunday evening to Friday morning, and not on the night before a holiday. Alpaca has no
  separate order for it: a limit order marked for extended hours fills at night as it does before
  the open and after the close. So such an order working at Alpaca (a plan's limit order that
  carries no stop, or one sent in extended hours as confirmed in advance) may fill at any hour except
  from Friday 20:00 to Sunday 20:00 and on holidays, and the night is the thinnest of those hours;
  the confirmation says so. That holds whatever the switch below says, and the dashboard cannot turn
  it off: to keep an order from filling at night, make it good for the regular session only, or
  cancel it.
  For the dashboard to send an order when its price comes at night, switch on "Send orders confirmed
  in advance at night too" under Settings → Access and orders (off by default; it needs confirming in
  advance to be on, and turns itself off when the brokerage account changes). From then on an order
  confirmed in advance for pre- and after-market hours is sent at night as well - those already on
  file too, without being confirmed again one by one: the Settings page lists the ones it reaches,
  and they are written to the activity record when the switch is thrown; if the orders on file are
  no longer the list you were shown when you save, the switch is not thrown and the new list is shown. The night's rules are
  stricter than those of the hours around the session. Only a buy's or a target's limit line is
  acted on; a stop is not (it sells everything at the bid, and the night's book is too thin), and
  nothing is bought at night while the price is at or under the stop. Pushed prices are not used:
  once a minute the night's own prices are read in real time (Blue Ocean's trades and quotes, which
  need Alpaca's Algo Trader Plus; where they cannot be read nothing is judged). A line counts as
  reached when the latest trade of this night's session is beyond it, the book has both sides and
  changed within the last 5 minutes, and the limit order sent would deal with it at once; whether
  there is a session that night is the broker's clock to say. Before sending, the desk reads all of
  that again and judges it again: if it no longer holds, nothing is sent, the order confirmed in
  advance is not used up and stays in service, and the reason is written to the activity record;
  an account that cannot be read at that moment, or an order of unknown fate holding the stock
  back, makes it wait in the same way. Nor is a buy sent if the price read again before sending is
  at or under the stop.
  What goes out is the same limit order marked for extended hours (good till cancelled, its limit
  the confirmed margin past the night's bid or offer and never further from the limit you confirmed
  than that margin), without a stop.
  The order to confirm is the one the plan gives: pick a line or an outcome on
  the plan's graph and it is laid out as a ticket (how many, at what price, good for how long), to be
  adjusted before you confirm. Two things about resting orders are said beforehand: a sale is a share
  of what can be sold then, so shares an open sell order or a sold call lays claim to are out of its
  reach, and the alert says what was left unsold; and while a buy order rests, Alpaca's wash-trade
  rule may refuse a market sale on the other side (in practice it does not always) - the confirmation
  says so, and so does an alert if it comes to that.
- **Shares or options for a step is yours to choose, and a tranche is bought one way.** Where the
  analyst advises options for a step, the rules can give the contract and the account may do it, "now"
  on the plan graph asks which way the step is carried out, and a window lays the two ways side by side
  (see [The dashboard](dashboard.md)). The choice is saved with that edition of the plan and only you
  can change it; choosing places nothing and cancels nothing at the broker.
  - A limit buy and a put sold at the same price wait for the same thing: with both in place and both
    filled, the tranche is bought twice. A call bought in place of the shares is the same. So when you
    choose options for a tranche, an order in shares already confirmed in advance for it is void at
    once (the button says so first), and none is confirmed for it afterwards; an option order is taken
    only as the use you chose, for the tranche that is named, and not while a buy for that tranche
    still rests at the broker or an order in shares is confirmed for it in advance. Choosing shares
    again voids the option order confirmed for it. While an order is being submitted or its outcome is
    unknown the way cannot be changed: see that order through first. The rule is held to when an order
    is checked, when one confirmed in advance is put on file, and at the last step before one is sent.
  - Once sent, the option order stands for the tranche: while its outcome is unknown, through the day
    it works at the broker, and while the account holds the put it sold (or the call it bought), the
    tranche's price coming is no call to buy and no order in shares can be confirmed for it in
    advance - whatever the way is changed to meanwhile, and whether or not the plan is rewritten. What
    counts is the order the dashboard sent for that tranche, not a strike: a put you sold at your
    broker yourself is not counted. When it did not fill by the end of its day, or the option is gone
    from the account (expired, assigned or closed), the tranche is its own again and you are told
    once. The account does not say which it was, so the dashboard does not mark the tranche as bought
    for you: if the put was assigned, the shares were bought at the strike, so mark the tranche "I have
    dealt with it myself" and make sure the stop is arranged for; if it was not, whether to sell
    another is yours to decide - the dashboard never rolls one by itself.
  - A plan whose stop has been reached buys nothing more, in options either: an option order
    confirmed in advance for one of its tranches is void, and none can be placed.
  - The analyses that follow write their plans to your choice. Where the new plan has the same step
    again (the same kind at the same price) the choice is inherited by rule: shares chosen over a use
    hold unless the analyst advises a use you have not compared before; a use chosen holds while the
    analyst still advises it; anything else is asked again, with the reason.
- **Every order of a plan confirmed in advance with one click.** With orders confirmed in advance
  switched on, "check these N orders to confirm in advance together" under "now" has every order of
  the plan, as you chose to carry it out, that is not arranged yet checked at once: the lines with no
  order confirmed and none resting (tranches, targets, the stop), and the option orders for the steps
  you chose options for. Being checked together relaxes nothing: each goes through the very check it
  would go through alone, and the dialog shows every one in full - when it is sent, what is sent,
  until when it holds, what to know of it - under "option orders, submitted once the session opens"
  and "submitted when their price comes", with what the buys come to together and what puts sold
  would have to buy if assigned. One that does not pass is listed with the reason and is no part of
  what you confirm; your one click confirms those listed and no others. No two may be for one step; a
  stock has at most 8 orders confirmed in advance, and more is said before anything is checked; steps
  whose way is still yours to choose, and orders for the outcomes of an event, are not among them.
  Each is checked once more as it is put on file (has the plan been replaced, has the way of its step
  been changed) and answers for itself; each can be taken back on its own afterwards, and each is
  still checked against the account as it is when it is sent.

## Option orders

- **Option orders (off by default).** With "Allow option orders" switched on as
  well, under "Access and orders", the use of options you chose for a step of the plan (above) and
  every option the account holds can be checked and then sent or closed from the dashboard; so far
  for an Alpaca account only. It goes the way an order in shares does - the server checks it against
  the account and the contract's quote as they are at that moment, the dialog shows the order that
  will be sent, your confirmation sends it once, and one nobody answered stays "outcome unknown" and
  holds back every further order for the stock, in shares or in options - and within these limits:
  - Only these: a put bought for shares that are held (alone, or with a lower put sold as a spread, or
    with a call sold above as a collar), a covered call sold, a cash-secured put sold, a call bought in
    place of buying the shares, and whatever is held, closed. Two legs go as one multi-leg order that
    fills as a whole or not at all (the broker asks option level 3 for such an order). Anything else
    (a sale with nothing behind it, a call spread, a roll...) is refused.
  - Puts bought never exceed the whole lots held, counting the puts already there and those on their
    way; a call is sold only against shares nothing else lays claim to; a put only against buying power
    the broker says is there; a call bought is held to the single-order ceiling by the shares it stands
    for. A closing order never exceeds what is held, and the long put of a spread cannot be sold from
    over the short one.
  - Limit orders only, for the day, in the regular session; a limit far beyond the quote it would
    trade against is refused as a slip. An option level too low, or a level, a buying power or a quote
    that cannot be read, means no order.
  - An option order is confirmed at the moment or in advance (which needs "Confirm in advance"
    switched on as well): at the moment never together with other orders; in advance it may be checked
    and confirmed together with the plan's other orders confirmed in advance (above). The system never
    sends one you did not confirm. A cash-secured put and a call bought are another way of buying a
    tranche, and are taken only for the tranche you chose that way for. An option order confirmed in
    advance works like this:
    - It is confirmed only for an opening use on the plan card (protection, a covered call, a
      cash-secured put, a call bought), with the contracts and their number fixed when you confirm;
      closing is confirmed at the moment only. The step a use belongs to (for protection, the holding)
      takes one at a time.
    - It waits for no price: it is sent once, 5 minutes after the regular session opens (within a
      minute or two, if the session is on when you confirm). Whether the session is on is the
      broker's clock to say: on a holiday nothing is sent, and it waits for the next trading day.
    - The limit you confirm is the worst price it may go at: it is priced at the quotes when it is
      sent (a buy at the ask, a sale at the bid) and never worse than that; if the quotes are worse
      then, it goes out at your limit and may not fill, which the alert says. When you confirm, that
      limit is checked against the quotes of that moment all the same (one far beyond them is refused
      as a slip), and it cannot be confirmed while the quotes cannot be read.
    - Before it is sent it is checked as an order confirmed at the moment is: the account, the option
      level and buying power, the holding behind it, the options held and on their way, the quotes
      then. If any of these fails or cannot be read it is not sent, the confirmation is used up, and
      you are told at once.
    - It lasts 7 days at most, and never into the day the contract expires. Once the step it belongs
      to has been dealt with or is no longer in the plan, it is void at once and you are told. When a
      new analysis writes a new plan, it goes on only while the new plan still advises that use (for
      protection, with the same expiry; for a covered call, a cash-secured put and a call bought, with
      their step still at its price). So one confirmed for a use the analyst did not advise is void
      when the next plan is written, which the dialog says before you confirm.
    - The order is good for the day and is sent once: it is followed to its end like any other, and
      if it has not filled by the close it lapses, the dashboard tells you, and nothing is sent again.
  - A stop and a put are two ways of protecting the same shares, and the dashboard treats them alike.
    A put the account holds, struck no lower than the stop and not yet expired, answers for a hundred
    shares: what those lose under the stop is the put's to carry, and the stop is not for them.
    - While the puts answer for every share held, the stop line is marked "protected by options" and
      is not counted among the lines with nothing arranged. The stop is not acted on when its price
      comes: you are told once, the stock is analysed again, and an order confirmed in advance for
      the stop is not sent and stays on file. Once the protection is gone (expired or closed) the
      stop is in effect again: if the price is at or below it then, you are alerted as for any stop,
      and the order confirmed in advance goes out then.
    - Where the puts answer for a part of the holding, the stop is in effect for the rest alone. Its
      line still counts as one to arrange, and when its price comes the alert says how many shares
      it is for. An order confirmed in advance for it sells the shares no put protects and no
      others; before you confirm, the dialog says how many that would be as the account stands.
      That one order uses the confirmation up, as any order sent does: you are told what was left
      to the puts, and the stock is analysed again. Once the unprotected shares are sold - by that
      order, by your own hand, or by an order of yours at the broker - and the account shows every
      share still held under a put, the stop line goes back to waiting and sleeps like any stop
      under complete protection (the same happens if you buy the missing puts instead of selling).
      Waiting again does not unsay that its price came. As after any stop that has spoken, the
      tranches of this plan still to be bought are no longer acted on by themselves - no alert when
      their price comes, and an order confirmed for one in advance is not sent - and neither are
      those of a new plan that keeps the stop where it was, until a new analysis moves the stop. The
      buy lines say so ("No longer bought"): they are offered no order to confirm in advance and are
      not counted among the lines with nothing arranged, and you can still place such an order by
      hand.
      Nothing is on file for the shares under the puts then: to have them sold by themselves when
      their protection ends, confirm an order for the stop line again, which you can do at once;
      otherwise the dashboard alerts you when that time comes, and the overview lists the line once
      nothing stands ready for it.
    - A put spread - a put you hold with a lower-struck put sold under it, whether or not the two
      expire together - protects down to the strike of the put sold and no further: below it the
      put sold takes back what the put held pays. So it stands in for the stop only while the price
      is above that strike. The stop line is marked "Protected to" that strike and still counts as
      one to arrange; when the stop's price comes above the strike, you are told the stop sleeps and
      where that ends. At or below the strike sold, the stop is in effect for the shares the spread
      protected, without waiting for the options to expire: an order confirmed in advance sells
      them, once the desk finds the price there too as it reads it itself (with no price to read,
      nothing is sent), and you are told the spread is used up and still in the account, to close
      or keep as you choose. With pushed prices, the strike sold is the line the price has to stay
      beyond. A stop found due below that strike stays due if the price comes back above it, until
      you deal with it. A put sold under a put you hold counts as the other leg of a spread
      whatever it was sold for; one sold at a higher strike than every put you hold (at a tranche,
      say) does not: what it loses is its own, and it shortens no protection.
    - Shares already on sale at the broker count against the unprotected shares first: of eighty
      shares no put protects with thirty on sale already, the order confirmed in advance sells
      fifty and tells you of the thirty, so that with every order filled the shares under the puts
      are still there. Where nothing is left to sell that way, nothing is sent and you are told
      why. A call you sold is taken to lie over the protected shares, as in a collar: its shares
      are out of what the broker lets be sold already, and are not taken off a second time.
    - The order the plan gives for the stop to send by hand is of the unprotected shares as well,
      and says so. And while puts stand in for the stop at all, the plan does not offer the stop
      and the target as one order ("one cancels the other"): that order is for everything held,
      and the broker would carry it out whatever puts the account holds.
    - The rule is held to twice. Before the planner holds a stop back for the first time it reads
      the account again, and a reading that fails leaves the last one standing: if that showed the
      puts, the stop stays held back until the account can be read (no order can go out without
      reading it anyway). And at the last step before an order is sent, the desk counts the puts in
      its own reading of the account at that instant: every share under a put, and it sends
      nothing, the order stays on file and the step goes back to waiting; some shares under none,
      and it is the desk's own count that says how many are sold.
    - Puts awaiting settlement reserve their shares, including after midnight. An exercise receipt alone does not release them while the shares still appear in the account. If the dashboard asks for verification, check both the settlement and the updated share balance with the broker before confirming.
    - You may confirm an order for the stop line while the protection lasts, to take over when it
      ends. It has to outlast the protection to do that: where it would lapse before the puts do,
      the dialog says so before you confirm. A stop order left resting at the broker is another
      matter: the broker carries it out for the quantity it was placed for, whatever puts the
      account holds, and the page says so.
    - Where the analyst would protect the holding with options and a whole lot of it has none yet,
      what the overview lists as not arranged is that protection (the link opens it, to order it
      now or confirm it in advance), and not the stop line alone; once it is confirmed in advance,
      it is listed no longer.
  - Once a call is sold, the shares under it cannot be sold until it expires or is bought back: a stop
    sale for those shares, one confirmed in advance included, will not go through. The dialog and the
    standing order's own notes say so, and you are told at once when a sale did not go out.
- Every submission is recorded in the `orders` table and in the activity log on the Settings page. The stock page lists what
  is working at the broker (with a cancel button that says so when the order is a position's stop),
  what is still unaccounted for, and the last few orders sent from the dashboard with what became of each.

## When a split may have changed the share count

**Check the broker first.** Verify shares, unit price, open orders and protection.
An urgent warning stops the old plan's price checks and retires its unused advance
confirmations. The service never rescales them. It does not cancel an order already
sent or guess its outcome. It continues checking the original receipts. A preview
from before the warning also needs a fresh review. Check the new basis, request a
new analysis on the stock page and confirm any orders you still want separately.
Restoring a step to waiting does not restore authority.

With Alpaca as the main quote source, the service checks the last 90 days of
[split and reverse split notices](https://docs.alpaca.markets/us/reference/corporateactions-1)
for the watchlist, normally once an hour. An effective date after the plan's
price date can stop a plan even with no holding. A failure is recorded and tried
again after five minutes. With a connected broker, a substantial change in a
continuing holding and a matching inverse change in price or per-share cost can
also raise the warning. For a quantity ratio of 1.15 or more (larger divided
by smaller), total cost must match within 1.5%. A price comparison on its own
requires a ratio of at least 1.25 and market value within 1.5% (6% from 2:1).
A price drop without a quantity change cannot trigger this check. If the share count
changes first, the old basis survives a restart. A new comparison needs a different
price stamped at least five minutes after the count changed. Another read of the same
old quote is insufficient. Material price moves are saved so a later sale is compared
with a recent price. A large gap needs a later matching broker and market reading.
Late data, missing positions and simultaneous
trades can hide a split or cause a false alarm. A separate intraday or parallel
mandate and orders resting at the broker have their own rules.

## Waiting out a brief drop on an event day

Open a touch stop in the stock plan. Before confirming it in advance, select **Use an event stop on one date**. Enter a New York weekday within the authorization period or choose a date from the plan or earnings calendar. A calendar estimate can change. The date you sign stays fixed. For a release outside the regular session, select extended hours separately in the ticket and review the limit offset.

The first breach on that date sends an urgent notice and pauses automatic additions in shares, long calls and cash-secured puts on this stock. The stop waits for 60 seconds of trades at or below its effective line. A deeper fall to 95% of the line or lower for 3 seconds can qualify sooner. A price recovery clears the breach. A gap over 10 seconds, a reconnect, a restart or a new session requires a fresh run of trades. This mode requires streaming data. Waiting through a sustained fall can increase the loss.

For **all** advance touch stops, the desk checks the trade and best bid again before submission, including after broker review. Both have to be at or below the applicable line. A trade and a two-sided quote each need a timestamp no more than 10 seconds old, with the ask between the bid and 102% of the bid. A recovery or unavailable evidence leaves the authorization waiting. A feed missing either timestamp can leave a stop waiting indefinitely. A protective put still covers its eligible shares. Stops already resting with a broker, including OCO legs, follow the broker's own terms.

<a id="disclosure-sniper"></a>

## Event Sniper

If you withdraw a result, that event stays under your manual control for this plan. Old previews
can no longer be signed. A late receipt still updates the order record, while your decision stays in place.

Start with [monitoring and estimated costs](event-sniper.md) for alerts alone. A monitor conveys no authority to trade. A new evidence source needs a separate signature even when the same event already has a monitor.

Under **Stock → Plan**, select **Draft Event Sniper orders** on a pending event. The dashboard drafts the announcement type, deadlines, trading session and orders for each outcome. You can edit the draft. Steps that wait for a price still follow the plan. A limit already set in the plan carries over. For an immediate market buy, the draft uses the upper end of the outcome's forecast range as the maximum buy price. For an immediate market sale, it uses a reference quote as the minimum sell price. If the announcement type, report dates or limit cannot be established, the dashboard shows what is missing and keeps the draft available for review.

| Trigger announcement | Evidence and submission conditions |
| --- | --- |
| Form 10-Q quarterly report or Form 10-K annual report | Waits for a specific issuer, reporting period and filing deadline. Earlier reports can serve as rehearsal examples. The initial assessment can still trigger an order before the independent review finishes. A review that arrives first must confirm the same outcome. A disagreement after submission prompts you to check the order. You must confirm any corrective order separately. You can sign for **Submit once both agree** instead, described below. |
| Same-stock RTPR alert and issuer 8-K | Requires [archiving and streaming](sources.md#rtpr-releases). Both a pushed headline and an original filing must arrive after signing and be detected together within 90 seconds of each publication. A common ticker and timing do not prove the two refer to the same event. Only the 8-K body supplies the rehearsal and both readings. The clock runs from the earlier publication. Replacing or disabling the source voids this approval. |
| Company Form 8-K current report | Uses the body of the company's original filing with the SEC. Exhibits, amendments, risk disclosures or references to old cases cannot establish a trigger. The initial assessment and independent review must confirm the same outcome from the same document. |
| SEC civil litigation release | The official release must name the company as a defendant and directly establish the confirmed condition. Investigations or mentions of the company or its executives alone do not qualify. An SEC lawsuit and a court judgment are separate conditions. The initial assessment and independent review must agree. |
| Company 8-K or SEC civil litigation release | Monitors both sources. Either can provide the evidence needed to proceed to order checks. At most one order is submitted per event. If two potentially relevant documents arrive in the same poll, the system does not submit an order automatically. |
| Supported official release or separately signed exhibit | Confirm the exact corporate feed, timestamped public bulletin, related issuer's 8-K or EX-99.1. Both readings must agree on affirmative evidence. Check the original again before each submission. |
| Two independent full reports | Requires an additional switch, two distinct approved publishers reporting the same fact within five minutes of the first publication, a separate independence check and both readings of each report. Default overall deadline 300 seconds, maximum 600 seconds. |
| RTPR press-release headline (headline only) | Requires [archiving and streaming](sources.md#rtpr-releases) and the separate **RTPR headline-only trigger** switch. Only the headline RTPR pushes for the stock is read. There is no body to check it against. The headline must contain a company name you confirmed, be published after you confirm and arrive within 90 seconds of publication. Rules skip previews, schedules, questions, law-firm solicitations and headlines that are too short or may have been cut off, and no model reads them. The initial assessment and independent review must confirm the same outcome from the same headline. A release pushed again under a reworded headline is not assessed. A release published while the push connection is down or the service restarts is not replayed. |

<a id="submit-once-both-agree"></a>

**Submit once both agree (10-Q and 10-K).** Off by default, when the initial reading alone can send the order. With it on, the order is sent only if the initial reading and the independent review find the same outcome. If the review does not finish, reaches no conclusion, fails or disagrees, nothing is sent, the authorization is void and the dashboard says why. Both readings start together with at most 75 seconds each. If they agree, the original is read once more within 15 seconds, so waiting adds up to about 90 seconds. The time limit from publication, 180 seconds by default, stays the same and nothing is sent after it. After the wait the desk checks the account, authorization, plan version and quote again. A restart during the wait voids the authorization and nothing is sent later. The choice is part of the terms you sign and cannot be changed afterwards. To change it, sign again. Authorizations signed earlier keep their original rule.

Current reports and litigation releases require no reporting period. Signed monitoring lasts up to 14 days, subject to the Eastern cutoff and the plan's event time. Except for the two-report channel, discovery must be within 90 seconds of official acceptance or publication. The default assessment and order-check deadline is 180 seconds. Silence and expiry never trigger an order. See [verification limits](limits.md#event-sniper).

Enable the feature in **Settings → Access and orders → Event Sniper (beta)**. Trading, advance confirmation, the selected source and the assessment model must be enabled. Original SEC and RTPR channels require SEC data. New evidence channels also require event monitoring. **RTPR headline-only trigger** is a separate switch beneath it. It starts off, turns off together with **Allow Event Sniper** or when the account changes, and voids all such authorizations when it goes off. When the required details are available, the dashboard generates the checklist and rehearses it on historical documents. A litigation rehearsal may use a different company to illustrate the assessment rules. A headline checklist is rehearsed on RTPR headlines received earlier for the stock or, failing any, for other stocks, and each sample is labelled with where it came from. You can also enter a sample headline of your own under **Edit draft**. With no titled RTPR release in the archive and no sample of your own, no checklist is generated. Within one account, a stock can have only one authorization waiting for a current disclosure or a press-release headline at a time. Confirming a new one lists the existing one in the preview and replaces it. Dual-source monitoring requires both feeds to be readable. An unavailable feed pauses assessment for that poll. Review the account, source, evidence, expiry, trading session, quantities and prices, then select **Confirm Event Sniper**. The preview lists any conflicting pre-authorizations that confirmation would replace. If the list changes or a prior order is in flight, confirmation stops. You can return to the draft to edit it. A brief disconnect can rejoin a rehearsal as long as the service has not restarted.

The desk submits only the confirmed day equity limit order, after rechecking the account, quote and trading session. It does not submit later if the quote moves past the limit, the deadline expires or the trading session is missed. A submitted order may go unfilled. The assessment model can be a decision model or a standard model through OpenCodex. The standard model must quote the announcement verbatim for each yes or no. Changing the assessment model or decision model voids the affected pre-authorizations and sends a notification. A shadow assessment is for comparison only. See [Models](models.md#decision-models) and [The team](team.md).
