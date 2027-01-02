"""Crash-resume DAG checkpointing, SHA-256 verification & Prometheus telemetry tests."""

from __future__ import annotations

import importlib.util
import pathlib
import tempfile
import unittest

from fastapi.testclient import TestClient

from app.api import create_control_app
from app.config import load_settings
from app.dag_runner import (
    DagPipelineRunner,
    StageExecutionError,
    StageExecutionResult,
    StageProviders,
    plan_deterministic_episode,
)
from app.storage import SqliteJobStorage
from app.telemetry import DAG_STAGES, compute_canonical_sha256, format_manifest_table


def _build_mocked_providers(
    calls: dict[str, int],
    *,
    crash_on_assets_attempt: int | None = 1,
) -> StageProviders:
    def script_stage(stage_input: dict) -> StageExecutionResult:
        calls["script"] += 1
        plan = plan_deterministic_episode(
            topic=str(stage_input["topic"]),
            niche=str(stage_input.get("niche") or "science-curiosity"),
            target_duration_sec=int(stage_input.get("target_duration_sec") or 48),
        )
        return StageExecutionResult(
            output=plan,
            counts={"input_tokens": 420, "output_tokens": 195},
        )

    def storyboard_stage(stage_input: dict) -> StageExecutionResult:
        calls["storyboard"] += 1
        beats = list(stage_input["beats"])
        scenes = [
            {
                "scene_number": idx + 1,
                "beat": beat,
                "camera": "slow_push_in",
                "visual_prompt": f"Mock cinematic vertical panel {idx + 1}: {stage_input['topic']}",
            }
            for idx, beat in enumerate(beats)
        ]
        return StageExecutionResult(
            output={"scenes": scenes, "scene_count": len(scenes)},
            counts={"input_tokens": 210, "output_tokens": 240},
        )

    def assets_stage(stage_input: dict) -> StageExecutionResult:
        calls["assets"] += 1
        if crash_on_assets_attempt is not None and calls["assets"] == crash_on_assets_attempt:
            raise TimeoutError("Simulated Stage 3 asset generation timeout from FLUX provider")
        assets = [
            {
                "scene_number": s["scene_number"],
                "width": 1080,
                "height": 1920,
                "sha256": compute_canonical_sha256(s)[:16],
                "path": f"generated/scene_{s['scene_number']}.jpg",
            }
            for s in stage_input["scenes"]
        ]
        return StageExecutionResult(
            output={"assets": assets, "asset_count": len(assets)},
            counts={"assets": len(assets)},
        )

    def tts_stage(stage_input: dict) -> StageExecutionResult:
        calls["tts"] += 1
        beats = list(stage_input["beats"])
        segs = [{"beat_number": i + 1, "duration_sec": 7.6, "words": len(b.split())} for i, b in enumerate(beats)]
        return StageExecutionResult(
            output={"audio_segments": segs, "total_duration_sec": 38.0, "word_timings_count": sum(s["words"] for s in segs)},
            counts={"audio_chars": 640, "audio_seconds": 38.0},
        )

    def render_stage(stage_input: dict) -> StageExecutionResult:
        calls["render"] += 1
        return StageExecutionResult(
            output={
                "output_path": "out/mock_resumed_short.mp4",
                "resolution": "1080x1920",
                "duration_sec": 38.0,
                "lufs": -14.0,
                "size_bytes": 10_640_000,
                "dry_run_guard": True,
            },
            counts={"video_seconds": 38.0},
        )

    return StageProviders(
        script=script_stage,
        storyboard=storyboard_stage,
        assets=assets_stage,
        tts=tts_stage,
        render=render_stage,
    )


class DagCheckpointingAndTelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(pathlib.Path(self._tmp.name) / "dag_resume_test.db")
        self.settings = load_settings(
            {
                "APP_ENV": "test",
                "AUTOMATION_JWT_SECRET": "dag_checkpoint_test_secret_min_32_characters",
                "AUTOMATION_SQLITE_PATH": self.db_path,
                "ALLOWED_ORIGINS": "http://127.0.0.1:8084",
            }
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_stage3_crash_resume_checkpoints_manifest_and_prometheus_metrics(self) -> None:
        calls = {stage: 0 for stage in DAG_STAGES}
        providers = _build_mocked_providers(calls, crash_on_assets_attempt=1)
        storage = SqliteJobStorage(self.settings.sqlite_path)
        storage.migrate()
        self.assertEqual(storage.journal_mode(), "wal")

        client = TestClient(create_control_app(self.settings, storage, providers=providers))
        try:
            reg = client.post(
                "/api/auth/register",
                json={"email": "dag.ops@example.com", "password": "StrongPassword!1", "full_name": "DAG Operator"},
            )
            self.assertEqual(reg.status_code, 201)
            headers = {"Authorization": f"Bearer {reg.json()['token']}"}

            created = client.post(
                "/api/jobs",
                headers=headers,
                json={"topic": "Why Deep Ocean Trenches Glow Faintly Bioluminescent", "mode": "dry-run", "target_duration_sec": 45},
            )
            self.assertEqual(created.status_code, 201)
            job_id = created.json()["job"]["id"]

            # Attempt 1: Deterministic crash at Stage 3 (assets)
            first_run = client.post(f"/api/jobs/{job_id}/run", headers=headers)
            self.assertEqual(first_run.status_code, 500)
            fail_body = first_run.json()
            self.assertEqual(fail_body["failed_stage"], "assets")
            self.assertEqual(fail_body["manifest"]["status"], "FAILED")
            self.assertEqual(calls, {"script": 1, "storyboard": 1, "assets": 1, "tts": 0, "render": 0})

            ckpts_mid = client.get(f"/api/jobs/{job_id}/checkpoints", headers=headers).json()["checkpoints"]
            by_stage_mid = {c["stage_name"]: c for c in ckpts_mid}
            self.assertEqual(by_stage_mid["script"]["status"], "COMPLETED")
            self.assertEqual(by_stage_mid["storyboard"]["status"], "COMPLETED")
            self.assertEqual(by_stage_mid["assets"]["status"], "FAILED")
            self.assertEqual(len(by_stage_mid["script"]["input_sha256"]), 64)
            self.assertEqual(len(by_stage_mid["script"]["output_sha256"]), 64)
            self.assertIsNone(by_stage_mid["assets"]["output_sha256"])

            # Attempt 2: Resume same job_id -> Stages 1-2 MUST load from checkpoint; Stages 3-5 complete cleanly
            resumed = client.post(f"/api/jobs/{job_id}/resume", headers=headers)
            self.assertEqual(resumed.status_code, 200, resumed.text)
            resumed_body = resumed.json()
            self.assertTrue(resumed_body["resumed"])
            self.assertEqual(resumed_body["job"]["status"], "COMPLETED")

            # Assert exact stage execution counts: Stages 1 & 2 ran ONCE total!
            self.assertEqual(calls, {"script": 1, "storyboard": 1, "assets": 2, "tts": 1, "render": 1})

            manifest_resp = client.get(f"/api/jobs/{job_id}/manifest", headers=headers)
            self.assertEqual(manifest_resp.status_code, 200)
            manifest = manifest_resp.json()["manifest"]
            self.assertEqual(manifest["job_id"], job_id)
            self.assertEqual(manifest["status"], "COMPLETED")
            self.assertTrue(manifest["resumed"])
            self.assertEqual(manifest["attempt_count"], 2)

            totals = manifest["totals"]
            self.assertEqual(totals["stages_cached"], 2)
            self.assertEqual(totals["stages_executed"], 3)
            self.assertEqual(totals["stages_failed"], 0)
            self.assertEqual(totals["total_tokens"], 420 + 195 + 210 + 240)
            self.assertEqual(totals["total_assets"], 5)
            self.assertGreater(totals["wall_clock_ms"], 0.0)
            self.assertGreater(totals["estimated_cost_usd"], 0.0)

            stages = manifest["stages"]
            self.assertEqual(stages["script"]["source"], "checkpoint")
            self.assertEqual(stages["storyboard"]["source"], "checkpoint")
            self.assertEqual(stages["assets"]["source"], "executed")
            self.assertEqual(stages["assets"]["attempt"], 2)
            self.assertEqual(stages["tts"]["source"], "executed")
            self.assertEqual(stages["render"]["source"], "executed")
            for stage_name in DAG_STAGES:
                self.assertEqual(stages[stage_name]["status"], "COMPLETED")
                self.assertGreaterEqual(stages[stage_name]["latency_ms"], 0.0)
                self.assertEqual(len(stages[stage_name]["input_sha256"]), 64)
                self.assertEqual(len(stages[stage_name]["output_sha256"]), 64)

            # Table formatter works cleanly on the manifest
            table_md = format_manifest_table(manifest)
            for s in DAG_STAGES:
                self.assertIn(f"| {s} |", table_md)

            # Assert Prometheus histograms and counters on /metrics
            metrics_text = client.get("/metrics").text
            self.assertIn("# TYPE automation_stage_duration_ms histogram", metrics_text)
            self.assertIn('automation_stage_duration_ms_count{stage="script"} 1', metrics_text)
            self.assertIn('automation_stage_duration_ms_count{stage="storyboard"} 1', metrics_text)
            self.assertIn('automation_stage_duration_ms_count{stage="assets"} 2', metrics_text)
            self.assertIn('automation_stage_duration_ms_count{stage="tts"} 1', metrics_text)
            self.assertIn('automation_stage_duration_ms_count{stage="render"} 1', metrics_text)
            self.assertIn('automation_stage_executions_total{stage="script",status="cached"} 1', metrics_text)
            self.assertIn('automation_stage_executions_total{stage="storyboard",status="cached"} 1', metrics_text)
            self.assertIn('automation_stage_executions_total{stage="assets",status="failed"} 1', metrics_text)
            self.assertIn('automation_stage_executions_total{stage="assets",status="executed"} 1', metrics_text)
            self.assertIn('automation_pipeline_runs_total{outcome="failed"} 1', metrics_text)
            self.assertIn('automation_pipeline_runs_total{outcome="resumed_completed"} 1', metrics_text)
            self.assertIn("automation_stage_cost_usd_total{stage=\"assets\"} 0.06000000", metrics_text)

            if importlib.util.find_spec("prometheus_client") is not None:
                from prometheus_client.parser import text_string_to_metric_families

                families = {f.name: f for f in text_string_to_metric_families(metrics_text)}
                self.assertIn("automation_stage_duration_ms", families)
                self.assertEqual(families["automation_stage_duration_ms"].type, "histogram")
                self.assertIn("automation_stage_cost_usd", families)  # _total stripped by prometheus_client
                self.assertIn("automation_stage_executions", families)
        finally:
            storage.close()

    def test_sqlite_wal_cold_restart_and_sha256_invalidation_and_tenant_isolation(self) -> None:
        calls1 = {stage: 0 for stage in DAG_STAGES}
        storage1 = SqliteJobStorage(self.settings.sqlite_path)
        storage1.migrate()
        user1 = storage1.create_user("owner@example.com", "Owner", "hash")
        user2 = storage1.create_user("other@example.com", "Other", "hash")
        plan = plan_deterministic_episode("Why Bridges Use Parabolic Cables Under Heavy Loads", "engineering", 48)
        job = storage1.create_job(
            user_id=user1.id,
            topic="Why Bridges Use Parabolic Cables Under Heavy Loads",
            mode="dry-run",
            status="CERTIFIED_READY",
            hook=str(plan["hook"]),
            word_count=int(plan["word_count"]),
            audit_passed=True,
            result=plan,
        )
        runner1 = DagPipelineRunner(storage=storage1, providers=_build_mocked_providers(calls1, crash_on_assets_attempt=1))
        with self.assertRaises(StageExecutionError):
            runner1.run_job(job.id, user1.id)
        storage1.close()

        # Re-open SQLite WAL database in a brand new storage/runner instance (simulating process restart)
        calls2 = {stage: 0 for stage in DAG_STAGES}
        storage2 = SqliteJobStorage(self.settings.sqlite_path)
        runner2 = DagPipelineRunner(storage=storage2, providers=_build_mocked_providers(calls2, crash_on_assets_attempt=None))
        try:
            manifest = runner2.run_job(job.id, user1.id)
            self.assertEqual(manifest["status"], "COMPLETED")
            # Stages 1 & 2 NEVER ran on the new runner instance!
            self.assertEqual(calls2, {"script": 0, "storyboard": 0, "assets": 1, "tts": 1, "render": 1})

            # Now simulate upstream parameter change -> input_sha256 changes for script -> invalidates downstream stages
            updated_res = dict(storage2.get_job(job.id, user1.id).result)
            updated_res["target_duration_sec"] = 52
            storage2.update_job_execution(job.id, user1.id, status="COMPLETED", result=updated_res)
            calls3 = {stage: 0 for stage in DAG_STAGES}
            runner3 = DagPipelineRunner(storage=storage2, providers=_build_mocked_providers(calls3, crash_on_assets_attempt=None))
            manifest3 = runner3.run_job(job.id, user1.id)
            self.assertEqual(manifest3["status"], "COMPLETED")
            self.assertEqual(calls3, {"script": 1, "storyboard": 1, "assets": 1, "tts": 1, "render": 1})

            # Tenant isolation on DAG endpoints
            client2 = TestClient(create_control_app(self.settings, storage2))
            from app.security import issue_jwt

            tok2 = issue_jwt(user2.id, user2.email, self.settings.jwt_signing_key)
            h2 = {"Authorization": f"Bearer {tok2}"}
            self.assertEqual(client2.post(f"/api/jobs/{job.id}/run", headers=h2).status_code, 404)
            self.assertEqual(client2.post(f"/api/jobs/{job.id}/resume", headers=h2).status_code, 404)
            self.assertEqual(client2.get(f"/api/jobs/{job.id}/checkpoints", headers=h2).status_code, 404)
            self.assertEqual(client2.get(f"/api/jobs/{job.id}/manifest", headers=h2).status_code, 404)
        finally:
            storage2.close()


if __name__ == "__main__":
    unittest.main()
