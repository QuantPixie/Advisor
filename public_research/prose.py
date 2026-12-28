"""Review the exact authored sentences left by the structural and privacy rules."""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Set
from typing import Any
from urllib.parse import unquote

from . import english
from .instructions import ALONGSIDE
from .privacy import (
    BUSINESS,
    CRITERIA,
    INSTRUCTIONS,
    MASK,
    PERSONAL_REF,
    REFERENCE,
    SECRET,
    Redactor,
    checked,
    clauses,
    clean_link,
    counted,
    incomplete,
    missed,
    orphaned,
    plain,
    stranded,
    unmarked,
)
from .reports import HAN, LATIN
from .reviewer import PRIVATE_FROM
from .thresholds import assured

# Only known protocol values can bypass sentence review.
STANCE = r"accumulate|avoid|hold|reduce|watch|buy|sell"
IDENTIFIER = r"(?:cp|[a-z])\d{1,3}(?:\.[a-z])?"
DAY = r"\d{4}-\d\d-\d\d"
REPLACEMENT = r"shares|wait|compare|[A-Z]{1,6}\d{6}[CP]\d{8}"
PROTOCOL = {
    "id": IDENTIFIER,
    "strategy_id": IDENTIFIER,
    "after": IDENTIFIER,
    "until": IDENTIFIER,
    "root": IDENTIFIER,
    "next": IDENTIFIER,
    "key": "[a-z]",
    "at": DAY + r"(?: \d\d:\d\d)?",
    "date": DAY,
    "due": DAY,
    "expiry": DAY,
    "period": DAY,
    "form": r"10-[QK]|8-K(?:\+SEC-LR)?|SEC-LR",
    "stance": STANCE,
    "original_stance": STANCE,
    "stance_changed_from": STANCE,
    "conviction": "low|medium|high",
    "kind": r"limit|put|call|event|fact|question|resolved|review_down|review_up|sec_event|sec_filing"
    r"|deal|filing|regulatory|financing|other",
    "basis": "touch|close",
    "bias": "up|down|sideways|volatile",
    "horizon": "days|weeks|months",
    "op": "above|below",
    "origin": "model",
    "grade": "[A-F]",
    "priced_in": "mostly|not_yet|partly|unclear",
    "strategy_state": "blocked|simple|available",
    "protection": "none|put|put_spread|collar",
    "stock_replacement": REPLACEMENT,
    "preferred": REPLACEMENT,
    "holdable": "yes|conditional|no",
    "advisor": r"(?:[a-z]+/)?(?:gpt|claude|gemini|qwen|deepseek|grok|o[134])[\w.-]{0,56}",
    "action": "buy_stock|exit_stock|hold|reassess|reduce_stock|wait",
    "metric": "none|price|day_change_pct|rsi|volume_ratio|vs_ma50_pct|excess_1m_pct"
    "|sector_vs_ma50_pct|peers_above_ma50_pct",
}
# The page looks these up and has no place in them for a label. A refused value leaves them empty.
LOOKED_UP = PROTOCOL.keys() - {"action", "basis", "next", "origin", "preferred", "strategy_state"}
END = re.compile(r"(?<=[。！？])")
_LONGEST_FIRST = sorted(ALONGSIDE, key=len, reverse=True)
LINKED = re.compile(
    r"^[\s…，、：]*(?:随后|那就|就|再|然后|共|均|其余|剩|另|否则|届时|此时|接着|因此|所以|若是|若否|"
    r"每股|平均|价位|约|可以|如果|分别|当时|这笔|以上|以下|仍|仅|按此|继续|减仓|加仓|清仓|止损|止盈|买|卖"
    r"|平仓|撤销|"
    r"[+−$￥0-9]|[一二三四五六七八九十百千万]+(?:股|手|张|美元))"
)
# A plain statement about the issuer or its market can stay beside a hidden sentence. It says whom or what
# it is about, does not point back, and speaks of no step, holding, order, purchase or money of anyone.
_OWN = (
    r"买|卖|仓|持有|持股|拿着|止[损盈]|挂单|成交|成本|均价|保护|期权|看[跌涨]|行权|续保|交股|退出|清空|离场|撤|对冲"
    r"|本金|资金|预算|保证金|追[涨高跌]|不追|抄底|接[回货]|限价|覆盖|锁定|兑现|落袋|账户|组合|占比|亏|浮[盈动]"
    r"|回本|加码|减半"
    r"|[0-9一二两三四五六七八九十百千万]\s*(?:股|手|张)"
)
_BACK = (
    r"[它他她其那该此但而也还且只仅远再另]|并(?!购)|比(?![特亚])|这[，是就也让会意说点样些里]|所以|因此|因而|于是|不过|相比"
    r"|[按照由]此|之后|随后|然后|接着|否则|不然"
)
_ABOUT = (
    r"公司|英伟达|苹果|特斯拉|客户|供应商|厂商|对手|黄仁勋|马斯克|库克|董事会|监管|证监会|司法部|商务部|国会|[参众]议?院"
    r"|法院|特朗普|美联储|SEC|EDGAR|10-[QK]|8-K|营业收入|营收|收入[同环超增回下]|毛利率|净利润|盈利能力|现金流"
    r"|交付量|应收账款|市盈率|估值|[财季年]报|报道|行业|需求|出口|关税|许可"
)
ISSUER = re.compile(rf"\s*+(?!{_BACK})(?!.*(?:{_OWN})).*(?:{_ABOUT})", re.S)
PERSONAL_HISTORY = re.compile(
    r"事先说过|说过想|之前提过|曾经提过|提过想|(?:本人|读者|客户|用户|他|她)(?:曾|想|要求|希望|偏好|把)"
    r"|(?:根据|按照|按)(?:之前|此前|先前|上次)?(?:的)?(?:要求|偏好|意愿|嘱咐|指示)"
    r"|展期申请|融资到期|还没批下来|只补没成交的部分|已退出不买回"
    # Steps that exist only for someone who already holds the shares and the option, or has an order out.
    r"|成对(?:退出|平仓|卖出)|整组退出|行权截止|押线|当初买|在途委托|回到预算"
    r"|[撤拆][掉除销卖]?保护|处置(?:保护|期权|合约|看跌)|原股(?![东价本息权市])|双平|两腿|旧(?:合约|期权|看跌)"
    r"|(?:没有?|失去)(?:期权|看跌)?(?:的?保护|托底|兜底)了|有得赔|(?:之前|此前|上次|先前|当初)的(?:意思|想法|要求|说法|叮嘱|意愿)"
    # What the reader has in mind, quoted or told, and set beside the advice.
    r"|赌错(?:了|就)|(?:符合|适合|契合|贴合|顺着|照顾|违背|背离|不合)[^，,。；]{0,14}(?:打算|想法|初衷|心态|本意)"
    r"|(?:想法|打算|初衷|本意)[^，,。；]{0,3}(?:冲突|不符|相悖|一致|吻合)|(?:不符合|违背|背离|偏离)[^，,。；]{0,14}目标"
    # The state of an account, and lots told apart by their age or by what was paid.
    r"|现金(?:占比|比例|仓位|比重)|追缴|追保|补缴|爆仓|强平|强制平仓|被动减仓|维持率|购买力|[老新旧]仓(?!库)|税基"
    r"|(?:早期|后期|先前|后来|[老新])的?[那这]?一?(?:部分|头寸|批|笔|段)(?:的?(?:成本|是|在|买|拿))"
    r"|[0-9](?:美元|美金|元|块)?(?:买|拿|建|进)?的?[那这]一?(?:[段笔手]|部分)"
    # A clause that opens with whether the reader is in, or with what the trade has made.
    r"|(?:^|[\s,，。;；:：、!！?？])(?:目前|现在|当前|眼下|手里|手上|账户|既然|因为|由于|毕竟|考虑到|反正)?(?:已经?|仍|还|又|也|都)?"
    r"(?:(?:早就|刚|没|尚未|还没)?(?:在车上|上车|下车)|占(?:到|了)?(?:总|全部)?(?:资产|资金|身家)"
    r"|(?:的|这笔|这一笔)?(?:利润|浮盈)(?:已经?|也|还)?(?:够|很|不|较|比较)(?:厚|薄|丰厚|可观|多|少))"
)

# Shares, an option, an order or money that somebody has or lacks. Unless the clause says for whom or on what
# condition, or what to go on doing, that somebody is the reader.
_MONEY = r"现金(?!流|创造|保底)|余钱|闲钱|资金|子弹|融资|杠杆"
_THING = (
    r"(?:底仓|持仓|仓位|正股|现货|长期仓|长线仓|[长老重满半轻空]仓|持股|头寸|筹码|股票|股份|浮[盈亏]|保护|对冲|保险|托底|兜底"
    r"|(?:期权|看[跌涨]|认[沽购](?!安排|协议))(?!(?:期权)?(?:持仓)?(?:集中|密集|聚集|堆积|未平仓))|[买卖挂]单|委托"
    rf"|{_MONEY})"
)
_SIZE = (
    r"(?:长期|长线|短线|核心|原始|原有|任何|部分|少量|不少|足够|充足|相应|多余|剩余|[笔张批份手股档]"
    r"|[这那几两一大小重轻新老旧底点些儿着了过的约近]|[0-9.%百十千万成半])*"
)
_HAVE = (
    r"(?:持有(?!现金)|拥有|握有|攥着|拿[着了过]|留着|留有|握着|捏着|存着|剩下(?!的)|还剩|剩着?|(?<![所只持拥握])有|无|没"
    r"|[建配][了过有]|买[了过有进]|开了|上了|攒了|囤了|押了|套在|套着|捂着|扛着|抱着|守着|带着|背着|扣着|挂着|压着)"
)
_REMAINS = (
    r"(?:还|仍|已经?|都|早|一直|依然|尚|本来|原本|也|就)*(?:在(?:手|场|身|位|(?=$|\s))|[留挂]着|没动|[没未][卖平丢撤]"
    r"|[没未]成交(?!不算|[就则时前的者部])|到位|建好|有了|满了|偏[重轻大小]|[太过很]?[重轻满](?=$|[\s了]))"
)
_HOLDS = re.compile(rf"{_HAVE}{_SIZE}{_THING}(?![的者时就则人])|{_THING}{_REMAINS}")
_ANYONE = re.compile(
    r"若|如(?![今此])|假[如设]|倘|要是|只要|除非|凡|是否|有没有|有无|[无不]论|不管|哪怕|即[使便]|就算|万一|一旦"
    r"|机构|基金|股东|内部人|散户|投资者|者"
)
_GO_ON = re.compile(r"(?:可以?|应当?|建议|先|继续|维持|保留|能|不|不算|再|宜|别|不要|避免|首选)$")


def _has(sentence: str) -> bool:
    """Whether a clause says what the reader has, or has not."""
    for part in re.split(r"[,，;；:：。！？!?、（）()\n]|\s[—–-]\s", sentence):
        if BUSINESS.fullmatch(part.strip()):
            continue
        for found in _HOLDS.finditer(part):
            before = part[: found.start()]
            theirs = re.search(_MONEY, found[0]) and re.search(_ABOUT, part)
            if not (theirs or _ANYONE.search(before) or _GO_ON.search(before)):
                return True
    return False


# Where nothing is lost, or how far away that is, tells what was paid. A company breaks even as well.
_EVEN = re.compile(
    r"不亏(?![损待欠])|不赔(?!偿)|打平|扯平|(?<![撤返召])(?:[保平]|[回翻][得不]?了?)本(?![土身来质地田部次季年月周公报轮国期])"
    r"|浮[盈亏]|盈亏|扭亏|[由从转][盈亏赚赔](?:转|变|为|成)|转[盈亏]|翻[红绿黑]|解套|套牢|被套|深套|割肉|回血|赚头"
    r"|本钱|老本|血本|窟窿|白忙|白[干等搭](?:了|一)|打水漂|两清"
    # The price from which there is a gain or a loss.
    r"|(?:就是?|才|开始|便|即|都|全|算|刚好|正好|恰好|只能|勉强)(?:要|会|能|可以?|算|是|真的|真正|开始|有)*"
    r"(?:亏(?![损待欠空])|倒亏|赔(?![偿付款])|不?赚|盈利|有?利润|持平|转[正负]|归零)|有得赚"
    r"|(?:以[上下]|之[上下]|[上下]方|往[上下])[^,，。;；]{0,4}[才都就全便即][^,，。;；]{0,4}(?:[赚亏盈净]|利润|赔(?!率))"
    # The gain or the loss is gone, or is told in figures.
    r"|(?:利润|收益(?!率)|盈利(?!能力)|赚[头的到了]?)[^,，。;；]{0,6}"
    r"(?:吐|还[回给掉]|归零|清零|蒸发|抹|没有?了|没$|[完平光]了|泡汤|不保|不见|消失|耗尽|回到零|丢[掉了])"
    r"|[把将][^,，。;；]{0,6}(?:利润|收益|盈利|赚[到来]?的)[^,，。;；]{0,6}[吐还抹丢耗磨亏跌输]"
    r"|亏(?:损|的|掉的)?[^,，。;；]{0,5}(?:消失|抹平|收窄|归零|[补追赚涨][回平上]|弥补|填|清零|没了)"
    r"|(?:还|仍|已经?|多|少|净|一?共|能|可)[赚亏](?:了|着|有)?[约近大概]*[$0-9一二两三四五六七八九十百几]"
    r"|(?:成本|买入?价|进价|本价)[^,，。;；]{0,4}[就才正恰刚便]?[是在为即约](?:(?!股价)[^,，。;；]){0,3}[$0-9]"
    r"|[0-9](?:美元|美金|块)?[^,，。;；]{0,6}是[^,，。;；]{0,6}(?:成本|买入?的?价|进价|买进)"
    r"|(?:加上|算上|连同|计入|扣掉|扣除|减去)[^,，。;；]{0,6}(?:保险|权利金|保费|期权费|对冲|保护)"
    r"|(?:伤|亏|损|动|蚀|碰)[到及掉了]?本金|(?<!永久)本金[^,，。;；]{0,4}(?:损失|受损|不保|安全|缩水)"
)
_ALL = r"(?:the |all |any |that |this |a |current |whole |entire |paper |open )*"
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|spring|summer|autumn|winter)\w*"
_EVEN_ENGLISH = re.compile(
    r"\bbr(?:eak(?:s|ing)?|oke|oken)[ -]?evens?\b|\bmoney back\b|\brecoup|\bunder ?water\b|\bcome out ahead\b"
    r"|\bsquare one\b"
    r"|\b(?:without|no|at) (?:a |any )?loss\b|\blos(?:e|es|ing) money\b"
    r"|\b(?:starts?|begins?) (?:to lose|losing)\b"
    rf"|\b(?:eras|wip|undo|eliminat|recover|offset|surrender|cancel)\w* (?:(?:out|away|off) )?{_ALL}"
    r"(?:loss|gains?|profits?|deficit|shortfall|drawdown)\b"
    rf"|\b(?:giv|hand|mak|claw|w[io]n)\w* (?:back|up) {_ALL}(?:loss|gains?|profits?|deficit|shortfall)\b"
    r"|\b(?:loss|gains?|profits?|deficit|drawdown) (?:\w+ ){0,3}"
    r"(?:disappear\w*|vanish\w*|evaporat\w*|gone|erased|wiped|zero|eliminated)\b"
    r"|\b(?:in|into|to) (?:the |a )?(?:black|red|green|profit|loss)\b|\bmade whole\b"
    r"|\bneutral (?:ground|level|line|point|marker)\b|\bstands? neutral\b"
    r"|\bnothing (?:has |is )?(?:changed|gained|lost)\b|\d is (?:all |pure )?profit\b"
    r"|\bkeeps? (?:it|this|the (?:trade|position)) (?:in profit|profitable)\b"
    r"|\bthe (?:trade|position|book) (?:bleeds?|loses?|turns?|makes?|earns?|shows?)\b"
    r"|\bprincipal (?:is|stays?|remains?|would be) (?:at risk|intact|safe|lost)\b"
    r"|\binto (?:the |your )?principal\b"
    r"|\d (?:cost )?basis\b(?! points?)|\d average (?:from|since|in)\b"
    r"|\b(?:fill|purchase|entry|lot|tranche)s? (?:made |done |bought )?(?:last|in|from|on|of) "
    rf"(?:last |early |late |mid-?)?{_MONTH}\b",
    re.I,
)
_REGAINED = re.compile(
    r"(?:[回升涨][到至]|涨回|升回|重回|[够摸]到|收复)[^,，。;；]{0,6}"
    r"(?:成本(?![控率端结优压])|买入?价(?!位)|(?<!日)均价|[入进]场价|建仓价)"
    r"|\bback (?:up )?(?:to|above) (?:\w+ )?(?:even|cost"
    r"|(?:purchase|entry|buy(?:ing)?|cost|average) (?:price|level|basis))\b",
    re.I,
)
_RISE = re.compile(
    r"[涨升差距缺]|反弹|\b(?:needs?|takes?|requires?|away|short|rise|rall(?:y|ies)|gain|another)\b", re.I
)
_WORKS = re.compile(
    r"业务|毛利|营收|收入|工厂|产能|车型|辆|单车|订阅|项目|部门|产品|生产|出货|销量|现金流|亿"
    r"|\b(?:business|segment|unit|division|factor(?:y|ies)|plants?|cars?|vehicles?|margins?|revenues?|sales"
    r"|[bm]illion|customers?|products?|production|operat\w+|cash flow|subscri\w+|robotaxis?)\b",
    re.I,
)
# Any other word of a gain or a loss beside a number is taken for the reader's as well, once what is said of a
# company, of the market or of an option, and the steps for whoever holds the shares, are set aside.
_GAIN = re.compile(
    r"[亏赚]|赔(?!偿)|本金|账面|利润|收益|盈利|获利|持平|归零|清零|转[正负]|[回倒]?吐|安全垫|缓冲垫|填平|抹平|到手"
    r"|\b(?:loss(?:es)?|gains?|profits?|profitable|losing|lose|lost|in the (?:red|green|black)|ahead)\b",
    re.I,
)
_ASIDE = re.compile(
    r"(?:净|毛|营业|经营|已报|报告|账面|季度|年度|全年|未来|现有|当前|最新|历史|预期|公布的?|真实|旧|软件|汽车|本业|业务|主业"
    r"|每股)+的?(?:利润|盈利|亏损|收益)"
    r"|(?:利润|盈利|收益)(?:率|质量|指引|目标|口径|数字|预期|能力|水平|基础|增[长速]|下[滑降调]|恶化|改善|可信|可靠|可?持续"
    r"|能否|是否|真实|兑现|损害)|(?:利润|盈利)(?:永久|持续|明显|也|会)*(?:受损|受压|承压|见顶|走[弱强])"
    r"|(?:削弱|损害|侵蚀|杀|拖累|提振|支撑|改变|[上下]调)了?(?:盈利|利润)|(?:[0-9]倍|单车|总|为)[”\"]?(?:利润|盈利)"
    r"|利润约?[0-9.]+倍|(?:本身|仍然?|非常|很|继续|高速)+[能会]?赚钱|赚钱(?:能力|机器)"
    r"|赔[率付]|风险收益比?|收益风险比?|(?:投资|债券)回报|吞吐|可能归零|可能[^,，。;；]{0,4}[赚亏]"
    r"|(?:落袋|锁定|锁住|兑现|了结)(?:[^,，。;；]{0,6}(?:利润|收益|风险))?|获利(?:点|了结|盘|回吐|空间|的)|反弹收益"
    r"|上[涨行]收益|从[^,，。;；]{0,10}获利|(?:承受|大幅|最大)[^,，。;；]{0,4}亏损|亏得更多|白赚"
    r"|(?:权利金|期权|保费)[^,，。;；]{0,6}(?:全亏|亏[光完])|(?:全亏|亏[光完])[^,，。;；]{0,4}(?:权利金|保费)"
    r"|(?:基本|大致|大体|环比|同比|指引|增长|几乎)[^,，。;；]{0,4}持平|持平或"
    r"|(?:折价|溢价|涨幅|预期)[^,，。;；]{0,4}[回倒]吐|[回倒]吐[^,，。;；]{0,8}涨幅"
    # In English the market gains and loses too, and a step names the profit it takes.
    r"|\b(?:tak(?:e|es|ing)|lock(?:s|ing)? in|book(?:s|ing)?|secur(?:e|es|ing)|bank(?:s|ing)?) (?:\w+ ){0,3}"
    r"(?:gains?|profits?)\b|\b(?:profit|loss|gain)[ -](?:tak\w+|target|margin|limit|share|sharing|potential|"
    r"estimate|forecast|outlook|warning)s?\b|\bstop[ -]loss(?:es)?\b"
    r"|\b(?:gross|net|operating|quarterly|annual|record|reported|maximum|potential|possible|further|credit|loan|"
    r"job|market|weekly|daily|early|earlier|intraday|session|premarket) (?:loss(?:es)?|gains?|profits?)\b"
    r"|\b(?:limit|cap|reduce|risk)(?:s|ing)? (?:\w+ ){0,3}loss(?:es)?\b|\bahead of\b"
    r"|\b(?:its|their|the (?:day|week|session|month|year|quarter)['’]s) (?:\w+ )?(?:loss(?:es)?|gains?)\b"
    r"|\b(?:shares?|stock|index|sector|market|nasdaq|s&p(?: 500)?) (?:\w+ ){0,2}(?:gains?|loses?|lost)\b"
    r"|\bloss(?:es)? of (?:the |its |a )?(?:licen[cs]e|support|customers?|share|market|approval|access)\b",
    re.I,
)
_FIRM = re.compile(
    r"市[盈销]率|营收|营业|现金流|财报|季报|年报|估值|回款|毛利|净利|订单|销量|交付|拨备|收入|亿|经营|定价|商业化|季度|减产"
    r"|开支|(?:公司|英伟达|特斯拉|苹果|谷歌|微软|亚马逊|台积电|客户|供应商|投资者)(?!的?股)"
    r"|\b(?:nvidia|nvda|apple|aapl|tesla|tsla|alphabet|google|microsoft|amazon|meta|amd|tsmc|openai|company|"
    r"companies|customers?|investors|earnings|revenues?|sales|margins?|quarter(?:ly)?|fiscal|guidance|valuation|"
    r"[bm]illion)\b",
    re.I,
)
# An option that is on offer can lose all it costs.
_PREMIUM = re.compile(r"(?:期权|权利金|保费|价差)[^,，。;；]{0,4}(?:全亏|亏[光完])")
# The buyer of a call or a spread that is on offer breaks even at a price anyone can work out.
_OFFERED = re.compile(
    r"\b(?:calls?|spreads?|straddles?)\b(?!.*\b(?:your|our|my|puts?|hedges?|shares?)\b)", re.I
)


def _gains(sentence: str) -> bool:
    """Whether a number stands beside a gain or a loss that is not said to be anyone else's."""
    return counted(sentence) and not _FIRM.search(sentence) and bool(_GAIN.search(_ASIDE.sub(" ", sentence)))


def tells_the_cost(sentence: str) -> bool:
    """Whether a price or a distance gives away what the shares were bought for."""
    parts = [p for p in re.split(r"[，；。;]|[,:：](?!\d)|\s[—–-]\s", sentence) if p.strip()]
    turns = (_EVEN, _EVEN_ENGLISH) if counted(sentence) else (_EVEN,)
    even = any(
        any(rule.search(p) for rule in turns) and not _WORKS.search(p) and not _PREMIUM.search(p)
        for p in parts
    )
    if (even or _gains(sentence)) and not _OFFERED.search(sentence):
        return True
    for i, part in enumerate(parts):
        if _REGAINED.search(part):
            beside = [p for p in (*parts[max(0, i - 1) : i], *parts[i + 1 : i + 2]) if _RISE.search(p)]
            if counted(part) or any(counted(p) and "跌" not in p for p in beside):
                return True
    return False


# A page of one account or order. A year or the number at the end of a headline is neither.
ACCOUNT = re.compile(
    r"/(?:portfolio|account|wallet|order|transaction|execution|confirmation|position|holding)s?"
    r"(?:/(?:[a-z]{1,5}/)?(?!(?:19|20)\d\d\b)\d|/[a-z]{1,6}-?\d{3}|[-_](?:no|id|number|ref)[-_/][a-z]{0,6}-?\d)",
    re.I,
)


def address(value: str) -> str:
    """A public address, unless the words in it speak of someone's own trade."""
    link = clean_link(value)
    path = link.partition("://")[2]
    while (read := unquote(path)) != path:  # clean_link has bounded how often this can happen
        path = read
    words = re.sub(r"[^A-Za-z0-9$%.]+|(?<!\d)\.|\.(?!\d)", " ", path)
    return "" if ACCOUNT.search(path) or english.speaks_of_a_trade(words) else link


def parts(value: str) -> list[str]:
    if HAN.search(value):
        return END.split(value)
    return english.whole_sentences(value)


def _body(obj: Any, fn: Callable, field: str = "") -> Any:
    if isinstance(obj, dict):
        return {key: _body(child, fn, key) for key, child in obj.items()}
    if isinstance(obj, list):
        return [_body(child, fn, field) for child in obj]
    if (
        isinstance(obj, str)
        and field != "url"
        and not (field in PROTOCOL and re.fullmatch(PROTOCOL[field], obj))
    ):
        return fn(obj, field)
    return obj


def authored(record: dict, fn: Callable) -> None:
    """Only visit the researcher's prose, not vendor text, news or market data."""
    if "analysis" not in record:
        record["text"] = fn(record["text"], "text")
        return
    record["analysis"] = _body(record["analysis"], fn)
    ctx = record["context"]
    if ctx.get("advice"):
        ctx["advice"] = _body(ctx["advice"], fn)
    for row in (ctx.get("sources") or {}).values():
        if row.get("kind") != "news":
            for field in ("claim", "quote", "source"):
                if row.get(field):
                    row[field] = fn(row[field], field)
    if (ctx.get("research") or {}).get("searches"):
        ctx["research"]["searches"] = _body(ctx["research"]["searches"], fn, "searches")


def _stated(sentence: str) -> bool:
    """What the reader has, did or paid is private whatever the model makes of it."""
    return (
        bool(PERSONAL_HISTORY.search(sentence))
        or _has(sentence)
        or tells_the_cost(sentence)
        or bool(assured(sentence))
    )


def _endless(text: str) -> bool:
    """No report has a text or a number like this. The rules would take their time over it."""
    return len(text) > 20_000 or bool(re.search(r"[0-9]{40}", text))


class _English(str):
    """An already redacted field, never a placeholder taken from the source."""


class Rules(Redactor):
    """Apply the existing clause rules except to English analyst prose."""

    def project(self, obj: Any, field: str = "") -> Any:
        if isinstance(obj, str) and (
            field in {"url", "prior_url"} or obj.startswith(("http://", "https://"))
        ):
            # A link holds a public address or nothing, whatever was written there.
            return "" if _endless(obj) else address(obj)
        if isinstance(obj, str) and _endless(obj):
            self.masked += 1
            return MASK
        if isinstance(obj, _English):
            return str(obj)
        if isinstance(obj, str):
            verbatim = field in {"source", "quote"}
            if verbatim and english.private(obj, self.numbers):
                return MASK
            try:
                result = super().project(obj, field)
                return MASK if verbatim and result != obj else result
            except ValueError:
                # A redaction that leaves an unsafe combination loses the whole field.
                self.masked += 1
                return MASK
        return super().project(obj, field)

    def prepare(self, record: dict) -> dict:
        # Keep the English sentence intact until it is examined. Splitting on
        # commas first could turn a personal condition into a public instruction.

        def first(text: str, field: str) -> str:
            if field in {"source", "quote"} or text.startswith(("http://", "https://")):
                # Retain quotations verbatim or drop them in full.
                return text
            if not LATIN.search(text) or _endless(text):
                return text
            if HAN.search(text):
                # Preserve the Chinese clause rules. Apply additional English
                # checks even to short phrases, irrespective of language choice.
                # References are checked on the original clause below.
                # A data key in brackets is not evidence of English prose.
                for sentence in parts(text):
                    latin = HAN.sub(" ", REFERENCE.sub("", sentence))
                    if LATIN.search(latin) and (
                        english.private(latin, self.numbers) or re.search(r"\bflat\b", latin, re.I)
                    ):
                        self.masked += 1
                        return MASK
                return text
            value = english.redact(text, self.numbers)
            if value != text and field in INSTRUCTIONS | CRITERIA:
                self.partial.add((field, text))
            self.masked += int(value == MASK)
            self.anonymized += int(value != text and value != MASK)
            return _English(value)

        staged = copy.deepcopy(record)
        authored(staged, first)
        return self.project(staged)


def _passage(sentence: str) -> str:
    return REFERENCE.sub("", sentence).strip()


def _sentences(text: str) -> list[tuple[str, str]]:
    """Every sentence as it is shown and as it is judged.

    What the rules put behind an exit stays or goes with it.
    """
    found: list[tuple[str, str]] = []
    for part in parts(text) if text != MASK else ():
        value = _passage(part)
        if found and value in ALONGSIDE:
            found[-1] = (found[-1][0] + part, found[-1][1])
        elif value and value != MASK and re.search(r"[\w$]", value):
            found.append((part, value))
    return found


def _alone(part: str) -> str:
    """A sentence without what the rules put behind it."""
    return next((part.removesuffix(more) for more in _LONGEST_FIRST if part.endswith(more)), part)


def _beside(original: list[str], kept: list[str]) -> list[str]:
    """What still stands once the sentences that were refused are gone."""
    refused = {i for i, part in enumerate(kept) if not part}
    # A nearby amount or instruction can lose its subject or qualifier.
    # Keep independent statements explicitly about the issuer.
    gone = refused | {
        j for i in refused for j in (i - 1, i + 1) if 0 <= j < len(kept) and not ISSUER.match(original[j])
    }
    first = min(refused)
    for i, part in enumerate(original):
        # Nobody can tell what a sentence in the other language leans on.
        if not HAN.search(part) or orphaned(REFERENCE.sub("", part), after=i > first):
            gone.add(i)
    linked = [bool(LINKED.search(part)) or english.dependent(part) for part in original]
    for _ in range(8):
        size = len(gone)
        for direction in (range(len(kept)), reversed(range(len(kept)))):
            beside = False
            for i in direction:
                if beside and linked[i]:
                    gone.add(i)
                beside = i in gone
        # What a hidden sentence was the reason for goes with it, however far away.
        gone |= stranded(original, refused, gone)
        if len(gone) == size:
            return ["" if i in gone else part for i, part in enumerate(kept)]
    return [""] * len(kept)


def _fixed(sentence: str, standard: Set[tuple[str, ...]], longest: int) -> bool:
    """Whether the rules wrote all of it. A clause of theirs that stands alone can be the analyst's."""
    said = clauses(sentence)
    ends = {0}
    for i in range(len(said)):
        if i in ends:
            last = min(i + longest, len(said))
            ends.update(j for j in range(i + 1, last + 1) if tuple(said[i:j]) in standard)
    return bool(said) and len(said) in ends


def screen(
    records: list[dict], reviewer: Any, standard: Set[tuple[str, ...]] = frozenset()
) -> tuple[int, int]:
    """One complete decision set, checked before the first sentence is released.

    A sentence that is nothing but ``standard`` wording, which the rules wrote themselves, is not judged.
    Returns how many different sentences were judged, and how many places lost
    one, to the verdict itself or to what stood next to it.
    """
    pool: set[str] = set()
    by_text: dict[str, list[tuple[str, str]]] = {}
    longest = max(map(len, standard), default=0)

    def collect(value: str, field: str) -> str:
        text = unmarked(value)
        if text not in by_text:
            by_text[text] = _sentences(text)
            pool.update(said for _, said in by_text[text] if not _fixed(said, standard, longest))
        return value

    for record in records:
        authored(record, collect)
    scores = reviewer.scores(pool)
    if scores.keys() != pool or any(type(s) not in (int, float) or not 0 <= s <= 1 for s in scores.values()):
        raise ValueError("incomplete Qwen4 review")
    hidden = 0

    def remove(value: str, field: str) -> str:
        text = unmarked(value)
        result = reviewed(text, field)
        lost = any(part not in result and missed(part, field) for part, _ in by_text[text])
        return result + incomplete(field) if result != MASK and (lost or text != value) else result

    def reviewed(text: str, field: str) -> str:
        nonlocal hidden
        units = by_text[text]
        if not units:
            return text
        # Use exactly the boundaries that produced the classifier inputs.
        # Splitting the fragments again can switch languages midway.
        original = [_alone(part) for part, _ in units]
        kept = [
            ""
            if (value in pool and (scores[value] >= PRIVATE_FROM or _stated(plain(value))))
            or PERSONAL_REF.search(part)
            or SECRET.search(plain(part))
            else part
            for part, value in units
        ]
        if all(kept):
            return text
        bad = [part for part, keep in zip(original, kept, strict=True) if not keep]
        if field in {"quote", "source", "searches"}:
            hidden += len(original)
            return MASK
        if HAN.search(text):
            result = "".join(_beside(original, kept)).strip()
        else:
            result = english.join_reviewed(text, original, kept)
        try:
            if any(part.strip() in result for part in bad) or not re.search(
                r"[\w$]", REFERENCE.sub("", result)
            ):
                raise ValueError("nothing publishable")
            result = checked(result)
        except ValueError:
            result = MASK
        hidden += len(original) if result == MASK else sum(not part for part in kept)
        return result

    for record in records:
        authored(record, remove)
        authored(record, lambda text, field: "" if text == MASK and field in LOOKED_UP else text)
    return len(pool), hidden
