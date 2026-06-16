#!/usr/bin/env python3
"""
One-shot script: creates 5 well-scoped issues on nate-devin-lab1/superset,
sets up the required labels, and applies 'devin-fix' to each issue.
"""

import os
import sys
import json
import urllib.request
import urllib.error

REPO = "nate-devin-lab1/superset"
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
API = "https://api.github.com"

ISSUES = [
    {
        "title": "Replace deprecated distutils.version with packaging.version",
        "body": (
            "## Problem\n\n"
            "`distutils` was deprecated in Python 3.10 and fully removed in Python 3.12. "
            "Superset still imports `distutils.version.StrictVersion` / `LooseVersion` in several places, "
            "which causes `ImportError` on Python 3.12+.\n\n"
            "## Task\n\n"
            "1. Search the codebase for all imports of `distutils.version`.\n"
            "2. Replace them with the equivalent from the `packaging` library "
            "(`packaging.version.Version`).\n"
            "3. Add `packaging` to `setup.py` / `pyproject.toml` if not already present.\n"
            "4. Verify no remaining `distutils` imports exist.\n\n"
            "## Acceptance criteria\n"
            "- No `distutils` imports remain in the codebase.\n"
            "- All replaced call sites use `packaging.version.Version`.\n"
            "- Existing tests still pass."
        ),
    },
    {
        "title": "Replace pkg_resources with importlib.metadata for package introspection",
        "body": (
            "## Problem\n\n"
            "`pkg_resources` (from `setuptools`) is heavy, slow to import, and marked for eventual "
            "deprecation. Python 3.8+ ships `importlib.metadata` in the standard library, which "
            "covers the common use-cases (reading package versions, entry points).\n\n"
            "## Task\n\n"
            "1. Find all `import pkg_resources` / `from pkg_resources import ...` usages.\n"
            "2. Replace version lookups (`pkg_resources.get_distribution(...).version`) with "
            "`importlib.metadata.version(...)`.\n"
            "3. Replace any `pkg_resources.resource_string` / `resource_filename` calls with "
            "`importlib.resources` equivalents.\n"
            "4. Remove `pkg_resources` from runtime dependencies if no other usages remain.\n\n"
            "## Acceptance criteria\n"
            "- No runtime `pkg_resources` imports remain.\n"
            "- Replaced call sites use `importlib.metadata` or `importlib.resources`.\n"
            "- Existing tests still pass."
        ),
    },
    {
        "title": "Replace bare except clauses with explicit except Exception",
        "body": (
            "## Problem\n\n"
            "Bare `except:` clauses catch `BaseException`, including `KeyboardInterrupt` and "
            "`SystemExit`. This masks serious errors, makes debugging harder, and fails linting "
            "(`flake8 E722`, `pylint broad-except`).\n\n"
            "## Task\n\n"
            "1. Find all bare `except:` blocks in the Python source tree (excluding tests if desired).\n"
            "2. Replace each with `except Exception:` (or a more specific exception type where "
            "the context makes the intent clear).\n"
            "3. Add a brief comment where the exception is intentionally swallowed.\n\n"
            "## Acceptance criteria\n"
            "- Zero bare `except:` clauses remain in non-test source files.\n"
            "- `flake8 --select=E722` reports no violations.\n"
            "- Existing tests still pass."
        ),
    },
    {
        "title": "Remove hardcoded localhost references from configuration templates",
        "body": (
            "## Problem\n\n"
            "Several configuration files and templates contain hardcoded `localhost` or `127.0.0.1` "
            "URLs (e.g. database URIs, cache backends, Celery broker URLs). "
            "This is a security and portability issue — it encourages copy-paste of dev config into "
            "production and makes containerised deployments error-prone.\n\n"
            "## Task\n\n"
            "1. Search `superset/config.py`, `docker/`, and example config files for hardcoded "
            "`localhost` / `127.0.0.1` in connection strings.\n"
            "2. Replace them with environment-variable-driven defaults, e.g.:\n"
            "   ```python\n"
            "   SQLALCHEMY_DATABASE_URI = os.environ.get(\n"
            "       'DATABASE_URL',\n"
            "       'sqlite:///superset.db'\n"
            "   )\n"
            "   ```\n"
            "3. Update the example `.env` / `docker-compose` files to document the new variables.\n\n"
            "## Acceptance criteria\n"
            "- No bare `localhost` / `127.0.0.1` strings in connection-string config values.\n"
            "- Each replaced value has an env-var fallback with a safe default.\n"
            "- Existing tests still pass."
        ),
    },
    {
        "title": "Add __all__ exports to key public __init__.py modules",
        "body": (
            "## Problem\n\n"
            "Several public-facing `__init__.py` files in Superset lack `__all__` definitions. "
            "This causes mypy to emit `implicit re-export` errors under `--no-implicit-reexport` "
            "(the strict default), makes the public API surface ambiguous, and bloats wildcard imports.\n\n"
            "## Task\n\n"
            "1. Identify the top-level `__init__.py` files that export symbols used by downstream "
            "consumers (e.g. `superset/__init__.py`, `superset/models/__init__.py`, "
            "`superset/views/__init__.py`).\n"
            "2. Add an explicit `__all__` list to each, enumerating only the intended public exports.\n"
            "3. Run `mypy --no-implicit-reexport` on the affected modules and confirm zero new errors.\n\n"
            "## Acceptance criteria\n"
            "- All identified `__init__.py` files have an explicit `__all__`.\n"
            "- `mypy --no-implicit-reexport` passes on the affected modules.\n"
            "- Existing tests still pass."
        ),
    },
]

LABELS = [
    {"name": "devin-fix", "color": "0075ca", "description": "Queued for automated remediation by Devin"},
    {"name": "needs-human-review", "color": "e4e669", "description": "Devin could not resolve — requires human triage"},
]


def api_request(method: str, path: str, body=None):
    url = f"{API}{path}"
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "devin-superset-automation",
        },
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body_text = e.read().decode()
        print(f"  HTTP {e.code} {method} {path}: {body_text[:200]}")
        return None


def ensure_labels():
    print("Setting up labels...")
    existing_resp = api_request("GET", f"/repos/{REPO}/labels?per_page=100")
    existing = {l["name"] for l in (existing_resp or [])}
    for label in LABELS:
        if label["name"] in existing:
            print(f"  Label '{label['name']}' already exists, skipping.")
        else:
            result = api_request("POST", f"/repos/{REPO}/labels", label)
            if result:
                print(f"  Created label '{label['name']}'.")


def create_issues():
    print("\nCreating issues...")
    created = []
    for issue in ISSUES:
        result = api_request("POST", f"/repos/{REPO}/issues", {
            "title": issue["title"],
            "body": issue["body"],
            "labels": ["devin-fix"],
        })
        if result:
            print(f"  #{result['number']}: {result['title']}")
            print(f"    {result['html_url']}")
            created.append(result)
        else:
            print(f"  FAILED to create: {issue['title']}")
    return created


def main():
    if not GITHUB_TOKEN:
        print("ERROR: GITHUB_TOKEN environment variable not set.")
        sys.exit(1)

    print(f"Target repo: {REPO}\n")
    ensure_labels()
    created = create_issues()
    print(f"\nDone. Created {len(created)}/{len(ISSUES)} issues.")


if __name__ == "__main__":
    main()
