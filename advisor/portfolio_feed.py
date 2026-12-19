"""Data-only, versioned admission for independent intraday programs.

The reader signs the program and its bounds, never the display pulse. A publisher
may nominate an eligible instrument and a budget. It has no access to the desk
and cannot supply broker instructions, order IDs, fill data or account information.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Annotated, Literal, Self

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .intraday_portfolio import KEY, MARK_POLICY, Profile, Replaced, Text, _read, history
from .util import MARKET_TZ, market_day

VERSION = "long-clips-1"
MAX_AGE = 6
UNIT = 1_000_000
_STRICT = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_GroupCode = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,20}$")]
_Symbol = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9.-]{0,15}$")]
_Amount = Annotated[int, Field(ge=1, le=10**14)]
_Price = Annotated[int, Field(ge=0, le=10**8)]
_Second = Annotated[int, Field(ge=0, le=23400)]


class SizeTier(BaseModel):
    model_config = _STRICT
    from_cents: _Price
    shares: int = Field(ge=1, le=10**6)


class Bounds(BaseModel):
    model_config = _STRICT
    code: _GroupCode
    # Budget is a rational number of millionths of a dollar, including odd allocations.
    limit_units: _Amount
    divisor: int = Field(ge=1, le=10000)
    first: _Second
    last: _Second
    hold_min: int = Field(ge=5, le=23400)
    hold_max: int = Field(ge=5, le=23400)
    lead: int = Field(ge=0, le=3600)
    buy_every: int = Field(ge=2, le=3600)
    buy_count: int = Field(ge=1, le=100)
    sell_every: int = Field(ge=2, le=3600)
    sell_window: int = Field(ge=0, le=3600)
    decision_age: int = Field(ge=1, le=60)
    spread_bp: int = Field(ge=1, le=500)
    ceiling_bp: int = Field(ge=0, le=500)
    clip_bp: int = Field(ge=0, le=500)
    buffer_bp: int = Field(ge=0, le=100)
    depth_pct: int = Field(ge=1, le=100)
    volume_pct: int = Field(ge=1, le=100)
    levels: list[SizeTier] = Field(min_length=1, max_length=16)
    pricing: Literal["ask", "reference"]
    stop_bp: int = Field(ge=0, le=5000)
    target_bp: int = Field(ge=0, le=10000)
    daily: int = Field(ge=1, le=512)
    uses_model: bool

    @model_validator(mode="after")
    def consistent(self) -> Self:
        floors = [v.from_cents for v in self.levels]
        if (
            self.first > self.last
            or self.hold_min > self.hold_max
            or self.hold_min <= self.lead + 2
            or floors[0]
            or floors != sorted(set(floors))
            or self.sell_window // self.sell_every > 200
            or ((self.stop_bp or self.target_bp) and self.pricing != "reference")
        ):
            raise ValueError("invalid group schedule")
        return self


class Contract(BaseModel):
    model_config = _STRICT
    format: Literal["long-clips-1"]
    disclosure: Text | None = None
    key: str = Field(pattern=f"^{KEY}$")
    verify_key: _Digest
    profile: _Digest
    history: _Digest
    policy: _Digest
    source: _Digest
    weights: _Digest | None
    trained_through: date | None
    valid_until: date
    close_buffer: int = Field(ge=10, le=3600)
    groups: list[Bounds] = Field(min_length=1, max_length=16)


class ListGroup(BaseModel):
    model_config = _STRICT
    code: _GroupCode
    symbols: list[_Symbol] = Field(min_length=1, max_length=15000)


class Roster(BaseModel):
    model_config = _STRICT
    session: date
    contract: _Digest
    frozen: float
    groups: list[ListGroup] = Field(min_length=1, max_length=16)


class Offer(BaseModel):
    model_config = _STRICT
    id: _Digest
    group: _GroupCode
    symbol: _Symbol
    observed: float
    decision: int
    exit: int
    budget_units: _Amount
    reference: float = Field(ge=0, le=1e6)


class Bulletin(BaseModel):
    model_config = _STRICT
    session: date
    contract: _Digest
    roster: _Digest
    written: float
    available: bool
    offers: list[Offer] = Field(max_length=512)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(data: object) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def signed(raw: bytes, kind: str, key: str, verify_key: str | None = None) -> bytes:
    """Domain separate signature types and folders. Verify the exact wire bytes."""
    try:
        signature, body = raw.split(b"\n", 1)
        if len(signature) != 128:
            raise ValueError("signature")
        # The trust anchor is pinned by the reader's two-step approval of the contract digest.
        if verify_key is None:
            verify_key = Contract.model_validate_json(body).verify_key
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(verify_key)).verify(
            bytes.fromhex(signature.decode("ascii")), f"{VERSION}/{key}/{kind}\n".encode() + body
        )
        return body
    except (InvalidSignature, UnicodeError, ValueError) as error:
        raise ValueError("unsigned input") from error


@dataclass(frozen=True)
class Program:
    profile: Profile
    contract: Contract
    revision: str

    def terms(self) -> dict:
        return {
            "contract": self.contract.model_dump(mode="json"),
            "revision": self.revision,
            "profile": self.profile.model_dump(mode="json"),
        }

    def group(self, code: str) -> Bounds:
        for rule in self.contract.groups:
            if rule.code == code:
                return rule
        raise ValueError("unknown group")

    def validate(self, now: datetime) -> None:
        c, p = self.contract, self.profile
        groups = {g.code: g for g in p.groups}
        if (
            p.policy == MARK_POLICY
            or c.format != VERSION
            or c.history != p.history
            or c.policy != p.policy
            or p.through >= market_day(now)
            or c.valid_until < market_day(now)
            or not p.signals
            or (c.valid_until - market_day(now)).days > 366
            or len(c.groups) != len(p.groups)
            or len(groups) != len(c.groups)
            or set(groups) != {g.code for g in c.groups}
            or (any(r.uses_model for r in c.groups) and not c.weights)
            or bool(c.weights) != bool(c.trained_through)
            or (c.trained_through and c.trained_through >= market_day(now))
        ):
            raise ValueError("ineligible contract")
        for r in c.groups:
            g = groups[r.code]
            if (
                r.limit_units > round(g.limit * UNIT) * r.divisor
                or r.limit_units > p.capital * UNIT * r.divisor
            ):
                raise ValueError("group budget")

    def schedule(self, offer: Offer, session: date) -> tuple[int, int]:
        r = self.group(offer.group)
        opened = int(datetime.combine(session, time(9, 30), MARKET_TZ).timestamp())
        close = opened + 23400
        first = offer.decision
        if (
            session.weekday() >= 5
            or not opened - 34200 <= offer.observed < first
            or not r.first <= first - opened <= r.last
            or offer.budget_units > r.limit_units
            or not r.hold_min <= offer.exit - first <= r.hold_max
            or offer.exit - r.lead >= close - self.contract.close_buffer
            or (offer.reference >= 1) != (r.pricing == "reference")
            or (r.pricing == "ask" and offer.reference != 0)
        ):
            raise ValueError("invalid offer")
        return opened, close


def program(root: Path, key: str, now: datetime, *, check_history: bool = False) -> Program:
    payload = signed(_read(root, "contract.signed", 128 << 10, key), "contract", key)
    contract = Contract.model_validate_json(payload)
    raw = _read(root, "profile.json", 64 << 10, key)
    if contract.key != key or digest(raw) != contract.profile:
        raise ValueError("contract binding")
    result = Program(Profile.model_validate_json(raw), contract, digest(payload))
    result.validate(now)
    if check_history:
        history(root, contract.history, key)
    return result


class Unavailable(ValueError):
    """A fixed reason for withholding candidates, never a message from the producer."""


class RosterPending(Unavailable):
    """No admission. Remember the signed handoff only for alert handling."""

    def __init__(self, roster: Roster, raw: bytes, frame: Bulletin, checked: datetime):
        super().__init__("roster")
        self.checked = checked.astimezone(MARKET_TZ)
        self.day = str(roster.session)
        self.roster = digest(raw)
        self.revision = roster.contract
        self.written = frame.written
        self.frozen = roster.frozen


def bulletin(
    root: Path, p: Program, now: datetime, *, clock: Callable[[], datetime] | None = None
) -> Bulletin:
    c = p.contract

    def packet(kind: str, limit: int) -> bytes:
        return signed(_read(root, kind + ".signed", limit, c.key), kind, c.key, c.verify_key)

    try:
        raw = packet("roster", 4 << 20)
    except Replaced:
        raw = None
    # Discard a displaced read and verify one fresh signal from scratch.
    try:
        signals = packet("signals", 1 << 20)
    except Replaced:
        signals = packet("signals", 1 << 20)
    frame = Bulletin.model_validate_json(signals)
    # A publisher writes the new roster before its first packet. A read
    # can straddle the rename or even span both writes. Only a signed, empty
    # pre-open heartbeat can justify one more read of the roster. Never use
    # this path for a nomination or retry a signature failure.
    started_on = market_day(now)
    roster = Roster.model_validate_json(raw) if raw is not None else None
    handoff = (
        not frame.offers
        and frame.session == started_on
        and frame.contract == p.revision
        and now.astimezone(MARKET_TZ).time() < time(9, 30)
    )
    if roster is None and not handoff:
        raise Replaced("replaced")
    if roster is None or (
        handoff and frame.available and roster.session < started_on and roster.contract == p.revision
    ):
        raw = packet("roster", 4 << 20)
        roster = Roster.model_validate_json(raw)
    # Recheck time after the last read. Never tolerate expired or future frames.
    if clock:
        checked = clock()
        if checked < now or (market_day(checked) != started_on and (checked - now).total_seconds() > MAX_AGE):
            raise Unavailable("clock")
        now = checked
    today = market_day(now)
    if not 0 <= now.timestamp() - frame.written <= MAX_AGE:
        raise Unavailable("age")
    if frame.session != today or roster.session != today or not frame.available:
        # An empty signed heartbeat can straddle midnight, or say explicitly
        # that the producer has no roster yet. Neither is an admissible packet.
        issued = datetime.fromtimestamp(frame.written, MARKET_TZ).date()
        old = frame.available and roster.session == frame.session < today and frame.roster == digest(raw)
        empty = not frame.available and frame.roster == "0" * 64
        if (
            not frame.offers
            and frame.contract == roster.contract == p.revision
            and frame.session == issued
            and roster.session <= today
            and (old or empty)
        ):
            # A producer can install today's list just before its first
            # current packet. Verify even that list before deferring an alert.
            opening = datetime.combine(roster.session, time(9, 30), MARKET_TZ).timestamp()
            if (
                not opening - 86400 <= roster.frozen < opening
                or roster.frozen > now.timestamp()
                or sorted(g.code for g in roster.groups) != sorted(r.code for r in c.groups)
            ):
                raise Unavailable("binding")
            raise RosterPending(roster, raw, frame, now)
        if frame.session != today or roster.session != today:
            raise Unavailable("session")
        raise Unavailable("publisher")
    if today != started_on:
        raise Unavailable("clock")
    opened = datetime.combine(today, time(9, 30), MARKET_TZ).timestamp()
    groups = {g.code: set(g.symbols) for g in roster.groups}
    if (
        frame.contract != p.revision
        or roster.contract != p.revision
        or frame.roster != digest(raw)
        or not opened - 86400 <= roster.frozen < opened
        or roster.frozen > frame.written
        or len(groups) != len(roster.groups)
        or set(groups) != {r.code for r in c.groups}
        or len({o.id for o in frame.offers}) != len(frame.offers)
    ):
        raise Unavailable("binding")
    for item in frame.offers:
        p.schedule(item, today)
        if item.observed > frame.written or item.symbol not in groups[item.group]:
            raise ValueError("ineligible symbol or observation")
    return frame
