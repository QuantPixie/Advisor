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
    See [paper portfolio](../docs/paper-demo.md).

25. **Public research is opt-in and one-way.** Share the Advisor pages with a separate
    session and read-only transport. Only publish market and news data licensed for public
    display. The running service writes selected market files to a private directory. Review
    allowlisted research offline, remove personal holdings, costs, credit, contracts, orders,
    trades and notes, and preserve public evidence and price conditions. The review reads
    Chinese, so leave out any report with English prose in it (`reports.in_english`). The local
    classifier may only suppress text. Render in an empty Advisor using the reviewed archive
    and market files. Keep the delivery process separate from databases, models and broker
    credentials.
    Verify the dedicated signature and complete catalog before switching. Withdraw on request
    and expire after fifteen minutes. No visitor can start a model, a new analysis or a broker
    call. See [public display](../docs/paper-demo.md).
