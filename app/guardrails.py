from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Optional

from app import cost, db, devin_client, github_client
from app.models import SessionRecord

log = logging.getLogger(__name__)

MAX_SESSION_ACUS = float(os.environ.get("MAX_SESSION_ACUS", "5.0"))
MAX_SESSION_MINUTES = float(os.environ.get("MAX_SESSION_MINUTES", "60"))
MAX_TOTAL_ACUS = float(os.environ.get("MAX_TOTAL_ACUS", "50.0"))
ACUS_KILL_CONFIRMATIONS = int(os.environ.get("ACUS_KILL_CONFIRMATIONS", "2"))
GITHUB_REPO = os.environ.get("GITHUB_REPO", "")
ACU_PRICE_USD = float(os.environ.get("ACU_PRICE_USD", "0.07"))


async def check_org_budget() -> tuple[bool, Optional[float]]:
    """
    Check whether the org-wide daily ACU budget ceiling has been reached.
    Returns (budget_exceeded, total_acus_today).
    """
    total = await devin_client.get_org_daily_acus()
    if total is None:
        return False, None
    exceeded = total >= MAX_TOTAL_ACUS
    if exceeded:
        log.warning("Org daily ACU budget exceeded: %.3f >= %.3f", total, MAX_TOTAL_ACUS)
    return exceeded, total


async def evaluate_session(record: SessionRecord) -> Optional[str]:
    """
    Evaluate a single running session against per-session guardrails.
    Returns an escalation reason string if the session should be killed, else None.

    Uses ACUS_KILL_CONFIRMATIONS to require multiple consecutive threshold reads
    before firing, guarding against consumption API reporting lag.
    """
    now = datetime.now(timezone.utc)
    created = record.created_at.replace(tzinfo=timezone.utc) if record.created_at.tzinfo is None else record.created_at
    elapsed_seconds = (now - created).total_seconds()
    elapsed_minutes = elapsed_seconds / 60

    # --- Time ceiling ---
    if elapsed_minutes >= MAX_SESSION_MINUTES:
        record.time_breach_count += 1
        log.warning(
            "Session %s time breach %d/%d (%.1fm elapsed)",
            record.session_id, record.time_breach_count, ACUS_KILL_CONFIRMATIONS, elapsed_minutes,
        )
        if record.time_breach_count >= ACUS_KILL_CONFIRMATIONS:
            return f"Time limit exceeded ({elapsed_minutes:.0f}m >= {MAX_SESSION_MINUTES:.0f}m)"
    else:
        record.time_breach_count = 0

    # --- ACU ceiling (uses real ACUs, falling back to runtime estimate) ---
    real_acus = await devin_client.get_session_acus(record.session_id)
    acus, estimated = cost.effective_acus(real_acus, int(elapsed_seconds))
    record.acus_used = acus
    record.cost_usd = cost.to_cost(acus)
    record.acus_estimated = estimated

    if acus >= MAX_SESSION_ACUS:
        record.acu_breach_count += 1
        log.warning(
            "Session %s ACU breach %d/%d (%.3f ACUs%s)",
            record.session_id, record.acu_breach_count, ACUS_KILL_CONFIRMATIONS,
            acus, " est" if estimated else "",
        )
        if record.acu_breach_count >= ACUS_KILL_CONFIRMATIONS:
            tag = " est" if estimated else ""
            return f"ACU ceiling exceeded ({acus:.3f}{tag} ACUs >= {MAX_SESSION_ACUS:.1f})"
    else:
        record.acu_breach_count = 0

    # Persist updated breach counts and ACU snapshot
    await db.update_session(record)
    return None


async def kill_and_escalate(record: SessionRecord, reason: str) -> None:
    """Terminate the Devin session and route the issue to a human."""
    log.info("Killing session %s — reason: %s", record.session_id, reason)

    # Terminate Devin session
    await devin_client.terminate_session(record.session_id)

    # Finalise record
    now = datetime.now(timezone.utc)
    record.status = "escalated"
    record.escalation_reason = reason
    record.completed_at = now
    created = record.created_at.replace(tzinfo=timezone.utc) if record.created_at.tzinfo is None else record.created_at
    record.duration_seconds = int((now - created).total_seconds())

    # Fetch final ACUs after termination (fall back to runtime estimate)
    real_acus = await devin_client.get_session_acus(record.session_id)
    acus, estimated = cost.effective_acus(real_acus, record.duration_seconds)
    record.acus_used = acus
    record.cost_usd = cost.to_cost(acus)
    record.acus_estimated = estimated

    await db.update_session(record)

    # GitHub: comment + label swap
    await github_client.escalate_issue(
        repo=GITHUB_REPO,
        issue_number=record.issue_number,
        issue_title=record.issue_title,
        session_id=record.session_id,
        devin_url=record.devin_url,
        reason=reason,
        acus_used=record.acus_used,
        duration_seconds=record.duration_seconds,
    )


async def kill_all_running_for_budget(reason: str) -> None:
    """Kill every running session because the org budget ceiling was hit."""
    running = await db.list_running_sessions()
    for record in running:
        await kill_and_escalate(record, reason)
