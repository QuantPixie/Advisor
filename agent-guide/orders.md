1. **No order the reader did not confirm.** `advisor/trading.py` (`Desk`) is the only code that
   submits or cancels. An order is confirmed in one of two ways and there is no third:
   - *At the moment.* `Desk.prepare` validates the ticket (`analytics.ticket.broker_order`) against the
     broker as it answers right then and returns a confirmation; `Desk.submit` sends what was
     confirmed. `prepare_plan` / `submit_plan` do the same for the resting buy orders of one plan,
     confirmed together, sent one after another, the run ending at the first that does not go through.
   - *In advance, for one step of the current plan.* `prepare_standing` / `authorise` put a standing
     order on file (`standing_orders`); `Desk.fire` sends it when `planner.py` reports that step due.
     It is off unless `trading.standing` is on, confirmed one at a time - or, the lines of one plan,
     together, each checked and shown as one confirmed alone is (below) - sized at the moment it fires
     (a sale is a share of what is held then), checked by `broker_order` against the account as it is
     then, claimed atomically so it is sent once, held to the account id it was given for, and out of
     service the instant its step is dealt with by hand, the reader chooses the other way for its
     step (below), the keys change, or its date passes. A
     checkpoint answered by the model fires nothing unless `trading.standing_on_model` is on: a model
     can be wrong, or steered by what it reads.

     The demo (`Config.demo`, with real models too) places no order at all. `Desk(demo=True)` refuses
     in `_accepting` and `_writing`: nothing is submitted, changed, cancelled or authorized, and the
     loops (`fire`, `on_verdict`, `arm_from_mandate`, `advance_intraday`, `advance_portfolio`) return
     before they touch a record. Reading goes on. Tested in `tests/test_demo_isolation.py`.

     An order for a line that waits for a touch may be confirmed for the hours before the open and
     after the close as well (`extended_pct` in its ticket: `plan.early` says which lines have a
     moment there, and `plan.advance` proposes it for a buy with a price and for a target, never
     for a stop, which only the reader switches on). What goes out there is still what they
     confirmed, worded for those hours by rule (`ticket.standing_ticket`): a limit order marked for
     extended hours - nothing else fills there - and good till cancelled (`plan.EXTENDED_TIF`), its
     limit that many percent past the price
     read at that instant on the side that fills, counted from the confirmed limit where the market
     has turned back over it, and without the stop a buy would have carried. All of that is said
     before they confirm (`trading.early_cautions`) and again when it goes (`fire`'s `notes`).
     Whether the session is on is the broker's clock to say, and a price that cannot be read then
     means no order. It is one order sent once like any other: unfilled, it rests at the broker
     until it fills or is cancelled, whatever becomes of the plan, and the reader is told so both
     times. Whether a broker takes such an order is the broker's to say when it is sent: one that
     refuses it has placed nothing, and nothing is sent in another wording in its place.

     The night session (20:00 to 4:00 in New York, Sunday evening to Friday morning) is a third
     stretch of hours, and narrower than those two. A broker whose extended-hours limit orders
     work at night as well says so by having `night_session` (Alpaca, which has no other order for
     the night); of such a broker everything said of an extended-hours order says that it may fill
     at night too, whoever sent it (`Desk._cautions`, `trading.night_cautions`). Sending at night
     is the reader's to switch on (`trading.overnight`, off by default, and off again with another
     account): the switch says, before it is thrown, that the orders already confirmed for the
     hours around the session go at night too from then on, lists them (`Desk.night_affected`) and
     writes them to the record - that is their confirmation for the night, given once. At night a
     line is judged by the night's own readings and nothing else (`Research.refresh_night`, kept
     apart from the quotes; `plan.night_reached`): a trade made in the session under way and a
     book with both its sides that changed minutes ago, both beyond the line, read once a minute,
     never pushed; only a buy's or a target's line, never a stop's, and no buy under the stop; and
     only while the broker's own clock says a night session is on, which the calendar cannot know
     of the night before a holiday, and the broker lists the stock for the night and not halted
     there (`night_tradable`: a halted stock's order is accepted and held for a later session). The desk judges all of that over again from readings of its
     own before anything is written (`Desk._night_price`: the line, and the stop a buy may not be
     under), and asks for the switch once more at the last step before the write. Where it finds
     the order has no moment there after all - or cannot read the account that minute, or finds
     the stock held back by an order of unknown fate - the order is not sent in any wording and is
     not used up (`NotYet`: the claim is given back, the line was never marked, the reason goes to
     the record once); what the reader did to the step meanwhile stands, and an order is not put
     back in service for a step they dealt with. The switch is thrown only for the list the reader
     was shown (`Desk.night_seen`). What goes out is what goes out before the open: the same limit
     order by the same rule (`ticket.standing_ticket`), sent once.

     An order sent in the reader's absence is followed to its end (`Desk.ended`, which only reads:
     the order is looked up by the id it went out under, at once when the account's stream names
     it and every few minutes otherwise; `Planner.follow` draws the consequence). A step is
     carried out by an order that fills. One whose order ended with nothing filled - cancelled,
     expired, turned down - is set back to waiting in the plan in force (`Planner._set_back`: what
     an outcome called for at once, back to due), unless the reader has dealt with it since, and
     they are told at once. The confirmation is used up all the same: it was for one order, sent
     once, and nothing brings it back but the reader confirming again. An order that filled in
     part leaves its step as it is, and the reader hears how much; one they gave another price is
     theirs from then on. An order nobody answered is followed from the moment it is found at the
     broker (`Store.settle_standing_found`: on file as sent, where it was of unknown fate); one the
     reader says never arrived was not sent, and is on file as that.

     A share under a put the account holds - struck no lower than the plan's stop and not yet
     expired, a hundred shares to a contract, and while the price is above any put sold under it -
     is not a stop's to sell (invariant 20). The reader confirmed a sale for the day the stop has
     to act, and while a put carries the loss it does not have to. So a stop whose price comes
     while the puts answer for every share held is not
     reported due, and the order confirmed for it is not sent: it stays on file, in service, and
     goes when the stop is next found reached with shares the puts do not answer for. Where they
     answer for a part of the holding, the stop is due for the rest, and the order confirmed for
     it goes as one sale of those shares and no others (`Desk._in_reach`: no more than the broker
     lets be sold, and no more than the shares no put answers for less those that sell orders
     at the broker already lay claim to - so that with every one of those filled and this sale
     too, the shares under the puts are still there; with nothing then in reach nothing is sent,
     and the reader is told why). It is one order sent once like any other: the confirmation is
     used up by it, the reader is told at once what was left to the puts (`fire`'s `notes`), and
     the shares so left have no order on file once the puts are gone, until the reader confirms
     one again - which they can as soon as that sale is through, because the stop then waits
     again (invariant 20, `Planner._back_to_sleep`).

     The rule is held to twice, so that nothing the planner could not read, or got wrong, sells a
     share from under a put. The planner does not report a stop due that the puts stand in for in
     full (invariant 20). And the desk, at the last step before the write, looks for the puts in
     the very reading of the account it checks the order by (`Desk._stood_in`) and sizes the sale
     by what it finds there, whatever the planner saw: where they answer for every share held,
     nothing is written down and nothing sent, the claim is given back (`HeldBack`,
     `Store.release_standing`: the order is on file and in service as before), and the planner
     sets the step back to waiting.

     A confirmed flat position ends the still-armed equity sales for the holding that closed,
     across stops, targets and event outcomes. A new holding requires fresh confirmation. An unread
     account, reserved shares and put protection are not evidence of closure. Do not cancel, amend or
     infer the outcome of broker orders; reconcile outstanding submissions by their original receipt.

     A new plan does not void it for being new: the reader confirmed one order for one condition, and
     it goes on exactly while the new plan asks for the same thing on that condition
     (`analytics/plan.py`, `inherited`: the same kind of line at the same price, judged the same way,
     a target selling the same share, a buy whose tranche has not shrunk below `KEPT_SIZE` and whose
     stop to carry has not moved; or the same event, question and indicator, still awaited, with an
     outcome of the same name that calls for the same on the order's side). The rule decides, never
     the model, and `Store.add_advisory` carries it out in the transaction that saves the advisory:
     an order that goes on is filed under the new plan's step, any other is void with the reason, and
     one nobody spoke for goes with the old plan - nothing confirmed for a plan outlives it unexamined.
     When in doubt it is void: the reader can confirm again, and an order sent on a condition they
     never saw cannot be taken back.

   The orders of one plan that nothing stands ready for may be confirmed in advance together
   (`Desk.prepare_standing_together`, `authorise_together`; the doors `plan/standing/confirmation`
   and `plan/standing` in `api.py`): the reader has chosen how the plan's steps are carried out and
   wants its orders on file without a dialog for each. Being asked for together relaxes nothing.
   Each is checked by the very door it would go through alone (`prepare_standing`, or
   `prepare_option_standing` for an order in options); the reader is shown every one in full - when
   it goes, what is sent, until when it holds, what to know of it, and what the buys and the puts
   sold come to together - and one click confirms those shown and no others. One that does not pass
   is no part of what is confirmed and is listed with the reason; no two are for one step; with
   them the stock never has more than `MAX_STANDING` on file, which is said before anything is
   checked; and each is put on file as one confirmed alone is (`authorise`), which looks once more
   at the plan and at the way of its step, and answers for itself. Orders for the outcomes of an
   event are not among them: those are thought about one at a time. Sending is as it was, each
   when its own moment comes and checked against the account as it is then.

   A tranche is bought one way. A put sold at a tranche's price and a limit buy there wait for the
   same thing, and so do a call and the shares it is bought in place of: with both in place the
   reader buys two tranches where the plan has one. Which way a step is carried out is the reader's
   to choose (invariant 12, `Planner.set_ways`), and the desk takes an order for a tranche only for
   the way chosen. `Desk._one_way` holds that, asked before an order is taken to be confirmed,
   before it is put on file, and at the last step before it is sent: in shares only while no
   option order stands for the tranche; in options only as the use chosen, for a tranche that is
   named (an order that opens a cash-secured put or a call in place of shares is taken for a step
   of the plan and not otherwise), and while no order in shares is confirmed for it in advance,
   none rests for it at the broker (`plan.placed`, against the reading of that instant), and no
   other option order stands for it. Choosing a way takes out of service, in the transaction that
   saves the choice (`Store.set_plan_ways`), what was confirmed in advance for the way chosen
   against - only what is still on file: while such an order is on its way or of unknown fate the
   choice is refused, and the reader is told to see that order through first. An option order sent
   for a step is written down with the step in the very row that is flushed before the request
   leaves (`orders.step_kind`, `step_price`), and stands for it for as long as it may still do what
   the step would have done (`uses.py`): while nobody knows what became of it, through the day it
   works at the broker, and while the account holds what it opened. That is said by what was sent
   from here for that step, never guessed from a strike: a put the reader sold at their broker is
   theirs, and nothing here speaks for it. While one stands for a tranche the planner reports
   nothing due for it (`Planner._waiting`) and nothing in shares is confirmed or sent for it,
   whatever way is chosen by then or whichever plan is in force (a step is the same step by its
   kind and price); when it is over the tranche is its own again and the reader is told
   (`Planner._uses`). A missing put cannot establish expiry, assignment or closure. Match the original
   account and contract against broker activities (`Planner._expiry_receipts`). Follow late records
   through day four where supported and keep unknowns explicit. A sale needs
   no such rule: shares under a call that was sold are out of what can be sold already, and a stop
   and a put are meant to be had together (invariant 20).

   A working order's price is changed the first way and no other: `Desk.prepare_change` checks the new
   price (`analytics.ticket.price_change`) against the account and the order as the broker shows them
   then, and `Desk.submit_change` asks for exactly that change, once, and only if the order still
   stands as the reader saw it. It is a write like placing an order (the broker's `replace_order`,
   recorded in `orders` under its own id, `unknown` when nobody answers), and everything below holds
   for it. A broker that cannot change a price has no `replace_order`, and the desk says so. Being
   accepted is not being done: an order that fills first keeps its fill; the account stream says which.

   The [intraday desk](../docs/intraday.md) defaults to advance confirmation for one complete bounded
   plan (`Desk.prepare_intraday` and `authorise_intraday`). The reader approves a single
   long day limit bracket, its exact prices and quantity, cancellation of its unfilled balance
   or its own protective orders and one timed or partial-entry market sale of the confirmed
   incremental remainder. The dashboard password, both trading switches, account, current SIP
   book, clock, buying power after the reserve and unchanged core holding and resting orders
   are checked. A per-plan entry needs foreground presence, the original run, market, broker and
   a timely signed instruction. Losing presence expires unsent per-plan entries.

   Only an explicit, separate advance confirmation of a completed Alpaca rules-only replay
   can authorise repeated intraday brackets without a tab. Bind that grant to the account
   and mode, replay, execution rules and exact live limits. Never infer consent from a watch,
   import, model, backtest or funding change. `api.follow_intraday` asks `Desk.arm_from_mandate`
   to check each new eligible window against that signature. Each resulting plan goes through
   `Desk.advance_intraday` once with the same checks and receipt rules as a manually signed plan.
   Pausing revokes the grant. A different watch, account or limits require fresh consent.
   Restart expires all unsent entries and preserves recurring authority only for future windows.
   After submission continue reconciling the original bracket even when observation stops.
   Persist the claim before every write, wait for the exact terminal receipts and never infer
   fills from a position. Conflicts or uncertainty require urgent attention. Never cancel a
   core order or sell more than the remaining confirmed fills. Suspended authority prevents
   new broker writes. The reader may take over at the broker.

   A blocked watch shows only recent, validated receipts for its own original orders.
   `Desk.intraday_report` is for display only. Clear a failed reading, retain the urgent
   takeover notice and never use the difference between fills as proof of sellable shares.

   Intraday is a Beta feature. Preserve generic examples and demo-only screenshots. Keep private
   strategies, research and exports out of tracked files and release archives. Never use real
   replay identifiers, private templates or live records in tests or published artefacts.

   Local replay (`#/intraday?tab=local`) branches before the connected desk mounts. It accepts
   a data-only snapshot in browser memory. Never upload or persist its contents, mount presence
   or an order dialog, contact the assistant or a broker, or convert a simulation into a watch.
   Commit size from pre-decision evidence alone. Keep missing evidence and unresolved quantities
   visible and withhold affected results. The example and browser tests use fictional inputs.

   The optional portfolio monitor (`#/intraday?tab=portfolio`) requires dashboard login
   and a private on-host feed. Only serve validated metadata, observations and a digest-bound
   snapshot from fixed paths. No producer code, execution, watch authority, account access,
   model call or presence belongs here. Show a disconnected state for stale or missing updates.

   Parallel strategies (`#/intraday?tab=parallel`) are a separate advance-confirmation
   scope, never inferred from the monitor, a replay, a priority change or the original watch.
   Keep separate credentials for publishing signals and authorising the desk. Do not load
   producer code. `portfolio_feed.py` verifies signed data and `portfolio.py` binds it to
   the account, authorised version and daily roster. Only `Desk.prepare_portfolio` and
   `authorise_portfolio` with renewed dashboard authentication can approve a live program.
   Recheck scope, power, priority, session and original receipts at every dispatch. Reserve
   the full allocation in the durable transaction that claims the first order. One stock
   has at most one owner, including when a write is unresolved. Never transfer a holding by
   changing priority. `portfolio_rules.py` sizes slices from predispatch evidence and
   counts only original fills. `api.follow_portfolios` asks only `Desk.advance_portfolio`
   to act. One fallback sale at most, only after reconciling confirmed remaining shares
   and working orders. Pausing buys preserves the original exit. Revocation suspends all
   writes and keeps unresolved ownership. Retain the original watch and its consent rules.
   A slice's window closes by the system clock or by the monotonic deadline fixed when its attempt
   began, whichever comes first. Check both at every step, inside the claim and once more after
   it commits, with no await before the send. A claim that expired there was never sent. Record that
   and release its slice in one transaction (`Store.portfolio_unsent`). A clock set back never
   restores a spent slice. Later slices start their own clocks. The fallback keeps the first
   deadline across retries, including time spent checking the original receipt. Persist its expiry.
   For each buy or exit slice still needed when its window ended, record the miss once
   (`portfolio_rules.miss` and `expire`, `missed` in the context) and record an urgent alert
   even if the reason repeats. Its delivery follows the calendar in invariant 5.
   Commit `reported_misses` with the alert and outbox. Recover missed notices on the next check,
   including after a restart. For a terminal position recover only the alert, never the order.
   Tested in `tests/test_parallel_portfolios.py`.

   A self-built combination (`Combination`) interleaves up to eight strategies by observation
   time, reserves the full proposed limit amount and counts filled cost basis separately.
   Pool and replay order are research inputs. Never activate a combination as one watch.
   Each self-built parallel watch requires a separate, session-bound `Desk.prepare_track`
   and `authorise_track` review with renewed password, binding the replay and member,
   live limits, account, mode, revision and foreground or recurring scope. Only rules-only
   members of completed Alpaca runs qualify for recurring approval. Keep `intraday_tracks`
   separate from the original watch and signed host programs. All use the shared priority
   and buying power checks. Preserve one unfinished bracket per watch and one owner per
   symbol. Pausing one watch expires only its unsent entries. Reconcile every submitted
   bracket, including after pause and restart.

   Live limits belong to the watch (`intraday_funding`), separate from the immutable replay.
   Only the reader can set those limits on a completed run. Recheck the watch revision,
   signed quantity, daily risk and buying power at entry. A funding change retires unconfirmed
   ideas and cannot replace a signed or unresolved plan. The one-share floor applies only to
   simulations within budget. On a thin timed exit, replay requires a single sufficient bid
   within the bounded window and cannot improve the original bid. Unpriced exits still block use.

   An order in listed options is confirmed in the same two ways. At the moment: `Desk.prepare_option`
   checks it (`analytics.ticket.option_order`) against the account, the options it holds, its option
   orders still working and the contracts' quotes, all read right then, and `Desk.submit_option` checks
   it once more and sends what was confirmed. It needs `trading.options` on top of `trading.enabled`, a
   broker that has `submit_option_order` and a market source that has `option_quotes`, and the desk
   says which is missing. At the moment it is never confirmed together with other orders, it is recorded in `orders`
   under the stock it is on, so that one nobody answered holds back every further order for that stock,
   and everything below holds for it. Which option orders are taken at all is invariant 20's to say.

   In advance, an option order is confirmed for one use the plan's card offers, and only for one that
   opens (`Desk.prepare_option_standing`, then `authorise` and `fire` as for any other; closing is
   confirmed at the moment; it may be one of the orders of a plan confirmed together, above). It needs `trading.standing` as well. What is put on file is the
   contracts, how many, and the worst price it may go at, under the step the use is the counterpart
   of (`plan.OPTION_STEP`: `option:position` for protection, else `option:` and the step's id), one
   to a step. It is checked when it is confirmed as an order for now would be, with the session
   taken to be on - so a limit far beyond the quotes of that moment is refused, and one whose quotes
   cannot be read is not confirmed - and it holds for `OPTION_STANDING_DAYS` at most, never into the
   day the contract expires. It waits for no price: the planner reports it on a weekday once the
   bell is `OPENING_MINUTES` past (`Planner._option_orders`; one for a tranche of a plan whose stop
   has spoken is void instead: that plan buys nothing more), the desk asks the broker's clock
   before it claims it and leaves it waiting while the session is not on, and what is then sent is
   priced as the card prices every use, a buy at the ask and a sale at the bid, never worse than the
   limit confirmed (`ticket.option_standing_ticket`; where the quotes are worse it goes at that limit,
   and the reader is told), a day order, checked in full against the account and the quotes as they
   are then (`Desk._place_option`), sent once, and followed to its end like any other. One whose
   step has been dealt with or is no longer in the plan is void, at any hour, and the reader told.
   A new plan keeps it only while it advises that very use (`plan._inherited_option`: for
   protection with no other expiry than the contract's, for a use bound to a step while that step is
   there again at its price), so one for a use the analyst did not advise is void with the next
   plan, which the reader is told before they confirm.
   Shares under a call the account has sold are never sold from under it: `Desk._account_now` takes
   them out of what can be sold, whoever asks - the reader, or an order confirmed in advance.

   A holding's target and stop are confirmed the first way too, as the one order they are: a limit
   sale with a stop under it, which `broker_order` words as the broker's "one cancels the other"
   (`order_class: oco`; the sale's own limit is the take-profit, the stop sits under it and under the
   market, and a sale may carry nothing else). It lays claim to its shares once
   (`committed_to_sell`), is never confirmed in advance or together with other orders
   (`standing_problems`, `prepare_plan`), and a broker that has no such order says so in
   `unsupported`. Each end is then a working order like any other - another price, a cancellation -
   and cancelling one cancels both, which the page says before the reader does it.

   Only `api.py` calls the desk for the reader, and `create_app` hands `desk.fire` to the planner as a
   callback, with `desk.ended`, which reads and sends nothing. `engine.py`, `analyst.py`, `newsroom.py`, `research.py`, `notify.py`, `llm.py`,
   `dossier.py`, `planner.py`, `uses.py`, `riskbook.py`, `discussion.py`, `assistant.py`, `toolserver.py`, `connections.py` and
   `opencodex.py` must never import the desk or call `submit_order` / `submit_option_order` /
   `replace_order` / `cancel_order`; a test enforces this. The planner only ever says "this step is due". Submitting also
   requires a dashboard password and the `trading.enabled` setting, which switches itself off when the
   brokerage account changes (`Engine.rewire`); a first password on a dashboard that already has an
   account connected is accepted only with that account's secret as proof (`api.change_password`,
   `Connections.account_proof`), because whoever gets the password gets the account. Keep these true of every order, however it was confirmed:
   - the confirmation is acted on once, as one task (`Desk._once`) that every repeat joins or is
     answered from the record of, and is void if the provider or account changed;
   - the order is written to `orders` as `pending` (and flushed to disk) before the request leaves, and
     `trading.enabled` is checked again just before that;
   - the request is sent once and never retried or redirected;
   - only `SourceError.refused` (a 4xx) or `.undelivered` (no connection was made) means nothing was
     placed. Everything else - silence, any 5xx, an unreadable answer, an exception of our own - is
     `unknown`: a lookup miss proves nothing, it is only ever looked up again, and it blocks further
     orders for that stock until it is found or the reader dismisses it after one more lookup.
     Other keys change none of that: the stock stays blocked under them (`Desk._unsettled_elsewhere`),
     and the order is asked after and dismissed only in the account it was sent to - which
     `Desk.dismiss` asks the broker for at that moment - so the reader is told to connect it again;
   - every check reads the broker then and there (`Desk._account_now`: account, positions, open orders
     and clock from the broker, the quote from the market source), never `Research.holdings` or the
     cached quote, and fails closed when a read fails; what a broker has no way to take
     (`unsupported`) is refused before the reader is asked to confirm it;
   - what the reader should know but may overrule goes in `Desk._cautions`; what must not happen goes
     in `broker_order` as a refusal;
   - the reader hears about every order sent in their absence, and about every one that was meant to
     be sent and was not, at once (`planner._confirmed_in_advance`, and `_option_orders` for one in
     options, level `urgent`); about every one that ended at the broker without filling in full
     (`Planner.follow`); and about every
     one a new plan put out of service, with the reason (`Engine._alert_for_advisory`: an alert of
     its own, level `urgent`). None of these waits for the news to be worth an alert, for quiet
     hours or a cooldown, or is held back on a stock the reader has muted. Keep the local record
     immediate. Automatic delivery on days off follows invariant 5, including on Sunday nights.

   For a broker with `review_order`, show its warnings in the preview, then check the exact order
   again before dispatch. New warnings require fresh confirmation. An order confirmed in advance cannot
   dispatch with a new broker warning. Recheck provider identity, account and the trading switch after
   awaited checks and before the write. Robinhood brokerage binds one active Agentic equity account and
   its OAuth grant in `sources/robinhood_broker.py`. The desk alone can dispatch its trading tools.
   `awaiting_approval` holds the original approval ID independently of the broker order ID. Reconcile
   via `find_approval`, preserve the pending state when no conclusive receipt exists, block further
   orders for that stock and leave the plan step open. An App approval request stops a batch. It
   cannot be dismissed or resent.

   Independent equity and batch previews remember matching orders already disclosed to the
   reader. Under the account and stock lock, compare those identities just before dispatch.
   A new match means another preview. Preserve single-token replay and only exempt earlier
   legs actually accepted from that same batch.

   A corporate action or reciprocal change in a continuous holding's quantity and cost or
   price can suspend a plan (`Research.check_units`, `Store.pause_for_split`). Preserve the
   comparison across restarts and out-of-order readings. Do not treat a price move alone as
   a split. Retire unsubmitted instructions and old previews, alert urgently, and keep following
   pending broker receipts. Only a fresh manual review and new confirmation can replace them.

   On shutdown close the claim gate first (`Desk.begin_shutdown`). Use one bounded drain.
   Do not settle an unfinished event verdict as a mismatch during shutdown. On restart honour
   the original deadlines and manual decisions. Only a unique current claim in the intact
   database known to predate the pending order can establish a pre-dispatch interruption.
   Reconcile each other attempt by its original identifiers. Missing or conflicting receipts
   retain their block. Keep operator resolution limited to verifiable original-account cases.
   Persist terminal follow-up and attribute automatic step changes to the original order.
   Only a confirmed zero fill may undo that order's completion, never a reader's later mark.

   Never add a path that trades on a loop's, an alert's or a model's own initiative. A plan step, a
   checkpoint's verdict and a discussion are advice; the one thing that turns a step into an order is
   the reader's confirmation of that order, given now or in advance.
