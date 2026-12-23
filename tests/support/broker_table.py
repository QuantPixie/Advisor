"""Regenerate both tables from public, reviewed, redacted records only."""

import json
import re
from datetime import date

if __package__:
    from .broker_trial import ROOT, STEPS
else:
    from broker_trial import ROOT, STEPS

DOCS = ROOT / "docs"
BROKERS = (
    "Alpaca",
    "Robinhood",
    "moomoo",
    "Tradier",
    "Public.com",
    "TradeStation",
    "Charles Schwab",
    "tastytrade",
    "Webull",
)
START = "<!-- broker-trials -->"
END = "<!-- /broker-trials -->"


def table():
    grid = {name: dict.fromkeys(STEPS) for name in BROKERS}
    records = [json.loads(path.read_text()) for path in sorted((DOCS / "broker-records").glob("*.json"))]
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
            status = result["status"]
            if status == "read_only":
                if step != "account" or record["environment"] not in ("paper", "login"):
                    raise ValueError("not an account check")
            elif not (
                status in ("passed", "failed", "unknown")
                and record["environment"] == "paper"
                and record["date"]
                and record["order_type"] == "limit"
                and re.fullmatch("[0-9a-f]{40}", record["commit"])
                and isinstance(result.get("ms"), int)
                and result["ms"] >= 0
            ):
                raise ValueError("invalid paper trial")
            if step not in STEPS:
                raise ValueError("unknown step")
            grid[name][step] = {k: record[k] for k in ("date", "environment", "id")} | {"status": status}
    return {"brokers": [dict(name=name, steps=steps) for name, steps in grid.items()]}


def markdown(data, zh):
    columns = (
        "券商 账户 限价挂单 查询 改单 撤单 成交 部分成交 重连核对"
        if zh
        else "Broker Account Limit Lookup Replace Cancel Fill Partial Reconnect"
    ).split()

    def cell(item):
        if not item:
            return "未测" if zh else "Untested"
        status = (
            dict(read_only="只读核对", passed="通过", failed="失败", unknown="未确认")
            if zh
            else dict(read_only="Read only", passed="Passed", failed="Failed", unknown="Unconfirmed")
        )
        env = dict(paper="模拟盘", login="真实登录") if zh else dict(paper="Paper", login="Signed in")
        when = item["date"] or ("日期未记录" if zh else "Date unavailable")
        return " · ".join((status[item["status"]], when, env[item["environment"]], item["id"]))

    rows = [columns, ["---"] * len(columns)]
    rows.extend([r["name"], *[cell(r["steps"][k]) for k in STEPS]] for r in data["brokers"])
    return "\n".join("| " + " | ".join(row) + " |" for row in rows)


def generate():
    data = table()
    yield DOCS / "broker-trials.json", json.dumps(data, indent=2) + "\n"
    for zh in (False, True):
        path = DOCS / ("zh" if zh else "") / "limits.md"
        before, rest = path.read_text().split(START)
        _, after = rest.split(END)
        yield path, before + START + "\n\n" + markdown(data, zh) + "\n\n" + END + after


if __name__ == "__main__":
    for path, content in generate():
        path.write_text(content)
