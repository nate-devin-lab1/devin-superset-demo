# Devin Superset Automation

An event-driven automation server that uses the [Devin API](https://docs.devin.ai/api-reference/overview) to automatically remediate GitHub issues on a forked Apache Superset repository.

When a GitHub issue is labeled **`devin-fix`**, the system:
1. Creates a Devin session to fix the issue and open a PR
2. Monitors the session with cost and time guardrails
3. Auto-escalates to a human if limits are exceeded
4. Displays real-time progress on a web dashboard

---

## Architecture

```
GitHub (nate-devin-lab1/superset)
    │  issue labeled: devin-fix
    ▼
POST /webhook  (FastAPI)
    │  HMAC-SHA256 verified
    │  budget ceiling check
    ▼
Devin API  ─►  creates session
    │
    ▼
Background Poller (every 30s)
    ├── polls session status
    ├── fetches per-session ACU consumption
    ├── applies guardrails (kill + escalate if needed)
    └── updates SQLite DB

GET /dashboard  ─►  live web dashboard
GET /api/sessions  ─►  JSON metrics
```

---

## Quickstart (3 steps)

**Prerequisites:** Docker, a Devin API key + Org ID, and a GitHub token (`repo` scope).

```bash
# 1. Configure — copy the template and fill in your keys
cp .env.example .env        # then edit DEVIN_API_KEY, DEVIN_ORG_ID, GITHUB_TOKEN, GITHUB_REPO

# 2. Run
docker compose up --build

# 3. Open the dashboard
open http://localhost:8000/dashboard
```

That's it — the server is live on **http://localhost:8000** with a background poller running.

### Test it (no tunnel needed)

Just **label an issue `devin-fix`** on your repo:

```bash
gh issue edit 1 --add-label devin-fix --repo <your-repo>
```

The server polls GitHub every 30s for open `devin-fix` issues and dispatches a Devin session
for any it isn't already handling — so it works out of the box with **no webhook or tunnel**.
Watch it appear on the dashboard within ~30 seconds.

> First create the demo issues if you haven't: `GITHUB_TOKEN=$(gh auth token) python3 scripts/create_issues.py`

**Prefer an instant, scripted trigger?** This POSTs a correctly-signed webhook to the local
server (no tunnel, no waiting for the poll interval):

```bash
python3 scripts/trigger_local.py 1
```

### How the trigger works

The system supports **two trigger paths**, and you can run either or both:

| Path | Latency | Setup | Default |
|---|---|---|---|
| **Label polling** (pull) | ≤ 30s | None — works immediately | ✅ on |
| **Webhook** (push) | Instant | Public URL + GitHub webhook | optional |

Both feed the same dispatcher with shared idempotency, so they never double-fire.
Disable polling with `ENABLE_LABEL_POLLING=false`.

<details>
<summary><strong>Production setup — instant GitHub webhook</strong> (optional)</summary>

For instant (push) triggering, expose the server and register a webhook:

1. Expose the server: `cloudflared tunnel --url http://localhost:8000` (or `ngrok http 8000`)
2. On the repo → **Settings → Webhooks → Add webhook**:
   - **Payload URL:** `https://<your-tunnel>/webhook`
   - **Content type:** `application/json`
   - **Secret:** same value as `GITHUB_WEBHOOK_SECRET` in `.env`
   - **Events:** Issues only

> Note: free `trycloudflare.com`/ngrok URLs are ephemeral and change on restart. Label
> polling is the zero-maintenance path; the webhook is the low-latency upgrade.

</details>

### Configuration reference

| Variable | Description |
|---|---|
| `DEVIN_API_KEY` | Service user key (`cog_...`) |
| `DEVIN_ORG_ID` | Organisation ID (`org-...`) |
| `GITHUB_TOKEN` | GitHub PAT with `repo` scope |
| `GITHUB_REPO` | Target repo (e.g. `nate-devin-lab1/superset`) |
| `GITHUB_WEBHOOK_SECRET` | Secret for webhook HMAC verification (leave blank to skip verification locally) |
| `ENABLE_LABEL_POLLING` | Poll GitHub for `devin-fix` issues (default `true`) — the tunnel-free trigger |
| `POLL_INTERVAL_SECONDS` | Poll cadence for session status + label scan (default `30`) |
| `ACU_PRICE_USD` | Cost per ACU in dollars (default `2.0`, ~$2/ACU) |
| `ENGINEER_LOADED_RATE` | Fully-loaded engineering hourly rate for ROI model (default `120`) |
| `HOURS_XS`…`HOURS_XL` | Human-equivalent hours per session size (defaults 1/3/6/12/24) |
| `MAX_SESSION_ACUS` | Per-session ACU kill ceiling (default `5.0`) |
| `MAX_SESSION_MINUTES` | Per-session wall-clock timeout in minutes (default `60`) |
| `MAX_TOTAL_ACUS` | Org-wide daily ACU budget ceiling (default `50.0`) |
| `ACUS_KILL_CONFIRMATIONS` | Consecutive threshold breaches before kill fires (default `2`) |

---

## Guardrails & Escalation

The system enforces three configurable safety limits:

| Limit | Default | Behaviour on breach |
|---|---|---|
| Per-session ACU ceiling | `5.0 ACUs` | Session killed, issue labeled `needs-human-review` |
| Per-session time limit | `60 minutes` | Session killed, issue labeled `needs-human-review` |
| Org daily ACU budget | `50.0 ACUs` | All running sessions killed, new webhook events rejected |

When a session is escalated:
- A detailed comment is posted on the GitHub issue with ACUs consumed, duration, and reason
- The `devin-fix` label is replaced with `needs-human-review`
- The dashboard shows the session as **escalated** with the reason

To avoid false kills from consumption API reporting lag, the kill only fires after
`ACUS_KILL_CONFIRMATIONS` (default: 2) consecutive readings above the threshold.

---

## Dashboard

The dashboard at `/dashboard` shows:

**Summary cards:**
- Issues fixed, running, failed, escalated
- Average time to resolution
- Total ACUs used, average ACUs/issue
- Total cost, average cost/issue

**Per-session table:**
- Issue number and title (linked to GitHub)
- Status badge (running / success / failed / escalated / timed-out)
- **Session size** badge (XS / S / M / L / XL) and **Health** (mirrors Devin's native model)
- **User message count** (real signal from the Devin API)
- Duration (live elapsed for running sessions)
- ACUs used (fetched from Devin consumption API)
- Estimated cost (`ACUs × ACU_PRICE_USD`)
- Devin session link
- Pull request link
- Escalation reason (if applicable)

**Org budget progress bar:**
- Visual indicator of daily ACU consumption vs ceiling
- Colour-coded: green → yellow (70%) → red (90%)

### Session size & health

The dashboard reproduces Devin's native **session size guide**. Size is the larger
bucket implied by either the on-demand cost or the user-message count:

| Size | Cost | Messages | Health |
|---|---|---|---|
| XS | ≤ $4 | ≤ 2 | Healthy |
| S | > $4 | > 2 | Healthy |
| M | > $10 | > 5 | Healthy |
| L | > $20 | > 10 | Unhealthy |
| XL | > $40 | > 20 | Very unhealthy |

The **user message count** is real data from the Devin API (`/sessions/{id}/messages`),
so even on plans where the consumption API reports `$0.00`, the size/health signal is
grounded in actual session behaviour. Larger sessions correlate with lower-quality
outcomes — a fast at-a-glance health indicator for an engineering leader.

### A note on cost figures

On plans where the Devin consumption API does not meter ACUs (it returns `0.0`), the
dashboard falls back to a **runtime-based estimate** (`ACU_PER_MINUTE_ESTIMATE`), clearly
marked with a `*`. With a production org key, the same code path automatically uses
Devin's real `acus_consumed` values — no changes required.

---

## Project Structure

```
devin-superset-automation/
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── requirements.txt
├── README.md
├── app/
│   ├── main.py              # FastAPI app, webhook handler, dashboard routes
│   ├── devin_client.py      # Devin API wrapper
│   ├── github_client.py     # GitHub: HMAC verify, list-by-label, comments, labels
│   ├── dispatch.py          # Shared session dispatcher (webhook + poller use this)
│   ├── db.py                # SQLite async session store
│   ├── models.py            # Pydantic models
│   ├── poller.py            # Background loop: session status + label polling
│   ├── guardrails.py        # Budget ceiling + escalation logic
│   └── templates/
│       └── dashboard.html   # Live web dashboard
└── scripts/
    ├── create_issues.py     # One-shot: create 5 issues on the fork
    └── trigger_local.py     # Trigger a session locally (no tunnel needed)
```

---

## API Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Health check |
| `POST` | `/webhook` | GitHub issues webhook receiver |
| `GET` | `/dashboard` | Live HTML dashboard |
| `GET` | `/api/sessions` | JSON session data + summary metrics |

---

## Forked Repository

**https://github.com/nate-devin-lab1/superset**

Issues targeted for automated remediation:

| # | Title | Label |
|---|---|---|
| [#1](https://github.com/nate-devin-lab1/superset/issues/1) | Replace deprecated `distutils.version` with `packaging.version` | `devin-fix` |
| [#2](https://github.com/nate-devin-lab1/superset/issues/2) | Replace `pkg_resources` with `importlib.metadata` | `devin-fix` |
| [#3](https://github.com/nate-devin-lab1/superset/issues/3) | Replace bare `except:` clauses with `except Exception:` | `devin-fix` |
| [#4](https://github.com/nate-devin-lab1/superset/issues/4) | Remove hardcoded `localhost` references from config templates | `devin-fix` |
| [#5](https://github.com/nate-devin-lab1/superset/issues/5) | Add `__all__` exports to key `__init__.py` modules | `devin-fix` |
