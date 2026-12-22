"""What the event monitors ask a public search for, and which of its results cannot be a report.

Reports are mostly in English while plans are written in Chinese, and Google News wants every word of
a query in the article. So a query is a company's everyday name and a few words of the event.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .analytics import checkpoints
from .sources.rss import short_company_name

# Everyday names that a registered name does not lead to. The first is the one to search for.
KNOWN_AS = {
    "AMD": ("AMD",),
    "GOOG": ("Google", "Alphabet"),
    "GOOGL": ("Google", "Alphabet"),
    "SPCX": ("SpaceX",),
    "TSM": ("TSMC",),
    "WULF": ("TeraWulf",),
}
# What a report may call it besides. A name with a capital inside, as JPMorgan, is found by itself. The
# first word of any other name is too often an ordinary one: American, First, General, Applied.
SHORT_FOR = {
    "BAC": "BofA",
    "BRK.A": "Berkshire",
    "BRK.B": "Berkshire",
    "GE": "General Electric",
    "GS": "Goldman",
    "JNJ": "J&J",
    "JPM": "JPMorgan",
    "LLY": "Lilly",
    "META": "Facebook",
    "PG": "P&G",
    "XOM": "Exxon",
}
FORMAL = re.compile(r",?\s+(?:PBC|Technolog(?:y|ies)|Platforms)$", re.I)
FUND = re.compile(r"\b(?:ETFs?|SPDR|iShares|ProShares|Fund)\b", re.I)
ASSET = re.compile(r"\b(?:bitcoin|ethereum|gold|silver|crude oil)\b", re.I)

# Words any report on a company may have. Alone they do not say which event it is about.
GENERIC = frozenset(
    "earnings results result company companies news stock stocks share business financial quarter quarterly "
    "first second third fourth fiscal year annual revenue announcement announces inc corp".split()
)
# What an event is about, then what happens there. The longer wording stands before one it contains.
SUBJECTS = (
    (r"出口(?:管制|新规|限制|限令|禁令|法案|许可)", '"export controls"'),
    (r"数据中心", '"data center"'),
    (r"停训|开训|训练", "AI training"),
    (r"无人驾驶|自动驾驶|辅助驾驶", "robotaxi"),
    (r"企业(?=客户|续约)", "enterprise"),
    (r"奥斯汀", "Austin"),
    (r"芯片", "chip"),
    (r"电池", "battery"),
    (r"抵押品|质押", "collateral"),
    (r"签名", "signature"),
    (r"合约价", '"contract prices"'),
    (r"关税", "tariffs"),
    (r"成分公司|成分股|持仓", "holdings"),
)
HAPPENINGS = (
    (r"重述", "restatement"),
    (r"信用损失|坏账", '"credit loss"'),
    (r"回款|应收账款", "receivables"),
    (r"市场份额|市场占有率", '"market share"'),
    (r"现金流", '"cash flow"'),
    (r"资本(?:开支|支出)|(?<=芯片)投资|厂房投资", "capex"),
    (r"基金结构|跟踪目标", "prospectus"),
    (r"(?<=签名)安全|漏洞|被盗", "vulnerability"),
    (r"安全|事故", "safety"),
    (r"强平|清算|强制卖出", "liquidation"),
    (r"增发|发行新股", "offering"),
    (r"融资|出资", "financing"),
    (r"担保", "guarantee"),
    (r"租赁|租约", "lease"),
    (r"续约", "renewal"),
    (r"指引", "guidance"),
    (r"扩建", "expansion"),
    (r"减产|停产", '"production cut"'),
    (r"供应", "supply"),
    (r"项目进度", "project"),
    (r"收购|并购|合并", "acquisition"),
    (r"获批|批准|审批", "approval"),
    (r"召回", "recall"),
    (r"处罚|罚款", "penalty"),
    (r"诉讼|起诉", "lawsuit"),
    (r"回购", "buyback"),
    (r"股息|分红", "dividend"),
    (r"裁员", "layoffs"),
    (r"制裁", "sanctions"),
    (r"净流入|净流出|净申赎|净赎回", "outflows"),
)
BY_KIND = {
    "earnings": "quarterly results",
    "filing": "announcement",
    "holdings": "holdings",
    "flows": "outflows",
}
RESULTS = re.compile(
    r"财报|季报|年报|业绩|营收|毛利率|利润率|电话会|earnings|(?:quarterly|annual) results", re.I
)
LATIN = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Za-z-]*[A-Za-z](?![A-Za-z0-9])")
NUMBERED = re.compile(r"[A-Za-z0-9.,:'’/-]*\d[A-Za-z0-9.,:'’/-]*")
ORDINALS = ("first", "second", "third", "fourth")


def names(symbol: str, name: str) -> tuple[str, ...]:
    """What reports call a company, the most usual name first. Empty where only the ticker is known."""
    short = short_company_name(FORMAL.sub("", name.strip()))
    short = FORMAL.sub("", short)
    known = KNOWN_AS.get(symbol, ())
    return tuple(dict.fromkeys([*known, *([short] if short and short.upper() != symbol else [])]))


@lru_cache(maxsize=512)
def naming(companies: tuple[tuple[str, str], ...]) -> re.Pattern[str]:
    """Finds any of these companies, given as ticker and registered name. A ticker can be an ordinary
    word, so it counts in capitals alone."""
    found = []
    for symbol, name in companies:
        found.append(re.escape(symbol))
        called = [*names(symbol, name), SHORT_FOR.get(symbol, "")]
        if re.match(r"\w*[a-z][A-Z]|[A-Z]{2,}[a-z]", first := name.strip().partition(" ")[0]):
            called.append(first.strip(",."))
        found += [f"(?i:{re.escape(known)})" for known in filter(None, called)]
    return re.compile(rf"(?<![A-Za-z0-9])(?:{'|'.join(found)})(?![A-Za-z0-9])")


def _translated(text: str, table: tuple[tuple[str, str], ...]) -> list[str]:
    """The English for what a text mentions, in the order of the text."""
    found = []
    for pattern, english in table:
        if match := re.search(pattern, text):
            found.append((match.start(), english))
            text = re.sub(pattern, lambda m: " " * len(m[0]), text)
    return list(dict.fromkeys(english for _, english in sorted(found)))


def _proper(text: str, company: re.Pattern[str]) -> list[str]:
    """Names an event already has in Latin letters, without the company's own."""
    found = [w for w in LATIN.findall(text) if not company.search(w) and w.lower() not in GENERIC]
    return list(dict.fromkeys(found))[:2]


def _either(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"({' OR '.join(words)})"


def _called(symbol: str, name: str) -> str:
    """A company as a query names it, in characters a query may have."""
    usual = next(iter(names(symbol, name)), symbol)
    if usual.isupper() and len(usual) > 5:  # as the SEC spells it
        usual = usual.title()
    usual = usual.replace(" & ", " and ")
    if not re.fullmatch(r"[\w .,'’-]+", usual):
        usual = symbol
    return f'"{usual}"' if " " in usual else usual


def of_results(event: dict) -> bool:
    """Whether an event is a company's results. One that only mentions them is found by its own words."""
    return event["kind"] in {"earnings", "holdings"} and bool(RESULTS.search(event["what"]))


def wording(
    point: dict, opened: dict, kind: str, symbol: str, name: str, *, listed: bool, case: str = ""
) -> str:
    """A query for an event no plan writer gave one for. ``opened``: the event without the texts that
    have something private in them. Those are only translated by the tables here, so that no word of
    theirs gets out. No text gives a number: a share count, a cost and an account look like any other.
    ``listed``: whether the company files with the SEC, without which a bare ticker is taken for a fund.
    ``case``: the number of a court case, which reports hardly ever have, so it is for a case whose
    subject the event does not say."""
    what, question = point.get("what") or "", point.get("question") or ""
    open_what, open_question = (NUMBERED.sub(" ", opened.get(key) or "") for key in ("what", "question"))
    fund = bool(FUND.search(name)) or not (listed or names(symbol, name))
    company = _called(symbol, "" if fund else name)
    if kind == "bis":
        return " ".join(filter(None, ["BIS", "" if fund else company, '"export controls"']))
    if of_results({"what": what, "kind": kind}):
        if fund:
            return f"{symbol} holdings earnings"
        period = checkpoints.fiscal_period(opened)
        if not period:
            return f"{company} quarterly results"
        return f'{company} ("{ORDINALS[int(period[-1]) - 1]} quarter" OR {period[-2:]}) results'
    own = naming(((symbol, name),))
    if what.isascii() and open_what.strip():  # written in English already
        said = " ".join(open_what.split()[:6])
        return said if own.search(said) else f"{company} {said}"
    proper, subjects = _proper(open_what, own), _translated(what, SUBJECTS)
    happened = _translated(what, HAPPENINGS)
    if not (proper or subjects or happened) and not question.isascii():
        proper, subjects = _proper(open_question, own), _translated(question, SUBJECTS)
    if kind == "court":
        happened = ["injunction", "ruling", "judge"]
    elif not happened and (subjects or proper == ["AI"]):
        happened = _translated(question, HAPPENINGS)
    if "AI training" in subjects:
        proper = [w for w in proper if w != "AI"]
    about = [*proper, *subjects][:2]
    if case and not about:
        return f"{case} court order"
    if fund:
        asset = ASSET.search(name)
        company = asset[0].lower() if asset else "" if about else symbol
    if not (about or happened):
        return f"{company} {BY_KIND.get(kind, 'news')}"
    return " ".join(filter(None, [company, *about, _either(happened[:3]) if happened else ""]))


# Only so much of a title is read by the rules below.
READ = 300
# What a headline says has happened. No page that stands there every day says so.
SAID = re.compile(
    r"\b(?:reports?|reported|posts|posted|announce[sd]?|deliver(?:s|ed)|beats?|tops?|topped|misse[sd]|"
    r"raise[sd]?|cuts?|lowers|lowered|approve[sd]|clear(?:s|ed)|wins?|won|grant(?:s|ed)|den(?:ies|ied)|"
    r"block(?:s|ed)|reject(?:s|ed)|dismisse[sd]|rule[sd]|orders|ordered|sue[sd]|settle[sd]|confirm(?:s|ed)|"
    r"file[sd]|discloses?|disclosed|halt(?:s|ed)|suspend(?:s|ed)|resume[sd]?|recall(?:s|ed)|acquire[sd]?|"
    r"buys|bought|sells|sold|agree[sd]?|sign(?:s|ed)|complete[sd]|launche[sd]|unveil(?:s|ed)|priced|"
    r"impose[sd]|sanction(?:s|ed)|bans|banned|expand(?:s|ed)|tighten(?:s|ed)|ease[sd]|warn(?:s|ed)|"
    r"sees|saw|says|said|holds|held|keeps|kept|hikes|hiked|revise[sd]|restate[sd]|delay(?:s|ed)|"
    r"disrupt(?:s|ed)|rises?|rose|falls?|fell|jump(?:s|ed)|drop(?:s|ped)|climb(?:s|ed)|gain(?:s|ed)|"
    r"slip(?:s|ped)|slide[s]?|slid|surge[sd]|soar(?:s|ed)|plunge[sd]|sinks?|sank|tumble[sd]|hits?|"
    r"accelerate[sd]|slow(?:s|ed)|cool(?:s|ed))\b|\d\s?(?:%|percent\b|per cent\b)",
    re.I,
)
# Pages that stand there every day. A search brings them back with a fresh date. Each of these has to be
# the whole title: a report may well have some of the same words.
NAME = r"(?:(?:call|put|[A-Z0-9(&])[\w.,:&()'’/-]*\s+)"
AND = r"(?:\s*[,&|/–-]\s*(?:and\s+)?|\s+(?:and\s+)?)"
OF_A_STOCK = (
    r"(?:stock|shares?|prices?|quotes?|news|headlines|latest|history|historical|data|charts?|live|"
    r"real[- ]time|today|forecasts?|predictions?|targets?|overview|analysis|profile|financials|statistics|"
    r"dividends?|earnings|summary|key|market|cap)"
)
OF_A_SITE = (
    r"(?:stocks?|markets?|live|quotes?|social|community|discussions?|news|headlines|breaking|latest|"
    r"rankings?|earnings|business|financ(?:e|ial)|economy|economic|world|international|global|u\.?s\.?|"
    r"politics|weather|sports?|opinion|tech(?:nology)?|company|investing|personal|today|data|prices?|"
    r"charts?|views|videos?|analysis|crypto(?:currency)?)"
)
READING = r"how (?:to (?:read|calculate|use|interpret|trade)(?: (?:it|them))?|it works|it['’]s calculated)"
WHEN = (
    r"(?:for|of|the|this|next|week|month|today|tomorrow|upcoming|dates|u\.?s\.?|stocks?|companies|"
    r"20\d\d|\d{1,2}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|(?:mon|tues|wednes|thurs|fri)day)"
)
STANDING = (
    # a stock's own page
    re.compile(
        r"(?=.*(?i:\b(?:stock|share|live|real[- ]time) (?:price|quote|chart)s?\b|\bstock forecast|"
        r"\bhistorical (?:prices|data|quotes)\b|\b(?:price|dividend) history\b|\blatest (?:stock )?news\b))"
        rf"{NAME}{{0,7}}(?i:{OF_A_STOCK}(?:{AND}{OF_A_STOCK})*)\W*"
    ),
    # the front page of a site
    re.compile(
        r"(?=.*(?i:\blive quotes\b|\bheadlines\b|\b(?:breaking|latest) (?:\w+ )?news\b|\bmarket news,))"
        rf"(?:[\w.' ]{{1,30}}\s*[|:–-]\s*)?(?i:{OF_A_SITE}(?:{AND}{OF_A_SITE})*)\W*"
    ),
    # calendars
    re.compile(
        rf"{NAME}{{0,3}}(?i:(?:earnings|economic|dividends?|ipo|fomc|results)"
        rf"(?: (?:releases?|meetings?|reports?|events?|data))? calendar(?:[\s:|,–-]+{WHEN})*)\W*"
    ),
    # pages that explain a term
    re.compile(
        rf"{NAME}{{0,7}}(?i:(?:the )?(?:meaning|definition)"
        rf"(?:{AND}(?:meaning|definition|formula|examples?|types|uses|importance|explained|{READING}))*)\W*"
    ),
    re.compile(
        r"(?i:what (?:is|are) (?:the |an? )?(?:[\w'’()&/-]+ ){0,6}[\w'’()&/-]+\?\s*"
        rf"(?:definition|meaning|{READING})(?:{AND}(?:meaning|definition|formula|examples?|{READING}))*)\W*"
    ),
    re.compile(r"(?i:what is an? (?:[\w'’-]+ ){0,2}[\w'’-]+)(?: \([A-Z]{2,6}\))?\?"),
    re.compile(r"(?i:what (?:is|are) (?:the )?(?:[\w'’-]+ ){1,6})\([A-Z]{2,6}\)\?"),
)
PAGES = re.compile(
    r"(?:/[a-z-]+)*/[a-z-]*calendar/?|"
    r"(?:/[a-z]{2}(?:-[a-z]{2})?)?/(?:quotes?|symbols?|stocks?)/[a-z0-9.:-]{1,12}/?|"
    r"(?:/[a-z-]+)*/(?:terms|glossary|dictionary)/.*",
    re.I,
)


def _letters(text: str) -> str:
    return re.sub(r"\W", "", text).casefold()


def _without_site(title: str, publisher: str) -> str:
    """A page's title without the name of its site at the end."""
    site = set(re.findall(r"\w+", publisher.casefold()))
    for mark in re.finditer(r"\s+[|–—-]\s+", title):
        after = set(re.findall(r"\w+", title[mark.end() :].casefold()))
        if after and after <= site:
            return title[: mark.start()]
    return title


def standing(title: str, publisher: str = "", path: str = "", *, own=False, named=False) -> bool:
    """Whether a page is certainly a front page, a quote page, a calendar or an explanation of a term.
    ``own``: its title has a word of the event's own. ``named``: it names the company, as a report under
    an address like that of a quote page does. ``path``: of its address, which is never enough for a
    front page, since a report may be found there."""
    title = " ".join(title[:READ].split())
    if own or SAID.search(title):
        return False
    if publisher and _letters(title) == _letters(publisher):
        return True
    if any(page.fullmatch(t) for t in {title, _without_site(title, publisher)} for page in STANDING):
        return True
    return bool(path and not named and PAGES.fullmatch(path[:READ]))


# A headline without its companies that says how far a stock went, or what it should be worth, and then
# nothing but this. Whatever else it says may be the event.
MOVED = (
    r"(?:is |are )?(?:trading |sharply )?(?:up|down|falls?|fell|drops?|dropped|rises?|rose|gains?|gained|"
    r"jumps?|jumped|slides?|slid|slips?|slipped|climbs?|climbed|dips?|dipped|plunges?|plunged|soars?|"
    r"soared|surges?|surged|tumbles?|tumbled|sinks?|sank|gaps? (?:up|down))(?: by| to)? \$?\d[\d.,]*%?"
)
WORTH = r"(?:(?:is|are|looks?|still) )*(?:over|under|fairly )valued"
IDLE = (
    r"today|now|here['’]s why|(?:is it )?time to (?:buy|sell)|should (?:you|investors) (?:buy|sell)|"
    r"on (?:mon|tues|wednes|thurs|fri)day|in (?:premarket|after-hours|early|late)(?: trading)?|this week"
)
REMARK = re.compile(
    rf"(?:\W|\b(?:corp|inc|co|ltd|plc|corporation|company|stock|shares|price)\b)*"
    rf"(?:{MOVED}(?:\W+(?:but |and )?{WORTH})?|{WORTH})(?:\W+(?:{IDLE}))*\W*",
    re.I,
)


def price_remark(title: str, companies: re.Pattern[str], publisher: str = "") -> bool:
    """Whether a headline says how a stock went and, but for the name of one of these companies, nothing
    else."""
    title = _without_site(" ".join(title[:READ].split()), publisher)
    alone = re.sub(r"\(\s*(?:[A-Z]+:)?\s*\)", " ", companies.sub(" ", title))
    return bool(REMARK.fullmatch(alone))


REACHED = re.compile(
    r"(?:第.档|买入|卖出|加仓|减仓|止盈|止损|股价|均线).{0,6}"
    r"(?:到达|触及|达到|到价|跌破|突破|站上|回到)"
)
# All that an event may say and still be only a price: levels, trades, times and words that join them.
# The longer wording stands before one it contains. A target price may be an analyst's, which is news.
PRICE_WORDS = re.compile(
    r"第[一二三四五六七八九十\d]+档|收盘价|开盘价|交易日|支撑位|阻力位|压力位|暂停买入|长期全退|"
    r"档位|区间|价位|价格|股价|报价|现价|限价|核价|均线|美元|"
    r"买入|卖出|加仓|减仓|建仓|清仓|补仓|止盈|止损|成交|"
    r"到达|触及|达到|到价|跌破|跌至|跌到|突破|站上|站稳|回到|回落|回升|涨至|涨到|升至|"
    r"高于|低于|大于|小于|等于|超过|以上|以下|严格|"
    r"美东|盘中|盘前|盘后|开盘|收盘|首次|再次|下一|每个|正常|系统|有效|触发|判定|继续|等待|看到|"
    r"已经|是否|仍然|要求|(?<![A-Za-z])e\d+\.[a-z](?![A-Za-z])|"
    r"[日由从起仅在仍且未才不的了与和及或至到时后前若则为]"
)


def with_case(query: str, case: str) -> str:
    """The same query for reports that give the number of the case in the company's place."""
    if case in query:
        return query
    first, _, rest = query.partition('" ' if query.startswith('"') else " ")
    if query.startswith("(") or not rest:
        return f"{case} court order"
    return f"({case} OR {first}{'"' if first.startswith('"') else ''}) {rest}"


def price_alone(point: dict, symbol: str = "", name: str = "") -> bool:
    """Whether an event is only that the stock gets to a price. No report settles that. A single word
    that may stand for anything else keeps the monitor, since ending it is for good. So does a query
    that the plan writer gave."""
    if [*str(point.get("discovery") or "").split("|", 2), "", ""][2]:
        return False
    text = checkpoints.criteria(point)
    if symbol:
        text = naming(((symbol, name),)).sub(" ", text)
        text = re.sub(checkpoints.ISSUERS.get(symbol, r"(?!)"), " ", text)
    return bool(
        not checkpoints.kind(point)
        and REACHED.search(point.get("what") or "")
        and re.search(r"报价|股价|现价|收盘价", point.get("question") or "")
        and not re.search(r"[^\W\d_]", PRICE_WORDS.sub(" ", text))
    )
