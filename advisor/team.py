"""The dashboard as an investment team: who does what, what each may read, and what sets each to work.

Nothing here runs anything. The service's loops, queue and desk keep their own rules (invariants 1, 4,
5): this module names them so that the reader can see one picture of it - five roles, one table of
what sets which role to work and whether that can ever end in an order - and so that the assistant,
which leads the team, reads the same picture. The roles are a way of reading the service, never a
grant of power: the desk is still the only code that sends, and only what the reader confirmed.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any, NamedTuple

from . import event_view, roles, wording
from .analyst import TRIGGERS as ANALYSIS_TRIGGERS
from .event_watch import SOURCE_JUDGES
from .llm import assigned
from .util import iso, utcnow

if TYPE_CHECKING:
    from .engine import Engine

AUDIT_DAYS = 7
ACTIVITY_PER_ROLE = 6


class Role(NamedTuple):
    name: str
    duty: str
    reads: str
    produces: str
    orders: str  # what it may do about an order, in words: the desk's rules say it in code
    tasks: tuple[str, ...]  # the model tasks (``llm.TASKS``) that do its work: filled from roles.py
    jev: tuple[str, ...]  # the Jev uses (``jev.USES``) that serve it: filled from roles.py


ROLES: dict[str, Role] = {
    "lead": Role(
        "全局助理",
        "回答问题，查看各角色进度，拟订设置、提示词、自选、重新研判和日内回测提议",
        "全部业务数据：自选、计划、新闻、行情、账户、订单、设置和运行日志",
        "回答和提议。你可以调整参数或亲自启动回测",
        "不下单；改不了交易开关、凭据和已生效的授权",
        (),
        (),
    ),
    "researcher": Role(
        "信息收集专家",
        "持续收新闻和公告，筛掉噪音，合并同一件事的多次报道，按需上网查证并写成带出处的要点",
        "新闻源、SEC 公告、网页（只读公开地址）",
        "每条消息的重要度、利好利空和要点；复述合并；查证备忘",
        "不碰订单",
        (),
        (),
    ),
    "planner": Role(
        "投资计划专家",
        "综合消息、行情、期权和财报，写出计划：关键节点、每个节点的几种走向和可能性、各自的应对步骤",
        "全部新闻、行情、期权、财报、背景档案和你的持仓",
        "研判和计划；价位、仓位上限和风险预算由规则计算",
        "不下单；计划只是建议",
        (),
        (),
    ),
    "trader": Role(
        "交易员（Agent，beta）",
        "按清单判读公告，按你编排的日内步骤筛选机会和复盘",
        "已授权的公告、实时行情、日内策略指定的证据和成交结果",
        "公告判定、日内计划、订单回执和逐笔复盘",
        "下单台只执行你已确认的委托、日内计划或单独授权的策略",
        (),
        (),
    ),
    "reader": Role(
        "你",
        "确认计划和订单，选择逐笔确认，或逐套授权规则盯盘和并行策略",
        "看板上的一切",
        "订单的确认",
        "唯一能授权订单的人；默认由你亲自执行",
        (),
        (),
    ),
}


# The tasks and Jev uses are ``roles.py``'s to say: llm.py and jev.py read them there.
ROLES = {
    key: role._replace(tasks=roles.ROLE_TASKS[key], jev=roles.ROLE_JEV[key]) for key, role in ROLES.items()
}
PERMISSION_WORDS = tuple(text for pair in roles.PERMISSIONS.values() for text in pair)


class Trigger(NamedTuple):
    key: str
    when: str
    role: str  # who takes it up
    then: str
    orders: str  # whether this can end in an order, and how


TRIGGERS: tuple[Trigger, ...] = (
    Trigger("initial", "股票加入自选", "planner", "写出第一份计划", "不会下单"),
    Trigger(
        "news",
        "重要新闻或公告",
        "researcher",
        "先筛噪音、合并复述，再对照计划：无关的只记录；说出了某件事的结果，计划进入下一步；"
        "计划没料到的交给计划专家重新研判",
        "不会下单：新闻读出的结果不会触发任何预授权",
    ),
    Trigger("scheduled", "定期复评", "planner", "没有新消息时重新审视计划", "不会下单"),
    Trigger(
        "event_monitor",
        "事件监测有新发现",
        "researcher",
        "核对来源和时间，再对照计划或送去核对原文。股票自身异动或停牌时联网查证一次",
        "不会下单：监测的发现不会触发任何预授权",
    ),
    Trigger("anomaly", "行情异动", "planner", "重新研判", "不会下单"),
    Trigger(
        "opportunity",
        "异常下跌与待核实消息同时出现",
        "researcher",
        "核对消息是否重复、更正或存在冲突，回稳时追查原止损单回执",
        "不会下单",
    ),
    Trigger("plan", "计划节点触发（止损到了、关键日期到了）", "planner", "重新研判", "不会下单"),
    Trigger("discussion", "你在个股页讨论后要求重看", "planner", "带着你的看法重新研判", "不会下单"),
    Trigger("manual", "你手动发起", "planner", "重新研判", "不会下单"),
    Trigger(
        "checkpoint",
        "计划等的那件事到了时间",
        "planner",
        "按计划先查指标和原文，给出判断与建议，涉及操作时请你批准",
        "只有你开了“模型的判断也可以触发预授权”，才会发出为这一步预批准的订单",
    ),
    Trigger(
        "checkpoint_review",
        "计划约定的复核时间到了，或缺少的材料已补齐",
        "planner",
        "核实披露主体和报告期，对照原文、行情与回执，资料不足时继续查证",
        "不会下单，也不补发先前的订单",
    ),
    Trigger(
        "checkpoint_source",
        "业绩稿已到，计划需要的主场电话会原文还没找到",
        "researcher",
        "从发行人官网查找出处，核实公司、财季、问答和结束语",
        "不会下单",
    ),
    Trigger(
        "position_review",
        "价格触及计划的复核线",
        "planner",
        "核对持仓、挂单、期权与上笔成交，算出本次建议股数和拟留底仓，请你批准",
        "不会下单，批准分仓后才能预览订单",
    ),
    Trigger(
        "line",
        "价格到达计划里的价位",
        "reader",
        "规则判断这一步到期",
        "已有预授权的订单由下单台复核后提交，其他订单等你确认",
    ),
    Trigger(
        "source",
        "预授权列明的事件证据到齐",
        "trader",
        "按核对清单初判，标准模型独立复核",
        "证据符合已确认的触发和判定规则时，下单台提交该走向的限价单",
    ),
    Trigger(
        "intraday",
        "日内策略发现机会",
        "trader",
        "按你编排的步骤筛选机会并列出计划",
        "只生成建议。下单台另行核对逐笔确认或纯规则预授权",
    ),
    Trigger(
        "intraday_due",
        "已确认的日内计划到时",
        "reader",
        "下单台重查授权条件、成交和仓位",
        "只能发送已确认的限价单、撤去它的余单或保护单并按已确认的条件平掉新增股数",
    ),
    Trigger(
        "portfolio_due",
        "独立授权的并行策略到达执行时刻",
        "reader",
        "下单台核对策略版本、预算、时段、优先级与原始成交回执",
        "仅执行你逐套确认的分批买卖、撤余和一次兜底市价退出",
    ),
    Trigger(
        "allocation",
        "你请求选股或仓位建议",
        "planner",
        "比较候选并估算目标股数",
        "只提建议，应用和下单都要你另行确认",
    ),
    Trigger("assistant", "你问助理", "lead", "查资料、回答，或拟一份提议", "不会下单：提议要你点“应用”"),
)

# Where an activity-log line comes from, by the part of its kind before the colon (``Store.log``).
AREA_ROLE = {
    "triage": "researcher",
    "news": "researcher",
    "google_news": "researcher",
    "sec": "researcher",
    "sec_filings": "researcher",
    "analysis": "planner",
    "plan": "planner",
    "background": "planner",
    "discussion": "planner",
    "assistant": "lead",
    "trade": "trader",
    "intraday": "trader",
    "early": "trader",
    "decision_replay": "researcher",
    "event_monitor": "researcher",
}

# The three ways the reader's orders can be carried out, from the most hands-on, and the switches of
# ``trading`` each needs on top of ``enabled``.
TIERS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("remind", "提醒我，我自己来", "步骤到期或公告发布时提醒你。你在页面核对并确认订单", ()),
    (
        "advance",
        "预批准",
        "你为计划的某一步事先确认一张单，这一步到期时按当时的账户核对后发出",
        ("standing",),
    ),
    (
        "agent",
        "Agent 交易员（beta）",
        "事件狙击生效后，按核对清单判断公告，满足条件时提交你确认的限价单",
        ("standing", "standing_on_source"),
    ),
)

PHRASES = (
    *(text for role in ROLES.values() for text in role[:5]),
    *(text for trigger in TRIGGERS for text in (trigger.when, trigger.then, trigger.orders)),
    *(text for _, label, about, _ in TIERS for text in (label, about)),
    *PERMISSION_WORDS,
)


def tier(trading: dict[str, Any]) -> str:
    """How far the reader has let orders go without them at the moment, as one of ``TIERS``."""
    if trading.get("enabled") is not True:
        return "remind"
    reached = "remind"
    for key, _, _, needs in TIERS:
        if all(trading.get(switch) is True for switch in needs):
            reached = key
    return reached


def _role(key: str) -> dict[str, Any]:
    role = ROLES[key]
    return {
        "key": key,
        "name": wording.say(role.name),
        "duty": wording.say(role.duty),
        "reads": wording.say(role.reads),
        "produces": wording.say(role.produces),
        "orders": wording.say(role.orders),
        "tasks": list(role.tasks),
        "jev": list(role.jev),
    }


def triggers() -> list[dict[str, Any]]:
    return [
        {
            "key": trigger.key,
            "when": wording.say(trigger.when),
            "role": trigger.role,
            "role_name": wording.say(ROLES[trigger.role].name),
            "then": wording.say(trigger.then),
            "orders": wording.say(trigger.orders),
            "analysis": trigger.key in ANALYSIS_TRIGGERS,
        }
        for trigger in TRIGGERS
    ]


def role_of(kind: str) -> str | None:
    area = kind.split(":", 1)[0]
    if area.endswith(("_news", "_news_stream")):
        return "researcher"
    return AREA_ROLE.get(area)


async def view(engine: Engine) -> dict[str, Any]:
    """The team as it stands: each role with who does its work and what it is at, the table of
    triggers, how far orders may go without the reader, and a week of what each role did."""
    trading = engine.settings["trading"]
    models = {row["task"]: row for row in await engine.llm.plan()}
    counts = engine.store.news_counts(iso(utcnow() - timedelta(hours=24)))
    queue = engine.queue()
    armed = engine.store.event_watches(live=True)
    standing = [
        row
        for watch in engine.store.watchlist()
        for row in engine.store.standing(watch["symbol"])
        if row["status"] == "armed" and not row.get("watch_id")
    ]
    pending = engine.planner.pending()
    unattended = engine.planner.unattended()
    judge = trading.get("source_judge") or "jev"
    current = tier(trading)
    unready = engine.assistant.unready
    status = {
        "lead": {"ready": not unready, "note": unready or wording.say("可以对话")},
        "researcher": {
            "ready": True,
            "note": wording.say(
                "24 小时内收到 {total} 条消息，{material} 条重要，{pending} 条待初筛",
                total=counts["total"],
                material=counts["material"],
                pending=counts["pending"],
            ),
        },
        "planner": {
            "ready": engine.llm.ready,
            "note": wording.say(
                "正在研判 {running} 只，排队 {queued} 只",
                running=sum(row["state"] == "running" for row in queue["rows"]),
                queued=sum(row["state"] != "running" for row in queue["rows"]),
            ),
        },
        "trader": {
            "ready": current == "agent",
            "note": wording.say(
                "事件狙击已开启。判读模型为 {judge}，生效中 {armed} 份",
                judge=wording.say(SOURCE_JUDGES.get(judge, judge)),
                armed=len(armed),
            )
            if current == "agent"
            else wording.say("事件狙击未开启。公告发布后由你处理"),
            "judge": judge,
            "shadow": trading.get("source_shadow") or "",
            "jev_ready": engine.jev.enabled,
        },
        "reader": {
            "ready": True,
            "note": wording.say(
                "{pending} 个步骤到期等你处理，{loose} 条价位没有备好的单",
                pending=sum(item["status"] == "due" for item in pending),
                loose=sum(len(row.get("rest") or ()) + len(row.get("confirm") or ()) for row in unattended),
            ),
        },
    }
    team_settings = engine.settings["team"]
    events = event_view.figures(engine)
    shown = []
    for key, role in ROLES.items():
        row = _role(key) | status[key] | events.get(key, {"figures": [], "detail": ""})
        row["models"] = [
            {field: models[task][field] for field in ("task", "label", "effort", "problem")}
            | {"model": assigned(models[task])}
            for task in role.tasks
            if task in models
        ]
        row["jev_modes"] = {use: engine.jev.mode(use) for use in role.jev}
        row["permissions"] = [
            {
                "key": permission,
                "label": wording.say(roles.PERMISSIONS[permission][0]),
                "about": wording.say(roles.PERMISSIONS[permission][1]),
                "on": roles.allowed(team_settings, key, permission),
            }
            for permission in roles.ROLE_PERMISSIONS[key]
        ]
        row["prompt"] = roles.ROLE_PROMPT.get(key, "")
        shown.append(row)
    activity: dict[str, list[dict[str, Any]]] = {key: [] for key in ROLES}
    for row in engine.store.activity(200):
        owner = role_of(row["kind"])
        if owner and len(activity[owner]) < ACTIVITY_PER_ROLE:
            activity[owner].append({field: row[field] for field in ("id", "at", "kind", "level", "message")})
    return {
        "roles": shown,
        "triggers": triggers(),
        "tiers": [
            {"key": key, "label": wording.say(label), "about": wording.say(about), "active": key == current}
            for key, label, about, _ in TIERS
        ],
        "tier": current,
        "desk": {
            "symbols": [watch["symbol"] for watch in engine.store.watchlist()],
            "pending": pending,
            "unattended": unattended,
            "standing": len(standing),
            "watches": [
                {field: row[field] for field in ("id", "symbol", "event_id", "what", "expires_at", "judge")}
                for row in armed
            ],
        },
        "activity": activity,
        "audit": engine.store.team_audit(iso(utcnow() - timedelta(days=AUDIT_DAYS))) | {"days": AUDIT_DAYS},
        # The decision model in force and each of its uses, for the workflow the page draws
        # (the same picture as the Models page's: where a decision model answers before a standard one).
        "decisions": engine.decision_models(),
    }
