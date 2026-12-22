"""What the event monitors search for, and which results are set aside. The headlines are real ones."""

from dataclasses import replace
from datetime import timedelta
from email.utils import format_datetime

import pytest
from test_event_findings import a_followed_plan, brings
from test_event_monitor import (  # noqa: F401
    active,
    add,
    headline,
    reader,
    release_page,
    settle,
    since_an_hour,
    told,
)
from test_service import asking, engine  # noqa: F401

from advisor import event_policy as policy
from advisor import event_search
from advisor.sources.rss import Rss
from advisor.util import iso, utcnow

FRONT = "Stocktwits - Stock Market Live Quotes, Social Community Discussions, News, Stock Rankings & Earnings"


PAGES = [
    (FRONT, ""),
    ("Stocktwits", "Stocktwits"),
    ("Breaking News, Latest News and Videos | CNN", "cnn.com"),
    ("Reuters | Breaking International News & Views", ""),
    ("Business News, Latest Business Headlines & Analysis", ""),
    ("Earnings calendar for:", "Yahoo Finance UK"),
    ("Earnings Calendar - Yahoo Finance", "finance.yahoo.com"),
    ("US Economic Calendar This Week", ""),
    ("IPO Calendar for December 2026", ""),
    ("Anthropic, PBC (ANT) Stock Price, News, Quote & History", ""),
    ("NVIDIA Corporation (NVDA) Stock Price & Overview", ""),
    ("Tesla (TSLA) Stock Forecast & Price Target", ""),
    ("S&P 500 Historical Data", "Investing.com"),
    ("Micron Technology Dividend History", ""),
    ("Consumer Price Index: Meaning and How to Read", "Gotrade"),
    ("Injunction: Definition, Types, and Examples", ""),
    ("What Is the Consumer Price Index (CPI)?", ""),
    ("What Is a Trading Halt?", ""),
    ("What Is Core PCE? Definition and How It Works", ""),
]


@pytest.mark.parametrize(("title", "publisher"), PAGES)
def test_a_page_that_is_there_every_day_is_known_by_its_whole_title(title, publisher):
    assert event_search.standing(title, publisher)


REPORTS = [
    "Micron Delivers Record Financial Results, but Stock Price Retreats Under Pressure",
    "Nvidia beats quarterly earnings estimates, shares jump 8%",
    "Nvidia Reports Third Quarter Fiscal 2027 Results",
    "Micron Technology, Inc. Fiscal Q1 Results Top Estimates",
    "Tesla misses on revenue, holds full-year delivery outlook",
    "Lam Research earnings: revenue up 14%, guidance raised",
    "Apple Q1 results: live updates",
    "Judge grants Nvidia injunction, shares climb 5%",
    "Appeals Court Upholds AI Training Injunction Against Anthropic",
    "Federal judge in Rhode Island rules for four states in AI case",
    "Supreme Court Declines to Hear Tesla Appeal",
    "What the Anthropic Ruling Means for AI Training",
    "What is at stake in the four states' case against Anthropic",
    "What Is Nvidia's Injunction About? The Ruling, Explained",
    "Nvidia confirms merger in 8-K, shares rise 3%",
    "Sandisk 8-K: Departure of Chief Financial Officer",
    "Nvidia trading halted, shares down 17%",
    "Trading Halt: Oklo Inc. Pending News",
    "Nasdaq Halts Trading in TeraWulf",
    "Google completes purchase of Wiz",
    "KLA to Acquire Inspection Rival in $4.2 Billion Deal",
    "Merger Talks Between Lam Research and KLA Collapse",
    "FDA Approval for Lilly's Oral Obesity Pill",
    "Nvidia wins export approval, shares climb 3%",
    "EU Clears Synopsys Deal With Conditions",
    "NRC Approval Puts Oklo's First Reactor on Track",
    "BIS Expands Export Controls on AI Chips",
    "Treasury Sanctions Chinese Chip Distributor",
    "New Sanctions Hit Russian LNG Shipments",
    "Tesla Recall Covers 1.2 Million Vehicles Over Battery Fault",
    "Tesla recalls Cybertruck over battery fires",
    "US CPI rises 0.4% in May, historical data revised",
    "Consumer Price Index: November 2026",
    "Consumer prices cool to 2.6% as rents ease",
    "Core PCE Inflation Accelerates to 3.1%, Three-Year High",
    "Personal Income and Outlays, November 2026",
    "Fed Holds Rates Steady, Dot Plot Shows Two Cuts",
    "FOMC Statement: Committee Lowers Target Range by a Quarter Point",
    "Federal Reserve issues FOMC statement",
    "Oklo Announces Pricing of $400 Million Public Offering",
    "TeraWulf arranges $5.25 billion financing for Kentucky data center campus",
    "Breaking News: Nvidia wins export licence",
    "Breaking News - Nvidia Chief Executive Out",
    "Earnings calendar: Micron and Nike report on Tuesday",
    "Nvidia Stock Price Target Raised to $300 at Morgan Stanley",
]


@pytest.mark.parametrize("title", REPORTS)
@pytest.mark.parametrize("path", ["", "/", "/news/1"])
def test_no_report_is_taken_for_a_page_that_is_there_every_day(title, path):
    assert not event_search.standing(title, "Reuters", path)


@pytest.mark.parametrize(
    ("title", "path", "named", "aside"),
    [
        ("Overview", "/calendar/earnings-calendar", False, True),
        ("Overview", "/quote/TSLA/", False, True),
        ("Overview", "/terms/c/consumerpriceindex.asp", False, True),
        ("Overview", "/", False, False),
        ("Overview", "/news/tesla-battery-supply", False, False),
        ("Tesla in Texas", "/quote/TSLA/", True, False),
        ("Output halted", "/quote/TSLA/", False, False),
    ],
)
def test_an_address_only_helps(title, path, named, aside):
    assert event_search.standing(title, "Example", path, named=named) is aside


def test_words_of_the_event_keep_a_title_that_looks_like_a_page():
    title = "Injunction: Definition, Types, and Examples"
    assert event_search.standing(title) and not event_search.standing(title, own=True)


def test_only_the_beginning_of_a_title_is_read():
    page = "Stock Price, " + "News, " * 48
    assert event_search.standing(page) and event_search.standing(page + "Quote, and then a ruling")


@pytest.mark.parametrize(
    ("title", "remark"),
    [
        ("KLA (KLAC) Down 3.8% but Still Overvalued", True),
        ("KLA (KLAC) Down 3.8% but Still Overvalued - GuruFocus", True),
        ("KLA (NASDAQ:KLAC) Stock Falls 3.8% - Here's Why - MarketBeat", True),
        ("KLA (NASDAQ:KLAC) Shares Down 3.1% - Time to Sell?", True),
        ("KLA Corp Shares Look Overvalued", True),
        ("KLA stock is up 2% today", True),
        ("Stock falls 2%", True),
        ("KLA shares drop 8% - regulators reject its merger", False),
        ("KLA shares fall 4% after US tightens export controls", False),
        ("KLA Stock Falls 3.8% on Weak Guidance", False),
        ("KLA wins export approval, shares climb 3%", False),
        ("KLA trading halted and shares down 17%", False),
        ("KLA revenue up 14%", False),
        ("Nvidia stock is up 2% today", False),
        ("Stocks fall 2% today", False),
    ],
)
def test_a_remark_on_the_price_says_nothing_else(title, remark):
    company = event_search.naming((("KLAC", "KLA CORP"),))
    assert event_search.price_remark(title, company, "MarketBeat, GuruFocus") is remark


@pytest.mark.parametrize(
    ("symbol", "name", "text", "found"),
    [
        ("JPM", "JPMorgan Chase & Co.", "JPMorgan reports", True),
        ("JPM", "JPMORGAN CHASE & CO", "JPMorgan reports", True),
        ("SNX", "TeraData Systems Inc", "TeraData reports", True),
        ("AXP", "AMERICAN EXPRESS CO", "American airlines report", False),
        ("FSLR", "First Solar, Inc.", "First results", False),
        ("GE", "General Electric Co", "General results", False),
        ("AMAT", "Applied Materials Inc", "Applied science", False),
    ],
)
def test_a_company_is_found_by_a_first_word_only_it_has(symbol, name, text, found):
    assert bool(event_search.naming(((symbol, name),)).search(text)) is found


NAMED = {
    "ANT": "Anthropic, PBC",
    "CHAT": "CHAT",
    "GOOG": "Alphabet Inc.",
    "IBIT": "iShares Bitcoin Trust ETF",
    "LRCX": "LAM RESEARCH CORP",
    "NVDA": "NVIDIA CORP",
    "SPCX": "SPACE EXPLORATION TECHNOLOGIES CORP",
    "SPY": "SPDR S&P 500 ETF TRUST",
    "TSLA": "Tesla, Inc.",
    "JNJ": "JOHNSON & JOHNSON",
}


@pytest.mark.parametrize(
    ("symbol", "what", "question", "query"),
    [
        ("ANT", "Monarch 项目正式更新", "", "Anthropic Monarch"),
        ("ANT", "TeraWulf利息补偿条款披露", "正式合同是否确认Anthropic承担补偿？", "TeraWulf Anthropic"),
        ("ANT", "法院禁令与下一代模型开训", "", "Anthropic AI training (injunction OR ruling OR judge)"),
        ("CHAT", "芯片出口新规及企业订单影响", "是否下调业绩？", 'chip "export controls"'),
        ("CHAT", "AI 数据中心项目融资新进展", "以公告为准？", 'AI "data center" financing'),
        ("GOOG", "2026年第四季度财报", "", 'Google ("fourth quarter" OR Q4) results'),
        ("IBIT", "签名安全通报", "", "bitcoin signature vulnerability"),
        ("LRCX", "连续两季营业利润率变化", "财报", '"Lam Research" quarterly results'),
        ("NVDA", "客户回款及信用损失披露", "", 'Nvidia (receivables OR "credit loss")'),
        ("NVDA", "NVIDIA Corp 芯片供应", "", "Nvidia chip supply"),
        ("SPCX", "奥斯汀扩建出资安排披露", "财报附注", "SpaceX Austin (expansion OR financing)"),
        ("SPY", "SPY基金结构变更", "以公告为准？", "SPY prospectus"),
        ("TSLA", "芯片投资及现金流指引披露", "业绩稿", 'Tesla chip (capex OR "cash flow" OR guidance)'),
        ("JNJ", "公司公告", "", '"Johnson and Johnson" announcement'),
    ],
)
def test_a_query_has_the_everyday_name_and_the_words_of_the_event(symbol, what, question, query):
    point = {"what": what, "question": question}
    recipe = policy.recipe_for(
        point, symbol, symbol not in ("CHAT", "SPY"), "" if what.startswith("TeraWulf") else NAMED[symbol]
    )
    assert recipe.query == query == policy.clean_query(query)


@pytest.mark.parametrize(
    ("hint", "query", "methods", "interval"),
    [
        ("news,search|900|Nvidia H200 licence", "Nvidia H200 licence", ["news", "search"], 900),
        ("news,agency,search|900|Nvidia H200 licence", "Nvidia H200 licence", None, 1800),
        ("news,search|soon|Nvidia H200 licence", "Nvidia H200 licence", None, 1800),
        ("||Nvidia H200 licence", "Nvidia H200 licence", None, 1800),
        ("news,search|900|英伟达 财报重述", "Nvidia restatement", ["news", "search"], 900),
        ("news,search|900|my account", "Nvidia restatement", None, 1800),
        ("news,search|900|NVDA my basis 132.54", "Nvidia restatement", None, 1800),
        ("||Nvidia 8500 USD invested", "Nvidia restatement", None, 1800),
        (
            "news,search|900|S.6088 NVIDIA H200 BIS export licenses Intel China AI chip orders",
            "Nvidia restatement",
            ["news", "search"],
            900,
        ),
    ],
)
def test_a_good_query_outlives_the_rest_of_the_hint(hint, query, methods, interval):
    point = {"what": "公司宣布财报重述", "discovery": hint}
    recipe = policy.recipe_for(point, "NVDA", True, NAMED["NVDA"])
    usual = policy.recipe_for(point | {"discovery": ""}, "NVDA", True, NAMED["NVDA"]).methods
    assert (recipe.query, recipe.methods, recipe.interval) == (query, methods or usual, interval)


REACHED = {
    "what": "第一档买入区间到达",
    "question": "首次在15:30看到QQQ不高于655美元时，报价是否仍在650美元及以上？",
    "when": "每个正常交易日美东15:30由系统核价",
}


def test_an_event_that_is_only_a_price_is_not_searched_for():
    assert policy.recipe_for(REACHED, "QQQ", False, "QQQ") is None
    for what, question in (
        ("美光更新存储合约价格展望", "合约价格是否下行？"),
        ("公司公告触及买入条件", "公告后股价是否回落？"),
        ("新产品价格公布", "定价是否高于上一代？"),
        ("关键客户态度变化", "消息之后股价是否回落？"),
    ):
        assert policy.recipe_for({"what": what, "question": question}, "MU", True, "MICRON TECHNOLOGY INC")


ABOVE = "股价是否仍在150美元以上？"


@pytest.mark.parametrize(
    ("what", "question", "when"),
    [
        ("股价突破150美元", ABOVE, ""),
        ("NVDA股价突破150美元", ABOVE, ""),
        ("Nvidia 股价突破150美元", ABOVE, ""),
        ("英伟达股价跌破150美元", "报价是否低于150美元？", ""),
        (
            "第二档买入区间到达",
            "首次在15:30看到NVDA不高于630美元时，报价是否仍在625美元及以上？",
            "从下一正常交易日起，每个正常交易日美东15:30由系统核价；仅在第二档仍有效且未触发e3.a、e4.a或e5.a时，"
            "首次报价不高于630美元才判定，不要求第一档已经成交。",
        ),
    ],
)
def test_a_price_is_known_by_every_word_being_of_prices(what, question, when):
    point = {"what": what, "question": question, "when": when}
    assert event_search.price_alone(point, "NVDA", NAMED["NVDA"])


@pytest.mark.parametrize(
    ("what", "question", "when"),
    [
        ("收购获批后股价突破120美元", "收购是否获批，股价是否仍在120美元以上？", ""),
        ("FDA批准后股价突破150美元", "FDA是否批准了新药，且股价仍在150美元以上？", ""),
        ("BIS出口许可生效后股价突破150美元", "商品出口许可是否生效且股价仍在150美元以上？", ""),
        *(
            (f"{news}后股价突破150美元", ABOVE, "")
            for news in (
                "收购完成",
                "反垄断审批通过",
                "许可到手",
                "上诉裁定",
                "财报",
                "上调指引",
                "签订合同",
                "停牌",
                "复牌",
                "FDA approval",
                "Merger",
                "Export licence",
                "Court ruling",
                "Earnings",
                "Guidance",
                "New contract",
                "Trading halt",
                "AMD ",
            )
        ),
        ("Stock above 150 after FDA approval", "Is the price still above 150?", ""),
        ("股价突破150美元", "收购获批后股价是否仍在150美元以上？", ""),
        ("股价突破150美元", "Is the merger approved, 且股价仍在150美元以上？", ""),
        ("股价突破150美元", ABOVE, "FDA批准后的首个交易日"),
        ("股价突破分析师目标价", "分析师目标价是否高于现价？", ""),
        ("股价突破目标价", "目标价是否高于现价？", ""),
    ],
)
def test_any_other_word_keeps_the_monitor(what, question, when):
    point = {"what": what, "question": question, "when": when}
    assert not event_search.price_alone(point, "NVDA", NAMED["NVDA"])
    assert policy.recipe_for(point, "NVDA", True, NAMED["NVDA"])


@pytest.mark.parametrize(
    ("more", "alone"),
    [
        ({}, True),
        ({"discovery": "news,search|900|"}, True),
        ({"discovery": "news,search|900|Nvidia price target"}, False),
        ({"outcomes": [{"evidence": "正常交易日美东15:30报价严格低于150美元，未触发暂停买入。"}]}, True),
        ({"outcomes": [{"evidence": "报价低于150美元"}, {"evidence": "公司公告确认"}]}, False),
    ],
)
def test_evidence_and_a_query_of_the_plan_writer_keep_the_monitor_too(more, alone):
    point = {"what": "股价突破150美元", "question": ABOVE} | more
    assert event_search.price_alone(point, "NVDA", NAMED["NVDA"]) is alone
    assert (policy.recipe_for(point, "NVDA", True, NAMED["NVDA"]) is None) is alone


@pytest.mark.parametrize(
    ("what", "question", "query"),
    [
        ("公司动态", "账户 AB123456C 持仓的公司是否获批？", "Nvidia holdings approval"),
        ("账户 AB123456C 持仓风险与并购进展", "收购完成了吗？", "Nvidia holdings acquisition"),
        ("NVDA merger exposure for my 250 shares", "", "Nvidia news"),
        ("公司动态", "我持有 300 股 NVDA 成本 131.5 是否获批？", "Nvidia news"),
        ("Trim 40 shares at 212.5 if FDA approves", "", "Nvidia news"),
        ("My cost basis 131.50 qty 250 merger", "", "Nvidia news"),
        ("公司并购进展", "成本价 131.50 的 250 股要不要卖？", "Nvidia acquisition"),
        ("IBKR U1234567 margin call", "", "Nvidia news"),
        ("U1234567 账户事件", "是否强平？", "Nvidia news"),
        ("My acct AB12CD34 before reporting", "Will earnings meet guidance?", "Nvidia quarterly results"),
        ("My broker login BlueHeron", "Will earnings meet guidance?", "Nvidia quarterly results"),
        ("My NVDA cost is eighty dollars", "", "Nvidia news"),
        ("公司动态", "我的 BlueHeron 户头里的芯片是否召回？", "Nvidia chip recall"),
        # A private text gives neither its names nor its period, whichever text it is.
        ("账户 Schwab 的 Blackwell 召回", "", "Nvidia recall"),
        ("公司动态", "账户 Schwab 里的 Blackwell 芯片是否召回？", "Nvidia chip recall"),
        ("账户里 2026年第四季度财报", "", "Nvidia quarterly results"),
        ("季度财报", "", "Nvidia quarterly results"),
        # The other text is still open.
        ("Blackwell 召回", "账户 AB123456C 要不要卖出？", "Nvidia Blackwell recall"),
    ],
)
def test_a_private_text_is_only_translated(what, question, query):
    point = {"what": what, "question": question}
    assert policy.recipe_for(point, "NVDA", True, NAMED["NVDA"]).query == query


@pytest.mark.parametrize(
    ("what", "question", "query"),
    [
        ("公司动态", "AB12-CD34 里的 Blackwell 是否召回？", "Nvidia Blackwell"),
        ("Has 250 in NVDA before the merger", "", "Has in NVDA before the merger"),
        ("Paid 131.50 for 8,500 of it, merger pending", "", "Nvidia Paid for of it, merger pending"),
        ("NVDA merger, ref AB12-CD34", "", "NVDA merger, ref"),
        ("250 131.50 AB12CD34", "", "Nvidia news"),
    ],
)
def test_no_number_of_a_plan_is_searched_for(what, question, query):
    """A share count, a cost and an account can stand in a text that nothing marks as private."""
    point = {"what": what, "question": question}
    assert policy.recipe_for(point, "NVDA", True, NAMED["NVDA"]).query == query


def test_a_docket_is_not_taken_for_a_name_or_out_of_a_private_text():
    for what, query in (
        ("1:26-CV-00944-SRB 案裁定", "1:26-CV-00944 court order"),
        ("账户涉及 1:26-cv-00944 案裁定", "Nvidia (injunction OR ruling OR judge)"),
    ):
        assert policy.recipe_for({"what": what}, "NVDA", True, NAMED["NVDA"]).query == query
    timed = {"what": "法院裁定", "when": "账户涉及的 1:26-cv-00944 案宣判后"}
    assert "00944" not in policy.recipe_for(timed, "NVDA", True, NAMED["NVDA"]).query
    # The subject of a case is what it is searched for by, where there is one.
    timed["when"] = "1:26-cv-00944 案宣判后"
    assert policy.recipe_for(timed, "NVDA", True, NAMED["NVDA"]).query == "1:26-cv-00944 court order"


@pytest.mark.parametrize(
    "query",
    [
        "Nvidia U1234567",
        "Nvidia AB123456C",
        "Nvidia 123456789",
        "Nvidia merger acct BlueHeron",
        "Nvidia merger 250 shs",
        "Nvidia merger cost 131.50",
        "Nvidia merger USD 8500 investment",
        "NVDA cost basis 131.50",
        "NVDA cost  basis 131.50",
        "NVDA average cost of eighty",
        "NVDA avg cost of eighty",
        "NVDA avg. cost of eighty",
        "NVDA qty 250",
        "NVDA qty250",
        "NVDA entry price 131.50",
        "NVDA cost 2026.50",
        "Nvidia login BlueHeron",
        "Nvidia user ID GreenBrook",
        "Nvidia broker ID GreenBrook",
        "Nvidia broker ABC123456",
        "Nvidia AB12CD34XY",
    ],
)
def test_accounts_and_costs_are_not_searched_for(query):
    """However long the plan writer's query is."""
    for hint in (query, f"{query} and the export licence for China this winter"):
        point = {"what": "公司宣布财报重述", "discovery": f"news,search|900|{hint}"}
        assert policy.recipe_for(point, "NVDA", True, NAMED["NVDA"]).query == "Nvidia restatement"


@pytest.mark.parametrize(
    "query",
    [
        "1:26-cv-00944 court order",
        "3:26-cr-00123-SRB ruling",
        "Nvidia 2026Q4 results",
        "Nvidia H20 licence",
        "Nvidia RTX 5090 recall",
        "Nvidia Blackwell 50000 GPUs",
        "AI rule EO 14110",
        "bitcoin margin call",
        "SPY holdings earnings",
        "COST 2026 membership renewal",
        "FDA K231234 clearance",
        "NCT04280705 trial results",
        "FDA BLA761234 approval",
        "Nvidia Q4FY27 results",
        "Freeport copper mine strike",
        "Rhode Island 1:26-cv-12345 Our Lady injunction",
    ],
)
def test_public_numbers_and_words_can_be_searched_for(query):
    assert policy.clean_query(query) == query
    point = {"what": "公司宣布财报重述", "discovery": "||" + query}
    assert policy.recipe_for(point, "NVDA", True, NAMED["NVDA"]).query == query


def test_a_reader_can_search_for_what_a_plan_writer_may_not():
    """The words are the reader's own, and a lawsuit can be about a cost basis."""
    query = "cost basis lawsuit USD 300 billion"
    assert policy.clean_query(query) == query


def filed(d):
    return {row["title"]: row["state"] for row in d.store.query("SELECT title,state FROM event_observations")}


async def followed(d, name, symbol="SPCX", **more):
    d.store.add_watch(symbol, name, None)
    add(d, symbol=symbol, methods=["news", "quick", "search", "deep"], **more)
    since_an_hour(d)
    d._reload(utcnow().timestamp())
    return list(d._rows.values())


async def test_only_a_standing_page_is_set_aside_unasked(active, reader):  # noqa: F811
    d = active
    rows = await followed(d, NAMED["SPCX"], what="SpaceX earnings", query="SpaceX earnings")
    asked = reader("no")
    titles = [
        "SDCL Efficiency Income Trust Plc 2027 Q2 - Results - Earnings Call Presentation (SDCLF)",
        "SpaceX (SPCX) Down 3.8% but Still Overvalued",
        "SpaceX earnings preview: what to expect",
        "Gardening tips for the winter",
    ]
    pages = [FRONT, "SpaceX (SPCX) Stock Price, News, Quote & History"]
    docs = [headline(title, str(n)) for n, title in enumerate([*pages, *titles])]
    await d._report("search", rows, docs, 900)
    # One without a word of the event or the company's name is passed over, as it always was.
    assert set(asked) == {*titles[:3]} and filed(d) == dict.fromkeys([*pages, *titles[:3]], "filtered")


@pytest.mark.parametrize(
    ("what", "query", "title", "aside"),
    [
        # A page about a figure has its name, which is no sign of a report.
        ("CPI 公布", policy.MACRO_TERMS["cpi"], "Consumer Price Index: Meaning and How to Read", True),
        ("SpaceX injunction", "SpaceX injunction", "Injunction: Definition, Types, and Examples", False),
    ],
)
async def test_a_word_of_the_event_is_a_reason_to_ask(active, reader, what, query, title, aside):  # noqa: F811
    d = active
    rows = await followed(d, NAMED["SPCX"], what=what, query=query)
    asked = reader("yes")
    await d._report("search", rows, [headline(title)], 900)
    assert asked == ([] if aside else [title]) and filed(d) == {title: "filtered" if aside else "lead"}


async def test_a_search_gives_all_its_results(monkeypatch):
    rss = Rss(None)
    stamp = format_datetime(utcnow())
    items = "".join(f"<item><title>Report {n}</title><pubDate>{stamp}</pubDate></item>" for n in range(20))

    async def text(query):
        return f"<rss><channel>{items}</channel></rss>"

    monkeypatch.setattr(rss, "_google_text", text)
    assert len(await rss.event_search("Nvidia")) == 20


@pytest.mark.parametrize(
    ("title", "verdict", "state"),
    [
        ("SpaceX lease terms disclosed", "unclear", "lead"),
        ("SPCX lease terms disclosed", "unclear", "lead"),
        ("OtherCo lease terms disclosed", "unclear", "lead"),
        ("OtherCo quarterly earnings", "unclear", "filtered"),
        ("OtherCo quarterly earnings", "yes", "lead"),
        ("SpaceX quarterly earnings", "unclear", "lead"),
        ("SpaceX names a new chief", "unclear", "filtered"),
        ("SpaceX (SPCX) Stock Falls 1.4% on No Lease News", "unclear", "lead"),
        ("SpaceX lease: SPCX Stock Falls 1.4%", "unclear", "lead"),
        ("SpaceX (SPCX) Shares Fall 1.4% - Google News", "unclear", "filtered"),
        ("SpaceX earnings preview", "unclear", "lead"),
    ],
)
async def test_a_common_word_needs_the_company_or_a_clear_yes(active, reader, title, verdict, state):  # noqa: F811
    d = active
    await followed(d, NAMED["SPCX"], what="SpaceX lease shares earnings", query="SpaceX lease earnings")
    # A company may report before the day it is expected to.
    due = iso(utcnow() + timedelta(days=1))
    d.store.execute("UPDATE event_monitors SET spec=json_set(spec,'$.target',?)", (due,))
    d._reload(utcnow().timestamp())
    rows = list(d._rows.values())
    reader(verdict)
    await d._report("search", rows, [headline(title)], 900)
    assert filed(d) == {title: state}


@pytest.mark.parametrize(
    ("symbol", "name", "title", "state"),
    [
        ("COST", "COSTCO WHOLESALE CORP /NEW", "Costco reports record earnings", "lead"),
        ("COST", "COSTCO WHOLESALE CORP /NEW", "The cost of quarterly earnings", "filtered"),
        ("KO", "Coca-Cola Company", "Coca Cola posts earnings above estimates", "lead"),
        ("KO", "COCA COLA CO", "Coca-Cola posts earnings above estimates", "lead"),
        ("TSM", "Taiwan Semiconductor Manufacturing Company", "Taiwan Semiconductor posts earnings", "lead"),
        ("GE", "GE Aerospace", "General Electric earnings beat estimates", "lead"),
        ("META", "Meta Platforms, Inc.", "Facebook parent posts record earnings", "lead"),
        ("FSLR", "First Solar, Inc.", "OtherCo first quarter earnings", "filtered"),
    ],
)
async def test_a_part_of_its_name_names_a_company(active, reader, symbol, name, title, state):  # noqa: F811
    d = active
    rows = await followed(d, name, symbol=symbol, what="季度财报", query=f"{symbol} earnings results")
    reader("unclear")
    await d._report("search", rows, [headline(title)], 900)
    assert filed(d) == {title: state}


async def test_a_figure_needs_no_company(active, reader):  # noqa: F811
    d = active
    what = "US CPI fourth quarter"
    rows = await followed(d, "SPDR S&P 500 ETF TRUST", symbol="SPY", what=what, query=what)
    reader("unclear")
    await d._report("search", rows, [headline("Inflation slows in fourth quarter")], 900)
    assert filed(d) == {"Inflation slows in fourth quarter": "lead"}


async def test_a_company_can_be_named_right_after_the_title(active, reader):  # noqa: F811
    d = active
    rows = await followed(d, NAMED["NVDA"], symbol="NVDA", what="季度财报", query="NVDA earnings results")
    reader("unclear")
    docs = [
        replace(headline(f"Quarterly earnings {key}", key), summary=f"{name} beat estimates.")
        for key, name in (("1", "Nvidia"), ("2", "Intel"))
    ]
    await d._report("search", rows, docs, 900)
    assert filed(d) == {"Quarterly earnings 1": "lead", "Quarterly earnings 2": "filtered"}


@pytest.mark.parametrize("answer", ["unclear", None])
async def test_the_words_of_the_search_and_of_the_plan_both_count(active, reader, answer):  # noqa: F811
    """What is searched for in English may be in the plan in Chinese."""
    d = active
    rows = await followed(d, NAMED["SPCX"], what="电池供应", query="SpaceX battery supply")
    d.store.execute("UPDATE event_monitors SET spec=json_set(spec,'$.feed_query','SPCX Megapack')")
    d._reload(utcnow().timestamp())
    rows = list(d._rows.values())
    reader(answer or "yes")
    if not answer:
        d.app.settings.update({"events": {"paid": False}})
    titles = ["Battery supply cut by a fire", "Megapack output halted", "SpaceX hires a pilot"]
    remark = "SpaceX (SPCX) Stock Falls 1.4%"
    await d._report("search", rows, [headline(t, str(n)) for n, t in enumerate([*titles, remark])], 900)
    assert filed(d) == {titles[0]: "lead", titles[1]: "lead", titles[2]: "filtered", remark: "filtered"}


@pytest.mark.parametrize("answer", ["yes", "unclear", None])
async def test_what_is_written_before_a_figure_is_due_is_asked_about_too(active, reader, answer):  # noqa: F811
    d = active
    add(d, symbol="", what="PCE inflation", methods=["news", "quick", "search"], query="US PCE inflation")
    since_an_hour(d)
    asked = reader(answer or "yes")
    if not answer:
        d.app.settings.update({"events": {"paid": False}})
    early, late = "PCE inflation Dec 23: Bitcoin faces last inflation print", "PCE inflation rose 0.3%"
    due = iso(utcnow() - timedelta(minutes=5))
    d.store.execute("UPDATE event_monitors SET spec=json_set(spec,'$.target',?)", (due,))
    d._reload(utcnow().timestamp())
    rows = list(d._rows.values())
    await d._report("search", rows, [headline(early, "1", 6), headline(late, "2", 4)], 900)
    assert filed(d) == {early: "lead" if answer == "yes" else "filtered", late: "lead"}
    assert set(asked) == ({early, late} if answer else set())


# What the monitors made of these before the search was reworded, which they still have to.
@pytest.mark.parametrize(
    ("what", "query", "title"),
    [
        ("Nvidia earnings", "NVDA earnings", "Nvidia beats quarterly earnings estimates, shares jump 8%"),
        ("Nvidia injunction", "NVDA injunction", "Judge grants Nvidia injunction, shares climb 5%"),
        ("Nvidia merger", "NVDA merger", "Nvidia confirms merger in 8-K, shares rise 3%"),
        ("Nvidia trading halt", "NVDA halt", "Nvidia trading halted, shares down 17%"),
        ("Nvidia approval", "NVDA approval", "Nvidia wins export approval, shares climb 3%"),
        ("US CPI", "US CPI", "US CPI rises 0.4% in May, historical data revised"),
    ],
)
async def test_a_report_that_gives_the_price_is_asked_about(active, reader, told, what, query, title):  # noqa: F811
    d = active
    rows = await followed(d, NAMED["NVDA"], symbol="NVDA", what=what, query=query)
    asked = reader("yes")
    await d._report("search", rows, [headline(title)], 900)
    await settle()
    assert asked == [title] and filed(d) == {title: "lead"} and len(told) == 1


@pytest.mark.parametrize("source", ["search", "deep"])
@pytest.mark.parametrize(
    ("symbol", "name", "what", "query", "title", "url"),
    [
        (
            "NVDA",
            "NVIDIA CORP",
            "季度财报",
            "NVDA earnings results",
            "Nvidia reports quarterly earnings",
            "/",
        ),
        (
            "NVDA",
            "NVIDIA CORP",
            "季度财报",
            "Nvidia quarterly results",
            "Earnings top estimates again",
            "/news/1",
        ),
        (
            "NVDA",
            "NVIDIA CORP",
            "季度财报",
            "Nvidia quarterly results",
            "Nvidia names a new chief",
            "/news/1",
        ),
        (
            "JPM",
            "JPMorgan Chase & Co.",
            "公司财报",
            "JPM",
            "JPMorgan has a first-quarter surprise",
            "/news/1",
        ),
        (
            "CHAT",
            "Roundhill Generative AI ETF",
            "芯片供应",
            "chip supply",
            "Chip supply disrupted by fire",
            "/news/1",
        ),
    ],
)
async def test_any_word_of_the_event_or_the_company_is_asked_about(
    active,  # noqa: F811
    reader,  # noqa: F811
    source,
    symbol,
    name,
    what,
    query,
    title,
    url,
):
    d = active
    rows = await followed(d, name, symbol=symbol, what=what, query=query)
    d.store.execute(
        "UPDATE event_monitors SET spec=json_set(spec,'$.feed_query',?)", (f"{symbol} earnings results",)
    )
    d._reload(utcnow().timestamp())
    rows, asked = list(d._rows.values()), reader("yes")
    doc = replace(headline(title), url="https://publisher.example.test" + url)
    await (d._found(symbol, doc, rows) if source == "deep" else d._report("search", rows, [doc], 900))
    assert asked == [title] and filed(d) == {title: "lead"}


async def test_a_page_is_read_for_words_its_title_does_not_have(active, reader, monkeypatch):  # noqa: F811
    d = active
    rows = await followed(d, NAMED["NVDA"], symbol="NVDA", what="季度财报", query="NVDA earnings results")
    asked = reader("yes")
    title, at = "Earnings top estimates for third straight quarter", headline("").published
    body = "The chipmaker issued its first statement today. " + "Markets remained calm. " * 30

    async def page(url):
        return release_page(url, title, body + "Nvidia topped estimates.", at)

    monkeypatch.setattr(d.sources, "_page", page)
    pages = await d._inspect(["https://news.example.test/1"], rows, utcnow())
    await d._report("search", rows, pages, 900)
    assert asked == [title] and filed(d) == {title: "lead"}


@pytest.mark.parametrize("settings", [{"paid": False}, {"daily_cents": 0}])
@pytest.mark.parametrize(
    ("symbol", "name", "what", "query", "title", "state"),
    [
        (
            "NVDA",
            "NVIDIA CORP",
            "季度财报",
            "NVDA earnings",
            "Nvidia reports earnings above expectations",
            "lead",
        ),
        (
            "CHAT",
            "Roundhill Generative AI ETF",
            "芯片供应",
            "chip supply",
            "Chip supply cut by a fire",
            "lead",
        ),
        ("NVDA", "NVIDIA CORP", "季度财报", "NVDA earnings", "Nvidia earnings preview", "lead"),
        ("NVDA", "NVIDIA CORP", "季度财报", "NVDA earnings", "OtherCo earnings preview", "filtered"),
        ("NVDA", "NVIDIA CORP", "chip supply", "chip", "Nvidia stock down 3%", "filtered"),
        ("NVDA", "NVIDIA CORP", "季度财报", "NVDA earnings", FRONT, "filtered"),
    ],
)
async def test_with_nobody_to_ask_the_event_s_words_are_enough(
    active,  # noqa: F811
    settings,
    symbol,
    name,
    what,
    query,
    title,
    state,
):
    d = active
    rows = await followed(d, name, symbol=symbol, what=what, query=query)
    d.app.settings.update({"events": settings})
    await d._report("search", rows, [headline(title)], 900)
    assert filed(d) == {title: state}


async def test_a_company_s_own_release_goes_by_its_words_as_before(active, told, monkeypatch):  # noqa: F811
    d = active
    d.store.add_watch("GOOG", "Alphabet Inc.", None)
    add(d, symbol="GOOG", what="谷歌收购", query="Google acquisition", methods=["ir", "news", "quick"])
    since_an_hour(d)
    d._reload(utcnow().timestamp())
    d.app.settings.update({"events": {"paid": False}})

    async def read(method, doc):
        return doc

    monkeypatch.setattr(d, "_read", read)
    doc = replace(headline("Google completes purchase of Wiz"), origin="GOOG")
    await d._report("ir", list(d._rows.values()), [doc], 900)
    await settle()
    assert filed(d) == {doc.title: "lead"} and len(told) == 1


async def test_a_feed_brings_every_word_of_the_event_and_survives_a_bad_address(active, reader):  # noqa: F811
    d = active
    await followed(d, NAMED["NVDA"], symbol="NVDA", what="季度财报", query="NVDA earnings results")
    asked = reader("yes")
    titles = ["Nvidia reports quarterly earnings", "Nvidia earnings beat estimates"]
    for n, (title, tag, url) in enumerate(
        zip(titles, ["AMD", "NVDA"], ["https://e.test/1", "https://[bad"], strict=True)
    ):
        d.arrived([d._article(headline(title, str(n)), [tag]) | {"url": url}])
    d._news_active += 1
    await d._drain()
    assert asked == titles and filed(d) == dict.fromkeys(titles, "lead")
    # The same address does no harm to what a search or a web check brings either.
    rows, title = list(d._rows.values()), "Nvidia earnings are in"
    await d._screen_one(d._article(headline(title)) | {"url": "https://[bad"}, rows, "search", "k")
    assert filed(d)[title] == "lead"


async def test_what_a_search_found_first_is_asked_about_once(active, reader):  # noqa: F811
    d = active
    rows = await followed(d, NAMED["NVDA"], symbol="NVDA", what="季度财报", query="NVDA earnings results")
    asked = reader("yes")
    doc = replace(headline("Quarterly earnings jump 30%"), summary="Nvidia reports earnings")
    await d._report("search", rows, [doc], 900)
    await d._screen_one(d._article(doc, ["NVDA"]), rows, "news", "feed")
    assert asked == [doc.title] and len(filed(d)) == 1


async def fed(d, doc, number, summary):
    """The article on its way in from one more feed."""
    brings(d, f"feed:{number}", doc.title, at=doc.published, summary=summary)
    d._news_active += 1
    await d._drain()


@pytest.mark.parametrize("first", ["no", "unclear", "yes", ""])
@pytest.mark.parametrize("source", ["search", "deep"])
@pytest.mark.parametrize(
    "title", ["Nvidia GPU deliveries to start next month", "Nvidia to ship Blackwell processors next month"]
)
async def test_a_headline_that_nothing_came_of_is_asked_about_once_more_when_feeds_bring_it(
    active,  # noqa: F811
    reader,  # noqa: F811
    told,  # noqa: F811
    first,
    source,
    title,
):
    d = active
    rows = await followed(d, NAMED["NVDA"], symbol="NVDA", what="英伟达芯片供应", query="NVDA GPU supply")
    d.app.settings.update({"events": {"paid": bool(first)}})  # or it cannot be asked at first
    doc, asked = headline(title), reader(first or "no")
    if source == "search":
        await d._report(source, rows, [doc], 900)
    else:
        await d._found("NVDA", doc, rows)
    assert len(asked) == bool(first) and len(told) == (first == "yes")
    d.app.settings.update({"events": {"paid": True}})
    reader("yes")
    for n, summary in enumerate(["", "Supply for Microsoft is confirmed.", "Supply is confirmed."]):
        await fed(d, doc, n, summary)
        assert len(asked) == bool(first) + (first != "yes")
    await settle()
    assert len(told) == 1


@pytest.mark.parametrize(
    ("summaries", "questions"),
    [
        (["Supply is confirmed."] * 4, 1),
        ([""] * 4, 1),
        (["Supply is confirmed.", "", "Supply is confirmed."], 1),
        (["", "", "Supply is confirmed.", "", "Supply is confirmed."], 2),  # more than a headline to read
    ],
)
async def test_what_several_feeds_bring_is_asked_about_once(active, reader, told, summaries, questions):  # noqa: F811
    d = active
    await followed(d, NAMED["NVDA"], symbol="NVDA", what="英伟达芯片供应", query="NVDA GPU supply")
    asked, doc = reader("no"), headline("Nvidia to ship Blackwell processors next month")
    for n, summary in enumerate(summaries):
        await fed(d, doc, n, summary)
    assert len(asked) == questions and not told


@pytest.mark.parametrize("first", ["", "no", "unclear", "yes"])
async def test_a_bare_headline_is_asked_about_again_when_there_is_more_to_read(active, reader, told, first):  # noqa: F811
    d = active
    await followed(d, NAMED["NVDA"], symbol="NVDA", what="英伟达芯片供应", query="NVDA GPU supply")
    d.app.settings.update({"events": {"paid": bool(first)}})  # or it cannot be asked at first
    asked, doc = reader(first or "no"), headline("Nvidia to ship Blackwell processors next month")
    await fed(d, doc, 0, "")
    assert len(asked) == bool(first)
    d.app.settings.update({"events": {"paid": True}})
    reader("yes")
    for n in (1, 2):
        await fed(d, doc, n, "Supply is confirmed.")
    await settle()
    assert len(asked) == bool(first) + (first != "yes") and len(told) == 1


async def test_what_the_company_published_is_asked_about_once(active, reader, told, monkeypatch):  # noqa: F811
    d = active
    d.store.add_watch("NVDA", NAMED["NVDA"], None)
    add(d, symbol="NVDA", what="英伟达芯片供应", query="NVDA GPU supply", methods=["ir", "news", "quick"])
    since_an_hour(d)
    d._reload(utcnow().timestamp())

    async def read(method, doc):
        return doc

    monkeypatch.setattr(d, "_read", read)
    asked = reader("no")
    doc = replace(headline("Nvidia to ship Blackwell processors next month"), origin="NVDA")
    await d._report("ir", list(d._rows.values()), [doc], 900)
    for n, summary in enumerate(["", "Supply is confirmed."]):
        await fed(d, doc, n, summary)
    assert asked == [doc.title] and not told


async def test_results_further_down_that_name_the_company_are_read_as_well(active, monkeypatch):  # noqa: F811
    d = active
    titles = [f"Company {n} reports results" for n in range(14)]
    titles += [f"Nvidia reports results, part {n}" for n in range(14)]

    async def search(query):
        return [{"title": t, "published_at": iso(utcnow()), "url": ""} for t in titles]

    monkeypatch.setattr(d.app.rss, "event_search", search)
    rows = await followed(d, NAMED["NVDA"], symbol="NVDA", what="季度财报", query="Nvidia results")
    found = [doc.title for doc in await d._search(rows, False, utcnow())]
    assert found == [*titles[:12], *titles[14:26]]
    # A figure is no company's, so there are no others to look for.
    d.store.execute("UPDATE event_monitors SET spec=json_set(spec,'$.kind','cpi')")
    d._reload(utcnow().timestamp())
    found = [doc.title for doc in await d._search(list(d._rows.values()), False, utcnow())]
    assert found == titles[:12]


async def test_a_web_check_spares_the_newsroom_a_standing_page(active, reader):  # noqa: F811
    d = active
    rows = await followed(d, NAMED["SPCX"], what="SpaceX lease", query="SpaceX lease")
    reader("yes")
    page = headline(FRONT)
    await d._found("SPCX", page, rows)
    assert filed(d) == {FRONT: "filtered"} and not d.store.query("SELECT id FROM news")


async def test_feeds_are_held_against_the_words_they_always_were(active, reader):  # noqa: F811
    d = active
    point = asking(None, "电池问题经营影响披露", "电池供应是否造成减产？", "卖出", "继续", id="e1")
    _, _, (row,) = await a_followed_plan(d, point)
    assert row["spec"]["recipe"]["query"].endswith('battery (supply OR "production cut")')
    assert row["spec"]["feed_query"] == "NVDA 电池问题经营影响披露"
    asked = reader("unclear")
    at = iso(utcnow())
    await d._screen_one({"title": "Tesla battery supply cut", "symbols": ["TSLA"], "published_at": at}, [row])
    assert not asked and not filed(d)
    title = "Nvidia battery supply cut"
    await d._screen_one({"title": title, "symbols": ["NVDA"], "published_at": at}, [row])
    assert asked == [title] and filed(d) == {title: "filtered"}


@pytest.mark.parametrize(
    ("what", "more", "query"),
    [
        ("CPI 公布", {}, policy.MACRO_TERMS["cpi"]),
        ("BIS出口许可生效", {}, "BIS NVDA export controls"),
        ("1:26-cv-00944 案裁定", {}, "1:26-cv-00944 court order"),
        ("2026年第四季度财报", {}, "NVDA earnings results 2026Q4"),
        ("公司宣布重组", {}, "NVDA 公司宣布重组"),
        ("账户 AB123456C 的公司", {}, "NVDA company news"),
        ("公司宣布重组", {"discovery": "news,search|900|英伟达 重组"}, "英伟达 重组"),
        ("公司宣布重组", {"discovery": "news,search|soon|英伟达 重组"}, "NVDA 公司宣布重组"),
        ("公司宣布重组", {"discovery": "news,agency|900|英伟达 重组"}, "NVDA 公司宣布重组"),
        ("公司宣布重组", {"discovery": "news,search|900|my account"}, "NVDA 公司宣布重组"),
        ("芯片交付", {"discovery": "news,search|900|Blackwell 50000 GPUs"}, "Blackwell 50000 GPUs"),
        ("芯片交付", {"discovery": "news,search|900|Nvidia USD 5 billion"}, "Nvidia USD 5 billion"),
    ],
)
def test_the_words_for_feeds_are_those_of_the_plan(what, more, query):
    assert policy.feed_query({"what": what} | more, "NVDA", True) == query


@pytest.mark.parametrize(
    "words",
    ["Rhode Island 1:26-cv-12345 禁令", "Rhode Island 1:26-cv-12345 federal judge ruling on the injunction"],
)
async def test_a_hint_that_is_not_searched_for_still_opens_the_docket(active, words):  # noqa: F811
    point = {"what": "法院禁令", "question": "禁令是否解除？", "discovery": f"news,court,search|900|{words}"}
    spec = active.spec_for("NVDA", point, 0)
    assert spec["case"] == "1:26-cv-12345" and active.methods(spec)["court"]
    assert spec["recipe"]["query"] == "(1:26-cv-12345 OR NVDA) (injunction OR ruling OR judge)"
    # One with something private in it says nothing at all.
    for private in ("account", "login"):
        kept = point | {"discovery": f"{point['discovery']} {private}"}
        assert "case" not in active.spec_for("NVDA", kept, 0)


@pytest.mark.parametrize(
    ("query", "result"),
    [
        ('"Lam Research" (injunction OR ruling)', '(1:26-cv-1 OR "Lam Research") (injunction OR ruling)'),
        ("(injunction OR ruling)", "1:26-cv-1 court order"),
        ("1:26-cv-1 court order", "1:26-cv-1 court order"),
    ],
)
def test_a_case_stands_in_for_the_company(query, result):
    assert event_search.with_case(query, "1:26-cv-1") == result


async def test_nothing_private_is_sent_to_a_search(active, monkeypatch):  # noqa: F811
    d, sent = active, []

    async def search(query):
        sent.append(query)
        return []

    monkeypatch.setattr(d.app.rss, "event_search", search)
    for n, point in enumerate(
        [
            {"what": "公司动态", "question": "账户 AB123456C 持仓的公司是否获批？"},
            {"what": "NVDA merger exposure for my 250 shares"},
            {"what": "公司动态", "discovery": "||NVDA cost basis 131.50 qty 250"},
            {"what": "公司动态", "discovery": "||my account"},
        ]
    ):
        assert d.store.save_monitor(f"tmp:{n}", d.spec_for("NVDA", point, 0), 0, automatic=True)
        await d._search([d.store.monitor(f"tmp:{n}")], False, utcnow())
    assert sent == ["holdings approval", "NVDA news", "NVDA news", "NVDA news"]


async def test_an_automatic_monitor_gets_a_better_query_in_place(active):  # noqa: F811
    d = active
    points = [asking(None, "公司宣布财报重述", "有没有公告？", "卖出", "继续", id=f"e{n}") for n in (1, 2)]
    _, _, rows = await a_followed_plan(d, *points)
    d.store.execute(
        "UPDATE event_monitors SET spec=json_remove(json_set(spec,'$.recipe.query','NVDA 财报重述'),"
        "'$.feed_query'), changed_at='2026-12-01T00:00:00Z'"
    )
    d.store.execute("UPDATE event_monitors SET automatic=0 WHERE id=?", (rows[1]["id"],))
    before = [d.store.monitor(row["id"]) for row in rows]
    d.change()
    d.register()
    first, second = (d.store.monitor(row["id"]) for row in rows)
    assert first["spec"]["recipe"]["query"].endswith(" restatement")
    assert first["spec"]["feed_query"] == "NVDA 公司宣布财报重述"
    assert {k: v for k, v in first.items() if k != "spec"} == {
        k: v for k, v in before[0].items() if k != "spec"
    }
    assert second == before[1]
    # A second look changes nothing, and a stale row cannot undo what the reader has saved since.
    d.store.execute("CREATE TABLE touched (id TEXT)")
    d.store.execute(
        "CREATE TRIGGER touch AFTER UPDATE ON event_monitors BEGIN INSERT INTO touched VALUES (new.id); END"
    )
    d.change()
    d.register()
    assert not d.store.query("SELECT id FROM touched")
    recipe = policy.Recipe(methods=["news", "search"], query="Nvidia chip sales")
    asked = {"symbol": "NVDA", "advisory_id": first["advisory_id"], "event_id": first["event_id"]}
    d.save(policy.MonitorRequest(**asked, revision=first["revision"], recipe=recipe))
    d.store.reword_monitor(first, "other words", "other words")
    saved = d.store.monitor(first["id"])["spec"]
    assert saved["recipe"]["query"] == "Nvidia chip sales" and "feed_query" not in saved


async def test_an_automatic_monitor_of_a_price_alone_ends(active, monkeypatch):  # noqa: F811
    d = active
    question = REACHED["question"].replace("QQQ", "NVDA")
    point = asking(None, "第一档买入区间到达", question, "买入", "继续", id="e1")
    with monkeypatch.context() as before:
        before.setattr(event_search, "price_alone", lambda *_: False)
        _, _, (row,) = await a_followed_plan(d, point)
    d.change()
    d.register()
    assert d.store.monitor(row["id"])["status"] == "ended"
