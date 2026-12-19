"""When an answer of a decision model is acted on: cutoffs per model, for the uses that change the work.

Four uses let a confident answer skip or shorten a standard model's step (screen, same_story, expedite,
research). Their cutoffs are rules for acting on an answer, not accuracy rates, and each model gives its
probabilities its own way, so they are set per model by replaying this dashboard's own news
(``docs/models.md``). A model with no built-in row may run only in trial until its
fixed candidate passes this dashboard's replay and the reader releases it (Jev.calibrated).
Other uses add a note or are evaluated by the reader's rehearsal and are not gated here.
"""

from __future__ import annotations

from typing import Any

JEV = "typesafe/jev-latest"
LIQUID_ULTRA = "liquid/d1.3-ultra"

# typesafe/jev-latest: screen and same_story chosen on 2026-12-05 by replaying 3,743 and 524 stories;
# expedite and research are the abstention rules Jev ran with since then.
# liquid/d1.3-ultra, screen: chosen on 2026-12-10 on 320 calibration stories and checked on two held-out
# sets of this dashboard's news (255 important stories, none set aside). openai/gpt-6-luna set aside one
# of them at its best cutoffs and is not calibrated for screening. No new model is calibrated for the
# other three uses: the replayed pairs were too few and too biased to set them
# (``docs/zh/models.md``).
CUTOFFS: dict[str, dict[str, dict[str, float]]] = {
    "screen": {
        JEV: {"max_importance": 1.5, "max_focus": 0.2},
        LIQUID_ULTRA: {"max_importance": 1.5, "max_focus": 0.4},
    },
    "same_story": {JEV: {"match_min": 0.6, "restatement_min": 0.9}},
    "expedite": {JEV: {"min_probability": 0.9, "min_confidence": 0.8}},
    "research": {JEV: {"covered_min": 0.9}},
}
GATED = tuple(CUTOFFS)


def calibrated(use: str, model: str) -> bool:
    """Whether ``model`` may run ``use`` for real: uses that change no work need no cutoffs."""
    return use not in CUTOFFS or model in CUTOFFS[use]


def cutoffs(use: str, model: str) -> dict[str, Any]:
    """Fixed operating point. A new model tests the conservative baseline before local release."""
    table = CUTOFFS[use]
    return dict(table.get(model) or table[JEV])


def models(use: str) -> list[str]:
    return sorted(CUTOFFS.get(use, {}))
