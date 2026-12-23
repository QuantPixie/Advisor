"""What appears on a dashboard and what remains in the original notification."""

import pytest
from test_service import engine  # noqa: F401

from advisor import portfolio, wording


@pytest.mark.parametrize(
    ("state", "issue", "status", "zh", "en"),
    [
        ("miss", "empty", "canceled", "未成交", "without a fill"),
        ("miss", "empty", "rejected", "未获接受", "not accepted"),
        ("holding", "partial", "canceled", "部分成交", "partial fill"),
        ("blocked", "unsettled", "pending_cancel", "请勿重复下单", "do not"),
        ("entry", "", "new", "正在核对回执", "receipt"),
    ],
)
def test_parallel_receipt_text(state, issue, status, zh, en):
    context = dict(
        bought=0, sold=0, left=0, issue=issue, children=[dict(kind="entry", status=status, filled=0, qty=3)]
    )
    row = dict(strategy="example", symbol="EXMP", state=state, context=context)
    initial = wording.language()
    try:
        wording.use("zh")
        title, body = portfolio.alert_text(row)
        assert zh in body
        assert title.startswith(
            {"miss": "未入场", "holding": "执行异常", "blocked": "需立即接管", "entry": "系统跟踪中"}[state]
        )
        wording.use("en")
        title, body = portfolio.alert_text(row)
        assert "EXMP" in title and en in body.lower()
    finally:
        wording.use(initial)


async def test_routine_alerts_require_unchanged_advice_and_one_story(engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine.store, "news_by_ids", lambda ids: [{"cluster_id": n} for n in ids])
    a = dict(
        action={"holders": "wait", "non_holders": "wait"},
        guardrails=[],
        manipulation=dict(level="low", risk=10),
        short_term=dict(range_pct=3),
        headline="Same headline",
        plan={},
        event=dict(what="x" * 91, new_information=False),
    )
    c = dict(position=None, holdability={"grade": "A"})
    advisory = dict(
        symbol="EXMP",
        id=1,
        stance="watch",
        importance=0,
        conviction=45,
        trigger="news",
        context=c,
        analysis=a,
        news_ids=[1],
    )

    async def review():
        await engine._alert_for_advisory(advisory, {"muted": False})
        return engine.store.alerts()[0]

    first = await review()
    line = first["body"].splitlines()[0]
    assert "wait" in line and "不提交订单" in line and "x" * 90 + "…" in first["body"]
    assert "维持" not in first["title"]
    c["previous_stance"] = "watch"
    assert "维持" in (await review())["title"]
    group = first["event_group"]
    assert group and (await review())["event_group"] == group
    a["action"]["holders"] = "sell"
    assert (await review())["event_group"] != group
    a["action"]["holders"] = "wait"
    advisory["news_ids"] = [1, 2]
    assert not (await review())["event_group"]
    advisory["news_ids"] = [1]
    a["event"]["new_information"] = True
    assert not (await review())["event_group"]
    a["event"]["new_information"] = False
    advisory["importance"] = 100
    assert not (await review())["event_group"]
    monkeypatch.setattr(
        engine.planner,
        "arrangements",
        lambda **kw: [dict(step="c1", label="Example", due="2031-01-02T17:00:00Z")],
    )
    monkeypatch.setattr(engine.planner, "unattended", lambda **kw: [])
    a["plan"] = {"moved": ["Stop 11 → 10"]}
    result = await review()
    assert "Stop 11 → 10" in result["title"]
    assert "2031-01-02 12:00" in result["body"].splitlines()[0]
    # A change named by its events may be long: the title shortens the names, the text below has them whole.
    first, second = "关键事件更换：" + "甲" * 30 + " → " + "乙" * 30, "关键事件改期：丙"
    a["plan"] = {"moved": [first, second]}
    result = await review()
    title = result["title"].rsplit("｜", 1)[1]
    assert title == "关键事件更换：" + "甲" * 16 + "… → " + "乙" * 16 + "…"
    assert [line for line in result["body"].splitlines() if line.startswith("关键事件")] == [first, second]
    a["plan"] = {"moved": [second, first]}  # a title that says it all is not said again below it
    result = await review()
    assert result["title"].endswith("｜" + second) and second not in result["body"].splitlines()
