16. **Prices move by push, the stream is never fought for, and a pushed price makes a line due only
    by staying beyond it.** Only the main quote can move a plan. A chart-only stream has no
    path into valuations or orders. `sources/chartwire.py` normalises provisional chart updates.
    Never add their volume to another feed or treat missing volume as zero. Reconcile from selected
    intraday history. Share one Finnhub connection between trades and opted-in premium news.
    When Alpaca supplies the main price, `sources/stream.py` holds the
    account's one connection to Alpaca's trade stream and folds what it hears into a batch of latest
    prices a second; `Research.tick` restates the quotes, the positions and the equity, and the pages
    get one small `tick` event (`Engine._price_stream`) instead of asking for anything. When another
    program holds the connection, or the keys or the subscription are refused, the stream says so,
    waits, and the refresh interval carries on as before: never reconnect in a loop, and never fall
    back to asking for prices more often.

    A pushed price changes what is *shown* at once. Whether a step of a plan has been reached is
    judged on two occasions, and both end in the one judgment there is (`Planner.watch`:
    `plan.reached` against the quote as it then stands, `_price_step_due`, and behind `execute` the
    desk's own checks):
    - *After every refresh of the quotes*, by the market cycle, for every price step, exactly as
      before - on the one reading of the price it has. This is all there is while nothing is pushed
      (the stream refused, held by another program or down; a stock beyond the subscription's limit;
      a market source that does not push), and all there ever is for a step on a closing basis.
      An order just confirmed in advance is its line's moment where the price already stands beyond
      it: `Engine.confirmed_in_advance` reads the quote again and judges at once, as after a refresh.
    - *From the pushed prices*, within seconds, for the lines that wait for a touch: in the regular
      session for every one of them, and before the open and after the close for those an order was
      confirmed for in advance for those hours too (`Planner._early`, `Lines.early`) and for no
      other. `Planner.pushed` compares each batch in memory with those lines, reading a plan
      from the store only when it, or an order confirmed for it, has been written to
      (`Store.plan_stamp`), and names a line only
      when the price has stayed beyond it for `plan.PUSH_HOLD_SECONDS` (`plan.crossing`): at least
      two batches that far apart, the crossing forgotten the moment a batch shows the price back on
      the near side, a price the quote did not take counting for nothing, and nothing heard outside
      those hours kept. Staying can be said only of prices that were all heard, so a crossing is
      timed within one unbroken hearing: once the stream's connection has changed state, another
      day has begun, or the bell has rung at either end of the session, what was under way is
      forgotten (`Planner._touching`) and the next price
      begins afresh, however long ago the last one was. Outside the session one trade proves little,
      and a thin stock may print once beyond a line and not again for minutes, so there a line an
      order was confirmed for in those hours is reached on one of two kinds of evidence and no other:
      `pushed` has named it, or a refresh - one reading - finds the trade and the book agreeing
      (`plan.book_reached`: the offer within the order's margin over a buy's price, the bid within it
      under a target's, the bid at or under a stop's). The stocks with such a line are read again
      every `EARLY_SECONDS` for that (`Engine._early_cycle`, `Planner.early_symbols`). A market
      source that does not push has no such hours at all (`Planner.standing_terms` refuses the
      confirmation). Where the stop stands is read off the price there all the same: once the
      price is under it the plan buys nothing more, there as anywhere. So the push never makes a line due on one
      print, and around the session no single trade has an order confirmed in advance sent unless
      the book would deal there too. A line so named is judged against the price as it stands by
      then, and the line alone: a pushed price vouches for no other. `Engine._price_stream` hands
      the batch over and has the named lines judged apart from the stream, each stock by itself, so
      that an order or an alert on its way holds back neither the prices nor another stock's stop,
      and a failure in judging costs the stream nothing.

    The hold is the push's rule and not the refresh's: a refresh still goes by the price it reads
    at that moment, as it always has, and while prices are pushed that reading is the latest pushed
    price. Whether a refresh should leave a line to the push while its crossing is being timed is
    the owner's to decide, not a refactoring.

    A stock's price steps are judged by one caller at a time (`Planner._turns`), each reading what
    the other left: a push and a refresh that find the same line never both act on it, and a stop is
    never judged in the middle of a round that is still dealing with the tranches it found. Do not
    add a second way from a price to the desk, do not let a pushed price judge anything but the line
    it stayed beyond, and do not bring the hold under two batches: `sources/stream.py` leaves out the
    trade conditions that do not set a price, and the hold is what covers the print that does (an
    odd lot sets one: around the session most of what a thin stock trades is odd lots).

    Where supported and enabled, the account has a separate stream (`order_events`).
    When an update arrives, `Engine._order_stream`
    reads the account again and the pages reload their orders. An event is only ever a reason to look:
    positions, equity and working orders are what the broker answers when asked, never what an event said.
    An advance touch stop may carry one New York event day selected at confirmation. Only the planner
    counts continuous streamed trades (`analytics/stops.py`), per confirmation, plan, effective line,
    session and connection. A recovery resets it. On that day allow 60 seconds through the line or
    3 seconds through 95% of it. Alert on the first breach and hold automatic additions while observing.
    For every advance touch stop the desk independently requires a dated trade and bid through the
    applicable line with a usable book, again after review. Missing evidence leaves it waiting.
    A broker's working orders have their own life. News, replay and estimates cannot dispatch orders.
    `replay.py` records known observations once. `analytics/replay.py` scores matched horizons only.
    Never backfill an unavailable quote from the future or tune live rules from the replay.

17. **What work says on the way is a courtesy, never an input.** An analysis takes minutes, so it says
    what it is doing while it does it (`narration.py`): work wrapped in `narrated` passes notes to its
    listener through `tell` - a task begun, a model starting on a step, a search, a page read, an
    advisor asked, and the answer's prose as it is written (`codexrun._Listener` reads Codex's events and
    `llm._Narrator` Claude Code's; `Prose` reads the words out of the JSON). `Progress` keeps what was said
    for a page opened halfway and the pages get `progress` events; other model work a page waits on (a
    quick read, a discussion, a test of a model, a dossier tidied, peers looked for, an event checklist
    drafted) runs under `Engine.following` and is pushed as `work` events under its key, read back by
    `GET /api/work/{key}`. None of it is stored, nothing reads it back, and it is gone
    when the work ends: the advisory is built from the model's final answer alone. A listener that
    fails never fails the work, a run nobody follows is started exactly as before (no
    `--include-partial-messages`), and what is being written is passed on a few times a second, not
    once per token.

18. **Keep data credentials separate from brokerage credentials.** The main price also serves
    order checks. Select daily and intraday history, chart stream, chain research and movers
    independently. News and calendars allow multiple sources. Reject missing roles without silently
    substituting another source for an explicit choice. Do not use stale replies after a change.
    Keep chart caches and IV samples separate by source and feed. A pending confirmation must be
    previewed again if the main quote changed. Preserve the broker and outstanding order receipts.
    `connections.PROVIDERS` says what each asks for and gives in each role, and the Settings page
    renders from it. The keys that read prices are never assumed to be the account's: `Research.use`
    takes the one, `Research.attach` the other, and the desk reads the account from the broker and the
    price and, if the broker has no clock, the trading session from the market source. The same credentials are the same object (`Connections.wired`), so a
    settings change that touches neither keeps both connections; another broker object is another
    account, and `Engine.rewire` switches orders off and voids what was confirmed in advance. A
    market adapter may be selected only for option research (ORATS); the stock source and the order
    desk do not use it. An adapter words its provider's answers in the shapes `sources/__init__.py` documents (statuses and
    order types included) and nothing else; what a broker cannot do it simply does not have
    (`replace_order`, `fills`, `history`, `order_events`, and for orders in options
    `submit_option_order` with `open_option_orders`; a market source that can price a contract at the
    moment has `option_quotes`; a broker that publishes how it settles options on their last day has
    `option_expiry`, copied from its documentation with the source), and says before confirmation what it would refuse (`unsupported`). An adapter written from documentation alone says so in `PROVIDERS`.
    A market source need not list options at all (no `option_chain`: the options view is empty and a
    request for contracts says the source has none in the absence of a separate research chain). One whose news has to be asked for says how often
    in `PROVIDERS` (`news_poll`, seconds; the engine polls it as `<name>_news` under an interval of
    its own), and one whose plan counts every request, or whose stories mostly repeat what is already
    collected, keeps that news off until the reader switches it on (`news_opt_in`,
    `sources.<name>_news`). A connected source that lists when companies report (`earnings_dates`:
    Finnhub, moomoo, Alpha Vantage, Twelve Data, FMP, EODHD and a signed-in Robinhood, when enabled)
    gives the next results date whichever source prices come from
    (`Connections.calendar_sources`, `Research.earnings_calendar`). Every one is asked and their
    answers are put together (`research._calendars_together`): the first one's day, unless another's
    is the one the company itself has set; a day several list is confirmed where any says so; a
    different day is shown beside it. It is a vendor's listing, said to be
    that wherever it is shown, and without one the date is estimated from the filings as before
    (`research.earnings_outlook`). **A price that is late, a closing price, or one
    exchange's alone is shown and never acted on**. Adapters must opt in explicitly with
    `execution_quotes` and, separately for a contract, `execution_options`. Both default to false.
    Without stock quote eligibility, no stock order is checked against its price (`trading._account_now`, with a caution
    on the ticket), no option order can use its quotes (`Desk.state`, `Desk._options_now`), and no
    standing instruction is accepted or fired on it (`planner.standing_terms`, `Desk.fire`).
    Do not set it true for a feed whose documentation does not promise a current,
    consolidated price on the plan the adapter is written for.

    Extra accounts (`combined_accounts.py`) are separate from all wired providers. Save credentials
    only in the private read_accounts section. Never expose them via Settings, responses or logs.
    Read balances and positions on explicit request only, without adopting them or calling a broker
    write. Calculate stress on separate lines per account. Additional holdings never inherit plan
    stops, commitments or sizing. Withhold totals for missing, stale, duplicate or incompatible
    accounts and discard replies after configuration changes. Refresh an expired trading account
    reading only for this display, pinned to the same identity. Never call Research.adopt or
    record a position observation from this path. Never feed the display into a budget,
    a model, a plan, a confirmation or the desk.
