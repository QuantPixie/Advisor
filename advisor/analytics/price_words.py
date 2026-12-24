"""How a plan words a price that only brings the reader a question.

``read`` finds the price a question of the plan turns on where that is said without a doubt: one
figure, one side of it, the stock's own quote or its close, at no other time and in no other shape
than one reading shows.

Every word beside the price is looked at, because a word that is not known here may be one more
condition. Said of a price that is the stock's own beyond question, or after it, that condition is
left to the reader, who is told so (``Reading.partial``). Anywhere else it may say which price is
meant. Then nothing is read, and the page goes on telling the reader that this price is theirs to watch.

Nothing here answers a question, and no price here is ever an order's.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple

from . import checkpoints

# How plans word a day of trading, an outcome of another event that has not come, and a price.
SESSION = r"(?:美股|美国)?(?:正常|常规)?交易日"
EACH = rf"每(?:一?个?{SESSION}|[日天])"
NEXT = rf"(?m:^)[从自]?(?:次日|[下次]一?个?{SESSION})(?:起|开始)"
TRANCHE = r"第[一二三四五六\d]+[档批笔]"
REF = r"[ce]\d+\.[abc]"
_LABEL = r"[^，。；、（）\dA-Za-z未没不仅若且除或和与及并]{1,12}"
_ONE = rf"(?:事件)?{REF}(?:（{_LABEL}）)?"
_REFS = rf"{_ONE}(?:(?:以及|[、，,/或和与及])+{_ONE})*(?:中的?任[一何][项个]?)?"
_NAMED = rf"{_LABEL}（{REF}）"
_COME = r"被?(?:触发|出现|发生|成立|确认|证实)"
_NOT = rf"[尚并还仍均都]*(?:未|没有?){_COME}"
_DID = rf"(?:任一)?(?:已经?)?{_COME}"
ABSENT = re.compile(
    rf"{_NOT}(?:{_REFS}|{_NAMED}(?:[、或和与及]+{_NAMED})*)|{_REFS}{_NOT}前?|"
    rf"(?:除非|直到){_REFS}{_DID}(?:为止)?(?:[，,]?否则)?(?![时后]|\W*(?:[才再则就]|否则))|"
    rf"{_REFS}{_DID}(?:前|后?[，,]?[则就即]?(?:停止|失效))"
)
QUOTED = r"(?:报价|现价|股价|价格)"
LINE = r"均线|前高|前低|支撑|阻力|压力位"
SUM = r"(?:\d{1,3}(?:,\d{3})+|\d{1,6})(?:\.\d{1,4})?"
# Giving shares up is a question for somebody who holds them.
EXIT = re.compile(r"退出|清仓|[减平]仓|减持|卖出|止盈|止损|兑现|离场|了结|落袋")

FIGURE = re.compile(rf"(?<![\d.,])(?:[$＄]{SUM}(?:美元|美金|USD|(?![\d.,]*[\d亿万]))|{SUM}(?:美元|美金|USD))")
# Which side of a figure is meant is read off the words next to it, the longer ones first.
_SIDES = {
    "≤": r"(?:触及|达到|等于|[跌降][至到])或(?:跌破|低于)|(?:跌破|低于)或(?:触及|达到)|不高于|不超过|"
    r"(?:低于|小于)[或/及]?等于|(?:回落|回调|下跌|下探|[跌降])回?[至到]|≤",
    "≥": r"(?:触及|达到|等于|[涨升][至到])或(?:超过|突破|高于|站上)|(?:突破|超过|高于)或(?:触及|达到)|不低于|"
    r"(?:高于|大于)[或/及]?等于|(?:反弹|回升|上涨|[涨升])回?[至到]|≥",
    "<": r"[跌击下]破|跌穿|失守|低于|小于|<",
    ">": r"突破|[涨升上]破|站上|超过|高于|大于|>",
}
_OPPOSITE = {"≤": ">", "≥": "<", "<": "≥", ">": "≤", "": ""}
_BOUND = re.compile(
    r"(?P<too>[或及])?以(?P<than>[上下])|[或及]更(?P<more>[高低])|[之的]?(?P<beyond>[上下])方|之(?P<over>[上下])|"
    r"被?(?P<lost>失守|[跌击]破|跌穿)|被?(?P<won>突破|[涨升]破|站上)"
)
# What a plan calls such a price, right before its figure or after it. An average moves, so it is none.
_KIND = (
    r"关键|重要|主要|强|心理|整数|[长中短近前]期|近日|年内|本轮|\d+周|技术|平均|持仓|买入|首次|第一|风险|防守|"
    r"止[损盈]|退出|减仓|复核|触发|警戒|目标|发行"
)
_SPOT = r"前[高低]|[高低]点|成本|关口|大关|支撑|阻力|压力|防线|底线|红线|平台|价[位格]?|位置|水平|[线位]"
_CALLED = rf"(?:的|这一?个?|该|每股)?(?:(?:{_KIND})*(?:{_SPOT})+)?"
_THIS = re.compile(
    r"(?:该|此|上述|前述|这一?[个条]?)(?:关键|支撑|阻力|退出|止[损盈]|警戒|复核|触发)*(?:价位|关口|水平|[线位])"
)
_MANNER = r"有效|放量|缩量|明显|大幅|快速|急速"  # how it goes through its line, which no reading shows
_ONCE = r"(?:首[次笔批档]|第一[次笔批档]|任[一何意][笔批]?|至少一[笔批])"
_BOUGHT = (
    rf"(?:本?计划)?(?:已有?)?{_ONCE}?(?:买入|建仓|开仓|入场|买单)(?:已?成交|完成)?[之以]?后|"
    r"(?:(?<=[首一][笔批档次])|(?<!\w))已?成交[之以]?后|"
    r"持(?:仓|股|有(?:正股|股票|该股|基金|仓位|头寸)?)(?:期间|[时后])|"
    r"(?:本?计划)?已有(?:买入成交|买入|成交|持仓|持股)|(?:本?计划)?已(?:买入|建仓)(?:成交)?(?:且|时)?"
)
_EMPTY = re.compile(
    r"(?:空仓|(?:没有|无|未)(?:持[仓股有]|买入|建仓|成交)|(?:买入|建仓|成交|持[仓股有])之?前)"
    r"(?:[时则就前]|期间|的话|状态)*(?:不|无[需须]|跳过|停止|暂停)"
)
_STOCKS = r"该股|[正本]股|[该本](?:ETF|基金)"  # the plan's own, without a doubt (``_plain``)
_QUOTES = (
    rf"{_BOUGHT}|{_STOCKS}|股价|{EACH}|{SESSION}|{QUOTED}|收盘(?:价格?)?|成交价格?|最终|最新|正式|官方|正常|常规|盘中|日[内线]|"
    r"触及|交易时段|时段|交易所|纽交所|纳斯达克|美股|美东(?:时间)?|ETF|基金|股票|所持|持仓|首[次个]|再次|重新|任[一何意]|"
    r"一旦|只要|如果|是否|能否|已经|严格"
)
_OWN = "|".join(
    rf"""
    {_QUOTES} 系统 账户 人工 自动 券商 行情 数据 核[实对价] 确认 检查 [读看收]到 读取 取得 显示 记录 公布
    出现 触发 [某若如已当该本此又仍的在位处于由经以日天个后时且则]
    """.split()
)
# Words around such a price that set no condition of their own: who looks and who decides, what is held,
# what one does about it, and when. Single characters come last, so that they split no longer word.
_SHARES = r"(?:[一二两三四五六七八九]成(?!交)|[二三四五]分之[一二三四]|一半|半[仓数]|减半)"
_SALES = r"退出|全退|清[仓空]|[减平]仓|减[持少]|平掉|卖[出掉]|出售|止[盈损]|兑现|离场|了结|落袋"
_BUYS = r"买[入进回]|[加建开补]仓|增持|追加|抄底|接回|[进入]场"
_ORDERS = r"买入?单|卖出?单|挂单|订单|委托|[市限]价单"
_SAID = "|".join(
    rf"""
    {_QUOTES} {_SHARES} {_SALES} {_BUYS} {_ORDERS} {checkpoints.CLOCK.pattern} {NEXT} {_THIS.pattern} \d+股
    ET(?![A-Za-z]) 下单 不再?[买卖] 考虑 分批
    系统 账户 读者 用户 本人 人工 手动 自动 券商端? 经纪商 服务 助手 平台 程序 卡片 页面 点击 核[实对价查验]
    查[验看] 复核 检查 审[核批] 检视 评估 判[断定] 认定 确[认定] 明确 决[定策] 选[择定] [回答]复 回应 批准
    同意 预?授权 提[交醒示问] 发[起出布] 下达 启动 进入 触[发线价] 到[价线点] 记录 通知 [询征]问 征询 等待
    [收得看]到 取得 出现 完成 处[理置] 持续 跟踪 监测 观察 盯[盘价] 读取 公布 产生 更新 生效 [失有]效 拒绝
    不算 计算 依据 作为 为准 视为 执行 操作 应对 行动 安排 要求 指令 动作 结果 意见 答案 不?成立 单独 另行
    一次性 逐[笔项日] 一[并起] 直接 针对 对于 关于 适用 规定 约定 限定 指定 期限 范围 理由 原因 [无不]论
    重复 补挂 余额 尚[未无] 仍未 没有 空仓 实际 现有 当前 目前 届时 剩余 余下 其余 全部 所有 全数 部分 多少
    未受 保护 对冲 状态 持[仓股有] 仓位 头寸 底仓 余仓 股[份数] 数量 比例 份额 在途 成交 回执 期权 看[跌涨]
    认[沽购] 合约 资金 利润 收益 浮盈 风险 敞口 计划 方案 步骤 预案 撤[销单回掉下] 取消 停止 暂停 暂缓 暂不
    推迟 继续 保留 维持 留[着下] 锁定 调整 收紧 放宽 [上下]移 [转改][为用] 换成 恢复 不变 下一?个?交易日
    各个?交易日 下一?次 [次当本今即同]日 当天 每晚 开盘 可操作 可交易 时间 随后 然后 后续 立[即刻] 马上 尽快
    及时 当[场时次] 本[次轮] 此次 每次 第一[次笔批档] 首[笔批档] 期间 过程 情况 最后 可否 [应要]否 要不要
    还是 如何 怎[样么] 什么 何时 低于 [高小大]于 等于 达到 跌[破至到] 突破
    [的了在于由对将把被从起至到向给与和及或并且而但则即就便才再又仍还也均都各每其该本此这那是否为以按可能会需须应请让使已未受]
    [不无仅只时等内里中个次一全项份笔批日天所先吗呢后你我某若如当位处看]
    """.split()
)
# How a plan names an event: 关键支撑失守, 200 日均线下方的退出线.
_TITLES = "|".join(
    r"""
    观察 检查 复核 判断 决策 退出 止[损盈] 风险 风控 警戒 预警 防守 关键 重要 核心 [长中短]期 技术 心理 整数
    成本 目标 触发 支撑 阻力 压力 前[高低] [高低]点 \d+日(?:移动)?(?:平均线|均线) 均线 破位 [上下]破
    跌[破穿] 失守 突破 [上下][方行跌涨] 回[落调升] 反弹 [深大急]跌 [走转][弱强] 情[形景] 预案 问题 事件 节点
    时点 到[价达位] 触价 防线 底线 红线 关口 价[位格]? 位置 水平 [考检]验 条件 [前近]期 年内 [一今]年 [买卖]点
    """.split()
)
_TITLED = rf"{_TITLES}|{_SAID}|[点位线档关区]"
# Things with a price of their own, or a figure that is none.
_OTHERS = re.compile(
    r"油|[金银铜煤]价|黄金|天然气|指数?|纳指|标普|道指|罗素|大盘|板块|行业|币|汇率|利率|收益率|[国美]债|期货|现货|合约|"
    r"同行|对手|供应商|竞品|每股|市值|估值|营收|售价|价差|运价"
)
_NAMES = re.compile(
    "|".join(
        [
            *checkpoints.ISSUERS.values(),
            *"""
            台积电 博通 英特尔 高通 微软 亚马逊 三星(?:电子)? (?:SK)?海力士 阿斯麦 超微 甲骨文 奈飞 脸书
            戴尔 西部数据 希捷 铠侠 应用材料 阿里(?:巴巴)? 腾讯 百度 京东 拼多多 布伦特(?:原油)? 原油 黄金
            白银 指数 纳指 标普 道指 罗素 大盘
            """.split(),
        ]
    )
)
_ITS_PRICE = re.compile(rf"{_STOCKS}|股价|收盘|{QUOTED}|成交价|盘中")
_A_PRICE = re.compile(rf"(?:的|正式|官方|最新|实时|市场|行情|当[日天]|盘中)*(?:{QUOTED}|收盘价|成交价)")
_PART = rf"(?:{_SALES}|{_BUYS}|持仓|仓位|股数)的?\d+(?:\.\d+)?[%％]"  # how much, right after a deed
_AVERAGE = r"\d+日(?:移动)?(?:平均[线价]?|均[线价])"
# A part that begins like a condition is one, unless it is on what the reader says or on the price.
_IF = re.compile(
    r"[但而且并]?(?:除非|只要|只有|仅[在当限]|若是?|如果|如(?=读者|未|已|有)|倘若|假如|一旦|当(?![日天时前地次]))"
    r"(?!(?:当[日天次]|本次|此次)?[由经在]?(?:[得收]到)?(?:系统|账户|读者|用户|人工|本人|你)*(?:仍|尚|还|已经?|均|都)*"
    r"(?:未|没有?|不)?(?:明确|及时|最终|书面|提前)*"
    r"(?:触[及发价线]|到价|达到|确认|选择|决定|[回答]复|同意|批准|拒绝|授权|核[对实价]|复核))"
)
# One tranche of several, or all of them: a number of shares held does not tell which were bought.
_WHICH = re.compile(r"第[二三四五六2-6][批笔档次]|两[批笔档次]|全部(?:买入|成交)|[均都]已?成交")
_LINES = re.compile(rf"{LINE}|[高低]点")
# What the account holds or has done, which a price does not show.
_STATE = re.compile(
    rf"(?:没有?|无(?![需须论])|存在|(?<!继续)持有|(?<!没)有(?!效))[^，。；、]{{0,6}}"
    rf"(?:{_ORDERS}|期权|看[跌涨]|认[沽购]|保护|对冲|资金)|"
    rf"(?:尚?未|没有?|已经?|曾|刚|完成)(?:全部|部分|首次|再次|提前|执行|实际|成功|完成|被)*(?:{_SALES}|{_BUYS}|撤[销单])|"
    rf"(?:{_SALES}|{_BUYS}|撤[销单])(?:已|后|完成|之后)"
)
_AFTER = (
    rf"{_BOUGHT}|(?:收盘(?:价格?)?|{checkpoints.CLOCK.pattern}(?:ET)?|开盘|到价|触及|触[发价线]|[跌涨升][破至到]|突破|站上|"
    r"复核|核[对实查价验]|回执|确认|检查|判断|同意|批准|授权|[回答]复|选[择定]|决定|提[醒交示]|通知|询问|处理|出现|"
    r"(?:复核|核[对实]|检查|确认)完成|美元|美金|USD|以[上下]|[上下]方)[之以]?后|"
    r"收盘(?:价格?)?(?:正式)?(?:公布|发布|产生)[之以]?后|计划(?:更新|保存|生效|发布)后|(?<!\w)[之以]后|[此随今其然最]后|后续"
)
# A shape of the price, or a time of it, that one quote or close does not show.
_SHAPE = re.compile(
    r"连[续跌涨]|持续(?!监测|跟踪|核|盯|关注|观察|有效)|附近|左右|大约|约(?=[\d$＄])|一线|一带|上下|区间|之间|"
    r"[涨跌振]幅|[%％]|收[回复]|守住|站[稳住]|企稳|回[踩抽]|(?:回[落调升]|反弹)(?!回?[至到])|"
    r"(?<![收开])盘前|(?<!收)盘后|夜盘|隔夜|竞价|开盘价|前收盘|跳空|[高低]开|开在|最[高低]价|均价|"
    r"开盘(?![之以]?后|前|[^，。；]{0,4}(?:卖|退出|清仓|减仓|买|处理|执行|提交|下单|[回答]复))|"
    r"昨[日天]|前一?个?交易日|上一?个?交易日|(?:[次隔]日|下一?个?交易日)(?:的|正式)*收盘|"
    r"[\d一二两三四五六七八九十半]个?(?:分钟|小时|[日天周月年]内|交易日内)|\d{1,2}[点時]|"
    r"周[一二三四五末线]|星期|月线|每个?[周月季年]|[月季周年][底末初]|[上下]午|午[前后间]|[早尾]盘|"
    r"新[高低]|以来|累计|\d月|\d日|\d年|\d{4}[-/]\d"
)
_AT_CLOSE = re.compile(
    r"收盘(?:价格?)?(?:正式)?(?:公布|发布|产生)?[之以]?[后时即]?(?:再|由|即)*(?:人工|手动|系统|自动)*"
    r"(?:核[对实查价]|检查|复核|判断|确认)"
)
# The hours of the session, when to act and at what price to sell: none says which price is meant.
_SOON = r"(?:[次当同]日|当天|下一?个?交易日)?"
_HOURS = re.compile(
    rf"开盘(?:后|起)?(?:至|到)收盘前?|{_SOON}(?:收盘|开盘)前"
    r"(?=[^，。；]{0,12}(?:[回答]复|决定|处理|选择|提交|执行|操作|下单|批准|同意|确认|卖|退出|清仓|减仓|买))|"
    rf"[按以用]{_SOON}的?(?:开盘价?|收盘价?|[市限]价单?)(?=[^，。；]{{0,6}}(?:卖|退出|清仓|[减平]仓|减持|下单|离场))"
)
# What the plan says does not count (盘中跌破不算), and what it says of the other side of the price.
_VOID = re.compile(
    r"[均都也]?(?:一律)?(?:不算数?|不计入?|不作数|无效|"
    r"不(?:能|可|得)?(?:作为|构成|视为|触发|启动|代替|替代)[^，。；]{0,8})$"
)
_FLEETING = r"盘[中前后]|夜盘|短暂|瞬[间时]|临时|一度|曾经?|单纯|只有|跌[破穿]|突破"
_OTHERWISE = re.compile(
    rf"(?:{FIGURE.pattern}|{_THIS.pattern})(?:〔含〕)?(?:{_BOUND.pattern})?(?:[时则就即便仍]|的话)*"
    r"(?:继续|维持|保持|按|原计划|原[定有]|计划|安排|不(?:触发|启动|复核|处理|操作|提醒|动|变|退出|卖出)|"
    r"无[需须](?:操作|处理|复核|提醒)?|观察|持[有仓股]|等待|核[价对]|监测|跟踪|现状|执行|进行)+$"
)
_HOLDS = re.compile(rf"{EXIT.pattern}|{_SALES}|持[仓股有]|仓位|头寸|底仓")
_ENTRY = re.compile(r"买入|[加建补]仓|追加|抄底|接回|[进入]场")
_CALLED_OFF = re.compile(
    r"(?:(?:停止|暂停|取消|撤[销掉下回]|放弃|终止|结束)(?:后续|[^，。；、并且而后则就即转改再]){0,8}?|"
    rf"不再?(?:考虑|打算|安排|进行|执行|继续|剩余|后续|全部|所有|未成交|任何|已有|原有|新的?|的|{TRANCHE})*)"
    rf"(?:{_ENTRY.pattern})单?"
)
_HEDGED = re.compile(r"买入[^，。；]{0,6}(?:看跌|认沽|保护|对冲)")


class Reading(NamedTuple):
    """A price that brings the reader the question. ``held``: only while they hold shares."""

    op: str
    value: float
    basis: str  # touch, close
    clock: str
    unless: tuple[str, ...]  # outcomes of other events that end the question
    next_session: bool  # from the session after the plan's own
    held: bool
    partial: tuple[str, ...]  # the parts with other conditions beside the price, theirs to look at


class _Priced(NamedTuple):
    """A part of the question with its price: the side that counts, the words before the figure,
    whether that price is a close, whether nothing else beside it is asked for, and whether the figure
    itself is said not to count."""

    side: str
    lead: str
    closing: bool
    alone: bool
    strict: bool


def _plain(text: str, names: str) -> str:
    """A field of the plan as it is read here: no spaces, quotes or sources, the plan's own stock under
    one name, and a figure without what the plan calls it in brackets."""
    text = re.sub(r"\[[^\]]*\]|[\s“”‘’\"'「」『』《》]", "", text)
    text = re.sub(r"[<＜][=＝]", "≤", re.sub(r"[>＞][=＝]", "≥", text.replace("：", ":")))
    text = text.replace("＜", "<").replace("＞", ">")
    text = re.sub(rf"(?<![A-Za-z\d:])(?:{names})(?![A-Za-z])", "该股", text)
    figure = FIGURE.pattern
    text = re.sub(rf"[（(]包?含(?:本数|等于|该价位?|{figure})?[）)]", "〔含〕", text)
    text = re.sub(rf"({figure})(?:/股|每股)?(?:[（(](?:即|也是|约?为)?{_CALLED}[）)])?", r"\1", text)
    return re.sub(r"(?<![回吸接])收[于在报](?=[$＄\d])", "收盘价", text)


def _times(text: str) -> set[str]:
    return {f"{int(found[1]):02}:{found[2]}" for found in checkpoints.CLOCK.finditer(text)}


def _known(text: str, words: str) -> bool:
    return not re.search(r"\w", re.sub(words, " ", text))


def _clauses(text: str) -> list[str]:
    """Its parts, less those that say what does not count."""
    found = []
    for clause in re.split(r"[，。；;？！?!\n（）()]|,(?!\d)", text):
        cut = _VOID.sub("", clause)
        if clause and (cut == clause or not _known(FIGURE.sub(" ", cut), rf"{_FLEETING}|{_SAID}")):
            found.append(clause)
    return found


def _aside(clause: str, title: bool = False) -> bool:
    """Whether a part of the question beside its price sets no condition of its own."""
    clause = _HOURS.sub(" ", clause)
    if _EMPTY.match(clause):
        return True
    rest = _CALLED_OFF.sub(" ", re.sub(_BOUGHT, " ", clause))
    rest = re.sub(rf"((?:{_ENTRY.pattern})){TRANCHE}$", r"\1", rest)  # what is asked, of no tranche held
    if _IF.match(clause) or _WHICH.search(rest) or _STATE.search(rest):
        return False
    if (_LINES.search(_THIS.sub(" ", rest)) and not title) or "后" in re.sub(_AFTER, " ", clause):
        return False
    return _known(re.sub(_PART, " ", rest), _TITLED if title else _SAID)


def _elsewhere(title: str) -> bool:
    """Whether an event may be named after another thing with a price: it says so, or has a word that is
    not known here before any on the stock or its price, or set apart from it (博通收盘预警, 预警：博通)."""
    unknown = re.search(r"\w", re.sub(_TITLED, lambda known: " " * len(known[0]), title))
    if _OTHERS.search(title) or _NAMES.search(title):
        return True
    own = _ITS_PRICE.search(title)
    return bool(
        unknown
        and (not own or unknown.start() < own.start() or re.search(r"[:—–-]$", title[: unknown.start()]))
    )


def _of_another(clause: str) -> bool:
    """Whether a part without a figure has the price of something else looked at: a name, or a word that
    is not known here, right before a price (核对博通股价), or nothing but a name (以博通为准)."""
    masked = re.sub(rf"{_SAID}|{_OWN}", lambda known: " " * len(known[0]), clause)
    prices, names = (list(words.finditer(clause)) for words in (_A_PRICE, _NAMES))
    ends = {name.end() for name in names}
    if any(price.start() in ends or re.search(r"\w$", masked[: price.start()]) for price in prices):
        return True
    alone = not prices or any(clause.startswith("为准", end) for end in ends)
    return bool(names) and alone and _aside(_NAMES.sub(" ", clause))


def _priced(clause: str, title: bool = False, shown: bool = False) -> _Priced | None:
    """What a part with a figure says of it. ``shown``: it is what proves an outcome, which may be that
    the price did not come. None where it is not said beyond doubt."""
    figures = list(FIGURE.finditer(clause))
    if len(figures) != 1:
        return None
    lead, tail = clause[: figures[0].start()], clause[figures[0].end() :]
    lead = re.sub(rf"(?<=[破穿守于过至到上及≤≥<>])了?{_CALLED}$", "", lead)
    side, alone = "", True
    for op, words in _SIDES.items():
        if found := re.search(rf"(?:{words})$", lead):
            side, lead = op, lead[: found.start()]
            break
    if found := re.search(rf"(?:{_MANNER})$", lead):
        lead, alone = lead[: found.start()], False
    if found := re.search(r"(?:[并尚仍从]?未|没有?|不)[能曾再]?(?:触及)?$", lead):
        if not shown:
            return None
        side, lead = _OPPOSITE[side], lead[: found.start()]

    with_it = tail.startswith("〔含〕")
    tail = tail.removeprefix("〔含〕")
    tail = re.sub(rf"^{_CALLED}", "", tail)
    if bound := _BOUND.match(tail):
        tail = tail[bound.end() :]
        way = bound["than"] or bound["more"] or bound["beyond"] or bound["over"]
        down = way in ("下", "低") if way else bool(bound["lost"])
        if side and (side in "<≤") != down:
            return None
        too = bound["too"] or bound["more"]
        side = ("≤" if too else "<") if down else ("≥" if too else ">")
    if tail.startswith("〔含〕"):
        with_it, tail = True, tail.removeprefix("〔含〕")
    if with_it:
        side = {"<": "≤", ">": "≥"}.get(side, side)
    closing = "收盘" in lead or bool(re.match(r"的?(?:正式|官方)?收盘(?![前后])", tail))

    if not _known(lead, _OWN) or "后" in re.sub(_AFTER, " ", lead):
        return None
    if not _aside(re.sub(r"^[之以]?后", "", tail), title):
        if not re.match(r"[时后、且并而或则即就]|同时|以及", tail):
            return None
        alone = False
    return _Priced(side, lead, closing, alone, side in "<>" and lead.endswith("严格"))


def _for_holders(told: str) -> bool:
    """Whether a question is one for somebody with shares. What to buy may be asked of anybody."""
    rest = _HEDGED.sub("持有", _CALLED_OFF.sub(" ", told))
    return bool(_HOLDS.search(rest)) and not _ENTRY.search(rest)


# Keep a retained question on the original parser even when it quotes English terms.
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U000323af]")
# A second test beside a price. A consequence ("and the thesis is wrong") does not
# qualify. Keep this vocabulary shared with the draft check for executable lines.
_STOCK_EN = r"(?:share |stock )?price|stock"
_MEASURE_EN = (
    r"earnings(?: estimates?)?|(?:forward )?guidance|(?:gross |operating )?margins?|volume|"
    r"(?:free )?cash flow|revenue(?: growth)?|sales(?: growth)?|vix|(?:sector |broad market )?index|sector|"
    r"peers|(?:broad(?:er)? )?market|yield|s&p 500|(?:(?:\d+|[#@])[- ]day )?(?:moving )?average"
)


def _test_of(metric: str) -> str:
    metric = rf"(?:the )?(?:{metric})"
    return (
        rf"(?:{metric} (?:(?:also |still )?(?:(?:weaken|deteriorate|rise|fall|drop|break|climb|contract|"
        r"turn|decline|increase|decrease|exceed|grow|recover|close|trade|spike|jump)s?|(?:miss|cross)(?:es)?)"
        r"|(?:is|are|was|were) (?:also |still )?(?:above|below|over|under|higher|lower|raised|cut|lowered|"
        r"weak|down|up|negative|positive|reduced|breaking|falling|rising|weakening|rolling over|turning)"
        r"|(?:has|have) (?:also )?(?:turned|weakened|fallen|risen|broken|rolled over|deteriorated|"
        r"been (?:cut|lowered|withdrawn)))\b"
        r"|(?:the )?(?:company|management|board) (?:has |also )*(?:cuts?|lower(?:s|ed)|"
        r"withdr(?:aws?|ew|awn)|suspend(?:s|ed)|warn(?:s|ed)|miss(?:es|ed))\b"
        r"|(?:a )?(?:cut to|drop in|decline in) (?:the )?(?:earnings|guidance|revenue|margins?)\b"
        rf"|(?:(?:it|{metric}) )?(?:(?:stays?|remains?|holds?) (?:there )?"
        r"(?:above|below|under|over|for|through|until|at least)|fails? to (?:hold|recover|reclaim|break))\b)"
    )


CONDITION = _test_of(f"{_MEASURE_EN}|{_STOCK_EN}")
# After "if", the stock's own price may only be the price just named, said again.
ELSEWHERE = rf"(?:the )?(?:{_MEASURE_EN}|company|management|board)\b"


# An English question can ask the reader about one explicit threshold. Consume the whole
# question, timing and evidence. Do not turn this into a test that can answer itself.
_EN_EXIT = r"(?:sell|exit|trim|reduce)(?: (?:all shares|the (?:entire )?position))?"
_EN_ASK = rf"(?:should (?:we|I|the reader) |whether to ){_EN_EXIT}"
_EN_BOUNDS = {
    "<": ("below", "under", "less than", "<"),
    ">": ("above", "over", "greater than", ">"),
    "≤": ("at or below", "no higher than", "<=", "≤"),
    "≥": ("at or above", "no lower than", ">=", "≥"),
}
_EN_OPS = {word: op for op, words in _EN_BOUNDS.items() for word in words}


def _english(
    symbol: str, fields: tuple[str, str, str], answers: tuple[tuple[str, str, str], ...]
) -> Reading | None:
    title, when, question = (" ".join(s.split()).strip(".?").lower() for s in fields)
    if title and not re.fullmatch(
        r"(?:(?:daily|intraday|closing) )?(?:price|exit|stop|position|risk)(?: (?:review|check|alert))?",
        title,
    ):
        return None
    name = rf"(?:{re.escape(symbol.lower())}|it|the stock)"
    close = rf"(?:{name} closes?|(?:the )?(?:official )?clos(?:e|ing price)(?: is)?)"
    touch = rf"(?:{name} trades?|(?:the )?(?:stock |share )?(?:price|quote)(?: is)?)"
    side = "|".join(map(re.escape, _EN_OPS))
    found = re.fullmatch(
        rf"(?:(?:if|when) )?(?:(?P<close>{close})|{touch}) (?P<side>{side}) "
        rf"(?:usd |\$ *)?(?P<price>{SUM})(?: dollars?| usd)?",
        re.sub(rf"^{_EN_ASK} (?:if|when) |,? {_EN_ASK}$", "", question, flags=re.I),
    )
    if not found or not re.search(_EN_ASK, question, re.I):
        return None
    value = float(found["price"].replace(",", ""))
    closing = bool(found["close"])
    timing = r"(?:(?:check|review) )?(?:daily|(?:each|every) (?:trading )?day)"
    timing += r"(?: after (?:the )?close)?" if closing else r"(?: during regular (?:trading )?hours)?"
    if (closing and "intraday" in title) or (not closing and "closing" in title):
        return None
    if not value or (when and not re.fullmatch(timing, when)):
        return None
    for _, proof, _ in answers:
        if proof and not re.fullmatch(
            rf"(?:the )?reader (?:confirms?|approves?|declines?|rejects?|chooses?)"
            rf"(?: (?:not )?(?:to )?(?:{_EN_EXIT}|hold|the (?:sale|exit)))?[.]?",
            " ".join(proof.split()),
            re.I,
        ):
            return None
    return Reading(_EN_OPS[found["side"]], value, "close" if closing else "touch", "", (), False, True, ())


@lru_cache(maxsize=1024)
def read(
    symbol: str, issuer: str, fields: tuple[str, str, str], answers: tuple[tuple[str, str, str], ...]
) -> Reading | None:
    """The price a question turns on. ``issuer`` is a pattern of the company's names, ``fields`` the
    event's name, its time and its question, and ``answers`` each outcome's label, evidence and response."""
    if re.search(_EN_ASK, fields[2], re.I) and not (
        any(map(CJK.search, fields)) or any(CJK.search(word) for row in answers for word in row)
    ):
        return _english(symbol, fields, answers)
    names = "|".join(filter(None, (re.escape(symbol), issuer)))
    said = [_plain(text, names) for text in fields]
    if not any(map(FIGURE.search, said)):
        return None
    texts = [*said, *(_plain(evidence, names) for _, evidence, _ in answers)]
    # Outcomes of other events may be named only to say that the question ends with them.
    gone = [found[0] for text in texts for found in ABSENT.finditer(text)]
    ends = tuple(dict.fromkeys("c" + ref[1:] for found in gone for ref in re.findall(REF, found)))
    parts = [_clauses(ABSENT.sub(" ", text)) for text in texts]
    everything = "。".join(clause for part in parts for clause in part)
    figures = {found[0]: float(re.sub(r"[^\d.]", "", found[0])) for found in FIGURE.finditer(everything)}
    if len(set(figures.values())) != 1 or not (value := next(iter(figures.values()))):
        return None
    figure = next(iter(figures))

    def meant(clause: str, title: bool = False, shown: bool = False) -> _Priced | None:
        """The clause as one on the price, where it has the figure or points at it."""
        if FIGURE.search(clause):
            return _priced(clause, title, shown)
        return _priced(_THIS.sub(figure, clause, count=1), title, shown) if _THIS.search(clause) else None

    asked, proofs = parts[: len(said)], parts[len(said) :]
    sides, beside, strict = set(), {}, False
    for clause in (clause for part in asked for clause in part):
        if (on_price := meant(clause)) and on_price.side:
            if _OTHERWISE.search(clause):
                beside[clause] = on_price.side in "<≤"
            else:
                sides.add(on_price.side)
                strict = strict or on_price.strict
    if not sides or len({side in "<≤" for side in sides}) != 1:
        return None
    op = min(sides, key=lambda side: (side in "≤≥") == strict)
    # That the plan goes on while the price is on the other side says nothing more of this one.
    asked = [[clause for clause in part if beside.get(clause, op in "<≤") == (op in "<≤")] for part in asked]

    text = "。".join(clause for part in asked for clause in part)
    called = [c for c in asked[0] if not FIGURE.search(c) and _aside(c, title=True)]  # the event's name
    shape = "。".join(c for part in [*asked, *proofs] for c in part if c not in called)
    if (
        _SHAPE.search(re.sub(rf"{_HOURS.pattern}|{_PART}|{_AVERAGE}|{FIGURE.pattern}", " ", shape))
        or re.search(REF, everything)
        or re.search(r"[A-Za-z]", re.sub(r"ETF|ET|USD", " ", text))
    ):
        return None

    at_close = named = own = unread = elsewhere = known = False
    others: list[str] = []
    for place, part in enumerate(asked):
        for clause in part:
            on_price = meant(clause, title=not place)
            if not on_price and FIGURE.search(clause):
                return None
            if on_price:
                known = known or bool(on_price.side)
                at_close = at_close or on_price.closing
                own = own or bool(re.search(_STOCKS, on_price.lead))
                named = named or own or "股价" in on_price.lead
                others += [] if on_price.alone else [clause]
                continue
            elsewhere = elsewhere or _of_another(clause)
            if not _aside(clause, title=not place):
                others.append(clause)
                unread = unread or bool(place and not known)
                elsewhere = elsewhere or (not place and not known and _elsewhere(clause))
    elsewhere = elsewhere or any(
        _of_another(clause) for proof in proofs for clause in proof if not FIGURE.search(clause)
    )
    if (unread and not named) or (elsewhere and not own):
        return None

    times = _times(text)
    text = _HOURS.sub(" ", text)
    closing = "收盘" in text
    if closing:
        if (
            not (at_close or _AT_CLOSE.search(text))
            or re.search(r"盘中|日内|触及(?!或)|随时|实时|即时", text)
            or min(times, default="16:00") < "16:00"
        ):
            return None
    elif (
        not re.search(rf"{_STOCKS}|{QUOTED}|成交价|盘中|日内|触及|核价|时段", text)
        or _times("。".join(c for proof in proofs for c in proof)) - times
        or (
            times
            and (
                len(times) != 1
                or not "09:30" <= min(times) < "16:00"
                or not re.search(r"美东|ET", text)
                or re.search(r"北京时间|西部|UTC", text)
            )
        )
    ):
        return None

    # What proves an outcome has to speak of the same price, and may ask for more than it. One outcome
    # at least is for when the price has come.
    comes = False
    for proof in proofs:
        falls = set()
        for clause in proof:
            on_price = meant(clause, shown=True)
            if not on_price and not FIGURE.search(clause):
                others += [] if _aside(clause) else [clause]
                continue
            if not on_price or (not closing and on_price.closing):
                return None
            if closing and re.search(r"盘中|日内|[成报现].?价|触及", on_price.lead):
                return None
            falls.add((on_price.side or op) in "<≤")
            others += [] if on_price.alone else [clause]
        comes = comes or falls != {op not in "<≤"}
    if not comes:
        return None

    whole = "。".join(texts)
    told = "。".join([text, *(label for label, _, _ in answers)])
    if not (_HOLDS.search(told) or _ENTRY.search(told)):
        told = "。".join(then for _, _, then in answers)
    held = bool(re.search(_BOUGHT, whole) or _EMPTY.search(whole) or _for_holders(told))
    clock = "" if closing else next(iter(times), "")
    basis = "close" if closing else "touch"
    later = bool(re.search(NEXT, "\n".join(said)))
    return Reading(op, value, basis, clock, ends, later, held, tuple(dict.fromkeys(others)))
