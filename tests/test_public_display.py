"""Regressions for the full, read-only web view. Only fictional inputs here."""

from __future__ import annotations

import base64
import gzip
import json
import sqlite3
import time

import httpx
import pytest
from browser.display_demo import generate
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from test_service import engine as engine

from public_research.bundle import expected, resolve, seal
from public_research.delivery import URL, Publisher, deliver_forever
from public_research.presentation import read, strip_budget, write
from public_research.preview import create
from public_research.privacy import MASK, Redactor, checked, clean_link, collect, sensitive_values
from public_research.reports import analysis, context, library
from public_research.reviewer import LocalReview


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
        == "不加仓，若持有，可继续持有"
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
        "advice": [{"advisor": "A", "opinion": "收入增长", "secret": True}],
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


def test_reviewer_only_classifies_new_fragments_and_keeps_no_plaintext(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text("{}")
    file = tmp_path / "private.sqlite3"
    review = LocalReview(tmp_path, file, batch=2)
    seen = []

    def score(texts):
        seen.extend(texts)
        return [0.015] * len(texts)

    monkeypatch.setattr(review, "_bounded", score)
    words = {"unique fictional example", "lorem ipsum"}
    assert review.scores(words) == review.scores(words)
    assert len(seen) == 2
    review.scores(words | {"new"})
    assert seen[-1] == "new" and len(seen) == 3
    assert all(text.encode() not in file.read_bytes() for text in words)
    review.db.close()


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


def test_failed_upload_resumes_missing_files_without_exposing_an_incomplete_library(tmp_path, monkeypatch):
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
                    return httpx.Response(503)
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
