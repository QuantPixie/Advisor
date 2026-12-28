# The dashboard

Languages: [English](dashboard.md) | [中文](zh/dashboard.md)　·　[Back to the README](../README.md)

[Overview and pending actions](#overview-and-pending-actions) · [Stock page](#stock-page) · [News and alerts](#news-and-alerts) · [Logs and settings](#logs-and-settings) · [Troubleshooting](#troubleshooting) · [Live charts](#live-charts) · [Minute reconciliation](#minute-reconciliation-on-matching-alpaca-feeds)

## Overview and pending actions

**[Tutorial](first-plan.md)**　Select **Tutorial** in the **Setup guide** and follow the highlights. The first exercise approves a plan and confirms its order. **Exercises** on the tip lists nine more, such as changing or cancelling an order, approving two at once, sizing, alerts, the assistant and Event Sniper. The tutorial uses NVIDIA's historical prices from May 28 to June 4, 2025. It reads no account, calls no model and sends no real order, and nothing you do in it is kept. Without an installation, use the [online version](https://quantpixie.com/demo/guide/).

**First visit.** A guide on the overview has three steps, picking stocks, connecting a model, and connecting market data and a broker. Finishing one leads to the next. The third can be skipped. Market data alone is enough. Without a broker you get analyses and alerts, and cannot place orders. Every step happens on the overview with the same forms as Settings, and a dashboard password is asked for on the spot when one is needed. The guide never switches orders on, and OpenCodex's consent prompts are yours to answer. **View plan** appears once an analysis is on file. Close the guide at any time and reopen it from **Setup guide** in the navigation. It does not appear by itself once there is an analysis, or once there are stocks and a working model.

**First analysis.** To set things up without the guide, open Settings, enter and save the data provider’s credentials. A manual test uses quota and verifies only the selected task. Under **Models → Connection**, check the account, including any shared service. The overview uses the last completed model task since startup or reconfiguration. A configured backend without a result is unverified. A success applies only to the named task. A failure need not mean a connection problem. Opening the overview runs no test. Check **Tasks & prompts** for details. A manual model test saves the current settings and may incur charges.

**Local demo.** Simulated prices can appear with fictional holdings, a paper account or a live account. Check the account label separately. An unknown account type offers no assurance of simulation. News and filings can be real. Analyses and answers are built-in samples marked as such, and no model is called unless you start with `ADVISOR_DEMO_MODELS=1`. The page says which of the two is running. Samples are written on simulated prices only. To analyse real prices, restart without `ADVISOR_DEMO`. The demo places no orders, with real models too, even if a broker is connected. You cannot submit, change or cancel an order, or authorize one in advance. Its database and sign-ins are in the `demo` folder inside the data directory. It ignores broker, market data and model keys set in the environment, and the real service never reads its data.

**On your phone.** Open the [private HTTPS dashboard](always-on.md) in Safari on iPhone or Chrome on Android. Choose Add to Home Screen from Share or the browser menu. On supported devices it opens in its own window and needs a connection. Follow an alert link and sign in if asked. The card opens the matching step only if the saved alert, stock, plan and step agree. A stale link asks you to choose again. Opening a link never submits or preauthorizes an order.

**Reading an analysis.** The stock page highlights changes and exit conditions. In Simple view expand the supporting data to read the full rationale. An identical plan explanation can be expanded in place. Orders, approvals and historical versions retain their own records.

**Signing out.** With a dashboard password, each sign-in lasts up to 30 days. Choose **Sign out** in Settings to end this session, including any copies of its cookie and live updates on tabs using it. Other sign-ins stay active. Changing the password ends all previous sessions. After upgrading from a version without server-side sessions, sign in again. Signing out does not cancel orders or revoke separate trading authorisations.

**Checking freshness.** On a stock page, Quote is the source timestamp (— if unavailable). Last sync is when your browser received the stock snapshot. Both use your local time. If live updates disconnect, check the warning on the page and in any open confirmation. Wait for the snapshot to refresh after reconnection. Retry reads the data again. It never resubmits an order. If you lost the connection while submitting, check the original order with your broker before acting again.

**[Event Sniper](event-sniper.md)** opens with the events being watched, today's findings, today's spend and the state of the sources. Below are any decisions for you, findings from the last seven days with their effect on the plan, and every monitor. Expand a monitor to check timing and cost, adjust it or pause it. Open today's spend for the budget details. Orders still require separate approval on the stock's plan.

**AI stock picks.** Ask from the overview for up to three suggestions. Try a size in an existing plan. Stocks without a usable plan, including those already watched, need a source and are for research only. Select **Watch and analyse** to add a new stock. Asking saves no suggestion, changes no plan and authorizes or places no order.

With a live market source and web permission for both the planner and the researcher, Advisor takes up to ten entries each from the most active, gainers and losers lists. It interleaves ranks, removes duplicates and alternates new names with unplanned watches. It checks up to six with valid quotes from the last four days. Existing plans have their own places. The dialog shows the pool, research coverage and actual number compared. If no usable evidence or existing plan is available, the model is skipped.

Enabled feeds supply up to seven days of news and thirty days of SEC 8-K index entries with specific items. Headlines must match the issuer or ticker and pass the promotional filter. Up to three distinct leads per stock, including at most one filing, reach the model. It must cite a source belonging to that stock. Each card gives a link, publisher, time, rationale and a development that would invalidate the idea. Expand the other leads to check for conflicting evidence. A headline or summary may omit important details. The filing index establishes the subject of a filing. Open the link to check the full text. Invalidation is a manual check and creates no alert or stop.

The five-session comparison uses the same six consecutive closes for the stock and SPY, excluding the current New York day. A gap leaves the comparison blank. The model uses the supplied material without a separate web search. Connected data providers may charge for requests.

**Exact share targets.** Under a plan’s target holding, ask for an AI size suggestion, drag the slider or type a whole number. The model sees per-stock quotes, holdings, research summaries and calculated limits. Advisor checks additions against the position cap, cash, buying power and risk at the stop. It withholds a positive size if holdings, working orders, prices or the stop cannot be verified. The model may also suggest waiting.

The target includes existing shares and reserved buys. The remainder is split across uncommitted entries by weight and price. Estimated spending uses each entry price or the current price for market entries. The market value of the whole target uses the current price. Apply the share count to save it for this plan only. Lowering a target never sells, cancels or amends a confirmed order. You can adjust the shares on an individual advance buy and review the estimated amount before confirming.

Use the [intraday desk](intraday.md) to describe a strategy, review a draft or build one manually. Type “View last backtest”, “Edit active strategy” or “Change watch funding” to open a report or form on the same page. Include amounts with units to prefill limits for your review. The default watch requires a focused tab and approval of each plan. A separately authorised rules-only watch can trade with the page closed. Pause it to revoke new entries. Check submitted orders at the broker.

The same desk lists separately installed [parallel strategies](intraday.md#parallel-strategies) with their own funding, consent, same-symbol priority and receipts. For those strategies, a pause stops buys and revocation also stops cancellations and exits.

![Intraday desk in demo mode](images/intraday-en.png)

- **Simple and full.** The overview, a stock's page and the settings can be looked at two ways, chosen
  at the top right and remembered in this browser. "Simple", the default, puts the conclusion and what
  is asked of you first and folds everything else to a line each (say, "Outlook: about ±5% over the
  next 5 trading days, leaning up", or "Analysis rules: full analysis from news importance 60"); a
  title opens its card, and what you opened stays open. "Full" opens every detail, as before. Choosing
  "simple" again folds what was opened one by one.
- **Overview** counts due steps and unread urgent alerts. Open the [action card](workflow.md) from a step.
  The overview and digest list only checks still ahead in the next seven days. An unresolved check stays
  in its plan after the scheduled time. Decisions already due remain on your to-do list.
  Advance arrangements and upcoming events appear separately and do not increase that count. The same card names the price lines nothing stands ready for: lines of a plan with no order
  confirmed in advance and none resting, whose price coming would only tell you. Where orders
  confirmed in advance are switched on, it says stock by stock how many could be confirmed - the
  dashboard then sends the order when the price comes, before the open and after the close as well;
  where they are not, how many could be left with the broker now. Open the card to review them individually or confirm eligible orders together. On the plan’s graph the line is marked "Alert only". The orders working at the broker are
  read with the account, so one placed at the broker directly counts too. A stop and a put are two
  ways of protecting a holding: while the puts the account holds answer for every share held at a
  strike no lower than the stop, the stop line is marked "Protected by options", is not counted,
  and is not acted on when its price comes (where they answer for a part of the holding, the stop
  still counts: it is for the shares they leave out, and so does a stop under a put spread, marked
  "Protected to" the strike sold, where it takes effect again); a plan whose stop's price has come buys
  nothing more by itself, so its buy lines are marked "No longer bought" and are not counted
  either; and where the analyst would protect the holding with
  options and a whole lot of it has none yet, the card says that the protection the analyst advises
  has not been bought, one click from the option order to check - and to confirm now, or in advance,
  for the dashboard to send after the open (once it is confirmed in advance, it is listed no longer).
  - **Closing prices.** Simple view puts the watchlist above the closing price chart. Full view shows
    the larger chart and summary counts above the list. Switching views preserves the selected stock,
    the range of 5, 20 or 60 trading days and the list order. Drag across the chart or focus it and use the arrow
    keys to inspect a close. The change is relative to the first close shown.
  - **Watchlist** can show all stocks or only those you hold. Sort by the day’s gains or losses. Type a ticker or company name,
    use the arrow keys to select a match, then press Enter to add or Escape to dismiss. Simple view shows prices, changes,
    charts, stances and conclusions. Full view adds conviction, manipulation risk, holdability, volatility and daily counts.
  - **Positions** shows equity, cash, buying power, overnight buying power, cost and unrealised gains. Buys before the open,
    after the close and overnight are checked against overnight buying power. A dash means the broker did not provide it.
    On phones, Simple view groups figures by stock. Portfolio stress, the analysis queue, the assistant, recent advisories and
    the scorecard follow.
  - **Prices** follow the selected main quote. With Alpaca as the main source the dashboard also
    listens for trades in holdings, watched stocks and the S&P 500 ETF. Open pages receive price changes
    once a second. If another client occupies the connection, polling continues. Positions and the
    first stocks on the watchlist get priority when a subscription limits the number of symbols.
    The [chart feed](#live-charts) has a separate selector. An account update from a [supported
    broker](sources.md) prompts a fresh read of holdings, equity and orders.
  - **Price levels** use the main quote. With its trade stream enabled, lines waiting for a touch
    (buys, the stop, targets) are judged from the pushed prices during the regular session, and no
    longer wait for the next refresh. But never on one trade: prices are pushed as one batch a second,
    each the last trade of that second, and a line counts as reached only once the price has stayed
    beyond it for 3 seconds - at least two batches that far apart, with none between them back on the
    other side - and starts over the moment it is back. What follows is exactly what follows a
    refresh: the stop is judged first, nothing is bought once the stop has spoken, and an order
    confirmed in advance is still checked by the desk against the account as it is then and sent
    once. The refresh goes on as before and judges on the price it reads at that moment: while the
    stream is not connected it is all that judges the lines. A line confirmed by the close, the key
    events and everything outside the regular session are as they were. The stream's state in the
    overview's header, and the note beside the "intraday quote refresh interval" in Settings, say
    which of the two is in force.

## Stock page

**Create share image.** In the plan, choose a pending event. The original names stay beside the editor. Replace the generic labels with short public names and check the preview. Only the picture is downloaded or passed to the system share sheet. Advisor renders the 1080 × 1350 PNG locally, in the page language, on a light or dark background. Dates use New York time. The event date and scheduled review are shown separately. Either may still be pending. A missing stop is shown as a dash. The image summarises stock steps, not orders.

- **Stock** shows **What to do now** on the right, including the advice for your position, the stop and preauthorizations.
  While waiting, it shows the nearest price level and its distance from the latest price. Select **Review now** or **Arrange in advance** to inspect the next action. Use **Summarize** or **View rationale** for more context.
  In Simple view the separate ticket starts folded for a plan, except when there are working orders, submissions or an unresolved order status.
  Choosing a trading step from the plan or chart fills the draft order. Sending it requires confirmation.
  Working orders appear below the ticket. The four tabs are **Plan** (the conclusion, the
  chart with the plan's lines, the operating plan, and Event Sniper authorizations folded to one line until
  you use them), **Reasons** (if the call is wrong first, then outlook, news flow, long-term value, risk
  metrics, options), **News and history** and **Company** (fundamentals, peers, the background file).
  The tab you chose is remembered. On a phone, the bottom button opens the action card for a plan. When you draft manually, it jumps to that ticket. Mute, notes and removal are in the upper-right menu.
  - **Event Sniper.** On a pending event, select **Draft Event Sniper orders**.
    Review the proposed source, conditions and orders, and edit them before confirming if needed.
    The card shows active pre-authorizations, initial assessments, independent reviews and order history.
    See [Placing orders](orders.md#event-sniper).
  - **News flow, and how far one story can be trusted**: whether a story can be trusted, and
    what was looked up about it, is that story's own business, so it is shown with the story. Open any
    article and its drawer says how far it can be trusted: what the rules measured (how many outlets told
    it, whether an SEC filing backs it, whether the price had already moved, what looks doubtful and what
    looks sound) and, for a story that set off an analysis, the analyst's reading of it, how to verify
    it, and the web research done for it. A story nobody analysed has the rules' signals alone, measured
    against the market and the filings as they stand when it is opened. On the verdict, "can the story
    behind this analysis be trusted" opens what that analysis rests on, with the same two. Where that
    card stood, the stock's page now sums the news up: over thirty days, how many events (five outlets
    retelling one are one), how many worth attention, whether they lean good or bad, the best source of
    each, how many were told by two outlets or more, the manipulation risk rated by past analyses on
    average, and what to discount (promotional wording, a single non-authoritative source, stories
    weighed against the plan and let pass, what the rules filtered out).
  - **While an analysis runs**: one takes a minute or two. The button in the page head says so, and
    pointing at it (a tap on a phone) shows what it is doing right now: gathering the material, what it
    searched for and which pages it read, whether an advisor was asked, and the model's words as they
    are written. A line under the verdict says the step it is on. None of this is kept afterwards.
    Models called through opencodex speak as they write, whether through Codex or Claude Code; other
    channels show the steps only.
  - **Three sentences open the plan**: beside the price now they answer three questions with nothing to
    unfold. Whether to act: what waits for you, each a press away from its step. What it waits for: the
    next event and its date, or the nearest price where there is no event. What falling to the stop
    would cost: one figure from your purchase cost and one from the price now, each with its share of the
    account. Gains or losses on options are left out, and a gap down can cost more. A tranche an option
    order already stands for is not among the prices waited for, and under a put spread the stop's
    price is the one where the protection ends.
    With no shares, no stop, or a cost or account value that could not be read, it says so and gives no
    figure. Rules work all three out from the plan, never a model. The graph comes next, the sizing
    under it, and the long explanation and the editions last.
  - **Tap a word you do not know**: conviction, manipulation risk, holdability, the invalidation level,
    the position ceiling and preauthorization each open one line of explanation and an example in place.
    Press anywhere else, or Escape, to close it.
  - **Operating plan**: the advice as lines you can follow, each an "if", drawn as one graph. At the
    top is "now" with the price lines in force - sell so much if it rises to here, buy so much if it
    falls back to there, sell everything if it breaks that - set above and below the price now, each
    with the shares it comes to for your account. Below, on one line down the page, are the events that
    will change what to do (earnings, a hearing, a lock-up expiry, the terms of a merger) in the order
    they come: by date, an event that waits for how another turns out after that one, with "Comes
    after" naming the outcomes it waits for, and an event with no date before the first that waits on it. Under each event are its two or three named outcomes side
    by side, each with an estimated likelihood, where the price would roughly be in the week after it
    and what is waited for next. Every line and every outcome ends in one
    order that can be sent as it stands, or in nothing to do: pick a price line and beside the graph is
    its order (how many, at what price, good for how long) with the button that sends it (a stop and
    the one target that sells everything, which the broker takes as a single order, show that same
    order under either line). Where orders confirmed in advance are switched on, the order to confirm
    in advance comes first - the dashboard sends it when the price comes, and for a line judged on a
    touch you choose whether that holds before the open and after the close too - and "or rest it at
    the broker now" is folded under it; pick an
    outcome to see the one order it calls for at once, the lines it brings into force and the steps it
    withdraws; pick an event to see the question it answers, when the answer is known and who judges
    it. With nothing picked, the panel says what there is to do now: each step whose moment has come
    with its order, or else that nothing needs doing and which lines have nothing arranged yet, to be
    confirmed in advance or left with the broker meanwhile. On a phone, whatever you pick opens right under it.
    An event with a definite outcome leaves the to-do list. You can still inspect or correct the outcome
    on the graph; any trades it calls for have their own steps. When the stance is Watch and you hold
    no shares, Now omits hypothetical targets and stops. Lines with an order already resting or confirmed
    in advance remain visible, and the exits return when you hold shares.
    In the sizing under the graph you choose what the plan is carried out with: "Shares, by multiple", the default,
    or "Options, by lot". By multiple, the multiplier multiplies the money: each tranche's dollars are multiplied and then brought down to whole
    shares at its own price. Tranches of 180, 210 and 210 dollars at 110, 100 and 90 buy 1, 2 and 2
    shares; at 5× they are 900, 1050 and 1050 dollars and buy 8, 10 and 11 - not five times 1, 2 and
    2. So a tranche that comes to less than one share at 1× still has its shares at a multiple, and
    never more money goes in than the multiple of what the rule gave. Choose a preset, enter a positive whole number, or expand the
    budget field to try a dollar amount. Each plan saves its own multiplier and a new edition starts
    at 1×. Working orders and standing authorizations keep the quantity or percentage you confirmed.
    New orders go through the usual buying power, order value and sellable share checks. "Options, by
    lot" counts the plan in whole lots instead (1, 2 or 3 lots, or a number you enter): an option
    contract stands for 100 shares, and a position short of a whole lot can use neither protection nor
    a covered call. It has the tranches still to come buy, by their
    weights, exactly the shares the position is short of whole lots, and not one more; before you
    click it says how many shares and dollars that takes and what share of equity the position then
    is, and says so when that passes the rule's ceiling for one stock; the "Risk and options" section
    (below) then opens right under it. It is yours to choose - neither the rules nor the analyst round
    a position up for you - "Shares, by multiple" goes back to the rule's own size, the choice is saved
    with the plan, and a new edition starts at the rule's own size again. A put sold in place of a
    resting buy needs a tranche of at least half a lot: with 40 shares held, one lot leaves 60 to buy
    over two tranches, and two lots are what give each tranche its own contract.
  - **When an event has its outcome** - judged at its time by an indicator or by the model, or picked by
    you on the graph - the plan moves on one step: the lines written for that outcome come into force,
    the order it calls for at once appears under what there is to do now (if you had confirmed that
    order in advance and it has been sent, the step is recorded as done), and an order confirmed in
    advance for a step it withdraws is void. A wrong judgment can be corrected on the graph, or taken
    back. An event without a firm date is never judged automatically: it waits for you, or for news to
    set off a new analysis. When something happens that the graph did not foresee, the stock is
    analysed again and the plan rewritten. The key dates of an advisory written before this show as
    events with two outcomes, yes and no.
  - **News is weighed against the plan first**: once a stock has a plan, a material story no longer sets
    off a full analysis by itself. A quick model first weighs it against the plan in force. A retold
    story, an opinion, or something the plan already allows for goes no further: the news list says why it
    was not analysed again, and the stock's page says under the analysis when the plan was last looked at,
    how many new stories changed nothing, and why. A story about several of your stocks is weighed against
    the plan of each, and the list gives the reason for each. A story that says how an awaited event
    turned out moves the plan on one step and you are told, and the stock is then analysed again as usual
    (an outcome read off the news never sends an order confirmed in advance: that order is voided, and you
    are told so). Something the plan did not foresee is analysed again as before, and so is anything the
    quick look fails on. It can be switched off under Analysis rules. When a new analysis issues a plan
    that keeps earlier steps and events, what you had done or skipped and what had already happened carry
    over.
  - **A failed analysis is not dropped**: when an analysis does not come about (the model timed out, the
    model account's sign-in lapsed), what it was to answer is still owed: the job stays in the queue and
    is tried again on a clock of its own - after 5 minutes, then 15, 30 and 60 as it goes on failing. A
    stock whose analysis keeps failing never holds up another: one that has not failed goes ahead as
    usual. Only when two different stocks have failed one after the other is the model channel taken to
    be at fault: what is owed is then tried one at a time, some while apart, and all of it follows at
    the first success. Two failures in a row earn one alert (quiet hours are respected; an alert held
    back is sent at the next failure), and while the channel is at fault the overview shows "analysis
    interrupted" with the reason. Once you have dealt with the cause, asking for a fresh analysis of
    any stock tries again at once. An analysis is owed for a day. Restarting the service drops it,
    unless news called for it: that is asked for again, and so are stories still waiting to be weighed.
  - **The queue can be seen**: the overview's "Analysis queue" lists every analysis under way or
    waiting: who asked for it and when, and where it stands - the step it is on while it runs; how many
    are ahead of it while it queues; when it starts, for news that is waiting for the rest of the
    coverage; for one that failed, why, how many times, when it is tried again by itself, and a button
    to try now; and it says so when the day's allowance of full analyses is used up or no model channel
    is available. The watchlist's status, the stock page's "analysing" button and the line at the top
    of that page say the same sentence, and so does the assistant when asked what is being analysed and
    why something has not had its turn. An ordinary job reserves one place in the daily allowance
    once admitted. A retry keeps that place, including across midnight in New York. When the
    analysis is saved, it counts towards the day of the write. Cancellation releases the place.
    Manual, discussion and plan requests keep their exemptions.
    Important news that passes screening while the same stock is being analysed joins that analysis.
    The analyst keeps the research already done and updates any draft before saving.
  - **Time by attempt** is in the evidence drawer for the current analysis and in the historical
    analysis drawer. It shows the wait before each attempt and the elapsed time for research,
    judgment, parallel writing, validation, saving and alert handling. Concurrent steps overlap.
    Earlier analyses with only a model receipt retain that receipt.
  - **Shares or options, decided under "now"**: where the analyst advises options for a step (a put sold
    to wait for a tranche, a call bought in place of a tranche whose price has come, a covered call to
    wait for a target, protection for the holding), the rules can give the contract and the account may
    do it, the "now" panel beside the graph leads with "a way waits for your choice", and the line on the
    graph is marked "way to choose". "Compare and choose" opens a window: the way in shares on one side,
    the way in options on the other, each with the orders it comes to for these steps, what it gains and
    what it costs (the option's side with the figures of that moment: what is collected now, what the
    shares cost if assigned, how much buying power is tied up), the comparison at expiry to unfold below,
    and the analyst's reasons with the odds the option market's own prices imply. Where several steps
    could go over to options you tick which: a contract is a hundred shares each time, so none is taken
    for granted. Choosing only saves your decision: it places nothing and cancels nothing at the broker;
    an order in shares already confirmed in advance for a tranche that goes over to options is void
    with the choice, which the button says first.
    Once chosen, that step of the graph reads as the order in options it now is ("sell 1 put ... to
    wait · collect ... now", marked "option order to place"), and "now" lists the option orders not yet
    placed; opening one gives the ticket: checked and sent during the session, or confirmed in advance
    and sent by the dashboard after the open. The last step of the window and the foot of "now" both
    offer "check these N orders to confirm in advance together", which puts every order of the plan
    that is not arranged yet - the option orders and the lines that wait for a price - into one dialog
    and one confirmation (see [Placing orders](orders.md)). After it is sent the line says "option
    order confirmed in advance", "option order working" or "put sold: it waits in this tranche's place
    until ...": meanwhile the tranche's price coming is no call to buy shares.
    What the analyst advised and the account cannot do, or the plan is too small for, is not asked:
    "now" has a note and "see why, and the two ways compared", where the window says what one contract
    would take - a hundred shares at what price, how much money, what share of the account - beside
    what the tranche is planned at, and whether whole lots would mend it or the account cannot do it at
    all; the button in the shares column saves that and the note goes away. The overview's "needs your
    attention" lists how many steps wait for your choice and how many option orders are not placed.
    The analyses that follow write their plans to your choice; when the analyst's advice changes so
    that a choice no longer fits, the head of the plan says which step is asked again, and why.
  - **Risk and options**: one section of the plan card is about risk and options, folded under the plan
    while it is carried out in shares and open right under its size once you choose options by lot. First, what the
    holding puts at stake: its share of the account's equity, what reaching the stop would cost, and
    whether that is more than the risk budget you set. The options the account already holds on the stock
    are listed there too; puts held count towards the loss, and one about to expire is mentioned once.
    Then the analyst's choice: options and orders in the stock are tools of equal standing. When it
    writes a plan it has to set each use beside its counterpart in the stock, in the same cases -
    protection beside the stop or selling down, a put sold beside a resting limit buy, a call sold
    beside a resting limit sell, a call bought beside buying the shares - and compare what each makes,
    what each loses and how likely each case is. It is shown the level of implied volatility, what
    protection costs at several expiries, what selling an option pays, what a call in place of the
    shares costs and where it breaks even, each with what the option market's own prices put on the
    stock ending beyond the strike, the strikes listed around the price at a few expiries with their
    bid, ask and delta (so that the prices it writes into the plan can sit at strikes that exist),
    what the broker lets this account do with options, the account's maintenance margin, how many
    shares each option held delivers and what settling them in shares would take against the shares
    there are, and the broker's own rules for an option's last day (Alpaca's: from 15:30 New York time
    it reviews what expires and takes no new orders opening it, exercises a long option in the money
    by a cent if the account can settle it and sells it otherwise, and takes exercise instructions
    until 16:00). An event in the plan is something that happens in the world; checking those facts
    with the broker is never one. Puts the account holds on the stock are the
    stop's work already done: it is told not to plan a sale at the stop, or a way out because the
    protection is about to expire, and to weigh instead selling the puts and keeping the shares,
    rolling them, exercising them or letting them expire. It has to
    do the sums for you in plain words and say why it would use options or why not, and it is asked
    not to turn options down because the holding or the planned position is short of a lot - bringing
    a plan to whole lots is yours to choose, beside the plan multiplier (above); where the order in
    the stock really is the better one, it says so. Last, the uses themselves. Strikes, quantities and prices are never the model's:
    the rules work them out from the option chain as it stands, and there are only four kinds, each the
    counterpart of a step the plan already has:
    - protection for the holding (a put, a put spread, a collar) for the stop. It expires when the
      analyst chose among the expiries it was shown, or, where it chose none or that expiry is no longer
      listed, just after the next event the plan waits for. A lot a put already protects is not offered
      another; while the puts held answer for every share, the stop line is marked "Protected by
      options", the stop is not acted on when its price comes, and it is in effect again once the
      protection is gone (a put spread protects down to the strike sold, and the line is marked
      "Protected to" that strike); where they answer for a part of the holding, the stop is in effect for
      the rest and sells those shares only (see [Placing orders](orders.md)).
    - a covered call for a resting limit sell; shares already under a call back no other.
    - a cash-secured put for a limit buy still waiting for its price.
    - a call bought in place of the shares, for a tranche whose price has come and is to be bought now:
      the same number of shares, no more to lose than the call cost, and never a way to carry more.

    Each one shows the order (it can be copied; two legs are one multi-leg order), what it costs or
    pays, whether the account's option level and option buying power allow it, and a row-by-row
    comparison with the plain way. The comparison is one of two:
    - Protection that expires within ten days after an event the plan waits for is weighed by that
      event's outcomes. Each outcome is averaged over the range the analyst put the price in after
      it, every price in the range equally likely (an option's worth bends at its strike, so the
      middle of a range will not do), with and without the protection; from the outcomes'
      likelihoods come what each way averages, the worst of them, and what is gained on average for
      each dollar lost on average (reward to risk). Those likelihoods and prices are the analyst's own estimates, so what the option market's
      prices put on the same fall stands beside them, and the page says when the two are far apart:
      protection that "looks worth it" usually looks so because of exactly that disagreement.
    - Everything else (an option in place of an order, or an expiry long after the event) answers
      only "if the stock is here on the day the option expires, what does each way come to", at the
      prices of the three scenarios and at the stop, and weights nothing: a scenario looks one to three
      months ahead, and the option may expire in days.

    Every figure errs against you (a buy at the ask, a sale at the bid); under one lot (100 shares)
    nothing is offered; a spread or a collar whose sold leg pays for next to nothing is not offered; a
    use whose order would be past your ceiling for one order is marked "this account cannot do it
    now"; and a use the analyst advised that cannot be offered is listed with the reason and what one
    contract would take. That an option sold ties up the shares or the cash, and cannot be withdrawn
    like a resting order, is said with it. The card lists every use, the options the account holds and
    the option orders still working; a use can be copied as an order, and "compare with the way in
    shares, then choose" leads to the window above. With "submit option orders from the dashboard"
    switched on, the order for the way you chose is checked and sent from "now" and from its step on
    the graph (with orders confirmed in advance switched on as well, "Confirm in advance: sent after
    the open" is beside it); what is held is closed on this card, what is working is cancelled here,
    and the option orders confirmed in advance are listed here too, to be taken back at any time - see
    [Placing orders](orders.md).
  - **How the plan is watched**: when a price or a date arrives you are told - at once if you can act at
    any time, as one list shortly before your hours if you only act at set times. A triggered stop appears on the dashboard
    immediately and prompts a fresh analysis. Ordinary stop alerts respect stock mute and the plan’s
    quiet-hours setting. An attempted advance order triggers an urgent alert even when muted or in
    quiet hours, whether the order was submitted or blocked. A dated event is announced ahead of time (the
    judgment to make, and what to do for each outcome), and when it comes the system can judge it, by
    the question's indicator or by the model, send you the conclusion, and move the plan on to the steps
    written for that outcome. It judges, reminds and follows the plan as written; it never places an
    order of its own accord, and never cancels one for you. To stay away from the screen, confirm
    an order in advance for each line (the dashboard sends it when the price comes, before the open
    and after the close too for a line judged on a touch, and it can wait many days); the lines that
    can rest at the broker (a tranche's price, and a plan's sale when it has only one; the buys all
    under one confirmation) may be left there instead: a limit order that carries no stop then fills
    before the open and after the close too, an order that carries a stop, or a stop order, in the
    regular session only; see [Placing orders](orders.md). The scheduled digests carry the plans too: what
    is waiting, the key dates of the week ahead, and how far the price is from each plan's next step.
  - **Discuss with the analyst**: select any passage of the analysis to have it explained or to ask about it, or
    put your own view to the analyst: it weighs it and says whether the strategy should change, neither
    agreeing to please nor defending what it wrote. Talking changes nothing by itself: when it thinks an
    adjustment is due, you press "Analyse again in this light", your view goes on file as your own note, and the
    new advice passes the same guardrails as any other. What you tell it about your own way with the
    stock - holding it for the long run, adding near 120, selling part above 180 - it writes down at
    once as your note in the background file, whether or not it agrees, and says so under its answer:
    every analysis from then on reads it, as your aim and limits to plan within rather than a view to
    argue with. A passing question, or a plan for this once only, is not written down. The analyst has its analysis, the market as it
    stands and the background file, and no tools: what you ask for that it cannot look up and the
    assistant can, it words as a task under its answer, handed over only when you press "hand to the
    assistant"; "pin to the assistant" in the panel's head pins the discussion to the assistant at any
    time (see [The assistant](assistant.md)). A stock may have several conversations: "new conversation"
    begins one in which the analyst carries nothing of what was said before, only the analysis, the
    market, your position and the background file; the earlier ones stay, and the list beside the
    button takes you back to carry one on. The panel opens on the conversation last spoken in, and
    the bin deletes the one on screen and no other.
  - **Where each statement comes from**: under the verdict, a line or two first says what set the
    analysis off (who said what, and when). A sentence that leans on a news item, on a section of the data
    or on something found on the web ends with a small mark, and clicking it opens what it points at in
    a side drawer - the news item with its link to the original; the chart and figures for that part of
    the data (price action, options positioning, reported financials and valuation, ...) together with
    the numbers exactly as the analyst saw them at the time; or, for a fact found on the web, its source,
    its link and any excerpt. A match requires the same source name, URL and complete passage from one
    memo entry. Only spacing and quotation style can differ. Signs, decimal points, currency and percent
    symbols must match. A mismatch hides the passage but keeps the link. Without a memo or with only
    interrupted search results, displayed excerpts are unverified leads. These checks compare
    wording only and do not validate the model's interpretation of the figures.
    **Checked against the page.** When the research run opened the page, Advisor looks for the excerpt
    in its text, word for word, on your machine. Open a citation to see the result. A match reads
    "Checked against the page". Otherwise it reads "Could not be checked against the page" and says
    whether the page was not fetched, was incomplete or has different wording. An incomplete page never passes. Spacing,
    quotation style, letter case and full-width forms are ignored. Digits, signs, decimal points,
    percent signs, currencies and units must match exactly. The check fetches nothing extra and keeps
    only the result, address, time and excerpt, never the whole page. Older analyses read "Not checked". Marks with no destination are removed.
  - **Conviction** is a subjective score, not a win probability. Expand the analysis details to see
    the model score, any rule cap and the final score. The default position is the per-stock ceiling
    times the final score divided by 100. The score cannot raise that ceiling. Missing original scores
    on older analyses are not inferred.
  - **Draft review** appears under “Time by attempt” in the analysis evidence. New records show counts
    of rule conflicts and reviewer findings by category and round, fields edited, and which parts needed
    rewriting and why. Timing records do not store draft text or account details.
  - **Chart**: nine intervals from 1 minute to monthly; ranges 1D / 5D / 1M / 3M / 6M / YTD / 1Y / 5Y / All;
    candles, bars, line or area; moving averages, Bollinger bands, VWAP, volume, RSI and MACD; extended
    and overnight hours (intraday charts show trading outside the regular session - with Alpaca as the
    intraday history source, Blue Ocean's night trades too - and shade the night session, 20:00 to 4:00, which the
    key can hide), log scale, full screen; Shift-drag to measure a move; news and advisories pinned to their bars
    (an advisory is named only where the stance changed). The interval, the range, the chart type, the
    studies, what the key shows or hides and "Fit all prices" are remembered in this browser:
    the chart opens the way it was left, for whichever stock, until you change it. Each marked price is a thin line: its price is
    on the price axis, and the margin carries a word or two ("Target 30%", "Sell 40", "Cost") in tags that
    never overlap. The steps of the plan, orders resting at the broker and what the position cost are
    marked this way; a step whose order is already placed is one mark together with it (a solid line and
    a filled dot), a step not yet placed is dashed with a hollow dot. The range the options market
    expects carries no words at all: two faint dotted lines in a colour of their own and a hatched strip
    after the newest bar. The key under the chart draws every kind of mark as the chart does: point at
    one (tap it on a phone) and it says what the mark is, how it was worked out and what it is for;
    another click hides or shows that kind, and one button brings prices far from the current one into view.
  - **Your trades**: what you have bought and sold of the stock is an arrow on the bar it happened in -
    up for a buy, down for a sale, its tip at the price; several on one bar in the same direction are one
    arrow at their average. Point at the bar and the legend gives the shares and the price. The trades
    are read from the selected Alpaca, moomoo, Public.com or tastytrade brokerage account on refresh.
    Public.com and tastytrade use a [30-day order window](sources.md#brokerage-accounts). Markers include
    eligible trades placed outside the dashboard. Chart and news providers have no access to that account.
  - **Trading from the chart** (after TradingView): wherever the pointer is, a plus beside the price
    axis drafts an order at that price - a limit buy or a stop sell below the market, a breakout buy or
    a limit sell above it - into the ticket, where you finish, check and confirm it. A click on any tag
    opens a small card with the available actions. With a broker that supports repricing, change a
    resting order without cancelling it first. Drag its line or tag, or type the price into
    its card; the line goes back where it was, the server checks the new price, and nothing changes at
    the broker until you confirm in the dialog (Escape gives a drag up). The cross on a tag cancels the
    order, after asking; the list of working orders beside the chart has both as buttons.
  - **Draft order**: when the advice is to buy or sell, rules draft one order (limit from the entry zone,
    size from the position ceiling and account equity, stop at the invalidation level, target at the top
    of the base case) and say where each number came from. Its prices are marked on the chart; dragging a line or
    its tag, or typing a price into the tag's card, adjusts them, and the cross on a tag takes an exit off
    the order or puts the draft away. For a sale the ticket offers a stop only: the sale's own limit
    is where profit is taken, and with a stop under it the two leave as one order. Copy the result to
    your broker, or submit it from here once orders are switched on (see [Placing orders](orders.md)).
  - **Quarterly trends, peers and the market**: things that move slowly and never arrive as a headline. The
    rules work them out every time, in three places. All of it is evidence - handed to the analyst to read,
    with no rule changing a conclusion or a position size by it - and every figure says what it rests on:
    - **The last 6 quarters**, under Fundamentals: each quarter's revenue growth, gross margin, operating
      margin, days of inventory and days to collect, with how each compares with the same quarter a year
      earlier under it. A change that has lasted two quarters or more is listed under "Changes worth a look"
      (inventory turning more slowly, days of inventory rising again, customers paying later, growth
      slowing, a gross margin below last year's), with the quarter it began in, its figures and what it may
      mean - the harmless reading beside the harmful one. Nothing is flagged where the revenue base is
      small, a business was bought within the year, the figures are stale or the company hardly stocks
      anything, and the reason is given; lenders, IFRS filers and funds have no such block.
    - The **Peers and market** card: the agent fills in up to eight peers, a sector ETF and a theme ETF,
      with reasons and public sources. Peers are direct competitors or, where too few of those are
      listed, companies of the same theme or supply chain whose business overlaps (each is marked);
      both kinds count in the figures. The theme ETF comes from a fixed list of plain theme funds (AI,
      cloud, semiconductors, nuclear and uranium, space, and so on). A search hint you write for a stock
      steers the next search; saving a new one searches again for what the agent filled. Under three
      peers found, the ones found are kept with the reason and looked for again a few days later; funds
      and trusts are not searched. Edit a choice, keep an agent result as your own, or clear a field and search again.
      A manually saved blank stays blank. Turn off automatic search under Analysis rules. Without a sector ETF
      selection the dashboard uses a rough match by SEC industry code. The card shows how the stock has done against the median
      of its peers and against the sector and theme ETFs over 5 days, a month and three months, how many peers stand
      above their 20-day and 50-day averages (as companies counted, not a percentage), the last session's
      move beside the sector's, the theme's and the peers' (it says "most likely a matter of the group" when they moved
      the same way, and that it cannot tell when it cannot), and the market: the trend of three index ETFs,
      and equal weight over cap weight, small caps over large, high-yield bonds over Treasuries for the
      past one and three months. Under three peers is no group. Every figure is as of the stock's own
      last finished session: a peer or a sector ETF with no bar on that day (a mistyped ticker, a new
      listing, a halt, bars the source did not give) is left out and listed, never counted at an
      older close.
    - **Days it parted from the market**, under Trend and risk measures: the market's own day is taken out
      first, and what is left is measured against the stock's usual day. Each is marked with what was made
      public before it - an SEC 8-K or a material story on file is named; "nothing found" is said as such
      (which is not "no reason"); "not known" where its news was not yet collected or the filings on
      file do not reach that far. **Around results**
      beneath it sets the first session after each of its last results beside the move the option market
      prices up to the first expiry after the next: one is a day, the other every day until then, so they
      are for comparing only. The [selected calendars](sources.md) give the next results date.
      The page shows conflicting dates and identifies
      an estimate when no calendar has a date.

    With "Give the analyst the quarterly trends, peers and market" switched off under Analysis rules, all of
    this is still measured and shown, only not put in the analyst's material. Every analysis still keeps
    a brief note of it: which changes were named, who the peers were that day, how the stock stood beside
    them and its sector, whether the day's move was shared, and what was found for its last moves away
    from the market. The figures in full are kept only with the analyses that were given them.

    An event of a plan may also be decided by four readings of this kind - the price against its 50-day
    average, the month's return over the S&P 500, the sector ETF against its own 50-day average, the share
    of peers above theirs: when its time comes the indicator gives the outcome and you are told what the
    plan says to do, the order is yours to confirm then, and none can be confirmed in advance for it. The
    last two are read off the last finished session, and the outcome says which day that was. A reading
    that cannot be had - no peers named, a stock that did not trade on the market's last session, bars
    that stop days back, or an event the analysis gave three outcomes - leaves the question to you and
    is never handed to the model to guess at. Nor can news
    settle such an event: when a story is weighed against the plan, it is not among what the plan is
    said to be waiting for.

## News and alerts

- **News** lets you search titles, summaries and publishers or select a stock. Open the filters for source, importance,
  direction, date range and noise. The filter button counts active extra filters. Reset clears all filters.
  Open a story for credibility, related coverage, analysis and research.
- **Alerts**: where each alert was delivered, or why it was held back. An alert is read once it has been
  displayed. Opening the list marks the visible entries as read. Opening a stock clears its alerts.
  Read counts sync across dashboards and refresh on reconnect or return to the foreground. Check plan steps
  and broker receipts separately. Reading an alert does not resolve a task or confirm an order.
  Within 30 minutes, routine updates on the same story and stock with unchanged advice and no reported new
  facts can fold under the latest one. Expand to read the earlier records. Urgent alerts stay separate.
  Advisory alerts lead with the relevant action, order status and any scheduled check for the event to arrange.
  An ellipsis marks a shortened event. Open the advisory for the full text.
  New parallel execution alerts open the corresponding record under **Intraday → Parallel strategies**.
  Check the original orders and holdings with your broker if a receipt remains unresolved.
- **Weekends and holidays.** From midnight to midnight in New York on weekends and scheduled full NYSE
  holidays, only normal intraday entry and exit results can trigger automatic notifications.
  Urgent warnings and plan reminders stay in the list with the unread count. They do not open a card,
  show a pop-up or reach your phone, desktop or email. Scheduled digests skip these days.
  Alerts held back this way and retries due on these days are never sent automatically later.
  A fresh check on a trading day can report a continuing fault. Early closes use the regular rules.
  You can still test a channel or choose **Send again** on an existing delivery problem.
- **Delivery status.**
  The dashboard records each channel separately. A check mark means the channel accepted the request, without proving receipt or readership. Up to 20 delivery problems appear above the list, urgent first. Marking an alert read leaves its warnings in place.
  A stock's cooldown for ordinary notices applies only after at least one channel accepts a message. While delivery is in progress, another ordinary notice for the same stock waits for the result.
  If no connection was made, the service retries after successive waits of 30 seconds, 2 minutes and 8 minutes. After restart it resumes only queued work. It skips successful channels, held alerts and pre-upgrade history. The same mute, quiet hours, cooldown and urgent exceptions apply. Disabling or changing the channel stops automatic retries.
  A refusal, a timeout awaiting a response or an interrupted send requires review. Check the inbox and the current recipient before choosing **Send again** for one more attempt on that channel. A duplicate may arrive. **Dismiss warning** removes the warning without recording success. Sending again never repeats an order.
- **[Team](team.md)** starts with your desk and trading permissions, followed by roles, triggers and recent activity.
- **[Models](models.md)** opens on Connection. Other sections cover tasks and prompts, decision models, and usage and performance.

## Logs and settings

**How orders matched the plan.** Pick a New York month under Logs. Select a count for original plan and step IDs, levels and receipts. The review reports counts without ratings. It cannot change plans or send orders.

- Count each stock price trigger or immediate event action by New York month, market data mode and account. Returning an unfilled advance order’s step to waiting preserves the original trigger. A later trigger counts again. If you take an event outcome back or correct it, the triggers it caused no longer count unless an order went out or you marked the step done. Previously erased records cannot be recovered. With no account, only unscoped triggers appear and orders cannot be checked.
- Match advance receipts to the original plan and step or event outcome. Infer a manual match only for a single candidate with the same symbol and time window. Show unmatched ordinary orders separately by submission month. Intraday and parallel strategies are excluded. Trades or changes made directly at the broker may be missing.
- Look through the next three sessions with positive SPY volume. If seven calendar days do not supply three sessions, consider orders within those seven days only and never infer inaction. “No order seen” requires stock volume on all three dates. Daily data cannot identify brief halts.
- Use the account reading and plan in force at the trigger, including the multiplier, lots or share target. Each target uses the shares still held at its own trigger. Missing historical sizes stay unknown. Neither the original position nor the first draft substitutes for a trigger size.
- A matching direction, filled quantity within 10% and price no worse than the planned limit count as following the plan. If filled quantity is verified but the price is missing, the order limit can establish price compliance only. A stop is no minimum sale price. Fully filled same-direction advance orders within the window count too. Other directions, sizes or worse prices, confirmed price changes and modified attached stops or targets count as changes.
- **Check order status** reads original broker receipts, up to 12 lookups and five seconds per check. Canceled remainders add no shares. Partial fills, unfilled orders and rejected or unsent orders have separate categories. Missing evidence, unresolved receipts, ambiguous matches and splits are inconclusive. Submission alone never proves compliance. Reviewing receipts cannot update desk order status.
- For buys subtract the fill from the plan price, reversing this for sales. Multiply by each actual fill quantity and sum before fees. Compare only same-direction executions matched by broker order ID. This measures price differences on filled shares only. It cannot measure the effect of changing size. Missing history, absent prices and opposite directions contribute nothing to the comparable total.

- **Logs** shows recent activity with timestamps, the affected area and details. Choose **Errors only**
  to find failures. The navigation shows a red warning when a new error is logged. Opening the log
  clears the warning in that browser and keeps the record in the log.
- **Settings** opens on **Markets & news**. You can also choose brokerage, analysis and plans, access and orders,
  alert channels, appearance and status, or all sections. Switching sections preserves drafts.
  In Simple view, expand **News, earnings & refresh intervals** to adjust polling or the SEC contact.
  **Appearance & status → System status** lists the server version, dashboard build and database schema.
  The cards of rules (analysis, alerts, plan and key dates) work well at their defaults: in the simple
  view each is one line saying what is in force. "Appearance" is where the interface language is chosen,
  中文 or English; the foot of the navigation has the same choice (a phone shows no foot, so there it is
  on this card). The dashboard keeps the language, not the browser: every device shows the same one,
  the page loads again in the language chosen, and a page left open elsewhere offers to do the same. When the
  dashboard itself has been updated, a page that was already open says so and loads the new version when
  you tap the notice; nothing reloads by itself.
  What the model writes follows the language chosen from its next call on: the
  [README's Limits](../README.md#limits-and-license) say what stays as it was.

The scorecard covers 180 days of advice and compares each stock with the S&P 500 ETF. These are stock returns, not trading profits. A positive unrounded excess return counts as correct for a bullish call, a negative one for a bearish call. Ties (including the benchmark against itself) stay in the average but have no verdict. Neutral calls also have no verdict. Fewer than 20 directional verdicts triggers a small-sample warning. A larger count alone does not prove accuracy.

- **Latest quote.** A call enters at the second close after publication. Its return uses the recorded price and latest quote. Calls written before a suspected split are listed separately and excluded from this comparison. Fixed horizons still use a single historical series and rely on the provider’s adjustments. Each average shows its own sample size. A missing stock price rules out a return. A missing benchmark only rules out the comparison. Older calls can look better in a rising market.
- **After the same stretch of time.** Consecutive calls on one stock in the same direction form one run, even without a price recorded at publication. From the first close after the initial call, compare adjusted daily closes 5, 20 and 60 sessions later. Today's bar is excluded. A gap between endpoints is flagged without moving the endpoint. Pending runs and missing prices are reported separately. Each horizon counts runs with stock returns, distinct stocks and later runs overlapping an earlier measured run on the same stock. Sharing just the boundary close does not count as overlap. These observations may be dependent.
- **Calendar.** The history provider's session schedule accounts for early closes when available. Otherwise the page estimates closes at 4 pm New York time on dates seen in settled bars across the series. A missing date across all series or a short session can shift the window. With no dates at all, timing is unknown.
- **Stop and first target.** Compare the original stop and lowest target only when both have distinct trigger times after that version was written and before replacement or a split pause. Single-sided records are listed separately. Ties within a second and unreliable times give no ordering. Manual marks, reminders, daily extremes and current quotes do not establish a trigger. Resets can erase or replace times, so these records cannot establish first market touches or fills.
- **Event probabilities and recorded verdicts.** Count each event once per plan version, using the two or three normalized probabilities on file summing to 100%. Missing or invalid distributions are listed separately. Among valid distributions, unanswered events (including branches never reached), unclear verdicts and exclusions receive no score. Use only the current matching verdict with a known source and time inside that version. Exclusions include inherited earlier verdicts and unmet branch conditions. Repeat reviews add no observations. Counts distinguish reader, model, indicator, disclosure and two-report verdicts.
  This item only says how many answers are on record and where they came from. Some are the model's own, so there is no score here.

**[Five-session forecasts](relative-outlook.md).** Check the last forecast for each stock and starting close. Compare its probability and intervals against actual results. The report shows the original countercase, source checks, quote session and review deadline. A review reminder opens the existing manual analysis request. It cannot change a plan on its own.

**AI probability record.** This card, below the suggestion review, shows how accurate the probabilities in the AI's plans have been.

- **Storage.** When a plan is saved, each outcome's probability is stored with the time, the plan version and a fingerprint of the event definition, and cannot be changed. Plans from before the upgrade have nothing stored and are not scored.
- **Last one before the release.** Only probabilities stored before the official release count. An event that appears in several plans or for several stocks counts once, by the last probabilities stored before the release. Questions about one company's disclosures for one reporting period, or answered by one official document, are one event however they are titled, represented by the first of them in that plan. If one plan says 2031Q1 and another gives only the date the period ended, they are joined once something on file links the two.
- **Official release time.** It comes from an official document the dashboard read, such as an SEC filing, a release on the company's own site or a government agency's publication. RTPR headlines and media reports are not official documents. When a headline came before the company's 8-K, the time of the headline is used. If several plans waited for the event, the earliest release time any of them has on file counts, even one that reached no verdict. Without an official release time an event is not scored, including events settled by an indicator or by you. Neither the time of the verdict nor the date a plan expected is used instead.
- **Verdict sources.** Rule, official document and reader verdicts are counted separately. Official documents count only as read by the decision model. A standard model may be the one that wrote the probabilities, so its verdicts are not scored, and neither are media reports. Reader verdicts that followed the system's suggestion are listed separately.
- **Score.** Scores appear from 50 events. Below that only progress is shown. The Brier score puts probabilities on a 0 to 1 scale, takes 1 for the outcome that happened and 0 for the others, sums the squared errors and averages over events. It runs from 0 to 2 and lower is better. The equal-probability reference uses the same events with equal chances. A poor score is shown as well.
- **Probability bands.** Each band spans 20 percentage points and lists the number of outcomes, the average forecast (**Average**) and how often they came true (**Actual**). An event has two or three outcomes and each counts once.
- **Events not scored.** Counts are listed by reason, including no result yet, no official release time, nothing stored before the release, wording changed after the release and conflicting verdicts.
- **Export.** **Export summary JSON** contains only totals and the scoring method, with no stocks, event details or account data.

The stop card estimates the gain or loss against purchase cost for the unprotected shares available to sell now, assuming a fill at the stop price. A fully protected holding has no current stop ticket. Portfolio risk separately measures a change from current stock and option values; an unavailable mark or mismatched expiry prevents a dollar estimate.

In **Settings → Analysis & plans → Advanced analysis and sizing settings**, expand a group to see the defaults and allowed ranges. The assistant can read advanced settings by group and prepare a proposal; the value changes only after you apply the proposal. Read-only safeguards are listed separately. Writing preferences are edited on **Models → Tasks & prompts**. They do not change the validation rules or authorize orders.

New advisories record the base position cap and the factors used to calculate it. For instance, a 40% base with a 0.6 volatility factor and no manipulation discount gives 24%. Existing reports retain their recorded results. The optional news age threshold only applies to new material considered against the current plan and still respects the daily quota. Retellings are skipped; with the threshold off, a finding of no impact updates only the last check and its reason.

Where a plan has a stop, the risk budget caps the position ceiling: the position times the distance to the stop is never more than the risk budget you set for one stock. A stop far under the buy price brings the ceiling under the figure in the grade table; for shares already held above every tranche, the distance is measured from today's price. A plan with no stop uses the grade table. When an account budget is set, its remaining room also limits this plan using the assumed decline and gap. If account equity or other exposures cannot be estimated, the budget leaves no additional room. The rule applies to advisories written from now on: the ceiling of an existing advisory, a multiple or whole lots you chose, and orders already resting or confirmed in advance are left as they are. Under the plan's size the card says by how much the stop would cost more than the budget at the current size, and whether that comes from the rule's size, the shares already held or the multiple you chose. Two choices under "Position sizing" in the advanced settings are off by default: a risk budget for the whole account (once set, the ceiling of a new advisory is also held to what the stress of every other holding leaves of it, and no position is given once it is spent), and counting the gap under the stop and the slippage into the stop distance of a plan that waits for a dated event.

After adding [read-only accounts](connecting.md), choose **Read and combine** on Overview for read times, combined equity, net shares and option contracts, and combined stress. The trading account uses its latest reading, plan stops and buy commitments. If that reading has expired, the dashboard reads it again for this display alone, leaving scheduled refreshes, authorizations and order checks unchanged. Other accounts are read on request. Stress is computed separately for each account, using only positions and the assumed decline without a stop for extra accounts.
Readings expire after five minutes. Duplicate, unreadable, stale or non-USD accounts prevent a total. Paper and live accounts cannot mix, and demo accounts are excluded. Missing valuations prevent a full stress result. This display never changes sizing, risk budgets, advance confirmations or order checks.

The "Account under stress" card on the overview estimates one assumption: every holding falls to its stop on the same day (an assumed fall where there is no stop), the price gaps further down, each stop's sale slips, buy orders working at the broker and buys confirmed in advance fill on the way and fall too, and puts sold settle at that price. Each part has its own amount and share of equity, followed by the total, each stock's part, what the stocks beside one sector fund come to together, and what the buys that are only in a plan would add once filled. What could not be read - no price, options on different expiries or without a value, a settlement still unverified - is listed under "left out" and never counted as zero. The gap, the slippage and the fall assumed without a stop can be changed in the advanced settings. The card reads the account and the plans, and changes no order.

Enter a loss budget in dollars or as a percentage of equity to compare ways through an event. For example, choose USD, enter 1,000 and recalculate. Shares are sized to the lower of the stop or down case, including assumed slippage on a stop sale. A deeper gap can cost more. A position consisting entirely of options is included when its legs can be valued.

"What is left after the event", at the bottom of the plan card, estimates the first morning after the next dated event: the one the plan waits for, or else the next results an earnings calendar lists. First what you hold now (shares and the account's options on the stock), then several ways sized by the same risk budget: staying out, shares with a stop, fewer shares, shares with a protective put, a long call and a bull call spread. The cases are up, unchanged, down (by the move the option market prices for the event, or 10% where that cannot be read), down 10% and back to today's price, and the prices the analyst wrote for each outcome of the event. Each case has three figures: implied volatility falling as the event's premium goes, volatility unchanged, and volatility falling with the bid-ask spread twice as wide. The figures after the event are a Black-Scholes estimate, the figures at expiry use no model, and a contract that cannot be estimated is named. It is a comparison only: it drafts no order and changes no plan's size, and the dashboard sends no bull call spread.

**Reading a stock chart.** Hold or hover to inspect prices. Tap a bar to see news for that day. To keep the chart in view, open **Price data** and focus the slider. Use the left and right arrows or the previous and next buttons to read each bar’s open, high, low, close and volume. The table shows up to 20 rows around your selection. Reopen it to refresh the snapshot. Hide price labels to see the chart underneath. On narrow screens the action button sits below the chart. Repeated source errors appear once with the affected sources listed.

<a id="live-charts"></a>

## Troubleshooting

In **Logs**, choose **Errors only**. Note the time, affected area and first error. Opening the log
clears the warning in this browser. Check for a later successful reading to confirm recovery.

| What you see | What to check next |
| --- | --- |
| Demo prices or unexpected holdings | Check **Settings → Markets & news** and the brokerage account separately. A simulated quote says nothing about the account. A paper account simulates broker execution. Verify the account and mode in the preview before confirming anything. |
| An order has no receipt or needs approval | Do not resubmit. Check the original broker account and approval request. Follow [missing receipts](orders.md#missing-receipts-and-broker-approval) before trying another order. |
| A strategy ran but no order appeared | A [backtest](intraday.md#read-the-report) simulates results. Check the watch and [approval scope](intraday.md#choose-how-to-approve-entries). Advance approval can allow future orders under its terms. |
| A chart stopped updating | Check the selected source, feed, timestamp and session. Compare with [intraday history](#live-charts) and the main quote. A chart gap gives no evidence of a fill. |
| No analysis or unexpected usage | Check **Models → Connection** and [usage and cost](models.md#usage-and-cost). The demo calls no model unless it was started with `ADVISOR_DEMO_MODELS=1`. Verify actual charges with the provider before repeating a task. |
| The service fails after an upgrade | Stop the failed instance. Keep its data and logs private. Recover the previous version with its matching [backup](backup.md) in isolation. Verify records offline and reconcile outstanding orders with the broker before resuming. |

## Live charts

Choose [history and streaming providers](sources.md) separately. The chart labels the sources
in use. At 1, 5, 15 and 30 minutes, 1 hour and 4 hours, an incoming trade, bar or price can update the
current candle. A price-only feed leaves volume blank. For provisional updates the current candle
covers only the part received since connection. A disconnection clears this partial reading. The
selected intraday history supplies the completed candle, even if it differs from the stream. The
dashboard never adds volumes from two different feeds. Without a stream, charts use history alone.
If a completed candle is still missing, subsequent checks request the latest available bars
from that same source, up to 20 at a time. Delayed history may take several intervals to catch up.
A chart feed cannot trigger an order or update the account's mark.

### Minute reconciliation on matching Alpaca feeds

When Alpaca supplies matching streaming and historical data the dashboard can reconcile individual
minutes. If it also supplies the main price and daily series, the daily candle's price moves with
trades. Its open, high, low and volume use the daily bar that
Alpaca sends each minute after the open. Weekly candles move with the price and
add the day's growing volume; monthly candles move with the price, and their
volume catches up when the chart is read again. While a chart is drawn from the
stream, "Live from trades" shows beside the time zone under it.

These updates share the existing Alpaca market-data connection. The service
subscribes to trades plus `bars` (the broker's just-ended minute), `updatedBars`
(revisions for late trades, sent about half a minute later), and `dailyBars`
for the same symbols. If the subscription does not allow those bar channels
or reaches its symbol limit, trade updates take priority.

The service builds the current minute from trades with [Alpaca's minute-bar
rules](https://docs.alpaca.markets/us/docs/market-data-faq#how-are-bars-aggregated). Trade conditions and the reported tape control which fields change.
Odd lots count toward volume. Longer intraday candles combine the minutes
that have prices. A broker minute bar or a later revision replaces the local
value, and the chart redraws only if the fields differ.

After an interval ends there is no extra query if every minute is already
from the broker. If minutes are missing, the chart fetches the recent bars
about three seconds after the interval ends (the service reads the data API
again unless its copy is from at least two seconds after the end), then
replaces any that differ.
This covers interrupted streams, gaps on opening a chart, non-streaming
sources and night sessions. Blue Ocean's overnight trades are not on this
stream. A chart showing them also reads their bars from the data API every
minute. See [limits and verification](limits.md).

## Opportunities and decision replay

Open **Reasons** on the stock page. On weekdays between 04:00 and 20:00 New York time, a fall of at least 1% against a reading 20 seconds to five minutes earlier can open an observation. The stock must also have a possible retelling, old news, a withdrawal or a claim needing review received within 20 minutes. The timing is a reason to investigate. A recovery alert requires both the last trade and bid to regain half the drop within five minutes and a spread of at most 0.3%. After a stop came due, a re-entry notice uses the same time and spread limits and requires both readings back above the stop. These notices stay on the dashboard.

For a stop, the one-minute alternative sells if both trade and bid are still at or under the line, holds if both have recovered, and omits an ambiguous reading. For each horizon the page pairs each alternative with holding in the same episodes. It shows sample size, average difference, positive differences, worst result and average return in the worst 5%. Use these to review a threshold over time. Changing a rule is a separate decision.

Replay takes observable quotes at the trigger, 1, 5 and 30 minutes later, and in the first five minutes of the next regular session. Minute observations can arrive up to 45 seconds after each target. Where available the broker clock identifies holiday reopenings. A stale quote or offline interval leaves missing data. Estimates buy at the ask and sell at the bid with an additional five basis points per side. They compare the same episode and horizon and do not estimate market impact, liquidity after a halt, or actual fills.

The plan comparison uses the moment the original analysis's stop was confirmed. Waiting for an event uses the closest scheduled event that was already known at the trigger. Early trimming requires a separately recorded earlier quote, and protective puts require quotes for the same contract at the trigger and horizon. Missing samples are never filled with theoretical prices. The page reports relative performance, tail losses, premature exits and missed exits as hindsight comparisons. Source counts report duplicates and observed nonrecoveries, with their denominators.

`GET /api/decision-replay?symbol=NVDA&days=90&limit=20` returns the underlying observations, horizons, and matched statistics. Omit the symbol for the combined history. Statistics cover up to the latest 1,000 episodes.
