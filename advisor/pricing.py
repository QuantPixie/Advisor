"""What a model call would cost at the vendor's published API price: an estimate, never a bill.

Rates are US dollars per million tokens, in four parts: input the model had not seen, output, input
read back from the prompt cache, and input written into it. They are the list prices opencodex prices
its own logs by (its ``usage/expected-prices.ts`` and generated model table, which cite the vendors'
pricing pages), so that the two dashboards agree. A call that went through a subscription is not
charged by the token at all: what is shown for it is what the same tokens would cost through the API.

A name is matched exactly, after what only routes it is taken off: ``combo/`` and a provider in
front, a release date behind. ``--fast`` asks for the priority tier, which costs a multiple of the
list price where the vendor publishes one (``FAST``); elsewhere a fast call is left unpriced. An
automatic combo such as ``jev-auto`` chooses its model per request, so it has no price of its own:
a run of it is priced by the models opencodex served it with, read back from opencodex's log
(``Opencodex.served``, ``Engine._price_served``). Until that is known, and for any model this table
does not know, the call is unpriced, and the page says how many of its tokens were left out of the sum.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple

from .decision_wire import PROVIDERS as DECISION_PROVIDERS
from .decision_wire import model_id


class Rates(NamedTuple):
    input: float
    output: float
    cache_read: float
    cache_write: float


PRICES: dict[str, Rates] = {
    # OpenAI (https://developers.openai.com/api/docs/pricing); up to 272K of context
    "gpt-6.3-astra": Rates(8, 40, 0.4, 10),
    "gpt-6.2-sol": Rates(2, 10, 0.1, 2.5),
    "gpt-6.2-astra": Rates(8, 40, 0.4, 10),
    "gpt-6.1-sol": Rates(2, 10, 0.1, 2.5),
    "gpt-6.1-terra": Rates(1, 5, 0.05, 1.25),
    "gpt-6-sol": Rates(2, 10, 0.2, 2.5),
    "gpt-6-astra": Rates(10, 50, 1, 12.5),
    "gpt-6-luna": Rates(0.1, 0.5, 0.01, 0.125),
    # Anthropic (https://platform.claude.com/docs/en/about-claude/pricing); 5-minute cache writes
    "claude-opus-5-6": Rates(4, 20, 0.2, 5),
    "claude-opus-5-5": Rates(4, 20, 0.2, 5),
    "claude-opus-5": Rates(5, 25, 0.5, 6.25),
    "claude-fable-5-2": Rates(8, 40, 0.2, 10),
    "claude-fable-5-1": Rates(10, 50, 0.25, 12.5),
    "claude-sonnet-5-6": Rates(2, 10, 0.1, 2.5),
    "claude-sonnet-5-5": Rates(2, 10, 0.1, 2.5),
    "claude-haiku-5-5": Rates(0.1, 0.5, 0.01, 0.125),
    # Google (https://ai.google.dev/gemini-api/docs/pricing); caching is implicit
    "gemini-4-argon": Rates(4, 20, 0.2, 0),
    "gemini-4-carbon": Rates(4, 20, 0.2, 0),
}
# The priority tier, where the vendor publishes it as a multiple of the list price.
FAST: dict[str, float] = dict.fromkeys(
    (
        "gpt-6.3-astra",
        "gpt-6.2-sol",
        "gpt-6.2-astra",
        "gpt-6.1-sol",
        "gpt-6.1-terra",
        "gpt-6-sol",
        "gpt-6-astra",
        "gpt-6-luna",
        "claude-opus-5-6",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-fable-5-2",
    ),
    2.0,
)
# Decision models bill input only (``decision_wire.Provider.prices``).
DECISION: dict[str, Rates] = {
    model_id(provider.key, model): Rates(price, 0, 0, 0)
    for provider in DECISION_PROVIDERS.values()
    for model, price in provider.prices.items()
    if price is not None
}
# Decisions shares the standard Luna cache rates, and bills no output.
DECISION["openai/gpt-6-luna"] = PRICES["gpt-6-luna"]._replace(output=0)
DATED = re.compile(r"-\d{4}-?\d{2}-?\d{2}$")
SHORT_CONTEXT = 272_000


@lru_cache(maxsize=512)
def _name(model: str) -> str:
    return DATED.sub("", model.strip().lower().removesuffix("--fast").rsplit("/", 1)[-1])


@lru_cache(maxsize=512)
def rates(model: str, *, long_context: bool = False) -> Rates | None:
    """The price of one million tokens of each kind for ``model`` as it is recorded; None: unknown."""
    if model in DECISION:
        decision = DECISION[model]
        if long_context and model == "openai/gpt-6-luna":
            return Rates(*(rate * 2 for rate in decision))
        return decision
    name = _name(model)
    fast = model.strip().lower().endswith("--fast")
    found = PRICES.get(name)
    if found and long_context and name.startswith("gpt-6"):
        found = Rates(found.input * 2, found.output * 1.5, found.cache_read * 2, found.cache_write * 2)
    if found and long_context and name == "claude-haiku-5-5":
        found = Rates(*(rate * 5 for rate in found))
    if found is None or not fast:
        return found
    multiple = FAST.get(name)
    return Rates(*(rate * multiple for rate in found)) if multiple else None


def cost(
    model: str,
    input_: int,
    output: int,
    cache_read: int,
    cache_write: int,
    *,
    write_12h: int = 0,
    write_1h: int = 0,
    aggregate: bool = False,
) -> float | None:
    """Price one request. A legacy multi-request aggregate retains the old short-context estimate.

    The long-context test includes cache reads and writes. A reported 12-hour OpenAI write costs
    twice a 30-minute write, and a 1-hour Anthropic write costs 1.6 times a 5-minute write.
    """
    context = input_ + cache_read + cache_write
    threshold = 100_000 if _name(model) == "claude-haiku-5-5" else SHORT_CONTEXT
    long = not aggregate and context > threshold
    found = rates(model, long_context=long)
    if found is None or write_12h + write_1h > cache_write:
        return None
    spent = (
        input_ * found.input
        + output * found.output
        + cache_read * found.cache_read
        + (cache_write + write_12h + 0.6 * write_1h) * found.cache_write
    )
    return spent / 1_000_000
