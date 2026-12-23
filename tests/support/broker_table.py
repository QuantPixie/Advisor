"""Regenerate both tables from public, reviewed, redacted records only."""

import json
import re
from datetime import date

from advisor.connections import PROVIDERS
from advisor.sources.alpaca import Alpaca
from advisor.sources.moomoo import Moomoo
from advisor.sources.public import Public
from advisor.sources.robinhood_broker import RobinhoodBroker
from advisor.sources.schwab_broker import SchwabBroker
from advisor.sources.tastytrade import Tastytrade
from advisor.sources.tradestation_broker import TradeStationBroker
from advisor.sources.tradier import Tradier
from advisor.sources.webull import Webull

if __package__:
    from .broker_trial import ROOT, STEPS
else:
    from broker_trial import ROOT, STEPS

DOCS = ROOT / "docs"
COLUMNS = ("data", *STEPS)  # what a provider supplies besides the account comes first
BROKERS = {
    "Alpaca": ("alpaca", Alpaca),
    "Robinhood": ("robinhood", RobinhoodBroker),
    "moomoo": ("moomoo", Moomoo),
    "Tradier": ("tradier", Tradier),
    "Public.com": ("public", Public),
    "TradeStation": ("tradestation", TradeStationBroker),
    "Charles Schwab": ("schwab", SchwabBroker),
    "tastytrade": ("tastytrade", Tastytrade),
    "Webull": ("webull", Webull),
}
START = "<!-- broker-trials -->"
END = "<!-- /broker-trials -->"


def offered(name, step):
    """Whether Advisor has this step with this broker at all, as the adapter itself says it."""
    provider, adapter = BROKERS[name]
    if step == "data":
        return PROVIDERS[provider].supports("market")
    return step != "replace" or hasattr(adapter, "replace_order")


def publishable(record, step, result):
    """The three kinds of record there are: everyday use, an account that was only read, a trial."""
    status, environment = result["status"], record["environment"]
    if environment == "live":
        # Everyday use of the author's own account. The step and its day are all that is public,
        # so a field that could carry a symbol, a price or an order number is refused.
        provider, _ = BROKERS[record["broker"]]
        return (
            step in COLUMNS
            and status == "passed"
            and record.keys() == {"id", "date", "environment", "broker", "source", "steps"}
            and result.keys() == {"status"}
            and record["date"] is not None
            and record["id"] == f"{provider}-{record['date'].replace('-', '')}"
        )
    if status == "read_only":
        return step == "account" and environment in ("paper", "login")
    return bool(
        step in STEPS
        and status in ("passed", "failed", "unknown")
        and environment == "paper"
        and record["date"]
        and record["order_type"] == "limit"
        and re.fullmatch("[0-9a-f]{40}", record["commit"])
        and isinstance(result.get("ms"), int)
        and result["ms"] >= 0
    )


def recorded():
    return [json.loads(path.read_text()) for path in sorted((DOCS / "broker-records").glob("*.json"))]


def table(records):
    grid = {
        name: {step: None if offered(name, step) else {"status": "unsupported"} for step in COLUMNS}
        for name in BROKERS
    }
    ids = set()
    for record in sorted(records, key=lambda r: r["date"] or ""):
        name = record["broker"]
        ident = record["id"]
        if ident in ids or not re.fullmatch("[a-z0-9-]{1,40}", ident):
            raise ValueError("invalid or duplicate record")
        ids.add(ident)
        if record["date"] is not None:
            date.fromisoformat(record["date"])
        for step, result in record["steps"].items():
            if not publishable(record, step, result):
                raise ValueError("not a record that may be published")
            if not offered(name, step):
                raise ValueError("Advisor does not have this step with this broker")
            grid[name][step] = {k: record[k] for k in ("date", "environment", "id")} | {
                "status": result["status"]
            }
    return {"brokers": [dict(name=name, steps=steps) for name, steps in grid.items()]}


def markdown(data, zh):
    columns = (
        "券商, 行情和新闻, 账户, 限价挂单, 查询, 改单, 撤单, 成交, 部分成交, 重连核对"
        if zh
        else "Broker, Quotes and news, Account, Limit, Lookup, Replace, Cancel, Fill, Partial, Reconnect"
    ).split(", ")

    def cell(item):
        if not item:
            return "未测" if zh else "Untested"
        if item["status"] == "unsupported":
            return "不支持" if zh else "Not offered"
        status = (
            dict(read_only="只读核对", passed="通过", failed="失败", unknown="未确认")
            if zh
            else dict(read_only="Read only", passed="Passed", failed="Failed", unknown="Unconfirmed")
        )
        env = (
            dict(paper="模拟盘", login="真实登录", live="实盘")
            if zh
            else dict(paper="Paper", login="Signed in", live="Live")
        )
        when = item["date"] or ("日期未记录" if zh else "Date unavailable")
        return " · ".join((status[item["status"]], when, env[item["environment"]], item["id"]))

    rows = [columns, ["---"] * len(columns)]
    rows.extend([r["name"], *[cell(r["steps"][k]) for k in COLUMNS]] for r in data["brokers"])
    return "\n".join("| " + " | ".join(row) + " |" for row in rows)


def generate():
    data = table(recorded())
    yield DOCS / "broker-trials.json", json.dumps(data, indent=2) + "\n"
    for zh in (False, True):
        path = DOCS / ("zh" if zh else "") / "limits.md"
        before, rest = path.read_text().split(START)
        _, after = rest.split(END)
        yield path, before + START + "\n\n" + markdown(data, zh) + "\n\n" + END + after


if __name__ == "__main__":
    for path, content in generate():
        path.write_text(content)
