"""Content policy shared by the isolated projection and its tests.

Only fields selected by the projection are eligible. Structured exclusions
and hard rules run before sentence review, even for cached decisions.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from itertools import pairwise, takewhile
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

from .conditional import conditional_context, recovered
from .disclosure import (
    associated,
    boundary,
    check_output,
    completed,
    exposed,
    payoff_details,
    private_math,
    review_units,
)
from .instructions import (
    confined,
    fixed_instruction,
    leaving,
    left_over,
    neutral_terms,
    open_order,
    planned_step,
    proposal,
    shareholder_advice,
    timely,
    with_exit,
)
from .omissions import abridged, lacking, unsaid

MASK = "〔个人信息已隐藏〕"
# What an instruction ends with that lost one of its steps, and what an event is judged by that lost one
# of its conditions. The rest must not pass for all of it.
PARTIAL = "\n〔部分步骤已隐藏〕"
ABRIDGED = "\n〔部分条件已隐藏〕"
INSTRUCTIONS = frozenset(
    "exit_condition then if_yes if_no if_unknown alternative detail holders non_holders".split()
)
CRITERIA = frozenset("evidence when question trigger confirm_by".split())
NUMBER = r"[+\-−]?\s*[$¥￥]?\s*[\d一二两三四五六七八九十百千万零半]+(?:[.,]\d+)*"
OWN_RECORDS = "reader_position|position|account|portfolio|orders?|holding|ticket|standing|reader|note"
PUBLIC_RECORDS = "market|options|fundamentals|valuation|earnings|filings|holdability|signals|background"
# A data key that no report uses is not evidence. It is treated like one of the reader's own records.
PERSONAL_REF = re.compile(
    rf"\[(?:d:)?(?:{OWN_RECORDS})(?::\w+)?\]|\[d:(?!(?:{PUBLIC_RECORDS})\])", re.I | re.A
)
# Never offer untrusted fragments control tokens or signed query strings.
SECRET = re.compile(
    r"(?:<\|[^>]{0,80}\|>|(?:https?|file)://(?:[^\s/@]+@|localhost\b|127\.|10\.|192\.168\.|[^/]*\.local\b)"
    r"|/(?:home|root|Users|scratch|private)/|(?:api[_-]?key|secret|bearer|password|token|sk-[a-z]{2,}-|"
    r"authorization|账号|帳號|密码)\s*[:=： ]|[\w.+-]+@[\w.-]+\.[a-z]{2,}|"
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})",
    re.I,
)
# Capture facts about a person, including an explicit absence of a holding. A
# generic "if held" or "holders could ..." is a different part of the report.
PRIVATE = re.compile(
    r"(?:[你您我]|(?<!其)[他她]|读者|本人|用户|客户|投资人|阁下|咱们)(?:们)?(?:的|在|这|有|曾|仍|已|尚|并|上|下|还|是|没|无|不|当|现|手|目|持|做|刚|原|成|账|买|卖|设|同|说|提|要|未|只|正|单|之|给|可|于|从|对|此|本|仓|能|一直)"
    r"|(?:当前|现有|现时|目前|已有|已持|现持|实际|既有|在手|原有|原先|自己|本次|当前的|手上|手里|手中|账户中|现在|这笔|本来|剩下|仍然|仅剩|现存|现阶段|上次|昨日|之前|此前|尚未|并未|暂未)(?:仍|有|为|的|只|未|不|已|是|无|没|还|为空|并|尚|有点|仅|很|约|处于|这笔|那笔|仍有|为零|在|被|只剩|做|总|净|不再|那部分|余下|小|大|轻|重|满|空|半|底|多|短|中|正){0,5}"
    r"(?:仓|持股|持有|持仓|持着|股数|账户|头寸|挂单|委托|订单|成本|市值|空仓|买入|卖出|建仓|加仓|入场|成交)"
    r"|(?:实盘|本账户|账户|帐户|持仓成本|持股成本|持仓均价|持仓市值|持股市值|持有成本|持仓占比|持股数|仓位占|本仓|原仓|现仓|余仓|仓内|仓中|仓底|有仓在手|手中有|手上有|空仓中|持仓中|已在场|仓位已|已空仓|空仓状态|上笔|前次交易|既有头寸|净头寸|可用股|可售|可卖股|可用现金|购买力|可用余额|资金余额|总权益|净值剩|剩余预算|预算余|风险余量|账户净值|浮盈|浮亏|浮动盈亏|账面盈亏|账面[亏赚]|被套|解套|套牢|持有的|回本价|回本线|券商端|券商同步|券商记录|预授权|已授权|已确认的|待成交|订单号|已挂|撤单|预埋单|止损单已|已执行|已买|已卖|已清|已平仓|已下单|已减仓|已加仓|已成交|已建仓|已经建仓|已入场|已落袋|刚刚砍|你的|您的|我的|读者|用户备注|私人备注|上次讨论|上次对话|手工填写|手工录入|手动录入)"
    rf"|(?:持有|持仓|还剩|手里|有|买入|卖出|持|未平|仓位|仓|共|余|剩|原|拟单|委托|交易|减掉|加了|持股|实有|空头|多头|可卖|可用|做空|保留|覆盖|兑出|买了|卖了)\s*[:：为是约仅共了的有]{{0,3}}\s*{NUMBER}\s*(?:股|张|份|手|成仓|成|美元|美金|USD|%仓)"
    rf"|(?<![\d.]){NUMBER}\s*(?:股|张)(?![份票本息权利东价]|[万亿])"
    rf"|(?:成本|均价|成本价|仓位|净值|盈亏|盈余|市值占|已用额度|仓占|占仓|账户余额|本金|仓重|持股|持仓|持有|仓底|仓位上限已|建仓价|成交价|亏损了|入场均价)\s*[:：$为是约仅共了的有在按=合]{{0,4}}{NUMBER}"
    r"|\b(?:your|yours|my|our|i['’]?(?:m|ve|d)? (?:am |have )?(?:own|hold|bought|sold)|"
    r"you(?:['’](?:ve|re))? (?:own|have|are|hold|bought|sold|said|told|currently|still|already)|"
    r"brokerage|account|cost basis|average (?:entry|fill|cost)|unreali[sz]ed|cash balance|buying power|"
    r"position size|current position|existing (?:holding|position)|(?:long|short|holding|own|bought|sold) \d|"
    r"order id|working orders?|order history|portfolio weight|trade history|"
    r"\d[\d,.]* (?:shares?|contracts?))\b",
    re.I,
)
SENSITIVE = re.compile(
    r"仓|户|持有|持股|筹码|头寸|成本|进场|手上|手里|手中|个人|成交|买了|卖了|亏|盈|余额|仓位|净值|"
    r"已买|操作|加码|减持|跑掉|清了|记录|委托|撤掉|挂单|之前|上次|你|您|我|授[权信]|说过|备忘|"
    r"\b(?:position|shares?|cost|held|holding|orders?|trade|profit|loss|balance|you|portfolio|wallet|bought|sold|owned|fills?)\b",
    re.I,
)
# Keep punctuation, decimals, thousands separators and source references intact.
BREAKS = re.compile(r"((?:[。！？!?；;\n，]|(?!(?<=\d),\d),|\.(?=\s|$|[一-龥]))+)")
# The marks an analysis can carry. A bracket with anything else in it is prose, and is read as prose.
CITED = rf"\[(?:[nr][0-9]{{1,9}}|(?:d:)?(?:{PUBLIC_RECORDS}|{OWN_RECORDS}))\]"
REFERENCE = re.compile(CITED, re.I | re.A)
STRUCTURED = re.compile(r"^[a-z0-9._:+/%=-]{1,64}$", re.I)


def clean_link(text: str) -> str:
    """Discard credentials, query parameters, fragments and non-public origins."""
    import ipaddress

    try:
        written = text
        for _ in range(4):
            # Read the address as it will be shown, however often it was encoded.
            if not written.isascii() or any(ch.isspace() or not ch.isprintable() for ch in written):
                return ""
            written, before = unquote(written), written
            if written == before:
                break
        else:
            return ""
        parts = urlsplit(text)
        host = parts.hostname or ""
        if (
            parts.scheme not in {"https", "http"}
            or parts.username is not None
            or parts.password is not None
            or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host)
            or host.endswith((".local", ".internal", ".lan"))
            or parts.port not in (None, 80, 443)
            or SECRET.search(text)
            or "\\" in text
        ):
            return ""
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            return ""
        if host == "news.google.com" and re.fullmatch(
            r"/(?:rss/)?articles/[a-zA-Z0-9_-]{10,3072}", parts.path
        ):
            return urlunsplit(("https", host, parts.path, "", ""))
        if re.search(
            r"/(?:token|signin|oauth|private|share|attachments?)/|[a-zA-Z0-9_]{96}", parts.path, re.I
        ):
            return ""
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except (ValueError, UnicodeError):
        return ""


def plain(s: str) -> str:
    text = unicodedata.normalize("NFKC", s)
    return "".join(c for c in text if unicodedata.category(c) not in {"Cc", "Cf"})


def pieces(text: str) -> list[str]:
    result = []
    for part in BREAKS.split(text):
        if len(part) > 480:
            # The model sees bounded inputs even for unusually long paragraphs.
            result.extend(part[i : i + 480] for i in range(0, len(part), 480))
        elif part:
            result.append(part)
    return result


def clauses(text: str) -> list[str]:
    """The words between the punctuation marks, without references."""
    parts = (part.strip() for part in pieces(REFERENCE.sub("", text)) if not BREAKS.fullmatch(part))
    return [part for part in parts if part]


def candidate(s: str, *, prose: bool = False) -> bool:
    return bool(
        s.strip()
        and not BREAKS.fullmatch(s)
        and (prose or not STRUCTURED.fullmatch(s.strip()))
        and not s.startswith(("https://", "http://"))
        and s != MASK
    )


def collect(value: Any, pool: set[str]) -> None:
    if isinstance(value, dict):
        for part in value.values():
            collect(part, pool)
    elif isinstance(value, list):
        for part in value:
            collect(part, pool)
    elif isinstance(value, str) and candidate(value):
        pool.update(contexts(value))
        for part in pieces(value):
            if candidate(part, prose=True):
                pool.add(part.strip())


# A conclusion such as "继续持有 N 股，跌破 50 止损" contains both a
# personal fact and useful research. Remove the quantity, keep the condition.
# Only these exact substitutions can add text. No generated prose is accepted.
QUANTITY = r"(?<![\d.])(?:\d[\d,]*(?:\.\d+)?|[零一二三四五六七八九十百千两]+)\s*股(?![份票本息权利东价])"
AMOUNT = re.compile(r"(?<![\d.])\d+(?:,\d{3})*(?:\.\d+)?(?![\d.])")
FINANCE = re.compile(
    r"(?:买入|买股|买进|持股|建仓|入场|开仓|摊薄|交易者|持有者|平均|实际|每股|原始|这笔|既有|原来|股票|正股|净|持仓|裸股|原股|获仓)成本"
    r"|(?:成本[线价]?|买入均价|买入价|保本[线价]|盈亏线|账面|回本价|买入时|仓位|市值|本金|净值|承受损失|可用资金|最大损失|持仓)"
    r"[^。！；]{0,12}\d|\d\s*(?:美[元金]?|元)?(?:的)?(?:持有|平均|买入|股票|原始|正股)?成本"
    r"|(?:持有|持仓|仓位|持股|持券|委托|总仓|本金|账户|组合|手上|手里|买入过|买进|卖出过|建仓|卖过|限价单|保留订单|盈亏|账面|赚了)"
)
EXPOSURE = re.compile(
    r"我[的们已在有曾上买挂卖持手想看定账户还仓]|[你您]|读者|用户|个人账户|保证金[通交账欠借缺余比]|收到.{0,5}保证金|使用保证金|在用保证金|在用融资|持有融资|风险预算|强平通知|挂好[的或]|按上[次一]版挂|个人风险|曾经持有|之前挂的|现有订单|你的|你(?:有|持|手|这|之前|曾|刚|目前|已经|还|尚|在|买|卖|下|上|说|提|账户|现|成本|已|回|没|原|仍|本|仓|委托|设|当前)"
    r"|实际交易|手动操作|原有(?:股|仓|持|看跌|看涨|保护|订单|合约)|手[上里中]的?|这张合约|本笔|这笔(?:股|持|交易|仓|期权)"
    r"|(?:现有|已有|原来|仍有|既有|当前|之前的|已经有|配有|现配|已配|拥有|只余|尚有|已买入的|正在持有|有一张)"
    r".{0,10}(?:整手|持仓|持股|正股|底仓|股数|保护|仓位|头寸|限价单|挂单|到期|合约|期权|买单|卖单)"
    r"|(?:前|第|已买|已经|一共买|累计|之前|此前|昨天|刚刚|上周).{0,6}(?:成交|已买|已卖|砍掉|买了|清仓|卖了|买进|减了|加了|已入|平掉|撤掉)"
    r"|(?:原|已有|实际|上次|刚刚|刚才|手动|现有|已经|保留|维持|保有|继续留|这两|已挂的).{0,24}(?:挂单|买单|卖单|限价单|委托|保护单|止损单)"
    r"|(?:挂单|保护单|买单|卖单|委托).{0,10}(?:不动|保持|继续|保留|不变|已|撤掉|还在|尚在)"
    r"|净值|杠杆集中|高集中度|融资杠杆|去杠杆|扛仓|保证金(?:率|风险|余量)|可用保证金|追保|强平|裸杠杆|杠杆率|占组合|单票占|总仓位[为约]|仓位为|回本|回不?到(?:(?:成本|买入)价|[0-9.]+(?:美元)?的成本)|保本线|配对(?:仓位|持仓|头寸|组合)|继续挂|挂着|已撤的单|止盈单(?:仍|可以|继续|照|不动)|买卖单"
    r"|(?:现有|原有|此前|已有|仍有|前次|已经|刚刚|当前|账户中|尚有|手头).{0,10}(?:止盈单|待执行|待成交|未成交|仓底|保证金)"
    r"|(?:维持|仍是|保持|目前|暂时|现为|已经|当时|当前|继续|现已)(?:的)?(?:空手|空仓|半仓|满仓|重仓)|持有中|只剩底仓|可卖数量|已成交的仓位"
    r"|\b(?:net (?:worth|liquidation)|margin (?:loan|balance|call|debt)|cash available"
    r"|portfolio (?:share|value)|open (?:contracts?|positions?)|filled at|capital at risk)\b"
    r"|实际设置的|(?:当前|个人|现有|已用|预设|设定的|签署的|本人|约定的)(?:可用)?(?:风险|额度|资本|本金|资金|亏损|上限|预算|偏好|阈值)"
    r"|(?:风险|亏损|回撤|加仓|仓位|止损|交割|超过|超出|用掉|突破|剩余|调整|已经|设定|预设|设置|够用|可用|上限|%|买入|组合).{0,12}预算"
    r"|预算(?:止损|上限|不足|以内|以外|已用|仅剩|还剩|只有)|(?:风险|亏损)[限额度]{2}.{0,6}(?:%|美元|元)"
    r"|\b(?:personal (?:threshold|limit|risk)|configured risk|remaining budget|trading budget|risk budget)\b"
    r"|老仓|已付权利金|看跌(?:期权)?(?:已经|已在|还在|已把|替[你我]|刚好|正好|共计)|期权(?:已经|已在|正好|刚好)(?:托|护|覆盖|保护|在|保住)|自动行权卖掉"
    r"|(?:[A-Z]{1,6}\d{6}[CP]\d{8})(?:\b|(?=[一-龥]))"
    r"|[原前]两批|超仓|本仓|空仓继续|仍是空仓|实际持有|继续空仓|当前空手|继续空手|零仓位|未建仓|已入场|已买到|已卖掉|已加过"
    r"|账户|每股成本|每手成本|买入成本|正股成本|股票成本|平均成本|平均买价|仓均价|之前买进|实际盈亏|留有.{0,5}保护"
    r"|(?:持有|持仓|留着|有|拿着|保留|持股|配有|手中).{0,10}(?:期权|看跌|看涨).{0,8}(?:合约|到期|行权|保护)"
    r"|(?:仍持有|原有保护|现有看跌|现有看涨|现在是空仓|还拿着|持有中|还持有|已持有|已持股|还在仓|不再持有)(?!者)"
    r"|\b(?:my|your|you|i own|owned by me|current basis|currently holding|already bought|open orders?)\b",
    re.I,
)
# Long adviser notes can put an amount, its unit and owner in separate
# clauses. Review a sentence together as well as its individual clauses.
CONTEXT_RISK = re.compile(
    r"净值|老仓|处理看跌|到期切换|裸持|融资杠杆|高集中度|保证金[风率余]|追保|强平|去杠杆|仓位为|亏损额|仓位占比"
    r"|被套|持有成本|持仓成本|账面|买入均价|成本均价|成交均价|净头寸|仓位市值|可卖数量"
    r"|(?:现有|已有|原有|已持|所持|在手|持有的).{0,14}(?:到期|合约|行权|看跌|看涨|正股|保护|持股|持仓|期权)"
    r"|(?:个人|实盘|账户|本次建仓|这笔交易|你的|您的).{0,18}(?:持有|买入|卖出|盈亏|持股|成本|仓|期权|净值|到账|现金)"
    r"|(?:看跌|看涨|保护|\b(?:put|call)s?\b).{0,16}(?:到期|裸持|行权价|已付)"
    r"|\b(?:my|your) (?:portfolio|position|account|holding|balance|purchase|broker)"
    r"|cost basis|net worth|margin loan\b",
    re.I,
)
SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?]?|\n")
CONTEXT_CUES = re.compile(
    r"看涨|看跌|期权|权利金|行权|平仓|裸持|交股|整手|止盈单|卖单|买单|撤单|在手|手里|旧仓|挂单|余仓|底仓|"
    r"持股|持仓|仓位|实盘|未持有|尚未买|已买|已卖|融资|欠款|杠杆|负债|还款|归还|买入价|保证金|可用资金|"
    r"持仓成本|买入成本|交易成本|买入均价|账户|可卖|已成交|亏损额|账面|头寸|授信|盈亏|净值|现金余额|读者|"
    r"margin|leverage|loan|portfolio|assigned|exercised|avg entry|long put|short call|your (?:position|cash)",
    re.I,
)


def contexts(value: str):
    """Joint review for adjacent fragments that individually omit the subject."""
    for sentence in SENTENCE.finditer(value):
        text = sentence[0].strip("。！？!? \n")
        if 0 < len(text) <= 480 and re.search(r"[,，;；]", text) and CONTEXT_CUES.search(text):
            yield text


INLINE_RISK = re.compile(
    r"(?:成本(?:是|为|约|价)?|均价|现有持仓|现持有|已买入|已卖出|当前持股|已成交|剩余股数|保证金余额|盈亏|浮亏|浮盈|账面|现有仓位|账户余额|"
    r"cost basis|fill price|entry price|bought|sold|held|own|balance)"
    r"[\s*$\x60~]*[，,、][：:，,、=\s()（）*$\x60~—-]*"
    r"(?:约|大约|合计|还有|仅|是|为|折合|含税|共计|总计|USD|[$¥￥\s]){0,5}\d",
    re.I,
)
# Personal credit, proceeds, contract and cash-flow details may be mentioned
# in a hypothetical strategy too. Check these independently of position labels
# and of the model's confidence. Keep financing of the *issuer* distinguishable.
CREDIT = re.compile(
    r"(?:用到|动用|使用过|用上|动用过|利用了|占用过)(?:了|过)?(?:券商的?)?(?:融资|杠杆|保证金)(?!担保|额度|安排|计划|责任)"
    r"|融资仓位|融资仓|融资持有|降杠杆|借钱买|借入资金|透支额度|欠款|融资欠|(?:还清|还完|还掉|归还|偿还|偿付|还上|还了|清偿|偿清|先还|拿来还|用来还|用于还|去还|还贷|还债)"
    r".{0,32}(?:融资|贷款|借款|借钱|保证金|杠杆|券商|垫款|[0-9$])"
    r"|(?:融资|贷款|借款|借的钱|杠杆|负现金|负的现金).{0,24}(?:还掉|消掉|清掉|还清|还完|偿还|付清|清零|在用|债务|缺口)"
    r"|(?:需要|当下|有|用|借|须|需|靠|还|减|多|已|清|净)(?:了|掉|[0-9.,万约$美元 ]){0,20}(?:的)?融资"
    r"(?!责任|担保|额度|计划|条件|能力|成本|渠道|风险|安排|问题|困难|协议|需求|环境|情况|敞口)"
    r"|融资(?:金额|欠款|债务|借款|余额|持仓|负债|买入|占用|使用|利息)|负现金|现金为负|负的现金|现金缺口|借来的钱|欠券商|借了.{0,12}钱"
    r"|(?:交股|行权|平仓|卖掉|卖出|清仓).{0,28}(?:回收|收回|拿回|换回|到账|腾出|释放|获得|现金|减债|还钱)"
    r"|(?:回收|收回|拿回|换回|合计标价|可释放|释放出|腾出|清掉|尚欠|欠了|能卖得|实际付出|赚回)"
    r"(?:的|了|本金|现金|共计|共|总共|约|近|大约|合计|可用|能有|[$~ :≈*]){0,8}[0-9]"
    r"|(?:能否|是否|已|尚未|现有|持仓|实际|原有|必须|保证).{0,6}补足保证金|押得起|可卖数量|现金担保余量|尚需补足"
    r"|\b(?:margin (?:call|debit|balance|loan|debt|used)|outstanding (?:balance|debt)|"
    r"pay (?:off|back)|repay(?:ment)?|cash deficit|negative cash|my proceeds|account value)\b",
    re.I,
)
CARRIED = re.compile(
    r"(?:保留|继续拿|继续留|留着|留到|持有的|带着|续持|原先|当前持|老的|已有|原有|新加的|仍有|新买的|已买|已经买|既有|照旧|继续带|继续用|留好|拿着)"
    r".{0,35}(?:行权|保护|看跌|看涨|期权|到期|[0-9]+[CP]\b)"
    r"|(?:保护|看跌|看涨|期权|正股|保护腿).{0,24}(?:拿过|照旧|还剩|仍剩|在手|已买|已保|已经|保留|持有中|不动|还在手里|带过|留到|继续留)"
    r"|(?:今天|明天|这次|原定|到期日|按原计划|收盘前|本周|周五|照旧|现在|到期前|仍然|先|提前|继续).{0,25}(?:行权交|交股|行权[0-9]|平掉[0-9]|处理[0-9])"
    r"|(?:[0-9]+(?:\.[0-9]+)?(?:美元)?(?:的)?看[涨跌]|期权).{0,10}(?:行权交|自动行权|已覆盖|在保|保住|保底|托底|保护着|锁住|护住)"
    r"|不再匹配整手|[0-9]+月[0-9]+日平掉期权|既有保护|不重复买保护|满手保护|整手正股的看跌"
    r"|(?:合计|一共|总共|总计|总值|拿回|约值|价值)(?:约|共)?[\s$]*[\d,.]+.{0,6}(?:期权市值|持仓市值|融资|待还|欠债|现金余额)"
    r"|\b(?:keep (?:the|existing|those|both) (?:puts?|calls?|hedges?)|existing hedge|expire[sd]? in my)\b",
    re.I,
)
# The original amount of a cash-out, repayment or contractual payoff can be
# written without a unit, e.g. in the following clause or an inline formula.
MONEY = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d{4,}(?:\.\d+)?|[0-9.]+万|[$¥￥]\s*\d+|\d+\s*[×*÷]\s*\d+)")
LEDGER = re.compile(
    r"总亏损|最大亏损|锁在约|少拿约|会亏|卖掉收|交股拿|还[债贷]|现金余额|现余|借款|欠|杠杆|本钱|总价|净回收|收回|回收|持有市值|合计|共计|平掉|回款后|剩下|"
    r"期权市值|亏约|最多亏|亏损额|损失约|预亏|够用|算下来|整组|保证金|已付|裸持|年化利息|腾出|拿回|卖得|总花费"
)
CONDITION = re.compile(
    r"^(?:若|如(?:果)?|假如|假设|对于|对|凡是|只有|倘若|当)(?:还|仍|已|未|尚未|已经|有|手上有|手里有)?(?:持有|持股|有仓|持仓|买入|持有者)"
)
PUBLIC_UNITS = re.compile(
    r"(?:公司|企业|机构|股东|流通|回购|增发|期权合约|发行|每张|每份).{0,10}(?:万|亿|每|100)股"
)


# Separate reported public activity (issuer filings, subscribers and customer
# demand) from an investor's actions. Match whole clauses, never an arbitrary
# paragraph containing a public keyword.
#
# A company's customers cancel or cut orders too. The subject has to be named and every word comes
# from these lists, without a number. The same words can still be about the reader's own order, so they
# are kept only where nothing else in the text speaks of a broker, an order, a fill or a holding
# (``READER_CONTEXT``), and never in the instructions to holders. In doubt the clause goes.
CUSTOMER = (
    r"(?:(?:主要|核心|部分|个别|下游|海外|中国|企业|数据中心|超大规模|云|大)*客户"
    r"|云厂商|云服务商|超大规模厂商|经销商)"
)
ORDER_CUT = (
    r"(?:大幅|集中|开始|陆续|可能)?(?:撤单|砍单"
    r"|(?:取消|削减|减少|下调|推迟)(?:AI|人工智能|芯片|服务器|数据中心|算力)*(?:订单|采购))"
)
PUBLIC_CAUSE = (
    r"(?:(?:远程)?(?:算力|出口|许可|关税|监管|供应)?(?:及|和)?(?:出口|许可)?(?:限制|规则|许可|管制)?"
    r"(?:落地|收紧|升级|生效|受限|受阻)(?:并|后)?(?:导致|引发|造成)?|未见|没有|暂无|出现)"
)
BUSINESS = re.compile(
    r"(?:近(?:期|[0-9]+[天日])|[0-9]+天内)(?:内部人)?(?:有[0-9]+(?:份|次))?(?:内部人)?(?:[0-9]+次申报)?(?:申报)?拟?(?:减持|融资相关)(?:申报|通知|[0-9]+次)?"
    r"|拟减持申报对应的实际交易|客户融资担保及坏账损失"
    r"|(?:合规|出口)复审拖[延慢]交付(?:、下游|或导致)撤单"
    r"|(?:下游)?客户(?:融资困难及|延迟付款及|融资及|拖欠及融资|违约及融资)担保(?:转化为坏账|损失)"
    r"|(?:[一-龥]{0,12})?付费用户(?:增长|扩大)|采购承诺超过实际订单需求|仅有融资意向或未披露损失不足以成立"
    r"|或?英特尔(?:是否)?持续替代其?原有客户并(?:拖累销售预期|导致未来销售预期下调)"
    r"|立即重算(?:不可取消采购|投资新增付款|自持设备投入|融资利息|减值|折旧|(?:实际)?代偿|、|及)+对现金流的影响"
    r"|近[0-9]+天有[一二三四五六七八九十]+份内部人拟售通知"
    r"|标普将客户融资等推动债务超过息税折旧摊销前利润[0-9.]+倍列为英伟达进一步降级风险"
    r"|Anthropic上市交割后立即完成约[0-9.]+亿美元同步私募|含英伟达约[0-9.]+亿美元认购"
    r"|英伟达(?:上市前)?已?约定[以按]每股[0-9.]+美元(?:的IPO发行价)?认购[0-9,]+股N类普通股"
    r"|(?:公司|机构|主要股东|董事会)(?:拟|已|计划)?(?:回购|增发|发行)\s*[0-9.]+[万亿]?股"
)
CUSTOMER_CUT = re.compile(rf"{PUBLIC_CAUSE}?{CUSTOMER}{ORDER_CUT}(?:(?:或|并|及)推迟(?:交付|提货|采购))?")
# No broker calls its client by one of these names, and nothing makes a reader's order go "in effect".
OTHERS_CANCEL = re.compile(
    r"((?:云厂?商|云服务商|超大规模厂商|经销商)[^，。；]{0,10}"
    r"|(?:造成|引发|导致|遭遇|叠加|伴随)(?:实质|大规模|集中)*)撤单"
)
READER_CONTEXT = re.compile(
    r"券商|经纪|交易商|委托|回执|成交|[撤挂卖买订下平]单|限价|市价|单子|这笔|该笔|账户|仓|持股|持有|股数|成本|净值|盈亏"
    r"|期权|看跌|看涨|行权|保护|止损|止盈|预授权|你|您|我|本人|用户|读者"
    r"|\b(?:brokers?|brokerage|orders?|fill(?:s|ed)?|sold|bought|positions?|accounts?|puts?|calls?|limit|my|your|you|i)\b",
    re.I,
)


# Whoever uses a chip in the end is not the reader, nor is a customer named beside a licence, a list of
# entities, another firm or a lease.
END_USERS = re.compile(
    r"(?:终端|最终)用户|(?:获许可|受限|列名|采购|合规)客户|(?:公司|云商|英特尔|英伟达)[及和或]客户(?=正式)"
    r"|客户(?=不承担最低付款)|投资级客户"
)


def business(part: str, value: str, field: str = "") -> bool:
    """Whether a clause of ``value`` is about a company or its customers and says nothing of the reader."""
    clause = part.strip()
    if BUSINESS.fullmatch(clause):
        return True
    if field in {"holders", "non_holders", "instructions"} or not CUSTOMER_CUT.fullmatch(clause):
        return False
    rest = "".join(row for row in pieces(plain(value)) if not CUSTOMER_CUT.fullmatch(row.strip()))
    return not READER_CONTEXT.search(rest)


# This code runs only on a plan's *future* branches. No amount or option
# identifier from a specific holding can enter a replacement.
TIME = (
    r"((?:第[一二三四五六七八九十0-9]+天|[0-9]{1,2}月[0-9]{1,2}日)?"
    r"(?:开盘时?|收盘前|收盘时|次日开盘|下个交易日|盘前|盘后|立即)?)"
)
ORDER_SIZE = r"(?:[0-9][0-9,]*(?:\.[0-9]+)?|[一二两三四五六七八九十百千]+)\s*(?:股|张)"
RATIO = r"((?:[0-9]{1,2}(?:\.[0-9]+)?|100)%|一半|三分之一|三分之二|四分之一|全部)"
TEMPLATES = (
    (
        r"(?:不加仓|不追高|不追涨|不再加仓|不追买|不卖出|不加码|不买入|持有|继续观察|不操作|继续观察价格|不追|观望|暂不买入)",
        None,
    ),
    (r"拿着现有仓位|现有仓位继续持有", "若持有，可继续持有"),
    (r"只拿着现有仓位", "若持有，仅继续持有"),
    (r"现有仓位按([0-9]+(?:\.[0-9]+)?)美元收盘止损执行", r"若持有，按\1美元收盘止损"),
    (r"撤掉全部还没成交的加仓买单", "若有未成交的加仓买单，全部撤销"),
    (r"(?:继续持有现有仓位|保持现有仓位不变|维持现有持仓|持仓维持不变|持仓不动)", "持有者可继续持有"),
    (
        r"(?:维持)?(?:现有)?(?:持仓|仓位)和(?:已挂的)?(?:加仓单|各项单子|挂单|单子)(?:都)?(?:保持|维持)?(?:不变|不动)",
        "若持有或有挂单，可按原安排",
    ),
    (r"拿不准时(?:保留)?原挂单(?:不动)?", "拿不准时，若有挂单，可按原安排"),
    (r"(?:保留)?原挂单(?:不动)?", "若有挂单，可按原安排"),
    (r"(?:现有仓位不动|维持原有仓位)", "若持有，可按原安排"),
    (r"如果此前还没减过仓", "若此前未减仓"),
    (r"(提前)?人工重评空仓判断和合理买价", r"\1人工重评是否入场及合理买价"),
    (r"在新计划确认前不追涨、不自动启用或上调原有买单", "新计划确认前不追涨，若有买单则不自动启用或上调"),
    (r"(?:全部)?撤单", "若有挂单，全部撤销"),
    (r"(?:全部)?撤单观望", "若有挂单，全部撤销；继续观望"),
    (
        r"并?(先)?(?:撤掉|撤销|取消)(?:所有|全部)(?:还没|没|尚未|未)成交的?(加仓单|买单|挂单|卖单|买入挂单)",
        r"若有未成交的\2，\1全部撤销",
    ),
    (
        r"并?(先)?(?:撤掉|撤销|取消)(?:还没|没|尚未|未)成交的?(加仓单|买单|挂单|卖单|买入挂单)",
        r"若有未成交的\2，\1撤销",
    ),
    (r"撤掉(?:所有|全部)买单", "若有买单，全部撤销"),
    (r"已成交的仓位继续持有", "若订单成交，可继续持有"),
    (r"仍有效的(买单|卖单|止盈单|挂单)(?:保持)?不变", r"若有仍然有效的\1，可维持原安排"),
    (r"(买单|卖单|止盈单|挂单)(?:保持)?不变", r"若有\1，可维持原安排"),
    (r"(?:此前|之前)撤掉的买单不再恢复", "若已撤掉买单，不再恢复"),
    (
        r"(?:并)?(?:卖出|减掉)(?:所持|剩余|现有|当时)?(?:仓位|持仓)的" + RATIO + r"(降低风险)?",
        r"卖出所持股份的\1\2",
    ),
    (r"(?:并)?减掉" + RATIO + r"(?:的)?持仓", r"卖出所持股份的\1"),
    (r"(按市价)?买入计划仓位的" + RATIO, r"\1买入拟购股份的\2"),
    (r"已有持仓保留(\d+(?:\.\d+)?)美元止损", r"若持有，按\1美元止损"),
    (r"剩余仓位守住(\d+(?:\.\d+)?)美元收盘止损", r"若还有持股，按\1美元收盘止损"),
    (r"(?:不预授权|暂不预授权)", "暂不提前授权"),
    (r"(?:新保护已成交)", "若新保护成交"),
    (r"(?:同时)?卖掉" + ORDER_SIZE + r"看跌期权", "若持有相应看跌期权，同时卖出"),
    (r"手里的期权一并平仓", "若持有相应期权，一并平仓"),
    (TIME + r"卖出" + ORDER_SIZE + r"(?:正股|股票)?", r"\1卖出（具体数量已隐去）"),
    (
        TIME
        + r"卖出(?:(?:现有|剩余)?持仓|所持(?:仓位|股份))的"
        + RATIO
        + r"(?:[(（]"
        + ORDER_SIZE
        + r"[)）])?",
        r"\1卖出所持股份的\2",
    ),
    (TIME + r"卖出" + RATIO + r"持仓(?:[(（]" + ORDER_SIZE + r"[)）])?", r"\1卖出所持股份的\2"),
    (TIME + r"(?:剩余持仓全部卖出|剩余持股全部卖出|卖出全部持股)", r"\1若还有持股，全部卖出"),
    (
        r"(?:卖掉|卖出)(听证|财报|公告|会议|发布会)后新加的(?:部分|全部(?:仓位|股票|股份))",
        r"若在\1后加仓，卖出该部分",
    ),
    (
        r"并把(?:总仓位|总持仓|原有仓位)减到(?:(?:原来|原仓位|原有仓位)的)?(一半|[1-9][0-9]?%)",
        r"总持股减到原来的\1",
    ),
    (r"在第一个能操作的时段（[0-2][0-9]:[0-5][0-9]）卖出全部持股", None),
    (
        r"(?:剩下的继续按|剩余仓位继续用)([0-9]+(?:\.[0-9]+)?)美元收盘止损(?:执行)?",
        r"若还有持股，继续按\1美元收盘止损",
    ),
    (r"([0-9]+)张看跌能否覆盖全部" + ORDER_SIZE, "看跌期权能否覆盖相应股份"),
)


def conditional(part: str) -> str | None:
    clause = part.strip()
    citations = re.search(r"(?:\[(?:n\d+|r\d+|d:[a-z_]+)\])+$", clause)
    suffix = citations[0] if citations else ""
    for rule, replacement in TEMPLATES:
        match = re.fullmatch(rule, clause.removesuffix(suffix))
        if match:
            return match.expand(replacement) + suffix if replacement else part
    return None


# A condition that says no more than "if you hold it".
_OWNER = r"(?:你|您|读者|手里|手上|手中|目前|现在|当前|此时|届时|到时|已经|已|仍然|仍|还|本来|之前|此前)*"
_HOLDS = r"(?:有|持有|持股|持仓|买了|买入了?|拿着)(?:了)?(?:仓位|底仓|持仓|股票|正股|持股|一部分)?"
HOLDING_PREMISE = re.compile(
    rf"(?:如果|若|如|假如|要是|倘若){_OWNER}{_HOLDS}(?:的话|时)?|{_OWNER}{_HOLDS}(?:的话|时)"
)


def standard_clause(part: str) -> str | None:
    """Fixed wording for a clause with a personal premise. No word of the source is in it."""
    if SECRET.search(plain(part)) or PERSONAL_REF.search(part):
        return None
    # Use whole clauses so a past fill cannot be turned into a proposal.
    text = part.strip()
    if copy := open_order(text):
        return copy
    if re.fullmatch(
        r"(?:不必|不用|无需)(?:改|改动|变更|修改)(?:目前的?|当前的?)?挂单"
        r"|(?:所有|各项)挂单(?:价位)?(?:和节点)?都?(?:还没|没有|未)触发"
        r"|看跌期权仍然深度价内|行权的安排不受影响",
        text,
    ):
        adjusted = neutral_terms(text)
        if adjusted != text:
            return adjusted
    if re.fullmatch(
        r"(?:已(?:经)?挂(?:了|好)?的单(?:子)?(?:和|、|与))?(?:已)?确认过的订单(?:仍|继续|依然)有效",
        text,
    ):
        return "如有挂单或确认过的委托，本次计划调整不改变其条件"
    if re.fullmatch(
        r"(?:早盘|开盘|今日)?已(?:经)?(?:向券商)?(?:确认|核实)(?:了)?券商的?(?:行权|交割|指令|操作)?截止时间",
        text,
    ):
        return "截止时间以券商要求为准"
    if re.fullmatch(r"(?:略偏乐观)?(?:所以)?这份保护值得留着", text):
        return "若有看跌保护，可保留"
    if re.fullmatch(
        r"(?:这|那|该)(?:张|份|道)(?:看跌)?保护将?于?"
        r"(?:[0-9一二三四五六七八九十年月日号 /.-]+|本周|下周|周五|明天|今晚|今天)到期",
        text,
    ):
        return "若持有保护性期权，需留意到期时间"
    if re.fullmatch(r"(?:现在|所以|说明)?这份保护(?:的)?(?:定价|价格)(?:是)?合理的?(?:\[d:options\])?", text):
        return "这类保护的市场定价合理" + ("[d:options]" if "[d:options]" in part else "")
    if re.fullmatch(r"(?:看跌|看涨)期权(?:仍在|还在|还有效|仍有效)", text):
        return "若相应期权仍然有效"
    if re.fullmatch(
        r"(?:也|并|恰好|正好)?(?:盖住了?|盖过了?)"
        r"(?:[0-9]{1,2}月[0-9]{1,2}日的?)?(?:参院|参议院)?听证[和关截止这及一 0-9QK\-]*",
        text,
    ):
        return re.sub(r"^.*?盖(?:住|过)了?", "保护期限应覆盖", text)
    if re.fullmatch(r"(?:不必|不用|不需要)再买(?:入)?(?:看跌|期权|保护)?", text):
        return "若已有相应保障，无需重复购买"
    if re.fullmatch(r"(?:不要|不能|无需|不)等(?:待)?自动行权", text):
        return "若持有相关期权，应在自动行权前处理"
    if re.fullmatch(
        r"(?:再|就)?(?:把|将)?(?:剩余|余下|剩下的)?(?:原股|股份|股票|正股)(?:与|和|连同)"
        r"(?:到期|看跌)?期权(?:同一时间)?(?:一起|一并|同时)?(?:卖出|卖掉|卖|平掉|平仓)",
        text,
    ):
        return "若同时持有股票和相应期权，一并卖出"
    if re.fullmatch(
        r"(?:相当于|等于|折合)(?:按|以)?(?:约|近|大约)?\s*\$?\d[\d,.]*(?:美元|元)?(?:左右)?离场", text
    ):
        return "折算离场价已隐去"
    if re.fullmatch(r"不让旧单照常成交.*", text):
        return "如有未成交的委托，不任其照常成交"
    if re.fullmatch(r"(?:用它们|用来)(?:挡住?|过).{0,24}(?:听证|10-Q).{0,10}", text):
        if "听证" in text and "10-Q" in text:
            return "可用看跌保护覆盖听证和季报提交窗口"
        if "听证" in text:
            return "可用看跌保护覆盖听证"
    if re.fullmatch(r"(?:剩余|余下)?股票(?:与|和)期权(?:一起|一并)处理", text):
        return "若持有对应期权，与股票一并处理"
    if re.fullmatch(r"(?:先|就)?[把将]看跌期权(?:卖出)?平仓", text):
        return "若有看跌期权，卖出平仓"
    if re.fullmatch(
        r"(?:先|就)?[把将]看跌期权(?:卖出)?平仓（只剩[^（）]{1,8}卖不掉就(?:让它|任其)作废）", text
    ):
        return "若有看跌期权，卖出平仓，价值过低卖不出去时可任其作废"
    if re.fullmatch(r"(?:若|如)有挂单", text):
        return "若有挂单"
    if HOLDING_PREMISE.fullmatch(text):
        return "若持有"
    safe = {
        "暂不开仓": "暂不开仓",
        "在预算之内": "应核对保护成本与风险预算",
        "在预算内": "应核对保护成本与风险预算",
        "已有独立长期仓位的读者不因这条快讯加仓": "若长期持有，不因这条快讯加仓",
        "若已成交": "若订单成交",
        "照旧持有": "持有者可继续持有",
        "仓位照旧持有": "持有者可继续持有",
        "不要提前卖股": "不要提前卖股",
        "也不要提前卖股": "不要提前卖股",
        "先核对实际持仓和挂单": "操作前先核对持仓与挂单",
        "不要提前卖出股票": "不要提前卖出股票",
    }
    if part.strip() in safe:
        return safe[part.strip()]
    if re.fullmatch(
        r"(?:今天|当日)?收盘前卖出[1-9][0-9,]*股(?:并)?留[1-9][0-9,]*股",
        part.strip(),
    ):
        return "若持有，" + ("当日" if re.match("今天|当日", part.strip()) else "") + "收盘前减持部分股份"
    # A prescriptive verb can imply an existing contract. Preserve the
    # direction conditionally while removing all contract identifiers and dates.
    if re.fullmatch(
        r"(?:保留|继续保留|留着|继续留着|维持)(?:至)?(?:[0-9]+月[0-9]+日)?(?:到期)?(?:的)?"
        r"(?:[0-9]+(?:\.[0-9]+)?(?:美元)?)?(?:的)?看跌(?:期权)?(?:保护)?(?:不变)?",
        part.strip(),
    ):
        return "若有看跌保护，可保留"
    if re.fullmatch(
        r"(?:今天|到期时|就|仍|继续|照旧|按原计划|提前|让|按)*行权?[0-9.]*看跌(?:期权)?(?:行权)?交股",
        part.strip(),
    ) or re.fullmatch(
        r"(?:今天|到期时|就|仍|继续|照旧|按原计划|提前|让|按)*[0-9.]*看跌(?:期权)?行权交股", part.strip()
    ):
        return "若有相应看跌期权，可" + ("提前行权，交出股票" if "提前" in part else "行权交股")
    if match := re.fullmatch(
        r"(?:(首次)?(?:(?:减仓)?(成交)后|减仓后|清仓后)?在)?(下一个美东[0-9]{1,2}[:：][0-9]{2})平掉不再匹配整手正股的看跌",
        text,
    ):
        first, filled, due = match.groups("")
        return f"若{first}减仓{filled}后看跌期权与持股不再匹配，在{due}平掉多余部分"
    return None


# A day that is gone, and what shows that the clause behind it is still to come.
_BYGONE = re.compile(
    r"昨[天日晚]|前[天日晚](?=[^，]{0,3}(?:$|，))|上(?:个交易日|周[一二三四五六日末]?|个?月)|今[早晨]|刚才"
)
_TO_COME = re.compile(
    r"若|如果?(?![此何])|一旦|只要|除非|建议|应[当该]?|可以?|须|要|再|就|则|今[天日]|现在|目前|明[天日]|次日|下一?个|后续|接下来|继续|计划|仍"
)
_DEALT = re.compile(r"卖|买|[减加清]仓|退出|离场|平掉|撤|止[损盈]")


def _over(told: str, part: str) -> bool:
    """Whether a clause tells of a trade that was made. No wording of a step may take its place."""
    days = [*_BYGONE.finditer(told)]
    return bool(days and _DEALT.search(part) and not _TO_COME.search(told[days[-1].end() :] + part))


def anonymous_clause(part: str, field: str = "") -> str | None:
    """Preserve recommendations that can stand on their own without a personal premise."""
    if copy := standard_clause(part):
        return copy
    if SECRET.search(plain(part)) or PERSONAL_REF.search(part):
        return None
    changed = re.sub(
        r"^本栏针对(?:已经|已)?持有的人[(（][^()（）]{0,40}(?:空仓|未持有|没有持仓|持有)[)）][：:]",
        "若持有，",
        leaving(part, field),
    )
    changed = re.sub(
        r"^剩下的跌破([0-9]+(?:\.[0-9]+)?)美元就止损$",
        r"若还有持股，跌破\1美元就止损",
        changed,
    )
    if re.search(QUANTITY, changed) and not PUBLIC_UNITS.search(changed):
        changed = re.sub(
            rf"(?:现有|手里的|手上的|持有的|当前的|已有的|手中的?|持股|持仓|这|原有|剩余|剩下的)?约?{QUANTITY}"
            r"(?:正股|股票)?(?:继续持有|照旧持有|照拿|继续拿着|继续拿|仍持有|先拿着|持有不动|不动)",
            "持有者可继续持有",
            changed,
        )
        changed = re.sub(
            rf"(?:继续持有|照旧持有|续持|继续拿着|持有不卖){QUANTITY}(?:正股|股票)?",
            "持有者可继续持有",
            changed,
        )
    changed = re.sub(
        r"(?:维持|继续)?(?:持股|持有(?:正股)?(?:并)?)(?:保留|留)(?:年底|现有|原有)?(?:看跌(?:期权)?)?保护",
        "若持有，可保留看跌保护",
        changed,
    )
    changed = re.sub(
        r"^(?:保留|留着)(?:年底|原有)?看跌(?:期权)?保护(?=$|[、（(])", "若已有看跌保护，可保留", changed
    )
    changed = re.sub(r"^(?:继续空仓|仍空仓|空仓继续)", "未持有者可继续观望", changed)
    changed = re.sub(
        r"^(?:持仓继续拿|持股继续拿|维持持有|继续拿着|继续持有)(?!\d|的|者)", "持有者可继续持有", changed
    )
    changed = re.sub(r"^(?:如|若)(?:果)?(?:仍|已|已经|还)持有", "若持有", changed)
    changed = re.sub(r"^(?:如|若)(?:果)?手里(?:还)?有", "若持有", changed)
    changed = re.sub(r"^(?:照原计划|继续)带着看跌期权持有", "若有保护，可持有", changed)
    if not READER_CONTEXT.search(changed.replace("撤单", "")):
        # The word for a customer's cancelled order is the one for withdrawing the reader's own.
        changed = OTHERS_CANCEL.sub(r"\1订单取消", changed)
    # Why a share is worth owning for years is no holding.
    changed = re.sub(r"长期持有的(?=准备|理由|前提|依据|基础|逻辑|价值|(?:盈利)?判断)", "长期投资的", changed)
    changed = re.sub(r"^(?:继续|仍)保留(?=(?:长期)?底仓)", "持有者可保留", changed)
    changed = re.sub(r"^未持有者可继续观望等", "未持有者可等", changed)
    changed = changed.replace("若持有，可保留看跌保护", "若有看跌保护，可保留")
    changed = changed.replace("若已有看跌保护，可保留", "若有看跌保护，可保留")
    if changed != part and not re.search(
        r"(?:\d|一|两|三|四|五|六|七|八|九|十|百|千)\s*(?:股|张|手|份)", changed
    ):
        return changed
    return None


def sensitive_values(source: list[dict]) -> frozenset[str]:
    """Local comparison only. Neither these fingerprints nor the numbers go in the cache."""
    values = set()
    for item in source:
        for key in ("cost_basis", "market_value", "unrealised_pct", "shares"):
            v = item.get(key)
            if type(v) in (int, float) and abs(v) > 0:
                for places in (1, 2, 3, 4, 6):
                    values.add(f"{abs(v):.{places}f}".rstrip("0").rstrip("."))
                values.add(str(int(abs(v))))
    return frozenset(values)


def personal_amount(text: str, numbers: frozenset[str]) -> bool:
    if private_math(plain(text)):
        return True
    if not numbers or not FINANCE.search(text):
        return False
    for match in AMOUNT.finditer(text):
        number = match[0].replace(",", "")
        if "." in number:
            number = number.rstrip("0").rstrip(".")
        if number in numbers and (
            "." in number or re.search(r"(?:成本|买价|股数|现持|账户|手上|浮亏|浮盈|已买|已卖)", text)
        ):
            return True
    return False


def checked(result: str) -> str:
    # Redaction can join two previously separated pieces. Recheck the actual
    # output and fail the generation as a whole if it still describes debt,
    # ownership of a contract or a private citation.
    check_output(result)
    if SECRET.search(plain(result)) or PERSONAL_REF.search(result):
        raise ValueError("unresolved private content")
    for part in pieces(result):
        text = plain(part)
        if not BUSINESS.fullmatch(part.strip()) and (CREDIT.search(text) or CARRIED.search(text)):
            raise ValueError("unresolved personal exposure")
    return result


# How a clause leans on the ones beside it. What these lists do not know goes with the hidden clause, so
# that a wording nobody thought of costs a line and discloses nothing.
_IF = (
    r"若|如果|如(?![何此今同期下上实故常数约愿是])|只有|只要|除非|假如|假设|倘|一旦|万一|要是|但凡|凡是?"
    r"|当(?!前|日|天|地|时|季|年|月|晚|周|下|然|初|中|作|成|选|局|事|期|晨)|(?:仅|只)(?:在|当|限|于)"
    r"|前提|条件是"
)
_BECAUSE = r"由于|因(?![此而素果子])|鉴于|考虑到|既然|基于|受限于|碍于|毕竟"
# A hidden condition or reason governs what follows it.
PREMISE = re.compile(
    rf"^(?:但|而|且|并且|不过|同时|并|也|正|主要)?是?(?:{_IF}|{_BECAUSE}|待(?!遇)|等(?!于|级|同|价|额|待)|直到)"
    r"|(?:的话|前提下|情况下|为前提|之前|以前|之后|以后|(?<!小)时|(?<![此今最落])后|(?<![目当此提])前)$"
)
IF = re.compile(rf"^(?:但|而|且|并且|不过|同时|并|也)?(?:{_IF})|的话$")
# A hidden condition without a step of its own limits the step before it, or else the next one.
UNMET = re.compile(
    r"^(?:但|不过|且|并|而且|并且)?(?:也|还|都|仍)?(?:仅限|只限|前提|条件是|除非|须|需(?!求)|必须|应|要(?![闻约求]))"
    rf"|^(?:但|不过)?(?:{_IF})(?!.*(?:就|则|才|便|再|可以|应|须|要|先))|为(?:前提|条件|准|限)$"
    rf"|^(?:正|主要)?是?(?:{_BECAUSE})|^(?:原因|理由)"
)
LIMITS_THE_LAST = re.compile(
    r"^(?:但|不过|且|并|而且|并且)?(?:除非|前提|条件是|仅限|只限|限于)|为(?:前提|条件|准|限)$"
    rf"|^(?:正|主要)?是?(?:{_BECAUSE})|^(?:原因|理由)"
)
# Any sign of a condition. Only hidden clauses are searched for these, where a wide net is cheap.
LIMIT = re.compile(
    rf"{_IF}|须|需(?!求|要[0-9])|[应要]先|条件|为[准限]|限于|直到|等(?!于|级|同|价|额|自动)|待(?!遇)|的话|才(?!回本|盈利)"
    r"|而定|取决|够|充足|充裕|超[过出]|不足|允许|许可|批准|同意|授权|权限|确认|核[实对查验]|检查|[是能]否|有没有|满足"
    r"|符合|合适|适合|[时后前]$|超[限标]|[过偏][重高大]|吃紧|紧张"
)
_TRADE = (
    r"卖(?!点|方|盘|压|空|价|看)|[加减建开清平补降增调压撤控空满]仓|加码|减码|[增减]持|减半|[退进出入离]场|退出|了结|落袋|抛"
    r"|行权(?!价)|撤[单掉销]|买(?!方|盘|价|卖|力)|抄底|[挂下]单|展期|对冲|[换续]保"
)
# The state of the account is a reason for the advice beside it. A hidden instruction is none.
STATE = re.compile(
    rf"^(?:正|主要)?是?(?:{_BECAUSE})|[你您]|读者|账户|[仓户]位|[满空半重轻底]仓|持仓(?!量|最?集中|密集)|头寸"
    r"|敞口|保证金|融资(?![难成环担能责协条安计])|借款|杠杆|现金|余额|资金|购买力|预算|额度|浮[亏盈]|成本|(?<!日)均价|盈亏(?!平衡)|账面(?!价值)"
    r"|全仓|盖[住过满]|失去保护|靠(?!近[^，]{0,40}(?:集中|密集))[^，]{0,8}(?:看[跌涨]|期权|保护)"
    r"|持股(?!比例)|[现已仍还]持有|持有[约着了]?[0-9一二两三四五六七八九十百千]"
    r"|超[限标过出]|[过偏][重高大]|吃紧|紧张|够|不足|充[足裕]"
)
# Such a state stays one where a verb in it reads like an instruction.
SHORT = re.compile(
    r"(?:账户|现金|资金|余额|余钱|额度|购买力|保证金|融资|借款|预算|本金|净值|杠杆|权限|成本|[仓户]位|持仓|持股|头寸|敞口|占比)"
    r".{0,8}(?:不[足够多]|有限|超(?!级)|满|[过偏太][重高大多满低轻少集]|重(?![新估评启])|[紧缺够]|剩(?!余)|充[足裕]"
    r"|(?<![降提减增放调])[高低大少多轻]|没有|为负|用完|耗尽|受限)|(?:账户|权限).{0,8}(?:不[能可]|无法)"
    r"|(?:没有|缺乏?|剩|不够|超[过出]).{0,6}(?:现金|资金|余额|余钱|额度|购买力|保证金|预算|权限)"
)
INSTRUCTION = re.compile(
    r"^(?:也|就|再|先|可以?|则|且|并|所以|因此|同时|另外|建议|应该?|须|要|仍|都|才|(?:今|明|当)天|现在|立即"
    r"|随后|然后|其余|[0-9月日:美东前后 ])*(?:保留|继续|维持|撤|卖|买|把|将|不要?|别|挂|平|留|让|用|按|只|暂"
    r"|沿用|核[对查实验]|检查|确认|执行|设|取消|续|持有|止[损盈]|[减加清]|等|仅|以|从|在|看|拿|改|调|提|降)"
    rf"|继续(?:持有|拿)|照旧|^(?!.*(?:已(?!经?[持有])|刚|曾|了|昨|前天|上[周月次]|此前)).*(?:{_TRADE}|止[损盈]|保留)"
    r"|(?:单子?|授权|委托).*(?:有效|不用动|保留|不变)"
)
# The name of an order has the word for the trade in it and is no trade.
_SLIP = re.compile(
    r"(?:买入?|卖出?|限价|市价|止[盈损]|条件)+单(?!独|日|边|股|季|月|周|价)|(?<![再另补不要别先就可以重来各])挂单"
    r"|[旧新原]单(?!子)"
)
_SOME = r"[0-9一二两三四五六七八九十百千半几]+"
_ORDERED = r"(?:挂单|委托|订单|(?<!撤)单子?)"
# This tells how things stand with the reader, whatever it begins like.
_FACT = re.compile(
    rf"[你您]|读者|本人|账户|(?:持有|手[里上头中]|账上|仓里)[^，]{{0,6}}{_SOME}(?:股|张|手|份|成)"
    r"|(?:没有?|无|零|未)(?:任何)?(?:持仓|仓位|持股|头寸)(?!就|则|的|时)|[空满轻重半]仓$"
    rf"|{_ORDERED}[^，否]{{0,6}}(?:有效|生效|在途|[还仍]在|[没未]撤|排队|挂着|成交)$"
    r"|在手(?!订单)|在保(?![护持留证])|可卖数量[^，]{0,3}[0-9]|(?<![出实体])现持(?!续)|持有中"
    r"|[买成]入?[^，]{0,2}均价|[还仍]剩|基本(?:持平|回本|保本)|[占为]净值"
    r"|^[^，]{0,6}(?:部分|全部|尚未|还没|没有|未|已经?)成交了?$"
)
_TRADED = (
    r"(?:买|卖(?!点|方|盘|压|空|价|看)|抛|补|减半|[建加减清平]仓|[入离出进]场"
    r"|成交(?!量|额|价)|止[盈损](?!单|位|价|线)|行权(?!价))"
)
# The same said of nobody. A trade that is over, and what is left of it.
_LEFT = re.compile(
    rf"(?:已经?|刚刚?|昨[天日]|前天|上[周月次]|此前)[^，]{{0,6}}{_TRADED}|{_TRADED}[入出进掉回仓]?(?:了|过|到(?![0-9期])|完)"
    r"|[还仍](?:在(?:手|里|$)|没[^，]{0,4}(?:到期|回本|成交|卖|买|动))"
    r"|剩(?:下|余)?的?[^，按卖平清留等设继拿]{0,6}(?:股|张|手|份|成|美元|元|块|点)(?!.{0,6}(?:卖|平|清|留|等|设|按|分))"
    r"|账上|手[里上头](?!的)|卡里|兜里"
)
_PLANNED = re.compile(
    r"若|如果?|则|就跳|不[^，]{0,4}(?:买回|再买|接|补|重复)|[是能]否|有没有|[后时前]$|(?:后|(?<![之此])前)(?:再|才|就|卖|买|撤|设)|的话"
)
# What a rule for the reader's own affairs hid is a fact about them as well, unless it plainly speaks of
# something else, the arithmetic of a contract, the history of the stock or what others do and say.
_OWN = (PRIVATE, EXPOSURE, CONTEXT_RISK, CREDIT, CARRIED, INLINE_RISK, LEDGER)
_ELSEWHERE = re.compile(
    r"到期[^，]*(?:回本|盈利)|回本[^，]{0,8}(?:时间|保证|[年月天])|[年月天][^，]{0,4}(?:才能?|无法|难以?)?回本"
    r"|密集成交|成交量|大量|持仓量|未平仓|(?:最终|终端|普通|付费|活跃|企业)用户|[每一]张对应|要(?:一?整|满一)手"
    r"|一手(?:来源|资料|消息|信息|报道|证据)|份[^，]{0,8}(?:通知|申报|文件|报告|公告)|内部信|许可|已确认的"
    r"|成交价(?:可能|会)|长期持有的?(?:逻辑|前提|性价比|底气|理由|人|者)"
    r"|^(?!.*(?:[你您我]|仓|股|账|单|期权|成本|[亏盈买卖])).*[他她]"
)
# A hidden clause that begins like an instruction is one.
_BIDS = re.compile(
    r"^(?:(?:你|您|读者)(?:现在|应该?|可以?|要|须|需|不妨|最好)|也|就|再|先|可以?|则|且|并|均|所以|因此|同时|另外|建议|应该?"
    r"|须|要|仍|都|才|只(?!剩|有|成|到|是)|[今明当]天|现在|立即|尽快|及时|优先|随后|然后|其余|另行|同步|人工|手动|由?看板|到价|首次触及后"
    r"|通过后|任一成立|剩下的?|[0-9]+股|[0-9月日:美东前后元 ])*+"
    r"(?:保留|继续|维持|撤[掉销单回]?|卖(?!单|出单|点|方|盘|压|空|价|看)|买(?!单|入单|方|盘|价|卖)|把|将"
    r"|不要?(?!想|愿|敢|够|足|到|是|再?有|同|过|能|符|会|适|再持)|别|挂(?!着|的)|平(?!均|时|台)|留|让|暂|沿用"
    r"|核[对查实验]|检查|确认|执行|设|取消|续|持有|止[损盈](?!单)|减|加(?!上)|清|改|调|提前|降)"
    r"(?!.{0,4}(?:了(?!结)|过(?![高大低重])))"
)
# What is over, under way, wished for or said is a fact, however much it sounds like a step.
_HAPPENED = re.compile(
    r"了(?!结)|(?<![超不通越经度])过(?![高大重低轻多少于度夜桥程周])|已(?!经?持有|知)|曾|刚|尚|未(?!来|平仓|必)|没|昨|前天"
    r"|上[周月次]|此前|之前(?!不|先|别)|当时|说(?!明)|想|觉得|担心|希望|愿意|怕|偏好|打算"
    r"|成交(?!后|量|额|价|前|时)|有效|在途|挂着|[还仍]在"
)
THEN = re.compile(
    r"^(?:那么|那就|就(?!是|业|近|医|诊|职|读|任|地|此|算)|则|才|便(?!宜|利|捷|携)|否则|不然|随[后即]|然后|接着|届时|到时"
    r"|在?[之此其以]后(?![的续])|在[此这]之前(?!的)"
    r"|再(?!说|者|次|有|加上|度|融资|平衡|保险))"
)
COMPARED = re.compile(
    r"^(?:远|略|稍|仍|也|都|均|大幅|明显)?(?:低于|高于|超过|不及|不到|不足|等于|相当于|接近|比(?![特亚]))"
    # It points back at a price or a moment that is gone.
    r"|[这该那]个?(?:价[格位]?(?!值)|水平|位置)|[当那彼]时(?!代|任)"
)
ORDER = re.compile(_TRADE)
STEP = re.compile(_TRADE + r"|止损|止盈")
# With its condition gone, neither a hold nor a refusal says what was advised.
ADVICE = re.compile(
    STEP.pattern
    + r"|买|持有(?!性|者)|持股|拿[着住好稳]|继续拿|留[着下]|保留(?!所有权)|维持(?!保证金)|保持|观[望察]"
    r"|等[待候到等一它]|不动|不变|执行(?!官|长|副|董)|追(?![问索踪责溯])|操作|交易(?![量日所员额价]|时段|对手|活跃)"
    r"|[不别](?:再|要|用|必|急着)*补(?![贴助偿充税丁交])|调整|现状|原样|照旧|[动出下]手|[加减建清]不[了起]|[别不]要?[加动碰](?![力态摇])|仓位|敞口|控制风险"
    r"|[还归]还?[钱款债]|入金|重复|再挂|补[足上]?保证金|资金到账|换成现金|先看(?:着|看|$)|看着|歇|忍|耐心|着急|急[着于]"
    r"|抢[反跌]|[博搏]反弹|杀跌|高抛|低吸|逢[高低]"
    r"|^(?!.*(?:公司|英伟达|苹果|特斯拉|客户|厂商|机构|监管)).*(?:参与|介入|布局|[不只][做用]|改用|跳过|放弃|放一放|错过|不必"
    r"|量力|谨慎|保守|本金|再[说看]$)"
)
# Advice that gives its own time or ground.
GROUND = re.compile(
    r"财报|业绩|听证|指引|10-[KQ]|议息|会议|公[告布]|发布|披露|结果|消息|新闻|报道|传闻|[评降]级|需求|概率|可能(?!要|须|得|需)"
    r"|反弹|回[落升]|[跌涨](?!期权|保护)|估值|起诉|旧闻|治理|[0-9]万?亿"
    r"|(?<![不只才机可理体领误社协])会(?!员|计|费)|(?<![不只才可性智功动产节技])能(?![源力量耗效级])|被(?!迫|套)"
    r"|(?<!基)因(?![此而素子])|(?<!占)比(?![例重特亚])"
)
_FIRMS = (
    r"公司|企业|厂商|机构|客户|行业|板块|股东|高管|管理层|董事会?|内部人|分析师|基金|大户|散户"
    r"|做[空多]者|多头|空头"
)
# It can also tell of what others do. A step is not told of them.
_OTHERS = re.compile(
    rf"^[^不别勿先暂停对把将向跟给替为买卖追碰动操加减清平抛留拿等看]{{0,8}}(?:{_FIRMS})(?!的?(?:股票|股份|正股|个股|股$))"
    r"(?!.*(?:不[要宜应可该必能]|别(?![人的家处])|勿|先|应|须|暂|请|可以|最好|该|现在|[买卖加减]了?吧))"
)
# Words that bid, in a clause that need not name a trade.
_BIDDING = re.compile(
    r"可以(?!看出|说|理解|接受)|(?<![供对响反回适理相])应(?![收付用对急声允])|(?<![重主需必只])要(?![求素闻约点是么花多少再])"
    r"|(?<![率优领首])先(?![进前后生锋例])|(?<![特区分级类性个])别(?![人的家处名国])|不要|不必|不用|无需|不宜|最好(?!的)|建议|(?<!申)请(?!求)"
    r"|尽快|赶紧|马上|立[即刻]|果断|务必|暂(?!停|无|未|定)|不妨|宁可|千万|按(?:[市限现]|[收开]盘)价(?![计算格值])"
    r"|该(?=[^，]{1,3}(?:就|了$))"
)
# What a trade is made in is no ground for it, and neither is a name without anything said of it.
_OBJECT = re.compile(rf"(?:{_TRADE}|追|碰)(?!.*(?:到|至|等|待|直到|因|为了?|以[便免]|[，]))")
_THING = re.compile(
    rf"(?:[这那该本此其某哪]|任何)?[一几]?[家只支个档类些种份]?(?:{_FIRMS}|股票|股份|正股|个股|股价|价[格位]|标的|市场|大盘"
    r"|英伟达|苹果|特斯拉|台积电|博通|OpenAI|AMD|AWS|[A-Z]{1,5}(?![A-Za-z]))"
    r"|目前|现在|当前|今[天日]|明天|本[周月]|方面|来[说看讲]|而言|[的在上里中从对就这那只家看和与及、 ]",
)
# To chase a rise or to wait for a rebound gives no ground, though it names one.
_CHASE = re.compile(r"追[涨高跌]|杀跌|抢[反跌]弹?|[抢博等搏]反弹|抄底|逢[高低]|高抛|低吸")
LEVEL = re.compile(
    r"止[损盈][^0-9%]{0,8}[0-9][0-9.,]*+(?![%/成])|[0-9](?:美元|美金|元)?的?(?:收盘|触价|自动)*止[损盈]"
)
NOT = re.compile(r"[不没无别未勿]|暂停|停止|取消|终止|避免")
REFUSED = re.compile(
    r"(?:不要?|别|切?勿|不得|不应|不宜)(?:再|先|急于|急着)?(?:卖|减|清|平|抛|止损|离场|退出|行权)"
)
# What the word for a trade can also be part of, a refusal, an explanation or the name of a thing.
TALK = re.compile(
    r"[不没无别未非勿]|停止|暂停|取消|终止|避免|妨碍|维持|沿用|被|会|能|概率|是|的|因|比|想|算上|仍|本来|计划|则|冲突"
    r"|适合|收益|安排|方案|步骤|打算|[后时]$"
)
# A step due at a price can do without the clause that was hidden.
TRIGGER = re.compile(
    r"若|如果|只有|除非|一旦|万一|要是|[跌升涨突]破|跌穿|站[上稳]|[跌涨升][到至]|回落[到至]|反弹[到至]|回到|失守|收在"
    r"|触发|触及|达到|高于|低于|以上|以下|出现(?!金)|证实"
)
# What a number in a report can measure. The shares and the price of a trade are given without it.
ANCHOR = re.compile(
    r"股价|现价|市价|昨收|前收|收盘|开盘|盘[中前后]|[跌涨]|跳空|反弹|回[落升撤]|修复|升[至到]|站[上稳]|突破|失守|触及"
    r"|支撑|阻力|压力|均线|日线|周线|[前新年][高低]|[高低]点|区间|缺口|波动|振幅|成交量|量[能比]|换手|RSI|MACD|Delta"
    r"|营收|营业|毛利|净利|利润率|每股收益|EPS|业绩|财报|财年|[季年]报|10-[KQ]|8-K|指引|预期|共识|估值|市盈|市销|目标价"
    r"|季度?的?总?收入|收入(?:同比|环比|增[长速加]|下[滑降]|回落|超出|不及)"
    r"|评[级分]|把握|信心|分析师|机构|同[比行]|环比|增[长速]|下滑|落后|份额|出货|交付|销量|产能|资本开支|现金流|回购"
    r"|分红|股息|关税|利率|收益率|[国美]债|通胀|概率|可能|隐含|市场|行业|指数|大盘|标普|纳指|公司|管理层|监管|法[院案]|议息|听证"
    r"|英伟达|苹果|特斯拉|报价|出价|权利金|为时间付|时间价值|看[涨跌]|据报|报道|历史|过去|亿|止损|止盈"
    r"|库存|应收|可持有性|评估|[参众两]议?院|国会|委员会|白宫|法案|BIS|实体清单|芯片|GPU|OpenAI|AMD|AWS|博通"
    r"|台积电|客户|彭博|路透|日报|新闻|测试|beta|贝塔|不追|[先再点]看(?!着|看|$)"
    r"|需求|供[应给]|厂商|技术面|基本面|消息面|美联储|央行|政府|政策|竞争|对手(?!盘|方)|零部件|原材料|数据中心|算力|新品|产品"
    r"|车型|油价|金价|失业|就业|非农|[CP]PI|PCE|GDP|US[0-9]+Y|VIX|出口|管制|制裁|诉讼|判决|和解|罚款|黄仁勋|马斯克|库克",
    re.I,
)
# A sum has to name the company it belongs to. The going price alone could be worth it to the reader.
TOTAL = re.compile(
    r"折[合算]|换算|合[计共]|[一总]共|[共总]计|总[值额]|价值|市值|净值|本金|投入|花[了费]|付了|支付|到手|进账|赚|亏|打平"
)
FIRM = re.compile(r"公司|英伟达|苹果|特斯拉|客户|营收|亿|据报|报道")
_BUSINESS = re.compile(FIRM.pattern + "|芯片|工厂|当事方|现金流")
# What a trade was done at, even where the market is named beside it.
FILL = re.compile(
    r"^(?!.*(?:比|较|于)).*高出[约近]?[0-9一二两三四五六七八九十]"
    r"|^[还仍尚]?有?(?:资金|现金)?缺口[为是约有]*[$¥￥]?[0-9]"
    r"|每股(?!收益|盈[利余]|利润|亏损|经营|自由|现金|净资产|账面|分红|股息|股利|派|红利|指引|摊薄|基本)"
    r"|^(?:价[格位]|单价|均价)(?:大约|约)?[为是]?约?[$¥￥]?[0-9][0-9.,]*(?:美元|美金|元)?(?:左右|附近|上下)?$"
    r"|^(?:比|较|低于|高于|略?[低高]于|超过|接近|等于|约为)(?:当[日天]的?|昨[日天]的?|前一?日的?|周.的?)?"
    r"(?:收盘|开盘|现价|市价|昨收|前收|股价|最[高低])"
    r"|^(?:价[格位]|单价|均价)?(?:按|以|照|依|用)[^0-9]*(?:价格?|[0-9]天的|当天的?|当日的?)[^0-9]{0,3}"
    r"[$¥￥]?[0-9][0-9.,]*(?:美元|美金|元)?(?:计算?|算|成交|买[入进]|卖[出掉]|完成|执行)?$"
    r"|^(?:在|于)?(?:成交|买[入进]|卖[出掉]|下单|[入进离]场|[建加减清]仓|行权)(?:时|当[时天日]|那[天刻日]|后)"
)
# A sentence that begins like this has no subject of its own. It goes on from one before it.
LEANS = re.compile(
    r"^(?:只|仅|也|都|还|就|正好|恰好|刚好|大约|约|略|稍微?|远|几乎|基本)*"
    r"(?:比(?![特亚例重赛分])|较(?=[^，]*[0-9高低])|[低高]于|[接贴逼靠]近|超过|不到|差不多|相当于|等于|用的是|[就正恰好]是(?![股式说])"
    r"|为(?=[^，]*[0-9一二两三四五])|[离距](?=[^，]*[0-9一二两三四五六七八九十百半价])"
    r"|占(?!.*(?:营收|收入|利润|市场|份额|产能|出货|股本))(?=[^，]*[0-9一二两三四五六七八九十])"
    r"|分[一二两三四五六]|共[计有]?(?=[0-9一二两三四五六])|合计|[一二两三四五六][批笔次](?!准)|剩|还[剩差]"
    r"|其余(?=[0-9]|等|在)|另外?一[半批笔]|[下上]一[批笔]|第[一二三四][批笔次](?!准)"
    r"|[这那该此]一?[批笔](?![收融罚贷订投采合])|份额(?=[占达为是约到有]*[0-9一二两三四五六七八九十])|数量|手续费|佣金|含(?!义)|高出|低了|滑点|费用)"
    r"|^价[格位](?:[低高]于|接近|在|正|就)"
    # A move that does not say what moved.
    r"|^(?:[之此其]后|后来|至今|迄今|到(?:现在|目前|今天)|[从自打][那成买卖建][^，]{0,8}?[起来后]|已经?|又|再|一度"
    r"|目前|现在|累计|共|总共|仍|也|还|[只仅曾]|最多|最[高低]|大?约)*+"
    r"(?:[上下]?[涨跌]|升|回[落升调吐]|反弹|下滑)[了幅去掉]?(?:大?约|近|超过?|不到|至少)?[0-9一二两三四五六七八九十]"
    # What is left of a fill once its amount is gone.
    r"|^(?:[均都已全]|盘[前中后]|[收开]盘[前后]?|[当昨今][日天]|按计划)*+(?:完成|成交|执行)$"
    r"|^(?:[这本此]次)?分批(?:完成)?$|^有效期|^(?:[^，]{0,4}|[^，]{0,8}[前内])[一直始终持续都仍]*有效$"
    r"|^(?:[不未]?[含计]|扣除|除去)(?:了|入)?(?:佣金|手续费|税|费用)|^税[前后]$"
    # A return that is nobody's.
    r"|^(?:[均都也还已]|最终|最后|合计|累计|整体|总)*(?:收益率?|回报率?|盈利率?|毛利|净[赚赢]|浮[盈亏])(?:大?约|近|超过?|达到?|[为是有在了])*"
    r"[0-9一二两三四五六七八九十]+(?:\.[0-9]+)?(?:%|成|个点|倍)"
    r"|^[均都]?(?:[按以]?(?:美元|美金|人民币|港[币元])计[价算]?|按[^，]{0,4}汇率|按(?:收盘|开盘|市)价?计算?)$"
)
# All that can be left of a trade once its subject is gone, the prices, amounts and times and the words
# between them. A clause of nothing else only means something to whoever knows what it was said of.
_REST = re.compile(
    # Prices and places on the chart.
    r"(?:公司)?股价|成交价|[现市报单均差]价|价[格位差钱]?|[收开]盘价?|[昨前]收|最[高低]价?|[高低][点位]|新[高低]"
    r"|[均日周月年]线|区间|[缺关]口|支撑[位线]?|阻力[位线]?|压力位"
    # Amounts and what they count.
    r"|成交(?:量|额|量?加权)?|加权|平均|数量|股数|[金总数]额|总[数共计]|[合一共]计|一共|手续费|佣金|费用|滑点"
    r"|税[前后费]|到账|交割|结算|看[涨跌]|期权|合约|行权价|权利金|美[元金]|人民币|港[币元]|汇率|[元块]|分之|百分点"
    # Times, and the events that stand for one.
    r"|到期日?|财报|业绩|听证会?|公[布告]|发布|披露|美东|时间|周[一二三四五六日]|[上本这]个?[周月]"
    r"|[昨今前当明次同那去][一两]?[天日时刻年]|[早晚]上|凌晨|中午|[上下]午|[早午尾夜]盘|盘[前中后]|分钟|小时"
    r"|不久|刚过|时候|[年月日号天时秒刻钟周季底初晚]"
    # How one compares with the other.
    r"|相[同当差等近]|一[样致]|持平|等于|接近|[靠贴]近|超过|不[到足]|差不多|介于|附近|左右|上下|[上下]方"
    r"|[之其][间前后中内外上下]|以[上下内外前后]|[低高]于|[低高]出?|贵|便宜|正好|[恰刚]好|大[约概致]|几乎|基本"
    r"|稍微?|比较|相对|为准|对[应照]|参照|[略差远近这那正恰刚全踩]"
    # What was done, as far as it is only named.
    r"|计算|折[合算]|换算|[下起出以]来|算?起|完成|执行|赶[上在]|碰上|落在|[位处]于"
    r"|(?:买[入进]?|卖[出掉]?|[入进离出]场|[建加减清平]仓|进)[的时后价]"
    # Numbers, the words that count and those that join.
    r"|第|[零一二两三四五六七八九十百千万半几多整]+|分[别成为批]?|[股张手份成倍点档批笔次各每共首]"
    r"|[在于以按照从由自到至和与跟同比较为是就都均也还已经仍只仅约了着过的得有内后前之加减算计又再]"
    r"|[$¥￥%‰~–—/:：、()+\- ]|[0-9][0-9.,]*"
)
# Said by the way. It does not make a statement of a price or a time either.
_FILLER = re.compile(
    r"据(?:记录|统计|说|悉|了解|回忆|显示)(?:显示|来看|看)?|从[^，0-9]{1,4}[上中里]?(?:来看|看来?)|[^，0-9]{0,2}(?:来[说讲看]|地[说讲])"
    r"|说白了|说实话|(?:老实|坦白|坦率|简单|具体|确切|准确|严格|总体)地?来?[说讲]|(?:换句话|也就是|可以|应该)说"
    r"|事实上|实际上|其实|确实|的确|果然|果真|竟然?|居然|显然|当然|自然(?!年|日|月|人|灾|语)|无非|不外乎?|反正|总之|总算|终于|最终|最后"
    r"|毫不意外地?|意外地?|不料|没想到|好在|幸好|幸亏|如愿|顺利地?|[很不碰赶凑刚正恰]巧|巧的是|恰恰|偏偏|干脆|索性"
    r"|整整|足足|不多不少|不偏不倚|差一?点|一口气|一次性|统统|悉数|通通|一律|一概|大体上?|大抵|约莫|估摸着?|估计|想必"
    r"|事后看?来?|那会儿?|这会儿?|按(?:收盘|开盘)?口径|按比例(?:算|计算)?"
)
# The price at which something happened, told as its time.
_REACHED = re.compile(
    r"(?:股价|价格|现价)?[下上]?(?:[跌涨升冲摸探]|回[落升调]|反弹)[到至在了]?[$¥￥]?[0-9][0-9.,]*(?:美元|美金|元)?"
    r"(?:附近|左右|上下)?的?(?:时候?|那[天刻时]|之?后|当[天日时])"
)
_COUNTED = re.compile(
    r"[0-9零一二两三四五六七八九十百千万半价元币线年月周日天时晚午]|[收开]盘|盘[前中后]|[高低][点位]|支撑|阻力"
)
# What stands beside a hidden trade can go on about it in any words. So a price there needs the market or a
# company at its head. Named further on, they are only what the trade was compared with.
_OPENING = (
    r"(?:但是?|而|且|并且?|不过|同时|然而|尽管|虽然?|即使|即便|就算|哪怕|因为?|由于|鉴于|考虑到|所以|因此|因而|于是"
    r"|如果?|若|一旦|只要|只有|除非|万一|要是|假如|当|待|等到?"
    r"|另外|此外|其中|其|以及|目前|当前|现在|如今|眼下|近期|最近|短期|中期|长期|短线|上方|下方|上行|下行|正式"
    r"|下[次一]|今[天年日]|昨[天日]|明[天年日]|[本上下]个?[周月季年]|周[一二三四五六日]|盘[前中后](?![价在于跌涨报高低])"
    r"|(?:开盘|收盘|财报)(?:[前后时]|当[天日]|次日)|(?:20[0-9]{2}年?)?[0-9]{1,2}月(?:[0-9]{1,2}日|[底初中]|[上中下]旬)?"
    r"|[0-9]{1,2}日|[0-9]{1,2}:[0-9]{2}|美东|截至|自|从|到(?!期)|仍|也|都|还|已经?|正在?|再|又|一度|可能|或者?|整体|全球"
    r"|美国|中国|前[一二两三]?[天日周]|第[一二三四]季度?|[这该][起项篇场家则条类](?!件)|的|[ 、:：“”《》])*+"
)
_MOVES = (
    r"[跌升涨突冲]破|跌穿|站[上稳回]|回[落升调撤吐踩]|反弹|跳空|失守|守[住不]|收[在于盘涨跌高低]|触[及发](?!价|条件|点)"
    r"|[上下]?[涨跌]|[上下][行探]|走[高低]|冲高|升|降"
)
_HEADED = re.compile(
    rf"^{_OPENING}(?:{ANCHOR.pattern}|{FIRM.pattern}|{_MOVES}|期权|花旗|高盛|摩根|瑞银|美银|贝尔德"
    r"|每股(?:经营|自由)?(?:收益|盈[利余]|利润|亏损|现金|净资产|账面|分红|股息|股利|派)"
    r"|到期的?(?:看[涨跌](?:期权)?|期权|合约)的?(?:报价|[买卖出]价|价[格位]|权利金|隐含|成交量|未平仓|[^，0-9]{0,3}[贵便高低])"
    r"|到期[、的]?(?:行权价)?[0-9.]+(?:美元|元)?(?:行权价)?的?看[涨跌][^，]*(?:占|只?要花?|报价|权利金|现价|[买卖]价|出价|隐含)"
    # Or it says what a price on the chart is.
    r"|(?:[$¥￥]?[0-9][0-9.,]*+(?:美元|美金|元)?(?:以[上下]|附近|左右|一带|[上下]方|这[一道个]*|[到至和与、~–—-])*+)++"
    rf"(?:{_MOVES}"
    r"|[^，是有为0-9]{0,6}[仍也还正都]?(?:是|有|为|存在|构成)[^，]*(?:支撑|阻力|压力|均线|[高低]点|前[高低]|缺口|关口|密集|集中)))",
    re.I,
)
_PRICED = re.compile(r"[0-9](?:美元|美金|元|块)|[$¥￥][0-9]")
_LARGE = re.compile(r"[0-9]\s*(?:万?亿|兆)|(?<!于)(?<!是)(?<!为)目标价|为时间付")
# A part of a day's volume is the size of a trade.
_SHARE = re.compile(
    r"^(?!.*(?:空头|卖空|机构|暗池|大宗|散户|做市商|期权|看[跌涨]|盘[前后]|夜盘|尾盘|板块|行业|ETF|个股)).*"
    r"(?:成交[量额]|交易[量额]|换手|占(?:到|了)?[^，]{0,4}(?:全[天日]|当[天日]|日均|市场))"
    r"[^，0-9一二两三四五六七八九十百千万]{0,12}"
    r"(?:[0-9.]+\s*%|[百千万]*分之[零点一二两三四五六七八九十0-9]+|[一二两三四五六七八九十]成)"
)
_BY = (
    r"^(?:但是?|而|且|并|不过|同时|也|都|还|已经?|正|再|又|只|仅|就|才|仍|大?约|大概|大致|几乎|基本|完全|正好|恰好|刚好|恰"
    r"|刚|略|稍微?|差不多|其实|实际上?|当时|于是|所以|因此|[ 、])*"
)
# A clause that begins by placing, timing or measuring something says it of whatever stood before it.
_PLACED = re.compile(
    rf"{_BY}(?:在|于|与|和|跟|同(?!比|期|时|一|样|行|业|类)|对应|对照|参照|对标|等同|等于|相当|接近|靠近|贴[近着]"
    r"|紧[贴挨邻]|挨着|临近|逼近|介于|处[于在]|位于|落[在于到]|踩[在着]|卡在|停在|定在|设[在为于]|挂在|守在|围绕|绕着"
    r"|[沿顺]着|按(?!计划|照计划)|以(?!及|便|免|后|前|上|下|来|色|太)|照(?!旧|常|样|原|上)|依(?!旧|然|法|赖)|用的?是)"
)
_WHILE = re.compile(
    rf"{_BY}(?:趁|[恰正适时]逢|[正时恰适]值(?!得)|(?:赶|碰|遇|撞)[上在到]|正当|正是|发生在|出现在|完成[于在]"
    r"|[从自打]那)"
)
_MEASURED = re.compile(
    rf"{_BY}([^，0-9是为有被把盖没无未不]{{0,6}}?)"
    r"(?:规模|总量|体量|量级|数量|数目|比例|占比|比重|金额|总额|价格|价[位钱]|[均单]价|时间|时[点刻段机]|日期|日子|钟点"
    r"|触发[价点]|触发条件|有效期|期限|[次股张]数|批次|速度)(?!表|线|窗口|价值|安排|战|较量|和|、)"
    rf"(?!(?:又|再|也|都|还|已经?|一度|多半|可能|会|将|正在?|随后|仍|没有?|未|大幅|小幅)*(?:{_MOVES}))"
)
# Whose size, price or time it is.
_WHOSE = re.compile(
    rf"{ANCHOR.pattern}|{FIRM.pattern}|业务|订单|合同|融资|发行|罚款|项目|采购|投资|贸易|债|贷|许可|条款|调查|诉讼"
    r"|步骤|计划|节点|方案|事件|权利金|生产|复[产工]|投产|开工|发货",
    re.I,
)
# A move of the market that is told, and does not only say when or where.
_TOLD_MOVE = re.compile(
    rf"(?:{_MOVES}|受阻|承压|受压|走[强弱高低]|有[^，]{{0,6}}(?:支撑|阻力|压力)|获得?[^，]{{0,4}}支撑|增[长加]|减少|下滑|扩大"
    r"|收窄|披露|公布|发布|宣布|举行|召开|作证|起诉|报道|称|说)(?!期权|保护)"
    r"(?![^，]*(?:的|时|时候|后|前|那[天刻]|当[天日]|之间|期间)[^，]{0,8}$)"
)
_NOMINAL = re.compile(
    r"(?:买[入进到]?|卖[出掉]?|成交|[建加减清平]仓|[入进离出]场|执行)了?(?:的|时|后|价|点|那|当)"
)
_FIGURE = re.compile(
    r"[0-9]|[一二两三四五六七八九十百千半几](?:美元|元|股|张|手|成|倍|分|刻|[天日周月年小]|个|批|笔)|[开收]盘|盘[前中后]"
    r"|[上下]午|[早午尾]盘|周[一二三四五六日]|分钟|小时"
)
_COUNTS = re.compile(
    _FIGURE.pattern + r"|最[高低]|[零一二两三四五六七八九十百千万半几数]+(?:分之|来[个分天]|多|余)|时候|时间"
)
# A figure counted from a moment that is not named.
_SINCE = re.compile(r"[从自打]那|那[时天刻次日]?(?:[之以]?后|起)|[此其]后(?!续)|后来")
# The stock or a level of its chart, with its own verb, is told of the market.
_TOLD = re.compile(
    r"^[0-9、和与日周月年均线]*(?:线|前[高低]|支撑[位线]?|阻力[位线]?|压力位)[都也仍还大约正]*(?:在|是|为|位于|处于)"
    r"|^(?:公司|该股|目前|当前|现在|[昨今前]天|[昨前]日|上?周[一二三四五])*(?:股价|[收开]盘价|[昨前]收(?:盘价)?)"
    r"(?:目前|当前|现在|[仍也还已正都]|大?约|[收开]盘)*"
    r"(?:在|为|是|有|报|收|近|[接贴靠]近|[低高]于)(?!.*[时后]$)"
    r"|^[$¥￥]?[0-9][0-9.,]*(?:美元|美金|元)?(?:附近|左右|一带|上方|下方)?[还也仍]?[有是为][^，]{0,8}"
    r"(?:支撑|阻力|压力|均线)"
)
# An amount behind the letters of its currency. US10Y and US 10年 name a bond.
_CURRENCY = re.compile(
    r"(?<![A-Za-z])(?:(?:USD[TC]?|HKD|CN[YH]|RMB|EUR|GBP|JPY|TWD|NTD|KRW|CAD|AUD|SGD|CHF)(?=\s*[0-9])"
    r"|US(?=\s*[0-9]+(?:[.,][0-9]+)*(?![0-9A-Za-z年]|[.,][0-9])))",
    re.I,
)
_DATE = re.compile(
    r"(?:20)?\d\d年[底初中]?|\d{1,2}月(?:\d{1,2}日|[底初]|[上中下]旬)?|\d{1,2}日|20\d\d-\d\d(?:-\d\d)?|\d{1,2}[:：]\d\d"
    r"|(?<![\d.])\d{1,4}(?:\.\d)?个?(?:分钟|小时|天|周|月|年)|24/7"
    r"|(?<![A-Za-z])[A-Za-z]+-?\d+[A-Za-z]*|第?[一二三四1-4]季度?|[一二两三四五六七八九十]{1,8}个?(?:年|月|周|天|日|季|小时)"
    r"|美东|周[一二三四五六日]"
)
_MOMENT = re.compile(
    _DATE.pattern
    + r"|时间|[上本下这]个?[周月]|[昨今前当明次][天日晚]|[早晚]上|凌晨|中午|[上下]午|[早午尾夜]盘|盘[前中后]"
    r"|开盘|收盘|财报|听证会?|公布|发布|披露|用时|不到|第|之|就|[点半整钟秒]|分钟|小时"
    r"|[0-9零一二两三四五六七八九十前后时天周日在于的约是为 ]"
)
# A day named after what happened on it.
_DAY = re.compile(
    r"^[^，]{1,8}(?:[当那][天日晚刻]|[前后]一?[天日晚夜周]|次日|[日息红权会报]的?[前后]|前[夕后]|之际|那会儿?"
    r"|当口)$"
)
# English within a Chinese text. These rules cannot tell what it leans on.
FOREIGN = re.compile(r"^(?!.*[一-龥]).*[A-Za-z]{2}")
_NUMBER = re.compile(
    r"[0-9]|(?!万一|一一|千万[别不])[零一二两三四五六七八九十百千万]{2,}"
    r"|[一二两三四五六七八九十百千万半几数]\s*(?:美元|美金|元|块|股|张|手|份|成(?![立交功本为长品熟果])|倍|半)"
)


def counted(words: str) -> bool:
    """Whether it gives a price or an amount. A date and a span of time are neither."""
    return bool(_NUMBER.search(_DATE.sub("", _CURRENCY.sub("$", words))))


def _paid(words: str) -> bool:
    """An amount worded like the price or the sum of a trade."""
    if not counted(words):
        return False
    words = _CURRENCY.sub("$", words)
    return bool(FILL.search(words) or (TOTAL.search(words) and not FIRM.search(words)))


def loose(words: str) -> bool:
    """An amount that no longer says what it belongs to."""
    if not counted(words):
        return False
    return _paid(words) or not (ANCHOR.search(words) or (TRIGGER.search(words) and STEP.search(words)))


def _dated(words: str) -> bool:
    if _DAY.search(words):
        return True
    return bool(re.search(r"[年月周日天时前后午盘点晚钟]|\d[:：]\d\d", words)) and not _MOMENT.sub("", words)


def _headless(words: str) -> bool:
    """A price, a size or a moment told of something that the clause does not name."""
    if _SHARE.search(words) or (_SINCE.search(words) and _FIGURE.search(words) and not IF.search(words)):
        return True
    # What was sold, at the price it was sold at or by then, is no advice to sell.
    if _LARGE.search(words) or ADVICE.search(_NOMINAL.sub("", words)):
        return False
    measured = _MEASURED.search(words)
    if measured and not _WHOSE.search(measured[1]):
        return True
    if _WHILE.search(words) and _FIGURE.search(words):
        return True
    if _PLACED.search(words) and _FIGURE.search(words) and not _TOLD_MOVE.search(words):
        return True
    if not _PRICED.search(words) or IF.search(words) or (TRIGGER.search(words) and STEP.search(words)):
        return False
    return not (_HEADED.search(words) or _TOLD.search(words))


# Who says something, or as of when, and nothing of what it is.
_LEADS_IN = re.compile(
    r"^(?!.*(?:[未没无不若如是将只需要等先]|最迟|人工|手动|券商|[开收]盘)).*(?:确认|披露|(?<![简名职所])称|表示|显示|指出|写明|透露|宣布|认为|强调|提到|承认)$"
    r"|^截至(?!.*[未没无不有为是]).*(?:[年月日天底末前止时]|[0-9]|目前|当前|发稿|收盘)$"
)


def _subjectless(words: str) -> bool:
    """A figure or a time that is said of whatever stood before it."""
    if not _COUNTS.search(words) or IF.search(words) or (TRIGGER.search(words) and STEP.search(words)):
        return False
    return not (_HEADED.search(words) or _TOLD.search(words))


def _scrap(words: str) -> bool:
    """A price, an amount or a time that no subject and no verb ties to the market."""
    if _DAY.search(words):
        return True
    words = _FILLER.sub("", words) or words
    if LEANS.search(words) or _dated(words) or _headless(words):
        return True
    bare = _COUNTED.search(words) and not _REST.sub("", _REACHED.sub("", words))
    return bool(bare) and not _TOLD.search(words)


def _closed(text: str) -> str:
    """Chinese is written both with and without spaces around its numbers."""
    return re.sub(r"(?<=[0-9$¥￥]) +(?=[一-龥%])|(?<=[一-龥]) +(?=[0-9$¥￥])", "", text)


def orphaned(text: str, *, after: bool = True) -> bool:
    """An amount without its subject, or after a cut a step without its condition, however far away."""
    words = [w for w in (part.strip() for part in re.split(r"[，,；;。！？!?\n]+", _closed(text))) if w]
    return bool(words) and bool(
        (after and THEN.match(words[0]))
        or loose(words[0])
        or any(map(_paid, words))
        or LEANS.search(words[0])
        or all(map(_scrap, words))
    )


def _joints(tokens: list[str]) -> list[list[list[int]]]:
    """The clauses of each sentence, by the parts that a semicolon separates."""
    sentences: list[list[list[int]]] = [[[]]]
    for i, token in enumerate(tokens):
        if not BREAKS.fullmatch(token):
            if token.strip():
                sentences[-1][-1].append(i)
        elif re.search(r"[。！？!?\n]|\.", token):
            sentences.append([[]])
        elif re.search(r"[;；]", token):
            sentences[-1].append([])
    return [s for s in ([part for part in s if part] for s in sentences) if s]


def _words(text: str) -> str:
    return _closed(plain(REFERENCE.sub("", text)).strip(" …“”‘’\"'()【】《》*#>-—–"))


def _step(words: str) -> bool:
    if LEVEL.search(words):
        return False
    return bool((STEP.search(words) and not NOT.search(words)) or REFUSED.search(words))


def _bare(words: str) -> bool:
    """An order to trade that gives neither its price nor its reason."""
    words = re.sub(r"(?:仍|还是|继续)?(?:按|照|依)照?(?:原|既)?定?(?:计划|方案|安排)|[0-9]+%", "", words)
    trade = ORDER.search(words) or re.fullmatch(r"[^0-9]*止[损盈](?![位线价单点]|上移|下移)[^0-9]*", words)
    return bool(trade) and not (TALK.search(words) or CUSTOMER_CUT.fullmatch(words))


def _groundless(words: str) -> bool:
    """Anything that gives neither a time nor a ground and does not describe the market."""
    bare = _CHASE.sub("追", words)
    if TRIGGER.search(bare) or LEVEL.search(bare):
        return False
    if not (ADVICE.search(bare) or _BIDDING.search(bare)):
        return not (GROUND.search(bare) or (ANCHOR.search(bare) and _THING.sub("", bare)))
    traded = _OBJECT.search(bare)
    reason = bare[: traded.end()] if traded else bare
    return not (GROUND.search(reason) or _OTHERS.search(reason))


def _instructs(words: str) -> bool:
    """Whether a hidden clause said what to do. Any other can be the reason for what stands beside it."""
    if _FACT.search(words):
        return False
    bare = _SLIP.sub("单", words)
    if _BIDS.search(bare):
        return True
    return not _HAPPENED.search(bare) and bool(INSTRUCTION.search(bare))


def _of_the_account(words: str) -> bool:
    """Whether a hidden clause told what the reader's account looks like."""
    if _BUSINESS.search(words) and not re.search(r"[你您]|读者|账户", words):
        return False
    planned = _PLANNED.search(words)
    if SHORT.search(words) or _FACT.search(words) or (_LEFT.search(words) and not planned):
        return True
    if _instructs(words):
        return False
    own = not (planned or _ELSEWHERE.search(words)) and any(rule.search(words) for rule in _OWN)
    return own or bool(STATE.search(words))


def unsupported(
    tokens: list[str], output: list[str], lost_too: Iterable[int] = (), *, personal: bool = False
) -> list[str]:
    """Cut what stood on a clause that was cut.

    Without its condition an instruction reads as an order to everyone. An
    amount beside a hidden fill still says what was paid. What is lost for
    another reason was no reason itself, and nothing can rest on it either.
    What the model called ``personal`` tells of the reader in whatever words.
    """
    cut = {i for i, shown in enumerate(output) if shown == MASK}
    if not cut:
        return output
    clause = {i: _words(token) for i, token in enumerate(tokens)}
    said = {i: clause[i] if output[i] in (t, MASK) else _words(output[i]) for i, t in enumerate(tokens)}
    chinese = bool(re.search(r"[一-龥]", "".join(tokens)))
    stray = set()
    for i, token in enumerate(tokens):
        # A fixed wording that took the place of a clause has no number left. That of a heading or of
        # a list item is no amount.
        numbered = (
            tokens[i + 1 : i + 2]
            and tokens[i + 1].startswith(".")
            and (not i or "\n" in tokens[i - 1])
            and re.fullmatch(r"[\s#*_>-]*\d{1,2}", token)
        )
        if (not numbered and loose(said[i])) or (chinese and FOREIGN.search(said[i])):
            stray.add(i)

    def advice(clauses: list[int]) -> set[int]:
        return {i for i in clauses if ADVICE.search(clause[i])}

    def unmet(i: int) -> bool:
        return i in cut and bool(UNMET.search(clause[i]))

    gone = cut.union(lost_too)
    sentences = _joints(tokens)
    order = [i for sentence in sentences for part in sentence for i in part]
    beside = {i: {*order[max(0, n - 1) : n], *order[n + 1 : n + 2]} for n, i in enumerate(order)}
    lost = False
    for sentence in sentences:
        limits = [any(i in cut and LIMIT.search(clause[i]) for i in part) for part in sentence]
        for n, part in enumerate(sentence):
            # A condition alone between two semicolons belongs to the steps on either side.
            limited = limits[n] or any(
                limits[m] and len(sentence[m]) == 1 for m in (n - 1, n + 1) if 0 <= m < len(sentence)
            )
            governed = triggered = False
            for i in part:
                words = clause[i]
                if i in cut:
                    governed, triggered = governed or bool(PREMISE.search(words)), False
                elif governed or (lost and (THEN.match(words) or COMPARED.search(words) or i in stray)):
                    gone.add(i)
                elif triggered or TRIGGER.search(words):
                    triggered = True
                elif (limited and _step(words)) or (beside[i] & gone and _bare(words)):
                    gone.add(i)
                lost = i in gone
            for i, following in zip(part[-2::-1], part[:0:-1], strict=True):
                if following in gone and i in stray:
                    gone.add(i)
            for m, i in enumerate(part):
                if unmet(i):
                    # An "if" in the middle may be about what follows. Advice with its own price stays.
                    sure = m == len(part) - 1 or LIMITS_THE_LAST.search(clause[i])
                    gone |= {j for j in advice(part[:m]) if sure or not TRIGGER.search(clause[j])}
                    if sure:
                        gone |= {j for j in part[:m] if not ANCHOR.search(clause[j])}
            if n and len(part) == 1 and unmet(part[0]):
                gone |= advice(sentence[n - 1])
    flat = [[i for part in sentence for i in part] for sentence in sentences]
    pairs = list(pairwise(flat))
    for before, after in pairs:
        if gone.issuperset(before) and unmet(before[-1]):
            gone |= advice(after)
    for before, after in reversed(pairs):
        if gone.issuperset(after):
            if all(i in stray or _dated(clause[i]) for i in before):
                gone.update(before)
            elif len(after) == 1 and unmet(after[0]):
                gone |= advice(before)
    # A hidden clause can be the reason for the advice on either side of it, unless it was an instruction
    # itself. On what the account looks like everything leans that gives no ground of its own.
    inside = {i: n for n, sentence in enumerate(sentences) for part in sentence for i in part}
    last = {part[-1] for sentence in sentences for part in sentence}
    scrap = {i for i in order if _scrap(said[i])}
    grounds = {i for i in order if i not in scrap and not _groundless(clause[i])}

    def of_the_account(i: int) -> bool:
        # An English headline has no Chinese words to give a ground in.
        return personal or (chinese and _of_the_account(clause[i]))

    def unnamed() -> None:
        """What goes on about the account, or leads up to it, without a subject of its own."""
        for line in (order, order[::-1]):
            beside = None
            for i in line:
                if i in cut:
                    beside = inside[i] if of_the_account(i) else None
                elif i not in gone and beside is not None:
                    near = line is order or inside[i] == beside
                    if near and output[i] == tokens[i] and _subjectless(said[i]):
                        gone.add(i)
                    else:
                        beside = None

    def unreasoned() -> None:
        founded = {inside[i] for i in grounds - gone}
        for line in (order, order[::-1]):
            led, account = None, False
            for i in line:
                words = clause[i]
                if i in cut:
                    if line is not order and i not in last and IF.search(words):
                        # An "if" with a step of its own says nothing of what stands before it.
                        continue
                    if of_the_account(i):
                        led, account = inside[i], True
                    elif not _instructs(words):
                        led = inside[i]
                elif i not in gone and (account or led is not None):
                    # A fixed wording that took the place of a clause names its own condition.
                    fixed = output[i] != tokens[i]
                    if account:
                        # What the account looks like can be the reason for a step anywhere in the text,
                        # in whatever words. Only a ground in the sentence of that step shows another one.
                        leans = led is not None or (not fixed and inside[i] not in founded)
                    else:
                        leans = not fixed and bool(ADVICE.search(words))
                    if leans and _groundless(words):
                        gone.add(i)
                    elif i not in scrap:
                        led = None

    told = any(map(of_the_account, cut.intersection(order)))

    def adrift() -> None:
        """What stays in between does not tell what an amount or a step belongs to."""
        first = min(gone)
        before = None
        for line in flat:
            scraps = scrap.intersection(line)
            near = not gone.isdisjoint(line)
            if near:
                gone.update(i for i in stray.intersection(line) if not ADVICE.search(clause[i]))
            for i, following in zip(line, [*line[1:], None], strict=True):
                # The time or the measure of what follows is no scrap, nor is its number in a list.
                stands = following is not None and following not in gone and following not in scraps
                opens = stands and (
                    (i == line[0] and before not in gone)
                    or _dated(said[i])
                    or re.fullmatch(r"第?[一二三四五六七八九十]", said[i])
                )
                if i in scraps and not opens and (near or before in gone):
                    gone.add(i)
                before = i
            # A price or a time can be all that is left of a sentence.
            short = told and sum(len(said[i]) for i in line) <= 18
            loose_ends = {i for i in line if short and output[i] == tokens[i] and _subjectless(said[i])}
            if gone.union(scraps, loose_ends).issuperset(line):
                gone.update(line)
            for i in line:
                leans = i in stray or LEANS.search(said[i]) or (i > first and THEN.match(clause[i]))
                if i not in gone and not leans:
                    break
                gone.add(i)
            for i in reversed(line):
                if i not in gone and (i == line[-1] or not _LEADS_IN.search(said[i])):
                    break
                gone.add(i)

    gone |= {i for i in stray if _paid(said[i]) or FOREIGN.search(said[i])}
    # A statement that goes was no ground for the advice behind it either.
    for _ in range(8):
        size = len(gone)
        unnamed()
        unreasoned()
        adrift()
        if len(gone) == size:
            break
    else:
        gone.update(order)
    return [MASK if i in gone else shown for i, shown in enumerate(output)]


# How the clauses of one part of a sentence hang together. A condition of its own starts afresh.
_WHEN = (
    r"若|如果|如(?![何此今同期下上实故常数约愿是])|只有|只要|假如|假设|倘|一旦|万一|要是|但凡|凡是?"
    r"|当(?!前|日|天|地|时|季|年|月|晚|周|下|然|初|中|作|成|选|局|事|期|晨)"
)
_AFRESH = re.compile(rf"^(?:但是?|不过|而|另外)?(?:{_WHEN})")
_CONDITION = re.compile(
    rf"^(?:但|而|且|并且|不过|同时|并|也|正|主要)?是?(?:{_WHEN}|{_BECAUSE})|若(?!干)|如果|一旦|万一|要是|除非|假如|倘|前提"
)
_TIME = re.compile(
    r"(?:的话|前提下|情况下|为前提|[之以][前后]|(?<!小)时|(?<![此今最落])后(?:才|再)?(?:启用|生效)?|(?<![目当此提])前)$"
)
_ANSWER = re.compile(
    r"就|则|(?<!刚)才(?![能华智])|便(?![宜利捷])|再(?![次度])|可以|(?<!需)要(?!求)|应(?!收)|须|会(?!议|计|员)|将(?!来)"
    r"|不(?:买|卖|动|加|减|追)|可能|多半|说明|意味"
)
# A clause that concludes rests on the one before it.
_CONCLUDES = re.compile(
    r"^(?:则|否则|不然|那[么就]|[都均](?!线)|一律|(?:然后|可以?|才|也)?再(?!融资|保险|生|次|度))"
    r"|^[^，]{0,10}?(?:(?<![成高造])就(?!是|业|近|医|诊)|(?<![刚人天])才(?![能华智刚])|(?<!方)便(?![宜利捷]))"
)
# What is due where the condition before it does not hold.
_ELSE = re.compile(r"^(?:否则|不然)")
# It leaves its point to the next one.
_OPENS = re.compile(
    r"^(?:但|而|且|不过|同时|也|正|主要|所以|因此)?(?:虽然?|尽管|即[使便]|就算|哪怕|[无不]论|不管|不[仅但光只]|不单(?!独)|不是"
    r"|除了|除此(?:之外|以外)?$|除非|与其|宁可|[一二三]是|首先|一方面|一边|既(?![有定往]))"
    r"|^(?:[按依]照?|根?[据據]|以(?!及)|对于?|关于|至于|相[比较]|参[考照])[^，]*"
    r"(?:报价|[现均]价|价格|口径|[计估推测]算|数据|文件|报告|报道|说法|消息|公告|转述|情[形况景]|统计|之下)$"
    r"|^[^，]{0,8}(?:来[看说讲]|而言|方面)$"
    r"|(?:是|(?<!行)为|在于|包括|例如|比如|认为|表示|指出|声称|称|透露|强调|警告|写道|说|回应|显示|承认|估计|预计|以及"
    r"|(?:[社报台网刊体日]|路透|彭博|[A-Za-z0-9])报道|[:：、—(（“])$"
)
# Whom or what a statement is about, named at its head.
_ABOUT = re.compile(
    r"^(?:但是?|而(?!不是|非)|不过|然而|同时|另外|此外|目前|当前|现在|[今昨前]天|[上本]?周[一二三四五六日]?|最近|近期|截至[^，]{0,14}?|(?:20[0-9]{2}年)?[0-9]{1,2}月(?:[0-9]{1,2}日)?"
    r"|[一二三四]季度|全年|单季|过去[^，]{1,6}?|近[0-9一二两三]+个?[天日周月年]|最新|正式|所有|多家|部分"
    r"|[ “《])*+"
    r"(?:公司|英伟达|苹果|特斯拉|客户|供应商|厂商|对手|黄仁勋|马斯克|库克|董事会|管理层|监管|证监会|司法部|商务部|国会"
    r"|[参众两]议?院|委员会|议员|法院|特朗普|美联储|白宫|政府|SEC|BIS|EDGAR|10-[QK]|8-K|营业收入|营收|收入|毛利率?|净利|盈利"
    r"|(?:自由|经营)?现金流|交付|应收|库存|股本|市[盈销净]率|市值|估值|[财季年]报|业绩|指引|报道|新闻|消息|标题|文章|听证|行业|需求"
    r"|出口|关税|许可|规则|法案|文件|证词|纪要|股价(?![低高]于|不)|大盘|技术面|基本面|成交量|均线|反弹|历史|可持有性|隐含波动|市场(?!隐含)"
    r"|台积电|博通|微软|亚马逊|谷歌|彭博|路透|[英外美]媒|媒体|华尔街|机构|分析师|内部人|[空多]头|产能|软件|服务|芯片|中国|美国|欧盟|台湾"
    r"|单[条篇]|AMD|AWS|H[0-9]+|[A-Z][A-Za-z]*[a-z]{2,})"
)
_DECLINES = re.compile(
    r"^(?:(?:在|等)?(?:[0-9月日:]+|本?次|财报|听证会?|业绩|结果|消息|今天|目前|现在|当前|暂时?|先|也|都|仍|继续|本?计划|会|日)"
    r"(?:公布|发布|出来|落地|明朗)?(?:之?[前后])?)*+"
    r"不(?:(?:要|再|会|宜|必|急于|建议|在现价|在高位|提前|主动)?(?:加仓|加也不减|加不减|加减仓|追[高涨买]?|买入?|建仓|开仓|新增"
    r"|挂买单|挂单|抄底|抢反弹|摊低成本|重复买入)(?!.*(?:而|因|只|除非))|[因为][^，]{2,30}(?:[加减清]仓|买|卖|追[高涨]))"
)
# An order that is placed, changed or taken back is no line of the plan. It depends on what was hidden.
_PLACES = re.compile(r"[改换]成?|挂|启用|恢复|设置|[上下]移|取消|撤|停止|执行")
_STEPS_OUT = re.compile(
    r"(?:卖[出掉]?|[退出离]场?|[清减加]仓|买入|止[损盈]|兑现|持有)(?:(?:全部|剩余|所持|持仓|持股|股份|的|一半|[0-9]+%|[一二三四五六七八]成|三分之[一二])*)$"
)
# Not to sell needs a reason, and it was hidden.
_HOLDS_OFF = re.compile(
    r"(?:不(?!高于|低于|超过|足|到|及|等|保证|变|是|能)|别|无需|勿)[^，]{0,14}?(?:卖|止损|退出|[清减]仓|砍)"
)
_ASKS = re.compile(r"[是能]否|有没有|有无|会不会|是不是")
_SAYS = re.compile(r"是|概率|可能|估计|说明|表明|意味|显示|已经?")
# A condition with something to check behind it.
_LOOKS_UP = re.compile(r",[^,]*核[对实][^,后]*$")
_CLEARS = re.compile(r"(?:撤|取消|停止|终止)[^，]*(?:单|止[盈损]|安排|委托|买入|加仓)")
# Whom the rest of the sentence is for.
_SCOPE = re.compile(r"[仅只](?:适用于?|针对|限于?)|[仅只]对[^，]{1,24}(?:适用|有效)|适用(?:条件|前提|对象)")


def _governs(words: str) -> bool:
    """Whether what follows a hidden clause may hold only under its condition, time or reason."""
    last = re.split(r"[:：]", words)[-1]
    if PREMISE.search(words) or PREMISE.search(last) or _unanswered(words):
        return True
    return bool(TRIGGER.search(words)) and not (ADVICE.search(words) or _SAYS.search(words))


def _unanswered(words: str) -> bool:
    """A condition, a time or a reason that does not say what follows from it."""
    words = re.split(r"[:：]", words)[-1]
    if _TIME.search(words) or re.search(r"触发[^，]*止[损盈]$", words):
        return True
    conditions = [*_CONDITION.finditer(words)]
    if not conditions or _ANSWER.search(words, conditions[-1].end()) or _LOOKS_UP.search(words):
        return False
    return not (TRIGGER.search(words) and _STEPS_OUT.search(words))


def _own_line(words: str) -> bool:
    """A line of the plan with its own price and what to do there."""
    if _PLACES.search(words) or _HOLDS_OFF.search(words) or THEN.match(words) or not counted(words):
        return False
    return bool(LEVEL.search(words) or (TRIGGER.search(words) and re.search(STEP.pattern + "|兑现", words)))


def _complete(words: str) -> bool:
    """Whether a clause says something without the one before it."""
    if _DECLINES.search(words) or _own_line(words) or CUSTOMER_CUT.fullmatch(words):
        return True
    return bool(_ABOUT.search(words) or _TOLD.search(words)) and not ADVICE.search(words)


def _asides(tokens: list[str], gone: set[int]) -> set[int]:
    """The rest of a passage in brackets or quotation marks that lost a clause or its beginning."""
    opened: list[int] = []
    rest = set()
    for i, token in enumerate(tokens):
        for mark in re.findall(r"[()（）“”]", token):
            if mark in "(（“":
                opened.append(i)
            elif opened and (start := opened.pop()) != i and not gone.isdisjoint(range(start, i + 1)):
                rest.update(j for j in range(start, i + 1) if not BREAKS.fullmatch(tokens[j]))
    return rest


def severed(tokens: list[str], output: list[str]) -> list[str]:
    """Cut what a hidden clause left without its beginning or its end.

    Within one part of a sentence nothing stays behind a hidden condition until
    another one starts, nothing at all behind the words that say whom it is for,
    and behind anything else only what is complete. What stands before it goes
    where it only led up to it.
    """
    gone = {i for i, copy in enumerate(output) if copy == MASK}
    if not gone:
        return output
    raw = {i: _words(token) for i, token in enumerate(tokens)}
    gone |= _asides(tokens, gone)
    fixed = {i for i, token in enumerate(tokens) if output[i] not in (token, MASK)}
    said = {i: _words(output[i]) if i in fixed else words for i, words in raw.items()}

    def behind(part: list[int]) -> Iterable[int]:
        governed = cut = limited = False
        for i in part:
            if i in gone:
                governed, cut = governed or _governs(raw[i]), True
                limited = limited or bool(_SCOPE.search(raw[i]))
            elif limited:
                yield i
            elif _AFRESH.search(raw[i]):
                governed = cut = False
            elif governed or (cut and i not in fixed and not _complete(said[i])):
                yield i
            else:
                cut = False

    def instructs(i: int) -> bool:
        return i in fixed or bool(_DECLINES.search(said[i])) or _own_line(said[i])

    def leads_up(i: int, following: list[int], beyond: list[int]) -> bool:
        words = said[i]
        if _unanswered(words) or (
            i in fixed and IF.search(words) and not (_ANSWER.search(words) or _LOOKS_UP.search(words))
        ):
            # What was hidden may be one of several steps under the same condition.
            return not (beyond and instructs(beyond[0])) or any(_governs(raw[j]) for j in following)
        if i in fixed:
            return False
        if _OPENS.search(words) or (_CLEARS.search(words) and STEP.search(raw[following[0]])):
            return True
        if any(re.match(r"或(?!许)", raw[j]) for j in following) and not _ASKS.search(words):
            return True
        if ADVICE.search(words) or re.match(r"(?:可以?|建议|应该?|须|要)?先", words):
            return False
        for j in following:
            if _CONCLUDES.search(raw[j]):
                return True
            if _CONDITION.match(raw[j]):
                break
        return bool(TRIGGER.search(words)) and not (_ABOUT.search(words) or _SAYS.search(words))

    def before(part: list[int]) -> Iterable[int]:
        for n in range(1, len(part)):
            if part[n] not in gone or part[n - 1] in gone:
                continue
            start = max((m + 1 for m in range(n) if part[m] in gone), default=0)
            run, rest = part[start:n], part[n:]
            following = [*takewhile(gone.__contains__, rest)]
            if leads_up(run[-1], following, rest[len(following) :]):
                yield run[-1]
                continue
            for m, i in enumerate(run):
                answers = (j for j in run[m + 1 :] if not re.match(r"[或且又、]|并(?!购)|而且|也没", said[j]))
                if _AFRESH.search(said[i]) and _unanswered(said[i]):
                    if not any(
                        j in fixed or ADVICE.search(said[j]) or _ANSWER.search(said[j]) for j in answers
                    ):
                        yield from run[m:]
                        break

    for sentence in _joints(tokens):
        for earlier, part in zip([[], *sentence], sentence, strict=False):
            if _ELSE.match(raw[part[0]]) and any(i in gone and _CONDITION.search(raw[i]) for i in earlier):
                gone.add(part[0])
            size = -1
            while size != len(gone):
                size = len(gone)
                gone.update([*behind(part)])
                gone.update([*before(part)])
    # A number, a name in Latin letters or a reference alone belongs to what stood beside it.
    order = [i for i, token in enumerate(tokens) if token.strip() and not BREAKS.fullmatch(token)]
    if any(re.search(r"[一-龥]", tokens[i]) for i in order):
        for before, i, after in zip([None, *order], order, [*order[1:], None], strict=False):
            if not re.search(r"[一-龥]", tokens[i]) and (before in gone or (raw[i] and after in gone)):
                gone.add(i)
    return [MASK if i in gone else copy for i, copy in enumerate(output)]


def _strongest(marks: list[str]) -> str:
    """A full stop before a semicolon before a comma. A new line stays one."""

    def weight(mark: str) -> int:
        return 2 if re.search(r"[。！？!?\n.]", mark) else int(bool(re.search(r"[；;]", mark)))

    found = max(marks, key=weight)
    return found if "\n" in found else found + max(re.sub(r"[^\n]", "", mark) for mark in marks)


def rejoined(tokens: list[str], output: list[str]) -> str:
    """What is left of a text, without a label where something was hidden.

    Between two clauses stands the strongest mark that stood there before, so
    that no comma joins what two sentences said.
    """
    text = own = ""
    others: list[str] = []
    for token, copy in zip(tokens, output, strict=True):
        if copy == MASK:
            others.append("")
        elif not BREAKS.fullmatch(token):
            text += (_strongest([own, *others]) if text else "") + copy
            own, others = "", []
        elif others:
            # It was the hidden clause that asked or exclaimed.
            others.append(re.sub(r"[！？]", "。", re.sub(r"[!?]", ".", token)))
        else:
            own += token
    end = _strongest([own, *others])
    return (text + (end if not others or re.search(r"[。！？!?.]", end) else "")).strip() if text else ""


def accompanied(tokens: list[str], output: list[str]) -> tuple[list[str], list[str], bool]:
    """The clauses with what an exit takes along in a sentence behind the one that tells of the exit.

    The last value tells whether a wording says less than the clause it stands for.
    """
    said: list[str] = []
    shown: list[str] = []
    start, short = 0, False
    for n, (token, copy) in enumerate(zip(tokens, output, strict=True), 1):
        said.append(token)
        shown.append(copy)
        ends = bool(BREAKS.fullmatch(token) and re.search(r"[。！？!?\n]", token))
        if not ends and n < len(tokens):
            continue
        steps = [
            (told, "" if words == MASK else words)
            for told, words in zip(said[start:], shown[start:], strict=True)
        ]
        more, apart = with_exit(steps)
        short |= any(words not in (told, "") and lacking(told, f"{words}。{more}") for told, words in steps)
        if apart is not None:
            # The step goes with the mark before it.
            del said[start + apart - 1 : start + apart + 1], shown[start + apart - 1 : start + apart + 1]
        if more:
            mark = said.pop() if ends else "。"
            if ends:
                shown.pop()
            for added in (re.sub(r"[^。！？!?]", "", mark) or "。", more, "。" + re.sub(r"[^\n]", "", mark)):
                said.append(added)
                shown.append(added)
        start = len(said)
    return said, shown, short


def incomplete(field: str) -> str:
    """The note under a text of this field that is not all there."""
    return ABRIDGED if field in CRITERIA else PARTIAL


def unmarked(text: str) -> str:
    return text.removesuffix(PARTIAL).removesuffix(ABRIDGED)


_KEEPS_TO = re.compile(r"留着|按[^，]*(?:处理|执行)|接着看")
# To pay back a loan or to put up money is a step, whatever it tells of the account.
_SETTLES = re.compile(r"(?:还|补足?|归还|偿还|降低|减少)[^，]{0,14}(?:融资|借款|欠款|贷款|保证金|杠杆)")
_LINKS = re.compile(r"除此之外|此外|另外|同时|不过|但是?|因此|所以|总之|首先|其次|最后|随后|然后|接着")


def missed(words: str, field: str) -> bool:
    """Whether what is left of this field reads differently without these words.

    Any condition can be the one that decides an event. An instruction lacks a step or what the step
    depends on. It lacks nothing without a fact about the reader.
    """
    if field in CRITERIA:
        return bool(re.search(r"\w", words))
    if field not in INSTRUCTIONS:
        return False
    if not re.search(r"[一-龥]", words):
        return bool(re.search(r"[A-Za-z]{2}", words))
    text = _words(words)
    if STEP.search(text) or IF.search(text):
        return True
    if _FACT.search(text) or PERSONAL_REF.search(words) or _LINKS.fullmatch(text):
        return False
    if any(rule.search(text) for rule in (INSTRUCTION, TRIGGER, _KEEPS_TO, _SETTLES)):
        return True
    return not (_of_the_account(text) or any(rule.search(text) for rule in _OWN))


def stranded(sentences: list[str], hidden: set[int], lost: set[int]) -> set[int]:
    """The sentences that stood on one that was hidden as a whole, by the same rules as for clauses."""
    tokens = [(n, part) for n, sentence in enumerate(sentences) for part in pieces(sentence)]
    output = [MASK if n in hidden and not BREAKS.fullmatch(part) else part for n, part in tokens]
    gone = (i for i, (n, _) in enumerate(tokens) if n in lost)
    shown = unsupported([part for _, part in tokens], output, gone, personal=True)
    return {n for (n, _), part in zip(tokens, shown, strict=True) if part == MASK}


# The rest of such a field is for whoever does hold the shares, or does not.
_NOT_NOW = re.compile(r"不适用(?:（[^（）]*）|\([^()]*\))?[。，；]\s*(?=\S)")


class Redactor:
    """Apply cached decisions. Never interpolate private values into replacements."""

    def __init__(self, scores: dict[str, float] | None = None, decisions: dict[str, float] | None = None):
        self.decisions = decisions
        self.scores = scores
        self.masked = 0
        self.anonymized = 0
        self.numbers: frozenset[str] = frozenset()
        self.checked = 0
        # What these rules wrote themselves, clause by clause. It holds for any reader and is not judged.
        self.standard: set[tuple[str, ...]] = {("若有持股",)}
        # Which instructions, by field and source, lost a clause, and which say less in fixed wording.
        self.partial: set[tuple[str, str]] = set()
        self.short: set[tuple[str, str]] = set()

    def say(self, copy: str) -> str:
        """Fixed wording in place of what the analyst wrote."""
        self.anonymized += 1
        self.standard.update(tuple(clauses(sentence)) for sentence in SENTENCE.findall(copy))
        return checked(copy)

    def text(self, value: str, field: str = "") -> str:
        if value.startswith(("https://", "http://")):
            return clean_link(value)
        # Only the allowlisted market chain uses "contract". A contract
        # identifier in free text can instead identify an actual holding.
        if field == "contract" and re.fullmatch(r"[A-Z]{1,6}\d{6}[CP]\d{8}", value):
            return value
        if not candidate(value):
            return (
                MASK
                if exposed(value)
                or SECRET.search(plain(value))
                or PERSONAL_REF.search(value)
                or EXPOSURE.search(plain(value))
                else value
            )
        # A holder's instructions can reveal an actual contract by naming
        # its exercise price or the broker's earlier settlement cutoff. Keep
        # the instruction conditional without carrying over those terms.
        if field == "holders":
            # Nothing of such a paragraph is kept but the steps that these rules know.
            qualified = timely(value, shareholder_advice(value))
            if qualified and not personal_amount(qualified, self.numbers):
                self.short.add((field, value))
                return self.say(qualified)
            if re.search(r"交出全部(?:股票|正股)", value) and "看跌" in value:
                self.short.add((field, value))
                self.anonymized += 1
                return "若有相应看跌期权，可行权交股。" + self.text(
                    re.sub(
                        r"[^。！？]*?(?:交出全部(?:股票|正股)|看跌(?:期权)?会作废)[^。！？]*[。！？]?",
                        "",
                        value,
                    ),
                    "instructions",
                ).replace(MASK, "")
            if re.search(r"券商更早的?截止", value):
                self.short.add((field, value))
                self.anonymized += 1
                parts = []
                for s in SENTENCE.findall(value):
                    if not re.search(r"券商更早的?截止", s):
                        parts.append(self.text(s, "instructions"))
                        continue
                    if s.startswith("不加仓"):
                        parts.append("不加仓。")
                    parts.append("若持有相应期权，应在券商截止前处理。")
                    if "整组退出" in s:
                        parts.append("若须退出，正股与期权一并处理。")
                return "".join(parts)
        output = []
        future = field in {"if_yes", "if_no", "then", "alternative", "detail", "label", "question"}
        # Use original clauses as cache keys even for a protected sentence.
        protected = set()
        cross = payoff_details(value, pieces(value))
        for section in review_units(value):
            score = self.decisions[section] if self.decisions is not None else 0
            # Split with the same punctuation as the clause pass. Keep the
            # exact original tokens, even when the classifier saw a period.
            fragments = [part for part in pieces(section) if part.strip() and not BREAKS.fullmatch(part)]
            cross.update(associated(section, fragments, score))
        if boundary(value):
            for fragment in pieces(value):
                if fragment.strip() and not BREAKS.fullmatch(fragment):
                    cross.update(associated(value, [fragment], 0))
        for context in contexts(value):
            score = self.scores[context] if self.scores is not None else 0
            joined = plain(context)
            financial = CREDIT.search(joined) or CONTEXT_RISK.search(joined) or CARRIED.search(joined)
            if not financial and score < 0.35:
                continue
            for fragment in pieces(context):
                clean = plain(fragment)
                if not clean.strip() or BREAKS.fullmatch(fragment) or (future and conditional(fragment)):
                    continue
                if (
                    (
                        financial
                        and MONEY.search(clean)
                        and (LEDGER.search(clean) or not re.search(r"[\u4e00-\u9fff]{3}", clean))
                    )
                    or (
                        score >= 0.35
                        and (LEDGER.search(clean) or EXPOSURE.search(clean))
                        and not anonymous_clause(fragment)
                        and not business(clean, value, field)
                    )
                    or (
                        score >= 0.8
                        and (FINANCE.search(clean) or SENSITIVE.search(clean))
                        and not CONDITION.search(clean)
                        and not (future and conditional(fragment))
                        and not anonymous_clause(fragment)
                        and not business(clean, value, field)
                    )
                ):
                    protected.add(fragment.strip())
        for sentence in SENTENCE.finditer(value):
            text = plain(sentence[0])
            if private_math(text):
                # Include a result or operand split off by punctuation. A price
                # level or research statement outside the calculation survives.
                protected.update(
                    p.strip()
                    for p in pieces(sentence[0])
                    if not BREAKS.fullmatch(p)
                    and (
                        private_math(plain(p))
                        or re.search(r"(?:合计|总亏|共计|净亏|损失|亏损|[=≈×])[^。;]{0,14}\d", plain(p))
                        or re.fullmatch(r"(?=.*\d)\s*[$¥0-9.,−+()≈=×* -]+(?:美元|元)?\s*", plain(p))
                    )
                )
            if re.search(
                r"(?:基本保本|目前基本持平|现在基本持平|基本回本|盈亏打平|不赚不亏|净回收仍|约亏[0-9]|"
                r"从建仓起算|从买入算|合计最多亏|少拿约|算上[^\n。]{0,10}持股成本)",
                text,
            ):
                # A quote next to "back to break-even" reveals the cost on its own.
                protected.update(
                    part.strip()
                    for part in pieces(sentence[0])
                    if re.search(
                        r"现价|成本|盈亏|持平|保本|回本|亏|赚|净回收|合计|少拿|股价低|股价高|起算|从买入算",
                        part,
                    )
                )
            if completed(text):
                # The price and the receipt may be in separate clauses.
                # Preserve independent research in the same sentence.
                parts = [p.strip() for p in pieces(sentence[0]) if p.strip() and not BREAKS.fullmatch(p)]
                receipts = {p for p in parts if completed(p)}
                protected.update(receipts or parts)
                protected.update(
                    p
                    for p in parts
                    if re.search(
                        r"^(?:在|分别|成交于|at |for |共)?[ $¥0-9.,-]"
                        r"(?:和|与|及|和第|美元|元|and|at|[$0-9., -])*$"
                        r"|只剩|剩下|只保留|接下来只|余下|全部用于|没有额度|不可重复|不再(?:重复|补挂)",
                        p,
                        re.I,
                    )
                )
            if (
                INLINE_RISK.search(text)
                or (CREDIT.search(text) and field in {"why", "opinion", "question"})
                or (field in {"opinion", "question"} and CONTEXT_RISK.search(text))
            ):
                protected.update(
                    p.strip() for p in pieces(sentence[0]) if p.strip() and not BREAKS.fullmatch(p)
                )
        told = ""
        for part in pieces(value):
            over = _over(told, part)
            told = "" if BREAKS.fullmatch(part) and re.search(r"[。！？!?;；\n]", part) else told + part
            if not over and (instruction := timely(part, fixed_instruction(part))):
                output.append(self.say(instruction))
                continue
            if private_math(plain(part)):
                # Preserve the public risk rule, never its operand, multiplier,
                # totals or the account's entry price. No free text is copied.
                s = plain(part).strip()
                if re.fullmatch(
                    r"收盘跌到[0-9.]+美元止损约亏\([0-9.]+[-−][0-9.]+\)×[\d.,]+[≈=][\d.,]+美元", s
                ):
                    output.append("若收盘跌至止损位，按计划止损")
                    self.anonymized += 1
                elif re.fullmatch(r"到期价值约\([0-9.]+[-−][0-9.]+\)×[\d.,]+[≈=][\d.,]+美元", s):
                    output.append("可按到期时的每股内在价值估算保护效果")
                    self.anonymized += 1
                else:
                    output.append(MASK)
                    self.masked += 1
                continue
            if not over and (field in {"holders", "non_holders", "summary"} or future):
                public = proposal(part)
                if (
                    public
                    and not SECRET.search(plain(part))
                    and not PERSONAL_REF.search(part)
                    and not personal_amount(public, self.numbers)
                ):
                    output.append(self.say(public))
                    continue
            adjusted = timely(part, conditional(part)) if future and not over else None
            if (
                part.strip() in {"用不上", "做不了"}
                and len(output) >= 2
                and re.search(
                    r"(?:也|同样)?(?:要求|需要|须有)(?:一?整手|满一手)(?:正股|股票)?$", output[-2].strip()
                )
            ):
                # Keep the contract requirement and the plan's choice, not
                # whether the reader has enough shares to use the strategy.
                adjusted = "本次不采用这项策略"
            standard = adjusted or (None if over else timely(part, standard_clause(part)))
            if not adjusted and business(part, value, field) and not personal_amount(part, self.numbers):
                adjusted = part
            adjusted = adjusted or (None if over else timely(part, anonymous_clause(part, field)))
            chosen = adjusted or part
            ref_free = REFERENCE.sub("", chosen)
            v = plain(ref_free)
            if adjusted in ("若有看跌保护，可保留", "若有看跌保护，立即办理续保"):
                # A fixed, number-free conditional has no original contract data.
                v = ""
            if business(part, value, field) and adjusted == part:
                # Only fully matched issuer and sector language can skip a
                # false positive on "有 N 份" or "撤单".
                v = ""
            # Wording of these rules names its own condition, in a clause of its own.
            read = [plain(p) for p in pieces(v)] if adjusted and adjusted != part else [v]
            read = [END_USERS.sub("", p) for p in read]
            hide = bool(
                part.strip() in protected
                or (part.strip() in cross and not adjusted)
                or exposed(chosen)
                or SECRET.search(plain(part))
                or PERSONAL_REF.search(part)
                or any(rule.search(p) for rule in (PRIVATE, EXPOSURE, CREDIT, CARRIED) for p in read)
                or (
                    MONEY.search(v)
                    and LEDGER.search(v)
                    and field
                    in {
                        "why",
                        "reasoning",
                        "summary",
                        "opinion",
                        "question",
                        "holders",
                        "non_holders",
                        "if_yes",
                        "if_no",
                        "then",
                        "alternative",
                        "detail",
                        "change",
                        "notes",
                        "worst_case",
                    }
                )
                or personal_amount(v, self.numbers)
            )
            if candidate(part, prose=True):
                self.checked += 1
                score = self.scores[part.strip()] if self.scores is not None else 0
                model_vote = score >= 0.80 or (score >= 0.20 and bool(SENSITIVE.search(v)))
                if adjusted and not hide:
                    self.anonymized += 1
                else:
                    hide |= model_vote and not (CONDITION.search(v) and not FINANCE.search(v))
            step = None
            if hide and not (over or SECRET.search(plain(part))):
                step = timely(part, planned_step(part, field))
            if step and not personal_amount(step, self.numbers):
                output.append(self.say(step))
            elif hide:
                self.masked += 1
                output.append(MASK)
            else:
                output.append(chosen)
                if chosen == standard:
                    self.standard.add(tuple(clauses(chosen)))
        tokens = pieces(value)
        output = severed(tokens, unsupported(tokens, output))
        if any(copy == MASK and missed(token, field) for token, copy in zip(tokens, output, strict=True)):
            self.partial.add((field, value))
        remaining = left_over(tokens, output)
        self.standard.update(tuple(clauses(copy)) for copy in set(remaining).difference(output))
        tokens, output, short = accompanied(tokens, remaining)
        result = rejoined(tokens, output) if MASK in output else "".join(output)
        if not result:
            return MASK
        worded = confined(neutral_terms(result, value), value)
        # What was hidden has been looked at. Of the rest every word has to be somewhere in the copy.
        kept = "".join(token for token, copy in zip(tokens, output, strict=True) if copy != MASK)
        if field in INSTRUCTIONS | CRITERIA and (short or lacking(result, worded) or unsaid(kept, worded)):
            self.short.add((field, value))
        return checked(worded)

    def project(self, obj: Any, field: str = "") -> Any:
        if isinstance(obj, dict):
            return {key: self.project(child, key) for key, child in obj.items()}
        if isinstance(obj, list):
            return [self.project(child, field) for child in obj]
        if isinstance(obj, str):
            lead = _NOT_NOW.match(obj) if field in {"holders", "non_holders"} else None
            if lead:
                # Whom the rest is for is said again in the rest.
                rest = obj[lead.end() :]
                shown = self.project(rest, field)
                for noted in (self.partial, self.short):
                    if (field, rest) in noted:
                        noted.add((field, obj))
                return shown
            visible = self.text(obj, field)
            # A position citation may account for the entire rejection. It can
            # select fixed, conditional wording only, never restore the source.
            instruction_source = obj.replace("[d:position]", "")
            if (
                (visible == MASK or (field, obj) in self.partial)
                and not SECRET.search(plain(obj))
                and not PERSONAL_REF.search(instruction_source)
            ):
                instruction = timely(instruction_source, recovered(field, instruction_source))
                if instruction and not personal_amount(instruction, self.numbers):
                    self.partial.discard((field, obj))
                    if field in INSTRUCTIONS | CRITERIA and abridged(instruction_source, instruction):
                        self.short.add((field, obj))
                    return self.say(instruction)
            qualified = timely(obj, conditional_context(field, visible, obj)) or visible
            if qualified != visible:
                self.anonymized += 1
                if field in INSTRUCTIONS | CRITERIA and abridged(obj, qualified):
                    self.short.add((field, obj))
                return checked(qualified)
            return visible
        if obj is None or type(obj) in (int, float, bool):
            return obj
        raise ValueError("unexpected value in analysis")

    def note(self, shown: Any, source: Any, field: str = "") -> Any:
        """Say of every instruction that lost a step, and of every criterion, that it is not complete."""
        if isinstance(shown, dict) and isinstance(source, dict):
            return {key: self.note(child, source.get(key), key) for key, child in shown.items()}
        if isinstance(shown, list) and isinstance(source, list) and len(shown) == len(source):
            return [self.note(child, old, field) for child, old in zip(shown, source, strict=True)]
        if isinstance(shown, str) and shown != MASK and (field, source) in self.partial | self.short:
            return shown + incomplete(field)
        return shown
