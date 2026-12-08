"""Unit tests for Gen-2 upgrades: LLM Router, Quota Planner, Self-Trainer & Strict Auditor."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from story_pipeline import quota_planner, self_trainer
from story_pipeline.llm_router import extract_json_object
from story_pipeline.strict_auditor_v2 import AuditFailure, gate1_script_structure
from story_pipeline.telegram_notifier import PipelineRunTracker, _humanize_reason
from generate_tokens import _load_normalized_client_config


class Gen2UpgradeTests(unittest.TestCase):
    def test_extract_json_strips_think_and_fences(self) -> None:
        raw = "<think>reasoning step</think>\n```json\n{\"topic\": \"Test Topic\", \"score\": 8.5}\n```"
        parsed = extract_json_object(raw)
        self.assertEqual(parsed["topic"], "Test Topic")
        self.assertEqual(parsed["score"], 8.5)

    def test_quota_planner_respects_daily_cap_and_comment_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orig_file = quota_planner.QUOTA_STATE_FILE
            quota_planner.QUOTA_STATE_FILE = pathlib.Path(tmp) / "quota_state.json"
            try:
                state = quota_planner._default_state()
                state["youtube_daily_quota_limit"] = 10000
                state["youtube_daily_max_uploads_cap"] = 10
                state["youtube_uploads_today"] = 5
                state["youtube_units_today"] = 8350  # 1,650 remaining -> enough for 6th insert+thumb without comment
                quota_planner.save_quota_state(state)

                ok, _reason, allow_comment = quota_planner.can_upload_youtube_today()
                self.assertTrue(ok)
                self.assertFalse(allow_comment)

                quota_planner.record_youtube_upload(used_thumbnail=True, used_comment=False)
                ok2, _r2, _ = quota_planner.can_upload_youtube_today()
                self.assertFalse(ok2)
            finally:
                quota_planner.QUOTA_STATE_FILE = orig_file

    def test_self_trainer_learns_from_rejections_and_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orig_cal = self_trainer.CALIBRATION_FILE
            orig_rules = self_trainer.LEARNED_RULES_FILE
            orig_scores = self_trainer.EPISODE_SCORES_FILE
            self_trainer.CALIBRATION_FILE = pathlib.Path(tmp) / "cal.json"
            self_trainer.LEARNED_RULES_FILE = pathlib.Path(tmp) / "rules.json"
            self_trainer.EPISODE_SCORES_FILE = pathlib.Path(tmp) / "scores.jsonl"
            try:
                res = self_trainer.learn_from_rejection("Gate2", "Scene 1 lacks hook power")
                self.assertIsNotNone(res["learned_rule"])
                self_trainer.record_episode_outcome(
                    episode_num=99,
                    topic="What if oceans froze instantly?",
                    llm_score=8.7,
                    audit_verdict="PASS",
                    gates={"script": "PASS"},
                    video_stats={"i2v": 5},
                )
                ctx = self_trainer.get_prompt_training_context()
                self.assertIn("What if oceans froze instantly?", ctx)
            finally:
                self_trainer.CALIBRATION_FILE = orig_cal
                self_trainer.LEARNED_RULES_FILE = orig_rules
                self_trainer.EPISODE_SCORES_FILE = orig_scores

    def test_gate1_rejects_duplicate_lines_or_watermarks(self) -> None:
        bad_script = {
            "top_hook_banner": "TEST BANNER HOOK",
            "character_dna": "Astronaut in glossy white spacesuit with amber visor.",
            "visual_anchor": "Deep cosmic void with icy blue starlight.",
            "scenes": [
                {
                    "scene_number": i,
                    "narration": "What if gravity vanished for five seconds right now and everything lifted off the Earth surface?" if i != 2 else "Same narration line repeated carefully here.",
                    "video_prompt": "24mm anamorphic shot astronaut floating forward watermark logo in corner 8k" if i == 1 else "24mm anamorphic shot astronaut floating forward through dark space cosmos 8k render",
                }
                for i in range(1, 6)
            ],
        }
        with self.assertRaises(AuditFailure):
            gate1_script_structure(bad_script)

    def test_telegram_run_tracker_compact_mobile_report(self) -> None:
        tracker = PipelineRunTracker()
        tracker.set_topic("Why deep-sea vents glow before sunrise", 99)
        tracker.record_stage_model("Topic", "News + NVIDIA (nemotron-3.5-lightning)", is_backup=False, retries=0)
        tracker.record_stage_model("Script", "Gemini (gemini-3.5-flash)", is_backup=True, retries=2)
        tracker.record_stage_model("Critic", "NVIDIA (nemotron-3.5-super-vl)", is_backup=False, retries=0)
        tracker.record_model_failure("Pollinations Img", "HTTP Error 402: Payment Required")
        tracker.set_metrics(34.5, 18.2, "https://youtube.com/shorts/abc123XYZ")
        tracker.studio_link = "https://studio.youtube.com/video/abc123XYZ/edit"

        report = tracker.build_report()
        self.assertLess(len(report), 1000)
        self.assertIn("🔄 Backup", report)
        self.assertIn("(2 retries)", report)
        self.assertIn("https://youtube.com/shorts/abc123XYZ", report)
        self.assertIn("Paid tier required (402)", report)
        self.assertEqual(_humanize_reason("invalid_grant: Token has been expired or revoked"), "YouTube OAuth token expired")

    def test_generate_tokens_normalizes_web_redirect_uris(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "client_secrets.json"
            p.write_text(json.dumps({"web": {"client_id": "abc", "client_secret": "xyz"}}), encoding="utf-8")
            cfg, ctype = _load_normalized_client_config(str(p), port=8080)
            self.assertEqual(ctype, "web")
            self.assertEqual(cfg["web"]["redirect_uris"], ["http://localhost:8080/"])


if __name__ == "__main__":
    unittest.main()
