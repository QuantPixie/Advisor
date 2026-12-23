# 行情数据与券商账户

语言：[English](../connecting.md) | [中文](connecting.md)　·　[返回 README](../../README.zh.md)

在设置页分别填写各类连接的凭据。

- **行情与新闻数据**：价格、K 线、期权链和新闻从哪里来。这里的密钥只用来读数据。
- **券商账户**：读取净值与持仓、提交你确认过的订单，用的是哪家券商的哪个账户。同时只有一个账户能交易。
- **只读账户**。在「设置 → 券商账户」下，最多添加 5 个 Alpaca 或 Tradier 账户。给每个账户起不同的别名。
  Alpaca 填 Key ID 和 Secret Key，Tradier 填 Access Token，账户编号可选。尽量使用只读凭据。
  看板在本地保存凭据，列表只显示别名和券商。到概览点「读取并合并」即可核对。移除连接会清除本地保存的凭据，不会撤销券商那边的密钥，也不会切换交易账户。

在[按用途组合数据源](sources.md)中查看主报价、日线、历史分时、实时分时、研究期权链和异动榜各支持哪些来源。
新闻和财报日历可多选。新增行情凭证不会连接券商。只有已保存 Alpaca 密钥、尚无券商配置的旧版看板在升级时沿用原来的双重用途。
更换券商凭证后，下单开关关闭，已有预授权作废。订单推送与图表分开设置，Alpaca 默认开启，moomoo、Public.com、Tradier、TradeStation 和 tastytrade 可选。
[moomoo 交易事件](https://open.moomoo.com/api/trading/trade_event_push/subscription)在认证后覆盖获准的全部账户。看板只处理所选账户的提醒，其他账户的消息会丢弃。
收到推送会重新核对账户，委托结果以券商回执为准。

| 提供方 | 作为行情与新闻数据 | 作为券商账户 | 怎么接入 |
| --- | --- | --- | --- |
| Alpaca | 成交价推送、K 线、期权链和自选股的 Benzinga 新闻。行情范围和延迟取决于订阅套餐。 | 净值与持仓（含期权持仓和期权权限）、成交记录、净值走势、下单（持仓的止盈和止损可以合成一张单）、改价、撤单、订单状态推送；期权委托也可以从看板提交 | 在 Alpaca 控制台生成 Key ID 和 Secret Key；模拟盘和实盘各有一组 |
| moomoo | 定时刷新行情快照，可读期权链、K 线和自选股新闻。K 线额度按账户资产分级。分钟线推送、财报日历、涨跌榜和交易时段。 | 账户资金与持仓、成交记录、下单、撤单。只接实盘账户；不支持随单附带止盈止损，不能把持仓的止盈和止损合成一张单，不支持从看板改价或下期权单 | 在 [moomoo 开放平台](https://open.moomoo.com/dashboard) 申请 AppKey，上传 Ed25519 公钥；用的是它不需要 OpenD 的 REST 接口 |
| Robinhood | 登录后，助理可查询行情、基本面、财报和新闻。看板行情由单独接入的行情源提供。 | 看板读取唯一一个获准交易的活跃 Agentic 账户，并提交你确认的订单。助理可以在登录授权范围内只读查询。 | 先设看板访问密码，再到「设置 → 券商账户」登录并授权，选中 Robinhood 后保存。 |
| Tradier | 报价、日线和月线、1/5/15 分钟线（30 分钟到 4 小时线由 15 分钟线合成）、带希腊值的期权链。没有新闻。模拟盘（Sandbox）令牌的价格延迟 15 分钟，也没有希腊值。尚未用真实令牌验证。实盘可接收成交推送。 | 资金与持仓（含期权持仓）、当日订单、下单、撤单。盘前盘后限价单只能在该时段内下；不支持改价、随单止盈止损、持仓止盈止损合成一张单和期权委托。尚未用真实账户验证。可开启订单推送。 | 在 Tradier 的 API 设置页复制 Access Token；实盘和模拟盘各有一个，填哪个就连哪个 |
| Public.com | 美股和期权报价、美股常规时段 K 线、带希腊值的期权链。报价用于研究。无新闻或行情推送。 | 资金与股票持仓、近期股票成交、在挂订单、下单（当日有效，常规或盘前盘后）、常规时段挂单改价、撤单。不支持随单止盈止损、持仓止盈止损合成一张单、撤销前有效单、期权委托和期权持仓。没有模拟盘。尚未用真实账户验证。可开启订单推送。 | 在 Public 的 API 密钥设置页生成 Secret；名下有多个券商账户时填账号后几位 |
| tastytrade | 实盘参考报价和具备权限的 dxFeed 分钟线。 | 读取实盘或模拟盘余额、股票与标准股票期权持仓、近期股票成交、股票挂单。支持整股委托的预检、下单和撤单。暂不支持改价、组合单、夜盘单和期权委托。可开启订单推送。 | 行情仅需 `read`，交易另需 `trade`。填写个人授权的 Client Secret、Refresh Token 和环境（`sandbox` 或 `production`）。 |
| Webull（美国） | — | 个人现金或保证金账户、资金与股票持仓、挂单与历史订单、整股下单和单笔撤单。盘前盘后只接当日有效限价单。 | 获批的美国个人交易 API、App Key 和 App Secret，若开启两步验证还需通过 Webull App 授权 |
| TradeStation | 美股报价快照、分时线、日线、周线和月线，覆盖范围取决于账户行情权限。可订阅 HTTP 分钟线。 | 模拟盘或实盘美元股票账户、资金、股票与可核实的期权持仓、挂单与历史订单、股票订单预检、提交与撤单。可开启订单推送。 | TradeStation API Key、Secret 和已注册的回调地址，行情和券商分别授权 |
| Charles Schwab | 美股报价、K 线、期权链和期权报价，覆盖范围取决于账户行情权限。没有新闻。 | 实盘资金与持仓、单笔股票委托、撤单。盘前盘后只接限价单。不支持改价或组合止盈止损。 | 获批的 [Schwab](https://developer.schwab.com/products/trader-api--individual) 个人 Trader API 应用、App Key 和 App Secret、已注册的 HTTPS 回调地址。两个角色分别授权 |
| Tiingo | 24×5 美股参考报价、分时线、日线和月线。Power 套餐可采集自选股新闻。推送只含价格。 | — | API Token。套餐留空使用 Starter 限额，订阅 Power 后填 Power。 |
| Alpha Vantage | 美股收盘报价、日线、月线、财报日历和异动榜。开通相应付费权限后可读实时批量报价、分时线和按需新闻，600 或 1200 次/分钟套餐可读期权链。 | — | API 密钥。免费密钥的付费限额留空。开通美股实时行情后，填写套餐的每分钟请求数。 |
| Twelve Data | 美股常规时段报价、分钟线、小时线、日线和月线。可订阅价格推送。下次财报日期需 Grow，涨跌榜需 Pro，企业用户需 Venture 或以上。 | — | API 密钥。付费套餐填每分钟 API 点数。在看板上展示数据需要相应套餐权限。 |
| Financial Modeling Prep | 美股常规时段报价、日线、分时 K 线和个股新闻，范围依套餐而定。无期权链。另可订阅逐笔成交。财报日历、涨跌和活跃榜。 | — | 在 [FMP 账户页面](https://site.financialmodelingprep.com/developer/docs/dashboard) 复制 API Key |
| EODHD | 延迟 15–20 分钟的美股报价、日线、分时历史、个股新闻。收盘后更新的期权链需单独订阅。支持财报日历和分钟线推送。 | — | 在 [EODHD 账户页面](https://eodhd.com/cp/dashboard) 复制 API Token |
| Massive（原 Polygon.io） | 美股快照、K 线、期权链和个股新闻。免费 Basic 档有收盘后价格和历史 K 线；期权覆盖取决于期权套餐。Starter 起提供涨跌榜，Advanced 可订阅秒线。 | — | 在 [Massive](https://massive.com/dashboard) 获取 API Key，并选填实际股票套餐（默认 Starter） |
| Finnhub | 美股报价、北美个股新闻和财报日历；K 线需要付费行情权限。财报日历可与其他来源一起开启。成交推送独立于历史 K 线，新闻推送需 Premium。 | — | 在 [Finnhub](https://finnhub.io/dashboard) 获取 API Key |
| Intrinio | 指定行情源的美股报价、日线和分时线、期权链及可选的公司新闻。IEX 和 Nasdaq Basic 可另选逐笔推送。 | — | Intrinio API Key 及已订阅的行情源名称 |
| Marketstack | 免费档可查收盘价和日线；Basic 及以上可查分时线，Professional 及以上可查最新成交价。 | — | Marketstack API Key 与套餐名称。免费档可用 HTTPS |
| ORATS | 单独的美股期权研究数据：延迟或实时链快照、买卖报价、隐含波动率和希腊值。股票报价和 K 线仍由股票行情源提供。 | — | ORATS Data API 的 Token 和相应套餐。在设置的「期权数据源」中选 ORATS |
| RTPR Wire | 自选股的公司新闻稿，启用后默认入库并参与研判，提醒推送另行开启。见[权限与限制](sources.md#rtpr-新闻稿)。 | — | 设置 `RTPR_API_KEY` 或在接入卡片填入 [RTPR 密钥](https://rtpr.io/docs)，再到新闻来源启用。 |

这三家通过定时查询提供研究与图表所用的价格。其报价不能用来核对或触发订单。
接入按官方 REST 文档实现，已用模拟接口回复验证；三家的免费密钥已于 2026 年 12 月 11 日实测，付费功能未测。

- [Tiingo](https://www.tiingo.com/documentation/equity-realtime-stock-data) 的参考价可能采用买卖中间价。
  日线和月线使用复权数据。Starter 每小时 50 次、每天 1000 次查询。有新闻权限时可在设置里开启，
  默认每 15 分钟采集一次。
- [Alpha Vantage](https://www.alphavantage.co/documentation/) 标准免费档每天 25 次查询，日线最多 100 根。
  股票历史使用不复权数据。付费分时线查询最近 30 天，支持从 1 分钟到 1 小时间隔。
  新闻默认关闭，开启后支持按需查询和回补，每只股票消耗一次额度，没有定时轮询。
- [Twelve Data](https://twelvedata.com/pricing) 查报价或 K 线每次每只股票扣 1 点。查下次财报每只扣 20 点，查询涨跌两个榜单共扣 200 点。
  Basic 每分钟 8 点、每天 800 点，只许可个人非展示用途；在 Advisor 展示行情须选择有显示权利的套餐。
  这里读取常规时段数据，K 线按拆股复权，每只股票一次请求最多查 4 页，每页 5000 根。

填入行情凭证并开启 Alpaca 新闻后，看板会通过 WebSocket 订阅自选股的 Benzinga 新闻，主报价可以另选，也可以不接券商。
每次建立新连接并确认订阅后，看板会在后台补查一次近期新闻，
最多回看两天、100 篇，补查期间继续接收推送。新加股票时回补历史新闻、按需查询新闻也使用 Alpaca 的历史接口。

在「设置 → 行情与新闻数据」中，Google 新闻和 SEC 公告各有开关，查询间隔可以分别填写正整数秒，
默认都是 180 秒。升级前设过统一间隔的，两项都沿用原值，此后可以单独修改。接入并开启 moomoo 新闻后，
看板默认每 90 秒查询一次自选股新闻，这个间隔可以单独调整。单次新闻请求至少间隔 2 秒。遇到限流时，看板按
`Retry-After` 给出的时间等候，未提供时等 60 秒。遇到网关超时（HTTP 504）时至少等 2 秒。两种情况都可以重试同一页一次。
在新闻库的「来源」中选「moomoo 个股新闻」即可查看报道。

轮询时，moomoo 每返回一页新闻，Google 新闻或 SEC 每查完一只股票，已收到的报道就可以开始初筛。
同一篇报道只保存一份，后续查到的关联股票会补上。后面的请求失败时，已入库的报道仍会保留。
本轮若有来源报错，该来源的最近成功查询时间不会更新。

「系统状态」分开显示主报价、图表、新闻和券商推送。推送连接成功后可能还没有收到数据。轮询显示最近成功查询的时间，没查到新稿也会更新。

**moomoo** 的每个请求都要用一把 Ed25519 私钥签名。设置页的“生成一对密钥”会在服务器上生成：私钥直接存在
服务器上、不经过浏览器，公钥显示一次，由你上传到 moomoo 的 AppKey 里，再把得到的 AppKey ID 填回来。
名下有多个美股账户时要在“账户”一栏填卡号的后几位。同一组行情凭证已实测取得 AAPL 报价、个股新闻和关键词
搜索结果，2026 年 12 月 1 日起每天用它接收自选股新闻。券商账户读取和下单仍待实盘验证。

**Robinhood** 没有公开的股票接口：市面上能在 Robinhood 交易的库走的都是它自家 App 的私有接口，要你的密码，
违反它的条款，这里不用。它官方给外部软件的通道是面向 AI 代理的 MCP 服务，在浏览器里登录并授权。登录完成后
Robinhood 会把浏览器送回服务的本机回调地址
`http://localhost:<端口>/api/connections/robinhood/callback`（默认端口为 `8600`）。若看板运行在另一台
设备上，回调页面打不开，可以把浏览器地址栏里的完整地址粘贴回设置页。接入前需要先设看板访问密码。看板只使用唯一一个
获准交易的活跃 Agentic 账户。无法确定唯一账户时，券商连接不会启用。助理只能使用只读工具（`get_…` 和
`search`）。交易台用 `review_equity_order` 核对订单，用 `place_equity_order` 携带原 `ref_id` 提交你确认的
订单，并用 `cancel_equity_order` 撤销指定订单。在一次真实登录的只读核对中，工具清单有 100 项，恰好有一个
符合条件的账户。未在真实账户提交或撤销订单。

**Tradier** 和 **Public.com** 按 2026 年 12 月 10 日查阅的官方 API 文档实现，还没有用真实令牌或账户试过；
测试跑的是按文档搭的替身。Tradier 的令牌先在实盘接口上试，实盘不认再试模拟盘。订单带着看板自己的编号
（Tradier 的 `tag`，Public 由它推出的 `orderId`），没有收到答复的订单可以按这个编号查一次。Tradier 只列出当天
的订单，前一天结果不明的订单在那里查不到，会一直挡着这只股票，直到你手动确认作废。Public 的 API 密钥先换成
一小时有效的访问令牌，到期前自动续上。

**Public.com 行情**按 2026 年 12 月 11 日查阅的官方接口文档实现。[个人 API](https://public.com/api)
无需付 API 费用，需有符合条件的证券账户和 `marketdata` 权限。接口将股票和期权快照描述为实时，但没有承诺全市场
合并行情，因此看板只用于研究。需核对或触发订单时，请选择支持交易核价的行情源。两处填相同的 Secret 和账户尾号时会
共用访问令牌。常规时段历史支持 1、5、15、30 分钟线、小时线、日线和月线，4 小时线由小时线合成。官方文档没有写明
各周期历史的保留范围，也没有说明是否对拆股做了复权。

**FMP 和 EODHD** 按 2026 年 12 月 11 日查阅的官方 API 文档实现，已用文档里的返回示例测试，
两家的免费密钥已于当天实测，付费功能未测。两家可用于看行情和研究，月线由日线合成。要按行情核对订单或按价格触发预授权委托时，
需使用支持交易核价的行情源。两家的个股新闻默认关闭，在「行情与新闻数据」中开启后，FMP 默认每 5 分钟、
EODHD 默认每 15 分钟查询一次。

- **[FMP 套餐](https://site.financialmodelingprep.com/pricing-plans)**：Basic 免费档每天 250 次请求，
  仅有部分股票报价和日线。Starter 可查个股新闻和 5 分钟到 4 小时 K 线。Premium 加上 1 分钟线和批量报价。
  已开通 [美股 WebSocket](https://site.financialmodelingprep.com/developer/docs/websocket-api) 的 Ultimate 用户，在「FMP 推送权限」填 `ultimate`，才可选择 FMP 作为实时分时源。这个接口标记为 Legacy。本版只用成交更新图表。
- **[EODHD 套餐](https://eodhd.com/help/plans)**：免费档每天 20 次额度，日线可回看一年。
  股票快照一次每只耗 1 次，新闻一次每只耗 5 次。分时历史需要付费，K 线可能在收盘数小时后才定稿。
  [美股期权 Marketplace](https://eodhd.com/marketplace/unicornbay/options) 需单独订阅，收盘后更新的
  期权链在来源提供时包含希腊值和未平仓量。分页受限或数据读不全时，研判材料会标记缺口。
  期权报价只用于研究。历史股价按拆股调整后再合成月线。

**Massive** 读取美股价格和按拆股调整的 K 线。免费档填写 `Basic`，可查已公布的收盘价和最近两年的历史 K 线。
价格、图表和新闻共用每分钟 5 次请求的额度。`Starter` 和 `Developer` 读取延迟 15 分钟的盘中快照，
`Advanced` 可读实时快照。期权链和希腊值由期权套餐权限决定。免费股票档也可读个股新闻，接口每小时更新，
新闻在设置中单独开启，开启后默认每 3,600 秒查询一次，即使当前价格来自另一家。Basic 同时查多个股票时，
仅从新闻源最新的 1,000 篇中筛选。
参见[股票套餐](https://massive.com/stocks)、[期权快照](https://massive.com/docs/rest/options/snapshots/option-chain-snapshot)和[新闻接口](https://massive.com/docs/rest/stocks/news)。

**Finnhub** 免费密钥可读美股报价、北美个股新闻和财报日历。报价没有成交量和买一卖一价。
历史 K 线需要 Stock Candles Premium 权限。图表可以单独订阅成交，开启 Premium 新闻推送时两者共用一个连接。

可以组合使用[表中提供财报日历的来源](sources.md)，与报价和新闻分开设置。
多家给出相同日期时，个股页会列出来源。有分歧时保留不同日期，公司已确认的优先。未确认日期可能变化。
都查不到时，根据上一次财报推算，可能相差几周。盘后发布时，期权隐含波幅取发布日之后第一个到期日。

Finnhub 的个股新闻默认关闭：它的免费新闻大多转载自 Yahoo，和 Google 新闻重复。在「行情与新闻数据」中开启后，
默认每 300 秒查询一次。
参见 [Finnhub API](https://finnhub.io/docs/api)。

Massive 和 Finnhub 的 REST 接口于 2026 年 12 月 11 日用模拟响应及免费密钥验证。最新推送结果见[数据源实测](limits.md#source-trials)。
两家的价格可用于图表和研究，核对或触发订单仍须使用合格的主报价。

**TradeStation** 需要 API Key、Secret 和[应用已注册的 OAuth 回调](https://api.tradestation.com/docs/fundamentals/authentication/auth-code/)。
先设置看板访问密码。行情和券商在各自卡片里选择模拟盘（默认）或实盘，打开授权页，在券商跳转后粘贴地址栏的完整地址。
请使用已注册地址，例如 `http://localhost:8080`。本地回调页面打不开时也可以复制地址。令牌由服务端保存并续期。
若有多个活跃美元现金或保证金账户，填写目标账户的四位尾号。

支持常规时段单笔股票委托，包括市价（DAY）、限价、止损市价和止损限价（DAY 或 GTC）。看板通过券商接口预检后提交。
改价、盘前盘后、组合单和期权交易请在 TradeStation 操作。下单须另选能提供交易时段的行情源，如 Alpaca。
需要核对价格的订单还要求行情源支持核价。TradeStation REST 快照用于研究。期权链和价差报价是流式接口，此接入也不提供新闻。

提交接口可传去重编号，查询详情用券商订单号。回执丢失时，看板保留「结果未知」，不重发。
请先到 TradeStation 核对原单，再回看板手动解除阻止。TradeStation 官网列明个人 API Key 至少需要账户资金 10000 美元。API 无订阅费，行情可能另收费。见[申请条件](https://www.tradestation.com/ai-api/)。
按[官方 REST 规格](https://api.tradestation.com/docs/specification/)实现，已用模拟响应验证。

**Charles Schwab** 需要申请并获批个人 Trader API 应用。获取行情和市场时段需启用 Market Data Production，
使用券商还需 Accounts and Trading Production。先设置看板访问密码。在相应连接卡片里输入 App Key、
App Secret，以及与开发者平台登记完全一致的 HTTPS 回调地址。使用自己控制的地址，例如已获批的 HTTPS 本地回环地址。
打开授权页，等 Schwab 跳转后立即复制地址栏的完整 URL，粘贴回同一张卡片。名下有多个账户时，
在券商卡片填写要使用的四位账户尾号。访问令牌只保存在服务器，30 分钟有效，期间自动续期。
刷新令牌最长有效 7 天，到期后须重新登录并授权。重新授权已选券商时，看板会关闭下单并作废原预授权。

券商角色支持整数股的市价、限价、止损和止损限价单。市价仅当日有效，盘前盘后仅接限价单。
订单号由 Schwab 接收订单后生成。如果没有收到可核实的编号，先在 Schwab 查清订单，再到看板解除结果未知状态。
看板不会重试这笔订单。没有模拟盘，尚未用真实账户验证。
使用这家券商时，需要核对价格或提前确认订单的，请另选支持订单核对的行情源。Schwab 股票报价用于看板展示和研究。

**tastytrade** 使用个人 OAuth 应用与个人授权。到 My Profile → API 复制 Client Secret 和 Refresh Token，
Client ID 选填。模拟盘填 `sandbox`，实盘填 `production`，两套凭证不能混用。名下有多个活跃账户时，填能唯一识别
目标账户的尾号。看板会在 15 分钟访问令牌到期前续签。下单和撤单要求账户所有者权限及 `trade` 授权。
见 [OAuth 设置](https://developer.tastytrade.com/docs/authentication/oauth2/)。

看板可发整股市价单（只限当日有效）、限价单、止损单和止损限价单。盘前盘后限价单用 `Ext` 或 `GTC Ext`。
展示确认前和实际提交前都向券商预检同一份订单。预检有警告就不发；收不到回执时用原编号查，查不到就保留为结果未知。
券商的改价流程会撤原单、另发一单，需要另做原单与新单的检查和确认，因此改价仍在 tastytrade 内操作。
在行情区用实盘只读凭证可以查询参考报价，有权限时可订阅分钟线。历史数据需另选来源。模拟盘没有 REST 报价。
见[订单说明](https://developer.tastytrade.com/docs/concepts/orders-and-order-types/)和[模拟盘限制](https://developer.tastytrade.com/sandbox)。

**Webull（美国）**要求[账户净值至少 100 美元](https://www.webull.com/help/faq/10512-Application-Programming-Interface-APIs)，
并通过[美国个人交易 API](https://developer.webull.com/apis/docs/authentication/IndividualApplicationAPI/)申请。
填入 App Key 和 App Secret；有多个个人现金或保证金账户时再填账户号尾号。若开启了两步验证，先给看板设访问密码，
再点「请求 Webull App 验证」，在五分钟内打开 Webull App 授权，然后点「检查 Webull 验证结果」。令牌只保存在服务端。

看板支持常规时段的整股市价、限价、止损和止损限价单，盘前盘后只接当日有效限价单。挂单和历史订单列表可能延后更新。
收不到下单回执时，按原客户订单编号查询。如果查不到，包括 Webull 返回 HTTP 417 并说订单不存在，仍保留「结果未知」，
不重新下单。改价、随单止盈止损、组合单、夜盘和期权委托需到 Webull 操作。请单独接入能提供交易时段的行情源，
如 Alpaca。Webull 的个人美股 REST 行情另需订阅 [Non-Display 行情](https://developer.webull.com/apis/docs/market-data-api/overview/)，
看板不读取这路数据用于图表。

**Intrinio** 可按订阅选择股票报价源：`delayed_sip`（默认）、`iex`、`iex_delayed`、`nasdaq_basic`、
`cboe_one_delayed` 或 `eod`。分时接口使用另一组名称，看板默认配对，可另填已开通的分时套餐名称。
日线和期权链分别需要相应权限。期权源可填 `eod`、`delayed` 或 `realtime`。公司新闻默认关闭，在设置中开启后
默认每 900 秒查询一次。见 [Intrinio 报价](https://docs.intrinio.com/documentation/web_api/get_security_realtime_price_v2)
与[分时接口](https://docs.intrinio.com/documentation/web_api/get_security_interval_prices_v2)。
选择 `iex` 或 `nasdaq_basic` 且有对应实时订阅后，可在「实时分时 K 线」选 Intrinio。看板按[官方股票推送协议](https://github.com/intrinio/intrinio-realtime-python-sdk/blob/master/intriniorealtime/equities_client.py)订阅所需代码，只用逐笔成交价和成交量。模拟数据已验证，未连接付费推送。

**Marketstack** 默认 `Free`，可用 HTTPS，有一年收盘历史，每月 100 次，按请求所含股票代码计数。4 只自选股
加 1 只基准 ETF，每个交易日各查一次，20 个交易日就用完。历史补查、手动查询、分页和其他程序使用同一密钥
也消耗额度。免费档报价和日线按交易日缓存，当前服务进程另有本地滚动限额。Basic 提供 15 分钟及更长的分时线与
盘中参考报价。Professional 和 Business 另有 1/5 分钟线及最新成交价接口。不开通 IEX TOPS 权限时，盘中快照
可能是衍生参考价。密钥只通过 HTTPS 发送，接口拒绝时直接报错。见[套餐说明](https://marketstack.com/pricing)
与 [Marketstack v2](https://docs.apilayer.com/marketstack/docs/marketstack-api-v2-v-2-0-0)。

两家行情用于图表和研究，报价不能核对或触发订单。适配器依据 2026 年 12 月 11 日查阅的官方文档实现，
已用模拟返回测试。Marketstack 的免费密钥已于当天实测；Intrinio 尚未用真实密钥验证。

**ORATS** 可单独提供期权研究数据。填写 Data API Token 后，在「设置 → 行情与新闻数据 → 期权数据源」
中选择 ORATS；保留「跟随股票行情源」可继续用原来的期权数据。Delayed 约延迟 15 分钟，选 Live 前须确认套餐含
实时数据并已签署行情协议。看板会短期复用重复的期权链查询，当前进程按滚动 30 天对 Delayed 限 20,000 次、
Live 限 100,000 次，即使账户套餐上限更高也沿用这两个限额。见[套餐与权限说明](https://orats.com/data-api)。

股票报价和 K 线仍由股票行情源提供。ORATS 的标的参考值由期权价格反推，不画进股票走势图。
如果未接入股票行情源，看板没有股票图，也无法按现价圈定 ORATS 的期权链范围。ORATS 的配对行权价接口
不返回两边各自的正式合约代码，因此这些行使用研究编号。另一个接口可按正式 OCC 代码查报价。
两类数据都不用于核对订单或生成可执行的期权方案。见[延迟接口](https://orats.com/docs/delayed-data-api)与[实时接口](https://orats.com/docs/live-data-api)。

**Databento** 本版暂未接入。[历史 HTTP 接口](https://databento.com/docs/api-historical)受交易所许可和数据可用时间限制；
当前成交和当日回放走独立的 [Live 服务](https://databento.com/docs/quickstart/choose-service)。
接入需要独立的实时采集器和历史查询的费用上限，否则看板自动轮询和 K 线回补可能产生意料之外的按量费用。

## 从其他设备访问

默认地址为 `127.0.0.1:8600`。对本机之外开放之前，先在「设置 → 访问与下单」设置访问密码，
或在服务端设置 `ADVISOR_PASSWORD`。已接入券商账户的看板，第一次通过网页设置密码时可能需要核验券商凭证。

`ADVISOR_HOST` 可以用逗号分隔多个监听地址。例如 `ADVISOR_HOST=10.0.0.5,127.0.0.1`
同时监听内网和本机回环地址。用 `ADVISOR_PUBLIC_URL` 指定其他设备打开提醒链接时使用的地址。
在私有网络之外使用 HTTPS，并妥善保管 `.env` 和 Advisor 数据目录。部署细节见[安全指南](../../SECURITY.md)。
