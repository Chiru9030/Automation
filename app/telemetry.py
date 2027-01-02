"""Per-stage telemetry, USD cost accounting, structured manifests, and Prometheus metrics."""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Any, Mapping

DAG_STAGES: tuple[str, ...] = ("script", "storyboard", "assets", "tts", "render")
STAGE_ORDER: dict[str, int] = {name: idx + 1 for idx, name in enumerate(DAG_STAGES)}

# Deterministic unit pricing model (USD) per stage when providers do not specify exact billing
DEFAULT_PRICING_USD: dict[str, float] = {
    "input_token_per_1m": 0.15,
    "output_token_per_1m": 0.60,
    "asset_unit": 0.012,
    "tts_char_per_1m": 4.00,
    "render_sec_unit": 0.0005,
}

LATENCY_BUCKETS_MS: tuple[float, ...] = (5.0, 25.0, 100.0, 250.0, 500.0, 1000.0, 5000.0, 15000.0, 60000.0)


def compute_canonical_sha256(payload: Any) -> str:
    """Computes a deterministic SHA-256 digest over canonical JSON data."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize_stage_counts(counts: Mapping[str, Any] | None) -> dict[str, int | float]:
    """Coerces token, asset, and media-duration counters into clean non-negative values."""
    src = counts or {}
    return {
        "input_tokens": max(0, int(src.get("input_tokens", 0) or 0)),
        "output_tokens": max(0, int(src.get("output_tokens", 0) or 0)),
        "assets": max(0, int(src.get("assets", src.get("asset_count", 0)) or 0)),
        "audio_chars": max(0, int(src.get("audio_chars", 0) or 0)),
        "audio_seconds": round(max(0.0, float(src.get("audio_seconds", 0.0) or 0.0)), 3),
        "video_seconds": round(max(0.0, float(src.get("video_seconds", 0.0) or 0.0)), 3),
    }


def estimate_stage_cost_usd(
    stage: str,
    counts: Mapping[str, Any] | None,
    override_cost_usd: float | None = None,
) -> float:
    """Computes deterministic USD stage cost from token/asset/media counts or explicit override."""
    if override_cost_usd is not None:
        return round(max(0.0, float(override_cost_usd)), 8)

    c = normalize_stage_counts(counts)
    in_tok = int(c["input_tokens"])
    out_tok = int(c["output_tokens"])
    token_cost = (in_tok / 1_000_000.0) * DEFAULT_PRICING_USD["input_token_per_1m"] + (
        out_tok / 1_000_000.0
    ) * DEFAULT_PRICING_USD["output_token_per_1m"]

    if stage in ("script", "storyboard"):
        cost = token_cost
    elif stage == "assets":
        cost = float(c["assets"]) * DEFAULT_PRICING_USD["asset_unit"]
    elif stage == "tts":
        chars = int(c["audio_chars"]) or int(round(float(c["audio_seconds"]) * 15))
        cost = (chars / 1_000_000.0) * DEFAULT_PRICING_USD["tts_char_per_1m"]
    elif stage == "render":
        secs = float(c["video_seconds"]) or float(c["audio_seconds"])
        cost = secs * DEFAULT_PRICING_USD["render_sec_unit"]
    else:
        cost = token_cost
    return round(max(0.0, cost), 8)


class PipelineTelemetryRegistry:
    """Thread-safe Prometheus exposition formatter for control-plane & DAG stage metrics."""

    def __init__(self, buckets_ms: tuple[float, ...] = LATENCY_BUCKETS_MS) -> None:
        self._lock = threading.Lock()
        self._buckets = tuple(sorted(buckets_ms))
        self.requests_total = 0
        self.errors_total = 0
        self.jobs_created_total = 0
        self.jobs_certified_total = 0

        self._hist_buckets: dict[str, list[int]] = {
            stage: [0] * (len(self._buckets) + 1) for stage in DAG_STAGES
        }
        self._hist_sum: dict[str, float] = {stage: 0.0 for stage in DAG_STAGES}
        self._hist_count: dict[str, int] = {stage: 0 for stage in DAG_STAGES}

        self._stage_exec_total: dict[tuple[str, str], int] = {
            (stage, status): 0
            for stage in DAG_STAGES
            for status in ("executed", "cached", "failed", "invalidated")
        }
        self._stage_cost_usd_total: dict[str, float] = {stage: 0.0 for stage in DAG_STAGES}
        self._stage_units_total: dict[tuple[str, str], float] = {
            (stage, unit): 0.0
            for stage in DAG_STAGES
            for unit in ("tokens", "assets", "seconds")
        }
        self._pipeline_runs_total: dict[str, int] = {
            "completed": 0,
            "resumed_completed": 0,
            "failed": 0,
        }

    def record_http(self, status_code: int) -> None:
        with self._lock:
            self.requests_total += 1
            if status_code >= 400:
                self.errors_total += 1

    def record_job_created(self, audit_passed: bool) -> None:
        with self._lock:
            self.jobs_created_total += 1
            if audit_passed:
                self.jobs_certified_total += 1

    def record_stage_observation(
        self,
        stage: str,
        *,
        status: str,
        latency_ms: float | None = None,
        counts: Mapping[str, Any] | None = None,
        cost_usd: float = 0.0,
    ) -> None:
        norm = normalize_stage_counts(counts)
        with self._lock:
            if stage not in self._hist_buckets:
                self._hist_buckets[stage] = [0] * (len(self._buckets) + 1)
                self._hist_sum[stage] = 0.0
                self._hist_count[stage] = 0
                self._stage_cost_usd_total[stage] = 0.0

            self._stage_exec_total[(stage, status)] = self._stage_exec_total.get((stage, status), 0) + 1

            if status in ("executed", "failed") and latency_ms is not None:
                dur = max(0.0, float(latency_ms))
                buckets = self._hist_buckets[stage]
                for idx, bound in enumerate(self._buckets):
                    if dur <= bound:
                        buckets[idx] += 1
                buckets[-1] += 1  # +Inf cumulative bucket
                self._hist_sum[stage] += dur
                self._hist_count[stage] += 1

            if status == "executed":
                self._stage_cost_usd_total[stage] = self._stage_cost_usd_total.get(stage, 0.0) + max(0.0, float(cost_usd))
                tot_tokens = float(norm["input_tokens"] + norm["output_tokens"])
                if tot_tokens > 0:
                    self._stage_units_total[(stage, "tokens")] = self._stage_units_total.get((stage, "tokens"), 0.0) + tot_tokens
                if norm["assets"] > 0:
                    self._stage_units_total[(stage, "assets")] = self._stage_units_total.get((stage, "assets"), 0.0) + float(norm["assets"])
                secs = float(norm["video_seconds"]) if stage == "render" else float(norm["audio_seconds"])
                if secs > 0:
                    self._stage_units_total[(stage, "seconds")] = self._stage_units_total.get((stage, "seconds"), 0.0) + secs

    def record_pipeline_run(self, outcome: str) -> None:
        with self._lock:
            self._pipeline_runs_total[outcome] = self._pipeline_runs_total.get(outcome, 0) + 1

    def render_prometheus_text(self) -> str:
        with self._lock:
            lines: list[str] = [
                "# HELP automation_requests_total Total control-plane requests",
                "# TYPE automation_requests_total counter",
                f"automation_requests_total {self.requests_total}",
                "# HELP automation_errors_total Total 4xx/5xx responses",
                "# TYPE automation_errors_total counter",
                f"automation_errors_total {self.errors_total}",
                "# HELP automation_jobs_created_total Total pipeline jobs queued & planned",
                "# TYPE automation_jobs_created_total counter",
                f"automation_jobs_created_total {self.jobs_created_total}",
                "# HELP automation_jobs_certified_total Total jobs passing auditor gates",
                "# TYPE automation_jobs_certified_total counter",
                f"automation_jobs_certified_total {self.jobs_certified_total}",
                "# HELP automation_pipeline_runs_total Total DAG pipeline runs by outcome",
                "# TYPE automation_pipeline_runs_total counter",
            ]
            for outcome, val in sorted(self._pipeline_runs_total.items()):
                lines.append(f'automation_pipeline_runs_total{{outcome="{outcome}"}} {val}')

            lines.extend(
                [
                    "# HELP automation_stage_executions_total Pipeline DAG stage executions by outcome",
                    "# TYPE automation_stage_executions_total counter",
                ]
            )
            for (stage, status), val in sorted(self._stage_exec_total.items()):
                lines.append(f'automation_stage_executions_total{{stage="{stage}",status="{status}"}} {val}')

            lines.extend(
                [
                    "# HELP automation_stage_cost_usd_total Accumulated estimated USD cost per stage",
                    "# TYPE automation_stage_cost_usd_total counter",
                ]
            )
            for stage, val in sorted(self._stage_cost_usd_total.items()):
                lines.append(f'automation_stage_cost_usd_total{{stage="{stage}"}} {val:.8f}')

            lines.extend(
                [
                    "# HELP automation_stage_units_total Accumulated processed units (tokens, assets, seconds) per stage",
                    "# TYPE automation_stage_units_total counter",
                ]
            )
            for (stage, unit), val in sorted(self._stage_units_total.items()):
                lines.append(f'automation_stage_units_total{{stage="{stage}",unit="{unit}"}} {val:.3f}')

            lines.extend(
                [
                    "# HELP automation_stage_duration_ms Wall-clock stage execution latency in milliseconds",
                    "# TYPE automation_stage_duration_ms histogram",
                ]
            )
            for stage in sorted(self._hist_buckets):
                buckets = self._hist_buckets[stage]
                for idx, bound in enumerate(self._buckets):
                    lines.append(f'automation_stage_duration_ms_bucket{{le="{bound}",stage="{stage}"}} {buckets[idx]}')
                lines.append(f'automation_stage_duration_ms_bucket{{le="+Inf",stage="{stage}"}} {buckets[-1]}')
                lines.append(f'automation_stage_duration_ms_sum{{stage="{stage}"}} {self._hist_sum[stage]:.3f}')
                lines.append(f'automation_stage_duration_ms_count{{stage="{stage}"}} {self._hist_count[stage]}')

            lines.append("")
            return "\n".join(lines)


def build_run_manifest(
    *,
    job_id: str,
    topic: str,
    mode: str,
    niche: str,
    status: str,
    resumed: bool,
    attempt_count: int,
    started_at: str,
    completed_at: str,
    executed_ms: float,
    stage_entries: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assembles the canonical structured JSON run manifest across all DAG stages."""
    cumulative_ms = round(sum(float(s.get("latency_ms", 0.0)) for s in stage_entries), 3)
    total_cost_usd = round(sum(float(s.get("estimated_cost_usd", 0.0)) for s in stage_entries), 8)
    total_tokens = sum(
        int((s.get("counts") or {}).get("input_tokens", 0)) + int((s.get("counts") or {}).get("output_tokens", 0))
        for s in stage_entries
    )
    total_assets = sum(int((s.get("counts") or {}).get("assets", 0)) for s in stage_entries)
    stages_executed = sum(1 for s in stage_entries if s.get("source") == "executed" and s.get("status") == "COMPLETED")
    stages_cached = sum(1 for s in stage_entries if s.get("source") == "checkpoint")
    stages_failed = sum(1 for s in stage_entries if s.get("status") == "FAILED")

    return {
        "manifest_version": "1.0",
        "job_id": job_id,
        "topic": topic,
        "mode": mode,
        "niche": niche,
        "status": status,
        "resumed": resumed,
        "attempt_count": attempt_count,
        "started_at": started_at,
        "completed_at": completed_at,
        "totals": {
            "wall_clock_ms": cumulative_ms,
            "executed_ms": round(float(executed_ms), 3),
            "estimated_cost_usd": total_cost_usd,
            "total_tokens": total_tokens,
            "total_assets": total_assets,
            "stages_executed": stages_executed,
            "stages_cached": stages_cached,
            "stages_failed": stages_failed,
        },
        "stages": {s["stage"]: s for s in stage_entries},
    }


def format_manifest_table(manifest: Mapping[str, Any]) -> str:
    """Formats a structured run manifest into an inspection table for logs and reports."""
    header = "| Stage | Order | Source | Status | Latency (ms) | Tokens | Assets | Audio (s) | Est. Cost (USD) |"
    sep = "| --- | ---: | --- | --- | ---: | ---: | ---: | ---: | ---: |"
    rows = [header, sep]
    stages_map = manifest.get("stages") or {}
    ordered = sorted(stages_map.values(), key=lambda s: int(s.get("order", 0)))
    for st in ordered:
        c = st.get("counts") or {}
        tok = int(c.get("input_tokens", 0)) + int(c.get("output_tokens", 0))
        assets = int(c.get("assets", 0))
        secs = float(c.get("video_seconds", 0.0) or c.get("audio_seconds", 0.0))
        rows.append(
            f"| {st.get('stage')} | {st.get('order')} | {st.get('source')} | {st.get('status')} "
            f"| {float(st.get('latency_ms', 0.0)):.2f} | {tok} | {assets} | {secs:.1f} "
            f"| ${float(st.get('estimated_cost_usd', 0.0)):.6f} |"
        )
    tot = manifest.get("totals") or {}
    rows.append(
        f"| **TOTAL** | - | {'resumed' if manifest.get('resumed') else 'fresh'} | {manifest.get('status')} "
        f"| {float(tot.get('wall_clock_ms', 0.0)):.2f} | {int(tot.get('total_tokens', 0))} "
        f"| {int(tot.get('total_assets', 0))} | - | ${float(tot.get('estimated_cost_usd', 0.0)):.6f} |"
    )
    return "\n".join(rows)
