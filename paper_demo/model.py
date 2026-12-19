"""Fit only completed observations. The independent operator still checks each proposal."""

from __future__ import annotations

from datetime import date

import numpy as np

UNIVERSE = (
    "AAPL",
    "AMZN",
    "AVGO",
    "BRK.B",
    "COST",
    "GOOGL",
    "JPM",
    "LLY",
    "META",
    "MSFT",
    "NFLX",
    "NVDA",
    "SPY",
    "UNH",
    "V",
    "XOM",
)
PANEL = 120
HORIZON = 5
MAX_WEIGHT = 1000  # hundredths of one percent
MAX_POSITIONS = 3


class SafetyStop(RuntimeError):
    """No additional order may leave this operator until the discrepancy is resolved."""


def require(condition: object, message: str) -> None:
    if not condition:
        raise SafetyStop(message)


def shortlist(bars: dict[str, list[list]], sessions: list[date]) -> dict[str, int]:
    """Estimate five-session returns using pooled ridge regression on the last 120 sessions.

    Each feature is observable by the end of its row. The last training label ends
    at the latest completed close. Partial days are never a label or an input.
    """
    days = [d.isoformat() for d in sessions[-PANEL:]]
    require(len(days) == PANEL and sorted(set(days)) == days, "insufficient market calendar")
    columns = []
    for symbol in UNIVERSE:
        observations = [row for row in bars.get(symbol, []) if days[0] <= row[0] <= days[-1]]
        require([row[0] for row in observations] == days, "incomplete price history")
        require(all(float(row[5]) > 0 for row in observations), "missing volume")
        columns.append([float(row[4]) for row in observations])
    prices = np.array(columns).T
    require(np.all(np.isfinite(prices) & (prices > 0)), "invalid close")
    changes = np.diff(np.log(prices), axis=0)
    require(np.max(np.abs(changes)) < 0.5, "large price discontinuity")
    days_back = 20
    windows = np.lib.stride_tricks.sliding_window_view(changes, days_back, axis=0)
    vol = windows.std(axis=-1)
    five = windows[:, :, -5:].sum(axis=-1)
    market = UNIVERSE.index("SPY")
    features = np.stack(
        [windows[:, :, -1], five, windows.sum(axis=-1), vol, five - five[:, [market]]],
        axis=-1,
    )
    x = features[:-HORIZON].reshape(-1, features.shape[-1])
    y = np.log(prices[days_back + HORIZON :] / prices[days_back:-HORIZON]).ravel()
    center, scale = x.mean(axis=0), x.std(axis=0).clip(min=1e-6)
    x = (x - center) / scale
    # Shrink the slopes on the short, overlapping training sample.
    coefficients = np.linalg.solve(x.T @ x + 0.10 * x.shape[0] * np.eye(x.shape[1]), x.T @ (y - y.mean()))
    forecast = (features[-1] - center) / scale @ coefficients + y.mean()
    require(np.all(np.isfinite(forecast)), "invalid model result")
    scores = forecast - 0.12 * np.sqrt(HORIZON) * vol[-1]
    weights = {}
    for index in np.argsort(-scores, kind="stable")[:MAX_POSITIONS]:
        if scores[index] <= 0 or vol[-1, index] < 0.001:
            weights[UNIVERSE[index]] = 0
            continue
        # Target less capital when uncertainty is high, capped at 10% per name.
        conviction = min(1.0, float(scores[index] / (2.0 * vol[-1, index])))
        allocation = (0.055 + conviction * 0.09) * min(1.0, 0.02 / vol[-1, index])
        weights[UNIVERSE[index]] = min(MAX_WEIGHT, round(10_000 * float(allocation)))
    return weights
