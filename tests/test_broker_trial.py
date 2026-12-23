import json
import uuid

import httpx
import pytest
from support.broker_trial import STEPS, Stop, trial

from advisor.util import iso, utcnow


@pytest.mark.parametrize(
    "case", ["ok", "lost", "wrong", "cap", "refusal", "inherited", "used", "bad_history"]
)
async def test_only_dedicated_paper_and_never_resend(tmp_path, monkeypatch, case):
    monkeypatch.setattr("support.broker_trial.revision", lambda: "0" * 40)
    for key, value in dict(
        KEY="PKtest", SECRET="private-secret", ACCOUNT="only-this", PASSWORD="long-password"
    ).items():
        monkeypatch.setenv("QP_TRIAL_TEST_" + key, value)
    if case == "inherited":
        monkeypatch.setenv("ALPACA_TRADING_KEY_ID", "not-for-tests")
    rows = {}
    writes = []

    def reply(request):
        assert case != "inherited"
        assert request.url.host in {"paper-api.alpaca.markets", "data.alpaca.markets"}
        path = request.url.path
        if path == "/v2/account":
            if case == "refusal":
                return httpx.Response(403)
            result = dict(
                id="wrong" if case == "wrong" else "only-this",
                buying_power="5000",
                equity="5000",
                cash="5000",
            )
        elif path == "/v2/positions":
            result = []
        elif path == "/v2/clock":
            result = {"is_open": True}
        elif path == "/v2/stocks/snapshots":
            now = iso(utcnow())
            result = {
                "ABC": {"latestTrade": {"p": 5, "t": now}, "latestQuote": {"bp": 4.99, "ap": 5, "t": now}}
            }
        elif path == "/v2/orders:by_client_order_id":
            if case == "lost":
                return httpx.Response(404)
            result = rows[request.url.params["client_order_id"]]
            if result["status"] == "partially_filled":
                rows[result["client_order_id"]] = dict(result, status="filled", filled_qty="2")
        elif request.method == "GET":
            assert path == "/v2/orders"
            result = [r for r in rows.values() if r["status"] == "new"]
            if request.url.params.get("status") == "all":
                if case == "used":
                    result = [{"status": "canceled"}]
                if case == "bad_history":
                    result = {}
        else:
            writes.append(request.method)
            if case == "lost":
                raise httpx.ReadTimeout("receipt lost")
            if request.method == "DELETE":
                next(r for r in rows.values() if path.endswith(r["id"]))["status"] = "canceled"
                return httpx.Response(204)
            body = json.loads(request.content)
            if request.method == "PATCH":
                old = next(r for r in rows.values() if path.endswith(r["id"]))
                old["status"] = "replaced"
                body = old | body
            result = dict(body, id=str(uuid.uuid4()), status="new", filled_qty="0")
            if len(writes) == 4:
                result.update(status="partially_filled", filled_qty="1")
            rows[result["client_order_id"]] = result
        return httpx.Response(200, json=result)

    folder = tmp_path / "isolated"
    task = trial(
        folder,
        "ABC",
        1 if case == "cap" else 10,
        2,
        "QP_TRIAL_TEST",
        transport=httpx.MockTransport(reply),
        ask=lambda _: None,
    )
    if case == "ok":
        await task
        assert writes == ["POST", "PATCH", "DELETE", "POST"]
    else:
        from advisor.sources import SourceError
        from advisor.trading import TradingRefused

        with pytest.raises((Stop, TradingRefused, SourceError)):
            await task
        assert writes == (["POST"] if case == "lost" else [])
    data = (folder / "trial.json").read_text()
    assert not any(
        s in data
        for s in [
            "only-this",
            "private-secret",
            "PKtest",
            "long-password",
            *rows,
            *[r["id"] for r in rows.values()],
        ]
    )
    steps = json.loads(data)["steps"]
    if case == "ok":
        assert set(steps) == set(STEPS) and all(r["status"] == "passed" for r in steps.values())
    if case == "lost":
        assert steps["limit"]["status"] == "unknown"


def test_public_trial_tables_match_reviewed_records():
    from support.broker_table import generate

    for path, expected in generate():
        assert path.read_text() == expected


@pytest.mark.parametrize("dirty", [" M advisor/store.py", "?? local.py", "M  tests/support/broker_trial.py"])
def test_paper_trial_refuses_dirty_source(monkeypatch, dirty):
    from support import broker_trial

    def git(argv, **kwargs):
        return dirty if "status" in argv else "a" * 40

    monkeypatch.setattr(broker_trial.subprocess, "check_output", git)
    with pytest.raises(Stop):
        broker_trial.revision()
