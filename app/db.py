from __future__ import annotations

import os
from datetime import datetime
from typing import Optional

import aiosqlite

from app import cost
from app.models import SessionRecord, SessionSummary

DB_PATH = os.environ.get("DB_PATH", "sessions.db")

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS sessions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id        TEXT UNIQUE NOT NULL,
    devin_url         TEXT,
    issue_number      INTEGER,
    issue_title       TEXT,
    status            TEXT NOT NULL DEFAULT 'running',
    pr_url            TEXT,
    acus_used         REAL,
    cost_usd          REAL,
    escalation_reason TEXT,
    created_at        TEXT NOT NULL,
    completed_at      TEXT,
    duration_seconds  INTEGER,
    acu_breach_count  INTEGER NOT NULL DEFAULT 0,
    time_breach_count INTEGER NOT NULL DEFAULT 0,
    acus_estimated    INTEGER NOT NULL DEFAULT 0,
    user_messages     INTEGER,
    session_size      TEXT,
    health            TEXT
);
"""


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(CREATE_TABLE)
        # Lightweight migrations for pre-existing databases
        for ddl in (
            "ALTER TABLE sessions ADD COLUMN acus_estimated INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE sessions ADD COLUMN user_messages INTEGER",
            "ALTER TABLE sessions ADD COLUMN session_size TEXT",
            "ALTER TABLE sessions ADD COLUMN health TEXT",
        ):
            try:
                await db.execute(ddl)
            except Exception:
                pass  # column already exists
        await db.commit()


def _row_to_record(row: aiosqlite.Row) -> SessionRecord:
    (
        id_, session_id, devin_url, issue_number, issue_title,
        status, pr_url, acus_used, cost_usd, escalation_reason,
        created_at, completed_at, duration_seconds,
        acu_breach_count, time_breach_count, acus_estimated,
        user_messages, session_size, health,
    ) = row
    return SessionRecord(
        id=id_,
        session_id=session_id,
        devin_url=devin_url,
        issue_number=issue_number,
        issue_title=issue_title,
        status=status,
        pr_url=pr_url,
        acus_used=acus_used,
        cost_usd=cost_usd,
        acus_estimated=bool(acus_estimated),
        user_messages=user_messages,
        session_size=session_size,
        health=health,
        escalation_reason=escalation_reason,
        created_at=datetime.fromisoformat(created_at),
        completed_at=datetime.fromisoformat(completed_at) if completed_at else None,
        duration_seconds=duration_seconds,
        acu_breach_count=acu_breach_count or 0,
        time_breach_count=time_breach_count or 0,
    )


async def insert_session(record: SessionRecord) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO sessions
                (session_id, devin_url, issue_number, issue_title, status,
                 pr_url, acus_used, cost_usd, escalation_reason,
                 created_at, completed_at, duration_seconds,
                 acu_breach_count, time_breach_count, acus_estimated,
                 user_messages, session_size, health)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                record.session_id, record.devin_url,
                record.issue_number, record.issue_title,
                record.status, record.pr_url,
                record.acus_used, record.cost_usd,
                record.escalation_reason,
                record.created_at.isoformat(),
                record.completed_at.isoformat() if record.completed_at else None,
                record.duration_seconds,
                record.acu_breach_count, record.time_breach_count,
                int(record.acus_estimated),
                record.user_messages, record.session_size, record.health,
            ),
        )
        await db.commit()


async def update_session(record: SessionRecord) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            UPDATE sessions SET
                devin_url         = ?,
                status            = ?,
                pr_url            = ?,
                acus_used         = ?,
                cost_usd          = ?,
                acus_estimated    = ?,
                user_messages     = ?,
                session_size      = ?,
                health            = ?,
                escalation_reason = ?,
                completed_at      = ?,
                duration_seconds  = ?,
                acu_breach_count  = ?,
                time_breach_count = ?
            WHERE session_id = ?
            """,
            (
                record.devin_url, record.status,
                record.pr_url, record.acus_used,
                record.cost_usd, int(record.acus_estimated),
                record.user_messages, record.session_size, record.health,
                record.escalation_reason,
                record.completed_at.isoformat() if record.completed_at else None,
                record.duration_seconds,
                record.acu_breach_count, record.time_breach_count,
                record.session_id,
            ),
        )
        await db.commit()


async def get_session(session_id: str) -> Optional[SessionRecord]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
        ) as cur:
            row = await cur.fetchone()
    return _row_to_record(row) if row else None


async def list_sessions() -> list[SessionRecord]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT * FROM sessions ORDER BY created_at DESC"
        ) as cur:
            rows = await cur.fetchall()
    return [_row_to_record(r) for r in rows]


async def list_running_sessions() -> list[SessionRecord]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT * FROM sessions WHERE status = 'running'"
        ) as cur:
            rows = await cur.fetchall()
    return [_row_to_record(r) for r in rows]


async def get_active_or_successful_for_issue(issue_number: int) -> Optional[SessionRecord]:
    """
    Return an existing session for this issue that is either still running or
    already succeeded — used to prevent duplicate sessions on re-labeling.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT * FROM sessions
            WHERE issue_number = ? AND status IN ('running', 'success')
            ORDER BY created_at DESC LIMIT 1
            """,
            (issue_number,),
        ) as cur:
            row = await cur.fetchone()
    return _row_to_record(row) if row else None


async def get_summary() -> SessionSummary:
    sessions = await list_sessions()
    completed = [s for s in sessions if s.status in ("success", "failed", "escalated", "timed-out")]
    successful = [s for s in sessions if s.status == "success"]

    total_acus = sum(s.acus_used for s in sessions if s.acus_used is not None)
    total_cost = sum(s.cost_usd for s in sessions if s.cost_usd is not None)
    avg_acus = (total_acus / len(completed)) if completed else 0.0
    avg_cost = (total_cost / len(completed)) if completed else 0.0

    durations = [s.duration_seconds for s in successful if s.duration_seconds is not None]
    avg_duration = (sum(durations) / len(durations)) if durations else None

    # Business value: hours saved & loaded-cost avoided, based on successfully
    # remediated issues (a PR was opened).
    hours_saved = sum(cost.human_hours_for_size(s.session_size) for s in successful)
    labor_cost_avoided = cost.labor_cost(hours_saved)
    net_savings = labor_cost_avoided - total_cost
    roi_multiple = (labor_cost_avoided / total_cost) if total_cost > 0 else None

    return SessionSummary(
        total=len(sessions),
        running=sum(1 for s in sessions if s.status == "running"),
        success=len(successful),
        failed=sum(1 for s in sessions if s.status == "failed"),
        escalated=sum(1 for s in sessions if s.status in ("escalated", "timed-out")),
        total_acus=round(total_acus, 4),
        avg_acus=round(avg_acus, 4),
        total_cost_usd=round(total_cost, 4),
        avg_cost_usd=round(avg_cost, 4),
        avg_duration_seconds=avg_duration,
        hours_saved=round(hours_saved, 1),
        labor_cost_avoided=round(labor_cost_avoided, 2),
        net_savings_usd=round(net_savings, 2),
        roi_multiple=round(roi_multiple, 1) if roi_multiple is not None else None,
    )
