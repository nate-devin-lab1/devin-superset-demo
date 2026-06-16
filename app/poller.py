from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone

from app import cost, db, devin_client, dispatch, github_client, guardrails

log = logging.getLogger(__name__)

POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL_SECONDS", "30"))
GITHUB_REPO = os.environ.get("GITHUB_REPO", "")
ACU_PRICE_USD = float(os.environ.get("ACU_PRICE_USD", "0.07"))
# How long after completion to keep re-syncing ACUs (consumption API lag)
COST_SETTLE_WINDOW_SECONDS = int(os.environ.get("COST_SETTLE_WINDOW_SECONDS", "1800"))

# Label polling: a tunnel-free backstop to the webhook. Scans GitHub for open
# issues labeled `devin-fix` and dispatches any not already tracked.
ENABLE_LABEL_POLLING = os.environ.get("ENABLE_LABEL_POLLING", "true").lower() in ("1", "true", "yes")
DEVIN_FIX_LABEL = os.environ.get("DEVIN_FIX_LABEL", "devin-fix")

# Flag set when the org budget ceiling is hit — blocks new sessions
org_budget_exceeded: bool = False


async def poll_loop() -> None:
    """Main background loop: runs every POLL_INTERVAL seconds."""
    log.info("Poller started (interval=%ds)", POLL_INTERVAL)
    while True:
        try:
            await _tick()
        except Exception:
            log.exception("Unhandled error in poller tick")
        await asyncio.sleep(POLL_INTERVAL)


async def _tick() -> None:
    global org_budget_exceeded

    # --- 1. Check org-wide budget ceiling ---
    budget_hit, org_acus = await guardrails.check_org_budget()
    if budget_hit and not org_budget_exceeded:
        org_budget_exceeded = True
        reason = f"Org daily budget ceiling reached ({org_acus:.3f} ACUs >= {guardrails.MAX_TOTAL_ACUS:.1f})"
        log.warning("Org budget ceiling hit — killing all running sessions")
        await guardrails.kill_all_running_for_budget(reason)
        return
    elif not budget_hit:
        org_budget_exceeded = False

    # --- 2. Poll each running session ---
    running = await db.list_running_sessions()
    for record in running:
        try:
            session_data = await devin_client.get_session(record.session_id)
            if session_data is None:
                continue

            # --- 2a. Check per-session guardrails first ---
            escalation_reason = await guardrails.evaluate_session(record)
            if escalation_reason:
                await guardrails.kill_and_escalate(record, escalation_reason)
                continue

            # --- 2b. Check if session reached a terminal state ---
            if devin_client.is_terminal(session_data):
                await _handle_terminal(record, session_data)
            else:
                # Still running: refresh live size/health from message count
                await _refresh_size_health(record)
                await db.update_session(record)

        except devin_client.SessionNotFound:
            # Session was deleted/stopped externally — mark it stopped so it
            # disappears from the "running" list and doesn't loop forever.
            await _handle_externally_stopped(record)
        except Exception:
            log.exception("Error polling session %s", record.session_id)

    # --- 3. Label polling: discover newly-labeled issues without a webhook ---
    if ENABLE_LABEL_POLLING:
        await _scan_labeled_issues()

    # --- 4. Re-sync ACUs for recently completed sessions (consumption API lags) ---
    await _resync_recent_costs()


async def _scan_labeled_issues() -> None:
    """
    Pull-based trigger: list open issues labeled `devin-fix` and dispatch any we
    aren't already handling. Dedup lives in dispatch_issue, so this is safe to run
    alongside the webhook — whichever sees the issue first wins; the other no-ops.
    """
    issues = await github_client.list_issues_by_label(GITHUB_REPO, DEVIN_FIX_LABEL)
    for issue in issues:
        result = await dispatch.dispatch_issue(
            issue_number=issue["number"],
            issue_title=issue.get("title", ""),
            issue_body=issue.get("body") or "",
            issue_url=issue.get("html_url", ""),
            budget_exceeded=org_budget_exceeded,
            source="poll",
        )
        # Only log when we actually started something (dedup skips are quiet)
        if result["status"] == "created":
            log.info("Label poll dispatched issue #%s", issue["number"])


async def _refresh_size_health(record) -> None:
    """
    Fetch the user-message count, classify the session into Devin's t-shirt size
    + health, and set the fields on the record (no DB write).
    """
    msgs = await devin_client.get_user_message_count(record.session_id)
    if msgs is not None:
        record.user_messages = msgs
    record.session_size, record.health = cost.classify_size(record.cost_usd, record.user_messages)


async def _resync_recent_costs() -> None:
    """
    ACU consumption is reported with a lag, so a session can finalize before its
    ACUs are visible. Re-fetch ACUs for sessions completed within the settle
    window and update cost if the number has changed.
    """
    sessions = await db.list_sessions()
    now = datetime.now(timezone.utc)
    for record in sessions:
        if record.status == "running" or record.completed_at is None:
            continue
        completed = record.completed_at
        if completed.tzinfo is None:
            completed = completed.replace(tzinfo=timezone.utc)
        if (now - completed).total_seconds() > COST_SETTLE_WINDOW_SECONDS:
            continue
        real_acus = await devin_client.get_session_acus(record.session_id)
        acus, estimated = cost.effective_acus(real_acus, record.duration_seconds)
        prev_msgs = record.user_messages
        await _refresh_size_health(record)
        if (acus != (record.acus_used or 0) or estimated != record.acus_estimated
                or record.user_messages != prev_msgs):
            record.acus_used = acus
            record.cost_usd = cost.to_cost(acus)
            record.acus_estimated = estimated
            record.session_size, record.health = cost.classify_size(record.cost_usd, record.user_messages)
            await db.update_session(record)
            src = "est" if estimated else "api"
            log.info(
                "Re-synced %s: %.3f ACUs (%s, $%.3f) size=%s msgs=%s",
                record.session_id, acus, src, record.cost_usd, record.session_size, record.user_messages,
            )


async def _handle_terminal(record, session_data: dict) -> None:
    """Process a session that has finished or errored."""
    now = datetime.now(timezone.utc)
    created = record.created_at.replace(tzinfo=timezone.utc) if record.created_at.tzinfo is None else record.created_at

    record.completed_at = now
    record.duration_seconds = int((now - created).total_seconds())

    # Determine success vs failure using v3 status fields
    record.status = "success" if devin_client.is_successful(session_data) else "failed"

    # Extract PR URL
    pr_url = devin_client.extract_pr_url(session_data)
    if pr_url:
        record.pr_url = pr_url

    # Fetch final ACU consumption (fall back to runtime estimate if API reports 0)
    real_acus = await devin_client.get_session_acus(record.session_id)
    acus, estimated = cost.effective_acus(real_acus, record.duration_seconds)
    record.acus_used = acus
    record.cost_usd = cost.to_cost(acus)
    record.acus_estimated = estimated

    # Final size/health classification (message count + cost)
    await _refresh_size_health(record)

    await db.update_session(record)
    log.info(
        "Session %s finished: status=%s pr=%s acus=%.3f duration=%ds",
        record.session_id, record.status, record.pr_url or "none",
        record.acus_used or 0, record.duration_seconds,
    )

    # Post completion comment on the GitHub issue
    await github_client.post_session_completed_comment(
        repo=GITHUB_REPO,
        issue_number=record.issue_number,
        session_id=record.session_id,
        devin_url=record.devin_url or "",
        pr_url=record.pr_url,
        acus_used=record.acus_used,
        duration_seconds=record.duration_seconds,
    )


async def _handle_externally_stopped(record) -> None:
    """
    Called when Devin returns 404 for a session we think is still running.
    The session was deleted or stopped outside of this automation (e.g. via
    the Devin UI). Mark it `stopped` with a timestamp so the poller stops
    polling it and the dashboard reflects the real state.
    """
    now = datetime.now(timezone.utc)
    created = record.created_at.replace(tzinfo=timezone.utc) if record.created_at.tzinfo is None else record.created_at

    record.status = "stopped"
    record.completed_at = now
    record.duration_seconds = int((now - created).total_seconds())

    # Best-effort cost: use runtime estimate since we can't query the API
    _, estimated = cost.effective_acus(None, record.duration_seconds)
    if record.acus_used is None:
        acus, _ = cost.effective_acus(None, record.duration_seconds)
        record.acus_used = acus
        record.cost_usd = cost.to_cost(acus)
        record.acus_estimated = True

    await db.update_session(record)
    log.info(
        "Session %s marked stopped (externally deleted): duration=%ds",
        record.session_id, record.duration_seconds,
    )
