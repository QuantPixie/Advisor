"""Robinhood, through the MCP server it runs for AI agents (https://agent.robinhood.com/mcp/trading).

Robinhood publishes no REST interface for stocks: the libraries that trade there drive the private
API of its own apps with the reader's password, an interface it never offered anybody and one this
service does not imitate. What it offers outside software is an MCP server, opened by signing in at
Robinhood and approving the connection there. The assistant sees only query tools through
``offered`` and ``call``. The dashboard's broker adapter binds a separate MCP session to the
original sign-in for its account reads and the reader's confirmed equity orders.

Signing in ends with Robinhood sending the reader's browser back to this dashboard. Besides the
clients it knows by name it accepts "any localhost platform", so the address it is given is on
``localhost``: on the machine the dashboard runs on the browser arrives by itself, and from any
other device the page will not load and the reader pastes the address it tried to open. ``finish``
takes either. What a sign-in grants is kept in a settings section of its own, which the Settings
API never reads: no token is sent to a browser, written to a log or put into an error message.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import httpx

from .. import wording
from ..store import Store
from ..util import iso, utcnow
from . import SourceError
from .mcp import OAuth, Server, connection, returned_to

ENDPOINT = "https://agent.robinhood.com/mcp/trading"
SECTION = "robinhood"  # where the store keeps the sign-in; not a section of ``Settings``
REGISTRATION = ("client_id", "redirect_url", "endpoints")  # this dashboard, as Robinhood knows it
PENDING_SECONDS = 600.0  # how long a sign-in that was begun waits for the reader to come back
TOOLS_SECONDS = 600.0  # how long the server's list of tools is trusted
EARLY_SECONDS = 60.0  # an access token this close to running out is renewed before it is used
ANSWER_CHARS = 60_000  # the most of one tool's answer that is passed on
NOT_SIGNED_IN = "还没有登录 Robinhood：请先在设置里连接"
# When in the day results are due, as Robinhood says it: before the open or after the close.
TIMINGS = {"am": "before_open", "pm": "after_close"}
# Said to the model that asked for the tool, never to the reader.
READ_ONLY = (
    "is not a read-only tool: through here Robinhood can only be queried. Orders cannot be placed or "
    "canceled, and no money or anything else can be moved or changed"
)


def reads(tool: str) -> bool:
    """Whether a tool only looks. Its name is all there is to go by, so anything else does not."""
    return tool == "search" or tool.startswith("get_")


class Robinhood:
    name = "robinhood"
    label = "Robinhood"

    def __init__(
        self, store: Store, redirect_url: str, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._store, self._redirect_url = store, redirect_url
        self._client = connection(transport)
        self._oauth = OAuth(self._client, self.name, ENDPOINT)
        # This dashboard as Robinhood knows it, and what the reader's sign-in granted.
        self._kept: dict[str, Any] = store.load_settings().get(SECTION) or {}
        self._generation = 0
        self.on_grant_changed: Callable[[], None] | None = None
        self._server = self.session(self.grant_id)
        self._pending: dict[str, tuple[str, float]] = {}  # state -> (verifier, when it stops waiting)
        self._renewing = asyncio.Lock()
        self._tools: tuple[float, list[dict[str, Any]]] | None = None
        self._detail = ""  # the last thing that went wrong, until something goes right

    async def close(self) -> None:
        await self._client.aclose()

    def _keep(self, kept: dict[str, Any]) -> None:
        previous, broker_grant = self.grant_id, self.broker_grant
        self._store.save_settings(SECTION, kept)
        self._kept = kept
        if previous != self.grant_id:
            self._generation += 1
            self._pending.clear()
            self._tools = None
            self._server = self.session(self.grant_id)
        if (previous != self.grant_id or broker_grant != self.broker_grant) and self.on_grant_changed:
            self.on_grant_changed()

    @property
    def grant_id(self) -> str | None:
        if not self.connected:
            return None
        if grant := self._kept.get("grant_id"):
            return grant
        # Old sign-ins predate grant IDs. Their registration and original sign-in clock survive renewal.
        original = [str(self._kept.get(key, "")) for key in ("client_id", "redirect_url", "since")]
        return hashlib.sha256("\0".join(original).encode()).hexdigest()

    def require_grant(self, expected: str | None) -> None:
        if not expected or self.grant_id != expected:
            raise SourceError(self.name, wording.say("Robinhood 登录已变更，请重新核对账户"), 409)

    @property
    def broker_grant(self) -> str | None:
        return None if self._kept.get("equity_account_changed") else self.grant_id

    def bind_equity_account(self, grant: str | None, number: str) -> str:
        """The same sign-in must name the same tradable account, including after a restart."""
        self.require_grant(grant)
        identity = "robinhood:" + hashlib.sha256(number.encode()).hexdigest()
        if self._kept.get("equity_account_changed"):
            raise SourceError(self.name, wording.say("原 Agentic 账户已变更，请重新登录并核对账户"), 409)
        original = self._kept.get("equity_account_id")
        if original is None:
            self._keep(self._kept | {"equity_account_id": identity})
        elif original != identity:
            self._keep(self._kept | {"equity_account_changed": True})
            raise SourceError(self.name, wording.say("原 Agentic 账户已变更，请重新登录并核对账户"), 409)
        return identity

    def session(self, grant: str | None) -> Server:
        async def token(refused: str) -> str:
            self.require_grant(grant)
            value = await self._token(refused)
            self.require_grant(grant)
            return value

        return Server(self._client, self.name, ENDPOINT, token)

    def _require_generation(self, generation: int) -> None:
        if generation != self._generation:
            raise SourceError(self.name, wording.say("这次登录已失效，请重新连接"), 409)

    @contextlib.contextmanager
    def _noting(self) -> Iterator[None]:
        """What goes wrong inside is remembered, for whoever asks how the connection is doing."""
        try:
            yield
        except SourceError as error:
            self._detail = str(error)
            raise
        self._detail = ""

    @property
    def connected(self) -> bool:
        """Whether the reader has signed in and the grant is still on file."""
        return bool(self._kept.get("access_token"))

    def status(self) -> dict[str, Any]:
        """What the Settings page shows: connected or not, since when, how many tools; never a token.

        ``tools`` is None until the server has been asked what it offers under this sign-in.
        """
        return {
            "connected": self.connected,
            "since": self._kept.get("since") if self.connected else None,
            "tools": sum(reads(t["name"]) for t in self._tools[1])
            if self._tools and self.connected
            else None,
            "detail": self._detail,
        }

    # --- signing in -------------------------------------------------------------------------

    async def begin(self) -> str:
        """The address the reader signs in at. Raises ``SourceError`` when Robinhood cannot be reached.

        The first time, this dashboard is registered with Robinhood as a client; the registration
        is used again for as long as it is for the address the browser is to be sent back to.
        """
        generation = self._generation
        with self._noting():
            endpoints = await self._oauth.discover()
            self._require_generation(generation)
            registered_at = (self._kept.get("endpoints") or {}).get("registration")
            registered = (self._kept.get("redirect_url"), registered_at) == (
                self._redirect_url,
                endpoints["registration"],
            )
            if self._kept.get("client_id") and registered:
                self._keep(self._kept | {"endpoints": endpoints})
            else:  # a registration is for one address, and a grant for one registration: both begin anew
                client_id = await self._oauth.register(endpoints, self._redirect_url)
                self._require_generation(generation)
                self._generation += 1
                self._pending.clear()
                self._keep(
                    {"client_id": client_id, "redirect_url": self._redirect_url, "endpoints": endpoints}
                )
            address, state, verifier = self._oauth.address(
                endpoints, self._kept["client_id"], self._redirect_url
            )
        moment = time.monotonic()
        self._pending = {began: waiting for began, waiting in self._pending.items() if waiting[1] > moment}
        self._pending[state] = (verifier, moment + PENDING_SECONDS)
        return address

    async def finish(self, returned: str) -> None:
        """Take the address Robinhood sent the browser back to and exchange it for a grant.

        ``returned`` is that whole address or just its query. A sign-in is finished once: the state
        it carries is spent whether or not the rest of it holds up.
        """
        with self._noting():
            answer = returned_to(returned)
            verifier, waits_until = self._pending.pop(answer.get("state", ""), ("", 0.0))
            if not verifier or waits_until < time.monotonic():
                raise SourceError(
                    self.name,
                    wording.say("这次登录已经失效，或者不是从这台看板发起的：请回到设置里重新点“连接”"),
                    400,
                )
            generation = self._generation
            endpoints, client_id = self._kept["endpoints"], self._kept["client_id"]
            code = self._oauth.code(endpoints, answer)
            tokens = await self._oauth.exchange(endpoints, client_id, self._redirect_url, code, verifier)
            self._require_generation(generation)
            registration = {key: self._kept[key] for key in REGISTRATION}
            self._keep(registration | tokens | {"since": iso(utcnow()), "grant_id": uuid.uuid4().hex})
        with contextlib.suppress(SourceError):  # signed in all the same: status() says what is wrong
            await self.offered()

    def disconnect(self) -> None:
        """Forget the sign-in and the registration behind it; the next one starts from nothing.

        Robinhood keeps its own record of the connection until the reader removes it there.
        """
        self._generation += 1  # a sign-in in flight can lose its registration before it had any grant
        self._keep({})
        self._pending.clear()
        self._server.forget()
        self._tools, self._detail = None, ""

    async def _token(self, refused: str = "") -> str:
        """The access token to send. ``refused`` is one the server has just turned down: a newer one is
        fetched for it, unless another request has done that already."""
        async with self._renewing:  # one at a time: a refresh token may be good for a single use
            token, runs_out = self._kept.get("access_token"), self._kept.get("expires_at")
            if not token:
                raise SourceError(self.name, wording.say(NOT_SIGNED_IN), 401)
            if token != refused and not (runs_out and time.time() > runs_out - EARLY_SECONDS):
                return token
            generation = self._generation
            try:
                if not self._kept.get("refresh_token"):
                    raise SourceError(self.name, wording.say("登录凭证已经过期，而且不能续期"), 401)
                renewed = await self._oauth.renew(
                    self._kept["endpoints"], self._kept["client_id"], self._kept["refresh_token"]
                )
            except SourceError as error:
                self._require_generation(generation)
                if not error.refused:
                    raise  # a hiccup: the sign-in may well still be good
                # The sign-in itself is spent, and only the reader can give another.
                self._keep({key: self._kept[key] for key in REGISTRATION})
                raise SourceError(
                    self.name, wording.say("Robinhood 的登录已经失效，请在设置里重新连接"), 401
                ) from error
            self._require_generation(generation)
            self._keep(self._kept | renewed)
            return renewed["access_token"]

    # --- the tools that read ----------------------------------------------------------------

    async def catalog(self) -> list[dict[str, Any]]:
        """The authenticated catalog. An entry describes a tool; listing one never grants a model access."""
        if not self.connected:
            raise SourceError(self.name, wording.say(NOT_SIGNED_IN), 401)
        moment = time.monotonic()
        if self._tools is None or moment - self._tools[0] > TOOLS_SECONDS:
            grant = self.grant_id
            with self._noting():
                listed = await self._server.tools()
                self.require_grant(grant)
            self._tools = (
                moment,
                [
                    {
                        "name": tool["name"],
                        "description": str(tool.get("description") or ""),
                        "inputSchema": tool.get("inputSchema"),
                    }
                    for tool in listed
                ],
            )
        return self._tools[1]

    async def offered(self) -> list[dict[str, Any]]:
        """Only query tools are published to the assistant."""
        return [t for t in await self.catalog() if reads(t["name"])]

    async def earnings_dates(
        self, symbols: list[str], start: date, end: date
    ) -> dict[str, list[dict[str, Any]]]:
        """The days each company is listed to report results on, oldest first, as Robinhood's
        ``get_earnings_results`` lists them: ``{date, session, reported, confirmed}``. ``confirmed``
        is Robinhood's word that the company itself has set the day. A fund it has no results for
        is listed with none, and so is a symbol it does not know."""
        if not self.connected:
            raise SourceError(self.name, wording.say(NOT_SIGNED_IN), 401)
        found: dict[str, list[dict[str, Any]]] = {}
        for symbol in dict.fromkeys(symbols):
            grant = self.grant_id
            with self._noting():
                answer = await self._server.call_data("get_earnings_results", {"symbol": symbol})
                self.require_grant(grant)
            rows = answer.get("results")
            if not isinstance(rows, list):
                raise SourceError(self.name, "invalid earnings answer")
            listed: dict[str, dict[str, Any]] = {}
            for row in rows:
                if not isinstance(row, dict) or row.get("symbol") not in (None, symbol):
                    continue
                report = row.get("report") if isinstance(row.get("report"), dict) else {}
                eps = row.get("eps") if isinstance(row.get("eps"), dict) else {}
                try:
                    day = date.fromisoformat(str(report.get("date")))
                except ValueError:
                    continue
                if start <= day <= end:
                    listed[day.isoformat()] = {
                        "date": day.isoformat(),
                        "session": TIMINGS.get(str(report.get("timing") or "")),
                        "reported": eps.get("actual") is not None,
                        "confirmed": report.get("verified") is True,
                    }
            found[symbol] = [listed[day] for day in sorted(listed)]
        return found

    async def call(self, tool: str, arguments: dict[str, Any]) -> str:
        """The answer of one tool that only reads, as text. Any other tool is refused here."""
        if not reads(tool):
            raise SourceError(self.name, f"{tool} {READ_ONLY}", 403)
        if not self.connected:
            raise SourceError(self.name, wording.say(NOT_SIGNED_IN), 401)
        grant = self.grant_id
        with self._noting():
            answer = await self._server.call(tool, arguments)
            self.require_grant(grant)
        if len(answer) <= ANSWER_CHARS:
            return answer
        cut = (
            f"\n... ({len(answer)} characters in all, only the first {ANSWER_CHARS} are here: "
            "narrow the query)"
        )
        return answer[:ANSWER_CHARS] + cut
