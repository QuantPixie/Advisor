20. **Options are weighed by the model, priced by rule, and sent only as the reader confirms them.**
    The analyst says whether it would use options and why (`schemas.OptionUse`: a kind of protection
    and how long it is to last, chosen among the expiries it was shown, a call sold at a target, a put
    sold at a tranche, a call bought in place of the shares); it never names a strike, a quantity or a
    price, and an expiry the chain does not list is not used. `analytics/overlays.py` works those out
    from the chain as last read, and only for four uses, each the counterpart of a step the plan already
    has: protection for a holding where the plan has a stop, a covered call where it has a limit sell, a
    cash-secured put where it has a limit buy still waiting, and a call in place of the shares where a
    tranche's price has come - for that tranche's shares and never for more. Keep these true of every
    use shown: a buy is priced at the ask and a sale at the bid; whole lots only, and a contract that is
    more than the step asks for says so; a lot a put already protects, or that stands under a call
    already sold, is not offered again; what the account's option level or option buying power does not
    allow is shown as barred with the reason, never hidden and never offered as possible - an order
    past the reader's own ceiling for one order among them (`_capped`: the desk would refuse it); a
    use the analyst advised that cannot be offered at all is said with the reason and what one
    contract would take beside what the step is planned at (`short_of`), so that advice never points
    at something the card does not show; a leg sold to
    pay for a put must pay for a real share of it (`WORTH_SELLING`) or the spread or collar is not
    offered; and what a figure at expiry cannot show (a price touched and left, shares or cash tied up)
    is said beside it.

    What the analyst is shown for weighing them (`overlays.indicative`) carries, for every use, what
    the market's own prices put on the stock ending beyond its strike (`market_odds_pct`) and for a
    call its breakeven, so that the comparison it is asked for - each use beside its counterpart in
    the stock, in the same cases, in the reader's words (`prompts.py` principle 12) - can rest on a
    likelihood somebody has paid for. A position short of a lot is no reason the model is to give
    against options, and no reason for the rules to round one up: whole lots are the reader's to ask
    for (invariant 12).

    The comparison with the plain way is at expiry, row by row. Likelihoods are used in one place only:
    protection that expires within `EVENT_REACH_DAYS` after a dated event the plan still waits for is
    weighed by that event's outcomes (`told_by`, `compared`), each averaged evenly over the range the
    analyst gave for the price after it (`schemas.Outcome`, kept by `plan._span` whole or not at all;
    never at its middle alone, because an option's worth bends where the price crosses its strike),
    because there the odds and the option share a horizon. Those odds are the analyst's own, so the
    market's odds for the same floor (`_odds`, off the contract's delta) are shown beside them and the
    page says when the two are far apart. Nothing is ever weighted by the scenarios' likelihoods: a
    scenario looks months ahead and an option may expire in days.

    What the holding risks is measured to the plan's stop against the reader's own budget
    (`settings["plan"]["risk_budget_pct"]`, `overlays.risk`), with the puts the account holds counted;
    a plan that leaves an over-budget holding as it is gets a guardrail note, since a prompt may ask
    for an answer and never guarantee one.

    A stop and a put are two ways of doing one thing, and the reader is asked for one of them, not
    both. A put the account holds, struck no lower than the stop and not yet expired, answers for a
    hundred of the shares held (`overlays.stands_in`: the contracts, the shares they answer for, and
    `left_out`, the whole shares held that none of them answers for), and the stop is in effect for
    the shares left out and for no others: a share sold from under a put leaves the reader with a
    put and nothing it protects. While the puts answer for every share held, the stop is attended
    to: `Planner.view` says so on the line (`covered`), `unattended` does not list it, and the page
    does not press for an order for it. Short of that the stop is still all that speaks for the
    shares left out: it is listed and pressed for like any other, and the order the plan gives for
    it by hand is of those shares alone (`plan.step_order`'s `spared`), which the line and the
    ticket say. Where the analyst would protect the holding and a whole lot of it has no put,
    `unattended` lists that protection (`protect`), to be looked at now - a put protects from the
    moment it is held, and is confirmed at the moment or, like any opening use, in advance; one so
    confirmed attends to the holding, and is listed no more.

    While the puts answer for every share held, what is lost under the stop is theirs to carry, so
    the stop sleeps (`Planner._asleep`): when its price comes the step stays waiting, nothing is
    reported due, and an order confirmed for it stays on file unsent. The reader is told once for
    each protection (urgently where an order was waiting on it) and the stock is analysed again
    once, as when any stop's price comes. The stop is in effect again once there are shares the
    puts do not answer for - they expired, were closed, or reach fewer shares than are held: found
    reached then, it is announced and its order sent like any stop's, for those shares (invariant
    1). Where the puts answer for a part of the holding the stop does not sleep at all: when its
    price comes it is announced at once, with the shares it is for and the shares the puts keep,
    the order confirmed for it sells the first and is used up, and the stock is analysed again
    (`Planner._price_step_due`). The stop itself stays in the plan and is drawn as before.
    An order confirmed for a stop that sleeps is out of service on its date like any other: one
    that will be by the day the puts are gone confirms nothing, and the reader is told so before
    they confirm (`prepare_standing`'s cautions).

    A put with a put sold under it - a spread - protects down to the strike sold and no further:
    at and under it the put sold takes back what the put held pays, dollar for dollar. So it stands
    in for the stop only while the price is above that strike (`overlays.stands_in`: `down_to`, the
    highest strike sold under the price at which fewer shares are answered for, and `below`, the
    shares still answered for there). A put sold leans on a put held at its own strike or above,
    whether or not the two expire together, from the highest strike sold down and one to each put
    held; the puts held below the stop bear the sales under them first; and a put sold above every
    put held is no leg of a spread - what it loses is its own, as for a put sold at a tranche
    (`overlays._spreads`). Protection is asked about at the stop's own price until the price is
    under it (`_judged_at`), and with no price to go by at the stop's as well: nothing is taken to
    be used up that was not seen to be. A stop keeps the price it was found due at with the step
    while it stands as due or done (`Planner._puts`): found due under the strike sold, the price
    coming back over it does not put the stop to sleep and wake it again; and one that sold the
    shares no put answers for goes back to waiting by the puts as they stood at that price, to be
    judged afresh at the price as it stands (`_back_to_sleep`) - should the price have fallen
    through the strike before the sale was booked, it speaks at once for the shares the spread
    was for, and is never left standing as done over them. Sleeping down to a strike, the stop
    is still a line nothing may stand ready for (`unattended`), the line says how far down it is
    protected (`lineState` in `web/js/plangraph.js`), an order confirmed for it is not said to lapse
    before the puts do - it ends at a price, which may come any day - and pushed prices are measured
    against the strike sold and not the stop (`Planner._line`), so that one print there makes
    nothing due either (invariant 16). At and under it the stop is in effect for the shares the
    spread answered for: it is announced and its order sells them - the desk asks the same of the
    price it reads itself (`Desk._stood_in`, by `plan.judged_by`), and with no price to read, asks
    as at the stop and sends nothing - and the reader is told the spread is used up and still in
    the account (`overlays.used_up`). On the evening of their last day puts held count whole and
    puts sold take nothing back: of the two mistakes, the one that sends nothing.

    A stop that has spoken is not done with while shares are held under puts. Once the shares it
    was for are sold - by the order confirmed for it, by the reader's hand, or by an order of
    theirs at the broker - or the reader has bought the puts those shares lacked, every share
    still held is the puts' to answer for: the stop was not carried out for those, so it goes
    back to waiting, asleep (`Planner._back_to_sleep`). That is read off the account as last
    read, for the plan in force and whichever plan the sale was made under - a new plan that
    keeps the stop takes it over as done (`plan.carried`), and would otherwise never watch for it
    again, nor let an order be confirmed for it - and it is looked for with every `tick` and
    every refresh of the quotes, with the stock's turn held. While unprotected shares are still
    held the stop stays as it is, and one the reader set aside stays set aside. Nothing is said
    then: the reader was told what the stop was for and what the puts keep when its price came.

    Waiting again, it has spoken all the same, and once a stop has spoken the plan buys nothing
    more: `plan.SPOKEN` is kept with the step, `Planner._waiting` goes by it as by a stop that is
    due or done (`plan.spoken`), a plan that has the stop again at its price is handed it
    (`plan.carried`, as it was handed a stop that was done), and the buy lines that still wait
    for their price say so (`stopped` in `Planner.view`, which `lineState` marks "不再买入" and
    `Act` in `web/js/plan.js` explains): no order is offered for one to confirm in advance,
    `Planner.standing_terms` refuses one, and `unattended` does not press for one - an order
    confirmed for a tranche the plan will not buy would be a promise nothing keeps. A tranche
    that had come due before waits for the reader's hand as it did, and what an awaited outcome
    would call for is theirs to confirm for that outcome, as it was. Only the reader's own word
    on the stop takes it back (`Planner.settle`). Setting a stop back gives it its watch again:
    it never makes a plan buy that would not have bought with the stop left as done.

    How far the puts reach is asked twice, and a share is sold only where both answers leave it
    out. The planner reads the account again before it first holds a stop back, and a reading that
    fails leaves the last one standing, puts and all: no order can go out without the account
    being read, so a stop that sleeps a round too long has cost nothing, while one reported due on
    a reading that failed could be sent a moment later, by a desk whose own reading went through,
    from under puts nobody had looked for. The desk then looks for them in its own reading of that
    instant before it sends (invariant 1) and sizes the sale by the puts it finds itself, whatever
    the planner saw: shares bought since the planner last read the account are sold with the rest,
    puts bought since keep their shares, and where every share is found answered for, the step goes
    back to waiting and the reader is told as for any stop held back (`Planner._price_step_due`,
    `_held_back`). What the desk may sell is `Desk._in_reach`: the shares no put answers for, less
    what sell orders working at the broker already lay claim to - were those taken to be the puts'
    own shares, a stop left resting at the broker and this sale would sell the same shares twice,
    the second time from under a put - and never more than the broker lets be sold. A call that
    was sold is taken to lie over the shares the puts answer for, as in a collar: its shares are
    out of the broker's count already, and are not taken off a second time.

    The settlement of an expiring put can span account readings and days. Preserve its shares
    until the broker reports expiry without exercise, or exercise and the corresponding stock
    delivery is visible, or the reader verifies that specific settlement. Neither crossing
    midnight nor the disappearance of the option proves a delivery. Unverified settlement
    keeps the affected shares out of a stop and makes portfolio stress unavailable. Price and
    size the live stop on available, unprotected shares; a fully protected position has no manual
    stop draft. Confirming a draft that came from a plan stop checks this again at the broker.
    Show stock-only projected stress separately from the cost P/L of that particular sale.
    Combined stock and option stress uses the change from current marks to one common expiry.

    None of this reaches an order left resting at the broker: that one is the broker's to carry
    out, for the shares it was left for, whatever puts the account holds, and the page says so
    beside it - which is why the plan offers a holder's stop and target as one order only while
    no put stands in for the stop (invariant 12). And a put is counted for its hundred shares
    whatever call is sold over the same shares, which `docs/limits.md` says, and which is the
    owner's to decide, not a refactoring.

    An option order leaves only through the desk, as invariant 1 says, and `analytics.ticket.option_order`
    takes only these: a put bought for shares that are held (alone, or with a lower put sold as a
    spread, or with a call sold above as a collar), a call sold against shares nothing else lays claim
    to, a put sold against buying power the broker says is there, a call bought for no more shares than
    one order may buy, and what is held, closed (the long put of a spread never from over its short
    one). Limit orders, for the day, in the regular session - one confirmed in advance waits for it
    (invariant 1) - and two legs as one order that fills as a whole
    (the broker's multi-leg order, which takes its level for such orders: `COMBINED`), never as two sent
    one after the other; a limit far beyond the quote is a slip and is refused;
    an option level or a quote that cannot be read means no order. Do not add a use, an order type or a
    way of confirming without going through invariant 1 in full, and never a sale with nothing behind it.
