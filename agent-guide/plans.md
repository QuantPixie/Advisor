12. **A plan is executable, sized by rule, looks several steps ahead, and is never rewritten behind
    the reader's back.** The model proposes tranches (price and share of the position), exits, and the
    events to wait for, each with two or three named outcomes (a likelihood for each and, where the
    model can say, the range the price would be in after it); a step may wait for an outcome (`after`)
    or be withdrawn by one (`until`), so the plan already says what follows each way things can go.
    `analytics/plan.py` makes that consistent (`normalise`: one stop, under every entry; weights adding
    to 100; no buying under a stance the guardrails withheld, and no outcome may bring back a buy the
    rules ruled out, while the analyst's own "wait" or "reduce" may still hang a buy on an outcome -
    sold down before a hearing, bought back if it passes quietly; a step or an event that hangs on
    nothing in the plan is dropped with a note, never
    promoted to live), says which steps are live once given outcomes have come true (`table`: an
    outcome's own stop replaces the one before it, and no tranche stays live at or under the stop in
    force), sizes them from the account (`sized`: the ceiling scaled by conviction, or the size the
    reader asked for, below), and decides when a step is due (`reached`,
    `decide`). Whoever acts on a plan reads it through `table` (`Planner.table`), never straight from
    the stored advisory. `planner.py` only watches: it marks steps, reminds, judges how a dated event
    turned out or takes the reader's word for it (`resolve`), moves the plan along to the steps written
    for that outcome (`_enact`: nothing is written, what the outcome calls for at once is marked due -
    or done, when the order confirmed in advance for that outcome has just been sent, since that order
    is the step - and an order confirmed in advance for a step it withdraws is void) and asks for a
    re-analysis; the plan itself changes only when a new advisory is written. An event without a date is never judged
    by the clock. Price steps are judged in the regular session only - but for a line an order was
    confirmed for in advance for the hours around it too, which pushed prices may bring there
    (invariants 1 and 16) - a stop is always announced at
    once (one that puts stand in for is told once, as held back: invariant 20), and everything else
    respects when the reader said they can act (`settings["plan"]`). A step on a closing basis is
    judged after the close by that session's own last price where the market source says what it
    was (a quote's `close`: with Alpaca the daily bar's, which trades after the bell do not move),
    and is not judged until the source has said it: the latest trade goes on moving through the
    evening, and that is not the close the reader confirmed an order for. A source that gives no
    `close` is judged by the price read then, and the confirmation says which of the two it is
    (`Planner.standing_terms`). A step marked done by an order
    sent in the reader's absence is set back when that order ends with nothing filled (invariant 1). Moving
    a plan along sends nothing and cancels nothing: an order still needs the reader's confirmation,
    given now or in advance for a step that is live or for an outcome of an awaited, dated event
    (invariant 1).

    Disclosure reviews (checkpoint_reviews.py) separate release time from review time and the
    security from the reporting issuer. Read eligible old plans in place, including due unknowns.
    Keep jobs and receipts in Store, bind to the event and its evidence criteria, recheck sources,
    versions, human decisions and orders across awaits and commit the receipt with any verdict.
    Attachments, call transcripts, historical closes and research snapshots give no trading
    authority. Never move a signed clock, broaden a document watch, dispatch or replay an order,
    or replace a reader's choice. An explicit research request can follow identical criteria,
    otherwise keep its reading separate from the replacement plan. A clipped call, prepared
    script or analyst session cannot establish what was absent from the main Q&A.

    Evidence gathering belongs to the service. Keep missing sources, the next attempt and
    scheduled follow-ups separate from actionable approvals. Confirming a recommendation
    rechecks the plan, evidence fingerprint, versions and grants and only updates the plan.
    Never infer a missed outcome from an expired check. Repeated price questions use the
    matching session, clock and predicate in `analytics/market_checks.py`. Where the plan leaves what
    follows from a price to the reader (`Rule.asks`), `price_asks.py` puts the question to them once.
    Such a price never answers its own question, whatever the judge or the switches say. It is asked
    about shares only of somebody who holds them, and again only in a later session. A touched price,
    or one with another condition beside it (`Rule.partial`), also has to leave the line first. That
    other condition is the reader's to look at, and the page and the push say so. The sale an answer
    calls for is a draft on the card, which the reader checks and confirms at the moment like any
    other order. In doubt its quantity is blank. `price_words.py` and `sale_words.py` look at every
    word: one they do not know is a condition or leaves the price unread, and is never passed over.
    An answer in English is read by `answer_words.py` and `sale_words.py` with doubt on the same side.
    An unread price is watched by nobody, since no report is searched for one either, so compare any
    change of them with the plans on file. `plan_facts.py` checks
    additional required facts against the active plan and original account. A holding, an unrelated
    order at the same price and an after-hours print cannot prove the required fill or regular open.
    A review relative to earnings starts on a verified release, then uses the first eligible
    session and only its named minute. Keep a fund's entry cohort bound to a holding lifetime.
    Two-quarter checks need comparable, filed single-quarter values. A court caption may identify
    one candidate, never the substance or effective date of a ruling.
    Keep `checkpoint_fast` separate from chat, deep reviews and the signed `checkpoint` path.
    The researcher's optional `checkpoint_source` can locate missing issuer transcripts.
    Only text re-read independently from an approved source may enter the evidence bundle.
    `sources/stockanalysis.py` can supplement a dated EDGAR or IR release with a public
    Quartr main call. Respect the publisher's rules and both roles' web permissions.
    Keep it separate from issuer originals, analyst sessions and the signed event reader.
    Require attributed exchanges, reader approval and a fresh version check before adoption.
    For paired product guidance, bind the complete management answer to its fiscal quarter,
    product, metric and comparison basis. A change in volume says nothing about price.
    Keep the resulting recommendation subject to approval even for an issuer transcript.
    `closing_stop.py` checks the plan stock's complete SIP closing history for an earnings
    response that mentions its closing stop. Keep this context separate from the issuer's
    evidence fingerprint, recurring close event, earlier approval and every order path.
    A timeout or missing source cannot authorize a trade. `Desk.assess_correction` can read a receipt
    and calculate a possible correction, but cannot mint a confirmation or send anything.

    `review_up` and `review_down` are research triggers. Keep them out of executable steps,
    resting and advance orders. `position_reviews.py` reads the account, reservations, options
    and original receipts and proposes a split. The reader approves a server-sized preview
    and separately confirms the order. The desk validates the same facts and price again
    and binds the pending write to that proposal once. A position change alone never proves a fill.

    A quiet stream never increases quote polling. A rule tied to an exact minute may request
    one shared sample for that minute if there is no fresh price. Use it for that question
    only. Never publish it to the tape or use it for a trade.

    A checkpoint with a recorded, valid outcome needs no second acknowledgement from the reader.
    Its resulting actions keep their own status; the verdict itself is no order receipt. A flat
    watch has no current stop or target to sell unless an order already stands for that line.
    The written plan and hypothetical branches retain their exits. A stop still guards any active
    tranches against buying below it.

    A plan's size is the rule's unless the reader asks otherwise for the plan in force, and only
    they can (`Planner.set_multiplier`, one door in `api.py`): a multiple of it, or the position
    brought to whole lots of a hundred shares, which is what an option contract stands for
    (`plan_lots`: the tranches still to come then buy exactly the shares that are short of it,
    shared out by their weights, whatever the ceiling says, and the page says when that passes it).
    One or the other, kept with the advisory and gone with it: a new plan starts at the rule's own
    size. Neither the rules nor the model ever round a position up to a lot - `sized` only says what
    the next whole lot would take (`budget["lot"]`), for the page to show before the reader asks.

    How a step is carried out is the reader's to choose, and only theirs (`Planner.set_ways`, one
    door in `api.py`): in shares, which is the plan's own order for it, or with the use of options
    that is its counterpart (`plan.WAYS`: a put sold at a tranche's price or a call in place of its
    shares, a call sold at a target, a put for the holding in place of relying on its stop). The
    choice is kept with the advisory (`plan_ways`, by step id, with the uses that were on the table
    when it was made) and sends nothing. The page asks for it where there is something to choose
    (`Planner._choices`: the analyst advised a use for the step, the card can price it and the
    account may do it, and the reader has not said), lays the two ways side by side in a window
    (`WaysWindow` in `web/js/ways.js`: the orders each comes to, what it gains, what it costs, the
    comparison at expiry, one button each), and from then on draws the step as the order it now is
    and lists it under "now" until that order is arranged. What the analyst advised and the account
    cannot do is noted with the reason and its figures (`overlays.short_of`), never asked. A plan
    that follows is written to the choice: the analyst is shown it with the step (`reader_way` in
    `plan.outline`, `prompts.py` principle 12), and the new plan inherits it by rule alone
    (`plan.ways_kept`, in `analyst.analyse`): for the same step - the same kind at the same price -
    shares chosen over a use hold while no use is advised that was not on the table then, a use
    chosen holds while the analyst still advises it, and anything else is asked again with the
    reason (`context["ways"]`, the note at the head of `PlanCard`). A plan's steps and events are
    written to be carried out in shares whatever the reader chooses: the analyst says which use it
    would make in `options` and never makes an option's own expiry or assignment an event, since
    that is no event for a reader who chose shares (principle 12, `schemas.PlanEvent.what`).

    Every step is one order, and the rules say which. Sell orders resting at a broker each lay claim
    to their shares, so a stop for everything and a target for a part cannot both rest, and neither
    could then be sent in one go. `plan.ways` therefore gives each live step a way: `rest` (it can be
    left with the broker now: a buy at its price, the table's only sale when that does not wait for
    a close, or the one pair of sales that is a single order), `watch` (it is watched for here and
    sent when its moment comes, by the reader's hand or as they confirmed in advance) or `now` (an
    outcome has called for it). Where orders confirmed in advance are switched on, the page offers
    that first for every line, one that could rest included, and folds resting at the broker under
    it (`Act` in `web/js/plan.js`): an order confirmed in advance lays claim to nothing until its
    price comes, waits as many days, and may go out around the session as well. Of what the dashboard
    rests, a limit order that carries no stop is marked for those hours too and good till cancelled
    (`plan.RESTING_TIF`); one that carries a stop, and a stop order, fill in the regular session
    only. A buy carries the stop only
    where `plan.exits_with` says it can go with it - an intraday stop and no target that sells a part;
    with one target that sells everything, both, as a bracket - and otherwise the stop is a line of its
    own. What a bracket is to a buy, `plan.exits_together` is to shares already held: when the sales
    still to come are exactly an intraday stop and one target that sells everything, with whole shares
    held and the price between the two, both lines `rest` and `step_order` gives the same order under
    either - a limit sale at the target with the stop under it, for all that is held, good till
    cancelled, naming both lines (`steps`) and saying why they may go together. A target that sells a
    part, a second target or a stop that waits for a close stays a line of its own. So do both lines
    while puts the account holds stand in for the stop (`spared`, invariant 20): the pair is for all
    that is held, and the broker would carry it out whatever puts there are, so `exits_together` gives
    none, `ways` rests neither line, and each has its own order. `plan.step_order`
    is the order a step is when sent by hand and `plan.advance` the one that is confirmed for it in
    advance (a pair is never confirmed in advance: there each line has its own); the page shows these
    and nothing of its own making, and what an outcome calls for is shown the same way (`acts`, `lines`
    in the planner's `graph`). Do not draw a step, or offer a button, that would need two orders to
    carry out; two lines that are one order are offered once. Leaving a sale with the broker does
    not carry its step out: the page marks a step done only for a buy or for an order sent to be
    filled now (`restsAsSale` in `web/js/plan.js`). A stop or a target whose order rests stays
    waiting - attended to (`plan.placed`, `Planner.unattended`), shown as resting, and still
    announced by `planner.watch` when its price comes, a stop with the re-analysis it calls for.
