# Devin Superset Automation — Implementation Plan

## Overview

Build `devin-superset-automation`: a FastAPI + Docker event-driven automation server that uses the
Devin API to autonomously remediate GitHub issues on a forked Apache Superset repository. The system
includes per-session guardrails, cost tracking, and a live web dashboard — presentable to a VP of
Engineering audience.

---

## Requirements Source

Cognition take-home project (received June 10, 2026). Full brief: `Cognition - Next Steps - Take Home Project.pdf`

---

## Architecture

```
GitHub (fork: yourusername/superset)
    │  issue labeled: devin-fix
    ▼
[ngrok / public URL]
    │
    ▼
┌──────────────────────────────────────────────────────┐
│  FastAPI Server                                      │
│                                                      │
│  POST /webhook     ─► guardrails check               │
│                    ─► DevinClient.create_session()   │──► Devin API
│                                                      │
│  Background Poller (every 30s):                      │
│    - poll session status                             │◄── Devin API
│    - fetch ACU consumption per session               │
│    - apply guardrails (kill + escalate if needed)   │
│    - update SQLite DB                               │
│                                                      │
│  GET /dashboard    ─► Jinja2 HTML (auto-refresh)    │
│  GET /api/sessions ─► JSON metrics                  │
│  GET /health       ─► 200 OK                        │
└──────────────────────────────────────────────────────┘
         │
         ▼
    SQLite (sessions.db)
```

---

## Trigger

- **Event**: GitHub `issues` webhook, action = `labeled`
- **Filter**: label name = `devin-fix`
- **Auth**: HMAC-SHA256 signature verification (`X-Hub-Signature-256`)
- New sessions are blocked (webhook returns 429 + GitHub comment) if the org-wide daily ACU budget
  ceiling has been reached.

---

## Guardrails & Escalation (`app/guardrails.py`)

Three independent configurable ceilings, all set via `.env`:

| Env Var | Default | Description |
|---|---|---|
| `MAX_SESSION_ACUS` | `5.0` | Per-session ACU kill threshold |
| `MAX_SESSION_MINUTES` | `60` | Per-session wall-clock timeout (minutes) |
| `MAX_TOTAL_ACUS` | `50.0` | Org-wide daily ACU budget ceiling |
| `ACUS_KILL_CONFIRMATIONS` | `2` | Consecutive threshold breaches required before kill (avoids false kills from ACU reporting lag) |

### Escalation Flow

```
Poller detects threshold breach (2 consecutive reads):
  1. KILL session → DELETE /v1/sessions/{session_id}
  2. DB update   → status = "escalated", escalation_reason = "<reason>"
  3. GitHub      → post comment with ACU used, duration, session URL
  4. GitHub      → add label "needs-human-review", remove label "devin-fix"
```

Escalation reasons:
- `"ACU ceiling exceeded ({acus} ACUs >= {MAX_SESSION_ACUS})"`
- `"Time limit exceeded ({elapsed}m >= {MAX_SESSION_MINUTES}m)"`
- `"Org daily budget ceiling reached ({total} ACUs >= {MAX_TOTAL_ACUS})"`

For org-wide ceiling: all running sessions are killed and new webhook events are rejected until the
next billing day (midnight PST).

---

## Cost & Time Tracking

- **Per-session ACUs**: fetched from
  `GET /v3/organizations/{org_id}/consumption/daily/sessions/{session_id}` → `total_acus`
  (polled after session completes or is terminated)
- **Estimated cost**: `total_acus × ACU_PRICE_USD` (configurable, displayed as "~$X.XX")
- **Duration**: `completed_at - created_at` stored as `duration_seconds` in DB

---

## Web Dashboard (`/dashboard`)

### Summary Cards (top row)

| Card | Calculation |
|---|---|
| Issues Fixed | count of `status = success` |
| Avg Time to Resolution | mean `duration_seconds` of completed sessions |
| Total ACUs Used | sum of `acus_used` across all sessions |
| Avg Cost / Issue | mean of `cost_usd` for completed sessions |
| Total Cost | sum of `cost_usd` across all sessions |
| Escalations | count of `status = escalated` |

### Per-Issue Table

| Column | Source |
|---|---|
| Issue | title + GitHub link |
| Status | badge: running / success / failed / escalated / timed-out |
| Duration | `duration_seconds` formatted as `Xm Ys` (or live elapsed for running) |
| ACUs Used | `acus_used` (or live estimate for running) |
| Est. Cost | `~$cost_usd` |
| Devin Session | link to `app.devin.ai/sessions/...` |
| PR | link (or "—") |
| Escalation Reason | plain text (or "—") |

Dashboard auto-refreshes every 30s via JS `fetch` to `GET /api/sessions`.

---

## File Structure

```
devin-superset-automation/
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── requirements.txt
├── README.md
├── app/
│   ├── main.py              # FastAPI app: all routes, webhook handler, startup
│   ├── devin_client.py      # Devin API wrapper (create/terminate/get session + get ACUs)
│   ├── github_client.py     # HMAC verification, post comments, manage labels
│   ├── db.py                # SQLite async session store (aiosqlite)
│   ├── models.py            # Pydantic models for session records
│   ├── poller.py            # Background async task: poll status + run guardrails
│   ├── guardrails.py        # Budget ceiling logic + escalation orchestration
│   └── templates/
│       └── dashboard.html   # Jinja2 dashboard with summary cards + session table
└── scripts/
    └── create_issues.py     # One-shot: fork Superset + create 5 labeled issues
```

---

## Database Schema

```sql
CREATE TABLE sessions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id        TEXT UNIQUE NOT NULL,
    devin_url         TEXT,
    issue_number      INTEGER,
    issue_title       TEXT,
    status            TEXT,           -- running/success/failed/escalated/timed-out
    pr_url            TEXT,
    acus_used         REAL,           -- from /consumption/daily/sessions/{id}
    cost_usd          REAL,           -- acus_used × ACU_PRICE_USD
    escalation_reason TEXT,
    created_at        TIMESTAMP NOT NULL,
    completed_at      TIMESTAMP,
    duration_seconds  INTEGER
);
```

---

## Environment Variables (`.env.example`)

```
# Devin API
DEVIN_API_KEY=cog_...
DEVIN_ORG_ID=...

# GitHub
GITHUB_TOKEN=ghp_...
GITHUB_WEBHOOK_SECRET=...
GITHUB_REPO=yourusername/superset

# Cost tracking
ACU_PRICE_USD=0.07            # cost per ACU in dollars (check your plan)

# Guardrails
MAX_SESSION_ACUS=5.0          # per-session ACU kill threshold
MAX_SESSION_MINUTES=60        # per-session wall-clock kill threshold (minutes)
MAX_TOTAL_ACUS=50.0           # org-wide daily ACU budget ceiling
ACUS_KILL_CONFIRMATIONS=2     # consecutive breach reads before kill fires
```

---

## Issues to Create on Superset Fork

Scoped to be concretely resolvable by Devin in a single session:

1. **Replace deprecated `distutils.version` with `packaging.version`** — Python 3.12 removes `distutils`; update all import sites
2. **Replace `pkg_resources` with `importlib.metadata`** — modernize package metadata access, remove `setuptools` runtime dep
3. **Fix bare `except:` clauses** — replace with `except Exception:` across identified files for explicit error handling
4. **Remove hardcoded `localhost` references in config templates** — security hygiene; replace with env-var-driven defaults
5. **Add `__all__` exports to key `__init__.py` modules** — fixes implicit re-export mypy errors in public API surface

All issues are labeled `devin-fix` to trigger the automation.

---

## Superset Issues for Devin to Fix

Each Devin session prompt will include:
- The GitHub issue URL
- The issue title and description
- Instructions to open a PR against the fork's default branch
- Instructions to link the PR back in a comment on the issue

---

## Stack

| Component | Technology |
|---|---|
| Web server | FastAPI + uvicorn |
| Async HTTP | httpx |
| Database | SQLite via aiosqlite |
| Templating | Jinja2 |
| Containerization | Docker + docker-compose |
| Python version | 3.12 |

---

## Verification Checklist

- [ ] `docker compose up` starts server on port 8000
- [ ] `GET /health` returns 200
- [ ] `scripts/create_issues.py` creates 5 issues on the fork, all labeled `devin-fix`
- [ ] GitHub webhook configured to send `issues` events to `<public-url>/webhook`
- [ ] Labeling an issue `devin-fix` triggers a Devin session (visible in DB + dashboard)
- [ ] Dashboard at `localhost:8000/dashboard` shows live session status
- [ ] After Devin completes: PR URL appears in dashboard, GitHub comment posted on issue
- [ ] ACU and cost columns populate after session completion
- [ ] Guardrail test: manually set `MAX_SESSION_ACUS=0.001` — session should be killed and issue re-labeled `needs-human-review`
- [ ] Org budget ceiling test: set `MAX_TOTAL_ACUS=0.001` — new webhook events should be rejected

---

## Open Questions (to decide before/during implementation)

1. **ACU pricing**: `ACU_PRICE_USD=0.07` is the assumed Teams rate. Confirm actual rate and update `.env`.
2. **Kill confirmation count**: Default is 2 consecutive breaches. Increase if consumption API lag is >1 min in practice.
3. **Org budget reset**: Currently uses daily consumption (resets midnight PST). Rolling 24h window is an alternative.
4. **Human escalation channel**: Currently GitHub comment + label only. Could extend to Slack/email in a future iteration.
