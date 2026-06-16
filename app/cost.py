from __future__ import annotations

import os
from typing import Optional

ACU_PRICE_USD = float(os.environ.get("ACU_PRICE_USD", "0.07"))
# Fallback rate used to estimate ACUs from wall-clock runtime when the Devin
# consumption API reports 0 (e.g. demo/trial orgs, or before consumption data
# has posted). Roughly based on Devin's docs: active work consumes on the order
# of ~0.1 ACU/min; idle/sleep consumes ~0.
ACU_PER_MINUTE_ESTIMATE = float(os.environ.get("ACU_PER_MINUTE_ESTIMATE", "0.1"))


def effective_acus(real_acus: Optional[float], duration_seconds: Optional[int]) -> tuple[float, bool]:
    """
    Resolve the ACU figure to use.

    Returns (acus, estimated):
      - If the API reported real ACUs (> 0), use them (estimated=False).
      - Otherwise estimate from runtime using ACU_PER_MINUTE_ESTIMATE (estimated=True).
      - If neither is available, return (0.0, False).
    """
    if real_acus and real_acus > 0:
        return round(float(real_acus), 4), False
    if duration_seconds and duration_seconds > 0:
        est = round((duration_seconds / 60.0) * ACU_PER_MINUTE_ESTIMATE, 4)
        return est, True
    return 0.0, False


def to_cost(acus: Optional[float]) -> float:
    """Convert ACUs to an estimated dollar cost."""
    if not acus:
        return 0.0
    return round(acus * ACU_PRICE_USD, 4)


# ── Session sizing (mirrors Devin's native "Session size guide") ───────────────
#
# Devin classifies sessions into t-shirt sizes by on-demand cost OR the number of
# user messages, whichever pushes it into the larger bucket. Larger sessions are
# correlated with lower-quality outcomes ("Health"). We reproduce that model here
# using the real user-message count (always available from the API) plus the cost
# figure when present.
#
#   Size  Cost      Messages   Health
#   XS    <= $4     <= 2       Healthy
#   S     >  $4     >  2       Healthy
#   M     >  $10    >  5       Healthy
#   L     >  $20    >  10      Unhealthy
#   XL    >  $40    >  20      Very unhealthy

_SIZE_ORDER = ["XS", "S", "M", "L", "XL"]
_HEALTH = {"XS": "Healthy", "S": "Healthy", "M": "Healthy", "L": "Unhealthy", "XL": "Very unhealthy"}


def _size_from_cost(cost_usd: float) -> str:
    if cost_usd > 40:
        return "XL"
    if cost_usd > 20:
        return "L"
    if cost_usd > 10:
        return "M"
    if cost_usd > 4:
        return "S"
    return "XS"


def _size_from_messages(user_messages: int) -> str:
    if user_messages > 20:
        return "XL"
    if user_messages > 10:
        return "L"
    if user_messages > 5:
        return "M"
    if user_messages > 2:
        return "S"
    return "XS"


def classify_size(cost_usd: Optional[float], user_messages: Optional[int]) -> tuple[str, str]:
    """
    Classify a session into a t-shirt size + health label, per Devin's model.
    Size is the larger of the cost-derived and message-derived buckets.
    Returns (size, health).
    """
    by_cost = _size_from_cost(cost_usd or 0.0)
    by_msgs = _size_from_messages(user_messages or 0)
    size = max(by_cost, by_msgs, key=_SIZE_ORDER.index)
    return size, _HEALTH[size]


# ── Business value: ACUs -> engineering hours & loaded-cost savings ────────────
#
# For a budget owner (e.g. a government O&M contract), the meaningful translation
# of Devin usage is the human engineering effort it replaces. We map session size
# to a human-equivalent effort estimate, then value that time at a fully-loaded
# contractor rate (salary + fringe + overhead + G&A). All assumptions are
# configurable via environment variables.

ENGINEER_LOADED_RATE = float(os.environ.get("ENGINEER_LOADED_RATE", "120"))

# Human-equivalent engineering hours by session size (override individually).
HOURS_BY_SIZE = {
    "XS": float(os.environ.get("HOURS_XS", "1")),
    "S": float(os.environ.get("HOURS_S", "3")),
    "M": float(os.environ.get("HOURS_M", "6")),
    "L": float(os.environ.get("HOURS_L", "12")),
    "XL": float(os.environ.get("HOURS_XL", "24")),
}


def human_hours_for_size(size: Optional[str]) -> float:
    """Estimated human engineering hours a session of this size would have taken."""
    if not size:
        return 0.0
    return HOURS_BY_SIZE.get(size, 0.0)


def labor_cost(hours: float) -> float:
    """Fully-loaded labor cost for a number of engineering hours."""
    return round(hours * ENGINEER_LOADED_RATE, 2)
