# Public paper portfolio

[中文](zh/paper-demo.md) · [Back to the README](../README.md) · [Open the portfolio](https://quantpixie.com/demo/)

Anyone can view the shortlist, targets, positions, returns, decisions and fills. An empty account can be a deliberate choice. A 0% target is a name under observation. Assistant, reanalysis and account controls offer the [tutorial](https://quantpixie.com/demo/guide/) and the download. You do not need an account to view it.

The regular Advisor service, the fictional local demo started with `ADVISOR_DEMO=1` and this operator are separate programs. Neither a branch checkout nor a visit to the site enables trading. Only the isolated operator in `paper_demo/` can approve its own simulated tickets. It is excluded from the desktop wheel. Live Advisor orders still require the reader’s confirmation.

The demo's overview opens with the plans that call for a trade: the event, how likely each result is and what it would have you do, one click from the plan. When no plan calls for a trade, the next events take their place. When the paper account holds nothing, the page states its last decision and the published target weights. Position sizing in a plan starts folded. While content is under review the notice takes one line, and opens to show when each part was updated.

## Read-only prices, news and analysis

Open [a stock page](https://quantpixie.com/demo/#/stock/NVDA) to change candle intervals, include extended hours, add indicators, inspect event branches and follow citations back to the news. The website uses the same pages and chart components as Advisor. It follows NVDA, AAPL and TSLA, with SPY as the benchmark. This list is independent of account activity. Removing a stock from the watchlist removes it from the display on synchronization. Prices, history and options come from the running product. Only publish news and market data authorized for display to site visitors.

Each report retains its date, stance, rationale, scenarios, evidence, price conditions and guidance for holders and non-holders. Personal capital, positions, contracts, costs, orders, trades and notes are removed before publication. Some instructions become conditional, such as “if held”. Permissions and settings use an isolated installation’s defaults. All visible holdings, returns and fills are from a dedicated paper account. Visitors cannot initiate a conversation, run a new analysis, change settings or trade.

Use the sidebar to switch between [English](https://quantpixie.com/demo/#/stock/NVDA) and [简体中文](https://quantpixie.com/zh/demo/#/stock/NVDA) on the same page. Both show the same prices, candles, report IDs and references. News details offer **Show original** when a translated title or excerpt is available. The original and translated excerpts are both public. Model translations can change meaning. Check the source before relying on a number or a condition.

## Public track record

On the [track record](https://quantpixie.com/demo/#/results), choose 5, 20 or 60 sessions and optionally a stock. **Trailed SPY** shows every negative difference. **Wrong direction** shows incorrect calls. Select the stock and time to open the corresponding report. Filtering the list by outcome leaves the comparison totals intact.

- **After publication** starts at the first acknowledgement the publisher received from the site. Reports written after tracking began wait for a receipt. Confirmation appears in the next verified edition. Multiple calls with the same stock, second and stance stay pending if they cannot be distinguished reliably. **Historical review** starts when the report was written. It cannot establish that the report was visible then. Without receipts all reports belong to this group.
- Start at the first scheduled NYSE close strictly after the reference time and compare it with the close 5, 20 or 60 sessions later. An acknowledgement at the close starts at the next session's close. The calendar uses New York time, including scheduled holidays and early closes. Only previous days count. Future windows stay pending. Missing prices, incomplete daily series and unexpected closures leave gaps. Dates never shift to fill them.
- Subtract SPY's return on the same dates from the stock return in percentage points. Each series uses its own provider's adjustments. Compare before rounding. A bullish call needs outperformance and a bearish call needs underperformance. Neutral calls and ties have no directional verdict. A stock up 2% against a 3% SPY gain trails by one percentage point. An avoid call in that case is directionally correct.
- Each visible report counts once. Mean differences are shown separately for bullish, neutral and bearish calls. Consecutive like views on one stock count as one run while keeping every observation. Windows can overlap. Withdrawn reports lose their detail. With receipts, each group retains counts of removed reports, those with a published comparison and those that trailed SPY at the last comparable reading. These totals cover all stocks in that group regardless of the stock filter.

This covers the authorized public selection only. It cannot establish the performance of private watches, one-off AI suggestions or all strategies. There are no assumed fills, costs, slippage or cash weights. See the separate paper account on the overview for profit and loss and fills.

The [five-session forecast](relative-outlook.md) keeps a separate denominator and includes abstentions in probability scores. Count every report or compare one vote per stock and window. In a batch, order reports by writing time. Open the report for the entry conditions, observed price touches and replacement timeline. A withheld successor makes the earlier plan's observation uncertain.

### Record first publication

For an upgrade, install the site checks, offline review, renderer and publisher before enabling the new analysis schema. A first receipt now binds the six forecast numbers and the evidence-update flag when present. Earlier receipts remain readable. A report acknowledged without this fingerprint cannot acquire a forecast later. Changing or removing a bound forecast blocks publication. Preserve the receipt log and roll back only to a reader that accepts the optional `predictions` map.

The opted-in display can keep a local `observations.json` for the past 42 calendar days of settled regular minutes, raw closes and split checks. This requires the same verified Alpaca SIP market and history source with display rights. A missing or incompatible capture leaves observations unknown. Keep raw minutes outside the signed library.

Historical review works by default. For forward tracking, update the site's catalog checks and read-only pages first, followed by the offline renderer and library publisher. Check that display rights cover the benchmark and historical prices. Choose a new private `$RECEIPTS` path outside the market, display, signing key and database directories. Run this once in the isolated environment described below.

```sh
uv run --offline --no-sync python -m public_research.build --licensed-display init-receipts --receipts "$RECEIPTS"
```

This creates a 0700 directory and a 0600 `confirmed.json`. Give write access to the library publisher alone and mount it read-only in the renderer. Add `--receipts "$RECEIPTS"` to **both** the `render` or `prepare` command below (including filtered reruns) and `delivery library`. Generate the matching edition before starting its publisher. The market publisher, translator, reviewer and website do not need this directory.

Only a successful site commit records report fingerprints, first acknowledgements and the most recent comparable result category for each horizon. A failure or timeout supplies no timestamp. A subsequent acknowledgement dates from actual receipt. Back up the log separately, preserving ownership and modes. If it is missing, damaged or inconsistent with the configuration, stop updates, restore the latest matching complete backup, render and publish again, then verify the start date, confirmations and underperformer counts. Never reinitialize to reset tracking. A rollback must preserve the log and use a compatible version. The site refuses a direct downgrade to untracked data. Withdraw as described below if necessary. Do not infer lost timestamps.

Both languages share the same record, sealed with the corresponding reports. More than 1,024 observations are loaded in parts. Comparison requires all parts from one edition. An older catalog without the record shows it as unavailable.

## Operating the display

The feature is off by default. To run your own site, set the destination in `public_research/delivery.py`, Worker host checks and routes to a host you control. Use a separate Ed25519 key pair. Store the raw 32-byte private key in a file with mode 0600. Configure `VERIFY_VIEW` with only the Base64 representation of the raw public key and set `VIEW_DISTRIBUTION` to `licensed` on the Worker. The paper and legacy summary keys have no permission to publish full reports.

1. Set `ADVISOR_DISPLAY_DIR` on the running Advisor to a private `$MARKET` directory with mode 0700 outside the web root. This reuses quotes, stream updates and cached chart data. Give the web server no path to the running Advisor, broker or original database.
2. Mount the database, WAL, SHM and local model read-only in the offline review namespace. Copy only allowlisted fields and omit consultation prompts. Rules remove personal details. Common steps that involve a holding, an order or an option are replaced with fixed conditional wording. It keeps the time a step is due. Where that time would show when an option expires, it says only that the plan sets it. It never gives a time that the original does not have. Where an exit also closes an option hedge or cancels a take-profit order, or where buy orders are still open for a purchase that is called off, a fixed sentence behind the step says so, and the two are shown or hidden together. A condition added this way, such as "if you hold shares", applies only to its own step. An instruction ends with a note that some steps are withheld if one of its steps, or a condition of one, was hidden or is missing from the fixed wording. Advice for holders that is replaced as a whole always carries this note. The question, time and evidence an event is judged by, the trigger of a scenario and the way to verify a claim carry a note that some conditions are withheld when any part of them is. A word of the original that the fixed wording does not account for brings the note as well. Other text, such as a summary or a reason, has no such note. In an English passage quoted from a public page, "we" and "you" are read as the words of whoever is quoted, and the classifier still checks the passage. A local Qwen4-35B-A3B classifier checks the remaining Chinese and English research sentences, including carried events, opinions and background notes. It can only suppress text. A sentence made of that fixed wording alone is not checked again. Whatever the classifier says, a sentence is hidden if the rules recognize what was paid, a gain or a loss in figures that is not a company's, what the reader once planned or wished, or whether shares, an option, an order or cash are held. Conditions and statements about holders in general stay. Where the rules recognize the strike of an option that is already held in any passage of a report, the line, the event range and the number are removed.

   The classifier answers PRIVATE or PUBLIC, and only the probabilities of that one word are read. The first question is strict. Where PRIVATE reaches 20% of the two, a longer question follows that explains what is advice and what is a fact about the account. The sentence is hidden if PRIVATE reaches 20% again. A sentence that passes and names a price or a percentage gets a third question, whether it gives away what was paid, a break-even price or the strike of an option already owned. A number without a currency counts as a price, in figures or in the usual words, unless it reads as a date, a time or, in Chinese, a quantity. The classifier seldom hesitates over that one, so 2% is enough to hide the sentence. An unclear answer counts as PRIVATE, and so does a length of more than 1,400 bytes. This still removes some advice that was meant for anyone. A malformed or missing answer stops the copy. Sentences are asked one at a time, because sentences that share a batch change each other's probabilities.

   Text that depended on a hidden sentence is hidden with it. An instruction goes when its condition or its reason goes, even if a sentence about the company stands between them. Prices and shares go when the words that say whom they are meant for go. Once a fact about the account has been hidden, advice in the same text stays only with its own price, event or market reason. The name of the stock is no reason. An amount, a price or a time goes when it no longer says what it belongs to. A sentence next to a hidden one stays only if it plainly describes the company or its market. A report whose title is hidden gets a neutral one. A link is left out when its address describes a holding, an account or an order. The rules and the classifier can both miss a wording they have not seen, so keep checking samples of what is published. The cache holds only digests and scores. A visitor cannot trigger inference.

   Set `$MODEL` to a separate directory with the three `model/Qwen4-35B-A3B-Q4_K_M-0000{1,2,3}-of-00003.gguf` shards, `run/llama-b13699/llama-server` and the matching `run/cudart-llama-b13699-bin-ubuntu-cuda-12.8-x64` libraries. Verify downloads before mounting them. The review process starts the server on a private Unix socket for cache misses and releases it before translation. Keep the approved cache private and separate from the translation cache. Allow extra time for the first review of an archive.
3. Before publication, check the final titles, alerts, reports and plans for transaction details. A failed check blocks the batch. Give the renderer read-only access to the reviewed DB and market files. It renders in a disposable directory. The tape only needs market files. Run review, render and tape in separate network namespaces without external routes, each with a clean environment. Create separate cache, review and display directories, each with mode 0700.
4. Only mount the sealed `$VIEW` directory and its private signing key read-only for the two network publishers. Exclude databases, models, review caches and account configuration. Run the commands below in their respective isolated processes. Use a fresh output filename for each review and promote the local copy only after a successful review and render. Send market data before committing the library.

```sh
# Offline review
uv run --offline --no-sync python -m public_research.build --licensed-display review \
  --source "$INPUT/advisor.sqlite3" --model "$MODEL" --cache "$CACHE" --output "$REVIEWED/next.sqlite3"
# Offline render
uv run --offline --no-sync python -m public_research.build --licensed-display render \
  --reviewed "$REVIEWED/next.sqlite3" --market "$MARKET" --directory "$VIEW"
# Offline quote and chart updates
uv run --offline --no-sync python -m public_research.build --licensed-display tape \
  --market "$MARKET" --directory "$VIEW"
# Separate publishers
uv run --offline --no-sync python -m public_research.delivery market \
  --licensed-display --directory "$VIEW" --key "$SIGNING_KEY" --follow
uv run --offline --no-sync python -m public_research.delivery library \
  --licensed-display --directory "$VIEW" --key "$SIGNING_KEY" --follow
```

The site verifies signatures, age, roster and fields. Updates send changed files, resume missing files after interruption and become visible in one catalog swap. Prices update independently of new analyses. The site requires fresh market data and either a complete release or a signed review notice within the past 15 minutes. To withdraw immediately, stop both publishers, then run `uv run --offline --no-sync python -m public_research.delivery withdraw --key "$SIGNING_KEY"`. The paper operator has a separate stop switch. Automated redaction can miss details. Review the actual output before publication. Copies already seen by visitors cannot be recalled.

In continuous mode, the market publisher checks quotes every 10 seconds, one-minute charts every minute and longer intervals every five minutes. It counts the age of a chart toward its next update so an older reading at startup does not have to wait another full interval. For the three featured stocks, continuous changes at this pace would send about 28,512 market documents per day. Research updates, paper snapshots, restarts and retries add to that figure.

The [official website](website.md) sends these signed updates to a private ChatGPT Sites service. Its D1 database stores the current edition, staged changes and two independent summaries. Large documents can span several rows. Revision checks and removal of superseded files also affect write counts. Count publication traffic separately from stored data and visitor reads. For self-hosted deployments using `STORE`, monitor [Durable Objects usage](https://developers.cloudflare.com/durable-objects/platform/pricing/) across the account.

When the catalog is unavailable, a visible waiting page checks again every 30 seconds. It reopens the same page once the catalog and dashboard settings are available. If the storage quota runs out, leave the publishers running. They will retry with recent data once writes resume. Never change a timestamp to extend a publication.

## Translating the read-only display

For a bilingual site, replace the `render` command with the stages below. The default single-archive mode remains available. Create separate private directories for the empty staging area, queue, translation cache and output. Use a clean, network-isolated process for each step. Mount only the reviewed database and market data for `prepare`. Mount the resulting archive and translation cache read-only for `localize`. Give it write access only to the queue directory and the display directory.

```sh
uv run --offline --no-sync python -m public_research.build --licensed-display prepare \
  --reviewed "$REVIEWED/next.sqlite3" --market "$MARKET" --directory "$STAGE"
uv run --offline --no-sync python -m public_research.build --licensed-display localize \
  --source "$STAGE" --cache "$LANG_CACHE/target.sqlite3" --queue "$QUEUE/input.json" --directory "$VIEW"
```

`localize` exits with code 2 if any phrase is missing or fails validation. In that case, run the translator with only the queue and weights mounted read-only and the translation cache writable. The translator uses the same local Qwen4-35B-A3B weights and llama.cpp runtime as the privacy reviewer. Stop the reviewer first. Give translation its own network namespace, private Unix socket and cache. Keep the original database, the review cache, the publishing directory and the signing key out of that namespace. The translator starts only when a phrase needs work. It runs up to four requests at a time. On NVIDIA GPUs, automatic fitting aims to leave at least 1.5 GiB free. The optional `--gpu-fraction` sets the share of total memory available for use, including memory other processes already use. The minimum reserve still applies. Run `localize` again on the same source. Investigate remaining failures in private and re-render if the snapshot has expired. Never publish the working directory or raw cache.

```sh
uv run --offline --no-sync python -m public_research.translator \
  --queue "$QUEUE/input.json" --model "$MODEL" --cache "$LANG_CACHE/target.sqlite3"
```

Qwen4 translates new or changed display text in both directions after review. Its cache keys include the source, language and translation policy. When upgrading, prepare a separate cache before switching the publisher. Reuse a previously approved translation only after checking the exact source, language, privacy scope and text of that edition and running the current checks again. Keep its earlier provenance. Missing or rejected text goes through Qwen4. Opening a page or changing languages makes no model request. Check the final output in both languages. Numeric magnitudes, source links, condition wording and private information need review even after the automatic checks. A complete release includes both languages and all original news buckets. An incomplete batch never replaces the current display.

### When new reports and articles arrive

The hosted reader checks the three featured symbols for new reports, articles and recent classification changes every five seconds while idle. It checks again after a release and periodically reviews the full archive for older edits. Private review, translation and publication take additional time. A visible demo tab checks for a new edition every ten seconds. The first page of news refreshes in place at the top. When you scroll down, open a story or load more, a refresh button lets you keep your place.

Only an accepted edition can supply reusable phrase checks. The private state stores digests bound to the source, translation, language, privacy scope, active edition and validation code. A change or a missing record requires fresh checks. Final documents still go through disclosure checks on every release.

### When a translation needs review

The hosted demo updates independent articles and reports while a translation is pending. A notice gives the number of articles and reports affected, the first pending time and separate sync times for research and market data in New York time. A report that cites a pending article waits with it. A report's own translation problem leaves the underlying news available. An earlier verified version can remain visible with its original date. New material with no verified version waits in private. Both languages, original excerpts, links, history, plans, chart markers and totals switch together. Each refresh starts from the full reviewed database, so a verified correction clears the hold automatically.

To enable this policy, use a single writer and separate owner-only directories for decisions, candidate and retained databases. Pass `--candidate "$CANDIDATE/next.sqlite3"` to each `prepare` and `--state "$DECISIONS"` to each `localize`. Start each render in fresh staging and candidate directories. Only the renderer sees databases. The verifier sees the decisions directory, staged documents, translation cache, queue and display.

1. On exit 2, keep `input.json` for private review. If `ready` is positive, mount just `ready.json` as translator input and recheck that stage with `localize --attempted` after a completed translation attempt. Repeated failures wait an hour, then twice as long per retry up to a day. New phrases and corrected cache entries get checked every cycle.
2. If the recheck still returns 2 and `selectable` is true, rerun `prepare` on that same reviewed database with `--selection "$DECISIONS/selection.json"`. Mount this file read-only. When available, also mount the last accepted database read-only and add `--previous "$RETAINED/accepted.sqlite3"`. The verifier binds it to the active edition. The renderer matches source identities and rebuilds the public data without unverified revisions. Recheck this new stage in both languages. Do not reset its original reading time.
3. Only after a successful seal, atomically rename the corresponding candidate database to `$RETAINED/accepted.sqlite3` on the same filesystem. Never mount it for translation or delivery. An expired reading requires a fresh export. If further checks cannot identify the affected items, keep the previous complete edition.

For a longer review or a failure that cannot be isolated, run the following only in the offline renderer with the previously verified release mounted read-write. Repeat on each blocked content check. It verifies every prior file and the latest market feed. It publishes no candidate text.

```sh
uv run --offline --no-sync python -m public_research.build --licensed-display review-pending --directory "$VIEW"
```

The publisher signs a notice bound to the exact bilingual edition. The site shows its original research date and the latest market sync time in New York time. Quotes and candles keep updating. The next complete edition clears the notice automatically. If already published material may expose private information, **withdraw it immediately**. A review notice cannot restore a withdrawn release.

## What the agent does

- A local ridge regression uses 120 completed sessions of adjusted daily bars for 16 liquid US stocks and ETFs. It estimates a five-session return from recent price changes, volatility and performance relative to SPY. Training labels end at the latest completed close. It ranks by a volatility-adjusted score. A nonpositive score gets zero weight.
- The agent chooses up to three positions. Each target is capped at 10% of paper equity. New purchases require cash, buying power and total stock exposure at or below 30% after purchase. Prices can subsequently move the weights. Sells have priority and are limited to available long shares.
- The broker must report the regular session open. The operator has three ten-minute decision windows starting at 10:05, 11:05 and 12:05 New York time. It skips missed windows, makes at most one submission in each and never trades a symbol twice that day. A submission is a whole-share day limit order. No options, margin borrowing, shorting, overnight trading, replacements or cancellations are allowed.
- The operator sends through Desk after a fresh preview. The paper transport rechecks its single-use permission, the exact request, account, cash, positions, receipts, consolidated book, clock and pause flag. A working order blocks further submissions. It never retries a write. A discrepancy, ambiguous submission or a drop of at least 5% from inception suspends new orders. Check the broker before intervening. Stopping the operator cannot withdraw an order already accepted.

The return compares current simulated equity with equity at activation. The chart retains the launch point and up to 127 recent daily observations. The viewer shows up to 25 recent fills and 12 decisions. Only broker-confirmed fills since launch qualify. It never receives order IDs, account identifiers, balances, raw prices, credentials, private prompts or a live account feed. Paper execution and model estimates can differ materially from live performance. See [Alpaca paper trading](https://docs.alpaca.markets/us/docs/paper-trading).

## Operating an independent deployment

Use a trusted Linux host, a clean checkout, a dedicated active paper account with no positions or working orders, and an empty owner-only state directory outside the checkout. Never reuse a production data directory or mount production credentials. Use a separate service environment for the operator with just `DEMO_PAPER_KEY` and `DEMO_PAPER_SECRET`. For initial activation set `DEMO_ACCOUNT_DIGEST` to the output of `paper_demo.ledger.binding` for the independently verified paper account ID. The account binding and starting equity are local. Do not print the ID or credentials.

Install locked dependencies with `uv sync --locked`. For a deployment you control, configure your publisher origin and your own Worker first. The official build only publishes to the official site, which rejects signatures from other keys. Generate an Ed25519 signing key locally, save its 32 raw private bytes as `publish.key` with mode 0600 in the state directory, and configure only the base64 raw public key as the [Worker verification key](website.md). Keep the state and key out of version control and build artifacts.

1. Run `uv run python -m paper_demo launch --state "$STATE"` once with the dedicated account confirmation. This checks the account, records the baseline and exits without an order.
2. Run `uv run python -m paper_demo check --state "$STATE"` to read and reconcile without publishing or submitting.
3. Only with explicit permission, start `uv run python -m paper_demo operate --state "$STATE"` as the sole supervised process. It takes an exclusive lock. Stop it before switching releases. Keep the same ledger on restart.
4. Create `$STATE/PAUSE` to block new orders. When a safety check creates it, reconcile the original receipts and resolve the cause before removing it. Missing evidence stays unresolved. Never clear the ledger to recover.

The website accepts one signed, strictly typed snapshot at a time. Publication is normally every minute during the session and every three minutes otherwise. A failed read or publication blocks a new order. Readings older than six minutes are marked delayed. There is no inbound connection to the operator. Validate the candidate code and preserve the dedicated ledger before changing the running operator. Never expose broker keys to a workflow or browser.

## How the demo branch follows dev

Push changes to `dev`. The [mirror workflow](https://github.com/QuantPixie/Advisor/actions/workflows/demo.yml) fast-forwards `demo` to the latest `dev` commit. The official repository also has an independent host checking both branches every 10 seconds. If they still differ after a 10-second grace period, the host can fast-forward `demo` directly, even when Actions is queued or an event is missing. It verifies the repository and ancestry first and reads both tips again afterwards. A burst of pushes can arrive in one update with all intermediate commits intact.

Being in step with `dev` does not mean that the checks passed. `demo` moves within seconds and CI takes about ten minutes. When CI on `dev` has ended, it writes a `demo/verified` status on the commit. Show `demo` only when that status is `success`. `failure` means that at least one check did not pass. A commit without the status has not been verified, for example because a newer push cancelled its run. Re-running the failed jobs updates it.

```sh
gh api repos/QuantPixie/Advisor/commits/demo/status --jq '.statuses[] | select(.context == "demo/verified") | .state + ". " + .description'
```

No output means that the commit has not been verified. The status belongs to the commit, so it also shows on `main` and on pull requests that contain the same commit at their tip. It covers the code, and says nothing about what the website currently serves.

Use `git ls-remote origin refs/heads/dev refs/heads/demo` to check that the two commit IDs match. If the branches diverge, the mirror leaves both histories intact. Network or permission failures can delay synchronization. Advancing the branch does not deploy the site, restart the paper operator or publish a data snapshot.
