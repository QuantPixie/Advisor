"""Which disclosure a plan asks about, and when it can be read. No trading authority here."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import Any

from ..util import MARKET_TZ

# These are issuer names, not portfolio rules. Use only the subject of a disclosure, never an
# incidental mention in a price instruction. New plans can name any listed issuer explicitly.
ISSUERS = {
    "MU": r"美光(?:科技)?|Micron(?: Technology)?",
    "SNDK": r"闪迪|SanDisk",
    "AAPL": r"苹果(?:公司)?|Apple",
    "GOOGL": r"谷歌|Alphabet\b|Google\b",
    "KLAC": r"科磊(?:公司)?|KLA\b",
    "LRCX": r"泛林(?:集团)?|Lam Research\b",
    "TSLA": r"特斯拉|Tesla",
    "NVDA": r"英伟达|NVIDIA",
    "WULF": r"TeraWulf",
}
REVIEW = r"复核|看盘|核对|核实|判断|复查|核价|review|check\b|decide"
IMMEDIATE = re.compile(r"(?:发布|公布|披露)后?(?:即|立即|马上)(?:核|查|判断)")
CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
DAY = re.compile(r"(?:(\d{4})[年-])?(\d{1,2})月(\d{1,2})日|(\d{4})-(\d{2})-(\d{2})")
ORDINAL = r"一二三四1234"
QUARTER = rf"(?:第?([{ORDINAL}])(?:财?季度|财季)|[Qq]([1-4]))"
FISCAL = re.compile(r"(?:FY)?(20\d\d|(?<=FY)\d\d)(?:财年|年)?(?:的)?" + QUARTER, re.I)


def subject(point: dict) -> str:
    return " ".join(point.get(k) or "" for k in ("what", "question", "when"))


def criteria(point: dict) -> str:
    return " ".join([subject(point), *(o.get("evidence") or "" for o in point.get("outcomes", ()))])


def issuer(point: dict, symbol: str) -> str:
    """Old plans may put another company's release under the stock affected by it."""
    explicit = str(point.get("issuer") or "").strip().upper()
    if re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", explicit):
        return explicit
    for key in ("what", "question"):
        text = (point.get(key) or "").strip()
        if re.match(r"^GOOG(?![a-zA-Z])(?!.{0,2}(?:与|或|和))", text, re.I):
            return "GOOG"
        for ticker, names in ISSUERS.items():
            if re.match(rf"^(?:{names}|{ticker}(?![a-zA-Z]))(?!.{{0,2}}(?:与|或|和))", text, re.I):
                if ticker == "GOOGL" and symbol == "GOOG" and not text.upper().startswith("GOOGL"):
                    return symbol
                return ticker
    return symbol


def fiscal_period(point: dict) -> str:
    period = str(point.get("fiscal_period") or "").strip().upper()
    if re.fullmatch(r"20\d\dQ[1-4]", period):
        return period
    for key in ("what", "when"):
        if match := FISCAL.search(re.sub(r"\s+", "", point.get(key) or "")):
            year, number, q = match.groups()
            return f"{2000 + int(year) % 100}Q{ORDINAL.index(number or q) % 4 + 1}"
    return ""


def closing(point: dict) -> bool:
    text = subject(point)
    if re.search(
        r"收盘价|收盘(?:检|确认|是否|高|低|跌|涨|不|超过)|正式收盘|official close|closing price", text, re.I
    ):
        return True
    if not point.get("check") and re.search(r"财报|业绩|earnings|results|成交情况", text, re.I):
        return False
    return bool(re.search(r"收盘后|收盘时|after (?:the )?close", text, re.I))


def kind(point: dict) -> str:
    """Route evidence by the question, never by a trading instruction in an outcome."""
    text = subject(point)
    # The next earnings release is often a deadline for a *different* disclosure.
    # In particular a restatement is a filing, not fresh quarterly results.
    if re.search(r"不(?:必)?等(?:待)?[^。；]{0,12}财报", text) and re.search(
        r"正式更新|正式披露|正式公告|披露|监管文件", text
    ):
        return "filing"
    if re.search(
        r"租赁|付款表|lease payment|财报重述|财务报表重述|restatement|non.reliance|4\.02\b",
        point.get("what", ""),
        re.I,
    ):
        return "filing"
    for name, pattern in (
        ("pce", r"\bPCE\b|核心PCE|PCE物价|个人收入与支出|personal consumption expenditures"),
        ("cpi", r"CPI|消费(?:者)?物价指数|consumer price index"),
        ("jobs", r"非农|失业率|就业报告|nonfarm|employment situation"),
        ("minutes", r"(?:FOMC|美联储|议息).*?(?:纪要|记录|minutes)"),
        ("fed", r"FOMC|议息|联邦基金利率|点阵图"),
        ("court", r"法院|裁定|禁令|诉讼|court order|injunction"),
        ("flows", r"净流[入出]|净申赎|净赎回|fund flows?"),
        ("holdings", r"前(?:十|1[0〇])大(?:重仓|持仓|成分)|top (?:ten|10) holdings"),
        (
            "earnings",
            r"财报|业绩稿|业绩发布|业绩说明会|业绩公告|季度业绩|季度收入|电话会|earnings|"
            r"\b(?:financial|quarterly|annual|full[- ]year|Q[1-4]) results\b",
        ),
        (
            "filing",
            r"公告|披露|公开文章|8-K|10-[KQ]|季报|年报|合同|协议|招股|申报|增发|SEC\b|注册文件|正式变更|prospectus|filing",
        ),
        (
            "news",
            r"新闻|新闻稿|监管批准|产品发布|正式表态|官方声明|审批结果|独立证据|独立报道|"
            r"多家媒体|交叉证实|press release|regulatory approval|independent confirmation",
        ),
    ):
        if re.search(pattern, text, re.I):
            return name
    return "close" if closing(point) else ""


def qualifying_filing(point: dict, doc: dict) -> bool:
    """Find an undated event only on the requested form or an explicit subject in the issuer text."""
    source = point.get("source") or {}
    form = source.get("form")
    if form and form != doc.get("form"):
        return False
    if source.get("period") and source["period"] != doc.get("report_date"):
        return False
    tests = (
        (r"重述|不可再依赖|restatement|non.reliance", r"\brestat(?:e|ed|ement)|non.reliance|no longer rely"),
        (r"租赁|付款表", r"\blease(?:s|d)?\b.{0,180}\b(?:payments?|obligations?|rent|maturit\w+)\b"),
        (
            r"跟踪目标|杠杆|基金结构|持有方式",
            r"change.{0,75}(?:benchmark|investment objective|index|leverage)",
        ),
        (
            r"增发|融资|发行新股|equity offering",
            r"\b(?:at.the.market|public offering|registered direct|issuance of (?:common|ordinary) shares)\b",
        ),
        (
            r"融资|担保|利息补偿|financing|guarantee",
            r"\b(?:financing|(?:loan|debt|credit) facilit\w+|(?:loan|financial|corporate|payment) "
            r"guarantee\w*|interest (?:expense )?(?:compensation|reimbursement|subsid\w+))\b",
        ),
        (
            r"电池|进口成本|batter(?:y|ies)",
            r"\bbatter(?:y|ies)\b.{0,120}\b(?:supply|imports?|tariffs?|margins?|costs?)\b"
            r"|\b(?:suppl\w+|imports?|tariffs?|margins?|costs?)\b.{0,120}\bbatter(?:y|ies)\b",
        ),
        (
            r"辅助驾驶|自动驾驶|无人驾驶|停运|系统缺陷|self.driving|robotaxi",
            r"\b(?:FSD|self.driving|autonomous|robotaxis?|autopilot)\b.{0,140}"
            r"\b(?:approv\w+|operat\w+|suspend\w*|suspension|halt\w*|permit\w*|recall\w*|defects?|safety)\b"
            r"|\b(?:approv\w+|suspend\w*|suspension|halt\w*|recall\w*|defects?|safety)\b.{0,140}"
            r"\b(?:FSD|self.driving|autonomous|robotaxis?|autopilot)\b",
        ),
        (r"强平|清算|强制卖出", r"liquidat(?:ion|ed)|forced sale"),
        (r"长期协议|长协|合同|租约", r"\b(?:agreement|contract|lease)\b"),
        (
            r"建设|投产|项目",
            r"construction|commissioning|operational milestone|commercial operation"
            r"|(?:capacity|project|delivery).{0,100}(?:delay|financ|shortage|constrain)",
        ),
        (
            r"市场份额|市场占有率|竞争地位|market share",
            r"\b(?:market share|competitive position|share of (?:the )?market)\b",
        ),
        (r"收购|合并", r"\b(?:merger|acqui\w+)\b"),
    )
    patterns = [p for key, p in tests if re.search(key, subject(point), re.I)]
    if patterns:
        text = re.sub(r"\s+", " ", doc["text"])
        return any(re.search(p, text, re.I) for p in patterns)
    return bool(form and form in {"8-K", "10-Q", "10-K"})


def missing_flow_rule(point: dict, symbol: str) -> bool:
    """A specific, timed no-buy fallback. An empty response is never a measured net outflow."""
    outcomes = point.get("outcomes") or ()
    if len(outcomes) != 2 or not point.get("at") or kind(point) != "flows" or issuer(point, symbol) != symbol:
        return False
    first, second = [re.sub(r"\s+", "", o.get("evidence") or "") for o in outcomes]
    when = re.sub(r"\s+", "", point.get("when") or "")
    action = re.sub(r"\s+", "", outcomes[0].get("then") or "")
    return bool(
        re.search(
            r"(?:本次|当次)(?:检查|核对|复核)时(?:数据)?缺报(?:就|即|则)(?:结束|放弃|暂停|暂缓|停止|不启动)",
            when,
        )
        and re.search(
            r"(?:^|[，,])或(?:本次|当次)(?:检查|核对|复核)时(?:任一天)?数据缺报(?:、无法确认)?(?:[，,]或|[。.]?$)",
            first,
        )
        and not re.search(r"除非|仅当|同时|前提|并且|但是|仍然|不算", first)
        and re.search(r"空仓|不挂买单|不买入|暂不买|结束.{0,10}试买", action)
        and not re.search(r"卖出|平仓|减仓|撤单|撤销|反手|加仓|改价", action)
        and re.search(rf"(?<![A-Za-z]){re.escape(symbol)}(?![A-Za-z])", first)
        and re.search(rf"(?<![A-Za-z]){re.escape(symbol)}(?![A-Za-z])", second)
        and "净流量" in first
        and "净流量" in second
    )


def review_time(
    point: dict[str, Any], original: datetime | None, *, written: datetime | None = None
) -> datetime | None:
    """Keep the release and decision distinct, including on unmodified, older plans.

    Only unambiguous, explicit review language can defer a stored time. A speculative day in
    a sentence does not give an undated event a clock. All plan clocks use New York time.
    """
    structured = False
    if point.get("review_at"):
        try:
            moment = datetime.strptime(point["review_at"], "%Y-%m-%d %H:%M").replace(tzinfo=MARKET_TZ)
        except (TypeError, ValueError):
            pass
        else:
            if not original or moment >= original:
                original = moment
                structured = True
    when = re.sub(r"\s+", "", point.get("when") or "").replace("：", ":")
    undated = original is None
    if undated:
        if (
            written is None
            or not DAY.search(when)
            or re.search("暂估|预计|暂列|未确认|可能|估计|或[0-9]", when)
        ):
            return None
        original = written
    local = original.astimezone(MARKET_TZ)
    if not structured and not re.search(r"北京时间|美西|伦敦时间|(?:UTC|GMT|PST|PDT)\b", when, re.I):
        for match in CLOCK.finditer(when):
            before, after = when[: match.start()], when[match.end() :]
            if not re.match(r"(?:读者|再|时|左右|由读者|在)?(?:人工|手动)?(?:" + REVIEW + r")", after, re.I):
                continue
            day = local.date()
            if undated and not DAY.search(before):
                continue
            if re.search(r"(?:次日|第二天|翌日)(?:美东(?:时间)?)?$", before):
                day += timedelta(days=1)
            elif not re.search(r"(?:当天|当日|同日|今天)(?:美东(?:时间)?)?$", before):
                dates = list(DAY.finditer(before))
                if not dates or not re.fullmatch(
                    r"(?:的|美东(?:时间)?|盘中|ET)*", before[dates[-1].end() :], re.I
                ):
                    continue
                y, m, d, iy, im, id_ = dates[-1].groups()
                year = int(y or iy or day.year)
                month = int(m or im)
                if not (y or iy) and day.month == 12 and month == 1:
                    year += 1
                try:
                    day = date(year, month, int(d or id_))
                except ValueError:
                    continue
            candidate = datetime.combine(day, time(int(match[1]), int(match[2])), MARKET_TZ)
            if local <= candidate <= local + timedelta(days=14):
                local = candidate
    if undated and local == original:
        return None
    if (
        (
            closing(point)
            or re.search(r"收盘后(?:复核|判断|核对)|after (?:the )?close", when, re.I)
            or ("收盘" in when and "买单" in subject(point) and "成交" in subject(point))
        )
        and local.time() < time(16, 5)
        and not re.search(r"前[一日]|昨日|上个交易日", when)
    ):
        local = datetime.combine(local.date(), time(16, 5), MARKET_TZ)
    return max(original, local)


def _review_clock(when: str) -> time | None:
    clock = next(
        (
            m
            for m in CLOCK.finditer(when)
            if re.match(
                r"(?:ET)?(?:读者|再|时|左右|由读者|在)?(?:人工|手动)?(?:" + REVIEW + r")",
                when[m.end() :],
                re.I,
            )
            or re.search(r"(?:" + REVIEW + r")(?:at|于|在)?(?:美东(?:时间)?)?$", when[: m.start()], re.I)
        ),
        None,
    )
    return time(int(clock[1]), int(clock[2])) if clock else None


def publication_session(point: dict) -> tuple[time | None, bool, bool] | None:
    """An explicit exchange session, optional clock, and whether to wait for the next date.

    A later trade has no say over when a report can first be read. Restrict this to
    undated results. A signed event and an explicit review appointment keep their clocks.
    """
    when = re.sub(r"\s+", "", point.get("when") or "").replace("：", ":")
    if (
        kind(point) != "earnings"
        or IMMEDIATE.search(when)
        or re.search(r"北京时间|美西|伦敦时间|UTC|GMT|PST|PDT", when, re.I)
    ):
        return None
    later = bool(re.search(r"(?:首个|第一个|下一(?:个)?)交易日|次日|第二天|翌日", when))
    before = "开盘前" in when
    clock = _review_clock(when)
    if not (
        later
        or before
        or re.search(r"首个(?:可操作的?)?(?:正常)?交易(?:日|时段)|可交易时段", when)
        or (clock and re.search(r"下一次|(?:第一个|首个)可操作", when))
    ):
        return None
    return clock or (time(9) if before else None), later, before


def after_publication(point: dict, published: datetime) -> datetime:
    """Earliest review after a real disclosure for an event with no reliable calendar date."""
    when = re.sub(r"\s+", "", point.get("when") or "").replace("：", ":")
    local = published.astimezone(MARKET_TZ)
    if IMMEDIATE.search(when) or re.search(r"北京时间|美西|伦敦时间|UTC|GMT|PST|PDT", when, re.I):
        return local
    clock = _review_clock(when)
    later = re.search(r"首个(?:可操作)?交易日|第一个交易日|下一交易日|次日|第二天|翌日", when)
    if not clock and "开盘前" not in when and not later:
        return local
    at = clock or (time(9) if "开盘前" in when else local.time())
    first = datetime.combine(local.date(), at, MARKET_TZ)
    if first < local or later:
        first += timedelta(days=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    return first
