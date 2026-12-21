# Event Sniper

[中文](zh/event-sniper.md) · [Dashboard](dashboard.md) · [Order authorization](orders.md#event-sniper)

**Start with monitoring to follow an event.** Try asking the assistant, “Watch the next US CPI release. Use the official bulletin and fast news screening, check the web if prices jump and cap this monitor at 30 cents a day.” The proposal shows the available sources, estimated delays, costs and duration. Apply the proposal to start. A temporary monitor can follow a public event without a ticker.

## Getting started

1. Open **Settings → Event monitoring**. The main switch starts off. With automatic tracking on, the planner can combine sources for pending events of current plans within the budget. Existing market checks and order receipts keep their own rules. Apply any separate proposal from the assistant to start or change a monitor.
2. Open **Event Sniper** to see the shared budget, plan events and temporary monitors. You can also start from a pending event on a stock. Adjust the methods, public query, interval, move thresholds, days and individual cap. Review the estimate and unavailable sources before saving. The search service receives the public query. Keep account details, order terms and secrets out of it.
3. Expand a row to inspect the latest results, next scheduled read and recent leads. Pause and resume individual monitors here. Automatic tracking respects pauses. Replacing a plan, resolving an event or reaching expiry ends the associated coverage. A temporary monitor runs independently for 1–120 days, with a 14-day default.

**When will you hear from a monitor?** A regular alert goes out when a company, agency, court or exchange publishes a new original, a page you chose changes, or fast screening finds a clear development for a temporary monitor you added. Each stock gets at most one such alert every ten minutes. Price and volume moves, ordinary news leads, limits and source failures stay on the Event Sniper page. Order and authorization notices continue as usual.

When enabled, fast screening checks candidate headlines from news feeds and Google News searches against each event separately. Clearly unrelated or repeated headlines only count toward the filtered total. Daily cleanup removes filtered records older than three days. If the model is unsure or unavailable, only titles with event-specific terms can become leads. An explicit “unclear” answer starts no further research. The newsroom continues to process reports as usual.

![Sources and estimated costs for an example in the demo account](images/events-en.png)

[See the cost preview on a phone](images/events-phone-en.png)

## Timing and daily cost

The table gives approximate scheduling and processing times for one topic on a working connection. Push timing starts on receipt, polling when an upstream source makes an item public. Publication, indexing, queues, interruptions, holidays and rate limits can add delays. Allow more time for a reading, broker review and any fill. Prices cover incremental calls. Existing subscriptions are separate.

| Method | Usual response or interval | Around a release or after a lead | Estimated extra cost per day |
| --- | --- | --- | --- |
| Connected news | About 1–3 seconds after receipt | Existing push or polling, with collection time for polls | $0 |
| Fast screening | About 0.2–1 additional second | Checks multiple events against a report together | About $0.042 for 1,000 reports at 1,000 input tokens each |
| SEC filings and exhibits | Every 60 seconds | Every 2 seconds, sharing an issuer directory read | $0 |
| Supported company sites | Every 60 seconds | Every 10 seconds | $0 |
| BLS, BEA, Federal Reserve and BIS | Every 120 seconds | Every 10 seconds | $0 |
| Public court docket | Every 300 seconds | Every 60 seconds for verifiable US District of Rhode Island docket numbers | $0 |
| Public page changes | Every 120 seconds | Every 15 seconds, first read sets a baseline | $0 |
| Nasdaq halts | About 1–2 minutes | [One check per minute](https://classic.nasdaqtrader.com/Trader.aspx?id=TradeHaltRSS) | $0 |
| Price and volume moves | About 2–10 seconds after a usable window forms | Allow up to 120 more seconds for the next trade if quotes are inconclusive | $0 plus any research |
| Google News | Every 30 minutes by default, normally at least 15 minutes apart | Every minute near publication, extra checks on a lead | $0 |
| Optional Brave Search | Every 30 minutes by default plus about 2–10 seconds to process | Every 10–15 seconds near publication, up to four additional checks on a lead | About $0.24 normally, $0.48 at 15 minutes, up to $0.02 extra per burst |
| Subscription research | Allow 30–120 seconds after a lead | Up to 12 sessions per day across all events, with link checks | Uses existing subscription quota |

A scheduled release speeds up checks for ten minutes on either side. A review time cannot establish publication. A lead can start extra searches at 0, 30, 90 and 180 seconds with a ten-minute cooldown, subject to shared rate limits and budget. Indexing delays, sparse quotes, undated pages, paywalls and secondhand reports can all hide an event. A search with no findings cannot rule it out.

**How are moves checked?** Default thresholds are 1.5% in one minute, 3% in five minutes or four times normal volume for the time of day. Higher volatility can raise price thresholds. The monitor keeps the last trade each second and uses the median of the last three trades in the five minutes before the window starts. After more than 315 seconds without a trade in regular hours, the first trade back is compared with prices before the pause.

Both bid and ask must reach the threshold in the same direction to confirm a move. If both fall short, the trade is discarded. If quotes are missing or inconclusive, the next trade must retain at least 75% of the move within 120 seconds and still meet the threshold. A stock move in line with the market is recorded without further research. Missing comparisons are flagged. A daily move large enough to suggest a split or reverse split suspends the volume check.

## Spending controls

- Paid calls and subscription research each have a switch, both off initially. All new monitoring shares a $0–5 limit per New York calendar day. Screening gets 10%, regular search 40%, extra searches 30% and evidence checks for new signed events 20%. At $5 the limits are $0.50, $2, $1.50 and $1 respectively. Pools cannot borrow from one another. A monitor defaults to $0.60 per day within these limits.
- Shared requests count once. Fast screening uses the last seven days of first-version news volume, or 160 reports a day without a sample. The illustration uses [Liquid's d1.3-ultra input price](https://www.liquid.ai/pricing). With `ADVISOR_BRAVE_API_KEY` or a key saved in Settings, search reserves [Brave Search's listed price](https://api-dashboard.search.brave.com/app/plans?tab=normal) of $0.005 per request before credits. Without a key, Google News can run when enabled.
- The local ledger reserves before sending and releases any difference on receipt. Timeouts and missing or uncertain usage keep the reservation, including across restarts. The dashboard separates estimated charges, outstanding reservations, remaining budget and the regular forecast. Existing subscriptions, ordinary research and previous authorizations are outside this incremental budget. The provider's invoice determines actual charges.
- A monitor's status identifies which daily limit it reached, whether the 12 subscription checks, the overall budget, its own cap or the category allowance. Limits reset at midnight in New York. Free sources keep running. Duplicate requests share the original reservation and do not trigger a limit notice on their own.
- Subscription checks require a verifiable direct OpenCodex subscription. They stop if that route is unavailable. They cannot fall back to a metered model. Web checks use public HTTPS pages. The monitor does not archive search result lists or links guessed by a model.
- For public search only, a timeout, overload or connection failure can send the same query to the other subscription once. Both attempts count toward the 12-session daily limit and share a 100-second deadline. Only links supported by a completed search are kept. Set a separate fallback effort or turn off the retry in Models. Checks of signed evidence stay on the model you confirmed.

## When orders are possible

**Orders require separate authorization.** A price move, search snippet, screening decision, page change or rehearsal sample cannot send an order. Review the evidence, checklist, limit order for each outcome, sessions and expiry on the stock's plan. Sign separately for each stock. [Existing SEC and RTPR authorizations](orders.md#event-sniper) keep their original terms.

- New primary sources can include a supported corporate release, a timestamped official bulletin, an identified issuer’s original 8-K or a separately signed EX-99.1. Only the selected source qualifies. Publication must follow signing and fall in an allowed trading session. Discovery must be within 90 seconds, with a default 180 seconds from publication for judgment and pre-submission checks.
- Two-report confirmation has its own switch. Only original, full-text reports by supported publisher groups from connected feeds can qualify. Two independent publishers must each directly confirm the same fact within five minutes of the first report. Each report must pass both readings, plus checks for independence and direct quotations. Syndication, anonymous claims, conflicts, missing bodies and revisions can block a trigger. The overall deadline starts with the first publication, defaults to 300 seconds and can reach 600 seconds. This never extends the gap between reports.
- For several stocks affected by one event the preview lists their order and sums the largest possible buy for each without crediting sales. Stocks sharing evidence still have separate readings and signatures. Orders go in sequence. A failure, unknown receipt, pending app approval or changed authorization stops subsequent submissions. Reconciliation follows the original receipt and never resends.
- Pausing one monitor pauses its leads. Turning off the main switch voids authorizations for the new evidence channels. Revoking a grant cannot withdraw an order already sent. There is no catch-up trigger for material missed over a restart. See [verification limits](limits.md#event-sniper).
