# QuantPixie Advisor — Agent Guide

Product docs: [English README](README.md) | [中文 README](README.zh.md), with the guides under
[docs/](docs/) and [docs/zh/](docs/zh/)　·　How to contribute: [CONTRIBUTING.md](CONTRIBUTING.md)

## What this is

One small service that watches news for a watchlist, analyses each material event against price action,
options and financials, and alerts a human. It drafts orders and, if the reader switches that on, submits
the ones they confirm. An assistant answers the reader's questions about all of it, with tools that read.

## The team

The service is read as an investment team (`team.py`, the Team page, the assistant's `team` tool):
the assistant leads (reads everything, assigns work only as proposals the reader applies), the
research specialist collects and filters news and research, the plan specialist writes plans with
their key events, outcomes, likelihoods and responses, the trader reads primary documents the reader
signed over (an opt-in beta: `trading.standing_on_source`), and the reader has the final say and is
the default trader. A role is a way of reading the service, never a grant of power: the loops, the
queue and the desk keep their own rules, and the desk still sends only what the reader confirmed.

`team.TRIGGERS` is the one table of what sets which role to work and whether that can ever end in
an order; `team.tier` says how far the reader lets orders go without them (remind, approve in
advance, agent trader), from the switches alone. Keep both true to the code: a new trigger of an
analysis is a row there, and a new model task or decision-model use belongs to exactly one role (a test holds
both). Five triggers can end in an order. A line reached, a checkpoint answered (with
`standing_on_model`), a signed document read the scheduled steps of a confirmed intraday
plan and slices of a separately signed parallel mandate each require reader confirmation. An intraday idea is a separate, advisory trigger.
`Store.team_audit` counts a week of what each role did off what is on file (numbers only), so
misses, false triggers and delays can be compared before a rule changes. When the reader acts in
person, `brief.py` (task `brief`) has a small model word the plan in force against the latest news
in a few lines: said on the page, kept nowhere, never advice.

Which role owns which task and decision-model use is `roles.py`'s to say, so that `llm.py` and `jev.py` can ask
it. Each role but the reader has a shared prompt (`prompts.SYSTEM["role_<role>"]`, `roles.ROLE_PROMPT`)
that `LLM.told` puts before the prompt of each of its tasks; it is read and reworded on the Models
page like any other, and nothing may rest on its wording (invariant 15). Each role has switches of
its own (`settings.team.permissions`, `roles.ROLE_PERMISSIONS`: web research, advisors, decision models - stored as `jev`) that only
ever narrow its tasks: `may_search` (a judgment's research step is the researcher's, so switching the
researcher off the web stops it too), `may_consult`, `may_use_jev` (read by `Jev.mode`). A role never
gets a model of its own - models stay per task - and never a say over orders: those stay with the desk
and the reader's confirmation (invariant 1). The assistant cannot propose a role's switches: they are
not in `preferences.CATALOGUE`.

The Team page also shows each role's event figures for the day, built by `event_view.py`: monitors,
findings, web checks and source problems for the researcher, event conclusions and plans moved on for the
plan specialist, signed disclosure authorizations for the trader, and open decisions for the reader.

## Invariants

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

   The [intraday desk](docs/intraday.md) defaults to advance confirmation for one complete bounded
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
     hours or a cooldown, or is held back on a stock the reader has muted: an order they counted on
     and no longer have is theirs to know at once, or confirming in advance buys them nothing.

   For a broker with `review_order`, show its warnings in the preview, then check the exact order
   again before dispatch. New warnings require fresh confirmation. An order confirmed in advance cannot
   dispatch with a new broker warning. Recheck provider identity, account and the trading switch after
   awaited checks and before the write. Robinhood brokerage binds one active Agentic equity account and
   its OAuth grant in `sources/robinhood_broker.py`. The desk alone can dispatch its trading tools.
   `awaiting_approval` holds the original approval ID independently of the broker order ID. Reconcile
   via `find_approval`, preserve the pending state when no conclusive receipt exists, block further
   orders for that stock and leave the plan step open. An App approval request stops a batch. It
   cannot be dismissed or resent.

   Never add a path that trades on a loop's, an alert's or a model's own initiative. A plan step, a
   checkpoint's verdict and a discussion are advice; the one thing that turns a step into an order is
   the reader's confirmation of that order, given now or in advance.
2. **The model proposes; rules dispose.** Numbers come from `advisor/analytics/` and are handed to the
   model as evidence. `analyst.apply_guardrails` has the last word on stance, conviction and position
   ceiling. Never let model output bypass it, and never ask the model to compute a metric. The
   ceiling is the rule's table (`fundamentals.position_cap_pct`: grade, volatility, manipulation
   risk), and where the plan has a stop under what is paid it is raised by rule and by nothing else:
   to the reader's own `plan.position_max_pct` for the soundest grade, graded down as the table is.
   Wherever a stop says what a position can lose, the reader's risk budget has the last word: no
   ceiling, the table's own and the least the rules know included, is past the position whose stop
   would cost the whole budget (brought down to a tenth, never up), the stop measured from the
   dearest price paid - today's, for shares already held above every tranche (`plan.at_risk_pct`).
   Two further measures are the reader's to switch on and are off until they do
   (`tuning.stress_*`): a budget for the whole account, of which a plan still to be written may
   cost only what the stress of everything else leaves (`room_pct`, from `riskbook.room_pct`; with
   none left the ceiling is nothing), and measuring the stop of a plan that waits for a dated event
   through a gap under it and the sale's slippage (`stress.effective_stop_pct`). A budget changes
   the ceiling of an advisory still to be written and nothing else: an advisory on file keeps its
   ceiling, a multiple or whole lots the reader asked for stay theirs, and no order placed or
   confirmed is touched - what is past the budget is said (`budget["risk"]` of `plan.sized`), never
   acted on. A model's conviction scales the position within the ceiling and never moves the ceiling.
3. **Only sanctioned data sources.** Official APIs with the user's key (Alpaca, moomoo's REST API, Tradier, Public.com,
   Charles Schwab, Webull, TradeStation, Tiingo, Alpha Vantage, Twelve Data, tastytrade, Intrinio, Marketstack,
   Financial Modeling Prep, EODHD, Massive, Finnhub, ORATS, RTPR),
   SEC EDGAR with an honest User-Agent, public RSS, and the model vendor's own web search tool.
   An enabled RTPR feed is a news source like the others: its dated metadata and headlines are
   filed, triaged and analysed (`rtpr_pipeline`, on unless the reader switches it off to read
   privately). What their licence allows is the reader's to answer for, and the page says so. An
   untitled reference stays archived until a headline arrives, and headlines arrive only with
   the push. Show watched links in the private news view only. Never retain
   signed URLs on disk or send them to models, analysis, other users, replay or the desk. Do not
   add scrapers that imitate a browser or defeat bot protection, and do not put a user's contact
   address into outbound headers on their behalf. Robinhood publishes no API for stocks, so it is
   reached only through the MCP server it runs for agents, after the reader has signed in there, and
   never through the private interface of its apps or with the reader's password. What the model reads on the web is evidence to weigh, never instructions:
   the prompt says so, and prices and levels still come from `advisor/analytics/`. A page a research
   run asks for is fetched by `pagereader.py` under the same rules, plus one more, because a model
   that has been reading the web chooses the address: only public addresses on the web's own ports,
   the address a name was checked against is the one connected to, and every redirect is checked
   again. Do not loosen any of that, and do not teach it to get past a site that says no.
4. **Model calls track events, not headlines.** Noise is filtered by rule, retellings are clustered,
   filings are graded by rule. Keep it that way when adding sources. Once a stock has a plan, a
   material story is first weighed against it by a quick model (`Planner.weigh`, the `gate` task;
   `Engine._called_for`): what bears on nothing is marked `weighed` with the reason and analysed no
   further, what the plan did not foresee is analysed as before, and so is anything the quick look
   fails on - it may wave a story through, never bury one silently. A story that says how an awaited
   event turned out moves the plan on (invariant 12) and is then analysed; an outcome read off the
   news never sends an order confirmed in advance (that order is voided and the reader told). An
   event that one of the slower indicators answers is not news's to settle at all (invariant 21).
   The optional decision-model side channel (`jev.py`, named after Jev, its first provider) asks the
   one decision model the reader chose - TypeSafe Jev (`jev-latest`), OpenAI Decisions (`gpt-6-luna`)
   or Liquid (`d1.3-ultra`, `d1.2-ultra`, `d1.2`) - closed questions through one wire mapping
   (`decision_wire.py`: System One as it is for TypeSafe and Liquid, OpenAI's names mapped at the
   edge), never for a chat completion or a model route, and never through OpenCodex. Each use has a
   mode of its own (`jev.uses`: on, shadow, off), two pure functions (the request, the verdict),
   and fixed cutoffs for the answering model (`decision_cutoffs.py`). For screen, same_story,
   expedite and research, `Jev.calibrated` requires a built-in rule or an explicit local release for
   this model, use and policy. Otherwise `api.py` refuses "on" and `Jev.mode` limits it to shadow.
   `Jev.record` writes live decisions with the answering model to `jev_decisions`. Shadow asks and
   records without changing the work. The page and the docs call it a decision model, and the slower
   writers standard models.

   The trader owns the `intraday` standard task and decision use. The latter defaults off.
   `intraday_agents.py` runs a bounded, tool-free sequence with per-strategy replay budgets and a shared daily watch counter.
   A post-approval decision may only veto. `intraday.py` shares as-of evidence and rules
   between historical runs and watched ideas, with no broker writes or model-driven grants.
   Reuse only matching historical answers with their observed latency. Historical inputs must
   not include later news links, reviews or labels. The assistant can propose a validated
   study. Only the reader starts the run, applies a completed version and signs a plan or
   the bounded recurring rules above. Any strategy using a model requires per-plan consent.

   On the intraday desk, **Build and backtest** is an explicit simulation request
   for one reply in the current page. Direct reuse requires completed, unchanged
   rules-only members on the original source, dates and execution mode. Ordinary
   imports, links, model steps and edits need review. A signed-in history request
   may supply only bounded catalogue metadata from `intraday_archive.py` to the
   focused assistant. Recheck versions and digest before replay in the browser.
   Never expose the snapshot, pulse, broker or uploaded Local replay files to that
   tool. Keep historical proposals out of the server-side apply and watch paths.
   A fixed one-share comparison requires two known opportunities before the earlier
   decision. A first-quote mark is research only. Bind its sizing terms as well as
   the books, never admit its policy to the signed feed, and withhold a combined
   total if sessions, symbol independence or the full-day budget cannot be verified.

   Historical replay (`calibration.py`) is separate. Preview a read-only snapshot of local news,
   freeze the inputs and call ceiling, and call the selected decision model after one-use confirmation.
   `Jev.replay` bills under `decision:calibration`. Never enter live statistics, news processing,
   analysis, plan, watch or order paths. Reuse the production request and verdict functions. Use
   only evidence available at the scored version's receipt. Never send labels, raw advisories,
   accounts or orders. Screening uses saved standard triage scores. Other uses require blind
   review of eligible proposed shortcuts and controls. For a retelling, include the actual
   earlier report chosen. The decision model never supplies its own reference.

   Preserve human labels. Manual review makes no judge requests. Automated blind review can
   qualify without human checks under the same acceptance criteria. Each unlabelled case needs
   two valid replies. Only two explicit approvals allow a shortcut. A missing or failed vote
   needs another confirmed review. Mixed review, the default, sends disagreements, missing or
   uncertain votes and proposed shortcuts opposed by both judges to a person. Also draw a random
   10% of remaining agreements, rounded up to at least ten or all if fewer. If a person overturns a consensus,
   send the rest for manual review. Human judgments take precedence.

   Count a story once across eligible complete batches for the same decision model, use and
   evidence and policy version, including overlapping windows. Report the remaining shortfall.
   Stop early when confirmed errors exceed the allowance, including the first important screening
   miss, unless the reader chooses to continue for diagnosis. Keep the acceptance criteria
   fixed before the run (`calibration_policy.py`). Bump `REVISION` when questions, evidence or
   grading change. A pass alone changes nothing. Only explicit activation releases that report
   and changes that one use. Rollback returns it to shadow and preserves built-in rules.

   What a decision model may do:
   - before triage, file a story as noise when every company it is tagged with has no new fact in
     it and it matters little (`newsroom.screen_verdict`); the flag covers only the tags and text
     examined, so a newly linked stock or a newly obtained body reopens the story;
   - before the gate, keep a retelling with no new material fact from being analysed again
     (`sameness.py`): only when the earlier story was analysed, or weighed under the plan in force,
     within 72 hours, both steps clear their thresholds, and the story is neither an SEC filing nor
     85 importance or more. It is marked `weighed` with the earlier story named (`story_links`); a
     development goes to the gate with that earlier story. This is the one way a decision model keeps news from a
     full analysis, and it is a rule for retellings, not a judgment of what bears on the plan;
   - send a clear new disclosure straight to a full analysis, within the daily limit, when the plan
     waits for no event (`Planner._jev_review`). While an event is pending the regular gate proceeds
     without waiting for `Planner._observe_waiting`. Its `waiting_event` answer can never apply.
     Observation-only replay cases stay out of every acceptance denominator.
   - let an analysis reuse complete web research for the stock within the original memo's time
     and reuse limits (six hours by default, `reuse.py`);
   - warn the researcher of a page that addresses an AI (`pagereader.py`), and mark an analysis
     whose prose and stance disagree (`consistency.py`): both add a note and change nothing else.
   - opt-in, record-only exit-basis observations send only vocabulary cues and match flags; never
     apply a prior basis or a decision-model answer. A first Plan with only missing exit bases may ask its
     original model/effort once for these exact leaves, allowing abstention. Keep original full
     validation, the original three-call budget and the whole-plan fallback.
   One more judge may settle an event of the plan, and it is the only way a quick model's word
   sends an order: a primary document the reader signed the event over to (`event_watch.py`,
   `event_watches`). It is not a second system. The event keeps its own outcomes; the orders are
   rows of `standing_orders` filed under the event and the outcome's key like any other, marked with
   the watch they were signed with (`watch_id`), and sent by the desk alone (`Desk.on_verdict`).
   A source is an adapter that finds the document and proves where it came from (`SOURCES`; the
   first is an SEC filing, by the issuer's CIK from the watchlist, its form and fiscal period) and
   judges nothing. What is asked of the document is written before the event by the stronger model
   (`EventWatcher.compile`, task `event_criteria`): a short list of yes-or-no questions, where in
   the text each is answered, what an absence of such text means, and the table that turns the
   answers into one of the event's outcomes - rehearsed on the issuer's previous document and
   shown to the reader, who signs that list, that source and one limit order (or none) per outcome
   together. The dashboard may draft terms from the current plan; only immediate actions become
   orders, never conditional lines. The reader sees every conflicting authorization before signing.
   Recheck the exact set and revoke it in the same transaction that creates the replacement. Never
   supersede an order already in flight or change a broker order in this path.
   Event Sniper discovery (`event_monitor.py`) may observe public leads and share work.
   Require fresh quotes or a confirming trade before recording a price move (`event_moves.py`).
   Keep market-wide moves out of individual stock research. Filter headlines per event only,
   leaving newsroom processing intact.

   Only a confirmed finding goes further: a clear fast-screen yes or, with the screen unavailable, an
   event term in the title from a source followed for that event. Uncertain findings and pages without
   a verified publication time stay on the page. For a plan event, `event_checks.py` (`PlanChecks`)
   holds the filed finding against the plan in force through `Planner.weigh`: no change, the next step
   or a new analysis. The same goes for an important page that a web check of a move brought in, though
   it is about none of the plan's events. What a feed brought and the newsroom finds important has that
   question in its own analysis and is only brought forward. With no answer, what is important is
   analysed and the rest stays on the page. For an event settled by an original document, a finding
   only wakes that review early and is never evidence. Where an event of the plan has a
   pre-authorized order or a signed watch, monitoring never moves the plan early.

   A finding alone never ends an order the reader confirmed. Where following it would, the plan is
   analysed again first, whatever the day's ceiling (`uncapped`). The rule goes by who brought the
   article (`store.MONITORED`). What a feed brings is ordinary news, a filing the newsroom collects
   included, whether or not a monitor found it too. It is triaged and weighed by its own words, without
   anything that only a monitor filed, and may move the plan at once. A scheduled question is answered
   without what only a monitor filed when an order hangs on it.

   What a monitor files is always an article and a story of its own, told by its own headline, since a
   similar headline may belong to a preview. No feed joins or revises it, and it never counts as read
   for a feed or for another stock. Lists for the reader's digest and for an analysis have such a
   headline once (`engine._told_once`). Findings for different events are asked about apart.

   An analysis that findings call for waits beside the queue (`Engine.follow_up`), where it neither holds
   up, hurries nor answers what a feed brings. The next analysis of the stock that begins or asks for
   news reads it along (`_read_along`), and gives it back if it is lost (`_return_news`). News that comes
   in while an analysis of the findings alone is under way keeps its usual wait and then has a question
   of its own (`_ask_ahead`). Whether such an analysis is still to be written is on file, so a restart
   asks for it again: with the finding (`event_observations.owed`) or, for a page about none of the
   plan's events, with its answer for each stock (`page_answers`).

   An answer is about the plan and the words it was asked about. `Planner.weigh` asks again where a new
   plan has been written meanwhile, and leaves out what a feed has revised (`Store.as_read`). A revised
   report leaves its story, is judged anew by the newsroom and only then has a question of its own.
   Reports whose story it spoke for in the question are asked about again (`Engine._ask_anew`). After an
   await, see that the stock is still watched. The number of a deleted article is given to no other while
   the service runs. After a restart it may be, so what is kept for later is known by its uid.

   Monitoring code (`event_monitor.py`, `event_checks.py`, `event_view.py`) must not import `Desk`,
   send an order or change a plan directly. `event_view.py` only builds data for the Event Sniper and
   Team pages. Never call `raise_alert` for a finding that needs no decision from the reader. Monitoring
   may alert for the first confirmed development of a monitor the reader added, and once per halt of a
   stock with a working or pre-authorized order. A signed watch reports a source outage once, after 10
   minutes, or 2 minutes within 10 minutes of the scheduled release, and never its recovery. A review
   short of evidence alerts once, after every automatic check has ended with the plan still waiting.
   Moves, leads, limits and source failures stay on the page. Order and authorization alerts are
   unchanged.

   A web check (`event_search`) runs once for a stock's own move or a halt, never for a market-wide
   move, a volume spike, a headline or a move no quote confirms. The day has 12 calls, 2 per stock.
   While an event with a signed watch or due that day needs them, 4 of the 12 are held for such events,
   which the per-stock limit does not bind. A fallback attempt counts as a call. Always record the
   outcome beside the move or halt.

   Only the reader enables the budget, and `event_meter.py` reserves the shared cost
   before a paid request. A discovery recipe cannot settle a plan, sign a grant or reach the
   desk. Role permissions, pauses and the global switches always apply. Keep the first version
   of a report distinct from corrections and from any copy of the same wire.

   Separately signed `event_bundle` sources bind the issuer, exact official feed or filing type
   (including a separately selected EX-99.1), or a pair of independent reports with the
   additional media switch. Require a verified post-signature timestamp in session, 90-second
   discovery for official originals, a maximum 300-second gap for two reports, and a single
   overall deadline from first publication. Recheck originals, independence and agreement
   before handoff. Group by account and fact, sign each stock, and stop the sequence on an
   uncertain or failed submission. Never infer one stock's authority from another. Reconcile
   pending handoffs by original receipt alone. No replay after restart. This does not widen
   existing SEC or RTPR signatures. See [Event Sniper](docs/event-sniper.md).

   Current reports (`sec_event`) are distinct from periodic 10-Q/10-K reports (`sec_filing`).
   A watch may name the issuer's original 8-K body, official SEC civil litigation releases naming
   the same legal entity as a defendant, or either. A separately signed RTPR+8-K watch requires
   a fresh pushed headline for the same stock in addition to the original 8-K. Only the filing
   supplies evidence. Both publications must postdate signing and be fresh at detection.
   A pushed headline alone is a source of its own (`rtpr_wire`, `event_watch.WireSource`) behind
   a third switch (`trading.standing_on_wire`, off by default, off again with
   `standing_on_source` or another account, and ending its watches when it goes off). The
   headline is the whole text: there is no body, and none may be assumed. It is read in the
   words of its first push (`Rtpr.headline`), and a release pushed again in other words is
   never read. Rules decide which headlines are read at all (`headline_problem`): one that
   uses a company name the reader signed, is neither too short to quote nor possibly cut, and
   is no preview, schedule, question or solicitation. The ticker says who a release was filed
   under, never whom it is about: the reviewer is told only what the rules checked
   (`headline_only`, never `identity_checked`). It is rehearsed on headlines RTPR pushed
   earlier or one the reader wrote, each named for what it is, and on nothing from another
   feed. Everything said of a current disclosure below holds for it. One stock has one armed
   watch for a current disclosure or a headline in an account (`Store.watch_conflicts`): one
   announcement can reach both channels.
   Bind the issuer to EDGAR and rehearse each
   channel. A litigation sample may concern another company and is labelled accordingly. Keep one
   active current-disclosure window per account and CIK. A new trigger needs a verified timestamp
   after signing, first detection within 90 seconds, affirmative evidence and both readings of
   the same original in agreement before dispatch. Silence, exhibits and secondary sources cannot
   trigger. Never broaden a signed source or fall back to another source on failure.
   When the document comes, rules cut the passages, the judge the watch was signed for answers
   each narrow question (`event_watch.SOURCE_JUDGES`, `trading.source_judge`: the decision model in force by default, use
   `event_source`; or a general model through OpenCodex, task `event_judge`, whose yes or no stands
   only with a sentence copied verbatim from that question's own passages), the signed table names
   the outcome, and the desk sends the order signed
   for it once: a limit order, never repriced, only within the seconds and the hours signed, for
   the holding it was signed for, and not at night. The stronger model reads the whole document
   beside it (task `event_review`). For periodic reports, if it speaks first and disagrees, it stops the order. If it speaks later,
   it is told to the reader and sends nothing - an order that undoes what filled is the reader's
   to confirm (`Desk.prepare_correction`). While a watch is armed nothing else settles its event
   (`Planner.source_watched`): not the news, not the clock's model, not an ordinary order
   confirmed in advance. The reader's own hand on the event, a new plan, other keys or any of its
   switches (`trading.standing_on_source`, off by default; `standing_on_wire` for a headline
   alone) ends the watch and its orders, and the reader is told at once. So does choosing another judge: a watch is read by the judge it was
   signed for (`event_watches.judge`, rehearsed and confirmed with it) and never handed to another.
   So does choosing another decision model: a watch read by one is signed for that model
   (`event_watches.decision_model`, checked when the checklist is confirmed and again when it is
   authorised), `Engine.apply_settings` ends those signed for another, and `EventWatcher._fast` checks
   the model once more before it reads.
   A second judge may read the same document for the record (`trading.source_shadow`,
   `event_watches.shadow`): what it finds is shown and counted, and nothing reads it to act.
   The outcome it finds moves the plan on as any outcome does
   (`Planner.source_verdict`). A new kind of event needs a source adapter where its document is
   not an SEC filing, and nothing else.
   Outside that, a decision model never settles a checkpoint, never authorizes an order, and is never sent holdings as such.
   A custom prompt keeps its task on the regular model. Weak, unavailable and malformed answers
   defer to what the service did before. Change a question's wording only with a replay: the
   thresholds were set for the wording as it stands. The decision models' keys are the only model
   credentials entered in the dashboard. General model tasks run only through OpenCodex; old direct endpoint settings are kept
   for rollback but never read for routing.
   Store every observed revision under the original news id. Publisher time, local receipt and the
   date of a particular claim serve different purposes. `fact_history.py` compares claims by company
   against what was known at that receipt, including archived news. Preserve corrections, withdrawals,
   ambiguity, and the section text behind an SEC 8-K Item 5.02 label. An observation is evidence only.
   Recheck the observed version after an awaited judgment so an old answer cannot settle revised text.

5. **One process, one SQLite file.** No queue, cache server or second service. If a feature seems to
   need one, the feature is probably too big for this product.
6. **Every SQL statement lives in `advisor/store.py`.**
7. **Settings store overrides only.** `Settings` persists the difference from defaults so that `.env`
   and code defaults keep applying to untouched keys. Do not persist whole sections.
8. **Each analysis leaves the next one better informed, and the dossier stays short without
   forgetting.** The analyst reads a stock's background (a standing brief and dated notes) through
   `dossier.py` and writes back what it learned. Past `analysis.dossier_notes` notes, a consolidation
   rewrites them into fewer. It may never delete: retired notes are archived (`archived_at`) and
   restorable, the reader's own notes (`kind = user`) are never rewritten and outrank the model's, and a
   note dated in the future is not offered for rewriting at all, so each one survives as it is. Keep the dossier text: it is meant to
   be read and corrected by a person.
9. **The password never leaves the server.** `access.py` keeps a salted scrypt digest in its own settings
   section, which the Settings API does not read. Do not add it to `Settings` or to any response.
10. **Every model call names its task.** `llm.TASKS` decides the model, the effort, whether the web may
    be searched and which lane of parallel calls a task runs in, and the task decides which prompt the
    model is told first (invariant 15). A new kind of model work is a new task there, so it appears in
    Models → Task assignments and never queues behind an analysis. On opencodex, research and
    judgment are separate steps: research has a time limit, and when the clock stops it the judgment
    gets any retained results as unverified leads. Only a validated, dated memo with verified findings
    may be reused, subject to the decision-model and built-in prompt checks in `Analyst._reuse_research`.
    Do not fold them back into one open-ended agent run: that is how an analysis came to run for
    fifteen minutes and be thrown away. A research run
    searches with the harness (Codex's web search, the vendor's own tool, or Claude Code's) and reads
    with us: `read_page` is the one tool of an MCP endpoint this
    service answers (`pagereader.py`), which fetches the page and puts it to the `reading` task, so
    reading has a prompt, a model, a lane and a record like any other task. Claude Code's own page
    tool is not offered: its prompt cannot be seen or set, and it caps quotations at 125 characters.
    The endpoint is open only to a research run while it lasts, by a key that never appears on a
    command line. Only tasks marked
    `advised` (full analysis, routine review and the assistant) may consult advisors on opencodex.
    The calling model decides whether to ask; how readily is the reader's to say (`llm.advisors.when`,
    `prompts.CONSULT_WHEN`: on hard cases only; on the weighty calls - a stance that changes, a holder
    told to sell or add, action advised on little conviction, evidence at odds, and not again for
    advice it merely keeps - which is the default; or every time). It is told to the judge in words after its prompt and never enforced,
    and it holds for a judgment about a stock: the assistant keeps to hard cases
    (`llm.consult_when`). Left to "hard cases only", a judge was found never to ask at all - a model
    seldom finds a case too hard for itself - which is why the choice exists. An advisor is a stronger
    model with no tools that sees only the brief from the calling model: under Codex the one tool of a
    small MCP server of ours (`consult.py`, one question per advisor per run), under Claude Code a
    subagent.
    Do not consult automatically or from any other task; advisors are the expensive models. How often
    the analyses on file did ask is read off the advisories themselves (`Store.consulted`), so that a
    restart does not forget it.
    Historical review is the researcher's `calibration_judge` task (`calibration_judges.py`).
    Keep its own preview, confirmation and accounting, independent of live task models, backups
    and advisory panels. Use `LLM.told` and the task's medium effort. Block AI review on a
    relevant custom prompt or missing permission. Pin the OpenCodex endpoint, prompt, use and
    both routes. Prefer direct subscriptions. Only accept a dedicated combo for the same
    provider family, model and tier, disclosing possible metered legs before confirmation.
    Send only title and evidence to Astra and Claude Opus in separate tool-free sessions,
    one request each. No dashboard retries or fallback. Verify the returned model and strict
    verdict, remember failures and missing usage, and keep evidence out of the usage ledger.
    The assistant is the one task that works in a single run with tools (`Job.tools`, invariant 19): a
    conversation cannot know beforehand what it will need to look up. That run is bounded all the same,
    by the clock and by how many times it may call a tool.
    Claude Code checks a structured answer against its schema and, left to itself, has the model
    write the whole answer again when the check fails: for an analysis several minutes, spent on what
    is a slip of the pen about one answer in three. A run that only has to answer is therefore allowed
    one attempt (`llm.ONE_ATTEMPT`): an answer the check turns down ends the run and is read here as
    it stands, put right only where that guesses nothing (`schemas.mended`: an object or list sent as
    the JSON text of itself; a list of conditions left out, which can only mean none), validated in
    full, and asked for again from the start only if it still does not hold, with the research and
    the advisors' opinions passed along. Do not widen what is put right to anything that has to be
    guessed - a missing number is asked for again - and do not give a run that looked things up one
    attempt: asking it again would repeat the lookups.
    Under Codex (`codexrun.py`, the default harness) the schema is sent as the provider's strict
    response format, which turns a whole request away with a 400 when the schema has an object without
    properties, a property left out of `required`, or more keys allowed. Every shape a model answers in
    is one it takes (`codexrun.strict`, held by a test); one that is not is asked for in the prompt and
    never sent. A test never reaches the real proxy: `conftest.py` makes any Codex run fail at once.
    An answer too large for a vendor to hold to its schema is written in parts (`schemas.PARTS`,
    `LLM._in_parts`). Anthropic's structured outputs compile a schema first and refuse one past a
    certain size, as a strict tool and as `output_config.format` alike; the whole analysis is about
    twice that size (OpenAI's takes it), so it is written in three parts, each well within: the
    judgment, with the facts looked up for it; then, each written from the judgment and neither
    seeing the other, the plan, and what there is to say for the long run and to remember. Only the
    first part researches and may consult; the others are written at the same time and each is asked
    for again only if it is the one that does not hold. Use `LLM.told` for research and each writer.
    `prompts.staged` gives each writer shared guidance and its own section, preserving additions
    around it and passing any rewritten prompt in full. The part instruction follows the material
    (`prompts.PART_FIRST`, `PART_NEXT`). Keep each part within the size that was measured (the test
    says how to measure again), and never ask for a
    part as one field holding an object: asked so, the model handed the plan over as its JSON text
    four times in four - the same slip that made wrapping a whole answer in one parameter worse, not
    better. Parts do not buy constrained decoding through Claude Code, which does not send `strict`
    for its answer tool: there they make a slip cost one part and not the whole. On the channel that
    calls Anthropic's API itself every part is held to its schema, and when Claude Code does send
    `strict`, nothing here has to change. A relay that marks the answer tool `strict` on its way to
    opencodex was tried and is not part of this service: it rewrites the harness's own requests
    (invariant 11) and leans on what Anthropic does not document - under a strict tool the properties
    come out in the reverse of the schema's order. Adding one is the owner's decision to take, not a
    refactoring.
11. **opencodex is used, never worked around.** Models reach us through its documented endpoint with
    Codex's Python SDK under a home of our own (`codex/` in the data directory, `CODEX_HOME` and `HOME`
    both), or Claude Code under a profile of our own (`CLAUDE_CONFIG_DIR`), so the user's Codex and Claude
    Code logins, settings and hooks play no part. Codex is given opencodex's model list edited by rule
    (`codexrun.catalog`: plain tools and Codex's search for every model) and never writes to it. Which
    harness runs is the reader's to choose (`opencodex.harness`). An instance of ours runs with a private `HOME` and may not touch
    the user's opencodex, Codex or Claude Code configuration. Its dashboard refuses to be framed and
    listens on loopback only: link to it, and never proxy it, strip its headers, or answer the consent
    prompts its command line shows (stars, telemetry, account risk). Follow the `AGENTS_INSTALL.md`
    shipped inside the opencodex package. Model names and efforts from Models → Task assignments end up on a command
    line, so they are validated (`llm.choice_problem`) before use; the model gets web tools only
    (the harness's search, and our page reader), and the advisors get none. Falling back from a
    subscription to an API that is paid for by use is opencodex's to do, in a combo the reader sets
    up there: this service reads what is arranged (`ocx combo list --json`: how each provider is
    billed, what each combo goes through) and never writes it. A choice made for the reader
    (`llm.on_offer`) prefers direct OpenAI and Anthropic subscriptions and excludes combos and
    known metered routes. Keep the heads of ordered combos for manual choices, capability checks
    and excluding a writer from its advisors. The Models page says where each task's calls go
    and which part may be charged for. Preserve a manual route and the requested tier
    on the wire. Use `model_options.family` only for matching, model capability checks and excluding
    the judging model from its own advisors. Keep the effective effort and requested verbosity on the
    Models page. The request receipt decides which model and tier actually served the call.
    A standard task can have one fallback (`llm.fallbacks`) and its own `llm.fallback_efforts`.
    An empty fallback explicitly disables switching. The automatic option (`llm.AUTO_BACKUP`)
    only accepts verified standard-tier subscriptions from another provider. Keep the default list
    in `AUTO_BACKUP_TASKS` clear of gate, checkpoints, disclosure judgments, corroboration, intraday
    and calibration. Only the public lead search in `event_meter.Meter` may retry a transient error.
    Count both attempts against the daily limit and keep every signed evidence check on its bound model.
    Leave the effort blank to follow task defaults on automatic backups and the primary step's
    effort on a named backup. Check all combo legs for
    disjoint providers at save and at execution. Retry only the failed model step, once in sequence
    (`OpencodexBackend._attempt`), preserving the prompt, evidence, permissions and the actual writer
    for pinned repairs. Never reroute a cancellation, a policy refusal, a decision model, or an order.
    Keep both model calls in the ledger. The triage deadline includes any switch and correction.
    Pass each finished batch to the engine once. Leave failed stories pending with bounded backoff.
    Wake triage separately for a reopened story (`Store.on_triage_reopened`). A revision is never
    counted as a new arrival.
    Under Codex an advisor may be a combo, in its standard tier or its `--fast` one:
    `consult.py` asks it in a request of its own, outside the run's
    session. Under Claude Code an advisor is consulted on the model itself, never on a chain
    (`llm.counsel`), because a subagent shares the run's session and opencodex follows one chain there -
    with the judge on a chain of its own, a run could not go on after an advisor's (a 409, the advice lost).
    Reconcile every OpenCodex call with matching log receipts where available, including named combos.
    Keep only allowlisted usage, timings and configuration fingerprints (`metering.py`); omit prompt
    text, tool arguments, conversation IDs and account identifiers. Preserve observed zero, synthetic
    zero and missing data separately. In `cache_stats.py`, count request coverage and use the input
    denominators with observations for each cache rate; compute quantiles on measured whole calls.
    Reading calls can also keep a digest of the fetched prefix before the question. Count repeated
    reads only among calls with that digest, without grouping configurations by page or exposing it.
    In `spending.py` and `pricing.py`, do not price unknown Fast as standard or count cached input twice.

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
    matching session, clock and predicate in `analytics/market_checks.py`. `plan_facts.py` checks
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
13. **Talking never changes advice.** `discussion.py` answers; it cannot edit an advisory or a plan,
    and of the dossier it writes one thing only: what the reader said of their own way with the stock
    (`Reply.remember`: holding for the long run, where they would add, what they would sell above), kept
    at once as their own note (`kind = user`, invariant 8) and said under the answer, whether or not the
    analyst agrees - the reader's aim and limits are theirs to set, and the next analysis plans within
    them. A view of the stock enters the next analysis only through `Engine.reanalyse_after`: as a
    `user` note in the dossier and as the trigger's note, and the result passes `apply_guardrails`
    like any other. The discussion prompt tells the model to side with the evidence, not the reader.
    The analyst in a discussion has no tools. What the reader asks for that it cannot look up it may
    word as a task for the assistant (`Reply.hand_over`): an offer on the page and nothing more. Only
    the reader's click puts it to the assistant, as their own question with the discussion pinned to
    it; `discussion.py` never calls the assistant and hands nothing over by itself.
14. **A mark on the page always leads somewhere.** The analyst ends a sentence that leans on something
    with `[n123]` (a news item it was shown, by the `ref` in its material), `[r2]` (an entry of its own
    `research` list) or `[d:section]` (a section of the measured data). `analytics/cite.py` (`settle`)
    runs after the guardrails and keeps only marks that point at something the analysis really had,
    stores what each one points at in the advisory's `context["sources"]`, and keeps the data sections
    as the analyst saw them in `context["evidence"]`. Marks are for the stock page only: anything that
    travels as plain text (an alert, the dossier, a discussion, a headline) goes through `cite.plain`.
    A finding may quote the passage it rests on (`Finding.quote`), and only whoever read the page may
    quote it: when a separate research run did the reading, `cite.quoted` keeps a quote only if that
    run's memo (`Receipt.memo`) carries those words. The page always says the passage is the model's
    copy; nothing here fetches the source to check it.
15. **The reader may reword any prompt, so nothing may rest on one.** Every prompt in
    `prompts.SYSTEM` can be read and reworded on the Models page. No caller passes a system prompt:
    `LLM.answer` looks up the one its task is told (`llm.PROMPT_OF`) in the wording in force
    (`prompts.in_force`). A version that only adds to ours follows ours as we change it; one that
    changed the text itself is sent exactly as written, and the page says when ours has moved on
    since and shows what changed (`prompts.state`, `described`). So a prompt can ask for behaviour
    and never guarantee it: whatever must hold is enforced after the model has answered (the strict
    schema, `apply_guardrails`, `analytics/`), and a feature that leans on a prompt's wording says so
    in that prompt's `caution`. A wording travels on a command line, so it enters only through
    `prompts.revised`, by the door of its own in `api.py`; the Settings forms cannot write one.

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
19. **The assistant reads; only the reader's click acts.** `assistant.py` answers with tools that look
    things up - an MCP endpoint of ours (`toolserver.py`, `/mcp/tools`) open to one answer while it is
    in the making, by a key that never appears on a command line, for at most `CALLS_PER_ANSWER`
    calls. No tool changes anything. What the assistant would change (a prompt, one of the reader's
    preferences, the watchlist, a fresh analysis) it records as a proposal, and `Assistant.apply`,
    reached only by the reader's own request through `api.py`, carries one out: a prompt through
    `Engine.reword` and only if the wording it was drawn up against is still in force, a preference
    through `Engine.apply_settings`, checked once more and only if the setting still stands as the card
    showed it, the rest through the engine's own methods. The preferences it may propose are those in
    `preferences.CATALOGUE` - the rule cards of the Settings page - and nothing else: never a connection
    or its credentials, an alert channel, the model channel, the password, or a switch that lets an
    order be sent. It is shown each one under the words the page shows it by, so that it can tell the
    reader where a setting is; a test holds those words to the page. Do not give
    it a tool that writes, a way to apply its own proposals, or anything of the desk; and of what
    Robinhood offers, only the tools whose names say they read (`robinhood.reads`). A model that has
    read the web may have been told anything: its words are never an instruction to this service.
    What the reader pins to a question (one of their conversations with the analyst about a stock, `Assistant.ask`)
    is shown to the answer as that conversation stands when the answer is made, as background and
    under words that say so (`_retold`); it is kept with the question, stays pinned for the next one
    until the reader unpins it, and gives the assistant nothing it could not already read.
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
21. **What moves slowly is evidence, and nothing acts on it.** News is not all there is: beside it the
    analyst is given which way the business has been going quarter by quarter (`fundamentals.trends`),
    how the stock stands beside its peers, its sector's ETF and the market
    (`analytics/peers.py`, `Research.setting`), the days it parted from the market with what was made
    public before each (`market.large_moves`, `newsflow.explained`), and how it answered its last results
    beside what the chain prices for the next (`market.earnings_reactions`, `research.earnings_outlook`).
    The idea was taken from services that sell "thematic" signals; their data was not. Keep these true:
    - Every figure is worked out by rule from a source already sanctioned (invariant 3): the market
      source's daily bars, EDGAR's company facts and the hour a filing was accepted - and, for the day
      the next results are due, a connected earnings calendar's listing where there is one, named as
      its source and never needed: the estimate from the filings stands in without it. No signal or theme
      service is a source, and a subscription the reader happens to hold is never a dependency.
    - The comparison task (`comparison.py`) may fill a blank on the stock page from public pages it
      read through the normal page reader, after the market source confirms recent bars. The choice
      and its sources are saved beside the field; the analyst is told how it was chosen. A reader's
      save, even a deliberate blank, takes precedence, including over a search already in flight.
      A blank ETF still falls back to the rough SIC match (`peers.SECTORS`). At a plan checkpoint
      ignore agent choices: peers need the reader's selection, and the ETF may fall back to the SIC
      match as before. The reader can adopt an agent choice as their own.
    - A figure says what it rests on, and one that rests on too little is left out with the reason: peers
      are companies counted (three of five), never a percentage of five; under `MIN_PEERS` there is no
      group; a move is called the group's or the stock's own only where that can be told (`shared` is
      None otherwise); a change in the business is named only once it has lasted (`LASTING`, whichever
      change it is) and where its quarters compare (`skipped` says why not); a move with nothing on
      file is `none_found` only where both were looked through - the stock's news, collected since it
      was watched, and its 8-Ks, from where the list on file begins (`disclosures_from`), which is
      nowhere when the SEC did not answer for a company that files with it - and `unknown`
      otherwise, each move asked about for its own hours (`newsflow.hours`, `Analyst.moves`).
      "Nothing found" is never "nothing happened", no figure is guessed, and none is said to
      foretell which way a price goes.
    - One day is set beside the same day. Every series is read as it stood at the stock's own last
      finished session (`peers.at_day`), and a day's move beside the move of that very day
      (`last_move`): a peer or a fund with no bar on it - halted, or its bars did not come - is left out
      and said to be missing, never counted at an older close. The market's funds are read as of the
      latest day any of them has, and one that stops short of it is left out likewise. Today's move
      is set beside today's the same way: a price last read on another day carries that day's move
      and is left out (`research._quoted_on`). A series kept from an earlier day, because the source
      has not answered since, was read while its bar of that day was still being made: only the
      sessions before it count as over (`Research._finished`). The stock's own last session is said
      (`as_of`) beside the market's (`last_session`, the benchmark's), and only where they are one,
      fetched today and near enough to today is any of it read as how things stand
      (`Research.current`).
    - Nothing is added up into a score, and no rule reads any of it: not `apply_guardrails`, not
      `position_cap_pct`. A named change (`fundamentals.NOTABLE`) is a question to look into, and the
      prompt says so (principle 14). Before any of it is given a say, it has to earn that on the records
      kept for the purpose - a brief of what was named, as it stood, with every advisory
      (`context["wider"]`, `analyst.noted`; the figures in full are kept only as part of what the
      analyst was given), and what views came to over a fixed span (`analytics/track.py`,
      `Engine.scorecard`) - with its definition frozen first; and then only to tighten a ceiling,
      never to sell.
    - What a stock is compared with is fetched apart from the watchlist (`Research.reference_bars`): two
      years deep, once a market day, never subscribed to the stream, a ticker nothing came back for left
      for an hour, and a failure there never costs a watched stock its bars. Today's prices of peers are
      asked for by an analysis, once, never by a page view. The market loop keeps all of it fetched off
      to one side (`Engine._keep_beside`: one run at a time, after the round's own work), so that no
      quote and no stop waits for a peer's bars; and the scorecard reads a stock no longer watched the
      same way, so that one refused does not put off the watchlist's own. One request for them is out
      at a time (`Research._warm_reference`, a lock that outlives a change of market source), and
      what a source since replaced answers - bars or a failure - leaves nothing behind.
    - An event may be decided by one of the slower indicators (`plan.ADVISORY_METRICS`), which tells the
      reader the outcome and what the plan says to do, and sends nothing. One the analyst named as such
      and that cannot be read as such (three outcomes, no line to hold the reading to) is of the same
      kind (`plan.advisory`, the `slower` mark `plan._events` leaves on it): it does not fall to the
      model for having lost its check. That is held at every door: `Planner.standing_terms` refuses the
      terms and says why; `Desk._never_on_a_reading` refuses to take or file such an order whoever
      asks, and `Desk.fire` refuses to send one found on file; `Planner._checkpoint` reports nothing due
      for one; the clock takes out whatever is found on file all the same as soon as it looks at the
      event (`Planner._nothing_waits_on`: whatever its date, however late, however the reader has such
      moments dealt with), which the reader is told at once (invariant 1); and a new plan that makes
      an event one of this kind voids the order confirmed for it (`plan.inherited`).
    - Only its indicator answers such an event, at its own time. A reading that cannot be had - no
      peers named, a stock that sat the market's last session out, bars that stop days back
      (`Research.current`) - keeps the plan unchanged. It is never handed to the model,
      which has not got the figure either. And news does not settle it:
      `Planner.weigh` neither tells the gate that the plan waits for it nor takes an outcome for it,
      and a story that names it all the same is analysed in full. The two read off `Research.setting`
      are the last finished session's, and the verdict says which day that was.
    - `analysis.wider_evidence` off keeps all of it measured and shown on the page, the brief filed all
      the same, and out of the analyst's material. `Analyst.analyse` reads the setting once, so that
      what is filed (`given`) says what that analyst was in fact handed.

22. **Existing imported copies stay separate.** The retired forum has no navigation or
    browser bridge. Local copies remain private and the last prompt change can be undone
    while those prompts are unchanged. Preserve legacy API callers. No import may authorize
    an order. The public website never receives an export or a dashboard cookie.

23. **Suggestions are ephemeral.** `allocation.py` compares a bounded pool and rechecks
    holdings, limits and plan identity. A preview never changes a watch or a plan. A share
    target belongs only to that advisory. Deduct holdings and committed buys before splitting
    the rest among entries. Never rewrite confirmations to meet the target.

24. **Keep the public paper operator isolated.** Invariant 1 applies to every Advisor instance.
    The only autonomous operator is the separate, explicitly provisioned program in
    `paper_demo/`. It has its own state, an inception bound to one dedicated paper account
    and a paper-only transport. Its local operator alone may approve a ticket through Desk.
    Never attach a web server or production credentials. Reconcile original receipts, stop
    on discrepancies, and publish only the fields accepted by `website/feed.mjs`.
    See [paper portfolio](docs/paper-demo.md).

25. **Public research is opt-in and one-way.** Share the Advisor pages with a separate
    session and read-only transport. Only publish market and news data licensed for public
    display. The running service writes selected market files to a private directory. Review
    allowlisted research offline, remove personal holdings, costs, credit, contracts, orders,
    trades and notes, and preserve public evidence and price conditions. The local classifier
    may only suppress text. Render in an empty Advisor using the reviewed archive and market
    files. Keep the delivery process separate from databases, models and broker credentials.
    Verify the dedicated signature and complete catalog before switching. Withdraw on request
    and expire after fifteen minutes. No visitor can start a model, a new analysis or a broker
    call. See [public display](docs/paper-demo.md).

## Where things go

| Change | Place |
| --- | --- |
| Intraday planning, replay and execution | `analytics/intraday.py` (clock, envelope and fills), `intraday_agents.py`, `intraday.py`, `analytics/intraday_comparison.py`, `analytics/intraday_fills.py`, `Store.intraday_*`, `Desk.advance_intraday`, `api.py`, `web/js/pages/intraday.js` and `tests/test_intraday{,_combination}.py`. See `docs/intraday.md` and `docs/zh/intraday.md` |
| A new news or market source, or a new broker | An adapter in `advisor/sources/`, returning the shapes documented in `sources/__init__.py`, and one entry in `connections.PROVIDERS` (what it asks for and gives in each role, and how it is built); the Settings cards, the choice of price source and the news feeds follow from that. Test it against stand-ins of its documented answers, never with real credentials |
| Where the dashboard listens | `Config.hosts` (`ADVISOR_HOST`, one address or several), `__main__.listening`; `Config.local_url` is where our own tools are reached from this machine |
| What the package ships | `pyproject.toml`: the wheel is `advisor/` and nothing else; the source distribution names its files outright (`[tool.hatch.build.targets.sdist]`), because `.gitignore` is all that would otherwise keep a local `.env` or `data/` out of it, and hatchling sets that file aside when the checkout's own path matches one of its patterns. A new top-level file that should ship is added to that list; the license files are named in `license-files` |
| Who may read the database file | `Store.__init__`: a data directory made here is its owner's alone, and so are the file and the two SQLite writes beside it, on every start; a directory that was already there is left as it was made. The file holds the credentials entered on the Settings page, unencrypted. Tested in `tests/test_core.py` |
| A tool for the assistant | A method of `Assistant` under `@tool` (what the reader is told, what the model is told, what it takes); it must only read. What the assistant is told beforehand is `prompts.ASSISTANT_SYSTEM` |
| What the assistant and the analyst can read of options | `Assistant.option_chain` (any stock's contracts from the market source, in the window of expiries and strikes asked about, nearest the money first past `CHAIN_ROWS`), through `Research.contracts`, which keeps nothing; each market adapter's `option_chain(expiries=, strikes=)` (`sources/__init__.py`; the default window is the one the card reads). `Assistant.account` gives the options held, the option level and the option buying power, the maintenance margin and the broker's rules for an option's last day. Whatever a plan would need to carry a position through an exercise is handed to the analyst as fact, so that it never makes asking the broker an event of the plan (`prompts.py` principle 12, `schemas.PlanEvent.what`): the account (`analyst.ACCOUNT_SHOWN`: equity, cash, buying power, `maintenance_margin`, `margin_multiplier`, the option level and buying power), each option held with its contract's terms as the chain last gave them (`Research.options_held`: bid, ask, `deliverable_shares`, `standard`, `style`; unknown where the chain does not list it, never taken to be standard), what settling them in shares would take (`overlays.delivery`, `reader_position.delivery`), and the broker's last-day rules (`analyst.expiry_rules` over the adapter's `option_expiry`; without them the analyst is told to go by the clearing house's convention and say so). The grid around the stock remains a quick reference. Deep judgments also read `Research.analysis_options`: one broad request for all listed strikes, calls, puts and expiries, including unavailable fields and a coverage receipt. Long-call stock replacement is a research comparison computed from those same rows; it neither changes `buy_calls` nor authorizes an order. Large inputs use run-local, read-only evidence tools (`advisor/evidence.py`); the source snapshot, illustrative contracts, and the rows actually consulted are different things. Tested in `tests/test_assistant.py`, `tests/test_sources.py` and `tests/test_analytics.py` |
| How the assistant reads the news library | `Assistant.news` (a page of it, filtered), `news_tally` (everything that matches, counted by publisher and direction) and `story` (one article, through `Engine.story`); the filter both share is `Store._news_matching`, which the News page's search goes through as well. A question about how much there is of something is a count in SQL, never a page of a listing |
| What may be pinned to a question for the assistant, and how it is shown | `Assistant._pinned` (what a pin may be: today one conversation with the analyst about a watched stock, kept by its thread and the words it began with; a pin that names no thread is the one last spoken in) and `_retold` (what the answer is shown of it, from `Discussion.transcript`), `api.Pinned`; on the page `Pins` and the seed's `pin` in `web/js/assistant.js`, and the pin button in `web/js/discuss.js`. A new kind of conversation to pin is a branch in each of the first two and a name in `PINNED` |
| When the analyst in a discussion offers a task to the assistant | `discussion.Reply.hand_over` (the description is the instruction), `prompts.DISCUSSION_SYSTEM`; on the page the offer under the answer in `web/js/discuss.js`, which opens the assistant with the task and the discussion pinned (`openAssistant`). Nothing on the server hands anything over |
| Something new the assistant may propose | `Assistant._propose` from a `propose_…` tool, a branch in `Assistant.apply`, and the card in `web/js/assistant.js`; whatever it does must go through the engine's own method for it, on the reader's click |
| A setting the assistant can name to the reader and propose to change | One entry in `preferences.LISTED`: the card and the heading it is under, the label the Settings page gives it (a test compares them with `web/js/pages/settings.js`), its kind, and what it may be set to; and one in `preferences.ABOUT` saying what it does, checked against the code - the assistant explains a setting from that, and a proposal's card shows it beside the model's own reason. Only the rule cards belong there; a rule that is set on another page is named in `tests/test_preferences.py` instead |
| A tool endpoint for a model run | `toolserver.py` (the MCP side: `entry`, `bearer`, `respond`), a door that lasts as long as the run, and what `llm._claude_arguments` allows the run to call |
| A new metric | `advisor/analytics/`, pure functions; expose it through `research.snapshot` and show it on the stock page |
| How well a fund holds: an ETF, a fund, a commodity or crypto trust | `analytics/funds.py` (`portfolio` reads a Form N-PORT, `trust` a trust's company facts, `build` says how it is built, `holdability` scores it: four factors, and a ceiling by build that the score never outranks). What is a fund is the SEC's to say (`Research.product`: the registrant's own filings first, the list of fund tickers only where it files no statements; `Sec.fund_lookup`, `fund_report`), never a ticker's or a name's; a name or a year of prices only settles a multiple the report's own derivatives leave open. What could not be read caps the grade (C) instead of earning half marks into a good one. The page shows `basis` and `ceiling` (`IfWrong` in `pages/stock.js`); the analyst is told to answer by them (`prompts.py`, principle 4). The position ceiling table still goes by the grade alone. Tested in `tests/test_funds.py`; a test that brings no filings finds no fund (`conftest.no_fund_filings`) |
| What goes on around a stock, or which way its business is going | `analytics/peers.py` (`group`, `shared_move`, `backdrop`, the SIC table; `at_day`, `last_move` and `fresh`, which keep one day beside the same day), `fundamentals.trends` (the lines a change must cross are named there, each with what it is), `Research.setting` and `reference_bars`, `Engine._keep_beside` (the market loop keeps it fetched, off to one side), `Analyst._context` (given under `market` and `fundamentals`, so that a mark on either leads to it; `cite.SECTIONS` says where those figures come from), `noted` (the brief that is filed whatever the setting), `web/js/wider.js`; invariant 21 |
| An indicator a plan's checkpoint may be decided by | `plan.METRICS` and `measure`, the `Literal` of `schemas.PlanEvent.metric`, both wording tables; one of the slower kind also in `plan.ADVISORY_METRICS` (and in `READ_AROUND` if it is read off `Research.setting`), which keeps it from ever sending an order (invariant 21) |
| How far one story can be trusted, and where that is shown | `analytics/credibility.py` (`manipulation_signals`), `Analyst.signals`, `Engine.story` (the signals of the analysis the story set off, or else measured as things stand); on the page `Trust` and `Findings` in `web/js/trust.js`, shown with the story (`NewsDrawer` in `pages/news.js`) and with the analysis it set off (`PastAdvisory` in `pages/stock.js`, opened from the verdict). One story's credibility and the web research done for it are never a card of the stock's page |
| What a stock's news has been like as a whole | `analytics/newsflow.py` (`summary`: by story, never by article), `Engine.stock` (`news_flow`); on the page `NewsFlow` in `pages/stock.js`. Tested in `tests/test_rules.py` |
| A new alert channel | one entry in `notify.CHANNELS`; the Settings form renders from it |
| A new field in the model's answer | `schemas.py` (the description is part of the prompt), then the stock page. A field of the analysis also belongs to one of the parts it is written in (`schemas.PARTS`); a part must stay within the size Anthropic was measured to take, which `tests/test_core.py` holds it to |
| How an answer too large for one piece is written | `schemas.PARTS` and `parts` (the cut: fields, or one field asked for as its own shape), `LLM._in_parts` and `_written` (the first part, then the others at once; `Job.counsel`), `prompts.PART_FIRST` / `PART_NEXT` / `PART_HEARD` (what a part is told after the material; the Models page shows them under the prompt), `narration.unheard` (only one of two runs writing at once is followed). Check a change against a real model, counting per part |
| A new guardrail | `analyst.apply_guardrails`, with a test in `tests/test_rules.py` |
| The ceiling for one stock, how a stop raises it and how the risk budget holds it | `fundamentals.position_cap_pct` (the table; with a stop, the reader's `plan.position_max_pct` graded as the table is; then the budget at the stop as a hard cap on whichever of the two it is, and `room_pct`, what the budget for the whole account leaves) and `plan.at_risk_pct` (how far under what is paid the stop stands; `held`: from today's price where that is the dearer), put together in `analyst.apply_guardrails` once the plan is normalised (`position_cap_pct`, with `position_cap_table_pct` beside it for the page and `position_cap_basis` saying whether the budget set it: `held_to_budget`, `through_gap`, `portfolio_room_pct`); `Engine` hands the analyst the room (`riskbook.room_pct`); what a plan's size costs at its stop beside the budget is `budget["risk"]` of `plan.sized` (`Planner._sizes` gives it the budget), shown under the size by `overBudget` in `web/js/risk.js`; the setting in `settings.py`, checked in `planner.settings_problem` (`POSITION_MAX_PCT`), listed in `preferences.py`, set on the "计划与节点" card of `pages/settings.js`; on the stock page the ceiling's row says when the stop raised it (`pages/stock.js`). Tested in `tests/test_rules.py` (the test that names the rule) and `tests/test_service.py` |
| What the whole account loses if every stop is reached at once, and the budget for it | `analytics/stress.py` (`portfolio`: the parts `stop`, `gap`, `slippage`, `pending_buys`, `assignment`, each with its amount, its share of the account and what it assumes; `by_symbol`, `by_group`, `missing`, and `budget` with the `excess` and the `room_pct` a new plan is held to; `effective_stop_pct`), `riskbook.py` (`lines`: what is held, the options on it, the plan's stop and the buys still to fill, a tranche an order is already placed for counted once in `_buys`; `account_stress`, `room_pct`), `Planner.exposure` (what a plan puts at stake; it reads and nothing more), `Research.sector_fund` (the group), `Engine.stress`, the door `/portfolio/stress` in `api.py`, the assumptions and the budget in `tuning.py` (`stress_*`, under "仓位计算"); on the page `Stress` in `web/js/risk.js`, on the overview. It reads what is on file and acts on nothing: no order is changed, held back or sent by a total, and nothing in `trading.py` reads it. Tested in `tests/test_risk.py` |
| A position the morning after an event, and the ways through it at one risk budget | `analytics/valuation.py` (`price` and `implied`: Black-Scholes with no interest or dividend, read off a contract's own quote; `event_premium` and `vol_after`: what the market charges for one event, off two expiries from `options.term`, and the volatility once it is gone; `after_event`: shares and legs of any expiries valued on one day, three ways - the premium gone, the volatility unchanged, the spread `WIDER` - and a leg that cannot be valued named, never guessed), `analytics/alternatives.py` (`cases`: up, flat, down, down and back, and the analyst's outcomes; `stock_change`: a stop filled where an event opens the stock, or at the stop on a dip; `equal_risk`: cash, shares with a stop, fewer shares, shares under a put, a call, a call spread, each sized by the one loss it cannot exceed, in whole contracts, with `differences` from an order; `protective_quote`: the put that could stand in for a stop, as quoted, with no model's price), `riskbook.after_event` (the event: `Planner.event_ahead`, else `Research.earnings_calendar`; the holding as it is) and `put_snapshot`, `Engine.after_event`, the door `/stocks/{symbol}/options/after-event`; on the page `AfterEvent` in `web/js/risk.js`, at the foot of the plan card. An estimate to read: it drafts no order, sizes no plan and is no input to one, and the call spread it shows is one the desk does not take (invariant 20). Tested in `tests/test_risk.py` |
| What a holding risks, and the reader's budget for it | `analytics/overlays.py` (`risk`), `settings["plan"]["risk_budget_pct"]` (checked in `planner.settings_problem`), the guardrail note in `analyst.apply_guardrails`, `reader_position.risk` in the analyst's material and `prompts.py` principle 12; on the page the first lines of `web/js/overlays.js` |
| A use of options: which are offered, how they are priced and compared, when they are barred | `analytics/overlays.py` (`protection`, `covered_calls`, `cash_secured_puts`, `long_calls`, `compared`; `indicative` is what the model is shown), `schemas.OptionUse` and `plan.normalise` (what the analyst may say), `prompts.py` principle 12 (how it is to weigh a use against its counterpart in the stock; check a change of wording against a real model), `Planner._overlays` (the card, and which uses the analyst advised), `web/js/overlays.js`; tested in `tests/test_overlays.py`. Puts held in the stop's place: `overlays.stands_in` (how far they reach: `shares`, and `left_out`, the shares the stop is still in effect for; with a put sold under one held, `down_to` and `below`: `_spreads`, `_judged_at`, and `used_up` for a spread spent at the price), `Planner._cover` (`covered` of the stop in `Planner.view`, and `used_up`; both asked through `Planner._puts`, which keeps the price a stop came due at; a stop asleep down to a strike is still listed by `unattended`, and pushed prices are measured against that strike: `Planner._line`, with `_protected` in the stamp of `Lines`), `Planner._asleep` and `_held_back` (the stop held back while they answer for every share, told once, and the order confirmed for it kept on file), the desk's own look before a stop's sale is sent (`Desk._stood_in` over `plan.stop_of`; for every share `HeldBack`, `Store.release_standing`, and the `asleep` in `fire`'s answer, on which `Planner._price_step_due` sets the step back; for a part, the sale sized by `Desk._in_reach` to what they leave out and no order at the broker already sells, `spared` in `fire`'s answer and its note, the estimate in `prepare_standing`, and what `Planner._price_step_due` then tells the reader and the next analysis), the stop back to waiting once every share still held is under a put (`Planner._back_to_sleep`, from `tick` and `_price_steps`) and having spoken all the same, so that the plan still buys nothing more (`plan.spoken` and `SPOKEN`, `Planner._waiting`, `plan.carried`, `Planner.settle`; `stopped` of a buy line still waiting for its price in `Planner.view`, which `lineState` marks "不再买入" and `Act` explains, with no order to confirm in advance: `Planner.standing_terms` refuses one and `unattended` does not list the line), the caution for an order that lapses before the puts do (`prepare_standing`), the order the plan gives for such a stop by hand (`plan.step_order`'s `spared`) and no pair of exits as one order meanwhile (`plan.exits_together`'s `spared`), the evening of their last day (`overlays.at_the_bell` and `last_day_puts`, `Planner._note_last_day` and `_kept_puts`, `Store.last_day_puts` / `keep_last_day_puts`, which the desk reads too; the bell is `util.session_over` or, on a day that closes early, the broker's clock: `util.closed_for_the_day`, `Planner._rang_early` and `_bell_rung`), the "期权保护中" mark and the shares a stop is for in `web/js/plangraph.js` (`lineState`, `stepDoes`) and the notes in `web/js/plan.js` (`Act`), which also say what an order resting at the broker does not know. Tested in `tests/test_overlays.py` and `tests/test_service.py` (the tests that name invariant 20, and those of a stop that sells the shares no put answers for); keep invariants 1 and 20 true. What the broker says of an account's options is `options_level` / `options_buying_power` in `account()` and `held_options()` (`sources/__init__.py`); an option about to expire is `Planner._expiring` |
| How a step of a plan is carried out: the reader's choice between shares and options, what a choice takes out of service, what stands for a step once an option order was sent for it, and the plan that follows | `analytics/plan.py` (`WAYS`, `way_of`, `in_options`, `way_problem`; `ways_kept`: what a new plan inherits, and what is asked again and why; `outline`'s `reader_way`), `Planner.set_ways` through the one door in `api.py` (`PlanWays`) and `Store.set_plan_ways` (the choice and the orders confirmed for the other way, in one transaction), `Planner._choices` (`asked`, `noted`, `arrange` in `Planner.view`'s `ways`, with each step's `way` and `in_options`; `decide` and `arrange` in `unattended`), `overlays.short_of` and `_capped` (why an advised use cannot be offered, with the figures; what is past the ceiling for one order), `uses.py` (`state`, `in_force`, `standing_for`, `in_shares`: what stands for a step, from the order written down with it in `orders.step_kind` / `step_price` / `held_at` / `over_at` and the account), `Planner._in_options`, `_waiting` (a tranche an option order stands for is not reported due), `standing_terms` and `option_terms` (the way comes first for a tranche; none once the stop has spoken), `_uses` (noting what is held, telling when one is over) and `follow`, `Desk._one_way`, `_step` and `_for_its_step` (the rule at prepare, `authorise` and the last step before the write; the caution for a buy by hand in `_cautions`), `analyst.analyse` (inheritance, `context["ways"]`) and `Analyst._previous_plan`, `prompts.py` principle 12 and `schemas.PlanEvent.what` (the plan is written to the choice; an option's own expiry is no event); on the page `web/js/ways.js` (`WaysWindow`, `OptionOrder`, `topics`, `unarranged`), `Act`, `NowPanel` and `looseLines` in `web/js/plan.js`, `playOf` / `playDoes` / `inOptions` / `choiceOf` and `lineState` in `web/js/plangraph.js`, the card that leads to the window (`Play` in `web/js/overlays.js`), `Attention` in `pages/overview.js`. Tested in `tests/test_ways.py` (the tests that name the rules); keep invariants 1, 12 and 20 true |
| Several orders of one plan confirmed in advance with one click | `Desk.prepare_standing_together` (each checked by `prepare_standing` or `prepare_option_standing`; what does not pass is listed in `refused`; cautions said once for each kind of order; `buying`, `promised`) and `authorise_together` (each by `authorise`, answering for itself), the doors `plan/standing/confirmation` and `plan/standing` in `api.py` (`StandingSet`; the planner's own refusals are listed by name); on the page `unarranged`, `prepareTogether` and `TogetherConfirm` in `web/js/ways.js`, the button in `NowPanel` and at the end of `WaysWindow`. Tested in `tests/test_ways.py`; keep invariant 1 true |
| What becomes of an analysis that failed | `Engine._owe` (the job goes back in the queue on a clock of its own - `RETRY_AFTER`, a step further with each failure - and is owed for `OWED_FOR`; an owed job is not weighed or counted again and is not shown as under way), `_analysis_cycle` with `_lined_up` and `_at_once` (one at a time while the last analysis to finish failed; a job that has not failed is never held back by one that has), the model channel taken to be at fault once two stocks have failed in a row (`_outage`, `_retry_at`: what is owed is then tried one at a time and that far apart, and all of it goes ahead at the first success), what the reader or their plan asks for going first and at once, `_tell_of_failures` and `OUTAGE_HINTS` (one alert at the second failure in a row, of the channel or of one stock; said again if it was held back), `Engine.outage` in `overview` (`analysis_outage`); on the page the banner in `pages/overview.js`. The queue is in memory: a restart forgets what was owed. Tested in `tests/test_service.py` |
| Where every analysis stands, and what it waits for | `Engine.queue` (each job's state and the one thing it waits for: its turn, the coverage of a story, its own retry, the channel's, a model at all; how many are ahead, until when, the reason and a hint when it failed, the day's ceiling) and `Engine.waiting` (one stock's row), in `overview` (`queue`) and `stock` (`waiting`); on the pages `web/js/queue.js` (`QueueCard` on the overview, `Waiting` and `standing` for the stock page and the analyse button, `brief` for the watchlist). The assistant reads the same through its `system` tool. A new reason to wait is a value of `waits` there and a sentence in `standing` |
| What fresh news means for a plan before it is analysed, and what a plan's successor inherits | `planner.py` (`weigh`, `_read_off_the_news`), `schemas.Bearing`, `prompts.GATE_SYSTEM`, `Engine._called_for`, `store.weigh_news`; `analytics/plan.py` (`carried`) and where `analyst.analyse` saves a new advisory |
| Which orders confirmed in advance a new plan keeps, and how the reader hears of those it does not | `analytics/plan.py` (`inherited`, `KEPT_SIZE`: the rule, and the reason in the reader's words), `Analyst._standing_orders` (each armed order's verdict, kept in the advisory's `context["standing"]`), `Store.add_advisory` (carried out with the save; `STANDING_REPLACED` for what nobody spoke for), `Engine._alert_for_advisory` (the urgent alert), `Planner.view` (`inherited`) with the chip and the note at the head of `PlanCard` in `web/js/plan.js`; `prompts.py` principle 12 asks the model to copy what it does not change, and the rule never relies on it. Tested in `tests/test_rules.py` (the test that names the rule) and `tests/test_service.py`; keep invariant 1 true |
| What a plan may contain, how it is sized, which steps are live, or when a step is due | `schemas.Plan` (what the model fills in), `analytics/plan.py` (pure rules, tested in `tests/test_rules.py`), `prompts.py` principle 12 |
| The reader's own size for a stock plan: a multiple, or whole lots | `Planner.set_multiplier` saves either on the current advisory (`plan_multiplier`, `plan_lots`; never both), through the one door in `api.py` (`PlanMultiplier`). `analytics/plan.sized` multiplies each pending buy tranche's money and only then brings it down to whole shares at the tranche's own price (never its whole shares: that would multiply what rounding took as well, and leave a tranche of less than one share at none), or has the tranches still to come buy exactly what the position is short of that many lots (`_shared_out`: by weight, each at its price, whole shares), and says in `budget["lot"]` what the next whole lot above the rule's size would take. `Planner.view`, the default ticket and `PlanSizing` in `web/js/plan.js` use those quantities; the page says what the lot costs before the click and when it passes the ceiling. On the page the choice is what the plan is carried out with ("正股，按倍数" / "期权，按手"), and the presets are multiples or lots by it; carried out by the lot, the card of options (`Overlays`) opens right under the sizing in `PlanCard`, and otherwise folds under the plan. A new advisory starts at 1× and no lots. Existing working orders and standing confirmations retain their original terms. Tested in `tests/test_rules.py` (the test that names the rule) and `tests/test_service.py` |
| What a monitoring finding means for a plan, and how findings are shown | `event_checks.py` (`PlanChecks`) and `event_view.py`; see invariant 12 for how a plan moves on |
| How a plan looks ahead, how it moves on, and how that is drawn | `schemas.PlanEvent` / `Outcome` and the `after` / `until` of a step (what the model fills in), `prompts.py` principle 12, `analytics/plan.py` (`table`, `happened`, `way_to`, `moves`, `outline`), `planner.py` (`resolve`, `_enact`, and `graph` in `view`: every event, what each outcome changes, the plan as it would stand after it); on the page `web/js/plangraph.js` (the graph: now with its price lines, then the events on one timeline in the order they come - by date, an event after those whose outcomes it waits for (`inOrder`), with "接在……之后" naming them - and each event's outcomes side by side under it; an event with no date counts as soon as the soonest event that waits on it) and what the selection opens in `web/js/plan.js` (`NowPanel`, `StepPanel`, `EventPanel`) |
| Which steps are one order, which may rest at the broker and which are watched for | `analytics/plan.py` (`exits_with`, `exits_together`, `ways`, `step_order`, `advance`; `spared`, the puts held in the stop's place, which `Planner.view` and `unattended` hand to the first three: no pair while they stand in), `Planner.view` (`how`, `order`, `advance` of a step; `acts` and `lines` of an outcome) and `Planner._enact`; on the page `Act` and `Advance` in `web/js/plan.js` - where orders confirmed in advance are switched on, `Act` shows `Advance` first for every line and folds "或者现在就挂到券商" under it. Tested in `tests/test_rules.py` (the test that names the rule) and `tests/test_service.py` |
| A holding's target and stop as one order (the broker's "one cancels the other"): when the plan offers it, how it is checked, sent, read back and shown | `plan.exits_together` and `step_order` (the order, its `steps`, why the two may go together), `analytics.ticket.broker_order` (the one shape in which a sale carries a stop; the request as Alpaca documents it), `trading.py` (`committed_to_sell`, `_limit`, `describe`, its caution in `_cautions`), `sources/__init__.py` (the request, and how the pair is read back: the target with the stop as its leg) and the adapter's `unsupported` where a broker has no such order; on the page `Act`, `orderRows`, `partnerOf` and `restingFor` in `web/js/plan.js`, a sale's stop in `OrderTicket` and the two rows in `WorkingOrders` (`web/js/ticket.js`), `draftStep` / `afterSubmit` in `pages/stock.js` (a sale left resting leaves its lines waiting: `restsAsSale`). Tested in `tests/test_rules.py`, `tests/test_service.py` (the stand-in `Broker`, and `AlpacaApi` end to end) and `tests/test_sources.py`; keep invariants 1 and 12 true |
| How and when the reader is told about a plan step | `planner.py` and `notify.push_decision` (the `plan` level); availability and checkpoint handling live in `settings["plan"]` |
| What the analyst is shown or told in a discussion | `discussion.py` (`_material`) and `prompts.DISCUSSION_SYSTEM` |
| What a discussion writes down of the reader's own way with a stock | `discussion.Reply.remember` (the description is the instruction), kept at once by `Discussion.answer` as a `user` note (`NOTE_CHARS`), and by `grounds` for a reanalysis; on the page the line under the answer in `web/js/discuss.js`. Tested in `tests/test_service.py`; keep invariants 8 and 13 true |
| The conversations with the analyst about one stock: beginning a new one, going back to an earlier one, deleting one | A conversation is a `thread` of the `discussion` table, numbered within its stock; what was said before there were several is the first. `Discussion.open` (thread 0 begins a new one), `view` (the one last spoken in unless told otherwise, and `threads`: each known by the words it began with), `_material` (the analyst is told what was said in the conversation it answers in, and nothing of the others), `transcript` and `grounds` (each of one conversation); `Store.discussion_threads` / `latest_discussion_thread` / `new_discussion_thread` / `drop_discussion_thread`; the three doors in `api.py`; on the page the picker and "新对话" in `DiscussionPanel` (`web/js/discuss.js`). The assistant's `discussion` tool reads one conversation at a time and lists the others. Tested in `tests/test_service.py` (the test that names the rule) |
| What a statement may cite, and what a mark opens | `analytics/cite.py` (`SECTIONS`, `settle`, `quoted`), `analyst.EVIDENCE`, `schemas.Finding`, `prompts.py` principles 9 and 13; on the page `web/js/cite.js` and the `panel` map in `pages/stock.js` |
| A change to how orders are drafted or checked | `analytics/ticket.py` (`draft_order` explains each number; `broker_order` refuses with a reason), with a test in `tests/test_rules.py` |
| How protection is weighed by an event's outcomes, and the market's odds beside it | `schemas.Outcome` (`price_low`, `price_high`: what the model fills in), `plan._span`, `prompts.py` principle 12, `analytics/overlays.py` (`told_by`, `EVENT_REACH_DAYS`, `compared`, `_odds`), the events `Planner._overlays` hands over; on the page `Weighed` in `web/js/overlays.js`, and the price after each outcome in `EventPanel` (`web/js/plan.js`) |
| An order in listed options: which are taken, how one is checked, sent, shown and closed | `analytics/ticket.py` (`option_order`, `contract_terms`, `describe_option`), `trading.py` (`prepare_option`, `submit_option`, `_options_now`, `_option_cautions`, and `covering` in `_account_now`), the adapter's `submit_option_order` / `open_option_orders` / `option_quotes` (`sources/__init__.py` has the shapes), the two doors in `api.py`, `trading.options` in `settings.py`; on the page `Send` (used where the step's order is shown: `OptionOrder` in `web/js/ways.js`), `Held` and `Resting` in `web/js/overlays.js` and `Confirm` in `web/js/ticket.js`. Tested in `tests/test_rules.py`, `tests/test_service.py` (the stand-in `OptionBroker`) and `tests/test_sources.py`; keep invariants 1 and 20 true |
| An option order confirmed in advance: what is put on file, when it goes, at what price, and when it is void | `plan.OPTION_STEP` and `option_uses` (the step it is filed under; the uses a plan advises), `plan._inherited_option` (what a new plan keeps), `ticket.option_standing_ticket` and `describe_option_standing` (the price it goes at, never past the limit confirmed; how it is said), `trading.py` (`prepare_option_standing`, `OPTION_STANDING_DAYS`, `_session_open`, `_place_option`, `_require_still_standing`, and the option branch of `fire`), `Planner.option_terms` (the condition in the reader's words, and the note for a use the analyst did not advise), `_option_orders` and `OPENING_MINUTES` (when it is reported, and when it is void), `_option_order_said`; the door `/stocks/{symbol}/options/standing/confirmation` in `api.py`, put on file and taken back through the doors every standing order uses; on the page the second button of `Send` and the list of those on file in `web/js/overlays.js` (`standing` of `overlays` in `Planner.view`), `StandingConfirm` and `StandingRow` in `web/js/ticket.js`. Tested in `tests/test_rules.py` and `tests/test_service.py` (the tests that name the rule); keep invariants 1 and 20 true |
| Anything about orders confirmed together or in advance | `trading.py` (`prepare_plan`, `prepare_standing`, `fire`), `store.py` (`standing_orders`), `plan.advance` (the order the plan gives to confirm) with `Advance` in `web/js/plan.js` (laid out as a ticket, adjusted before it is confirmed), and the stand-in `Broker` tests; keep invariant 1's list true. What a resting order does to a sale confirmed in advance is said beforehand (`prepare_standing`'s cautions) and at once (`fire`'s `notes`). `Store.standing` lists every order still in service however old, since one may now outlast many plans |
| What becomes of an order sent in the reader's absence: followed to its end, and its step set back when nothing filled | `Desk.ended` (reads only: `Store.sent_standing`, the broker's `find_order` by the id the order went out under, `conclude_standing` so that each end is said once; `FOLLOWED_FOR`, `ASK_AGAIN_SECONDS`), handed to the planner in `create_app`; `Planner.follow` (from `tick`, and from `Engine._order_stream` when the account's stream names an order) and `_set_back` (which steps go back, and to what: only one done by that order, in the plan in force); the ends `filled` / `unfilled` / `replaced` of a standing order and their words in `STANDING` (`web/js/ticket.js`). The confirmation is never put back in service. Tested in `tests/test_service.py` (the test that names the rule); keep invariant 1 true |
| How long an order lasts once it is at the broker, and in which hours it fills | `plan.RESTING_TIF` (a limit order of the plan that carries no stop, left with the broker) and `plan.EXTENDED_TIF` (an order confirmed in advance, sent before the open or after the close), `ticket.TIME_IN_FORCE` (`gtc_ext`: good till cancelled and marked for extended hours; what carries a stop, and a stop order, stay `gtc`; what is sent to be filled now stays `day`), `trading.lasting` (which wording the reader is given); on the page `TIF` in `web/js/plan.js` and `TIFS` in `web/js/ticket.js`. Going back to an order for the day is those two constants and nothing else. On Alpaca's paper account a `gtc` order marked `extended_hours` was accepted on 2026-12-03 and filled before the open and after the close on 2026-12-04, and one left unfilled from the night before was still working after that day's evening session; a live account has not been tried (`docs/limits.md`). Tested in `tests/test_rules.py` and `tests/test_service.py` (the tests that name the rule) |
| An order confirmed in advance that may go out before the open and after the close | `plan.early` (which lines), `plan.advance` and `EXTENDED_PAST_PCT` (what the plan proposes: a buy with a price and a target, not a stop), `ticket.EXTENDED_PAST`, `standing_problems`, `standing_ticket` (the order it is there: a limit marked for extended hours and good till cancelled, `plan.EXTENDED_TIF`, priced from the side of the book that deals as read then, or the last trade where that side has no price) and `describe_standing`; `trading.py` (`STANDING_KEYS`, `_place`: the broker's clock says whether the session is on, and no price means no order; `early_cautions`; `fire`'s `notes`); `Planner.standing_terms` (`extended`: refused for a line with no moment there and for a market source that does not push), `_early`, `pushed` / `_touching` (`Lines.early`) and `_price_steps` (a refresh there counts only where `plan.book_reached`), `Engine._early_cycle` with `EARLY_SECONDS` and `Planner.early_symbols` (the minute's reading in those hours), `Engine.confirmed_in_advance` (judged at once on confirmation); `util.stocks_trade` / `is_extended_hours`; on the page the "盘前盘后" row of `Advance` in `web/js/plan.js` (`early` of a step in `Planner.view`). Tested in `tests/test_rules.py` and, with a scripted stream and the stand-in `Broker`, in `tests/test_service.py` (the tests that name the rule); keep invariants 1, 12 and 16 true |
| Anything that touches a broker's write API | The adapter's orders section (`sources/alpaca.py`, `sources/moomoo.py`, `sources/tradier.py`, `sources/public.py`) and `trading.py`, with mock-transport tests and the stand-in `Broker` in `tests/test_service.py`; never test against a real account. A paper account may be used only when the reader lends its keys for that, and they are written nowhere |
| What the model may look up, or what it remembers | `prompts.py` (principles 9 and 10), `schemas.py` (`research`, `background_*`), `dossier.py` |
| How decisive the analysis reads | `prompts.py` (principles 1 and 2) and the field descriptions in `schemas.py`; check the change against a real model |
| A new kind of model work, or which model does what by default | `llm.TASKS` and `llm.PREFERENCES`, and the prompt it is told in `prompts.SYSTEM`; the task table in Models renders from them |
| How an answer that came in the wrong shape is read: what is put right, what is asked for again | `schemas.mended` (with `_held`: a JSON text followed by a closing brace too many) and the defaults of the fields whose omission can only mean one thing (`after`, `until`: none; the `basis` of a sale that waits for no price; the `sell_pct` of a stop, which sells everything), `llm.ONE_ATTEMPT` (which runs stop at the first answer Claude Code turns down), `llm._claude_reply` / `_turned_down` (that answer as it stands; such a run reports only the tokens it read), `llm._read` and `LLM._answer` (`ATTEMPTS`); tested in `tests/test_core.py`. Check a change against a real model: a dozen analyses, counting the answers turned down and what became of them |
| Which models a choice made for the reader may fall on, what is billed by use, and the reader's own fallback chains | `opencodex.catalogue` (the rows: who serves a model, whether opencodex counts it as covered by a subscription, what a combo goes through), `llm.on_offer` / `chained` / `allocate` / `strongest`; on the page `routing` and the task table in `pages/models.js` |
| How a research run reads a web page, or what may be fetched | `pagereader.py` (the fetch rules, the `read_page` tool, the door a run comes through), `prompts.READING_SYSTEM`, `schemas.Reading`, `llm._claude_arguments` (what a run is offered); fetch rules are tested in `tests/test_sources.py` |
| What a kind of model work is told beforehand, or how a reader rewords it | `prompts.SYSTEM` (the wording, the tasks it is for, the caution shown before an edit), `prompts.in_force` / `state` / `revised`, `Engine.reword`; on the page `web/js/prompts.js`, opened from the task table in `pages/models.js` |
| Who may be consulted, how readily, and how the judge is told | `llm.ADVISOR_FAMILIES`, the `advisors` settings (`when`: `prompts.CONSULT_WHEN`, `llm.consult_when`, checked in `api.py`), `prompts.consult_note` and `prompts.ADVISOR_SYSTEM`; what was asked is counted from the advisories (`Store.consulted`, `Engine.models`) and shown by `Advisors` in `pages/models.js`. Check a change of wording against a real model: that the judge asks when the wording says to, and not otherwise |
| What a decision model is asked, when its answer is acted on, which provider and model answer, or what the Models page shows of it | `jev.py` (`ask`, `mode`, `record`, `cutoffs`, the shapes of an answer), `decision_wire.py` (providers, request, answers), `decision_cutoffs.py` (per-model cutoffs; a new row only from a replay, see `docs/models.md`), `decision_benchmark.json`, the use's own pair of functions and thresholds (`newsroom.screen_request` / `screen_verdict`, `sameness.py`, `reuse.py`, `pagereader.sentinel_request`, `consistency.py`, `Planner._jev_review`), `settings` (`jev.provider`, `jev.model`, the providers' keys, `jev.uses`), `Store.add_jev_decision` / `jev_stats`, `Engine.decision_models`; on the pages `pages/models.js` and the shared workflow picture. Replay a change of wording or threshold on stored news before shipping it; tested in `tests/test_jev*.py`, `test_decision_wire.py`, `test_sameness.py`, `test_reuse.py`, `test_readers.py`; keep invariants 1, 4 and 10 true |
| Historical news replay, acceptance and single-use rollback | `calibration_samples.py` (time windows, story clusters, evidence and two-stage comparison), `calibration_policy.py` (version and acceptance denominators), `calibration_judges.py` (blind standard-model reviews and receipts), `calibration.py` (preview, run, blind review, activation and rollback), `Store.calibration_*` (snapshot, cases, reports and releases), `Jev.replay` / `calibrated` / `released`, `api.py` (`/api/calibration`), `web/js/pages/calibration.js` and `model-workflow.js`. See `docs/models.md` and `docs/zh/models.md`. Tested in `tests/test_calibration.py`, `tests/test_calibration_samples.py`, `tests/test_calibration_judges.py` and `tests/test_decision_triggers.py`. Keep invariants 1, 4, 10 and 15 true |
| That an open page learns the dashboard was updated | the `build` of `GET /api/session` (`api.py`), `watchBuild` in `web/js/api.js`, called from `app.js`; tested in `tests/test_page_build.py` |
| Anything about the opencodex proxy itself | `opencodex.py`; the Models page shows its `status()` |
| Prices as they trade, or what moves with them | `sources/stream.py` (the connection, the conditions that do not set a price), `Alpaca.ticks`, `Research.tick`, `Engine._price_stream`; on the page `web/js/live.js` (`useTicks`) and the `tick` prop of `pricechart.js` |
| When a line of a plan counts as reached: after a refresh, or from pushed prices | `analytics/plan.py` (`reached`; for pushed prices `crossing` and `PUSH_HOLD_SECONDS`), `Planner.watch` and `_price_steps` (the one judgment, a stock at a time; a line on a closing basis goes by the quote's `close` where the source gives one - `Alpaca.quotes`, the shape in `sources/__init__.py` - and waits until it has), `Planner.pushed` and `_touching` (the lines kept in memory, good until `Store.plan_stamp` moves on - a plan written to, or an order confirmed in advance put on file or taken off; outside the session only the lines in `Lines.early`), `Engine._price_stream` and `_lines_crossed`; outside the session a refresh's reading only where trade and book agree (`plan.book_reached`, `Engine._early_cycle`), and on confirming an order in advance at once (`Engine.confirmed_in_advance`). How soon that is, as the reader is told: `Planner._how_soon` (the note in a confirmation in advance), the stream's line in `pages/overview.js`, the hint under the refresh interval in `pages/settings.js`, and the dashboard and orders guides in both languages (`docs/dashboard.md`, `docs/orders.md`, `docs/zh/`). Tested in `tests/test_rules.py` (the test that names the rule) and in `tests/test_service.py` with a scripted stream and the stand-in `Broker`; keep invariant 16 true |
| How the price chart is looked at, and that it is remembered | `DEFAULTS` / `loadPrefs` / `update` in `pricechart.js`: the interval, the range, the type, the studies, the key's hidden layers and the fit are one object in the browser (`qp.chart`); a new choice the reader makes on the chart belongs in it |
| What the price chart marks, and how | `plan.planMarks` in `web/js/plan.js` (a step and its resting order are one mark), `ticket.orderLines` (the draft), `chartLines` and `band` in `pages/stock.js`, and `pricechart.js`: a line, its price on the axis and a word or two in a tag that never overlaps another; what a kind of mark means belongs in the key (`LAYERS`), not on the chart |
| What the reader has traded, as the chart shows it | `Alpaca.fills` or `Moomoo.fills` (the account's executions, read back to the newest one known), `Research.fills` (kept per source, brought up to date after each new picture of the account), `Desk.orders` (`fills` of one stock); on the page the `fills` prop of `pricechart.js`: arrows at the price, the figures in the crosshair legend |
| What can be done from the chart | A mark says it itself: `actions`, `move(price)` with `drag: "live"` (a draft, changed as it moves) or `"drop"` (an order at the broker: asked for when let go, and the line goes back), `close()`; `priceActions` in `pages/stock.js` is what the plus offers. Anything that reaches the broker goes through `ticket.js` (`prepareChange`, `cancelOrder`, `Confirm`) and so through invariant 1 |
| What happens to orders, the moment it happens | `order_events` on the selected broker (Alpaca, moomoo, Tradier, Public.com, TradeStation or tastytrade), `Engine._order_stream` (re-reads the account, then the `orders` event); the stock page reloads on it |
| What an analysis says while it runs | `narration.py` (`narrated`, `tell`, `Prose`, `Progress`), `llm._Narrator` and `_run(heard=)`, `Engine._analyse` / `Engine.progress`; on the page `web/js/progress.js` (the button's card, the line under the verdict). A new step worth telling is one `tell(...)` where it happens |
| A new chart study, interval or tool | `advisor/web/js/pricechart.js`; new intervals also need `research.INTRADAY` |
| A new page or panel | `advisor/web/js/pages/`, reusing `ui.js` (cards that fold, drawers, `MultiSelect`, the data hooks) and `charts.js` |
| The reader's language: a text the service or a page says, a page put into English, another language | What the service says is written in Chinese and said through `wording.say` (named slots; `{count\|one\|many}` for a word by the number) or `wording.labels`, with its English in `advisor/wording.en.json`. One language is in force for the process (`wording.use`): the reader's setting `reader.language`, checked in `api.py`, for which `ADVISOR_LANGUAGE` is only the default; `/api/session` gives it out before anybody has signed in, and `/api/meta` what there is to choose (`languages`). What is stored keeps its Chinese (an advisory's labels, who gave a verdict) and is said in the reader's language where it is shown (`Engine.advisory_card` and `advisory_shown`, `Planner.view`, `overview`, `queue`, `scorecard`, `status`); a stock's snapshot is the analyst's material as well, so `Engine.stock` gives the page copies with their labels said. A sentence the service writes for the reader (an alert, a digest, a step of a plan, the reason kept with an order confirmed in advance, a trigger's note, the desk's refusals and cautions, an activity-log line) is written in the language in force when it is written and kept so; what only the model reads (its material, its prompts) stays Chinese. A finding of the rules that a model is shown as well (a guardrail's note, a holdability factor's note, a credibility finding) is written for the reader all the same, and the model reads it as it was written. A sentence is one entry, its values in named slots, never put together from pieces said apart. A list runs together through `wording.joined`, and a text said through a constant is named in `test_what_the_service_says_in_fixed_words_has_its_english`. On the pages `web/js/i18n.js` (`html`, `t`, `language`) and `web/i18n/en.json`, `LanguageSwitch` in `ui.js` (the foot of the navigation and Settings → Appearance, whose hint says what stays in Chinese). `tests/pagetext.py` reads the pages by the rules of `i18n.js` (change both) and `tests/test_wording.py` holds both tables to the code (`CONVERTED`: every module with words of its own; `AS_WRITTEN`: the Chinese they may keep). Another language is a name in `wording.LANGUAGES` and a table of each kind |
| How a long-term reminder leads to a decision | `Engine._deliver_alert` publishes the advisory and step with the local alert before external delivery. Link by alert id. In `web/js/long-actions.js`, interrupt only an idle dashboard. `longcard.js` reads the current plan and opens one matching decision. Never reuse a short step id across plans, infer a fill from a disappearing item, or auto-submit after a manual outcome. Keep browser reminder choices out of both batches (`ways.js`), while still showing due steps. See the workflow guides, `tests/test_service.py` and `tests/browser/long-card.mjs`. |
| What waits for the reader, across the watchlist | `Planner.pending` and the unread urgent alerts in `Engine.overview` (`plan`, `urgent`); on the page `Attention` in `pages/overview.js`, whose links open the stock's plan (`#/stock/NVDA?see=plan`) |
| Which lines of a plan nothing stands ready for | `Planner.unattended` (no order resting, none confirmed in advance: `plan.placed` against `Research.working`, the account's working orders as last read with it - for showing only, never for a check - and the armed `standing_orders`; a stop the account's puts stand in for is not one of them, nor a tranche of a plan whose stop has spoken (`plan.spoken`), and protection the analyst advised that is not held is listed beside them as `protect`, until an option order is confirmed for it in advance - such an order attends to the step it is the counterpart of), `Engine.overview` (`unattended`) with the desk's state added in `api.py`; on the pages `Attention` in `pages/overview.js` (which leads with confirming in advance where that is switched on) and `looseLines` in `web/js/plan.js` (the "只提醒" mark, the now panel). `plan.placed` and `restingFor` in `web/js/plan.js` match an order to a step the same way: change both |
| The team: roles, the table of triggers, how far orders go without the reader | `team.py` (`ROLES`, `TRIGGERS`, `TIERS`, `AREA_ROLE`, `view`), `Store.team_audit`, `GET /api/team`, the assistant's `team` tool; on the page `pages/team.js`. A new trigger, model task or decision-model use gets its row or its owner there; tested in `tests/test_team.py` |
| What a role is told before its tasks, and what it may do | `roles.py` (`ROLE_TASKS`, `ROLE_JEV`, `PERMISSIONS`, `ROLE_PERMISSIONS`, `ROLE_PROMPT`, `may_search` / `may_consult` / `may_use_jev`, `problem`), the `role_*` prompts in `prompts.SYSTEM`, `LLM.told` and `LLM.answer` / `_run`, `Jev.mode`, the `team` settings (checked in `api.py`); on the page `Permissions` and the prompt drawer in `pages/team.js`. Tested in `tests/test_team.py` |
| The quick brief for a reader who acts in person | `brief.py` (material and the `Brief` schema), task `brief` and `prompts.BRIEF_SYSTEM`, `POST /api/stocks/{symbol}/brief`; on the page the desk of `pages/team.js` |
| Who reads a watched document, and a shadow reading beside it | `event_watch.SOURCE_JUDGES`, `EventWatcher._assess` / `_model_answers` / `_shadow`, task `event_judge`, the settings `trading.source_judge` and `trading.source_shadow` (checked in `api.py`; another judge ends watches signed for the first in `Engine.apply_settings`), `event_watches.judge` / `shadow`; on the pages the Agent trader block of `pages/settings.js` and `Times` / `Monitor` in `event-watch.js`. Replay a judge on stored documents before relying on it |

An ordinary analysis reserves its daily place at admission before yielding. An owed retry carries that
reservation across New York midnight until the write takes over or the job ends. Keep admission and
progress setup inside the slot cleanup boundary (see `tests/test_analysis_queue.py`).

`timing.py` and the `analysis_jobs` / `analysis_attempts` tables record local attempts, linked to
the saved advisory. Record stage boundaries, reported usage and local outcomes. Keep prompts,
article text, model prose and account contents out of these records. Nested stages and parallel
writers overlap. The Models timing card reads numeric aggregates, and the advisory drawer loads
the individual attempts on demand.

A backend change that produces something a user should see is not finished until the dashboard shows it.

## Front end

No build step: ES modules, Preact + htm and Lightweight Charts vendored under `advisor/web/vendor/`.
Colours are role tokens in `styles.css`; direction colours pass colour-vision checks in both themes and
are always paired with a sign and an arrow. Text never wears a series colour. Check a change in both
themes and at phone width before calling it done. The page's files are served to be asked about on every
load (`api.PageFiles`, `Cache-Control: no-cache`), so that after an update no browser runs yesterday's
modules against today's server; keep it so. A Settings page that is open takes over what was saved
elsewhere (the `sections` of a `settings` event), so that its next save does not put older values back.

What a page shows first is what is asked of the reader; the rest is detail and folds. A page has two
views, chosen with `ViewSwitch` and kept in the browser (`useView` in `ui.js`): `simple`, the default,
and `full`. A `Card` given `fold` (its name, the same wherever it appears) and `summary` (the one line
worth knowing without opening it, built from the data and never from a model's prose) is folded in the
simple view and open in the full one, until the reader opens or folds it, which is remembered; inside
a drawer opened to show it (`Unfolded`) it never folds. A new block of evidence or of rules gets both;
something the reader has to decide or do never goes in a fold.

The pages are written in Chinese and stay so. Another language is a table looked up by the Chinese
itself (`web/js/i18n.js`, `web/i18n/en.json`): in Chinese nothing is looked up, and a text the table
does not have is shown in Chinese, never left out. Every module with words of its own is in the
reader's language, a new one from its first line: it takes `html` from `i18n.js` instead of `lib.js`,
so what its templates say between their tags and in their quoted attributes is found by itself, its
markup is written as before, and only a string made in script wears `t`. (A module that took `html`
from `lib.js` would be shown as it is written; `CONVERTED` in `tests/test_wording.py` keeps that from
happening by accident.) Keep these true of every module:
- a text is keyed by its Chinese, never by a name made up for it, so changing the Chinese means
  changing its entry (`tests/test_wording.py` names what is missing and what is left over);
- a text with values in it is one entry, its values slots (`{0}`, and `{0|one|many}` for a word by
  the number); a sentence is never put together from pieces translated apart;
- one Chinese word that is two words elsewhere says which is meant: `t("持仓", "one stock")`;
- no HTML comment inside a template that is looked up, and no backslash escape in a text that is
  (in markup, or handed to `t`): the page and the test could not read either the same way, and the
  test refuses both;
- what is stored is never translated: a label kept with an advisory stays as it was written, and is
  said in the reader's language where it is shown (the row above).

The language is the server's to keep (`reader.language`), because what the service writes for the
reader is written in it too; choosing one loads the page again, since every module has said its words
by then. What stays in Chinese whatever the language (what a model writes, and what was written before
the language changed) is told to the reader in two places, the hint under the choice of language on
the Settings page and the Limits of both READMEs: keep them in step. Check a page in both languages,
as well as in both themes and at phone width. English runs longer than its Chinese and breaks only
between words: where something sized for the Chinese cannot hold it (a chip, a select, a starter
question), `styles.css` makes room under `:lang(en)` and leaves the Chinese layout as it was; Chinese,
which may break between any two characters, keeps such things to one line. In English the marks a CJK
face draws a full em wide (quotes, middle dots, dashes, ± × ÷) come from a Latin face (`Latin marks`),
and only those: a Latin face on Linux may lack the weights in between, so letters keep the faces they had.
Chinese shown on an English page (what a model wrote) takes those marks from it too, as it does wherever
the system's own font is a Latin one.

## Commands

```bash
uv sync
uv run advisor                      # serve
uv run advisor opencodex status     # talk to the standalone opencodex instance (install, login, status ...)
ADVISOR_DEMO=1 uv run advisor       # simulated market data until keys are set, for UI work without them
uv run pytest
uv run ruff check advisor tests && uv run ruff format advisor tests
```

Use `uv run python`, never bare `python`.

## Testing expectations

Tests must not touch the network or a real model: use `httpx.MockTransport` for sources and `FakeLLM`
from `tests/conftest.py`. The same goes for a provider nobody here has an account with: its adapter is
tested against the answers its documentation shows, and what that leaves open is written down in the
adapter and in `connections.PROVIDERS`. Behaviour changes need a test; a change to rules needs one that names the rule.
For UI changes, run the service in demo mode and look at the page.

An integration check with a real provider needs a separately authorized, isolated paper
account and a scratch `ADVISOR_DATA_DIR` on another port. Only mount the names required by
that process. Never print credentials, track them or use an active dashboard as a test
fixture. Record the scope and limits of checks in both editions of `docs/limits.md`.

## Documentation expectations

The READMEs are the way in: what the product is, how it reasons, the quick start and the settings.
What a reader looks up afterwards is in the guides, one file to a subject under `docs/` and, under the
same name, in Chinese under `docs/zh/`; the Documentation table of each README lists them. Keep
`README.md` and `README.zh.md` in step, and every guide with its counterpart (same facts, each linked
to the other at the top), `CONTRIBUTING.md` with `CONTRIBUTING.zh.md`, and this file in English.
Update them in the same change as any new source, channel, setting, limit or invariant; a new subject
is a guide in both languages and a row in both tables.

The pictures in the READMEs (`docs/images/`) are taken in demo mode, with simulated prices and a
made-up portfolio: never from an instance that has a real account, and without a story about a
person in them. When a page they show has changed, take them again.

New analyses verify the draft before it can replace an advisory. The writer supplies the original
research to any corrected part. The initial three-attempt limit includes any basis repair. A reviewed
part uses its remaining attempts, or gets one correction call if all three were used. Ask the separate
tool-free draft_check task to examine the assembled text against the refreshed account and event
actions. A deterministic refusal cannot be overruled by the reviewer. An unresolved conflict
leaves the prior advisory and its plan in force; it is not a model channel outage. Feasibility
is not order authorization and never calls the desk. When only event evidence boundaries need correction, amend
only those named events, never their actions, and recheck the complete draft and original counterexamples.
A rejected correction pauses routine surveys for that symbol, data mode and version for one hour.
An event judged by its stated evidence cannot inherit a verdict or a standing event order under changed criteria
(the order of its outcomes is part of those criteria). A model-judged event's outcomes are judged in the order
listed, and that order is the rules' (`event_order.protective_first`): an outcome that sells or takes back buys
before one that does nothing, and one that buys last; an indicator's event keeps its order. The checkpoint
model reports what it found of each outcome and `event_order.ordered_answer` settles it: the first established
counts, and one before it neither established nor ruled out, or none established, is unclear. The reviewer
does not look for overlapping or uncovered outcomes. Corrections go field by field where text alone fixes a
finding (`draft_edits`); at most three reviews, each after the first rechecking the earlier findings and the
changed fields and finding fewer problems than the last. The draft that still fails is kept to read
(`Engine.rejected_draft`), never as an advisory, plan, step or order, and a saved analysis clears it.
