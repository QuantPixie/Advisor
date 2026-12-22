# Choose providers by task

Languages: [English](sources.md) | [中文](zh/sources.md)　·　[Back to the README](../README.md)

[Event Sniper](event-sniper.md) combines existing news, quotes, official publications, public page changes, Google News and optional Brave Search. Configure its shared budget under **Settings → Event monitoring**. Search results can prompt investigation only.

Monitoring findings saved to the news library are labelled as company websites, agency bulletins (including court documents) or public web pages. Agency bulletins rank with regulatory disclosures, and company websites count as the company's own statements. Public pages are graded by publisher. Where only a domain name is known, it has to be the publisher's own, and any other page is listed as an unknown source. If a news feed brings the same report, both copies are kept and judged separately, and an analysis lists the headline once.

Connect your providers in **Settings → Markets & news**. One primary source supplies the latest price, plan checks and eligible order checks.
Choose one source each for daily history, intraday history, live charts, options research and movers, or turn any of them off.
News and earnings calendars accept multiple selections. **Settings → Brokerage account** connects a single account. You can use the data without a broker.

## Example setups

- **No brokerage account.** Get prices, company news and earnings dates from Finnhub. Use Tiingo for daily and intraday history. Stream Finnhub trades for the chart. This works without a Finnhub historical candles subscription.
- **Separate prices, research and brokerage.** Use a Tradier production token for quotes, Massive for historical bars and ORATS for options research. Connect your brokerage account separately. Each role needs its own permissions.
- **News only.** Turn off the primary price. Select Google News, SEC filings and any licensed company news feeds. Once enabled, RTPR enters the shared news archive by default. With archiving switched off it appears only in a personal reading section.

Save the choices and check the active provider on each row. Run a read-only check for AAPL or market movers one task at a time. Checks use API quota.
An empty response can mean there were no news items, earnings or contracts in the window. Stream status distinguishes a connection from subscription and data received. Checks never open another stream.
Confirm your display, storage and redistribution rights with your supplier. A successful request alone does not establish those rights.

## Market data and research

The table covers the adapters in this version. Names link to official documentation. “Yes” requires the relevant entitlement. A dash means that role is unavailable here.
History depth, minimum interval, adjustments and extended-hours coverage vary by source. See [live checks](limits.md#source-trials).

| Source | Primary price | Daily | Intraday history | Live chart | News | Options research | Other |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [Alpaca](https://docs.alpaca.markets/us/docs/about-market-data-api) | SIP for checks | Yes | Yes | Trades + minutes | Stream + backfill | Yes | Movers, activity, clock |
| [moomoo](https://open.moomoo.com/api/quote/push/data-format) | Reference | Yes | Yes | Minutes | Poll | Yes | Earnings, movers, clock |
| [Tradier](https://docs.tradier.com/brokerage-api/streaming/websocket-market-data-streaming) | Live for checks | Yes | Yes | Live trades | — | Yes | Clock |
| [Tiingo](https://www.tiingo.com/documentation/websockets/equity-realtime-stock-data) | Reference | Yes | Yes | Price only | Poll on Power | — | — |
| [Alpha Vantage](https://www.alphavantage.co/documentation/) | Reference | Yes | Paid | — | Paid, on demand | ≥600/min | Earnings, movers, activity |
| [Twelve Data](https://twelvedata.com/docs/websocket/websocket-getting-started) | Reference | Yes | Yes | Price only | — | — | Grow earnings, Pro movers |
| [Financial Modeling Prep](https://site.financialmodelingprep.com/developer/docs/stable/stock-news) | Reference | Yes | Paid by interval | Approved Ultimate trades | Paid, poll | — | Earnings, movers, activity |
| [EODHD](https://eodhd.com/financial-apis/new-real-time-data-api-websockets) | Reference | Yes | By plan | Minutes | Poll | End of day | Earnings |
| [Public.com](https://public.com/api/docs/resources/market-data/get-bars-v2) | Reference | Yes | Yes | — | — | Yes | — |
| [Massive (Polygon.io)](https://www.massive.com/docs/websocket/stocks/aggregates-per-second) | Reference | Yes | Yes | Seconds on Advanced | Poll | By plan | Movers from Starter |
| [Finnhub](https://finnhub.io/docs/api) | Reference | Paid | Paid | Trades | Poll, Premium stream | — | Earnings |
| [Charles Schwab](https://developer.schwab.com/products/trader-api--individual) | Reference | Yes | Yes | — | — | Yes | Clock |
| [TradeStation](https://api.tradestation.com/docs/specification/) | Reference | Yes | Yes | HTTP minutes | — | — | — |
| [Intrinio](https://docs.intrinio.com/documentation/web_api/get_security_interval_prices_v2) | Reference | Yes | By plan | IEX or Nasdaq Basic trades | Poll | By plan | — |
| [Marketstack](https://docs.apilayer.com/marketstack/docs/marketstack-api-v2-v-2-0-0) | Reference | Yes | Basic or higher | — | — | — | — |
| [tastytrade](https://developer.tastytrade.com/docs/guides/stream-market-data/) | Reference | — | — | Live dxFeed minutes | — | — | Clock |
| [ORATS](https://orats.com/docs) | — | — | — | — | — | Yes | — |
| [RTPR Wire](https://rtpr.io/docs) | — | — | — | — | Pro, archived once enabled, headlines arrive with alerts | — | — |
| [Webull US](https://developer.webull.com/apis/docs/market-data-api/faq/) | — | — | — | — | — | — | Broker only |
| [Robinhood](https://robinhood.com/us/en/support/articles/agentic-trading-overview/) | — | — | — | — | — | — | Earnings, assistant tools |

Google News RSS and [SEC EDGAR](https://www.sec.gov/about/developer-resources) have separate switches and polling intervals.
EDGAR also supplies corporate filings, financial statements, registrant details and fund reports. Robinhood's authorized MCP tools are available to the assistant separately from news collection and charts.
Webull US brokerage access is separate from its [market data display restrictions](https://developer.webull.com/apis/docs/market-data-api/faq/).

### How selection and reconnects work

- Automatic mode prefers the saved primary source, then the first connected quote provider. A **specific selection** never switches to another vendor on a missing key, denied permission or disconnect. The last historical data from that source can remain visible.
- Daily history follows the primary by default and supplies weekly and monthly views, indicators, benchmark and peer comparisons. Intraday history follows daily history. A quote-only source needs a separate history provider. Options research and movers default to the primary provider.
  With only daily bars, you can view weekly and monthly candles, compare peers at the close and review advice over fixed numbers of sessions. The displayed spot price and returns to date stay blank.
- Live charts default to the existing Alpaca trade stream when applicable. Other chart streams require an explicit choice. Disabling live charts leaves primary price updates and plan checks alone.
- [Alpaca](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data), Finnhub, Tradier, [FMP](https://site.financialmodelingprep.com/developer/docs/websocket-api) and [Intrinio](https://github.com/intrinio/intrinio-realtime-python-sdk) stream trades. Moomoo, EODHD, tastytrade, TradeStation and Massive deliver minute or second bars. Revisions replace the same period.
  Tiingo and Twelve Data supply price updates only. Missing volume stays blank. A separate chart feed cannot trigger a plan.
- With different sources, the provisional candle covers only what has arrived. Volumes from different feeds are never added. The intraday history provider supplies the finished candle at each boundary.
  Without history, the chart shows only received updates. Switching or disconnecting clears provisional data. Only matching Alpaca feeds use its trade conditions and native corrections to rebuild minutes. See [live charts](dashboard.md#live-charts).
- Finnhub trades and Premium news share one socket. If news is refused the service can subscribe to trades alone and continues polling news. [Twelve Data](https://twelvedata.com/docs/websocket/websocket-getting-started) uses separate WebSocket and REST quotas.
  TradeStation uses [HTTP streaming](https://api.tradestation.com/docs/fundamentals/http-streaming/) with a local limit of 20 symbols. Tastytrade [DXLink](https://developer.tastytrade.com/docs/concepts/streaming/) allows up to 100 candle subscriptions here. The delayed sandbox is excluded.
- Select any combination of moomoo, Alpha Vantage, Twelve Data, FMP, EODHD, Finnhub and signed-in Robinhood for earnings. Company-confirmed dates take priority. Matching listings share credit, differing dates remain visible, and past filings provide an estimate when no date is available.
  [Moomoo earnings](https://open.moomoo.com/api/quote/calendar/earnings-calendar) require real-time data permissions. Requests cover at most a week each, up to 1,000 listings per day, reused across the watchlist.
  [Moomoo movers](https://open.moomoo.com/api/quote/rank/rank-top-movers) cover regular-session gainers and losers. Alpaca, Alpha Vantage and [FMP](https://site.financialmodelingprep.com/developer/docs/stable/most-active) also list the most active stocks.
- [Alpha Vantage](https://www.alphavantage.co/documentation/) shares one calendar read across the watchlist. Free rankings update after the close. When an overnight volume list lacks prices, the rank remains and price and change are left blank. [Massive movers](https://massive.com/docs/rest/stocks/snapshots/top-market-movers) start with Starter and may be delayed.
- [Twelve Data](https://api.twelvedata.com/doc/swagger/openapi.json) charges 20 credits per symbol for the next earnings date on Grow or Venture, and 100 per direction for movers on Pro or Venture. Enter the paid plan's credits per minute. Both directions together need 200 available credits.
- A separately selected options chain is for research. It cannot provide an executable ticket. The primary source is asked again for contract quotes before an order.
  Implied volatility histories are separate by provider and feed. Earlier rows with no provenance remain on file. New rankings use observations from the same known feed only.

### RTPR releases

Set `RTPR_API_KEY` in the service's `.env`, or enter the Pro key under RTPR in Settings. Enable RTPR in the news list and save.
[Symbol lookup](https://rtpr.io/docs) returns publication times and article links without headlines. Headlines arrive only with pushed alerts. Configure rules at RTPR and separately enable alerts to receive them.
Only one alerts connection per key is allowed. Opening another disconnects the previous client. Streaming starts off.

**Archive and assess RTPR releases** is on by default once RTPR is enabled. Releases enter the news archive, screening and model assessment like any other news source. [Section 6 of the standard terms](https://rtpr.io/terms) restricts automated trading, strategy development and testing, storage and redistribution. Confirming that your use is licensed is your responsibility. Polls and pushes for one article share a record. A reference without a headline stays in the archive until a title arrives for screening. With alerts off, the archive holds only such references. Intraday replay can use a headline only from the time it was received. The API provides no body. Older reading links may no longer be available. Signed links stay in memory. The archive, models and order desk never receive them.

**Personal reading** is the mode with archiving switched off. The dashboard keeps the latest 40 watched alerts in memory and only the private dashboard receives temporary signed links. Releases stay out of the archive, assessment and trading. Existing records remain after you switch off archiving.

The **combined trigger** also requires a live alert connection and [separate approval](orders.md#event-sniper) for both RTPR and the issuer’s 8-K. Only the 8-K body supplies evidence. The headline is a second necessary condition.

The **headline-only trigger** starts off. After you turn on **RTPR headline-only trigger** under **Settings → Access and orders → Event Sniper**, you can sign **RTPR press-release headline (headline only)** in Event Sniper. The headline must meet the checklist you signed, and the initial assessment and independent review must agree, before your confirmed limit order is submitted. A headline has no body to check it against. See [Event Sniper](orders.md#event-sniper) for conditions and limits.

## Original documents for event reviews

For an unsigned event, the plan specialist can check the reporting issuer, including a company other than the stock on the card. Web access follows the role permission. A provider still needs its own connection and switches. No subscription is purchased when the service checks for an event.

| Question | Evidence and limits |
| --- | --- |
| Financial results and contracts | With SEC filings enabled, the review reads the filing and selected HTML exhibits (EX-99 and, for contracts, EX-10) from the same EDGAR accession. Separate IR feeds cover AAPL, GOOG/GOOGL, KLAC, MU, NVDA, OKLO, SNDK and WULF, including Micron's deck and prepared remarks when available. An index alone cannot establish a result. |
| Press releases and conference calls | Enabled Alpaca and moomoo news retain up to 240,000 characters per article. The reader can request an older 6,000-character item again and recover the rest when its identity and prefix match. It can read approved public moomoo PDF attachments. RTPR remains a headline or pointer to the source. |
| Forecasts and fund holdings | With `ADVISOR_MOOMOO_DISCLOSURES=1`, a connected moomoo calendar can supply earnings, estimates, economic releases and top ETF holdings where permitted. The series include EPS, revenue and EBIT. A post-release estimate cannot fill a missing pre-release snapshot. The first recorded fill needs a previously observed holdings list. Multiple security classes may represent one company. |
| Earnings call transcript | `ADVISOR_ALPHA_TRANSCRIPTS=1` enables a request for the issuer and quarter using the connected Alpha Vantage provider or `ALPHA_API_KEY`. Results share the provider quota. The original main call and Q&A are required to establish complete coverage. A post-earnings session, prepared text or a report marked as machine-translated cannot substitute for them. |
| Inflation, jobs and monetary policy | BEA personal income and outlays, BLS CPI and employment bulletins, and Federal Reserve statements, projections and minutes are matched to their release dates. When available, the previous statement and projections are kept separately. |
| Official transcript search | If the full release is in and the main call is missing, a search-capable backend with dashboard tools can check the issuer's website in the background. Both planner and researcher must have web access. Up to two searches per issuer and period, at least four hours apart. Only verifiable originals from supported issuer sites qualify. Search results are leads. |
| Third-party main call | For a plan requiring call material and allowing third-party sources, Advisor can look up [Quartr](https://quartr.com/) transcripts on [Stock Analysis](https://stockanalysis.com/). Both planner and researcher need web access, plus a dated, complete release for the quarter from EDGAR or investor relations. Advisor reads the public directory and a single matching main call under the site's [access rules](https://stockanalysis.com/robots.txt). No key required. English transcripts and tickers of one to five letters only. Disabled in demo mode. |
| Closing stop after earnings | With Alpaca history connected, Advisor matches the session calendar to raw SIP daily closes. It waits at least five minutes after the scheduled close, including on short days. Missing or duplicate sessions, unavailable prices and unsupported sources cannot clear the stop. This check only informs the proposed response. |
| Court orders | The Rhode Island district court's public opinions index is searched by case number. For named model training disputes, a unique caption and matching order can establish a docket. The service checks the parties, effective date, stays and appeals against the available material and withholds an unsupported conclusion. No paid docket lookup. |
| ETF flows and close | With Alpaca daily history, match regular-session closes against the exchange calendar. The plan can specify Farside or [SoSoValue history](https://sosovalue.com/developer/docs/reference/etf-history). The latter needs `ADVISOR_SOSOVALUE_FLOWS=1` and `SOSO_API_KEY` ([free tier available](https://sosovalue.com/developer/pricing)). Use only a single fund's settled net flows. A request for the latest complete adjacent pair may end one session earlier when today's amount is pending. Keep the requested close date and never bridge an intervening gap. |

Restart after changing the optional environment switches. All three default to off, and standalone demo mode skips them. PDF extraction needs `pdftotext` in the service path and accepts at most 6 MB and 60 pages. The reader marks excerpts, limits the combined text to 150,000 characters, and stores source references, hashes, quotes and derived figures with the verdict. The model selected for checkpoint judgments can receive these materials. Access depends on your rights, the provider and the quota. See [observed limits](limits.md).

## Brokerage accounts

Each broker supports reading an eligible account and stock positions, placing supported stock orders and cancellation. See [connections](connecting.md) and [orders](orders.md) for eligibility, approvals, order duration and sessions.
Chart markers require a broker's actual execution history. Order notifications prompt a fresh read. Polling continues through disconnections, and the broker's receipt determines the outcome.

[Public.com](https://public.com/api/docs/resources/order-placement/search-orders) searches up to 500 orders created in the past 30 days. [Tastytrade](https://developer.tastytrade.com/reference/orders/getAccountsAccountNumberOrders/) searches up to 1,000 orders in a 30-day window. Both plot individual stock executions in those results. Older orders can be absent. Each refresh replaces the previous window to reflect corrections.

The assistant can read daily equity from [Alpaca](https://docs.alpaca.markets/us/reference/getaccountportfoliohistory-1), [Tradier](https://docs.tradier.com/brokerage-api/account-details/get-account-balance-overtime) and [tastytrade](https://developer.tastytrade.com/reference/balances-and-positions/getAccountsAccountNumberBalanceSnapshots/). For other brokers it uses the last local reading on each recorded day for the same account and mode. These can be intraday observations. Gaps remain unfilled and changes include deposits and withdrawals.

| Broker | Mode | Option positions | Option orders | Reprice | Fills on chart | Order stream | Daily equity | Scope and limits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [Alpaca](https://docs.alpaca.markets/us/reference/getallordersforaccount) | Paper and live | Yes | 1 or 2 legs | Yes | Yes | On by default | Yes | Stocks, paired exits, one- and two-leg options. Opt-in overnight |
| [moomoo](https://open.moomoo.com/api/trading/trade_event_push/overview) | Live | — | — | — | Yes | Optional | — | Single stock orders |
| [Tradier](https://docs.tradier.com/brokerage-api/streaming/websocket-account-data-streaming) | Sandbox and live | Yes | — | — | — | Optional beta | Yes | Same-day receipt lookup by tag |
| [Public.com](https://public.com/api/docs/streaming/order-updates) | Live | — | — | Yes | Last 30 days | Optional | — | Day only. Primary source supplies clock |
| [tastytrade](https://developer.tastytrade.com/docs/guides/stream-account-updates/) | Sandbox and live | Yes | — | — | Last 30 days | Optional | Yes | Whole shares with preflight |
| [Charles Schwab](https://developer.schwab.com/products/trader-api--individual) | Live | Yes | — | — | — | — | — | Whole shares. Verify missing receipts at broker |
| [Webull US](https://developer.webull.com/apis/docs/trade-api/faq/) | Live | — | — | — | — | — | — | Whole shares. App verification may apply |
| [TradeStation](https://api.tradestation.com/docs/fundamentals/http-streaming/) | SIM and live | Yes | — | — | — | Optional HTTP | — | Whole shares, regular session. Primary source supplies clock |
| [Robinhood](https://robinhood.com/us/en/support/articles/agentic-trading-overview/) | Eligible Agentic account | — | — | — | — | — | — | Official MCP. App approval may apply |

- The brokerage clock takes priority, followed by the primary quote provider's clock. Submission requires verified market hours. A local weekday estimate cannot substitute for a broker clock.
- Eligible stock checks use [real-time Alpaca SIP](https://docs.alpaca.markets/us/docs/about-market-data-api) or [consolidated Tradier production data](https://docs.tradier.com/brokerage-api/market-data/get-option-chains).
  Option checks require Alpaca OPRA or eligible Tradier production contract quotes and a broker that supports the option order. Delayed, single-venue or unverified coverage is for reference and cannot check or trigger a standing order.
  Existing rules still apply to individually confirmed orders that do not require a price check.
- Trade-by-trade plan evaluation requires the primary price stream, currently available with Alpaca. Other primary feeds follow the refresh interval. Extended hours, overnight trading and the [intraday desk](intraday.md) have additional limits.
  Overnight trading requires a dedicated clock, quotes and symbol eligibility. Intraday replay and execution retain their dedicated Alpaca interfaces. Chart and news choices never change a ticket or expand authorization.
- Data credentials do not become trading credentials. Changing brokerage accounts disables submission and invalidates outstanding advance authorizations. Unresolved receipts stay bound to the original account. Review pending confirmations again after changing the primary quote provider.

## Environment variables

Use Settings or see [`.env.example`](../.env.example) for retained aliases. Other credential fields take `ADVISOR_SOURCE_<UPPERCASE_FIELD>` or `ADVISOR_BROKER_<UPPERCASE_FIELD>`.
For example, `ADVISOR_SOURCE_TRADIER_ACCESS_TOKEN` and `ADVISOR_BROKER_TRADIER_ACCESS_TOKEN` are independent.
Saved settings take precedence over environment defaults. Keep keys, private signing material and signed links out of chats, issues and public documentation.

## Adding a source

For an unlisted provider, add a Python adapter for its official API in [advisor/sources](../advisor/sources)
and register the roles in [connections.PROVIDERS](../advisor/connections.py). The dashboard does not send keys to arbitrary URLs.

1. Declare separate `market` and `broker` credentials as applicable. For API keys, use a secret field. Keep destinations fixed and reject redirects for authenticated requests. Use a public product name in cache keys. Never log a key, signed link or raw socket error.
2. List the available roles. A quote-only adapter can declare `quotes`, a daily series `history`, and historical minute bars `intraday`. Use `stock` when all three work. Other roles include `calendar`, `movers`, `options`, `chart_stream` and `order_stream`. Use `requires` to filter by plan. The settings page reads the same definitions as the service.
3. Set `news_poll` for scheduled news and `news_opt_in` to start disabled. Use stable, provider-specific article IDs. Follow the vendor's licensing rules for retention, sharing and model inputs. Keep personal links outside the research archive.
4. For charts, normalize timestamps and trade sizes. Set `chart_prices_only` when the feed supplies prices without trade sizes. Set `matching_bars = False` if the quote must stay out of the daily series. A chart update must never be a plan trigger.
   For a different streaming protocol, expose `chart_wire` on the adapter with a `status` dictionary and an async generator `batches(following)`. Follow only the symbols returned by `following()`. Yield [Pushed](../advisor/sources/stream.py) with per-symbol start times in `since` and complete minute snapshots in `built`, keyed by symbol and Unix minute start in seconds. Replace revisions and leave missing volume as `None`. See the [stream-only adapter test](../tests/test_source_routing.py).
5. Execution eligibility is off by default. Any exception needs evidence of current consolidated pricing and a fresh read at the desk. Account notifications can prompt a read. Only the desk can send a confirmed order or cancel it.
6. Exercise each supported task with fixtures, including missing permissions and source changes during reads. Update both capability tables and list the checks actually run in [Limits](limits.md). See [Contributing](../CONTRIBUTING.md) for the test commands.
