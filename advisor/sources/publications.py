"""Public, read-only releases for a checkpoint. No arbitrary model URL or authenticated docket."""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import httpx

from ..pagereader import PAGE_CHARS, Page, PageReader, Unreadable, words
from ..util import MARKET_TZ, finite, iso, market_day
from . import Http, SourceError
from .rss import _published

BEA = "https://apps.bea.gov/rss/rss.xml"
FED = "https://www.federalreserve.gov/feeds/press_monetary.xml"
RID = "https://ecf.rid.uscourts.gov/cgi-bin/"
FARSIDE = "https://farside.co.uk/btc/"
IR_FEEDS = {
    "AAPL": "https://www.apple.com/newsroom/rss-feed.rss",
    "GOOG": "https://abc.xyz/rss/pressrelease.aspx",
    "GOOGL": "https://abc.xyz/rss/pressrelease.aspx",
    "KLAC": "https://ir.kla.com/news-events/press-releases/rss",
    "MU": "https://investors.micron.com/rss/pressrelease.aspx",
    "NVDA": "https://nvidianews.nvidia.com/cats/press_release.xml",
    "SNDK": "https://investor.sandisk.com/rss/news-releases.xml",
    "OKLO": "https://investor.oklo.com/rss/pressrelease.aspx",
    "WULF": "https://investors.terawulf.com/news-events/press-releases/rss",
}
# Q4 publishes the issuer's own deck separately from the press release and webcast.
PRESENTATIONS = {
    "MU": (
        "https://investors.micron.com/rss/presentation.aspx",
        "https://s25.q4cdn.com/621799436/files/doc_financials/",
    ),
}
PUBLICATION_BYTES = 6_000_000
PDF_PAGES = 60
FLOW_UNIT = "USD millions"


async def pdf_text(body: bytes) -> tuple[str, bool]:
    """Bound the optional local helper, which receives only the bytes and no service environment."""
    binary = shutil.which("pdftotext")
    if not binary or not body.startswith(b"%PDF-") or b"%%EOF" not in body[-2048:]:
        raise Unreadable("PDF 不完整或没有安装 pdftotext")
    proc = await asyncio.create_subprocess_exec(
        binary,
        "-q",
        "-enc",
        "UTF-8",
        "-layout",
        "-f",
        "1",
        "-l",
        str(PDF_PAGES + 1),
        "-",
        "-",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"LANG": "C"},
    )
    assert proc.stdin and proc.stdout

    async def write():
        assert proc.stdin
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            proc.stdin.write(body)
            await proc.stdin.drain()
        proc.stdin.close()

    feeding = asyncio.create_task(write())
    data = bytearray()
    try:
        async with asyncio.timeout(10):
            while chunk := await proc.stdout.read(65536):
                data.extend(chunk)
                if len(data) > 2_000_000:
                    raise Unreadable("PDF 转换结果过大")
            if await proc.wait():
                raise Unreadable("PDF 转换失败")
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.communicate()
        feeding.cancel()
        await asyncio.gather(feeding, return_exceptions=True)
    pages = data.decode("utf-8", errors="replace").rstrip("\f").split("\f")
    text = "\n".join(f"[p.{i}] {text.strip()}" for i, text in enumerate(pages[:PDF_PAGES], 1) if text.strip())
    if len(text) < 60:
        raise Unreadable("PDF 没有足够的可读文字")
    return text, len(pages) > PDF_PAGES or any(not p.strip() for p in pages)


async def decode(response: httpx.Response, url: str) -> Page:
    """Unlike the model's page reader, keep raw HTML tables for fixed source adapters."""
    if response.status_code != 200:
        raise Unreadable(f"HTTP {response.status_code}")
    mime = response.headers.get("content-type", "").split(";")[0].lower().strip()
    if mime not in (
        "text/html",
        "application/xhtml+xml",
        "text/plain",
        "application/rss+xml",
        "application/xml",
        "text/xml",
        "application/atom+xml",
        "application/pdf",
    ):
        raise Unreadable("公告文件类型无法识别")
    body = bytearray()
    async for part in response.aiter_bytes(65536):
        body.extend(part)
        if len(body) > PUBLICATION_BYTES:
            raise Unreadable("公告文件超过读取上限")
    if mime == "application/pdf":
        text, cut = await pdf_text(bytes(body))
        return Page(url, text[:PAGE_CHARS], cut or len(text) > PAGE_CHARS)
    try:
        text = body.decode(response.charset_encoding or "utf-8-sig", errors="replace")
    except LookupError as exc:
        raise Unreadable("未知公告编码") from exc
    if not text.strip() or re.search(r"<!DOCTYPE\s+[^>]*\[|<!ENTITY\b", text, re.I):
        raise Unreadable("未取得安全、可读的公告")
    return Page(url, text, False)


async def publication(reader: PageReader, url: str, *, hosts: frozenset[str] | None = None) -> Page:
    name = urlsplit(url).hostname
    if not name:
        raise Unreadable("没有公告网站")
    return await reader.publication(url, hosts or frozenset({name}), decode)


def public_text(page: Page) -> Page:
    text = words(page.text, page.url) if "<" in page.text[:120] else page.text
    # Never pass a signed link embedded by a public publisher on to a model.
    text = re.sub(r"https?://[^\s)>\]]+\?[^\s)>\]]+", "[link]", text)
    return Page(page.url, text[:PAGE_CHARS], page.cut or len(text) > PAGE_CHARS)


def _feed(xml: str) -> ElementTree.Element:
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as error:
        raise Unreadable("公告目录无法解析") from error
    return root


def entries(xml: str) -> list[dict]:
    root = _feed(xml)
    rows = []
    atom = "{http://www.w3.org/2005/Atom}"
    for item in root.findall(f"{atom}entry"):
        title = (item.findtext(f"{atom}title") or "").strip()
        link = item.find(f"{atom}link")
        if link is None or not title:
            continue
        stamp = item.findtext(f"{atom}published") or item.findtext(f"{atom}updated") or ""
        with contextlib.suppress(ValueError):
            at = datetime.fromisoformat(stamp)
            if at.tzinfo and link.get("href"):
                rows.append({"published_at": iso(at), "title": title, "url": link.get("href")})
    for item in root.findall("./channel/item"):
        at = _published(item)
        url = item.findtext("link") or ""
        title = (item.findtext("title") or "").strip()
        if at and url and title:
            rows.append(
                {"published_at": iso(at), "title": title, "url": url.replace("http://", "https://", 1)}
            )
    return rows


async def presentations(reader: PageReader, symbol: str, since: datetime, now: datetime) -> list[dict]:
    """Only links printed by this issuer's feed under its own CDN tenant. No guessed filenames."""
    if symbol not in PRESENTATIONS:
        return []
    url, prefix = PRESENTATIONS[symbol]
    root = _feed((await publication(reader, url)).text)
    docs = []
    for item in root.findall("./channel/item"):
        at = _published(item)
        if not at or not at.tzinfo or not since <= at <= now:
            continue
        title = (item.findtext("title") or "").strip()
        target = re.search(r"""href=["']([^"']+\.pdf)["']""", item.findtext("description") or "", re.I)
        if not title or not target:
            continue
        link = target[1].replace("http://", "https://", 1)
        if (
            not link.startswith(prefix)
            or ".." in link
            or not re.fullmatch(r"[a-zA-Z0-9_./-]+\.pdf", link[len(prefix) :], re.I)
        ):
            continue
        page = await publication(reader, link)
        if page.text.startswith("[p."):
            docs.append(
                {
                    "title": title,
                    "url": link,
                    "text": page.text,
                    "clipped": page.cut,
                    "feed_date": market_day(at).isoformat(),
                }
            )
        if len(docs) == 2:
            break
    return docs


async def prepared_remarks(reader: PageReader, symbol: str, deck: dict) -> dict | None:
    """The issuer publishes a separate quarterly script alongside its deck. It omits Q&A."""
    if symbol != "MU":
        return None
    prefix = PRESENTATIONS[symbol][1]
    match = re.fullmatch(re.escape(prefix) + r"(20\d\d)/q([1-4])/Q\2-(\d\d)-Earnings-Deck\.pdf", deck["url"])
    if not match or match[1][-2:] != match[3]:
        return None
    year, q, yy = match.groups()
    url = f"{prefix}{year}/q{q}/Q{q}FY{yy}-Prepared-Remarks.pdf"
    page = await publication(reader, url)
    header = " ".join(page.text[:400].split())
    if page.url != url or not re.match(
        rf"\[p\.1\] Micron Technology,? Inc\.? Fiscal Q{q} {year} Earnings Call Prepared Remarks\b",
        header,
        re.I,
    ):
        return None
    return {
        "title": f"Micron Technology Fiscal Q{q} {year} Earnings Call Prepared Remarks",
        "url": url,
        "text": page.text,
        "clipped": page.cut,
    }


async def releases(reader: PageReader, symbol: str, since: datetime, now: datetime) -> list[dict]:
    if symbol not in IR_FEEDS:
        return []
    url = IR_FEEDS[symbol]
    return [
        row
        for row in entries((await publication(reader, url)).text)
        if iso(since) <= row["published_at"] <= iso(now)
        and urlsplit(row["url"]).netloc == urlsplit(url).netloc
        and urlsplit(row["url"]).scheme == "https"
        and not urlsplit(row["url"]).query
        and not urlsplit(row["url"]).fragment
    ]


async def latest_jobs(reader: PageReader, through: datetime) -> list[dict]:
    """A threshold asks for the last available bulletin, not a release on the trading date.

    A later edition must never stand in for what was available at that close.
    """
    url = "https://www.bls.gov/news.release/empsit.nr0.htm"
    page = public_text(await publication(reader, url))
    if not re.search(r"employment situation", page.text[:3000], re.I):
        return []
    match = re.search(
        r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)"
        r"\s+\d{1,2},\s*\d{4}\b",
        page.text[:1500],
        re.I,
    )
    if not match:
        return []
    published = datetime.strptime(match[0], "%B %d, %Y").replace(hour=8, minute=30, tzinfo=MARKET_TZ)
    if not published <= through <= published + timedelta(days=45):
        return []
    return [
        {"kind": "jobs", "url": url, "text": page.text, "clipped": page.cut, "published_at": iso(published)}
    ]


async def macro(reader: PageReader, kind: str, day: date, now: datetime) -> list[dict]:
    """Select by first release date, not the observation month or a subsequently revised series."""
    if day > market_day(now):
        return []
    if kind in {"jobs", "cpi"}:
        prefix = "empsit" if kind == "jobs" else "cpi"
        url = f"https://www.bls.gov/news.release/archives/{prefix}_{day:%m%d%Y}.htm"
        release = datetime(day.year, day.month, day.day, 8, 30, tzinfo=MARKET_TZ)
        if now < release:
            return []
        try:
            page = public_text(await publication(reader, url))
        except Unreadable as exc:
            if str(exc) != "HTTP 404":
                raise
            # On release day the archive may trail the current bulletin. Both must pass
            # the same dated-heading check. Never substitute a neighbouring month.
            url = f"https://www.bls.gov/news.release/{prefix}.nr0.htm"
            page = public_text(await publication(reader, url))
        heading = r"employment situation" if prefix == "empsit" else r"consumer price index"
        if not re.search(heading, page.text[:3000], re.I) or not re.search(
            rf"{day:%B}\s+0?{day.day},\s*{day.year}", page.text[:4000], re.I
        ):
            return []
        return [
            {"kind": kind, "url": url, "text": page.text, "clipped": page.cut, "published_at": iso(release)}
        ]
    feed = BEA if kind == "pce" else FED
    rows = entries((await publication(reader, feed)).text)
    host = "www.bea.gov" if feed == BEA else "www.federalreserve.gov"
    results = []
    selected = {}
    for row in sorted(rows, key=lambda item: item["published_at"], reverse=True):
        parsed = urlsplit(row["url"])
        if parsed.scheme != "https" or parsed.netloc != host or parsed.query or parsed.fragment:
            continue
        issued = market_day(datetime.fromisoformat(row["published_at"]))
        if row["published_at"] > iso(now) or issued > day or (issued != day and kind != "fed"):
            continue
        title = row["title"].lower()
        label = ""
        if kind == "pce" and title.startswith("personal income and outlays,"):
            label = "pce"
        if kind == "fed":
            if "issues fomc statement" in title:
                label = "fed"
            elif "economic projections" in title:
                label = "projections"
        if kind == "minutes" and title.startswith("minutes of the federal open market committee"):
            label = "minutes"
        if not label:
            continue
        if issued < day:
            label = "previous_statement" if label == "fed" else "previous_projections"
        selected.setdefault(label, row)
    if kind not in selected:
        return []
    for label, row in selected.items():
        try:
            page = await publication(reader, row["url"])
            if label in ("minutes", "projections", "previous_projections"):
                # The press notice only announces the document. Follow its link to the minutes or SEP.
                issued = market_day(datetime.fromisoformat(row["published_at"]))
                target = (
                    r"fomcminutes\d{8}\.htm" if label == "minutes" else rf"fomcprojtabl{issued:%Y%m%d}\.htm"
                )
                match = re.search(r'href=["\x27]([^"\x27]*' + target + r')["\x27]', page.text, re.I)
                if not match:
                    continue
                page = await publication(reader, urljoin(page.url, match[1]), hosts=frozenset({host}))
        except (Unreadable, TimeoutError, OSError):
            if label == kind:
                raise
            continue
        result = public_text(page)
        results.append({**row, "kind": label, "text": result.text, "clipped": result.cut, "url": page.url})
    return results


def _opinions(html: str, since: date, through: date):
    """Use only the docket encoded in this court's own public document URL."""
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.I | re.S):
        ref = re.search(r"show_public_doc\?(20\d{2})cv(\d{1,5})-(\d+)", tr)
        day = re.search(r"(\d\d/\d\d/20\d\d)", tr)
        if not ref or not day:
            continue
        try:
            filed = datetime.strptime(day[1], "%m/%d/%Y").date()
        except ValueError:
            continue
        if since <= filed <= through:
            case = f"1:{ref[1][2:]}-cv-{int(ref[2]):05}"
            yield tr, {"url": RID + ref[0], "day": filed.isoformat(), "case": case, "document": ref[3]}


def district_candidates(
    html: str, since: date, through: date, parties: tuple[str, ...]
) -> dict[str, set[str]]:
    """A caption is a lead only. Ambiguity across years is resolved by the caller."""
    found = {}
    for tr, row in _opinions(html, since, through):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.I | re.S)
        if len(cells) < 2:
            continue
        caption = re.sub(r"<[^>]*>", " ", cells[1])
        if not re.search(r"\bv(?:s)?\.?\s+", caption, re.I):
            continue
        for name in parties:
            if re.search(rf"\b{re.escape(name)}\b", caption, re.I):
                found.setdefault(row["case"], set()).add(name)
    return found


def district_orders(html: str, since: date, through: date, case: str) -> list[dict]:
    """The public opinions index gives a posting day, not the operative time of an injunction."""
    wanted = re.fullmatch(r"1:(\d{2})-cv-0*(\d{1,5})", case, re.I)
    if not wanted:
        return []
    normalized = f"1:{wanted[1]}-cv-{int(wanted[2]):05}"
    return [row | {"case": case} for _, row in _opinions(html, since, through) if row["case"] == normalized]


async def court(
    reader: PageReader, case: str, since: date, now: date, *, indexes: list[str] | None = None
) -> list[dict]:
    if not case:
        return []
    found = []
    if indexes is None:
        indexes = []
        for year in range(now.year, max(since.year, now.year - 1) - 1, -1):
            page = await publication(reader, f"{RID}Opinions.pl?year={year}")
            indexes.append(page.text)
    for text in indexes:
        found.extend(district_orders(text, since, now, case))
    docs = []
    for row in found[:3]:
        page = public_text(await publication(reader, row["url"]))
        # A docket entry, motion, login page or complaint does not establish a judicial act.
        normalized = re.sub(r"\s+", "", page.text[:4500].lower())
        tokens = case.lower().split("-cv-")
        prefix = tokens[0].split(":")[-1]
        if (
            page.cut
            or not re.search(r"\b(?:order|opinion|judgment)\b", page.text, re.I)
            or not re.search(rf"(?<!\d){prefix}[-:]?(?:cv-?)?0*{int(tokens[1])}(?!\d)", normalized)
            or not re.search(
                r"\b(?:it is (?:so |hereby )?ordered|so ordered|(?:court|I|we) (?:hereby )?"
                r"(?:grant|den(?:y|ie)|enjoin|dismiss|stay)s?|(?:is|are) (?:hereby )?"
                r"(?:granted|denied|dismissed|stayed|enjoined))\b",
                re.sub(r"\s+", " ", page.text),
                re.I,
            )
        ):
            continue
        docs.append({**row, "kind": "order", "text": page.text, "clipped": False})
    return docs


class _Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.rows = []
        self.cell = None
        self.row = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.rows = []
            self.tables.append(self.rows)
        if tag == "tr":
            self.row = []
        if tag in ("td", "th"):
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == "table":
            self.rows = []
        if tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row:
            self.rows.append(self.row)


def fund_flows(html: str, symbol: str, days: list[str]) -> list[dict]:
    """Farside publishes millions of dollars. Parentheses mean an outflow and '-' is missing."""
    if len(days) not in (2, 3) or sorted(set(days)) != days or symbol.upper() in {"TOTAL", "ALL", "DATE"}:
        return []
    table = _Table()
    table.feed(html)
    if not re.search(r"US\$m\b|US\$ million|USD million|US\$ ?mn|\$m\b", html, re.I):
        return []
    candidates = [rows for rows in table.tables if any(symbol in r for r in rows)]
    if len(candidates) != 1:
        return []
    index = None
    found = {}
    for row in candidates[0]:
        if symbol in row:
            index = row.index(symbol) if row.count(symbol) == 1 else None
            continue
        if not index or index >= len(row):
            continue
        for fmt in ("%d %b %Y", "%d %b %y", "%Y-%m-%d"):
            try:
                day = datetime.strptime(row[0], fmt).date().isoformat()
                break
            except ValueError:
                pass
        else:
            continue
        if day not in days:
            continue
        value = row[index].replace(",", "")
        if value in {"-", ""}:
            if day in found:
                return []
            found[day] = None
            continue
        if not re.fullmatch(r"-?\d+(?:\.\d+)?|\(\d+(?:\.\d+)?\)", value):
            return []
        amount = -float(value[1:-1]) if value.startswith("(") else float(value)
        if finite(amount) is None or (day in found and found[day] != amount):
            return []
        found[day] = amount
    return _settled_pair(found, symbol, days)


SOSO_HISTORY = "https://openapi.sosovalue.com/openapi/v1/etfs/{symbol}/history"
SOSO_DOC = "https://sosovalue.com/developer/docs/reference/etf-history"


async def sosovalue_flows(http: Http, key: str, symbol: str, days: list[str]) -> list[dict]:
    """SoSoValue v1, one fund only, authenticated read without redirects or implicit retries.

    https://sosovalue.com/developer/docs/reference/etf-history
    Only a settled net_inflow in USD counts. A null for the latest day may be awaiting T+1.
    With three verified sessions the plan expressly allows the last complete adjacent pair.
    """
    if (
        not key
        or not re.fullmatch(r"[A-Z][A-Z0-9]{0,9}", symbol)
        or symbol in {"TOTAL", "ALL", "DATE"}
        or len(days) not in (2, 3)
        or sorted(set(days)) != days
    ):
        return []
    reply = await http.request(
        "GET",
        SOSO_HISTORY.format(symbol=symbol),
        source="sosovalue",
        attempts=1,
        follow_redirects=False,
        headers={"x-soso-api-key": key},
        params={"start_date": days[0], "end_date": days[-1]},
    )
    if reply.status_code != 200:
        raise SourceError("sosovalue", f"HTTP {reply.status_code}", reply.status_code)
    data = reply.json()
    if (
        not isinstance(data, dict)
        or type(data.get("code")) is not int
        or data.get("code") != 0
        or not isinstance(data.get("data"), list)
    ):
        return []
    rows = {}
    for item in data["data"]:
        if not isinstance(item, dict) or item.get("ticker") != symbol:
            return []
        day = item.get("date")
        if day not in days or day in rows or "net_inflow" not in item:
            return []
        value = item["net_inflow"]
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or finite(value) is None:
                return []
            value = value / 1_000_000
        rows[day] = value
    return _settled_pair(rows, symbol, days)


def _settled_pair(rows: dict, symbol: str, days: list[str]) -> list[dict]:
    # Never step over a hole or substitute the cumulative flow, the AUM or the industry total.
    use = days[-2:]
    if len(days) == 3 and rows.get(days[-1]) is None:
        use = days[:2]
    if any(rows.get(day) is None for day in use):
        return []
    return [{"date": day, "symbol": symbol, "net_flow": rows[day], "unit": FLOW_UNIT} for day in use]
