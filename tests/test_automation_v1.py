"""Automated unit & integration tests for Automation Pipeline Control Plane & Quality Gates V1."""

from __future__ import annotations

import ast
import pathlib
import tempfile
import unittest

from fastapi.testclient import TestClient

from app.api import create_control_app, plan_deterministic_episode
from app.config import load_settings
from app.storage import SqliteJobStorage
from story_pipeline.structured_log import log_recoverable_error


class AutomationV1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(pathlib.Path(self._tmp.name) / "automation_test.db")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_production_env_requires_jwt_secret(self) -> None:
        with self.assertRaises(RuntimeError):
            load_settings({"APP_ENV": "production", "AUTOMATION_JWT_SECRET": "too_short"})

    def test_zero_swallowed_exceptions_in_codebase(self) -> None:
        root = pathlib.Path(__file__).resolve().parent.parent
        offenders: list[str] = []
        for py_file in sorted(root.rglob("*.py")):
            if any(part in {".git", ".venv", "venv", "node_modules"} for part in py_file.parts):
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler):
                    if len(node.body) == 1 and isinstance(node.body[0], (ast.Pass, ast.Continue)):
                        offenders.append(f"{py_file.relative_to(root)}:{node.lineno}")
        self.assertEqual(offenders, [], f"Silent except handlers remain: {offenders}")

    def test_deterministic_episode_planner_and_structured_log_helper(self) -> None:
        plan = plan_deterministic_episode("Why Neutron Stars Spin 700 Times a Second", "astrophysics", 54)
        self.assertTrue(plan["audit_passed"])
        self.assertGreaterEqual(plan["word_count"], 45)
        self.assertIn("Did you know", str(plan["hook"]))
        # Should emit structured warning without raising
        log_recoverable_error("unit-test", RuntimeError("simulated recoverable error"))

    def test_control_plane_auth_job_queue_isolation_and_metrics(self) -> None:
        settings = load_settings(
            {
                "APP_ENV": "test",
                "AUTOMATION_JWT_SECRET": "test_automation_jwt_secret_minimum_32_chars",
                "AUTOMATION_SQLITE_PATH": self.db_path,
                "ALLOWED_ORIGINS": "https://studio.automation.example",
            }
        )
        storage = SqliteJobStorage(settings.sqlite_path)
        storage.migrate()
        client = TestClient(create_control_app(settings, storage))
        try:
            self.assertEqual(client.get("/healthz").status_code, 200)
            self.assertEqual(client.get("/readyz").status_code, 200)
            self.assertEqual(client.get("/api/jobs").status_code, 401)

            r1 = client.post(
                "/api/auth/register",
                json={"email": "ops1@example.com", "password": "StrongPassword!1", "full_name": "Ops One"},
            )
            self.assertEqual(r1.status_code, 201)
            tok1 = r1.json()["token"]

            r2 = client.post(
                "/api/auth/register",
                json={"email": "ops2@example.com", "password": "StrongPassword!2", "full_name": "Ops Two"},
            )
            self.assertEqual(r2.status_code, 201)
            tok2 = r2.json()["token"]

            created = client.post(
                "/api/jobs",
                headers={"Authorization": f"Bearer {tok1}"},
                json={"topic": "How Deep Ocean Hydrothermal Vents Sustain Life", "mode": "dry-run", "target_duration_sec": 55},
            )
            self.assertEqual(created.status_code, 201)
            job = created.json()["job"]
            self.assertEqual(job["status"], "CERTIFIED_READY")

            # Tenant isolation check
            self.assertEqual(client.get("/api/jobs", headers={"Authorization": f"Bearer {tok2}"}).json()["jobs"], [])
            self.assertEqual(client.delete(f"/api/jobs/{job['id']}", headers={"Authorization": f"Bearer {tok2}"}).status_code, 404)
            self.assertEqual(client.delete(f"/api/jobs/{job['id']}", headers={"Authorization": f"Bearer {tok1}"}).status_code, 200)

            metrics = client.get("/metrics").text
            self.assertIn("automation_jobs_certified_total 1", metrics)
        finally:
            storage.close()


if __name__ == "__main__":
    unittest.main()
