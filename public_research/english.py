"""Deterministic privacy checks before the English publication review.

Keep complete sentences or use a closed set of impersonal alternatives.
Never make a trade instruction out of the tail of a personal sentence.
"""

from __future__ import annotations

import re
import unicodedata

from .privacy import (
    AMOUNT,
    CARRIED,
    CITED,
    CREDIT,
    EXPOSURE,
    INLINE_RISK,
    MASK,
    PERSONAL_REF,
    PRIVATE,
    REFERENCE,
    SECRET,
    checked,
    exposed,
    personal_amount,
    plain,
)

# Attach source marks and closing quotation marks to their claim. Whitespace
# belongs to the preceding sentence so the original can be reconstructed.
_END = re.compile(rf"""(?<![.!?;])[.!?;]++["'”’)]*+(?:[ \t]*(?ai:{CITED}))*+[.!?;]*+(?=\s|$)\s*+|[\r\n]++""")
_ABBREVIATION = re.compile(
    r"\b(?:(?:[a-z]\.){2,}|(?:inc|corp|ltd|co|mr|mrs|ms|dr|vs|no|approx|q[1-4]|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.)$",
    re.I,
)
_QUOTED = re.compile(r"""“[^”]*”|"[^"]*"|‘[^’]*’|(?<!\w)'[^'\n]*'(?!\w)|\[[^\]\n]{1,128}\]""")


def _split(text: str, *, clauses: bool) -> list[str]:
    result = []
    quotes = iter(_QUOTED.finditer(text))
    quote = next(quotes, None)
    start = 0
    for cut in _END.finditer(text):
        if not clauses and cut[0][0] in ";\r\n":
            continue
        while quote and quote.end() <= cut.start():
            quote = next(quotes, None)
        if quote and quote.start() < cut.start() and cut.end() < quote.end():
            continue
        if cut[0].strip() == "." and _ABBREVIATION.search(text[max(0, cut.start() - 16) : cut.start() + 1]):
            continue
        result.append(text[start : cut.end()])
        start = cut.end()
    if start < len(text):
        result.append(text[start:])
    return result


def sentences(text: str) -> list[str]:
    """Split on sentence punctuation, never in a decimal, quote or source mark."""
    return _split(text, clauses=True)


# Only unconditional sentences with these exact meanings. No capture group,
# digit, citation or trailing condition is ever inserted into a replacement.
_HOLD = "Holders can stay invested."
_REWRITE = {
    "hold the existing shares": _HOLD,
    "keep the existing shares": _HOLD,
    "hold the current position": _HOLD,
    "hold the existing shares without adding": "Holders can stay invested without adding.",
    "hold the existing shares through pullbacks": "Holders can stay invested through pullbacks.",
    "trim the existing position": "Holders can reduce their exposure.",
    "reduce the existing position": "Holders can reduce their exposure.",
    "sell the remaining shares at the close": "Holders can sell what remains at the close.",
}

# Account settings, private instructions, personal constraints and decisions.
_READER = re.compile(
    r"\b(?:i|me|mine|we|ours|myself|yourself|reader|client['’]s|user['’]s|brokerage|broker|acct|"
    r"ira|401\(k\)|wallet|portfolio|watchlist|personal|private (?:note|instruction)|full name|client id|"
    r"(?:user|client|customer) (?:has|had|is|owns?|holds?|wants?|prefers?|notes?|requests?|asked|said)|"
    r"(?:stated|recorded|saved|reader|user|client|previous) (?:preferences?|constraints?|instructions?)|"
    r"(?:prefers?|wants?|unwilling|reluctant) (?:to |not to )?(?:avoid|trade|use|buy|sell|hold|add|exit)|"
    r"(?:as|previously) (?:discussed|requested|instructed|agreed)|last (?:discussion|conversation)|"
    r"risk (?:tolerance|appetite|preference|limit|profile)|loss (?:budget|limit)|"
    r"(?:configured|chosen|preferred|custom|remaining|agreed) (?:risk|limit|cap|budget|allocation|size)|"
    r"(?:trading|options?|order|trade) (?:approval|permissions?|authority|access|level)|"
    r"(?:pre[ -]?)?authori[sz](?:ed|ation)|pre[ -]?approved|signed (?:off|plan|mandate|order)|"
    r"standing (?:instructions?|permission|approval|preferences?)|confirmed (?:trade|plan|order)|"
    r"(?:approved|permission|consent) (?:for|to) (?:options?|trade|buy|sell|execute)|"
    r"the (?:usual |general |overall )?preference (?:is|was|remains) (?:not )?(?:to|for|against)|"
    r"(?:already|still|not(?: yet)?|now) on board|"
    r"(?:tax(?:es)?|rent|tuition|mortgage) (?:is|are|falls?|comes?) due|"
    # A note on what somebody wants, without a word of who that is.
    r"^(?:wants?|prefers?|insists?|refuses?|won['’]t|would rather|does(?:n['’]t| not) want|likes?|dislikes?|"
    r"hates?|is (?:not )?(?:willing|unwilling|happy|comfortable|open|reluctant) to|said (?:he|she|they)))\b",
    re.I,
)
_ASSET = (
    r"(?:shares?(?! price)|stock(?! price| market| quote)|positions?|holdings?|stake|exposure|"
    r"allocation|lots?|tranches?|puts?|calls?|options?|hedges?|contracts?|protection|orders?|"
    r"stops?|limits?|longs?|shorts?)"
)
_OWNERSHIP = re.compile(
    rf"\b(?:(?:existing|remaining|current|original|prior|previous|actual|old|residual|unfilled|"
    rf"outstanding|already|still|previously|currently|no|zero|neither|without|held|owned|available|reserved)"
    rf"(?: [\w$.-]+){{0,3}} {_ASSET}|"
    rf"(?:hold|keep|retain|trim|sell|exit|reduce|liquidate|close|protect|cover|roll|cancel|leave|"
    rf"exercise|replace|modify|renew|"
    rf"maintain|increase|add to|cut) (?:all |both )?(?:the|these|those|this|that|its) "
    rf"(?:[\w$.-]+ ){{0,3}}{_ASSET}|"
    rf"(?:the|this|that|those|these) (?:remaining |owned |held )?(?:positions?|holdings?|lots?)|"
    rf"{_ASSET} (?:already|still|owned|held|on hand|in place|left|remaining|in force|in the book)|"
    r"(?:currently|already|still|now|remains?|continue to be) "
    r"(?:flat|long|short|invested|overweight|underweight|uninvested|holding|in cash|on the sidelines|"
    r"in (?:profit|the name|the trade|the red|the green))|"
    r"(?:keep|hold|sell|stay with|trim|exit|cut) (?:the rest|what['’]s left|it in half)|"
    r"nothing (?:left )?to (?:sell|protect|cover|hedge)|"
    r"(?:holding|owning|long|short|bought|sold|retaining) (?:\d+|one|two|three|half|a full)|"
    r"(?:position|holding|stake|weight|allocation|exposure) "
    r"(?:is|was|has|remains|stands|makes up|represents)|"
    r"\d+(?:\.\d+)? *(?:%|percent) of (?:total |net )?(?:equity|nav|capital|funds|assets)|"
    r"(?:above|over|near|past|exceeds?) (?:the )?(?:single[ -]name|position|allocation|risk) (?:limit|cap)|"
    r"(?:position|holding|shares|allocation|exposure|weight|basis|cost|entry|order|fill|qty|size)"
    r" *[:=] *(?:none|zero|flat|[$+\d-][\d,.]*)|"
    r"(?:not|nothing|never|yet to|no longer) (?:held|holding|invested|owned|own|entered|bought|filled)|"
    r"(?:no|zero) (?:exposure|position|shares?)|(?:fully|partially) (?:invested|hedged)|"
    r"(?:\d+|one|two|three|four|five|ten|hundred|half)[ -]?(?:shares?|contracts?|lots?)|"
    r"(?:position|holding|share|trade|entry|purchase|fill|paid|acquisition) (?:cost|basis|weight|size)|"
    r"(?:avg\.?|average|blended|weighted average|original|actual) (?:entry|cost|fill|basis)|"
    r"(?:cost per share|per[ -]share cost|(?:avg\.?|average|original|paid) price) (?:is |was )?\$?\d+|"
    r"(?:basis|fill|bought|sold|paid|weight|allocation|exposure|position)"
    r"(?: price)? (?:is |was |of |at |about |around |near |[:=] *){0,3}[$+\d-][\d,.]*|"
    r"entry(?: price)? (?:is|was|averaged) [$+\d-][\d,.]*|"
    r"(?:reali[sz]ed|paper|book|floating) (?:profit|gain|loss|p[&/]?l)|p[&/]?l|"
    r"underwater|since (?:entry|purchase|buying)|premium paid|on margin|margin (?:used|requirement)|"
    rf"with (?:a |the |that |this )?(?:[\w-]+ )?{_ASSET} (?:on|there|working|alive|intact)(?=[,.;:]|$)|"
    r"available (?:funds|cash|margin)|free cash balance|spare cash|"
    r"cash (?:left|remaining|on hand|is negative)|"
    r"(?:enough|insufficient) (?:cash|collateral|margin)|(?:margin|leverage) (?:is )?(?:already )?in use)\b",
    re.I,
)
_EXECUTION = re.compile(
    r"\b(?:(?:buy|sell|stop|limit|gtc|market|trade) orders? (?:is|was|remains?|still|at|for)|"
    r"(?:order|stop|limit|bid|trade|ticket|tranche|entry|hedge|contract|protection|put|call|rung|GTC)s? "
    r"(?:(?:is|are|was|were|has|have|been|still|already|partly|partially|now|remains?|not) ){0,5}"
    r"(?:pending|working|active|live|open|in place|in force|on file|valid|resting|placed|sent|submitted|"
    r"approved|cancelled|canceled|executed|filled|unfilled|triggered|confirmed|signed|armed|set)|"
    r"(?:submitted|placed|cancell?ed|confirmed|approved|signed|executed|live|working|open|pending|"
    r"resting|active|standing|outstanding|prior|previous|unfilled|filled) (?:\w+ ){0,3}(?:orders?|tickets?)|"
    r"(?:order|ticket|trade|execution|fill) (?:id|number|receipt|history|status|price|confirmation)|"
    r"(?:already|just|recently|previously|last week|yesterday) "
    r"(?:added|entered|exited|trimmed|covered|reduced|liquidated|sold|bought|bought back)|"
    r"(?:buy|sale|purchase|sell|trade|order).{0,50}went through|nothing is owned|"
    r"(?:left|available) to (?:deploy|invest)|(?:filled|basis|long|short)\s*[$\d]|"
    r"(?:the|this|that|any) (?:short|written|sold) (?:calls?|puts?|legs?|options?)|short legs?|"
    r"assignment (?:risk (?:on|is|has|rises|looks)|is|would|could|may)|"
    r"roll(?! call\b)(?:s|ed|ing)? (?:[\w$.-]+ ){0,4}(?:[$\d.]+-)?(?:strikes?|puts?|calls?|options?|"
    r"contracts?|protection|hedges?|expir\w+)|"
    r"called away|stopped out|filled at|the fills?|partial fills?|paid for the hedge|"
    r"do not duplicate|do not resubmit|GTC remains?|(?:rungs?|tranches?) are in|"
    r"(?:order|ticket|trade) *# *[\w-]+)\b|"
    r"^(?:bought|sold|trimmed|filled|assigned|exercised|rolled|entered|exited|holding|"
    r"(?:long|short) (?-i:[A-Z]{1,6})|added to|closed out|took profits|no longer holding|"
    r"still holding|sold out|continued? (?:to hold|holding)|stay(?:ing)? (?:invested|flat|long|short))\b|"
    r"^(?:the )?(?:order|fill|entry|position|account|cost|basis|hedge|put|call|holding)s?[.?!:]?$",
    re.I,
)

# Steps that exist only for someone who already holds the shares and the option, has an order out or has
# neither, whatever they are called.
_CONTRACT = r"(?:puts?|calls?|options?|hedges?|protection|collars?|spreads?)"
_STOCK = r"(?:shares?|stock|positions?|underlying)"
_WITH = r"(?:and|(?:together |along )?with|alongside)"
_HOLDER = re.compile(
    rf"\b(?:(?:sell|exit|clos|unwind|liquidat|dispos)\w* (?:of )?(?:(?:both|all|the|its) )*"
    rf"(?:{_STOCK} {_WITH} (?:(?:the|its|any) )?(?:[\w$.-]+ )?{_CONTRACT}|"
    rf"(?:[\w$.-]+ )?{_CONTRACT} {_WITH} (?:the )?{_STOCK})|"
    r"(?:both|the two|two) legs|(?:sell|sold|buy|bought)(?:ing)?[ -]to[ -]close|sellable|"
    r"the (?:(?:long|short|medium)[ -]term (?:core )?|core )(?:positions?|holdings?|shares|stake|lots?|"
    r"sleeve|portion|tranche)|flat (?:positions?|books?)|"
    r"(?:plan|best|better|choice|advice|idea|call|wise|prudent|prefer\w*|recommend\w*) "
    r"(?:(?:is|remains|now) )*to (?:stay|remain|keep|be|sit) flat|"
    rf"(?:handl|manag|deal|dispos|clos|settl)\w* (?:[\w$.:,-]+ ){{0,8}}?expir\w* "
    rf"(?:[\w$.:,-]+ ){{0,5}}?{_CONTRACT}|"
    rf"(?:rel(?:y|ies|ying)|lean(?:s|ing)?|count(?:s|ing)?|depend(?:s|ing)?) (?:up)?on (?:[\w$.-]+ ){{0,3}}?"
    rf"{_CONTRACT}|"
    r"(?:buy|buying|bought) (?:[\w$%.-]+ ){0,3}?back (?:at|near|around|below|under|if|when|once|only|from)|"
    r"(?:after|once|when|until|if) (?:(?:the|those|these|any) )?(?:shares|stock) "
    r"(?:is|are|gets?|ha(?:ve|s) been) (?:delivered|assigned|called|put|tendered|exercised)|"
    r"(?:buy|sell)(?:ing)? orders? .{0,60}\b(?:valid|active|live|working|good)|"
    rf"(?:{_CONTRACT}|bearish|bullish) (?:renewals?|rollovers?|rolls?|extensions?)|"
    r"(?:manual|standing|pre-?set|resting|automat(?:ic|ed)(?= (?:stop|sell|exit|sale|profit|buy)))"
    r" (?:[\w-]+ ){0,3}(?:arrangements?|orders?|stops?|exits?|instructions?))\b|"
    r"(?:^|[,;:–—] |\b(?:so|and|then|should|must|just|simply|or) )(?:stay|remain|keep|sit|hold|be)(?:ing)? "
    r"(?:completely |fully |entirely )?flat\b(?! (?:to|at|versus|vs|year|quarter|against|from|in|on)\b)|"
    r"\b(?:fits?|suits?|match(?:es)?|contradicts?|(?:conflicts?|in line|consistent) with) [^.,;]{0,60}?"
    r"\b(?:intentions?|wish(?:es)?|preferences?|mindset|idea of|goal of|aim of)\b|"
    r"^(?!.*\b(?:funds?|compan(?:y|ies)|corporate|balance sheet|market|traders|investors|industry|sector)\b)"
    r".*\bde-?leverag",
    re.I,
)

# What a sentence says before its first word.
_LEAD = re.compile(rf"^(?:{CITED}|[\s\"'“”‘’«»()\[\]*_#>•·…,.;:–—-])+", re.I | re.A)
_COUNT = (
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
    r"seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|"
    r"million|dozen|couple|few|half|third|quarter|fifth|sixth|eighth|tenth)s?"
)
# Someone and something held, in either order. An address has no grammar to tell more.
_OWN_TRADE = re.compile(
    r"(?=.*\b(?:i|we|you|yours?|my|ours?|mine|(?:reader|client|user|account|portfolio|wallet|brokerage)s?)\b)"
    r".*\b(?:(?:hold|holding|own|owner|share|contract|put|call|position|stake|lot|order|trade|buy|sell|purchase|"
    r"sale|fill|entry|exit|average|balance|statement|allocation|watchlist|profit|gain|loss)(?:s|es)?|entries|held|"
    r"owned|bought|sold|paid|filled|basis|cost|cash|margin|pnl|p l|pl)\b"
    r"|\b(?:pnl|(?:open|closed|current|long|short|stock|share|option|actual) (?:positions?|holdings?)|"
    r"(?:positions?|holdings?|balances?|fills?|lots?) (?:[a-z]{1,5} )?\d|"
    r"(?:my|your|our|reader|client|user)s? (?:[a-z]+ ){0,2}(?:portfolio|account|wallet|option|transaction|"
    r"execution|history|activity|confirmation)s?\b)",
    re.I,
)

# A separate amount, explanation of a fill or follow-on instruction may lose
# its only subject or condition when an adjacent sentence is suppressed.
_DEPENDENT = re.compile(
    rf"^(?:[\d$€£¥+%~≈<>=×-]|(?:a |an )?{_COUNT}\b|(?:usd|us|about|roughly|around|approximately|some|nearly|"
    r"almost|at|for|only|total|paid|average|avg|each|"
    r"cost|basis|strike|expires?|worth|value|up|down|left|remaining|now|still|already|"
    r"placed|filled|executed|assigned|exercised|submitted|confirmed|cancelled|proceeds|cash|"
    r"it|its|they|them|their|that|this|these|those|both|none|neither|the rest|the other|the balance|"
    r"the same|and|but|so|then|therefore|thus|hence|otherwise|instead|also|next|finally|first|second|"
    r"if|unless|in that case|in this case|provided|except|until|before|after|once|when|assuming|while|"
    r"as (?:long|soon)|given|because|since|with|without|"
    r"buy|sell|hold|keep|exit|trim|add|reduce|close|roll|exercise|cancel|cover|initiate|enter|open|start|"
    r"build|scale|take|place|submit|go|get|double|average|establish|put|set|lock|leave|let|stop|stay|wait|"
    r"avoid|use|raise|lower|move|switch|rotate|accumulate|unwind|liquidate|protect|hedge|do|don['’]t|never|"
    r"no new|please)\b)",
    re.I,
)
# What a number in a report can measure. The shares and the price of a trade are given without it.
_ANCHOR = re.compile(
    r"\b(?:prices?|stock|closed?|closing|opened|opening|session|average|support|resistance|targets?|range|"
    r"highs?|lows?|rall(?:y|ied)|rebound(?:ed)?|pullback|drawdowns?|declines?|recover\w*|index|yields?|rates?|"
    r"inflation|probabilit(?:y|ies)|odds|chance|likelihood|scenario|strike|premium|implied|volatility|volume|"
    r"expir(?:y|ation)|break[ -]?even|time value|multiple|times|earnings|eps|p/e|market|billion|trillion|"
    r"percent of|(?:percentage|basis) points?|year over year|analysts?|consensus|estimates?|forecasts?|"
    r"outlook|congress|senate|president\w*|holders?|anyone|investors?|buyers?|shareholders?|dividends?|"
    r"buybacks?|quarters?|fiscal|guidance|event)\b",
    re.I,
)
# A sum has to name the company it belongs to. The going price alone could be worth it to the reader.
_TOTAL = re.compile(
    r"\b(?:worth|valued?|total(?:s|ing)?|in all|all told|altogether|proceeds|paid|cost|basis|profit|"
    r"gain(?:ed)?|loss|lost|apiece|each|invested|outlay|fees?|commissions?)\b",
    re.I,
)
_DATE = re.compile(
    r"\b(?:(?:jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec)[a-z]*\.? \d{1,2}(?:st|nd|rd|th)?"
    r"(?:,? 20\d\d)?|20\d\d(?:-\d\d-\d\d)?|\d{1,2}(?::\d\d)? ?[ap]\.?m\b\.?|q[1-4]|fy ?\d\d(?:\d\d)?|"
    r"10-[kq]|8-k|(?:first|second|third|fourth) (?:fiscal )?quarter|one|"
    r"half of (?:the|this|next|last) \w+)\b",
    re.I,
)
_NUMBER = re.compile(rf"\d|\b{_COUNT}\b", re.I)
_STEP = re.compile(r"\b(?:buy|sell|trim|add|reduce|exit|enter|hold|wait|cut|scale|take)\b", re.I)
_PRICED = re.compile(r"\b(?:below|above|under|over|if|once|when|until|unless|near|at or)\b", re.I)
_THEN = re.compile(
    r"^(?:and |but |only )?(?:then|so|otherwise|after (?:that|this)|if (?:so|not)|"
    r"in (?:that|this|which|either) case)\b",
    re.I,
)

# A plain statement about the issuer or its market can stay beside a hidden
# sentence. The subject and the verb are both named here. Anything that could
# be an instruction, a condition or a fill is not such a statement.
_WHEN = (
    r"(?:(?:in|for|during|over|since|as of|on|by) (?:the )?(?:[\w-]+ ){0,3}(?:q[1-4]|quarter|half|year|month|"
    r"week|session|monday|tuesday|wednesday|thursday|friday|fy ?\d{2,4}|20\d\d)"
    r"(?: (?:of )?(?:fiscal )?20\d\d)?,? )?"
)
_COMPANY = (
    r"(?:nvidia|nvda|apple|aapl|tesla|tsla|alphabet|google|goog|googl|microsoft|amazon|meta|amd|tsmc|samsung|"
    r"broadcom|intel|openai|anthropic|huawei|byd|waymo|foxconn|oracle|coreweave|qualcomm|micron|"
    r"the (?:company|firm|issuer|board|chipmaker|chip maker|automaker|carmaker|iphone maker|regulator|agency|"
    r"court|judge|fed|sec|fcc|ftc|doj|nhtsa|commission|government|administration|filing|release|report|"
    r"10-[qk]|8-k|market|sector|index|industry)|management|analysts?|regulators?|customers?|clients?|"
    r"suppliers?|competitors?|rivals?|peers?|hyperscalers?|cloud providers?|institutions?|insiders?)"
)
_FIGURE = (
    r"(?:(?:total|net|organic|quarterly|annual|data[ -]cent(?:er|re)|services?|iphone|automotive|vehicle|"
    r"cloud|energy|gaming|product|gross|operating|free|advertising|search|global|u\.?s\.?|china) ){0,3}"
    r"(?:sales|revenues?|margins|(?<=gross )margin|(?<=operating )margin|guidance|demand|backlog|bookings|"
    r"shipments|deliveries|capex|capital (?:spending|expenditures?)|cash flow|earnings|eps|consensus|"
    r"estimates|market share|inventor(?:y|ies)|supply|competition|valuation|open interest|implied volatility|"
    r"trading volume|short interest|support|resistance|momentum|the (?:\d+|fifty|two[ -]hundred)-day average)"
)
_STATES = (
    r"(?:is|are|was|were|has|have|remains?|remained|stands?|stood|sits?|held|holds|came|reached|totall?ed|rose|"
    r"rises?|fell|falls?|grew|grows?|climbed|dropped|declined?|declines|increased?|increases|decreased?|gained|"
    r"lost|beat|beats|missed|topped|exceeded|trailed|doubled|tripled|halved|expanded|contracted|narrowed|"
    r"widened|improved|weakened|weakens?|slowed|slows?|accelerated|recovered|rebounded|stabili[sz]ed|reported|"
    r"reports|said|says|expects?|expected|plans?|planned|announced|launched|guided|raised|cut|lowered|"
    r"reaffirmed|maintained|reiterated|disclosed|filed|approved|rejected|delayed|won|faces?|faced|trades?|"
    r"traded|supports?|shows?|showed|suggests?|implies|points?|generated|delivered|shipped|spent|could|may|"
    r"might|will|would)"
)
_BETWEEN = (
    r"(?: (?!(?:if|when|as|because|that|who|which|while|since|after|before|until|once|unless|or|but|so|"
    r"then)\b)[\w&%.$'’/-]+){0,6}?"
)
_ISSUER = re.compile(rf"^{_WHEN}(?:{_COMPANY}(?:['’]s)?|{_FIGURE}){_BETWEEN} {_STATES}\b", re.I)
_LEANING = re.compile(
    r"\b(?:if|unless|until|once|provided|only|otherwise|whichever|whether|"
    r"buy|buying|sell|selling|hold|holding|keep|keeping|exit|exiting|trim|trimming|add|adding|reduce|reducing|"
    r"close|closing|roll|rolling|exercise|cancel|cover|covering|enter|entering|initiate|open|start|scale|take|"
    r"taking|place|put|puts|calls?|set|wait|waiting|avoid|lock|use|leave|leaving|go|get|let|stop|stay|"
    r"them|those|these|this|the rest|the others?|(?:on|for|with|from|of|in|at) (?:it|that)|"
    r"(?:since|by|until) then|from there|that (?:day|price|level|time|one)|"
    r"shares|contracts?|lots?|batch|position|stake|entry|fill|(?:the|a|that|each) trade|purchase|sale|"
    r"sales (?:is|are|was|were)|apiece|each|made|done|completed|executed|settled|in all|all told)\b",
    re.I,
)


# Sales and margins stay flat as well.
_LEVEL_FIGURE = re.compile(
    rf"\b{_FIGURE} (?:(?!(?:so|and|then|but|or)\b)[\w'’-]+ ){{0,6}}?"
    r"(?:remain|stay|be|been|hold|held|keep|kept|sit)(?:s|ed|ing)? (?:[a-z]+ )?flat\b",
    re.I,
)


def speaks_of_a_trade(words: str) -> bool:
    """Whether the words of an address name a holding, a fill or somebody's own shares."""
    return any(rule.search(words) for rule in (_OWNERSHIP, _EXECUTION, INLINE_RISK, _OWN_TRADE))


def private(value: str, numbers: frozenset[str]) -> bool:
    normalized = " ".join(plain(value).split())
    if any(c in value for c in "\t\r\n") and private(" ".join(value.split()), numbers):
        return True
    if SECRET.search(normalized) or PERSONAL_REF.search(normalized):
        return True
    text = _LEVEL_FIGURE.sub(" ", REFERENCE.sub("", normalized)).strip()
    if exposed(text) or personal_amount(text, numbers):
        return True
    if any(
        rule.search(text)
        for rule in (
            SECRET,
            PRIVATE,
            EXPOSURE,
            CREDIT,
            CARRIED,
            INLINE_RISK,
            _READER,
            _OWNERSHIP,
            _EXECUTION,
            _HOLDER,
        )
    ):
        return True
    if numbers and re.search(
        r"\b(?:paid|cost|basis|entry|weight|stake|size|balance|loss|gain)\b", text, re.I
    ):
        for match in AMOUNT.finditer(text.rstrip(".")):
            amount = match[0].replace(",", "")
            if "." in amount:
                amount = amount.rstrip("0").rstrip(".")
            if amount in numbers:
                return True
    return False


# In a passage copied from a public page "we" is whoever is quoted and "you" is anybody.
_SPEAKER = re.compile(r"\b(?:(?i:i|me|my|mine|we|our|ours|you|your|yours)|us)\b(?!\.)")


def quotable(value: str, numbers: frozenset[str]) -> bool:
    """Whether nothing but its first or second person keeps an English quotation from the model."""
    return not private(_SPEAKER.sub("the company", value), numbers)


def whole_sentences(text: str) -> list[str]:
    """Keep semicolons and line breaks within the same decision."""
    return _split(text, clauses=False)


def dependent(text: str) -> bool:
    return bool(_DEPENDENT.search(_LEAD.sub("", text)))


_VERB = re.compile(
    rf"\b(?:{_STATES}|be|had|did|does|do|can|cannot|should|must|buy|sell|hold|keep|trim|add|reduce|exit|enter|wait|take|scale|"
    r"cancel|suspend|review|reassess|suspends|cancels|triggers|overrides|leaves|removes|requires|needs|means|"
    r"makes|gives|gave|takes|took|pays|breaks|exceeds|risks|collects|allows|reflects|represents|indicates)\b",
    re.I,
)
# Words in that list that are the name of a thing behind a number or an article.
_NOUN = re.compile(
    r"(?:\d|\b(?:the|an?|its|this|that|their|recent|key|near|of|at)) "
    r"(?:supports?|trades?|plans?|points?|reports?|declines?|increases?|rises?|falls?|gains?|cuts?|beats?)\b"
    r"|\bsupport(?= (?:levels?|at|near|around|zone|line|area|price)\b|[.,;]|$)",
    re.I,
)
_NAMED = re.compile(rf"{_FIGURE}|{_COMPANY}", re.I)
_LEVEL = re.compile(r"\b(?:support|resistance|average|highs?|lows?|close|open)\b", re.I)
# What a trade was done at, when it no longer says so.
_PRICE_IS = re.compile(
    r"^(?:(?:the|that|this|its|each|an?|both|all|final|overall|average|mean|blended|weighted|combined|net|"
    r"gross) )*"
    r"(?:price|cost|amount|total|value|average|quote|level|execution|fill|trade|entry|exit|purchase|sale|sum|"
    r"spread|difference|discount|premium)s? "
    r"(?:is|are|was|were|came|comes?|works?|worked|averaged|averages|stood|landed|ended|hit|matche[sd]|"
    r"equal(?:s|led|ed)|settled|cleared|got|happened|occurred|took place)\b",
    re.I,
)
_BACK = re.compile(
    r"\b(?:at|by|since|from|before|after|near|around|on|in) (?:that|this|the) (?:very |same |exact )?"
    r"(?:point|time|moment|stage|date|instant|price|level)(?! of\b)\b|"
    r"\b(?:back|since|by|just|right|until) then\b|\bthen[.!?]*$|\bin question\b|"
    r"\b(?:that|same) (?:day|morning|afternoon|evening|session|hour|minute|week)\b",
    re.I,
)
_QUOTE = re.compile(r"[$€£¥]\s?\d[\d,.]*+(?!\d|\s?-?(?:bn|[mbt]\b|million|billion|trillion))", re.I)
# A time or a place on the chart, for a sentence that has no verb of its own.
_MOMENT = re.compile(
    r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day|\b(?:yesterday|today|tomorrow|tonight|noon|midday|midnight|"
    r"mornings?|afternoons?|evenings?|overnight|pre-?market|after[ -]hours|intraday|opens?|opening|close|"
    r"closing|bell|sessions?|minutes?|hours?|days?|weeks?|months?|earlier|later|ago|support|resistance|"
    r"lows?|highs?|average|price|market|limit)\b",
    re.I,
)


# What stands after a hidden trade can go on about it in any words. So a price there needs the market or a
# company for its subject. Named further on, they are only what the trade was compared with.
_LISTED = (
    r"(?:stock|shares|market|(?:closing|opening|market|share|stock|spot|current|last) price|last trade|"
    r"price targets?|targets?|fair value|close|open|(?:session|day|week|month|year|52-week|"
    r"all-time)(?:['’]s)? (?:high|low)|highs?|lows?|(?:\d+|fifty|two[ -]hundred)[ -](?:day|week)(?: moving)? "
    r"(?:average|line|high|low)|moving average|gap|range|breakout|breakdown|rally|rebound|pullback|selloff|"
    r"sell-off|thesis|valuation|setup|trend|dividend|buyback|options? market)"
)
_HEADED = re.compile(
    rf"^{_WHEN}(?:(?:at|near|above|below|around|over|under|between|from|by|on|in|for|with|after|before) "
    r"[^,]{1,60}, )?(?:(?:and|but|yet|still|so|also|meanwhile|however|today|yesterday|tomorrow|now|once|if|"
    r"when|while|because|since|as|although|though|until|unless|should|with|even),? )*"
    r"(?:(?:the|a|an|its|their|any|one|another|each|[a-z]+['’]s|u\.?s\.?) )?"
    r"(?:(?:common|ordinary|class [abc]|implied|average|last|latest|prior|previous|first|second|third|next|"
    r"recent|key|main|major|nearest|immediate|daily|weekly|new|strong|clean|sustained|confirmed|consensus|analyst|median|"
    rf"mean|street|upside|downside|technical|initial) ){{0,3}}(?:{_FIGURE}|{_COMPANY}|{_LISTED})\b"
    # The going price of an option by its date and strike.
    r"|^(?:(?:the|a) )?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2}(?:,? 20\d\d)?,? "
    r"\$[\d,.]+ (?:[a-z]+(?:-[a-z]+)? )?(?:call|put)s?\b"
    r"(?=.*\b(?:costs?|pays?|collects?|bids?|asks?|implied|breaks? even|premium)\b)",
    re.I,
)
# A step with its own price. What was done at one is told in the past.
_ORDERS = re.compile(
    r"^(?:(?:(?:a|an|any|existing|current|new|long-term|most|other) )?(?:holders?|shareholders?|investors?|"
    r"buyers?|sellers?|traders?|anyone|nobody|no one)|buy|sell|keep|hold|trim|add|reduce|exit|enter|cut|"
    r"scale|take|set|place|use|raise|lower|move|reserve|cancel|wait|expect|watch|avoid|start|limit|do not|"
    r"don['’]t|never|no new) ",
    re.I,
)
# A part of a day's volume is the size of a trade.
_SHARE = re.compile(
    rf"(?:%|\bpercent|\b{_COUNT}|\bfraction|\bpart|\bpiece|\bslice|\bportion) of "
    r"(?:(?:the|a|its|that|this|total|average|normal|usual|typical|daily|day['’]s|trading|market|session['’]s|"
    r"overall) )*(?:volume|turnover)\b",
    re.I,
)
# How long the market had been open says when, and nothing of the market.
_CLOCK = re.compile(
    r"\b(?:market|session|trading|exchange|day)\b.{0,24}\b(?:open(?:ed)?|closed?|closing|start(?:ed)?|begun|old|"
    r"over|left|done|going|running)\b.{0,24}\b(?:minutes?|hours?|moments?|seconds?)\b"
    r"|\b(?:minutes?|hours?|moments?|seconds?)\b.{0,24}\b(?:market|session|trading|exchange|open(?:ed|ing)?|"
    r"close|closing|bell)\b"
    r"|\b(?:market|session|trading|exchange)\b (?:had|has|have|was|were|is) (?:just|barely|only|already|"
    r"about to|not yet)\b",
    re.I,
)
# Said by the way. It does not make a statement of a price or a time either.
_FILLER = re.compile(
    r"\b(?:to be (?:exact|precise|fair|clear|honest)|by the looks? of it|as (?:planned|expected|it happens|"
    r"it turned out|hoped|usual|before)|give or take|more or less|for the record|in (?:fact|short|the end|"
    r"all honesty|total)|at a guess|all in all|all told|so to speak|on paper|at (?:last|least|most)|of "
    r"course|after all|needless to say|actually|indeed|apparently|strangely|happily|luckily|clearly|surely|"
    r"frankly|conveniently|neatly|exactly|precisely|simply|obviously|evidently|naturally|incidentally|"
    r"fortunately|finally|eventually)\b,? ?",
    re.I,
)
# It can also be measured, dated or priced in the words for just that.
_MEASURED = re.compile(
    r"^(?:(?:and|but|so|still|in fact|indeed|actually|again|also|overall|roughly|exactly),? )*"
    r"(?:(?:it|that|this|these|those|they|both|all|each|either|neither|none|one|some|half)\b"
    r"(?! (?:reported|said|says|expects?|guided|earns?|earned|generated|sells|makes|owns|has|had|will|would|"
    r"could|may|might|should|can|needs?)\b)|"
    r"(?:the |its |their |a |an |each |every |my |his |her )?"
    r"(?:(?!(?:stock|share|closing|opening|market|last|current|spot|target|trading|company|revenue|sales|profit|"
    r"option|earnings|dividend|consensus|analyst|exercise|conversion|offer|deal|contract|order|chip|unit)\b)"
    r"[\w'’-]+ ){0,3}?"
    r"(?:time|timing|date|day|moment|hour|minute|size|quantity|number|amount|count|total|sum|figure|cost|price|level|"
    r"proceeds|consideration|spread|fee|commission|batch|fill|trade|transaction|execution|purchase|sale|move|print|"
    r"average|strike|premium|volume|entry|exit|receipt|settlement|clock|timestamp|tape|ticker|screen)s?)"
    r"(?: (?!(?:of|for|to)\b)[\w'’-]+){0,4}? ?(?:['’]s|\b(?:is|are|was|were|came|comes?|stood|stands|landed|"
    r"sat|sits|fell|falls|happened|occurred|took|takes|worked|works|made|makes|cost|costs|went|ended|settled|cleared|"
    r"arrived|followed|represent(?:s|ed)?|amount(?:s|ed)|equal(?:s|led|ed)|averaged|hit|matched|dates?|dated|"
    r"(?<=clock )(?:said|read)|(?<=tape )(?:said|read|showed)|(?<=screen )(?:said|read|showed)))\b",
    re.I,
)
_BILLION = re.compile(r"\d\s?-?(?:bn\b|billion|trillion|million|[mbt]\b)", re.I)
# What a company sold, told as growth. Trades are counted in shares and dollars.
_GROWTH = re.compile(r"\bsales\b(?!.*[$€£¥]).*(?:\d ?%|\bpercent\b)", re.I)


def _headless(words: str) -> bool:
    """A price, a size or a moment told of something that the sentence does not name."""
    figure = bool(_NUMBER.search(words) or _MOMENT.search(words))
    if _SHARE.search(words) or _CLOCK.search(words) or (figure and _BACK.search(words)):
        return True
    if _BILLION.search(words):
        return False
    if figure and _MEASURED.search(words) and not _GROWTH.search(words):
        return True
    if not _QUOTE.search(words) or _ORDERS.search(words):
        return False
    return not _HEADED.search(words)


def _loose(words: str, *, whole: bool = True) -> bool:
    """An amount or a time that no longer says what it belongs to."""
    words = _LEAD.sub("", " ".join(_FILLER.sub(" ", words).split())) or words
    # Without a verb it is the rest of a sentence before it, whatever market price it is set against.
    rest = not _VERB.search(_NOUN.sub(" ", words))
    if whole and _headless(words):
        return True
    if not _NUMBER.search(_DATE.sub("", words)):
        # A longer one may have a verb that is not on the list.
        length = len(words.split())
        return whole and rest and (length < 6 or (length < 12 and bool(_MOMENT.search(words))))
    if _PRICE_IS.search(words):
        return True
    if _NAMED.search(words) and not (rest and (_LEVEL.search(words) or _QUOTE.search(words))):
        return False
    if _TOTAL.search(words) or _BACK.search(words) or rest:
        return True
    return not (_ANCHOR.search(words) or (_STEP.search(words) and _PRICED.search(words)))


def orphaned(text: str, *, after: bool = True) -> bool:
    """An amount without its subject, or after a cut a step without its condition, however far away."""
    words = _LEAD.sub("", REFERENCE.sub("", text)).strip()
    first = re.split(r"[,;:]\s|\s[–—-]\s", words, maxsplit=1)[0]
    return bool(after and _THEN.search(words)) or _loose(words) or _loose(first, whole=False)


# Advice, however it begins.
_BASE = (
    r"(?:buy|sell|keep|hold|trim|add|reduce|exit|enter|cut|scale|take|set|place|use|raise|lower|move|reserve|cancel|"
    r"wait|watch|avoid|start|stay|sit|stand|step|get|go|lighten|liquidate|unwind|close|roll|leave|let|stop|pause|skip|"
    r"pass|resist|favou?r|prefer|consider|stick|build|accumulate|average|protect|hedge|cover|preserve|save|spend|commit|"
    r"put|bail|dump|unload|offload|ditch|quit|cash|lock|bank|book|do|don['’]t|never|no|not|nothing|none|neither)"
)
_BIDS = re.compile(rf"^(?:[\w'’-]+,? ){{0,4}}?{_BASE}\b", re.I)
_ADVICE = re.compile(
    r"\b(?:should|ought|must|need(?:s|ed)? to|has to|have to|had better|better|best|wis(?:e|er|est)|prudent|"
    r"sensible|advisable|advice|advis\w+|recommend\w*|suggest\w*|makes? (?:more |no |little )?sense|mistake|"
    r"(?:no|any) (?:rush|hurry|need|reason)|patien\w+|time to|consider|worth (?:it|waiting|selling|buying|"
    r"holding|adding)|call is|plan is|(?:would|will|can|could|may|might) (?:now |then |also |still )?"
    r"(?:buy|sell|wait|hold|trim|add|reduce|exit|cut|enter|avoid|stay|sit|stand|step|skip|pass|take|keep|go|leave|"
    r"be (?:sold|bought|held|kept|trimmed|cut|dropped|reduced|closed|left|avoided|skipped))|"
    r"(?:is|are|looks?|remains?|stays?|becomes?|makes?) (?:now |still |just |only )?an? (?:[a-z]+ )?"
    r"(?:buy|sell|hold|keeper|pass|exit|avoid)|"
    r"(?:buying|selling|holding|waiting|trimming|adding|reducing|exiting|cutting|staying|standing|sitting|"
    r"taking|keeping|chasing|averaging)\b.{0,40}\b(?:is|are|makes?|seems?|looks?|remains?|beats?|pays?|helps?|"
    r"works?|comes?))\b",
    re.I,
)
# What the market, the company or the calendar can give as a reason. A name alone gives none, nor does the
# stock.
_MATTER = (
    r"(?:supports?|resistance|rall(?:y|ies|ied)|rebound(?:s|ed)?|pullbacks?|drawdowns?|declin(?:es?|ed)|recover\w*|"
    r"yields?|(?:interest |policy )?rates?|inflation|probabilit(?:y|ies)|odds|chance|likelihood|scenarios?|"
    r"volatility|volume|break[ -]?even|time value|multiples?|earnings|eps|p/e|billion|trillion|results|"
    r"releases?|consensus|estimates?|forecasts?|outlook|hearings?|votes?|ruling|decision|announcements?|tariffs?|exports?|"
    r"approval|investigations?|lawsuits?|court|congress|senate|president\w*|dividends?|buybacks?|quarters?|"
    r"quarterly|fiscal|guidance|news|headlines?|filings?|10-[qk]|8-k|expir(?:y|ation|es)|analysts?|management|"
    r"regulators?|customers?|suppliers?|competitors?|rivals?|insiders?|institutions?|hyperscalers?|products?|"
    r"launch(?:es)?|contracts? (?:with|from)|index|sector|industry|economy|fed)"
)
_GIVEN = re.compile(
    r"\b(?:if|once|when(?:ever)?|until|unless|because|since|after|before|while|given|following|pending|"
    r"ahead of|provided|in case|as (?:long|soon) as)\b"
    rf"[^.!?;]*?\b(?:{_FIGURE}|{_COMPANY}|{_LISTED}|{_MATTER})\b"
    r"|\b(?:on|with|into|through|during|for|around|over|by|till|past)\b "
    rf"(?:[\w'’-]+ ){{0,3}}?(?:{_FIGURE}|{_MATTER})\b"
    r"|\b(?:below|above|under|over|near|at|to|towards?|around|between|past|beyond)\b (?:[\w'’-]+ ){0,4}?"
    r"(?:[$€£¥]\s?\d|\d|support\b|resistance\b|average\b|highs?\b|lows?\b|targets?\b|fair value\b)",
    re.I,
)
_TOPIC = re.compile(rf"\b(?:{_FIGURE}|{_MATTER})\b", re.I)
_FRAGMENT = re.compile(
    r"^(?:(?:right|just|even|only|exactly|precisely|shortly|soon|long|well|not|almost|barely) )*"
    r"(?:as|when|while|after|before|once|since|until|till|because|although|though|if|unless|where|"
    r"the (?:day|moment|minute))\b[^,]*$",
    re.I,
)


def speaks(text: str) -> bool:
    """Whether a sentence says something for itself once another one beside it is hidden.

    Advice has to name its own price or reason. Anything else has to be told of
    the company or the market, for whatever is not may go on about the reader.
    """
    words = _LEAD.sub("", REFERENCE.sub("", text)).strip()
    if _FRAGMENT.search(words):
        return False
    headed = bool(_HEADED.search(words) or _ISSUER.search(words))
    if _ADVICE.search(words) or (_BIDS.search(words) and not headed):
        return bool(_GIVEN.search(words))
    return bool(_VERB.search(words)) and (headed or bool(_TOPIC.search(words)))


def independent(text: str) -> bool:
    """Whether a sentence speaks of the issuer or the market, and of nothing else."""
    words = _LEAD.sub("", REFERENCE.sub("", text)).strip()
    return bool(_ISSUER.search(words)) and not _LEANING.search(words)


def redact(text: str, numbers: set[str] | frozenset[str]) -> str:
    """Suppress private statements before classification. No model can restore them."""
    if not text.strip(" \r\n\t"):
        return text
    values = frozenset(numbers)
    # The model can check shorter clauses, but a semicolon or a wrapped
    # line is not enough to detach a proposed action from its condition.
    originals = []
    kept = []
    for part in _split(text, clauses=False):
        original = part.strip()
        originals.append(original)
        # Check before trimming or normalizing. Even the edge of a field
        # can contain an invisible control or a direction change.
        if any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Mn"} and c not in "\t\r\n" for c in part):
            kept.append("")
            continue
        replacement = _REWRITE.get(original.removesuffix(".").casefold())
        if replacement:
            kept.append(replacement)
        elif private(original, values):
            kept.append("")
        else:
            kept.append(original)
    return join_reviewed(text, originals, kept)


def join_reviewed(text: str, originals: list[str], kept: list[str]) -> str:
    if not all(kept):
        # What stands next to a hidden sentence may be about the same trade or
        # rest on the same condition. Farther away, only what says so itself.
        hidden = [i for i, part in enumerate(kept) if not part]
        for i in hidden:
            for j in (i - 1, i + 1):
                if 0 <= j < len(kept) and not independent(originals[j]):
                    kept[j] = ""
        for direction in (range(len(kept)), reversed(range(len(kept)))):
            linked = False
            for i in direction:
                if linked and dependent(originals[i]) and not independent(originals[i]):
                    kept[i] = ""
                linked = not kept[i]
        for i, part in enumerate(originals):
            if orphaned(part, after=i > hidden[0]) or not speaks(part):
                kept[i] = ""
    result = (
        text if all(kept) and kept == originals else " ".join(p.strip() for p in kept if p.strip()) or MASK
    )
    try:
        return checked(result)
    except ValueError:
        return MASK
