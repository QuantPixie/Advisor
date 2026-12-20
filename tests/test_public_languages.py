"""Synthetic display material only. These checks run without a GPU or a provider."""

import json
import os
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from public_research import build, translator
from public_research.bundle import expected
from public_research.localization import Languages, catalogue, contract_title, read_targets
from public_research.presentation import read, write
from public_research.translation import (
    HIDDEN,
    MASK,
    chunks,
    identity,
    issue,
    prepare,
    prepare_zh,
    quantities,
)
from public_research.translator import protect, rejection, response, restore


def test_amounts_dates_and_sources_in_both_directions():
    original = "2025年2月3日预计营收6,500万美元至1.2亿美元，同比+7.5%[n9]。"
    english = prepare(original)
    assert "February 3, 2025" in english and "$65 million" in english and "$120 million" in english
    assert not issue(
        english, "Revenue of $65 million to $120 million on February 3, 2025, +7.5% YoY[n9].", "en"
    )
    assert quantities(prepare("估计3–4亿元")) == quantities("300 million to 400 million")
    assert quantities("20,000 million") == quantities("20 billion")
    assert quantities("20%") != quantities("20")
    assert quantities("20 million") != quantities("20 billion")
    assert (
        prepare_zh("Revenue was $4.51 billion on Feb. 3, 2025.") == "Revenue was 45.1亿美元 on 2025年2月3日."
    )
    assert not issue(prepare_zh("Sales reached $3 million."), "销售额达到300万美元。", "zh")
    assert identity("NVDA", "zh") != identity("NVDA", "en")
    assert prepare(MASK) == HIDDEN


def test_currency_suffixes_are_scaled_and_ticker_markers_are_not_dollars():
    assert prepare_zh("$2.2M, up from $1.1M") == "220万美元, up from 110万美元"
    assert prepare_zh("US$200m and HK$1.5 billion") == "2亿美元 and 15亿港元"
    assert prepare_zh("Model 7M costs $3K") == "Model 7M costs 3000美元"
    assert prepare_zh("$4.2T") == "4.2万亿美元"
    assert not issue("$示例(ABC.US)$ 将开工", "Example (ABC.US) starts production", "en")
    assert issue("$示例(ABC.US)$ 投资$300", "Example (ABC.US) invests 300", "en") == "currency"


def test_zh_months_do_not_turn_titles_verbs_or_links_into_calendar_dates():
    assert prepare_zh("Earnings May Rise in May") == "Earnings may Rise in 5月"
    assert prepare_zh("Stocks March Higher in March 2027") == "Stocks march Higher in 2027年3月"
    assert prepare_zh("May 4, 2026 and June 7") == "2026年5月4日 and 6月7日"
    assert prepare_zh("https://example.org/May/January") == "https://example.org/May/January"
    languages = Languages({})
    assert languages.local("March 7, 2027.", "zh", False, "content") == "2027年3月7日。"
    assert languages.local("May 2028", "zh", False, "title") == "2028年5月"
    assert languages.local("May 2028", "zh", False, "publisher") == "May 2028"
    assert not languages.pending
    quarter = prepare_zh("Revenue in the December quarter rose 12%.")
    assert not issue(quarter, "截至12月的季度，营收增长12%。", "zh")
    assert issue(quarter, "本季度，营收增长12%。", "zh") == "date"
    assert issue(quarter, "营收增长12%，涉及12家公司。", "zh") == "date"


def test_named_dollar_markets_have_distinct_units():
    assert not issue("Sales reached 9 Australian dollars", "销售额达到9澳元", "zh")
    assert issue("Sales reached 9 Australian dollars", "销售额达到9美元", "zh") == "currency"
    assert not issue("目标价为9新台币", "The target is 9 NT dollars", "en")
    assert issue("目标价为9新台币", "The target is 9 US dollars", "en") == "currency"
    assert issue("HK$9 and US$20", "金额为9美元和20美元", "zh") == "currency"
    assert not issue("The price is HK$9", "价格为9港元", "zh")


def test_written_shares_preserve_the_exact_magnitude():
    assert not issue("示例价格触及后卖三成。", "Sell 30% if the price reaches this level.", "en")
    assert not issue("下跌两到三成", "A drop of 20–30%", "en")
    assert issue("上涨四成", "Up 4%", "en") == "numbers"
    assert not issue("成交量为1万股", "Volume of 10,000 shares", "en")
    assert issue("减少三成", "Down 30", "en") == "numbers"


def test_fiscal_quarters_and_comparison_periods_preserve_meaning():
    assert not issue("四季度利润", "Q4 earnings", "en")
    assert issue("第四财季收入", "Third-quarter revenue", "en") == "numbers"
    assert not issue("Q3 revenue grew", "第三季度营收增长", "zh")
    assert not issue("Reported in Nov.", "报道发表于11月。", "zh")
    assert issue("Reported in Nov.", "报道发表于12月。", "zh") == "numbers"
    assert issue("Report due on 11月2日", "报告将于2月11日发布。", "zh") == "date"
    assert not issue("Q1 results", "First-quarter results", "en")
    up = prepare_zh("Revenue reached $7 million, up from $5 million.")
    assert not issue(up, "营收达到700万美元，高于上期的500万美元。", "zh")
    assert not issue(up, "营收从500万美元上升至700万美元。", "zh")
    assert issue(up, "营收为700万美元，环比上升至500万美元。", "zh") == "comparison"
    down = prepare_zh("Income was $5 million, down from $7 million.")
    assert issue(down, "收入为500万美元，高于此前的700万美元。", "zh") == "comparison"
    assert issue("Revenue was 5亿美元", "营收为5亿欧元", "zh") == "currency"


@pytest.mark.parametrize(
    ("phrase", "bad", "reason"),
    [
        ("季度业绩公布了吗？", "Yes, earnings are out.", "question"),
        ("分别涨跌+7%和-2%", "Changes of -7% and +2%", "sign"),
        ("股价为$15", "The price was $150", "numbers"),
        ("涨幅为15%", "The increase was 15", "numbers"),
        ("下跌-1.5%", "Down 1.5%", "sign"),
        ("市值为$15", "Market cap of 15", "currency"),
        ("新闻[r1][n2]", "Article[n2][r1]", "references"),
        ("新闻[d:market]", "Story[d:account]", "references"),
        ("看跌保护", "Buy stocks", "put"),
        ("未持有者可观望", "Holders can wait", "holder"),
        ("仍不加仓", "Add to the position", "negation"),
        ("特斯拉获批", "Apple won approval", "company"),
        ("December 1 日", "January 1", "date"),
        ("股价观察", "股价 analysis", "untranslated"),
        ("回顾行情", "Your holdings rose", "personal inference"),
        ("复核", "Translation: review", "instruction"),
        ("调研", "<text>Check</text>", "instruction"),
        ("参考", "See https://example.com", "links"),
    ],
)
def test_bad_translation_held_for_review(phrase, bad, reason):
    assert issue(phrase, bad, "en") == reason


def test_option_headlines_keep_the_code_and_strike_without_inference():
    code = "ABC270319P00012500"
    text = f"ABC Mar 2027 12.500 put ({code}) Interactive Stock Chart - Yahoo Finance"
    assert contract_title(text) == f"ABC 2027年3月 12.500 看跌期权（{code}）交互式行情图 - Yahoo 财经"
    assert contract_title(text.replace("Mar", "XXX")) is None
    assert contract_title("Additional text " + text) is None
    assert prepare("12億美元") == prepare("12亿美元")
    assert not Languages({}).adapt({"title": text}, "zh")["title"].startswith("Interactive")


def test_tags_cannot_be_lost_repeated_or_passed_through():
    phrase = "复核$13.45[n13][d:market]。" + HIDDEN
    for mode in (1, 2):
        tagged, tags = protect(phrase, mode)
        assert len(tags) == 4
        assert restore(tagged, tags) == phrase
        assert not restore(tagged + next(iter(tags)), tags)
        assert not restore("Missing text", tags)
        result = response("en", phrase, tagged.replace("复核", "Review ").replace("。", "."), tags)
        assert not issue(phrase, result, "en")
    long = ("行业利润率同比增长，估计为+4.3%[r32]。" * 100) + "End."
    split = list(chunks(long))
    assert "".join(split) == long
    assert sum(part.count("[r32]") for part in split) == 100


def test_long_articles_do_not_split_abbreviations_dates_or_units():
    for term in ("Nov. 23, 2024", "September 1, 2025", "$4.85 billion", "2025 年 8 月 18 日", "[d:market]"):
        text = "Earlier reports mentioned " + term + " for this example. Additional context follows."
        for limit in range(25, 49):
            segments = list(chunks(text, limit))
            assert "".join(segments) == text
            assert any(term in part for part in segments)


def test_ui_values_remain_in_the_product_protocol():
    source = {
        "scenarios": [{"name": "悲观", "price": 90}, {"name": "乐观", "price": 110}],
        "change": "首版计划",
        "change_from_previous": "首次分析",
        "meta": {"languages": {"zh": "中文", "en": "English"}},
        "url": "https://example.com",
        "symbol": "NVDA",
        "id": 1,
    }
    engine = Languages({})
    assert engine.adapt(source, "en") == source
    assert engine.adapt({"title": MASK}, "en") == {"title": HIDDEN}
    assert not engine.pending
    with pytest.raises(ValueError, match="unrecognized display field"):
        engine.adapt({"new_private_field": "测试"}, "en")
    with pytest.raises(ValueError, match="unexpected language"):
        identity("label", "fr")


def make_source(source):
    index = {
        "symbols": ["NVDA"],
        "asof": 10,
        "reports": {"NVDA": 1},
        "batches": ["news-0"],
        "buckets": [1],
        "sources": [],
    }
    for name in expected(index):
        item = {}
        if name == "index":
            item = index
        elif name == "news-0":
            item = [{"title": "Unexpected rise in output", "id": 1, "url": "https://example.com/1"}]
        elif name == "stories-1":
            item = [{"content": "工厂恢复运行。", "id": 1, "bucket": 0}]
        elif name.endswith("-report-1"):
            item = {
                "id": 1,
                "symbol": "NVDA",
                "price": 11.25,
                "analysis": {"summary": "开工率回升[n1]。", "change": "首版计划"},
            }
        write(source, name, item)
    return index


def test_missing_or_rejected_entry_never_promotes_a_partial_generation(tmp_path, monkeypatch):
    archive, cache, jobs, output = [tmp_path / p for p in ("archive", "cache", "jobs", "release")]
    for folder in (archive, cache, jobs, output):
        folder.mkdir(mode=0o700)
    source_index = make_source(archive)
    write(output, "current", {"asof": 1})
    path = cache / "translations.sqlite3"
    task = jobs / "queue.json"
    with pytest.raises(ValueError, match="read-only"):
        build.localize(archive, path, task, output)
    monkeypatch.setattr(
        build,
        "os",
        SimpleNamespace(
            W_OK=os.W_OK, access=lambda *_: False, getuid=build.os.getuid, replace=build.os.replace
        ),
    )
    assert build.localize(archive, path, task, output)["missing"] == 3
    assert read(output, "current") == {"asof": 1}
    requested = json.loads(task.read_bytes())
    report = identity("开工率回升[n1]。")
    assert requested[report] == ["en", "开工率回升[n1]。", True]
    assert all(key == identity(text, lang) for key, (lang, text, _) in requested.items())
    targets = {
        report: "Higher utilization[n2].",
        identity("工厂恢复运行。"): "The plant reopened.",
        identity("Unexpected rise in output", "zh"): "产量意外增加",
    }
    with closing(sqlite3.connect(path)) as db:
        db.execute("create table target(id text primary key,value text not null, mode text)")
        with db:
            db.executemany("insert into target(id,value) values (?,?)", targets.items())
        assert build.localize(archive, path, task, output)["missing"] == 1
        assert list(json.loads(task.read_bytes())) == [report]
        assert read(output, "current") == {"asof": 1}
        with db:
            db.execute("update target set value=? where id=?", ("Higher utilization[n1].", report))
    assert not build.localize(archive, path, task, output)["missing"]
    assert read(archive, "index") == source_index
    assert not json.loads(task.read_bytes())
    current = read(output, "current")

    def document(name):
        return read(output / "library", current["files"][name])

    assert set(current["files"]) == expected(document("index"))
    assert document("index")["languages"] == ["en", "zh"]
    assert document("en-report-1")["analysis"]["summary"] == "Higher utilization[n1]."
    assert document("zh-report-1") == read(archive, "zh-report-1")
    assert document("en-report-1")["price"] == document("zh-report-1")["price"]
    assert document("news-0") == document("en-news-0")
    assert document("zh-news-0")[0]["title"] == "产量意外增加"
    assert document("en-stories-1")[0]["content"] == "The plant reopened."
    assert document("stories-1") == read(archive, "stories-1")
    with pytest.raises(ValueError, match="both translated"):
        expected({**source_index, "languages": ["en"]})
    with pytest.raises(ValueError, match="empty staging"):
        catalogue(archive, archive, Languages(read_targets(path)))


def test_the_offline_worker_rejects_bad_inputs_without_loading_any_model(tmp_path, monkeypatch):
    queue = tmp_path / "input.json"
    cache = tmp_path / "output.sqlite3"
    monkeypatch.setattr(translator.socket, "if_nameindex", lambda: [(1, "lo"), (2, "outside")])
    with pytest.raises(ValueError, match="offline"):
        translator.translate(queue, cache, tmp_path)
    monkeypatch.setattr(translator.socket, "if_nameindex", lambda: [(1, "lo")])
    monkeypatch.setattr(translator, "os", SimpleNamespace(W_OK=os.W_OK, access=lambda *_: False))
    queue.write_text(json.dumps({"invented": ["en", "新闻", False]}))
    with pytest.raises(ValueError, match="bad translation job"):
        translator.translate(queue, cache, tmp_path)
    queue.write_text("{}")
    assert not translator.translate(queue, cache, tmp_path)
    assert not cache.exists()
    assert rejection("账户有异常", "We bought the shares", "en", True)


@pytest.mark.parametrize(
    ("source", "target", "lang", "reason"),
    [
        ("未持有者可继续观望", "Non-holders can continue to hold their positions", "en", "holder"),
        ("未持有者可继续观望，不开仓", "Holders can wait. Do not open positions.", "en", "holder"),
        ("《财富》报道", "Forbes reports", "en", "attribution"),
        ("据美联社报道", "According to Reuters", "en", "attribution"),
        ("花旗上调评级", "Goldman raised its rating", "en", "attribution"),
        ("Citi raised estimates", "高盛上调预期", "zh", "attribution"),
        ("商务部长卢特尼克", "Treasury Secretary Lutnick", "en", "attribution"),
        ("富国银行上调目标价", "A bank raised the target", "en", "attribution"),
        ("Bessent comments", "卢特尼克评论", "zh", "attribution"),
        ("黄仁勋出席", "Huang Renxun attended", "en", "attribution"),
        ("布克要求作答的期限", "The deadline for Booker’s response", "en", "respondent"),
        ("书面答复期限", "Written response due by [date]", "en", "instruction"),
        ("行业消息", "<title>Industry news</title>", "en", "instruction"),
        ("看涨期权集中", "Concentration in bullish put options", "en", "option type"),
        ("看跌价差", "Call spread", "en", "option type"),
        ("卖出两成", "Sell two shares", "en", "numbers"),
        ("保留底仓", "Retain the bottom position", "en", "core position"),
        ("摩根士丹利上调评级", "JPMorgan upgraded the stock", "en", "attribution"),
        ("JP Morgan raised the target.", "摩根士丹利上调目标价。", "zh", "attribution"),
        ("Micron plans to expand", "微芯计划扩产", "zh", "attribution"),
        ("秘密协议", "secret contract", "en", "reserved display text"),
        ("注意隔夜跳空。", "Watch for a gap up overnight.", "en", "gap direction"),
        ("股价跳空下跌", "The stock gaps up.", "en", "gap direction"),
        ("股价跳空高开", "The stock opens lower.", "en", "gap direction"),
        ("隔夜跳空", "Overnight volatility", "en", "price gap"),
        ("换股比例", "Stock split ratio", "en", "exchange ratio"),
        ("用了73天才回本", "It took 73 geniuses to recover.", "en", "duration"),
        ("需要整手", "Requires whole shares", "en", "round lot"),
    ],
)
def test_translation_preserves_user_groups_attribution_and_contract_type(source, target, lang, reason):
    assert issue(source, target, lang) == reason


def test_news_wording_and_options_terms_do_not_change_conditions_or_figures():
    assert not issue("未持有者可继续观望", "Non-holders can hold off.", "en")
    assert not issue("卖出两成，保留底仓", "Sell 20% and retain a core position", "en")
    assert not issue("美联社援引摩根大通", "Associated Press cites JPMorgan", "en")
    assert not issue("看涨持仓集中", "Call open interest is concentrated", "en")
    assert not issue("跳空风险", "Gap risk", "en")
    assert not issue("波动集中在开盘跳空上", "Volatility is concentrated in the opening gap.", "en")
    assert not issue("股价跳空高开", "The stock gaps up.", "en")
    assert not issue("股价跳空跌破止损位", "The price gaps below the stop.", "en")
    assert not issue("换股比例", "Share exchange ratio", "en")
    assert not issue("用了73天才反弹", "It took 73 days to rebound.", "en")
    assert not issue("需要整手", "Requires a round lot", "en")
    assert not issue("Micron and Microsoft rise", "美光与微软上涨", "zh")
    assert translator.cleanup("en", "商业秘密失窃", "Trade secret theft") == "Theft of trade secrets"
    assert issue("测试", translator.cleanup("en", "测试", "Secret: example"), "en")
    assert translator.cleanup("en", "底仓", "bottom position") == "core position"
    sent, _ = translator.request("en", "《财富》报道摩根大通", 0)
    assert "Fortune" in sent[-1]["content"] and "JPMorgan" in sent[-1]["content"]
    sent, _ = translator.request("zh", "JPMorgan and Morgan Stanley", 0)
    assert "摩根大通" in sent[-1]["content"] and "摩根士丹利" in sent[-1]["content"]


def test_pending_review_only_extends_the_same_complete_intact_bilingual_edition(tmp_path, monkeypatch):
    from public_research import bundle

    stage = tmp_path / "stage"
    stage.mkdir()
    index = make_source(stage)
    assert not bundle.mark_review(tmp_path)
    bundle.seal(stage, tmp_path)
    assert not bundle.mark_review(tmp_path)
    write(stage, "index", {**index, "languages": ["en", "zh"]})
    for k in ("en-", "zh-"):
        for name in ("news-0", "stories-1"):
            write(stage, k + name, read(stage, name))
    catalog = bundle.seal(stage, tmp_path)
    monkeypatch.setattr(bundle.time, "time", lambda: 1500)
    write(tmp_path, "pulse", {"asof": 1490, "ticks": {"NVDA": {}, "SPY": {}}})
    assert bundle.resolve(tmp_path, "en-report-1", 1500) is None
    assert bundle.mark_review(tmp_path)
    assert read(tmp_path, "current") == catalog
    assert read(tmp_path, "review") == {"at": 1500, "index": catalog["files"]["index"]}
    assert bundle.pending_review(tmp_path, catalog, 1500) == 1500
    assert bundle.pending_review(tmp_path, catalog, 2401) is None
    assert bundle.resolve(tmp_path, "zh-report-1", 1515).stem == catalog["files"]["zh-report-1"]
    assert not bundle.resolve(tmp_path, "en-report-1", 2401)
    write(tmp_path, "pulse", {"asof": 1, "ticks": {}})
    assert not bundle.mark_review(tmp_path)
    assert not bundle.resolve(tmp_path, "zh-report-1", 1515)
    new = {**read(stage, "index"), "asof": 1501}
    write(stage, "index", new)
    next_catalog = bundle.seal(stage, tmp_path)
    assert not (tmp_path / "review.json").exists()
    write(tmp_path, "review", {"at": 1580, "index": catalog["files"]["index"]})
    assert bundle.pending_review(tmp_path, next_catalog, 1580) is None
    (tmp_path / "library" / (next_catalog["files"]["en-report-1"] + ".json")).write_text("{}")
    with pytest.raises(ValueError, match="broken prior"):
        bundle.mark_review(tmp_path)


def test_short_retries_keep_references_and_reject_personal_inferences():
    first = "工厂开工。"
    second = "出口上升[n8]。"
    third = "情况有变。"
    good = identity(first + second)
    bad = identity(third)
    pending = {good: ("en", first + second, True), bad: ("en", third, True)}

    class Isolated:
        def chat(self, messages, params, use_tqdm):
            assert len(messages) == len(params) and not use_tqdm
            results = []
            for prompt in messages:
                user = prompt[-1]["content"]
                if first in user:
                    answer = "The plant opened."
                elif "出口上升" in user:
                    answer = "Exports rose[n8]."
                else:
                    answer = "Your holdings rose."
                output = SimpleNamespace(text=answer, finish_reason="stop")
                results.append(SimpleNamespace(outputs=[output]))
            return results

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("create table target(id text primary key, value text not null, mode text)")
        translator.retry_sentences(pending, Isolated(), lambda **kw: kw, db)
        assert db.execute("select id,value from target").fetchall() == [
            (good, "The plant opened. Exports rose[n8].")
        ]
    assert set(pending) == {bad}


def test_publisher_annotates_the_existing_index_without_resubmitting_old_content(tmp_path):
    import time

    from public_research.delivery import Publisher

    class Capture(Publisher):
        def __init__(self):
            super().__init__(None, None)
            self.sent = []

        def send(self, op, **params):
            self.sent.append((op, params))

    now = int(time.time())
    key = "a" * 64
    write(tmp_path, "current", {"files": {"index": key}, "asof": now - 1200})
    sender = Capture()
    write(tmp_path, "review", {"at": now, "index": key})
    assert sender.library(tmp_path) == sender.library(tmp_path) == 0
    assert sender.sent == [("review", {"revision": now - 1200, "checked": now, "index": key})]
    write(tmp_path, "review", {"at": now, "index": "b" * 64})
    with pytest.raises(ValueError, match="stale"):
        sender.library(tmp_path)


def test_inclusive_price_tests_and_forgone_upside_are_preserved():
    assert issue("收盘不高于51美元才复核", "Review only on a close below $51.", "en") == "inclusive condition"
    assert issue("不高于行权价时退出", "Exit if the price exceeds the strike.", "en") == "inclusive condition"
    assert issue("不低于行权价", "Below the strike", "en") == "inclusive condition"
    assert issue("不低于A且不低于B", "At least A but below B", "en") == "inclusive condition"
    assert not issue("收盘不高于51美元才复核", "Review only on a close at or below $51.", "en")
    assert not issue("不低于行权价", "At or above the strike", "en")
    assert issue("少赚5美元", "Lose $5.", "en") == "foregone gain"
    assert not issue("少赚5美元", "Earn $5 less.", "en")
    assert translator.glossary("股价不高于行权价") == "股价 at or below 行权价"


def test_option_conditions_must_not_read_as_execution_history():
    source = "若股价在行权价以上，看跌期权将失效"
    assert issue(source, "Above the strike, the put expired.", "en") == "expiry condition"
    assert not issue(source, "If the stock is above the strike, the put will expire worthless.", "en")
    assert issue("高于行权价时减半", "Halve the strike price", "en") == "strike versus size"
    assert not issue("高于行权价时减半", "Sell half above the strike price.", "en")
