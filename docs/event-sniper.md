# Event Sniper

[中文](zh/event-sniper.md) · [Dashboard](dashboard.md) · [Order authorization](orders.md#event-sniper)

**Start with monitoring to follow an event.** Try asking the assistant, “Watch the next US CPI release. Use the official bulletin and fast news screening, check the web if a stock jumps and cap this monitor at 30 cents a day.” The proposal shows the available sources, estimated delays, costs and duration. Apply the proposal to start. A temporary monitor can follow a public event without a ticker.

## Getting started

1. Open **Settings → Event monitoring**. The main switch starts off. With automatic tracking on, the planner can combine sources for pending events of current plans within the budget. Existing market checks and order receipts keep their own rules. Apply any separate proposal from the assistant to start or change a monitor.
2. Open **Event Sniper** to see the shared budget, plan events and temporary monitors. You can also start from a pending event on a stock. Adjust the methods, public query, interval, move thresholds, days and individual cap. Review the estimate and unavailable sources before saving. The search service receives the public query. Keep account details, order terms and secrets out of it.
3. Four tiles sit at the top. **Watching** counts events, stocks and signed authorizations. **Found today** adds how many findings were checked against plans. **Today's spend** shows web checks used and reserved, and opens the budget details. **Sources** shows whether every source is healthy. Below them come **Recent findings** and the list of monitors under **Watching**. When something needs your decision, it is listed ahead of both. Expand a monitor for its latest results and next scheduled read, or to pause and resume it. Automatic tracking respects pauses. Replacing a plan, resolving an event or reaching expiry ends the associated coverage. A temporary monitor runs independently for 1–120 days, with a 14-day default.

Recent findings go back seven days. Reports of the same story are merged, and each shows where it stands, such as **Checking the plan**, **Plan unchanged**, **Plan advanced**, **Reassessing the plan**, **Web checks in progress** or **Sent for source review**. A source that has been down for two minutes is listed under **Sources**, with the stocks affected, the start time, the next retry and the sources used instead.

When enabled, fast screening checks candidate headlines from news feeds and Google News searches against each event separately. Clearly unrelated or repeated headlines count as **filtered out**. Open the count to see today's. Daily cleanup removes records older than three days. If the model is unsure or unavailable, only titles with event-specific terms can become leads. The newsroom continues to process reports as usual.

A search also returns pages that are not reports. Home pages, quote pages, calendars and definitions of a term are filtered out without asking the model, and you can see them under **filtered out**. Every other result with a word of the event or the company's name goes to the model.

If the model is unsure about a search result or unavailable, the result becomes a lead only when its title has a term from the event. A common word such as “earnings” or “results” counts only when the article also names the company. A headline that only reports a price move does not become a lead this way. Neither does an article about an economic release published before its scheduled time.

Automatic monitors search in English because most coverage is in English. The planner supplies the query. If it does not, the system combines the company's everyday name with a few words about the event. Such a query contains no number from your plan other than a fiscal quarter or a court case number. Queries of existing automatic monitors are updated in place. A monitor you created or edited keeps your query. A search reads the first 12 results and, for a company event, up to 12 more whose titles name the company. Events that only wait for a price are not monitored for news.

## What happens to a finding

Only a finding confirmed to concern the event goes further. Fast screening can confirm it with a clear “yes”. If screening is unavailable, a title with event-specific terms also counts when it comes from a source followed for that event (a company site, an agency bulletin or a page you chose). Uncertain findings and pages without a verifiable publication time stay on the Event Sniper page.

| Event | After confirmation |
| --- | --- |
| An event in a plan | The finding enters the news library and a small model checks it against the current plan. The answer is no change, move to the next step or reanalyze, shown beside the finding. Important news from your own feeds goes straight to the usual analysis |
| An event checked against original documents, such as earnings, economic data or court filings | The check of the original starts early. The finding is not evidence and does not settle the outcome |
| A monitor you added yourself | You are alerted once, at the first confirmed development. Later reports stay on the Event Sniper page. A relevant change on the page you chose for it counts even without a publication time |

If the small model gives no answer, an important finding has the plan analyzed again. Any other stays on the page as a lead and leaves the plan as it is.

If a publisher revises a report while it is being checked, the answer does not count for the new text. The new text is judged again and has a check of its own.

**Can a finding affect orders I have authorized?** A finding alone never ends an order you confirmed.

- For an event with a pre-authorized order or a signed disclosure authorization, findings are only recorded. The event is judged on its original conditions when due. For a pre-authorized order, that judgment leaves out news that only the monitors found.
- When another event in the plan has one, ordinary findings are likewise only recorded, and only important ones are checked against the plan. If following a finding would end an order you pre-authorized, the plan is analyzed again first, outside the daily analysis limit.
- News from your own feeds, SEC filings included, always keeps its existing rule and can move the plan at once, whether or not monitoring found the same report. You are alerted immediately if that voids a pre-authorization. If a feed brings important news about the stock while a finding has the plan being analyzed again, that news is checked against the plan by itself after its usual wait (90 seconds by default), without waiting for the analysis to finish.

## When you are alerted

Nothing is sent unless there is something for you to decide. Monitoring and document reviews alert you only in these cases.

- A monitor you added has its first confirmed development. The per-stock cooldown does not apply. Quiet hours and mutes do.
- Trading halts in a stock where you have an open or pre-authorized order, once per halt. The price may gap when trading resumes, so change or cancel the order first if needed.
- The plan moves to its next step and the actions change, or a pre-authorization is voided as a result. If the plan simply continues and only a pending event is affected, this goes in the record and the plan.
- A review of the original document reaches a result. If evidence is insufficient, you get one alert after all automatic checks have ended and only if the plan still needs the answer. It asks you to fill it in on the plan chart.
- A source needed by a signed disclosure authorization has been unreadable for 10 minutes, or for 2 minutes when the scheduled release is within 10 minutes. You get one alert per outage and none on recovery.

Orders and pre-authorizations that are sent, fail or are voided still alert you at once. Price and volume moves, news leads, limits reached and source problems appear only on the Event Sniper page and in the figures on the [Team page](team.md).

![The Event Sniper page, with made-up stocks, findings and amounts](images/events-en.png)

[See the cost preview on a phone while adjusting a monitor](images/events-phone-en.png)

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
| Web checks | Allow 30–120 seconds after a stock's own move or a halt, plus any queue | 12 per day in all, normally up to 2 per stock | Uses existing subscription quota |

A scheduled release speeds up checks for ten minutes on either side. A review time cannot establish publication. A lead can start extra news searches at 0, 30, 90 and 180 seconds with a ten-minute cooldown, subject to shared rate limits and budget. Indexing delays, sparse quotes, undated pages, paywalls and secondhand reports can all hide an event. A search with no findings cannot rule it out.

**How are moves checked?** Default thresholds are 1.5% in one minute, 3% in five minutes or four times normal volume for the time of day. Higher volatility can raise price thresholds. The monitor keeps the last trade each second and uses the median of the last three trades in the five minutes before the window starts. After more than 315 seconds without a trade in regular hours, the first trade back is compared with prices before the pause.

Both bid and ask must reach the threshold in the same direction to confirm a move. If both fall short, the trade is discarded. If quotes are missing or inconclusive, the next trade must retain at least 75% of the move within 120 seconds and still meet the threshold. A stock move in line with the market is recorded without a web check. Missing comparisons are flagged. A daily move large enough to suggest a split or reverse split suspends the volume check.

**When does a web check run?** Once when a stock moves on its own or is halted, to look for what was just published behind the change. Moves in line with the market, volume spikes and news leads do not start it. Neither does a move seen only in trades and not confirmed by quotes. A check gives up its place if earlier ones have not finished within 10 minutes. Pages found are read again by the system. Those with a publication time enter the news library. Important ones are also checked against the stock's plan, even when they concern none of its events. The result is noted beside the move or halt, including when nothing is found or a limit is reached.

## Spending controls

- Paid calls and web checks each have a switch, both off initially. All new monitoring shares a $0–5 limit per New York calendar day. Screening gets 10%, regular search 40%, extra searches 30% and evidence checks for new signed events 20%. At $5 the limits are $0.50, $2, $1.50 and $1 respectively. Pools cannot borrow from one another. A monitor defaults to $0.60 per day within these limits.
- Shared requests count once. Fast screening uses the last seven days of first-version news volume, or 160 reports a day without a sample. The illustration uses [Liquid's d1.3-ultra input price](https://www.liquid.ai/pricing). With `ADVISOR_BRAVE_API_KEY` or a key saved in Settings, search reserves [Brave Search's listed price](https://api-dashboard.search.brave.com/app/plans?tab=normal) of $0.005 per request before credits. Without a key, Google News can run when enabled.
- The local ledger reserves before sending and releases any difference on receipt. Timeouts and missing or uncertain usage keep the reservation, including across restarts. The dashboard separates estimated charges, outstanding reservations, remaining budget and the regular forecast. Existing subscriptions, ordinary research and previous authorizations are outside this incremental budget. The provider's invoice determines actual charges.
- Web checks are limited to 12 a day and 2 per stock. When an event has a signed disclosure authorization or is due that day, 4 of the 12 are held for such events, and the per-stock limit does not apply to them.
- A monitor's status identifies which daily limit it reached, whether web checks, the overall budget, its own cap or the category allowance. Limits reset at midnight in New York. Free sources keep running. Duplicate requests share the original reservation and do not trigger a limit notice on their own.
- Web checks require a verifiable direct OpenCodex subscription. They stop if that route is unavailable and cannot fall back to a metered model. They use public HTTPS pages. The monitor does not archive search result lists or links guessed by a model.
- After a timeout, overload or connection failure, a web check can send the same query to the other subscription once. Both attempts count toward the limits and share a 100-second deadline. Only links supported by a completed search are kept. Set a separate fallback effort or turn off the retry in Models. Checks of signed evidence stay on the model you confirmed.

## When orders are possible

**Orders require separate authorization.** A price move, search snippet, screening decision, page change or rehearsal sample cannot send an order. Review the evidence, checklist, limit order for each outcome, sessions and expiry on the stock's plan. Sign separately for each stock. [Existing SEC and RTPR authorizations](orders.md#event-sniper) keep their original terms.

- New primary sources can include a supported corporate release, a timestamped official bulletin, an identified issuer’s original 8-K or a separately signed EX-99.1. Only the selected source qualifies. Publication must follow signing and fall in an allowed trading session. Discovery must be within 90 seconds, with a default 180 seconds from publication for judgment and pre-submission checks.
- Two-report confirmation has its own switch. Only original, full-text reports by supported publisher groups from connected feeds can qualify. Two independent publishers must each directly confirm the same fact within five minutes of the first report. Each report must pass both readings, plus checks for independence and direct quotations. Syndication, anonymous claims, conflicts, missing bodies and revisions can block a trigger. The overall deadline starts with the first publication, defaults to 300 seconds and can reach 600 seconds. This never extends the gap between reports.
- For several stocks affected by one event the preview lists their order and sums the largest possible buy for each without crediting sales. Stocks sharing evidence still have separate readings and signatures. Orders go in sequence. A failure, unknown receipt, pending app approval or changed authorization stops subsequent submissions. Reconciliation follows the original receipt and never resends.
- Pausing one monitor pauses its leads. Turning off the main switch voids authorizations for the new evidence channels. Revoking a grant cannot withdraw an order already sent. There is no catch-up trigger for material missed over a restart. See [verification limits](limits.md#event-sniper).

## Local notice delays

Open **Event Sniper → Local notice delays** for this week and the previous seven weeks. The redacted JSON download contains only the reporting time, zone, unit and grouped figures. It excludes symbols, links, text and account information. Downloading does not publish anything. Measurement begins after the update. **The 90-second limit applies to certain authorizations. Check local observations for actual delays.**

- Weeks start on Monday by first detection in New York. This week ends today. Publication time determines the session. Weekdays start with premarket at 04:00, regular hours at 09:30 and after-hours at 16:00. From 20:00 through the night and on weekends the market counts as closed. Common early closes use 13:00. The reporting clock lacks a full exchange holiday calendar.
- Discovery runs from official acceptance or publication to first local receipt. Reading runs from that same start to the first definite judgment. Each document ID counts once per source. Different paths may record the same document separately, so adding rows does not give a unique total. The median averages the two middle values for even samples. P95 is item ⌈0.95 × count⌉ in ascending order. Both are in seconds. Treat fewer than 20 observations as descriptive only.
- SEC filings use the first plan check or analysis. Company sites, agency notices, exhibits, courts and chosen pages may only get a relevance judgment. Signed sources are separate. They use the first definite fast outcome, with agreement required for a bundle. This says nothing about order submission or fills. Reading counts require valid endpoints. Notices without a definite judgment still count toward discovery.
- Notices published before startup or before a stock joined the watchlist count as backfills. For a shared notice, one stock already on the list at publication suffices. Missing watchlist times count as backfills with a separate count. Market-wide monitors use startup alone. Missing, unzoned or future publication times contribute counts only. Ordinary news, search results, halts and price moves are excluded. Notices outside monitoring cannot be inferred. Coverage and judgment tasks vary, so the figures cannot compare accuracy.

### Manual checks for wrong and missing results

Enumerate eligible notices independently from public registers by source, day and session. Set the criteria and deadline in advance. Aim for at least 50 notices. The [blank template](notice-review.csv) contains no reviewed samples. Make a private copy. Enter one public HTTPS document URL per row without query parameters, the verified outcome, the system outcome by the deadline, reviewer, review date (YYYY-MM-DD) and example flag. Use the same labels for both outcomes and `MISSING` for no answer by the deadline. Mark actual reviews `no` and examples `yes`.

From the repository root run `uv run --offline --no-sync python tests/support/notice_review.py /path/to/review.csv`. Examples are excluded and duplicate links rejected. Wrong outcomes are measured among answered notices. Misses are measured among all eligible notices, including undetected notices and unanswered ones at the deadline. Both use Wilson 95% intervals, absent at zero denominator. These intervals cannot account for selection bias or dependence. The tool emits only totals and intervals with review dates. Keep the raw file local.
