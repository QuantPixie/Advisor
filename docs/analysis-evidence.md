# What a deep analysis can see

Languages: [English](analysis-evidence.md) | [中文](zh/analysis-evidence.md)　·　[Back to the README](../README.md)

The analyst compares keeping or buying shares, waiting, and using options where appropriate. A long, deep-in-the-money call replacing 100 shares is different from buying a call on top of existing stock. The comparison uses the ask, expiry break-even, premium at risk, exercise cash, delta-equivalent shares and account exposure. The outcome table is at expiry, excludes dividends, cash interest, fees and taxes, and is not a prediction of an early exit price. Viewing another alternative does not change the plan or place an order.

* **Options:** the market adapter requests all listed expiries, strikes, calls and puts available to it, separately from the near-term trading window. Rows lacking quotes, volume, open interest or Greeks remain in the material. The receipt distinguishes pagination, permission or timeout failures from a completed listing with missing fields. Quotes over the 8% spread threshold and contracts without verified standard terms remain in the chain even though they do not qualify as replacement examples. The analyst can compare qualifying alternatives beyond the representative examples.
* **Portfolio:** the analyst gets relevant held options even without shares, their available terms, the account observation time and working equity and option orders for the symbol. A missing reading is distinct from an empty position or order book. A firm preference for a particular call is checked against the post-guardrail plan, available shares, account limits, premium at risk and quote evidence.
* **News and filings:** a manual analysis includes one representative of each material event from the preceding seven days, the stored text for each trigger, and the titles and summaries of non-noise stories from the preceding 14 days, grouped by event. A triggered SEC press release or primary filing is read up to 100,000 characters, subject to access. This does not retrieve every exhibit or an unlimited historical filing archive.
* **Fundamentals and memory:** the analyst sees the available quarterly revenue and net income history, the measured two-, three- and five-year price returns with their start dates when sufficient observations exist, and all active dossier notes. The wider-evidence setting and archive/restore rules still apply.
* **Delivery:** large inputs first move option rows to an ephemeral read-only tool, where every row remains reachable. Large recent-news and trigger-news lists also move to that tool, leaving a limited title preview, the full counts by date and links to both catalogs. The analyst can browse, filter by date, importance or phrase, or look up an exact reference. Every title, summary and source field in the original catalogs remains reachable. Stored trigger excerpts can be paged to the end by reference. Catalog budgets are 20,000 UTF-8 bytes for recent news and 40,000 for trigger news; the overall inline target is 200,000 bytes. Other material and the stage instructions remain intact. A remaining oversized input is marked, not silently truncated. Access to a row is not evidence that a model consulted it.
* **Remaining limits:** availability depends on the configured provider and subscription. Reads have time and pagination budgets; a failed broad read can fall back to an explicitly labeled cached short window. A web investigation is time-limited; eligible automatic news analyses can reuse a recent research memo. The regular event gate, trading controls and confirmations still apply.

## What changed in a story

The stock's news history shows a company timeline of the 50 most recent observations, including revisions. Select a report to inspect the source, when it was published and received, the date its claim refers to when known, and earlier coverage. Earlier imports can lack an original receipt time. Moomoo may return different excerpts of one report for different stocks. Same-time excerpts across stocks count as one version when the headline and body agree.

Open a news item to compare **Claims and revisions**, or ask the assistant about that story. The analyst can follow a triggering report back through archived company coverage beyond the 72-hour retelling window. A pay disclosure that mentions an earlier resignation can carry two entries. One shows the new salary or equity terms in the source's own words. The other can point to the resignation and a later return. For SEC 8-K Item 5.02, the analyst requests the primary filing and checks the operative section. The broad heading alone leaves the personnel or compensation question open.

The event date requires a clear date in the text. Earliest disclosure means the earliest matching publication found in the local archive. Each version also shows its own publication and receipt times. A backfill uses the saved text and original receipt time because earlier drafts and the exact arrival time of a legacy body may be unavailable. A later body, correction or retraction gets its own record. Related analysis IDs identify reports triggered by that evidence. Review flags call attention to conflicting accounts and affected judgments.

Matching uses a limited English and Chinese vocabulary, roles, names, dates, case numbers and filing periods. Check uncertain identities and missing periods against the originals. Source counts combine recognizable wire attributions, shared links and identical bodies. Undetected copies can still inflate the estimate.

The offline examples in `tests/test_fact_history.py` use fictional events. Run `uv run python -m pytest tests/test_fact_history.py` to check archive backfill, point-in-time reads, bilingual coverage, filing changes, source attribution and version history.

## Verification records and access limits

**Option chain, December 8, 2026 at 20:39 New York time.** An Alpaca OPRA reading for NVDA returned
4,780 contracts across 26 expiries from December 9, 2026 through January 19, 2029. Of these, 4,117
had two-sided quotes, 2,669 had delta and 3,460 had open interest. The comparison filter then in
effect selected 89 before any account checks. The serialized chain alone took 1,597,772 bytes and
went through the attachment tool. The final row read back matched every field of the source row.
This single observation establishes neither ongoing availability nor a recommendation. Moomoo
pagination and permission failures were tested with mock responses only.

**News pagination, December 8, 2026, New York time.** With synthetic material and the actual OpenCodex
and Claude Code interfaces, research and analysis models reached page 4 of recent news, page 2 of
trigger news and page 3 of one story. Both random codes placed only on later pages came back
correctly. Replaying that day's saved NVDA manual analysis reduced inline material from about 980 KB
to 40 KB while retaining 1,873 recent stories and 538 trigger events in the two catalogs. These sizes
exclude material returned by the tools.

**Chain coverage.** The broad read has 90 seconds. Alpaca paginates snapshots and contracts
separately, up to 300 and 60 pages respectively. Snapshots have no far-expiry cutoff. The contract
query runs through year-end 20 years ahead to avoid the provider's default cutoff next weekend.
Moomoo allows up to 60 expiry queries and 150 quote batches here. Reaching a page or quote budget
marks coverage incomplete. Listed contracts remain visible even without quotes. A timeout can
return a cached near-term window with its scope and original timestamp. Quotes come from successive
snapshots. The report retains coverage and comparison quotes, while the full chain is temporary.

**Research limits.** Eligible automatic news and price-move analyses may reuse a web memo up to
six hours old. Manual deep analysis skips that shortcut. Web research gets up to 360 seconds and
the prompt asks for at most ten searches. Each run allows up to 12 page reads of 90 seconds each,
with up to 3 MB downloaded and 100,000 characters passed to the reading model per page. An interrupted
run retains up to 12,000 characters of leads in total. These limits apply to web research. A model
may still refuse an oversized input after the option chain and news have moved to tools. The model
gets calculated price statistics in place of five years of daily bars. Short-term option summaries
have separate time and strike windows. The SEC index covers up to 400 filings and the recent 8-K
list up to 40. Earlier disclosures can fall outside both lists.

## Checks before publication

Before publishing a new advisory, the service checks the draft against a fresh account observation. The same option ticket rules used by the dashboard check the proposed contracts; account eligibility for the next regular session is not a live fill or an authorization. Advisor checks the same draft against the original and refreshed account readings. If both agree on restrictions, affordable whole lots per tranche and whether a long call can come first, the original figures stand. Otherwise the previous plan stays in force and Advisor explains what changed. A failed or empty reading is never answered by an earlier one. The prose quotes balances as rounded figures from when the plan was made. An unaffordable or oversized position may be discussed as an alternative with explicit conditions. An independent, tool-free reviewer reads the draft, its exit conditions, the account limits (including the reader's risk budget and position ceiling) and sized entries, looking for recommendations that contradict those facts or give opposite instructions for the same situation. An event's outcomes are judged in the order listed, and the rules put an outcome that sells or takes back buys ahead of one that buys; the first outcome whose evidence is established counts, and one before it that can be neither established nor ruled out leaves the event unclear, which sends nothing and asks the reader. Two outcomes whose wording overlaps, or a report none of them fits, are therefore not defects the reviewer looks for. A finding that text alone can fix is corrected field by field, leaving every other byte as it was; a finding that needs a price, a step or a choice changed rewrites the affected part using the original research and the remaining per-part attempts (one extra correction call without new research if a part used all three). Each later review rechecks the earlier findings and the fields changed since. There are at most three reviews, and each after the first must find fewer problems than the one before. If problems remain, the existing plan stays in force and no new plan is made; the last draft and the problems still found in it are shown on the stock's page for reference until an analysis is saved. Viewing an older report does not rerun these checks.
