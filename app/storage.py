"""Dual SQLite WAL / PostgreSQL job queue and pipeline telemetry store."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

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


@dataclass(frozen=True)
class StageCheckpointRow:
    job_id: str
    stage_name: str
    stage_order: int
    status: str
    attempt: int
    input_sha256: str
    output_sha256: str | None
    input_payload: dict[str, Any]
    output_payload: dict[str, Any] | None
    latency_ms: float
    counts: dict[str, Any]
    estimated_cost_usd: float
    error_message: str | None
    started_at: str
    updated_at: str


@dataclass(frozen=True)
class RunManifestRow:
    job_id: str
    status: str
    attempt_count: int
    total_latency_ms: float
    total_cost_usd: float
    manifest: dict[str, Any]
    updated_at: str


def _row_to_checkpoint(row: Any) -> StageCheckpointRow:
    raw_out = row["output_json"]
    return StageCheckpointRow(
        job_id=str(row["job_id"]),
        stage_name=str(row["stage_name"]),
        stage_order=int(row["stage_order"]),
        status=str(row["status"]),
        attempt=int(row["attempt"]),
        input_sha256=str(row["input_sha256"]),
        output_sha256=str(row["output_sha256"]) if row["output_sha256"] is not None else None,
        input_payload=json.loads(row["input_json"]),
        output_payload=json.loads(raw_out) if raw_out else None,
        latency_ms=float(row["latency_ms"]),
        counts=json.loads(row["counts_json"]) if row["counts_json"] else {},
        estimated_cost_usd=float(row["estimated_cost_usd"]),
        error_message=str(row["error_message"]) if row["error_message"] is not None else None,
        started_at=str(row["started_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_manifest(row: Any) -> RunManifestRow:
    return RunManifestRow(
        job_id=str(row["job_id"]),
        status=str(row["status"]),
        attempt_count=int(row["attempt_count"]),
        total_latency_ms=float(row["total_latency_ms"]),
        total_cost_usd=float(row["total_cost_usd"]),
        manifest=json.loads(row["manifest_json"]),
        updated_at=str(row["updated_at"]),
    )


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
    def update_job_execution(
        self,
        job_id: str,
        user_id: str,
        *,
        status: str,
        hook: str | None = None,
        word_count: int | None = None,
        audit_passed: bool | None = None,
        result: dict[str, object] | None = None,
    ) -> PipelineJobRow | None: ...
    def delete_job(self, job_id: str, user_id: str) -> bool: ...
    def upsert_stage_checkpoint(self, checkpoint: StageCheckpointRow) -> StageCheckpointRow: ...
    def get_stage_checkpoints(self, job_id: str) -> list[StageCheckpointRow]: ...
    def save_run_manifest(self, row: RunManifestRow) -> RunManifestRow: ...
    def get_run_manifest(self, job_id: str) -> RunManifestRow | None: ...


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
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]).lower() if row else ""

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
                CREATE TABLE IF NOT EXISTS dag_stage_checkpoints (
                    job_id TEXT NOT NULL REFERENCES pipeline_jobs(id) ON DELETE CASCADE,
                    stage_name TEXT NOT NULL,
                    stage_order INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    attempt INTEGER NOT NULL DEFAULT 1,
                    input_sha256 TEXT NOT NULL,
                    output_sha256 TEXT,
                    input_json TEXT NOT NULL,
                    output_json TEXT,
                    latency_ms REAL NOT NULL DEFAULT 0.0,
                    counts_json TEXT NOT NULL DEFAULT '{}',
                    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
                    error_message TEXT,
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (job_id, stage_name)
                );
                CREATE INDEX IF NOT EXISTS idx_dag_ckpt_job_order ON dag_stage_checkpoints(job_id, stage_order);
                CREATE TABLE IF NOT EXISTS dag_run_manifests (
                    job_id TEXT PRIMARY KEY REFERENCES pipeline_jobs(id) ON DELETE CASCADE,
                    status TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 1,
                    total_latency_ms REAL NOT NULL DEFAULT 0.0,
                    total_cost_usd REAL NOT NULL DEFAULT 0.0,
                    manifest_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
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

    def update_job_execution(
        self,
        job_id: str,
        user_id: str,
        *,
        status: str,
        hook: str | None = None,
        word_count: int | None = None,
        audit_passed: bool | None = None,
        result: dict[str, object] | None = None,
    ) -> PipelineJobRow | None:
        existing = self.get_job(job_id, user_id)
        if not existing:
            return None
        new_hook = existing.hook if hook is None else hook
        new_wc = existing.word_count if word_count is None else word_count
        new_ap = existing.audit_passed if audit_passed is None else audit_passed
        new_res = existing.result if result is None else result
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE pipeline_jobs
                SET status = ?, hook = ?, word_count = ?, audit_passed = ?, result_json = ?, updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (status, new_hook, new_wc, 1 if new_ap else 0, json.dumps(new_res), now, job_id, user_id),
            )
            self._conn.commit()
        return PipelineJobRow(
            id=existing.id,
            user_id=existing.user_id,
            topic=existing.topic,
            mode=existing.mode,
            status=status,
            hook=new_hook,
            word_count=new_wc,
            audit_passed=new_ap,
            result=new_res,
            created_at=existing.created_at,
            updated_at=now,
        )

    def delete_job(self, job_id: str, user_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM pipeline_jobs WHERE id = ? AND user_id = ?", (job_id, user_id))
            self._conn.commit()
            return bool(cur.rowcount and cur.rowcount > 0)

    def upsert_stage_checkpoint(self, checkpoint: StageCheckpointRow) -> StageCheckpointRow:
        now = checkpoint.updated_at or _now_iso()
        row = StageCheckpointRow(
            job_id=checkpoint.job_id,
            stage_name=checkpoint.stage_name,
            stage_order=checkpoint.stage_order,
            status=checkpoint.status,
            attempt=checkpoint.attempt,
            input_sha256=checkpoint.input_sha256,
            output_sha256=checkpoint.output_sha256,
            input_payload=checkpoint.input_payload,
            output_payload=checkpoint.output_payload,
            latency_ms=float(checkpoint.latency_ms),
            counts=checkpoint.counts,
            estimated_cost_usd=float(checkpoint.estimated_cost_usd),
            error_message=checkpoint.error_message,
            started_at=checkpoint.started_at,
            updated_at=now,
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO dag_stage_checkpoints (
                    job_id, stage_name, stage_order, status, attempt,
                    input_sha256, output_sha256, input_json, output_json,
                    latency_ms, counts_json, estimated_cost_usd, error_message,
                    started_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, stage_name) DO UPDATE SET
                    stage_order = excluded.stage_order,
                    status = excluded.status,
                    attempt = excluded.attempt,
                    input_sha256 = excluded.input_sha256,
                    output_sha256 = excluded.output_sha256,
                    input_json = excluded.input_json,
                    output_json = excluded.output_json,
                    latency_ms = excluded.latency_ms,
                    counts_json = excluded.counts_json,
                    estimated_cost_usd = excluded.estimated_cost_usd,
                    error_message = excluded.error_message,
                    started_at = excluded.started_at,
                    updated_at = excluded.updated_at
                """,
                (
                    row.job_id,
                    row.stage_name,
                    row.stage_order,
                    row.status,
                    row.attempt,
                    row.input_sha256,
                    row.output_sha256,
                    json.dumps(row.input_payload, sort_keys=True),
                    json.dumps(row.output_payload, sort_keys=True) if row.output_payload is not None else None,
                    row.latency_ms,
                    json.dumps(row.counts, sort_keys=True),
                    row.estimated_cost_usd,
                    row.error_message,
                    row.started_at,
                    row.updated_at,
                ),
            )
            self._conn.commit()
        return row

    def get_stage_checkpoints(self, job_id: str) -> list[StageCheckpointRow]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT job_id, stage_name, stage_order, status, attempt,
                       input_sha256, output_sha256, input_json, output_json,
                       latency_ms, counts_json, estimated_cost_usd, error_message,
                       started_at, updated_at
                FROM dag_stage_checkpoints
                WHERE job_id = ?
                ORDER BY stage_order ASC
                """,
                (job_id,),
            ).fetchall()
        return [_row_to_checkpoint(r) for r in rows]

    def save_run_manifest(self, row: RunManifestRow) -> RunManifestRow:
        now = row.updated_at or _now_iso()
        saved = RunManifestRow(
            job_id=row.job_id,
            status=row.status,
            attempt_count=row.attempt_count,
            total_latency_ms=float(row.total_latency_ms),
            total_cost_usd=float(row.total_cost_usd),
            manifest=row.manifest,
            updated_at=now,
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO dag_run_manifests (
                    job_id, status, attempt_count, total_latency_ms, total_cost_usd, manifest_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status = excluded.status,
                    attempt_count = excluded.attempt_count,
                    total_latency_ms = excluded.total_latency_ms,
                    total_cost_usd = excluded.total_cost_usd,
                    manifest_json = excluded.manifest_json,
                    updated_at = excluded.updated_at
                """,
                (
                    saved.job_id,
                    saved.status,
                    saved.attempt_count,
                    saved.total_latency_ms,
                    saved.total_cost_usd,
                    json.dumps(saved.manifest),
                    saved.updated_at,
                ),
            )
            self._conn.commit()
        return saved

    def get_run_manifest(self, job_id: str) -> RunManifestRow | None:
        with self._lock:
            r = self._conn.execute(
                """
                SELECT job_id, status, attempt_count, total_latency_ms, total_cost_usd, manifest_json, updated_at
                FROM dag_run_manifests WHERE job_id = ?
                """,
                (job_id,),
            ).fetchone()
        return _row_to_manifest(r) if r else None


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
                CREATE TABLE IF NOT EXISTS dag_stage_checkpoints (
                    job_id TEXT NOT NULL REFERENCES pipeline_jobs(id) ON DELETE CASCADE,
                    stage_name TEXT NOT NULL,
                    stage_order INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    attempt INTEGER NOT NULL DEFAULT 1,
                    input_sha256 TEXT NOT NULL,
                    output_sha256 TEXT,
                    input_json TEXT NOT NULL,
                    output_json TEXT,
                    latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    counts_json TEXT NOT NULL DEFAULT '{}',
                    estimated_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    error_message TEXT,
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (job_id, stage_name)
                );
                CREATE INDEX IF NOT EXISTS idx_dag_ckpt_job_order ON dag_stage_checkpoints(job_id, stage_order);
                CREATE TABLE IF NOT EXISTS dag_run_manifests (
                    job_id TEXT PRIMARY KEY REFERENCES pipeline_jobs(id) ON DELETE CASCADE,
                    status TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 1,
                    total_latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    total_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    manifest_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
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

    def update_job_execution(
        self,
        job_id: str,
        user_id: str,
        *,
        status: str,
        hook: str | None = None,
        word_count: int | None = None,
        audit_passed: bool | None = None,
        result: dict[str, object] | None = None,
    ) -> PipelineJobRow | None:
        existing = self.get_job(job_id, user_id)
        if not existing:
            return None
        new_hook = existing.hook if hook is None else hook
        new_wc = existing.word_count if word_count is None else word_count
        new_ap = existing.audit_passed if audit_passed is None else audit_passed
        new_res = existing.result if result is None else result
        now = _now_iso()

        def op(cur):
            cur.execute(
                """
                UPDATE pipeline_jobs
                SET status = %s, hook = %s, word_count = %s, audit_passed = %s, result_json = %s, updated_at = %s
                WHERE id = %s AND user_id = %s
                """,
                (status, new_hook, new_wc, new_ap, json.dumps(new_res), now, job_id, user_id),
            )

        self._run_tx(op)
        return PipelineJobRow(
            id=existing.id,
            user_id=existing.user_id,
            topic=existing.topic,
            mode=existing.mode,
            status=status,
            hook=new_hook,
            word_count=new_wc,
            audit_passed=new_ap,
            result=new_res,
            created_at=existing.created_at,
            updated_at=now,
        )

    def delete_job(self, job_id: str, user_id: str) -> bool:
        def op(cur):
            cur.execute("DELETE FROM pipeline_jobs WHERE id = %s AND user_id = %s", (job_id, user_id))
            return bool(cur.rowcount and cur.rowcount > 0)
        return bool(self._run_tx(op))

    def upsert_stage_checkpoint(self, checkpoint: StageCheckpointRow) -> StageCheckpointRow:
        now = checkpoint.updated_at or _now_iso()
        row = StageCheckpointRow(
            job_id=checkpoint.job_id,
            stage_name=checkpoint.stage_name,
            stage_order=checkpoint.stage_order,
            status=checkpoint.status,
            attempt=checkpoint.attempt,
            input_sha256=checkpoint.input_sha256,
            output_sha256=checkpoint.output_sha256,
            input_payload=checkpoint.input_payload,
            output_payload=checkpoint.output_payload,
            latency_ms=float(checkpoint.latency_ms),
            counts=checkpoint.counts,
            estimated_cost_usd=float(checkpoint.estimated_cost_usd),
            error_message=checkpoint.error_message,
            started_at=checkpoint.started_at,
            updated_at=now,
        )

        def op(cur):
            cur.execute(
                """
                INSERT INTO dag_stage_checkpoints (
                    job_id, stage_name, stage_order, status, attempt,
                    input_sha256, output_sha256, input_json, output_json,
                    latency_ms, counts_json, estimated_cost_usd, error_message,
                    started_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(job_id, stage_name) DO UPDATE SET
                    stage_order = EXCLUDED.stage_order,
                    status = EXCLUDED.status,
                    attempt = EXCLUDED.attempt,
                    input_sha256 = EXCLUDED.input_sha256,
                    output_sha256 = EXCLUDED.output_sha256,
                    input_json = EXCLUDED.input_json,
                    output_json = EXCLUDED.output_json,
                    latency_ms = EXCLUDED.latency_ms,
                    counts_json = EXCLUDED.counts_json,
                    estimated_cost_usd = EXCLUDED.estimated_cost_usd,
                    error_message = EXCLUDED.error_message,
                    started_at = EXCLUDED.started_at,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    row.job_id,
                    row.stage_name,
                    row.stage_order,
                    row.status,
                    row.attempt,
                    row.input_sha256,
                    row.output_sha256,
                    json.dumps(row.input_payload, sort_keys=True),
                    json.dumps(row.output_payload, sort_keys=True) if row.output_payload is not None else None,
                    row.latency_ms,
                    json.dumps(row.counts, sort_keys=True),
                    row.estimated_cost_usd,
                    row.error_message,
                    row.started_at,
                    row.updated_at,
                ),
            )

        self._run_tx(op)
        return row

    def get_stage_checkpoints(self, job_id: str) -> list[StageCheckpointRow]:
        def op(cur):
            cur.execute(
                """
                SELECT job_id, stage_name, stage_order, status, attempt,
                       input_sha256, output_sha256, input_json, output_json,
                       latency_ms, counts_json, estimated_cost_usd, error_message,
                       started_at, updated_at
                FROM dag_stage_checkpoints
                WHERE job_id = %s
                ORDER BY stage_order ASC
                """,
                (job_id,),
            )
            return cur.fetchall()

        return [_row_to_checkpoint(r) for r in self._run_tx(op)]

    def save_run_manifest(self, row: RunManifestRow) -> RunManifestRow:
        now = row.updated_at or _now_iso()
        saved = RunManifestRow(
            job_id=row.job_id,
            status=row.status,
            attempt_count=row.attempt_count,
            total_latency_ms=float(row.total_latency_ms),
            total_cost_usd=float(row.total_cost_usd),
            manifest=row.manifest,
            updated_at=now,
        )

        def op(cur):
            cur.execute(
                """
                INSERT INTO dag_run_manifests (
                    job_id, status, attempt_count, total_latency_ms, total_cost_usd, manifest_json, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(job_id) DO UPDATE SET
                    status = EXCLUDED.status,
                    attempt_count = EXCLUDED.attempt_count,
                    total_latency_ms = EXCLUDED.total_latency_ms,
                    total_cost_usd = EXCLUDED.total_cost_usd,
                    manifest_json = EXCLUDED.manifest_json,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    saved.job_id,
                    saved.status,
                    saved.attempt_count,
                    saved.total_latency_ms,
                    saved.total_cost_usd,
                    json.dumps(saved.manifest),
                    saved.updated_at,
                ),
            )

        self._run_tx(op)
        return saved

    def get_run_manifest(self, job_id: str) -> RunManifestRow | None:
        def op(cur):
            cur.execute(
                """
                SELECT job_id, status, attempt_count, total_latency_ms, total_cost_usd, manifest_json, updated_at
                FROM dag_run_manifests WHERE job_id = %s
                """,
                (job_id,),
            )
            return cur.fetchone()

        r = self._run_tx(op)
        return _row_to_manifest(r) if r else None


def create_job_storage(sqlite_path: str, database_url: str | None = None, postgres_ssl: bool = False) -> StorageBackend:
    if database_url:
        return PostgresJobStorage(database_url, ssl=postgres_ssl)
    return SqliteJobStorage(sqlite_path)
