"""Keep expiry decisions without publishing a holder's exercise price.

A checkpoint can repeat the price in its machine-readable test, suggested
labels, follow-up instructions, outcome ranges and in a consultant's opinion.
Work on the already reviewed record only. Market data, option chains, SEC
filings and quotes from the news archive are never input to this rewrite.
"""

from __future__ import annotations

import json
import math
import re

from .privacy import MASK, REFERENCE, checked, plain
from .reports import HAN

EXIT = re.compile(
    r"(?:看跌|看涨|期权|保护性期权|认沽|认购).{0,12}到期.{0,8}(?:平仓|处置|处理|退出|行权)"
    r"|(?:平仓|行权|交股).{0,8}(?:到期|截止)"
    r"|\b(?:put|call|option)s?\b.{0,52}\b(?:close|exercise|settle|exit|closeout)\b.{0,35}\bexpir",
    re.I,
)
OPTION_ZH = re.compile(
    r"看跌|看涨|认沽|认购|期权|行权|(?:执行|履约|约定|保护)价(?!格?止损)|卖权|买权|起赔|赔付(?!责任|义务)"
    r"|(?<!成)交股|保险(?!公司|业务|机构|收入|杠|起见)"
    r"|保护(?:线|合约|单|性|开始|就|才|会|从|自)|(?:有|受)保护"
)
DERIVATIVE = re.compile(
    r"\b(?:puts?|(?:covered |long |short |protective |existing )calls?|"
    r"(?:call|put|option) (?:contracts?|expir\w*|spread|position|premium|protection)|"
    r"(?<!strategic )(?<!policy )(?<!pricing )options?|strike(?:s| price)?|"
    r"(?:exit|sell|buy|keep|exercise|close|roll|holding|own) (?:the |a |our |your )?calls?|"
    r"calls? (?:expire|exercise|settle)|called away|(?:the|a|your|existing|protective) hedge"
    r"|protection|insurance|in the money|intrinsic)\b",
    re.I,
)
# What the market holds, expects or lists, and an option to sell instead of an order for the shares. The
# price of any of these belongs to nobody.
MARKET = re.compile(
    r"持仓[^，。；]{0,6}(?:集中|密集|最[多大])|(?:[聚集]集|集中|密集|大量|大额|最[多大])[^，。；]{0,8}(?:持仓"
    r"|看[涨跌]|期权)"
    r"|看[涨跌](?:期权)?(?:最|较|大量)?(?:集中|密集)|未平仓|承接区|(?:密集|集中)[位处区]|最大痛点"
    r"|[期权看涨跌]墙|挂牌"
    r"|成交[^，。；]{0,4}(?:放大|活跃|增加|[最较]多)|参考|期权(?:市场|链)|隐含"
    r"|预期(?:波动|区间|低点|高点|上沿|下沿)|备兑|现金担保|[改换][^，。；]{0,4}卖"
    r"|卖出?[^，。；]{0,12}看跌[^，。；]{0,6}[等接]|投机|买盘|担保(?!金)"
    r"|open interest|max(?:imum)? pain|(?:call|put|gamma) wall|expected (?:move|range)|implied|listed"
    r"|options? (?:chain|market|traders)|covered call|cash.secured|\bsell(?:ing)? an? ",
    re.I,
)
MINE = re.compile(
    r"原仓|手[里上中]|[你您我]们?(?:的|那|卖|买|持)|已经?[卖买]|\b(?:your|our|my|existing)\b"
    r"|\byou (?:hold|own|have|bought|sold|wrote)\b",
    re.I,
)
HELD = re.compile(
    MINE.pattern
    + r"|[现已原]有|持有(?![者人量])|(?<![依仍照])旧|(?<![依委])托|兜|(?<!阻)挡|承担|护[住着]|锁住|盖住|覆盖"
    r"|保底|保护(?:性)?(?:看跌|期权)?的?行权价|\b(?:protective|held|holding|hedge|covers?|protects?|floor)\b",
    re.I,
)
# Words for the price at which an option takes over from the shares.
NAMED_STRIKE = r"行权价|(?:执行|履约|约定|保护)价(?!格?止损)|\bstrikes?\b"
STRIKE = re.compile(
    NAMED_STRIKE
    + r"|保护(?:线|合约)|开始有保护|生效|补偿|赔付(?!责任|义务)|起赔|开始赔|[才就]赔|接手|接管|封顶"
    r"|价[内外]|实值|内在价值|(?<!成)交股|(?:转为|改为|可以?|能)[^，。；]{0,4}行权"
    r"|\b(?:struck|kicks? in|takes? over|caps?|called away|(?:in|out of|at) the money|intrinsic|pays?"
    r"|(?:protection|insurance|hedge) (?:starts?|begins?|appl(?:y|ies)))\b",
    re.I,
)
# An amount as a share price would be written. A thousand separator belongs to other sums.
MONEY = re.compile(
    r"[$＄]\s?([0-9]{1,6}(?:\.[0-9]{1,4})?)(?![0-9.,]*[0-9])"
    r"|(?<![0-9.,])([0-9]{1,6}(?:\.[0-9]{1,4})?)\s*(?:美元|美金)"
)
# A strike that is told in the same breath. The line may be at another price.
_AMOUNT = r"[$＄]?\s?[0-9]+(?:\.[0-9]+)?"
TOLD = re.compile(
    rf"{_AMOUNT}(?:\s*(?:美元|美金))?\s*的?(?:看[跌涨](?:期权)?的?)?(?:行权|执行|履约|约定|保护)价"
    rf"|(?:行权|执行|履约|约定|保护)价(?:格)?(?:仍|还)?(?:是|为|在|定在|：|:)?\s*{_AMOUNT}"
    rf"|{_AMOUNT}[ -](?:(?:put|call|protective|option)s? )*strike"
    rf"|strike(?: price)?(?: (?:of|at|is|stays at|remains))? {_AMOUNT}",
    re.I,
)
# The contract is only proposed, or the price is only somewhere near its strike.
LOOSE = re.compile(
    r"(?:可以?|建议|考虑|如果?|若|不妨|能)[^，。；]{0,8}[卖买有]"
    r"|价(?:格)?[\s$＄0-9.美元金]{0,12}(?:附近|一带|左右)"
    r"|(?:接近|靠近|贴近)[^，。；]{0,14}(?:行权|执行|履约|约定|保护)价"
    r"|\bnear|\b(?:around|close to|just (?:above|below|under|over)|can|could|may|might|would|if|consider)\b",
    re.I,
)
# Nothing but an option sells the shares without another order.
COVERED = re.compile(
    r"(?:不|无需|免|避免|别|勿)[^，。；]{0,4}(?:另[外行]?[^，。；买]{0,2}(?:卖|挂(?!买)|设)"
    r"|重复(?:卖|挂卖|下单))"
    r"|(?:到期|约定|有权)[^，。；]{0,6}(?:卖出?|交出?)[^，。；]{0,6}的?价"
    r"|\b(?:no|not|without|avoids?) (?:\w+ ){0,3}(?:separate|second|duplicate|additional) (?:sale|sell|stop"
    r"|order)"
    r"|\bsell(?:ing)? (?:\w+ ){0,3}twice\b",
    re.I,
)
# Shares that go at one price however low the market is, a price of delivery, the least that a sale brings
# and what a put gains by the dollar all give away the strike of an option that someone has. The group is
# that price, never the one that the market is imagined to fall to.
_AT = r"([$＄]?\s?[0-9]+(?:\.[0-9]+)?(?:\s*(?:美元|美金|元|块))?|相应触发价|行权价)"
_BY = r"(?:按|以|用|照)"
_SOLD = (
    r"(?:的?价格?)?(?:[把将][^，。；]{1,8}?|被)?"
    r"(?:卖(?![盘压])|出售|退出|离场|脱手|出[手货]|交[割收付股出]|成交|兑现|了结|[清平]仓)"
)
_WHATEVER = (
    r"(?:即[使便]|哪怕|就算|[不无][管论]|再(?:怎么|多|往下|继续)?跌|跌[到至破穿]|低于|[崩暴大]跌|跳空"
    r"|最[差坏]|大不了)"
)
_IS = r"(?:仍|还)?(?:是|为|定?在|有|：|:)?(?:大?约)?"
_PRICE_OF_SALE = r"(?:卖出?|售|退出|离场|成交|出手)价格?"
ASSURED = re.compile(
    rf"{_WHATEVER}[^。；]{{0,30}}?(?:也|仍|还|照样|都|依然|总|始终)[^，。；]{{0,8}}?{_BY}{_AT}{_SOLD}"
    rf"|(?:随时|有权|到期(?![以之]?后))[^。；]{{0,16}}?{_BY}{_AT}{_SOLD}"
    rf"|{_BY}{_AT}(?:的?价格?)?(?:交[割收付出]|被[卖买行收]|(?:直接)?(?:卖|交|出售|转让?)给)"
    rf"|交[割收]价格?{_IS}{_AT}"
    rf"|(?:最低|保底|[兜托]底|保证的?|锁[定住]的?)的?净?{_PRICE_OF_SALE}{_IS}{_AT}"
    rf"|{_PRICE_OF_SALE}的?(?:下限|底线|底价|保底价?){_IS}{_AT}"
    rf"|{_AT}的?(?:保底|[兜托]底)的?价"
    rf"|(?:最[低少]|至少|起码|保底)(?:也|还|仍)?(?:可以?|能|会)?(?:{_BY}|卖到?){_AT}(?:{_SOLD}|(?=[，。；]|$))"
    rf"|(?:低于|跌[到至破穿]){_AT}(?:[以之]下|[之以]?后|时)?[^。；]{{0,6}}?每(?:再|多)?[跌少亏低]"
    r"[^。；]{0,16}?(?:看跌|认沽|期权|保护|合约|对冲|保险)[^。；]{0,12}?[增涨多补赚赔升]"
)
_DOLLARS = r"(\$\s?[0-9]{1,6}(?:\.[0-9]+)?(?![0-9,]*[0-9])|[0-9]{1,6}(?:\.[0-9]+)? dollars)"
_LETS_GO = (
    r"\b(?:sell|sold|exit|get out|leave|go(?:es)?|deliver(?:ed)?|unload(?:ed)?)\b[^.;,]{0,30}?\b(?:at|for) "
    + _DOLLARS
)
_HOWEVER = (
    r"\b(?:even (?:if|when|though|after)|no matter|regardless|however (?:far|low|deep)|wherever|can still)\b"
)
ASSURED_ENGLISH = re.compile(
    rf"{_HOWEVER}[^.;]{{0,70}}?{_LETS_GO}|{_LETS_GO}[^.;]{{0,12}}?{_HOWEVER}"
    rf"|\b(?:at|on|by) expir\w+[^.;]{{0,50}}?{_LETS_GO}|{_LETS_GO}[^.;]{{0,24}}?\b(?:at|on|until) expir"
    r"|\b(?:settles?|deliver(?:y|able)|(?:will|would|can|to|are|is) (?:be )?(?:settled?|delivered))\b"
    rf"[^.;,]{{0,24}}?\b(?:at|for) {_DOLLARS}"
    r"|\b(?:minimum|lowest|guaranteed|assured|locked[- ]in|worst[- ]case) (?:\w+ )?"
    rf"(?:sale|selling|exit) price\b[^.;,]{{0,16}}?{_DOLLARS}"
    r"|\b(?:sale|selling|exit) price\b[^.;,]{0,12}?\b(?:floor|can(?:no|['’])t|no lower|never)\b"
    rf"[^.;,]{{0,24}}?{_DOLLARS}"
    r"|\bthe least (?:that )?(?:\w+ ){1,3}(?:get|receive|fetch|bring|sell for)\b[^.;,]{0,24}?\b(?:is|are|be) "
    rf"{_DOLLARS}"
    r"|\b(?:counterparty|other side|option seller|writer of the (?:put|option))\b[^.;,]{0,30}?"
    rf"\b(?:at|for|pays?) {_DOLLARS}",
    re.I,
)
# What a company sells or delivers.
_GOODS = re.compile(
    r"\b(?:cars?|vehicles?|units?|chips?|systems?|customers?|subscri\w+|products?|models?|month)\b", re.I
)
# What a contract would cost now, or what the report changes its choice to.
QUOTED = re.compile(
    r"报价|改[用为选]|变[为成]|换[成到]|选(?!择?权)|占[^，。；]{0,2}股价|\b(?:quoted?|switch|changed?|choose|pick)\b",
    re.I,
)
# It places the price above or below the strike, or at the other end of a range, and does not give the strike.
APART = re.compile(
    r"(?:行权|执行|履约|约定|保护)价(?:[^，。；]{0,8}[之以]?[上下](?:方|面)?|不?[低高]于|[大小]于)"
    r"|(?:[低高大小]于|[低高]过|超过|跌破|突破|离|距)[^，。；]{0,10}(?:行权|执行|履约|约定|保护)价"
    r"|[0-9]\s*(?:美元|美金)?\s*[至到~—–-]\s*(?:行权|执行|履约|约定|保护)价"
    r"|(?:行权|执行|履约|约定|保护)价\s*[至到~—–-]\s*[$＄]?\s?[0-9]"
    r"|\b(?:above|below|under|over|away from) (?:\w+ ){0,3}strike",
    re.I,
)
# What is said of the market and what is said of one contract can share a clause.
JOINED = re.compile(r"[也又](?:正|恰好|刚好)?是|且|同时|以及|\band\b", re.I)
PROTECTIVE = re.compile(
    r"(?:保护(?:性|用)?的?(?:看[跌涨]|认[沽购]|期权|合约)*|原(?:来|先|有|定)?)的?(?:行权|执行|履约)价"
    r"|保护性?(?:看[跌涨]|认[沽购]|期权|合约)|\bprotective (?:put|call|option)"
    r"|\bstrike (?:price )?of the protective",
    re.I,
)
# A stop, or the words that point at one or at a price just named.
STOP = re.compile(r"止损|离场|退出|触[价发及]|线(?![上下程索])|\b(?:stops?|exits?|line|level)\b", re.I)
SAME = re.compile(
    r"[就正即便]是|就在|等于|一致|重合|相同|一样|对齐|吻合|同[一价]|沿用|当[作成]|设[在为]|放[在到]|定在"
    r"|\b(?:is|equals?|match(?:es)?|same|at|exactly|lines? up)\b",
    re.I,
)
# The end of an option can also be no more than a date.
MOMENT = re.compile(r"(?:到期|平[仓掉]|卖[掉出]|行权)[以之]?[后前]|\b(?:after|until|before|once)\b", re.I)
# Keep unrelated quotes, standalone technical support and order levels.
PUBLIC_ZONE = re.compile(
    r"均线|持仓最?集中|期权密集区|支撑区|预期区间|阻力|未平仓量|年内低点|不预挂|对应约[0-9.]+[—至]|"
    r"covered call premium|open interest|support zone|resistance",
    re.I,
)
POSITION = re.compile(
    r"保护线|行权|到期前|到期时|钉住|续保|交股|换保|退出|留股|(?:按|同时|双)平|若高于|若低于|"
    r"平仓|净卖价|门槛|判定价|判断线|分流|估处理|intrinsic|expiry|strike|exercise",
    re.I,
)
OTHER = "\ue000"  # A private character, which no report has.
PRICE = r"[0-9]+(?:\.[0-9]+)?"
GAP = (
    r"(?:约|大约|近|至少|超过|为|需|要|得|还|差|低|高|仍|再|有|涨|反弹|升|回升|上){0,7}"
    + PRICE
    + r"(?:%|％|美元)"
)


# With one of these behind it a number is a date, a time or an amount of something else.
UNIT = (
    r"[天日秒度%％倍万亿兆家名项张份笔台辆]|股(?!价)|个(?!股)|条(?!件)|人(?![工民手])"
    r"|周(?![一二三四五六日末])"
    r"|次(?![日周月年])|手(?![动工里上中头续])"
    r"|-?(?i:[mbkt]|[bm]n|(?:m|b|tr)illion|shares?|contracts?|days?|weeks?|months?|years?|hours?|minutes?"
    r"|people|percent|basis points|bps|times|x|q)(?![A-Za-z])"
)


def _price_token(value: int | float) -> str:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0 or value > 1_000_000:
        raise ValueError("invalid expiry threshold")
    price = f"{value:.8f}".rstrip("0").rstrip(".")
    if float(price) != value:
        raise ValueError("unsupported expiry precision")
    amount = re.escape(price) + (r"0*" if "." in price else r"(?:\.0+)?")
    before, unit = r"(?<![\d.A-Za-z])(?<!\d[:：])(?<!\d,)", UNIT
    if value <= 100 or 1900 <= value <= 2100:
        unit += "|年"
    if value <= 60:
        unit += r"|分(?![批别两三四几多])"
    if value <= 31:
        before += r"(?<!\d[/-])"
        unit += r"|[/-]\d"
    if value <= 24:
        unit += r"|[月时]|[:：]\d"
    if value <= 10:
        unit += r"|季|成(?![交本])"
    after = rf"(?!\d|\.\d|,\d{{3}}(?!\d)| ?(?:{unit}))"
    return before + r"(?:[$＄]\s*)?" + amount + after + r"(?: ?(?:美元|美金))?"


def _words(text: str, price: re.Pattern, boundary: str) -> str:
    if not price.search(text):
        return text
    if not HAN.search(text) or re.search(r"[A-Za-z]{2,}\s+[A-Za-z]{2,}\s+[A-Za-z]{2,}", text):
        # The Chinese substitutions cannot safely preserve a different
        # language's condition, units or arithmetic.
        return MASK

    # Keep the direction without a difference or percentage which could be
    # combined with the quoted spot price to recover the original threshold.
    def phrase(match):
        part = match[0]
        if not price.search(part) or (PUBLIC_ZONE.search(part) and not POSITION.search(part)):
            return part
        found = [m.span() for m in price.finditer(part)]

        def other(m):
            # The strike of another contract keeps its name.
            near = any(0 <= m.start() - end <= 2 or 0 <= start - m.end() <= 2 for start, end in found)
            return m[0] if near else OTHER

        part = price.sub("行权价", re.sub("行权价", other, part))
        part = re.sub(r"行权价格?[为是的约]{0,2}行权价格?", "行权价", part)
        part = re.sub(r"行权价(?:以上|以下)的行权价", "行权价", part)
        part = re.sub(r"行权价减现价是" + PRICE + r"美元", "按行权价与现价之差估算", part)
        part = re.sub(
            r"行权价(?:看跌|看涨)内在价值"
            + PRICE
            + r"(?:美元)?(?:，标记"
            + PRICE
            + r"(?:低了"
            + PRICE
            + r")?)?",
            "按内在价值核对期权标价",
            part,
        )
        part = re.sub(r"离行权价[还只]?差" + GAP, "尚未达到行权价", part)
        part = re.sub(r"比行权价低" + GAP, "低于行权价", part)
        part = re.sub(
            r"(?:从|由)" + PRICE + r"(?:美元)?(?:回到|涨回|反弹至)行权价(?:需|要)" + GAP,
            "股价需反弹才能回到行权价",
            part,
        )
        part = re.sub(r"现价回到行权价(?:需|要)" + GAP, "股价需反弹才能回到行权价", part)
        part = re.sub(r"回到行权价(?:需|要)" + GAP, "股价仍需反弹才能回到行权价", part)
        part = re.sub(r"略(低|高)于行权价（如\s*[\x60‘’“”'\"$#0-9. ]+）", r"略\1于行权价", part)
        part = re.sub(r"上限应低于行权价，如" + PRICE, "上限应低于行权价", part)
        part = re.sub(r"判定价从" + PRICE + r"(?:美元)?改为行权价", "判定价调整为行权价", part)
        part = part.replace("收盘仍在行权价之上", "收盘价高于行权价")
        part = part.replace("股价已在行权价以下", "股价低于行权价")
        part = part.replace("已经在行权价下方", "股价低于行权价")
        part = part.replace("股价需反弹才能回到行权价，超过", "回到行权价所需的涨幅超过")
        part = part.replace("股价仍需反弹才能回到行权价，高于", "回到行权价所需的涨幅高于")
        part = part.replace("行权价看跌期权的保护线", "看跌期权的保护线")
        part = part.replace("处理行权价看跌期权", "如有相应看跌期权，复核处理方式")
        part = part.replace("用行权价作为判断线", "以行权价为判断线")
        part = part.replace("行权价这1档", "行权价对应的合约").replace("行权价这一档", "行权价对应的合约")
        part = re.sub(
            r"(?<!若)(周[一二三四五])?股价(在|回到)行权价以上，看跌期权就作废了",
            r"若\1股价\2行权价以上，看跌期权将失效",
            part,
        )
        part = part.replace(
            "仅适用于行权价上方减半并换保后的余股", "若股价高于行权价且选择减半并续保，仅对余股执行"
        )
        return part.replace("行权价", boundary).replace(OTHER, "行权价")

    result = re.sub(r"[^。；！？\n]+", phrase, text)
    if result == text:
        return text
    try:
        return checked(result)
    except ValueError:
        return MASK


def _apply(value, price, boundary, field=""):
    if isinstance(value, dict):
        return {k: _apply(v, price, boundary, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_apply(v, price, boundary, field) for v in value]
    if isinstance(value, str) and field not in (
        "id",
        "url",
        "prior_url",
        "at",
        "key",
        "strategy_id",
        "quote",
        "date",
    ):
        return _words(value, price, boundary)
    return value


def _range(outcome, value, boundary):
    lo, hi = outcome.get("price_low"), outcome.get("price_high")
    if value not in (lo, hi):
        return

    def name(amount):
        if amount == value:
            return boundary
        _price_token(amount)
        return f"{amount:g}美元"

    if lo and hi:
        interval = name(lo) if lo == hi else name(lo) + "至" + name(hi)
        lead = outcome.get("then") or ""
        suffix = "之后一周预计股价为" + interval + "。"
        outcome["then"] = checked(lead.rstrip("。") + "。" + suffix if lead else suffix)
    outcome["price_low"] = outcome["price_high"] = None


LINES = ("entries", "price_checks", "stop", "targets", "sells", "stops")
# Where an option is only proposed, its strike belongs to nobody yet.
PROPOSALS = ("options", "replacement_review", "strategies", "instrument_choice", "quote", "url")


def _named(text: str) -> tuple[list[str], int]:
    """The clauses about an option other than the market's, and how many clauses there are."""
    text = plain(REFERENCE.sub("", text))
    parts = [p for p in re.split(r"[；;。！？!?\n]|(?<!\d),|,(?!\d)|\.(?=\s|$)", text) if p.strip()]
    named = [p for p in parts if _optional(p)]
    return [p for p in named if MINE.search(p) or PROTECTIVE.search(p) or not _market(p)], len(parts)


def _optional(text: str) -> bool:
    return bool(OPTION_ZH.search(text) or DERIVATIVE.search(text))


def _market(clause: str) -> bool:
    """Whether everything a clause says of options is the market's."""
    return all(MARKET.search(p) for p in JOINED.split(clause) if _optional(p))


def assured(text: str) -> list[str]:
    """The prices at which shares can be delivered whatever the market does."""
    rules = (ASSURED,) if _GOODS.search(text) else (ASSURED, ASSURED_ENGLISH)
    return [m[m.lastindex] for rule in rules for m in rule.finditer(text) if m.lastindex]


def _own_strike(why: str, price: re.Pattern) -> bool:
    """Whether a line is drawn at the strike of an option that someone already has."""
    if COVERED.search(plain(why)) or any(map(price.search, assured(plain(why)))):
        return True
    named, size = _named(why)
    contract = re.compile(
        price.pattern + r"\s*的?(?:保护性?)?(?:看[跌涨]|认[沽购]|期权|(?:protective )?(?:puts?|calls?)\b)",
        re.I,
    )
    for part in named:
        told = [m[0] for m in TOLD.finditer(part)]
        if APART.search(part) or (told and not any(price.search(t) for t in told)):
            continue
        # Any word of a strike will do. The clause beside it, or none at all, may have the price.
        called = STRIKE.search(part) or contract.search(part)
        if (price.search(part) and HELD.search(part)) or (called and not LOOSE.search(part)):
            return True
    # A reason that speaks of nothing else and never says what the price is for leaves it no other meaning.
    return bool(named) and len(named) == size and not any(price.search(p) or MOMENT.search(p) for p in named)


def _lines(plan):
    """Every price line of a plan, with the group it is in."""
    for group in (plan, plan.get("later") or {}):
        for key in LINES:
            rows = group.get(key) or []
            for line in [rows] if isinstance(rows, dict) else rows:
                if line.get("price") is not None:
                    yield key, line


def _texts(value, field=""):
    if isinstance(value, dict):
        for key, child in value.items():
            if key not in PROPOSALS:
                yield from _texts(child, key)
    elif isinstance(value, list):
        for child in value:
            yield from _texts(child, field)
    elif isinstance(value, str):
        yield value


def _tied(texts, plan, outlook=None) -> set[float]:
    """The prices that a passage anywhere in the report puts at the strike of someone's option.

    The reason beside a line need not say so itself. A summary, an outcome or a consultant's opinion
    can, and can leave the number to the line.
    """
    stops = {line["price"] for key, line in _lines(plan) if key in ("stop", "stops")}
    levels = {line["price"] for _, line in _lines(plan)}
    outlook = outlook or {}
    levels |= {outlook.get(key) for key in ("review_below", "review_above")}
    levels |= {(outlook.get("shock") or {}).get(key) for key in ("price_low", "price_high")}
    for event in plan.get("checkpoints") or []:
        check = event.get("check") or {}
        levels |= {check.get("value")} if check.get("metric") == "price" else set()
        levels |= {row.get(key) for row in event.get("outcomes") or [] for key in ("price_low", "price_high")}
    tokens = {level: re.compile(_price_token(level)) for level in levels if level}

    def prices(text):
        found = {level for level, token in tokens.items() if token.search(text)}
        return found | {float(m[1] or m[2]) for m in MONEY.finditer(text)} - {0.0}

    tied = set()
    for text in texts:
        before = ""
        for sentence in re.split(r"(?<=[。！？!?\n])|(?<=[a-z]\.)\s", plain(REFERENCE.sub("", text))):
            tied |= {level for price in assured(sentence) for level in prices(price)}
            for part in _named(sentence)[0]:
                if not STRIKE.search(part) or LOOSE.search(part) or QUOTED.search(part):
                    continue
                if told := {n for m in TOLD.finditer(part) for n in prices(m[0])}:
                    # A strike with its number can be one to buy. It is someone's where the clause says so.
                    tied |= told if STOP.search(part) or HELD.search(part) else set()
                    continue
                if APART.search(part):
                    continue
                if STOP.search(sentence) and re.search(NAMED_STRIKE, part, re.I):
                    tied |= stops
                tied |= prices(part) or prices(sentence) or (prices(before) if SAME.search(part) else set())
            before = sentence
    return tied


def _option_lines(plan, raw, edits):
    """Collect contract levels across both groups before pruning any line."""
    for _, line in _lines(raw):
        level = line["price"]
        if level not in edits:
            price = re.compile(_price_token(level))
            if _own_strike(line.get("why") or "", price):
                edits[level] = price, "相应触发价"
    for group in (plan, plan.get("later") or {}):
        for key in LINES:
            rows = group.get(key)
            if isinstance(rows, list):
                group[key] = [line for line in rows if line.get("price") not in edits]
            elif isinstance(rows, dict) and rows.get("price") in edits:
                group[key] = None
    for event in plan.get("checkpoints") or []:
        check = event.get("check") or {}
        if check.get("metric") == "price" and check.get("value") in edits:
            event.pop("check")
        for outcome in event.get("outcomes") or []:
            if outcome.get("price_low") in edits or outcome.get("price_high") in edits:
                outcome["price_low"] = outcome["price_high"] = None


def relative_exits(record: dict, original: dict) -> None:
    """Unlink a derivative exit test before the public reader builds charts."""
    analysis = record.get("analysis") or {}
    plan = analysis.get("plan") or {}
    # As the report has them. The ranges written below name a strike beside another price.
    opinions = [row.get("opinion") for row in (record.get("context") or {}).get("advice") or []]
    passages = list(_texts([analysis, opinions]))
    # A news trigger is a condition in the plan. State that condition
    # without suggesting an investor has executed or authorised the step.
    for event in plan.get("checkpoints") or []:
        if event.get("what") == "开盘执行已触发的减半":
            event["what"] = "若符合减半条件且有持股，在开盘时处理"
        for outcome in event.get("outcomes") or []:
            if outcome.get("then") == "已经触发的就全部离场。":
                outcome["then"] = "若已符合退出条件且有持股，全部退出。"
    for item in (plan.get("later") or {}).get("sells") or []:
        if item.get("why") == "迟交已经触发减半；开盘只选择退出方式，不再判断要不要减。":
            item["why"] = "迟交符合计划的减半条件。如有持股，开盘时只需选择退出方式。"
    if (plan.get("change") or "").startswith("上一版的「迟交减半」已触发"):
        plan["change"] = checked(
            plan["change"].replace("上一版的「迟交减半」已触发", "迟交符合上版计划的减半条件", 1)
        )
    edits = {}
    raw_plan = original.get("analysis", {}).get("plan") or {}
    raw_events = raw_plan.get("checkpoints") or []
    for i, event in enumerate(plan.get("checkpoints") or []):
        check = event.get("check") or {}
        # Inspect the source too. Redaction may already have removed every
        # mention of the contract while leaving its numeric check in place.
        raw_event = raw_events[i] if i < len(raw_events) else event
        about = [str(raw_event.get(k) or "") for k in ("what", "question", "when")]
        if check.get("metric") == "price":
            # The step that follows can be the only place which says whose price is compared.
            about += [str(raw_event.get(k) or "") for k in ("if_yes", "if_no")]
            about += [
                str(item.get(k) or "")
                for item in raw_event.get("outcomes") or []
                for k in ("label", "then", "evidence")
            ]
        expires = EXIT.search(REFERENCE.sub("", " ".join(about)))
        derivative = any(DERIVATIVE.search(p) or not expires for text in about for p in _named(text)[0])
        if derivative or check.get("metric") == "gain_pct":
            for outcome in event.get("outcomes") or []:
                outcome["price_low"] = outcome["price_high"] = None
            if check.get("metric") == "gain_pct":
                event.pop("check")
                continue
        if check.get("metric") != "price" or not (derivative or expires):
            continue
        level = check["value"]
        token = re.compile(_price_token(level))
        if "到期前平仓" in event.get("what", "") and "期权" in event["what"]:
            event["what"] = "若持有相应期权，到期前如何处理"
        event.pop("check")
        # A price trigger can be independent of the option's strike. Call it
        # the comparison level unless the matching strike is explicit.
        claim = json.dumps(original.get("analysis") or {}, ensure_ascii=False)
        same_strike = any(
            re.search(r"行权价(?:为|是)?\s*$", claim[max(0, m.start() - 8) : m.start()])
            or re.match(r"(?:的)?(?:看跌|看涨)(?:期权)?", claim[m.end() :])
            for m in token.finditer(claim)
        )
        boundary = "行权价" if same_strike else "相应触发价"
        for outcome in event.get("outcomes") or []:
            _range(outcome, level, boundary)
        edits[level] = token, boundary
    outlook = analysis.get("outlook") or {}
    for level in sorted(_tied(passages, raw_plan, outlook) - edits.keys()):
        edits[level] = re.compile(_price_token(level)), "相应触发价"
    _option_lines(plan, raw_plan, edits)
    for field in ("review_below", "review_above"):
        if outlook.get(field) in edits:
            outlook[field] = None
    shock = outlook.get("shock") or {}
    if shock.get("price_low") in edits or shock.get("price_high") in edits:
        shock["price_low"] = shock["price_high"] = None
    # The page draws these as well, and puts the first of them in the place of a stop that is missing.
    action = analysis.get("action") or {}
    for key in ("invalidation_price", "entry_low", "entry_high"):
        if action.get(key) in edits:
            action[key] = None
    # An exercise instruction can belong to a sibling event (e.g. a
    # trading halt) rather than the event carrying the expiry price test.
    # Only restore a fixed action when both comparisons in the source point
    # to this exact level and duplicate selling was explicitly ruled out.
    for price, boundary in edits.values():
        record["analysis"] = _apply(record["analysis"], price, boundary)
        for event in record["analysis"]["plan"].get("checkpoints") or []:
            match: dict = next((c for c in raw_events if c.get("id") and c["id"] == event.get("id")), {})
            for outcome in event.get("outcomes") or []:
                then = outcome.get("then") or ""
                missing = f"股价低于{boundary}时，若股价不低于{boundary}"
                if missing not in then:
                    continue
                raw: dict = next(
                    (
                        r
                        for r in match.get("outcomes") or []
                        if r.get("key") and r["key"] == outcome.get("key")
                    ),
                    {},
                )
                source = raw.get("then") or ""
                if not re.search(
                    "股价低于"
                    + price.pattern
                    + r"时，通过券商行权[^。；]{0,80}不另卖[^。]{0,36}若股价不低于"
                    + price.pattern,
                    source,
                ):
                    raise ValueError("incomplete expiry condition")
                action = (
                    f"若股价低于{boundary}且持有相应期权，可通过券商行权交股，"
                    f"不要重复卖出同一批股票。若股价不低于{boundary}"
                )
                outcome["then"] = checked(then.replace(missing, action))
        ctx = record.get("context") or {}
        if "advice" in ctx:
            ctx["advice"] = _apply(ctx["advice"], price, boundary)
        for row in (ctx.get("sources") or {}).values():
            if row.get("claim") and row.get("kind") != "news":
                row["claim"] = _words(row["claim"], price, boundary)
