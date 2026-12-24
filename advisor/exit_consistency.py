"""Refuse literal contradictions between a new draft's terms and its executable lines.

The independent reviewer still checks wider meanings, including what an event proves. These
checks can only object, never create an exit, change its terms or authorise anything.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import combinations

from . import wording
from .analytics.plan import review_terms_match
from .analytics.price_words import CJK, CONDITION, ELSEWHERE
from .schemas import BULLISHNESS
from .util import cents, finite

# A price mentioned in an unrelated sentence (or as part of a citation, percentage, date or
# moving average) must not attach that sentence's conditions to this line. Keep decimal points.
_SENTENCE = re.compile(r"[。；;！？!?\n]|(?<!\d)\.|\.(?!\d)")
_NUMBER = re.compile(r"(?<![\d.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\d.]|\s*[%％年月日天])")
_CITATION = re.compile(r"\[[^\]]*\]")
_ACTION = re.compile(
    r"退出|离场|出局|清仓|平仓|兑现|卖|减仓|减持|止[盈损]|落袋|失效|触及|上探|跌破|低于|收盘|收在|收于|站稳"
    r"|\b(?:sell|trim|exit|reduce|liquidate|stop|target|touch(?:es)?|"
    r"breaks?|falls?|drops?|clos(?:e[sd]?|ing)|take profit)\b",
    re.I,
)
_BOTH_LOTS = r"(?:底仓[和及与、](?:交易|短线)仓|(?:交易|短线)仓[和及与、]底仓)"
_SHARES = r"(?:positions?|shares?|holdings?|lots?|stakes?)"
_BOTH_EN = rf"(?:core(?: {_SHARES})? and (?:the )?trading|trading(?: {_SHARES})? and (?:the )?core) {_SHARES}"
_ALL = re.compile(
    r"(?:投资|长期|核心|长线)底?仓(?:和|及|与|、)(?:剩余)?(?:交易|短线)仓"
    r"|(?:交易|短线)仓(?:和|及|与|、)(?:剩余)?(?:投资|长期|核心|长线)底?仓"
    rf"|(?:^|(?<=[，,]))(?:不区分{_BOTH_LOTS}|{_BOTH_LOTS}(?:都|全部|一并)(?:退出|卖出|清仓|止损))(?=[，,]|$)"
    rf"|\b(?:both (?:the )?{_BOTH_EN}|{_BOTH_EN} alike)\b",
    re.I,
)
# "新增仓位" can name the denominator of an entry weight. Bind that phrase to its buy
# before taking the clauses around an exit price, when the buy itself may be out of view.
# Keep the rest of the sentence, including any separate restriction on the sale.
_LOT = r"(?:短线|短期|交易|战术|反弹|波段|事件|投机|机动|新增)(?:交易)?(?:仓位?|持仓|头寸|部分)"
_ENTRY_WEIGHT = re.compile(
    r"((?:^|[，,])[^，,卖退减清平止兑]{0,64}?(?:买入|买单|建仓|加仓)[，, ]*"
    r"(?:(?:各|每)[档批笔])?(?:分别|各)?占(?:本次|本轮)?(?:计划|拟)?)"
    + _LOT
    + r"(?=的?\s*\d+(?:\.\d+)?\s*[%％]\s*(?:[、，,/]|$))"
)
_NO_ADDITION = re.compile(r"(?:不再|暂停|停止|禁止)新增仓位(?=[，,、]|$)")
_SCOPE = re.compile(
    rf"{_LOT}"
    r"|(?:交易|短线)(?:性)?的那部分"
    r"|(?:卖出?|卖掉|退出|止损|减掉)(?:这(?:一)?批|该批|短线加的部分|分批买入的部分)"
    r"|(?:只|仅)(?:卖出?|卖掉|退出|减持|清掉)[^，,]{0,8}(?:批|买入的部分)"
    r"|(?:底仓|核心仓)(?:减去|减掉|卖出)"
    r"|(?:退出|卖出|减持|清掉)本(?:轮|次)[^，,。]{0,10}(?:持仓|仓位|头寸)"
    r"|(?:只|仅)(?:对|针对|退出|卖出|卖|减持)?(?:按|为)?本(?:次|轮|计划).{0,10}(?:部分|持仓|仓位)"
    r"|(?:不动|保留|不卖|排除|不含|不涉及|不包括|不影响).{0,8}(?:底仓|核心仓|长期仓|长线仓)"
    r"|(?:底仓|核心仓|长期仓|长线仓).{0,6}(?:不(?!再等|等|必等)|另行|单独|除外|保留)"
    r"|\b(?:trading|short[- ]term|tactical|swing|speculative|incremental|newly (?:added|bought)) "
    r"(?:shares?|lots?|positions?|portions?|sleeves?|tranches?)\b"
    r"|\b(?:sell|trim|exit|reduce) (?:only )?(?:this|that|the (?:latest|new|last|first|most recent)) "
    r"(?:lot|tranche|batch)\b"
    r"|\b(?:keep|retain|hold|preserve|exclude|excluding|except(?: for)?|leave|spare|"
    r"without (?:selling|touching)|(?:not|never|don['’]t) (?:sell|touch|trim|exit|reduce)) "
    rf"(?:the |our |my )?(?:core|long[- ]term {_SHARES})\b"
    rf"|\b(?:core|long[- ]term) {_SHARES} "
    r"(?:(?:is|are|stay|stays|remain|remains) )?(?:intact|untouched|unchanged|excluded|off limits)\b",
    re.I,
)
# The manual ticket takes a fraction of the holding, the standing ticket a fraction
# of what is available. A fraction explicitly limited to free shares needs a person.
_AVAILABLE = re.compile(
    r"(?:可(?:自由)?(?:卖出?|售|出售)|未受保护的?)(?:的)?(?:正股|持仓|股数|份额|股份|仓位)?的(?:约)?(?:\d|[一二三四五六七八九十半])"
    r"|(?:\d+[%％]|[二三四五六七八九十]分之[一二三四五六七八九])(?:的)?可(?:自由)?(?:卖出?|售|出售)(?:的)?(?:正股|持仓|股数|份额|股份|仓位)"
    r"|(?:\d+(?:\.\d+)?\s*(?:%|percent)|\b(?:half|a quarter|one[- ](?:third|half|quarter)))"
    r"\s+(?:of )?(?:the |what is )?(?:then[- ]|currently )?(?:(?:available|free|sellable|unprotected|"
    r"unencumbered)(?: shares?| holdings?| position| balance| quantity| amount| stock)"
    r"|(?:shares?|holdings?|position|quantity|number of shares) (?:that (?:is|are) |then )?(?:available|free|"
    r"unprotected)|available to sell)\b"
    r"|\b(?:available|free|sellable|unprotected) (?:shares|"
    r"holdings?|position) as (?:the )?(?:base|denominator)\b",
    re.I,
)
# Advance approval is compatible with a standing instruction. Remove just the
# waiver, so a second, affirmative instruction in the same sentence still counts.
_REVIEW = (
    r"(?:manual|human|reader|user)(?:['’]s)? (?:review|approval|confirmation|verification|decision|"
    r"sign[- ]?off|execution|intervention)|confirmation by (?:the )?(?:reader|user)"
)
_ASKED = (
    r"(?:reader|user) (?:(?:must|should|has to|needs to|to) )?"
    r"(?:confirms?|approves?|decides?|verif(?:y|ies)|signs? off)"
)
_BY_HAND = (
    r"manually (?:confirm|approve|verify|review|sell|execute)|"
    r"(?:confirm|verify|review|sell|execute) manually"
)
_WAIVED = re.compile(
    r"\b(?:no|without|not (?:need|require)|doesn['’]t (?:need|require)|no need for) "
    rf"(?:(?:a|any|separate|additional|further|to) ){{0,3}}(?:{_REVIEW}|{_BY_HAND})\b"
    rf"|\b(?:{_REVIEW}) (?:is )?not (?:necessary|required|needed)\b"
    rf"|\b{_ASKED} (?:in advance|beforehand|later)\b",
    re.I,
)
_MANUAL = re.compile(
    r"(?<!无)(?<!不)(?:仅|只|必须|需|须|应|由|请|等)(?:能|可|先|要|经|待|做|再|由|读者){0,3}"
    r"(?:人工|手动)(?:确认|复核|判断|操作|处理|卖出|执行)"
    r"|(?<!无需)(?<!不必)(?<!无需再)(?:手动|人工)确认(?:卖|退出|减仓|全部退出)"
    r"|(?<!无需)(?<!不必)(?:人工|手动)(?:核实|复核|确认)(?:后|才|再)[^。；，,]{0,8}(?:卖|退|减|兑现)"
    r"|(?:仅限|只限|只触发|仅触发)(?:手动|人工)|(?<!并非)不预授权|留给读者到价确认"
    r"|(?:只|仅)(?:作|做|供|触发)?(?:提醒|复核|预警|重新评估)|(?:禁止|不可|不得|不要|不能)(?:自动卖出|自动执行|预授权)"
    r"|\b(?:manual(?:ly)? only|(?:alert|notify|review|watch|monitor|remind)[- ]only|"
    r"only (?:an? )?(?:alert|reminder|review)|(?:do not|don['’]t|never|cannot) "
    r"(?:automate|pre[- ]?authori[sz]e|automatically (?:sell|exit|execute|trade)|"
    r"(?:sell|exit|execute|trade) automatically)|"
    r"no (?:automatic (?:sale|execution|trading)|pre[- ]?authori[sz]ation)|"
    r"not an automatic (?:sale|sell|exit|stop|order|execution)|"
    r"ask (?:the )?(?:reader|user) (?:whether|if|first|before)|"
    rf"{_ASKED}|{_BY_HAND}|{_REVIEW})\b",
    re.I,
)
# More of the same for a text that is in English throughout. What is written in Chinese, or in both, is read
# by the words above alone.
_ACTION_EN = re.compile(
    r"\b(?:sell(?:s|ing)?|sales?|sold|trim(?:s|med|ming)?|exit(?:s|ed|ing)?|reduc(?:e[sd]?|ing|tions?)|"
    r"liquidat(?:e[sd]?|ing|ions?)|stops?|targets?|touch(?:es|ed|ing)?|breaks?|falls?|drops?|"
    r"clos(?:e[sd]?|ing)|tak(?:e|es|ing) (?:partial |some )?(?:profits?|gains)|profit[- ]taking|"
    r"cut(?:s|ting)? (?:(?:the|your|its|our) )?(?:exposure|positions?|holdings?|stake|shares))\b",
    re.I,
)
_SCOPE_EN = re.compile(
    r"\b(?:sell|trim|exit|reduce|cut|close) only (?:the |those |these )?(?:(?:new(?:est|ly \w+)?|latest|last|"
    r"first|most recent|recent(?:ly \w+)?|added|extra|incremental) (?:[\w#]+ )?(?:shares|lots?|tranches?|"
    r"batch|purchases?|buys?|additions?)|(?:(?:newest|latest|last|first) )?(?:[\d#@]+ )?shares (?:(?:that|"
    r"which) (?:was|were) |you )?(?:\w+ )?(?:bought|purchased|added|acquired|"
    r"from (?:\w+ )?(?:\w+['’]s )?(?:purchases?|buys?|"
    r"additions?|tranche|lot)))\b",
    re.I,
)
_FORBIDS = re.compile(
    r"\b(?:(?:do not|don['’]t|never|cannot|can['’]t|must not|should not|may not) (?:sell|exit|trim|reduce|"
    r"cut|close|liquidate|act|trade|execute)\b|no (?:sales?|exits?|trades?|orders?)\b|never\b)"
    r"[^.;:!?，,]{0,60}?\bwithout\b",
    re.I,
)
_DENIED = re.compile(
    r"\b(?:no|not|never|nor|neither|cannot|without|unless|except\w*|forbid\w*|forbade|prohibit\w*|bann?ed|"
    r"bans?|barr?(?:ed|s)|disallow\w*|unacceptable|illegal|violat\w*|breach\w*|wrong|mistake|refus\w*|"
    r"reject\w*|"
    r"avoid\w*|refrain\w*|abstain\w*|resist\w*|rule[sd]? out|off[- ]limits)\b|n['’]t\b",
    re.I,
)
_MANUAL_EN = re.compile(
    r"\bonly (?:after|with|on|upon|once|when|if|following|by) (?:you(?:['’]ve| have)? (?:\w+ )?(?:approved?|"
    r"confirm(?:ed)?|agreed?|sign(?:ed)? off|verif(?:y|ied))|(?:(?:getting|receiving|obtaining) )?your "
    r"(?:\w+ ){0,2}?(?:approval|confirmation|consent|sign[- ]?off|go[- ]ahead|permission))\b|"
    r"\b(?<!not )(?<!n['’]t )(?<!never )(?<!longer )(?:needs?|requires?|awaits?) your (?:\w+ ){0,2}?"
    r"(?:approval|confirmation|consent|sign[- ]?off|go[- ]ahead|permission)\b|"
    r"\bmy (?:\w+ )?(?:approval|confirmation|consent|sign[- ]?off)\b|\bask me\b|\bI (?:have )?(?:approved?|"
    r"confirm(?:ed)?|sign(?:ed)? off|agreed?)\b|\b(?<!was )(?<!were )(?<!been )(?<!already )(?:signed off|"
    r"approved|confirmed|verified) by (?:(?:the )?(?:reader|user)|you|me)\b(?! (?:in advance|beforehand))|"
    r"\b(?:confirm|check) with me\b|\b(?:do not|don['’]t|never) (?:submit|place|"
    r"send) (?:\w+ ){0,3}automatically\b",
    re.I,
)
_WAIVED_EN = re.compile(
    r"\b(?:not|never|don['’]t|without) (?:wait(?:ing)?|ask(?:ing)?|paus(?:e|ing)) for (?:(?:a|any|"
    rf"the) )?(?:{_REVIEW})\b",
    re.I,
)
# "Take profits at 120 and exit the rest on a close at or below 90" has the close of the one line beside the
# touch of the other. A clause about another price is left out where every word of it is known here, and
# where nothing after it could be meant for both. In any other sentence a limit holds for each price.
_ELSE = r"(?:USD\s*|\$\s*)?#(?:\s*(?:USD|dollars?))?"
_STOPS_HERE = (
    r"(?=\s*(?:$|[,，;.]|(?:and|but)\b|instead\b|to (?:guard|protect|preserve|limit|lock|secure|keep|"
    r"bank)\b))"
)
_ITS_SHARES = (
    r"(?: (?:all|any|the|your|its|an?|one|another|two|three|further|entire|whole|full|remaining|outstanding|"
    r"rest|remainder|balance|unprotected|shares?|stock|positions?|holdings?|stake|half|thirds?|quarters?|of|"
    r"what|you|hold|own|then|held|everything|out|fully|in full|profits?|on|whatever|is|left|remains?|still|"
    r"every|else|\d+(?:\.\d+)? ?(?:%|percent)))*"
)
_ITS_PRICE = (
    r"(?: (?:if|when|once|on|at|after))?(?: (?:an?|the|its|each|any|stock|shares?|price|it|official|daily|"
    r"first|"
    r"intraday|regular|session|two|three|consecutive|successive|straight)){0,4}"
    r"(?: (?:clos(?:e[sd]?|ing)|finish(?:es)?|settles?|touch(?:es)?|trades?|falls?|drops?|breaks?|rises?|"
    r"reach(?:es)?|hits?|at|to|of|back|price|or|below|above|under|over|beneath|lower|higher|less|more|"
    r"than)){1,6}"
    rf" {_ELSE}(?: or (?:less|below|lower|under|higher|above|more|better))?"
    rf"(?:(?<=(?:below|under) \$#) on a closing basis)?"
)
_LOOKED_AT = (
    r"(?:(?:closing|manual|reader|user|price|separate|further|final) )*(?:review|check|rule|alert|reminder)"
)
_ITS_REVIEW = (
    r"(?:(?:an?|the|its|our|your|any|that|this|existing|current|old) ){0,2}"
    rf"(?:{_ELSE} {_LOOKED_AT}|{_LOOKED_AT} (?:at|near|around|of) {_ELSE})"
)
# That there are shares to sell is no condition of selling them, and "each of $140 and $150" ties no other
# price to these.
_NO_TIE = re.compile(
    r"\beach of \$[@#],? and \$[@#]|"
    r"^\s*(?:once|if|when|while|after) (?:you(?:['’]re| are) )?(?:still )?(?:invested|filled|entry|a fill)\b"
    r"|^\s*(?:once|if|when|while) you (?:still )?(?:have|hold|own) (?:any |the |an? )?(?:shares|stock|"
    r"position)\b"
    r"|\b(?:left|remaining|held) after (?:taking (?:some |partial )?profits|the (?:first|earlier|"
    r"last) sale)\b",
    re.I,
)
_OTHER_LINE = re.compile(
    rf"(?:^\s*|[,，]\s*(?:(?:and|but|then) )*|\b(?:and|but)(?: then)? )"
    r"(?:sell|exit|close|liquidate|trim|reduce|get out of|"
    rf"take)(?:ing)?{_ITS_SHARES}{_ITS_PRICE}{_STOPS_HERE}"
    # a line or a review that is only listed beside this one ("a target of $140 and a review at $160")
    r"|(?:(?<=\btarget of \$@)|(?<=\bstop of \$@)|(?<=\btarget at \$@)|(?<=\bstop at \$@)|(?<=\$@ target)|"
    r"(?<=\$@ profit target)|(?<=\$@ stop)|(?<=\$@ closing stop)) and (?:an?|the) "
    rf"(?:{_ELSE} (?:official |daily |hard |protective )*closing stop|{_LOOKED_AT} (?:only )?(?:at|near|"
    r"around) "
    rf"{_ELSE}(?:,? with no automatic (?:sale|exit|trade|order)s? (?:there|at that (?:price|level)))?)"
    r"(?=\s*(?:$|[,，;.]))",
    re.I,
)
# A manual review of another price: one that ends, one that is kept for the other shares, and one that stays.
_ENDED = re.compile(
    rf"\b(?:retire|drop|cancel|withdraw|remove|replace|end|lift|delete|discontinue)(?:ing)? {_ITS_REVIEW}"
    r"(?: after (?:review|(?:checking|reviewing|verifying) (?:the )?(?:earnings|results|report|filing|"
    r"release)))?"
    rf"{_STOPS_HERE}",
    re.I,
)
_KEPT_FOR = re.compile(
    rf"\b(?:keep|retain|leave|maintain|preserve)(?:ing)? {_ITS_REVIEW}(?: in (?:place|force)| unchanged)? "
    r"(?:for|on) (?:(?:the |your )?(?:rest|remainder|balance|remaining shares|other half|"
    r"shares (?:still held|left))|what(?:ever)? (?:is left|remains)|every remaining share|everything else)\b"
    rf"{_STOPS_HERE}",
    re.I,
)
_KEPT = re.compile(
    rf"\b(?:keep|retain|leave|maintain|preserve)(?:ing)? {_ITS_REVIEW}"
    rf"(?: in (?:place|force)| unchanged| as (?:is|it is|before))?{_STOPS_HERE}",
    re.I,
)
# What could still have this sale wait for such a review, and the words that surely do not.
_TIED = re.compile(
    r"\b(?:its?|this|that|which|these|those|they|them|both|each|either|approv\w*|confirm\w*|verif\w*|sign\w*|"
    r"agree\w*|complet\w*|clear\w*|pass(?:es|ed|ing)?|conting\w*|condition\w*|prerequisite|prior|before|"
    r"beforehand|subject|depend\w*|pending|until|unless|only|afterwards?|release|wait\w*|review\w*|check\w*|"
    r"outcome|provided|upon|manual\w*|reader|user|you)\b|(?:,|\band) then\b",
    re.I,
)
# The same for a clause about another price that is left out. In what stays, these may bind it to both.
_BOUND = re.compile(
    rf"{_TIED.pattern}|\b(?:after|following|once|when|if|requir\w*|needs?|must|should|also|too|likewise|same|"
    r"again|always|every|all)\b",
    re.I,
)
_HELD_THEN = re.compile(
    r"\b(?:what you (?:then )?(?:hold|own)(?: then)?|you (?:then |still )?(?:hold|own)(?: then)?|then held|"
    r"held then|still held|what(?:ever)? (?:is (?:still )?(?:held|left)|remains)|(?<=shares )left)\b"
    r"|\bon the (?:first|next) (?:regular )?(?:trading )?(?:day|session)(?: you can act)?"
    r"(?: after the (?:release|report|results|announcement|earnings|decision|ruling))?\b"
    r"|\bif (?:an?|any|the) (?:\w+ )?(?:exit|sale|liquidation) (?:has|had) (?:already )?(?:been )?\w+,"
    r" (?:don['’]t|do not) sell(?: again| twice)?\b",
    re.I,
)
_PLAIN = re.compile(
    r"\b(?:sell|trim|exit|half|all|an?|the|one|two|three|thirds?|quarters?|of|your|remaining|rest|shares?|"
    r"stock|position|holding|stake|now|today|immediately|at|on|by|in|next|first|regular|trading|session|day|"
    r"open|close|"
    r"eastern|et|am|pm|and|but|cancel|buy|orders?|bids?|do not|don['’]t|add|more|percent)\b",
    re.I,
)
# "The position is closed below 95" sells at 95. It is the price that closes, ends or settles there.
_ENDS = (
    r"close|closes|closing|(?<!\bis )(?<!\bare )(?<!\bbe )(?<!\bbeen )(?<!\bwas )closed|"
    r"finish(?:es|ed)?(?: the (?:day|session))?|(?:ends?|ended) the (?:day|session)|settle[sd]?"
)
_REVERSE = re.compile(
    r"(?<!昨)(?<!昨日)(?<!前)(?:收盘|收市|尾盘)[^，,#]{0,9}?(?<!不)(?:低于|跌破|跌回|回落至|回到其下|回到下方|"
    r"未能?站稳|没能?站稳|未守住|失守|其下|下方|以下|[<≤])(?!\s*#)"
    r"|收(?:在|回|于).{0,12}?(?:下方|以下|其下)|(?:收盘|收市)站稳.{0,5}不卖"
    rf"|\b(?:{_ENDS})(?: price)?(?: back)? (?:below|under|beneath|lower than)\b"
    r"|\b(?:fail(?:s|ed|ing)? to|cannot|can['’]t|does(?: not|n['’]t)) (?:hold|stay)(?: above| over)?"
    r"(?: (?:it|there|(?:the|that|this) (?:level|line|price|target)|"
    r"(?:USD\s*|\$\s*)?[@#](?:\s*(?:USD|dollars?))?))? "
    r"(?:at|on|into|by) (?:the )?close\b|\bloses? (?:it|the level) at (?:the )?close\b",
    re.I,
)
_CLOSE = re.compile(
    r"(?<!昨)(?<!昨日)(?<!前)收盘价?\s*(?:确认|有效|跌破|低于|高于|站上|站稳|突破|[<>≤≥])|等收盘|以收盘价?为准"
    rf"|\b(?:{_ENDS})(?: price)?(?: (?:is|back|strictly))?"
    r"(?: (?:at or )?(?:below|above|under|over|beneath|lower than|higher than)\b|\s*[<>≤≥])"
    r"|\b(?:at|by|on|wait for|confirmed (?:at|by)) (?:the )?(?:official |daily |session )?close\b"
    r"|\b(?:closing (?:price|basis|stop|confirmation)|close[- ]based|close[- ]only|end[- ]of[- ]day stop)\b"
    r"|\b(?:daily|official) close confirms?\b",
    re.I,
)
_LEVEL = r"(?:\b(?:below|under|above|over|beneath|touch(?:es)?|hits?|reaches?|breaks?)\s+|[<>≤≥]=?\s*)"
_AT = r"(?:USD\s*|\$\s*)?@(?:\s*(?:USD|dollars?))?"
_JOINT = re.compile(
    r"\b(?:both|all)(?: (?:of )?(?:the |these )?(?:conditions?|events?|outcomes?|triggers?|criteria))? "
    r"(?:must|need to|have to|are|occur|hold|apply|happen|trigger|confirmed)\b"
    r"|\b(?:only (?:if|when|after) both|requires? both|"
    r"(?:occur|hold|apply|happen|met|true) (?:simultaneously|at the same time))\b",
    re.I,
)
# @ is the very price of this step. Look on *both* sides of it, but never join an alternative
# ("breaks the stop OR earnings and margins weaken") to a price that can stand on its own.
_JOIN = re.compile(
    r"(?<!不)(?:跌破|低于|触及|失守|下破|跌至|高于|突破|站上|站稳|收在|收于|[<>≤≥]=?)\s*约?\s*\$?\s*"
    r"@(?:\s*(?:美元|元|美金|以下|下方|时|后|以上|上方))*(?:[（(][^()（）]{1,40}[）)])?[，,、 ]*"
    r"(?:并且|且|同时(?!卖|撤|取消|退出|止损|减仓|清仓|平仓|离场)|还(?:要|需|须)|并(?:需|要|伴随|出现|满足|叠加)|叠加|伴随|加上|再加上|外还)"
    r"|(?:并且|且|同时|叠加|并伴随)[，, ]*(?:[a-z]{1,6}|股价|价格)?\s*(?:当日|当天)?"
    r"(?:收盘价?|收市)?\s*(?:有效)?(?:跌破|低于|触及|失守|下破|跌至|高于|突破|站上|站稳|[<>≤≥]=?)\s*约?\s*\$?\s*@"
    r"|(?:周线收盘|周收盘|放量)(?:有效)?(?:跌破|突破|低于|高于)\s*约?\s*\$?\s*@"
    r"|(?<!不)(?:跌破|低于|失守|触及)(?:该价|该线|止损[位线]?|失效位|这条线|这里)"
    r"[，, ]*(?:并且|且|同时|还需|伴随)"
    rf"|(?:{_LEVEL}{_AT}|\b(?:below|under|breaks?) (?:the )?(?:stop(?:[- ]loss)?|level|line))"
    rf"\s*[,，]?\s*(?:and (?:then )?{CONDITION}|if (?={ELSEWHERE}){CONDITION}|"
    r"(?:but |and )?only (?:if|when|after|once (?:the|it|there|management|earnings|results))|"
    r"provided(?: that)?|subject to|unless|on (?:high|heavy) volume)\b"
    r"|\b(?:and|provided that) (?:(?:the )?(?:it|stock|share price|price) (?:is )?"
    r"(?:(?:closes?|falls?|drops?|trades?) )?|(?:closes?|falls?|drops?|trades?) )"
    rf"{_LEVEL}{_AT}"
    rf"|\b(?:weekly close|weekly closing price|high[- ]volume break)\s+{_LEVEL}{_AT}",
    re.I,
)
_MULTI = re.compile(
    r"连续(?:\d+|[二两三四五六七八九十]+)(?:个)?(?:交易)?(?:日|天).{0,8}"
    r"(?:收盘|收在|收于|站稳|跌破)[^，,]{0,8}@"
    r"|(?:\b(?:two|three|four|five|\d+)|[#@]) (?:consecutive )?(?:daily |weekly )?closes\b"
    rf"|\bclos(?:e[sd]?|ing) {_LEVEL}{_AT} (?:for |on )?(?:two|three|four|five|\d+|[#@]) "
    r"(?:consecutive )?(?:trading )?(?:sessions?|days?|times?)\b",
    re.I,
)
_VOLUME = r"(?:trading )?volume (?:doubles|triples|surges|spikes|expands|picks up)"
_JOIN_EN = re.compile(
    # A limit after the price it is said of, or after a pair of them.
    rf"(?:\bat {_AT}|{_LEVEL}{_AT})(?: (?:and|or)(?: again)?(?: (?:at|below|above))? (?:USD\s*|\$\s*)?#)?"
    r"(?: or (?:higher|lower|better|above|below))?\s*(?:[,，—]\s*)?"
    r"(?:(?:but |and )?only (?:if|when|after|with|once(?= \w))\b"
    r"(?! (?:the )?(?:stock|shares|price|it) (?:trades?|touch(?:es)?|reach(?:es)?|gets?|hits?)\b)|"
    rf"subject to\b|provided(?: that)?\b|if (?={ELSEWHERE}){CONDITION}|and (?:then )?(?:{CONDITION}|"
    rf"{_VOLUME}\b)|once both\b)"
    r"|@[,，]? (?:then )?(?:sell|exit|trim|reduce|cut|take)\b[^@#,，]{0,60}? (?:"
    rf"if (?={ELSEWHERE}){CONDITION}|only (?:if|when|after|with|once|upon)\b"
    r"(?! (?:the )?(?:stock|shares|price|it) (?:trades?|touch(?:es)?|reach(?:es)?|gets?|hits?|is)\b))"
    # A condition on something else that opens the sentence.
    rf"|(?:^|，)\s*(?:only )?(?:if|once|when|unless) (?={ELSEWHERE}){CONDITION}[^@#,，]{{0,60}}[,，] *"
    r"(?:then )?(?:sell|exit|trim|reduce|cut|liquidate|take|close)\b[^@#]*@"
    # A price that has to hold for days.
    rf"|\b(?:stays?|holds?|remains?|trades?|sits?|closes?|settles?)(?: at or)? {_LEVEL}{_AT} (?:for |on )"
    r"(?:at least )?(?:two|three|four|five|\d+|#) (?:(?:consecutive|straight|full|more) )?(?:trading )?"
    r"(?:sessions?|days?|weeks?)\b"
    r"|\b(?:stays?|holds|remains?|trades?|sits?)\b[^@#,，]{0,30}(?:@[^@#,，]{0,12})?\bfor (?:at least )?"
    r"(?:two|three|four|five|\d+|#) (?:full |more |trading )?(?:minutes?|hours?|sessions?|days?|weeks?)\b"
    r"|\b(?:two|three|four|five|\d+|#|second|third|fourth) (?:consecutive|successive|straight|back-to-back) "
    r"(?:daily |weekly |official )?closes?\b|\bback-to-back (?:trading )?(?:days|sessions|closes)\b",
    re.I,
)
# What the next sentence says of the sale just named, where that has one price.
_OF_THAT = re.compile(
    r"^\s*(?:(?:this|it) (?:requires?|needs?|must|should|is subject|may only)\b"
    r"|(?:[^,，]{0,60} )?(?:this|that) (?:sale|exit|trim|order|step|level|price|target|line)\b)",
    re.I,
)
# A multi-day confirmation can qualify an upgrade or keeping the remainder, at the same
# price where the writer also advises taking profits. It is not a prerequisite for that sale.
_OTHER_ACTION = re.compile(
    r"^[^卖减退兑止]{0,14}?(?:考虑建仓|重新评估买|重新评估.{0,6}观望|转向买入|撤销观望|保留剩余|继续持有)"
)


# A limit can fill below the lower bound of a mandatory buying window. An indicative
# range for a ladder of ordinary limits, by itself, is not such a restriction.
_BUY_WINDOW = re.compile(
    r"(?:回落至?|回到|跌至|进入|仅在|只在|须在|处于|等到?)\s*\$?#\s*(?:美元|元)?\s*(?:至|到|[-–—~～])\s*\$?@"
    r"[^。；]{0,16}(?:确认|时买|才买|再买|才建仓|再建仓|才加仓|再加仓)"
    r"|\b(?:(?:buy|enter|add|purchase) only|only (?:buy|enter|add|purchase)|only|must (?:buy|enter)) "
    r"(?:(?:if|when|while) (?:the )?(?:stock|price|it) (?:trades?|is|falls?|returns?) )?"
    r"(?:(?:in|within|inside) (?:the )?(?:range )?(?:of )?|between |from )"
    r"(?:USD\s*|\$\s*)?#(?:\s*(?:USD|dollars?))?\s*(?:[-–—]|to|and|through)\s*(?:USD\s*|\$\s*)?@",
    re.I,
)


_SPELT = re.compile(
    r"\b(?:(?P<us>U\.S\.)(?=\s+[a-z\d])|(?P<half>[AaPp])\.[Mm]\.(?=[,;)]|\s+(?:E[SD]?T\b|Eastern|New York|"
    r"[a-z(])))"
)


def _in_english(*texts: str | None) -> bool:
    return not any(CJK.search(text or "") for text in texts)


def _finds(english: bool, text: str, known: re.Pattern, more: re.Pattern) -> bool:
    """Whether a text has one of the words ``known``, or ``more`` of them where it is in English."""
    return bool(known.search(text) or (english and more.search(text)))


def _by_hand(text: str, english: bool) -> bool:
    """Whether a sale is left to a person, waivers aside."""
    if english:
        waived = _WAIVED_EN.search(text)
        rest = f"{text[: waived.start()]} {text[waived.end() :]}" if waived else text
        if waived and not _DENIED.search(rest):
            text = rest
        # "Do not sell without approval" waives nothing.
        if _finds(True, _WAIVED.sub(" ", _FORBIDS.sub(" only with ", text)), _MANUAL, _MANUAL_EN):
            return True
    return _finds(english, _WAIVED.sub(" ", text), _MANUAL, _MANUAL_EN)


def _own_terms(text: str) -> str:
    """A text in English about one sale, its prices marked, without the manual reviews of other prices that
    have no say in it."""
    rest = _HELD_THEN.sub(" ", text)
    without = _KEPT_FOR.sub(" ", _ENDED.sub(" ", rest))
    if without != rest and not _TIED.search(without):
        return without
    alone = _KEPT.sub(" ", without)
    return text if re.search(r"[a-z]", _PLAIN.sub(" ", alone), re.I) else alone


def _terms(
    text: str, price: float, *, own: bool = False, live_stop: bool = False, english: bool | None = None
) -> Iterator[str]:
    def mark(match: re.Match) -> str:
        return "@" if cents(float(match[0].replace(",", ""))) == price else "#"

    english = _in_english(text) if english is None else english
    text = _CITATION.sub("", text)
    if english:  # full stops that end no sentence
        text = _SPELT.sub(lambda found: "US" if found["us"] else f"{found['half']}m", text)
        text = re.sub(r"\bif and only if\b", "only if", text, flags=re.I)
    last = ""  # sentence, where it named this price alone
    for sentence in _SENTENCE.split(text):
        # A summary often lists a close stop and a target in the same sentence. Keep
        # "touch X, then close below it" together but separate "close below Y, sell at X".
        sentence = _ENTRY_WEIGHT.sub(r"\1仓位", sentence)
        marked = _NUMBER.sub(mark, _NO_ADDITION.sub("", sentence))
        if english and last and "#" not in marked and _OF_THAT.search(marked):
            yield f"{last}，{marked}"
        last = marked if "@" in marked and "#" not in marked else ""
        if not own and not _finds(english, marked, _ACTION, _ACTION_EN):
            continue
        if english and "#" in marked and "@" in marked:
            alone = _OTHER_LINE.sub(" ", marked)
            marked = _own_terms(marked if _BOUND.search(_NO_TIE.sub(" ", alone)) else alone)
        joined = _finds(english, marked, _JOIN, _JOIN_EN)
        if live_stop and "#" not in marked and "@" not in marked and joined:
            yield marked
            continue
        if "#" not in marked or (own and "@" not in marked):
            if own or "@" in marked:
                yield marked
            continue
        # A second condition can itself have a numerical threshold (e.g. volume).
        # Keep the conjunction in that case, without attaching an unrelated price line.
        if "@" in marked and joined:
            yield marked
            continue
        # A standalone "不再新增仓位" must not hide the following "只卖最后一批".
        parts = [part for part in re.split("[，,]", marked) if part.strip()]
        for i, part in enumerate(parts):
            if "@" in part:
                before = parts[i - 1] if i and "#" not in parts[i - 1] else ""
                after = parts[i + 1] if i + 1 < len(parts) and "#" not in parts[i + 1] else ""
                yield "，".join((before, part, after))


# One correction cycle only. A writer cannot fix an unsupported price line simply by deleting
# the limitation from its prose on the next pass. A fresh analysis starts from scratch.
Restrictions = dict[tuple[str, float, tuple[str, ...]], set[str]]


def invalidation_conflict(action: dict, restrictions: Restrictions) -> bool:
    """A positive invalidation price can recreate a live stop even after its exit is removed."""
    value = action.get("invalidation_price")
    if value is None:
        return False
    price = cents(finite(value) or 0)
    limits = restrictions.get(("stop", price, ()), set())
    return price <= 0 or bool(limits & {"scope", "manual", "partial", "condition"})


def exit_problems(
    judgment: dict, raw: dict, plan: dict, *, restrictions: Restrictions | None = None
) -> list[str]:
    """Check the lines that survived normalisation, including a stop supplied by invalidation_price."""
    if restrictions is None:
        restrictions = {}
    action = judgment.get("action") or {}
    texts = {
        "if_wrong.exit_condition": (judgment.get("if_wrong") or {}).get("exit_condition"),
        "action.holders": action.get("holders"),
        "summary": judgment.get("summary"),
        "plan.summary": raw.get("summary"),
    }
    english = _in_english(*texts.values())
    later = plan.get("later") or {}
    issues = []
    # Compare the writer's own stance: a guardrail can separately withhold buys.
    if BULLISHNESS.get(judgment.get("stance"), 1) <= 0 and any(
        not entry.get("after") for entry in raw.get("entries") or []
    ):
        issues.append(wording.say("当前立场不会保留立即生效的买单。请移除并统一正文，或写明等待的事件结果。"))
    # An event sale ignores price, and a zero percentage would become a full sale. Invalid
    # stops can disappear and leave an unconditional fallback from invalidation_price.
    exits = raw.get("exits") or []
    checks = [r for r in exits if r["kind"] in ("review_up", "review_down")]
    levels = [cents(finite(r.get("price")) or 0) for r in checks]
    if len(set(levels)) != len(levels) or len(checks) != len(plan.get("price_checks", [])):
        issues.append(
            wording.say("复核价位重复、超出六档或条件无效。每个价位只写一条，并保留有效的事件条件。")
        )
    if levels and cents(finite(action.get("invalidation_price")) or 0) in levels:
        issues.append(wording.say("只供核对的价位不能同时写进 invalidation_price。"))
    for i, step in enumerate(exits):
        kind = step["kind"]
        price = cents(finite(step.get("price")) or 0)
        if kind in ("review_up", "review_down"):
            pct = finite(step.get("sell_pct"))
            if pct:
                why = step.get("why") or ""
                terms = [(s, _in_english(why)) for s in _terms(why, price, own=True)]
                terms.extend(
                    (s, english)
                    for text in texts.values()
                    if text
                    for s in _terms(text, price, english=english)
                )
                if (
                    kind != "review_up"
                    or step.get("basis") != "touch"
                    or not review_terms_match(why, int(pct))
                    or any(_AVAILABLE.search(s) or _REVERSE.search(s) or _CLOSE.search(s) for s, _ in terms)
                    or (not step.get("after") and any(_finds(en, s, _JOIN, _JOIN_EN) for s, en in terms))
                    or (pct == 100 and any(not review_terms_match(s, 100) for s, _ in terms))
                ):
                    issues.append(
                        wording.say(
                            "{line} 只有 review_up 盘中触及并按届时全部持仓减持才可填分仓比例。"
                            "其他分母、收盘或另有条件时填 0，保留核对要求。",
                            line=f"exits[{i}]",
                        )
                    )
            continue
        if price in levels:
            issues.append(wording.say("{line} 复核价位不能同时写成自动执行的价格线。", line=f"exits[{i}]"))
        if kind == "sell" and (step.get("price") is not None or not step.get("after")):
            issues.append(wording.say("{line} 事件卖出需指定 after，不能用价格限制。", line=f"exits[{i}]"))
        if kind in ("stop", "target") and price <= 0:
            issues.append(wording.say("{line} 缺少有效的正数价位。", line=f"exits[{i}] {kind}"))
        if not 0 < (finite(step.get("sell_pct", 100)) or 0) <= 100:
            issues.append(wording.say("{line} 卖出比例必须大于零且不能超过 100%。", line=f"exits[{i}]"))
    actions = {
        f"{event['id']}.{outcome['key']}": outcome["then"]
        for event in plan.get("checkpoints", [])
        for outcome in event["outcomes"]
    }
    for entry in (*plan.get("entries", []), *later.get("entries", [])):
        price = entry["price"]
        if price is None:
            continue
        limits = restrictions.setdefault(("buy", price, ()), set())
        sources = [
            entry["why"],
            action.get("non_holders") or "",
            action.get("holders") or "",
            raw.get("summary") or "",
            *(actions.get(ref, "") for ref in entry.get("after", [])),
        ]
        if any(_BUY_WINDOW.search(s) for text in sources for s in _terms(text, price, own=True)):
            limits.add("window")
        if "window" in limits:
            issues.append(
                wording.say(
                    "{step} 限价买入在低于区间下限时仍可成交。保留原区间由系统核价，删除该买入步骤。",
                    step=entry["id"],
                )
            )
    sales = later.get("sells", [])
    for first, second in combinations(sales, 2):
        if first["sell_pct"] != 100 or second["sell_pct"] != 100:
            continue
        first_triggers = set(first["after"]).intersection(second.get("until", []))
        second_triggers = set(second["after"]).intersection(first.get("until", []))
        if any(a.split(".")[0] != b.split(".")[0] for a in first_triggers for b in second_triggers):
            issues.append(
                wording.say(
                    "{first}、{second} 两个全退条件可以同时成立，互相撤销会漏卖。"
                    "若任一即可全退，请合并为一条 sell，after 列出两个结果，去掉相互撤销。",
                    first=first["id"],
                    second=second["id"],
                )
            )
    for sale in sales:
        # Each outcome alone can trigger the sale. A rewrite cannot erase a limitation
        # just by changing the reason or splitting a list of alternative outcomes.
        blocked = False
        for ref in sale["after"]:
            limits = restrictions.setdefault(("sell", 0, (ref,)), set())
            for text in (sale["why"], actions.get(ref, "")):
                en = _in_english(text)
                own_terms = _own_terms(_NUMBER.sub("#", _CITATION.sub("", text))) if en else text
                if _finds(en, _ALL.sub("", text), _SCOPE, _SCOPE_EN) or _by_hand(own_terms, en):
                    limits.add("manual")
                if sale["sell_pct"] < 100 and _AVAILABLE.search(text):
                    limits.add("available")
            if limits:
                blocked = True
        if blocked:
            issues.append(
                wording.say(
                    "{step} 事件卖出无法区分子仓、按可卖量限定比例或代替人工确认，"
                    "请保留分仓限制，让系统先核对，再由读者批准，不设直接卖出步骤。",
                    step=sale["id"],
                )
            )
    stops = [s for s in (plan.get("stop"), *later.get("stops", [])) if s]
    targets = [*plan.get("targets", []), *later.get("targets", [])]
    invalidation = action.get("invalidation_price")
    if invalidation is not None and cents(finite(invalidation) or 0) <= 0:
        issues.append(wording.say("invalidation_price 必须为有效正数，不设失效价时填 null。"))
    for kind, rows in (("stop", stops), ("target", targets)):
        sources = texts | {"action.non_holders": action.get("non_holders")} if kind == "stop" else texts
        for row in rows:
            price = row["price"]
            after = tuple(sorted(row.get("after") or ()))
            limits = restrictions.setdefault((kind, price, after), set())
            if after:
                limits.update(restrictions.get((kind, price, ()), ()))
            scope_source = None
            en = _in_english(row["why"])
            terms = [("plan.exits.why", s, en) for s in _terms(row["why"], price, own=True)]
            en = _in_english(*sources.values())
            terms.extend(
                (name, s, en)
                for name, text in sources.items()
                if text
                for s in _terms(text, price, live_stop=row is plan.get("stop"), english=en)
            )
            for field, sentence, en in terms:
                if _finds(en, _ALL.sub("", sentence), _SCOPE, _SCOPE_EN):
                    limits.add("scope")
                    scope_source = scope_source or field
                if kind == "target" and row["sell_pct"] < 100 and _AVAILABLE.search(sentence):
                    limits.add("available")
                if _by_hand(sentence, en):
                    limits.add("manual")
                if kind == "target" and _REVERSE.search(sentence):
                    limits.add("reverse")
                if _CLOSE.search(sentence):
                    limits.add("close")
                if len(after) > 1 and (
                    (sentence.count("且") >= 2 and "才" in sentence) or _JOINT.search(sentence)
                ):
                    limits.add("joint")
                if _finds(en, sentence, _JOIN, _JOIN_EN) or any(
                    not _OTHER_ACTION.match(sentence[m.end() :]) for m in _MULTI.finditer(sentence)
                ):
                    limits.add("condition")

            line = f"{row['id']} {kind} {price:g}"
            if "joint" in limits:
                issues.append(
                    wording.say(
                        "{line} after 列表任一结果即可启用，同时成立的条件须合成一个判据。", line=line
                    )
                )
            if "reverse" in limits:
                issues.append(
                    wording.say(
                        "{line} 止盈按达到或高于目标价触发，不能表达冲高后收盘回落。"
                        "改用完整事件或只核对的复核线。",
                        line=line,
                    )
                )
            elif "close" in limits and row["basis"] != "close":
                issues.append(wording.say("{line} 要求收盘确认，不能按盘中触及执行。", line=line))
            if "manual" in limits:
                issues.append(
                    wording.say("{line} 应先由系统核对再请读者批准，不能写成可执行的价格线。", line=line)
                )
            if "scope" in limits:
                issues.append(
                    wording.say(
                        "{line} 不能区分短线仓与底仓。请移除这条价格线，保留 {field} 里的分仓限制，"
                        "改成 review_up 或 review_down 让系统到价核对后请读者批准。",
                        line=line,
                        field=scope_source,
                    )
                    if scope_source
                    else wording.say(
                        "{line} 不能区分短线仓与底仓。请移除这条价格线，保留前一稿里的分仓限制，"
                        "改成 review_up 或 review_down 让系统到价核对后请读者批准。",
                        line=line,
                    )
                )
            if "available" in limits:
                issues.append(
                    wording.say(
                        "{line} 手动拟单按持仓计算比例，不能只按可卖量计算。保留原限制并用复核线核量。",
                        line=line,
                    )
                )
            if kind == "stop":
                proposed = [
                    item
                    for item in exits
                    if item["kind"] == kind
                    and cents(finite(item.get("price")) or 0) == price
                    and (not after or item.get("after"))
                ]
                if any(0 < (finite(item.get("sell_pct", 100)) or 0) < 100 for item in proposed):
                    limits.add("partial")
                if "partial" in limits:
                    issues.append(
                        wording.say("{line} 止损不能只卖部分持仓，请改为 review_down 到价核对。", line=line)
                    )
                if proposed and all(item.get("after") for item in proposed):
                    limits.add("condition")
            if "condition" in limits and not row.get("after"):
                issues.append(
                    wording.say(
                        "{line} 还需满足附加条件，单独到价不能执行。请用完整事件及 after 或只核对的复核线，"
                        "勿用 invalidation_price 自动补出无条件止损。",
                        line=line,
                    )
                )
    # Even a replacement stop at another price must not hide a rejected fallback in the judgment.
    if (
        invalidation_conflict(action, restrictions)
        and (price := cents(finite(invalidation) or 0)) > 0
        and (plan.get("stop") or {}).get("price") != price
    ):
        issues.append(
            wording.say(
                "action.invalidation_price 仍保留了不能独立止损的价位 {price}，请填 null。",
                price=f"{price:g}",
            )
        )
    return issues
