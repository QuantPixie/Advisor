"""A reader's private, bounded audit archive. Never make a broker or model call."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import threading
import zipfile
from datetime import date, timedelta
from typing import Any

from . import __version__, wording
from .store import Store
from .util import iso, utcnow

_LIMIT = 16 * 1024 * 1024
_BUSY = threading.Lock()
_PRIVATE = re.compile(
    r"password|passwd|secret|credential|token|cookie|session|authorization|api.?key|access.?key|"
    r"private.?key|signature|signed.?url|seal|digest|headers|confirmation|approval_id|spec_key|"
    r"密码|密钥|令牌",
    re.I,
)
_ACCOUNT = re.compile(r"account|acct|账号|账户", re.I)
_LINK = re.compile(r"(?:https?://|//|https?%3a%2f%2f)[^\s<>]+", re.I)
# What follows some words is as often prose ("regular session: up 3%") as a key. Only what looks like one is
# taken out there: a long run of plain characters with a digit in it, or a very long one.
_OPAQUE = r"(?:(?!\d{4}-\d\d-\d\d)(?=[!-~]*\d)[!-+\--~]{12,}|[!-+\--~]{32,})"
_CREDENTIAL = re.compile(
    r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{16,}|qp_read_[^\s,，]+|"
    r"(?:password|passwd|secret|api.?key|密码|密钥|令牌)\s*[:=：]\s*[^\s,，]+|"
    r"(?:(?:bearer|basic)\s+|(?:token|session|cookie|account(?:[_ ]?id)?|账号|账户)\s*[:=：]\s*)" + _OPAQUE,
    re.I,
)


# Broker messages may use a display number where the order stores a UUID. Beside the word it is a number of
# any broker's, with letters or hyphens in it or none, but no date and no amount.
_BROKER_NUMBER = re.compile(
    r"(?<![A-Za-z0-9])PA[0-9][A-Za-z0-9]{7,17}(?![A-Za-z0-9])|"
    r"(?P<named>(?:accounts?|acct|a/c|[账帐][号户])\.?[\s_]*(?:(?:numbers?|num|nos?|ids?|号码?|编号)\.?)?"
    r"\s*[#:=：]?\s*)"
    r"(?P<number>(?!\d{4}-\d\d-\d\d(?!\d))(?=(?:[A-Z-]*\d){5})[A-Z\d](?:-?[A-Z\d]){5,39})"
    r"(?![A-Z\d]|[.,]\d|\s?(?:%|美元|元|股|usd\b|dollars?\b|shares?\b))",
    re.I | re.ASCII,
)


def _redact(rows: dict, gaps: set[str] | None = None) -> dict:
    accounts = {
        str(r["account_id"])
        for group in rows.values()
        for r in group
        if len(str(r.get("account_id") or "")) > 4
    }
    pattern = (
        re.compile("|".join(map(re.escape, sorted(accounts, key=len, reverse=True)))) if accounts else None
    )

    def mask(text: str) -> str:
        return "****" + (text[-4:] if len(text) > 4 else "")

    def clean(value: Any, record: str) -> Any:
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if k == "sessions" and isinstance(v, str) and v in ("regular", "extended"):
                    out[k] = v
                    continue
                if _PRIVATE.search(k) or _LINK.search(k) or _CREDENTIAL.search(k):
                    if gaps is not None:
                        gaps.add(f"{record}: confidential field omitted")
                    continue
                if _ACCOUNT.search(k):
                    if k in ("account_id", "account", "account_number") and isinstance(v, (str, int)):
                        out[k] = mask(str(v))
                    elif gaps is not None:
                        # Never echo arbitrary keys into the manifest of omissions.
                        label = (
                            k
                            if k in {"account_as_of", "account_read_error", "account", "account_feasibility"}
                            else "account field"
                        )
                        gaps.add(f"{record}: omitted {label}")
                    continue
                out[k] = clean(v, record)
            return out
        if isinstance(value, list):
            return [clean(v, record) for v in value]
        if isinstance(value, str):
            text = _BROKER_NUMBER.sub(
                lambda m: (m["named"] or "") + mask(m["number"] or m[0]), _LINK.sub("[link]", value)
            )
            text = _CREDENTIAL.sub("[redacted]", text)
            return pattern.sub(lambda m: mask(m[0]), text) if pattern else text
        return value

    return {
        kind: [clean(row, f"{kind}/{clean(row.get('id', index), kind)}") for index, row in enumerate(group)]
        for kind, group in rows.items()
    }


def _csv_cell(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _timeline(rows: dict) -> tuple[list[dict], list[str]]:
    events: list[dict] = []
    gaps = [f"{kind}: no records" for kind, items in rows.items() if not items]
    plans = {r["id"] for r in rows["advisories"]}
    orders = {r["client_order_id"] for r in rows["orders"]}
    linked = {r["client_order_id"] for r in rows["portfolio_children"]}
    watches = {r["id"] for r in rows["event_watches"]}
    grants = {
        r["id"] for kind in ("intraday_tracks", "intraday_mandates", "portfolio_grants") for r in rows[kind]
    }

    def event(at, actor, kind, ident, action, basis):
        if at:
            events.append(dict(at=at, actor=actor, kind=kind, id=ident, action=action, basis=basis))

    began = {
        "orders": "pending",
        "standing_orders": "armed",
        "event_watches": "armed",
        "plan_steps": "waiting",
    }
    changed: dict[tuple, list[tuple]] = {}
    for r in rows["audit_changes"]:
        if r["kind"] in began and r["before_value"] != r["after_value"]:
            step = r["step_id"] if r["kind"] == "plan_steps" else None
            changed.setdefault((r["kind"], r["record_id"], step), []).append(
                (r["before_value"], r["after_value"])
            )

    def whole(kind: str, record: Any, status: str, step: str | None = None) -> bool:
        """Whether the changes on record lead from the state a record begins in to the one it is in."""
        state = began[kind]
        for before, after in changed.get((kind, record, step), ()):
            if before != state:
                return False
            state = after
        return state == status

    for r in rows["advisories"]:
        ident, a, c = r["id"], r["analysis"], r["context"]
        event(r["created_at"], "analyst", "advisories", ident, r["headline"], r["trigger"])
        if a.get("plan"):
            event(
                r["created_at"],
                "planner",
                "advisories",
                ident,
                "plan version",
                a["plan"].get("change") or a.get("change_from_previous") or r["stance"],
            )
        if a.get("guardrails"):
            event(r["created_at"], "rules", "advisories", ident, r["stance"], str(a["guardrails"])[:1000])
        event(r["split_at"], "rules", "advisories", ident, "suspended", "split")
        for key, record in (("guardrails", a), ("plan", a), ("sources", c), ("evidence", c)):
            if key not in record or record[key] is None or (key != "guardrails" and not record[key]):
                gaps.append(f"advisories/{ident}: missing {key}")
    for kind in ("standing_orders", "event_watches", "alerts", "plan_steps", "checkpoint_reviews"):
        for r in rows[kind]:
            aid = r["advisory_id"]
            ident = r.get("id", f"{aid}/{r.get('step_id')}")
            basis = f"advisories/{aid}"
            if aid and aid not in plans:
                gaps.append(f"{kind}/{ident}: missing {basis}")
            if kind in began and not (
                whole(kind, aid, r["status"], r["step_id"])
                if kind == "plan_steps"
                else whole(kind, ident, r["status"])
            ):
                gaps.append(f"{kind}/{ident}: intermediate states unavailable")
            if kind == "standing_orders":
                signed = r.get("signed_advisory_id", aid)
                step = r.get("signed_step_id", r["step_id"])
                if signed is None:
                    gaps.append(f"{kind}/{ident}: original plan and step unavailable")
                elif signed != aid and signed not in plans:
                    gaps.append(f"{kind}/{ident}: missing advisories/{signed}")
                event(
                    r["created_at"],
                    "reader",
                    kind,
                    ident,
                    "authorised",
                    f"advisories/{signed}/{step} {r['condition']}" if signed else r["condition"],
                )
                event(r["settled_at"], "desk", kind, ident, r["status"], r["detail"])
                if r["watch_id"] and r["watch_id"] not in watches:
                    gaps.append(f"{kind}/{ident}: missing event_watches/{r['watch_id']}")
                for key in ("client_order_id", "correction_id"):
                    if client := r[key]:
                        linked.add(client)
                        if client not in orders:
                            gaps.append(f"{kind}/{ident}: no order record for {client}")
            elif kind == "event_watches":
                event(r["armed_at"], "reader", kind, ident, "authorised", basis)
                event(r["decided_at"], r["judge"], kind, ident, r["decided"], r["doc_id"])
            elif kind == "alerts":
                event(r["created_at"], "service", kind, ident, r["title"], basis if aid else r["level"])
            elif kind == "plan_steps":
                event(r["due_at"], "planner", kind, ident, "due", basis)
                event(
                    r["settled_at"],
                    "desk" if r["done_by"] else "plan",
                    kind,
                    ident,
                    r["status"],
                    r["done_by"] or basis,
                )
                if r["done_by"]:
                    linked.add(r["done_by"])
            else:
                event(r["checked_at"], "review", kind, ident, r["status"], basis)
    for kind in ("intraday_mandates", "intraday_tracks", "portfolio_grants"):
        for r in rows[kind]:
            event(r["signed_at"], "reader", kind, r["id"], "authorised", r["terms"])
            event(r.get("paused_at"), "service", kind, r["id"], "paused", r["terms"])
            event(r["revoked_at"], "service", kind, r["id"], "revoked", r["terms"])
    for kind in ("intraday_live", "portfolio_positions"):
        for r in rows[kind]:
            event(
                r["updated_at"],
                "desk",
                kind,
                r["id"],
                r["state"],
                r.get("grant_id") or r["context"].get("mandate_id"),
            )
            gaps.append(f"{kind}/{r['id']}: latest state only, intermediate states unavailable")
            grant = r.get("grant_id") or r["context"].get("mandate_id")
            if grant and grant not in grants:
                gaps.append(f"{kind}/{r['id']}: missing grant {grant}")
            for key in ("entry_id", "exit_id", "cancel_id"):
                if client := r["context"].get(key):
                    linked.add(client)
    for r in rows["orders"]:
        ident, key = r["id"], r["client_order_id"]
        event(r["created_at"], "desk", "orders", ident, "recorded before dispatch", key)
        event(r["updated_at"], "desk", "orders", ident, r["status"], r["detail"] or r["broker_order_id"])
        if not whole("orders", ident, r["status"]):
            gaps.append(f"orders/{ident}: intermediate states unavailable")
        if key not in linked:
            gaps.append(f"orders/{ident}: no explicit plan or grant link found")
        if not r["updated_at"] or r["status"] in ("pending", "unknown", "awaiting_approval", "dismissed"):
            gaps.append(f"orders/{ident}: no definitive receipt")
    for r in rows["audit_changes"]:
        if r["kind"] == "standing_orders" and (r["previous_advisory_id"], r["previous_step_id"]) != (
            r["advisory_id"],
            r["step_id"],
        ):
            event(
                r["at"],
                "planner",
                "standing_orders",
                r["record_id"],
                "inherited",
                f"advisories/{r['previous_advisory_id']}/{r['previous_step_id']} -> "
                f"advisories/{r['advisory_id']}/{r['step_id']}",
            )
            if r["before_value"] == r["after_value"]:
                continue
        event(
            r["at"],
            "service",
            "audit_changes",
            r["id"],
            f"{r['before_value']} -> {r['after_value']}"[:1000],
            f"{r['kind']}/{r['record_id']}",
        )
    return sorted(events, key=lambda r: r["at"]), gaps


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def export(store: Store, symbol: str, start: date, end: date) -> bytes:
    if end < start or (end - start).days >= 366 or end == date.max:
        raise OverflowError
    if not _BUSY.acquire(blocking=False):
        raise BlockingIOError
    try:
        first, last = start.isoformat() + "T00:00:00Z", (end + timedelta(days=1)).isoformat() + "T00:00:00Z"
        raw = store.audit_rows(symbol, first, last)
        for row in raw["audit_changes"]:
            if row["kind"] == "advisories" and row["detail"] == "plan_ways":
                for name in ("before_value", "after_value"):
                    row[name] = json.loads(row[name])
        omissions: set[str] = set()
        rows = _redact(raw, omissions)
        del raw
        timeline, gaps = _timeline(rows)
        gaps.extend(sorted(omissions))
        csv_data = io.StringIO(newline="")
        writer = csv.writer(csv_data)
        writer.writerow(["at", "actor", "kind", "id", "action", "basis"])
        for row in timeline:
            writer.writerow(map(_csv_cell, row.values()))
        output = io.BytesIO()
        files: dict[str, str] = {}
        size = 0
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:

            def add(name: str, data: bytes) -> None:
                nonlocal size
                size += len(data)
                if size > _LIMIT:
                    raise OverflowError
                archive.writestr(name, data)
                files[name] = hashlib.sha256(data).hexdigest()

            for name, records in rows.items():
                add(name + ".json", _json(records))
            add("timeline.json", _json(timeline))
            add("timeline.csv", csv_data.getvalue().encode("utf-8-sig"))
            add("missing.json", _json(gaps))
            add(
                "README.txt",
                wording.say(
                    "先看 timeline，再按编号查同名文件。用 client_order_id 核对订单和预授权，"
                    "用 signed_advisory_id 查签署时的研判。后续继承单列为 inherited。"
                    "analysis 里有计划和规则调整理由，context 里有证据快照。时间按 UTC 记录，包含起止两天。"
                    "关联记录可能早于起始日，状态以导出时为准。缺少的记录见 missing.json。"
                    "启用审计前被覆盖的状态无法恢复。提交记录不能证明成交，缺少回执也不能证明未发送。"
                    "链接和凭据已过滤，文件仍含私人交易资料，请妥善保管。"
                    "manifest.json 列出其余文件的 SHA-256。"
                ).encode(),
            )
            add(
                "manifest.json",
                _json(
                    dict(
                        symbol=symbol,
                        start=start.isoformat(),
                        end=end.isoformat(),
                        timezone="UTC",
                        version=__version__,
                        exported_at=iso(utcnow()),
                        sha256=files,
                    )
                ),
            )
        return output.getvalue()
    finally:
        _BUSY.release()
