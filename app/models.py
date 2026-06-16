from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel


class SessionRecord(BaseModel):
    id: Optional[int] = None
    session_id: str
    devin_url: Optional[str] = None
    issue_number: int
    issue_title: str
    # running | success | failed | escalated | timed-out
    status: str = "running"
    pr_url: Optional[str] = None
    acus_used: Optional[float] = None
    cost_usd: Optional[float] = None
    acus_estimated: bool = False
    user_messages: Optional[int] = None
    session_size: Optional[str] = None  # XS | S | M | L | XL
    health: Optional[str] = None        # Healthy | Unhealthy | Very unhealthy
    escalation_reason: Optional[str] = None
    created_at: datetime
    completed_at: Optional[datetime] = None
    duration_seconds: Optional[int] = None

    # Track consecutive ACU / time threshold breaches before we kill
    acu_breach_count: int = 0
    time_breach_count: int = 0

    def duration_display(self) -> str:
        """Human-readable duration string."""
        secs = self.duration_seconds
        if secs is None:
            # live elapsed
            secs = int((datetime.utcnow() - self.created_at).total_seconds())
        m, s = divmod(secs, 60)
        h, m = divmod(m, 60)
        if h:
            return f"{h}h {m}m {s}s"
        if m:
            return f"{m}m {s}s"
        return f"{s}s"

    def cost_display(self) -> str:
        if self.cost_usd is None:
            return "—"
        return f"~${self.cost_usd:.3f}"

    def acus_display(self) -> str:
        if self.acus_used is None:
            return "—"
        return f"{self.acus_used:.3f}"


class SessionSummary(BaseModel):
    total: int
    running: int
    success: int
    failed: int
    escalated: int
    total_acus: float
    avg_acus: float
    total_cost_usd: float
    avg_cost_usd: float
    avg_duration_seconds: Optional[float]
    # Business value (ROI) metrics
    hours_saved: float = 0.0
    labor_cost_avoided: float = 0.0
    net_savings_usd: float = 0.0
    roi_multiple: Optional[float] = None
