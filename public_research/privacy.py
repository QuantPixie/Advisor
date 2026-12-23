"""Content policy shared by the isolated projection and its tests.

Only fields selected by the projection are eligible. The local model casts a
privacy vote on individual clauses. A vote can remove text, never supply new
text, numbers or links. Structured exclusions and hard rules are independent
of the model and run even for cached decisions.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import urlsplit, urlunsplit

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
from .instructions import fixed_instruction, neutral_terms, proposal, shareholder_advice

MASK = "〔个人信息已隐藏〕"
NUMBER = r"[+\-−]?\s*[$¥￥]?\s*[\d一二两三四五六七八九十百千万零半]+(?:[.,]\d+)*"
PERSONAL_REF = re.compile(
    r"\[(?:d:)?(?:reader_position|position|account|portfolio|orders?|holding|ticket|standing|reader|note)(?::\w+)?\]",
    re.I,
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
BREAKS = re.compile(r"((?:[。！？!?；;\n，]|(?<!\d),|,(?!\d)|\.(?=\s|$|[一-龥]))+)")
REFERENCE = re.compile(r"\[[\w:-]{1,48}\]")
DUPLICATE = re.compile(re.escape(MASK) + r"(?:[\s。！？!?，,；;·：:、()（）—\-]*" + re.escape(MASK) + ")+")
STRUCTURED = re.compile(r"^[a-z0-9._:+/%=-]{1,64}$", re.I)


def clean_link(text: str) -> str:
    """Discard credentials, query parameters, fragments and non-public origins."""
    import ipaddress

    try:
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
    r"|净值|杠杆集中|高集中度|融资杠杆|去杠杆|扛仓|保证金(?:率|风险|余量)|可用保证金|追保|强平|裸杠杆|杠杆率|占组合|单票占|总仓位[为约]|仓位为|回本|保本线|继续挂|挂着|已撤的单|止盈单(?:仍|可以|继续|照|不动)|买卖单"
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
    r"(?:的|了|本金|现金|共计|共|总共|约|近|大约|合计|可用|能有|[约$~ :≈*]){0,8}[0-9]"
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
    r"|(?:[一-龥]{0,12})?付费用户增长"
    r"|(?:公司|机构|主要股东|董事会)(?:拟|已|计划)?(?:回购|增发|发行)\s*[0-9.]+[万亿]?股"
)
CUSTOMER_CUT = re.compile(rf"{PUBLIC_CAUSE}?{CUSTOMER}{ORDER_CUT}(?:(?:或|并|及)推迟(?:交付|提货|采购))?")
READER_CONTEXT = re.compile(
    r"券商|经纪|交易商|委托|回执|成交|[撤挂卖买订下平]单|限价|市价|单子|这笔|该笔|账户|仓|持股|持有|股数|成本|净值|盈亏"
    r"|期权|看跌|看涨|行权|保护|止损|止盈|预授权|你|您|我|本人|用户|读者"
    r"|\b(?:brokers?|brokerage|orders?|fill(?:s|ed)?|sold|bought|positions?|accounts?|puts?|calls?|limit|my|your|you|i)\b",
    re.I,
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
    (r"(?:只)?拿着现有仓位|现有仓位继续持有", "若持有，可继续持有"),
    (r"现有仓位按([0-9]+(?:\.[0-9]+)?)美元收盘止损执行", r"若持有，按\1美元收盘止损"),
    (r"撤掉全部还没成交的加仓买单", "若有未成交的加仓买单，可全部撤销"),
    (r"(?:继续持有现有仓位|保持现有仓位不变|维持现有持仓|持仓维持不变)", "持有者可继续持有"),
    (
        r"(?:维持)?(?:现有)?(?:持仓|仓位)和(?:已挂的)?(?:加仓单|各项单子|挂单|单子)(?:都)?(?:保持|维持)?(?:不变|不动)",
        "若持有或有挂单，可按原安排",
    ),
    (r"(?:拿不准时)?(?:保留)?原挂单(?:不动)?", "若有挂单，可按原安排"),
    (r"(?:现有仓位不动|维持原有仓位)", "若持有，可按原安排"),
    (r"如果此前还没减过仓", "若此前未减仓"),
    (r"(?:只|仅)保留([0-9]+(?:\.[0-9]+)?)美元一档", r"仅考虑\1美元一档"),
    (r"(?:提前)?人工重评空仓判断和合理买价", "人工重评是否入场及合理买价"),
    (r"在新计划确认前不追涨、不自动启用或上调原有买单", "新计划确认前不追涨，若有买单则不自动启用或上调"),
    (r"(?:全部)?撤单(观望)?", r"若有挂单，可全部撤销\1"),
    (
        r"(?:并)?(?:撤掉|撤销|取消)(?:所有)?(?:还没|没|尚未|未)成交的(加仓单|买单|挂单|卖单|买入挂单)",
        r"若有未成交的\1，可撤销",
    ),
    (r"撤掉(?:所有|全部)买单", "若有买单，可全部撤销"),
    (r"已成交的仓位继续持有", "若订单成交，可继续持有"),
    (r"(?:仍有效的)?(买单|卖单|止盈单|挂单)(?:保持)?不变", r"若有\1，可维持原安排"),
    (r"(?:此前|之前)撤掉的买单不再恢复", "若已撤掉买单，不再恢复"),
    (
        r"(?:并)?(?:卖出|减掉)(?:所持|剩余|现有|当时)?(?:仓位|持仓)的" + RATIO + r"(降低风险)?",
        r"卖出所持股份的\1\2",
    ),
    (r"(?:并)?减掉" + RATIO + r"(?:的)?持仓", r"卖出所持股份的\1"),
    (r"(按市价)?买入计划仓位的" + RATIO, r"\1买入拟购股份的\2"),
    (r"已有持仓保留(\d+(?:\.\d+)?)美元止损", r"若持有，保留\1美元止损"),
    (r"剩余仓位守住(\d+(?:\.\d+)?)美元收盘止损", r"若仍有持股，维持\1美元收盘止损"),
    (r"(?:不预授权|暂不预授权)", "暂不提前授权"),
    (r"(?:新保护已成交)", "若新保护成交"),
    (r"(?:同时)?卖掉" + ORDER_SIZE + r"看跌期权", "若持有相应看跌期权，同时卖出"),
    (r"手里的期权一并平仓", "若持有相应期权，一并平仓"),
    (TIME + r"卖出" + ORDER_SIZE + r"(?:正股|股票)?", r"\1卖出（具体数量已隐去）"),
    (
        TIME + r"卖出(?:现有|剩余)?持仓的" + RATIO + r"(?:[(（]" + ORDER_SIZE + r"[)）])?",
        r"\1卖出所持股份的\2",
    ),
    (TIME + r"卖出" + RATIO + r"持仓(?:[(（]" + ORDER_SIZE + r"[)）])?", r"\1卖出所持股份的\2"),
    (TIME + r"(?:剩余持仓全部卖出|剩余持股全部卖出|卖出全部持股)", r"\1若仍有持股，全部卖出"),
    (r"卖掉(听证|财报|公告|会议|发布会)后新加的全部仓位", r"若在\1后加仓，卖出该部分"),
    (r"并把总仓位减到原来的一半", "并将持股减半"),
    (r"在第一个能操作的时段（[0-2][0-9]:[0-5][0-9]）卖出全部持股", None),
    (
        r"(?:剩下的继续按|剩余仓位继续用)([0-9]+(?:\.[0-9]+)?)美元收盘止损(?:执行)?",
        r"若仍有持股，继续按\1美元收盘止损",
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


def anonymous_clause(part: str) -> str | None:
    """Preserve recommendations that can stand on their own without a personal premise."""
    if SECRET.search(plain(part)) or PERSONAL_REF.search(part):
        return None
    # Use whole clauses so a past fill cannot be turned into a proposal.
    text = part.strip()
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
        return "如有委托，需先复核再决定是否保留"
    if re.fullmatch(r"(?:用它们|用来)(?:挡住?|过).{0,24}(?:听证|10-Q).{0,10}", text):
        if "听证" in text and "10-Q" in text:
            return "可用看跌保护覆盖听证和季报提交窗口"
        if "听证" in text:
            return "可用看跌保护覆盖听证"
    if re.fullmatch(r"(?:剩余|余下)?股票(?:与|和)期权(?:一起|一并)处理", text):
        return "若持有对应期权，与股票一并处理"
    if re.fullmatch(r"(?:若|如)有挂单", text):
        return "若有挂单"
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
        return "若持有，收盘前减持部分股份"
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
        return "若有相应看跌期权，可行权交股"
    if re.fullmatch(
        r"(?:在|成交后在|减仓后在|清仓后在)?下一个美东[0-9:：]+平掉不再匹配整手正股的看跌", part.strip()
    ):
        return "若减仓后看跌期权与持股不再匹配，在下一交易时段平掉多余部分"
    changed = re.sub(
        r"^本栏针对(?:已经|已)?持有的人[(（][^()（）]{0,40}(?:空仓|未持有|没有持仓|持有)[)）][：:]",
        "若持有，",
        part,
    )
    changed = re.sub(
        r"^剩下的跌破([0-9]+(?:\.[0-9]+)?)美元就止损$",
        r"若仍有持股，跌破\1美元就止损",
        changed,
    )
    if re.search(QUANTITY, changed) and not PUBLIC_UNITS.search(changed):
        changed = re.sub(
            rf"(?:现有|手里的|持有的|当前的|已有的|手中|持股|持仓|这|原有|剩余|剩下的)?{QUANTITY}"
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
        if CREDIT.search(text) or CARRIED.search(text):
            raise ValueError("unresolved personal exposure")
    return result


class Redactor:
    """Apply cached decisions. Never interpolate private values into replacements."""

    def __init__(self, scores: dict[str, float], decisions: dict[str, float] | None = None):
        self.decisions = decisions
        self.scores = scores
        self.masked = 0
        self.anonymized = 0
        self.numbers: frozenset[str] = frozenset()
        self.checked = 0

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
            if qualified := shareholder_advice(value):
                self.anonymized += 1
                return checked(qualified)
            if re.search(r"交出全部(?:股票|正股)", value) and "看跌" in value:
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
            score = self.scores[context]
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
        for part in pieces(value):
            if instruction := fixed_instruction(part):
                self.anonymized += 1
                output.append(checked(instruction))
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
            if field in {"holders", "non_holders", "summary"} or future:
                public = proposal(part)
                if (
                    public
                    and not SECRET.search(plain(part))
                    and not PERSONAL_REF.search(part)
                    and not personal_amount(public, self.numbers)
                ):
                    self.anonymized += 1
                    output.append(checked(public))
                    continue
            adjusted = conditional(part) if future else None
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
            if not adjusted and business(part, value, field) and not personal_amount(part, self.numbers):
                adjusted = part
            adjusted = adjusted or anonymous_clause(part)
            chosen = adjusted or part
            ref_free = REFERENCE.sub("", chosen)
            v = plain(ref_free)
            if adjusted == "若有看跌保护，可保留":
                # A fixed, number-free conditional has no original contract data.
                v = ""
            if business(part, value, field) and adjusted == part:
                # Only fully matched issuer and sector language can skip a
                # false positive on "有 N 份" or "撤单".
                v = ""
            hide = bool(
                part.strip() in protected
                or (part.strip() in cross and not adjusted)
                or exposed(chosen)
                or SECRET.search(plain(part))
                or PERSONAL_REF.search(part)
                or PRIVATE.search(v)
                or EXPOSURE.search(v)
                or CREDIT.search(v)
                or CARRIED.search(v)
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
                score = self.scores[part.strip()]
                model_vote = score >= 0.80 or (score >= 0.20 and bool(SENSITIVE.search(v)))
                if adjusted and not hide:
                    self.anonymized += 1
                else:
                    hide |= model_vote and not (CONDITION.search(v) and not FINANCE.search(v))
            if hide:
                self.masked += 1
                output.append(MASK)
            else:
                output.append(chosen)
        result = DUPLICATE.sub(MASK, "".join(output))
        if MASK in result:
            # Retain punctuation and the unmodified remainder without printing a
            # repeated privacy label in the middle of every paragraph.
            cut = re.sub(
                r"(?:^|[，,；;。！？])" + re.escape(MASK) + r"(?:[，,；;。！？]|$)",
                lambda m: (
                    ""
                    if m[0].startswith(MASK)
                    else (
                        m[0][-1]
                        if m[0][-1] in "。！？"
                        else m[0][0]
                        if m[0][0] in "。！？" or not m[0].endswith(MASK)
                        else ""
                    )
                ),
                result,
            )
            if not cut.replace(MASK, "").strip(" ，,；;。.!?！？：:、…"):
                return MASK
            return checked(neutral_terms(cut.replace(MASK, "…"), value))
        return checked(neutral_terms(result, value))

    def project(self, obj: Any, field: str = "") -> Any:
        if isinstance(obj, dict):
            return {key: self.project(child, key) for key, child in obj.items()}
        if isinstance(obj, list):
            return [self.project(child, field) for child in obj]
        if isinstance(obj, str):
            visible = self.text(obj, field)
            # A position citation may account for the entire rejection. It can
            # select fixed, conditional wording only, never restore the source.
            instruction_source = obj.replace("[d:position]", "")
            if (
                visible == MASK
                and not SECRET.search(plain(obj))
                and not PERSONAL_REF.search(instruction_source)
            ):
                if instruction := recovered(field, instruction_source):
                    self.anonymized += 1
                    return checked(instruction)
            qualified = conditional_context(field, visible, obj)
            if qualified != visible:
                self.anonymized += 1
                return checked(qualified)
            return visible
        if obj is None or type(obj) in (int, float, bool):
            return obj
        raise ValueError("unexpected value in analysis")
