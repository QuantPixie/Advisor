"""Reader-adjustable rule parameters, kept separate from execution safeguards."""

from __future__ import annotations

import math
from typing import NamedTuple

from . import wording


class Field(NamedTuple):
    label: str
    default: int | float
    low: int | float
    high: int | float


FIELDS = {
    "peer_min_count": Field("同行统计最少股票数", 3, 2, 8),
    "peer_max_count": Field("自动查找同行最多候选数", 8, 3, 8),
    "replacement_near_days": Field("长期替代近端参考天数", 365, 180, 1000),
    "replacement_middle_days": Field("长期替代中端参考天数", 548, 180, 1200),
    "replacement_far_days": Field("长期替代远端参考天数", 913, 180, 1500),
    "overlay_protect_ratio": Field("保护看跌行权价相对现价", 0.95, 0.7, 0.99),
    "overlay_spread_ratio": Field("保护价差下沿相对现价", 0.85, 0.5, 0.95),
    "overlay_collar_ratio": Field("领口上沿相对现价", 1.1, 1.01, 1.5),
    "overlay_income_min_days": Field("收租候选最短到期（天）", 25, 5, 90),
    "overlay_income_max_days": Field("收租候选最长到期（天）", 50, 10, 120),
    "overlay_past_event_days": Field("保护到期至少晚于事件几天", 2, 1, 14),
    "overlay_event_reach_days": Field("到期情景比较的事件回看（天）", 10, 1, 30),
    "overlay_wide_spread_pct": Field("期权价差提示阈值（%）", 12.0, 1, 50),
    "overlay_thin_interest": Field("期权持仓量偏低提示阈值", 100, 0, 5000),
    "overlay_span_short": Field("保护成本网格近端（天）", 5, 1, 90),
    "overlay_span_mid": Field("保护成本网格中端（天）", 14, 1, 90),
    "overlay_span_far": Field("保护成本网格远端（天）", 30, 1, 120),
    "ticket_tranches": Field("无计划票据的分批数", 3, 2, 8),
    "ticket_atr_multiple": Field("票据备用止损的 ATR 倍数", 2.0, 0.5, 5),
    "ticket_reward_multiple": Field("票据备用止盈的收益风险倍数", 2.0, 0.5, 10),
    "ticket_target_gain_pct": Field("票据止盈候选最低涨幅（%）", 1.0, 0.1, 10),
    "assistant_tool_seconds": Field("助理单个工具时间预算（秒）", 120.0, 10, 240),
    "dossier_minimum_notes": Field("档案压缩最少保留条数", 6, 3, 12),
    "chart_1m_days": Field("1m 行情图初次回看（天）", 5, 1, 10),
    "chart_5m_days": Field("5m 行情图初次回看（天）", 30, 1, 60),
    "chart_15m_days": Field("15m 行情图初次回看（天）", 60, 1, 120),
    "chart_30m_days": Field("30m 行情图初次回看（天）", 92, 1, 184),
    "chart_1h_days": Field("1h 行情图初次回看（天）", 120, 1, 240),
    "chart_4h_days": Field("4h 行情图初次回看（天）", 180, 1, 360),
    "option_chain_days": Field("短期期权链覆盖天数", 60, 15, 90),
    "option_chain_strike_pct": Field("短期期权链行权价上下范围（%）", 25, 5, 40),
    "financial_trend_quarters": Field("财务趋势展示季度数", 6, 2, 12),
    "peer_move_ratio": Field("同行同向变动须达到个股变动的比例", 0.3333333333333333, 0.1, 1),
    "sec_directory_days": Field("SEC 公司索引缓存（天）", 7, 1, 30),
    "sec_submissions_seconds": Field("SEC 披露索引缓存（秒）", 900, 300, 7200),
    "sec_disclosures_count": Field("研判最多附带的近期 8-K 数量", 40, 5, 80),
    "option_unusual_volume": Field("期权异动最低成交量", 500, 50, 5000),
    "option_shown_strikes": Field("期权图展示行权价数量", 21, 5, 61),
    "option_grid_short_days": Field("期权证据网格近端（天）", 14, 5, 120),
    "option_grid_mid_days": Field("期权证据网格中端（天）", 30, 5, 120),
    "option_grid_far_days": Field("期权证据网格远端（天）", 45, 5, 120),
    "option_grid_step_pct": Field("网格行权价间距（现价的 %）", 5, 1, 20),
    "replacement_min_days": Field("长期替代期权最低剩余天数", 365, 180, 730),
    "replacement_min_delta": Field("长期替代期权最低 Delta", 0.8, 0.5, 0.99),
    "retry_first_minutes": Field("模型故障首次重试（分钟）", 5, 1, 240),
    "retry_second_minutes": Field("模型故障第二次重试（分钟）", 15, 1, 240),
    "retry_third_minutes": Field("模型故障第三次重试（分钟）", 30, 1, 240),
    "retry_later_minutes": Field("模型故障后续重试（分钟）", 60, 1, 360),
    "inline_bytes": Field("研判证据内嵌预算（字节）", 200000, 20000, 200000),
    "trigger_news_bytes": Field("触发新闻内嵌预算（字节）", 40000, 2000, 80000),
    "recent_news_bytes": Field("近期新闻内嵌预算（字节）", 20000, 2000, 80000),
    "trigger_news_preview": Field("触发新闻预览条数", 6, 1, 20),
    "recent_news_preview": Field("近期新闻预览条数", 8, 1, 20),
    "assistant_compare": Field("助理一次最多比较的股票数", 12, 2, 20),
    "discussion_handover_chars": Field("讨论交办任务字符数", 400, 100, 1600),
    "discussion_note_chars": Field("讨论保存读者笔记字符数", 400, 100, 1600),
    "newsflow_days": Field("新闻概览回看（天）", 30, 1, 90),
    "newsflow_material": Field("新闻概览的重要度门槛", 60, 0, 100),
    "newsflow_lean": Field("新闻概览的方向情绪门槛", 20, 1, 100),
    "cluster_similarity": Field("标题聚类相似度", 0.55, 0.3, 1),
    "reuse_hours": Field("查证备忘有效期（小时）", 6, 1, 24),
    "reuse_chain": Field("查证备忘最多连续复用次", 3, 1, 6),
    "reuse_news": Field("复用查证时最多触发新闻数", 6, 1, 12),
    "reuse_memo_chars": Field("复用查证证据字符数", 12000, 1000, 40000),
    "checkpoint_horizon_days": Field("新计划节点最多提前（天）", 120, 7, 365),
    "assistant_turns": Field("助理随附历史对话轮数", 8, 1, 20),
    "assistant_turn_chars": Field("助理每轮历史对话字符数", 2400, 500, 8000),
    "assistant_calls": Field("助理每次答复最多工具调用", 40, 5, 80),
    "discussion_turns": Field("研判讨论随附历史轮数", 8, 1, 20),
    "triage_lanes": Field("新闻初筛并发数", 3, 1, 8),
    "reading_lanes": Field("网页阅读模型并发数", 3, 1, 8),
    "assistant_lanes": Field("助理并发数", 2, 1, 8),
    "web_job_seconds": Field("助理查证与答复时间预算（秒）", 900.0, 30, 1800),
    "review_per_cycle": Field("每轮最多安排的例行复评", 1, 1, 20),
    "option_per_cycle": Field("每轮最多刷新期权的股票数", 3, 1, 20),
    "review_pause_seconds": Field("草稿被拒后的例行复评冷却（秒）", 3600, 60, 86400),
    "retry_owed_hours": Field("模型故障期间待补任务有效期（小时）", 24, 1, 168),
    "outage_notice_failures": Field("模型故障提醒的失败次数", 2, 1, 10),
    "triage_rounds": Field("每轮最多新闻初筛批次", 6, 1, 30),
    "triage_wait_seconds": Field("普通新闻初筛合批等待（秒，0 表示关闭）", 0, 0, 3),
    "triage_idle_seconds": Field("新闻初筛空闲重查（秒）", 180, 30, 3600),
    "triage_hours": Field("初筛新闻年龄（小时）", 72, 12, 720),
    "cluster_hours": Field("新闻聚类窗口（小时）", 72, 1, 720),
    "news_poll_lookback_days": Field("常规新闻轮询回看（天）", 2, 1, 7),
    "news_poll_pages": Field("常规新闻轮询最多页数", 2, 1, 10),
    "triage_batch": Field("每批初筛新闻条数", 12, 1, 50),
    "triage_seconds": Field("新闻初筛每批总时间（秒，含备用模型）", 45.0, 15, 900),
    "source_parallel": Field("公共新闻来源并发", 4, 1, 8),
    "digest_grace_minutes": Field("简报错过后的补发宽限（分钟）", 90, 0, 240),
    "digest_lookback_hours": Field("首次简报回看（小时）", 24, 1, 72),
    "digest_min_importance": Field("简报新闻最低重要度", 60, 0, 100),
    "digest_max_stories": Field("简报最多新闻数", 40, 1, 100),
    "digest_max_reports": Field("简报最多研判数", 30, 1, 100),
    "recent_news_days": Field("研判材料带近期新闻（天）", 14, 1, 90),
    "move_story_limit": Field("解释大幅波动最多查找的新闻数", 200, 10, 500),
    "options_ttl": Field("期权缓存时效（秒）", 1800, 60, 86400),
    "fundamentals_ttl": Field("财务缓存时效（秒）", 86400, 600, 604800),
    "history_years": Field("个股日线历史（年）", 5, 1, 20),
    "reference_years": Field("参考日线历史（年）", 2, 1, 10),
    "bars_retry_seconds": Field("日线失败后再试（秒）", 300, 60, 3600),
    "reference_retry_seconds": Field("参考行情缺失后再试（秒）", 3600, 60, 86400),
    "reference_quote_seconds": Field("参考行情缓存（秒）", 60, 5, 3600),
    "brief_chars": Field("档案简介保留字符数", 1500, 500, 10000),
    "page_reads": Field("查证最多读取的网页数", 12, 1, 24),
    "page_read_seconds": Field("单页查证时间预算（秒）", 90, 15, 300),
    "page_excerpt_seconds": Field("同行原文摘录时间预算（秒）", 12, 2, 90),
    "page_excerpt_chars": Field("同行原文摘录字符数", 16000, 1000, 40000),
    "held_importance_bonus": Field("已持仓的提醒加分", 10, 0, 40),
    "over_budget_importance": Field("风险超预算未解决的最低提醒重要度", 70, 0, 100),
    "stance_change_importance": Field("建议方向变化的最低提醒重要度", 70, 0, 100),
    "manipulation_importance": Field("高操纵风险的最低提醒重要度", 65, 0, 100),
    "volatile_above_pct": Field("高波动触发值（年化 %）", 60.0, 0, 300),
    "volatile_factor": Field("高波动仓位系数", 0.6, 0.05, 1),
    "manipulation_from": Field("操纵风险仓位折扣门槛", 50, 0, 100),
    "manipulation_factor": Field("操纵风险仓位系数", 0.5, 0.05, 1),
    "minimum_cap_pct": Field("仓位上限计算下限（%）", 0.5, 0, 1),
    # What the account's stress assumes (``analytics/stress.py``), the reader's budget for the whole
    # account, and whether a plan that waits for a dated event is sized through the gap as well.
    "stress_gap_pct": Field("压力情景：止损位以下再跳空（%）", 10.0, 0, 50),
    "stress_slippage_pct": Field("压力情景：止损卖出的滑点（%）", 1.0, 0, 10),
    "stress_unstopped_pct": Field("压力情景：没有止损位时假设的跌幅（%）", 20.0, 1, 90),
    "stress_portfolio_budget_pct": Field("整个账户的风险预算（净值的 %，0 为不设）", 0.0, 0, 100),
    "stress_sizing": Field("等事件的计划按跳空和滑点收紧仓位上限（0 关，1 开）", 0, 0, 1),
    "anomaly_sigma": Field("异动需达到日波动的倍数", 2.5, 0, 10),
    "volume_min_move_pct": Field("放量异动所需涨跌幅（%）", 2.0, 0, 30),
    "anomaly_report_hours": Field("已有研判时的异动冷却（小时）", 3.0, 0, 48),
    "stale_news_review_hours": Field("新消息到来时重评的报告年龄（小时，0 关闭）", 0.0, 0, 168),
    "draft_reviews": Field("发布前最多核对轮数", 3, 1, 6),
    "structured_attempts": Field("结构化作答最多尝试次数", 3, 1, 6),
    "research_seconds": Field("查证时间预算（秒）", 360.0, 30, 1800),
    "comparison_seconds": Field("同行查证时间预算（秒）", 300.0, 30, 900),
    "consult_seconds": Field("请顾问时额外时间预算（秒）", 420.0, 0, 1200),
    "searches": Field("查证提示的搜索次数上限", 10, 1, 30),
    "fast_seconds": Field("快速模型时间预算（秒）", 180.0, 15, 900),
    "deep_seconds": Field("深度模型时间预算（秒）", 600.0, 30, 1800),
    "buy_first_weight": Field("两档买入首档权重（%）", 60, 1, 99),
    "accumulate_first_weight": Field("三档分批首档权重（%）", 34, 1, 98),
    "expiry_notice_days": Field("期权到期提前提醒（天）", 3, 0, 30),
}
for grade, cap in zip("abcde", (10.0, 7.0, 4.0, 2.0, 1.0), strict=True):
    FIELDS[f"base_cap_{grade}_pct"] = Field(f"{grade.upper()} 级基础仓位上限（%）", cap, 0.5, 10)
# These limits are tied to authorization, security, or a calibrated judgment policy.
# They are visible to the reader and assistant but are never settings overrides.
FIXED = {
    "E4": (
        "行情基准和流式报价优先期",
        "统计基准为 SPY；可能用于计划判断的流式报价保持 90 秒优先期",
        "SPY is the analytics benchmark. Streamed quotes used by plan evaluation retain their 90s priority.",
    ),
    "P2": (
        "节点时间和授权触发边界",
        "不写时刻且无固定操作时间时按美东 15:30；迟到超过 6 小时不判定；每类条件步骤最多 6 个",
        "Date-only checkpoints default to 15:30 Eastern unless a reader schedule applies. "
        "No automated decision more than six hours late; six conditional steps per kind.",
    ),
    "E1": (
        "证据分页协议",
        "新闻目录每页 20 条；可继续翻页读取全文，不能读取本地文件或调用数据源",
        "News catalogs return twenty records per page. "
        "The run-local tool cannot read arbitrary files or query sources.",
    ),
    "E5": (
        "SEC 采集边界",
        "索引保留最近 400 件，正文摘录最多 100,000 字符；按表单和披露项目分类；来源节流保持不变",
        "Keep the latest 400 filings; excerpts up to 100,000 characters. "
        "Form and item classification and SEC pacing remain fixed.",
    ),
    "W1/W2/W4/W5/W6": (
        "模型提示词与结构约束",
        "写作详略、研究摘录和顾问口径可在模型 → 提示词调整；字段结构、出处格式和概率归一由程序验证",
        "Edit guidance for writing, evidence and advisors under Models → Prompts. "
        "Field structure, citation syntax and probability normalization are enforced by code.",
    ),
    "A3": (
        "研判限额豁免",
        "手动、讨论、计划及已解出计划节点的新闻",
        "Manual, discussion, plan and resolved plan-event jobs keep their quota exemptions.",
    ),
    "A6": (
        "发布核对安全规则",
        "问题数必须下降；有未解决问题不得换计划；超过 40 个变更字段按段标注",
        "Findings must decrease; unresolved findings block publication; change lists over 40 "
        "fields collapse by part.",
    ),
    "A7": (
        "后端协议续跑上限",
        "旧版服务器端搜索最多续跑 4 次；生产 OpenCodex 路径不使用该协议",
        "Legacy server-side search can resume four times; this protocol is not used by production OpenCodex.",
    ),
    "N2": (
        "Jev 旧闻识别校准",
        "72 小时；90 候选；15 条一组、深查 8 条；8 秒；匹配 0.60、重述 0.90；SEC 和 ≥85 分豁免",
        "72 hours; 90 candidates, 15 per batch and 8 detailed; 8 seconds; match 0.60, "
        "retelling 0.90; SEC and scores at least 85 are exempt.",
    ),
    "N3": (
        "Jev 初筛与置信校准",
        "焦点 0.20、重要度 1.5；初筛 6 秒、重试 30 秒、复查 600 秒；"
        "Jev 4 秒和并发 8；通用 0.8/0.9；文案 0.9/3 秒",
        "Focus 0.20, importance 1.5; screening 6s, retry 30s, revisit 600s; Jev 4s/8 "
        "concurrent; confidence/probability 0.8/0.9; prose 0.9/3s.",
    ),
    "E2": ("查证复用的证据覆盖阈值", "0.90", "0.90"),
    "E3": (
        "网页安全边界",
        "公开地址校验；3 MB 下载、100,000 字符模型输入；最多 5 次重定向",
        "Public addresses only; 3 MB download, 100,000 characters of model input, five redirects.",
    ),
    "E6": (
        "公共来源节流",
        "Google 间隔 1 秒，重试 10/30 秒，退避 60–900 秒；"
        "moomoo 每 30 秒 45 次，新闻间隔 2 秒、默认退避 60 秒",
        "Google spacing 1s, retries 10/30s, backoff 60–900s; moomoo 45 requests per 30s, news "
        "spacing 2s, default backoff 60s.",
    ),
    "R2": (
        "可持有性评分口径",
        "等级 80/65/50/35/0；公司的因素权重 25/25/10/20/20，缺值半分；基金和信托按持有的资产、产品结构、"
        "规模、波动与回撤计 30/30/20/20，产品结构另设评级上限：杠杆或反向为 E，单一无现金流资产、期货或"
        "互换、结构未核实最高 C，卖出期权、长期限债券、集中在一个行业最高 B",
        "Grade floors 80/65/50/35/0. Companies: factor weights 25/25/10/20/20, unknowns receive half "
        "credit. Funds and trusts: holdings, structure, size, volatility and drawdown at 30/30/20/20, "
        "with a grade ceiling by structure: E for leveraged or inverse; C at most for a single asset "
        "without cash flow, futures or swaps, or an unverified structure; B at most for option "
        "writing, long-dated bonds or holdings concentrated in one industry.",
    ),
    "R3": (
        "建议风控",
        "操纵风险模型和规则各占一半；≥70 或 E 级不建议买入；D 级改为分批；缺行情或不足 30 日时把握最多 50",
        "Equal model/rule manipulation weights; at least 70 or grade E blocks buying; grade D "
        "stages buys; conviction capped at 50 with missing or less than 30 sessions of data.",
    ),
    "P4": (
        "已有预授权的承接和结果优先级",
        "买入缩水至原权重的 80% 以下不承接；卖出、保护、不动、买入；前项未明不判后项",
        "Buy sizing below 80% of the original cannot inherit approval. Sell, protect, no "
        "action, buy; uncertainty blocks later outcomes.",
    ),
    "T1": (
        "交易确认和预授权边界",
        "确认 180 秒、旧价 20 分钟、离价 5%、重复 10 分钟；"
        "一次 4 单、每股 8 个预授权、有效 1–60 天、期权 7 天",
        "Confirmation 180s, stale quote 20m, off-market 5%, duplicate 10m; four orders per "
        "plan confirmation, eight standing per stock, 1–60 days, options up to seven days.",
    ),
    "T2": (
        "交易时段与报价要求",
        "盘前盘后模板 0.3%（确认时可改）；夜盘盘口 300 秒、时钟差 5 秒；"
        "盘前盘后轮询 60 秒、计划 30 秒，期权开盘后 5 分钟",
        "Extended-hours template 0.3% (editable at confirmation); overnight quote age 300s, "
        "clock slack 5s; extended checks 60s, plan checks 30s, options five minutes after open.",
    ),
    "T3": (
        "事件狙击和对账",
        "监测最长 14 天，判定时限 15–600 秒、默认 180 秒，报价 60 秒，核对清单 6 项。"
        "模型 75 秒，初判阈值 0.95，对账跟踪 100 天，每 300 秒复查。",
        "Disclosure monitoring up to 14 days. Assessment window 15–600s (default 180s), "
        "quotes 60s, six checks. Model 75s, initial assessment threshold 0.95. "
        "Reconciliation for 100 days, checked every 300s.",
    ),
    "O1": (
        "部署和提示词边界",
        "OpenCodex 默认 10100/10190；启动等 45 秒、发现缓存 60 秒；提示词最多 20,000 字符",
        "OpenCodex defaults to ports 10100/10190; 45s startup, 60s discovery cache; prompt "
        "limit 20,000 characters.",
    ),
    "W3/W7": (
        "计划结构及校验",
        "固定 a/b/c；指标节点须恰好两种结果；账户和行动冲突须核对；不能用提示词取消硬校验",
        "Stable a/b/c outcome keys; metric events require two outcomes; account and action "
        "conflicts must be checked. Prompts cannot disable validation.",
    ),
}

DEFAULTS = {key: field.default for key, field in FIELDS.items()}
TITLE = "研判与仓位高级设置"


def group(key: str) -> str:
    if key.startswith(
        ("base_cap", "volatile", "manipulation_f", "manipulation_factor", "minimum_cap", "stress_")
    ):
        return "仓位计算"
    if key.startswith(("checkpoint", "buy_", "accumulate_", "expiry_", "ticket_")):
        return "计划与票据"
    if key.startswith(
        ("draft_", "structured_", "assistant_", "discussion_", "retry_", "outage_")
    ) or key.endswith("_lanes"):
        return "模型、助理与重试"
    if (
        key.startswith(
            (
                "review_",
                "stale_",
                "anomaly_",
                "volume_",
                "triage_",
                "digest_",
                "cluster_",
                "news_poll",
                "newsflow_",
            )
        )
        or key.endswith("_importance")
        or key == "held_importance_bonus"
    ):
        return "触发与提醒"
    return "证据与数据"


def number(key: str, value: object) -> int | float:
    field = FIELDS[key]
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            value = None
    if (
        type(value) not in (int, float)
        or not field.low <= value <= field.high
        or not math.isfinite(value)
        or (type(field.default) is int and value != int(value))
    ):
        raise ValueError(
            wording.say("这项高级设置的数值超出允许范围：{label}", label=wording.say(field.label))
        )
    return type(field.default)(value)


def patch(current: dict, values: object) -> dict:
    if not isinstance(values, dict) or not values.keys() <= FIELDS.keys():
        raise ValueError(wording.say("含有未知的高级设置"))
    accepted = {key: number(key, value) for key, value in values.items()}
    merged = current | accepted
    caps = [merged[f"base_cap_{grade}_pct"] for grade in "abcde"]
    if caps != sorted(caps, reverse=True):
        raise ValueError(wording.say("基础仓位上限须从 A 到 E 依次不增"))
    if merged["overlay_income_min_days"] > merged["overlay_income_max_days"]:
        raise ValueError(wording.say("收租候选最短到期不能超过最长到期"))
    if merged["peer_min_count"] > merged["peer_max_count"]:
        raise ValueError(wording.say("同行最少数量不能超过最大候选数"))
    return accepted


def fixed() -> list[dict[str, str]]:
    return [
        {"id": key, "label": wording.say(label), "value": zh if wording.language() == wording.SOURCE else en}
        for key, (label, zh, en) in FIXED.items()
    ]
