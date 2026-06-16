#!/usr/bin/env python3
"""
Create 6 additional realistic, well-scoped remediation issues on the fork.

By default these are created WITHOUT the 'devin-fix' label, so the running
poller will NOT auto-dispatch them (each Devin session costs real ACUs).
Label them when you want to trigger:

    gh issue edit <N> --add-label devin-fix --repo nate-devin-lab1/superset

Or label all of them at creation time:

    LABEL_NOW=1 python3 scripts/create_more_issues.py
"""

import json
import os
import sys
import urllib.request
import urllib.error

REPO = "nate-devin-lab1/superset"
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
LABEL_NOW = os.environ.get("LABEL_NOW", "") not in ("", "0", "false", "no")
API = "https://api.github.com"

ISSUES = [
    {
        "title": "Replace naive datetime.utcnow() with timezone-aware datetimes",
        "body": (
            "## Problem\n\n"
            "`datetime.utcnow()` and `datetime.utcfromtimestamp()` return *naive* datetimes and are "
            "deprecated as of Python 3.12. They are a common source of timezone bugs.\n\n"
            "## Task\n"
            "1. Find all uses of `datetime.utcnow()` / `datetime.utcfromtimestamp()` in the Python source.\n"
            "2. Replace with timezone-aware equivalents: `datetime.now(timezone.utc)` and "
            "`datetime.fromtimestamp(ts, tz=timezone.utc)`.\n"
            "3. Ensure `timezone` is imported from `datetime`.\n\n"
            "## Acceptance criteria\n"
            "- No `utcnow()` / `utcfromtimestamp()` calls remain in non-test source.\n"
            "- Existing tests still pass."
        ),
    },
    {
        "title": "Migrate deprecated flask.Markup / flask.escape imports to markupsafe",
        "body": (
            "## Problem\n\n"
            "`flask.Markup` and `flask.escape` were deprecated and removed in Flask 2.3+. Importing "
            "them from `flask` raises `ImportError` on current Flask.\n\n"
            "## Task\n"
            "1. Find imports of `Markup` / `escape` from `flask`.\n"
            "2. Import them from `markupsafe` instead (`from markupsafe import Markup, escape`).\n"
            "3. Ensure `markupsafe` is declared as a dependency.\n\n"
            "## Acceptance criteria\n"
            "- No `Markup`/`escape` imported from `flask`.\n"
            "- Existing tests still pass."
        ),
    },
    {
        "title": "Use lazy %-style logging instead of f-strings in logger calls",
        "body": (
            "## Problem\n\n"
            "Using f-strings inside logging calls (`logger.info(f\"...{x}\")`) eagerly formats the "
            "string even when the log level is disabled, and trips pylint `logging-fstring-interpolation` "
            "(W1203).\n\n"
            "## Task\n"
            "1. Identify logger calls that use f-strings in a target module/package.\n"
            "2. Convert them to lazy `%` form: `logger.info(\"... %s\", x)`.\n"
            "3. Keep messages and arguments equivalent.\n\n"
            "## Acceptance criteria\n"
            "- Targeted logger calls use `%` placeholders, not f-strings.\n"
            "- `pylint --disable=all --enable=W1203` reports no new violations in the touched files.\n"
            "- Existing tests still pass."
        ),
    },
    {
        "title": "Replace runtime assert statements with explicit exceptions",
        "body": (
            "## Problem\n\n"
            "`assert` statements are stripped when Python runs with `-O`, so using them for runtime "
            "validation in production code is unsafe (the check silently disappears).\n\n"
            "## Task\n"
            "1. Find `assert` statements used for validation in non-test source files.\n"
            "2. Replace each with an explicit check that raises an appropriate exception "
            "(`ValueError`, `RuntimeError`, etc.).\n"
            "3. Leave asserts in test files untouched.\n\n"
            "## Acceptance criteria\n"
            "- No validation `assert`s remain in non-test runtime code paths in the touched module.\n"
            "- Existing tests still pass."
        ),
    },
    {
        "title": "Fix mutable default arguments (def f(x=[]) / x={})",
        "body": (
            "## Problem\n\n"
            "Mutable default arguments (`def f(items=[])`, `def g(opts={})`) are shared across calls "
            "and are a classic Python bug (flake8-bugbear B006).\n\n"
            "## Task\n"
            "1. Find function/method definitions with mutable default arguments in the source tree.\n"
            "2. Replace the default with `None` and initialise inside the body "
            "(`if items is None: items = []`).\n\n"
            "## Acceptance criteria\n"
            "- No mutable default arguments remain in the touched files.\n"
            "- Behaviour is unchanged; existing tests still pass."
        ),
    },
    {
        "title": "Ensure files are opened with context managers (no leaked handles)",
        "body": (
            "## Problem\n\n"
            "Several call sites open files with bare `open(...)` without a `with` block or `.close()`, "
            "leaking file descriptors (flake8 `SIM115` / resource-warning).\n\n"
            "## Task\n"
            "1. Find `open(...)` calls in non-test source that are not wrapped in a `with` statement.\n"
            "2. Refactor them to use `with open(...) as f:` so handles are always closed.\n\n"
            "## Acceptance criteria\n"
            "- Targeted `open()` calls use context managers.\n"
            "- Existing tests still pass."
        ),
    },
]


def api_request(method, path, body=None):
    url = f"{API}{path}"
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "devin-superset-automation",
    })
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        print(f"  HTTP {e.code} {method} {path}: {e.read().decode()[:200]}")
        return None


def main():
    if not GITHUB_TOKEN:
        print("ERROR: GITHUB_TOKEN not set.")
        sys.exit(1)

    labels = ["devin-fix"] if LABEL_NOW else []
    print(f"Creating {len(ISSUES)} issues on {REPO} "
          f"({'WITH' if LABEL_NOW else 'WITHOUT'} devin-fix label)...\n")

    created = []
    for issue in ISSUES:
        result = api_request("POST", f"/repos/{REPO}/issues", {
            "title": issue["title"], "body": issue["body"], "labels": labels,
        })
        if result:
            print(f"  #{result['number']}: {result['title']}")
            print(f"    {result['html_url']}")
            created.append(result)

    print(f"\nDone. Created {len(created)}/{len(ISSUES)} issues.")
    if not LABEL_NOW and created:
        nums = " ".join(str(r["number"]) for r in created)
        print("\nTo trigger remediation, label any of them:")
        print(f"  for n in {nums}; do gh issue edit $n --add-label devin-fix --repo {REPO}; done")


if __name__ == "__main__":
    main()
