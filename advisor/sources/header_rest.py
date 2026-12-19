"""Transport shared by the Massive and Finnhub read-only REST adapters."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from ..util import finite
from . import Http, SourceError


def moment(value: Any, scale: int = 1) -> datetime | None:
    stamp = finite(value)
    if stamp is None or stamp <= 0:
        return None
    try:
        return datetime.fromtimestamp(stamp / scale, UTC)
    except (OSError, OverflowError, ValueError):
        return None


class HeaderRest:
    def __init__(
        self,
        http: Http,
        name: str,
        origin: str,
        headers: dict[str, str],
        per_minute: int,
        *,
        per_second: int = 0,
    ) -> None:
        self.http = http
        self.name = name
        self.origin = origin
        self.headers = headers
        self.per_minute = per_minute
        self.per_second = per_second
        self.started: deque[float] = deque()
        self.wait_until = 0.0

    async def _slot(self) -> None:
        while True:
            now = time.monotonic()
            while self.started and now - self.started[0] >= 60:
                self.started.popleft()
            if now < self.wait_until or (self.per_minute and len(self.started) >= self.per_minute):
                raise SourceError(self.name, "API rate limit; try again later", 429)
            if self.per_second and len(self.started) >= self.per_second:
                remaining = self.started[-self.per_second] + 1 - now
                if remaining > 0:
                    await asyncio.sleep(remaining)
                    continue
            if self.per_minute or self.per_second:
                self.started.append(now)
            return

    async def json(self, path: str, params: dict[str, Any]) -> Any:
        await self._slot()
        response = await self.http.request(
            "GET",
            f"{self.origin}{path}",
            source=self.name,
            params=params,
            headers=self.headers,
            follow_redirects=False,
            attempts=1,
            return_statuses=(429,),
        )
        if response.status_code == 429:
            header = response.headers.get("retry-after", "")
            retry = finite(header)
            if retry is None and header:
                try:
                    retry = (
                        parsedate_to_datetime(header).astimezone(UTC) - datetime.now(UTC)
                    ).total_seconds()
                except (TypeError, ValueError, OverflowError):
                    pass
            self.wait_until = max(
                self.wait_until, time.monotonic() + max(1, retry if retry is not None else 60)
            )
        if not response.is_success:
            # Never copy a response body into status, where a provider could have echoed a credential.
            raise SourceError(self.name, f"HTTP {response.status_code}", response.status_code)
        try:
            return response.json()
        except ValueError as error:
            raise SourceError(self.name, "invalid response") from error
