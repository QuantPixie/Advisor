"""What an answer of the plan has the reader do, where the plan is written in English.

``plan.goes_on`` and ``plan.comes_back`` ask it of what follows an outcome, and are careful in opposite
ways. The reader is told of an outcome unless every part of it is known to ask for nothing (``quiet``). A
price stays watched unless the answer is known to settle it (``comes_back``).

Nothing here answers a question, sells or buys. A text with Chinese in it is read in ``plan``.
"""

from __future__ import annotations

import re


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Words for a trade or for an order taken back, in every form.
_DEALS = _words(
    """
    buy buys buying bought sell sells selling sold sale purchase purchases purchased purchasing trim trims
    trimmed trimming exit exits exited exiting liquidate liquidates liquidated liquidating liquidation unwind
    unwinding unwound dispose disposed disposing disposal divest offload unload cancel cancels canceled
    cancelled canceling cancelling cancellation withdraw withdrawn withdrawing void voided reinstate
    reinstated halve halved halving hedged hedging earmarked rebuy reenter repurchase
    """
)
# Words for a change. They count where they are said of the position, of its orders or to the reader.
_CHANGES = _words(
    """
    cut cuts cutting reduce reduced reduces reducing reduction raise raised raises raising lowered lowers
    lowering move moved moves moving increase increased increases increasing decrease decreased decreases
    decreasing add added adds adding addition additions drop dropped drops dropping take takes taken taking
    place placed places placing submit submitted submitting change changed changes changing shift shifted
    shifts shifting switch switched switches switching convert converted converting replace replaced replaces
    replacing replacement adjust adjusted adjusts adjusting adjustment revise revised revising revision amend
    amended amending tighten tightened tightens tightening loosen loosened loosens loosening widen widened
    widens widening narrowed double doubled doubles doubling splitting capping bring brings brought bringing
    pull pulled pulls pulling put putting turned stopped stopping suspend suspended suspending pause
    paused pausing remove removed removes removing lift lifted lifting scrap scrapped scrapping swap swapped
    swapping roll rolled rolls rolling hedge execute executed executing expire expired expires expiring lapse
    lapsed lapses lock locking activate activated deactivate deactivated transfer transferred closed
    """
)
# What else the reader may be told to do.
_ACTS = _words(
    """
    accept act agree allocate apply approve arrange ask assign authorize begin borrow budget call cap cast
    choose close collect complete confirm contact contribute cover decide decline deliver deposit elect email
    end ensure enter exercise extend file finalize finish fund get give go help inform instruct invest lend
    lower make message notify obtain open pay phone pick plan prepare proceed protect provide register reject
    renew report request reserve resume seek send set settle sign speak split start stop tell tender trade
    turn update use verify vote wire write surrender rebalance short lighten rotate redeem discard reinvest
    pare square step flatten neutralize deploy commit deduct
    """
)
_THINGS = _words(
    """
    position positions shares holding holdings stake stakes exposure allocation order orders bid bids stop
    stops target targets limit limits tranche tranches step steps puts calls lot lots account
    """
)
# Words that leave them as they are, first those that a no turns around.
_KEPT = _words(
    """
    hold holds holding held keep keeps keeping kept retain retains retained retaining leave leaves leaving
    maintain maintained maintaining preserve preserved stay stays staying remain remains remaining applies
    stands continues valid unchanged intact
    """
)
_SAME = _KEPT | _words(
    "# still stand continue untouched existing current currently same already including even regardless "
    "whether based counts"
)
# A no takes back the deal, change or act that follows it with nothing but these words between them.
_NO = _words("no not never neither nor cannot without nothing none avoid avoiding")
_BETWEEN = _words(
    """
    to be been being by itself themselves alone yet any further more longer new additional extra early
    immediate separate discretionary automatic partial full a an the this that it either both your is are will
    would should has have need needs keep start begin consider trigger justify warrant for mean require
    support prompt reason signal cue case basis grounds action approval confirmation tighter looser wider
    narrower larger smaller bigger higher lower different another fresh sudden urgent special particular
    specific corrective hasty right wise worth appropriate necessary advisable
    """
)
_MAKES = _words("take takes taking make making place placing submit submitting")
# How a part may open that tells the reader to do nothing else, and what is said rather than told.
_STARTS = (
    _SAME
    | _NO
    | _words(
        """
        the a an this that these those it its it's that's there there's here both each every all any one two
        such what whatever which who our your my we you they stick carry sit let with until while as because
        since although though if when whenever once after before by at on in for from through during under
        over above below within despite unless where pending given excluding assuming than don't do should
        meanwhile however watch watching monitor monitoring track tracking follow following check checking
        recheck review reassess revisit compare comparing look looking listen read reading note noting treat
        treating see wait waiting await judge focus expect observe allow rely remember bear bearing
        distinguish ignore ignoring paying using
        """
    )
)
# A verb said to the reader may also follow the hour or a condition with no comma between them ("at the open
# lower the bid"). After these words it is a noun, or what others do.
_VERBS = _ACTS | _words(
    """
    cut reduce raise move increase decrease add drop take place submit change shift switch convert replace
    adjust revise amend tighten loosen widen double bring pull put suspend pause remove lift scrap swap roll
    hedge execute lock activate deactivate transfer
    """
)
_NOT_TOLD = (
    _NO
    | (
        _BETWEEN
        - _words(
            "yet alone itself themselves longer trigger support prompt reason signal cue case basis grounds "
            "action approval confirmation"
        )
    )
    | _words(
        """
        its their his her our my your these those such some all both one two three other same next first
        second last of with by in on at from into after before than as could can may might do does did was
        were had they he she we i who which what how where whether guidance rate price dividend tax cost job
        forecast estimate target output production margin rating credit spending budget earnings revenue
        existing current original remaining late early old new within peers rivals competitors customers
        clients suppliers buyers sellers investors analysts banks brokers regulators courts companies
        management managers executives officials policymakers markets traders
        """
    )
)
# What follows a noun ("a rate cut was expected") rather than a verb said to the reader. These are nouns
# more often than not, and verbs only where they have something to act on.
_AFTER_NOUN = _words("is are was were has had does did will would could can may might of from by as and or")
_NOUNS = _THINGS | _words(
    """
    report plan stop close open look trade order call cover offer tender fund start end finish help use
    turn split pick cap cast file budget rebalance deposit contact step square balance block request
    """
)
_OBJECTS = _THINGS | _words(
    """
    the a an any all both every each your our my its it them this that these those one two three half another
    more additional extra new remaining existing current open everything into out up down off back flat aside
    covered uncovered protected unprotected expiring options contracts spreads downside upside risk risks
    leverage gains profits losses now today tonight tomorrow
    """
)
# After the hour or the event that a part opens with, a word that is no noun is said to the reader.
_WHEN = _words("at on in by before after once when if until following during upon")
_EVENTS = _words("earnings tax price rate dividend guidance output production margin credit budget revenue")
_SAYS = _words("is are was were has had does did will would can could may might")
_DUTY = _words(
    "must need needs needed require requires requirement should deadline mandatory compulsory obligatory "
    "overdue please"
)
_OWED = _words("due required conditional subject")
_YOURS = _words("you your you've we our reader") | _THINGS
# What is waited for from the reader, or by an order.
_ASSENT = _words(
    "confirmation approval consent signature authorization permission verification sign-off go-ahead "
    "response reply instruction instructions"
)
_GIVEN = _words("already granted given received obtained")
_IS_TO = re.compile(r"\b(?:is|are|has|have) to (?:be )?\w+")
_TO_STAY = re.compile(
    r"\b(?:should|must|needs? to|requires?) (?:still )?(?:be )?(?:held|hold|stay|remain|kept|left|"
    r"unchanged)\b"
)
_LEADS = _words("and or also first next now please just only instead otherwise again today yes")
_WAY = _words("in out back down up off")  # "scale out", "cash in"
_TELLS = _words("and also please you to")  # what comes before a verb that may be said to the reader
_FIGURE = r"(?<![\d.])\d+(?:\.\d+)?"
# How much of the shares.
_PART = (
    rf"(?:half|(?:a |one[- ]|two[- ])?thirds?|(?:a|one|three)[- ]quarters?|{_FIGURE} ?(?:%|percent)|"
    r"(?:a|an|one|two|three|four|five)[- ](?:fourth|fifth|sixth|eighth|tenth)s?|"
    r"\d+ (?:of|in|shares))(?!\w)"
)
_SOME = re.compile(
    rf"\b(?:only|just|merely|more than|at most|up to|with) (?:about |around |roughly )?{_PART}"
)
# A no that asks for something after all: what may not be missed or stay, and what a no leaves out.
_AFTER_ALL = re.compile(
    r"(?:\b(?:not|never)|n't) (?:miss|let (?:the|your|any|an?) (?:\w+ )?(?:orders?|bids?|stops?|targets?|"
    r"hedge|position|shares))\b"
    r"|\b(?:no|nothing|not|never|without)\b[^.;:!?]*?\b(?:except|other than|apart from|aside from|besides)\b"
    r"|\bno (?:\w+ )?(?:need|reason|case|basis|point|longer (?:\w+ )?(?:to|in)) ?(?:to |in |for )?(?:let|"
    r"carry|keep|leave|sit|stay|retain|skip|forget|miss|neglect|delay|wait|hesitate)"
    r"|\b(?:the )?old ones? (?:come|go)(?:es)? (?:out|off)\b"
)
_OURS = r"(?:positions?|holding|stake|shares|exposure|orders?|bids?|stops?|targets?|limits?|hedge)"
_DOES = re.compile(
    r"\b(?:tak|book|bank|lock|realiz)(?:e|es|ing|s)? (?:in )?(?:\w+ )?(?:profits?|gains?)\b"
    r"|\b(?:get|scal|cash|sign|top|averag|clos|pull)(?:e|ing|ting|s)? (?:in|out|back|down|up|off)\b"
    r"|\b(?:clos|lower|cover|open)(?:e|ing)? (?:half|all|both|it|them|your|any|every|another|"
    rf"the (?:\w+ )?(?:{_OURS}|spread|rest|balance|puts?|calls?))\b"
    rf"|{_PART} (?:reduction|cut|trim|addition|increase)(?= (?:at|by|before|on|now|today|effective)\b|$)"
    r"|\b(?:new|another|smaller|larger|bigger|lighter|tighter|wider|higher|lower|different|extra|additional|"
    rf"more) (?:\w+ )?{_OURS}\b"
    rf"|\b{_OURS}\b(?: \w+){{0,4}}? (?:comes?|goes|go|falls?|rises?|becomes?|steps?|is now|are now|ends?)\b"
    r"(?! (?:below|above|under|into))"
    r"|\b(?:check|recheck|review|verify|confirm)(?: that)?(?: (?:the|your|all|any|both|every|existing|"
    r"current|open|working|resting|remaining|new|latest|of|status|[\w-]+'s))*(?: (?!order)\w+)? (?:orders?|"
    r"bids?|tickets?)\b|\bawait(?:s|ing)? you\b|\bwait(?:s|ing)? (?:for|on) you\b"
)


def _marked(text: str) -> list[str]:
    """The words of a text, with a mark for each deal, change or act that a no takes back, alone or in a
    list ("do not buy, sell or hedge"). A verb that turns the no around ("do not forget to") ends it."""
    words = re.findall(r"[a-z][\w'-]*|[$]?\d+(?:[.,:]\d+)*(?:%|(?:-[a-z]+)+)?|[^\w\s]", text)
    reach = -1
    for i, word in enumerate(words):
        if word in _NO or word.endswith("n't"):
            reach = i + 1
            if word == "no" and i and words[i - 1] in _MAKES and words[i + 1 : i + 2] != ["more"]:
                words[i - 1] = "#"
        elif i > reach:
            continue
        elif word in _KEPT and not {*words[i + 1 : i + 2]} & (_DEALS | _CHANGES):
            words[i] = "~"
        elif word in _THINGS:
            words[i], reach = "#", i + 1
        elif word in _DUTY or word in _OWED:
            words[i], reach = "#", i + 1
        elif word in _BETWEEN or word.endswith("ly"):
            reach = i + 1
        elif word in _DEALS or word in _CHANGES or word in _ACTS or {*words[i + 1 : i + 2]} & _WAY:
            words[i] = "#"
            for n, other in enumerate(words[i + 1 : i + 8], i + 1):
                if other in ("or", "nor"):
                    reach = n + 1
                elif not re.match(r"[\w,]", other) or other in ("and", "but", "then", "so", "if", "unless"):
                    break
    return words


def quiet(text: str) -> bool:
    """Whether a text (``english``) is known to ask nothing of the reader, in every part of it."""
    part: list[str] = []
    text = re.sub(r"\bin place\b", "still", re.sub(r"\bso far\b", "yet", text))
    text = re.sub(r"\bcalls? for\b", "mean", re.sub(r"\btoo (?:early|soon) to\b", "not to", text))
    if _AFTER_ALL.search(text):
        return False
    for word in [*_marked(_NAMES.sub("order", text)), "."]:
        if word not in {",", ".", ";", ":", "!", "?", "—", "–", "-", "(", ")", "but", "then", "so"}:
            part.append(word)
        elif part and not _harmless(part):
            return False
        else:
            part = []
    return True


def _harmless(part: list[str]) -> bool:
    words, said = frozenset(part), " ".join(part)
    things = words & _THINGS
    if "~" in words or words & _DEALS or _DOES.search(said) or (things and words & _CHANGES):
        return False
    if things and not words & _SAME:
        return False
    # Something is due, unless a no takes it back or it is only that things are to stay as they are.
    if "#" not in words:
        if (words & _ASSENT and not words & _GIVEN) or _IS_TO.search(said):
            return False
        if words & _DUTY and part[0] != "should" and not _TO_STAY.search(said):
            return False
        if words & _OWED and words & _YOURS:
            return False
    if _SOME.search(said) and (things or words & _KEPT):
        return False
    opener = next((word for word in part if word not in _LEADS and not word.endswith("ly")), "the")
    told = {opener}
    timed = opener in _WHEN
    for before, word, after in zip(part, part[1:], [*part[2:], ""], strict=False):
        on = after in _OBJECTS or after[:1] in tuple("$0123456789") or after.endswith("ly")
        noun = before in _NOT_TOLD and not (timed and before in _EVENTS and word not in _NOUNS)
        noun = noun or before.endswith("'s") or after in _AFTER_NOUN
        if before in _TELLS or (word in _VERBS and not noun and (on or word not in _NOUNS)):
            told.add(word)
    return not told & (_CHANGES | _ACTS) and (
        opener in _STARTS or opener[0] in "$0123456789" or bool(words & _SAYS)
    )


_TRADE = (
    r"(?:buy|sell|trim|cut|reduce|add|exit|cancel|hedge|raise|lower|move|roll|take|switch|unwind|liquidate|"
    r"tighten|loosen|widen|halve|double|purchase|dispose|scale|increase|decrease|place|submit|withdraw|void|"
    r"pull|replace|convert|shift|enter|reenter|reinstate|adjust|revise|execute|act|get out|lock in|cash|"
    r"unload|cover|close|bring (?:(?:the|your|both|all|every) )*(?:stops?|targets?|position|holding|shares|"
    r"stake|exposure|limits?|bids?))"
)
_TRADING = (
    r"(?:(?:buy|sell|trimm|cutt|reduc|add|exit|cancel+|hedg|rais|lower|mov(?!ing average)|roll|tak|switch|"
    r"unwind|liquidat|tighten|loosen|widen|halv|doubl|purchas|scal|increas|decreas|plac|submitt|withdraw|"
    r"replac|convert|shift|enter|reinstat|adjust|lock)ing|"
    r"closing (?:out|half|all|the (?:position|holding|trade)))"
)
_TRADED = (
    r"(?:bought|sold|trimmed|cut|reduced|closed out|exited|cancel+ed|hedged|raised|lowered|moved|rolled|"
    r"switched|unwound|liquidated|tightened|loosened|widened|halved|doubled|withdrawn|removed|replaced|"
    r"converted|reinstated|adjusted)"
)
_DEAL = (
    r"(?:buy(?:s|ing)?|purchases?|add(?:s|ing|itions?)|sell(?:ing)?|sales?|exit(?:s|ing)?|trims?|trimming|"
    r"reductions?|hedg(?:e|es|ing)|liquidations?|disposals?|trades?|orders?|bids?|tranches?|positions?|"
    r"shares|entry|puts?|calls?)"
)
_THEN = rf"\band (?:\w+ly |then |also )?{_TRADE}\b"
# An order that a condition runs into with no comma between them ("if it is not approved sell half").
_ORDER = (
    r"(?:sell|buy|trim|cut|reduce|exit|liquidate|halve|cancel) "
    r"(?:half|all|everything|another|a (?:third|quarter|half)|\$?\d|(?:the|your|any) (?:rest|remaining|"
    r"entire|orders?|bids?|position|shares|holding|stake))\b"
)
_RUN_ON = rf"(?:(?<=ed)|(?<=\d)|(?<=\bmet)|(?<=\bdone)|(?<=\blost)) {_ORDER}"
_ENDS = rf"(?=,|\bbut\b|[.;:!?]|$|{_RUN_ON}"
# The names of a plan's own steps and rules would pass for something to do (buy orders, the exit rule).
_NAMES = re.compile(
    r"\b(?!(?:closing|market) prices?\b)(?:(?:buy|sell|limit|stop|clos(?:e|ing)|trailing|profit(?:-taking)?|"
    r"taking|entry|exit|purchase|sale|price|manual|market|add|loss|hedge)[- ]){1,5}(?:orders?|steps?|plans?|"
    r"rules?|prices?|levels?|conditions?|targets?|lines?|tranches?|arrangements?|reviews?|checks?|stops?|"
    r"bids?|loss|tests?|criteria|range|zone)\b"
)
# Left undone: the verb after a no, and each one of a list that ends in "or" or "nor".
_UNDONE = re.compile(
    r"\b(?:\w+n't|never|cannot|without|neither|nor|not|rather than|instead of|avoid|"
    r"no (?:\w+ )?(?:reason|need|case|basis|grounds) (?:to|for))\b"
    r"(?! (?:wait|delay|hesitate|postpone|hold off|only)\b)"
    rf"(?:[^.;:!?]*?\b(?:or|nor) (?:\w+ly )?(?:{_TRADE}|{_TRADING}|{_TRADED})\b[^.;:!?,]*|"
    rf"[^.;:!?,]*?{_ENDS}|{_THEN}))"
    rf"|\b(?:(?:plac|mak|tak|submitt|enter|open|send)(?:e|ing)?|submit) no\b[^.;:!?,]*?{_ENDS}|\band\b)"
    rf"|\b(?:no|nothing)\b(?: \w+){{0,3}}? (?:{_DEAL}|changes?|actions?|adjustments?)\b"
    rf"[^.;:!?,]*?{_ENDS}|{_THEN})"
)
_LEAD = (
    r"^(?>(?:(?:and|or|also|first|next|now|please|just|instead|otherwise|again|by hand|at once|today|\w+ly|"
    r"(?:i|you|we|the reader)(?: (?:should|must|can|could|may|will|would|need to|have to))?|"
    r"(?:at|by|before|after|on|in) (?:the |that |this )?(?:next |same |regular |official )?(?:trading )?"
    r"(?:open|close|day|session|opportunity)|"
    r"(?:at|by|before) \d{1,2}(?::\d\d)?(?: ?[ap]m)?(?: et| eastern)?)[ ]+)*)"
)
_OPENS = re.compile(
    rf"{_LEAD}(?:(?!close (?:at|below|above|under|over|beneath|on|near|back|outside|inside|in line)\b)"
    rf"{_TRADE}(?! (?:no|note|effect|place|part|below|above|under|over)\b)\b"
    r"|(?:continue|keep|resume|start|begin|consider|prioriti[sz]e|give priority to)(?: to| with| by)? "
    rf"(?:{_TRADING}|{_TRADE})\b"
    rf"|(?:remember|be sure|plan|prepare|get ready|decide|choose|agree) to {_TRADE}\b"
    r"|(?:proceed|go ahead) with .*\b(?:sale|exit|liquidation|trim|purchase)\b"
    r"|(?:end|stop|drop|pause|suspend|abandon|halt|freeze|restart|resume|start|begin|open|use|put|"
    rf"set(?! aside)|confirm|approve|let) .*\b(?:{_DEAL}|lapse|expire)\b)"
)
_URGED = re.compile(r"\b(?:must|immediately|at once|right away|make sure|submit|please)\b")
# The same said in another way: what has to be done or has been, and a line that moves.
_HOLDING = r"(?:position|shares|holding|stake)"
_TOLD = re.compile(
    r"\b(?:should|needs?(?: to)?|ha(?:s|ve) to|ought to|is to|are to)(?: be)? (?:\w+ly )?"
    rf"(?:{_TRADE}|{_TRADED}|closed)\b"
    rf"|\b(?:after|by|while|with|once|when) (?:\w+ ){{0,3}}?(?:{_TRADING}|{_TRADED})\b"
    rf"|\b(?:orders?|bids?|stops?|targets?|steps?|tranches?|{_HOLDING})\b(?: \w+){{0,3}}? "
    rf"(?:(?:is|are|gets?|be) )?{_TRADED}\b"
    rf"|\b(?:orders?|stops?|targets?|limits?|bids?|lines?|levels?|exposure|{_HOLDING})\b[^,]{{0,30}}?"
    r"\b(?:moves?|goes|go|rises?|shifts?|becomes?|changes?|drops?|falls?|comes?|steps?|tightens?|widens?|"
    r"is now|are now)(?: (?:up|down|out|in))?(?: (?:to|from|by)\b| \$?\d|$)"
    r"|\b(?:check|verify|confirm|review) (?:that )?(?:(?:the|your|all|any|both|every) )*(?:\w+ )?"
    r"(?:orders?|bids?|tickets?)\b"
    rf"|\b{_TRADE} (?:off |down |out )?(?:half|all|everything|another|\$?\d|(?:the|your) (?:rest|stop|"
    rf"targets?|orders?|{_HOLDING}))\b|\b(?:full|complete|immediate|partial) (?:exit|sale|liquidation)\b"
    r"|\b(?:sale|disposal|purchase|trim) of\b|\bmy approval\b"
)
# A part of the shares: what is to be left of them, or what a rule that stays has always been about.
_HOW_MUCH = r"(?:half|(?:a |one |two )?(?:thirds?|quarters?)|\d+(?:\.\d+)? ?%|\d+ shares)"
_LESS = re.compile(
    rf"\b(?:only|no more than|at most|up to|just|with) (?:{_HOW_MUCH}|part|some)\b"
    rf"|\b(?:smaller|larger|bigger|lighter|reduced) (?:{_HOLDING}|size)\b"
)
_SHARE = re.compile(rf"\b{_HOW_MUCH} (?:of )?(?:the|your) {_HOLDING}\b")
_KEEPS = re.compile(
    rf"{_LEAD}(?:keep|hold|leave|retain|maintain|preserve|continue|carry on|stay|stick|remain|let|wait|"
    r"watch|monitor|track|follow|check|recheck|review|reassess|revisit|compare|look|read|note|treat|see|"
    r"verify|update|record|count|judge|focus|expect|await|honou?r|respect|observe|allow|rely|remember|"
    r"bear in mind|distinguish|ignor(?:e|ing)|pay(?:ing)? (?:\w+ )*attention|holding|keeping|leaving|waiting|"
    r"including|excluding|regardless|no matter|whatever|whether|despite|even|although|though|"
    r"there(?:'s| is| are))\b"
)
_STAYS = re.compile(
    r"\b(?:stays?|staying|remains?|remaining|still|unchanged|untouched|intact|in (?:place|force|effect)|"
    r"as (?:is|it is|they are|before|written)|stands?|appl(?:y|ies)|continues?|governs?|existing|current|"
    r"same (?:number|size|stops?|targets?|levels?|orders?|positions?|shares|rules?|steps?|plan))\b|#"
)
_WHERE = re.compile(
    rf"{_LEAD}(?:if|unless|when|whenever|once|until|while|provided|as long as|even if|where|should)\b"
)
_SPLIT = re.compile(
    rf"[;!?\n,—]| [-–] |:(?!\d)|\.(?!\d)|\b(?:but|then|so)\b|(?={_RUN_ON})|(?<=#) +(?={_ORDER})"
    rf"| and (?=(?:\w+ly |then |also )?(?:{_TRADE}|keep|hold|leave|wait|watch|check|review|do|make|put|end|"
    r"stop|start|use|drop|retire|remove|lift|delete|disable|dismiss|strike|mute|silence|turn off)\b)"
)

# Whether a price is to be looked at again, and whether that is over.
_LOOK = (
    r"(?:re-?check|re-?view|review|check|ask|monitor|watch|track|follow|look|reassess|revisit|reconsider|"
    r"re-?evaluate|remind|judge|decid|test)(?:e|es|ed|ing|s)?"
)
_EACH_TIME = (
    r"(?:(?:next|following|each|every) (?:(?:regular|trading|official|closing|daily) )*"
    r"(?:session|day|close|time|week|month|quarter)|tomorrow|(?:next |on |each |every )(?:mon|tues|wednes|"
    r"thurs|fri)day|in (?:an?|one|two|three|\d+) (?:days?|weeks?|months?))"
)
_AGAIN = re.compile(
    rf"\b(?:continue|keep|resume) (?:to |on )?(?:\w+ly )?{_LOOK}\b"
    rf"|\b{_LOOK}\b[^.;!?]{{0,120}}\b(?:again|{_EACH_TIME}|at the close)\b"
    rf"|\b{_EACH_TIME}\b[^.;!?]{{0,120}}\b{_LOOK}\b"
    r"|\b(?:re-?check|revisit|reassess|reconsider|re-?evaluate)\b"
    r"|\b(?:another|the next|a further|a second|a new|a fresh) (?:(?:manual|closing|price) )*"
    r"(?:review|check|look|reading)\b"
    rf"|\b{_LOOK} (?:(?:the|any|each|every|a|this|that|its) (?:next|further|following|new)|(?:the|this|that|"
    r"its) "
    r"(?:underlying )?(?:price|level|line|stock|shares))\b"
    r"|\b(?:should|must|needs? to|to|will) (?:still |also |then )?be (?:re-?)?(?:monitored|watched|tracked|"
    r"checked|reviewed|followed|visited|examined)\b"
    r"|\b(?:alert|notify|remind|tell|ping) me\b|\blet me know\b"
)
_ALERT = rf"(?:{_LOOK}|alerts?|reminders?|questions?|notices?|prompts?)"
_THIS = (
    r"(?:(?:the|this|that|these|any|all|its|your|\$?\d[\d.,]*|manual|closing|price|further|remaining|more|"
    r"separate|for|permanent) )*"
)
_ENDING = (
    r"(?:stop|end|cancel|discontinue|discard|drop|close|finish|mute|silence|clear|(?:turn|switch|shut) off|"
    r"retire|remove|lift|delete|disable|deactivate|dismiss|strike)"
)
_SHUT = r"(?:off|disabled|deactivated|closed|muted|silenced|retired|cancel+ed|dismissed)"
_OVER = re.compile(
    rf"{_LEAD}{_ENDING} {_THIS}{_ALERT}\b"
    rf"|{_LEAD}(?:drop|retire|remove|lift|delete|disable|deactivate|dismiss|strike) (?:{_THIS}(?:levels?|"
    r"lines?|triggers?|price|one (?:at|below|above))|it)\b"
    r"|(?:^|\b(?:is|as|be|for) )(?:(?:a|the|my|your|its) )*(?:final|last) (?:review|check|reminder)\b"
    r"(?! (?:was|were|found|showed|said|had|did)\b)"
    rf"|\bno re-?checks?\b|\b(?:keep|leave) {_THIS}{_ALERT}\b[^.;!?]{{0,20}}\b{_SHUT}\b"
    r"|\b(?:no (?:more|further|longer|need (?:to|for))|do not|don't|never|without|not|instead of|"
    r"rather than)\b (?:(?:any|the|this|a|further|more|another|manual|closing|price|needs?|be|to|keep|retain|"
    r"re-?activate|restore|renew|reset|reopen|\$?\d[\d.,]*) )*"
    rf"{_ALERT}\b|\b(?:reviews?|checks?|questions?|lines?|levels?|alerts?|reminders?) "
    r"(?:(?:is|are|has|have|then|now|should|must|can|may|to|be|been) )*(?:over|closed|ended|ends?|done|"
    r"complete|completed|settled|retired|dropped|removed|lifted|disabled|deactivated|cancel+ed|silenced|"
    r"muted|(?:turned|switched|shut) off|no longer)\b(?! without\b)"
)
# The price stays watched where the answer says so, whatever else it has the reader do.
_ON = r"(?:on|active|open|live|enabled|running|in (?:place|force|effect))"
_KEPT_ON = re.compile(
    rf"{_LEAD}(?:keep|leave|maintain|retain) {_THIS}(?:alerts?|reminders?|questions?|prompts?|reviews?|"
    rf"checks?|monitoring)\b(?: (?:turned |switched )?{_ON}\b|(?![^.;!?]*\b{_SHUT}\b))"
    rf"|(?:\b(?:not|never)|n't) (?:keep|leave) {_THIS}{_ALERT}\b[^.;!?]{{0,20}}\b{_SHUT}\b"
    rf"|(?<!no )\b{_ALERT} (?:(?:should|must|will|is|are|to|be|still|also|then) )*(?:stays?|remains?|kept|"
    r"left) "
    rf"(?:turned |switched )?{_ON}\b"
)
# So does a watch that is taken up again.
_WATCHED = rf"(?:{_THIS}(?:{_ALERT}|levels?|lines?|price|triggers?|it)|it)"
_TAKEN_UP = re.compile(
    rf"{_LEAD}(?:(?:re-?open|re-?start|re-?activate|re-?enable|restore|reinstate|resume|reset|unmute|"
    rf"(?:turn|switch) on|(?:turn|switch)(?= {_WATCHED} (?:back )?on\b)|(?:bring|put|place)"
    rf"(?= {_WATCHED} back\b)) {_WATCHED}\b"
    r"|(?:re-?open|re-?start|re-?activate|re-?enable|resume|unmute)(?=$| (?:on|at|in|when|once|if|after|upon|"
    r"tomorrow|next|then|with|as soon)\b))"
)
# That a check is done says nothing of the next one, where anything else speaks of another time.
_DONE = re.compile(r"\b(?:over|closed|ended|done|complete|completed|settled)$")
_MORE = re.compile(
    rf"\b(?:again|next|later|tomorrow|return|back|until|till|when|whenever|once|if|{_EACH_TIME}|"
    r"on (?:mon|tues|wednes|thurs|fri)day)\b"
)
# An end that is only for now.
_FOR_NOW = re.compile(
    r"\b(?:until|till|while|during|temporar\w+|for (?:now|today|the moment|this (?:session|week))|"
    r"(?:for )?this "
    r"(?:morning|afternoon|session) only)\b|^(?:there (?:is|are) )?no re-?checks? (?:\w+ ){0,2}?(?:now|today|"
    r"tonight|this (?:morning|afternoon|evening|week|session))\b"
)
_DENIES = re.compile(r"\b(?:no|not|never|nor|neither|without|stop|end|cease|instead of|rather than)\b|n't\b")
# Buying that stops settles nothing about the shares, and neither does what waits for something else.
_NO_MORE = re.compile(
    r"\b(?:stop|pause|suspend|halt) (?:(?:all|any|new|further|the|more|remaining|planned) )*"
    r"(?:adding|buying|purchasing|purchases|additions|buys)\b"
)
_HANGS = re.compile(
    r"(?:^|, |— |\b(?:and|but) )(?:only )?(?:if|unless|when|once|until|should)\b|\bonly (?:if|when|after|"
    r"once)\b"
    r"|(?<!even )\b(?:if|unless)\b"
)
_ALREADY = re.compile(
    r"\bunless (?:(?:you|the shares|it) (?:have|has|are|were) |you've |you're )?already \w+"
)
# "Do not treat this as the final review"
_DENIED = re.compile(r"(?:\b(?:not|never)|n't)\b.*\b(?:final|last) (?:review|check|reminder)$")
_PUT_OFF = re.compile(
    r"\b(?:defer|postpone|delay|pause|suspend|put off|hold off(?: on)?)(?: (?:the|this|any|all|new|further|"
    r"full|planned))* (?:sales?|exits?|purchases?|selling|buying|trims?|trimming|additions?|adding|buys?)\b"
)
# The name of an answer counts where it tells the reader what to do. One that says how things are
# ("margins hold up") leaves that to what follows.
_LEAVES = re.compile(
    rf"{_LEAD}(?:keep|hold|leave|stay|wait|retain|maintain|continue|stick|carry on|do nothing|stand pat|"
    r"sit tight|not (?:yet|now)|no (?:\w+ )?(?:change|action|sale|exit|trade|move)s?|skip|unchanged|"
    rf"(?:do not|don't|never|not) (?:\w+ly )?(?:{_TRADE}|{_TRADING}))\b"
    r"|\b(?:position|plan|stops?|shares|orders?) (?:(?:is|are) )?(?:stays?|remains?|kept|unchanged|left)\b"
)
_ORDERS = re.compile(
    rf"^(?:(?:yes|confirm|approve|now|then|and|the|full|partial|\w+ly)[, ]+)*+(?:{_TRADE}|sale|liquidation)"
    r"(?:$|[,;.]| (?:half|all|part|some|the|your|a (?:third|quarter|half)|one[- ]|two[- ]|everything|"
    r"in full|in part|now|shares|position|on|at|as|out|down|profits?|remaining|unprotected|before|after|"
    r"and)\b| \d[\d.,]*(?: ?%| (?:percent|shares|lots?|of)\b|$))"
)


def english(text: str | None) -> str:
    """A text in English as the rules read it: without its sources, in small letters, "3:30 p.m." with no
    full stops of its own except where a sentence ends with it."""
    text = re.sub(r"\[[^\]]*\]", "", text or "").replace("’", "'").replace("U.S.", "US")
    hour = r"\b([AaPp])\.[Mm]\.(?=\s*$|\s+(?!E[SD]?T\b|Eastern|New York)[A-Z])"
    return " ".join(re.sub(r"\b([ap])\.m\.", r"\1m", re.sub(hour, r"\1m.", text).lower()).split())


def asks(text: str) -> bool:
    """Whether anything in a text (``english``) is to be done now to the position or its orders."""
    # What is left undone keeps a mark, so that the rest of its sentence is taken for no order either.
    for part in map(str.strip, _SPLIT.split(_UNDONE.sub(" # ", _NAMES.sub("order", text)))):
        kept = bool(_KEEPS.search(part)) and not re.search(r"\b(?:to|by) \$?\d", part)
        later = _WHERE.search(part) or re.search(r"\w (?:if|unless|when|once)\b", part)
        if _URGED.search(part) or _LESS.search(part) or (_OPENS.search(part) and not later):
            return True
        if _TOLD.search(part) and not (kept or later):
            return True
        if _SHARE.search(part) and not (kept or _STAYS.search(part)):
            return True
    return False


def _at_once(then: str) -> str:
    """What an answer has done without waiting for anything, sentence by sentence."""
    now = []
    for sentence in re.split(r"[;!?\n]|\.(?!\d)", then):
        found = _HANGS.search(sentence)
        if not found:
            now.append(sentence)
        elif "," in sentence[found.end() :]:  # it holds back what follows it, and only that
            now.append(sentence[: found.start()])
    return ". ".join(now)


def comes_back(label: str, then: str) -> bool:
    """``plan.comes_back`` for an answer in English, by its name and by what follows from it."""
    name = _PUT_OFF.sub(" ", label)
    named = re.split(r"[,;:—]\s*| and ", name)
    told = [*map(str.strip, _SPLIT.split(_ALREADY.sub(" ", then)))]
    # A watch that goes on or is taken up again counts before what is over: "The review is done. Recheck it".
    if any(map(_KEPT_ON.search, [*named, *told])) or any(map(_TAKEN_UP.search, told)):
        return True
    again = ((part, _AGAIN.search(part)) for part in told)
    if any(found and not _DENIES.search(part[: found.end()]) for part, found in again):
        return True
    for part in [*named, *told]:
        found = _OVER.search(part)
        if not found or _FOR_NOW.search(part):
            continue
        if _DONE.search(found[0]) and any(_MORE.search(other) for other in told if other != part):
            continue
        if not (_DENIES.search(part[: found.start()]) or _DENIED.search(part[: found.end()])):
            return False
    ordered = any(map(_ORDERS.search, named))
    left_alone = (name != label or bool(_LEAVES.search(name))) and not ordered
    if left_alone or _AGAIN.search(then):
        return True
    return not (ordered or asks(_NO_MORE.sub(" # ", _at_once(_ALREADY.sub(" ", then)))))
