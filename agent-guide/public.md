22. **Existing imported copies stay separate.** The retired forum has no navigation or
    browser bridge. Local copies remain private and the last prompt change can be undone
    while those prompts are unchanged. Preserve legacy API callers. No import may authorize
    an order. The public website never receives an export or a dashboard cookie.

23. **Suggestions are ephemeral.** `allocation.py` compares a bounded pool and rechecks
    holdings, limits and plan identity. A preview never changes a watch or a plan. A share
    target belongs only to that advisory. Deduct holdings and committed buys before splitting
    the rest among entries. Never rewrite confirmations to meet the target.
    `pick_research.py` checks up to six unplanned names with live prices, enabled news and
    SEC 8-K items, subject to both web permissions. Match the issuer and date, keep links
    out of prompts, and resolve the selected ref only within that stock's supplied material.
    Require an observable invalidation condition. No share target, order or automatic watch
    follows. Do not shift the five-session SPY comparison around missing prices.

24. **Keep the public paper operator isolated.** Invariant 1 applies to every Advisor instance.
    The only autonomous operator is the separate, explicitly provisioned program in
    `paper_demo/`. It has its own state, an inception bound to one dedicated paper account
    and a paper-only transport. Its local operator alone may approve a ticket through Desk.
    Never attach a web server or production credentials. Reconcile original receipts, stop
    on discrepancies, and publish only the fields accepted by `website/feed.mjs`.
    See [paper portfolio](../docs/paper-demo.md).

25. **Public research is opt-in and one-way.** Share the Advisor pages with a separate session and
    read-only transport. Only publish market and news data licensed for public display. The running
    service writes selected market files to a private directory. Review allowlisted research
    offline, remove personal holdings, costs, credit, contracts, orders, trades and notes, and
    preserve public evidence and price conditions. Exclude internal consultation prompts. Apply the
    hard rules and review the remaining Chinese and English research sentences with local Qwen4,
    including carried events, opinions and notes. The classifier can only suppress text. A sentence
    goes when the strict first question and the detailed second one both doubt it
    (`reviewer.INSTRUCTION`, `reviewer.SECOND`). A sentence that passes and names a price gets a
    question of its own, whether it gives away what was paid or the strike of an option already
    owned (`reviewer.OWN_PRICE`). A number needs no currency to count as a price, in figures or in
    the usual words (`reviewer.priced`). An unclear answer is a doubt. A malformed or missing one
    blocks the copy. Only a sentence that consists of whole passages the rules wrote themselves
    skips the questions (`Redactor.standard`, `prose._fixed`). Such a passage may repeat a planned
    price, time or fraction, and nothing else of the source. It may leave out when a step is due and
    point to the plan. It never gives another time, order or condition (`instructions.timely`). A
    condition the rules put in, such as "if you hold shares", holds for its own step only. The next
    step keeps the conditions the analyst gave it (`instructions.confined`). Such a condition covers
    every case the source covers. "If an order is open" would leave out one that was filled. The
    option hedge an exit closes, the take-profit orders it cancels and the orders behind a purchase
    that is called off stand in a sentence of the rules' own behind the step, which is not judged
    and is shown or hidden with it (`instructions.with_exit`, `prose._sentences`). An instruction
    that lost a step, or what a step depends on, to the rules, to the answers or to a fixed wording
    that says less than its source says so at its end (`privacy.PARTIAL`). So do the question, the
    time and the evidence an event is judged by, the trigger of a scenario and the way to verify a
    claim when they lost anything (`privacy.CRITERIA`, `privacy.ABRIDGED`, `privacy.missed`).
    `omissions.lacking` compares the steps and conditions it knows by name, and `omissions.unsaid`
    every other word. Advice for holders put anew as a whole always carries the note. In an English
    quotation from a public page "we" and "you" are whoever is quoted (`english.quotable`). The
    questions still read it. What the rules know to give away a purchase price goes whatever the
    answers are. So does a gain or a loss in figures that is not a company's, a clause that says
    whether the reader has shares, an option, an order or money, and one that opens with an earlier
    wish (`prose._stated`). A condition and what is said of holders in general stay. Where any
    passage of a report puts a price at the strike of an option someone already has, drop its line,
    event range, entry range and invalidation price, and take the number out of the prose
    (`thresholds._own_strike`, `thresholds._tied`). A price the option market gives stays, and so
    does the strike of a contract that is only proposed. Leave a refused value of a fixed field
    empty, never with a label in its place (`prose.LOOKED_UP`). Hide whatever leaned on a hidden
    sentence with it: the step whose condition or reason went, however far away, the prices that
    hold for some holders only where the words that say so went (`privacy._SCOPE`), the amount,
    price or time whose subject went, and every neighbour that is not plainly about the issuer or
    its market (`privacy.unsupported`, `privacy.stranded`, `prose.ISSUER`, `english.independent`,
    `english.speaks`). Once a fact about the account is hidden, advice in the same text stays only
    with a price, an event or a market reason of its own. The name of what is traded is none. A
    hidden clause counts as such a fact unless it plainly gives an instruction or speaks of
    something else (`privacy._of_the_account`). A wording these lists do not know is hidden, never
    kept. Only the source marks in `privacy.CITED` are left out of what the model reads. Text in any
    other bracket is prose. A hidden title gets a neutral one, never another sentence of the report.
    Never restore previously published prose that the current review removed. Stop the reviewer before translation.
    Translate reviewed phrases in both directions with a separate offline Qwen4 process. Share
    only the pinned runtime and read-only weights. Keep the source database, review decisions,
    signing key and publication directory out of the translation environment. Cache only complete
    answers that pass the checks and verify them again in the renderer. Keep approved corrections
    distinct from new model output when migrating between policies. Render in an empty Advisor
    using the reviewed archive and market files. Keep
    the delivery process separate from databases, models and broker credentials. Verify the
    dedicated signature and complete catalog before switching. Withdraw on request and expire after
    fifteen minutes. No visitor can start a model, a new analysis or a broker call. See [public
    display](../docs/paper-demo.md).
    The public record covers the full reviewed selection. Keep every report, underperformer
    and missing observation in both languages. Measure SPY over identical scheduled closes,
    separating direction, raw relative performance and actual paper account activity. Keep
    pre-tracking history separate from confirmed publications. Only the private library
    publisher records a successful site commit. Never recreate lost receipts, expose their
    fingerprints or restore details of a withdrawn report. Use cohort totals for removals.
    Bind a new forecast at first confirmation. A missing fingerprint on an existing receipt
    never becomes a forecast. Reconcile both languages and all pages before sealing. Render
    only reviewed prices and conditions, excluding strikes and ranges attached to private
    information. Stop a plan observation at replacement. A withheld successor, split ambiguity,
    missing minutes or an unresolved condition cannot establish a trade. Keep raw SIP inputs
    and comparison digests out of the public library.
