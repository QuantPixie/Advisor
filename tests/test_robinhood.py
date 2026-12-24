"""Robinhood's MCP connection against a stand-in for Robinhood's side of it: the documents it
publishes about itself, registration, the token endpoint and the tools. Nothing leaves the process."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import itertools
import json
import time
from datetime import date
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from advisor import wording
from advisor.sources import SourceError, mcp
from advisor.sources import robinhood as connection
from advisor.sources.robinhood import ANSWER_CHARS, ENDPOINT, REGISTRATION, SECTION, Robinhood
from advisor.store import Store

REDIRECT = "http://localhost:8600/api/connections/robinhood/callback"
REGISTER = "POST agent.robinhood.com/oauth/trading/register"
TOKEN = "POST api.robinhood.com/oauth2/token/"
PROTECTED = {
    "authorization_servers": [ENDPOINT],
    "bearer_methods_supported": ["header"],
    "resource": ENDPOINT,
    "scopes_supported": ["internal"],
}
AUTHORIZATION_SERVER = {
    "issuer": ENDPOINT,
    "authorization_endpoint": "https://robinhood.com/oauth",
    "token_endpoint": "https://api.robinhood.com/oauth2/token/",
    "registration_endpoint": "https://agent.robinhood.com/oauth/trading/register",
    "authorization_response_iss_parameter_supported": True,
    "code_challenge_methods_supported": ["S256"],
    "grant_types_supported": ["authorization_code", "refresh_token"],
    "response_types_supported": ["code"],
    "scopes_supported": ["internal"],
    "token_endpoint_auth_methods_supported": ["none"],
}
READING = ["get_portfolio", "get_equity_quotes", "search", "get_realized_pnl", "get_equity_news"]
WRITING = ["place_equity_order", "review_equity_order", "cancel_equity_order", "create_watchlist"]
# As the server lists them, reading and writing mixed; the last one only sounds like a reading tool.
TOOLS = [
    {
        "name": name,
        "description": f"{name} of the account",
        "inputSchema": {"type": "object", "properties": {}},
    }
    for pair in itertools.zip_longest(READING, WRITING)
    for name in pair
    if name
] + [{"name": "budget_transfer"}]
PORTFOLIO = {"equity": "10432.18", "buying_power": "2210.05"}
QUOTES = {"quotes": [{"symbol": "NVDA", "last_trade_price": "131.20", "previous_close": "129.85"}]}
# A line break of the kind JSON encoders leave as it is: an event stream must not be split at it.
NEWS = "Fed holds\u2028rates steady"
ANSWERS: dict[str, dict[str, Any]] = {
    "get_portfolio": {"content": [{"type": "text", "text": json.dumps(PORTFOLIO)}]},
    "get_equity_quotes": {"content": [], "structuredContent": QUOTES},
    "get_equity_news": {"content": [{"type": "text", "text": NEWS}]},
    "get_realized_pnl": {
        "content": [{"type": "text", "text": "account_number is required"}],
        "isError": True,
    },
    "get_equity_historicals": {"content": [{"type": "text", "text": "x" * (ANSWER_CHARS + 500)}]},
    # As Robinhood answered for MU on 2026-12-11: past quarters with figures, the coming one set by
    # the company, the one after only pencilled in; a row for another symbol and one without a day.
    "get_earnings_results": {
        "content": [
            {
                "type": "text",
                "text": json.dumps(
                    {
                        "data": {
                            "results": [
                                {
                                    "symbol": "MU",
                                    "eps": {"estimate": "31.5", "actual": "33.42"},
                                    "report": {"date": "2026-09-30", "timing": "pm", "verified": True},
                                },
                                {
                                    "symbol": "MU",
                                    "eps": {"estimate": "38.2", "actual": None},
                                    "report": {"date": "2026-12-17", "timing": "pm", "verified": True},
                                },
                                {
                                    "symbol": "MU",
                                    "eps": {"estimate": "42.07", "actual": None},
                                    "report": {"date": "2027-03-17", "timing": "", "verified": False},
                                },
                                {"symbol": "MUU", "eps": {}, "report": {"date": "2026-12-18"}},
                                {"symbol": "MU", "eps": {}, "report": {"date": None}},
                            ]
                        },
                        "guide": "Entries are sorted ascending.",
                    }
                ),
            }
        ]
    },
}


def challenge_of(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


class RobinhoodSide:
    """Everything Robinhood answers: what it says about itself, registration, tokens and the tools."""

    def __init__(self) -> None:
        self.asked: list[str] = []  # "METHOD host/path" of every request, in the order they came
        self.described = dict(AUTHORIZATION_SERVER)  # the authorization server's account of itself
        self.clients: dict[str, dict[str, Any]] = {}  # what each registered client said of itself
        self.refusal: dict[str, str] | None = None  # what registering is answered with, when it is a no
        self.codes: dict[str, dict[str, str]] = {}  # codes not yet exchanged, and what each is bound to
        self.accepted: set[str] = set()  # access tokens that are still good
        self.refreshes: dict[str, str] = {}  # refresh tokens that are still good -> whose they are
        self.sessions: set[str] = set()
        self.forgetful = False  # never remembers a session it opened
        self.streams = False  # answers with an event stream instead of plain JSON
        self.heard: list[dict[str, Any]] = []  # what reached the tools, with the headers that matter
        self.turned_down = 0  # requests refused for their token
        self._numbers = itertools.count(1)

    def count(self, request: str) -> int:
        return self.asked.count(request)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        asked = f"{request.method} {request.url.host}{request.url.path}"
        self.asked.append(asked)
        if asked == "GET agent.robinhood.com/.well-known/oauth-protected-resource/mcp/trading":
            return httpx.Response(200, json=PROTECTED)
        if asked == "GET agent.robinhood.com/.well-known/oauth-authorization-server":
            return httpx.Response(200, json=self.described)  # published at the root only, as the real one is
        if asked == REGISTER:
            return self._register(json.loads(request.content))
        if asked == TOKEN:
            return self._token({key: values[0] for key, values in parse_qs(request.content.decode()).items()})
        if asked == "POST agent.robinhood.com/mcp/trading":
            return self._tools(request)
        return httpx.Response(404, text="not found")

    def _register(self, client: dict[str, Any]) -> httpx.Response:
        if self.refusal:
            return httpx.Response(400, json=self.refusal)
        client_id = f"client-{next(self._numbers)}"
        self.clients[client_id] = client
        return httpx.Response(201, json={**client, "client_id": client_id})

    def approve(self, address: str, *, issuer: str = ENDPOINT, **instead: str) -> str:
        """The reader signs in at ``address`` and approves; returns where their browser is sent back to."""
        url = urlsplit(address)
        asked = {key: values[0] for key, values in parse_qs(url.query).items()}
        assert f"{url.scheme}://{url.netloc}{url.path}" == AUTHORIZATION_SERVER["authorization_endpoint"]
        assert asked["redirect_uri"] in self.clients[asked["client_id"]]["redirect_uris"]
        assert (asked["response_type"], asked["code_challenge_method"]) == ("code", "S256")
        assert (asked["resource"], asked["scope"]) == (ENDPOINT, "internal")
        code = f"code-{next(self._numbers)}"
        self.codes[code] = {key: asked[key] for key in ("client_id", "redirect_uri", "code_challenge")}
        said = instead or {"code": code}
        return f"{asked['redirect_uri']}?{urlencode({**said, 'state': asked['state'], 'iss': issuer})}"

    def _token(self, form: dict[str, str]) -> httpx.Response:
        if form.get("grant_type") == "authorization_code":
            bound = self.codes.pop(form.get("code", ""), None)
            proven = {
                "client_id": form.get("client_id"),
                "redirect_uri": form.get("redirect_uri"),
                "code_challenge": challenge_of(form.get("code_verifier", "")),
            }
            if bound != proven or form.get("resource") != ENDPOINT:
                return httpx.Response(
                    400, json={"error": "invalid_grant", "error_description": "code is not valid"}
                )
            client_id = bound["client_id"]
        else:
            assert form.get("grant_type") == "refresh_token"
            client_id = self.refreshes.pop(form.get("refresh_token", ""), "")  # each is good for one use
            if not client_id or client_id != form.get("client_id"):
                return httpx.Response(400, json={"error": "invalid_grant"})
        number = next(self._numbers)
        self.accepted.add(f"access-{number}")
        self.refreshes[f"refresh-{number}"] = client_id
        return httpx.Response(
            200,
            json={
                "access_token": f"access-{number}",
                "refresh_token": f"refresh-{number}",
                "token_type": "Bearer",
                "expires_in": 7200,
                "scope": "internal",
            },
        )

    def _tools(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization", "").removeprefix("Bearer ") not in self.accepted:
            self.turned_down += 1
            return httpx.Response(401, text="authentication required")
        message, session = json.loads(request.content), request.headers.get("mcp-session-id")
        method, given = message["method"], message.get("params") or {}
        if method == "initialize":
            session = f"session-{next(self._numbers)}"
            if not self.forgetful:
                self.sessions.add(session)
            hello = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "rh"},
            }
            return self._said(message, session, result=hello)
        if session not in self.sessions:
            return httpx.Response(404, text="session not found")
        self.heard.append({**message, "speaks": request.headers.get("mcp-protocol-version")})
        if "id" not in message:
            return httpx.Response(202)
        if method == "tools/list":  # in two pages
            first = "cursor" not in given
            page = {"tools": TOOLS[:4], "nextCursor": "the-rest"} if first else {"tools": TOOLS[4:]}
            return self._said(message, result=page)
        if method == "tools/call" and given["name"] in ANSWERS:
            return self._said(message, result=ANSWERS[given["name"]])
        return self._said(message, error={"code": -32602, "message": f"Unknown tool: {given.get('name')}"})

    def _said(self, message: dict[str, Any], session: str | None = None, **outcome: Any) -> httpx.Response:
        headers = {"Mcp-Session-Id": session} if session else {}
        answer = json.dumps({"jsonrpc": "2.0", "id": message["id"], **outcome}, ensure_ascii=False)
        if not self.streams:
            return httpx.Response(
                200, content=answer, headers={"Content-Type": "application/json", **headers}
            )
        # A comment, a message that is not the answer, then the answer itself over two lines of data.
        cut = answer.index(",") + 1
        stream = (
            ": still working\r\n\r\n"
            'event: message\r\ndata: {"jsonrpc":"2.0","method":"notifications/progress","params":{}}\r\n\r\n'
            f"event: message\r\nid: 7\r\ndata: {answer[:cut]}\r\ndata: {answer[cut:]}\r\n\r\n"
        )
        return httpx.Response(200, content=stream, headers={"Content-Type": "text/event-stream", **headers})


@pytest.fixture
def side() -> RobinhoodSide:
    return RobinhoodSide()


@pytest.fixture
async def opened(store: Store, side: RobinhoodSide):
    """Makes connections to the stand-in on one store, each as a new process would, and closes them."""
    made: list[Robinhood] = []

    async def answering(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)  # as a network would: requests sent together are in flight together
        return side(request)

    def make() -> Robinhood:
        made.append(Robinhood(store, REDIRECT, transport=httpx.MockTransport(answering)))
        return made[-1]

    yield make
    for robinhood in made:
        await robinhood.close()


async def signed_in(robinhood: Robinhood, side: RobinhoodSide) -> Robinhood:
    await robinhood.finish(side.approve(await robinhood.begin()))
    return robinhood


def from_robinhood(returned: str) -> str:
    """The same answer, saying it is from Robinhood's own sign-in after all."""
    said = {key: values[0] for key, values in parse_qs(urlsplit(returned).query).items()}
    return f"{REDIRECT}?{urlencode(said | {'iss': ENDPOINT})}"


async def test_signing_in_is_discovered_registered_and_proven_step_by_step(store: Store, side, opened):
    robinhood = opened()
    assert not robinhood.connected and robinhood.status()["connected"] is False

    address = await robinhood.begin()
    published = "GET agent.robinhood.com/.well-known"
    assert side.asked == [
        f"{published}/oauth-protected-resource/mcp/trading",
        f"{published}/oauth-authorization-server/mcp/trading",  # not there: at the root, then
        f"{published}/oauth-authorization-server",
        REGISTER,
    ]
    (registered,) = side.clients.values()
    assert registered == {
        "client_name": "QuantPixie Advisor",
        "redirect_uris": [REDIRECT],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": "internal",
    }
    assert address.startswith("https://robinhood.com/oauth?") and not robinhood.connected

    returned = side.approve(address)  # checks what the address asks for, as Robinhood would
    await robinhood.finish(urlsplit(returned).query)  # the query alone, as a reader would paste it
    status = robinhood.status()
    assert robinhood.connected and status["connected"] and status["since"] and status["detail"] == ""
    assert status["tools"] == len(READING)  # the sign-in was proven by using it
    kept = store.load_settings()[SECTION]
    assert kept["access_token"] in side.accepted and kept["refresh_token"] in side.refreshes
    assert set(REGISTRATION) <= set(kept) and kept["expires_at"] > time.time()
    assert "access-" not in json.dumps(status) and "refresh-" not in json.dumps(status)


async def test_a_sign_in_is_finished_once_and_only_as_the_answer_to_what_was_begun(side, opened):
    robinhood = opened()
    with pytest.raises(SourceError, match="已经失效"):
        await robinhood.finish(f"{REDIRECT}?code=stolen&state=made-up&iss={ENDPOINT}")
    assert side.asked == []  # nothing was begun, so nothing was asked of anybody

    returned = side.approve(await robinhood.begin())
    await robinhood.finish(returned)
    with pytest.raises(SourceError, match="已经失效"):
        await robinhood.finish(returned)  # the same answer a second time
    assert side.count(TOKEN) == 1

    # An answer that does not say it is from Robinhood's own sign-in is not taken, and spends the state.
    for issuer in ("https://elsewhere.example", ""):
        elsewhere = side.approve(await robinhood.begin(), issuer=issuer)
        with pytest.raises(SourceError, match="预期的登录服务"):
            await robinhood.finish(elsewhere)
        with pytest.raises(SourceError, match="已经失效"):
            await robinhood.finish(from_robinhood(elsewhere))

    declined = side.approve(await robinhood.begin(), error="access_denied", error_description="you said no")
    with pytest.raises(SourceError, match="没有得到授权：you said no"):
        await robinhood.finish(declined)
    assert side.count(TOKEN) == 1 and "you said no" in robinhood.status()["detail"]


async def test_the_grant_outlives_the_process_and_is_renewed_when_it_stops_being_accepted(
    store: Store, side, opened, monkeypatch
):
    first = await signed_in(opened(), side)
    granted = store.load_settings()[SECTION]["access_token"]

    robinhood = opened()  # the service restarted: the grant is on file
    assert robinhood.connected and robinhood.status()["since"] == first.status()["since"]
    assert json.loads(await robinhood.call("get_portfolio", {})) == PORTFOLIO
    assert side.count(TOKEN) == 1 and side.turned_down == 0

    side.accepted.clear()  # the access token has run out, as far as the server is concerned
    answers = await asyncio.gather(
        robinhood.call("get_portfolio", {}), robinhood.call("get_equity_quotes", {})
    )
    assert json.loads(answers[0]) == PORTFOLIO and json.loads(answers[1]) == QUOTES
    kept = store.load_settings()[SECTION]
    assert side.turned_down == 2 and side.count(TOKEN) == 2  # both turned down, and renewed by the first
    assert kept["access_token"] != granted and kept["refresh_token"] in side.refreshes

    # One that is about to run out is renewed before it is sent, so the server never turns it down.
    refused, later = side.turned_down, time.time() + 3 * 3600
    monkeypatch.setattr(connection, "time", SimpleNamespace(time=lambda: later, monotonic=time.monotonic))
    assert json.loads(await robinhood.call("get_portfolio", {})) == PORTFOLIO
    assert side.count(TOKEN) == 3 and side.turned_down == refused
    monkeypatch.undo()

    # A sign-in the server no longer honours cannot be renewed: only the reader can sign in again.
    side.accepted.clear()
    side.refreshes.clear()
    with pytest.raises(SourceError, match="重新连接") as spent:
        await robinhood.call("get_portfolio", {})
    assert "access-" not in str(spent.value) and "refresh-" not in str(spent.value)
    assert not robinhood.connected and "重新连接" in robinhood.status()["detail"]
    assert set(store.load_settings()[SECTION]) == set(REGISTRATION)  # still the same client, with no grant
    await signed_in(robinhood, side)
    assert robinhood.connected and side.count(REGISTER) == 1  # known to Robinhood already


async def test_only_the_tools_that_read_are_offered_and_nothing_else_can_be_called(side, opened):
    stranger = opened()
    with pytest.raises(SourceError, match="还没有登录"):
        await stranger.offered()
    with pytest.raises(SourceError, match="还没有登录"):
        await stranger.call("get_portfolio", {})

    robinhood = await signed_in(opened(), side)
    offered = await robinhood.offered()
    # Both pages of the server's list, without the tools that write.
    assert [tool["name"] for tool in offered] == READING
    assert all(tool["description"] and tool["inputSchema"]["type"] == "object" for tool in offered)
    listings = [message for message in side.heard if message["method"] == "tools/list"]
    assert [message["params"] for message in listings] == [{}, {"cursor": "the-rest"}]
    assert await robinhood.offered() == offered and len(side.heard) == len(listings) + 1  # asked once, kept

    asked = list(side.asked)
    for tool in (*WRITING, "budget_transfer", "exercise_option", "GET_PORTFOLIO", ""):
        for anybody in (robinhood, stranger):
            with pytest.raises(SourceError, match="is not a read-only tool") as refusal:
                await anybody.call(tool, {"symbol": "NVDA", "quantity": 1})
            assert refusal.value.refused
    assert side.asked == asked  # refused here: not one request left for Robinhood


@pytest.mark.parametrize("streams", [False, True])
async def test_a_tool_answers_in_text_whether_the_server_speaks_json_or_an_event_stream(
    side, opened, streams
):
    side.streams = streams
    robinhood = await signed_in(opened(), side)
    assert json.loads(await robinhood.call("get_portfolio", {"account_number": "5QR"})) == PORTFOLIO
    quotes = await robinhood.call("get_equity_quotes", {"symbols": ["NVDA"]})  # a tool that gives no text
    assert json.loads(quotes) == QUOTES
    assert await robinhood.call("get_equity_news", {"symbol": "NVDA"}) == NEWS

    calls = [message for message in side.heard if message["method"] == "tools/call"]
    assert calls[0]["params"] == {"name": "get_portfolio", "arguments": {"account_number": "5QR"}}
    assert {message["speaks"] for message in side.heard} == {"2025-03-26"}  # the revision the server chose
    assert side.heard[0]["method"] == "notifications/initialized" and len(side.sessions) == 1

    # A tool that says it failed: its own words are passed on, and kept for whoever asks how things are.
    with pytest.raises(SourceError, match="account_number is required"):
        await robinhood.call("get_realized_pnl", {})
    assert "account_number is required" in robinhood.status()["detail"]
    with pytest.raises(SourceError, match="Unknown tool: get_nothing"):
        await robinhood.call("get_nothing", {})
    long = await robinhood.call("get_equity_historicals", {"symbol": "NVDA"})
    assert long.startswith("x" * ANSWER_CHARS) and len(long) < ANSWER_CHARS + 100
    assert f"only the first {ANSWER_CHARS} are here: narrow the query" in long
    assert robinhood.status()["detail"] == ""  # whatever went wrong before, this went right


async def test_an_event_stream_is_read_by_its_own_line_ends_however_it_arrives():
    class Arriving:
        """A response body that comes in pieces."""

        def __init__(self, *pieces: str) -> None:
            self._pieces = pieces

        async def aiter_text(self):
            for piece in self._pieces:
                yield piece

    stream = (
        ": a comment\r\n\r\n"
        'event: message\r\ndata: {"id": 1,\r\ndata: "result": {"text": "a\u2028b"}}\r\n\r\n'
        'data: not JSON\n\ndata: [1, 2]\n\ndata: {"id": 2}\r\rdata:{"id": 3}\n\ndata: {"id": 4}\n'
    )
    expected = [{"id": 1, "result": {"text": "a\u2028b"}}, {"id": 2}, {"id": 3}]  # the last one never ended
    for size in (len(stream), 1, 2, 3, 7):
        pieces = [stream[start : start + size] for start in range(0, len(stream), size)]
        assert [message async for message in mcp._messages(Arriving(*pieces))] == expected, size


async def test_a_server_that_forgot_the_session_is_introduced_to_again_once(side, opened):
    robinhood = await signed_in(opened(), side)
    assert await robinhood.call("get_equity_news", {}) == NEWS
    side.sessions.clear()  # the server restarted, say
    assert await robinhood.call("get_equity_news", {}) == NEWS
    assert len(side.sessions) == 1
    assert [message["method"] for message in side.heard].count("notifications/initialized") == 2

    side.sessions.clear()
    side.forgetful = True  # one that remembers nobody is not asked for ever
    asked = len(side.asked)
    with pytest.raises(SourceError, match="不认这次会话"):
        await robinhood.call("get_equity_news", {})
    assert len(side.asked) - asked == 3  # the call, an introduction, and the notice it is forgotten at


async def test_disconnecting_forgets_the_sign_in_and_the_registration(store: Store, side, opened):
    robinhood = await signed_in(opened(), side)
    half_begun = side.approve(await robinhood.begin())
    robinhood.disconnect()
    assert not robinhood.connected and store.load_settings()[SECTION] == {}
    assert robinhood.status() == {"connected": False, "since": None, "tools": None, "detail": ""}
    asked = list(side.asked)
    for attempt in (robinhood.offered(), robinhood.call("get_portfolio", {}), robinhood.finish(half_begun)):
        with pytest.raises(SourceError):
            await attempt
    assert side.asked == asked and not opened().connected

    await signed_in(robinhood, side)  # from nothing: registered anew
    assert robinhood.connected and side.count(REGISTER) == 2


async def test_what_cannot_be_trusted_or_reached_is_said_and_goes_no_further(
    store: Store, side, opened, monkeypatch
):
    robinhood = opened()
    side.refusal = {
        "error": "invalid_redirect_uri",
        "error_description": "redirect_uris must be on localhost",
    }
    with pytest.raises(SourceError, match="redirect_uris must be on localhost") as refused:
        await robinhood.begin()
    assert refused.value.refused and "must be on localhost" in robinhood.status()["detail"]
    side.refusal = None

    for flaw, said in (
        ({"issuer": "https://elsewhere.example"}, "不是同一个"),
        ({"code_challenge_methods_supported": ["plain"]}, "PKCE"),
        ({"token_endpoint": "http://api.robinhood.com/oauth2/token/"}, "加密连接"),
        ({"registration_endpoint": None}, "自动登记"),
    ):
        side.described = AUTHORIZATION_SERVER | flaw
        with pytest.raises(SourceError, match=said):
            await robinhood.begin()
    assert side.clients == {} and SECTION not in store.load_settings()  # none of it got as far as registering

    def unplugged(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    offline = Robinhood(store, REDIRECT, transport=httpx.MockTransport(unplugged))
    with pytest.raises(SourceError, match="连不上") as unreachable:
        await offline.begin()
    assert unreachable.value.undelivered
    assert str(unreachable.value) == f"{offline.name}: 读取服务器对登录方式的说明时连不上（ConnectError）"
    english = {**wording.table("en"), mcp.UNREACHABLE["protected"]: "could not connect to read it ({error})"}
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    wording.use("en")  # what the reader is told of it is said in their language, one whole sentence
    with pytest.raises(SourceError) as unreachable:
        await offline.begin()
    assert str(unreachable.value) == f"{offline.name}: could not connect to read it (ConnectError)"
    await offline.close()


async def test_the_earnings_dates_are_read_from_its_results_and_say_whether_the_company_set_them(
    side, opened
):
    stranger = opened()
    with pytest.raises(SourceError, match="还没有登录"):
        await stranger.earnings_dates(["MU"], date(2026, 12, 11), date(2027, 6, 9))

    robinhood = await signed_in(opened(), side)
    listed = await robinhood.earnings_dates(["MU", "MU"], date(2026, 12, 11), date(2027, 6, 9))
    assert listed == {
        "MU": [
            {"date": "2026-12-17", "session": "after_close", "reported": False, "confirmed": True},
            {"date": "2027-03-17", "session": None, "reported": False, "confirmed": False},
        ]
    }
    calls = [message for message in side.heard if message["method"] == "tools/call"]
    assert [message["params"] for message in calls] == [
        {"name": "get_earnings_results", "arguments": {"symbol": "MU"}}
    ]
