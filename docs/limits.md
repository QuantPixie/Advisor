# Limits

Languages: [English](limits.md) | [中文](zh/limits.md)　·　[Back to the README](../README.md)

## Before relying on a result

- News, filings, prices and models can be late, incomplete or wrong. Check the issuer, reporting period, table, units and later corrections in the original document. A headline mentioning a company does not establish who issued it.
- AI picks cover only the candidate set shown. Limits refer to the planned size using available evidence. Gaps, slippage, partial fills, fees and assets outside the connected account affect outcomes. A model can miss evidence or misread a figure.
- Acceptance does not establish a fill. If a connection fails or a receipt is unclear, reconcile the original order before taking further action. Extended hours, overnight orders, brackets and options depend on the broker and account. See [orders](orders.md).
- The local example uses fictional data. The separate public paper account simulates execution. Its fills, funding constraints and returns can differ from live trading. Intraday replay depends on contemporaneous quotes and event times. It cannot establish future performance.

Research on the public dashboard is a dated selection from completed analyses. Daily news counts can include duplicate coverage. Days without collected items do not establish an absence of news. Only the independent paper portfolio contributes to its holdings or returns.

## Model routing checks

We compared direct Astra 6.3 and Opus 5.6 subscription calls in isolated sessions using archived
public news, market snapshots, scripted questions and controlled account scenarios. These checks
cover structured replies, source matching and draft review. They exclude live accounts, order
submission and changes to existing authorizations. A successful response can still contain a
factual error. A search attempt alone does not establish that a source was read. Latency and
subscription capacity depend on the provider, request size and other work on the account.

## Preview verification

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
