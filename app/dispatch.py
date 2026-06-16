from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

from app import db, devin_client, github_client
from app.models import SessionRecord

log = logging.getLogger(__name__)

GITHUB_REPO = os.environ.get("GITHUB_REPO", "")


async def dispatch_issue(
    issue_number: int,
    issue_title: str,
    issue_body: str,
    issue_url: str,
    *,
    budget_exceeded: bool = False,
    source: str = "webhook",
) -> dict:
    """
    Shared entry point for starting a Devin session for an issue.

    Used by BOTH the webhook handler and the label poller so the behaviour is
    identical regardless of how the issue was discovered. Handles:
      - org budget gate
      - idempotency (no duplicate session per issue)
      - Devin session creation
      - DB persistence
      - "started" comment on the issue

    Returns a dict describing the outcome.
    """
    # --- Org budget gate ---
    if budget_exceeded:
        await github_client.post_comment(
            GITHUB_REPO, issue_number,
            "## ⛔ Budget Ceiling Reached\n\n"
            "The organisation's daily ACU budget has been exhausted. "
            "No new Devin sessions can be started until the next billing day.\n\n"
            "This issue has been labeled **`needs-human-review`** for manual triage."
        )
        await github_client.add_label(GITHUB_REPO, issue_number, "needs-human-review")
        await github_client.remove_label(GITHUB_REPO, issue_number, "devin-fix")
        return {"status": "budget_exceeded", "issue_number": issue_number}

    # --- Idempotency: never start a second session for an issue we already handle ---
    existing = await db.get_active_or_successful_for_issue(issue_number)
    if existing:
        log.info(
            "Issue #%d already has a %s session (%s) — skipping (source=%s)",
            issue_number, existing.status, existing.session_id, source,
        )
        return {"status": "skipped_duplicate", "reason": existing.status, "session_id": existing.session_id}

    # --- Create Devin session ---
    session_data = await devin_client.create_session(
        issue_number=issue_number,
        issue_title=issue_title,
        issue_body=issue_body,
        issue_url=issue_url,
        repo=GITHUB_REPO,
    )
    if not session_data:
        log.error("Failed to create Devin session for issue #%d", issue_number)
        return {"status": "error", "issue_number": issue_number}

    session_id = session_data.get("session_id") or session_data.get("id", "")
    devin_url = session_data.get("url", f"https://app.devin.ai/sessions/{session_id}")

    # --- Persist ---
    record = SessionRecord(
        session_id=session_id,
        devin_url=devin_url,
        issue_number=issue_number,
        issue_title=issue_title,
        status="running",
        created_at=datetime.now(timezone.utc),
    )
    await db.insert_session(record)

    # --- Comment on the issue ---
    await github_client.post_session_started_comment(
        repo=GITHUB_REPO,
        issue_number=issue_number,
        session_id=session_id,
        devin_url=devin_url,
    )

    log.info("Dispatched session %s for issue #%d (source=%s)", session_id, issue_number, source)
    return {"status": "created", "session_id": session_id, "url": devin_url}
