"""Stock markers from broker order searches. Each marker needs an execution of its own."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from .. import wording
from ..util import finite
from . import SourceError


class Executions:
    """Collect individual fills, including parts of an order that later expired or was cancelled.

    A listing may repeat a trade in more than one page or order version. Never approximate a
    missing fill from the order's quantity, average price, time of creation or final status.
    """

    def __init__(self, source: str) -> None:
        self.source = source
        self._seen: dict[str, tuple[datetime, dict[str, Any]]] = {}

    def rows(self, value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
            raise SourceError(self.source, wording.say("券商的答复无法识别"))
        return value

    def add(
        self, *, execution: Any, order: Any, at: Any, symbol: Any, side: Any, shares: Any, price: Any
    ) -> None:
        qty, amount = finite(shares), finite(price)
        if (
            not isinstance(execution, (str, int))
            or isinstance(execution, bool)
            or not str(execution).strip()
            or not isinstance(order, (str, int))
            or isinstance(order, bool)
            or not str(order).strip()
            or not isinstance(symbol, str)
            or not re.fullmatch(r"[A-Z][A-Z0-9./-]{0,19}", symbol)
            or side not in ("buy", "sell")
            or not isinstance(at, str)
            or not qty
            or qty <= 0
            or not amount
            or amount <= 0
            or isinstance(shares, bool)
            or isinstance(price, bool)
        ):
            raise SourceError(self.source, wording.say("券商的答复无法识别"))
        try:
            moment = datetime.fromisoformat(at)
            if moment.tzinfo is None:
                raise ValueError
            moment = moment.astimezone(UTC)
        except (ValueError, OverflowError):
            raise SourceError(self.source, wording.say("券商的答复无法识别")) from None
        key = str(execution)
        fill = {
            "id": key,
            "at": moment.isoformat().replace("+00:00", "Z"),
            "symbol": symbol,
            "side": side,
            "shares": qty,
            "price": amount,
            "order_id": str(order),
        }
        if key in self._seen and self._seen[key][1] != fill:
            raise SourceError(self.source, wording.say("券商的答复无法识别"))
        self._seen[key] = moment, fill

    def newest(self, known: str) -> list[dict[str, Any]]:
        results = []
        for _, row in sorted(self._seen.values(), key=lambda item: item[0], reverse=True):
            if row["id"] == known:
                break
            results.append(row)
        return results
