# 按用途组合数据源

语言：[English](../sources.md) | [中文](sources.md)　·　[返回 README](../../README.zh.md)

[事件狙击](event-sniper.md)可组合已接入的新闻和报价、官方公报、公开网页变更、Google 新闻及可选的 Brave 检索。在「设置 → 事件监测」管理共用预算。搜索结果只能提供查证线索。

监测发现存进新闻库时，来源会标为公司官网、机构公报（含法院文件）或公开网页。机构公报的可信度与监管披露同级，公司官网按公司自述计，公开网页按发布机构分级，只有域名时须是该机构自己的域名，其他列为来源不明。新闻源也收到同一篇报道时，两份分别保留、分别判断，交给研判时同一标题只列一次。

先到「设置 → 行情与新闻」接入你有权限的数据源，再按用途选择。主报价同时用于显示现价、判断计划价位和核对订单。
历史日线、历史分时、实时分时、期权研究、异动榜各自单选，可关闭。新闻和财报日历可以多选。
券商在「设置 → 券商账户」单独连接，同时只选一个账户。仅看数据可以不接券商。

## 配置示例

- **不接券商。** 用 Finnhub 查现价、个股新闻和财报日期，用 Tiingo 读历史日线和分时线，用 Finnhub 推来的成交更新图表。这样无需订阅 Finnhub 的历史 K 线。
- **报价、研究和账户分开。** 用 Tradier 实盘行情做主报价，用 Massive 读历史 K 线，用 ORATS 看期权链，接入已有的券商账户。每项都受各自套餐和访问权限限制。
- **只看新闻。** 关闭主报价，勾选 Google 新闻、SEC 公告及有权限的公司新闻源。RTPR 启用后默认进入统一新闻库，关闭入库后只在个人阅读区显示。

保存后看每项的「当前使用」。可以逐项发起只读测试，查询 AAPL 或异动榜，会消耗数据额度。
空结果可能只表示这个时段没有新闻、财报或合约。推送的连接、订阅和实际到数分开显示，测试按钮不会另开推送。
供应商可能限制展示、缓存和转发。使用前核对自己的授权，免费接口能返回内容不代表有展示许可。

## 行情和研究

表中列出本版已接入的接口，点击名称可查看官方资料。「有」仍需开通相应权限。「—」表示本版未接入该用途。
分时线所能回看的天数、最小周期、复权方式及盘前盘后覆盖因来源而异。实测结果见[局限与验证](limits.md#source-trials)。

| 数据源 | 主报价 | 日线 | 历史分时 | 实时分时 | 新闻 | 期权研究 | 其他 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [Alpaca](https://docs.alpaca.markets/us/docs/about-market-data-api) | 实时 SIP 核价 | 有 | 有 | 成交和分钟线 | 推送和回补 | 有 | 涨跌及活跃榜、时钟 |
| [moomoo](https://open.moomoo.com/api/quote/push/data-format) | 参考 | 有 | 有 | 分钟线 | 轮询 | 有 | 财报、涨跌榜、时钟 |
| [Tradier](https://docs.tradier.com/brokerage-api/streaming/websocket-market-data-streaming) | 实盘可核价 | 有 | 有 | 实盘成交 | — | 有 | 时钟 |
| [Tiingo](https://www.tiingo.com/documentation/websockets/equity-realtime-stock-data) | 参考 | 有 | 有 | 仅价格 | Power 轮询 | — | — |
| [Alpha Vantage](https://www.alphavantage.co/documentation/) | 参考 | 有 | 付费 | — | 付费按需 | ≥600 次/分 | 财报、涨跌及活跃榜 |
| [Twelve Data](https://twelvedata.com/docs/websocket/websocket-getting-started) | 参考 | 有 | 有 | 仅价格 | — | — | Grow 财报、Pro 涨跌榜 |
| [Financial Modeling Prep](https://site.financialmodelingprep.com/developer/docs/stable/stock-news) | 参考 | 有 | 按周期付费 | 获批 Ultimate 成交 | 付费轮询 | — | 财报、涨跌及活跃榜 |
| [EODHD](https://eodhd.com/financial-apis/new-real-time-data-api-websockets) | 参考 | 有 | 需权限 | 分钟线 | 轮询 | 收盘后 | 财报 |
| [Public.com](https://public.com/api/docs/resources/market-data/get-bars-v2) | 参考 | 有 | 有 | — | — | 有 | — |
| [Massive (Polygon.io)](https://www.massive.com/docs/websocket/stocks/aggregates-per-second) | 参考 | 有 | 有 | Advanced 秒线 | 轮询 | 需权限 | Starter 起有涨跌榜 |
| [Finnhub](https://finnhub.io/docs/api) | 参考 | 付费 | 付费 | 成交 | 轮询，Premium 可推送 | — | 财报 |
| [Charles Schwab](https://developer.schwab.com/products/trader-api--individual) | 参考 | 有 | 有 | — | — | 有 | 时钟 |
| [TradeStation](https://api.tradestation.com/docs/specification/) | 参考 | 有 | 有 | HTTP 分钟线 | — | — | — |
| [Intrinio](https://docs.intrinio.com/documentation/web_api/get_security_interval_prices_v2) | 参考 | 有 | 需权限 | IEX 或 Nasdaq Basic 成交 | 轮询 | 需权限 | — |
| [Marketstack](https://docs.apilayer.com/marketstack/docs/marketstack-api-v2-v-2-0-0) | 参考 | 有 | Basic 及以上 | — | — | — | — |
| [tastytrade](https://developer.tastytrade.com/docs/guides/stream-market-data/) | 参考 | — | — | 实盘 dxFeed 分钟线 | — | — | 时钟 |
| [ORATS](https://orats.com/docs) | — | — | — | — | — | 有 | — |
| [RTPR Wire](https://rtpr.io/docs) | — | — | — | — | Pro，启用即入库，标题随提醒推送到达 | — | — |
| [Webull US](https://developer.webull.com/apis/docs/market-data-api/faq/) | — | — | — | — | — | — | 仅券商 |
| [Robinhood](https://robinhood.com/us/en/support/articles/agentic-trading-overview/) | — | — | — | — | — | — | 授权财报、助理查询 |

Google 新闻 RSS 和 [SEC EDGAR](https://www.sec.gov/about/developer-resources) 另有独立开关和查询间隔。
公司公告、财务报表、注册资料和基金申报仍由 EDGAR 提供。Robinhood 通过官方 MCP 开放的助理工具不会自动成为新闻采集或图表来源。
Webull 美国个人行情接口的[展示限制](https://developer.webull.com/apis/docs/market-data-api/faq/)和交易接口分开处理。

### 来源选择与断线

- 自动模式优先沿用保存的主报价偏好，否则使用已连接的第一家合格来源。**指定来源**后，缺密钥、缺权限或断线时不会换到另一家。图表可以保留上次读到的同源历史。
- 日线默认跟随主报价，用于周线、月线、技术指标、基准和同行比较。历史分时默认跟随日线。只提供报价的来源需要另选历史源。期权研究和异动榜默认跟随主报价。
  只接日线也能看周线、月线，比较已收盘的同行表现，按固定交易日数复盘过往建议。现价和按现价计算的收益留空。
- 实时分时默认沿用已有的 Alpaca 成交推送。其他推送需明确选中才连接。关闭图表推送不影响主报价自己的刷新和计划判断。
- [Alpaca](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data)、Finnhub、Tradier、[FMP](https://site.financialmodelingprep.com/developer/docs/websocket-api) 和 [Intrinio](https://github.com/intrinio/intrinio-realtime-python-sdk) 可推成交。moomoo、EODHD、tastytrade、TradeStation 和 Massive 推送分钟线或秒线，修订时替换对应时间段。
  Tiingo 和 Twelve Data 只推价格，未提供的成交量显示为空。实时分时只改变图表，不为独立的主报价提供触发信号。
- 跨来源时，当前柱是推送已覆盖部分的临时值。系统不会把两个市场的成交量相加。周期结束后向历史分时源重新读取，以它返回的结果为准。无历史源时只看已收到的推送。
  切换来源或断线会清掉临时柱。只有同一条已匹配的 Alpaca 行情支持按成交条件重建分钟线及使用原生修正。详见[走势图](dashboard.md#live-charts)。
- Finnhub 成交和 Premium 新闻共用一个连接。新闻订阅被拒时仍可单独订阅成交，定时查询新闻也会继续。[Twelve Data](https://twelvedata.com/docs/websocket/websocket-getting-started) 的 WebSocket 额度与 REST 分开。
  TradeStation 用 [HTTP 流](https://api.tradestation.com/docs/fundamentals/http-streaming/)，本版最多同时订阅 20 只股票。tastytrade 的实盘 [DXLink](https://developer.tastytrade.com/docs/concepts/streaming/) 最多订阅 100 个分钟线代码，延时模拟盘不开放此选项。
- 财报日历可选 moomoo、Alpha Vantage、Twelve Data、FMP、EODHD、Finnhub 和已登录的 Robinhood。公司已确认的日期优先。日期相同则合并署名，有分歧则保留各家的说法。查不到时按历史公告估算。
  [moomoo 日历](https://open.moomoo.com/api/quote/calendar/earnings-calendar)需实时权限，每天最多取 1000 条，整段日历按周查询并供自选股共用。
  [moomoo 涨跌榜](https://open.moomoo.com/api/quote/rank/rank-top-movers)只列常规时段。Alpaca、Alpha Vantage 和 [FMP](https://site.financialmodelingprep.com/developer/docs/stable/most-active) 另有成交活跃榜。
- [Alpha Vantage](https://www.alphavantage.co/documentation/) 的财报日历由自选股共用，免费异动榜收盘后更新。夜间只返回成交量时，保留排名，价格和涨跌幅留空。[Massive](https://massive.com/docs/rest/stocks/snapshots/top-market-movers) 的涨跌榜从 Starter 起提供，部分套餐延迟。
- [Twelve Data](https://api.twelvedata.com/doc/swagger/openapi.json) 查下一次财报需 Grow 或 Venture，每只 20 点。查美股涨跌榜需 Pro 或 Venture，每个方向 100 点。启用前填好每分钟点数，查两个榜单至少需要 200 点可用额度。
- 期权研究可独立取链，参考链不会变成可直接提交的期权委托。委托时仍向主报价源重读合约报价。
  隐含波动率历史按供应商和行情产品区分。旧版未标来源的记录仍然保存，新的排名只使用明确同源的历史。

### RTPR 新闻稿

将 `RTPR_API_KEY` 放在服务读取的 `.env`，或在「接入数据源 → RTPR」填入 Pro 密钥。在「新闻来源」启用 RTPR 并保存。
[按代码查询](https://rtpr.io/docs)返回发布时间和原文链接，不含标题。标题只随提醒推送到达。提醒需在 RTPR 配好规则，并另开「接收 RTPR 提醒」。
同一密钥只允许一条推送连接，新连接会断开其他客户端。默认不连接。

**入库与研判**在启用 RTPR 后默认开启，新闻稿与其他新闻来源一样进入新闻库、初筛和模型研判。[标准条款第 6 节](https://rtpr.io/terms)对自动化交易、策略开发和测试、留存与转发有限制，用途是否在许可范围内由你自行确认。查询和推送按同一稿件合并。只有股票、时间和稿件标识时先存索引，后续收到标题时再进入新闻初筛。未开启提醒推送时，新闻库里只会有这类索引。日内回放只能从实际收到标题时开始使用。API 不含正文，旧稿的临时阅读链接可能已无法取回。签名链接只在内存中保留，不写入新闻库，也不交给模型或下单台。

**个人阅读**是关闭「RTPR 入库与研判」后的模式。看板只在内存中保留最近 40 条自选股提醒，签名链接仅在私人看板临时读取，新闻稿不入库、不参与研判或下单。关闭入库会保留既有记录。

**联合触发**还需要推送已连接，在[事件狙击](orders.md#事件狙击)中签署同股 RTPR 和公司 8-K。证据只取 8-K 正文，标题只作为第二个必要条件。

**标题单独触发**默认关闭。在「设置 → 访问与下单 → 事件狙击」开启「RTPR 标题单独触发」后，可在事件狙击中签署「RTPR 新闻稿标题（仅凭标题触发）」。标题须命中你签署的核对清单，且初判与独立复核一致，才提交你预先确认的限价单。标题没有正文可核对，条件和局限见[事件狙击](orders.md#事件狙击)。

## 事件复核用的原文

投资计划专家按披露公司取证。即使卡片属于另一只股票，也可以核对这家公司披露的材料。网页访问受角色权限控制，数据服务仍需相应的连接和开关。检查事件不会购买订阅。

| 要核对的内容 | 使用的材料和局限 |
| --- | --- |
| 财报和合同 | 开启 SEC 申报后，读取 EDGAR 同一份申报的主文及选定的 HTML 附件，包括 EX-99 和涉及合同的 EX-10。另接入 AAPL、GOOG/GOOGL、KLAC、MU、NVDA、OKLO、SNDK 和 WULF 的官方发布源。美光还可读取相应演示稿和预备发言稿。发布目录只用于发现线索。 |
| 新闻稿和电话会 | 已开启的 Alpaca 和 moomoo 新闻每篇最多保留 24 万字符。遇到旧版截在 6,000 字符的稿件，可重新查询。标识和前文相符才补全。可读指定域名下的 moomoo 公开 PDF 附件。RTPR 仍提供标题或原文入口。 |
| 预期和基金持仓 | 设置 `ADVISOR_MOOMOO_DISCLOSURES=1` 并启用已连接的 moomoo 日历后，按权限读取财报、财务预测、经济日历和 ETF 前十大持仓。可取指标包括每股收益、营收和息税前利润。发布前的预期须提前留存。首笔成交的名单取成交前已读到的持仓。同一公司可能有多个证券类别。 |
| 电话会逐字稿 | `ADVISOR_ALPHA_TRANSCRIPTS=1` 允许用已连接的 Alpha Vantage 或 `ALPHA_API_KEY` 按披露公司和财季查询，消耗已有额度。会后分析师专场、预备发言稿和标明机器翻译的报道都不能代替主场完整问答原文。 |
| 通胀、就业和货币政策 | 按发布日期对应 BEA 个人收入与支出、BLS 消费者价格和就业公报、美联储声明、经济预测及纪要。另列可取得的前次声明和此前的经济预测。 |
| 官网查找电话会原文 | 完整业绩稿已到但缺主场问答时，支持联网和看板工具的模型可在后台查询公司官网。计划专家与研究员均须有联网权限。同一公司同一财季最多搜索两次，间隔至少四小时。搜索结果只作线索，须在已接入的发行人官网核实原文。 |
| 第三方主场实录 | 计划需要电话会材料且允许第三方来源时，可从 [Stock Analysis](https://stockanalysis.com/) 补查 [Quartr](https://quartr.com/) 的英文实录。要求计划专家和研究员都允许联网，且已取得 SEC 或公司投资者关系网站带日期的当季完整业绩稿。只读公开目录和唯一匹配的主场页面，遵循[网站访问规则](https://stockanalysis.com/robots.txt)。无需密钥，演示模式不联网。仅支持 1 至 5 位英文字母代码。 |
| 财报后的收盘止损 | 用已连接的 Alpaca 历史行情，核对交易日历与 SIP 未复权日线。每次收盘至少五分钟后才核对当天数据，提前收市按日历处理。缺日、重复、读不到行情或数据源不支持时，无法确认止损未触发。此项只提供后续操作依据。 |
| 法院裁定 | 按案号查询罗德岛联邦地区法院公开裁定目录。模型训练争议有明确当事方时，也可根据唯一匹配的案名和裁定正文确定案号。系统核对适用主体、生效时间、暂缓和上诉状态，材料不足时保留待查。不会付费调卷。 |
| 基金净申赎和收盘价 | 日线来源为 Alpaca 时，按交易日历取常规时段收盘价。按计划允许的来源取单基金净申赎，可用 Farside 公开表。可选的 [SoSoValue 单基金历史](https://sosovalue.com/developer/docs/reference/etf-history)需设置 `ADVISOR_SOSOVALUE_FLOWS=1` 和 `SOSO_API_KEY`，可[申请免费额度](https://sosovalue.com/developer/pricing)。只读已结算的净流量。若计划要求最近两个数据完整的相邻交易日，最新一天尚无数据时可向前看一个交易日。收盘价仍取指定日期，不跨过中间缺报日。 |

三个可选的环境开关都默认关闭，修改后需重启服务，独立演示模式会略过。读取 PDF 需要服务能找到 `pdftotext`，文件上限为 6 MB，最多 60 页。每次复核的正文合计最多 15 万字符，节选会注明。记录保留来源、内容摘要值、引文和计算结果。用于复核的材料可能发给你选定的事件判断模型。实际可用性取决于许可、权限和额度，详见[验证与局限](limits.md)。

## 券商

每家都可读取已接入账户和股票持仓，并处理支持的股票订单及撤单。实际资格、审批、订单时效和交易时段见[接入说明](connecting.md)和[订单说明](orders.md)。
「成交点」指在图表标出账户实际成交。「订单推送」只提示系统重读账户。推送中断仍会轮询，订单结果以券商回执为准。

[Public.com](https://public.com/api/docs/resources/order-placement/search-orders) 读取最近 30 天创建的最多 500 张股票订单，[tastytrade](https://developer.tastytrade.com/reference/orders/getAccountsAccountNumberOrders/) 查询最近 30 天的最多 1,000 张订单。图上的买卖点取自这些订单逐笔列出的股票成交，可能不覆盖更早挂出的订单。更正后以重新查询的结果为准。

助理可读取[Alpaca](https://docs.alpaca.markets/us/reference/getaccountportfoliohistory-1)、[Tradier](https://docs.tradier.com/brokerage-api/account-details/get-account-balance-overtime)、[tastytrade](https://developer.tastytrade.com/reference/balances-and-positions/getAccountsAccountNumberBalanceSnapshots/) 的历史净值。其他券商显示同一账户在面板上每日最后一次记录，可能在盘中。没有记录的日期留空，模拟与实盘分开。净值变化包含出入金。

| 券商 | 环境 | 期权持仓 | 期权委托 | 改价 | 成交点 | 订单推送 | 券商日终净值 | 交易范围与限制 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [Alpaca](https://docs.alpaca.markets/us/reference/getallordersforaccount) | 模拟和实盘 | 有 | 单腿、两腿 | 有 | 有 | 默认开 | 有 | 股票、合成止盈止损、单腿及两腿期权、夜盘另开 |
| [moomoo](https://open.moomoo.com/api/trading/trade_event_push/overview) | 实盘 | — | — | — | 有 | 可选 | — | 单笔股票委托 |
| [Tradier](https://docs.tradier.com/brokerage-api/streaming/websocket-account-data-streaming) | 模拟和实盘 | 有 | — | — | — | 可选 Beta | 有 | 仅当天可按订单标签查回 |
| [Public.com](https://public.com/api/docs/streaming/order-updates) | 实盘 | — | — | 有 | 近 30 天 | 可选 | — | 仅当日单，主报价提供时钟 |
| [tastytrade](https://developer.tastytrade.com/docs/guides/stream-account-updates/) | 模拟和实盘 | 有 | — | — | 近 30 天 | 可选 | 有 | 整股，提交前预检 |
| [Charles Schwab](https://developer.schwab.com/products/trader-api--individual) | 实盘 | 有 | — | — | — | — | — | 整股，回执不明需核对 |
| [Webull US](https://developer.webull.com/apis/docs/trade-api/faq/) | 实盘 | — | — | — | — | — | — | 整股，可能需要 App 授权 |
| [TradeStation](https://api.tradestation.com/docs/fundamentals/http-streaming/) | 模拟和实盘 | 有 | — | — | — | 可选 HTTP | — | 整股，常规时段，主报价提供时钟 |
| [Robinhood](https://robinhood.com/us/en/support/articles/agentic-trading-overview/) | 获批 Agentic 账户 | — | — | — | — | — | — | 通过官方 MCP，可能需要 App 审批 |

- 时钟优先取券商，券商没有时取主报价源。无法核实交易时段时不能提交订单。看板不再用工作日历冒充券商时钟。
- 可核价的股票报价限 [Alpaca 实时 SIP](https://docs.alpaca.markets/us/docs/about-market-data-api) 和 [Tradier 实盘合并行情](https://docs.tradier.com/brokerage-api/market-data/get-option-chains)。
  期权核价使用相应的 Alpaca OPRA 或 Tradier 实盘合约报价，还需要券商支持该期权委托。延时、单一交易所或覆盖未核实的报价只作参考，不能核价或触发预授权。
  可由本人确认且不依赖核价的委托仍按原规则逐笔检查。
- 计划的逐笔到价判断仍依赖主报价的合格推送，目前仅 Alpaca 支持。其他主报价按刷新间隔判断。盘前盘后、夜盘和[日内交易台](intraday.md)有各自的限制。
  夜盘须验证专用时钟、行情及股票资格。日内回放与执行仍使用 Alpaca 的专用接口。切换图表或新闻不会改变委托或扩大授权。
- 数据凭证不会自动成为交易凭证。券商变更后下单开关关闭，原预授权失效，回执待核实的订单仍绑定原账户。更换主报价后请重新预览待确认的订单。

## 环境变量

优先使用设置页。需要从环境注入凭证时，在 [`.env.example`](../../.env.example) 中查看保留的别名。
其他字段使用 `ADVISOR_SOURCE_<字段大写>` 或 `ADVISOR_BROKER_<字段大写>`。例如 `ADVISOR_SOURCE_TRADIER_ACCESS_TOKEN` 与 `ADVISOR_BROKER_TRADIER_ACCESS_TOKEN` 各自生效。
保存到看板的值优先于环境默认值。不要将密钥、私钥或签名链接粘贴到聊天、工单或公开文档。

## 接入尚未列出的来源

在 [advisor/sources](../../advisor/sources) 下为供应商的官方 API 写 Python 适配器，在 [connections.PROVIDERS](../../advisor/connections.py) 登记用途。看板不会把密钥发往任意填写的网址。

1. 分别声明数据凭证 `market` 和券商凭证 `broker`，只填用得到的角色。密钥用保密字段。固定官方地址，鉴权请求禁止跳转。缓存键用公开的产品名，日志不得记录密钥、签名链接和原始推送错误。
2. 只有报价时声明 `quotes`，只有日线时声明 `history`，历史分时用 `intraday`。三者都有时可简写成 `stock`。其他用途包括财报日历 `calendar`、异动榜 `movers`、期权研究 `options`、图表推送 `chart_stream` 和订单推送 `order_stream`。用 `requires` 指定套餐条件。设置页和服务端共用这些定义。
3. 定时读取新闻用 `news_poll` 指定间隔，需要单独开启时设 `news_opt_in`。文章编号要稳定并带来源标识。按供应商授权决定能否保存、分享或交给模型，个人阅读链接不进研究库。
4. 图表数据统一时间戳和逐笔成交量单位。只有价格时设 `chart_prices_only`。报价不能合入日线时设 `matching_bars = False`。图表推送不能直接触发计划。
   使用其他推送协议时，适配器可自带 `chart_wire`，提供 `status` 字典和异步生成器 `batches(following)`。只订阅 `following()` 返回的代码。生成 [Pushed](../../advisor/sources/stream.py) 时，在 `since` 中记录每只股票的接通时间，在 `built` 中按代码和分钟起始时间（Unix 秒）存入该分钟的完整快照。修订时替换旧值，缺失的成交量用 `None`。示例见[独立推送测试](../../tests/test_source_routing.py)。
5. 交易核价资格默认关闭。开通前要查实有实时全市场合并报价，下单时仍须重读。订单通知只能提醒重新查询，提交和撤销已确认的委托只能经交易台。
6. 用模拟响应逐项验证，覆盖缺权限、中途换源等情况。更新中英文表格，在[局限](limits.md)记录真正测过的功能。[贡献指南](../../CONTRIBUTING.zh.md)列有测试命令。
