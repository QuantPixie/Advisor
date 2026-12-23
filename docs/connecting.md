# Market data and the brokerage account

Languages: [English](connecting.md) | [中文](zh/connecting.md)　·　[Back to the README](../README.md)

Settings keeps separate credentials for each connection.

- **Market data and news**: where prices, bars, option chains and news come from. These keys only read.
- **Brokerage account**: whose account is read for equity and positions and sent the orders you confirm.
  Only one account can trade.
- **Read-only accounts** under Settings → Brokerage account. Add up to five Alpaca or Tradier accounts with distinct names.
  Enter the Alpaca key ID and secret or the Tradier access token and optional account number.
  Use read-only credentials where available. The dashboard saves them privately and only lists the name and provider.
  Choose **Read and combine** on Overview to check them. Remove a connection to erase its saved credentials.
  This does not revoke a key at the broker or change the trading account.

Use [sources by task](sources.md) to choose a main quote, daily history, intraday history,
live chart, research option chain and market movers. Select any number of news and earnings sources.
A new data key never connects a brokerage account. Only a legacy installation with saved Alpaca keys
and no broker section retains its original dual use on migration. Changing brokerage credentials
disables order submission and voids standing instructions. Account streams are independent of charts.
moomoo, Public.com, Tradier, TradeStation and tastytrade offer optional order updates.
[moomoo's event stream](https://open.moomoo.com/api/trading/trade_event_push/subscription) covers all authorized accounts. The dashboard discards events for other accounts. Alpaca's start enabled.
A stream wakes the account reader. Only a broker receipt establishes an order's outcome.

| Provider | As market data and news | As the brokerage account | How it is connected |
| --- | --- | --- | --- |
| Alpaca | Trade updates, bars, option chains and Benzinga news for watchlist stocks. Price coverage and delay depend on the subscription. | Equity and positions (the options held and the account's option level among them), executions, the account's value over time, orders (a holding's target and stop can go as one order), price changes, cancellations, pushed order events; option orders can be sent from the dashboard too | Key ID and Secret Key from the Alpaca dashboard; paper and live each have a pair |
| moomoo | Periodic price snapshots, option chains, bars under an account quota, and news for stocks on the watchlist. Minute stream, earnings dates, movers and session state. | Funds and positions, executions, orders, cancellations. Live accounts only; no exits attached to an order, no target and stop as one order, no price change and no option order from the dashboard | An AppKey from the [moomoo open platform](https://open.moomoo.com/dashboard) with an Ed25519 public key uploaded; this is its REST API, which needs no OpenD |
| Robinhood | The assistant can look up quotes, fundamentals, earnings and news after sign-in. The dashboard gets its prices from a separate market data provider. | The dashboard reads and trades in the one active Agentic account authorized for trading. The assistant can make read-only queries within the sign-in permissions. | Set a dashboard password, sign in to Robinhood under Settings → Brokerage account, then select and save Robinhood as the broker. |
| Tradier | Quotes, daily and monthly bars, 1/5/15-minute bars (30-minute to 4-hour bars are built from 15-minute ones), option chains with greeks. No news. A sandbox token gives prices 15 minutes late and no greeks. Not yet tested with a real token. Production can stream trades. | Balances and positions (options held among them), today's orders, orders, cancellations. Extended-hours limit orders only during the session itself; no price change, no exits attached to an order, no target and stop as one order, no option order. Not yet tested with a real account. Optional order updates. | An Access Token from Tradier's API settings; the live account and the sandbox each have one, and the token decides which is used |
| Public.com | US stock and option quotes, regular-session stock bars and option chains with greeks. No news or price stream. Quotes are for research. | Balances and stock positions, recent stock executions, open orders, orders (day orders, regular or extended hours), price changes of a regular-hours order, cancellations. No exits attached, no target and stop as one order, no good-till-cancelled order, no option order or options held. No paper account. Not yet tested with a real account. Optional order updates. | A Secret from Public's API key settings; with several brokerage accounts, the end of the account number |
| tastytrade | Production reference quotes and dxFeed minute bars with permission. | Live or sandbox balances, stock and standard equity option positions, recent stock executions, working stock orders, preflight, submission and cancellation. Whole-share stock orders only. No repricing, combination orders, overnight orders or option orders. Optional order updates. | Personal OAuth, Client Secret, Refresh Token and environment. Data needs `read`. Trading also needs `trade`. |
| Webull (US) | — | Individual cash or margin account, balances and stock positions, open and historical orders, whole-share stock orders and cancellation of single orders. Day limit orders for extended hours. | An approved US Trading API application, App Key and App Secret, and Webull App verification if enabled |
| TradeStation | US equity snapshots and intraday, daily, weekly and monthly bars. Coverage follows account entitlements. Minute bars over an HTTP stream. | SIM or live USD equity account, balances, stock and verifiable option positions, working and historical orders, stock order preview, placement and cancellation. Optional order updates. | TradeStation API Key and Secret, registered callback and separate authorization for each role |
| Charles Schwab | US stock snapshots and bars, option chains and quotes. Market data entitlements determine coverage. No news. | Live balances, positions, simple stock orders and cancellations. Extended hours are limit orders only. No repricing or attached exits. | Individual Trader API app approved by [Schwab](https://developer.schwab.com/products/trader-api--individual), App Key and App Secret, a registered HTTPS callback and a separate sign-in for each role |
| Tiingo | 24×5 US stock reference quotes, intraday, daily and monthly bars. Power can also collect watchlist news. Price-only streaming. Grow adds the next earnings date and Pro adds movers. Business users need Venture or above. | — | API token. Leave the plan blank for Starter or enter Power for a Power subscription. |
| Alpha Vantage | End-of-day US stock quotes, daily and monthly bars, earnings calendar and movers. With a qualifying plan, realtime batch quotes, intraday bars and news on demand. The 600 and 1,200 requests/minute plans can read option chains. | — | API key. Leave the paid request limit blank for free access. Set it to the plan's limit after enabling realtime US data. |
| Twelve Data | US regular-session stock quotes, minute, hourly, daily and monthly bars. Price-only streaming. Grow adds the next earnings date and Pro adds movers. Business users need Venture or above. | — | API key. For a paid plan, set its API credits per minute. Display requires a plan with display rights. |
| Financial Modeling Prep | Regular-session US stock quotes, daily and intraday bars, and ticker news as allowed by the plan. No option chains. Trade streaming requires separate approval. Earnings, gainers, losers and most active stocks. | — | An API Key from the [FMP dashboard](https://site.financialmodelingprep.com/developer/docs/dashboard) |
| EODHD | US stock quotes delayed 15–20 minutes, daily bars, historical intraday bars, ticker news and end-of-day option chains with a separate subscription. Earnings calendar and minute stream. | — | An API Token from the [EODHD dashboard](https://eodhd.com/cp/dashboard) |
| Massive (formerly Polygon.io) | US stock snapshots, bars, option chains and ticker news. Stocks Basic has end-of-day prices and historical bars. An Options subscription controls options coverage. Starter adds movers and Advanced can stream second bars. | — | API Key from [Massive](https://massive.com/dashboard), plus the Stocks plan (defaults to Starter) |
| Finnhub | US stock quotes, North American company news and the earnings calendar; stock bars require premium data. Its calendar can be combined with other earnings sources. Stream trades independently of candle history. News streaming requires Premium. | — | API Key from [Finnhub](https://finnhub.io/dashboard) |
| Intrinio | Selected US stock feed, daily and intraday bars, option chains and optional company news. IEX and Nasdaq Basic also offer trade streams. | — | Intrinio API Key and the source names for your subscriptions |
| Marketstack | End-of-day quotes and bars on Free, intraday bars on Basic or higher, and last-trade snapshots on Professional or higher. | — | Marketstack API Key and plan name. HTTPS is available on Free |
| ORATS | Supplemental US options research: delayed or live chain snapshots, bids and asks, implied volatility and Greeks. Stock quotes and charts still come from the stock data source. | — | ORATS Data API token, eligible plan, and **Options data source → ORATS** under Settings |
| RTPR Wire | Company press releases for watched stocks, archived and assessed by default once enabled, with a separate control for alerts. See [usage limits](sources.md#rtpr-releases). | — | Use `RTPR_API_KEY` or the [RTPR API key](https://rtpr.io/docs) field. Enable it under News sources. |

These three connections poll prices for display and research. Their quotes cannot be used to check or
trigger orders. They were implemented from official REST docs and exercised on simulated API replies.
Free keys for all three were checked live on December 11, 2026; paid features remain untested.

- [Tiingo](https://www.tiingo.com/documentation/equity-realtime-stock-data) reports a derived reference
  price that may be a midpoint. Daily and monthly bars use its adjusted series. Starter allows 50 requests
  per hour and 1,000 per day. Enable Tiingo news in Settings with an eligible plan to collect it every
  15 minutes by default.
- [Alpha Vantage](https://www.alphavantage.co/documentation/) allows 25 calls per day on the standard
  free plan. Free daily history contains up to 100 bars. Stock history here is unadjusted, and paid
  intraday bars are limited to the latest 30 days and intervals from 1 minute through 1 hour. News is
  off by default and can be enabled for lookups and backfills in Settings. News reads cost one call per
  ticker and run without their own periodic poll.
- [Twelve Data](https://twelvedata.com/pricing) charges one credit per symbol for quotes or bars, 20 per symbol for the next earnings date, and 200 for both movers lists together.
  Basic allows 8 per minute and 800 per day and is licensed for personal non-display use. Choose a plan
  with display rights for viewing the data in Advisor. This connection handles US regular-session data,
  with split-adjusted bars and a maximum of four 5,000-bar pages per request for each symbol.

Enable Alpaca news with market credentials to receive Benzinga news over WebSocket for the watchlist.
This works with any main quote source and with no brokerage account connected.
When Alpaca confirms a subscription on a new connection, the dashboard checks recent history once
in the background (up to two days and 100 articles) to catch news published while it was offline;
pushed news keeps arriving meanwhile.
Adding a stock and explicitly looking up its news also use Alpaca's historical REST endpoint.

Under **Settings → Market data and news**, Google News and SEC filings each have a switch and a
polling interval in whole seconds. Both default to 180 seconds. If you previously set a shared news
interval, both start at that value and can be changed independently. With moomoo news enabled,
watchlist news is polled every 90 seconds by default and has its own interval. Individual news requests
are spaced at least 2 seconds apart. After a rate limit, the dashboard waits at least as long as
`Retry-After` specifies, or 60 seconds when that header is missing. After a gateway timeout
(HTTP 504), it waits at least 2 seconds. In either case it can retry the same page once.
To see those articles, choose "moomoo stock news"
under "Source" on the News page.

During a poll, screening can start as each moomoo page arrives or each Google News or SEC
query returns for a stock. An article found under several stocks keeps one record with all its
tags. If a later request fails, earlier results stay in the news library. The last successful
poll time does not advance when the source reports an error.

**System status** separates the main quote, chart stream, news and broker updates. The dashboard
can show a connected socket before the first event. Poll times also include successful queries with
no new articles.

**moomoo** has every request signed with an Ed25519 private key. "Generate a key pair" on the Settings page
makes one on the server: the private half is stored there and never passes through the browser, the public
half is shown once for you to upload to the AppKey, whose id you then fill in. With several US accounts the
"account" field takes the end of the card number. A live check with the same market credentials returned
an AAPL quote, news for AAPL and keyword search results. Its watchlist news has been in daily use since
1 December 2026. Live brokerage access and order submission still await verification.

**Robinhood** publishes no API for stocks: the libraries that trade there drive the private interface of its
own apps with your password, against its terms, and this service does not. What it offers outside software
is an MCP server for AI agents, opened by signing in at Robinhood in a browser. It then sends the browser back to the service's local callback,
`http://localhost:<port>/api/connections/robinhood/callback` (`8600` by default). If the dashboard
runs on another machine and the callback page cannot load, copy that address from the browser
into the Settings page.
A dashboard password is required before signing in. The dashboard uses the one active Agentic account
authorized for trading. It blocks brokerage access if it cannot identify exactly one. The assistant gets
only read tools (`get_…` and `search`). The trading desk uses `review_equity_order` to check the ticket,
`place_equity_order` with the original `ref_id` to send a confirmed order, and `cancel_equity_order` to
cancel a selected order. One read-only check with a real login found 100 tools and exactly one eligible
account. No live order was placed or cancelled.

**Tradier** and **Public.com** follow their official API documentation as read on 2026-12-10. Neither
has been tried with a real token or account yet: the tests run against stand-ins built from that
documentation. A Tradier token is tried on the live API first and on the sandbox if the live API does
not know it. Orders carry the dashboard's own id (Tradier's `tag`, Public's `orderId` derived from it), so an
order nobody answered can be looked up once by that id. Tradier only lists the current day's orders,
so an order of unknown fate from an earlier day cannot be found there and stays blocked until you
dismiss it. Public's API key is exchanged for an access token that lasts an hour and is renewed before
it runs out.

**Public.com market data** follows the official API docs as read on December 11, 2026. The personal API
has no API fee and requires an eligible brokerage account with the `marketdata` scope. [Public Individual API](https://public.com/api)
describes stock and option snapshots as real-time but does not promise consolidated exchange coverage.
QuantPixie uses those prices for research. Select a source with execution quotes to check or trigger orders.
The same Secret and account suffix in both settings share the token. The chart requests regular-session
history at 1, 5, 15 and 30 minutes, hourly, daily and monthly, and builds 4-hour bars from hourly ones.
The provider does not publish history limits by interval or the split-adjustment policy for these bars.

**FMP and EODHD** follow their official APIs as documented on December 11, 2026. Their responses
are tested against examples, and free keys for both were checked live that day; paid features
remain untested. Select either one for research,
then choose a source with execution quotes when you need an order checked against the market or
a price to trigger an advance confirmation. Both build monthly bars from daily bars. Their ticker
news starts off. When enabled under **Market data and news**, FMP checks every 5 minutes and
EODHD every 15 minutes by default.

- **[FMP plans](https://site.financialmodelingprep.com/pricing-plans):** Basic allows 250 requests
  per day and quotes and daily bars for selected stocks. Starter adds intraday bars from 5 minutes
  to 4 hours and ticker news. Premium adds 1-minute bars and batch quotes.
  If FMP has approved your [US equities WebSocket](https://site.financialmodelingprep.com/developer/docs/websocket-api) application on Ultimate, enter `ultimate` in **FMP streaming access** to enable the live chart choice. This is FMP's legacy endpoint. Only trades update the chart.
- **[EODHD plans](https://eodhd.com/help/plans):** Free provides 20 credits per day and one year
  of daily history. Each stock snapshot costs one credit per ticker and a news request costs five
  per ticker. Intraday history needs a paid plan and can finalize hours after the session. The
  [US Stock Options Marketplace](https://eodhd.com/marketplace/unicornbay/options) subscription
  supplies the latest end-of-day chain, with greeks and open interest where available. Limits or
  unreadable rows that cut the chain short are flagged in analysis. These prices are for research.
  Stock historical prices are adjusted for splits, before daily bars are combined into months.

**Massive** reads US stock prices and split-adjusted bars. Enter `Basic` for published daily closes
and up to two years of bars after the trading day ends. Basic allows five API requests a minute,
shared across prices, charts and news. `Starter` and `Developer` read snapshots delayed by 15 minutes.
`Advanced` can read real-time snapshots. To read option chains and their available Greeks, the key
needs an Options entitlement. The Massive news API updates hourly and is available on the free Stocks
plan. Enable Massive news separately in Settings. It then polls every 3,600 seconds by default,
including when another provider supplies prices. On Basic, requests for several symbols filter
only the 1,000 most recent articles in the provider's feed.
Sources: [Stocks plans](https://massive.com/stocks), [Options snapshots](https://massive.com/docs/rest/options/snapshots/option-chain-snapshot), [News](https://massive.com/docs/rest/stocks/news).

**Finnhub** provides US stock quotes, North American company news and earnings dates on the free key.
The stock quote has no volume or best bid and ask. Historical candles require Stock Candles Premium.
The live chart can use trade messages independently. Premium news shares the socket when enabled.
[API reference](https://finnhub.io/docs/api).

For the next earnings date, combine the [available calendars](sources.md)
independently of price and news. The stock page names sources that agree, shows
different dates, and gives precedence to a company-confirmed date. A listed date can still change.
When none is available the estimate from the last results can be weeks out. For results after
the close, the implied move uses the first expiry after that date.

Finnhub's company news starts off: on the free plan it is mostly syndicated from Yahoo and repeats what
Google News already brings. When enabled under **Market data and news**, it is polled every 300
seconds by default.

The first checks of Massive and Finnhub used REST fixtures and free keys on December 11, 2026.
See the [new checks](limits.md#source-trials) for streaming results. Other paid
features remain untested. Their prices are available for charts and research. The order desk requires an eligible execution quote
before it can check or trigger an order.

**TradeStation** requires a TradeStation API Key and Secret and a [registered OAuth callback](https://api.tradestation.com/docs/fundamentals/authentication/auth-code/).
In Settings, set an access password. In each card you want to use, choose SIM (the default) or live,
start authorization, and paste back the full address after TradeStation redirects your browser.
Use the callback registered on your API key, such as `http://localhost:8080`. If the local page
cannot load, copy its address anyway. Advisor stores tokens on the server and refreshes them.
For multiple active USD cash or margin accounts, enter the intended account's four-digit suffix.

Orders use the regular session. Supported single stock orders are Market (DAY), Limit, StopMarket
and StopLimit (DAY or GTC). Preview checks the request with TradeStation before Advisor submits it.
Repricing, extended hours, multi-leg and option orders are outside this integration. Choose a
separate market source that provides the trading session, such as Alpaca. Orders that need a
price check also require that market source to support checks. The REST snapshot is for research.
The v3 option chains and spread quotes use streaming, and this connection supplies no news.

TradeStation accepts a deduplication key at submission and serves order details by its own broker
order ID. If the acknowledgement is lost, Advisor keeps the result unknown and does not resend.
Check the original order at TradeStation, then dismiss it in Advisor to unblock the stock.
TradeStation lists a USD 10,000 funded account minimum for an individual API key. API access has
no subscription fee, and market data charges may apply. [API eligibility and fees](https://www.tradestation.com/ai-api/)
Built from the
[official REST specification](https://api.tradestation.com/docs/specification/) and exercised with mocked responses.

**Charles Schwab** requires an approved Individual Trader API app. Enable Market Data Production
for quotes and market hours, and Accounts and Trading Production for the brokerage role. Set a
dashboard password first. In either connection card, enter the App Key, App Secret and the exact
HTTPS callback URL registered in the developer portal. Use a callback you control, such as an
approved HTTPS loopback URL. Open the authorization page, then copy the complete URL from the
browser address bar after Schwab redirects it. Paste it back into the same card promptly. If Schwab
sees several accounts, enter the four-digit suffix of the account you want. The server holds the
tokens and renews the 30-minute access token while the grant is valid. After up to seven days, sign
in and authorize again. Reauthorizing the selected brokerage account turns off order submission and
ends its prior advance authorizations.

The brokerage role sends whole-share market, limit, stop and stop-limit orders; a market order is
for the day only. Supported limit orders can include extended hours. Schwab assigns the ID on
receipt. If no verifiable ID is returned, check in Schwab before dismissing the unknown order in
Advisor. Advisor does not retry it. There is no paper account. Live validation is still pending.
For price-based checks or advance orders with this broker, choose a separate market source that
supports order checks. The Schwab market connection uses its stock quotes for display and research.

**tastytrade** uses a personal OAuth application with a personal grant. Copy its Client Secret and
Refresh Token from My Profile → API. The Client ID is optional. Choose `sandbox` for simulated orders
or `production` for the live account: the two environments use separate credentials. Set a unique
account number suffix if more than one active account is visible. The dashboard refreshes access
tokens before their 15-minute expiry. Placing or canceling orders requires the account owner's
authority and the `trade` scope. [OAuth setup](https://developer.tastytrade.com/docs/authentication/oauth2/).

The dashboard sends whole-share market (day only), limit, stop and stop-limit orders. Extended-hours
limit orders use `Ext` or `GTC Ext`. A broker dry run checks the exact order before confirmation and
again before submission. Warnings stop submission, and an uncertain receipt is searched by the
original external identifier. A miss leaves the result unknown. Repricing would need its own
confirmation and checks for the original and replacement orders, so repricing stays in tastytrade.
A separate production data connection with read access can supply reference prices and, with
the necessary entitlements, streaming minute bars. Select another provider for history. The sandbox has
no REST quotes.
[Order documentation](https://developer.tastytrade.com/docs/concepts/orders-and-order-types/) ·
[Sandbox limits](https://developer.tastytrade.com/sandbox).

**Webull (US)** requires [at least USD 100 in net account value](https://www.webull.com/help/faq/10512-Application-Programming-Interface-APIs)
and an approved [US individual Trading API application](https://developer.webull.com/apis/docs/authentication/IndividualApplicationAPI/).
Fill in the App Key and App Secret. If there is more than one individual cash or margin account, enter
the last few digits of the account number. With two-factor verification enabled, set a dashboard password,
choose **Request Webull App verification**, authorize in the app within five minutes, then choose **Check
Webull verification**. The server saves the access token and does not send it to the browser.

The dashboard implements whole-share market, limit, stop and stop-limit stock orders during regular
hours, and day limit orders for extended hours. Open and historical orders can lag. A lost order receipt
is looked up by the original client order ID. If it is absent, including a Webull HTTP 417 saying
the order is not present, the result stays unknown. The dashboard does not resend the order.
Repricing, attached exits, combo orders, overnight trading and option orders remain in Webull.
Choose a separate market feed that provides the trading session, such as Alpaca. Webull's retail stock
REST market data requires a separate [Non-Display subscription](https://developer.webull.com/apis/docs/market-data-api/overview/)
and is not used for dashboard charts.

**Intrinio** exposes several stock feeds. Set the stock source to `delayed_sip` (the default), `iex`,
`iex_delayed`, `nasdaq_basic`, `cboe_one_delayed` or `eod`, according to your subscription. Intraday
bar feeds have separate API names. The dashboard chooses a matching interval source by default
and accepts the source name of your interval package as an override. Daily history and option chains
also require their respective permissions. Set the options source to `eod`, `delayed` or `realtime`
to read published chains. Enable company news separately, with a 900-second default polling interval.
[Intrinio stock quotes](https://docs.intrinio.com/documentation/web_api/get_security_realtime_price_v2) ·
[Intrinio intraday bars](https://docs.intrinio.com/documentation/web_api/get_security_interval_prices_v2).
With an active real-time `iex` or `nasdaq_basic` subscription you can also select Intrinio for live charts.
The [official equities protocol](https://github.com/intrinio/intrinio-realtime-python-sdk/blob/master/intriniorealtime/equities_client.py) supplies trade prices and sizes for individual tickers. Checked with fixtures only.

**Marketstack** defaults to `Free`. HTTPS is available on that plan, with one year of EOD history and
100 requests per month, counted per symbol. Four watchlist symbols plus the benchmark ETF use
100 requests in 20 sessions at one quote read per symbol per session. History reads, manual queries,
extra pages and other consumers of the key also count. The service caches Free quotes and daily bars
by published trading day, and applies a local rolling allowance for the current process.
Basic includes 15-minute and longer intervals and intraday reference quotes. Professional and Business
add 1- and 5-minute bars and the last-trade quote endpoint. Without IEX TOPS entitlement, the
intraday snapshot can be a derived price. Credentials always go through HTTPS. If access is
refused, the adapter reports the error without attempting HTTP.
[Marketstack plan limits](https://marketstack.com/pricing) ·
[Marketstack v2](https://docs.apilayer.com/marketstack/docs/marketstack-api-v2-v-2-0-0).

Both feeds are for charts and research. Their quotes cannot check or trigger orders. The integrations
are based on official documentation checked December 11, 2026 and have simulated response tests.
Neither has been checked with an authenticated key yet.

**ORATS** is an optional source for options research. Paste a Data API token and select ORATS under
**Settings → Market data and news → Options data source**. Leave the selection on the stock data
source to keep its existing option data. ORATS Delayed is about 15 minutes behind. Enter Live only
if your plan includes live data and you have signed the required agreements. The app reuses short
chain reads to limit repeated requests. In the current process, local request ceilings follow the 20,000 request
Delayed and 100,000 request Live plans per rolling 30 days, including if the vendor plan allows more.
See the [plan and entitlement details](https://orats.com/data-api).

Use a separate stock feed for all stock quotes and charts. ORATS's underlying value comes from
option pricing, so its stock fields never feed the chart. Without a stock feed, the dashboard cannot
draw stock charts or select a stock-price window for the ORATS chain. The paired strike endpoint
does not give exact contract identifiers for both sides, so those rows carry research identifiers.
The separate OCC lookup can read quotes by the vendor's exact option symbol. Neither can supply an
order check or an executable option plan. See the [delayed API](https://orats.com/docs/delayed-data-api)
and [live API](https://orats.com/docs/live-data-api).

**Databento** is not connected in this release. Its [Historical HTTP service](https://databento.com/docs/api-historical)
can read data within exchange licensing and availability limits. Current trades and intraday replay use
the separate [Live service](https://databento.com/docs/quickstart/choose-service). An integration needs a
dedicated Live collector for current quotes and budget controls for usage-based historical requests.
The dashboard's automatic polling and chart backfills could otherwise produce unexpected charges.

## Access from another device

The default address is `127.0.0.1:8600`. Before exposing the dashboard beyond
this computer, set a password in **Settings → Access and orders** or set
`ADVISOR_PASSWORD` on the server. Once a broker is connected, setting the first
password from the dashboard may require proof through the broker's credential.

`ADVISOR_HOST` accepts a comma-separated list of bind addresses. For example,
`ADVISOR_HOST=10.0.0.5,127.0.0.1` binds to the private network and loopback.
Set `ADVISOR_PUBLIC_URL` to the address other devices should use for alert links.
Use HTTPS outside a private network. Keep `.env` and the Advisor data directory
private. See the [security guide](../SECURITY.md) for deployment details.
