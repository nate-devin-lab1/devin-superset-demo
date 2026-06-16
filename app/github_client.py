from __future__ import annotations

import hashlib
import hmac
import logging
import os
from typing import Optional

import httpx

log = logging.getLogger(__name__)

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_WEBHOOK_SECRET = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
GITHUB_REPO = os.environ.get("GITHUB_REPO", "")
GITHUB_API = "https://api.github.com"


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def verify_signature(payload: bytes, signature_header: Optional[str]) -> bool:
    """Verify GitHub HMAC-SHA256 webhook signature."""
    if not GITHUB_WEBHOOK_SECRET:
        # Skip verification if no secret is configured (dev mode)
        log.warning("No GITHUB_WEBHOOK_SECRET set — skipping signature verification")
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(
        GITHUB_WEBHOOK_SECRET.encode(), payload, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(f"sha256={expected}", signature_header)


async def get_issue(repo: str, issue_number: int) -> Optional[dict]:
    """Fetch issue details from GitHub."""
    url = f"{GITHUB_API}/repos/{repo}/issues/{issue_number}"
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(url, headers=_headers())
    if resp.status_code != 200:
        log.error("Failed to fetch issue #%d: %s", issue_number, resp.status_code)
        return None
    return resp.json()


async def list_issues_by_label(repo: str, label: str) -> list[dict]:
    """
    List OPEN issues on the repo carrying the given label.
    Pull requests are filtered out (GitHub's issues API returns PRs too).
    """
    url = f"{GITHUB_API}/repos/{repo}/issues"
    params = {"labels": label, "state": "open", "per_page": "100"}
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(url, headers=_headers(), params=params)
    if resp.status_code != 200:
        log.error("Failed to list issues by label '%s': %s %s", label, resp.status_code, resp.text[:200])
        return []
    return [it for it in resp.json() if "pull_request" not in it]


async def post_comment(repo: str, issue_number: int, body: str) -> bool:
    """Post a comment on a GitHub issue."""
    url = f"{GITHUB_API}/repos/{repo}/issues/{issue_number}/comments"
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(url, headers=_headers(), json={"body": body})
    if resp.status_code not in (200, 201):
        log.error("Failed to post comment on #%d: %s %s", issue_number, resp.status_code, resp.text[:200])
        return False
    return True


async def add_label(repo: str, issue_number: int, label: str) -> bool:
    """Add a label to a GitHub issue."""
    url = f"{GITHUB_API}/repos/{repo}/issues/{issue_number}/labels"
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(url, headers=_headers(), json={"labels": [label]})
    return resp.status_code in (200, 201)


async def remove_label(repo: str, issue_number: int, label: str) -> bool:
    """Remove a label from a GitHub issue."""
    url = f"{GITHUB_API}/repos/{repo}/issues/{issue_number}/labels/{label}"
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.delete(url, headers=_headers())
    return resp.status_code in (200, 204)


async def escalate_issue(
    repo: str,
    issue_number: int,
    issue_title: str,
    session_id: str,
    devin_url: Optional[str],
    reason: str,
    acus_used: Optional[float],
    duration_seconds: Optional[int],
) -> None:
    """Post escalation comment, swap labels devin-fix → needs-human-review."""
    acus_str = f"{acus_used:.3f}" if acus_used is not None else "unknown"
    dur_str = _fmt_duration(duration_seconds)

    comment = (
        f"## ⚠️ Devin Auto-Escalation\n\n"
        f"Devin was unable to complete this issue within the configured limits and the session has been automatically terminated.\n\n"
        f"| Field | Value |\n"
        f"|---|---|\n"
        f"| **Reason** | {reason} |\n"
        f"| **ACUs consumed** | {acus_str} |\n"
        f"| **Duration** | {dur_str} |\n"
        f"| **Session** | [{session_id}]({devin_url}) |\n\n"
        f"This issue has been labeled **`needs-human-review`** for manual triage."
    )

    await post_comment(repo, issue_number, comment)
    await add_label(repo, issue_number, "needs-human-review")
    await remove_label(repo, issue_number, "devin-fix")
    log.info("Escalated issue #%d: %s", issue_number, reason)


async def post_session_started_comment(
    repo: str,
    issue_number: int,
    session_id: str,
    devin_url: str,
) -> None:
    comment = (
        f"## 🤖 Devin is on it!\n\n"
        f"A Devin session has been automatically created to remediate this issue.\n\n"
        f"| Field | Value |\n"
        f"|---|---|\n"
        f"| **Session ID** | `{session_id}` |\n"
        f"| **Session URL** | [{devin_url}]({devin_url}) |\n\n"
        f"Progress and results will be posted here once the session completes."
    )
    await post_comment(repo, issue_number, comment)


async def post_session_completed_comment(
    repo: str,
    issue_number: int,
    session_id: str,
    devin_url: str,
    pr_url: Optional[str],
    acus_used: Optional[float],
    duration_seconds: Optional[int],
) -> None:
    acus_str = f"{acus_used:.3f}" if acus_used is not None else "unknown"
    dur_str = _fmt_duration(duration_seconds)
    pr_str = f"[View PR]({pr_url})" if pr_url else "No PR opened"

    comment = (
        f"## ✅ Devin Completed\n\n"
        f"| Field | Value |\n"
        f"|---|---|\n"
        f"| **Session** | [{session_id}]({devin_url}) |\n"
        f"| **Pull Request** | {pr_str} |\n"
        f"| **ACUs consumed** | {acus_str} |\n"
        f"| **Duration** | {dur_str} |\n"
    )
    await post_comment(repo, issue_number, comment)


def _fmt_duration(seconds: Optional[int]) -> str:
    if seconds is None:
        return "unknown"
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h {m}m {s}s"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"
