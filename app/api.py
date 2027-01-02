"""FastAPI Control Plane for Autonomous Video Pipeline V1."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from story_pipeline.structured_log import log_pipeline_event

from .config import ControlPlaneSettings
from .dag_runner import (
    DagPipelineRunner,
    StageExecutionError,
    StageProviders,
    plan_deterministic_episode,
)
from .security import SlidingWindowLimiter, hash_password, issue_jwt, verify_jwt, verify_password
from .storage import PipelineJobRow, StageCheckpointRow, StorageBackend
from .telemetry import PipelineTelemetryRegistry

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class RegisterInput(BaseModel):
    email: str = Field(..., min_length=5, max_length=254)
    password: str = Field(..., min_length=8, max_length=128)
    full_name: str = Field(..., min_length=2, max_length=100)


class LoginInput(BaseModel):
    email: str = Field(..., min_length=5, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)


class PipelineJobInput(BaseModel):
    topic: str = Field(..., min_length=5, max_length=240)
    mode: str = Field(default="dry-run", pattern="^(dry-run|sample|production)$")
    niche: str = Field(default="science-curiosity", min_length=2, max_length=60)
    target_duration_sec: int = Field(default=55, ge=25, le=59)


PipelineMetrics = PipelineTelemetryRegistry


def _serialize_job(row: PipelineJobRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "topic": row.topic,
        "mode": row.mode,
        "status": row.status,
        "hook": row.hook,
        "word_count": row.word_count,
        "audit_passed": row.audit_passed,
        "result": row.result,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _serialize_checkpoint(ckpt: StageCheckpointRow) -> dict[str, Any]:
    return {
        "job_id": ckpt.job_id,
        "stage_name": ckpt.stage_name,
        "stage_order": ckpt.stage_order,
        "status": ckpt.status,
        "attempt": ckpt.attempt,
        "input_sha256": ckpt.input_sha256,
        "output_sha256": ckpt.output_sha256,
        "latency_ms": ckpt.latency_ms,
        "counts": ckpt.counts,
        "estimated_cost_usd": ckpt.estimated_cost_usd,
        "error_message": ckpt.error_message,
        "started_at": ckpt.started_at,
        "updated_at": ckpt.updated_at,
    }


def create_control_app(
    settings: ControlPlaneSettings,
    storage: StorageBackend,
    telemetry: PipelineTelemetryRegistry | None = None,
    providers: StageProviders | None = None,
) -> FastAPI:
    app = FastAPI(title="Automation Video Pipeline V1", version="1.0.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
    limiter = SlidingWindowLimiter(settings.rate_limit_max, settings.rate_limit_window_sec)
    metrics = telemetry or PipelineTelemetryRegistry()
    dag_runner = DagPipelineRunner(storage=storage, telemetry=metrics, providers=providers)
    app.state.telemetry = metrics
    app.state.dag_runner = dag_runner
    allowed_origin_set = set(settings.allowed_origins)

    if settings.ephemeral_jwt_active:
        log_pipeline_event("warn", "ephemeral_jwt_active", env=settings.app_env)

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next: Any) -> Response:
        origin = request.headers.get("origin")
        if request.method == "OPTIONS":
            if origin and origin in allowed_origin_set:
                resp = Response(status_code=204)
                resp.headers["Access-Control-Allow-Origin"] = origin
                resp.headers["Access-Control-Allow-Methods"] = "GET,POST,DELETE,OPTIONS"
                resp.headers["Access-Control-Allow-Headers"] = "Content-Type,Authorization"
                return resp
            return JSONResponse({"detail": "Origin not allowed"}, status_code=403)

        response: Response = await call_next(request)
        metrics.record_http(response.status_code)
        if origin and origin in allowed_origin_set:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://code.jquery.com; "
            "style-src 'self' 'unsafe-inline'; connect-src 'self'"
        )
        return response

    def require_user(authorization: str | None = Header(default=None)) -> str:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing or invalid Bearer token")
        try:
            claims = verify_jwt(authorization[7:].strip(), settings.jwt_signing_key)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        user = storage.get_user_by_id(str(claims["sub"]))
        if not user:
            raise HTTPException(status_code=401, detail="User session not found")
        allowed, retry_after = limiter.allow(f"user:{user.id}")
        if not allowed:
            raise HTTPException(status_code=429, detail="Rate limit exceeded", headers={"Retry-After": str(retry_after)})
        return user.id

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/static/app.js", include_in_schema=False)
    def js() -> FileResponse:
        return FileResponse(STATIC_DIR / "app.js", media_type="application/javascript")

    @app.get("/static/style.css", include_in_schema=False)
    def css() -> FileResponse:
        return FileResponse(STATIC_DIR / "style.css", media_type="text/css")

    @app.get("/healthz")
    @app.get("/health")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "service": "automation-video-pipeline", "version": "1.0.0"}

    @app.get("/readyz")
    def readyz() -> Response:
        try:
            storage.ping()
        except Exception as exc:
            log_pipeline_event("error", "readiness_db_failed", error=str(exc))
            return JSONResponse({"status": "unready", "storage": "error"}, status_code=503)
        return JSONResponse(
            {
                "status": "ready",
                "storage": "ok",
                "ai_mode": f"gemini:{settings.gemini_model}" if settings.gemini_api_key else "deterministic-planner",
            },
            status_code=200,
        )

    @app.get("/metrics", response_class=PlainTextResponse)
    def prometheus_metrics() -> Response:
        return PlainTextResponse(
            metrics.render_prometheus_text(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.post("/api/auth/register", status_code=201)
    def register(payload: RegisterInput) -> dict[str, Any]:
        email = payload.email.strip().lower()
        if "@" not in email or "." not in email.split("@", 1)[-1] or len(payload.password.strip()) < 8 or len(payload.full_name.strip()) < 2:
            raise HTTPException(status_code=422, detail="Invalid registration fields")
        if storage.get_user_by_email(email):
            raise HTTPException(status_code=409, detail="Email already registered")
        try:
            user = storage.create_user(email, payload.full_name, hash_password(payload.password))
        except Exception as exc:
            err_msg = str(exc).lower()
            if isinstance(exc, sqlite3.IntegrityError) or "unique" in err_msg or "duplicate key" in err_msg:
                raise HTTPException(status_code=409, detail="Email already registered") from exc
            raise
        token = issue_jwt(user.id, user.email, settings.jwt_signing_key)
        log_pipeline_event("info", "operator_registered", user_id=user.id)
        return {"token": token, "user": {"id": user.id, "email": user.email, "full_name": user.full_name}}

    @app.post("/api/auth/login")
    def login(payload: LoginInput) -> dict[str, Any]:
        user = storage.get_user_by_email(payload.email)
        if not user or not verify_password(payload.password, user.password_hash):
            raise HTTPException(status_code=401, detail="Invalid email or password")
        return {"token": issue_jwt(user.id, user.email, settings.jwt_signing_key), "user": {"id": user.id, "email": user.email}}

    @app.post("/api/jobs", status_code=201)
    def create_job(payload: PipelineJobInput, user_id: str = Depends(require_user)) -> dict[str, Any]:
        plan = plan_deterministic_episode(payload.topic, payload.niche, payload.target_duration_sec)
        status = "CERTIFIED_READY" if plan["audit_passed"] else "GATE_REJECTED"
        row = storage.create_job(
            user_id=user_id,
            topic=payload.topic.strip(),
            mode=payload.mode,
            status=status,
            hook=str(plan["hook"]),
            word_count=int(plan["word_count"]),
            audit_passed=bool(plan["audit_passed"]),
            result=plan,
        )
        metrics.record_job_created(row.audit_passed)
        log_pipeline_event("info", "pipeline_job_planned", job_id=row.id, user_id=user_id, mode=row.mode, status=row.status)
        return {"job": _serialize_job(row)}

    @app.get("/api/jobs")
    def list_jobs(user_id: str = Depends(require_user), limit: int = 40) -> dict[str, Any]:
        rows = storage.list_jobs(user_id, limit=limit)
        return {"jobs": [_serialize_job(r) for r in rows]}

    def _execute_or_resume_job(job_id: str, user_id: str) -> Response:
        if storage.get_job(job_id, user_id) is None:
            raise HTTPException(status_code=404, detail="Job not found")
        try:
            manifest = dag_runner.run_job(job_id, user_id)
        except StageExecutionError as exc:
            log_pipeline_event(
                "error",
                "api_dag_execution_failed",
                job_id=job_id,
                failed_stage=exc.stage_name,
                error=str(exc),
            )
            return JSONResponse(
                {
                    "detail": str(exc),
                    "job_id": job_id,
                    "failed_stage": exc.stage_name,
                    "manifest": exc.manifest,
                },
                status_code=500,
            )
        updated = storage.get_job(job_id, user_id)
        return JSONResponse(
            {
                "job": _serialize_job(updated) if updated else None,
                "manifest": manifest,
                "resumed": bool(manifest.get("resumed")),
            },
            status_code=200,
        )

    @app.post("/api/jobs/{job_id}/run")
    def run_job(job_id: str, user_id: str = Depends(require_user)) -> Response:
        return _execute_or_resume_job(job_id, user_id)

    @app.post("/api/jobs/{job_id}/resume")
    def resume_job(job_id: str, user_id: str = Depends(require_user)) -> Response:
        return _execute_or_resume_job(job_id, user_id)

    @app.get("/api/jobs/{job_id}/checkpoints")
    def get_job_checkpoints(job_id: str, user_id: str = Depends(require_user)) -> dict[str, Any]:
        if storage.get_job(job_id, user_id) is None:
            raise HTTPException(status_code=404, detail="Job not found")
        rows = storage.get_stage_checkpoints(job_id)
        return {"job_id": job_id, "checkpoints": [_serialize_checkpoint(c) for c in rows]}

    @app.get("/api/jobs/{job_id}/manifest")
    def get_job_manifest(job_id: str, user_id: str = Depends(require_user)) -> dict[str, Any]:
        if storage.get_job(job_id, user_id) is None:
            raise HTTPException(status_code=404, detail="Job not found")
        row = storage.get_run_manifest(job_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Run manifest not found")
        return {"job_id": job_id, "manifest": row.manifest}

    @app.delete("/api/jobs/{job_id}")
    def delete_job(job_id: str, user_id: str = Depends(require_user)) -> dict[str, Any]:
        if not storage.delete_job(job_id, user_id):
            raise HTTPException(status_code=404, detail="Job not found")
        return {"ok": True, "id": job_id}

    return app
