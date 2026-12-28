# Limits

Languages: [English](limits.md) | [中文](zh/limits.md)　·　[Back to the README](../README.md)

## Before relying on a result

- Alerts use the New York calendar date and the [regular NYSE holiday schedule](https://www.nyse.com/markets/hours-calendars). Weekends include Sunday evening even if overnight trading is available. Early closes follow the usual delivery rules. The same schedule dates stock comparisons and the public record. It cannot predict emergency closures or determine order eligibility. Always check the dashboard and broker receipts for pending action, including on days off.
- Market anomaly analyses wait in memory, including during a budget pause. Restarting clears those requests. An earlier move may no longer trigger analysis after an overnight restart.
- News, filings, prices and models can be late, incomplete or wrong. Check the issuer, reporting period, table, units and later corrections in the original document. A headline mentioning a company does not establish who issued it.
- AI picks cover only the candidate set shown. Limits refer to the planned size using available evidence. Gaps, slippage, partial fills, fees and assets outside the connected account affect outcomes. A model can miss evidence or misread a figure.
- [AI stock picks](dashboard.md#overview-and-pending-actions) check up to six unplanned stocks per request, subject to prices, web permissions and enabled feeds. News is limited to seven days and SEC 8-K items to thirty. Matching titles, dates, links and references cannot establish accuracy or prove a thesis. Short tickers, missing headlines, restricted links and timeouts can exclude a stock. Check the full text and the invalidation condition yourself.
- Rules read some of a plan's wording, in Chinese and in English. In an English plan they settle fewer price events by themselves, and the model or you decide the others. Where a rule does not know how an answer is worded, you are told, the price stays watched, and a sale is drafted without a quantity or not at all.
- Acceptance does not establish a fill. If a connection fails or a receipt is unclear, reconcile the original order before taking further action. Extended hours, overnight orders, brackets and options depend on the broker and account. See [orders](orders.md).
- The local demo uses simulated prices and holdings. Its analyses and answers are built-in samples that no model wrote, and they assess no news and no company. Do not act on them. The demo refuses every order, so it cannot be used to test a broker's order path. The separate public paper account simulates execution. Its fills, funding constraints and returns can differ from live trading. Intraday replay depends on contemporaneous quotes and event times. It cannot establish future performance.

Research on the public dashboard is a dated selection from completed analyses. Daily news counts can include duplicate coverage. Days without collected items do not establish an absence of news. Only the independent paper portfolio contributes to its holdings or profit and loss. The [public track record](paper-demo.md#public-track-record) measures individual displayed reports with potentially overlapping horizons. It does not represent the entire watchlist, private AI picks, trading returns or future performance.

Individual reports can share prices and sources. [Five-session scores](relative-outlook.md) select one forecast per stock and starting close. Overlapping windows remain dependent. Forecasts missing at first publication stay unscored. A touch on a price chart cannot establish an order or fill.

## Model routing checks

We compared direct Astra 6.3 and Opus 5.6 subscription calls in isolated sessions using archived
public news, market snapshots, scripted questions and controlled account scenarios. These checks
cover structured replies, source matching and draft review. They exclude live accounts, order
submission and changes to existing authorizations. A successful response can still contain a
factual error. A search attempt alone does not establish that a source was read. Latency and
subscription capacity depend on the provider, request size and other work on the account.

## Preview verification

On 28 December 2026 the local [five-session review](relative-outlook.md) was checked against a frozen, previously reviewed public ledger. No forecast was inferred for an older report. Simulated data exercised publication batches, price gaps, withdrawals, concealed versions and the offline paired comparison. These checks establish the accounting and display behavior only. They do not measure a model upgrade. The new prompts and the raw-minute capture have not been tested against a live provider.

On 28 December 2026, local fixtures exercised expired and pending checks, publication receipts and data gaps, results that trailed SPY, ticker-scoped source links and invalidation conditions. The browser checks used desktop and phone viewports, both themes and both languages. Synthetic results test the display only. No real model, data subscription, site publication or broker order was involved.

On 19 December 2026, isolated model and broker doubles exercised suggestions, share targets, advance approvals and receipts. Browser checks covered English and Chinese, light and dark themes, desktop and phone widths. Read-only checks against a dedicated paper account covered account state, the clock, the trading calendar and prices. No test order was placed with a broker. No live account or physical phone was used for these checks.

<a id="source-trials"></a>

## Source checks

On 15–16 December 2026 (New York time), we made read-only requests for AAPL unless otherwise noted.
These are samples under the tested subscriptions. The [source table](sources.md) lists the adapters.

- Alpaca SIP, Tiingo, Twelve Data, Massive Basic, FMP, EODHD, Alpha Vantage and Marketstack each
  returned a quote and seven daily bars. Finnhub returned a quote and denied candles. Alpaca,
  Tiingo, Twelve Data and Massive also returned one-minute bars. A quote can be delayed or a close.
- Alpaca, Finnhub, EODHD and Massive returned company news. FMP and Finnhub returned earnings dates.
  FMP returned gainers, losers and most active stocks. Alpaca returned eight OPRA contracts in the sample.
  RTPR returned three signed article links with publication times and no title. No article was downloaded.
- The tested keys lacked access to FMP news and one- and five-minute bars, Alpha Vantage news,
  EODHD earnings, minute history and options, Massive options and Finnhub news streaming.
- Tiingo's consolidated stream returned prices and EODHD's public demo returned minute bars.
  The personal EODHD key did not authenticate for that stream.
- After the open on December 16, we requested AAPL, MSFT, NVDA, TSLA and SPY on two isolated
  dashboard connections. Finnhub supplied trades for three symbols in the short sample. Six chart
  reads returned valid one-minute candles with volume. Twelve Data accepted one symbol and declined
  four. Three chart reads returned prices with volume left blank. The primary quote stayed off.
- In another test the current AAPL candle matched the trades received from Finnhub. Twelve Data
  had not yet published the completed minute at the first two checks. At the check 39 seconds
  after the close of that minute, all five chart values exactly matched Twelve Data history.
  This sample measures neither overall latency nor completeness.
- On December 16 the FMP legacy US equities socket connected but declined the free key. Paid login and trade messages were simulated. Intrinio trades, moomoo order events, Public.com and tastytrade fill markers, and Tradier and tastytrade balance histories were also checked with fixtures.
- On December 16, Alpha Vantage returned one upcoming earnings date each for AAPL and MSFT. The
  overnight lists of gainers and losers were empty. All 20 active stocks had volume and a ranking
  timestamp but zero price fields, so their prices and percentage changes were left blank. The
  Twelve Data earnings and ranking endpoints and the Massive movers endpoint used simulated responses.
- Other new stream paths, including account updates, were exercised with simulated responses.
  No parallel Alpaca or RTPR socket was opened to replace an existing client. No broker writes were made.

We also used the dashboard API in an isolated instance with no brokerage account, Alpaca, moomoo
or Robinhood connection. All seven read checks returned data. Finnhub supplied the quote, Tiingo
seven daily bars, Twelve Data 52 fifteen-minute bars and FMP nine movers across three lists.
Google News returned 100 results, EDGAR five filings and RTPR one release in its connection check.
The personal RTPR view returned 15 links with caching disabled. None entered the news archive.

<a id="disclosure-sniper"></a>

## Event Sniper

- [Monitoring](event-sniper.md) can miss public information. New signed sources require separately verified, timely originals or a qualifying independent pair. Only named agency publications, corporate feeds and exact filings or exhibits are supported. The original 8-K body channel excludes exhibits. RTPR delivers headlines only. An SEC civil [litigation release](https://www.sec.gov/enforcement-litigation/litigation-releases) must name the issuer as a defendant. Search results alone cannot trigger.
- Finding nothing does not mean nothing happened. Web checks have a daily limit, so later moves may go unexplained once it is used up. Pages without a verifiable publication time stay on the Event Sniper page and do not affect the plan. The small model can misjudge a finding against the plan, so open the original for anything important.
- On December 12, 2026, initial requests for the SEC's litigation release pages and feed returned HTTP 403. The application's public SEC client subsequently read 25 releases with timestamps. Its dual-source rehearsal path parsed [an NVIDIA 8-K](https://www.sec.gov/Archives/edgar/data/1045810/000104581026000100/nvda-20261207.htm) and [LR-26715 about a different case](https://www.sec.gov/enforcement-litigation/litigation-releases/lr-26715). Each original had the same SHA-256 on a second read. Actual discovery latency for newly published disclosures remains unmeasured. The 90-second discovery limit is an eligibility rule. Rate limits, outages and review delays can cause the system to miss a disclosure.
- Order path tests use offline examples, simulated model answers and broker doubles. Rehearsals show performance on examples only. Neither establishes live execution or fills. See [Placing orders](orders.md#event-sniper).

## Service interruptions

A restart can miss a brief crossing. If you have a watchlist and the last healthy heartbeat is more than five minutes old, a notice gives the last check and restart times in UTC. They bound a possible gap. Check market history and the original broker receipts. A shorter stop, such as an update, raises no notice. The activity log records when the service started. Advisor never places catch-up orders on historical crossings.

On normal shutdown the server closes dashboard event streams and stops taking new order claims. Requests already sent share up to ten seconds to record their replies, including time spent draining HTTP. A forced exit can interrupt this. An unanswered submission stays uncertain. Do not send it again. Allow at least five more seconds for cleanup in the service manager.

### Optional independent check on Linux

The event loop writes `advisor-health.json` in the private data directory every 15 seconds. A separate one-shot check treats a missing or invalid heartbeat, one older than 60 seconds, or a market, plan or news triage cycle overdue by more than five minutes as a fault. Scheduled sleep does not count. A failed quote poll with a watchlist does not count as progress. Recovery requires progress from all three loops after startup. This checks scheduling and quote reads, without establishing that every quote is current, that a model works or that a broker received an order.

Example user units follow. Replace both absolute paths. Run the check as the service user, with no dashboard credentials. It writes only the transition marker `advisor-probe.json` and prints fault and recovery messages to the journal. The optional `--desktop` flag requires a graphical user session and `notify-send`. Omit it on a headless host and route the journal to your alert system. A failed notification command is tried at the next check. Exit codes are 0 for no fault detected, 1 for a fault and 2 for a probe error.

`advisor-probe.service`

```ini
[Service]
Type=oneshot
ExecStart=/opt/advisor/.venv/bin/python -m advisor.health /srv/advisor/data --language en --desktop
SuccessExitStatus=1
TimeoutStartSec=15
```

`advisor-probe.timer`

```ini
[Timer]
OnStartupSec=90
OnUnitActiveSec=30
AccuracySec=1

[Install]
WantedBy=timers.target
```

On New York weekends and scheduled full market holidays, the probe keeps checking and returning its usual exit code but skips journal notifications and desktop alerts. A fresh check on a trading day reports an ongoing outage.

These examples are inactive by default. To test on a trading day, use a separate empty directory and run the command twice. Expect one missing-heartbeat alert. Never run a second Advisor against the same data. The timer cannot report a host outage or its own failure. Use an off-host monitor for those.

### Before changing permissions or systemd limits

For a user service, set shell variables `env_file`, `data_dir` and `backup_dir` to absolute paths
and `unit` to the Advisor service name. Omit unused paths. These read-only checks show metadata.
Keep paths and account names private. Never paste the environment, full unit or logs into a report.

```sh
for path in "${env_file:?}" "${data_dir:?}" "${backup_dir:?}"; do
  namei -l "$path"
  getfacl -p "$path"
done
systemctl --user show "${unit:?}" \
  -p FragmentPath -p DropInPaths -p NeedDaemonReload -p ActiveState \
  -p MemoryCurrent -p MemoryPeak -p MemoryHigh -p MemoryMax -p EffectiveMemoryMax \
  -p Restart -p RestartUSec -p StartLimitIntervalUSec -p StartLimitBurst \
  -p TimeoutStopUSec -p NRestarts -p Result
```

- **Access.** Repeat `getfacl -p` for each parent, database, WAL, SHM and snapshot present.
  Check named users, groups, effective masks and inherited defaults. A shared host is fine if
  untrusted users cannot read secrets or replace paths through writable parents. Retain necessary
  traversal and service access. Prefer owner-only `.env` (0600). [Online backup](backup.md)
  requires the running user's own data and backup directories (0700) and files (0600), without
  symlinks. Verify the encrypted mount. Avoid recursive permission changes.
- **Overrides.** Compare the loaded properties with the intended settings. Trace repeated scalar
  directives from the main file through the listed drop-ins in order, recording only filenames,
  directive names and line numbers. The last applicable assignment wins. Resolve pending reloads
  and conflicting overrides before tuning. Missing metrics are unknown. Check parent slice limits too.
- **Sizing.** Measure peak memory across startup, busy sessions and recovery, reserving RAM for
  the OS and other services. Test `MemoryHigh` above normal peaks and a higher `MemoryMax` within
  available capacity in isolation. Throttling can delay checks and a hard cap can kill the service.
  If headroom is insufficient, address capacity first. Fit `RestartSec` and the number of starts
  (`StartLimitBurst` per `StartLimitIntervalSec`) to measured recovery time and tolerable downtime.
  Alert on exhausted retries. Allow at least 15 seconds for `TimeoutStopSec` and more if measured.
- **Change window.** First preserve prior modes, ACLs and overrides privately, pass a
  [restore drill](backup.md) and record the [independent check](#optional-independent-check-on-linux)
  baseline. Schedule authorized changes outside active trading and pending submissions.
  After reload and any required restart, repeat the checks. Verify one active instance, progress
  in all three loops, stable restart counts, no memory kills and a successful backup. If checks
  fail, revert only the changed settings to the last safe configuration and verify again.
  Preserve current data and reconcile uncertain orders with the broker before resuming.

## Broker trials

Each cell shows the latest recorded result for that step, with its date, environment and record ID. **Untested** means there is no record of it. **Not offered** means Advisor does not have that step with that broker.

**Live** results come from everyday use of our own accounts, as Advisor recorded it. We have used Alpaca every day with a live account since 30 November 2026. A live record holds the broker, the step and the day in UTC. Symbols, prices, sizes and order numbers stay private. A pass means the following.

- **Quotes and news.** They were read with our own credentials. From moomoo, a quote was read on 1 December 2026, news has come in every day since, and ETF holdings have been read since 19 December.
- **Account, limit and lookup.** Advisor read equity and positions. The broker accepted a limit order. Advisor found an order again by the ID it had given it.
- **Replace, cancel and fill.** The broker accepted a new price, confirmed a cancellation and reported an order filled in full.
- **Reconnect.** After restarts, Advisor still read an order placed earlier, and the broker cancelled it under its original ID.

The live Alpaca account has been used for more than these steps. Between 7 and 22 December 2026 Advisor sent orders confirmed in advance by itself, and the broker filled them in full. Among them were buys before the open, sales at a target and an option order. Buys with a stop attached were accepted on 1 December.

No partial fill is on record yet, nor is any account reading or order at moomoo.

Stand-ins and public demos do not count. The read-only check at Robinhood kept no date, and its record ID was added later. Two earlier checks in an Alpaca paper account have no record ID and are left out of the table. On December 1–2 a target and stop paired as one order (OCO) was tried with one NVDA share. It was placed, read back, repriced and cancelled, and when the target filled during the session the broker cancelled the stop. A triggered stop was not seen. On December 3–4 only time in force was checked.

<!-- broker-trials -->

| Broker | Quotes and news | Account | Limit | Lookup | Replace | Cancel | Fill | Partial | Reconnect |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Alpaca | Passed · 2026-12-22 · Live · alpaca-20261222 | Passed · 2026-12-22 · Live · alpaca-20261222 | Passed · 2026-12-22 · Live · alpaca-20261222 | Passed · 2026-12-22 · Live · alpaca-20261222 | Passed · 2026-12-07 · Live · alpaca-20261207 | Passed · 2026-12-07 · Live · alpaca-20261207 | Passed · 2026-12-22 · Live · alpaca-20261222 | Untested | Passed · 2026-12-04 · Live · alpaca-20261204 |
| Robinhood | Not offered | Read only · Date unavailable · Signed in · robinhood-login | Untested | Untested | Not offered | Untested | Untested | Untested | Untested |
| moomoo | Passed · 2026-12-22 · Live · moomoo-20261222 | Untested | Untested | Untested | Not offered | Untested | Untested | Untested | Untested |
| Tradier | Untested | Untested | Untested | Untested | Not offered | Untested | Untested | Untested | Untested |
| Public.com | Untested | Untested | Untested | Untested | Untested | Untested | Untested | Untested | Untested |
| TradeStation | Untested | Untested | Untested | Untested | Not offered | Untested | Untested | Untested | Untested |
| Charles Schwab | Untested | Untested | Untested | Untested | Not offered | Untested | Untested | Untested | Untested |
| tastytrade | Untested | Untested | Untested | Untested | Not offered | Untested | Untested | Untested | Untested |
| Webull | Not offered | Untested | Untested | Untested | Not offered | Untested | Untested | Untested | Untested |

<!-- /broker-trials -->

Only run the source tool with separate authorization for an empty, isolated Alpaca paper account with no previous orders, real-time SIP access and dedicated keys. The tool checks order history and requires a clean Git worktree with no untracked files. Never reuse a running service or public demo account, keys or directory. The tool exits if service settings are already exported. In an isolated shell, mount only `QP_TRIAL_ONE_KEY`, `QP_TRIAL_ONE_SECRET`, `QP_TRIAL_ONE_ACCOUNT` (paper account ID) and `QP_TRIAL_ONE_PASSWORD` (a separate access password of at least 12 characters). During regular hours run from the repository root with the allowed symbol and a new absolute path.

```sh
uv run --offline --no-sync python tests/support/broker_trial.py --directory /tmp/qp-paper-one --prefix QP_TRIAL_ONE --symbol ABC --cap 10
```

Confirm each action separately. The tool places a low bid, looks it up, replaces and cancels it, then places a day limit buy at the ask. The default is one share. Use `--shares 2` to watch for a partial fill. The required cap here is $10, at most $100. Allow several minutes, including up to 30 checks one second apart for the last fill. The tool then closes the connection and checks the original receipt after reconnecting. Unobserved partial fills remain untested. On uncertainty it stops. Check original orders and remaining positions with the broker before proceeding. There is no automatic liquidation. Keep the private database and receipts local. Review only the redacted `trial.json`. Once approved for publication, copy it under its record ID to `docs/broker-records/` and run `uv run --offline --no-sync python tests/support/broker_table.py` to update both tables and the [website data](broker-trials.json).
