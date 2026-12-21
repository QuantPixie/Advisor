"""moomoo, over its gateway-free REST API: prices and stock news as a market source, the account as a broker.

moomoo's older interface needs a gateway program (OpenD) signed in and running beside the caller.
Its REST API (https://open.moomoo.com) needs none: every request is signed with an Ed25519 key
whose public half the reader uploaded when they created the AppKey, so the half that can sign
never leaves this machine. One class serves both roles, as ``alpaca.py`` does (``connections.py``).

What moomoo does differently, and what is therefore settled here and nowhere else:

- A signature names the moment it was made, so nothing is ever sent again as it was: a read that
  has to be repeated is signed afresh, and an order is sent once.
- A refusal usually arrives as HTTP 200 with the "no" in the body, in one of three envelopes.
- Bars come one stock and 370 bars at a time, walking back from the newest, under a quota per stock.
- An order has no client id: ours travels in the order's remark, and that is where it is looked for.
- Stock news has one feed per security. Its opaque page flag advances an unordered batch.
- This adapter polls prices and supports neither attached exits nor repricing working orders.

Written from the published documentation and tested against stand-ins of it. Two things that
documentation leaves open are marked where they matter: whether a minute bar's ``time_key`` is
the minute it opens or the minute it closes, and the order of the bars within a page.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from websockets.exceptions import InvalidStatus

from .. import wording
from ..util import MARKET_TZ, article_text, finite, html_to_text, iso, market_day, pct_change
from . import Http, SourceError, analysis_answer, analysis_contract, ensure_ok
from .wire import socket

BASE_URL = "https://webapi.moomoo.com"
API = "/api/v1.0"
MARKET = "US"  # the prefix of a US symbol, and the market every account call names
US_STOCKS = 2  # ``enable_market`` of an account that may trade them
REGULAR, EXTENDED = "RTH", "RTH+Pre/Post-Mkt"  # the sessions an order may work in

PACE = (45, 30.0)  # local request budget per gateway family, below the IP limit of 100 per minute
NEWS_PATH = f"{API}/news/by-security"
NEWS_SPACING = 2.0  # seconds between news requests, including pages and overlapping reads
NEWS_BACKOFF = 60.0  # seconds to wait when a rate-limit response supplies no Retry-After
SNAPSHOT_CODES = 400  # the most symbols one snapshot takes
KLINE_BARS = 370  # the most bars one page of history holds
KLINE_PAGES = 16  # a month of five-minute bars with the extended hours, and room to spare
KTYPES = {"1m": 1, "5m": 6, "15m": 7, "30m": 8, "1h": 9, "4h": 15, "1d": 2, "1mo": 4}
BY_DAY = ("1d", "1mo")  # intervals whose bars are named by a day, not by a moment
CHAIN_DAYS = 60  # expiries further out add little to a short-horizon read
CHAIN_STRIKE_WINDOW = 0.25
CHAIN_EXPIRIES = 20  # what one option-chain answer holds at most, nearest first
CHAIN_CALLS = 3
# The most contracts quoted for one chain: one that expires daily would otherwise take the minute's requests.
CHAIN_CONTRACTS = 6000
# A whole chain, for an analysis (``analysis_chain``). Neither figure is a window: the expiries are
# asked for until an answer is empty, and every contract listed is returned. They are where a walk
# that does not end is given up, and how many snapshot requests one read may spend - 400 contracts
# each, some two minutes of the allowance at most - past which a contract is listed without a quote.
WHOLE_CHAIN_CALLS = 60
WHOLE_CHAIN_SNAPSHOTS = 150
ORDER_PAGE, FILL_PAGE = 100, 50  # the most rows moomoo hands over at a time
RECENT_PAGES = 5  # of the working orders and the last day's finished ones
HISTORY_PAGES = 10  # of ninety days of orders, when one is looked for by its remark

NO_DATA = -10  # an answer, not a failure: there is nothing to show
UNSIGNED = (
    "moomoo 没有接受这次请求的签名：请确认 AppKey ID 没有填错、上传到 moomoo 的公钥和这里的私钥是同一对，"
    "并且这台服务器的时钟准确"
)
THROTTLED = "请求太频繁，被 moomoo 限流了，稍后会自动再试"
# moomoo's own codes: the HTTP status that means the same, and what to tell the reader.
REFUSALS: dict[int, tuple[int, str]] = {
    -3: (400, ""),
    -7: (404, "moomoo 不认识这个代码"),
    -8: (400, "moomoo 的这个接口不支持这个市场或品种"),
    -9: (403, "这个 moomoo 账户没有这类行情的权限"),
    -11: (429, THROTTLED),
    -12: (429, "moomoo 的历史 K 线额度已用完：额度按账户资产分级，每只股票占一个名额，七天后释放"),
    -13: (503, "moomoo 的额度服务暂时不可用"),
    -12006: (401, UNSIGNED),
    -12102: (401, UNSIGNED),
    -12009: (403, "被 moomoo 的安全策略拦下：请确认这个 AppKey 已经开通对应的权限（行情、读取账户、下单）"),
    -12011: (429, THROTTLED),
    -12301: (504, "moomoo 处理这次请求超时"),
}
ONE_SYMBOL = frozenset({-7, -8, -12})  # refusals that say nothing about the next symbol asked for
ORDER_TYPES = {"limit": "LIMIT", "market": "MARKET", "stop": "STOP", "stop_limit": "STOP_LIMIT"}
TYPE_NAMES = {theirs: ours for ours, theirs in ORDER_TYPES.items()}
SIDES = {"BUY": "buy", "BUY_BACK": "buy", "SELL": "sell", "SELL_SHORT": "sell"}  # a short sale is a sale
# moomoo's word for how an order stands, as one of ``sources.ORDER_STATUSES``. A word not listed here
# is read as an order still working: it then counts against what can be sold, never for it.
STATUSES = {
    "WAITING_SUBMIT": "new",
    "SUBMITTING": "new",
    "SUBMITTED": "new",
    "FILLED_PART": "partially_filled",
    "FILLED_ALL": "filled",
    "CANCELLED_PART": "canceled",
    "CANCELLED_ALL": "canceled",
    "FAILED": "rejected",
    "DISABLED": "expired",
    "DELETED": "canceled",
}
WORKING = frozenset({"new", "partially_filled"})
PEM_BLOCK = re.compile(r"-----BEGIN ([A-Z ]+)-----(.*?)-----END \1-----", re.DOTALL)


def keypair() -> tuple[str, str]:
    """A fresh Ed25519 key pair as PEM text: the private key to keep here, the public key to upload."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private.decode(), public.decode()


def _signing_key(pasted: str) -> Ed25519PrivateKey:
    """The key a pasted PEM holds. Raises ``ValueError``, in words for the reader, when it cannot sign."""
    text = pasted.replace("\\n", "\n").strip()
    if block := PEM_BLOCK.search(text):  # pasted on one line, or out of an environment variable
        text = f"-----BEGIN {block[1]}-----\n{''.join(block[2].split())}\n-----END {block[1]}-----\n"
    try:
        key = serialization.load_pem_private_key(text.encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as error:
        raise ValueError(
            wording.say(
                "私钥无法识别：请粘贴完整的 PEM 文本（从 -----BEGIN PRIVATE KEY----- "
                "到 -----END PRIVATE KEY-----），并且不要给它设置口令"
            )
        ) from error
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError(
            wording.say(
                "这把私钥不是 Ed25519 密钥：请在 moomoo 的 AppKey 里选择 Ed25519 签名算法，"
                "并使用和上传的公钥配对的私钥"
            )
        )
    return key


def _account_told(row: dict[str, Any]) -> str:
    """An account as the reader is shown it when there is a choice to make: its number's end, its kind."""
    number = str(row.get("account_card_number") or row.get("account_id"))[-4:]
    if kind := row.get("acc_type"):
        return wording.say("…{number}（{kind}）", number=number, kind=kind)
    return wording.say("…{number}（账户）", number=number)


def _code(symbol: str) -> str:
    """A ticker as moomoo writes it: ``BRK-B`` and ``BRK.B`` are both ``US.BRK.B``."""
    return f"{MARKET}.{symbol.replace('-', '.')}"


def _ticker(code: str) -> str:
    """moomoo's code as a ticker. Another market's keeps its prefix, so it never passes for a US stock."""
    return code.removeprefix(f"{MARKET}.")


def _moment(stamp: Any, per_second: int) -> str | None:
    """A moomoo timestamp (milliseconds for prices, microseconds for trading) as stored everywhere else."""
    ticks = finite(stamp)
    return iso(datetime.fromtimestamp(ticks / per_second, UTC)) if ticks else None


def _article_url(row: dict[str, Any]) -> str:
    for field in ("source_url", "url"):
        address = row.get(field)
        if isinstance(address, str):
            address = address.strip()
            try:
                parsed = urlsplit(address)
                if parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None:
                    return address
            except ValueError:
                continue
    return ""


def _pdf_links(files: Any) -> list[str]:
    """Keep only public, unsigned PDF paths. No arbitrary news link becomes a request."""
    if not isinstance(files, list):
        return []
    urls = []
    for item in files[:10]:
        link = (item.get("url") or item.get("file_url")) if isinstance(item, dict) else item
        if not isinstance(link, str) or len(link) > 1024:
            continue
        try:
            target = urlsplit(link)
            if (
                target.scheme == "https"
                and target.hostname
                and not target.username
                and not target.password
                and not target.query
                and not target.fragment
                and not target.port
                and target.path.lower().endswith(".pdf")
                and re.fullmatch(r"[A-Za-z0-9./_~%+-]+", target.path)
                and any(
                    target.hostname.endswith("." + domain)
                    for domain in (
                        "moomoo.com",
                        "futunn.com",
                        "futunnnews.com",
                        "q4cdn.com",
                        "sec.gov",
                        "hkexnews.hk",
                    )
                )
            ):
                urls.append(link)
        except ValueError:
            continue
    return list(dict.fromkeys(urls))[:4]


def _article(row: Any, symbol: str, since_ms: float) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    uid, kind, title = row.get("news_id"), row.get("news_type"), row.get("title")
    if not all(isinstance(value, str) and value.strip() for value in (uid, kind, title)):
        return None
    try:
        stamp = finite(row.get("publish_time"))
        if stamp is None or stamp < since_ms:
            return None
        published = _moment(stamp, 1000)
    except (ValueError, OSError, OverflowError):
        return None
    if not published:
        return None
    summary, content, publisher = row.get("abstract"), row.get("content"), row.get("source")
    return {
        "uid": f"moomoo:{kind.strip().lower()}:{uid.strip()}",
        "source": "moomoo",
        "publisher": publisher.strip() if isinstance(publisher, str) and publisher.strip() else "moomoo",
        "title": title.strip(),
        "summary": html_to_text(summary, 600) if isinstance(summary, str) else "",
        "content": article_text(content, title) if isinstance(content, str) else "",
        **({"files": files} if (files := _pdf_links(row.get("files"))) else {}),
        "url": _article_url(row),
        "published_at": published,
        "symbols": [symbol],
    }


def _order(row: dict[str, Any]) -> dict[str, Any]:
    """A moomoo order in the words every broker's orders are shown in."""
    kind = str(row.get("order_type") or "")
    return {
        "id": str(row.get("order_id") or ""),
        "client_order_id": row.get("remark") or None,  # where ``submit_order`` put ours
        "symbol": _ticker(str(row.get("code") or "")),
        "side": SIDES.get(row.get("side"), str(row.get("side") or "").lower()),
        "type": TYPE_NAMES.get(kind, kind.lower()),
        "status": STATUSES.get(row.get("order_status"), "new"),
        "shares": finite(row.get("qty")),
        "filled": finite(row.get("dealt_qty")) or 0.0,
        "limit_price": finite(row.get("price")) or None,  # zero is moomoo's way of leaving a price out
        "stop_price": finite(row.get("aux_price")) or None,
        "time_in_force": str(row.get("time_in_force") or "").lower(),
        "extended_hours": (row.get("session") or REGULAR) != REGULAR,
        "order_class": "simple",
        "submitted_at": _moment(row.get("create_time"), 1_000_000),
        "legs": [],
    }


def _bar(row: dict[str, Any], interval: str, magnified: int) -> list[Any] | None:
    """One K-line row as a Bar: named by its day for daily and longer bars, else by its moment.

    NOT SETTLED BY THE DOCUMENTATION: whether a minute bar's ``time_key`` is the minute it opens,
    which is what the chart takes a bar's time to be, or the minute it closes. To be checked with a
    real key; if it is the close, this is the place to move it back by the bar's length.
    """
    stamp = finite(row.get("time_key"))
    prices = [row.get(key) for key in ("open", "high", "low", "close")]
    if not stamp or None in prices:
        return None
    volume = row.get("volume") or 0
    if interval in BY_DAY:
        # Filed under ``date`` where moomoo gives one, else under the New York day of the timestamp.
        day = str(row.get("date") or f"{datetime.fromtimestamp(stamp / 1000, MARKET_TZ):%Y%m%d}")
        moment: Any = f"{day[:4]}-{day[4:6]}-{'01' if interval == '1mo' else day[6:8]}"
    else:
        moment = int(stamp // 1000)
    return [moment, *prices, volume / magnified if magnified > 1 else volume]


class Unavailable(SourceError):
    """moomoo has nothing for this one symbol (it does not know it, does not cover it, or the
    history quota has no room for it); a symbol asked for alongside it may fare better."""


class Pacer:
    """Lets ``limit`` requests start within any ``window`` seconds; the rest wait their turn.

    Refreshing a watchlist's history is a request or more per stock, and a wide option chain is
    several snapshots. Waiting here costs a moment; being refused there costs the answer.
    """

    def __init__(
        self,
        limit: int,
        window: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        pause: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self._limit, self._window = limit, window
        self._clock, self._pause = clock, pause
        self._started: deque[float] = deque()
        self._ready_at: dict[str, float] = {}

    def defer(self, group: str, seconds: float) -> None:
        self._ready_at[group] = max(self._ready_at.get(group, 0.0), self._clock() + seconds)

    async def wait(self, *, group: str = "", spacing: float = 0.0) -> None:
        while True:
            now = self._clock()
            while self._started and now - self._started[0] >= self._window:
                self._started.popleft()
            ready_at = self._ready_at.get(group, now)
            if len(self._started) >= self._limit:
                ready_at = max(ready_at, self._started[0] + self._window)
            if ready_at <= now:
                self._started.append(now)
                if spacing:
                    self._ready_at[group] = now + spacing
                return
            await self._pause(ready_at - now)


class Moomoo:
    name = "moomoo"
    # The US permission level alone does not distinguish Nasdaq Basic from a
    # consolidated quote. A subscription level is not proof of NBBO coverage.
    execution_quotes = False
    label = "moomoo"
    chain_windows = True  # option_chain takes expiries= and strikes=

    def __init__(self, http: Http, app_key: str, private_key: str, account: str = "") -> None:
        """Raises ``ValueError``, in words for the reader, when the private key cannot be used."""
        self._http = http
        self._app_key = app_key.strip()
        self._key = _signing_key(private_key)
        self._wanted = account.strip()  # which account, when the AppKey sees several: the end of its number
        self.order_stream_state = "off"
        self._chosen: dict[str, str] | None = None
        self._ahead_ms: float | None = None  # moomoo's clock minus ours; None until it has been asked
        self._calendar_lock = asyncio.Lock()
        self._calendar: dict[str, list[dict[str, Any]]] = {}
        self._calendar_window: tuple[date, date] | None = None
        self._calendar_checked = 0.0
        # Each family of endpoints has an allowance of its own.
        self._pace = {family: Pacer(*PACE) for family in ("/quote", "/accounts")}

    # --- signed requests ----------------------------------------------------------------

    async def _synchronise(self) -> None:
        """Learn how far this clock is from moomoo's: a request stamped five seconds off is refused."""
        response = await self._http.request(
            "GET",
            f"{BASE_URL}{API}/server-time",
            source=self.name,
            attempts=2,  # unsigned and safe to retry
        )
        ensure_ok(response, self.name)
        try:
            theirs = finite(response.json().get("server_time_ms"))
        except (ValueError, AttributeError):
            theirs = None
        self._ahead_ms = theirs - time.time() * 1000 if theirs else 0.0

    def _signed(self, method: str, path: str, query: str, body: bytes) -> dict[str, str]:
        """The headers that sign exactly this request, as of now."""
        stamp = str(int(time.time() * 1000 + (self._ahead_ms or 0.0)))
        digest = hashlib.sha256(body).hexdigest() if body else ""
        signature = self._key.sign("\n".join((stamp, method, path, query, digest)).encode())
        headers = {
            "X-Api-Key": self._app_key,
            "Authorization": base64.b64encode(signature).decode(),
            "X-Timestamp": stamp,
            "X-Nonce": secrets.token_hex(16),
        }
        return headers | ({"Content-Type": "application/json"} if body else {})

    push_refresh_seconds = 300

    async def push_auth(self, *, refresh: bool = False) -> dict[str, Any]:
        """Both WebSockets sign a fresh timestamp and nonce every five minutes.
        https://open.moomoo.com/api/quote/push/auth
        https://open.moomoo.com/api/trading/trade_event_push/auth
        """
        if self._ahead_ms is None:
            await self._synchronise()
        stamp = int(time.time() * 1000 + (self._ahead_ms or 0))
        nonce = secrets.token_hex(16)
        sig = self._key.sign(f"{stamp}\n{nonce}\nWEBSOCKET\nws/auth".encode())
        return {
            "action": "refresh" if refresh else "auth",
            "data": {
                "auth_type": "appkey",
                "credential_id": self._app_key,
                "timestamp_ms": stamp,
                "nonce": nonce,
                "authorization": base64.b64encode(sig).decode(),
            },
        }

    def _checked(self, response: httpx.Response) -> Any:
        """What an answer carries, or the ``SourceError`` its envelope spells out."""
        if response.status_code >= 500:  # whatever its body says, a server in trouble has not answered
            ensure_ok(response, self.name)
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self._ensure_ok(response)
            raise SourceError(
                self.name, wording.say("答复无法识别（HTTP {status}）", status=response.status_code)
            )
        said_no = response.status_code if 400 <= response.status_code < 500 else None
        if body.get("s") == "ok":  # the account's endpoints
            return body.get("d")
        if body.get("s") == "error":
            errmsg = body.get("errmsg") or wording.say("没有说明原因")
            reason = wording.say("{detail}（moomoo 错误码 {code}）", detail=errmsg, code=body.get("errcode"))
            if body.get("need_order_confirm") or body.get("jump_url"):
                # moomoo wants a second yes of its own. The reader said yes to us once; saying it
                # again to moomoo for them would be answering a question they were never asked.
                reason = wording.say(
                    "moomoo 要求对这笔订单再确认一次（{reason}）。"
                    "看板不会替你确认：请到 moomoo 应用里下这笔单",
                    reason=reason,
                )
            raise SourceError(self.name, reason, said_no or 422)
        code = body.get("ret_code", body.get("code", 0))  # the price endpoints, and the gateway itself
        if code in (0, NO_DATA):
            self._ensure_ok(response)
            return body
        status, words = REFUSALS.get(code, (0, ""))
        detail = (body.get("error") or {}).get("message") or body.get("ret_msg") or body.get("message")
        problem = Unavailable if code in ONE_SYMBOL else SourceError
        said = wording.say(words) or wording.say(
            "{detail}（moomoo 错误码 {code}）", detail=detail or wording.say("请求没有成功"), code=code
        )
        raise problem(self.name, said, status or said_no)

    def _ensure_ok(self, response: httpx.Response) -> None:
        if response.status_code == 401:  # the one failure the reader can fix, so say how
            raise SourceError(self.name, wording.say(UNSIGNED), 401)
        ensure_ok(response, self.name)

    async def _send(
        self,
        method: str,
        path: str,
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        *,
        once: bool = False,
    ) -> Any:
        """One signed request and what it carried.

        The query and the body are put into bytes here, once, and those bytes are what is signed and
        what is sent. A read whose signature moomoo will not take is tried one more time after
        another look at its clock, signed afresh. A news page can also be retried once on a rate
        limit or gateway timeout, through the same pacer and with a fresh signature and nonce.
        ``once`` is for whatever changes the account: it leaves a single time.
        """
        asked = urlencode(query or {})
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode() if body else b""
        pacer = self._pace["/accounts" if path.startswith(f"{API}/accounts") else "/quote"]
        news = method == "GET" and path == NEWS_PATH
        retry_signature, retry_news = not once, news and not once
        while True:
            if self._ahead_ms is None:
                await self._synchronise()
            await pacer.wait(group=path, spacing=NEWS_SPACING if news else 0.0)
            response = None
            try:
                response = await self._http.request(
                    method,
                    f"{BASE_URL}{path}{'?' if asked else ''}{asked}",
                    source=self.name,
                    attempts=1,  # a transport retry would carry the same moment and the same nonce
                    return_statuses=(429,) if news else (),
                    headers=self._signed(method, path, asked, payload),
                    content=payload or None,
                    follow_redirects=False,  # a signature is for one address
                )
                return self._checked(response)
            except SourceError as error:
                if (
                    news
                    and error.status == 429
                    and response is not None
                    and not isinstance(error, Unavailable)
                ):
                    delay = finite(response.headers.get("Retry-After"))
                    if delay is None or delay < 0:
                        delay = NEWS_BACKOFF
                    pacer.defer(path, max(NEWS_SPACING, delay))
                    if retry_news:
                        retry_news = False
                        continue
                    raise SourceError(self.name, wording.say(THROTTLED), 429) from error
                if error.status == 504 and retry_news:
                    retry_news = False
                    pacer.defer(path, NEWS_SPACING)
                    continue
                if error.status != 401:
                    raise
                self._ahead_ms = None  # the one refusal another look at the clock can cure
                if not retry_signature:
                    raise
                retry_signature = False

    # --- the market source --------------------------------------------------------------

    @property
    def feeds(self) -> dict[str, str]:
        return {"stocks": "moomoo", "options": "moomoo"}

    async def check(self) -> None:
        """Raise SourceError when the AppKey does not work, or works but may not read US prices."""
        if "SPY" not in await self.quotes(["SPY"]):
            raise SourceError(
                self.name, wording.say("连上了，但读不到美股报价：请确认这个 AppKey 开通了行情权限"), 403
            )

    async def news(self, symbols: list[str], since: datetime, max_pages: int = 10) -> list[dict[str, Any]]:
        """News linked by moomoo to the requested stocks, once per article with all its matching symbols."""
        articles: dict[str, dict[str, Any]] = {}
        async for batch in self.news_pages(symbols, since, max_pages, whole_symbol=True):
            for item in batch:
                existing = articles.setdefault(item["uid"], item)
                for symbol in item["symbols"]:
                    if symbol not in existing["symbols"]:
                        existing["symbols"].append(symbol)
        return sorted(articles.values(), key=lambda item: item["published_at"], reverse=True)

    async def news_pages(
        self, symbols: list[str], since: datetime, max_pages: int, *, whole_symbol: bool = False
    ) -> AsyncIterator[list[dict[str, Any]]]:
        """Poll page by page. A historical read still omits an unavailable symbol as a whole."""
        since_ms = since.timestamp() * 1000
        answered, unavailable = False, None
        for symbol in dict.fromkeys(symbols):
            found = []
            try:
                async for page in self._security_news(symbol, since_ms, max_pages):
                    if whole_symbol:
                        found.extend(page)
                    else:
                        yield page
            except Unavailable as error:
                unavailable = error
                if not whole_symbol:
                    yield []  # the poller can stop here if this connection was replaced
                continue
            answered = True
            if found:
                yield found
        if unavailable and not answered:
            raise unavailable

    async def _security_news(
        self, symbol: str, since_ms: float, max_pages: int
    ) -> AsyncIterator[list[dict[str, Any]]]:
        query = {"code": _code(symbol)}
        seen_flags: set[str] = set()
        for _ in range(max_pages):
            body = await self._send("GET", NEWS_PATH, query)
            if isinstance(body, dict) and body.get("ret_code") == NO_DATA:
                yield []
                break
            data = body.get("data") if isinstance(body, dict) else None
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                raise SourceError(self.name, wording.say("个股新闻接口没有返回可识别的新闻列表"))
            # An older story may precede a newer one, even on the same page.
            yield [item for row in data["items"] if (item := _article(row, symbol, since_ms))]
            paging = body.get("pagination")
            if not isinstance(paging, dict) or paging.get("completed") is not False:
                break
            flag = paging.get("page_flag")
            if not isinstance(flag, str) or not flag or flag in seen_flags:
                break
            seen_flags.add(flag)
            query["page_flag"] = flag

    async def _listing(self, endpoint: str, **query: Any) -> list[dict[str, Any]]:
        body = await self._send("GET", f"{API}/quote/{endpoint}", {"market": MARKET, **query})
        data = body.get("data") if isinstance(body, dict) else None
        rows = data.get("items") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise SourceError(self.name, wording.say("读不到 moomoo 的数据列表"))
        return [
            row
            for row in rows
            if isinstance(row, dict)
            and isinstance(row.get("code"), str)
            and row["code"].startswith("US.")
            and len(row["code"]) > 3
        ]

    async def movers(self, top: int = 10) -> dict[str, list[dict[str, Any]]]:
        """Regular-session US movers. The top-movers resource has no most-active list.
        https://open.moomoo.com/api/quote/rank/rank-top-movers
        """
        result = {}
        for kind, direction in (("gainers", "DESCENDING"), ("losers", "ASCENDING")):
            rows = await self._listing("rank/top-movers", sort_dir=direction, page_size=min(max(top, 1), 200))
            result[kind] = [
                {"symbol": _ticker(row["code"]), "price": price, "percent_change": change}
                for row in rows
                if (price := finite(row.get("cur_price")))
                and price > 0
                and (change := finite(row.get("change_ratio"))) is not None
            ][:top]
        return result

    async def earnings_dates(
        self, symbols: list[str], start: date, end: date
    ) -> dict[str, list[dict[str, Any]]]:
        """The calendar is market-wide, up to 1,000 entries a day. Fetch once per window.
        https://open.moomoo.com/api/quote/calendar/earnings-calendar
        """
        if not symbols or start > end:
            return {}
        sessions = {"BEFORE": "before_open", "AFTER": "after_close"}
        async with self._calendar_lock:
            if self._calendar_window != (start, end) or time.monotonic() - self._calendar_checked >= 3600:
                found: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
                day = start
                while day <= end:
                    until = min(day + timedelta(days=6), end)
                    rows = await self._listing(
                        "earnings-calendar",
                        begin_date=day.isoformat(),
                        end_date=until.isoformat(),
                        count=1000,
                    )
                    for row in rows:
                        try:
                            at = date.fromisoformat(str(row.get("earnings_date")))
                        except ValueError:
                            continue
                        if day <= at <= until:
                            found[row["code"]][at.isoformat()] = {
                                "date": at.isoformat(),
                                "session": sessions.get(str(row.get("pub_type"))),
                                # Numeric zero can mean either unpublished or a genuine zero.
                                "reported": row.get("published") is True,
                            }
                    day = until + timedelta(days=1)
                self._calendar = {code: [rows[k] for k in sorted(rows)] for code, rows in found.items()}
                self._calendar_window, self._calendar_checked = (start, end), time.monotonic()
            return {symbol: self._calendar.get(_code(symbol), []) for symbol in symbols}

    async def earnings_readings(self, symbol: str, day: date) -> list[dict[str, Any]]:
        """Do not interpret undocumented zero sentinels as actuals or expectations."""
        rows = await self._listing(
            "earnings-calendar", begin_date=day.isoformat(), end_date=day.isoformat(), count=1000
        )
        readings = []
        for row in rows:
            if row["code"] != _code(symbol) or row.get("earnings_date") != day.isoformat():
                continue
            reported = row.get("published") is True
            readings.append(
                {
                    "date": day.isoformat(),
                    "period": str(row.get("period_text") or "")[:32],
                    "reported": reported,
                    "session": row.get("pub_type"),
                    **{
                        f"{metric}_{which}": (finite(row.get(f"{metric}_{which}")) or None)
                        if reported or which == "predict"
                        else None
                        for metric in ("eps", "revenue", "ebit")
                        for which in ("actual", "predict")
                    },
                }
            )
        return readings

    async def economic_readings(self, day: date) -> list[dict[str, Any]]:
        """The gateway filters UTC+8 dates. Keep exactly the requested New York day, DST included."""
        # A New York day always straddles two dates in UTC+8.
        query = {
            "begin_date": day.isoformat(),
            "end_date": (day + timedelta(days=1)).isoformat(),
            "tab_type": "ECONOMIC_DATA",
            "market": "US",
            "page_size": 100,
        }
        found = []
        seen = set()
        for _ in range(5):
            packet = await self._send("GET", f"{API}/quote/economic-calendar/list", query)
            data = packet.get("data") or {}
            for row in data.get("items") or []:
                if (
                    not isinstance(row, dict)
                    or row.get("item_type") != "ECONOMIC_DATA"
                    or not row.get("title")
                ):
                    continue
                try:
                    moment = datetime.fromtimestamp(float(row.get("timestamp")), UTC)
                except (TypeError, ValueError, OverflowError, OSError):
                    continue
                if market_day(moment) == day:
                    found.append(
                        {
                            "published_at": iso(moment),
                            **{
                                k: str(row.get(k) if row.get(k) is not None else "").strip()[:180] or None
                                for k in ("article_id", "title", "previous", "consensus", "actual")
                            },
                        }
                    )
            paging = packet.get("pagination") or data.get("pagination") or {}
            cursor = paging.get("page_flag")
            if (
                paging.get("completed") is not False
                or not isinstance(cursor, str)
                or not cursor
                or cursor in seen
            ):
                break
            seen.add(cursor)
            query["page_flag"] = cursor
        return sorted(found, key=lambda x: x["published_at"])

    async def estimates(self, symbol: str, metric: str) -> list[dict[str, Any]]:
        """Financial estimates are distinct from analyst ratings or the price target."""
        if metric not in ("EPS_GAAP", "EBIT", "REVENUE", "NET_INCOME_GAAP"):
            raise ValueError("unknown estimate type")
        packet = await self._send(
            "GET",
            f"{API}/quote/{_code(symbol)}/financials/estimate",
            {"estimate_type": metric, "period_type": "QUARTERLY", "hist_count": 2, "fut_count": 2},
        )
        data = packet.get("data") or {}
        if data.get("period_type") not in (None, "QUARTERLY"):
            return []
        return [
            {
                "metric": metric,
                "period": f"{row['fiscal_year']}Q{row['fiscal_quarter']}",
                "currency": row.get("currency") or data.get("currency"),
                "actual": finite(row.get("actual_value")) if series == "historical_estimates" else None,
                "consensus": finite(row.get("consensus_mean")),
                "analysts": finite(row.get("num_analysts")),
                "forecast": series == "future_estimates",
            }
            for series in ("historical_estimates", "future_estimates")
            for row in data.get(series) or []
            if isinstance(row, dict)
            and row.get("fiscal_quarter") in (1, 2, 3, 4)
            and re.fullmatch(r"20\d\d", str(row.get("fiscal_year")))
        ]

    async def top_holdings(self, symbol: str) -> dict[str, Any] | None:
        """Reported percentages, not fractions, fund returns or net subscriptions."""
        packet = await self._send("GET", f"{API}/quote/{_code(symbol)}/etf/top-holdings")
        data = packet.get("data") or {}
        when = _moment(data.get("update_time"), 1000)
        rows = [
            {
                "code": _ticker(r["code"]) if r.get("code") else "",
                "name": r.get("holding_name"),
                "weight_pct": pct,
            }
            for r in (data.get("items") or [])[:10]
            if isinstance(r, dict) and (pct := finite(r.get("holding_rate"))) is not None and 0 <= pct <= 100
        ]
        return {"as_of": when, "holdings": rows} if when and rows else None

    async def _snapshots(self, codes: list[str]) -> list[dict[str, Any]]:
        """Snapshots of whatever moomoo knows among ``codes``; a code it does not know is simply absent."""
        found: list[dict[str, Any]] = []
        for start in range(0, len(codes), SNAPSHOT_CODES):
            asked = {"code_list": codes[start : start + SNAPSHOT_CODES]}
            try:
                body = await self._send("POST", f"{API}/quote/snapshot", body=asked)
            except SourceError as error:
                if error.status != 404:  # not one of these codes exists: that is an empty answer
                    raise
                continue
            found += (body.get("data") or {}).get("snapshot_list") or []
        return found

    async def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        asked = {_code(symbol): symbol for symbol in symbols}
        today = market_day().isoformat()
        quotes = {}
        for snapshot in await self._snapshots(list(asked)):
            price = finite(snapshot.get("last_price"))
            if not price or snapshot.get("code") not in asked:
                continue
            # Until today's session has printed, the snapshot is still the last finished one: its last
            # price is the close today is measured against, and nothing has traded yet today.
            printed = (snapshot.get("data_date") or today) == today
            prev_close = finite(snapshot.get("prev_close_price")) if printed else price
            quotes[asked[snapshot["code"]]] = {
                "price": price,
                "prev_close": prev_close or None,
                "change_pct": pct_change(price, prev_close),
                "day_volume": (finite(snapshot.get("volume")) or 0.0) if printed else 0.0,
                "as_of": _moment(snapshot.get("update_time"), 1000),
                "bid": finite(snapshot.get("bid_price")) or None,  # zero means no quote on that side
                "ask": finite(snapshot.get("ask_price")) or None,
            }
        return quotes

    async def daily_bars(self, symbols: list[str], start: date) -> dict[str, list[list[Any]]]:
        return await self.bars(symbols, start, "1d")

    async def bars(
        self, symbols: list[str], start: date | datetime, interval: str
    ) -> dict[str, list[list[Any]]]:
        """[time, open, high, low, close, volume]; time is a day for 1d and longer, else epoch seconds.

        History is asked for one stock at a time. A stock moomoo has no bars for is left empty, so
        that it cannot cost the others theirs; when none of them has any, the reason is raised.
        """
        bars: dict[str, list[list[Any]]] = {symbol: [] for symbol in symbols}
        without: Unavailable | None = None
        for symbol in symbols:
            try:
                bars[symbol] = await self._history(symbol, start, interval)
            except Unavailable as error:
                without = error
        if without and not any(bars.values()):
            raise without
        return bars

    async def _history(self, symbol: str, start: date | datetime, interval: str) -> list[list[Any]]:
        by_moment = interval not in BY_DAY
        first = start.astimezone(MARKET_TZ).date() if isinstance(start, datetime) else start
        asked = {
            "start": first.isoformat(),
            # A day's minutes end where the next day begins; a daily bar belongs to its own date.
            "end": (market_day() + timedelta(days=by_moment)).isoformat(),
            "ktype": KTYPES[interval],
            "autype": 1,  # adjusted for splits and dividends, as every other source's bars are
            "num": KLINE_BARS,
            "extended_time": int(by_moment),  # the chart decides whether to show the extended hours
        }
        path = f"{API}/quote/{quote(_code(symbol), safe='')}/history-kline"
        found: dict[Any, list[Any]] = {}
        cursor: dict[str, Any] = {}
        for _ in range(KLINE_PAGES):  # pages walk back from the newest bar towards ``start``
            body = await self._send("GET", path, asked | cursor)
            data, paging = body.get("data") or {}, body.get("pagination") or {}
            magnified = 10 ** int(finite(data.get("volume_precision")) or 0)  # volume arrives times this
            for row in data.get("kline_list") or []:
                if bar := _bar(row, interval, magnified):
                    found[bar[0]] = bar
            # moomoo's own token where it issues one, else the time to carry on from.
            token, older = paging.get("next_page_token"), data.get("next_time")
            turned = {"page_token": token} if token else {"next_time": older}
            if not paging.get("has_more") or not (token or older) or turned == cursor:
                break
            cursor = turned
        since = int(start.timestamp()) if isinstance(start, datetime) and by_moment else None
        # The documentation shows a page oldest bar first but does not promise it: sorted here,
        # whatever order the pages and the bars within them came in, and each moment kept once.
        return [found[moment] for moment in sorted(found) if since is None or moment >= since]

    async def option_chain(
        self,
        symbol: str,
        spot: float,
        *,
        expiries: tuple[date, date] | None = None,
        strikes: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        today = market_day()
        start, end = expiries or (today + timedelta(days=1), today + timedelta(days=CHAIN_DAYS))
        low, high = strikes or (spot * (1 - CHAIN_STRIKE_WINDOW), spot * (1 + CHAIN_STRIKE_WINDOW))
        path = f"{API}/quote/{quote(_code(symbol), safe='')}/option-chain"
        listed: dict[str, list[dict[str, Any]]] = defaultdict(list)  # expiry -> its contracts in the window
        for _ in range(CHAIN_CALLS):
            body = await self._send("GET", path, {"start": start.isoformat(), "end": end.isoformat()})
            page = (body.get("data") or {}).get("option_chain") or []
            for row in page:
                strike, named = finite(row.get("strike_price")), row.get("code") and row.get("strike_time")
                if named and row.get("option_type") in ("CALL", "PUT") and strike and low <= strike <= high:
                    listed[row["strike_time"]].append(row | {"strike_price": strike})
            answered = {row["strike_time"] for row in page if row.get("strike_time")}
            try:  # an answer holds twenty expiries at most, nearest first: the rest are asked for next
                start = date.fromisoformat(max(answered, default="")) + timedelta(days=1)
            except ValueError:
                break
            if len(answered) < CHAIN_EXPIRIES or start > end:
                break
        # A chain that expires every day is thousands of contracts. Each expiry keeps those nearest the
        # money, which is where the implied move and the skew are read.
        each = CHAIN_CONTRACTS // max(len(listed), 1)
        kept = {
            row["code"]: row
            for rows in listed.values()
            for row in sorted(rows, key=lambda row: abs(row["strike_price"] - spot))[:each]
        }
        contracts = []
        for snapshot in await self._snapshots(list(kept)):
            row = kept.get(snapshot.get("code"))
            if row is not None:
                contracts.append(self._contract(symbol, row, snapshot))
        return contracts

    def _contract(self, symbol: str, row: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
        """One contract of a chain: ``row`` as the chain lists it, ``snapshot`` as it is quoted."""
        implied = finite(snapshot.get("option_implied_volatility"))
        contract = {
            "symbol": _ticker(row["code"]),
            "kind": "call" if row["option_type"] == "CALL" else "put",
            "strike": row["strike_price"],
            "expiry": row["strike_time"],
            "bid": finite(snapshot.get("bid_price")),
            "ask": finite(snapshot.get("ask_price")),
            "last": finite(snapshot.get("last_price")),
            "iv": implied / 100 if implied else None,  # moomoo quotes it in percent
            "delta": finite(snapshot.get("delta")),
            "gamma": finite(snapshot.get("gamma")),
            "volume": finite(snapshot.get("volume")) or 0.0,
            "open_interest": finite(snapshot.get("option_open_interest")),
        }
        if row.get("stock_owner") or row.get("option_standard_type"):
            owner = row.get("stock_owner")
            shares = finite(row.get("lot_size"))
            multiplier = finite(snapshot.get("option_contract_multiplier"))
            contract["plan_quote"] = {
                "underlying": symbol if owner == _code(symbol) else None,
                # update_time spans all sessions and is not the timestamp of these bid/ask fields.
                "snapshot_update_ms": finite(snapshot.get("update_time")),
                "quote_at": None,
                "quote_feed": "moomoo_snapshot",
                "multiplier": multiplier,
                "deliverable_shares": shares,
                "standard": (
                    owner == _code(symbol)
                    and row.get("option_standard_type") == "STANDARD"
                    and shares == multiplier == finite(snapshot.get("option_contract_size")) == 100
                ),
                "style": str(snapshot.get("option_area_type") or "").lower(),
            }
        return contract

    async def analysis_chain(self, symbol: str, spot: float) -> dict[str, Any]:
        """Every contract moomoo lists for ``symbol`` that has not expired, for an analysis to read.

        The chain is listed first: an answer holds twenty expiries at most, nearest first, so the
        next is asked for from the day after the last one answered, with no last day named, until
        an answer comes back empty - that, and nothing short of it, is the end of the listing.
        Every contract so listed is returned, whatever its strike. The quotes are then asked for
        four hundred contracts at a time, those nearest ``spot`` first, within the pace this
        adapter keeps to; what the requests of one read do not reach, and what moomoo refuses or
        fails to quote, stays in the answer with its quote empty, and ``issues`` says which it
        was. What ``sources`` says of an AnalysisChain is what comes back; ``option_chain`` is not
        changed by any of this.

        The Greeks beside delta and gamma, and the sizes of the bid and ask, are looked for under
        names that follow the pattern of the fields already read (``theta``, ``vega``, ``rho``,
        ``bid_vol``, ``ask_vol``). They were not checked against an answer of moomoo's: where it
        words them otherwise they are None, never a guess. The snapshot does not say when its
        bid and ask were made, so ``quote_at`` is never filled.
        """
        path = f"{API}/quote/{quote(_code(symbol), safe='')}/option-chain"
        listed: dict[str, dict[str, Any]] = {}
        issues: list[str] = []
        unread = 0
        start, whole = market_day(), False
        for asked in range(WHOLE_CHAIN_CALLS):
            try:
                body = await self._send("GET", path, {"start": start.isoformat()})
            except SourceError as error:
                if not asked or error.status == 401:
                    raise  # nothing is listed yet, or the key itself is refused
                issues.append("expiry_page_failed")
                break
            if body.get("ret_code", body.get("code")) == NO_DATA:
                whole = True
                break
            data = body.get("data")
            page = data.get("option_chain") if isinstance(data, dict) else None
            if not isinstance(page, list):
                issues.append("expiry_page_failed")
                break
            if not page:
                whole = True
                break
            answered: set[date] = set()
            for row in page:
                row = row if isinstance(row, dict) else {}
                strike = finite(row.get("strike_price"))
                try:
                    day = date.fromisoformat(str(row.get("strike_time")))
                except ValueError:
                    day = None
                if not (day and row.get("code") and row.get("option_type") in ("CALL", "PUT") and strike):
                    unread += 1
                    continue
                answered.add(day)
                listed.setdefault(row["code"], row | {"strike_price": strike})
            if not answered or max(answered) < start:
                break  # an answer that does not move on is no proof the listing has ended
            start = max(answered) + timedelta(days=1)
        if not whole and not issues:
            issues.append("expiry_page_limit")
        if unread:
            issues.append("unreadable_contracts")

        # The quotes, nearest the money first: what the requests do not reach is the far wings.
        codes = sorted(listed, key=lambda code: abs(listed[code]["strike_price"] - spot))
        quoted: dict[str, dict[str, Any]] = {}
        chunks = [codes[at : at + SNAPSHOT_CODES] for at in range(0, len(codes), SNAPSHOT_CODES)]
        asked_all = len(chunks) <= WHOLE_CHAIN_SNAPSHOTS
        if not asked_all:
            issues.append("snapshot_budget")
        for chunk in chunks[:WHOLE_CHAIN_SNAPSHOTS]:
            try:
                body = await self._send("POST", f"{API}/quote/snapshot", body={"code_list": chunk})
            except SourceError as error:
                if error.status == 404:  # not one of these codes is quoted: that is an empty answer
                    continue
                if error.status == 401:
                    raise
                # Nothing more is asked: a source that is throttling or failing is not pressed.
                refused = error.refused and error.status != 429
                issues.append("snapshot_refused" if refused else "snapshot_failed")
                asked_all = False
                break
            for snapshot in (body.get("data") or {}).get("snapshot_list") or []:
                if isinstance(snapshot, dict) and snapshot.get("code") in listed:
                    quoted[snapshot["code"]] = snapshot
        contracts = []
        for code, row in listed.items():
            snapshot = quoted.get(code)
            contract = self._contract(symbol, row, snapshot or {})
            # ``option_chain`` reads a missing volume as none traded; here nothing is said for it.
            contract["volume"] = finite((snapshot or {}).get("volume"))
            contracts.append(
                analysis_contract(
                    contract,
                    theta=finite((snapshot or {}).get("theta")),
                    vega=finite((snapshot or {}).get("vega")),
                    rho=finite((snapshot or {}).get("rho")),
                    bid_size=finite((snapshot or {}).get("bid_vol")),
                    ask_size=finite((snapshot or {}).get("ask_vol")),
                    feed="moomoo_snapshot" if snapshot else None,
                )
            )
        return analysis_answer(contracts, complete=whole and asked_all and not unread, issues=issues)

    # --- the broker -----------------------------------------------------------------------

    async def order_events(self) -> AsyncIterator[dict[str, Any]]:
        """Authentication implicitly subscribes to *all* the user's accounts. Discard other accounts
        and let a matching notification wake the account reader. Never infer fills from the socket.
        https://open.moomoo.com/api/trading/trade_event_push/data-format
        """
        self.order_stream_state = "connecting"
        seen: deque[str] = deque(maxlen=256)
        try:
            account = (await self._account())["id"]
            async with socket("wss://webapi-trade.moomoo.com/ws") as ws:
                self.order_stream_state = "connected"
                async with asyncio.timeout(15):
                    await ws.send(json.dumps(await self.push_auth()))
                    reply = json.loads(await ws.recv())
                session = reply.get("session_id") if isinstance(reply, dict) else None
                if not session:
                    self.order_stream_state = "refused"
                    return
                self.order_stream_state = "live"
                refresh = time.monotonic() + self.push_refresh_seconds
                awaiting = False
                while True:
                    if time.monotonic() >= refresh:
                        if awaiting:
                            return  # the last signed refresh was never acknowledged
                        await ws.send(json.dumps(await self.push_auth(refresh=True)))
                        refresh = time.monotonic() + 15
                        awaiting = True
                    try:
                        async with asyncio.timeout(max(0, refresh - time.monotonic())):
                            event = json.loads(await ws.recv())
                    except TimeoutError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get("session_id") == session:
                        if awaiting:
                            refresh = time.monotonic() + self.push_refresh_seconds
                            awaiting = False
                        continue
                    if "code" in event:
                        if event["code"] in (4000, 4001, 4002, 4003, 4004):
                            self.order_stream_state = "refused"
                        return
                    user, order, uid = event.get("user_info"), event.get("order_info"), event.get("event_id")
                    if (
                        not isinstance(user, dict)
                        or str(user.get("acc_id")) != account
                        or not isinstance(order, dict)
                        or not order.get("order_id")
                        or not isinstance(uid, str)
                        or not uid
                        or uid in seen
                        or not str(event.get("event_type")).startswith("EVENT_")
                    ):
                        continue
                    seen.append(uid)
                    code = order.get("code")
                    symbol = _ticker(code) if isinstance(code, str) and code.startswith("US.") else None
                    yield {"event": "update", "order": {"symbol": symbol}}
        except (SourceError, InvalidStatus) as error:
            code = error.response.status_code if isinstance(error, InvalidStatus) else error.status
            if code in (400, 401, 403):
                self.order_stream_state = "refused"
        finally:
            if self.order_stream_state != "refused":
                self.order_stream_state = "down"

    async def _account(self) -> dict[str, str]:
        """The account every broker call is about, ``{id, number}``, chosen once.

        moomoo's own advice is never to take the first of several: an AppKey that sees more than one
        account able to trade US stocks is asked which, and until the reader says, none is used.
        """
        if self._chosen is None:
            answer = await self._send("GET", f"{API}/accounts/authorized_trd_accs") or {}
            seen_by_key = answer.get("accounts") or []
            able = [row for row in seen_by_key if US_STOCKS in (row.get("enable_market") or [])]
            numbers = ("account_id", "account_card_number")
            mine = [
                row
                for row in able
                if not self._wanted or any(str(row.get(key) or "").endswith(self._wanted) for key in numbers)
            ]
            if len(mine) != 1:
                seen = wording.joined(map(_account_told, able))
                if not able:
                    problem = wording.say("这个 AppKey 名下没有可以交易美股的账户")
                elif not mine:
                    problem = wording.say(
                        "没有账户号或卡号以 {wanted} 结尾的美股账户，能看到的有：{seen}",
                        wanted=self._wanted,
                        seen=seen,
                    )
                else:
                    problem = wording.say(
                        "这个 AppKey 名下有 {count} 个美股账户（{seen}）："
                        "请在设置的“账户”一栏填上要用的那个卡号的后几位",
                        count=len(mine),
                        seen=seen,
                    )
                raise SourceError(self.name, problem)
            (only,) = mine
            self._chosen = {
                "id": str(only["account_id"]),
                "number": str(only.get("account_card_number") or ""),
            }
        return self._chosen

    async def _listed(
        self,
        name: str,
        under: str,
        size: int,
        pages: int,
        enough: Callable[[list[dict[str, Any]]], bool] = lambda rows: False,
    ) -> list[dict[str, Any]]:
        """One of the account's lists (its rows are ``under`` that key), latest first as moomoo keeps
        it, page by page until it is all there, ``pages`` were read, or what was read is ``enough``."""
        path = f"{API}/accounts/{(await self._account())['id']}/{name}"
        found: list[dict[str, Any]] = []
        flag = ""
        for _ in range(pages):
            asked = {"trd_market": MARKET, "page_size": size} | ({"page_flag": flag} if flag else {})
            page = await self._send("GET", path, asked) or {}
            found += [row for row in page.get(under) or [] if isinstance(row, dict)]
            flag = page.get("page_flag") or ""
            if page.get("completed", True) or not flag or enough(found):
                break
        return found

    async def account(self) -> dict[str, Any]:
        """Balances of the account the AppKey trades in. Raises SourceError when it cannot read one."""
        chosen = await self._account()
        funds = await self._send("GET", f"{API}/accounts/{chosen['id']}/funds", {"currency": "USD"}) or {}
        return {
            # Which account this is: an order confirmed for one account must never reach another.
            "id": chosen["id"],
            "number": chosen["number"],
            "paper": False,  # moomoo's practice accounts live behind other endpoints, not read here
            "equity": finite(funds.get("total_assets")),
            "last_equity": None,  # moomoo does not say what the account was worth at the last close
            "cash": finite(funds.get("cash")),
            "buying_power": finite(funds.get("power")),
            "currency": funds.get("currency") or "USD",
        }

    async def positions(self) -> list[dict[str, Any]]:
        """Open US stock positions; shares are negative for a short. The cost is moomoo's diluted cost."""
        chosen = await self._account()
        positions = []
        held = await self._send("GET", f"{API}/accounts/{chosen['id']}/positions")
        if not isinstance(held, list):
            raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
        for row in held:
            if not isinstance(row, dict) or not row.get("security_type") or not row.get("code"):
                raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
            code = str(row.get("code") or "")
            shares, cost = finite(row.get("qty")), finite(row.get("cost_price"))
            american = row.get("security_type") == "STOCK" and code.startswith(f"{MARKET}.")
            if american and shares is None:
                raise SourceError(self.name, wording.say("券商持仓列表不完整，无法确认持仓。"))
            if not american or not shares:
                continue
            short, value = row.get("position_side") == "SHORT", finite(row.get("market_val"))
            gain = finite(row.get("pl_ratio")) if row.get("pl_ratio_valid", True) else None
            positions.append(
                {
                    "symbol": _ticker(code),
                    "shares": -abs(shares) if short else abs(shares),
                    "available": finite(row.get("can_sell_qty")),
                    "cost_basis": cost if row.get("cost_price_valid", True) else None,
                    "price": finite(row.get("nominal_price")),
                    "market_value": None if value is None else -abs(value) if short else abs(value),
                    "unrealised_pl": finite(row.get("pl_val")) if row.get("pl_val_valid", True) else None,
                    "unrealised_pct": gain,  # already in percent
                    "day_change_pct": None,  # not part of a position here: the quote carries the day's change
                }
            )
        return positions

    async def fills(self, known: str = "", pages: int = 10) -> list[dict[str, Any]]:
        """The account's executions, newest first, back to the one called ``known`` or for ``pages`` pages.

        Today's list and the ninety-day one are both read, since the documentation does not say that
        the second holds the first; an execution in both is counted once.
        """

        def reached(rows: list[dict[str, Any]]) -> bool:
            return bool(known) and any(row.get("deal_id") == known for row in rows)

        executed: dict[str, tuple[float, dict[str, Any]]] = {}
        for name in ("order_fills", "fills_history"):
            for row in await self._listed(name, "order_fills", FILL_PAGE, pages, reached):
                shares, price = finite(row.get("qty")), finite(row.get("price"))
                at = finite(row.get("create_time"))
                if not (row.get("deal_id") and shares and price and at) or row.get("status") == "CANCELLED":
                    continue  # a cancelled execution never happened
                executed[row["deal_id"]] = (
                    at,
                    {
                        "id": row["deal_id"],
                        "at": _moment(at, 1_000_000),
                        "symbol": _ticker(str(row.get("code") or "")),
                        "side": SIDES.get(row.get("trd_side"), "sell"),
                        "shares": abs(shares),
                        "price": price,
                        "order_id": row.get("order_id"),
                    },
                )
        newest = [fill for _, fill in sorted(executed.values(), key=lambda traded: traded[0], reverse=True)]
        ids = [fill["id"] for fill in newest]
        return newest[: ids.index(known)] if known in ids else newest

    async def _working(self) -> list[dict[str, Any]]:
        """The orders still working, as moomoo words them."""
        recent = await self._listed("orders", "orders", ORDER_PAGE, RECENT_PAGES)
        return [row for row in recent if STATUSES.get(row.get("order_status"), "new") in WORKING]

    async def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        """Orders still working for one symbol, or for every symbol when none is named, newest first."""
        working = [row for row in await self._working() if not symbol or row.get("code") == _code(symbol)]
        return sorted(map(_order, working), key=lambda order: order["submitted_at"] or "", reverse=True)

    async def clock(self) -> dict[str, Any]:
        """US market state, never a local weekday guess. SPY identifies the exchange session.
        https://open.moomoo.com/api/quote/basic-data/market-state
        """
        body = await self._send("POST", f"{API}/quote/market-state", body={"code_list": ["US.SPY"]})
        data = body.get("data") if isinstance(body, dict) else None
        rows = data.get("market_state_list") if isinstance(data, dict) else None
        if isinstance(rows, list) and len(rows) == 1 and isinstance(row := rows[0], dict):
            state = row.get("market_state")
            if row.get("code") == "US.SPY" and state in (
                "MORNING",
                "AFTERNOON",
                "REST",
                "CLOSED",
                "PRE_MARKET_BEGIN",
                "PRE_MARKET_END",
                "AFTER_HOURS_BEGIN",
                "AFTER_HOURS_END",
                "OVERNIGHT",
            ):
                return {"open": state in ("MORNING", "AFTERNOON"), "next_open": None}
        raise SourceError(self.name, wording.say("读不到 moomoo 的交易时钟"))

    def unsupported(self, request: dict[str, Any]) -> str | None:
        """Why this broker would not take ``request``, said before the reader confirms it; None: it would."""
        if request.get("order_class") == "oco":
            return wording.say(
                "moomoo 的接口不能把持仓的止盈和止损合成一张单："
                "请只挂其中一头，另一头由看板盯着、到价提醒你。"
            )
        if (
            request.get("order_class", "simple") != "simple"
            or "take_profit" in request
            or "stop_loss" in request
        ):
            return wording.say("moomoo 的接口不能随买单附带止盈止损：请去掉它们，买入成交后再单独挂止损单。")
        if request.get("type") not in ORDER_TYPES:
            return wording.say("moomoo 账户目前只支持市价、限价、止损和止损限价单。")
        return None

    async def submit_order(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send one order. ``request`` carries a ``client_order_id``, kept in the order's remark.

        A ``SourceError`` that is ``refused`` or ``undelivered`` means nothing was placed. Any other
        means nobody knows: moomoo's orders are not idempotent, so the order is looked for once by
        its remark and, when it cannot be seen, reported as unanswered and never as safe to resend.
        """
        if problem := self.unsupported(request):
            raise SourceError(self.name, problem, 422)
        try:  # what must be known first is read first, so that no failure of it is taken for the order's
            chosen = await self._account()
            if self._ahead_ms is None:
                await self._synchronise()
        except SourceError as error:
            if error.refused:
                raise
            reason = str(error).removeprefix(f"{self.name}: ")
            raise SourceError(
                self.name,
                wording.say("下单前没能读到账户，订单没有发出：{reason}", reason=reason),
                undelivered=True,
            ) from error
        order = {
            "code": _code(request["symbol"]),
            "qty": str(request["qty"]),
            "side": "BUY" if request["side"] == "buy" else "SELL",
            "order_type": ORDER_TYPES[request["type"]],
            "time_in_force": str(request["time_in_force"]).upper(),
            "session": EXTENDED if request.get("extended_hours") else REGULAR,
            "remark": request["client_order_id"],
        }
        if "limit_price" in request:
            order["price"] = str(request["limit_price"])
        if "stop_price" in request:
            order["aux_price"] = str(request["stop_price"])  # moomoo's name for the trigger
        try:
            placed = await self._send("POST", f"{API}/accounts/{chosen['id']}/orders", body=order, once=True)
            if not isinstance(placed, dict) or not placed.get("order_id"):
                raise SourceError(
                    self.name, wording.say("券商的答复无法识别")
                )  # accepted, perhaps, but unreadable
            stamped = {
                "order_id": placed["order_id"],
                "order_status": "SUBMITTING",
                "create_time": time.time() * 1e6,
            }
            return _order(order | stamped)
        except SourceError as error:
            if error.undelivered:
                raise SourceError(
                    self.name, wording.say("没有连上 moomoo，订单没有发出"), undelivered=True
                ) from error
            if error.refused:
                raise  # a clear refusal: nothing was placed
            # No answer came back. Ask once whether the order exists before telling the reader anything.
            try:
                found = await self.find_order(request["client_order_id"])
            except SourceError:
                found = None
            if found is None:
                raise SourceError(self.name, wording.say("提交后没有收到答复")) from error
            return found

    async def find_order(self, client_order_id: str) -> dict[str, Any] | None:
        """The order we sent under this id, or None when moomoo shows no such order (yet). Read-only.

        moomoo cannot be asked for an order by its remark, so its lists are read and searched: the
        working and just-finished orders first, then the last ninety days.
        """
        if not client_order_id:
            return None  # an order placed elsewhere has an empty remark too

        def ours(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
            return next((row for row in rows if row.get("remark") == client_order_id), None)

        for name, pages in (("orders", RECENT_PAGES), ("orders_history", HISTORY_PAGES)):
            rows = await self._listed(name, "orders", ORDER_PAGE, pages, lambda rows: ours(rows) is not None)
            if (found := ours(rows)) is not None:
                return _order(found)
        return None

    async def cancel_order(self, order_id: str) -> None:
        """Ask for a working order to be cancelled: once, and only an order this account shows as working."""
        working = next((row for row in await self._working() if str(row.get("order_id")) == order_id), None)
        if working is None:
            raise SourceError(self.name, wording.say("这笔挂单已经不在了：它可能刚成交，或者已经撤销"), 404)
        if not working.get(
            "exchange"
        ):  # moomoo's to name: taken from the order, never guessed from the symbol
            raise SourceError(
                self.name, wording.say("moomoo 没有给出这笔订单所在的交易所，请到 moomoo 应用里撤销它"), 409
            )
        path = f"{API}/accounts/{(await self._account())['id']}/orders/{quote(order_id, safe='')}"
        await self._send("DELETE", path, {"exchange": working["exchange"]}, once=True)
