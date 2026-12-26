"""Localize only reviewed display prose. The source archive and IDs never change."""

from __future__ import annotations

import calendar
import hashlib
import re
import unicodedata
from collections import Counter
from decimal import Decimal

HAN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f]")
MARK = re.compile(r"\[(?:[nr]\d+|d:[a-z_]+)\]")
MASK = "〔个人信息已隐藏〕"
HIDDEN = "[Private details withheld]"
POLICY = "qp-en-2:qwen4-35b-a3b-q4-k-m"
NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
# A unit can be shared by both ends of a range. Format each quantity separately.
AMOUNT = re.compile(
    rf"({NUMBER})\s*(万亿|千亿|百亿|十亿|亿|千万|百万|十万|万)(?!一)(美元|美金|元人民币|人民币|港元|港币|欧元|日元|元)?"
)
SCALE = {"万亿": 12, "千亿": 11, "百亿": 10, "十亿": 9, "亿": 8, "千万": 7, "百万": 6, "十万": 5, "万": 4}
CURRENCY = {
    "美元": "$",
    "美金": "$",
    "人民币": "RMB ",
    "元人民币": "RMB ",
    "港元": "HK$",
    "港币": "HK$",
    "欧元": "€",
    "日元": "JPY ",
    "元": "CNY ",
}
DATE = re.compile(
    r"(?<!\d)(?:(\d{4})年\s*)?(1[0-2]|0?[1-9])\s*月(?!度)(?:\s*(3[01]|[12]\d|0?[1-9])(?:日|号))?"
)
# Do not confuse a trailing currency name, a quarter, or a bond's maturity
# with permission to change the figure that precedes it.
RANGE = re.compile(rf"({NUMBER})(\s*[至到–—~～-]\s*)({NUMBER})\s*(万亿|千亿|百亿|十亿|亿|千万|百万|十万|万)")
UNITS = ((12, "trillion"), (9, "billion"), (6, "million"), (3, "thousand"), (0, ""))
SPLIT = re.compile(r"(?<=[。！？；])(?!(?:[’”』】」]))|(?<=[。！？；][’”』】」])|(?<=[.!?;])(?=\s)")
CUT = re.compile(r"(?<=[，、,：:])(?<!\d,)(?!\d)|(?<=\s)")
BRACKET = re.compile(r"\[(?:[rn]\d+|d:[a-z_]+)\]|\[Private details withheld\]")


def _scale(match: re.Match) -> str:
    digits, scale = match.group(1, 2)
    currency = match[3] if match.re.groups == 3 else None
    value = Decimal(digits.replace(",", "")).scaleb(SCALE[scale])
    exponent, word = next((n, w) for n, w in UNITS if value >= 10**n or not n)
    num = format(value.scaleb(-exponent), "f")
    if "." in num:
        num = num.rstrip("0").rstrip(".")
    unit = " " + word if word else ""
    return f" {CURRENCY.get(currency, '')}{num}{unit} "


def _date(match: re.Match) -> str:
    year, month, day = match.groups()
    result = calendar.month_name[int(month)]
    if day:
        result += " " + str(int(day))
    if year:
        result += (", " if day else " ") + year
    return f" {result} "


def prepare(s: str) -> str:
    """Convert Chinese magnitude units deterministically, before model inference."""
    s = s.replace(MASK, HIDDEN).replace("萬", "万").replace("億", "亿")
    s = s.translate(str.maketrans("０１２３４５６７８９％＋－．", "0123456789%+-."))
    s = DATE.sub(_date, s)
    s = re.sub(rf"({NUMBER})\s*多(万亿|亿|千万|百万|万)(美元|美金|欧元|元|港元)", r"超过\1\2\3", s)
    s = RANGE.sub(r"\1\4\2\3\4", s)
    s = AMOUNT.sub(_scale, s)
    s = re.sub(rf"({NUMBER})\s*(美元|美金)", r" $\1 ", s)
    s = re.sub(r"(\d{4})年(?=\D|$)", r" \1 ", s)
    return re.sub(r"[ \t]+", " ", s).strip()


CALENDAR_BLOCK = re.compile(
    r"\b(?:"
    + "|".join([*tuple(calendar.month_name)[1:], *tuple(calendar.month_abbr)[1:], "Sept"])
    + r")\.?\s+(?:\d{1,2}(?:st|nd|rd|th)?(?:,\s*|\s+)(?:19|20)\d\d|\d{1,4})\b"
    r"|\b(?:U\.S|U\.K|Mr|Ms|Mrs|Dr|Prof|Rep|Sen|Gov|approx|vs|e\.g|i\.e)\.\s+"
    rf"|(?:US\$|€|£|\$)?{NUMBER}\s+(?:thousand|million|billion|trillion)\b"
    r"|(?:\d{4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*[日号]"
    r"|\[[rn]\d+\]|\[d:[a-z_]+\]|\[Private details withheld\]"
)


def chunks(s: str, limit: int = 210):
    """Cut at real sentence boundaries without separating a date, amount or reference."""
    if len(s) <= limit:
        if s:
            yield s
        return
    mask = CALENDAR_BLOCK.sub(lambda m: "_" * len(m[0]), s)
    start = previous = 0
    for end in [m.start() for m in SPLIT.finditer(mask)] + [len(s)]:
        if end - start > limit and previous > start:
            yield s[start:previous]
            start = previous
        previous = end
        while end - start > limit:
            edge = start + limit
            cuts = [m.start() for m in CUT.finditer(mask, start + 1, edge)]
            if cuts and cuts[-1] > start + limit // 3:
                point = cuts[-1]
            else:
                near = HAN.search(mask, edge - 1, end)
                if not near:
                    break
                point = near.start()
            if point <= start:
                break
            yield s[start:point]
            start = point
    if start < len(s):
        yield s[start:]


def identity(text: str, lang: str = "en") -> str:
    if lang not in ("en", "zh"):
        raise ValueError("unexpected language")
    return hashlib.sha256((POLICY.replace("-en-", f"-{lang}-") + "\n" + text).encode()).hexdigest()


WORD = re.compile(r"(?i)(?<![a-z])[a-z]{2,}(?:[-'][a-z]+)?")
SCALE_WORD = r"(?:thousand|million|billion|trillion)"
FIGURE = re.compile(rf"({NUMBER})(?:\s*({SCALE_WORD})(?![a-z]))?(\s*%)?", re.I)
UNTRUSTED = re.compile(
    r'^\s*(?:\[\s*)?\{\s*["\x27]|```|'
    r"</?[a-z][^<>\n]*>|\[(?:date|time|name|amount|number|price|url|insert [^]]+)\]|"
    r"<\||\|>|⟦|⟧|</?text>|\[X\d+\]|(?:^|\n)\s*(?:Translation\s*:|English translation|Here(?:'s| is) the |"
    r"中文翻译[:：]|以下是翻译|As an AI|I cannot (?:help|provide|translate))|\b(?:placeholder|ZXQP\d+)\b",
    re.I,
)
PERSON = re.compile(
    r"\b(?:my|our|your|the reader['’]s|the user's|the account's) "
    r"(?:net worth|portfolio|holdings?|trades?|orders?|position|profit|loss|puts?|calls?|"
    r"account|cost basis|fills?)"
    r"|\b(?:you|I|we) (?:bought|sold|paid|acquired|closed|exercised|covered|hold|own|have already|"
    r"are holding|currently have|used to own|already own|had held|were assigned)\b",
    re.I,
)
LINK = re.compile(r"https?://[a-zA-Z0-9_./:%~#?@=+,&-]+")
MONTH_NAMES = tuple(calendar.month_name)[1:]
MONTH = re.compile(r"\b(" + "|".join(MONTH_NAMES) + r")\b")
NO = re.compile(
    r"\b(?:avoid|not|no|without|neither|never|don't|do not|refrain|hold off|unchanged|only|against|cannot|"
    r"wait|skip|resist|stay out|stand aside|defer|isn’t|isn't|don't|don’t)\b",
    re.I,
)
NEGATIVE = re.compile(
    r"(?<!加)不加仓|不增持|不再加仓|禁止加仓|不追涨?|不追高|不自动卖|不直接卖|先不买|不要买|不要卖|暂不买入|暂不开仓"
)
HOLDER = re.compile(r"未持有者|未持股者|没持有者|没有持仓的人|尚未持有者|空仓者")
FLAT = re.compile(
    r"non[- ]?(?:holders?|owners?|investors?)|(?:without|lack|yet to|no current|no existing|with no|"
    r"not(?: currently)? (?:yet |already )?(?=hold|own|invested)|"
    r"(?:don't|don’t|do not) (?:currently )?(?=own|hold|have))"
    r".{0,36}\b(?:hold|holding|own|stake|position|shares|stock|bought|invested)|"
    r"on the sidelines|prospective (?:buyers|investors)|new investors|uninvested|yet to buy",
    re.I,
)
NAME = {
    "英伟达": r"\b(?:nvidia|nvda)\b",
    "特斯拉": r"\b(?:tesla|tsla)\b",
    "黄仁勋": r"\b(?:jensen|huang)\b",
    "马斯克": r"\b(?:elon|musk)\b",
    "苹果": r"\b(?:apple|aapl)\b",
}
# Preserve the source and its attribution even when two names are often confused.
# Use a canonical name as a hint during inference. The renderer independently
# checks the original text rather than trusting the hint or a cached result.
NAMES = {
    "《财富》": ("Fortune", r"Fortune"),
    "财富杂志": ("Fortune", r"Fortune"),
    "福布斯": ("Forbes", r"Forbes"),
    "纽约时报": ("The New York Times", r"New York Times|NYT"),
    "华尔街日报": ("The Wall Street Journal", r"Wall Street Journal|WSJ"),
    "金融时报": ("Financial Times", r"Financial Times|FT"),
    "日经亚洲": ("Nikkei Asia", r"Nikkei Asia"),
    "巴伦周刊": ("Barron's", r"Barron['’]?s"),
    "路透社": ("Reuters", "Reuters"),
    "路透": ("Reuters", "Reuters"),
    "彭博": ("Bloomberg", "Bloomberg"),
    "华尔街见闻": ("Wallstreetcn", r"Wallstreetcn|Wall Street CN"),
    "财联社": ("Cailian Press", r"Cailian|CLS"),
    "美联社": ("Associated Press", r"Associated Press|AP"),
    "雅虎财经": ("Yahoo Finance", "Yahoo"),
    "美国商务部长": ("U.S. Commerce Secretary", r"Commerce"),
    "商务部长": ("Commerce Secretary", r"Commerce|Trade Minister|Minister of Trade"),
    "商务部": ("Commerce Department", r"Commerce|BIS|MOFCOM"),
    "美国司法部长": ("U.S. Attorney General", r"Attorney General|AG"),
    "美国司法部": ("U.S. Department of Justice", r"Justice|DOJ"),
    "黄仁勋": ("Jensen Huang", r"Jensen|Huang"),
    **{
        first + dot + "伍德": ("Cathie Wood", "Cathie Wood")
        for first in ("凯西", "凯茜", "凱西", "凱茜")
        for dot in ("", "·", "•")
    },
    "艾斯曼": ("Eisman", "Eisman"),
    "杨立昆": ("Yann LeCun", "LeCun"),
    "芯片安全法案": ("Chip Security Act", "Chip Security Act"),
    "卢特尼克": ("Lutnick", "Lutnick"),
    "贝森特": ("Bessent", "Bessent"),
    "布克": ("Booker", "Booker"),
    "特朗普": ("Trump", "Trump"),
    "美联储": ("Federal Reserve", r"Fed(?:eral Reserve)?|FOMC"),
    "富国银行": ("Wells Fargo", r"Wells Fargo|WFC"),
    "花旗": ("Citi", r"Citi(?:bank|group)?|Citicorp"),
    "美银": ("Bank of America", r"BofA|Bank of America|BAC|Merrill"),
    "杰富瑞": ("Jefferies", r"Jefferies"),
    "伯恩斯坦": ("Bernstein", r"Bernstein"),
    "高盛": ("Goldman Sachs", r"Goldman|GS"),
    "摩根大通": ("JPMorgan", r"J\.?\s*P\.?\s*Morgan(?: Chase)?|JPM"),
    "摩根士丹利": ("Morgan Stanley", r"Morgan Stanley|MS"),
    "台积电": ("TSMC", r"TSMC?|Taiwan Semiconductor"),
    "美光科技": ("Micron Technology", r"Micron|MU"),
    "美光": ("Micron", r"Micron|MU"),
    "英特尔": ("Intel", r"Intel|INTC"),
    "微软": ("Microsoft", r"Microsoft|MSFT"),
    "亚马逊": ("Amazon", r"Amazon|AMZN"),
    "谷歌": ("Google", r"Google|Alphabet|GOOG[L]?"),
    "博通": ("Broadcom", r"Broadcom|AVGO"),
    "甲骨文": ("Oracle", r"Oracle|ORCL"),
}
NAMED = re.compile("|".join(map(re.escape, sorted(NAMES, key=len, reverse=True))))
EN_NAMES = {s: re.compile(r"\b(?:" + name + r")\b", re.I) for s, (_, name) in NAMES.items()}
# Match full names in wire copy. Keep tickers, display brands and accepted
# transliterations intact. A translated title must retain its attribution.
CHINESE_NAMES = {
    "JPMorgan": ("摩根大通", r"J\.?\s*P\.?\s*Morgan(?: Chase)?", "小摩|JPM"),
    "Morgan Stanley": ("摩根士丹利", "Morgan Stanley", "摩根史丹利|大摩"),
    "Wells Fargo": ("富国银行", "Wells Fargo", "富国|富國|WFC"),
    "Citi": ("花旗", r"Citi(?:bank)?", "花旗"),
    "Jefferies": ("杰富瑞", "Jefferies", "杰弗里斯|杰弗瑞|杰富利|傑富瑞"),
    "Bernstein": ("伯恩斯坦", "Bernstein", "伯恩斯坦|伯恩斯汀"),
    "Booker": ("布克", "Booker", "布克"),
    "Bessent": ("贝森特", "Bessent", "贝森特|贝森特尔|貝森特"),
    "Lutnick": ("卢特尼克", "Lutnick", "鲁特尼克|盧特尼克|卢特尼克"),
    "Commerce Secretary": ("商务部长", "Commerce Secretary", "商务部部长|商務部長|商務部部長|美商务部长"),
    "Federal Reserve": ("美联储", "Federal Reserve", "联储|聯儲|联邦储备|Fed"),
    "Citigroup": ("花旗集团", "Citigroup", "花旗"),
    "Goldman Sachs": ("高盛", "Goldman Sachs", "Goldman"),
    "Bank of America": ("美国银行", "Bank of America", "美银|BofA|BAC"),
    "Wall Street Journal": ("华尔街日报", "Wall Street Journal", "WSJ"),
    "Bloomberg": ("彭博社", "Bloomberg", "彭博"),
    "Reuters": ("路透社", "Reuters", "路透"),
    "Associated Press": ("美联社", "Associated Press", "美联社"),
    "Financial Times": ("金融时报", "Financial Times", "金融時報"),
    "New York Times": ("纽约时报", "New York Times", "纽约时报|NYT"),
    "Nikkei Asia": ("日经亚洲", "Nikkei Asia", "日经"),
    "Jensen Huang": ("黄仁勋", "Jensen Huang", "黄仁勋|黃仁勳|Huang"),
    "Cathie Wood": ("凯茜·伍德", "Cathie Wood", r"[凯凱][茜西][·•]?伍德|木头姐"),
    "Kratos": ("Kratos", "Kratos", "克雷托斯|克瑞托斯|克拉托斯"),
    "Elon Musk": ("埃隆·马斯克", "Elon Musk", "马斯克|Musk"),
    "NVIDIA": ("英伟达", "Nvidia", "NVDA|辉达"),
    "Apple": ("苹果", "Apple", "AAPL"),
    "Tesla": ("特斯拉", "Tesla", "TSLA"),
    "Micron": ("美光", r"Micron(?: Technology)?", "美光|MU"),
    "Intel": ("英特尔", "Intel", "INTC"),
    "Microsoft": ("微软", "Microsoft", "MSFT"),
    "Google": ("谷歌", "Google", "Alphabet|GOOG[L]?"),
    "Amazon": ("亚马逊", "Amazon", "AMZN"),
    "Broadcom": ("博通", "Broadcom", "AVGO"),
    "OpenAI": ("OpenAI", "OpenAI", r"Open AI"),
    "SpaceX": ("SpaceX", "SpaceX", "太空探索|SPCX"),
}
WIRE_NAMES = re.compile(
    r"\b(?:" + "|".join(f"(?P<n{i}>{a})" for i, (_, a, _) in enumerate(CHINESE_NAMES.values())) + r")\b",
    re.I,
)
WIRE_GLOSSARY = tuple(entry[0] for entry in CHINESE_NAMES.values())
WIRE_CHECK = tuple(
    re.compile(f"(?:{name}|{local}|{alias}|{pattern})", re.I)
    for name, (local, pattern, alias) in CHINESE_NAMES.items()
)


def to_chinese(match: re.Match) -> str:
    return WIRE_GLOSSARY[match.lastindex - 1]


# These phrases need an actual reference to the options contract. A general
# bullish view is not a call contract, and a put is never a call.
OPTION_KIND = {
    re.compile(r"看涨(?:期权|持仓|墙|价差|集中位|未平仓)|短期看涨(?:（|要花)"): re.compile(
        r"\bcalls?\b", re.I
    ),
    re.compile(r"看跌(?:期权|持仓集中|持仓最|集中位|墙|价差|未平仓)"): re.compile(r"\bputs?\b", re.I),
}
HOLDING_WHILE_FLAT = re.compile(
    r"\bnon[- ]?(?:holders?|owners?|investors?)\s+(?:(?:should|can|may|could|must|still|continue to)\s+)*"
    r"(?:hold\b(?! (?:off|back|fire))|(?:keep|retain|maintain) (?:their |the )?(?:positions?|shares))",
    re.I,
)
RESERVED = re.compile(r"(?:api[_-]?key|bearer|secret|password)\s*[:=： ]", re.I)
CHINESE_UNITS = re.compile(rf"({NUMBER})\s*(万亿|千亿|百亿|十亿|亿|千万|百万|十万|万)(?!一)")
DATE_EN = re.compile(
    r"\b("
    + "|".join([*MONTH_NAMES, *tuple(calendar.month_abbr)[1:], "Sept"])
    + r")\.?\s+([1-9]|[12]\d|3[01])(?:st|nd|rd|th)?\b(?:,?\s+((?:19|20)\d\d))?"
)
# Short scales need a currency or an unambiguous count. Preserve product names.
COUNT_SCALE = rf"(?:[KMB]|\s+(?i:{SCALE_WORD}))"
SHORT_COUNT = re.compile(
    rf"(?<![\w.$€£,])(?:({NUMBER})({COUNT_SCALE})?(\s*(?:[-–—]|(?i:to)\s+)\s*))?"
    rf"({NUMBER})({COUNT_SCALE})(?=\s+(?i:cars|vehicles|deliveries|subscribers|users|units)\b)"
)
SHORT_UNIT = {
    "k": "thousand",
    "m": "million",
    "mm": "million",
    "mn": "million",
    "b": "billion",
    "bn": "billion",
    "t": "trillion",
    "tn": "trillion",
}
CASH_PREFIX = {
    "$": "美元",
    "US$": "美元",
    "USD": "美元",
    "€": "欧元",
    "£": "英镑",
    "HK$": "港元",
    "C$": "加元",
    "CA$": "加元",
    "A$": "澳元",
    "AU$": "澳元",
    "NT$": "新台币",
    "NZ$": "新西兰元",
    "S$": "新加坡元",
}
SHORT_CASH = re.compile(
    rf"((?<![A-Za-z])(?:US|HK|CA|A|AU|NZ|S|NT|C)\$|USD\b|\$|€|£)\s*({NUMBER})\s*"
    r"(mm|mn|bn|tn|k|m|b|t)(?![a-z0-9])",
    re.I,
)
CASH_EN = re.compile(
    rf"(?:(\b(?:US|HK|CA|A|AU|NZ|S|NT|C)\$|USD\b|\$|€|£)\s*)?"
    rf"({NUMBER})(?:\s+({SCALE_WORD})(?![a-z]))?",
    re.I,
)
TICKER = re.compile(
    r"\$([^$\n]{0,72}\([A-Za-z0-9.-]{1,20}\.(?:US|SH|SZ|HK|JP|KR|SG|AU|DE|UK)\)|[A-Za-z0-9.-]{1,20}\.(?:US|SH|SZ|HK|JP|KR|SG|AU|DE|UK))\$"
    r"|(?<![A-Z])\$(?=[A-Z]{1,6}(?![A-Za-z0-9]))"
)


def _expand(m: re.Match) -> str:
    return f"{m[1]} {m[2]} {SHORT_UNIT[m[3].lower()]}"


def _count(m: re.Match) -> str:
    """Spell out the scale on both ends before converting the range to Chinese units."""
    low, first, joiner, high, last = m.groups()

    def scale(word: str) -> str:
        word = word.strip().lower()
        return SHORT_UNIT.get(word, word)

    start = ""
    if low:
        # A change from 500 to 2M is not a shared-unit range. Never scale
        # a model number, a separately formatted count or a bare starting value.
        change = joiner.strip().lower() == "to"
        label = re.search(
            r"\b(?:model|iphone|series|version|gen|windows|playstation|no\.)\s+$", m.string[: m.start()], re.I
        )
        # A spaced dash can separate a product, ranking or date from a figure.
        # Share an omitted unit only in a compact, ascending range.
        share = (
            joiner in ("-", "–", "—")
            and not label
            and "," not in low
            and Decimal(low) <= Decimal(high.replace(",", ""))
        )
        start = f"{low} {scale(first or last)}" if first or share else low
        start += joiner if change or not (first or share) else "–"
    return f"{start}{high} {scale(last)}"


def _day_zh(m: re.Match) -> str:
    month, day, year = m.groups()
    i = tuple(calendar.month_abbr).index(month[:3])
    return (year + "年" if year else "") + f"{i}月{day}日"


def _unit_zh(m: re.Match) -> str:
    sign, n, unit = m.groups()
    if not sign and not unit:
        return m[0]
    if unit:
        total = Decimal(n.replace(",", "")).scaleb({w: x for x, w in UNITS}[unit.lower()])
        n = format(total, "f")
        if "." in n:
            n = n.rstrip("0").rstrip(".")
        for magnitude, label in ((12, "万亿"), (8, "亿"), (4, "万")):
            if total >= 10**magnitude:
                n = format(total.scaleb(-magnitude), "f")
                if "." in n:
                    n = n.rstrip("0").rstrip(".")
                n += label
                break
    return n + CASH_PREFIX.get((sign or "").upper(), "")


# A title-cased modal in a wire headline is not a calendar token. Feed it
# to the translator as a word, so it is never locked into a date placeholder.
MAY_DATE = re.compile(
    r"\b(?:in|by|from|since|through|until|for|before|after|during|of|last|early|mid|late|this|next)[ -]$",
    re.I,
)
MONTH_CONTEXT = re.compile(
    r"\s+(?:[12]\d{3}|quarter|peak|high|low|earnings|IPO|proxy|CPI|data|sales|results|meeting)\b", re.I
)
MONTH_AND_YEAR = re.compile(r"\b(" + "|".join(MONTH_NAMES) + r")\s+((?:19|20)\d\d)\b")


def _month_zh(m: re.Match) -> str:
    name = m[1]
    before, after = m.string[max(0, m.start() - 16) : m.start()], m.string[m.end() : m.end() + 20]
    if name == "May" and not (MAY_DATE.search(before) or MONTH_CONTEXT.match(after)):
        if re.match(r"""\s+[“‘"']?[A-Za-z]""", after) and not re.match(
            r"\s+(?:and|or|to|for|through)\b", after, re.I
        ):
            return "may"
    if name == "March" and re.match(r"\s+(?:higher|lower|ahead|on|toward|past)\b", after, re.I):
        return "march"
    return f"{MONTH_WORDS[name]}月"


def _calendar_zh(text: str) -> str:
    # Preserve hyperlinks literally and resolve complete dates before loose months.
    parts = re.split(f"({LINK.pattern})", text)
    for i in range(0, len(parts), 2):
        value = DATE_EN.sub(_day_zh, parts[i])
        value = MONTH_AND_YEAR.sub(lambda m: f"{m[2]}年{MONTH_WORDS[m[1]]}月", value)
        parts[i] = MONTH.sub(_month_zh, value)
    return "".join(parts)


def prepare_zh(text: str) -> str:
    """Translate written dates and amounts before protecting them as literals."""
    text = re.sub(r"([€$£])\.(?=[0-9])", r"\g<1>0.", text)
    text = re.sub(
        r"(?<=\d)\s+(bln|mln)\b",
        lambda m: " billion" if m[1].lower() == "bln" else " million",
        text,
        flags=re.I,
    )
    text = re.sub(r"\b(\d+)\s*(am|pm)-(?=\d+\s*(?:am|pm)\b)", r"\1 \2–", text, flags=re.I)
    text = re.sub(r"(?<=\d)%-(?=\d)", "%–", text)
    text = re.sub(r"\bsub-(?=[$€£]\d)", "below ", text, flags=re.I)
    text = re.sub(r"(?<=-to)-(?=\d)", " ", text)
    text = re.sub(r"(\d+)-billion-parameter\b", r"\1 billion parameter", text)
    text = re.sub(r"\b(\d),(\d) billones de dólares\b", r"$\1.\2 trillion", text)
    text = re.sub(
        r"(?i)\b(\d+) millionth (vehicle|car)\b", lambda m: f"{int(m[1]) * 1000000:,}th {m[2]}", text
    )
    text = SHORT_COUNT.sub(_count, _calendar_zh(text))
    return CASH_EN.sub(_unit_zh, SHORT_CASH.sub(_expand, text))


# Quarters are often written with Chinese numerals or English ordinals.
# Treat the quarter as a unit. An unrelated price of four cannot stand for Q4.
QUARTERS = ("first", "second", "third", "fourth")
CALENDAR_QUARTER = re.compile(
    r"(?<![上下来前近多连续去本后这那某同每哪另一该])(?:第|(?=[一二三四1-4](?:财|財|季度|季[报末因的與与净利收业销財库])))([一二三四1-4])(?:[财財]?季(?:度|报|末)?)(?!度中有)"
    r"|(?<![A-Za-z])Q([1-4])(?!\d)|(?<!\d)([1-4])Q(?![a-z])"
    r"|\b(first|second|third|fourth)[ -](?:fiscal )?quarter\b(?!-point| point| percentage|[- ]of a point)"
    r"|\b([1-4])(?:st|nd|rd|th)[ -](?:fiscal )?quarter\b(?!-point| point| percentage)",
    re.I,
)
COMPARABLE = rf"(?:[+-]?{NUMBER}(?:万亿|亿|万)?(?:美元|欧元|英镑|%|％)?)"
PREVIOUS = re.compile(rf"({COMPARABLE})\s*,?\s+(up|down)\s+from\s+({COMPARABLE})(?![0-9.]\d)", re.I)
CURRENCY_MARKS = re.compile(
    r"(?:US\$|\$|(?<![A-Za-z])USD\b|\bdollars?\b|美元|€|\bEUR\b|\beuros?\b|欧元(?!区|區)|£|\bGBP\b|英镑)",
    re.I,
)


def _quarter(m: re.Match) -> str:
    term = next(i for i in m.groups() if i)
    if term in "一二三四":
        n = "一二三四".index(term) + 1
    elif term.isdigit():
        n = int(term)
    else:
        n = QUARTERS.index(term.lower()) + 1
    return f" QUARTER_{n} "


def _comparisons_match(source: str, target: str) -> bool:
    """For 'x, up/down from y', y is the base, never the new reading."""
    compact = re.sub(r"\s+", "", target)
    for match in PREVIOUS.finditer(source):
        current, direction, previous = match.groups()
        if current == previous:
            continue
        if re.search(r"(?:升|增|降|跌|涨|落|回|长|减)(?:了|幅)?(?:到|至|为)" + re.escape(previous), compact):
            return False
        if direction.lower() == "up":
            positive, negative = "升增涨高多", "降低跌少减"
        else:
            positive, negative = "降低跌少减", "升增涨高多"
        if not re.search(f"[{positive}]", compact):
            return False
        if re.search(f"[{negative}]于(?:此前|上期|去年|当时|同期|上季度)?的?" + re.escape(previous), compact):
            return False
    return True


# A named non-US dollar must not pass validation as a US dollar. Consume
# the full name before the generic "dollars" or "$" pattern.
DOLLAR_NAMES = {
    "AUD": r"Australian dollars?|AU?\$|AUD\b|澳大利亚元|澳元|澳币",
    "CAD": r"Canadian dollars?|CA?\$|CAD\b|加拿大元|加元|加币",
    "HKD": r"Hong Kong dollars?|HK\$|HKD\b|港币|港元",
    "SGD": r"Singapore dollars?|S\$|SGD\b|新加坡元|新加坡币|新元(?!素|件)",
    "NZD": r"New Zealand dollars?|NZ\$|NZD\b|纽元|新西兰元",
    "TWD": r"(?:(?:New )?Taiwan|NT) dollars?|NT\$|TWD\b|新台币",
}
NAMED_DOLLAR = re.compile(
    r"(?<![A-Za-z])(?:" + "|".join(f"(?P<{name}>{pattern})" for name, pattern in DOLLAR_NAMES.items()) + ")",
    re.I,
)


def _money_units(text: str) -> set[str]:
    units = {m.lastgroup for m in NAMED_DOLLAR.finditer(text)}
    if units:
        text = NAMED_DOLLAR.sub(" ", text)
    text = re.sub(r"(?i)\b(?:DXY|USDX)\b", "USD", text)
    for m in CURRENCY_MARKS.finditer(text):
        name = m[0].lower()
        if name in ("€", "eur", "euro", "euros", "欧元"):
            units.add("EUR")
        elif name in ("£", "gbp", "英镑"):
            units.add("GBP")
        else:
            units.add("USD")
    return units


def quantities(text: str) -> Counter:
    """Magnitudes and percentages are attached to their number, not interchangeable."""
    result = Counter()
    value = CHINESE_UNITS.sub(_scale, BRACKET.sub("", text))
    value = value.replace("四季度中有三季", "three of four quarters")
    for m in CALENDAR_QUARTER.finditer(value):
        result[(_quarter(m), False)] += 1
    value = CALENDAR_QUARTER.sub(" ", value)
    scales = {unit: n for n, unit in UNITS}
    value = re.sub(r"(\d)\s+(million|billion|thousand|trillion)th\b", r"\1 \2", value, flags=re.I)
    value = re.sub(r"(\d)千(?=元|辆|名|美元|人|股|吨)", r"\1 thousand ", value)
    for m in FIGURE.finditer(value):
        digits, unit, pct = m.groups()
        number = Decimal(digits.replace(",", "")).scaleb(scales[(unit or "").lower()])
        result[(number, bool(pct))] += 1
    return result


# Validate familiar spelled-out quantities against numeric renderings. Do not
# infer missing units for bare numbers. 一成 equals ten percent only as a share.
TENTHS = "零一二三四五六七八九十"
TENTH = re.compile(
    r"(?:([一两二三四五六七八九])(?:到|至|[-–—])(?=[一两二三四五六七八九十]成))?"
    r"([一两二三四五六七八九十])成(?![为本熟长功果分交绩立员型品人就])"
)
TENS_EN = (
    "zero",
    "ten",
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
    "one hundred",
)
TENS_PCT = re.compile(r"\b(" + "|".join(TENS_EN) + r") (?:per cent|percent)\b", re.I)
PCT_RANGE = re.compile(r"(\d+)(?:\s+(?:to|and)\s+|\s*[-–—]\s*)(?=\d+\s*%)")
NUMERAL_QUARTER = re.compile(
    r"(?<![前近多连续去的上下本来这那某同每哪另一该])(?:第?([一二三四])|首)(?:财)?季(?=度|报|末|营收|銷售|收入|利润|业绩|净利|出货|，|。|、|\d+-[QK])"
)


def _tenth(m: re.Match) -> str:
    def pct(x: str) -> str:
        return str(TENTHS.index(x.replace("两", "二")) * 10) + "%"

    low, high = m.groups()
    return (pct(low) + "–" if low else "") + pct(high)


def written_numbers(text: str) -> str:
    """Only literal, context-bound conversions. The source itself stays intact."""
    text = re.sub(
        r"\b(?:a |one )?quarter[- ](?:percentage[- ])?point", "0.25 percentage point", text, flags=re.I
    )
    text = re.sub(r"\b(?:a |one )?half[- ](?:percentage[- ])?point", "0.5 percentage point", text, flags=re.I)
    text = re.sub(r"(?<!\d)四分之一个百分点", "0.25个百分点", text)
    text = re.sub(r"(?<!\d)半个百分点", "0.5个百分点", text)
    text = TENTH.sub(_tenth, text)
    text = TENS_PCT.sub(lambda m: str(TENS_EN.index(m[1].lower()) * 10) + "%", text)
    text = PCT_RANGE.sub(r"\1%–", text)
    return NUMERAL_QUARTER.sub(lambda m: " Q" + str(TENTHS.index(m[1] or "一")) + " ", text)


MONTH_WORDS = {calendar.month_name[n]: n for n in range(1, 13)}
MONTH_WORDS.update({calendar.month_abbr[n]: n for n in range(1, 13)})
MONTH_WORDS["Sept"] = 9
CALENDAR_WORD = re.compile(r"(?<![A-Za-z])(" + "|".join(MONTH_WORDS) + r")\.?(?![A-Za-z])")
MONTH_NUMBERS = re.compile(r"(?<!\d)(1[0-2]|0?[1-9])月")
DAY_NUMBERS = re.compile(r"(?<!\d)(1[0-2]|0?[1-9])月(3[01]|[12]\d|0?[1-9])日")


def localized_dates(source: str, target: str) -> str:
    """Account for 'Nov.' changing into '11月' only when that same month is shown."""
    remaining = Counter(int(month) for month in re.findall(r"(?<!\d)(1[0-2]|0?[1-9])月", target))
    remaining.subtract(int(month) for month in re.findall(r"(?<!\d)(1[0-2]|0?[1-9])月", source))

    def month(m: re.Match) -> str:
        n = MONTH_WORDS[m[1]]
        if remaining[n] > 0:
            remaining[n] -= 1
            return f" {n}月"
        return m[0]

    return CALENDAR_WORD.sub(month, source)


# Both spellings may legitimately appear in translation. Compare the
# converted pair as well as the original pair. Never delete unmatched numbers.
DIGITS_ZH = {"零": 0, "〇": 0, "两": 2, **{ch: n for n, ch in enumerate(TENTHS[:10])}}
NUM_CN = re.compile(
    r"(?<![一二三四五六七八九十百千万亿0-9])([零〇一两二三四五六七八九十百千]{1,8})"
    r"(?=周年|周岁|万个|万人|万美|千万|亿|次|天|年|个月|岁|周内|票|季度|个|名|轮|字|倍|人|家|项|辆|所|条|日|位|款|只|份|台|枚|家公司|兆瓦|点|座|期|场|号|段|宗|组|张|支|档|股|连|单|件|颗|代|种|笔|周报|强|部)"
)
WORD_FIGURES = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
}
WORD_CNTS = re.compile(
    r"(?<![\w-])(" + "|".join(WORD_FIGURES) + r")\b(?![ -](?:hundred|thousand|million|billion|trillion))",
    re.I,
)
MNEMONICS = {
    "首季营收": "Q1 营收",
    "第一季": " Q1 ",
    "三维": "3D",
    "十五五": "15th Five-Year",
    "全天候运营": "24/7 operations",
    "首季出货": " Q1 shipments",
    "八五折": "15% off",
    "第十届": "10th",
    "二十周年": "20th anniversary",
    "百万辆": "a million vehicles",
    "十年期": "10-year",
    "两次": "twice",
    "疫情期间": "during the pandemic",
    "新冠": "COVID-19",
    "首季收入": "Q1 收入",
    "单季营收": "one quarter 营收",
    "费半指数": "Philadelphia Semiconductor Index",
    "七巨头": "Magnificent Seven",
    "中概股": "Chinese stocks",
    "新华三": "H3C",
    "金十": "Jin10",
    "二十国集团": "G20",
    "七国集团": "G7",
    "全天候交易": "24/7 trading",
    "全天候兑": "24/7 exchange",
    "三季度": "Q3 ",
    "第三季": "Q3 ",
    "第二季": "Q2 ",
    "第四季": "Q4 ",
    "二季度": "Q2 ",
    "一季度": "Q1 ",
    "四季度": "Q4 ",
    "下半年": "H2 ",
    "上半年": "H1 ",
    "标普五百": "S&P 500",
}


def _numeral(m: re.Match) -> str:
    value = m[1]
    if all(ch in DIGITS_ZH for ch in value):
        return "".join(str(DIGITS_ZH[ch]) for ch in value)
    total = 0
    last = 0
    scale = 10000
    for c in value:
        if c in DIGITS_ZH:
            last = DIGITS_ZH[c]
        else:
            unit = {"十": 10, "百": 100, "千": 1000}[c]
            if unit >= scale:
                return value
            scale = unit
            total += (last or 1) * unit
            last = 0
    return str(total + last)


def named_quantities(text: str, *, words: bool = False) -> str:
    for key, replacement in MNEMONICS.items():
        text = text.replace(key, replacement)
    text = NUM_CN.sub(_numeral, text)
    if words:
        text = WORD_CNTS.sub(lambda m: str(WORD_FIGURES[m[1].lower()]), text)
    return text


def same_quantities(source: str, target: str) -> bool:
    first, second = quantities(source), quantities(target)
    if first == second and not TENTH.search(source) and not TENTH.search(target):
        return True
    a, b = written_numbers(source), written_numbers(target)
    if "金十" in a or "金十" in b:
        a, b = a.replace("金十", "Jin10"), b.replace("金十", "Jin10")
    if quantities(a) == quantities(b):
        return True
    for words in (False, True):
        c, d = named_quantities(a, words=words), named_quantities(b, words=words)
        if (c, d) != (a, b) and quantities(c) == quantities(d):
            return True
    return False


# “跳空” by itself carries no direction. A stop that cannot protect against
# a gap must never turn into protection against a rally. An explicit higher or
# lower open must retain that direction, even if all prices are unchanged.
HIGH_GAP = re.compile(r"跳空(?:向上|上[涨行破冲穿升]|大涨|涨|高开|走高)|向上跳空|高开跳空")
LOW_GAP = re.compile(
    r"跳空(?:向下|下[跌行探挫滑破穿]|大跌|暴跌|跌|低开|走低)|向下跳空|低开跳空|跳空(?:到|至)[ $0-9.,]+以下"
)
HIGH_OPEN = re.compile(
    r"\b(?:gap(?:s|ped|ping)?[ -](?:up|above|higher)|(?:open|jump)(?:s|ed|ing)? (?:higher|up)|"
    r"up(?:ward|side)? gap|higher open|(?:stock|price|shares?|market) jump(?:s|ed|ing)? (?:to|overnight))\b",
    re.I,
)
LOW_OPEN = re.compile(
    r"\b(?:gap(?:s|ped|ping)?[ -](?:down|below|lower|drop)|(?:open|jump)(?:s|ed|ing)? (?:lower|down)|"
    r"down(?:ward|side)? gap|lower open|(?:stock|price|shares?|market) (?:drops?|falls?|plunges?) to)\b",
    re.I,
)


# Preserve equality. A close exactly on a review level has a different
# meaning from a close strictly below it. Prefer holding an ambiguous
# translation to publishing a change to either branch of the decision.
COMPARISONS = {
    "不高于": re.compile(
        r"\b(?:at or (?:below|under)|(?:less|lower|below)(?: than)? or equal|"
        r"(?:no|not) (?:be )?(?:exceed\w*|higher|more|above|greater|over)|"
        r"doesn['’]t exceed|or below|at most|or lower|or less)\b|<=|≤",
        re.I,
    ),
    "不低于": re.compile(
        r"\b(?:at or above|at least|(?:greater|higher|above)(?: than)? or equal|"
        r"(?:no|not) (?:be )?(?:lower|less|below|under)|or higher|or above|or more)\b|>=|≥",
        re.I,
    ),
}
OPPORTUNITY_COST = re.compile(
    r"\b(?:less|smaller|lower|reduced|forgo\w*|forfeit\w*|give[sn]? up|"
    r"miss\w* out|reduc\w* (?:the )?(?:profit|gain|return|upside)s?)\b",
    re.I,
)


def market_terms(source: str, target: str) -> str:
    if (
        "减仓" in source
        and re.search(
            r"\b(?:add(?:s|ed|ing)? to|increas(?:e[ds]?|ing)|rais(?:e[ds]?|ing)) "
            r"(?:(?:the|a|its|this|your) )?(?:position|exposure|stake|holdings?)\b",
            target,
            re.I,
        )
        and not re.search(r"加仓|加减仓|增持|增加敞口|补仓|再补|买回", source)
    ):
        return "position direction"
    if re.search(rf"[$€£]\s*{NUMBER}\s+{SCALE_WORD}\s+shares\b", target, re.I):
        return "currency versus shares"
    for relation, equivalent in COMPARISONS.items():
        if relation in source and source.count(relation) > len(equivalent.findall(target)):
            return "inclusive condition"
    if re.search(r"少赚|少得", source) and not OPPORTUNITY_COST.search(target):
        return "foregone gain"
    if (
        "行权价" in source
        and "减半" in source
        and re.search(
            r"\b(?:halv\w* (?:the )?(?:exercise|strike) price|(?:exercise|strike) price (?:is )?halved)\b",
            target,
            re.I,
        )
    ):
        return "strike versus size"
    if re.search(r"若[^。！？]{0,40}看跌期权将失效", source) and re.search(
        r"\b(?:put|option)s? (?:has |have |had )?(?:expired|lapsed)\b", target, re.I
    ):
        return "expiry condition"
    if "跳空" in source:
        higher, lower = bool(HIGH_GAP.search(source)), bool(LOW_GAP.search(source))
        if higher != bool(HIGH_OPEN.search(target)) or lower != bool(LOW_OPEN.search(target)):
            return "gap direction"
        if not higher and not lower and not re.search(r"\bgap(?:s|ped|ping)?\b", target, re.I):
            return "price gap"
    if "换股比例" in source and (
        re.search(r"\bstock split\b", target, re.I)
        or not re.search(
            r"\b(?:exchange|swap|conversion|stock[- ]for[- ]stock|share[- ]for[- ]share)\b", target, re.I
        )
    ):
        return "exchange ratio"
    if re.search(r"[0-9]\s*天才", source) and re.search(r"\bgenius(?:es)?\b", target, re.I):
        return "duration"
    if "整手" in source and re.search(r"\bwhole shares?\b", target, re.I):
        return "round lot"
    return ""


def issue(source: str, target: str, lang: str) -> str:
    """A deterministic gate shared by the model worker and the final renderer."""
    if not target.strip() or len(target) > len(source) * 5 + 38 or len(target) * 6 < len(source):
        return "length"
    if any(unicodedata.category(c) == "Cf" and c not in source for c in target):
        return "direction control"
    if RESERVED.search(target):
        return "reserved display text"
    if UNTRUSTED.search(target) or any(ord(c) < 32 and c not in "\t\n\r" for c in target):
        return "instruction"
    if any(mark in target and mark not in source for mark in "«»"):
        return "instruction"
    if source.endswith(("?", "？")) and not re.search(r"[?？]", target):
        return "question"
    if BRACKET.findall(source) != BRACKET.findall(target):
        return "references"
    if LINK.findall(source) != LINK.findall(target):
        return "links"
    if lang == "en":
        if HAN.search(target):
            return "untranslated"
        # Roman numerals and Apple's Find My product name do not introduce a narrator.
        prose = re.sub(r"\b(?:(?i:phase|class|world war|part|type|series|chapter) I|Find My)\b", " ", target)
        if re.search(r"\b(?:I(?=\s+[a-z]|['’])|[Ww]e|[Mm]y|[Oo]ur)\b", prose) and not re.search(
            r"我|咱们|\b(?:I|we|my|our)\b", source, re.I
        ):
            return "personal inference"
        if PERSON.search(target) and not PERSON.search(source) and "读者" not in source:
            return "personal inference"
        if NEGATIVE.search(source) and not NO.search(target):
            return "negation"
        if (HOLDER.search(source) or re.search(r"未持有(?:先|可|时|就|等)", source)) and not FLAT.search(
            target
        ):
            return "holder"
        if HOLDER.search(source) and HOLDING_WHILE_FLAT.search(target):
            return "holder"
        if any(not EN_NAMES[m[0]].search(target) for m in NAMED.finditer(source)):
            return "attribution"
        if "黄仁勋" in source and re.search(
            r"\bHuang (?:Renxun|Jianxun|Jianxin|Jinshu|Jinxiu|Jinsheng)\b", target, re.I
        ):
            return "attribution"
        if re.search(r"布克(?:的|要求)?(?:书面)?(?:答复|作答)(?:的?期限|或官方文件)", source) and re.search(
            r"\bBooker(?:['’]s (?:reply|response)| (?:responds?|replies|replied))\b", target, re.I
        ):
            return "respondent"
        if any(kind.search(source) and not word.search(target) for kind, word in OPTION_KIND.items()):
            return "option type"
        if problem := market_terms(source, target):
            return problem
        if "底仓" in source and not re.search(r"\bcore\b", target, re.I):
            return "core position"
        if any(name in source and not re.search(pattern, target, re.I) for name, pattern in NAME.items()):
            return "company"
        if "看跌保护" in source and not re.search(r"\b(?:puts?|protection|hedg\w*)\b", target, re.I):
            return "put"
        if Counter(MONTH.findall(source)) - Counter(MONTH.findall(target)):
            return "date"
    elif lang == "zh":
        if re.search(r"\d\s*(万亿|亿|万|美元|欧元)\s*\1", target):
            return "repeated unit"
        if any(not WIRE_CHECK[m.lastindex - 1].search(target) for m in WIRE_NAMES.finditer(source)):
            return "attribution"
        if Counter(DAY_NUMBERS.findall(source)) - Counter(DAY_NUMBERS.findall(target)):
            return "date"
        if CALENDAR_WORD.search(source) and "月" in target:
            source = localized_dates(source, target)
        if "月" in source and Counter(map(int, MONTH_NUMBERS.findall(source))) - Counter(
            map(int, MONTH_NUMBERS.findall(target))
        ):
            return "date"
        if not _comparisons_match(source, target):
            return "comparison"
        words = WORD.findall(source)
        if len(words) >= 2 and not HAN.search(target):
            # Two intact names or codes can stand alone. A rephrased English
            # headline cannot be the Chinese edition of a two-word statement.
            if (
                len(words) != 2
                or target != source
                or not all(w[0].isupper() for w in words)
                or words[-1].lower() in {"rose", "fell", "dropped", "jumped", "declined", "surged", "grew"}
            ):
                return "untranslated"
        if len(words) >= 3 and target == source:
            return "untranslated"
    else:
        return "language"
    if not same_quantities(source, target):
        return "numbers"
    for mark in ("-", "+", "±", "−"):
        # A hyphen between dates or levels denotes a range, not a negative sign.
        carry = rf"(?<![a-zA-Z0-9]){re.escape(mark)}(?=[$]?\d)"

        def signed(text: str, prefix: str = carry) -> Counter:
            return Counter(
                Decimal(m[1].replace(",", "")) for m in re.finditer(prefix + rf"[$]?({NUMBER})", text)
            )

        if signed(source) != signed(target):
            return "sign"
    source = TICKER.sub(r"\1", source)
    target = TICKER.sub(r"\1", target)
    if _money_units(source) - _money_units(target):
        return "currency"
    if "$" in source:
        source = NAMED_DOLLAR.sub(" ", source)
        target = NAMED_DOLLAR.sub(" ", target)
    if source.count("$") > target.count("$") and not re.search(r"\bUSD\b|dollars?|美元", target, re.I):
        return "currency"
    return ""
