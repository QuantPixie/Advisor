4. **Model calls track events, not headlines.** Noise is filtered by rule, retellings are clustered,
   filings are graded by rule. Keep it that way when adding sources. Once a stock has a plan, a
   material story is first weighed against it by a quick model (`Planner.weigh`, the `gate` task;
   `Engine._called_for`): what bears on nothing is marked `weighed` with the reason and analysed no
   further, what the plan did not foresee is analysed as before, and so is anything the quick look
   fails on - it may wave a story through, never bury one silently. A story that says how an awaited
   event turned out moves the plan on (invariant 12) and is then analysed; an outcome read off the
   news never sends an order confirmed in advance (that order is voided and the reader told). An
   event that one of the slower indicators answers is not news's to settle at all (invariant 21).

   What a story came to is kept for each stock it is about (`page_answers`, `Store.answers`), from when
   its question is asked for. The answer for one stock closes the story for no other, and a stock it is
   linked to later has a question of its own (`Engine._tagged`). `news.status` and `plan_note` only say
   that some stock has been through the article. Go by the answers for what became of it (`read_for`,
   `answered_for`, and `search_news` where it lists the news of one stock).

   Deliver finished provider pages promptly. Optional short batching starts with the first
   ordinary arrival and cannot postpone priority sources, revisions or a ready backlog.
   Preserve differing parties, dates and filing identities in clustering. A missing model
   answer gets one focused retry, then remains visible as incomplete. `Engine._triage_round`
   reports two fully failed rounds with unresolved work waiting at least 60 seconds. Idle
   wakes do not count as successful rounds. Record recovery in the activity log alone, on saved
   progress after the failed backlog clears. Keep this incident independent of analysis-channel
   health.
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

   `event_search.py` words a query where the plan writer gave none that can be used. Text of the plan
   that says anything of its reader (`event_policy.personal`) is only translated by the tables there: none
   of its own words may enter a query. No number of any text may either, but a fiscal quarter and a
   docket, since a share count, a cost and an account look like any other number. A plan writer's query is
   held to the same rule. One the reader typed goes by `clean_query` alone. A monitor's search words and
   the words that feeds, filings, agencies, courts and company sites are held against are kept apart
   (`spec["feed_query"]`, `event_policy.feed_query`), since the English a search needs would match ordinary
   news. The latter never leave the machine and keep the rules they always had.

   For `search` and `deep`, any word of either or the company's name is enough to ask the fast reader.
   Only a page that is certainly there every day (`event_search.standing`: front pages, quote pages,
   calendars, definitions, each known by its whole title) is kept as `filtered` unasked. Never add a rule
   there that a report's headline can meet. Where the reader is unsure or cannot be asked,
   `Discovery._borne_out` goes by the title: it has a word of the event or of its query, and where that is
   only a `GENERIC` one the article names the company, if only by a part of its registered name. A headline
   that is a remark on the price from end to end (`price_remark`) and an article from before a figure was
   due (`early`) are no leads. Do not guess from the wording of a headline that it is a preview or an
   opinion: rules for that lost real reports. A search has headlines only. Where nothing came of one, the
   same article is asked about once more when a feed brings it (`Store.observed`), and so is one that a
   feed had as a bare headline when another has more of it to read. Otherwise what several feeds bring is
   asked about once.

   `Store.reword_monitor` changes the query of an automatic monitor in place. Never raise `revision` or
   move `changed_at` for that: findings are told apart by the revision, and old articles would come back
   as new. A monitor the reader made or changed is left alone. An event with no word but those of prices
   (`price_alone`) has no monitor, and one it had ends for good. So a word in doubt keeps it, in the
   evidence as well, and so does a query of the plan writer's.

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
   of its own (`_ask_ahead`). Whether an analysis that news called for is still to be written is on
   file, so a restart asks for it again (`PlanChecks.resume`): with the finding
   (`event_observations.owed`) or, for what a feed brought and for a page about none of the plan's
   events, with its answer for each stock. A question that was still waiting is asked again as well.
   Where a newer plan or a later telling came after the answer about a feed's article, that article has
   its question again before any analysis (`Store.ask_again`), since a new plan can end an order on file.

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
   pending handoffs by original receipt alone. Recover an interrupted legacy claim only if its
   original account, order and filing match, its step is untouched and no other order for the
   plan is armed. Withdrawing a verdict reserves that event for the reader in this plan.
   No replay after restart. This does not widen
   existing SEC or RTPR signatures. See [Event Sniper](../docs/event-sniper.md).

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
   to confirm (`Desk.prepare_correction`). A 10-Q or 10-K
   can be signed to wait for both (`event_watches.wait_review`, off by default, shown with the terms
   and changed by nothing afterwards, which a trigger on the table holds; a source of `CURRENT_SOURCES` refuses it, needing both anyway).
   `EventWatcher._agreed` then hands the desk neither finding before both are in and the original has
   been read once more, the review first. Anything short of the same outcome from both stands the
   watch down with the reason (`Desk._not_agreed`), and `_place_watch` checks everything afresh after
   the wait. The reading is on file before it starts (`event_attempts`): one that a restart cut short
   ends the watch and alerts (`Store.end_interrupted_readings`), and is never taken up again. The
   seconds the reader is told of are `WAIT_SECONDS`, the sum of the limits in force.
   While a watch is armed nothing else settles its event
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
