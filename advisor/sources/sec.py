"""SEC EDGAR: the one source nobody can spin. Company directory, filings and XBRL facts.

Filings are turned into news articles with a rule-based reading (form type and 8-K item
codes carry their own meaning), so they never need a model call to be classified.
"""

from __future__ import annotations

import re
from asyncio import Lock, Semaphore, sleep
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import Any

from advisor.tuning import DEFAULTS as TUNING_DEFAULTS

from .. import wording
from ..analytics.funds import TRUST_SICS
from ..store import Store
from ..util import html_to_text, iso, parse_iso, utcnow
from . import Http, SourceError
from .sec_litigation import LITIGATION_RSS, MAX_LITIGATION_BYTES, litigation_url
from .sec_litigation import litigation_rows as parse_litigation_rows

PUBLISHER = "SEC EDGAR"  # who a filing's article is by
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FUND_TICKERS_URL = "https://www.sec.gov/files/company_tickers_mf.json"
# A registrant's or a fund series' portfolio reports, newest first: EDGAR's own listing, as a feed.
FUND_REPORTS_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={key}&type=NPORT-P&output=atom"
)
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"

DIRECTORY_TTL = 7 * 86400
FILING_TEXT_CHARS = 100_000  # one filing or earnings exhibit; an excerpt is identified in the evidence
LEGACY_FILING_CHARS = 6000
FILINGS_KEPT = 400  # a company's newest filings, as they are kept
DISCLOSURES_KEPT = 40  # the newest 8-Ks among them, as they are handed on (``disclosures``)
# The reports every company files each quarter and each year. One that sends no 8-K for its results
# (a press release alone, as some small companies do) first puts them on file in these.
PERIODIC_FORMS = ("10-Q", "10-K")
RESULTS_NEAR_DAYS = 4  # an 8-K with results up to this long after a periodic report is for the same quarter
RESULTS_REACH_DAYS = 45  # the filings kept must reach this far before the oldest one to vouch for it
DIRECTORY_KEY = "sec:directory:v2"
FUND_DIRECTORY_KEY = "sec:funds:v1"
FUND_REPORT_BYTES = 64_000_000  # the largest bond funds list ten thousand holdings and more
FUND_REPORT_KEY = re.compile(r"S[0-9]{9}|[0-9]{1,10}")
FUND_REPORT_ENTRY = re.compile(
    r"<filing-date>([0-9-]{10})</filing-date>.*?<filing-href>(https://www\.sec\.gov/Archives/[^<]+)</filing-href>",
    re.DOTALL,
)
SUBMISSIONS_TTL = 900
# SEC Fair Access allows at most 10 requests/second per user across machines.
# Pace new submissions reads and limit in-flight calls to leave room for retries and other SEC reads.
SUBMISSIONS_START_INTERVAL = 0.2
SUBMISSIONS_IN_FLIGHT = 4

# 8-K item -> (Chinese label, importance 0-100, sentiment -100..100)
ITEMS_8K: dict[str, tuple[str, int, int]] = {
    "1.01": ("签订重大协议", 72, 15),
    "1.02": ("终止重大协议", 70, -25),
    "1.03": ("破产或被接管", 98, -95),
    "1.05": ("重大网络安全事件", 75, -45),
    "2.01": ("完成资产收购或处置", 72, 0),
    "2.02": ("披露经营业绩", 80, 0),
    "2.03": ("新增重大债务", 62, -15),
    "2.04": ("触发债务加速到期", 90, -75),
    "2.05": ("重组或裁员", 68, -20),
    "2.06": ("重大资产减值", 78, -50),
    "3.01": ("收到退市或不合规通知", 92, -80),
    "3.02": ("未注册发行股权", 70, -35),
    "3.03": ("证券持有人权利变更", 60, -10),
    "4.01": ("更换审计师", 72, -30),
    "4.02": ("此前财报不可依赖（重述）", 95, -85),
    "5.01": ("控制权变更", 85, 0),
    "5.02": ("董事或高管人事或薪酬事项（5.02）", 62, 0),
    "5.03": ("修订公司章程", 35, 0),
    "5.07": ("股东大会表决结果", 35, 0),
    "7.01": ("Reg FD 信息披露", 50, 0),
    "8.01": ("其他重大事件", 55, 0),
    "9.01": ("财务报表与附件", 0, 0),
}

# form prefix -> (Chinese label, importance, sentiment, event type)
FORMS: dict[str, tuple[str, int, int, str]] = {
    "10-K": ("年度报告", 62, 0, "earnings"),
    "10-Q": ("季度报告", 58, 0, "earnings"),
    "20-F": ("外国发行人年度报告", 60, 0, "earnings"),
    "6-K": ("外国发行人临时报告", 45, 0, "filing"),
    "NT 10": ("延迟提交定期报告", 82, -60, "regulatory"),
    "S-1": ("股票发行注册", 66, -30, "financing"),
    "S-3": ("货架注册（可随时增发）", 62, -25, "financing"),
    "F-3": ("货架注册（可随时增发）", 62, -25, "financing"),
    "424B": ("增发招股书", 70, -35, "financing"),
    "SC 13D": ("大股东持股变动（主动型）", 68, 10, "ownership"),
    "SC TO": ("要约收购", 85, 30, "mna"),
    "DEFM14A": ("并购表决文件", 80, 10, "mna"),
}
OFFERING_PREFIXES = ("S-1", "S-3", "F-1", "F-3", "424B")
PRESS_RELEASE_EXHIBIT = re.compile(r"ex[-_]?99|exhibit99|press", re.IGNORECASE)


def _form_rule(form: str) -> tuple[str, int, int, str] | None:
    return next((rule for prefix, rule in FORMS.items() if form.startswith(prefix)), None)


def _filed_on(row: dict[str, str]) -> date | None:
    try:
        return date.fromisoformat(row["filingDate"] or "")
    except ValueError:
        return None


def _results_filings(filings: list[dict[str, str]], *, periodic: bool = True) -> list[dict[str, str]]:
    """The filings a company's results came out in, newest first as the filings are.

    Most companies put a quarter's results on file in an 8-K (item 2.02) and file the quarterly or
    annual report the same day or after. Some send no such 8-K - a press release alone, or nothing
    before the report - and for those the report itself is where the results first reach the SEC:
    with ``periodic``, a 10-Q or 10-K counts where no 8-K with results was filed between the report
    before it and a few days after it. Its day is the day the report was filed, which can be after
    a press release nobody filed.

    The oldest report on file counts only where the filings kept reach far enough before it to say
    that no 8-K came first."""
    released = [row for row in filings if row["form"] == "8-K" and "2.02" in (row["items"] or "")]
    if not periodic:
        return released
    release_days = [day for row in released if (day := _filed_on(row))]
    reports = [(day, row) for row in filings if row["form"] in PERIODIC_FORMS and (day := _filed_on(row))]
    reach = min((day for row in filings if (day := _filed_on(row))), default=None)
    whole = len(filings) < FILINGS_KEPT
    near = timedelta(days=RESULTS_NEAR_DAYS)
    alone = []
    for at, (filed, row) in enumerate(reports):
        if at + 1 < len(reports):
            after = reports[at + 1][0] + near
        elif whole or (reach and reach <= filed - timedelta(days=RESULTS_REACH_DAYS)):
            after = date.min
        else:
            continue
        if not any(after < day <= filed + near for day in release_days):
            alone.append(row)
    kept = {id(row) for row in (*released, *alone)}
    return [row for row in filings if id(row) in kept]


# The Latin words of the labels (Reg FD): names, which every language writes alike.
NAMES = frozenset(
    re.findall(r"[a-z0-9]+", " ".join(rule[0] for rule in (*ITEMS_8K.values(), *FORMS.values())).lower())
)


def untranslated(title: str) -> str:
    """What a filing's title says in every language: its form and the names its labels carry. The
    rest is said in the language in force when the filing is collected."""
    form, _, labels = title.replace("：", ": ").partition(": ")
    return " ".join([form, *(word for word in re.findall(r"[a-z0-9]+", labels.lower()) if word in NAMES)])


class Sec:
    name = "sec"
    label = PUBLISHER

    def __init__(self, http: Http, store: Store, user_agent: str) -> None:
        self._http = http
        self._store = store
        self.policy = lambda: TUNING_DEFAULTS
        self._headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
        self._directory: dict[str, dict[str, str]] | None = None
        self._funds: dict[str, dict[str, str]] | None = None
        self._submissions_slots = Semaphore(SUBMISSIONS_IN_FLIGHT)
        self._submissions_start = Lock()
        self._next_submission_at = 0.0

    async def _start(self):
        async with self._submissions_start:
            now = monotonic()
            while now < self._next_submission_at:
                await sleep(self._next_submission_at - now)
                now = monotonic()
            self._next_submission_at = now + SUBMISSIONS_START_INTERVAL

    @asynccontextmanager
    async def _slot(self):
        """All SEC reads share one budget, including HTTP retries and dedicated filing reads."""
        async with self._submissions_slots:
            await self._start()
            yield

    async def _json(self, url: str):
        async with self._slot():
            return await self._http.get_json(
                url, source=self.name, headers=self._headers, before_retry=self._start
            )

    async def _event_read(self, url: str):
        # No redirects, no retries and no cache. Do not substitute another origin or a press release.
        async with self._slot():
            response = await self._http.request(
                "GET",
                url,
                source=self.name,
                headers=self._headers,
                attempts=1,
                follow_redirects=False,
                timeout=4,
                return_statuses=(403, 429, 503),
            )
            if response.status_code in {403, 429, 503}:
                delay = 60.0
                retry = response.headers.get("retry-after", "")
                try:
                    seconds = (
                        float(retry)
                        if retry.isdecimal()
                        else (parsedate_to_datetime(retry) - utcnow()).total_seconds()
                    )
                    delay = max(delay, seconds)
                except (TypeError, ValueError, OverflowError):
                    pass
                self._next_submission_at = max(self._next_submission_at, monotonic() + delay)
            if response.status_code != 200:
                raise SourceError(
                    self.name, f"EDGAR returned HTTP {response.status_code}", response.status_code
                )
            return response

    async def _event_submissions(self, cik: str) -> dict:
        if not re.fullmatch(r"[0-9]{1,10}", cik) or not int(cik):
            raise ValueError("invalid CIK")
        raw = (await self._event_read(SUBMISSIONS_URL.format(cik=cik.zfill(10)))).json()
        if not isinstance(raw, dict) or str(raw.get("cik", "")).lstrip("0") != cik.lstrip("0"):
            raise ValueError("issuer mismatch")
        return raw

    async def event_issuer(self, cik: str) -> str:
        """The registrant name EDGAR binds to this CIK."""
        name = (await self._event_submissions(cik)).get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 240:
            raise ValueError("missing registrant name")
        return " ".join(name.split())

    async def litigation_rows(self) -> list[dict[str, str]]:
        """The SEC's official civil litigation release feed."""
        return parse_litigation_rows((await self._event_read(LITIGATION_RSS)).content)

    async def litigation_document(self, doc_id: str) -> bytes:
        response = await self._event_read(litigation_url(doc_id))
        if (
            "html" not in response.headers.get("content-type", "").lower()
            or len(response.content) > MAX_LITIGATION_BYTES
        ):
            raise ValueError("missing or oversized SEC litigation release HTML")
        return response.content

    async def event_rows(self, cik: str) -> list[dict]:
        """Fresh metadata only, no per-second SQLite writes."""
        raw = await self._event_submissions(cik)
        keys = (
            "accessionNumber",
            "acceptanceDateTime",
            "filingDate",
            "reportDate",
            "form",
            "primaryDocument",
            "items",
        )
        recent = raw["filings"]["recent"]
        if not all(isinstance(recent[k], list) for k in keys):
            raise ValueError("incomplete submissions response")
        return [dict(zip(keys, row, strict=True)) for row in zip(*(recent[k] for k in keys), strict=True)]

    @staticmethod
    def primary_url(cik: str, accession: str, document: str) -> str:
        if (
            not re.fullmatch(r"[0-9]{1,10}", cik)
            or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.html?", document, re.I)
            or document.lower().endswith(("-index.htm", "-index.html"))
        ):
            raise ValueError("not a primary EDGAR HTML document")
        return ARCHIVE_URL.format(cik=int(cik), accession=accession.replace("-", ""), document=document)

    async def primary_document(self, cik: str, row: dict) -> bytes:
        url = self.primary_url(cik, row["accessionNumber"], row["primaryDocument"])
        response = await self._event_read(url)
        if (
            "html" not in response.headers.get("content-type", "").lower()
            or len(response.content) > 12_000_000
        ):
            raise ValueError("missing or oversized EDGAR HTML")
        return response.content

    async def event_exhibit(self, cik: str, row: dict) -> tuple[str, str]:
        """Signed EX-99.1 only. Require one exact filing-index row, never guess a filename."""
        accession = row["accessionNumber"]
        base = self.primary_url(cik, accession, row["primaryDocument"]).rsplit("/", 1)[0]
        index = await self._event_read(f"{base}/{accession}-index.html")
        if len(index.content) > 2_000_000 or "</html>" not in index.text.lower():
            raise ValueError("incomplete filing index")
        rows = [
            tr
            for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", index.text, re.I | re.S)
            if re.search(r"<td\b[^>]*>\s*EX-99\.1\s*</td>", tr, re.I)
        ]
        if len(rows) != 1:
            raise ValueError("missing or ambiguous EX-99.1")
        links = re.findall(r"""href\s*=\s*["']([^"']+\.html?)["']""", rows[0], re.I)
        if len(links) != 1:
            raise ValueError("missing or ambiguous exhibit link")
        filename = links[0].rsplit("/", 1)[-1]
        url = self.primary_url(cik, accession, filename)
        if filename == row["primaryDocument"] or links[0] not in {
            filename,
            url,
            url.removeprefix("https://www.sec.gov"),
        }:
            raise ValueError("exhibit outside this filing")
        data = (await self.primary_document(cik, row | {"primaryDocument": filename})).decode("utf-8-sig")
        if "</html>" not in data.lower() or "\ufffd" in data:
            raise ValueError("incomplete exhibit")
        text = html_to_text(
            re.sub(r"<(script|style|noscript)\b[^>]*>.*?</\1\s*>", " ", data, flags=re.I | re.S),
            FILING_TEXT_CHARS + 1,
            paragraphs=True,
        )
        if not 160 <= len(text) <= FILING_TEXT_CHARS:
            raise ValueError("missing or oversized exhibit")
        return url, text

    async def review_documents(self, cik: str, row: dict, *, agreements: bool = False) -> list[dict]:
        """Advisory evidence only. Retrieve the body and identified HTML exhibits from one filing.

        Do not change primary_document, the bytes read by the signed disclosure channel.
        Directory order has no significance. A missing exhibit is not a negative answer.
        """
        accession = row["accessionNumber"]
        name = row["primaryDocument"]
        url = self.primary_url(cik, accession, name)
        folder = url.rsplit("/", 1)[0]
        docs = []
        primary = ""
        try:
            primary = (await self.primary_document(cik, row)).decode("utf-8", errors="replace")
        except (ValueError, SourceError):
            pass

        def keep(target: str, label: str, html: str) -> None:
            # EDGAR injects a per-request script. Exclude it from the text and repeat detection.
            html = re.sub(r"<(script|style|noscript)\b[^>]*>.*?</\1\s*>", " ", html, flags=re.I | re.S)
            text = html_to_text(html, FILING_TEXT_CHARS + 1)
            if re.search(r"transcript|earnings call|conference call", text[:900], re.I):
                text = html_to_text(html, FILING_TEXT_CHARS + 1, paragraphs=True)
            if text:
                docs.append(
                    {
                        "kind": label,
                        "url": target,
                        "accession": accession,
                        "form": row["form"],
                        "published_at": row["acceptanceDateTime"],
                        "text": text[:FILING_TEXT_CHARS],
                        "clipped": len(text) > FILING_TEXT_CHARS,
                    }
                )

        if primary:
            keep(url, "body", primary)
        if row["form"].split("/")[0] not in ("8-K", "6-K") and not agreements:
            return docs
        # EDGAR's filing index identifies the exhibit type even when the filename gives no clue.
        candidates = {}
        try:
            index = await self._event_read(f"{folder}/{accession}-index.html")
            if len(index.content) <= 2_000_000:
                for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", index.text, flags=re.I | re.S):
                    label = re.search(r"\bEX-(99|10)\.(\d{1,3})\b", html_to_text(tr), re.I)
                    href = re.search(r"""href\s*=\s*["']([^"']+\.html?)["']""", tr, re.I)
                    if label and href:
                        filename = href[1].rsplit("/", 1)[-1]
                        candidates[filename] = (int(label[1]), int(label[2]))
        except SourceError:
            pass
        if not candidates:
            try:
                names = [
                    item["name"]
                    for item in (await self._event_read(f"{folder}/index.json")).json()["directory"]["item"]
                ]
            except (SourceError, KeyError, TypeError, ValueError):
                names = []
            # Same-folder links may survive even when directory listing is unavailable.
            names.extend(re.findall(r"""href\s*=\s*["']([^/"']+\.html?)["']""", primary, re.I))
            for filename in names:
                if not isinstance(filename, str):
                    continue
                if match := re.search(r"(?:ex(?:hibit)?[._-]?)(99|10)[._-]?(\d{1,3})(?!\d)", filename, re.I):
                    candidates[filename] = (int(match[1]), int(match[2]))
                elif re.search(r"press[-_]?release", filename, re.I):
                    candidates[filename] = (99, 0)
        wanted = [
            (tag, num, file)
            for file, (tag, num) in candidates.items()
            if file != name and (tag == 99 or agreements)
        ]
        for tag, num, filename in sorted(
            wanted, key=lambda r: (r[0] != (10 if agreements else 99), r[1] != 1, r[1], r[2])
        )[:3]:
            try:
                target = self.primary_url(cik, accession, filename)
                body = await self.primary_document(cik, {**row, "primaryDocument": filename})
            except (ValueError, SourceError):
                continue
            keep(target, f"EX-{tag}.{num}" if num else "release", body.decode("utf-8", errors="replace"))
        return docs

    def set_user_agent(self, user_agent: str) -> None:
        self._headers["User-Agent"] = user_agent

    async def directory(self) -> dict[str, dict[str, str]]:
        """Ticker -> {cik, name} for every SEC registrant with a listed ticker."""
        if self._directory is None:
            cached = self._store.cache_get(DIRECTORY_KEY, self.policy()["sec_directory_days"] * 86400)
            if cached is None:
                raw = await self._json(TICKERS_URL)
                # SEC lists registrants largest first; keeping that order ranks search results sensibly.
                cached = {
                    row["ticker"].upper(): {
                        "cik": f"{int(row['cik_str']):010d}",
                        "name": row["title"],
                        "rank": int(position),
                    }
                    for position, row in raw.items()
                }
                self._store.cache_put(DIRECTORY_KEY, cached)
            self._directory = cached
        return self._directory

    async def lookup(self, symbol: str) -> dict[str, str] | None:
        return (await self.directory()).get(symbol.upper())

    async def fund_lookup(self, symbol: str) -> dict[str, str] | None:
        """The registered fund a ticker is a share class of: ``{cik, series, class}``. The SEC's own
        list of fund tickers, which is where an ETF that is one series of a trust is found: the
        registrants' list (``directory``) names the trust at most."""
        if self._funds is None:
            days = self.policy()["sec_directory_days"]
            cached = self._store.cache_get(FUND_DIRECTORY_KEY, days * 86400)
            if cached is None:
                raw = await self._json(FUND_TICKERS_URL)
                try:
                    names = raw["fields"]
                    at = {name: names.index(name) for name in ("cik", "seriesId", "classId", "symbol")}
                    cached = {
                        str(row[at["symbol"]]).upper(): {
                            "cik": f"{int(row[at['cik']]):010d}",
                            "series": str(row[at["seriesId"]]),
                            "class": str(row[at["classId"]]),
                        }
                        for row in raw["data"]
                        if row[at["symbol"]]
                    }
                except (KeyError, TypeError, ValueError, IndexError) as error:
                    raise SourceError(self.name, "unreadable list of fund tickers") from error
                self._store.cache_put(FUND_DIRECTORY_KEY, cached)
            self._funds = cached
        return self._funds.get(symbol.upper())

    async def registrant_tickers(self, cik: str) -> int:
        """How many tickers one registrant has: a trust that reports several products as one has several."""
        return sum(1 for entry in (await self.directory()).values() if entry["cik"] == cik)

    async def fund_report(self, key: str) -> dict[str, Any] | None:
        """The newest portfolio report (Form N-PORT) of a fund series (``S000012345``) or of a
        registrant that is one fund (its CIK): ``{filed, url, document}``, the document as filed. None
        where EDGAR lists none. The reports are public for the last month of each quarter, sixty
        days after it: what is read here is months old by design, and says how a fund is built."""
        if not FUND_REPORT_KEY.fullmatch(key):
            raise SourceError(self.name, "not a fund series or a registrant")
        async with self._slot():
            listing = await self._http.get_text(
                FUND_REPORTS_URL.format(key=key),
                source=self.name,
                headers=self._headers,
                before_retry=self._start,
            )
        entry = FUND_REPORT_ENTRY.search(listing)
        if entry is None:
            return None
        url = entry[2].rsplit("/", 1)[0] + "/primary_doc.xml"
        async with self._slot():
            response = await self._http.request(
                "GET", url, source=self.name, headers=self._headers, before_retry=self._start
            )
        if response.status_code != 200 or len(response.content) > FUND_REPORT_BYTES:
            raise SourceError(self.name, f"EDGAR returned HTTP {response.status_code}", response.status_code)
        return {"filed": entry[1], "url": url, "document": response.content}

    async def search(self, text: str, limit: int = 8) -> list[dict[str, str]]:
        needle = text.strip().upper()
        if not needle:
            return []
        directory = await self.directory()

        def match(symbol: str, name: str) -> int | None:
            """Lower is better: exact ticker, ticker prefix, name prefix, name contains."""
            if symbol == needle:
                return 0
            if symbol.startswith(needle):
                return 1
            position = name.upper().find(needle)
            return None if position < 0 else 2 if position == 0 else 3

        ranked = sorted(
            (quality, entry.get("rank", 0), symbol)
            for symbol, entry in directory.items()
            if (quality := match(symbol, entry["name"])) is not None
        )
        return [{"symbol": symbol, "name": directory[symbol]["name"]} for _, _, symbol in ranked[:limit]]

    async def _submissions(self, cik: str, *, refresh: bool = False) -> dict[str, Any]:
        key = f"sec:submissions:{cik}"
        cached = None if refresh else self._store.cache_get(key, self.policy()["sec_submissions_seconds"])
        if cached is None:
            try:
                raw = await self._json(SUBMISSIONS_URL.format(cik=cik))
            except ValueError as error:
                raise SourceError(self.name, "invalid JSON in the submissions response") from error
            try:
                recent = raw["filings"]["recent"]
            except (KeyError, TypeError) as error:
                raise SourceError(self.name, "missing recent filings in the submissions response") from error
            fields = (
                "accessionNumber",
                "acceptanceDateTime",
                "filingDate",
                "form",
                "items",
                "primaryDocument",
            )
            if not isinstance(recent, dict) or any(
                not isinstance(recent.get(field), list) for field in fields
            ):
                raise SourceError(self.name, "missing recent filings in the submissions response")
            rows = [
                dict(zip(fields, values, strict=False))
                for values in zip(*(recent.get(field, []) for field in fields), strict=False)
            ]
            periods = recent.get("reportDate")
            if isinstance(periods, list):
                for row, period in zip(rows, periods, strict=False):
                    row["reportDate"] = period
            cached = {
                "profile": {
                    "name": raw.get("name", ""),
                    "industry": raw.get("sicDescription", ""),
                    "sic": raw.get("sic", ""),
                    "filer_category": raw.get("category", ""),
                    "exchanges": raw.get("exchanges", []),
                    "fiscal_year_end": raw.get("fiscalYearEnd", ""),
                },
                "filings": rows[:FILINGS_KEPT],
            }
            self._store.cache_put(key, cached)
        return cached

    async def company(
        self, symbol: str, cik: str, since: datetime, *, refresh: bool = False
    ) -> dict[str, Any]:
        """Profile, filing articles and signals. Scheduled polls require a fresh submissions read."""
        data = await self._submissions(cik, refresh=refresh)
        quarter_ago = (utcnow() - timedelta(days=90)).date().isoformat()
        disclosed = [
            row for row in data["filings"] if row["form"].startswith("8-K") and row["acceptanceDateTime"]
        ]
        # From when the 8-Ks handed on are all there were. The filings on file are a company's newest
        # ``FILINGS_KEPT``, and the 8-Ks handed on the newest ``DISCLOSURES_KEPT`` of those: for one
        # that files by the hundred a quarter neither reaches far, and before where they stop nobody
        # can say that nothing was filed.
        whole_from = None
        disclosure_limit = self.policy()["sec_disclosures_count"]
        if len(disclosed) > disclosure_limit:
            whole_from = disclosed[disclosure_limit - 1]["acceptanceDateTime"]
        elif len(data["filings"]) >= FILINGS_KEPT:
            whole_from = next(
                (row["acceptanceDateTime"] for row in reversed(data["filings"]) if row["acceptanceDateTime"]),
                None,
            )
        recent = [row for row in data["filings"] if row["filingDate"] >= quarter_ago]
        # A commodity or crypto trust files quarterly reports too, and has no results to speak of.
        results = _results_filings(
            data["filings"], periodic=str(data["profile"].get("sic") or "") not in TRUST_SICS
        )
        earnings_days = [row["filingDate"] for row in results][:8]
        articles = []
        for row in data["filings"]:
            published = parse_iso(row["acceptanceDateTime"]) if row["acceptanceDateTime"] else None
            if published is None or published < since:
                continue
            if article := self._article(symbol, cik, data["profile"]["name"], row, published):
                articles.append(article)
        return {
            "profile": data["profile"],
            "articles": articles,
            "signals": {
                "filings_examined": len(data["filings"]),
                "oldest_filing_examined": min(
                    (r["filingDate"] for r in data["filings"] if r["filingDate"]), default=None
                ),
                "counts_cover_90d": len(data["filings"]) < FILINGS_KEPT
                or any(r["filingDate"] and r["filingDate"] <= quarter_ago for r in data["filings"]),
                "offering_filings_90d": sum(row["form"].startswith(OFFERING_PREFIXES) for row in recent),
                "insider_sale_notices_90d": sum(row["form"] == "144" for row in recent),
                "late_filings_90d": sum(row["form"].startswith("NT ") for row in recent),
                "last_earnings_day": earnings_days[0] if earnings_days else None,
                "earnings_days": earnings_days,
                "filing_days_8k": [
                    row["filingDate"] for row in data["filings"] if row["form"].startswith("8-K")
                ][:40],
                # When each was accepted, to the minute: before the close the market answers that day,
                # after it the next. The filing date alone does not say which. EDGAR gives the moment
                # in UTC, as its "Z" says (results released after the bell read 20:xx in summer and
                # 21:xx in winter; one accepted after 17:30 in New York is dated the next business day).
                "earnings_at": [row["acceptanceDateTime"] for row in results if row["acceptanceDateTime"]][
                    :12
                ],
                "disclosures": [
                    {"at": row["acceptanceDateTime"], "what": self._said_8k(row)}
                    for row in disclosed[:disclosure_limit]
                ],
                "disclosures_from": whole_from,  # None: they reach as far back as anyone asks
            },
        }

    @staticmethod
    def _said_8k(row: dict[str, str]) -> str:
        """What an 8-K reported, by its items, in the reader's language."""
        codes = [code.strip() for code in (row["items"] or "").split(",") if code.strip()]
        known = [wording.say(ITEMS_8K[code][0]) for code in codes if code in ITEMS_8K and code != "9.01"]
        return wording.say("SEC 8-K：{label}", label=wording.joined(known)) if known else "SEC 8-K"

    def _article(
        self, symbol: str, cik: str, company: str, row: dict[str, str], published: datetime
    ) -> dict[str, Any] | None:
        """A filing as a news article. Its words are the service's, written for the reader in the
        language in force when it is collected and kept so, like an alert."""
        form = row["form"]
        if form.startswith("8-K"):
            codes = [code.strip() for code in (row["items"] or "").split(",") if code.strip()]
            known = [ITEMS_8K[code] for code in codes if code in ITEMS_8K and code != "9.01"]
            if not known:
                return None
            label = wording.joined(wording.say(item[0]) for item in known)
            lead = max(known, key=lambda item: item[1])
            importance, sentiment, event_type = lead[1], lead[2], "earnings" if "2.02" in codes else "filing"
            title = wording.say("SEC 8-K：{label}", label=label)
        elif rule := _form_rule(form):
            named, importance, sentiment, event_type = rule
            label = wording.say(named)
            title = wording.say("SEC {form}：{label}", form=form, label=label)
        else:
            return None
        accession = row["accessionNumber"]
        return {
            "uid": f"sec:{accession}",
            "report_period": row.get("reportDate") or None,
            "source": "sec",
            "publisher": PUBLISHER,
            "title": title,
            "summary": wording.say(
                "{company} 于 {day} 向美国证监会提交 {form}（{label}）。这是具有法律效力的一手披露。",
                company=company,
                day=row["filingDate"],
                form=form,
                label=label,
            ),
            "url": ARCHIVE_URL.format(
                cik=int(cik), accession=accession.replace("-", ""), document=row["primaryDocument"]
            ),
            "published_at": iso(published),
            # Keep the original offset for latency checks. A date alone cannot start that clock.
            "accepted_at": row.get("acceptanceDateTime"),
            "symbols": [symbol],
            "status": "triaged",
            "importance": importance,
            "sentiment": sentiment,
            "event_type": event_type,
            "summary_zh": wording.say("{form}：{label}", form=form, label=label),
        }

    async def facts(self, cik: str) -> dict[str, Any]:
        """Raw XBRL company facts; ``analytics.fundamentals`` turns them into metrics."""
        return await self._json(FACTS_URL.format(cik=cik))

    async def primary_text(self, url: str, limit: int = FILING_TEXT_CHARS) -> str:
        """The operative filing itself, including Item 5.02 even when a release is attached."""
        async with self._slot():
            return html_to_text(
                await self._http.get_text(
                    url, source=self.name, headers=self._headers, before_retry=self._start
                ),
                limit,
            )

    async def filing_text(self, url: str, limit: int = FILING_TEXT_CHARS) -> str:
        """Text of a filing: its press-release exhibit when it has one (that is where the
        numbers are), otherwise the main document.

        The filing archive rejects clients that do not declare a contact address, so this
        raises SourceError(403) until ``sec_user_agent`` carries one.
        """
        folder = url.rsplit("/", 1)[0]
        try:
            listing = await self._json(f"{folder}/index.json")
            names = [item["name"] for item in listing["directory"]["item"]]
        except (SourceError, KeyError, TypeError, ValueError) as error:
            if isinstance(error, SourceError) and error.status == 403:
                raise
            names = []
        exhibit = next(
            (
                name
                for name in names
                if PRESS_RELEASE_EXHIBIT.search(name) and name.endswith((".htm", ".html"))
            ),
            None,
        )
        target = f"{folder}/{exhibit}" if exhibit else url
        return await self.primary_text(target, limit)
