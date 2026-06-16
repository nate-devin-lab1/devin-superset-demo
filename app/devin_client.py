from __future__ import annotations

import os
import logging
from typing import Optional

import httpx

log = logging.getLogger(__name__)

DEVIN_API_KEY = os.environ.get("DEVIN_API_KEY", "")
DEVIN_ORG_ID = os.environ.get("DEVIN_ORG_ID", "")
BASE_V3 = "https://api.devin.ai/v3"
BASE_V1 = "https://api.devin.ai/v1"


def _headers() -> dict:
    return {"Authorization": f"Bearer {DEVIN_API_KEY}"}


def _session_prompt(issue_number: int, issue_title: str, issue_body: str, issue_url: str, repo: str) -> str:
    return f"""You are fixing a GitHub issue on the repository {repo}.

Issue #{issue_number}: {issue_title}
URL: {issue_url}

Issue description:
{issue_body}

Instructions:
1. Clone or use the repository {repo}.
2. Carefully read the issue description and implement the fix.
3. Make sure all existing tests still pass after your changes.
4. Open a pull request against the default branch (main or master) with a clear title and description referencing this issue.
5. Once the PR is open, post a comment on issue #{issue_number} with the PR URL.

Focus only on the changes described in the issue. Keep the diff minimal and targeted.
"""


async def create_session(
    issue_number: int,
    issue_title: str,
    issue_body: str,
    issue_url: str,
    repo: str,
) -> Optional[dict]:
    """Create a Devin session to fix the given issue. Returns the session dict or None on error."""
    prompt = _session_prompt(issue_number, issue_title, issue_body, issue_url, repo)
    url = f"{BASE_V3}/organizations/{DEVIN_ORG_ID}/sessions"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(url, headers=_headers(), json={"prompt": prompt})
    if resp.status_code not in (200, 201):
        log.error("Failed to create Devin session: %s %s", resp.status_code, resp.text[:300])
        return None
    data = resp.json()
    log.info("Created Devin session %s for issue #%d", data.get("session_id"), issue_number)
    return data


class SessionNotFound(Exception):
    """Raised when the Devin API returns 404 for a session (deleted/expired)."""


async def get_session(session_id: str) -> Optional[dict]:
    """
    Fetch current session details from the v3 API.

    Raises SessionNotFound if the API returns 404 so callers can treat a
    deleted/stopped session as a terminal state rather than a transient error.
    Returns None for other non-200 responses.
    """
    url = f"{BASE_V3}/organizations/{DEVIN_ORG_ID}/sessions/{session_id}"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, headers=_headers())
    if resp.status_code == 404:
        log.warning("Session %s not found on Devin (404) — treating as stopped", session_id)
        raise SessionNotFound(session_id)
    if resp.status_code != 200:
        log.error("Failed to get session %s: %s %s", session_id, resp.status_code, resp.text[:200])
        return None
    return resp.json()


async def terminate_session(session_id: str) -> bool:
    """Terminate an active session via v3 API. Returns True on success."""
    url = f"{BASE_V3}/organizations/{DEVIN_ORG_ID}/sessions/{session_id}"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.delete(url, headers=_headers())
    if resp.status_code in (200, 204):
        log.info("Terminated session %s", session_id)
        return True
    log.error("Failed to terminate session %s: %s %s", session_id, resp.status_code, resp.text[:200])
    return False


async def get_session_acus(session_id: str) -> Optional[float]:
    """
    Fetch total ACUs consumed by a specific session.
    Prefers the acus_consumed field on the session object (v3) — falls back
    to the dedicated consumption endpoint if not present.
    """
    session = await get_session(session_id)
    if session is not None and session.get("acus_consumed") is not None:
        return float(session["acus_consumed"])
    # Fallback: dedicated consumption endpoint
    url = f"{BASE_V3}/organizations/{DEVIN_ORG_ID}/consumption/daily/sessions/{session_id}"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, headers=_headers())
    if resp.status_code != 200:
        log.warning("Could not fetch ACUs for session %s: %s", session_id, resp.status_code)
        return None
    data = resp.json()
    return data.get("total_acus")


async def get_user_message_count(session_id: str) -> Optional[int]:
    """
    Return the number of user-authored messages in a session. This is the
    message-count signal Devin uses for its session-size/health classification.
    """
    url = f"{BASE_V3}/organizations/{DEVIN_ORG_ID}/sessions/{session_id}/messages"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, headers=_headers())
    if resp.status_code != 200:
        log.warning("Could not fetch messages for session %s: %s", session_id, resp.status_code)
        return None
    items = resp.json().get("items", [])
    return sum(1 for m in items if m.get("source") == "user")


async def get_org_daily_acus() -> Optional[float]:
    """Fetch total ACUs consumed by the org today (for budget ceiling check)."""
    url = f"{BASE_V3}/organizations/{DEVIN_ORG_ID}/consumption/daily"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, headers=_headers())
    if resp.status_code != 200:
        log.warning("Could not fetch org daily ACUs: %s", resp.status_code)
        return None
    data = resp.json()
    return data.get("total_acus")


def extract_pr_url(session_data: dict) -> Optional[str]:
    """Extract PR URL from a v3 session response (pull_requests list)."""
    prs = session_data.get("pull_requests")
    if prs and isinstance(prs, list) and len(prs) > 0:
        first = prs[0]
        if isinstance(first, dict):
            # v3 schema uses pr_url; fall back to common alternatives
            return first.get("pr_url") or first.get("url") or first.get("html_url")
        if isinstance(first, str):
            return first
    return None


def has_pull_request(session_data: dict) -> bool:
    """Return True if the session has opened at least one PR."""
    prs = session_data.get("pull_requests")
    return bool(prs and isinstance(prs, list) and len(prs) > 0)


def is_terminal(session_data: dict) -> bool:
    """
    Return True if the session has reached a state we should finalize on.

    For this automation, the success signal is "a PR has been opened" — Devin
    typically opens the PR then goes idle (status_detail=waiting_for_user/blocked,
    or sleeps). We treat an open PR as completion regardless of idle status, plus
    the genuinely terminal statuses for failure cases.
    """
    status = session_data.get("status", "")
    status_detail = session_data.get("status_detail", "")
    terminal_statuses = {"exit", "error", "finished", "expired", "blocked"}
    if has_pull_request(session_data):
        return True
    return status in terminal_statuses or status_detail in terminal_statuses


def is_successful(session_data: dict) -> bool:
    """Return True if the session completed successfully (opened a PR or exited cleanly)."""
    if has_pull_request(session_data):
        return True
    status = session_data.get("status", "")
    status_detail = session_data.get("status_detail", "")
    return status == "exit" or status_detail in ("finished", "complete", "success")
