"""Regressions for the full, read-only web view. Only fictional inputs here."""

from __future__ import annotations

import base64
import gzip
import json
import sqlite3
import threading
import time
from contextlib import contextmanager, nullcontext

import httpx
import pytest
from browser.display_demo import generate
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from test_service import engine as engine

from public_research import reviewer
from public_research.bundle import expected, resolve, seal
from public_research.delivery import URL, Publisher, TemporaryFailure, deliver_forever
from public_research.presentation import read, strip_budget, write
from public_research.preview import create
from public_research.privacy import MASK, Redactor, checked, clean_link, collect, sensitive_values
from public_research.reports import analysis, context, library, reports
from public_research.reviewer import RUNTIME, WEIGHTS, LocalReview


def edit(value, *, score=0, numbers=frozenset()):
    texts = set()
    collect(value, texts)
    redactor = Redactor(dict.fromkeys(texts, score))
    redactor.numbers = numbers
    return redactor.project(value)


@pytest.mark.parametrize(
    "personal",
    [
        "我持有九十六股",
        "现有 5,420 股",
        "原来的持仓成本是 43.12",
        "你又在用保证金",
        "My average entry is $73.92",
        "已卖出 99 股",
        "用户上次提到自己的账户",
        "You bought 109 shares",
        "本账户没有持仓",
        "预授权的限价单已成交",
        "持\u200b仓均价 177.58",
        "真实持仓[d:position]",
        "来自上次讨论[d:account]",
        "bearer: example",
        "杠杆集中与账面净值低估",
        "止盈单可以继续挂着",
        "账面可用保证金不足",
        "单票占组合的23%",
        "当前风险未超过实际设置的13%预算",
        "加仓会再次突破预算",
        "最坏亏损仍在13%的预算以内",
        "看跌期权已经保住了37以下的风险",
        "卖掉老仓",
        "XYZ230120C00027000",
        "尚有未成交委托",
        "高集中度+融资杠杆",
        "Margin loan of $9,200",
        "已成交的仓位继续持有",
    ],
)
def test_known_private_clauses_removed_even_on_a_negative_model_vote(personal):
    value = "毛利率上升，" + personal + "，阻力位在 291.25 美元。"
    result = edit(value)
    assert "毛利率上升" in result and "291.25" in result and personal not in result
    assert "position]" not in result and "account]" not in result


def test_review_context_protects_split_cost_and_leverage_without_losing_the_next_thesis():
    note = edit({"opinion": "净值受损，恐损失 23890 美元。出口受限使交付延后。"})
    assert "23890" not in note["opinion"] and "出口受限使交付延后" in note["opinion"]
    line = edit("买入均价，约 68.71 美元。下次财报留意毛利率。")
    assert "68.71" not in line and "毛利率" in line
    decision = edit({"if_yes": "已成交的仓位继续持有，挂单保持不变。"}, score=1)
    assert "若订单成交，可继续持有" in decision["if_yes"]
    assert "若有挂单，可维持原安排" in decision["if_yes"]


@pytest.mark.parametrize(
    "text",
    [
        "先偿还约8,232美元的融资欠款",
        "先收回8232美元的融资仓位",
        "交股后减仓降杠杆约8232美元",
        "交股收回的钱先还掉约8232的融资",
        "还掉融资，约 8232 美元",
        "账户用着杠杆，债务还剩 8232",
        "行权收回8232美元",
        "资金回收约8232美元",
        "原有的看跌保护是8232美元",
        "约值8232的期权市值",
        "卖出后先把约8232的融资还掉",
        "Repay $8,232 on the margin loan",
    ],
)
def test_proceeds_and_debt_cannot_leak_through_an_options_comparison(text):
    result = edit({"why": text + "。公司出口收入继续增长。"})["why"]
    assert "8232" not in result.replace(",", "") and "公司出口收入继续增长" in result
    with pytest.raises(ValueError, match="exposure"):
        checked("交股收回的钱先还掉约8232的融资")


def test_public_contracts_and_issuer_financing_survive_without_implying_a_holding():
    result = edit("保留6月30日到期的333美元看跌保护。公司确认融资责任可承受。")
    assert "333" not in result and "6月" not in result
    assert "若有看跌保护，可保留" in result and "公司确认融资责任可承受" in result
    assert edit("云服务商的年度预算转向芯片采购") == "云服务商的年度预算转向芯片采购"
    assert edit("公司融资计划涉及3亿美元") == "公司融资计划涉及3亿美元"
    assert edit("若需要保护，可买入下月到期的看跌期权。").endswith("看跌期权。")


def test_facts_and_conditions_survive_without_quantities_or_new_recommendations():
    row = edit({"then": "开盘卖出381股，卖出剩余持仓的30%（105股）"}, score=1)
    assert "30%" in row["then"] and "开盘卖出" in row["then"]
    assert "381" not in row["then"] and "105" not in row["then"]
    assert edit("近90天有11份内部人拟减持申报", score=0.99) == "近90天有11份内部人拟减持申报"
    assert edit("继续持有231股") == "持有者可继续持有"
    assert edit("净利润比上年增长12%") == "净利润比上年增长12%"
    assert (
        edit({"alternative": "不加仓，只拿着现有仓位"}, score=1)["alternative"]
        == "不加仓，若持有，仅继续持有"
    )
    assert edit("私人片段", score=1) == MASK
    assert edit({"contract": "XYZ230120C00027000"})["contract"] == "XYZ230120C00027000"
    assert edit("XYZ230120C00027000") == MASK
    assert edit("隐藏这一句，保留下一句", score=1) == MASK
    with pytest.raises(KeyError):
        Redactor({}).text("必须先经过本地模型")
    money = sensitive_values([{"cost_basis": 23.5389, "market_value": 11111.7}])
    result = edit("交易成本（23.54美元），如果突破 67.8 可以跟踪。", numbers=money)
    assert "23.54" not in result and "67.8" in result


def test_allowlists_fail_closed_on_extra_nested_fields_and_user_notes():
    raw = {
        "position": {"cost_basis": 15},
        "reader_position": {"shares": 492},
        "orders": [{"note": "secret"}],
        "trading": {"api_key": "fake"},
        "advice": [{"advisor": "A", "opinion": "收入增长", "question": "Internal prompt", "secret": True}],
        "sources": {
            "d:position": {"kind": "data", "section": "position", "title": "private"},
            "n1": {"kind": "news", "id": 23987, "title": "results", "extra": "private"},
        },
    }
    result = context(raw)
    assert result.keys() == {"sources", "advice"}
    assert result["advice"] == [{"advisor": "A", "opinion": "收入增长"}]
    assert result["sources"]["n1"]["id"] != 23987 and "private" not in json.dumps(result)
    report = analysis(
        {
            "background_notes": [{"kind": "user", "text": "Never publish this"}],
            "position_cap_pct": 10,
            "plan": {"summary": "测试", "entries": [{"shares": 92, "price": 120.55}]},
        }
    )
    assert report["background_notes"] == [] and report["position_cap_pct"] is None
    assert report["plan"]["entries"] == [{"price": 120.55}]
    with pytest.raises(ValueError):
        analysis({"summary": {"order_id": "must not leave"}})
    with pytest.raises(ValueError):
        strip_budget({"previews": {"x": [{"budget": {"held_value": 6}}]}})
    assert clean_link("https://news.example.org/item?id=234#token") == "https://news.example.org/item"
    for url in (
        "http://127.0.0.1/",
        "https://user@example.org/",
        "https://private.domain.internal/",
        "file:///root",
        "javascript:alert(0)",
    ):
        assert clean_link(url) == ""


def test_reader_cannot_access_account_or_private_metadata(tmp_path):
    db = tmp_path / "original"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            "CREATE TABLE watchlist(symbol TEXT,note TEXT);"
            "CREATE TABLE settings(value TEXT); CREATE TABLE orders(symbol TEXT);"
            "INSERT INTO watchlist VALUES ('NVDA','Never copy this');"
        )
    with library(db) as limited:
        assert limited.execute("SELECT symbol FROM watchlist").fetchone()[0] == "NVDA"
        for sql in (
            "SELECT note FROM watchlist",
            "SELECT value FROM settings",
            "SELECT symbol FROM orders",
            "DELETE FROM watchlist",
        ):
            with pytest.raises(sqlite3.DatabaseError):
                limited.execute(sql)


def test_a_report_the_privacy_review_cannot_read_is_left_out(tmp_path):
    chinese = {
        "headline": "毛利率回升，继续观察",
        "summary": "收入增长，毛利率回升。",
        "research": [
            {
                "claim": "管理层确认交付恢复",
                "quote": "Shipments resumed in the third quarter.",
                "source": "SEC EDGAR, Form 8-K, exhibit 99.1",
                "url": "https://www.sec.gov/example",
            }
        ],
        "plan": {"checkpoints": [{"id": "c1", "what": "第四季度财报", "check": {"metric": "vs_ma50_pct"}}]},
    }
    # Not one of these says how many shares, or at what price. Each says that the reader holds some.
    english = {
        "headline": "Keep the existing shares",
        "summary": "Hold the existing shares through pullbacks.",
    }
    # The language was changed back, and an event written in English is carried over as it stands.
    outcome = {"key": "a", "label": "Margin recovers", "then": "Sell the remaining shares at the close."}
    carried = chinese | {"plan": {"checkpoints": [{"id": "c1", "outcomes": [outcome]}]}}
    db = tmp_path / "original"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE watchlist(symbol TEXT)")
        conn.execute("INSERT INTO watchlist VALUES ('NVDA')")
        conn.execute(
            "CREATE TABLE advisories(id INTEGER, symbol TEXT, created_at TEXT, trigger TEXT, news_ids TEXT,"
            " price REAL, benchmark_price REAL, analysis TEXT, context TEXT, model TEXT)"
        )
        conn.executemany(
            "INSERT INTO advisories VALUES (?,'NVDA',?,'scheduled','[]',100,500,?,?,'m')",
            [
                (number, f"2034-03-0{number}T15:00:00Z", json.dumps(report), '{"data_mode": "live"}')
                for number, report in enumerate((chinese, english, carried), 1)
            ],
        )
    with library(db) as limited:
        shown = reports(limited)
        assert len(reports(limited, bilingual=True)) == 3
    assert [row["created_at"] for row in shown] == ["2034-03-01T15:00:00Z"]
    assert shown[0]["analysis"]["research"][0]["quote"] == "Shipments resumed in the third quarter."


def local_model(folder):
    """The files a reviewer looks for, with nothing in them."""
    files = folder / "model"
    files.mkdir()
    for i in range(1, 4):
        (files / f"{WEIGHTS}-{i:05d}-of-00003.gguf").write_bytes(b"test")
    server, library, toolkit = (
        folder / "run" / part / name
        for part, name in zip(
            (RUNTIME[0], *RUNTIME), ("llama-server", "libserver.so", "libcudart.so"), strict=True
        )
    )
    for part in (server, library, toolkit):
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"test")
    return files, server, library, toolkit


def test_reviewer_only_classifies_new_fragments_and_keeps_no_plaintext(tmp_path, monkeypatch):
    files, server, library, toolkit = local_model(tmp_path)
    file = tmp_path / "private.sqlite3"
    review = LocalReview(tmp_path, file, batch=2)
    seen = []
    asked = threading.Lock()

    def score(client, text, question):
        # Passages scored side by side would change each other's verdicts.
        assert asked.acquire(blocking=False)
        time.sleep(0.002)
        seen.append(text)
        asked.release()
        return 0.015

    monkeypatch.setattr(LocalReview, "_server", lambda _: nullcontext(None))
    monkeypatch.setattr(reviewer, "_classify", score)
    words = {"unique fictional example", "lorem ipsum"}
    assert review.scores(words) == review.scores(words)
    assert len(seen) == 2
    review.scores(words | {"new"})
    assert seen[-1] == "new" and len(seen) == 3
    assert review.scores(words) == dict.fromkeys(words, 0.015)
    review.db.close()
    monkeypatch.setattr(reviewer, "INSTRUCTION", "Changed question.")
    second = LocalReview(tmp_path, file)
    assert second.scores(words) == dict.fromkeys(words, 0.015)
    second.db.close()
    assert len(seen) == 5
    # The program, a library beside it, the toolkit, the weights and the way it is run.
    options = LocalReview._options
    for changed in (server, library, toolkit, files / f"{WEIGHTS}-00003-of-00003.gguf", None):
        before = len(seen)
        if changed:
            changed.write_bytes(changed.read_bytes() + b"changed")
        else:
            monkeypatch.setattr(LocalReview, "_options", lambda self: [*options(self), "-fa"])
        again = LocalReview(tmp_path, file)
        assert again.scores(words) == dict.fromkeys(words, 0.015)
        again.db.close()
        assert len(seen) == before + 2
    assert all(text.encode() not in file.read_bytes() for text in words)
    toolkit.unlink()
    with pytest.raises(ValueError, match="missing local Qwen4"):
        LocalReview(tmp_path, file)
    LocalReview(tmp_path, file, device="cpu").db.close()
    server.unlink()
    with pytest.raises(ValueError, match="missing local Qwen4"):
        LocalReview(tmp_path, file, device="cpu")


def test_only_what_the_first_question_doubts_is_asked_again_and_both_must_doubt_it(tmp_path, monkeypatch):
    local_model(tmp_path)
    first = {"plain fact": 0.01, "just below": 0.19, "advice": 0.9, "account": 0.7, "at the limit": 0.2}
    second = {"advice": 0.02, "account": 0.95, "at the limit": 0.2}
    asked, started = [], []

    def score(client, text, question):
        asked.append((text, question))
        return {reviewer.INSTRUCTION: first, reviewer.SECOND: second}[question][text]

    @contextmanager
    def server(_):
        started.append(1)
        yield

    monkeypatch.setattr(LocalReview, "_server", server)
    monkeypatch.setattr(reviewer, "_classify", score)
    file = tmp_path / "private.sqlite3"
    review = LocalReview(tmp_path, file)
    verdict = {"plain fact": 0.01, "just below": 0.19, "advice": 0.02, "account": 0.7, "at the limit": 0.2}
    assert review.scores(set(first)) == verdict
    assert {text for text, question in asked if question == reviewer.SECOND} == set(second)
    # One start serves both questions, and an answer on file is not asked for again.
    assert len(asked) == review.reviewed == 8 and len(started) == 1
    assert review.scores(set(first)) == verdict and len(asked) == 8 and len(started) == 1
    review.db.close()
    # Another second question leaves the answers to the first one alone.
    monkeypatch.setattr(reviewer, "SECOND", "Changed question.")
    second["account"] = 0.1
    monkeypatch.setattr(
        reviewer, "_classify", lambda client, text, question: asked.append(text) or second[text]
    )
    again = LocalReview(tmp_path, file)
    assert again.scores(set(first)) == verdict | {"account": 0.1}
    again.db.close()
    assert sorted(asked[8:]) == sorted(second)


def test_a_price_that_passes_is_asked_about_on_its_own(tmp_path, monkeypatch):
    """What was paid and the strike of an option owned read like any other price of a plan."""
    local_model(tmp_path)
    first = {"no figure": 0.01, "sell at $117": 0.01, "even at $117": 0.01, "add 5%": 0.9, "we hold 700": 0.9}
    second = {"add 5%": 0.02, "we hold 700": 0.7}
    third = {"sell at $117": 0.001, "even at $117": reviewer.OWN_PRICE_FROM, "add 5%": 0.0}
    answers = {reviewer.INSTRUCTION: first, reviewer.SECOND: second, reviewer.OWN_PRICE: third}
    asked = []

    def score(client, text, question):
        asked.append((text, question))
        return answers[question][text]

    monkeypatch.setattr(LocalReview, "_server", lambda _: nullcontext(None))
    monkeypatch.setattr(reviewer, "_classify", score)
    file = tmp_path / "private.sqlite3"
    review = LocalReview(tmp_path, file)
    # The third answer can hide a sentence and never brings one back.
    verdict = first | {"even at $117": reviewer.PRIVATE_FROM, "add 5%": 0.02, "we hold 700": 0.7}
    assert review.scores(set(first)) == verdict
    assert {text for text, question in asked if question == reviewer.OWN_PRICE} == set(third)
    assert review.scores(set(first)) == verdict and len(asked) == review.reviewed == 10
    review.db.close()
    # Another wording of it leaves the answers to the other two alone.
    monkeypatch.setattr(reviewer, "OWN_PRICE", "Changed question.")
    answers["Changed question."] = third | {"sell at $117": 0.6}
    again = LocalReview(tmp_path, file)
    assert again.scores(set(first)) == verdict | {"sell at $117": 0.6}
    again.db.close()
    assert {question for _, question in asked[10:]} == {"Changed question."} and len(asked) == 13


async def test_approved_dashboard_without_real_credentials_or_original_database(engine, tmp_path):
    output = tmp_path / "output"
    output.mkdir()
    await generate(engine, tmp_path, output)
    verify_loopback(output, tmp_path)


def verify_loopback(output, tmp):
    public = tmp / "public"
    public.mkdir()
    docs = tmp / "served"
    docs.mkdir()
    manifest = seal(output, docs)
    index = read(output, "index")
    assert set(manifest["files"]) == expected(index)
    now = int(time.time())
    write(docs, "pulse", read(output, "pulse"))
    assert resolve(docs, "zh-report-4", now) is None
    assert resolve(docs, "zh-home", now + 905) is None
    assert resolve(docs, "../settings", now) is None
    write(docs, "zh-report-4", {"secret": True})
    page = TestClient(create(public, docs), base_url="http://127.0.0.1")
    for name in ("zh-home", "en-stock-AAPL", "zh-report-1", "pulse", "index"):
        response = page.get("/api/view/" + name)
        assert response.status_code == 200 and response.json() == read(output, name)
        assert response.headers["cache-control"] == "no-store"
    for path in ("zh-report-4", "zh-home?bad=1", "positions", "library", "stock-ZZZZ", "current"):
        assert page.get("/api/view/" + path).status_code in (403, 404, 503)
    assert page.post("/api/view/zh-home").status_code == 405
    assert page.get("/api/view/index", headers={"host": "example.org"}).status_code == 400
    assert page.get("/api/view/index", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    (output / "zh-home.json").unlink()
    with pytest.raises(FileNotFoundError):
        seal(output, docs)
    assert read(docs, "current") == manifest
    # Removing a representative symbol cuts off the previous generation immediately.
    tape = read(docs, "pulse")
    tape["ticks"].pop("AAPL")
    write(docs, "pulse", tape)
    assert page.get("/api/view/index").status_code == 503


def test_publication_deduplicates_and_checks_seals_even_after_signed_begin(tmp_path):
    key = Ed25519PrivateKey.generate()
    ops = []

    def accept(request):
        assert str(request.url) == URL and request.method == "PUT"
        key.public_key().verify(base64.b64decode(request.headers["X-Demo-Signature"]), request.content)
        obj = json.loads(gzip.decompress(request.content))
        ops.append(obj["op"])
        if obj["op"] == "begin":
            return httpx.Response(200, json=list(obj["files"]))
        return httpx.Response(204)

    now = int(time.time())
    value = {"asof": now, "symbols": ["NVDA"], "buckets": [], "batches": [], "reports": {"NVDA": 0}}
    stage = tmp_path / "stage"
    stage.mkdir()
    for name in expected(value):
        write(stage, name, value if name == "index" else {"example": name})
    manifest = seal(stage, tmp_path)
    with httpx.Client(transport=httpx.MockTransport(accept)) as client:
        publisher = Publisher(client, key)
        assert publisher.library(tmp_path) == len(expected(value))
        assert publisher.library(tmp_path) == 0
        assert ops == ["begin", "stage", "commit"]
        path = tmp_path / "library" / (manifest["files"]["en-home"] + ".json")
        path.write_text("{}")
        with pytest.raises(ValueError, match="broken publication seal"):
            Publisher(client, key).library(tmp_path)
        assert ops[-1] == "begin"


def test_failed_upload_resumes_missing_files_without_exposing_an_incomplete_library(
    tmp_path, monkeypatch, capsys
):
    now = int(time.time())
    index = {"asof": now, "symbols": ["AAPL"], "buckets": [], "batches": [], "reports": {"AAPL": 0}}
    stage = tmp_path / "staging"
    stage.mkdir()
    for name in expected(index):
        write(stage, name, index if name == "index" else {"title": name})
    catalog = seal(stage, tmp_path)
    missing = set(catalog["files"])
    counts = []
    replies = []
    sleeps = []

    def handle(request):
        msg = json.loads(gzip.decompress(request.content))
        action = msg["op"]
        replies.append(action)
        if action == "begin":
            counts.append(len(missing))
            return httpx.Response(200, json=sorted(missing))
        if action == "stage":
            for name, _ in msg["items"]:
                missing.remove(name)
                if len(counts) == 1:
                    return httpx.Response(503, text="private upstream detail")
            return httpx.Response(204)
        assert action == "commit" and not missing
        return httpx.Response(204)

    class Done(Exception):
        pass

    def wait(n):
        if replies[-1] == "commit":
            raise Done
        sleeps.append(n)
        assert len(sleeps) == 1

    monkeypatch.setattr("public_research.delivery.time.sleep", wait)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        pub = Publisher(client, Ed25519PrivateKey.generate())
        with pytest.raises(Done):
            deliver_forever(pub.library, tmp_path, "library")
        assert pub.committed == now
    assert replies == ["begin", "stage", "begin", "stage", "commit"]
    assert counts == [len(catalog["files"]), len(catalog["files"]) - 1]
    assert sleeps == [2]
    log = capsys.readouterr().out
    assert "stage rejected (503)" in log and "private upstream detail" not in log


@pytest.mark.parametrize(
    "history",
    [
        "认沽已行权",
        "看跌今天已经自动行权",
        "期权已交割",
        "早盘已交股",
        "昨晚被指派",
        "看跌已\u200b行权",
        "卖单已全部成交",
        "等待券商交割",
        "余下的接回单保留",
        "第一档回补单仍在",
        "原先的卖单保持有效",
        "Shares were called away",
        "Covered call was assigned overnight",
        "The order was fully filled",
        "Put exercised yesterday",
    ],
)
def test_implicit_transaction_in_headlines_is_private_even_if_both_models_disagree(history):
    from public_research.disclosure import check_document

    safe = "市场成交量较昨日上升。"
    row = edit({"headline": history + "，" + safe})
    assert history not in row["headline"] and safe in row["headline"]
    for name in ("zh-home", "en-stock-AAPL", "zh-report-2", "en-scorecard"):
        with pytest.raises(ValueError, match="exposure"):
            check_document(name, {"items": [{"headline": history}]})
        check_document(name, row)


def test_existing_contract_and_settlement_details_are_separate_from_new_market_ideas():
    from public_research.disclosure import check_output

    for event in (
        "到期前卖掉8月19日的看跌期权",
        "继续持有，靠201美元看跌期权扛到9月6日",
        "保护仍匹配，8月19日复核续保",
        "行权交股已完成，8月19日到期",
        "买单已成交，191.88美元",
        "看跌已经，行权。交割款，4500美元",
        "已。行权交股",
    ):
        result = edit(event + "。公司披露了季度销售额。")
        assert "季度销售额" in result
        assert not any(word in result for word in ("8月19", "9月6", "201", "4500", "191.88", "已行权"))
        with pytest.raises(ValueError, match="exposure"):
            check_output(event)
    for fact in (
        "公司收入增长5%，看跌期权未平仓量增长。",
        "若需要保护，可买入下月到期的看跌期权。",
        "若跌破180美元考虑止损。",
        "云厂商筹备新一轮融资。",
    ):
        assert edit(fact) == fact


# Names a plan gives its events and outcomes. None of them says anything about the reader.
OUTCOMES = """成交量放大 放量跌破支撑 跌破止损位 触及止损 机构持股比例下降 大股东持股下降 机构仓位拥挤
公司现金流转负 公司现金余额下降 自由现金流超预期 毛利率低于70% 财报超预期且指引上调 财报不及预期
订单增长放缓 订单取消 订单超预期 交付推迟 限制落地且影响收入 许可获批 融资成本上升 公司宣布融资
公司回购股票 内部人减持 规则未落地 维持现状 结果不明确""".split()
CANCELLED = """客户撤单 大客户撤单 下游客户砍单 主要客户撤单或推迟交付 中国客户撤单 云厂商撤单 云厂商削减订单
主要客户削减AI芯片订单 出口许可收紧导致客户撤单 限制落地并引发客户撤单 限制落地，客户撤单
未见客户撤单""".split()


@pytest.mark.parametrize("field", ["label", "what", "question", ""])
def test_common_event_and_outcome_names_are_not_taken_for_the_readers_own(field):
    for name in OUTCOMES:
        assert edit({field: name})[field] == name
    # The local classifier cannot hide a customer's cancelled order either, which has a named subject.
    for name in CANCELLED:
        assert edit({field: name})[field] == name
        assert edit({field: name}, score=1)[field] in (name, name.removeprefix("限制落地，"))


@pytest.mark.parametrize("score", [0, 1])
@pytest.mark.parametrize(
    "personal",
    """撤单 我的撤单 我撤单 已撤单 全部撤单 账户撤单 客户账户撤单 我的客户撤单 替客户撤单 券商客户撤单
客户撤单300股 挂单已撤 手里的卖单已撤 我的仓位下降 我持股200股 持仓成本91.5美元 现有仓位占净值30%
账户净值下跌""".split(),
)
def test_the_readers_orders_holdings_and_cost_stay_hidden(personal, score):
    assert edit(personal, score=score) == MASK
    # The customer's cancelled order is no longer told apart from the reader's: both go.
    for joined in (f"客户撤单，{personal}", f"{personal}，客户撤单", f"{personal}。客户撤单。"):
        assert "客户撤单" not in edit(joined, score=score)


@pytest.mark.parametrize("score", [0, 1])
@pytest.mark.parametrize("field", ["label", "why", "holders", "summary", ""])
def test_a_customers_cancelled_order_beside_the_readers_own_order_is_hidden(field, score):
    """The same words can be about the reader's order as soon as a broker, an order or a fill is near."""
    for text in (
        "你的卖单未成交，客户撤单",
        "卖单未成交，客户撤单",
        "客户撤单，委托已失效",
        "限价单没有成交；客户撤单",
        "券商通知，客户撤单",
        "券商回执显示：客户撤单",
        "委托状态更新。客户撤单。",
        "客户撤单。订单部分成交。",
        "订单\u200b状态，客户撤单",
        "Broker notice，客户撤单",
        "这笔订单，客户撤单",
        "挂单到期，大客户撤单",
    ):
        assert "撤单" not in edit({field: text}, score=score)[field], text
    assert edit({field: "你的卖单未成交，客户撤单"}, score=score)[field] == MASK


def test_a_customers_cancelled_order_stays_beside_other_public_news():
    for text in ("出口限制升级，客户撤单", "财报不及预期，主要客户撤单", "毛利率下滑。下游客户砍单。"):
        assert edit({"label": text})["label"] == text


def test_whole_sentence_review_cannot_be_omitted_after_a_clause_pass():
    from public_research.disclosure import collect_units

    text = "卖出期权后收益如何？市场关注季度毛利率。"
    short, full = set(), set()
    collect(text, short)
    collect_units(text, full)
    assert full and all("季度毛利率" not in item for item in full)
    redactor = Redactor(dict.fromkeys(short, 0), {})
    with pytest.raises(KeyError):
        redactor.text(text)
    committed = Redactor(dict.fromkeys(short, 0), dict.fromkeys(full, 1))
    cleaned = committed.text(text)
    assert "卖出" not in cleaned and "市场关注季度毛利率" in cleaned


def test_only_personal_payoff_details_are_removed_and_safe_actions_remain():
    for origin in ("制定计划时没有正股或期权持仓", "没有可保护或备兑的持仓", "没有需要保护的整手股票"):
        assert origin not in edit(origin + "。股价上涨。")
    result = edit(
        "按每股成本和已付权利金计算，跌至70时组合每股最多亏7.21，涨至95时分别赚8.09和9.82。行业需求仍强。"
    )
    assert not any(figure in result for figure in ("7.21", "8.09", "9.82"))
    assert "行业需求仍强" in result
    assert "7.21" not in edit("按每股成本计算。跌至70时组合每股最多亏7.21。市场关注销售额。")
    assert "减持部分股份" in edit("收盘前卖出427股留203股")
    assert "427" not in edit("收盘前卖出427股留203股")
    assert edit("暂不开仓", score=1) == "暂不开仓"
    assert edit("云服务业务预计每股盈利8.09美元。") == "云服务业务预计每股盈利8.09美元。"


def test_licensed_product_sales_do_not_override_alert_review():
    from public_research.disclosure import check_document

    assert edit("The new phone already sold out in three cities.") == (
        "The new phone already sold out in three cities."
    )
    news = {"items": [{"title": "Fictional Industries just delivered its first order"}]}
    check_document("zh-stock-TSLA", {"news_page": news, "recent": news, "facts": news})
    with pytest.raises(ValueError, match="exposure"):
        check_document("zh-home", {"news_page": news, "alerts": [{"body": "Put was assigned"}]})
    with pytest.raises(ValueError, match="exposure"):
        check_document("en-stock-AAPL", {"plan": {"facts": [{"text": "Put was assigned"}]}})


def test_hedge_roll_debit_does_not_identify_a_carried_contract():
    text = "按买卖盘卖旧买新净付每股4.23，换至8月2日只需3.61。行业供需仍好。"
    assert edit(text) == "行业供需仍好。"
    assert "162" not in edit("下方有162行权价兜底。市场整体回暖。")
    assert "成交量" in edit("旧看跌尚未到期。盘中成交量略降。")
    assert "180" in edit("可比较8月2日到期、行权价180的看跌期权。")
    assert edit("The net debit to roll the current put is $3.14.") == MASK


def test_chart_time_is_part_of_the_market_read_even_when_the_price_is_unchanged(tmp_path):
    # A 300-second loop can land on 299 after flooring timestamps. The native
    # chart uses live.as_of to tell whether a streamed bucket is complete.
    now = int(time.time())
    seen = []

    def receive(request):
        payload = json.loads(gzip.decompress(request.content))
        assert payload["op"] == "market"
        seen.extend((name, json.loads(text)) for name, text in payload["items"])
        return httpx.Response(204)

    name = "chart-NVDA-5m-ext"
    write(tmp_path, "pulse", {"asof": now})
    reading = {"asof": now - 299, "bars": [[1, 5, 6, 4, 5, 80]], "live": {"as_of": now - 299}}
    write(tmp_path, name, reading)
    with httpx.Client(transport=httpx.MockTransport(receive)) as client:
        sender = Publisher(client, Ed25519PrivateKey.generate())
        assert sender.market(tmp_path) == 2
        assert sender.market(tmp_path) == 0
        for offset in (0, 21):
            reading.update(asof=now + offset, live={"as_of": now + offset})
            write(tmp_path, name, reading)
            assert sender.market(tmp_path) == 1
            assert seen[-1] == (name, reading)
        write(tmp_path, name, reading)
        assert sender.market(tmp_path) == 0


def test_continuous_market_coalesces_fast_updates_and_delivers_the_last_real_read(tmp_path, monkeypatch):
    now = int(time.time())
    elapsed = 0
    monkeypatch.setattr("public_research.delivery.time.monotonic", lambda: elapsed)
    monkeypatch.setattr("public_research.delivery.time.time", lambda: now + elapsed)
    names = ["pulse", "chart-NVDA-1m", "chart-TSLA-1m-ext", "chart-AAPL-1mo", "chart-TSLA-5m-ext"]
    sent = []

    def receive(request):
        rows = json.loads(gzip.decompress(request.content))["items"]
        sent.append({name: json.loads(text)["asof"] - now for name, text in rows})
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(receive)) as client:
        publisher = Publisher(client, Ed25519PrivateKey.generate(), follow=True)
        for elapsed in range(60):
            for name in names:
                write(tmp_path, name, {"asof": now + elapsed, "live": {"as_of": now + elapsed}})
            publisher.market(tmp_path)
        assert sent == [dict.fromkeys(names, 0), *[{"pulse": t} for t in range(10, 60, 10)]]
        # If the source stops changing, suppressed files are still due. Neither
        # the timestamp nor the live clock can be advanced by the publisher.
        elapsed = 60
        assert publisher.market(tmp_path) == 3
        assert sent[-1] == dict.fromkeys(names[:3], 59)
        elapsed = 300
        assert publisher.market(tmp_path) == 2
        assert sent[-1] == dict.fromkeys(names[3:], 59)
        assert publisher.market(tmp_path) == 0
        elapsed = 1000
        write(tmp_path, "pulse", {"asof": now})
        with pytest.raises(ValueError, match="stale tape"):
            publisher.market(tmp_path)


def test_continuous_charts_count_time_already_spent_waiting_without_catching_up_in_bursts(
    tmp_path, monkeypatch
):
    now = int(time.time())
    elapsed = 0
    monkeypatch.setattr("public_research.delivery.time.monotonic", lambda: elapsed)
    monkeypatch.setattr("public_research.delivery.time.time", lambda: now + elapsed)
    chart = "chart-TSLA-1d"
    write(tmp_path, "pulse", {"asof": now})
    write(tmp_path, chart, {"asof": now - 150})
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(204))) as client:
        publisher = Publisher(client, Ed25519PrivateKey.generate(), follow=True)
        assert publisher.market(tmp_path) == 2
        elapsed = 149
        write(tmp_path, chart, {"asof": now + elapsed, "live": {"as_of": now + elapsed}})
        assert publisher.market(tmp_path) == 0
        elapsed = 150
        assert publisher.market(tmp_path) == 1
        # A delayed upload cannot move two consecutive slots closer together.
        elapsed = 451
        write(tmp_path, chart, {"asof": now + 151, "live": {"as_of": now + 151}})
        assert publisher.market(tmp_path) == 1
        elapsed = 452
        write(tmp_path, chart, {"asof": now + elapsed, "live": {"as_of": now + elapsed}})
        assert publisher.market(tmp_path) == 0
        elapsed = 750
        assert publisher.market(tmp_path) == 1


def test_failed_market_batch_does_not_consume_the_next_update_window(tmp_path, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr("public_research.delivery.time.monotonic", lambda: 400)
    calls = []

    def receive(request):
        rows = json.loads(gzip.decompress(request.content))["items"]
        calls.append([json.loads(text)["asof"] for _, text in rows])
        return httpx.Response(503 if len(calls) == 1 else 204)

    with httpx.Client(transport=httpx.MockTransport(receive)) as client:
        publisher = Publisher(client, Ed25519PrivateKey.generate(), follow=True)
        write(tmp_path, "pulse", {"asof": now - 1})
        write(tmp_path, "chart-NVDA-1d", {"asof": now - 1})
        with pytest.raises(TemporaryFailure):
            publisher.market(tmp_path)
        write(tmp_path, "pulse", {"asof": now})
        assert publisher.market(tmp_path) == 2
        assert calls == [[now - 1, now - 1], [now, now - 1]]


@pytest.mark.parametrize(
    "phrase",
    [
        "49 与 47 两档均已完成",
        "42.17 美元和 39.55 美元两批已完成，不再重复挂单",
        "第一档已，完成",
        "两档已在昨日成交",
        "已完成前两批",
        "单只股票仓位上限是7%，已经超出上限",
        "看板算出的可加额度为 30 美元",
        "超出上限的仓位",
        "The first two tranches were already filled",
        "Both batches completed",
        "不足一整手",
        "不够一手",
        "权限是四级",
        "看板核对显示付不起",
        "仓位回到上限以内",
        "超过单笔上限",
        "今天收盘这一步完成后",
        "Less than a round lot",
        "Options approval level 3",
        "带融资",
        "Bought on margin",
        "Remaining buying power is $70",
        "Position already exceeds the limit",
    ],
)
def test_completed_entries_and_personal_capacity_never_reach_a_plan_or_related_title(phrase):
    from public_research.disclosure import check_document

    analysis = "财报前若回落至 43.20 美元，可考虑分批进场。"
    row = edit({"change": phrase + "。" + analysis})
    assert analysis in row["change"] and phrase not in row["change"]
    check_document("zh-stock-AAPL", {"plan": row})
    for lang in ("zh", "en"):
        with pytest.raises(ValueError, match="exposure"):
            check_document(lang + "-stock-AAPL", {"plan": {"versions": [{"change": phrase}]}})
    for name in ("stories-1", "en-stories-1"):
        with pytest.raises(ValueError, match="exposure"):
            check_document(name, [{"advisories": [{"headline": phrase}]}])


def test_export_approval_and_hypothetical_entry_are_not_receipts():
    for text in (
        "出口许可已批准，后续仍需核对出货量。",
        "若回调，可考虑分批买入。",
        "公司已委托猎头寻找人选。",
        "若限价单成交后股价下跌，复核风险。",
    ):
        assert edit(text) == text


def test_expiry_instructions_preserve_advice_without_the_personal_terms():
    example = "不加仓，9月8日或券商更早的截止前，股价不高于71就整组退出。等业绩。"
    shown = edit({"holders": example})["holders"]
    assert "9月8日" not in shown and "71" not in shown
    assert "正股与期权" in shown and "不加仓" in shown and "等业绩" in shown
    shown = edit({"holders": "按89交出全部股票。周四高于89看跌会作废。复核财报。"})["holders"]
    assert "89" not in shown and "可行权交股" in shown and "复核财报" in shown


@pytest.mark.parametrize(
    "text",
    [
        "这份保护8月5日到期",
        "已挂的单和确认过的订单继续有效",
        "这张期权仍有效",
        "这张看跌期权到期",
        "到期行权交股",
        "正股与期权合计仅亏65美元",
        "现价29美元，基本保本",
        "两个头寸合计赚约70美元",
        "相当于按47美元左右离场",
        "This protective put expires on August 5.",
        "Pending orders will remain in effect.",
        "The existing hedge. It expires next week.",
        "Both positions lost only $30.",
        "The order was already confirmed.",
    ],
)
def test_presuppositions_cannot_escape_in_a_translation_or_version(text):
    from public_research.disclosure import check_document

    for prefix in ("en-", "zh-"):
        for key, payload in (
            ("stock-AAPL", {"plan": {"versions": [{"why": text}]}}),
            ("home", {"alerts": [{"message": text}]}),
            ("report-1", {"analysis": {"action": {"holders": text}}}),
            ("stories-4", [{"advisories": [{"headline": text}]}]),
        ):
            with pytest.raises(ValueError):
                check_document(prefix + key, payload)


def test_neutral_holder_and_plan_retain_choices_without_receipt_or_contract():
    value = edit(
        {
            "holders": "原有股票和看跌期权应在截止之前复核。先向券商核实交割、保证金及指令截止。"
            "若下周三跌至42美元或更低就整组退出，比较组合平仓和行权交股净额。",
            "why": "已挂的单和确认过的订单继续有效。盈利预期上调。",
            "change": "这份保护7月9日到期。库存下降。",
        }
    )
    assert "券商" in value["holders"] and "比较" in value["holders"]
    assert "42" not in value["holders"] and "下周三" not in value["holders"]
    assert "如有" in value["why"] and "盈利预期上调" in value["why"]
    assert "库存下降" in value["change"] and "7月9日" not in value["change"]
    assert "已挂" not in value["why"]
    assert edit({"holders": "若股价回落，可考虑买入明年到期的看跌期权。"})["holders"].startswith("若股价")


@pytest.mark.parametrize(
    "calculation",
    [
        "收盘跌到42美元止损约亏(47−42)×39≈195美元。",
        "下行损益（４７ – ４２）＊３９＝１９５美元。",
        "每股亏5美元，合计约亏195美元。",
        "止损约亏195美元。",
        "到期价值约(47−42)×39=195美元。",
        "The loss would be ($47 - $42) x 39 = $195.",
        "Potential payoff: 39 * ($47 - $42).",
        "A total loss of $195.",
        "39 times $5.",
        "按5乘以39计算，合计损失约195美元。",
    ],
)
def test_unlabelled_share_count_and_total_loss_stay_private(calculation):
    from public_research.disclosure import check_document

    for key in ("why", "summary", "then"):
        value = edit({key: calculation + "公司季度营收增长6%。"}, numbers=frozenset({"39"}))[key]
        assert "39" not in value and "195" not in value and "３９" not in value and "１９５" not in value
        assert "季度营收增长6%" in value
    for label in ("en", "zh"):
        with pytest.raises(ValueError, match="exposure"):
            check_document(label + "-report-1", {"analysis": {"why": calculation}})


def test_a_calculation_is_not_needed_to_explain_the_public_stop_or_intrinsic_value():
    why = "收盘跌到42美元止损约亏(47−42)×39≈195美元。公司季度营收增长6%。"
    assert "按计划止损" in edit({"why": why})["why"]
    assert "每股内在价值" in edit("到期价值约(47−42)×39=195美元。")
    assert checked("每股最多亏3美元。若股价触及90美元，卖出30%。")
    assert checked("The company posted a 2x increase in sales.")
    assert edit("公司预计下季度收入将增长17%。") == "公司预计下季度收入将增长17%。"


def test_a_hidden_total_cannot_join_public_clauses_or_erase_per_share_facts():
    text = "股价回落，波动率上升。跳空时总亏损约195美元。行业回暖，库存下降。"
    shown = edit({"why": text})["why"]
    assert "195" not in shown
    assert "股价回落，波动率上升" in shown and "行业回暖，库存下降" in shown
    for statement in (
        "A per-share net loss of $4 per share.",
        "The company had a net profit of $15 billion.",
        "每股净亏约2美元。",
        "若出口订单下滑，可在复评后减仓。",
    ):
        assert checked(statement)


def test_lot_prerequisite_and_broker_deadline_do_not_confirm_a_private_action():
    from public_research.disclosure import check_document

    data = edit(
        {
            "why": "备兑策略要求整手股票，用不上。价格已反映短期预期。",
            "when": "开盘已核实券商指令截止时间。若有提前通知，及时复核。",
        }
    )
    assert "要求整手股票" in data["why"] and "本次不采用" in data["why"]
    assert "价格已反映" in data["why"] and "截止时间以券商要求为准" in data["when"]
    assert "若有提前通知" in data["when"]
    for note in (
        "需要整手，做不了。",
        "已经确认了券商行权截止时间。",
        "This requires a round lot, which we do not have.",
        "We confirmed the broker’s cutoff this morning.",
    ):
        with pytest.raises(ValueError, match="exposure"):
            check_document("en-report-2", {"analysis": {"plan": {"why": note}}})
    assert checked("A collar requires a round lot. Check the broker's deadline.")


@pytest.mark.parametrize(
    "phrase",
    [
        "开仓时用到了融资。",
        "动用过券商保证金。",
        "若收49美元则赚约750美元。",
        "Financing has been used.",
        "If it closes at $49, you will make $750.",
    ],
)
def test_free_text_never_confirms_personal_financing_or_total_payoff(phrase):
    from public_research.disclosure import check_document

    for name in ["zh-report-3", "en-home", "en-stock-TEST"]:
        with pytest.raises(ValueError):
            check_document(name, {"alerts": [{"body": phrase}]})
    result = edit({"summary": phrase + "客户融资担保仍需核实。季度收入增长6%。"})
    assert "750" not in result["summary"] and "用到" not in result["summary"]
    assert "客户融资担保" in result["summary"] and "增长6%" in result["summary"]


def test_close_conditions_do_not_disclose_a_contract_by_its_price():
    summary = edit(
        {"summary": "低于45，若同时持有股票和相应期权，一并卖出；高于45，平掉期权。止盈价为60美元。"}
    )
    shown = summary["summary"]
    assert "45" not in shown and "60美元" in shown
    assert "低于相应触发价" in shown and "高于相应触发价" in shown
    assert "平掉期权" in shown
    assert checked("公司公开了融资额度和担保安排。")


def test_order_references_remain_plan_conditions_without_private_receipts():
    value = edit(
        {
            "summary": "不必修改挂单。所有挂单都没有触发。股价仍在观察区间。",
            "change": "看跌期权仍然深度价内，行权的安排不受影响。",
            "why": "只等50美元的挂单成交。财报预期不变。",
        }
    )
    assert "如有挂单" in value["summary"] and "计划中的价位" in value["summary"]
    assert "如有行权计划" in value["change"] and "深度实值" in value["change"]
    assert value["why"] == "如已按计划挂单，只等成交。财报预期不变。"
    for text in ("趁期权还在", "单子维持原样", "Our working orders are still open."):
        with pytest.raises(ValueError):
            checked(text)


def test_hedge_instructions_survive_even_a_high_risk_score_without_original_identifiers():
    value = edit(
        {
            "why": "才为剩余整手股票续买7月19日保护：12日到期档盖不到当晚。",
            "detail": "趁期权还在、先卖一半。",
            "opinion": "2）84减仓：赞同。腾出额度再谈低吸。",
        },
        score=1,
    )
    assert "7月" not in value["why"] and "须覆盖当晚" in value["why"]
    assert "若有期权保护" in value["detail"] and "先减持一半" in value["detail"]
    assert "84" not in value["opinion"] and "按计划减仓" in value["opinion"]
    assert "满足资金条件后，" in value["opinion"]


def test_remove_contract_amount_but_retain_which_branch_applies():
    from public_research.instructions import neutral_terms

    source = "行权价45美元。到期时股价低于45，股票和期权一起卖；高于45，平掉期权。"
    projected = "若同时持有股票和相应期权，一并卖出；高于45，平掉期权。"
    shown = checked(neutral_terms(projected, source))
    assert "低于行权价" in shown and "高于行权价" in shown and "45" not in shown
    assert "行权价" not in neutral_terms(projected, source.replace("行权价45", "行权价42"))
    source = "行权价83美元。如果股价在83美元以上，就平掉期权。"
    shown = checked(neutral_terms("就平掉期权。", source))
    assert "不低于行权价" in shown and "83" not in shown


def test_omitting_a_hedge_never_joins_a_scheduled_announcement_to_overnight_news():
    from public_research.instructions import neutral_terms

    original = (
        "7月8日前，六张行权价41的看跌期权托住600股。期间要看财报。"
        "如果报告还没交，再买六张7月22日到期的看跌期权，盖住补交截止。"
        "下午2点公布议息结果，那时还在交易时段。可能把止损打穿的，是收盘后或隔夜的消息。"
    )
    trimmed = (
        "7月8日前。期间要看财报。如果报告还没交，盖住补交截止。下午2点公布议息结果，是收盘后或隔夜的消息。"
    )
    public = checked(neutral_terms(trimmed, original))
    assert "续买看跌期权" in public and "财报" in public and "补交截止" in public
    assert "下午2点公布议息结果，届时仍在交易。" in public and "低于止损位" in public
    assert not any(term in public for term in ("7月", "41", "600股", "六张"))
    assert neutral_terms(trimmed, "") == trimmed


def test_expiry_check_replaces_linked_levels_but_leaves_market_data_and_new_ideas():
    import copy

    from public_research.thresholds import relative_exits

    expiry = {
        "id": "event1",
        "at": "2026-04-17 13:45",
        "what": "看跌期权到期前平仓",
        "question": "4月17日13:45，股价是否在45.0美元以上？",
        "check": {"metric": "price", "op": "above", "value": 45},
        "outcomes": [
            {
                "key": "a",
                "label": "在45美元之上",
                "probability": 45,
                "price_low": 45,
                "price_high": 52,
                "then": "若股价高于45美元，执行原计划。",
            },
            {
                "key": "b",
                "label": "跌破45美元",
                "probability": 55,
                "price_low": 37,
                "price_high": 45,
                "then": "等于45美元也归此档。",
            },
        ],
    }
    independent = {
        "id": "event2",
        "what": "季度财报",
        "check": {"metric": "price", "value": 57, "op": "above"},
    }
    public = {
        "analysis": {
            "plan": {
                "checkpoints": [expiry, independent],
                "change": "从42美元回到45美元需涨7.1%。股价不高于45美元就退出。",
            },
            "short_term": {"reasoning": "45美元至46美元是支撑区。"},
        },
        "context": {
            "evidence": {"options": {"ladder": [{"strike": 45}]}},
            "advice": [{"question": "若股价低于45美元怎么办？"}],
        },
    }
    original = copy.deepcopy(public)
    original["analysis"]["summary"] = "若持有行权价45美元的看跌期权，注意处理。"
    relative_exits(public, original)
    plan = public["analysis"]["plan"]
    first, second = plan["checkpoints"]
    assert "check" not in first and second == independent
    assert original["analysis"]["plan"]["checkpoints"][0]["check"]["value"] == 45
    assert "不高于行权价" in plan["change"] and "7.1%" not in plan["change"]
    assert "45美元" not in json.dumps(plan, ensure_ascii=False)
    assert "13:45" in first["question"] and "行权价以上" in first["question"]
    up, down = first["outcomes"]
    assert (up["probability"], down["probability"]) == (45, 55)
    assert up["price_low"] is down["price_high"] is None
    assert "行权价至52美元" in up["then"] and "37美元至行权价" in down["then"]
    assert "等于行权价" in down["then"] and "低于行权价" in public["context"]["advice"][0]["question"]
    assert public["context"]["evidence"] == original["context"]["evidence"]
    assert public["analysis"]["short_term"] == original["analysis"]["short_term"]


def test_expiry_screen_does_not_infer_that_an_unrelated_trigger_is_a_strike():
    from public_research.thresholds import relative_exits

    record = {
        "analysis": {
            "plan": {
                "checkpoints": [
                    {
                        "what": "看跌期权到期前平仓",
                        "check": {"metric": "price", "value": 83.5},
                        "question": "股价低于83.50美元吗？",
                    }
                ]
            }
        }
    }
    relative_exits(record, {"analysis": {"summary": "考虑行权价85美元的看跌期权。"}})
    assert record["analysis"]["plan"]["checkpoints"][0]["question"] == "股价低于相应触发价吗？"


def test_hidden_outcome_keeps_action_only_and_never_restores_private_notes_or_receipts():
    source = "不单独按13美元卖看跌，让5张看跌自动行权、按71美元交出500股，全仓约亏728美元。"
    public = edit(
        {
            "then": source,
            "quote": source,
            "text": source,
            "question": "5张看跌能否覆盖全部500股，且账户能在券商允许的期限内维持这组仓位并办理交割？",
        },
        score=1,
    )
    assert "若同时持有" in public["then"] and "行权交股" in public["then"]
    assert "覆盖全部股票" in public["question"] and public["question"].endswith("？")
    assert public["quote"] == public["text"] == MASK
    assert all(item not in json.dumps(public, ensure_ascii=False) for item in ("13", "500", "71", "728"))
    assert edit({"then": "剩余持仓全部卖出。[d:account]"}, score=1)["then"] == MASK
    assert edit({"then": "剩余持仓全部卖出。"}, score=1)["then"] == "若还有持股，全部卖出。"


def test_position_citation_can_only_select_fixed_language_for_a_hypothetical_action():
    clean = edit(
        {"then": "剩余持仓全部卖出。[d:position]", "quote": "剩余持仓全部卖出。[d:position]"}, score=1
    )
    assert clean == {"then": "若还有持股，全部卖出。", "quote": MASK}
    assert edit({"then": "剩余持仓全部卖出。[d:position][d:account]"}, score=1)["then"] == MASK
    assert checked("Roll Call") == "Roll Call"
    with pytest.raises(ValueError):
        checked("Roll Call for my existing hedge with a net credit of $12.")


def test_press_terms_do_not_whitelist_a_record_or_strip_url_credentials():
    from public_research.archive import _press

    title = "Industry faces a trade secret dispute and rising token costs"
    assert _press(title, article=True) == title
    assert _press(title) == MASK
    warrant = "ABC@YY0000C (00001.HK) interactive stock chart"
    assert _press(warrant, article=True) == warrant
    assert _press("Secret deal", article=True) == "Secret deal"
    assert _press("Defense Authorization Act", article=True) == "Defense Authorization Act"
    assert _press("Factory opens. Contact press@example.com.", article=True) == "Factory opens. Contact […]."
    for private in (
        "https://user:pass@example.com",
        "https://user@example.com",
        "secret value",
        "secret deal=sensitive",
        "token usage: sensitive",
        "contact hello@trunc",
        "api_key=sensitive",
        "authorization: Bearer private",
        "password private",
        "token:sensitive",
        "token\u200b=sensitive",
    ):
        assert _press(f"{title}. {private}", article=True) == MASK


def test_citations_require_a_matching_approved_headline_or_a_complete_public_statement():
    from public_research.archive import cited_material

    url = "https://www.sec.gov/Archives/edgar/data/1/test.htm"
    public = "We expect our third quarter revenue to grow between 7% and 9% year-over-year."
    calendar = "We expect our March quarter total company revenue to grow between 7% and 9% year-over-year."
    raw_links = [
        {"url": url, "quote": calendar},
        {"url": url, "quote": calendar + " We sold 3 shares."},
        {"url": url, "quote": public},
        {"url": url, "quote": public + " I own 35 shares."},
        {"url": url, "quote": "We sold 35 shares."},
        # Whoever is quoted says "we", on any page. What the rules know of an account still goes.
        {"url": "https://example.com/test", "quote": "You know, I think our margins peaked."},
        {"url": "https://example.com/test", "quote": "We paid $211 for it."},
        {"url": "https://example.com/test", "quote": "We put the cost at $211.25."},
        {"url": "", "quote": "Our margins peaked."},
    ]
    record = {
        "context": {"news": [{"id": key, "title": MASK} for key in range(3)]},
        "analysis": {"research": [{"url": r["url"], "quote": MASK} for r in raw_links]},
    }
    original = {
        "context": {"news": [{"title": "Q3 results"}, {"title": "Revised title"}, {"title": "A draft"}]},
        "analysis": {"research": raw_links},
    }
    cited_material(record, original, {0: "Q3 results", 1: "An earlier title"}, frozenset({"211.25"}))
    assert [n["title"] for n in record["context"]["news"]] == ["Q3 results", MASK, MASK]
    shown = [calendar, MASK, public, MASK, MASK, raw_links[5]["quote"], MASK, MASK, MASK]
    assert [r["quote"] for r in record["analysis"]["research"]] == shown


def test_exit_actions_survive_when_the_option_test_and_halt_are_sibling_events():
    from copy import deepcopy

    from public_research.thresholds import relative_exits

    news = {
        "id": "halt",
        "what": "若交易中断",
        "outcomes": [{"key": "suspended", "then": "股价低于46美元时，若股价不低于46美元则不折价行权。"}],
    }
    expiry = {
        "id": "expiry",
        "what": "看跌期权到期前平仓",
        "check": {"metric": "price", "value": 46},
    }
    view = {"analysis": {"plan": {"checkpoints": [news, expiry]}}}
    original = deepcopy(view)
    original["analysis"]["summary"] = "行权价46美元的看跌期权。"
    raw = original["analysis"]["plan"]["checkpoints"][0]["outcomes"][0]
    raw["then"] = (
        "股价低于46美元时，通过券商行权7张、交付700股，不另卖这些股票；若股价不低于46美元则不折价行权。"
    )
    copy = deepcopy(view)
    relative_exits(view, original)
    label = view["analysis"]["plan"]["checkpoints"][0]["outcomes"][0]["then"]
    assert "低于行权价且持有相应期权" in label and "不要重复卖出" in label
    assert "不低于行权价则不折价行权" in label
    assert all(x not in label for x in ("46", "7张", "700"))
    raw["then"] = raw["then"].replace("不低于46", "不低于45")
    with pytest.raises(ValueError, match="incomplete expiry"):
        relative_exits(copy, original)


def test_hypothetical_advice_after_redaction_cannot_sound_like_an_execution():
    from public_research.conditional import conditional_context

    fragment = "股票先卖掉而期权没平仓。"
    source = "3张合约覆盖300股；股票先卖掉而期权没平仓，期权覆盖的股数就会超过实际持股。"
    repaired = conditional_context("claim", fragment, source)
    assert repaired.startswith("若") and "可能超过" in repaired and "300" not in repaired
    assert conditional_context("claim", MASK, source) == MASK
    assert conditional_context("quote", fragment, source) == fragment
    reviewed = edit({"opinion": "保护周二失效，事件在周四。查不清就周二午前直接提交行权。"})
    assert "周二" not in reviewed["opinion"] and "周四" in reviewed["opinion"]
    assert "若期权保护" in reviewed["opinion"] and "在计划指定的时点前" in reviewed["opinion"]
