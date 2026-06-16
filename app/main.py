from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from dotenv import load_dotenv

load_dotenv()

import httpx
from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

import json as _json

from app import cost, db, devin_client, dispatch, github_client, poller
from app.models import SessionRecord

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger(__name__)

GITHUB_REPO = os.environ.get("GITHUB_REPO", "nate-devin-lab1/superset")
ACU_PRICE_USD = float(os.environ.get("ACU_PRICE_USD", "0.07"))
MAX_SESSION_ACUS = float(os.environ.get("MAX_SESSION_ACUS", "5.0"))
MAX_SESSION_MINUTES = float(os.environ.get("MAX_SESSION_MINUTES", "60"))
MAX_TOTAL_ACUS = float(os.environ.get("MAX_TOTAL_ACUS", "50.0"))

TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "templates")
templates = Jinja2Templates(directory=TEMPLATES_DIR)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_db()
    log.info("Database initialised")
    # Start background poller
    task = asyncio.create_task(poller.poll_loop())
    log.info("Background poller started")
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="Devin Superset Automation", lifespan=lifespan)


# ── Root redirect ─────────────────────────────────────────────────────────────

@app.get("/")
async def root():
    return RedirectResponse(url="/dashboard")


# ── Health check ──────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok"}


# ── GitHub Webhook ─────────────────────────────────────────────────────────────

@app.post("/webhook")
async def github_webhook(request: Request):
    payload_bytes = await request.body()
    signature = request.headers.get("X-Hub-Signature-256")
    event_type = request.headers.get("X-GitHub-Event", "")

    # Verify HMAC signature
    if not github_client.verify_signature(payload_bytes, signature):
        log.warning("Webhook signature verification failed")
        raise HTTPException(status_code=401, detail="Invalid signature")

    # Only process 'issues' events
    if event_type != "issues":
        return Response(status_code=204)

    try:
        payload = json.loads(payload_bytes)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    action = payload.get("action")
    if action != "labeled":
        return Response(status_code=204)

    label_name = payload.get("label", {}).get("name", "")
    if label_name != "devin-fix":
        return Response(status_code=204)

    issue = payload.get("issue", {})
    issue_number = issue.get("number")
    issue_title = issue.get("title", "")
    issue_body = issue.get("body", "") or ""
    issue_url = issue.get("html_url", "")

    log.info("Webhook: devin-fix applied to issue #%d — %s", issue_number, issue_title)

    result = await dispatch.dispatch_issue(
        issue_number=issue_number,
        issue_title=issue_title,
        issue_body=issue_body,
        issue_url=issue_url,
        budget_exceeded=poller.org_budget_exceeded,
        source="webhook",
    )
    status_code = {"budget_exceeded": 429, "error": 502}.get(result["status"], 200)
    return JSONResponse(result, status_code=status_code)


# ── Dashboard ──────────────────────────────────────────────────────────────────

@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request):
    return templates.TemplateResponse("dashboard.html", {
        "request": request,
        "acu_price": ACU_PRICE_USD,
        "max_session_acus": MAX_SESSION_ACUS,
        "max_session_minutes": MAX_SESSION_MINUTES,
        "max_total_acus": MAX_TOTAL_ACUS,
        "engineer_rate": cost.ENGINEER_LOADED_RATE,
        "hours_by_size_json": _json.dumps(cost.HOURS_BY_SIZE),
    })


# ── API: sessions JSON (used by dashboard JS) ──────────────────────────────────

@app.get("/api/sessions")
async def api_sessions():
    sessions = await db.list_sessions()
    summary = await db.get_summary()

    # Fetch org-level daily ACUs for the budget bar
    org_acus = await devin_client.get_org_daily_acus()

    return {
        "repo": GITHUB_REPO,
        "sessions": [s.model_dump(mode="json") for s in sessions],
        "summary": summary.model_dump(),
        "org_acus_today": org_acus,
        "guardrails": {
            "max_session_acus": MAX_SESSION_ACUS,
            "max_session_minutes": MAX_SESSION_MINUTES,
            "max_total_acus": MAX_TOTAL_ACUS,
            "org_budget_exceeded": poller.org_budget_exceeded,
        },
    }


# ── Entrypoint ─────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
