"""Alert delivery. Each channel is a few lines: its settings fields and how to post a message.

Adding a channel means adding one entry to ``CHANNELS``; the Settings page renders its form
from the same definition. The dashboard itself is always notified through the event stream.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import smtplib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, time
from email.message import EmailMessage
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from . import alert_calendar, wording
from .util import market_day

LEVELS = {"urgent": "紧急", "plan": "计划", "notice": "一般提醒", "digest": "简报", "info": "动态"}
PUSH_TIMEOUT = httpx.Timeout(15.0, connect=8.0)


@dataclass(frozen=True)
class Message:
    title: str
    body: str
    url: str
    level: str = "notice"
    symbol: str = ""
    # A channel can start after midnight even when it was claimed just before it.
    still_allowed: Callable[[], bool] | None = None

    @property
    def text(self) -> str:
        return f"{self.title}\n{self.body}\n{self.url}".strip()


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    default: Any = ""
    placeholder: str = ""
    optional: bool = False


@dataclass(frozen=True)
class Channel:
    label: str
    hint: str
    fields: tuple[Field, ...]
    send: Callable[[httpx.AsyncClient, dict[str, Any], Message], Awaitable[None]]


class DeliveryError(RuntimeError):
    outcome = "unknown"


class Undelivered(DeliveryError):
    outcome = "undelivered"


class Refused(DeliveryError):
    outcome = "refused"


class Skipped(DeliveryError):
    outcome = "skipped"


def destination(config: dict[str, Any]) -> str:
    """Bind automatic retries to the original settings without copying credentials to receipts."""
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


async def _post(client: httpx.AsyncClient, url: str, **kwargs: Any) -> None:
    """POST and treat both HTTP errors and vendor-style ``{"errcode": 400}`` bodies as failures."""
    if not url.startswith(("http://", "https://")):
        raise Refused(wording.say("地址必须以 http:// 或 https:// 开头"))
    try:
        response = await client.post(url, **kwargs)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as error:
        raise Undelivered(wording.say("网络错误（{error}）", error=type(error).__name__)) from error
    except httpx.HTTPError as error:
        raise DeliveryError(wording.say("网络错误（{error}）", error=type(error).__name__)) from error
    if not response.is_success:
        # Never echo responses: a proxy or provider may include the URL and credentials.
        failure = Refused if 400 <= response.status_code < 500 else DeliveryError
        raise failure(f"HTTP {response.status_code}")
    try:
        body = response.json()
    except ValueError:
        return
    if isinstance(body, dict):
        code = body.get("errcode", body.get("code", 0))
        if body.get("ok") is False or (isinstance(code, int) and code not in (0, 200)):
            raise Refused("invalid key" if body.get("errmsg") == "invalid key" else wording.say("渠道拒收"))


def _webhook(payload: Callable[[Message], dict[str, Any]]) -> Callable[..., Awaitable[None]]:
    async def send(client: httpx.AsyncClient, config: dict[str, Any], message: Message) -> None:
        await _post(client, config["webhook_url"], json=payload(message))

    return send


async def _telegram(client: httpx.AsyncClient, config: dict[str, Any], message: Message) -> None:
    await _post(
        client,
        f"https://api.telegram.org/bot{config['bot_token']}/sendMessage",
        json={"chat_id": config["chat_id"], "text": message.text, "disable_web_page_preview": True},
    )


async def _bark(client: httpx.AsyncClient, config: dict[str, Any], message: Message) -> None:
    await _post(
        client,
        f"{config['server'].rstrip('/')}/{config['device_key']}",
        json={
            "title": message.title,
            "body": message.body,
            "url": message.url,
            "group": "QuantPixie",
            "level": "timeSensitive" if message.level == "urgent" else "active",
        },
    )


async def _ntfy(client: httpx.AsyncClient, config: dict[str, Any], message: Message) -> None:
    await _post(
        client,
        config["server"].rstrip("/"),
        json={
            "topic": config["topic"],
            "title": message.title,
            "message": message.body,
            "click": message.url,
            "priority": 5 if message.level == "urgent" else 3,
        },
    )


async def _serverchan(client: httpx.AsyncClient, config: dict[str, Any], message: Message) -> None:
    link = wording.say("打开看板")
    await _post(
        client,
        f"https://sctapi.ftqq.com/{config['send_key']}.send",
        data={"title": message.title, "desp": f"{message.body}\n\n[{link}]({message.url})"},
    )


async def _email(_: httpx.AsyncClient, config: dict[str, Any], message: Message) -> None:
    email = EmailMessage()
    email["Subject"] = message.title
    email["From"] = config["sender"] or config["username"]
    email["To"] = config["recipients"]
    email.set_content(f"{message.body}\n\n" + wording.say("打开看板：{url}", url=message.url))

    def deliver() -> None:
        port, host = int(config["smtp_port"]), config["smtp_host"]
        try:
            server: smtplib.SMTP = (
                smtplib.SMTP_SSL(host, port, timeout=20)
                if port == 465
                else smtplib.SMTP(host, port, timeout=20)
            )
        except smtplib.SMTPException:
            # SMTP replies and interrupted greetings also inherit OSError.
            raise
        except OSError as error:
            raise Undelivered(type(error).__name__) from error
        with server:
            if port != 465:
                server.starttls()
            if config["username"]:
                server.login(config["username"], config["password"])
            if message.still_allowed and not message.still_allowed():
                raise Skipped
            if server.send_message(email):  # some recipients may already have received it
                raise DeliveryError(wording.say("部分收件人未收到邮件"))

    try:
        await asyncio.to_thread(deliver)
    except (
        smtplib.SMTPConnectError,
        smtplib.SMTPAuthenticationError,
        smtplib.SMTPRecipientsRefused,
        smtplib.SMTPSenderRefused,
        smtplib.SMTPDataError,
    ) as error:
        raise Refused(type(error).__name__) from error
    except (smtplib.SMTPException, OSError) as error:
        raise DeliveryError(type(error).__name__) from error


WEBHOOK_FIELD = (Field("webhook_url", "Webhook 地址", placeholder="https://..."),)
CHANNELS: dict[str, Channel] = {
    "telegram": Channel(
        "Telegram",
        "向 @BotFather 创建机器人获取 Token；Chat ID 可向 @userinfobot 查询。",
        (Field("bot_token", "Bot Token"), Field("chat_id", "Chat ID")),
        _telegram,
    ),
    "bark": Channel(
        "Bark（iPhone 推送）",
        "在 Bark App 首页复制设备 Key。",
        (Field("device_key", "设备 Key"), Field("server", "服务器", "https://api.day.app")),
        _bark,
    ),
    "ntfy": Channel(
        "ntfy（安卓 / 桌面推送）",
        "在 ntfy App 中订阅同名主题即可收到推送；主题名相当于密码，请取得难猜一些。",
        (Field("topic", "推送主题"), Field("server", "服务器", "https://ntfy.sh")),
        _ntfy,
    ),
    "serverchan": Channel(
        "Server酱（微信）",
        "在 sct.ftqq.com 登录后获取 SendKey，提醒会推送到微信。",
        (Field("send_key", "SendKey"),),
        _serverchan,
    ),
    "wecom": Channel(
        "企业微信群机器人",
        "群设置 → 群机器人 → 添加，复制 Webhook 地址。",
        WEBHOOK_FIELD,
        _webhook(lambda m: {"msgtype": "text", "text": {"content": m.text}}),
    ),
    "feishu": Channel(
        "飞书群机器人",
        "群设置 → 群机器人 → 自定义机器人；安全设置选“自定义关键词”并填入 QuantPixie。",
        WEBHOOK_FIELD,
        _webhook(lambda m: {"msg_type": "text", "content": {"text": f"[QuantPixie] {m.text}"}}),
    ),
    "dingtalk": Channel(
        "钉钉群机器人",
        "智能群助手 → 自定义机器人；安全设置选“自定义关键词”并填入 QuantPixie。",
        WEBHOOK_FIELD,
        _webhook(lambda m: {"msgtype": "text", "text": {"content": f"[QuantPixie] {m.text}"}}),
    ),
    "discord": Channel(
        "Discord",
        "频道设置 → 整合 → Webhook。",
        WEBHOOK_FIELD,
        _webhook(lambda m: {"content": m.text[:1900]}),
    ),
    "slack": Channel(
        "Slack", "创建 Incoming Webhook 并复制地址。", WEBHOOK_FIELD, _webhook(lambda m: {"text": m.text})
    ),
    "webhook": Channel(
        "通用 Webhook",
        "向任意地址 POST JSON：title、body、url、level、symbol。",
        WEBHOOK_FIELD,
        _webhook(
            lambda m: {"title": m.title, "body": m.body, "url": m.url, "level": m.level, "symbol": m.symbol}
        ),
    ),
    "email": Channel(
        "邮件",
        "使用任意 SMTP 邮箱；端口 465 走 SSL，其余端口走 STARTTLS。多个收件人用逗号分隔。",
        (
            Field("smtp_host", "SMTP 服务器", placeholder="smtp.gmail.com"),
            Field("smtp_port", "端口", 587),
            Field("username", "用户名", optional=True),
            Field("password", "密码或授权码", optional=True),
            Field("sender", "发件人（可留空）", optional=True),
            Field("recipients", "收件人"),
        ),
        _email,
    ),
}


def channel_defaults() -> dict[str, dict[str, Any]]:
    return {
        key: {"enabled": False, **{field.key: field.default for field in channel.fields}}
        for key, channel in CHANNELS.items()
    }


def describe_channels() -> list[dict[str, Any]]:
    """Form definitions for the Settings page, said in the reader's language."""
    return [
        {
            "key": key,
            "label": wording.say(channel.label),
            "hint": wording.say(channel.hint),
            "fields": [
                {
                    "key": field.key,
                    "label": wording.say(field.label),
                    "placeholder": wording.say(field.placeholder),
                }
                for field in channel.fields
            ],
        }
        for key, channel in CHANNELS.items()
    ]


async def dispatch(
    config: dict[str, dict[str, Any]], message: Message, *, only: str | None = None, classified: bool = False
) -> dict[str, str]:
    """Return channel results as text for probes or as safe outcome codes for the outbox."""
    targets = [key for key in CHANNELS if (key == only if only else config.get(key, {}).get("enabled"))]
    if not targets:
        return {}

    async def deliver(client: httpx.AsyncClient, key: str) -> str:
        missing = [
            wording.say(field.label)
            for field in CHANNELS[key].fields
            if not field.optional and not config[key].get(field.key)
        ]
        if missing:
            return (
                "refused" if classified else wording.say("未填写：{fields}", fields=wording.joined(missing))
            )
        try:
            if message.still_allowed and not message.still_allowed():
                return "skipped"
            await CHANNELS[key].send(client, config[key], message)
        except DeliveryError as error:
            return error.outcome if classified else wording.say("失败：{error}", error=error)
        except Exception as error:
            return "unknown" if classified else wording.say("失败：{error}", error=type(error).__name__)
        return "ok"

    async with httpx.AsyncClient(timeout=PUSH_TIMEOUT) as client:
        results = await asyncio.gather(*(deliver(client, key) for key in targets))
    return dict(zip(targets, results, strict=True))


def in_quiet_hours(rules: dict[str, Any], moment: datetime) -> bool:
    if not rules["quiet_enabled"]:
        return False
    local = moment.astimezone(ZoneInfo(rules["timezone"])).time()
    start, end = time.fromisoformat(rules["quiet_start"]), time.fromisoformat(rules["quiet_end"])
    return start <= local < end if start <= end else local >= start or local < end


def push_decision(
    level: str,
    *,
    rules: dict[str, Any],
    muted: bool,
    moment: datetime,
    last_push: datetime | None,
    allow_day_off: bool = False,
) -> str | None:
    """Why an alert stays inside the dashboard, or None when it should be pushed out."""
    if level == "info":
        return wording.say("重要度未达到推送阈值")
    if muted:
        return wording.say("该股票已静音")
    if not allow_day_off and alert_calendar.day_off(market_day(moment)):
        return wording.say("美东周末或美股全天休市")
    if level in ("urgent", "digest"):
        return None  # urgent alerts and scheduled digests ignore quiet hours and cooldowns
    if level == "plan":
        # A step of the reader's own plan has come due. It is timed, so no cooldown applies, and
        # whether it may break quiet hours is theirs to choose.
        held_back = in_quiet_hours(rules, moment) and not rules.get("plan_breaks_quiet", True)
        return wording.say("处于免打扰时段") if held_back else None
    if in_quiet_hours(rules, moment):
        return wording.say("处于免打扰时段")
    if last_push and (moment - last_push).total_seconds() < rules["cooldown_minutes"] * 60:
        return wording.say("处于同一股票的提醒冷却期")
    return None
