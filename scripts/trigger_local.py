#!/usr/bin/env python3
"""
Trigger the automation locally — no public webhook / tunnel required.

Fetches a real GitHub issue, builds a GitHub-style "issues/labeled" payload,
signs it with your webhook secret, and POSTs it to the running server.

Usage:
    python3 scripts/trigger_local.py <issue_number>
    python3 scripts/trigger_local.py 1

Reads config from environment or the local .env file:
    GITHUB_TOKEN, GITHUB_REPO, GITHUB_WEBHOOK_SECRET, SERVER_URL (default http://localhost:8000)
"""

import hashlib
import hmac
import json
import os
import sys
import urllib.request
import urllib.error


def load_env():
    """Load KEY=VALUE pairs from a local .env file into os.environ (no overwrite)."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(here, ".env")
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.split("#")[0].strip())


def gh_get(repo, issue_number, token):
    url = f"https://api.github.com/repos/{repo}/issues/{issue_number}"
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "devin-trigger-local",
    })
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 scripts/trigger_local.py <issue_number>")
        sys.exit(1)

    load_env()
    issue_number = int(sys.argv[1])
    repo = os.environ.get("GITHUB_REPO", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
    server = os.environ.get("SERVER_URL", "http://localhost:8000")

    if not repo or not token:
        print("ERROR: GITHUB_REPO and GITHUB_TOKEN must be set (in .env or env).")
        sys.exit(1)

    print(f"Fetching issue #{issue_number} from {repo} ...")
    issue = gh_get(repo, issue_number, token)

    # Build a GitHub-style 'issues' / 'labeled' webhook payload
    payload = {
        "action": "labeled",
        "label": {"name": "devin-fix"},
        "issue": {
            "number": issue["number"],
            "title": issue["title"],
            "body": issue.get("body") or "",
            "html_url": issue["html_url"],
        },
    }
    body = json.dumps(payload).encode()

    headers = {"Content-Type": "application/json", "X-GitHub-Event": "issues"}
    # Sign with the same secret the server uses (both read the same .env), so
    # HMAC verification passes. If no secret is set, the server skips verification.
    if secret:
        sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        headers["X-Hub-Signature-256"] = f"sha256={sig}"

    print(f"POST {server}/webhook  (issue: {issue['title']!r})")
    req = urllib.request.Request(f"{server}/webhook", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            print(f"  -> HTTP {resp.status}: {resp.read().decode()}")
    except urllib.error.HTTPError as e:
        print(f"  -> HTTP {e.code}: {e.read().decode()}")
        sys.exit(1)

    print(f"\nDone. Watch it at {server}/dashboard")


if __name__ == "__main__":
    main()
