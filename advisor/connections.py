"""Who the dashboard is connected to, and in which role.

A provider is connected as the *market source* (prices, option chains, news) or as the *broker*
(the account that is read and, on the reader's confirmation, traded in). Each role has credentials
of its own, so the keys that read prices never have to be keys that can trade, and the two roles
may be played by different providers. ``PROVIDERS`` says what each provider asks for in each role
and what it gives; the Settings page renders its forms from that, as it does for alert channels.
``Connections`` turns what was filled in into the objects the rest of the service uses.

Settings keep a role's credentials in a section of its own (``SECTION``), one key per field,
prefixed with the provider's name: ``sources.alpaca_key_id`` reads prices, ``broker.alpaca_key_id``
reads and trades the account.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import wording
from .config import Config
from .research import Brokerage, EarningsCalendar, MarketProvider, OptionsProvider, SeriesProvider
from .sources import Http, execution_options, execution_quotes
from .sources.alpaca import Alpaca
from .sources.alphavantage import AlphaVantage
from .sources.chartwire import ChartWire
from .sources.demo import DemoMarket
from .sources.eodhd import EODHD
from .sources.finnhub import Finnhub
from .sources.fmp import FMP
from .sources.intrinio import Intrinio
from .sources.marketstack import Marketstack
from .sources.massive import Massive
from .sources.moomoo import Moomoo
from .sources.orats import Orats
from .sources.public import Public
from .sources.robinhood import Robinhood
from .sources.robinhood_broker import RobinhoodBroker
from .sources.rtpr import Rtpr
from .sources.schwab import WANT_LOGIN as SCHWAB_LOGIN
from .sources.schwab import SchwabLogin, SchwabMarket
from .sources.schwab_broker import SchwabBroker
from .sources.tastytrade import Tastytrade
from .sources.tiingo import Tiingo
from .sources.tradestation import WANT_LOGIN as TRADESTATION_LOGIN
from .sources.tradestation import TradeStationLogin, TradeStationMarket
from .sources.tradestation_broker import TradeStationBroker
from .sources.tradier import Tradier
from .sources.twelvedata import TwelveData
from .sources.webull import Webull
from .store import Store

if TYPE_CHECKING:
    from .settings import Settings

SECTION = {"market": "sources", "broker": "broker"}  # where Settings keep each role's credentials


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    hint: str = ""
    kind: str = "text"  # text | secret | key: a private key, pasted whole and never shown again
    placeholder: str = ""
    optional: bool = False


@dataclass(frozen=True)
class Role:
    offers: str  # what the provider gives in this role
    limits: str = ""  # what it does not: said before the reader comes to rely on it
    fields: tuple[Field, ...] = ()


@dataclass(frozen=True)
class Provider:
    label: str
    about: str  # how one comes by its credentials
    link: str  # and where
    market: Role | None = None
    broker: Role | None = None
    build: Callable[[Http, dict[str, str]], Any] | None = None  # None: signs in with OAuth
    # A market source whose watchlist news is asked for on a clock: how many seconds apart by default
    # (``sources.<name>_news_poll_seconds``). 0: none is polled, as with news that is pushed.
    news_poll: int = 0
    # Its news is read only once the reader switches it on (``sources.<name>_news``): for a source whose
    # plan counts every request, so that news never spends what its prices need.
    news_opt_in: bool = False
    options_only: bool = False  # supplemental research; cannot replace the stock market source
    # Optional, explicitly implemented roles. A vendor's product catalogue is not evidence
    # that this adapter can supply it. Account credentials are never market credentials.
    capabilities: tuple[str, ...] = ()
    # (role, non-secret plan field, allowed values). Empty list means any nonblank plan.
    requires: tuple[tuple[str, str, tuple[str, ...] | int], ...] = ()
    # Legacy calendar and order listeners keep their defaults. New subscriptions are opt-in.
    default_on: tuple[str, ...] = ()
    # Cost notes for individual tasks that can consume many credits with one click.
    usage: tuple[tuple[str, str], ...] = ()

    def allowed(self, role: str, given: dict[str, str]) -> bool:
        for task, field, plans in self.requires:
            if role == task:
                value = given.get(field, "").strip().lower()
                if isinstance(plans, int):
                    return value.isdecimal() and int(value) >= plans
                return value in plans if plans else bool(value)
        return True

    def supports(self, task: str) -> bool:
        if task == "market" and "quotes" in self.capabilities:
            return True  # a snapshot-only source needs another connection for bars
        if task in ("market", "history", "intraday"):
            return "stock" in self.capabilities or task in self.capabilities
        if task == "news":
            return bool(self.news_poll or self.news_opt_in or "news_push" in self.capabilities)
        return task in self.capabilities


_ALPACA_KEYS = (
    Field("key_id", "Key ID", placeholder="PK… 或 AK…"),
    Field("secret_key", "Secret Key", kind="secret"),
)
_MOOMOO_KEYS = (
    Field(
        "app_key",
        "AppKey ID",
        "在 moomoo 开放平台的「AppKey 管理」中找到绑定对应公钥的应用，复制其 AppKey ID",
    ),
    Field(
        "private_key",
        "Ed25519 私钥（PEM）",
        "用来给每个请求签名，只保存在这台服务器上；对应的公钥上传到 moomoo 的控制台。"
        "可以用下面的按钮生成一对",
        kind="key",
    ),
)

_TRADIER_KEYS = (Field("access_token", "Access Token", kind="secret"),)
_ACCOUNT_SUFFIX = Field(
    "account",
    "账户",
    "名下有多个账户时，填要用的那个账户号的后几位；只有一个可以留空",
    optional=True,
)

_PUBLIC_KEYS = (
    Field("secret", "Secret", "Public 生成的个人 API 密钥，只保存在这台服务器上", kind="secret"),
    _ACCOUNT_SUFFIX,
)
_TASTY_KEYS = (
    Field("environment", "账户环境", "输入 sandbox（模拟盘）或 production（实盘）", placeholder="sandbox"),
    Field("client_secret", "Client Secret", kind="secret"),
    Field("refresh_token", "Refresh Token", kind="secret"),
    Field("client_id", "Client ID", optional=True),
)

PROVIDERS: dict[str, Provider] = {
    "alpaca": Provider(
        "Alpaca",
        "在 Alpaca 控制台的 API Keys 处生成；模拟盘（Paper）和实盘各有一组密钥",
        "https://app.alpaca.markets/",
        market=Role(
            "股票报价、K 线、成交和分钟推送、期权链、异动榜。Benzinga 个股新闻可独立开关",
            "可用模拟盘密钥。核价需要实时 SIP，期权核价还需要 OPRA。延迟或单一交易所报价仅供参考",
            _ALPACA_KEYS,
        ),
        broker=Role(
            "账户净值与持仓（含期权持仓和期权权限）、成交记录、下单、改价、撤单、订单状态推送；"
            "持仓的止盈和止损可以合成一张单挂出（成交一头、另一头撤销）；"
            "期权委托也可以从看板提交（单腿，或两腿作为一笔组合单）",
            "填模拟盘密钥就是模拟盘账户，填实盘密钥就是真钱",
            _ALPACA_KEYS,
        ),
        build=lambda http, given: Alpaca(http, given["key_id"], given["secret_key"]),
        capabilities=(
            "stock",
            "options",
            "chart_stream",
            "news_push",
            "clock",
            "night",
            "movers",
            "order_stream",
        ),
        default_on=("order_stream",),
    ),
    "moomoo": Provider(
        "moomoo",
        "在 moomoo 开放平台申请 AppKey，上传 Ed25519 公钥；不需要在本机运行 OpenD",
        "https://open.moomoo.com/dashboard",
        market=Role(
            "行情快照、K 线、分钟推送、期权链、自选股新闻、涨跌榜和财报日历",
            "新闻按代码定时查询。仅提供常规时段涨跌榜，财报日历需实时行情权限。"
            "K 线额度取决于账户，推送需订阅权限。快照无法确认覆盖全市场，仅供参考",
            _MOOMOO_KEYS,
        ),
        broker=Role(
            "账户资金与持仓、成交记录、下单、撤单",
            "只接入实盘账户；不支持随单附带止盈止损，持仓的止盈和止损也不能合成一张单，"
            "不支持从看板改价或下期权单。按官方文档实现，尚未用真实账户验证",
            (
                *_MOOMOO_KEYS,
                Field(
                    "account",
                    "账户",
                    "名下有多个美股账户时，填要用的那个卡号的后几位；只有一个可以留空",
                    optional=True,
                ),
            ),
        ),
        build=lambda http, given: Moomoo(
            http, given["app_key"], given["private_key"], given.get("account", "")
        ),
        news_poll=90,
        capabilities=("stock", "options", "chart_stream", "clock", "movers", "calendar", "order_stream"),
    ),
    "tradier": Provider(
        "Tradier",
        "在 Tradier 的 API 设置页（Settings → API Access）复制 Access Token；"
        "实盘和模拟盘（Sandbox）各有一个，填哪个就连哪个",
        "https://dash.tradier.com/settings/api",
        market=Role(
            "报价、日线和月线、1/5/15 分钟线（30 分钟以上由 15 分钟线合成）、期权链和希腊值",
            "分钟线只能回看 10 到 18 天；期权希腊值来自 ORATS，大约每小时更新一次；"
            "模拟盘行情延迟 15 分钟，没有希腊值。实盘支持逐笔推送与期权核价。没有新闻。"
            "按官方文档实现，尚未用真实账户或模拟盘验证",
            _TRADIER_KEYS,
        ),
        broker=Role(
            "账户资金与持仓（含期权持仓）、下单、撤单；盘前盘后限价单只能在当个时段内下",
            "不支持随单附带止盈止损，持仓的止盈和止损也不能合成一张单，不能从看板改价或下期权单；"
            "订单只能按当天的列表查回，跨日查不到时一律按“结果未知”处理。"
            "按官方文档实现，尚未用真实账户或模拟盘验证",
            (*_TRADIER_KEYS, _ACCOUNT_SUFFIX),
        ),
        build=lambda http, given: Tradier(http, given["access_token"], given.get("account", "")),
        capabilities=("stock", "options", "chart_stream", "clock", "order_stream"),
    ),
    "tiingo": Provider(
        "Tiingo",
        "在 Tiingo 账户页查看 API Token",
        "https://api.tiingo.com/account/token",
        market=Role(
            "24×5 美股参考报价、分时线、日线和月线。Power 套餐可采集自选股新闻",
            "Starter 每小时 50 次、每天 1000 次查询。24×5 推送只有价格。无期权，不能核对或触发订单。"
            "免费密钥已于 2026-12-15 实测",
            (
                Field("api_key", "API Token", kind="secret"),
                Field(
                    "plan",
                    "Tiingo 套餐",
                    "留空采用 Starter 限额；订阅 Power 后填 Power，可采集新闻",
                    optional=True,
                ),
            ),
        ),
        build=lambda http, given: Tiingo(http, given["api_key"], given.get("plan", "")),
        capabilities=("stock", "chart_stream"),
        requires=(("news", "plan", ("power",)),),
        news_poll=900,
        news_opt_in=True,
    ),
    "alphavantage": Provider(
        "Alpha Vantage",
        "在 Alpha Vantage 领取 API 密钥，付费套餐要有美股实时行情权限",
        "https://www.alphavantage.co/support/#api-key",
        market=Role(
            "美股报价、日线、月线、财报日历和异动榜。付费有实时批量报价、分时线和按需新闻，"
            "600 或 1200 次每分钟套餐可读期权链",
            "免费档是收盘报价，日线最多 100 根，每天 25 次查询。看板不推送价格，新闻需要付费套餐。"
            "不能用来核对或触发订单。免费密钥已于 2026-12-15 实测",
            (
                Field("api_key", "API Key", kind="secret"),
                Field(
                    "premium_rpm",
                    "付费套餐每分钟请求数",
                    "免费密钥留空。开通美股实时行情后，填套餐允许的每分钟请求数",
                    optional=True,
                ),
            ),
        ),
        build=lambda http, given: AlphaVantage(http, given["api_key"], given.get("premium_rpm", "")),
        capabilities=("stock", "options", "calendar", "movers"),
        requires=(
            ("news", "premium_rpm", ()),
            ("intraday", "premium_rpm", ()),
            ("options", "premium_rpm", 600),
        ),
        news_opt_in=True,
    ),
    "twelvedata": Provider(
        "Twelve Data",
        "在 Twelve Data 控制台复制 API 密钥，按使用场景选择有相应权利的套餐",
        "https://twelvedata.com/account",
        market=Role(
            "美股常规时段报价和 K 线、价格推送。下次财报日期需 Grow，涨跌榜需 Pro，企业用户需 Venture 或以上",
            "Basic 每分钟 8 点、每天 800 点，限个人非展示用途。推送仅含价格。无盘前盘后、"
            "期权或新闻，不能用来核对或触发订单。免费密钥已于 2026-12-15 实测",
            (
                Field("api_key", "API Key", kind="secret"),
                Field(
                    "paid_rpm",
                    "付费套餐每分钟点数",
                    "Basic 留空；付费套餐填控制台显示的每分钟 API 点数",
                    optional=True,
                ),
            ),
        ),
        build=lambda http, given: TwelveData(http, given["api_key"], given.get("paid_rpm", "")),
        capabilities=("stock", "chart_stream", "calendar", "movers"),
        requires=(
            ("calendar", "paid_rpm", TwelveData.next_earnings_cost),
            ("movers", "paid_rpm", 2 * TwelveData.ranking_cost),
        ),
        usage=(
            ("calendar", "Grow 或 Venture 起，每只股票 20 点"),
            ("movers", "Pro 或 Venture 起，查询两个榜单共 200 点"),
        ),
    ),
    "fmp": Provider(
        "Financial Modeling Prep",
        "注册 Financial Modeling Prep 后，在账户页面复制 API Key",
        "https://site.financialmodelingprep.com/developer/docs/dashboard",
        market=Role(
            "美股报价、日线、分时 K 线、个股新闻、财报日历和异动榜。月线由日线合成",
            "免费档每天 250 次，只覆盖部分股票。分时线与个股新闻需要付费，"
            "1 分钟线需要 Premium 或更高档。"
            "逐笔推送需单独获批，无期权链。报价不能用来核对或触发订单。免费密钥已于 2026-12-15 实测",
            (
                Field("api_key", "API Key", kind="secret"),
                Field(
                    "stream_plan",
                    "FMP 推送权限",
                    "仅在 Ultimate 套餐且 FMP 已批准美股 WebSocket 申请时填 ultimate，否则留空。",
                    optional=True,
                ),
            ),
        ),
        build=lambda http, given: FMP(http, given["api_key"], given.get("stream_plan", "")),
        capabilities=("stock", "calendar", "movers", "chart_stream"),
        requires=(("chart_stream", "stream_plan", ("ultimate",)),),
        news_poll=300,
        news_opt_in=True,
    ),
    "eodhd": Provider(
        "EODHD",
        "注册 EODHD 后，在账户页面复制 API Token",
        "https://eodhd.com/cp/dashboard",
        market=Role(
            "延迟美股报价、日线和分时 K 线、分钟推送、新闻、财报日历和收盘后更新的期权链",
            "美股报价延迟约 15–20 分钟，不能用来核对或触发订单。免费档每天 20 次额度，日线历史仅一年。"
            "分时历史、推送、日历和期权链各需相应权限。期权仅供研究",
            (Field("api_token", "API Token", kind="secret"),),
        ),
        build=lambda http, given: EODHD(http, given["api_token"]),
        capabilities=("stock", "options", "chart_stream", "calendar"),
        news_poll=900,
        news_opt_in=True,
    ),
    "public": Provider(
        "Public.com",
        "在 Public 网页端设置里的 API 页面生成 Secret；看板用它换取一小时有效的访问令牌",
        "https://public.com/settings/v2/api/api-keys",
        market=Role(
            "美股和期权报价、美股历史 K 线、期权链和希腊值",
            "个人 API 免费，需要 Public 证券账户和行情权限。文档未承诺全市场合并行情，"
            "报价不能核对或触发订单。无新闻或行情推送。按官方文档实现，尚未用真实账户验证",
            _PUBLIC_KEYS,
        ),
        broker=Role(
            "资金与持仓、近 30 天订单的股票成交、下单、改价、撤单。回执丢失时可按原编号查询",
            "交易时段须由主报价源提供。"
            "只有实盘，没有模拟盘；只发当日有效的单（盘前盘后也一样），不接 24 小时交易；"
            "不支持随单附带止盈止损或合成单，不从看板下期权单，也不读取期权持仓。"
            "按官方文档实现，尚未用真实账户验证",
            _PUBLIC_KEYS,
        ),
        build=lambda http, given: Public(http, given["secret"], given.get("account", "")),
        capabilities=("stock", "options", "order_stream"),
    ),
    "massive": Provider(
        "Massive",
        "在 Massive 控制台复制 API Key（原 Polygon.io 密钥）",
        "https://massive.com/dashboard",
        market=Role(
            "美股快照和 K 线、期权链、个股新闻。新闻按小时更新，涨跌榜需 Starter 或以上",
            "Basic 免费档每分钟限 5 次，提供收盘后行情和两年历史；"
            "Starter 和 Developer 的盘中快照延迟 15 分钟，"
            "Advanced 支持实时快照和秒线推送。期权链需另有权限。行情仅供参考、不能核对或触发订单。"
            "免费密钥已于 2026-12-15 实测",
            (
                Field("api_key", "API Key", kind="secret"),
                Field(
                    "stock_plan",
                    "股票套餐",
                    "填写 Basic、Starter、Developer 或 Advanced；留空按 Starter 处理",
                    optional=True,
                ),
            ),
        ),
        build=lambda http, given: Massive(http, given["api_key"], given.get("stock_plan", "")),
        capabilities=("stock", "options", "chart_stream", "movers"),
        requires=(
            ("chart_stream", "stock_plan", ("advanced",)),
            ("movers", "stock_plan", ("", "starter", "developer", "advanced")),
        ),
        news_poll=3600,
        news_opt_in=True,
    ),
    "finnhub": Provider(
        "Finnhub",
        "在 Finnhub 控制台复制 API Key",
        "https://finnhub.io/dashboard",
        market=Role(
            "美股报价、逐笔推送、K 线、北美个股新闻和财报日历",
            "免费档可读报价、个股新闻和财报日历，历史 K 线需要付费权限。"
            "新闻默认关闭，实时新闻推送另需 Premium 权限，与图表共用一条连接。不读期权链。"
            "行情仅供参考、不能核对或触发订单。免费密钥已于 2026-12-15 实测",
            (Field("api_key", "API Key", kind="secret"),),
        ),
        build=lambda http, given: Finnhub(http, given["api_key"]),
        capabilities=("stock", "chart_stream", "calendar", "shared_news_push"),
        default_on=("calendar",),
        news_poll=300,
        news_opt_in=True,
    ),
    "schwab": Provider(
        "Charles Schwab",
        "在 Schwab 开发者平台申请个人 Trader API 应用，启用所需产品并注册 HTTPS 回调地址",
        "https://developer.schwab.com/products/trader-api--individual",
        capabilities=("stock", "options", "clock"),
        market=Role(
            "美股报价、分时线、日线和月线、期权链和期权报价",
            "定时刷新，实时范围取决于 Schwab 行情权限。股票报价不能用来核对或触发订单。尚未用真实账户验证",
        ),
        broker=Role(
            "实盘资金和持仓、挂单、单笔股票委托、撤单；盘前盘后仅限价单",
            "没有模拟盘；不支持改价、组合止盈止损和期权下单。丢失回执后不能按看板编号找回订单，"
            "需先到 Schwab 核对。尚未用真实账户验证",
        ),
    ),
    "tradestation": Provider(
        "TradeStation",
        "TradeStation 个人 API 要求获准的账户和至少 10000 美元的资金。"
        "用 API Key、Secret 和已注册回调地址，分别授权模拟盘或实盘行情与券商",
        "https://api.tradestation.com/docs/",
        capabilities=("stock", "chart_stream", "order_stream"),
        market=Role(
            "美股最新报价快照、日线、周线、月线、分时线和分钟推送。"
            "推送按持仓、自选股和基准顺序最多接入 20 只",
            "行情权限取决于 TradeStation 账户。快照没有合并实时保证，不能用来核对或触发订单。"
            "按官方文档实现，尚未用真实账户验证",
        ),
        broker=Role(
            "模拟盘和实盘资金、股票和可核实的期权持仓、挂单和历史订单、单笔股票委托预检与下单、撤单",
            "下单需选用能提供交易时段的行情源。只接入常规时段。回执丢失时不会重发，"
            "订单保持未知，核对券商后请在看板手动解除阻止。按官方文档实现，尚未用真实账户验证",
        ),
    ),
    "intrinio": Provider(
        "Intrinio",
        "在 Intrinio 账户中复制 API Key，按实际订阅选择行情源",
        "https://account.intrinio.com/",
        capabilities=("stock", "options", "chart_stream"),
        requires=(
            ("options", "options_source", ("eod", "delayed", "realtime")),
            ("chart_stream", "stock_source", ("iex", "nasdaq_basic")),
        ),
        market=Role(
            "美股报价、日线与分时线、期权链和自选股新闻",
            "股票快照、历史行情、期权和新闻按各自套餐授权，新闻需单独开启。"
            "IEX 和 Nasdaq Basic 可另选逐笔推送。"
            "股票价格只用于研究，不能核对或触发订单。按官方文档实现，尚未用真实密钥验证",
            (
                Field("api_key", "API Key", kind="secret"),
                Field(
                    "stock_source",
                    "股票报价源",
                    "留空用 delayed_sip，可填 iex、iex_delayed、nasdaq_basic、cboe_one_delayed 或 eod",
                    optional=True,
                ),
                Field(
                    "interval_source",
                    "分时行情源",
                    "留空按股票报价源选择；也可填历史分时套餐的 source 名称",
                    optional=True,
                ),
                Field(
                    "options_source",
                    "期权行情源",
                    "按权限填 eod、delayed 或 realtime，留空则不读期权",
                    optional=True,
                ),
            ),
        ),
        build=lambda http, given: Intrinio(
            http,
            given["api_key"],
            given.get("stock_source", ""),
            given.get("options_source", ""),
            given.get("interval_source", ""),
        ),
        news_poll=900,
        news_opt_in=True,
    ),
    "marketstack": Provider(
        "Marketstack",
        "在 Marketstack 控制台复制 API Key，按实际订阅填写套餐",
        "https://marketstack.com/",
        market=Role(
            "免费档可查收盘价和日线；Basic 加分时线，Professional 及以上提供 1/5 分钟线和最新成交价",
            "免费档 HTTPS 每月 100 次，每次每只代码占 1 次；另计基准 ETF、历史补查和分页。"
            "例如 4 只自选股加基准按每个交易日各查一次，20 个交易日就用完。"
            "报价仅供研究，无新闻、期权或行情推送。免费密钥已于 2026-12-15 实测",
            (
                Field("api_key", "API Key", kind="secret"),
                Field(
                    "plan",
                    "Marketstack 套餐",
                    "留空用 Free，也可填 Basic、Professional 或 Business",
                    optional=True,
                ),
            ),
        ),
        build=lambda http, given: Marketstack(http, given["api_key"], given.get("plan", "")),
        capabilities=("stock",),
        requires=(("intraday", "plan", ("basic", "professional", "business")),),
    ),
    "tastytrade": Provider(
        "tastytrade",
        "在 tastytrade 的 My Profile → API 创建个人 OAuth 授权。行情用 read 权限，下单还需 trade 权限",
        "https://developer.tastytrade.com/docs/authentication/oauth2/",
        capabilities=("quotes", "clock", "chart_stream", "order_stream"),
        requires=(
            ("market", "environment", ("production",)),
            ("chart_stream", "environment", ("production",)),
        ),
        market=Role(
            "实盘美股报价和交易时段。获批后可订阅 dxFeed 分钟线，历史 K 线请另选来源",
            "模拟盘不提供 REST 报价。实盘报价仅供参考，不能核对或触发订单。尚未用真实账户验证",
            _TASTY_KEYS,
        ),
        broker=Role(
            "实盘或模拟盘的净值、股票及标准股票期权持仓、近 30 天订单的股票成交、股票挂单、预检、下单和撤单",
            "只提交单腿整股委托；盘前盘后只发限价单，不发夜盘单。"
            "看板不改价、不发组合单或期权单。实盘和模拟盘凭证不同。"
            "按官方文档实现，尚未用真实账户或模拟盘验证",
            (*_TASTY_KEYS, _ACCOUNT_SUFFIX),
        ),
        build=lambda http, given: Tastytrade(
            http,
            given["client_secret"],
            given["refresh_token"],
            given["environment"],
            given.get("account", ""),
            given.get("client_id", ""),
        ),
    ),
    "orats": Provider(
        "ORATS",
        "在 ORATS Data API 控制台复制 API Token",
        "https://dashboard.orats.com/api",
        market=Role(
            "美股期权链、买卖报价、隐含波动率、希腊值、成交量和未平仓量",
            "Delayed 约延迟 15 分钟。Live 需要开通实时套餐并签署行情协议。"
            "仅供期权研究，不能核对或触发订单。股票报价和 K 线仍由另一个行情源提供。"
            "按官方文档实现，尚未用真实账户验证",
            (
                Field("api_token", "API Token", kind="secret"),
                Field("plan", "ORATS 套餐", "留空用 Delayed；开通实时并完成协议后填 Live", optional=True),
            ),
        ),
        build=lambda http, given: Orats(http, given["api_token"], given.get("plan", "")),
        options_only=True,
        capabilities=("options",),
    ),
    "rtpr": Provider(
        "RTPR",
        "在 RTPR Wire 的 API 页复制 Pro 密钥。每个密钥只允许一个提醒推送连接",
        "https://rtpr.io/docs",
        market=Role(
            "公司新闻稿的发布时间、标题和原文链接。启用后与其他新闻来源一样入库并参与研判",
            "接口不含正文，标题只随提醒推送到达。RTPR 标准条款限制自动化交易、留存与转发，"
            "用途是否在许可范围内由你自行确认。可关闭入库，仅供个人阅读",
            (Field("api_key", "API Key", kind="secret"),),
        ),
        build=lambda http, given: Rtpr(http, given["api_key"]),
        news_poll=300,
        news_opt_in=True,
        capabilities=("personal_news",),
    ),
    "webull": Provider(
        "Webull (US)",
        "在 Webull 开发者控制台申请美国个人交易 API；获批后填入 App Key 和 App Secret",
        "https://developer.webull.com/apis/docs/authentication/IndividualApplicationAPI/",
        broker=Role(
            "个人现金或保证金账户、资金和股票持仓、挂单和历史订单、整数股委托及撤单",
            "申请 API 需账户净值至少 100 美元。若启用了两步验证，请在 Webull App 里授权。"
            "看板不支持改价、夜盘、组合单和期权委托。按官方文档实现，尚未用真实账户验证",
            (
                Field("app_key", "App Key"),
                Field("app_secret", "App Secret", kind="secret"),
                _ACCOUNT_SUFFIX,
            ),
        ),
        build=lambda http, given: Webull(
            http, given["app_key"], given["app_secret"], given.get("account", "")
        ),
    ),
    "robinhood": Provider(
        "Robinhood",
        "Robinhood 没有公开的股票接口，官方通道是它面向 AI 代理的 MCP 服务：在浏览器里登录并授权",
        "https://robinhood.com/us/en/agents/external-agents",
        capabilities=("calendar",),
        default_on=("calendar",),
        market=Role(
            "行情、基本面、财报、新闻、期权报价：登录后由助理直接查询",
            "它没有公开这些工具的格式，暂时不能做看板的行情源",
        ),
        broker=Role(
            "通过 Robinhood 授权读取账户资料，提交你确认过且受支持的订单",
            "看板只使用授权范围内唯一一个启用且允许代理交易的 Agentic 账户。该账户是实盘，没有模拟盘。"
            "只支持单笔股票订单：不能随单附带止盈止损，也不能把持仓的止盈和止损合成一张单。"
            "助理可查询授权范围内的资料，只读",
        ),
    ),
}


def polled_news() -> dict[str, int]:
    """The market sources whose watchlist news is polled, each with its default interval in seconds."""
    return {
        name: provider.news_poll
        for name, provider in PROVIDERS.items()
        if provider.market and provider.news_poll
    }


def news_poll_defaults() -> dict[str, int]:
    """The setting that holds each polled source's interval, at its default."""
    return {f"{name}_news_poll_seconds": seconds for name, seconds in polled_news().items()}


def news_switch_defaults() -> dict[str, bool]:
    """Preserve old defaults, including automatic Alpaca and moomoo news on existing installs."""
    return {
        f"{name}_news": not provider.news_opt_in
        for name, provider in PROVIDERS.items()
        if provider.supports("news")
    }


def switch_defaults(task: str, *, suffix: str = "") -> dict[str, bool]:
    """Create a separate switch for each registered source of a multi-select or optional task."""
    return {
        f"{name}_{suffix or task}": task in provider.default_on
        for name, provider in PROVIDERS.items()
        if provider.supports(task)
    }


def describe_providers() -> dict[str, dict[str, Any]]:
    """Every provider as the Settings page needs it: what each role gives, lacks and asks for, said
    in the reader's language (a provider's label is its name)."""

    def described(name: str, role: Role | None) -> dict[str, Any] | None:
        return role and {
            "offers": wording.say(role.offers),
            "limits": wording.say(role.limits),
            "fields": [
                {
                    "key": f"{name}_{field.key}",
                    "label": wording.say(field.label),
                    "hint": wording.say(field.hint),
                    "kind": field.kind,
                    "placeholder": wording.say(field.placeholder),
                    "optional": field.optional,
                }
                for field in role.fields
            ],
        }

    return {
        name: {
            "label": provider.label,
            "about": wording.say(provider.about),
            "link": provider.link,
            "signs_in": provider.build is None,
            "options_only": provider.options_only,
            "capabilities": [
                *provider.capabilities,
                *(
                    role
                    for role in ("market", "history", "intraday", "news")
                    if role not in provider.capabilities and provider.supports(role)
                ),
            ],
            "requires": {
                task: {
                    "key": f"{name}_{field}",
                    "values": values if isinstance(values, int) else list(values),
                }
                for task, field, values in provider.requires
            },
            "usage": {role: wording.say(note) for role, note in provider.usage},
            # the setting that holds how often its watchlist news is asked for, where it is polled
            "news_poll": f"{name}_news_poll_seconds" if provider.market and provider.news_poll else None,
            "news_switch": f"{name}_news" if provider.supports("news") else None,
            "market": described(name, provider.market),
            "broker": described(name, provider.broker),
        }
        for name, provider in PROVIDERS.items()
    }


def credential_defaults(role: str) -> dict[str, str]:
    """The blank fields of one role, for every provider that is built from keys in that role."""
    return {
        f"{name}_{field.key}": ""
        for name, provider in PROVIDERS.items()
        if provider.build and getattr(provider, role)
        for field in getattr(provider, role).fields
    }


SECRET_FIELDS = frozenset(
    f"{name}_{field.key}"
    for name, provider in PROVIDERS.items()
    for role in (provider.market, provider.broker)
    for field in (role.fields if role else ())
    if field.kind != "text"
)


@dataclass(frozen=True)
class SharedFeed:
    """One connection per key, even when the two independently selected channels overlap."""

    source: Any
    chart: bool
    news: bool


class Connections:
    def __init__(self, http: Http, store: Store, settings: Settings, config: Config) -> None:
        self._http, self._store, self._settings = http, store, settings
        self._demo = DemoMarket() if config.demo else None
        self._made: dict[tuple[Any, ...], Any] = {}  # the same credentials are the same connection
        self.sources: dict[str, Any] = {}
        self.history: SeriesProvider | None = None
        self.intraday: SeriesProvider | None = None
        self.chart_stream: Any | None = None
        self.order_enabled = True
        self.shared: dict[str, SharedFeed] = {}
        self.movers: Any | None = None
        self.rtpr: Rtpr | None = None
        self.option_source: OptionsProvider | None = None
        # The connected sources that list when companies report, whichever source prices come from:
        # a data source first, then Robinhood, asked only while signed in.
        self.calendar_sources: list[EarningsCalendar] = []
        self.problems: dict[str, str] = {}  # role -> why what was filled in for it cannot be used
        # Robinhood sends a signed-in browser back to an address on this machine, and to no other.
        self.robinhood = Robinhood(
            store, f"http://localhost:{config.port}/api/connections/robinhood/callback"
        )

        self.schwab = {role: SchwabLogin(http, store, role) for role in SECTION}
        self.tradestation = {role: TradeStationLogin(http, store, role) for role in SECTION}
        self.oauth = {"schwab": self.schwab, "tradestation": self.tradestation}

    @property
    def schwab_configured(self) -> bool:
        return any(login.configured for login in self.schwab.values())

    @property
    def tradestation_configured(self) -> bool:
        return any(login.configured for login in self.tradestation.values())

    def _oauth_source(self, name: str, role: str) -> MarketProvider | Brokerage | None:
        login = self.oauth[name][role]
        grant = login.grant
        if not grant:
            self.problems[role] = wording.say(SCHWAB_LOGIN if name == "schwab" else TRADESTATION_LOGIN)
            return None
        made = (name, role, grant)
        if made not in self._made:
            if isinstance(login, SchwabLogin):
                built = (
                    SchwabMarket(login, grant)
                    if role == "market"
                    else SchwabBroker(login, grant, self._store)
                )
            else:
                built = (
                    TradeStationMarket(login, grant)
                    if role == "market"
                    else TradeStationBroker(login, grant, self._store)
                )
            self._made[made] = built
        return self._made[made]

    def filled(self, role: str, name: str) -> dict[str, str] | None:
        """What the reader filled in for a provider in a role; None while something it needs is blank."""
        provider = PROVIDERS.get(name)
        asked = getattr(provider, role, None) if provider and provider.build else None
        if asked is None:
            return None
        section = self._settings[SECTION[role]]
        given = {field.key: section[f"{name}_{field.key}"] for field in asked.fields}
        return given if all(given[field.key] for field in asked.fields if not field.optional) else None

    def account_proof(self) -> tuple[str, str] | None:
        """The secret among the broker's credentials, and what the reader calls it: something only
        the account's owner could type. None while no account is connected."""
        name = self._settings["broker"]["provider"]
        given = self.filled("broker", name)
        if given is None:
            return None
        secret = next(field for field in PROVIDERS[name].broker.fields if field.kind != "text")  # type: ignore[union-attr]
        return given[secret.key], f"{PROVIDERS[name].label} {wording.say(secret.label)}"

    def _connected(self, role: str, name: str) -> Any | None:
        given = self.filled(role, name)
        if given is None:
            return None
        made = (name, *sorted(given.items()))
        if made not in self._made:
            try:
                built = PROVIDERS[name].build(self._http, given)  # type: ignore[misc]
            except ValueError as problem:  # filled in, but not in a form that can be used
                detail = wording.say("{what}：{error}", what=PROVIDERS[name].label, error=problem)
                self.problems[role if role == "broker" else f"source:{name}"] = detail
                if role == "market" and name == self._settings["sources"]["market"]:
                    self.problems[role] = detail
                return None
            if isinstance(built, Alpaca):
                built.report_stream_failures(self._store.log_error)
            # Only public product/plan descriptors enter cache keys. Never a credential,
            # account selector, credential digest or unvalidated text from the form.
            if name == "massive":
                built.series_tag = ":" + built.stock_plan
            elif name == "marketstack":
                built.series_tag = ":" + built.plan
            elif name == "intrinio":
                built.series_tag = f":{built.stock_source}:{built.interval_source}:{built.options_source}"
            elif name == "alphavantage":
                built.series_tag = ":premium" if given.get("premium_rpm") else ":free"
            if isinstance(built, Webull):
                built.persist_tokens(self._store)
            self._made[made] = built
        return self._made[made]

    def wired(self) -> tuple[MarketProvider | None, list[Any], Brokerage | None]:
        """The market source, every connected source that carries news, and the broker, as Settings
        now have them. A role whose credentials did not change keeps the very object it had."""
        previous = self.problems.copy()
        self.problems.clear()
        sources = {
            name: source
            for name, provider in PROVIDERS.items()
            if provider.market and (source := self._market(name))
        }
        self.sources = sources
        section = self._settings["sources"]
        self.calendar_sources = []
        for name, source in (sources | {"robinhood": self.robinhood}).items():
            provider = PROVIDERS[name]
            if provider.supports("calendar") and section[f"{name}_calendar"]:
                if provider.allowed("calendar", self.filled("market", name) or {}):
                    self.calendar_sources.append(source)
                else:
                    self.problems[f"{name}_calendar"] = wording.say("当前套餐未配置此功能")
        self.rtpr = sources.get("rtpr") if section["rtpr_news"] else None

        def choose(role: str, default: Any = None) -> Any:
            name = section[role]
            if name == "off" or (not name and default is None):
                return None
            name = name or default.name
            source = sources.get(name)
            if source is None or not PROVIDERS[name].supports(role):
                if section[role]:
                    self.problems[role] = self.problems.get(f"source:{name}") or wording.say(
                        "所选数据源未连接或不支持此功能"
                    )
                return None
            if (
                not PROVIDERS[name].allowed(role, self.filled("market", name) or {})
                or (role == "intraday" and not getattr(source, "interval_source", True))
                or (role == "options" and not hasattr(source, "option_chain"))
            ):
                if section[role]:
                    self.problems[role] = wording.say("当前套餐未配置此功能")
                return None
            return source

        # Only automatic mode may fall back when the preferred source is unavailable.
        stock_sources = {
            name: source
            for name, source in sources.items()
            if PROVIDERS[name].supports("market")
            and PROVIDERS[name].allowed("market", self.filled("market", name) or {})
        }
        market = (
            choose("market")
            if section["market_pinned"]
            else stock_sources.get(section["market"]) or next(iter(stock_sources.values()), None)
        )
        self.option_source = choose("options", market)
        if market is None and self.option_source is not None:
            self.problems["options"] = wording.say("期权研究还需要主报价来确定行权价范围。")
        self.movers = choose("movers", market)
        self.history = choose("history", market)
        self.intraday = choose("intraday", self.history)
        # New chart-only streams may cost quota and take a socket. Never start them implicitly.
        self.chart_stream = choose("chart_stream", self.intraday if hasattr(self.intraday, "ticks") else None)
        selected = self._settings["broker"]["provider"]
        self.order_enabled = not selected or self._settings["broker"].get(f"{selected}_order_stream") is True
        if selected == "robinhood":
            broker = self._robinhood_broker()
        elif selected in self.oauth:
            broker = self._oauth_source(selected, "broker")
        else:
            broker = self._connected("broker", selected)
        for role, problem in self.problems.items():
            if problem != previous.get(role):
                self._store.log_error(role, problem)
        in_use = [*sources.values(), broker]
        self._made = {
            made: built for made, built in self._made.items() if any(built is used for used in in_use)
        }
        feeds = []
        for name, source in sources.items():
            provider = PROVIDERS[name]
            if (
                ("personal_news" in provider.capabilities and section["rtpr_pipeline"] is not True)
                or not provider.supports("news")
                or not section[f"{name}_news"]
            ):
                continue
            if hasattr(source, "news") and provider.allowed("news", self.filled("market", name) or {}):
                feeds.append(source)
            else:
                self.problems[f"{name}_news"] = wording.say("当前套餐未配置此功能")
        shared = {}
        for name, source in sources.items():
            if not PROVIDERS[name].supports("shared_news_push"):
                continue
            subscription = SharedFeed(
                source, source is self.chart_stream, source in feeds and section[f"{name}_news_push"]
            )
            if subscription.chart or subscription.news:
                old = self.shared.get(name)
                shared[name] = old if old == subscription else subscription
        self.shared = shared
        # A real series can be useful without any spot quote. Demo prices must never
        # replace a deliberately selected history or be overlaid on a real chart.
        named_chart = any(
            section[role] not in ("", "off") for role in ("history", "intraday", "chart_stream")
        )
        if (
            market is None
            and self._demo
            and not stock_sources
            and not section["market_pinned"]
            and not named_chart
        ):
            self.history = None if section["history"] == "off" else self._demo
            self.intraday = None if section["intraday"] == "off" else self.history
            self.chart_stream = None
            return (
                self._demo,
                feeds,
                broker if selected in ("robinhood", *self.oauth) else broker or self._demo,
            )
        return market, feeds, broker

    def routes(self, market: Any, broker: Any) -> dict[str, Any]:
        """Effective roles are separate from saved preferences, masked keys and plan claims."""
        selected = {
            "market": market,
            "history": self.history,
            "intraday": self.intraday,
            "chart_stream": self.chart_stream,
            "options": self.option_source if market else None,
            "movers": self.movers,
            "broker": broker,
        }
        if not hasattr(selected["options"], "option_chain") or getattr(market, "name", "") == "demo":
            selected["options"] = market if getattr(market, "name", "") == "demo" else None
        # A first request can still discover a delayed or single-venue subscription.
        # Do not advertise the best possible product while the entitlement is unknown.
        pending = not getattr(market, "quotes_verified", True)
        pending_options = pending or (
            execution_quotes(market) and not getattr(market, "options_verified", True)
        )
        live = getattr(market, "name", "") != "demo"
        return {
            "active": {role: getattr(source, "name", None) for role, source in selected.items()},
            "quotes_pending": pending,
            "options_pending": pending_options,
            "execution_quotes": live and not pending and execution_quotes(market),
            "execution_options": live and not pending_options and execution_options(market),
            "calendars": [
                source.name for source in self.calendar_sources if getattr(source, "connected", True)
            ],
            "clock": getattr(broker if hasattr(broker, "clock") else market, "name", None)
            if hasattr(broker, "clock") or hasattr(market, "clock")
            else None,
            "problems": dict(self.problems),
        }

    def _market(self, name: str) -> MarketProvider | None:
        if name not in self.oauth:
            source = self._connected("market", name)
        elif self.oauth[name]["market"].grant or self._settings["sources"]["market"] == name:
            source = self._oauth_source(name, "market")
        else:
            return None
        # Supply the built-in transports only to a market connection. An adapter
        # can already have its own chart wire, or a shared primary price stream.
        if (
            source is not None
            and PROVIDERS[name].supports("chart_stream")
            and not hasattr(source, "ticks")
            and not hasattr(source, "chart_wire")
        ):
            fields = self.filled("market", name) or {}
            source.chart_wire = ChartWire(source, fields.get("api_key") or fields.get("api_token", ""))
        return source

    def _robinhood_broker(self) -> Brokerage | None:
        grant = self.robinhood.broker_grant
        if not grant:
            self.problems["broker"] = (
                wording.say("原 Agentic 账户已变更，请重新登录 Robinhood 并核对账户")
                if self.robinhood.connected
                else wording.say("请先登录 Robinhood 并授权")
            )
            return None
        made = ("robinhood", grant)
        if made not in self._made:
            self._made[made] = RobinhoodBroker(self.robinhood)
        return self._made[made]
