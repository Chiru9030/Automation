"""Dual SQLite WAL / PostgreSQL job queue and pipeline telemetry store."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from story_pipeline.structured_log import log_recoverable_error


@dataclass(frozen=True)
class UserRow:
    id: str
    email: str
    full_name: str
    password_hash: str
    created_at: str


@dataclass(frozen=True)
class PipelineJobRow:
    id: str
    user_id: str
    topic: str
    mode: str
    status: str
    hook: str
    word_count: int
    audit_passed: bool
    result: dict[str, object]
    created_at: str
    updated_at: str


class StorageBackend(Protocol):
    def migrate(self) -> None: ...
    def ping(self) -> None: ...
    def close(self) -> None: ...
    def create_user(self, email: str, full_name: str, password_hash: str) -> UserRow: ...
    def get_user_by_email(self, email: str) -> UserRow | None: ...
    def get_user_by_id(self, user_id: str) -> UserRow | None: ...
    def create_job(
        self,
        user_id: str,
        topic: str,
        mode: str,
        status: str,
        hook: str,
        word_count: int,
        audit_passed: bool,
        result: dict[str, object],
    ) -> PipelineJobRow: ...
    def list_jobs(self, user_id: str, limit: int = 40) -> list[PipelineJobRow]: ...
    def get_job(self, job_id: str, user_id: str) -> PipelineJobRow | None: ...
    def delete_job(self, job_id: str, user_id: str) -> bool: ...


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SqliteJobStorage:
    def __init__(self, db_path: str) -> None:
        self._lock = threading.RLock()
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def migrate(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    full_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pipeline_jobs (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    topic TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    hook TEXT NOT NULL,
                    word_count INTEGER NOT NULL,
                    audit_passed INTEGER NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_user_created ON pipeline_jobs(user_id, created_at DESC);
                """
            )
            self._conn.commit()

    def ping(self) -> None:
        with self._lock:
            self._conn.execute("SELECT 1").fetchone()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create_user(self, email: str, full_name: str, password_hash: str) -> UserRow:
        row = UserRow(
            id=f"usr_{uuid.uuid4().hex[:16]}",
            email=email.strip().lower(),
            full_name=full_name.strip(),
            password_hash=password_hash,
            created_at=_now_iso(),
        )
        with self._lock:
            self._conn.execute(
                "INSERT INTO users (id, email, full_name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (row.id, row.email, row.full_name, row.password_hash, row.created_at),
            )
            self._conn.commit()
        return row

    def get_user_by_email(self, email: str) -> UserRow | None:
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, email, full_name, password_hash, created_at FROM users WHERE email = ?",
                (email.strip().lower(),),
            ).fetchone()
        return UserRow(cur["id"], cur["email"], cur["full_name"], cur["password_hash"], cur["created_at"]) if cur else None

    def get_user_by_id(self, user_id: str) -> UserRow | None:
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, email, full_name, password_hash, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        return UserRow(cur["id"], cur["email"], cur["full_name"], cur["password_hash"], cur["created_at"]) if cur else None

    def create_job(
        self,
        user_id: str,
        topic: str,
        mode: str,
        status: str,
        hook: str,
        word_count: int,
        audit_passed: bool,
        result: dict[str, object],
    ) -> PipelineJobRow:
        now = _now_iso()
        row = PipelineJobRow(
            id=f"job_{uuid.uuid4().hex[:16]}",
            user_id=user_id,
            topic=topic,
            mode=mode,
            status=status,
            hook=hook,
            word_count=word_count,
            audit_passed=audit_passed,
            result=result,
            created_at=now,
            updated_at=now,
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO pipeline_jobs
                    (id, user_id, topic, mode, status, hook, word_count, audit_passed, result_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row.id,
                    row.user_id,
                    row.topic,
                    row.mode,
                    row.status,
                    row.hook,
                    row.word_count,
                    1 if row.audit_passed else 0,
                    json.dumps(row.result),
                    row.created_at,
                    row.updated_at,
                ),
            )
            self._conn.commit()
        return row

    def list_jobs(self, user_id: str, limit: int = 40) -> list[PipelineJobRow]:
        safe_limit = max(1, min(limit, 100))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, user_id, topic, mode, status, hook, word_count, audit_passed, result_json, created_at, updated_at
                FROM pipeline_jobs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?
                """,
                (user_id, safe_limit),
            ).fetchall()
        return [
            PipelineJobRow(
                id=r["id"],
                user_id=r["user_id"],
                topic=r["topic"],
                mode=r["mode"],
                status=r["status"],
                hook=r["hook"],
                word_count=int(r["word_count"]),
                audit_passed=bool(r["audit_passed"]),
                result=json.loads(r["result_json"]),
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    def get_job(self, job_id: str, user_id: str) -> PipelineJobRow | None:
        with self._lock:
            r = self._conn.execute(
                """
                SELECT id, user_id, topic, mode, status, hook, word_count, audit_passed, result_json, created_at, updated_at
                FROM pipeline_jobs WHERE id = ? AND user_id = ?
                """,
                (job_id, user_id),
            ).fetchone()
        if not r:
            return None
        return PipelineJobRow(
            id=r["id"],
            user_id=r["user_id"],
            topic=r["topic"],
            mode=r["mode"],
            status=r["status"],
            hook=r["hook"],
            word_count=int(r["word_count"]),
            audit_passed=bool(r["audit_passed"]),
            result=json.loads(r["result_json"]),
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )

    def delete_job(self, job_id: str, user_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM pipeline_jobs WHERE id = ? AND user_id = ?", (job_id, user_id))
            self._conn.commit()
            return bool(cur.rowcount and cur.rowcount > 0)


class PostgresJobStorage:
    """PostgreSQL backend with isolated rollback-safe transactions per call."""

    def __init__(self, database_url: str, ssl: bool = False, *, connect_fn=None) -> None:
        self._dsn = database_url
        self._ssl = ssl
        self._connect_fn = connect_fn

    def _connect(self):
        if self._connect_fn is not None:
            return self._connect_fn(self._dsn)
        import psycopg  # type: ignore[import-not-found]
        from psycopg.rows import dict_row  # type: ignore[import-not-found]

        kwargs = {"sslmode": "require"} if self._ssl else {}
        return psycopg.connect(self._dsn, row_factory=dict_row, autocommit=False, **kwargs)

    def _run_tx(self, fn):
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                result = fn(cur)
            conn.commit()
            return result
        except Exception:
            try:
                conn.rollback()
            except Exception as rb_exc:
                log_recoverable_error("postgres.rollback", rb_exc)
            raise
        finally:
            try:
                conn.close()
            except Exception as cl_exc:
                log_recoverable_error("postgres.close", cl_exc)

    def migrate(self) -> None:
        def op(cur):
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    full_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pipeline_jobs (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    topic TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    hook TEXT NOT NULL,
                    word_count INTEGER NOT NULL,
                    audit_passed BOOLEAN NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_user_created ON pipeline_jobs(user_id, created_at DESC);
                """
            )
        self._run_tx(op)

    def ping(self) -> None:
        def op(cur):
            cur.execute("SELECT 1")
            cur.fetchone()
        self._run_tx(op)

    def close(self) -> None:
        return None

    def create_user(self, email: str, full_name: str, password_hash: str) -> UserRow:
        row = UserRow(
            id=f"usr_{uuid.uuid4().hex[:16]}",
            email=email.strip().lower(),
            full_name=full_name.strip(),
            password_hash=password_hash,
            created_at=_now_iso(),
        )
        def op(cur):
            cur.execute(
                "INSERT INTO users (id, email, full_name, password_hash, created_at) VALUES (%s, %s, %s, %s, %s)",
                (row.id, row.email, row.full_name, row.password_hash, row.created_at),
            )
        self._run_tx(op)
        return row

    def get_user_by_email(self, email: str) -> UserRow | None:
        def op(cur):
            cur.execute("SELECT id, email, full_name, password_hash, created_at FROM users WHERE email = %s", (email.strip().lower(),))
            return cur.fetchone()
        r = self._run_tx(op)
        return UserRow(r["id"], r["email"], r["full_name"], r["password_hash"], r["created_at"]) if r else None

    def get_user_by_id(self, user_id: str) -> UserRow | None:
        def op(cur):
            cur.execute("SELECT id, email, full_name, password_hash, created_at FROM users WHERE id = %s", (user_id,))
            return cur.fetchone()
        r = self._run_tx(op)
        return UserRow(r["id"], r["email"], r["full_name"], r["password_hash"], r["created_at"]) if r else None

    def create_job(
        self,
        user_id: str,
        topic: str,
        mode: str,
        status: str,
        hook: str,
        word_count: int,
        audit_passed: bool,
        result: dict[str, object],
    ) -> PipelineJobRow:
        now = _now_iso()
        row = PipelineJobRow(
            id=f"job_{uuid.uuid4().hex[:16]}",
            user_id=user_id,
            topic=topic,
            mode=mode,
            status=status,
            hook=hook,
            word_count=word_count,
            audit_passed=audit_passed,
            result=result,
            created_at=now,
            updated_at=now,
        )
        def op(cur):
            cur.execute(
                """
                INSERT INTO pipeline_jobs
                    (id, user_id, topic, mode, status, hook, word_count, audit_passed, result_json, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (row.id, row.user_id, row.topic, row.mode, row.status, row.hook, row.word_count, row.audit_passed, json.dumps(row.result), row.created_at, row.updated_at),
            )
        self._run_tx(op)
        return row

    def list_jobs(self, user_id: str, limit: int = 40) -> list[PipelineJobRow]:
        safe_limit = max(1, min(limit, 100))
        def op(cur):
            cur.execute(
                """
                SELECT id, user_id, topic, mode, status, hook, word_count, audit_passed, result_json, created_at, updated_at
                FROM pipeline_jobs WHERE user_id = %s ORDER BY created_at DESC LIMIT %s
                """,
                (user_id, safe_limit),
            )
            return cur.fetchall()
        rows = self._run_tx(op)
        return [
            PipelineJobRow(
                id=r["id"],
                user_id=r["user_id"],
                topic=r["topic"],
                mode=r["mode"],
                status=r["status"],
                hook=r["hook"],
                word_count=int(r["word_count"]),
                audit_passed=bool(r["audit_passed"]),
                result=json.loads(r["result_json"]),
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    def get_job(self, job_id: str, user_id: str) -> PipelineJobRow | None:
        def op(cur):
            cur.execute(
                """
                SELECT id, user_id, topic, mode, status, hook, word_count, audit_passed, result_json, created_at, updated_at
                FROM pipeline_jobs WHERE id = %s AND user_id = %s
                """,
                (job_id, user_id),
            )
            return cur.fetchone()
        r = self._run_tx(op)
        if not r:
            return None
        return PipelineJobRow(
            id=r["id"],
            user_id=r["user_id"],
            topic=r["topic"],
            mode=r["mode"],
            status=r["status"],
            hook=r["hook"],
            word_count=int(r["word_count"]),
            audit_passed=bool(r["audit_passed"]),
            result=json.loads(r["result_json"]),
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )

    def delete_job(self, job_id: str, user_id: str) -> bool:
        def op(cur):
            cur.execute("DELETE FROM pipeline_jobs WHERE id = %s AND user_id = %s", (job_id, user_id))
            return bool(cur.rowcount and cur.rowcount > 0)
        return bool(self._run_tx(op))


def create_job_storage(sqlite_path: str, database_url: str | None = None, postgres_ssl: bool = False) -> StorageBackend:
    if database_url:
        return PostgresJobStorage(database_url, ssl=postgres_ssl)
    return SqliteJobStorage(sqlite_path)
