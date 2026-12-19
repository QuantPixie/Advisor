"""Read-only market and account sockets. Keyed URLs, authentication frames and close reasons stay private."""

import logging
from typing import Any

from websockets.asyncio.client import connect

_wire = logging.Logger("advisor.private.market.wire")
_wire.addHandler(logging.NullHandler())


class _Direct(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        # Even an otherwise valid redirect could send a subsequent auth frame to a different host.
        return exc


def socket(url: str, *, headers: dict[str, str] | None = None) -> Any:
    return _Direct(
        url,
        logger=_wire,
        additional_headers=headers,
        open_timeout=12,
        close_timeout=3,
        ping_interval=20,
        ping_timeout=15,
    )
