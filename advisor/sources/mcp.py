"""A remote MCP server, used by a program rather than by a model: sign in, list its tools, call them.

Some providers publish no API for outside software and offer an MCP server in its place, meant for
AI agents and protected by OAuth. This is the little of both protocols such a server asks of a
client that is not Claude Code.

The sign-in is that of a public client. There is no secret to keep, so each step is tied to the one
before it: a verifier only we hold (PKCE), a state that must come back, the issuer named in the
answer. Nothing about the server is assumed: where to register, where to send the reader and where
a code becomes tokens are all read from what the server publishes about itself.

The calls are JSON-RPC over streamable HTTP: an answer comes back as plain JSON or as a short event
stream, inside a session the server may forget at any moment, with a token it may stop accepting.
Either is put right once, and the request it interrupted is sent again.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import itertools
import json
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from urllib.parse import parse_qsl, urlencode

import httpx

from .. import __version__, wording
from ..util import finite
from . import SourceError

PROTOCOL = "2025-06-18"  # the MCP revision asked for; the server answers with the one it will speak
CLIENT_NAME = "QuantPixie Advisor"  # what the provider's consent page calls this dashboard
USER_AGENT = "QuantPixie-Advisor/1.0"
TIMEOUT = httpx.Timeout(60.0, connect=10.0)
TOOL_PAGES = 20  # of a tool list: a server that pages for ever is not followed for ever
SAID_CHARS = 300  # of a server's own words about a failure, as far as they are passed on
# How an event stream ends a line. A CR at the very end may be the first half of a CRLF still arriving.
LINE_END = re.compile(r"\r\n|\n|\r(?!\Z)")
# What a step of signing in or calling ran into, one whole sentence for each step it can happen at.
UNREACHABLE = {  # no answer: {error} names how the connection failed
    "protected": "读取服务器对登录方式的说明时连不上（{error}）",
    "issuer": "读取登录服务的说明时连不上（{error}）",
    "register": "登记这台看板时连不上（{error}）",
    "exchange": "换取登录凭证时连不上（{error}）",
    "renew": "续期登录时连不上（{error}）",
    "call": "调用服务器时连不上（{error}）",
}
NOT_FOUND = {  # a document the server was to publish about itself
    "protected": "没有找到服务器对登录方式的说明",
    "issuer": "没有找到登录服务的说明",
}
REFUSED = {  # the authorization server said no: {reason} is its own words
    "register": "登记这台看板被拒绝：{reason}",
    "exchange": "换取登录凭证被拒绝：{reason}",
    "renew": "续期登录被拒绝：{reason}",
}
NO_TOKEN = {  # it said yes, and gave no access token
    "exchange": "换取登录凭证的答复里没有访问凭证",
    "renew": "续期登录的答复里没有访问凭证",
}


class _Forgotten(Exception):
    """The server no longer knows the session a request named."""


def connection(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """What the sign-in and the calls share. No redirect is followed: a token goes only where it was sent."""
    return httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, transport=transport)


def returned_to(address: str) -> dict[str, str]:
    """What an authorization server said in the address it sent the browser back to.

    The query alone will do: a reader on another device pastes whatever their address bar shows.
    """
    query = address.strip().partition("#")[0]
    return dict(parse_qsl(query.partition("?")[2] if "?" in query else query))


def _unreachable(source: str, step: str, error: httpx.HTTPError) -> SourceError:
    never_sent = isinstance(error, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout)
    said = wording.say(UNREACHABLE[step], error=type(error).__name__)
    return SourceError(source, said, undelivered=never_sent)


def _published(address: str, document: str) -> list[str]:
    """Where a server publishes ``document`` about itself: under its own path first, then at the root."""
    url = httpx.URL(address)
    root = str(url.copy_with(path=f"/.well-known/{document}", query=None, fragment=None))
    path = url.path.rstrip("/")
    return [root + path, root] if path else [root]


class OAuth:
    """The sign-in a protected MCP server asks of a public client: OAuth 2.1 with PKCE.

    ``endpoints`` is what ``discover`` learned and every later step is handed back: the issuer, where
    it registers clients, authorizes and gives out tokens, the scopes the server lists, and whether
    it names itself in its answers.
    """

    def __init__(self, client: httpx.AsyncClient, source: str, resource: str) -> None:
        self._client, self._source, self._resource = client, source, resource

    async def _document(self, places: list[str], step: str) -> dict[str, Any]:
        """The first of ``places`` that holds a JSON document."""
        for place in places:
            try:
                response = await self._client.get(place, headers={"Accept": "application/json"})
            except httpx.HTTPError as error:
                raise _unreachable(self._source, step, error) from error
            try:
                document = response.json() if response.status_code == 200 else None
            except ValueError:
                continue
            if isinstance(document, dict):
                return document
        raise SourceError(self._source, wording.say(NOT_FOUND[step]))

    async def discover(self) -> dict[str, Any]:
        """Who signs readers in for the server, and where, as the two of them publish it."""
        protected = await self._document(_published(self._resource, "oauth-protected-resource"), "protected")
        issuer = str(next(iter(protected.get("authorization_servers") or []), ""))
        if not issuer.startswith("https://"):
            raise SourceError(self._source, wording.say("服务器没有说明由谁负责登录"))
        said = await self._document(_published(issuer, "oauth-authorization-server"), "issuer")
        if str(said.get("issuer", "")).rstrip("/") != issuer.rstrip("/"):
            raise SourceError(self._source, wording.say("登录服务声明的身份和服务器指给我们的不是同一个"))
        endpoints = {
            "issuer": issuer,
            "registration": said.get("registration_endpoint"),
            "authorization": said.get("authorization_endpoint"),
            "token": said.get("token_endpoint"),
        }
        if not endpoints["registration"]:
            raise SourceError(self._source, wording.say("登录服务不接受自动登记的客户端，这台看板没法接入"))
        if not all(str(place or "").startswith("https://") for place in endpoints.values()):
            raise SourceError(self._source, wording.say("登录服务给出的地址不完整，或者不是加密连接"))
        if "S256" not in (said.get("code_challenge_methods_supported") or []):
            raise SourceError(self._source, wording.say("登录服务不支持 PKCE（S256），不能安全地登录"))
        return endpoints | {
            "scopes": [str(scope) for scope in protected.get("scopes_supported") or []],
            # Whether an answer says who it is from (RFC 9207); one that should and does not is not taken.
            "names_itself": bool(said.get("authorization_response_iss_parameter_supported")),
        }

    async def _post(self, place: str, step: str, **body: Any) -> dict[str, Any]:
        """One request to the authorization server: its JSON answer, or its refusal in its own words."""
        try:
            response = await self._client.post(place, headers={"Accept": "application/json"}, **body)
        except httpx.HTTPError as error:
            raise _unreachable(self._source, step, error) from error
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if response.status_code >= 400 or not isinstance(answer, dict):
            said = isinstance(answer, dict) and (answer.get("error_description") or answer.get("error"))
            reason = " ".join(str(said or f"HTTP {response.status_code}").split())[:SAID_CHARS]
            raise SourceError(self._source, wording.say(REFUSED[step], reason=reason), response.status_code)
        return answer

    async def register(self, endpoints: dict[str, Any], redirect_url: str) -> str:
        """Make this dashboard known to the authorization server; the client id it is given."""
        asked: dict[str, Any] = {
            "client_name": CLIENT_NAME,
            "redirect_uris": [redirect_url],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }
        if endpoints["scopes"]:
            asked["scope"] = " ".join(endpoints["scopes"])
        answer = await self._post(endpoints["registration"], "register", json=asked)
        if not answer.get("client_id"):
            raise SourceError(self._source, wording.say("登记这台看板时，答复里没有客户端编号"))
        return str(answer["client_id"])

    def address(self, endpoints: dict[str, Any], client_id: str, redirect_url: str) -> tuple[str, str, str]:
        """Where the reader signs in; the state that must come back with them; the verifier only we hold."""
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
        asked = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_url,
            "state": state,
            "code_challenge": challenge.decode(),
            "code_challenge_method": "S256",
            "resource": self._resource,  # the one server the tokens are meant for (RFC 8707)
        }
        if endpoints["scopes"]:
            asked["scope"] = " ".join(endpoints["scopes"])
        joint = "&" if "?" in endpoints["authorization"] else "?"
        return f"{endpoints['authorization']}{joint}{urlencode(asked)}", state, verifier

    def code(self, endpoints: dict[str, Any], answer: dict[str, str]) -> str:
        """The code an answer carries, once the answer is shown to be this server's own and a yes."""
        if answer.get("error"):
            said = " ".join((answer.get("error_description") or answer["error"]).split())[:SAID_CHARS]
            raise SourceError(self._source, wording.say("没有得到授权：{said}", said=said), 403)
        if endpoints["names_itself"] and answer.get("iss", "").rstrip("/") != endpoints["issuer"].rstrip("/"):
            raise SourceError(
                self._source,
                wording.say("这个登录答复没有表明它来自预期的登录服务：请把浏览器地址栏里的完整地址粘贴过来"),
                403,
            )
        if not answer.get("code"):
            raise SourceError(self._source, wording.say("登录答复里没有授权码"), 400)
        return answer["code"]

    async def _tokens(self, endpoints: dict[str, Any], step: str, **form: str) -> dict[str, Any]:
        """What the token endpoint gives for ``form``: an access token, when it runs out, and a refresh
        token when a new one came with it."""
        answer = await self._post(endpoints["token"], step, data=form | {"resource": self._resource})
        if not answer.get("access_token"):
            raise SourceError(self._source, wording.say(NO_TOKEN[step]))
        lasts = finite(answer.get("expires_in"))
        tokens = {
            "access_token": str(answer["access_token"]),
            "expires_at": time.time() + lasts if lasts else None,
        }
        if answer.get("refresh_token"):
            tokens["refresh_token"] = str(answer["refresh_token"])
        return tokens

    async def exchange(
        self, endpoints: dict[str, Any], client_id: str, redirect_url: str, code: str, verifier: str
    ) -> dict[str, Any]:
        """Trade the code a sign-in ended with for tokens, proving we are who began it."""
        return await self._tokens(
            endpoints,
            "exchange",
            grant_type="authorization_code",
            code=code,
            redirect_uri=redirect_url,
            client_id=client_id,
            code_verifier=verifier,
        )

    async def renew(self, endpoints: dict[str, Any], client_id: str, refresh_token: str) -> dict[str, Any]:
        """A new access token for a sign-in that is still good. A refusal means it no longer is."""
        return await self._tokens(
            endpoints,
            "renew",
            grant_type="refresh_token",
            refresh_token=refresh_token,
            client_id=client_id,
        )


async def _messages(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """The JSON-RPC messages of an event stream, in the order the server sent them.

    Lines end the way the format says and no other way: text that holds another kind of line break
    (some JSON encoders leave U+2028 as it is) stays on its line.
    """
    held = ""  # the start of a line whose end has not arrived
    data: list[str] = []  # the event being received
    async for chunk in response.aiter_text():
        *lines, held = LINE_END.split(held + chunk)
        for line in lines:
            if line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
            elif not line and data:  # a blank line ends the event; its other fields are not ours to read
                try:
                    message = json.loads("\n".join(data))
                except ValueError:
                    message = None
                data = []
                if isinstance(message, dict):
                    yield message


class Server:
    """One MCP server over streamable HTTP, on behalf of somebody who has signed in to it.

    ``token`` gives the access token to send; handed a token the server has just turned down, it
    gives a newer one or raises.
    """

    def __init__(
        self, client: httpx.AsyncClient, source: str, endpoint: str, token: Callable[[str], Awaitable[str]]
    ) -> None:
        self._client, self._source, self._endpoint, self._token = client, source, endpoint, token
        self._opening = asyncio.Lock()
        self._numbers = itertools.count(1)
        self.forget()

    def forget(self) -> None:
        """Begin again with the next request: after another sign-in the old session is somebody else's."""
        self._session: str | None = None  # the id the server gave this conversation, where it gives one
        self._protocol = ""  # the revision the server said it speaks; empty until we have been introduced

    async def _post(
        self, message: dict[str, Any], *, before_send: Callable[[], None] | None = None
    ) -> dict[str, Any] | None:
        """Send one message; the server's answer to it, or None when none is due."""
        token, renewed = await self._token(""), False
        while True:
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}
            if self._session:
                headers["Mcp-Session-Id"] = self._session
            if self._protocol:
                headers["MCP-Protocol-Version"] = self._protocol
            if before_send is not None:
                before_send()
            sent = self._client.stream("POST", self._endpoint, json=message, headers=headers)
            try:
                async with sent as response:
                    if response.status_code == 401 and not renewed and before_send is None:
                        token, renewed = await self._token(token), True
                        continue
                    if response.status_code == 404 and "Mcp-Session-Id" in headers and before_send is None:
                        raise _Forgotten
                    if response.status_code >= 400:
                        said = " ".join((await response.aread()).decode(errors="replace").split())
                        raise SourceError(
                            self._source,
                            f"HTTP {response.status_code} {said[:SAID_CHARS]}".strip(),
                            response.status_code,
                        )
                    self._session = response.headers.get("mcp-session-id") or self._session
                    if "id" not in message:
                        return None  # a notification: taken, and not answered
                    if response.headers.get("content-type", "").startswith("text/event-stream"):
                        async for heard in _messages(response):  # whatever else the server says on the way
                            if heard.get("id") == message["id"] and ("result" in heard or "error" in heard):
                                return heard
                        raise SourceError(self._source, wording.say("服务器的答复中途断了"))
                    answer = json.loads(await response.aread())
                    if not isinstance(answer, dict):
                        raise ValueError("not a JSON-RPC message")
                    return answer
            except httpx.HTTPError as error:
                raise _unreachable(self._source, "call", error) from error
            except ValueError:
                raise SourceError(self._source, wording.say("服务器的答复无法识别")) from None

    async def _ask(
        self, method: str, params: dict[str, Any], *, before_send: Callable[[], None] | None = None
    ) -> dict[str, Any]:
        """The result of one request, in the session as it stands."""
        number = next(self._numbers)
        message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
        answer = await self._post(message, before_send=before_send) or {}
        if answer.get("id") != number:
            raise SourceError(self._source, wording.say("服务器返回的答复和这次请求不匹配"))
        if isinstance(answer.get("result"), dict):
            return answer["result"]
        problem = answer.get("error")
        said = problem.get("message") if isinstance(problem, dict) else problem
        said = said or wording.say("服务器没有给出结果")
        raise SourceError(self._source, " ".join(str(said).split())[:SAID_CHARS])

    async def _introduce(self) -> None:
        """Open a session if there is none: say who is calling, and learn which revision the server speaks."""
        async with self._opening:
            if self._protocol:
                return
            hello = {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": __version__},
            }
            self._protocol = str((await self._ask("initialize", hello)).get("protocolVersion") or PROTOCOL)
            await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """The result of one request. A server that has forgotten the session is introduced to again, once."""
        for _ in range(2):
            try:
                await self._introduce()
                return await self._ask(method, params)
            except _Forgotten:
                self.forget()
        raise SourceError(self._source, wording.say("服务器不认这次会话，重新开始也没有用"))

    async def tools(self) -> list[dict[str, Any]]:
        """Every tool the server offers, as it describes them, its pages followed to the end."""
        listed: list[dict[str, Any]] = []
        cursor = None
        for _ in range(TOOL_PAGES):
            page = await self._request("tools/list", {"cursor": cursor} if cursor else {})
            listed += [
                tool
                for tool in page.get("tools") or []
                if isinstance(tool, dict) and isinstance(tool.get("name"), str)
            ]
            cursor = page.get("nextCursor")
            if not cursor:
                break
        if cursor:
            raise SourceError(self._source, wording.say("工具清单分页未读完"))
        return listed

    async def call(self, tool: str, arguments: dict[str, Any]) -> str:
        """What one tool answered: its text, or its structured answer as JSON where it gave no text.

        Raises ``SourceError`` when the tool reports a failure, with what it said about it.
        """
        result = await self._request("tools/call", {"name": tool, "arguments": arguments})
        return self._answer_text(result)

    def _answer_text(self, result: dict[str, Any]) -> str:
        parts = [part for part in result.get("content") or [] if isinstance(part, dict)]
        text = "\n".join(str(part.get("text") or "") for part in parts if part.get("type") == "text").strip()
        if not text and result.get("structuredContent") is not None:
            text = json.dumps(result["structuredContent"], ensure_ascii=False)
        if result.get("isError"):
            raise SourceError(
                self._source,
                " ".join(text.split())[:SAID_CHARS] or wording.say("工具报告了失败，没有说明原因"),
            )
        return text

    async def call_data(
        self, tool: str, arguments: dict[str, Any], *, before_send: Callable[[], None] | None = None
    ) -> dict[str, Any]:
        """Read a broker tool's data envelope. A write has a final permission check and one dispatch."""
        params = {"name": tool, "arguments": arguments}
        if before_send is None:
            result = await self._request("tools/call", params)
        else:
            try:
                await self._introduce()
            except (SourceError, _Forgotten) as error:
                raise SourceError(self._source, wording.say("下单连接尚未建立"), undelivered=True) from error
            result = await self._ask("tools/call", params, before_send=before_send)
        if result.get("isError"):
            self._answer_text(result)  # tool failures can occur after dispatch; preserve uncertainty
        answer = result.get("structuredContent")
        if answer is None:
            try:
                answer = json.loads(self._answer_text(result))
            except ValueError:
                raise SourceError(self._source, wording.say("无法识别券商返回的数据")) from None
        if not isinstance(answer, dict) or not isinstance(answer.get("data"), dict):
            raise SourceError(self._source, wording.say("券商答复缺少交易数据"))
        return answer["data"]
