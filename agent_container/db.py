"""
Database layer — asyncpg connection pool + CRUD for sessions and messages.
Schema is created automatically on startup (idempotent CREATE IF NOT EXISTS).
"""

import asyncpg
import json
import os
import uuid
from typing import Any

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            dsn=os.environ["DATABASE_URL"],
            min_size=2,
            max_size=10,
        )
    return _pool


async def init_db() -> None:
    """Create tables if they don't exist. Safe to call on every startup."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id          UUID        PRIMARY KEY,
                title       TEXT        NOT NULL,
                created_at  TIMESTAMPTZ DEFAULT NOW(),
                updated_at  TIMESTAMPTZ DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS messages (
                id          BIGSERIAL   PRIMARY KEY,
                session_id  UUID        NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                role        TEXT        NOT NULL,   -- 'user' | 'agent'
                content     TEXT        NOT NULL,
                tool_calls  TEXT,                   -- JSON string or NULL
                created_at  TIMESTAMPTZ DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS messages_session_idx ON messages(session_id, created_at);

            CREATE TABLE IF NOT EXISTS pipeline_events (
                id          BIGSERIAL   PRIMARY KEY,
                session_id  UUID        NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                stage       TEXT        NOT NULL,
                payload     JSONB,
                created_at  TIMESTAMPTZ DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS pipeline_events_session_idx ON pipeline_events(session_id, created_at);
        """)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

async def upsert_session(session_id: str, title: str) -> None:
    """Create a session row; do nothing if it already exists."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO sessions (id, title)
            VALUES ($1, $2)
            ON CONFLICT (id) DO NOTHING
            """,
            uuid.UUID(session_id),
            title,
        )


async def touch_session(session_id: str) -> None:
    """Bump updated_at so sessions sort by most-recent-activity."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE sessions SET updated_at = NOW() WHERE id = $1",
            uuid.UUID(session_id),
        )


async def list_sessions() -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, title, created_at, updated_at
            FROM sessions
            ORDER BY updated_at DESC
            LIMIT 100
            """
        )
    return [
        {
            "id": str(r["id"]),
            "title": r["title"],
            "created_at": r["created_at"].isoformat(),
            "updated_at": r["updated_at"].isoformat(),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------

async def save_message(
    session_id: str,
    role: str,
    content: str,
    tool_calls: list[dict[str, Any]] | None = None,
) -> None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO messages (session_id, role, content, tool_calls)
            VALUES ($1, $2, $3, $4)
            """,
            uuid.UUID(session_id),
            role,
            content,
            json.dumps(tool_calls) if tool_calls else None,
        )
    await touch_session(session_id)


async def get_messages(session_id: str) -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT role, content, tool_calls, created_at
            FROM messages
            WHERE session_id = $1
            ORDER BY created_at
            """,
            uuid.UUID(session_id),
        )
    return [
        {
            "role": r["role"],
            "content": r["content"],
            "tool_calls": json.loads(r["tool_calls"]) if r["tool_calls"] else [],
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Pipeline events  (per-stage observability; complements LangSmith traces)
# ---------------------------------------------------------------------------

async def save_pipeline_event(session_id: str, stage: str, payload: dict) -> None:
    """Persist one pipeline stage event (classify/reflect/ticket/feedback/…)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO pipeline_events (session_id, stage, payload) VALUES ($1, $2, $3::jsonb)",
            uuid.UUID(session_id),
            stage,
            json.dumps(payload),
        )


async def get_pipeline_events(session_id: str) -> list[dict]:
    """Return all pipeline events for a session ordered by time."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT stage, payload, created_at FROM pipeline_events "
            "WHERE session_id = $1 ORDER BY created_at",
            uuid.UUID(session_id),
        )
    return [
        {
            "stage": r["stage"],
            "payload": r["payload"],  # asyncpg auto-deserialises JSONB
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]
