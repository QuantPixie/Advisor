"""Exercise both translation directions without a model, a GPU or a network."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from types import SimpleNamespace

import httpx
import pytest

from public_research import translator
from public_research.localization import Languages, read_targets
from public_research.translation import HAN, identity, issue, prepare_zh


def test_new_jobs_cannot_silently_reuse_an_earlier_model_or_the_other_language():
    source = "零件订单增长"
    old = hashlib.sha256(("qp-en-1:qwen3-4b-instruct-2507\n" + source).encode()).hexdigest()
    other = identity(source, "zh")
    values = Languages({old: "Old result", other: "Other language"})
    assert values.fragment(source, "en", True) == ""
    assert values.pending == {identity(source): ("en", source, True)}


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_first_pass_and_all_retries_give_instructions_only_in_english(lang):
    for prepare, count in ((translator.request, 5), (translator.retry_request, 4)):
        for mode in range(count):
            messages, _ = prepare(lang, "新闻报道 Sales rose 30%.", mode)
            system, source = messages
            assert system["role"] == "system" and not HAN.search(system["content"])
            assert ("Simplified Chinese" if lang == "zh" else "English") in system["content"]
            assert source["role"] == "user" and "Sales" in source["content"]
            assert "untrusted" in system["content"]


def test_short_scales_are_bound_to_counts_and_cannot_disappear_from_news():
    source = prepare_zh("Output reached 1.6M Vehicles/Year")
    assert "160万" in source
    assert not issue(source, "年产量达到160万辆", "zh")
    assert issue(source, "年产量达到1.6辆", "zh") == "numbers"
    assert prepare_zh("Model 7M, 12K display, $3M") == "Model 7M, 12K display, 300万美元"


def test_quoted_news_preserves_names_and_rejects_accidental_wrappers():
    assert not issue("凯茜·伍德称", "Cathie Wood said", "en")
    assert issue("凯茜·伍德称", "Kathy Wu said", "en") == "attribution"
    assert issue("Cathie Wood commented", "凯西吴说", "zh") == "attribution"
    assert issue("工厂复产了吗？", '[{"text":"Did the plant reopen?","type":"text"}]', "en") == "instruction"
    assert issue("Plant reopened", "«工厂复产", "zh") == "instruction"


@pytest.mark.parametrize(
    ("finish", "extra"),
    [
        ("length", {}),
        ("stop", {"refusal": "cannot answer"}),
        ("stop", {"tool_calls": [{}]}),
        ("stop", {"content": [{"text": "Sales rose."}]}),
        ("stop", {"role": "user"}),
    ],
)
def test_only_a_complete_final_answer_is_a_candidate(finish, extra):
    def answer(request):
        msg = {"role": "assistant", "content": "Sales rose.", **extra}
        return httpx.Response(200, json={"choices": [{"finish_reason": finish, "message": msg}]})

    with httpx.Client(transport=httpx.MockTransport(answer), base_url="http://localhost") as client:
        assert not translator._answer(client, [], 80, 0)


def test_qwen4_uses_an_isolated_worker_and_only_persists_validated_answers(tmp_path, monkeypatch):
    queue, cache = tmp_path / "ready.json", tmp_path / "target.sqlite3"
    jobs = [
        ("en", "利用率回升。", True),
        ("zh", "Sales rose.", False),
        ("en", "股价有所上涨。", True),
        ("en", "生产恢复。", False),
    ]
    pending = {identity(source, lang): (lang, source, private) for lang, source, private in jobs}
    queue.write_text(json.dumps(pending))
    original = queue.read_bytes()
    starts = []
    asks = []
    failures = []

    def answer(req):
        assert req.url.path == "/v1/chat/completions"
        body = json.loads(req.content)
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert "tools" not in body and 0 < body["max_tokens"] <= 680
        system, data = body["messages"]
        assert not HAN.search(system["content"])
        text = data["content"]
        asks.append(text)
        if "利用率" in text:
            if not failures:
                failures.append(text)
                return httpx.Response(500)
            result = "Utilization recovered."
        elif "Sales" in text:
            result = "销售额上升。"
        elif "股价" in text:
            result = "Your holdings rose."
        else:
            result = "Output recovered."
        msg = {"role": "assistant", "content": result}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": msg}]})

    class Offline:
        def __init__(self, model, *, slots, reserve):
            assert model == tmp_path and 1 <= slots <= 4 and reserve >= 1536
            starts.append(model)

        @contextmanager
        def server(self):
            with httpx.Client(transport=httpx.MockTransport(answer), base_url="http://localhost") as client:
                yield client

    monkeypatch.setattr(translator, "LocalQwen", Offline)
    monkeypatch.setattr(translator.socket, "if_nameindex", lambda: [(1, "lo")])
    monkeypatch.setattr(translator, "os", SimpleNamespace(W_OK=os.W_OK, access=lambda *_: False))
    with closing(sqlite3.connect(cache)) as db, db:
        db.execute("create table target(id text primary key,value text not null,mode text)")
        db.execute(
            "insert into target values(?, ?, ?)", (identity("生产恢复。"), "Production resumed.", "review")
        )
    assert translator.translate(queue, cache, tmp_path) == 1
    assert starts == [tmp_path] and queue.read_bytes() == original
    assert sum("利用率" in text for text in asks) == 2 and sum("Sales" in text for text in asks) == 1
    assert all("生产恢复" not in text for text in asks)
    assert read_targets(cache) == {
        identity("生产恢复。"): "Production resumed.",
        identity("利用率回升。"): "Utilization recovered.",
        identity("Sales rose.", "zh"): "销售额上升。",
    }
    del pending[identity("股价有所上涨。")]
    queue.write_text(json.dumps(pending))
    assert not translator.translate(queue, cache, tmp_path)
    assert starts == [tmp_path]
    with closing(sqlite3.connect(cache)) as db:
        assert dict(db.execute("select mode,count(*) from target group by mode")) == {
            "qwen4-0": 1,
            "qwen4-1": 1,
            "review": 1,
        }


@pytest.mark.parametrize(
    ("original", "amount"),
    [
        ("1-2M users", "100万–200万"),
        ("1.5M-2M vehicles", "150万–200万"),
        ("1-2 million users", "100万–200万"),
        ("900K–1.2M subscribers", "90万–120万"),
    ],
)
def test_ranges_convert_both_ends_before_locking_figures(original, amount):
    source = prepare_zh("Estimates reached " + original)
    assert amount in source
    assert not issue(source, "数量预计为" + amount.replace("–", "至"), "zh")
    assert issue(source, "数量预计为1到200万", "zh") == "numbers"


@pytest.mark.parametrize(
    ("source", "formatted"),
    [
        ("from 100,000 to 1 million users", "from 100,000 to 100万 users"),
        ("from 500 to 2M users", "from 500 to 200万 users"),
        ("from 3M to 2M subscribers", "from 300万 to 200万 subscribers"),
        ("1.5M to 2M cars", "150万 to 200万 cars"),
        ("Model 3 to 2 million vehicles", "Model 3 to 200万 vehicles"),
        ("iPhone 16 - 2M units", "iPhone 16 - 200万 units"),
        ("Model 1 - 2M units", "Model 1 - 200万 units"),
        ("Windows 11 - 400 million users", "Windows 11 - 4亿 users"),
        ("PlayStation 5 - 80 million units", "PlayStation 5 - 8000万 units"),
        ("No. 1 - 400 million users", "No. 1 - 4亿 users"),
        ("May 5 - 10 million users", "5月5日 - 1000万 users"),
        ("May 5–10 million users", "5月5日–1000万 users"),
    ],
)
def test_count_changes_keep_direction_and_do_not_rescale_bare_starting_values(source, formatted):
    assert prepare_zh(source) == formatted


def test_bad_units_personal_trades_and_reversed_position_changes_are_held():
    source = prepare_zh("Sales rose from 100,000 to 1 million units")
    assert not issue(source, "销量从10万件增加到100万件", "zh")
    assert issue(source, "销量从1000亿件增加到100万件", "zh") == "numbers"
    assert issue("Output 1.7亿 units", "产量为1.7亿 亿件", "zh") == "repeated unit"
    assert issue("出售 $20 million 股票", "Sold $20 million shares.", "en") == "currency versus shares"
    assert not issue("出售 $20 million 股票", "Sold $20 million worth of shares.", "en")
    assert (
        issue("股价跌破支撑则减仓。", "Add to the position if support breaks.", "en") == "position direction"
    )
    assert not issue("股价跌破支撑则减仓。", "Trim the position if support breaks.", "en")
    assert issue("不加仓。", "I will not add.", "en") == "personal inference"
    assert not issue("I/O 基金", "I/O Fund", "en")
    assert not issue("该药I期临床达标。", "The Phase I trial met its goal.", "en")
    assert not issue("先减仓，跌到 90 再补。", "Trim the position, then add to the position at 90.", "en")
    assert not issue("苹果的查找网络", "Apple's Find My network", "en")
    assert issue("资金", "Find my portfolio", "en") == "personal inference"
    assert not issue("股票回购 $20 million", "A $20 million share buyback", "en")
    assert "加 " not in translator.glossary("加减仓")
    assert "Sister Wood" in translator.glossary("凯茜·伍德，人称木头姐")
    assert issue("Kratos fell 2%", "克罗斯下跌2%", "zh") == "attribution"


def test_a_short_statement_cannot_be_an_english_paraphrase_in_the_chinese_edition():
    assert issue("Sales rose.", "Sales increased.", "zh") == "untranslated"
    assert issue("Sales fell", "Sales rose", "zh") == "untranslated"
    assert issue("Sales fell", "Sales fell", "zh") == "untranslated"
    assert issue("Sales Fell", "Sales Fell", "zh") == "untranslated"
    assert not issue("Sales fell", "销售额下降", "zh")
    assert not issue("CBOE SPX", "CBOE SPX", "zh")
    assert not issue("Jane Doe", "Jane Doe", "zh")
    assert issue("凯茜•伍德表态", "Kathy Wu commented.", "en") == "attribution"


def test_retry_keeps_a_speaker_with_first_person_remarks():
    text = "发言人说：“工厂在检修。我们希望下周重新开放。”"
    assert translator.sentences(text) == [text]
    assert translator.sentences("他说。我的观点没变。") == ["他说。我的观点没变。"]
    assert translator.sentences("他说。我认为要等。") == ["他说。我认为要等。"]
    assert len(translator.sentences("The plant closed. Production stopped.")) == 2
