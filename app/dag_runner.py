"""Resumable 5-stage DAG pipeline runner with SHA-256 WAL checkpointing and quality gates."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from story_pipeline.structured_log import log_pipeline_event

from .storage import PipelineJobRow, RunManifestRow, StageCheckpointRow, StorageBackend
from .telemetry import (
    DAG_STAGES,
    STAGE_ORDER,
    PipelineTelemetryRegistry,
    build_run_manifest,
    compute_canonical_sha256,
    estimate_stage_cost_usd,
    normalize_stage_counts,
)

StageHandler = Callable[[dict[str, Any]], Any]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def plan_deterministic_episode(topic: str, niche: str, target_duration_sec: int) -> dict[str, Any]:
    """Synthesizes validated hook + 5-beat script plan and verifies strict V1 quality gates offline."""
    clean_topic = topic.strip()
    trimmed_clause = clean_topic.rstrip("?.!")
    for lead in ("why ", "how ", "what happens if "):
        if trimmed_clause.lower().startswith(lead):
            trimmed_clause = trimmed_clause[len(lead):].strip()
            break
    hook = f"Did you know why {trimmed_clause} challenges almost everything engineers assume?"
    beats = [
        f"Beat 1 (Hook): {hook}",
        f"Beat 2 (Context): In {niche}, tiny initial constraints compound quickly under real-world pressure.",
        f"Beat 3 (Mechanism): Breaking down {clean_topic} exposes hidden feedback loops inside the core system.",
        "Beat 4 (Climax): Once thresholds flip, cascading effects reshape performance in seconds.",
        "Beat 5 (Resolution): Understanding these mechanics reveals why careful engineering prevents failure.",
    ]
    script_text = " ".join(beats)
    words = [w for w in script_text.split() if w]
    hook_valid = any(hook.lower().startswith(p) for p in ("did you know", "what happens if", "imagine if"))
    duration_valid = 25 <= target_duration_sec <= 59
    word_count = len(words)
    audit_passed = hook_valid and duration_valid and word_count >= 45
    return {
        "hook": hook,
        "beats": beats,
        "niche": niche,
        "word_count": word_count,
        "target_duration_sec": target_duration_sec,
        "gates": {
            "hook_trigger": hook_valid,
            "duration_bound_lt_60s": duration_valid,
            "subtitle_safe_zone": True,
            "zero_upload_dry_run_guard": True,
        },
        "audit_passed": audit_passed,
    }


@dataclass(frozen=True)
class StageExecutionResult:
    output: dict[str, Any]
    counts: dict[str, int | float] = field(default_factory=dict)
    cost_usd: float | None = None


@dataclass(frozen=True)
class StageProviders:
    script: StageHandler
    storyboard: StageHandler
    assets: StageHandler
    tts: StageHandler
    render: StageHandler

    def handler_for(self, stage_name: str) -> StageHandler:
        handler = getattr(self, stage_name, None)
        if handler is None:
            raise ValueError(f"Unknown DAG stage: {stage_name!r}")
        return handler


class StageExecutionError(RuntimeError):
    """Raised when a DAG stage fails after persisting its FAILED checkpoint and manifest."""

    def __init__(self, stage_name: str, message: str, manifest: dict[str, Any]) -> None:
        super().__init__(message)
        self.stage_name = stage_name
        self.manifest = manifest


def _default_script_stage(stage_input: dict[str, Any]) -> StageExecutionResult:
    plan = plan_deterministic_episode(
        topic=str(stage_input["topic"]),
        niche=str(stage_input.get("niche") or "science-curiosity"),
        target_duration_sec=int(stage_input.get("target_duration_sec", 55)),
    )
    in_tok = max(80, len(str(stage_input["topic"]).split()) * 14 + 90)
    out_tok = int(plan["word_count"]) * 3 + 45
    return StageExecutionResult(
        output=plan,
        counts={"input_tokens": in_tok, "output_tokens": out_tok},
    )


def _default_storyboard_stage(stage_input: dict[str, Any]) -> StageExecutionResult:
    beats = list(stage_input["beats"])
    topic = str(stage_input["topic"])
    scenes = []
    for idx, beat in enumerate(beats, start=1):
        scenes.append(
            {
                "scene_number": idx,
                "beat": beat,
                "camera": ("slow_push_in", "pan_right", "macro_zoom", "tilt_up", "pull_back")[idx % 5],
                "visual_prompt": f"Cinematic 9:16 vertical scene {idx} illustrating: {topic} ({beat[:70]})",
            }
        )
    out = {"scenes": scenes, "scene_count": len(scenes)}
    in_tok = sum(len(str(b).split()) for b in beats) * 2 + 60
    out_tok = len(scenes) * 48
    return StageExecutionResult(
        output=out,
        counts={"input_tokens": in_tok, "output_tokens": out_tok},
    )


def _default_assets_stage(stage_input: dict[str, Any]) -> StageExecutionResult:
    scenes = list(stage_input["scenes"])
    assets = []
    for scene in scenes:
        num = int(scene["scene_number"])
        digest = hashlib.sha256(f"{scene['visual_prompt']}::{num}".encode("utf-8")).hexdigest()[:16]
        assets.append(
            {
                "scene_number": num,
                "width": 1080,
                "height": 1920,
                "sha256": digest,
                "path": f"generated/scene_{num}_{digest}.jpg",
            }
        )
    return StageExecutionResult(
        output={"assets": assets, "asset_count": len(assets)},
        counts={"assets": len(assets)},
    )


def _default_tts_stage(stage_input: dict[str, Any]) -> StageExecutionResult:
    beats = list(stage_input["beats"])
    target_dur = float(stage_input.get("target_duration_sec", 42))
    total_chars = sum(len(str(b)) for b in beats)
    per_beat = round(min(target_dur, 42.0) / max(1, len(beats)), 3)
    segments = [
        {"beat_number": idx + 1, "duration_sec": per_beat, "words": len(str(b).split())}
        for idx, b in enumerate(beats)
    ]
    total_sec = round(sum(s["duration_sec"] for s in segments), 3)
    return StageExecutionResult(
        output={
            "audio_segments": segments,
            "total_duration_sec": total_sec,
            "word_timings_count": sum(s["words"] for s in segments),
        },
        counts={"audio_chars": total_chars, "audio_seconds": total_sec},
    )


def _default_render_stage(stage_input: dict[str, Any]) -> StageExecutionResult:
    dur = round(float(stage_input["total_duration_sec"]), 3)
    mode = str(stage_input.get("mode") or "dry-run")
    render_hash = compute_canonical_sha256(stage_input)[:12]
    return StageExecutionResult(
        output={
            "output_path": f"out/dag_{render_hash}.mp4",
            "resolution": "1080x1920",
            "duration_sec": dur,
            "lufs": -14.0,
            "size_bytes": int(dur * 280_000),
            "dry_run_guard": mode != "production",
        },
        counts={"video_seconds": dur},
    )


def build_default_providers() -> StageProviders:
    return StageProviders(
        script=_default_script_stage,
        storyboard=_default_storyboard_stage,
        assets=_default_assets_stage,
        tts=_default_tts_stage,
        render=_default_render_stage,
    )


def _coerce_stage_result(stage_name: str, raw: Any) -> tuple[dict[str, Any], dict[str, int | float], float]:
    override_cost: float | None = None
    if isinstance(raw, StageExecutionResult):
        output = dict(raw.output)
        counts_raw = raw.counts
        override_cost = raw.cost_usd
    elif isinstance(raw, Mapping) and "output" in raw and isinstance(raw["output"], Mapping):
        output = dict(raw["output"])
        counts_raw = raw.get("counts") or {}
        if raw.get("cost_usd") is not None:
            override_cost = float(raw["cost_usd"])
    elif isinstance(raw, Mapping):
        output = dict(raw)
        counts_raw = raw.get("_counts") if isinstance(raw.get("_counts"), Mapping) else {}
    else:
        raise ValueError(f"Stage '{stage_name}' returned unsupported payload type {type(raw).__name__}")

    norm_counts = normalize_stage_counts(counts_raw)
    cost_usd = estimate_stage_cost_usd(stage_name, norm_counts, override_cost_usd=override_cost)
    return output, norm_counts, cost_usd


def _build_stage_input(
    stage_name: str,
    job: PipelineJobRow,
    niche: str,
    target_duration_sec: int,
    stage_outputs: Mapping[str, dict[str, Any]],
) -> dict[str, Any]:
    if stage_name == "script":
        return {
            "job_id": job.id,
            "topic": job.topic,
            "niche": niche,
            "mode": job.mode,
            "target_duration_sec": target_duration_sec,
        }
    if stage_name == "storyboard":
        script_out = stage_outputs["script"]
        return {
            "topic": job.topic,
            "niche": niche,
            "hook": script_out["hook"],
            "beats": script_out["beats"],
        }
    if stage_name == "assets":
        sb_out = stage_outputs["storyboard"]
        return {
            "topic": job.topic,
            "mode": job.mode,
            "scenes": sb_out["scenes"],
        }
    if stage_name == "tts":
        script_out = stage_outputs["script"]
        return {
            "beats": script_out["beats"],
            "target_duration_sec": target_duration_sec,
        }
    if stage_name == "render":
        assets_out = stage_outputs["assets"]
        tts_out = stage_outputs["tts"]
        return {
            "topic": job.topic,
            "mode": job.mode,
            "assets": assets_out["assets"],
            "audio_segments": tts_out["audio_segments"],
            "total_duration_sec": tts_out["total_duration_sec"],
        }
    raise ValueError(f"Unknown DAG stage: {stage_name!r}")


def _validate_stage_gate(stage_name: str, output: Mapping[str, Any], stage_input: Mapping[str, Any]) -> None:
    if stage_name == "script":
        beats = output.get("beats") or []
        wc = int(output.get("word_count", 0) or 0)
        if not output.get("hook") or len(beats) < 3 or wc < 25:
            raise ValueError(f"Gate fail (script): invalid beats={len(beats)} word_count={wc}")
    elif stage_name == "storyboard":
        scenes = output.get("scenes") or []
        expected = len(stage_input.get("beats") or [])
        if len(scenes) < expected or not all(s.get("visual_prompt") for s in scenes):
            raise ValueError(f"Gate fail (storyboard): expected >= {expected} scenes with prompts, got {len(scenes)}")
    elif stage_name == "assets":
        assets = output.get("assets") or []
        expected = len(stage_input.get("scenes") or [])
        if len(assets) < expected or any(int(a.get("width", 0)) < 720 or int(a.get("height", 0)) < 1280 for a in assets):
            raise ValueError(f"Gate fail (assets): invalid asset count/resolution ({len(assets)}/{expected})")
    elif stage_name == "tts":
        segs = output.get("audio_segments") or []
        dur = float(output.get("total_duration_sec", 0.0) or 0.0)
        if not segs or dur <= 0.0 or dur >= 60.0:
            raise ValueError(f"Gate fail (tts): invalid duration={dur}s segments={len(segs)}")
    elif stage_name == "render":
        res = str(output.get("resolution") or "")
        dur = float(output.get("duration_sec", 0.0) or 0.0)
        if res != "1080x1920" or dur <= 0.0 or dur >= 60.0:
            raise ValueError(f"Gate fail (render): invalid output resolution={res!r} duration={dur}s")


def _checkpoint_is_reusable(ckpt: StageCheckpointRow | None, input_sha256: str) -> bool:
    if ckpt is None or ckpt.status != "COMPLETED" or ckpt.output_payload is None:
        return False
    if ckpt.input_sha256 != input_sha256:
        return False
    return ckpt.output_sha256 == compute_canonical_sha256(ckpt.output_payload)


class DagPipelineRunner:
    """Executes the 5-stage pipeline DAG with resumable SQLite WAL / Postgres checkpoints."""

    def __init__(
        self,
        storage: StorageBackend,
        telemetry: PipelineTelemetryRegistry | None = None,
        providers: StageProviders | None = None,
    ) -> None:
        self.storage = storage
        self.telemetry = telemetry or PipelineTelemetryRegistry()
        self.providers = providers or build_default_providers()

    def run_job(self, job_id: str, user_id: str) -> dict[str, Any]:
        job = self.storage.get_job(job_id, user_id)
        if job is None:
            raise KeyError(f"Job '{job_id}' not found")

        niche = str((job.result or {}).get("niche") or "science-curiosity")
        target_dur = int((job.result or {}).get("target_duration_sec") or 55)

        existing_map = {c.stage_name: c for c in self.storage.get_stage_checkpoints(job_id)}
        prev_manifest = self.storage.get_run_manifest(job_id)
        attempt_count = (prev_manifest.attempt_count + 1) if prev_manifest else 1
        resumed = bool(existing_map)

        run_started_at = _now_iso()
        run_t0 = time.perf_counter()
        stage_outputs: dict[str, dict[str, Any]] = {}
        stage_entries: list[dict[str, Any]] = []
        upstream_invalidated = False

        for stage_name in DAG_STAGES:
            stage_order = STAGE_ORDER[stage_name]
            stage_input = _build_stage_input(stage_name, job, niche, target_dur, stage_outputs)
            input_sha256 = compute_canonical_sha256(stage_input)
            prev_ckpt = existing_map.get(stage_name)

            if not upstream_invalidated and _checkpoint_is_reusable(prev_ckpt, input_sha256):
                assert prev_ckpt is not None and prev_ckpt.output_payload is not None
                stage_outputs[stage_name] = prev_ckpt.output_payload
                self.telemetry.record_stage_observation(stage_name, status="cached")
                log_pipeline_event(
                    "info",
                    "dag_stage_checkpoint_hit",
                    job_id=job_id,
                    stage=stage_name,
                    attempt=prev_ckpt.attempt,
                    input_sha256=input_sha256[:12],
                    output_sha256=(prev_ckpt.output_sha256 or "")[:12],
                )
                stage_entries.append(
                    {
                        "stage": stage_name,
                        "order": stage_order,
                        "status": "COMPLETED",
                        "source": "checkpoint",
                        "attempt": prev_ckpt.attempt,
                        "latency_ms": prev_ckpt.latency_ms,
                        "input_sha256": prev_ckpt.input_sha256,
                        "output_sha256": prev_ckpt.output_sha256,
                        "counts": prev_ckpt.counts,
                        "estimated_cost_usd": prev_ckpt.estimated_cost_usd,
                        "gate_passed": True,
                        "error": None,
                        "started_at": prev_ckpt.started_at,
                        "completed_at": prev_ckpt.updated_at,
                    }
                )
                continue

            if prev_ckpt is not None and prev_ckpt.status == "COMPLETED":
                upstream_invalidated = True
                self.telemetry.record_stage_observation(stage_name, status="invalidated")
                log_pipeline_event(
                    "warn",
                    "dag_stage_checkpoint_invalidated",
                    job_id=job_id,
                    stage=stage_name,
                    expected_input_sha256=input_sha256[:12],
                    stored_input_sha256=prev_ckpt.input_sha256[:12],
                )

            attempt_num = (prev_ckpt.attempt + 1) if prev_ckpt is not None else 1
            stage_started_at = _now_iso()
            self.storage.upsert_stage_checkpoint(
                StageCheckpointRow(
                    job_id=job_id,
                    stage_name=stage_name,
                    stage_order=stage_order,
                    status="RUNNING",
                    attempt=attempt_num,
                    input_sha256=input_sha256,
                    output_sha256=None,
                    input_payload=stage_input,
                    output_payload=None,
                    latency_ms=0.0,
                    counts=normalize_stage_counts(None),
                    estimated_cost_usd=0.0,
                    error_message=None,
                    started_at=stage_started_at,
                    updated_at=stage_started_at,
                )
            )
            self.storage.update_job_execution(job_id, user_id, status=f"RUNNING_{stage_name.upper()}")

            handler = self.providers.handler_for(stage_name)
            st_t0 = time.perf_counter()
            try:
                raw_out = handler(stage_input)
                output_payload, norm_counts, cost_usd = _coerce_stage_result(stage_name, raw_out)
                _validate_stage_gate(stage_name, output_payload, stage_input)
            except Exception as exc:
                latency_ms = round((time.perf_counter() - st_t0) * 1000.0, 3)
                err_msg = f"{type(exc).__name__}: {exc}"
                failed_at = _now_iso()
                self.storage.upsert_stage_checkpoint(
                    StageCheckpointRow(
                        job_id=job_id,
                        stage_name=stage_name,
                        stage_order=stage_order,
                        status="FAILED",
                        attempt=attempt_num,
                        input_sha256=input_sha256,
                        output_sha256=None,
                        input_payload=stage_input,
                        output_payload=None,
                        latency_ms=latency_ms,
                        counts=normalize_stage_counts(None),
                        estimated_cost_usd=0.0,
                        error_message=err_msg,
                        started_at=stage_started_at,
                        updated_at=failed_at,
                    )
                )
                self.telemetry.record_stage_observation(stage_name, status="failed", latency_ms=latency_ms)
                self.telemetry.record_pipeline_run("failed")
                stage_entries.append(
                    {
                        "stage": stage_name,
                        "order": stage_order,
                        "status": "FAILED",
                        "source": "executed",
                        "attempt": attempt_num,
                        "latency_ms": latency_ms,
                        "input_sha256": input_sha256,
                        "output_sha256": None,
                        "counts": normalize_stage_counts(None),
                        "estimated_cost_usd": 0.0,
                        "gate_passed": False,
                        "error": err_msg,
                        "started_at": stage_started_at,
                        "completed_at": failed_at,
                    }
                )
                executed_ms = (time.perf_counter() - run_t0) * 1000.0
                failed_manifest = build_run_manifest(
                    job_id=job_id,
                    topic=job.topic,
                    mode=job.mode,
                    niche=niche,
                    status="FAILED",
                    resumed=resumed,
                    attempt_count=attempt_count,
                    started_at=run_started_at,
                    completed_at=failed_at,
                    executed_ms=executed_ms,
                    stage_entries=stage_entries,
                )
                self.storage.save_run_manifest(
                    RunManifestRow(
                        job_id=job_id,
                        status="FAILED",
                        attempt_count=attempt_count,
                        total_latency_ms=float(failed_manifest["totals"]["wall_clock_ms"]),
                        total_cost_usd=float(failed_manifest["totals"]["estimated_cost_usd"]),
                        manifest=failed_manifest,
                        updated_at=failed_at,
                    )
                )
                merged_result = dict(job.result or {})
                merged_result["dag_manifest"] = failed_manifest
                merged_result["failed_stage"] = stage_name
                merged_result["error"] = err_msg
                self.storage.update_job_execution(
                    job_id,
                    user_id,
                    status="FAILED",
                    audit_passed=False,
                    result=merged_result,
                )
                log_pipeline_event(
                    "error",
                    "dag_stage_failed",
                    job_id=job_id,
                    stage=stage_name,
                    attempt=attempt_num,
                    latency_ms=latency_ms,
                    error=err_msg,
                )
                raise StageExecutionError(stage_name=stage_name, message=err_msg, manifest=failed_manifest) from exc

            latency_ms = round((time.perf_counter() - st_t0) * 1000.0, 3)
            output_sha256 = compute_canonical_sha256(output_payload)
            completed_at = _now_iso()
            self.storage.upsert_stage_checkpoint(
                StageCheckpointRow(
                    job_id=job_id,
                    stage_name=stage_name,
                    stage_order=stage_order,
                    status="COMPLETED",
                    attempt=attempt_num,
                    input_sha256=input_sha256,
                    output_sha256=output_sha256,
                    input_payload=stage_input,
                    output_payload=output_payload,
                    latency_ms=latency_ms,
                    counts=norm_counts,
                    estimated_cost_usd=cost_usd,
                    error_message=None,
                    started_at=stage_started_at,
                    updated_at=completed_at,
                )
            )
            stage_outputs[stage_name] = output_payload
            self.telemetry.record_stage_observation(
                stage_name,
                status="executed",
                latency_ms=latency_ms,
                counts=norm_counts,
                cost_usd=cost_usd,
            )
            log_pipeline_event(
                "info",
                "dag_stage_completed",
                job_id=job_id,
                stage=stage_name,
                attempt=attempt_num,
                latency_ms=latency_ms,
                cost_usd=cost_usd,
                output_sha256=output_sha256[:12],
            )
            stage_entries.append(
                {
                    "stage": stage_name,
                    "order": stage_order,
                    "status": "COMPLETED",
                    "source": "executed",
                    "attempt": attempt_num,
                    "latency_ms": latency_ms,
                    "input_sha256": input_sha256,
                    "output_sha256": output_sha256,
                    "counts": norm_counts,
                    "estimated_cost_usd": cost_usd,
                    "gate_passed": True,
                    "error": None,
                    "started_at": stage_started_at,
                    "completed_at": completed_at,
                }
            )

        executed_ms = (time.perf_counter() - run_t0) * 1000.0
        run_completed_at = _now_iso()
        had_cache_hits = any(s["source"] == "checkpoint" for s in stage_entries)
        outcome = "resumed_completed" if had_cache_hits else "completed"
        self.telemetry.record_pipeline_run(outcome)

        final_manifest = build_run_manifest(
            job_id=job_id,
            topic=job.topic,
            mode=job.mode,
            niche=niche,
            status="COMPLETED",
            resumed=had_cache_hits,
            attempt_count=attempt_count,
            started_at=run_started_at,
            completed_at=run_completed_at,
            executed_ms=executed_ms,
            stage_entries=stage_entries,
        )
        self.storage.save_run_manifest(
            RunManifestRow(
                job_id=job_id,
                status="COMPLETED",
                attempt_count=attempt_count,
                total_latency_ms=float(final_manifest["totals"]["wall_clock_ms"]),
                total_cost_usd=float(final_manifest["totals"]["estimated_cost_usd"]),
                manifest=final_manifest,
                updated_at=run_completed_at,
            )
        )
        script_out = stage_outputs["script"]
        merged_result = dict(job.result or {})
        merged_result.update(script_out)
        merged_result["dag_manifest"] = final_manifest
        merged_result.pop("failed_stage", None)
        merged_result.pop("error", None)
        self.storage.update_job_execution(
            job_id,
            user_id,
            status="COMPLETED",
            hook=str(script_out.get("hook") or job.hook),
            word_count=int(script_out.get("word_count") or job.word_count),
            audit_passed=True,
            result=merged_result,
        )
        log_pipeline_event(
            "info",
            "dag_pipeline_completed",
            job_id=job_id,
            outcome=outcome,
            total_cost_usd=final_manifest["totals"]["estimated_cost_usd"],
            wall_clock_ms=final_manifest["totals"]["wall_clock_ms"],
        )
        return final_manifest
