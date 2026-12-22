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
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            orig_file = quota_planner.QUOTA_STATE_FILE
            quota_planner.QUOTA_STATE_FILE = pathlib.Path(tmp) / "quota_state.json"
            try:
                state = quota_planner._default_state()
                state["youtube_daily_quota_limit"] = 10000
                state["youtube_daily_max_uploads_cap"] = 10
                state["youtube_uploads_today"] = 5
                state["youtube_units_today"] = 8350  # 1,650 remaining
                quota_planner.save_quota_state(state)

                # Default SKIP_CUSTOM_THUMBNAILS=true saves 50 units, leaving enough for pinned comment too
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("SKIP_CUSTOM_THUMBNAILS", None)
                    self.assertFalse(quota_planner.use_custom_thumbnails())
                    ok_default, _r_def, allow_comment_default = quota_planner.can_upload_youtube_today()
                    self.assertTrue(ok_default)
                    self.assertTrue(allow_comment_default)

                # With custom thumbnails enabled, 1,650 remaining covers insert (1600) + thumb (50) without comment
                with mock.patch.dict(os.environ, {"SKIP_CUSTOM_THUMBNAILS": "false"}):
                    self.assertTrue(quota_planner.use_custom_thumbnails())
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
        self.assertIn("<blockquote expandable>", report)
        self.assertIn("Nemotron-120B", report)
        self.assertIn("Gemini-3.5F", report)
        self.assertIn("LVL ", report)
        self.assertIn("Quest ", report)
        self.assertEqual(_humanize_reason("invalid_grant: Token has been expired or revoked"), "YouTube OAuth token expired")

    def test_telegram_dispatch_never_sends_video(self) -> None:
        from unittest.mock import patch
        from story_pipeline import telegram_notifier
        telegram_notifier.RUN_TRACKER.reset()
        telegram_notifier.RUN_TRACKER.set_topic("Deep sea bioluminescence", 101)
        telegram_notifier.RUN_TRACKER.set_metrics(33.0, 14.0, "https://youtube.com/shorts/xyz987")
        with tempfile.TemporaryDirectory() as tmp:
            dummy_mp4 = pathlib.Path(tmp) / "test.mp4"
            dummy_mp4.write_bytes(b"0" * 100)
            with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "chat"}), \
                 patch.object(telegram_notifier, "send_telegram_video") as mock_vid, \
                 patch.object(telegram_notifier, "send_telegram_photo") as mock_photo, \
                 patch.object(telegram_notifier, "send_telegram_message", return_value=True) as mock_msg:
                ok = telegram_notifier.send_unified_telegram_dispatch(video_path=dummy_mp4)
                self.assertTrue(ok)
                mock_vid.assert_not_called()
                mock_photo.assert_not_called()
                mock_msg.assert_called_once()

    def test_telegram_dispatch_sends_preview_when_unpublished_artifacts(self) -> None:
        from unittest.mock import patch
        from story_pipeline import telegram_notifier

        with tempfile.TemporaryDirectory() as tmp:
            small_mp4 = pathlib.Path(tmp) / "story_episode_102.mp4"
            small_mp4.write_bytes(b"0" * 2048)
            telegram_notifier.RUN_TRACKER.reset()
            telegram_notifier.RUN_TRACKER.set_topic("Saved artifact preview", 102)
            telegram_notifier.RUN_TRACKER.status = "QUOTA_EXCEEDED"
            telegram_notifier.RUN_TRACKER.set_metrics(34.0, 12.0, "Quota Exceeded (Saved in Artifacts)")

            with patch.dict("os.environ", {
                "TELEGRAM_BOT_TOKEN": "tok",
                "TELEGRAM_CHAT_ID": "chat",
                "GITHUB_RUN_ID": "998877",
                "GITHUB_REPOSITORY": "Chiru9030/Automation",
                "GITHUB_SERVER_URL": "https://github.com",
            }), patch.object(telegram_notifier, "send_telegram_video", return_value=True) as mock_vid, \
               patch.object(telegram_notifier, "send_telegram_photo") as mock_photo:
                ok = telegram_notifier.send_unified_telegram_dispatch(video_path=small_mp4)
                self.assertTrue(ok)
                mock_vid.assert_called_once()
                mock_photo.assert_not_called()
                sent_caption = mock_vid.call_args[0][1]
                self.assertIn("https://github.com/Chiru9030/Automation/actions/runs/998877", sent_caption)

            big_mp4 = pathlib.Path(tmp) / "story_episode_103.mp4"
            with open(big_mp4, "wb") as f:
                f.truncate(46_000_000)
            thumb = pathlib.Path(tmp) / "thumbnail_episode_103_C.jpg"
            thumb.write_bytes(b"jpgdata")
            telegram_notifier.RUN_TRACKER.reset()
            telegram_notifier.RUN_TRACKER.set_topic("Oversized artifact photo fallback", 103)
            telegram_notifier.RUN_TRACKER.status = "AUTH_REQUIRED"
            telegram_notifier.RUN_TRACKER.set_metrics(34.0, 46.0, "OAuth Refresh Needed")

            with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "chat"}), \
                 patch.object(telegram_notifier, "send_telegram_video") as mock_vid2, \
                 patch.object(telegram_notifier, "send_telegram_photo", return_value=True) as mock_photo2:
                ok2 = telegram_notifier.send_unified_telegram_dispatch(video_path=big_mp4)
                self.assertTrue(ok2)
                mock_vid2.assert_not_called()
                mock_photo2.assert_called_once()
                self.assertEqual(mock_photo2.call_args[0][0], thumb)

    def test_clip_words_strips_dangling_tails(self) -> None:
        from prompts.script_prompts import clip_clean_words
        clipped = clip_clean_words("Secret Inside Jupiter's Great Red Spot At Dawn", 25)
        self.assertEqual(clipped, "Secret Inside Jupiter")
        clipped_prep = clip_clean_words("Why Oceans Glow At Night During Storms", 22)
        self.assertEqual(clipped_prep, "Why Oceans Glow")
        runner_src = (pathlib.Path(__file__).resolve().parent.parent / "story_runner.py").read_text(encoding="utf-8")
        self.assertIn("clip_clean_words as _clip_words", runner_src)

    def test_topic_deduplication_catches_paraphrases(self) -> None:
        from story_pipeline.news_trend_engine import _is_topic_duplicate
        used = ["NASA Parker Probe Flies Inside Sun Outer Corona"]
        self.assertTrue(_is_topic_duplicate("How NASA Parker Probe Touched Sun Outer Corona", used))
        self.assertFalse(_is_topic_duplicate("Why Deep Ocean Trenches Glow Green", used))
        self.assertFalse(_is_topic_duplicate("NASA's Geminid meteors burn up at 122,000 km/h", used))

        # Real production paraphrases (Voyager 1 Ep #81 vs #82 and Geminid meteors)
        used_voyager = ["NASA fixed a 15-billion-mile probe by turning it off"]
        self.assertTrue(_is_topic_duplicate("How NASA Fixed Voyager 1 From 15 Billion Miles Away", used_voyager))
        used_meteors = ["How Geminid meteors burn up in Earth's atmosphere"]
        self.assertTrue(_is_topic_duplicate("NASA's Geminid meteors burn up at 122,000 km/h", used_meteors))

    def test_backlog_artifact_restore_downloads_missing_files(self) -> None:
        from unittest.mock import patch
        from story_pipeline.backlog_publisher import restore_backlog_artifacts

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = pathlib.Path(tmp) / "out"
            item = {
                "episode_num": 88,
                "video_path": str(out_dir / "story_episode_88.mp4"),
                "thumbnail_path": str(out_dir / "thumbnail_episode_88_C.jpg"),
                "run_id": "12345678",
                "artifact_mp4": "story-episode-mp4",
                "artifact_thumb": "story-thumbnail-jpg",
            }

            def _fake_run(cmd, **kwargs):
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / "story_episode_88.mp4").write_bytes(b"mp4")
                (out_dir / "thumbnail_episode_88_C.jpg").write_bytes(b"jpg")
                return None

            with patch("shutil.which", return_value="/usr/local/bin/gh"), \
                 patch("subprocess.run", side_effect=_fake_run) as mock_sub:
                vid_p, thumb_p = restore_backlog_artifacts(item, out_dir)
                self.assertTrue(vid_p.exists())
                self.assertTrue(thumb_p.exists())
                self.assertGreaterEqual(mock_sub.call_count, 1)

    def test_nasa_anchor_rejects_off_domain_moon_launchpad_footage(self) -> None:
        from story_pipeline.text_to_video_engine import _derive_anchor_tokens, _nasa_title_matches_anchor
        anchors = _derive_anchor_tokens("Solar Flare Plasma Torus")
        scene = {"episode_anchor_tokens": anchors, "search_query": "solar flare corona"}
        self.assertFalse(_nasa_title_matches_anchor("artemis ii sls launchpad lunar rollout", scene))
        self.assertTrue(_nasa_title_matches_anchor("sdo captures massive solar flare coronal ejection", scene))

    def test_openverse_hd_downloads_commercial_image(self) -> None:
        import io
        from unittest.mock import Mock, patch
        from PIL import Image
        from story_pipeline import hd_image_engine

        buf = io.BytesIO()
        Image.new("RGB", (1400, 900), color=(40, 90, 140)).save(buf, format="JPEG")
        img_bytes = buf.getvalue()

        api_resp = Mock(status_code=200)
        api_resp.json.return_value = {
            "results": [
                {
                    "id": "ov-test-1",
                    "url": "https://example.com/observatory.jpg",
                    "width": 1400,
                    "height": 900,
                    "license": "cc0",
                    "title": "Deep sky telescope dome",
                }
            ]
        }
        img_resp = Mock(status_code=200, content=img_bytes)

        with tempfile.TemporaryDirectory() as tmp:
            out_img = pathlib.Path(tmp) / "ov.jpg"
            hd_image_engine._USED_OPENVERSE_IDS.clear()
            with patch("requests.get", side_effect=[api_resp, img_resp]):
                ok = hd_image_engine.generate_openverse_hd("observatory dome stars", out_img, search_query="observatory stars")
                self.assertTrue(ok)
                self.assertTrue(out_img.exists())
                with Image.open(out_img) as im:
                    self.assertEqual(im.size, (1080, 1920))

    def test_generate_tokens_and_subtitle_banner_pill(self) -> None:
        tok_src = (pathlib.Path(__file__).resolve().parent.parent / "generate_tokens.py").read_text(encoding="utf-8")
        self.assertIn("youtube.force-ssl", tok_src)
        self.assertIn("yt-analytics.readonly", tok_src)
        fast_src = (pathlib.Path(__file__).resolve().parent.parent / "story_pipeline" / "fast_video_engine.py").read_text(encoding="utf-8")
        self.assertIn("setpts=PTS-STARTPTS", fast_src)
        self.assertIn("silenceremove", fast_src)
        self.assertIn("apad=pad_dur=0.22", fast_src)
        self.assertIn("tpad=stop_mode=clone:stop_duration=0.22", fast_src)
        hud_src = (pathlib.Path(__file__).resolve().parent.parent / "story_pipeline" / "hud_overlay_engine.py").read_text(encoding="utf-8")
        self.assertNotIn("Style: ProgressBar", hud_src)
        sub_src = (pathlib.Path(__file__).resolve().parent.parent / "story_pipeline" / "kinetic_subtitle_engine.py").read_text(encoding="utf-8")
        self.assertIn("TopHookBanner,Anton,56,&H0000E5FF,&H00FFFFFF,&H55080A12", sub_src)

    def test_broll_vision_rejects_mismatched_cells_clip(self) -> None:
        from unittest import mock
        from story_pipeline import strict_auditor_v2 as sa2
        from story_pipeline import text_to_video_engine as t2v

        with tempfile.TemporaryDirectory() as tmp:
            frame = pathlib.Path(tmp) / "mid.jpg"
            frame.write_bytes(b"img")
            with mock.patch.object(
                sa2,
                "route_vision_json_audit",
                return_value=({"subject_match": False, "verdict": "FAIL", "score": 2.5, "issue": "Biological cells instead of silicon wafer"}, "NIM Vision"),
            ):
                ok, reason = sa2.audit_broll_frame_vision(frame, expected_subject="silicon wafer microchip circuit", source_tag="Wikimedia Video")
                self.assertFalse(ok)
                self.assertIn("Biological cells", reason)

            raw = pathlib.Path(tmp) / "raw.mp4"
            out = pathlib.Path(tmp) / "out.mp4"
            raw.write_bytes(b"0" * 60_000)
            out.write_bytes(b"0" * 60_000)
            scene = {"search_query": "silicon wafer microchip", "narration": "Tiny silicon wafers computed math."}
            with mock.patch.object(t2v, "_verify_ai_motion", return_value=True), \
                 mock.patch.object(t2v, "_normalize_and_extend_to_duration", return_value=True), \
                 mock.patch.object(t2v, "_audit_broll_clip_vision", return_value=False):
                self.assertFalse(t2v._save_and_validate_ai_clip(raw, out, 6.0, "Wikimedia Video", scene=scene))
                self.assertFalse(out.exists())

    def test_subtitles_enforce_strictly_non_overlapping_timings(self) -> None:
        from story_pipeline.kinetic_subtitle_engine import compile_kinetic_subtitles, _parse_ass_sec
        with tempfile.TemporaryDirectory() as tmp:
            ass_p = pathlib.Path(tmp) / "subtitles.ass"
            beats = [
                {
                    "duration_in_frames": 60,
                    "words": [
                        {"word": "Inside", "start_frame": 0, "end_frame": 15},
                        {"word": "modern", "start_frame": 15, "end_frame": 30},
                        {"word": "business", "start_frame": 30, "end_frame": 45},
                        {"word": "computing", "start_frame": 45, "end_frame": 59},
                    ],
                },
                {
                    "duration_in_frames": 60,
                    "words": [
                        {"word": "era", "start_frame": 0, "end_frame": 18},
                        {"word": "changed", "start_frame": 18, "end_frame": 36},
                    ],
                },
            ]
            compile_kinetic_subtitles(beats, ass_p, episode_num=76, top_hook_banner="HOW ONE TINY CHIP WORKED")
            cues = []
            for ln in ass_p.read_text(encoding="utf-8").splitlines():
                if ln.startswith("Dialogue:") and ",KineticSub," in ln:
                    cols = ln.split(",", 9)
                    cues.append((_parse_ass_sec(cols[1]), _parse_ass_sec(cols[2]), cols[9]))
            self.assertGreaterEqual(len(cues), 5)
            for idx in range(1, len(cues)):
                prev_st, prev_en, _ = cues[idx - 1]
                cur_st, cur_en, _ = cues[idx]
                self.assertGreater(prev_en, prev_st)
                self.assertGreater(cur_en, cur_st)
                self.assertLessEqual(round(prev_en, 2), round(cur_st - 0.02 + 1e-6, 2))

    def test_tts_normalizer_consistent_chip_numbers_and_alignment(self) -> None:
        from story_pipeline.neural_audio_engine import (
            collect_episode_chip_tokens,
            normalize_text_for_tts,
            _align_word_boundaries_to_display,
        )
        beats = [
            {"narration": "In 1981 the Intel 8087 chip changed math."},
            {"narration": "Inside 8087's silicon die ran an H100 predecessor."},
        ]
        chips = collect_episode_chip_tokens(beats)
        self.assertIn("8087", chips)
        self.assertNotIn("1981", chips)

        sp1, map1 = normalize_text_for_tts(beats[0]["narration"], chip_tokens=chips)
        sp2, map2 = normalize_text_for_tts(beats[1]["narration"], chip_tokens=chips)
        self.assertIn("1981", sp1)
        self.assertIn("eighty eighty seven", sp1)
        self.assertIn("eighty eighty seven's", sp2)
        self.assertIn("H one hundred", sp2)

        raw = []
        t = 0.0
        for sw in sp1.split():
            raw.append({"word": sw, "start_sec": t, "end_sec": t + 0.2})
            t += 0.2
        aligned = _align_word_boundaries_to_display(raw, map1, dur_sec=t)
        self.assertEqual([w["word"] for w in aligned], beats[0]["narration"].split())
        chip_word = next(w for w in aligned if w["word"] == "8087")
        self.assertAlmostEqual(chip_word["end_sec"] - chip_word["start_sec"], 0.6, places=2)

    def test_cloudflare_flux_primary_and_cohesive_style(self) -> None:
        import base64
        import io
        from unittest.mock import patch
        from PIL import Image
        from prompts.script_prompts import COHESIVE_FILM_SUFFIX
        from story_pipeline import hd_image_engine

        enriched = hd_image_engine.enrich_prompt("A spacecraft drifting past Saturn's rings")
        self.assertIn("ARRI Alexa", enriched)
        self.assertIn(COHESIVE_FILM_SUFFIX, enriched)

        buf = io.BytesIO()
        Image.new("RGB", (1024, 1024), color=(30, 80, 130)).save(buf, format="JPEG")
        fake_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        class _FakeResp:
            status = 200
            headers = {"Content-Type": "application/json"}
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return json.dumps({"result": {"image": fake_b64}, "success": True}).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "cf_flux.jpg"
            hd_image_engine._CF_FLUX_ACTIVE = True
            with patch.dict("os.environ", {"CF_ACCOUNT_ID": "acc123", "CF_API_TOKEN": "tok456"}), \
                 patch("urllib.request.urlopen", return_value=_FakeResp()), \
                 patch.object(hd_image_engine, "generate_unsplash_hd") as mock_un, \
                 patch.object(hd_image_engine, "generate_openverse_hd") as mock_ov:
                res = hd_image_engine.generate_hd_image("Saturn ring dust waves", out, beat_num=1, search_query="saturn rings")
                self.assertEqual(res, out)
                self.assertTrue(out.exists())
                with Image.open(out) as im:
                    self.assertEqual(im.size, (1080, 1920))
                mock_un.assert_not_called()
                mock_ov.assert_not_called()

    def test_hook_first_video_reserves_ai_for_scene_1_only(self) -> None:
        from unittest.mock import patch
        from story_pipeline import text_to_video_engine as t2v

        seen_calls: list[tuple[int, bool]] = []

        def _fake_gen(scene, output_path, img_path=None, prefer_ai_video=True, video_mode="i2v", extra_handle_sec=0.0):
            bn = scene.get("beat_number", scene.get("scene_number", 1))
            seen_calls.append((bn, bool(prefer_ai_video)))
            return output_path, ("i2v" if prefer_ai_video else "parallax")

        script = {
            "topic": "Inside Jupiter's Diamond Rain",
            "scenes": [{"beat_number": i, "search_query": "jupiter storm clouds"} for i in range(1, 6)],
        }
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(t2v, "generate_scene_video", side_effect=_fake_gen):
                _vmap, stats = t2v.generate_all_scene_videos(script, {}, pathlib.Path(tmp), prefer_ai_video=True)
        self.assertEqual(seen_calls, [(1, True), (2, False), (3, False), (4, False), (5, False)])
        self.assertEqual(stats["i2v"], 1)
        self.assertEqual(stats["parallax"], 4)

    def test_cinema_grade_micro_cuts_and_mobile_safe_zones(self) -> None:
        from story_pipeline.fast_video_engine import build_cinema_video_filter_graph, CINEMA_GRADE_FILTER
        from story_pipeline.kinetic_subtitle_engine import compile_kinetic_subtitles, verify_mobile_safe_zones

        scenes = [
            {"duration_in_frames": 210, "words": [{"word": "Fast.", "start_frame": 0, "end_frame": 84}, {"word": "Next", "start_frame": 85, "end_frame": 150}]},
            {"duration_in_frames": 180, "words": [{"word": "Hold", "start_frame": 0, "end_frame": 40}]},
            {"duration_in_frames": 105, "words": []},
        ]
        fg, micro_cuts = build_cinema_video_filter_graph(scenes, crossfade_sec=0.5)
        self.assertIn("crop=1000:1778:40:71", fg)
        self.assertIn(CINEMA_GRADE_FILTER, fg)
        self.assertIn("xfade=transition=fade:duration=0.5", fg)
        self.assertEqual(len(micro_cuts), 2)

        with tempfile.TemporaryDirectory() as tmp:
            ass_p = pathlib.Path(tmp) / "sub.ass"
            compile_kinetic_subtitles(
                [{"duration_in_frames": 90, "words": [{"word": "SAFE", "start_frame": 0, "end_frame": 25}, {"word": "ZONE", "start_frame": 26, "end_frame": 55}]}],
                ass_p,
                episode_num=80,
                top_hook_banner="MOBILE SAFE ZONE CHECK",
            )
            ok, issues = verify_mobile_safe_zones(ass_p)
            self.assertTrue(ok, f"Safe zone failed: {issues}")

    def test_youtube_analytics_parser_and_telegram_retention_line(self) -> None:
        from unittest.mock import patch
        from story_pipeline import self_trainer as st
        from story_pipeline.telegram_notifier import PipelineRunTracker

        with tempfile.TemporaryDirectory() as tmp:
            orig_rules = st.LEARNED_RULES_FILE
            orig_cal = st.CALIBRATION_FILE
            st.LEARNED_RULES_FILE = pathlib.Path(tmp) / "rules.json"
            st.CALIBRATION_FILE = pathlib.Path(tmp) / "cal.json"
            try:
                rows = [
                    ["vid_low", 400, 48.0, 14.0, 12],
                    ["vid_top", 12500, 89.0, 29.0, 620],
                    ["vid_mid", 3200, 79.0, 25.0, 140],
                ]
                meta = {
                    "vid_low": {"topic": "Slow intro history recap", "category": "History"},
                    "vid_top": {"topic": "Why Jupiter spins in 10 hours", "category": "Space Paradox"},
                    "vid_mid": {"topic": "Inside Intel 8087 math ROM", "category": "Tech"},
                }
                summary = st.analyze_youtube_analytics_rows(rows, metadata_by_id=meta)
                self.assertAlmostEqual(summary["avg_retention_pct"], 72.0, places=1)
                self.assertEqual(summary["best_video_id"], "vid_top")

                rules_block = st.get_analytics_rules_block(limit=3)
                self.assertIn("Why Jupiter spins in 10 hours", rules_block)
                self.assertIn("Avoid low-retention", rules_block)

                tracker = PipelineRunTracker()
                tracker.set_topic("Testing retention scorecard", 120)
                tracker.set_metrics(32.0, 12.0, "https://youtube.com/shorts/retTest1")
                report = tracker.build_report()
                self.assertIn("Last 48h Avg Retention: 72%", report)

                # Verify graceful skip when token lacks analytics scope
                tok_file = pathlib.Path(tmp) / "tok.json"
                tok_file.write_text("{}", encoding="utf-8")
                with patch.dict("sys.modules", {}), \
                     patch("story_pipeline.self_trainer.sync_youtube_analytics_feedback", wraps=st.sync_youtube_analytics_feedback):
                    self.assertIsNone(st.sync_youtube_analytics_feedback(token_path=pathlib.Path(tmp) / "missing.json"))
            finally:
                st.LEARNED_RULES_FILE = orig_rules
                st.CALIBRATION_FILE = orig_cal

    def test_cc0_sfx_stems_under_150kb_and_version_v250(self) -> None:
        from story_pipeline import neural_audio_engine as nae
        from story_pipeline import sfx_generator

        root = pathlib.Path(__file__).resolve().parent.parent
        for stem_name in ("impact_boom.wav", "whoosh.wav", "riser.wav"):
            p = sfx_generator.CC0_STEMS_DIR / stem_name
            self.assertTrue(p.exists(), f"Missing CC0 SFX stem: {p}")
            self.assertLess(p.stat().st_size, 153_600, f"Stem {stem_name} exceeds 150 KB")

        # Verify waveform alignment helper works identically with mock audio even without numpy timings
        fake_tim = []
        class _FakeTok:
            def phonemize(self, w, lang="en-us"):
                return w + "aa"
        words = nae._align_kokoro_words_to_audio(
            [0.0] * 480 + [0.4] * 24000 + [0.0] * 480,
            24000,
            "Tiny Intel microchip changed computing.",
            fake_tim,
            _FakeTok(),
        )
        self.assertEqual(len(words), 5)
        self.assertGreater(words[-1]["end_sec"], words[0]["start_sec"])

        wf_txt = (root / ".github" / "workflows" / "story_pipeline.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '53 23 * * *'", wf_txt)
        self.assertNotIn("cron: '0 15 * * *'", wf_txt)
        self.assertNotIn("cron: '17 2,10,18 * * *'", wf_txt)
        self.assertIn('SKIP_CUSTOM_THUMBNAILS: "true"', wf_txt)
        self.assertIn("~/.cache/kokoro", wf_txt)
        self.assertIn("CF_API_TOKEN", wf_txt)
        runner_txt = (root / "story_runner.py").read_text(encoding="utf-8")
        self.assertIn('PIPELINE_VERSION = "v3.4"', runner_txt)
        agents_txt = (root / "AGENTS.md").read_text(encoding="utf-8")
        readme_txt = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("v3.1", agents_txt)
        self.assertIn("v4.0", agents_txt)
        self.assertIn("Versioning & Release Policy", readme_txt)
        gitignore_txt = (root / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("cloudflare_cron/.wrangler/", gitignore_txt)

    def test_anton_kinetic_subtitles_and_safe_margin(self) -> None:
        from story_pipeline.kinetic_subtitle_engine import compile_kinetic_subtitles
        with tempfile.TemporaryDirectory() as tmp:
            ass_p = pathlib.Path(tmp) / "subtitles.ass"
            beats = [
                {
                    "duration_in_frames": 90,
                    "words": [
                        {"word": "83%", "start_frame": 2, "end_frame": 16},
                        {"word": "of", "start_frame": 17, "end_frame": 24},
                        {"word": "Steam", "start_frame": 25, "end_frame": 40},
                        {"word": "games", "start_frame": 41, "end_frame": 56},
                        {"word": "vanished", "start_frame": 57, "end_frame": 78},
                    ],
                }
            ]
            compile_kinetic_subtitles(beats, ass_p, episode_num=10, top_hook_banner="83% VANISHED ON STEAM")
            txt = ass_p.read_text(encoding="utf-8")
            self.assertIn("Style: KineticSub,Anton,", txt)
            self.assertIn(",485,1", txt)
            self.assertIn("TopHookBanner", txt)
            self.assertNotIn(r"\r\fscx100", txt)

    def test_auto_heal_repairs_stale_calibration(self) -> None:
        from story_pipeline import training_pipeline
        with tempfile.TemporaryDirectory() as tmp:
            orig_cal = self_trainer.CALIBRATION_FILE
            orig_rules = self_trainer.LEARNED_RULES_FILE
            orig_fail = training_pipeline.TRAINING_FAILURES_FILE
            self_trainer.CALIBRATION_FILE = pathlib.Path(tmp) / "cal.json"
            self_trainer.LEARNED_RULES_FILE = pathlib.Path(tmp) / "rules.json"
            training_pipeline.TRAINING_FAILURES_FILE = pathlib.Path(tmp) / "fails.jsonl"
            try:
                self_trainer.save_calibration({"primary_gemini_model": "gemini-3.5-flash-lite", "image_retry_delay_seconds": 25})
                actions = training_pipeline.auto_heal_pipeline_state()
                self.assertTrue(any("gemini-3.5-flash" in a for a in actions))
                self.assertEqual(self_trainer.load_calibration()["primary_gemini_model"], "gemini-3.5-flash")
            finally:
                self_trainer.CALIBRATION_FILE = orig_cal
                self_trainer.LEARNED_RULES_FILE = orig_rules
                training_pipeline.TRAINING_FAILURES_FILE = orig_fail

    def test_generate_tokens_normalizes_web_redirect_uris(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "client_secrets.json"
            p.write_text(json.dumps({"web": {"client_id": "abc", "client_secret": "xyz"}}), encoding="utf-8")
            cfg, ctype = _load_normalized_client_config(str(p), port=8080)
            self.assertEqual(ctype, "web")
            self.assertEqual(cfg["web"]["redirect_uris"], ["http://localhost:8080/"])

    def test_documentary_prompts_preserve_subject_without_freeze_slop(self) -> None:
        from story_pipeline.viral_script_engine import ensure_video_prompts_and_motion
        from story_pipeline.strict_pipeline_auditor import audit_story_script
        script = {
            "topic": "Claude found a new dwarf planet candidate in telescope data",
            "top_hook_banner": "AN AI FOUND A DWARF PLANET",
            "scenes": [
                {
                    "narration": f"Astronomers scanned telescope frame {i} over outer solar orbits with surprising precision?",
                    "video_prompt": "50mm macro lens tilting slowly across gray basalt crater fragments rotating gently in deep starlight",
                }
                for i in range(1, 6)
            ],
        }
        out = ensure_video_prompts_and_motion(script)
        for sc in out["scenes"]:
            vp_low = sc["video_prompt"].lower()
            self.assertNotIn("clutching throat", vp_low)
            self.assertNotIn("frozen oxygen", vp_low)
            self.assertIn("basalt crater", vp_low)
        self.assertTrue(audit_story_script(out))

    def test_i2v_prompt_prefers_grounded_vision_motion(self) -> None:
        from story_pipeline.text_to_video_engine import _build_video_prompt
        from story_pipeline.hd_image_engine import _build_unsplash_query
        sc = {
            "video_prompt": "Bald researcher choking in neon lab",
            "i2v_motion_prompt": "Slow pan across glowing observatory telescope dome beneath starry Milky Way",
            "image_source": "unsplash",
            "camera_motion": "smooth-zoom-in",
        }
        res = _build_video_prompt(sc, is_t2v=False)
        self.assertIn("observatory telescope dome", res.lower())
        self.assertNotIn("choking", res.lower())
        q = _build_unsplash_query("", search_query="AI neural network data")
        self.assertNotIn(" ai ", f" {q.lower()} ")

    def test_wikimedia_filters_broadcast_talking_heads(self) -> None:
        from story_pipeline.text_to_video_engine import _is_clean_broll_title
        self.assertFalse(_is_clean_broll_title("file:jill malandrino - stock exchange correspondent.webm"))
        self.assertFalse(_is_clean_broll_title("file:libreoffice conference talk.webm"))
        self.assertFalse(_is_clean_broll_title("file:occupy wall street protest march.webm"))
        self.assertTrue(_is_clean_broll_title("file:time-lapse milky way observatory telescope.webm"))

    def test_save_and_validate_rejects_post_crop_static_clip(self) -> None:
        from unittest import mock
        from story_pipeline import text_to_video_engine as t2v
        with tempfile.TemporaryDirectory() as tmp:
            raw = pathlib.Path(tmp) / "raw.mp4"
            out = pathlib.Path(tmp) / "out.mp4"
            raw.write_bytes(b"0" * 60_000)
            out.write_bytes(b"0" * 60_000)
            with mock.patch.object(t2v, "_verify_ai_motion", side_effect=[True, False]), \
                 mock.patch.object(t2v, "_normalize_and_extend_to_duration", return_value=True):
                self.assertFalse(t2v._save_and_validate_ai_clip(raw, out, 6.0, "NASA"))
                self.assertFalse(out.exists())

    def test_gate3_vision_routes_gemini_504_to_nvidia_vl(self) -> None:
        import io
        import os
        import types as pytypes
        from unittest import mock
        from story_pipeline import llm_router

        with tempfile.TemporaryDirectory() as tmp:
            img_p = pathlib.Path(tmp) / "scene1.jpg"
            img_p.write_bytes(b"x" * 15_000)

            captured_payloads: list[dict] = []

            class _FakeResp:
                def __init__(self, body: str):
                    self._body = body.encode("utf-8")

                def read(self) -> bytes:
                    return self._body

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            def _fake_urlopen(req, timeout=28, context=None):
                captured_payloads.append(json.loads(req.data.decode("utf-8")))
                return _FakeResp(json.dumps({
                    "choices": [{"message": {"content": json.dumps({
                        "coherent": True,
                        "subject_match": True,
                        "watermark_free": True,
                        "has_text_poster": False,
                        "score": 8.8,
                        "verdict": "PASS",
                        "i2v_motions": ["Subtle camera push over metallic spacecraft silhouette."],
                    })}}]
                }))

            class _FakeModels:
                def generate_content(self, **kwargs):
                    raise RuntimeError("504 DEADLINE_EXCEEDED: Gemini timed out")

            class _FakeClient:
                def __init__(self, **kwargs):
                    self.models = _FakeModels()

            fake_genai = pytypes.ModuleType("google.genai")
            fake_genai.Client = _FakeClient
            fake_types = pytypes.ModuleType("google.genai.types")
            fake_types.HttpOptions = lambda **kw: kw
            fake_types.Part = pytypes.SimpleNamespace(from_bytes=lambda **kw: kw)
            fake_types.GenerateContentConfig = lambda **kw: kw
            fake_genai.types = fake_types
            fake_google = pytypes.ModuleType("google")
            fake_google.genai = fake_genai

            orig_circuit = dict(llm_router._LLM_CIRCUIT)
            orig_timeouts = dict(llm_router._TIMEOUT_COUNTS)
            llm_router._LLM_CIRCUIT.clear()
            llm_router._TIMEOUT_COUNTS.clear()
            try:
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "gem-test", "NVIDIA_API_KEY": "nvapi-test"}, clear=False), \
                     mock.patch.dict("sys.modules", {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_types}), \
                     mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                    parsed, provider = llm_router.route_vision_json_audit([img_p], "Inspect scene", prefer_gemini=True)
                self.assertEqual(provider, "NIM Vision (nemotron-3.5-vl-120b)")
                self.assertIsNotNone(parsed)
                self.assertEqual(parsed["verdict"], "PASS")
                self.assertEqual(len(captured_payloads), 1)
                self.assertEqual(captured_payloads[0]["model"], "nvidia/nemotron-3.5-super-vl-120b-a12b")
            finally:
                llm_router._LLM_CIRCUIT.clear()
                llm_router._LLM_CIRCUIT.update(orig_circuit)
                llm_router._TIMEOUT_COUNTS.clear()
                llm_router._TIMEOUT_COUNTS.update(orig_timeouts)

    def test_gate3_vision_soft_passes_when_all_apis_timeout(self) -> None:
        from unittest import mock
        from PIL import Image, ImageDraw
        from story_pipeline import strict_auditor_v2 as sa2

        with tempfile.TemporaryDirectory() as tmp:
            img_p = pathlib.Path(tmp) / "ep_77_scene_1.jpg"
            im = Image.new("RGB", (1080, 1920), (20, 30, 50))
            draw = ImageDraw.Draw(im)
            for i in range(0, 1080, 60):
                draw.line([(i, 0), (1080 - i, 1920)], fill=(230, 200, 120), width=6)
            im.save(img_p, "JPEG", quality=95)

            scenes = [{"beat_number": 1, "narration": "Europa Clipper passes Jupiter on a gravity slingshot trajectory."}]
            with mock.patch.object(sa2, "route_vision_json_audit", return_value=(None, "timeout_unavailable")), \
                 mock.patch.object(sa2, "log_print") as log_spy:
                self.assertTrue(sa2.gate3_image_assets({1: img_p}, scenes, run_vision_audit=True))
                logged = "\n".join(str(c.args[0]) for c in log_spy.call_args_list if c.args)
                self.assertIn("soft-passing", logged.lower())

    def test_stage3_candidate_image_retries_up_to_three_attempts(self) -> None:
        from unittest import mock
        from PIL import Image
        from story_pipeline import hd_image_engine as hd
        from story_pipeline.strict_auditor_v2 import AuditFailure

        with tempfile.TemporaryDirectory() as tmp:
            pub_dir = pathlib.Path(tmp)
            (pub_dir / "images").mkdir(parents=True, exist_ok=True)
            beats = [
                {"beat_number": i, "narration": f"Scene {i}", "search_query": f"space probe {i}"}
                for i in range(1, 6)
            ]

            gen_calls: list[dict] = []

            def _fake_gen(b_list, ep_num, *, preserve_used_ids=False, retry_round=0, target_beats=None):
                gen_calls.append({
                    "preserve_used_ids": preserve_used_ids,
                    "retry_round": retry_round,
                    "target_beats": sorted(target_beats) if target_beats else None,
                })
                for b in b_list:
                    bn = b["beat_number"]
                    b["image_url"] = f"images/ep_{ep_num}_scene_{bn}.jpg"
                    p = pub_dir / b["image_url"]
                    if not p.exists():
                        Image.new("RGB", (100, 100), (80, 90, 120)).save(p, "JPEG")
                return b_list

            gate_outcomes = [
                AuditFailure("Gate3-Vision", "Image 2 is a text poster", failed_beats=[2]),
                AuditFailure("Gate3-Vision", "Image 2 still wrong", failed_beats=[2]),
                AuditFailure("Gate3-Vision", "Image 2 third mismatch", failed_beats=[2]),
                True,
            ]

            with mock.patch.object(hd, "generate_all_beat_images", side_effect=_fake_gen), \
                 mock.patch.object(hd, "_USED_OPENVERSE_IDS", set()):
                res_map = hd.generate_and_audit_stage3_visuals(
                    beats=beats,
                    ep_num=77,
                    public_dir=pub_dir,
                    audit_visual_fn=lambda b, d: True,
                    gate3_fn=lambda m, b, run_vision_audit=True: (
                        gate_outcomes.pop(0) if not isinstance(gate_outcomes[0], Exception) else (_ for _ in ()).throw(gate_outcomes.pop(0))
                    ),
                    max_vision_retries=3,
                )
            self.assertEqual(len(res_map), 5)
            self.assertEqual(len(gen_calls), 4)
            self.assertFalse(gen_calls[0]["preserve_used_ids"])
            self.assertEqual([c["retry_round"] for c in gen_calls], [0, 1, 2, 3])
            self.assertTrue(all(c["preserve_used_ids"] for c in gen_calls[1:]))
            self.assertEqual(gen_calls[1]["target_beats"], [2])
            self.assertEqual(gen_calls[2]["target_beats"], [2])

            queries_r0 = hd._build_stock_search_queries("infrared space camera lens", narration="NASA infrared probe orbits Europa", search_query="infrared space camera lens", retry_round=0)
            queries_r2 = hd._build_stock_search_queries("infrared space camera lens", narration="NASA infrared probe orbits Europa", search_query="infrared space camera lens", retry_round=2)
            self.assertNotEqual(queries_r0[0], queries_r2[0])

    def test_openverse_skips_used_candidate_on_retry(self) -> None:
        from unittest import mock
        from io import BytesIO
        from PIL import Image
        from story_pipeline import hd_image_engine as hd

        buf = BytesIO()
        Image.new("RGB", (800, 1200), (30, 80, 140)).save(buf, format="JPEG")
        jpg_bytes = buf.getvalue()

        class _FakeResp:
            def __init__(self, raw: bytes):
                self._raw = raw

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        ov_payload = json.dumps({
            "results": [
                {"id": "ov-cand-1", "width": 900, "height": 1400, "title": "Space probe 1", "url": "https://img.example/1.jpg"},
                {"id": "ov-cand-2", "width": 900, "height": 1400, "title": "Space probe 2", "url": "https://img.example/2.jpg"},
            ]
        }).encode("utf-8")

        picked_urls: list[str] = []

        def _fake_urlopen(req, timeout=18, context=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "api.openverse.org" in url:
                return _FakeResp(ov_payload)
            picked_urls.append(url)
            return _FakeResp(jpg_bytes)

        with tempfile.TemporaryDirectory() as tmp:
            out1 = pathlib.Path(tmp) / "s1.jpg"
            out2 = pathlib.Path(tmp) / "s2.jpg"
            hd._USED_OPENVERSE_IDS.clear()
            with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen), \
                 mock.patch.object(hd, "_OPENVERSE_ACTIVE", True):
                ok1 = hd.generate_openverse_hd("Europa probe", out1, search_query="europa spacecraft", retry_round=0)
                ok2 = hd.generate_openverse_hd("Europa probe", out2, search_query="europa spacecraft", retry_round=1)
            self.assertTrue(ok1 and ok2)
            self.assertEqual(picked_urls, ["https://img.example/1.jpg", "https://img.example/2.jpg"])

    def test_crash_handler_preserves_episode_num_and_topic(self) -> None:
        from unittest import mock
        from story_pipeline import self_trainer, telegram_notifier, training_pipeline

        with tempfile.TemporaryDirectory() as tmp:
            orig_cal = self_trainer.CALIBRATION_FILE
            orig_rules = self_trainer.LEARNED_RULES_FILE
            orig_fail = training_pipeline.TRAINING_FAILURES_FILE
            self_trainer.CALIBRATION_FILE = pathlib.Path(tmp) / "cal.json"
            self_trainer.LEARNED_RULES_FILE = pathlib.Path(tmp) / "rules.json"
            training_pipeline.TRAINING_FAILURES_FILE = pathlib.Path(tmp) / "failures.jsonl"
            telegram_notifier.RUN_TRACKER.reset()
            try:
                with mock.patch.object(telegram_notifier, "send_unified_telegram_dispatch", return_value=True):
                    training_pipeline.trigger_failure_training(
                        stage_name="Stage 3: 3D Visuals & Vision Audit",
                        error=RuntimeError("[Gate3-Vision] Mismatch"),
                        episode_num=77,
                        topic="NASA spotted Earth from Jupiter-bound probe",
                    )
                    report = telegram_notifier.RUN_TRACKER.build_report()
                    self.assertIn("EP #77", report)
                    self.assertNotIn("EP #1 ", report)
                    self.assertIn("NASA spotted Earth from Jupiter-bound probe", report)

                    telegram_notifier.RUN_TRACKER.reset()
                    telegram_notifier.notify_error(
                        stage_name="Autonomous Story Pipeline",
                        error_msg="Fatal crash",
                        episode_num=78,
                        topic="Quantum Vacuum Decay Explained",
                    )
                    report2 = telegram_notifier.RUN_TRACKER.build_report()
                    self.assertIn("EP #78", report2)
                    self.assertIn("Quantum Vacuum Decay Explained", report2)
            finally:
                self_trainer.CALIBRATION_FILE = orig_cal
                self_trainer.LEARNED_RULES_FILE = orig_rules
                training_pipeline.TRAINING_FAILURES_FILE = orig_fail

    def test_script_prompts_forbid_screens_and_gate3_rejects_garbled_text(self) -> None:
        from unittest import mock
        from PIL import Image, ImageDraw
        from prompts.script_prompts import CINEMATIC_SCRIPT_USER, COHESIVE_FILM_SUFFIX
        from story_pipeline import strict_auditor_v2 as sa2

        self.assertIn("no screens", COHESIVE_FILM_SUFFIX)
        self.assertIn("no UI labels", COHESIVE_FILM_SUFFIX)
        self.assertIn("monitors", CINEMATIC_SCRIPT_USER)
        self.assertIn("abstract glowing waveforms", CINEMATIC_SCRIPT_USER)

        with tempfile.TemporaryDirectory() as tmp:
            imgs = {}
            for idx in (1, 2):
                p = pathlib.Path(tmp) / f"s{idx}.jpg"
                im = Image.new("RGB", (1080, 1920), (15, 25, 45))
                draw = ImageDraw.Draw(im)
                for step in range(0, 1080, 70):
                    draw.line([(step, 0), (1080 - step, 1920)], fill=(200, 220, 255), width=5)
                im.save(p, "JPEG", quality=95)
                imgs[idx] = p
            scenes = [
                {"beat_number": 1, "narration": "Silicon chip glowing.", "search_query": "gold microchip macro"},
                {"beat_number": 2, "narration": "Fiber optics pulse.", "search_query": "glowing optical fibers"},
            ]

            with mock.patch.object(
                sa2,
                "route_vision_json_audit",
                return_value=({
                    "subject_match": True,
                    "coherent": True,
                    "watermark_free": True,
                    "has_text_poster": False,
                    "no_garbled_text": False,
                    "failed_images": [2],
                    "score": 7.5,
                    "verdict": "PASS",
                    "issue": "Screen contains garbled gibberish UI text",
                }, "NIM Vision"),
            ):
                with self.assertRaises(sa2.AuditFailure) as ctx:
                    sa2.gate3_image_assets(imgs, scenes, run_vision_audit=True)
                self.assertEqual(ctx.exception.gate, "Gate3-Vision")
                self.assertEqual(ctx.exception.failed_beats, [2])

            with mock.patch.object(
                sa2,
                "route_vision_json_audit",
                return_value=({
                    "subject_match": True,
                    "coherent": True,
                    "watermark_free": True,
                    "has_text_poster": False,
                    "no_garbled_text": True,
                    "score": 9.0,
                    "verdict": "PASS",
                }, "NIM Vision"),
            ):
                self.assertTrue(sa2.gate3_image_assets(imgs, scenes, run_vision_audit=True))

    def test_hard_cut_filter_graph_and_removed_node20_ffmpeg_action(self) -> None:
        from story_pipeline.fast_video_engine import build_cinema_video_filter_graph, SCENE_TRANSITION_SEC

        self.assertEqual(SCENE_TRANSITION_SEC, 0.0)
        scenes = [
            {"duration_in_frames": 180, "words": []},
            {"duration_in_frames": 180, "words": []},
            {"duration_in_frames": 105, "words": []},
        ]
        fg_hard, micro_cuts = build_cinema_video_filter_graph(scenes)
        self.assertIn("concat=n=3:v=1:a=0", fg_hard)
        self.assertNotIn("xfade=", fg_hard)
        self.assertEqual(len(micro_cuts), 2)

        fg_quick, _ = build_cinema_video_filter_graph(scenes, crossfade_sec=0.10)
        self.assertIn("xfade=transition=fade:duration=0.1", fg_quick)

        wf_text = (pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows" / "story_pipeline.yml").read_text(encoding="utf-8")
        self.assertNotIn("FedericoCarboni/setup-ffmpeg", wf_text)
        self.assertIn("command -v ffmpeg", wf_text)

    def test_scene1_hook_validator_blocks_flat_declaratives_before_audit(self) -> None:
        from unittest import mock
        from story_pipeline.strict_pipeline_auditor import has_scene1_hook_trigger
        from story_pipeline import llm_router, viral_script_engine as vse

        self.assertFalse(has_scene1_hook_trigger("A large group of asteroids drifts slowly beyond Saturn rings."))
        self.assertTrue(has_scene1_hook_trigger("Over 6,000 uncharted worlds just surfaced beyond Neptune."))
        self.assertTrue(has_scene1_hook_trigger("Astronomers discovered a swarm orbiting quietly past Neptune."))

        seen_validators = []

        def _fake_route(system_prompt, user_prompt, role="general", temperature=0.7, max_tokens=2048, validator=None):
            seen_validators.append(validator)
            bad_payload = {
                "episode_title": "Test",
                "top_hook_banner": "TEST HOOK BANNER",
                "character_dna": "Dark orbital spacecraft in deep space with gold thermal panels",
                "visual_anchor": "Deep obsidian space bathed in cold blue starlight",
                "scenes": [
                    {"scene_number": i, "beat_number": i, "narration": (
                        "A bland sentence describing rocky objects moving calmly through orbit today."
                        if i == 1 else
                        f"Follow up beat {i} continues explaining the orbital mechanics cleanly here."
                    ), "visual_prompt": "50mm shot of dark rocks"}
                    for i in range(1, 6)
                ],
            }
            with self.assertRaises(ValueError):
                validator(bad_payload)
            bad_payload["scenes"][0]["narration"] = "Over 6,000 uncharted objects just surfaced inside our outer solar system today."
            validator(bad_payload)
            return bad_payload, "Mock LLM"

        with mock.patch.object(llm_router, "route_json_completion", side_effect=_fake_route):
            out = vse.generate_viral_script({"topic": "6,000 New Objects", "episode": 78})
        self.assertEqual(len(seen_validators), 1)
        self.assertIn("6,000", out["beats"][0]["narration"])

    def test_depth3d_self_boost_and_wikimedia_429_cooldown_and_zerogpu_rotation(self) -> None:
        import time
        import urllib.error
        from unittest import mock
        from story_pipeline import text_to_video_engine as t2v

        orig_wiki_circuit = t2v._CIRCUIT["wikimedia_video"]
        orig_cooldown = t2v._WIKIMEDIA_COOLDOWN_UNTIL
        orig_dead = set(t2v._DEAD_ZEROGPU_SPACES)
        orig_rot = t2v._ZEROGPU_ROTATION_IDX
        orig_tags = dict(t2v._SCENE_ENGINE_TAGS)
        try:
            # 1) Multi-space ZeroGPU rotation skips dead spaces & round-robins live spaces
            t2v._DEAD_ZEROGPU_SPACES.clear()
            t2v._DEAD_ZEROGPU_SPACES.add("Lightricks/ltx-video-distilled")
            t2v._ZEROGPU_ROTATION_IDX = 0
            pool = [
                ("Lightricks/ltx-video-distilled", "ltx_i2v"),
                ("SpaceA/Wan22", "wan22_i2v"),
                ("SpaceB/LTXBackup", "ltx_backup"),
            ]
            first_order = [s[0] for s in t2v._ordered_zerogpu_spaces(pool)]
            second_order = [s[0] for s in t2v._ordered_zerogpu_spaces(pool)]
            self.assertEqual(first_order, ["SpaceA/Wan22", "SpaceB/LTXBackup"])
            self.assertEqual(second_order, ["SpaceB/LTXBackup", "SpaceA/Wan22"])

            # 2) Wikimedia HTTP 429 trips per-run circuit & cooldown so subsequent scenes don't re-hit API
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = pathlib.Path(tmp)
                t2v._CIRCUIT["wikimedia_video"] = True
                t2v._WIKIMEDIA_COOLDOWN_UNTIL = 0.0
                err_429 = urllib.error.HTTPError("https://commons.wikimedia.org", 429, "Too Many Requests", {}, None)
                scene = {"beat_number": 2, "search_query": "apollo Saturn launch", "narration": "Saturn V launch"}
                with mock.patch("urllib.request.urlopen", side_effect=err_429) as m_open:
                    self.assertFalse(t2v._try_wikimedia_video(scene, 4.0, tmp_path / "w1.mp4"))
                    self.assertFalse(t2v._try_wikimedia_video(scene, 4.0, tmp_path / "w2.mp4"))
                self.assertEqual(m_open.call_count, 1)
                self.assertFalse(t2v._CIRCUIT["wikimedia_video"])
                self.assertGreater(t2v._WIKIMEDIA_COOLDOWN_UNTIL, time.time())

                # 3) Depth-3D self-boosts to 1.75x on <3.5 motion diff and falls back to 2.5D parallax if still flat
                img_path = tmp_path / "scene_02.jpg"
                img_path.write_bytes(b"fakejpeg")
                out_clip = tmp_path / "scene_02.mp4"
                boost_calls: list[float] = []

                def _fake_depth3d(sc, fb, out_p, dur, motion_boost=1.0):
                    boost_calls.append(motion_boost)
                    out_p.write_bytes(b"mp4bytes")
                    return True

                with mock.patch.object(t2v, "_try_nasa_video", return_value=False), \
                     mock.patch.object(t2v, "_try_wikimedia_video", return_value=False), \
                     mock.patch.object(t2v, "_try_archive_video", return_value=False), \
                     mock.patch.object(t2v, "_synthesize_depth_3d_parallax", side_effect=_fake_depth3d), \
                     mock.patch.object(t2v, "_verify_ai_motion", side_effect=[False, True]):
                    clip_p, kind = t2v.generate_scene_video(
                        {"beat_number": 2, "visual_prompt": "deep cosmos"},
                        out_clip,
                        img_path=img_path,
                        prefer_ai_video=False,
                    )
                self.assertEqual(clip_p, out_clip)
                self.assertEqual(kind, "parallax")
                self.assertEqual(boost_calls, [1.0, 1.75])
                self.assertEqual(t2v._SCENE_ENGINE_TAGS[2], "Depth-3D Boosted")

                boost_calls.clear()
                with mock.patch.object(t2v, "_try_nasa_video", return_value=False), \
                     mock.patch.object(t2v, "_try_wikimedia_video", return_value=False), \
                     mock.patch.object(t2v, "_try_archive_video", return_value=False), \
                     mock.patch.object(t2v, "_synthesize_depth_3d_parallax", side_effect=_fake_depth3d), \
                     mock.patch.object(t2v, "_verify_ai_motion", side_effect=[False, False]), \
                     mock.patch.object(t2v, "_synthesize_parallax", return_value=out_clip) as m_25d:
                    clip_p2, kind2 = t2v.generate_scene_video(
                        {"beat_number": 3, "visual_prompt": "deep cosmos"},
                        out_clip,
                        img_path=img_path,
                        prefer_ai_video=False,
                    )
                self.assertEqual(kind2, "parallax")
                self.assertEqual(boost_calls, [1.0, 1.75])
                m_25d.assert_called_once()
                self.assertEqual(t2v._SCENE_ENGINE_TAGS[3], "2.5D Parallax")
        finally:
            t2v._CIRCUIT["wikimedia_video"] = orig_wiki_circuit
            t2v._WIKIMEDIA_COOLDOWN_UNTIL = orig_cooldown
            t2v._DEAD_ZEROGPU_SPACES.clear()
            t2v._DEAD_ZEROGPU_SPACES.update(orig_dead)
            t2v._ZEROGPU_ROTATION_IDX = orig_rot
            t2v._SCENE_ENGINE_TAGS.clear()
            t2v._SCENE_ENGINE_TAGS.update(orig_tags)

    def test_llm_router_promotes_nvidia_nim_primary_with_gemini_and_groq_fallbacks(self) -> None:
        from unittest import mock
        from story_pipeline import llm_router

        env = {
            "NVIDIA_API_KEY": "nvapi-test",
            "GEMINI_API_KEY": "gem-test",
            "GROQ_API_KEY": "gsk-test",
            "XAI_API_KEY": "",
            "KIMI_API_KEY": "",
            "MOONSHOT_API_KEY": "",
            "OPENROUTER_API_KEY": "",
        }
        with mock.patch.dict("os.environ", env, clear=False):
            for role in ("topic", "script", "audit", "script_retry", "general"):
                candidates = llm_router._build_provider_candidates(role)
                labels = [c[0] for c in candidates]
                self.assertEqual(labels[0], "NVIDIA NIM (nvidia/nemotron-3.5-super-vl-120b-a12b)", msg=f"role={role}")
                self.assertTrue(any(lbl.startswith("Gemini (") for lbl in labels), msg=f"role={role}")
                self.assertTrue(any(lbl.startswith("Groq (") for lbl in labels), msg=f"role={role}")

    def test_skip_custom_thumbnails_avoids_thumbnails_set_api(self) -> None:
        import importlib
        import os
        import sys
        import types
        from unittest import mock

        google_mod = types.ModuleType("google")
        oauth2_mod = types.ModuleType("google.oauth2")
        creds_mod = types.ModuleType("google.oauth2.credentials")
        creds_instance = mock.MagicMock(valid=True, expired=False)
        creds_cls = mock.MagicMock()
        creds_cls.from_authorized_user_file.return_value = creds_instance
        creds_mod.Credentials = creds_cls

        gapi_mod = types.ModuleType("googleapiclient")
        disc_mod = types.ModuleType("googleapiclient.discovery")
        http_mod = types.ModuleType("googleapiclient.http")
        fake_youtube = mock.MagicMock()
        fake_youtube.videos.return_value.insert.return_value.execute.return_value = {"id": "yt_short_123"}
        disc_mod.build = mock.MagicMock(return_value=fake_youtube)
        http_mod.MediaFileUpload = mock.MagicMock()

        insta_mod = types.ModuleType("instagrapi")
        insta_mod.Client = mock.MagicMock()

        prev_main = sys.modules.get("main")
        stub_modules = {
            "google": google_mod,
            "google.oauth2": oauth2_mod,
            "google.oauth2.credentials": creds_mod,
            "googleapiclient": gapi_mod,
            "googleapiclient.discovery": disc_mod,
            "googleapiclient.http": http_mod,
            "instagrapi": insta_mod,
        }
        try:
            with mock.patch.dict(sys.modules, stub_modules):
                sys.modules.pop("main", None)
                main_mod = importlib.import_module("main")
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = pathlib.Path(tmp)
                    (tmp_path / "youtube_tokens.json").write_text('{"token": "ok"}', encoding="utf-8")
                    vid = tmp_path / "short.mp4"
                    vid.write_bytes(b"mp4")
                    thumb = tmp_path / "thumb.jpg"
                    thumb.write_bytes(b"jpg")

                    orig_base = main_mod.BASE_DIR
                    main_mod.BASE_DIR = tmp_path
                    try:
                        # Default SKIP_CUSTOM_THUMBNAILS=true skips youtube.thumbnails().set
                        with mock.patch.dict(os.environ, {}, clear=False):
                            os.environ.pop("SKIP_CUSTOM_THUMBNAILS", None)
                            vid_id = main_mod.upload_to_youtube(
                                str(vid), "Title", "Desc", ["space"], thumbnail_path=str(thumb), allow_comment=False
                            )
                        self.assertIn("yt_short_123", vid_id)
                        fake_youtube.thumbnails.return_value.set.assert_not_called()

                        # Explicit SKIP_CUSTOM_THUMBNAILS=false uploads custom thumbnail
                        with mock.patch.dict(os.environ, {"SKIP_CUSTOM_THUMBNAILS": "false"}):
                            vid_id2 = main_mod.upload_to_youtube(
                                str(vid), "Title", "Desc", ["space"], thumbnail_path=str(thumb), allow_comment=False
                            )
                        self.assertIn("yt_short_123", vid_id2)
                        fake_youtube.thumbnails.return_value.set.assert_called_once()
                    finally:
                        main_mod.BASE_DIR = orig_base
        finally:
            if prev_main is None:
                sys.modules.pop("main", None)
            else:
                sys.modules["main"] = prev_main

    def test_youtube_master_encoding_clarity_filters_and_flux_steps(self) -> None:
        from io import BytesIO
        import os
        from unittest import mock
        from PIL import Image
        from story_pipeline import fast_video_engine as fve
        from story_pipeline import hd_image_engine as hde

        self.assertIn("scale=1080:1920:flags=lanczos", fve.CINEMA_GRADE_FILTER)
        self.assertIn("unsharp=5:5:0.65:5:5:0.0", fve.CINEMA_GRADE_FILTER)
        self.assertIn("noise=alls=2:allf=t+u", fve.CINEMA_GRADE_FILTER)
        self.assertNotIn("noise=alls=6", fve.CINEMA_GRADE_FILTER)

        cmd = fve._build_final_mux_cmd(
            visuals_only=pathlib.Path("vis.mp4"),
            audio_inputs=["-i", "v.mp3"],
            filter_complex="[0:v]null[vout];[1:a]anull[aout]",
            render_sec=32.5,
            out_mp4=pathlib.Path("out.mp4"),
        )
        cmd_str = " ".join(cmd)
        for token in (
            "-c:v libx264",
            "-crf 17",
            "-maxrate 12M",
            "-bufsize 24M",
            "-preset medium",
            "-profile:v high",
            "-level 4.0",
            "-pix_fmt yuv420p",
            "-g 15",
            "-colorspace bt709",
            "-color_primaries bt709",
            "-color_trc bt709",
            "-movflags +faststart",
            "-c:a aac",
            "-b:a 384k",
            "-ar 48000",
        ):
            self.assertIn(token, cmd_str)

        # Verify Cloudflare FLUX uses steps=6 and omits unsupported width/height
        buf = BytesIO()
        Image.effect_noise((1024, 1024), 45.0).convert("RGB").save(buf, format="JPEG", quality=95)
        img_bytes = buf.getvalue()
        self.assertGreater(len(img_bytes), 25_000)

        captured_payloads: list[dict] = []

        class _FakeResp:
            headers = {"Content-Type": "image/jpeg"}
            def read(self) -> bytes:
                return img_bytes
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def _fake_urlopen(req, timeout=35, context=None):
            if "flux-1-schnell" not in req.full_url:
                import urllib.error
                raise urllib.error.HTTPError(req.full_url, 400, "FLUX.2 unavailable in fallback test", {}, None)
            captured_payloads.append(json.loads(req.data.decode("utf-8")))
            return _FakeResp()

        orig_cf_active = hde._CF_FLUX_ACTIVE
        try:
            hde._CF_FLUX_ACTIVE = True
            with tempfile.TemporaryDirectory() as tmp:
                out_img = pathlib.Path(tmp) / "flux.jpg"
                with mock.patch.dict(os.environ, {"CF_ACCOUNT_ID": "acc123", "CF_API_TOKEN": "tok123"}), \
                     mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                    ok = hde.generate_cloudflare_flux_hd("Deep sea bioluminescent jellyfish", out_img, beat_num=1)
                self.assertTrue(ok)
                self.assertTrue(out_img.exists())
                self.assertEqual(len(captured_payloads), 1)
                self.assertEqual(captured_payloads[0]["steps"], 6)
                self.assertNotIn("width", captured_payloads[0])
                self.assertNotIn("height", captured_payloads[0])
        finally:
            hde._CF_FLUX_ACTIVE = orig_cf_active

    def test_youtube_analytics_unmasks_403_reason(self) -> None:
        import sys
        import types
        from unittest import mock
        from story_pipeline import self_trainer as st

        creds_mod = types.ModuleType("google.oauth2.credentials")
        creds_cls = mock.MagicMock()
        creds_cls.from_authorized_user_file.return_value = mock.MagicMock(valid=True, expired=False)
        creds_mod.Credentials = creds_cls

        gapi_mod = types.ModuleType("googleapiclient")
        disc_mod = types.ModuleType("googleapiclient.discovery")
        fake_yt_analytics = mock.MagicMock()
        fake_yt_analytics.reports.return_value.query.return_value.execute.side_effect = RuntimeError(
            "HttpError 403: YouTube Analytics API has not been used in project 427853612601 before or it is disabled."
        )
        disc_mod.build = mock.MagicMock(return_value=fake_yt_analytics)

        stub_mods = {
            "google": types.ModuleType("google"),
            "google.oauth2": types.ModuleType("google.oauth2"),
            "google.oauth2.credentials": creds_mod,
            "googleapiclient": gapi_mod,
            "googleapiclient.discovery": disc_mod,
        }
        with tempfile.TemporaryDirectory() as tmp:
            tok_path = pathlib.Path(tmp) / "youtube_tokens.json"
            tok_path.write_text('{"token": "ok"}', encoding="utf-8")
            with mock.patch.dict(sys.modules, stub_mods), \
                 self.assertLogs("automation-pipeline", level="INFO") as cm:
                res = st.sync_youtube_analytics_feedback(token_path=tok_path)
        self.assertIsNone(res)
        joined = "\n".join(cm.output)
        self.assertIn("YouTube Analytics API has not been used in project 427853612601", joined)
        self.assertNotIn("token lacks analytics read scope", joined)

    def test_zerogpu_backup_spaces_include_upsampler_and_wan22_mirrors(self) -> None:
        import sys
        import types
        from unittest import mock
        from story_pipeline import text_to_video_engine as t2v

        self.assertIn("ltx_upsampler", t2v._CIRCUIT)
        gradio_stub = types.ModuleType("gradio_client")
        predict_calls: list[dict] = []

        class _FakeClient:
            def __init__(self, space_id, token=None, verbose=False):
                self.space_id = space_id
            def predict(self, **kwargs):
                predict_calls.append({"space_id": self.space_id, **kwargs})
                return {"video": str(img_path.with_suffix(".clip.mp4"))}

        gradio_stub.Client = _FakeClient
        gradio_stub.handle_file = lambda p: p

        orig_circuit = dict(t2v._CIRCUIT)
        orig_dead = set(t2v._DEAD_ZEROGPU_SPACES)
        orig_pool = dict(t2v._ZEROGPU_POOL)
        try:
            t2v._CIRCUIT["ltx_upsampler"] = True
            t2v._DEAD_ZEROGPU_SPACES.discard("Upsampler/ltx-video")
            t2v._ZEROGPU_POOL["anon"] = True
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = pathlib.Path(tmp)
                img_path = tmp_path / "scene_01.jpg"
                img_path.write_bytes(b"jpg")
                fake_clip = img_path.with_suffix(".clip.mp4")
                fake_clip.write_bytes(b"mp4")
                out_path = tmp_path / "out.mp4"
                with mock.patch.dict(sys.modules, {"gradio_client": gradio_stub}), \
                     mock.patch.object(t2v, "_save_and_validate_ai_clip", return_value=True):
                    ok = t2v._try_ltx_gradio("camera flies forward", img_path, 4.0, out_path, "Upsampler/ltx-video", "ltx_upsampler")
                self.assertTrue(ok)
                self.assertEqual(len(predict_calls), 1)
                self.assertEqual(predict_calls[0]["api_name"], "/generate_video")
                self.assertEqual(predict_calls[0]["input_image"], str(img_path))

            # Verify live Wan 2.2 backup mirrors are wired
            wan_src = pathlib.Path(__file__).resolve().parent.parent / "story_pipeline" / "text_to_video_engine.py"
            txt = wan_src.read_text(encoding="utf-8")
            self.assertIn("ivannm/WAN2.2_I2V_LIGHTNING_4-8step_custom_copy", txt)
            self.assertIn("FanzCEO/WAMU-Merge-VisualEffects-WAN2.2-I2V-LIGHTNING", txt)
            self.assertIn("Upsampler/ltx-video", txt)
        finally:
            t2v._CIRCUIT.clear()
            t2v._CIRCUIT.update(orig_circuit)
            t2v._DEAD_ZEROGPU_SPACES.clear()
            t2v._DEAD_ZEROGPU_SPACES.update(orig_dead)
            t2v._ZEROGPU_POOL.clear()
            t2v._ZEROGPU_POOL.update(orig_pool)

    def test_cloudflare_cron_worker_and_single_gh_fallback(self) -> None:
        root = pathlib.Path(__file__).resolve().parent.parent
        toml_txt = (root / "cloudflare_cron" / "wrangler.toml").read_text(encoding="utf-8")
        worker_txt = (root / "cloudflare_cron" / "worker.js").read_text(encoding="utf-8")
        wf_txt = (root / ".github" / "workflows" / "story_pipeline.yml").read_text(encoding="utf-8")

        self.assertIn('crons = ["17 2,14 * * *"]', toml_txt)
        self.assertIn('GITHUB_WORKFLOW = "story_pipeline.yml"', toml_txt)
        self.assertIn("/dispatches", worker_txt)
        self.assertIn("env.GH_PAT", worker_txt)
        self.assertIn("async scheduled(", worker_txt)
        self.assertIn("cron: '53 23 * * *'", wf_txt)

    def test_i2v_no_person_guard_and_numeric_script_prompt(self) -> None:
        from prompts.script_prompts import CINEMATIC_SCRIPT_USER
        from story_pipeline.neural_audio_engine import normalize_text_for_tts
        from story_pipeline.text_to_video_engine import _build_video_prompt

        guard = "no people, no characters, subtle smooth camera push-in only, steady lighting"
        hw_scene = {
            "video_prompt": "Server rack indicator lights blink steadily while red ceiling strips pulse",
            "image_source": "cloudflare_flux",
            "camera_motion": "smooth-zoom-in",
        }
        p_hw_i2v = _build_video_prompt(hw_scene, is_t2v=False)
        self.assertIn(guard, p_hw_i2v)
        p_hw_t2v = _build_video_prompt(hw_scene, is_t2v=True)
        self.assertNotIn(guard, p_hw_t2v)

        human_scene = {
            "video_prompt": "Astronaut floats outside sunlit orbital station module",
            "image_source": "cloudflare_flux",
            "camera_motion": "smooth-zoom-in",
        }
        self.assertNotIn("no people", _build_video_prompt(human_scene, is_t2v=False))

        self.assertIn("$7.4 billion", CINEMATIC_SCRIPT_USER)
        self.assertIn("NEVER spell them out in words", CINEMATIC_SCRIPT_USER)
        spoken, mapping = normalize_text_for_tts("Hackers stole $7.4 billion.")
        self.assertIn("$7.4", spoken)
        self.assertEqual([orig for orig, _ in mapping], ["Hackers", "stole", "$7.4", "billion."])

    def test_flux2_klein_multi_reference_and_flux1_fallback(self) -> None:
        from io import BytesIO
        import os
        import urllib.error
        from unittest import mock
        from PIL import Image, ImageDraw
        from story_pipeline import hd_image_engine as hde

        def _make_textured_jpeg(mode: str) -> bytes:
            im = Image.new("RGB", (576, 1024), (20, 30, 50))
            draw = ImageDraw.Draw(im)
            if mode == "h":
                for y in range(0, 1024, 64):
                    draw.rectangle([0, y, 576, y + 32], fill=(220, 180, 60))
            else:
                for x in range(0, 576, 48):
                    draw.rectangle([x, 0, x + 24, 1024], fill=(60, 200, 230))
            buf = BytesIO()
            im.save(buf, format="JPEG", quality=95)
            return buf.getvalue()

        img_bytes_1 = _make_textured_jpeg("h")
        img_bytes_2 = _make_textured_jpeg("v")

        calls: list[dict] = []

        def _fake_urlopen_flux2(req, timeout=45, context=None):
            ct = req.get_header("Content-type") or ""
            calls.append({"url": req.full_url, "ct": ct, "body": req.data})
            payload = img_bytes_1 if len(calls) == 1 else img_bytes_2

            class _FakeResp:
                headers = {"Content-Type": "image/jpeg"}
                def read(self) -> bytes:
                    return payload
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False

            return _FakeResp()

        orig_active = hde._CF_FLUX_ACTIVE
        orig_pub_dir = hde.PUBLIC_IMAGES_DIR
        try:
            hde._CF_FLUX_ACTIVE = True
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = pathlib.Path(tmp)
                hde.PUBLIC_IMAGES_DIR = tmp_path
                beats = [
                    {"scene_number": 2, "beat_number": 2, "visual_prompt": "Glowing gold circuit trace", "narration": "Trace flows."},
                    {"scene_number": 1, "beat_number": 1, "visual_prompt": "Dark server aisle neon lights", "narration": "Opening hook 100."},
                ]
                with mock.patch.dict(os.environ, {"CF_ACCOUNT_ID": "acc1", "CF_API_TOKEN": "tok1"}), \
                     mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen_flux2), \
                     mock.patch("story_pipeline.strict_pipeline_auditor.audit_single_visual_asset", return_value={"quality": "1080x1920", "clarity": 40.0}):
                    hde.generate_all_beat_images(beats, episode_num=99)

                # Scene 1 MUST generate first without input_image_0, then Scene 2 with input_image_0 multipart ref
                self.assertEqual(len(calls), 2)
                self.assertIn("flux-2-klein-4b", calls[0]["url"])
                self.assertIn("multipart/form-data", calls[0]["ct"])
                self.assertNotIn(b"input_image_0", calls[0]["body"])
                self.assertIn("flux-2-klein-4b", calls[1]["url"])
                self.assertIn(b'name="input_image_0"', calls[1]["body"])

                # Verify FLUX.2-klein-4b -> FLUX.2-dev -> FLUX.1-schnell fallback order on HTTP 400
                tried_models: list[str] = []

                def _fallback_urlopen(req, timeout=45, context=None):
                    tried_models.append(req.full_url.rsplit("/", 1)[-1])
                    if "flux-1-schnell" not in req.full_url:
                        raise urllib.error.HTTPError(req.full_url, 400, "Model error", {}, None)
                    class _OkResp:
                        headers = {"Content-Type": "image/jpeg"}
                        def read(self) -> bytes:
                            return img_bytes_2
                        def __enter__(self):
                            return self
                        def __exit__(self, *args):
                            return False
                    return _OkResp()

                fb_out = tmp_path / "fallback.jpg"
                with mock.patch.dict(os.environ, {"CF_ACCOUNT_ID": "acc1", "CF_API_TOKEN": "tok1"}), \
                     mock.patch("urllib.request.urlopen", side_effect=_fallback_urlopen):
                    ok = hde.generate_cloudflare_flux_hd("Deep sea vents", fb_out, beat_num=1)
                self.assertTrue(ok)
                self.assertEqual(tried_models, ["flux-2-klein-4b", "flux-2-dev", "flux-1-schnell"])
        finally:
            hde._CF_FLUX_ACTIVE = orig_active
            hde.PUBLIC_IMAGES_DIR = orig_pub_dir

    def test_ab_title_optimizer_24h_swaps_below_median(self) -> None:
        import datetime
        import sys
        import types
        from unittest import mock
        from story_pipeline import quota_planner as qp
        from story_pipeline import self_trainer as st

        now = datetime.datetime.now(datetime.timezone.utc)
        t_30h = (now - datetime.timedelta(hours=30)).isoformat()
        t_72h = (now - datetime.timedelta(hours=72)).isoformat()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            orig_scores = st.EPISODE_SCORES_FILE
            orig_rules = st.LEARNED_RULES_FILE
            orig_quota = qp.QUOTA_STATE_FILE
            st.EPISODE_SCORES_FILE = tmp_path / "episode_scores.jsonl"
            st.LEARNED_RULES_FILE = tmp_path / "learned_rules.json"
            qp.QUOTA_STATE_FILE = tmp_path / "quota_state.json"

            try:
                tok_file = tmp_path / "youtube_tokens.json"
                tok_file.write_text('{"token": "ok"}', encoding="utf-8")

                rows = [
                    {"episode": 80, "topic": "Baseline 1", "youtube_video_id": "vid_med_1", "published_at_utc": t_72h, "title_a": "Baseline 1 #shorts", "title_b": "Alt 1 #shorts", "ab_swapped": False},
                    {"episode": 81, "topic": "Baseline 2", "youtube_video_id": "vid_med_2", "published_at_utc": t_72h, "title_a": "Baseline 2 #shorts", "title_b": "Alt 2 #shorts", "ab_swapped": False},
                    {"episode": 84, "topic": "Underperformer", "youtube_video_id": "vid_low", "published_at_utc": t_30h, "title_a": "Title A Weak (Ep 84) #shorts", "title_b": "Why Everyone Missed Title B (Ep 84) #shorts", "ab_swapped": False},
                    {"episode": 85, "topic": "Winner", "youtube_video_id": "vid_high", "published_at_utc": t_30h, "title_a": "Title A Strong (Ep 85) #shorts", "title_b": "Alt B Strong (Ep 85) #shorts", "ab_swapped": False},
                ]
                st.EPISODE_SCORES_FILE.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

                creds_mod = types.ModuleType("google.oauth2.credentials")
                creds_mod.Credentials = mock.MagicMock()
                creds_mod.Credentials.from_authorized_user_file.return_value = mock.MagicMock(
                    scopes=["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.force-ssl"]
                )

                fake_yt = mock.MagicMock()
                fake_yt.videos.return_value.list.return_value.execute.return_value = {
                    "items": [
                        {"id": "vid_med_1", "snippet": {"title": "Baseline 1 #shorts", "categoryId": "28"}, "statistics": {"viewCount": "500"}},
                        {"id": "vid_med_2", "snippet": {"title": "Baseline 2 #shorts", "categoryId": "28"}, "statistics": {"viewCount": "700"}},
                        {"id": "vid_low", "snippet": {"title": "Title A Weak (Ep 84) #shorts", "categoryId": "28"}, "statistics": {"viewCount": "120"}},
                        {"id": "vid_high", "snippet": {"title": "Title A Strong (Ep 85) #shorts", "categoryId": "28"}, "statistics": {"viewCount": "1400"}},
                    ]
                }
                disc_mod = types.ModuleType("googleapiclient.discovery")
                disc_mod.build = mock.MagicMock(return_value=fake_yt)

                stubs = {
                    "google": types.ModuleType("google"),
                    "google.oauth2": types.ModuleType("google.oauth2"),
                    "google.oauth2.credentials": creds_mod,
                    "googleapiclient": types.ModuleType("googleapiclient"),
                    "googleapiclient.discovery": disc_mod,
                }
                with mock.patch.dict(sys.modules, stubs):
                    swaps = st.optimize_ab_titles_24h(token_path=tok_file)

                # Median across [120, 500, 700, 1400] is 600 -> only vid_low (120) swaps to Title B
                self.assertEqual(len(swaps), 1)
                self.assertEqual(swaps[0]["video_id"], "vid_low")
                fake_yt.videos.return_value.update.assert_called_once()
                upd_body = fake_yt.videos.return_value.update.call_args.kwargs["body"]
                self.assertEqual(upd_body["snippet"]["title"], "Why Everyone Missed Title B (Ep 84) #shorts")

                learned = json.loads(st.LEARNED_RULES_FILE.read_text(encoding="utf-8"))
                self.assertEqual(learned["ab_title_history"][0]["video_id"], "vid_low")
                qstate = qp.load_quota_state()
                self.assertEqual(qstate["youtube_units_today"], 51)  # 1 videos.list + 50 videos.update
            finally:
                st.EPISODE_SCORES_FILE = orig_scores
                st.LEARNED_RULES_FILE = orig_rules
                qp.QUOTA_STATE_FILE = orig_quota

    def test_progress_bar_and_animated_stat_callouts_safe_zones(self) -> None:
        from story_pipeline.kinetic_subtitle_engine import compile_kinetic_subtitles, verify_mobile_safe_zones

        beats = [
            {
                "duration_in_frames": 180,
                "words": [
                    {"word": "Hackers", "start_frame": 0, "end_frame": 15},
                    {"word": "stole", "start_frame": 16, "end_frame": 30},
                    {"word": "$7.4", "start_frame": 31, "end_frame": 48},
                    {"word": "billion", "start_frame": 49, "end_frame": 65},
                ],
            },
            {
                "duration_in_frames": 180,
                "words": [
                    {"word": "Speeds", "start_frame": 0, "end_frame": 15},
                    {"word": "hit", "start_frame": 16, "end_frame": 28},
                    {"word": "122,000", "start_frame": 29, "end_frame": 48},
                    {"word": "km/h", "start_frame": 49, "end_frame": 65},
                ],
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ass_p = pathlib.Path(tmp) / "motion.ass"
            compile_kinetic_subtitles(beats, ass_p, episode_num=88, top_hook_banner="HOW $7.4B VANISHED")
            txt = ass_p.read_text(encoding="utf-8")
            self.assertIn(r"\pos(80,232)", txt)
            self.assertIn(r"\clip(80,224,898,244)", txt)
            self.assertIn("Style: StatCallout", txt)
            self.assertIn("$7.4 BILLION", txt)
            self.assertIn("122,000 KM/H", txt)
            safe_ok, issues = verify_mobile_safe_zones(ass_p)
            self.assertTrue(safe_ok, f"Safe-zone failed: {issues}")

    def test_weekly_compilation_ranking_chapters_and_graceful_skip(self) -> None:
        import datetime
        from story_pipeline import compilation_builder as cb

        now = datetime.datetime.now(datetime.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            scores_f = tmp_path / "episode_scores.jsonl"
            records = [
                {"episode": 80, "topic": "Topic 80", "llm_score": 8.0, "youtube_video_id": "v80", "published_at_utc": (now - datetime.timedelta(days=2)).isoformat()},
                {"episode": 81, "topic": "Topic 81", "llm_score": 7.9, "youtube_video_id": "v81", "published_at_utc": (now - datetime.timedelta(days=1)).isoformat()},
                {"episode": 70, "topic": "Old Topic", "llm_score": 9.0, "youtube_video_id": "v70", "published_at_utc": (now - datetime.timedelta(days=14)).isoformat()},
            ]
            scores_f.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

            analytics = {"v80": {"averageViewPercentage": 140.0, "views": 800}, "v81": {"averageViewPercentage": 85.0, "views": 120}}
            ranked = cb.select_top_weekly_episodes(days=7, top_n=8, scores_path=scores_f, analytics_by_video=analytics)
            self.assertEqual([r["episode"] for r in ranked], [80, 81])  # Old Ep #70 excluded; v80 highest retention first

            # Graceful skip when < 4 clips exist
            from story_pipeline import self_trainer as st
            orig_sc = st.EPISODE_SCORES_FILE
            orig_cb_sc = cb.EPISODE_SCORES_FILE
            try:
                cb.EPISODE_SCORES_FILE = scores_f
                st.EPISODE_SCORES_FILE = scores_f
                res_skip = cb.build_weekly_compilation(min_clips=4, publish=False, local_out_dir=tmp_path)
                self.assertEqual(res_skip["status"], "SKIPPED_INSUFFICIENT_CLIPS")
            finally:
                cb.EPISODE_SCORES_FILE = orig_cb_sc
                st.EPISODE_SCORES_FILE = orig_sc

            desc = cb.build_chapter_timestamps_and_description(
                [
                    {"part": 1, "topic": "Voyager 1 Reboot", "label": "Part 1: Voyager 1 Reboot", "start_sec": 0.0},
                    {"part": 2, "topic": "Geminid Meteors", "label": "Part 2: Geminid Meteors", "start_sec": 34.5},
                ],
                "Weekly Science Marathon",
            )
            self.assertIn("0:00 Part 1: Voyager 1 Reboot", desc)
            self.assertIn("0:34 Part 2: Geminid Meteors", desc)

            wf_comp = (pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly_compilation.yml").read_text(encoding="utf-8")
            self.assertIn("cron: '30 13 * * 0'", wf_comp)
            self.assertIn("story_pipeline.compilation_builder", wf_comp)

    def test_stat_callout_percent_formatting_and_no_legacy_bottom_bar(self) -> None:
        from story_pipeline.kinetic_subtitle_engine import compile_kinetic_subtitles, verify_mobile_safe_zones
        from story_pipeline.hud_overlay_engine import append_hud_and_progress_to_ass

        beats = [
            {
                "duration_in_frames": 180,
                "words": [
                    {"word": "Measles", "start_frame": 0, "end_frame": 16},
                    {"word": "erased", "start_frame": 17, "end_frame": 32},
                    {"word": "73", "start_frame": 33, "end_frame": 48},
                    {"word": "percent", "start_frame": 49, "end_frame": 68},
                    {"word": "fast", "start_frame": 69, "end_frame": 84},
                ],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ass_p = pathlib.Path(tmp) / "percent_callout.ass"
            compile_kinetic_subtitles(beats, ass_p, episode_num=88, top_hook_banner="HOW MEASLES ERASES MEMORY")
            txt = ass_p.read_text(encoding="utf-8")
            self.assertIn("[ 73% ]", txt)
            self.assertNotIn("73 PERCENT", txt)
            safe_ok, issues = verify_mobile_safe_zones(ass_p)
            self.assertTrue(safe_ok, f"Safe-zone failed: {issues}")

            append_hud_and_progress_to_ass(ass_p, category="Science", total_duration=6.0, episode_num=88)
            hud_txt = ass_p.read_text(encoding="utf-8")
            self.assertNotIn("Style: ProgressBar", hud_txt)

    def test_clean_high_trust_shorts_description(self) -> None:
        import importlib
        import sys
        import types
        from unittest import mock

        google_mod = types.ModuleType("google")
        oauth2_mod = types.ModuleType("google.oauth2")
        creds_mod = types.ModuleType("google.oauth2.credentials")
        creds_mod.Credentials = mock.MagicMock()
        gapi_mod = types.ModuleType("googleapiclient")
        disc_mod = types.ModuleType("googleapiclient.discovery")
        disc_mod.build = mock.MagicMock()
        http_mod = types.ModuleType("googleapiclient.http")
        http_mod.MediaFileUpload = mock.MagicMock()
        insta_mod = types.ModuleType("instagrapi")
        insta_mod.Client = mock.MagicMock()

        stub_modules = {
            "google": google_mod,
            "google.oauth2": oauth2_mod,
            "google.oauth2.credentials": creds_mod,
            "googleapiclient": gapi_mod,
            "googleapiclient.discovery": disc_mod,
            "googleapiclient.http": http_mod,
            "instagrapi": insta_mod,
        }
        prev_mods = {k: sys.modules.get(k) for k in ("main", "story_runner")}
        try:
            with mock.patch.dict(sys.modules, stub_modules):
                sys.modules.pop("main", None)
                sys.modules.pop("story_runner", None)
                sr = importlib.import_module("story_runner")

                desc, tags = sr.build_shorts_description(
                    chapter_title="Measles Erases Immune Memory",
                    ep_num=87,
                    full_text="Measles wipes up to 73% of protective antibodies from memory cells.",
                    script_data={
                        "description_hook": "Measles can erase up to 73% of your antibodies. How does your immune system recover?",
                    },
                    topic_data={
                        "news_source_headline": "Ohio Teen Dies of Measles Complications - Yahoo News Singapore",
                    },
                    raw_hashtags=["#shorts", "#viral", "#reels", "#medicine", "#immune"],
                    genre="Medical Science",
                )
                first_line = desc.splitlines()[0]
                self.assertIn("Measles can erase up to 73% of your antibodies.", first_line)
                self.assertIn("?", first_line)
                self.assertIn("Measles wipes up to 73% of protective antibodies from memory cells.", desc)
                self.assertIn("Episode 87 • Source: Yahoo News Singapore", desc)
                self.assertIn("#shorts", desc)
                self.assertNotIn("#viral", desc.lower())
                self.assertNotIn("#reels", desc.lower())
                self.assertNotIn("viral", [t.lower() for t in tags])
                self.assertNotIn("reels", [t.lower() for t in tags])
                self.assertNotIn("⏱️ CHAPTERS:", desc)
                self.assertNotIn("Dynamic Viral Curiosity Universe", desc)
                self.assertNotIn("Loop Secret", desc)
        finally:
            for mod_name, prev in prev_mods.items():
                if prev is None:
                    sys.modules.pop(mod_name, None)
                else:
                    sys.modules[mod_name] = prev

    def test_broll_slice_window_blank_frame_rejection_and_depth3d_fallback(self) -> None:
        from unittest import mock
        from PIL import Image
        from story_pipeline import strict_auditor_v2 as sa2
        from story_pipeline import text_to_video_engine as t2v

        # 1. Fade margin trimming on short/medium/long B-roll clips
        for src_dur, target in ((6.0, 6.0), (10.5, 8.1), (14.0, 8.1), (30.0, 8.1)):
            start_s, take_s = t2v._compute_broll_slice_window(src_dur, target)
            self.assertGreaterEqual(start_s, 0.5, f"Expected >=0.5s lead-in skip for src_dur={src_dur}")
            self.assertLessEqual(start_s + take_s, src_dur - 0.49, f"Expected tail margin for src_dur={src_dur}")
            self.assertGreaterEqual(take_s, 2.0)

        # 2. check_video_blank_frames catches pitch-black frame at end while start/mid are bright
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = pathlib.Path(tmp)
            clip = tmp_dir / "broll_black_tail.mp4"
            clip.write_bytes(b"0" * 40_000)

            call_idx = {"n": 0}

            def fake_ffmpeg_extract(cmd, **kwargs):
                out_jpg = pathlib.Path(cmd[-1])
                idx = call_idx["n"]
                call_idx["n"] += 1
                # First 4 samples bright grey (110); final sample pitch black (1)
                val = 1 if idx >= 4 else 110
                Image.new("RGB", (64, 64), (val, val, val)).save(out_jpg)
                return mock.MagicMock(returncode=0)

            with mock.patch.object(sa2.subprocess, "run", side_effect=fake_ffmpeg_extract):
                ok_blank, reason = sa2.check_video_blank_frames(clip, duration=8.0)
                self.assertFalse(ok_blank)
                self.assertIn("Corrupted/blank frame", reason)

            # 3. _audit_broll_clip_vision rejects blank-frame B-roll BEFORE calling remote Vision API
            scene = {"beat_number": 2, "duration_in_frames": 240, "search_query": "roman telescope", "narration": "Deep sky survey."}
            with mock.patch.object(t2v, "check_video_blank_frames", return_value=(False, "Corrupted/blank frame at t=7.68s (lum=1.0)")), \
                 mock.patch.object(sa2, "audit_broll_frame_vision") as vis_mock:
                self.assertFalse(t2v._audit_broll_clip_vision(clip, scene, "Wikimedia Video"))
                vis_mock.assert_not_called()

            # 4. _verify_ai_motion checks luminance on ALL frames, not just frames[0]
            def fake_motion_extract(cmd, **kwargs):
                pattern_path = pathlib.Path(cmd[-1])
                d = pattern_path.parent
                Image.new("RGB", (64, 64), (100, 100, 100)).save(d / "f01.jpg")
                Image.new("RGB", (64, 64), (2, 2, 2)).save(d / "f02.jpg")
                return mock.MagicMock(returncode=0)

            with mock.patch.object(t2v, "_probe_duration", return_value=6.0), \
                 mock.patch.object(t2v.subprocess, "run", side_effect=fake_motion_extract):
                self.assertFalse(t2v._verify_ai_motion(clip, min_diff=2.0))

            # 5. Stage 4 generate_scene_video falls back cleanly to Depth-3D parallax when B-roll fails
            flux_img = tmp_dir / "scene_2_flux2.jpg"
            Image.new("RGB", (128, 128), (90, 120, 160)).save(flux_img)
            scene_out = tmp_dir / "scene_video_02.mp4"

            def fake_depth3d(sc, img_p, out_p, dur, motion_boost=1.0):
                out_p.write_bytes(b"mp4" * 20_000)
                return True

            with mock.patch.object(t2v, "_try_nasa_video", return_value=False), \
                 mock.patch.object(t2v, "_try_wikimedia_video", return_value=False), \
                 mock.patch.object(t2v, "_try_archive_video", return_value=False), \
                 mock.patch.object(t2v, "_synthesize_depth_3d_parallax", side_effect=fake_depth3d) as d3d_mock, \
                 mock.patch.object(t2v, "_verify_ai_motion", return_value=True):
                res_path, mode = t2v.generate_scene_video(scene, scene_out, img_path=flux_img, prefer_ai_video=True)
                self.assertEqual(res_path, scene_out)
                self.assertEqual(mode, "parallax")
                d3d_mock.assert_called_once()
                self.assertEqual(t2v._SCENE_ENGINE_TAGS.get(2), "Depth-3D Parallax")

    def test_master_bitrate_cap_and_version_v3_2(self) -> None:
        from story_pipeline import fast_video_engine as fve

        cmd = fve._build_final_mux_cmd(
            visuals_only=pathlib.Path("vis.mp4"),
            audio_inputs=["-i", "voice.mp3"],
            filter_complex="[0:v]null[vout];[1:a]anull[aout]",
            render_sec=30.0,
            out_mp4=pathlib.Path("final.mp4"),
        )
        self.assertIn("-crf", cmd)
        self.assertEqual(cmd[cmd.index("-crf") + 1], "17")
        self.assertIn("-maxrate", cmd)
        self.assertEqual(cmd[cmd.index("-maxrate") + 1], "12M")
        self.assertIn("-bufsize", cmd)
        self.assertEqual(cmd[cmd.index("-bufsize") + 1], "24M")
        self.assertIn("-colorspace", cmd)
        self.assertEqual(cmd[cmd.index("-colorspace") + 1], "bt709")
        runner_txt = (pathlib.Path(__file__).resolve().parent.parent / "story_runner.py").read_text(encoding="utf-8")
        self.assertIn('PIPELINE_VERSION = "v3.4"', runner_txt)

    def test_v3_3_flux2_collision_auto_recovers_without_reference(self) -> None:
        from io import BytesIO
        import os
        from unittest import mock
        from PIL import Image, ImageDraw
        from story_pipeline import hd_image_engine as hde
        from story_pipeline.strict_pipeline_auditor import audit_visual_assets

        def _make_distinct_jpeg(variant: str) -> bytes:
            im = Image.new("RGB", (576, 1024), (15, 25, 45))
            draw = ImageDraw.Draw(im)
            if variant == "scene1":
                for y in range(0, 1024, 64):
                    c = (min(255, 180 + (y // 16)), max(40, 220 - (y // 8)), 60 + (y // 32))
                    draw.rectangle([0, y, 576, y + 32], fill=c)
            else:
                for x in range(0, 576, 48):
                    c = (40 + (x // 16), min(255, 160 + (x // 8)), max(80, 240 - (x // 8)))
                    draw.rectangle([x, 0, x + 24, 1024], fill=c)
            noise = Image.effect_noise((576, 1024), 45.0).convert("RGB")
            rich = Image.blend(im, noise, 0.25)
            buf = BytesIO()
            rich.save(buf, format="JPEG", quality=95)
            return buf.getvalue()

        scene1_bytes = _make_distinct_jpeg("scene1")
        scene2_fresh_bytes = _make_distinct_jpeg("scene2")
        calls: list[dict] = []

        def _colliding_urlopen(req, timeout=45, context=None):
            ct = req.get_header("Content-type") or ""
            body = req.data or b""
            calls.append({"url": req.full_url, "ct": ct, "body": body})
            # First Beat #2 attempt (with input_image_0) collides visually with Scene 1;
            # Retry without input_image_0 receives distinct visual framing & composition.
            if b'name="input_image_0"' in body:
                payload = scene1_bytes
            elif len(calls) == 1:
                payload = scene1_bytes
            else:
                payload = scene2_fresh_bytes

            class _Resp:
                headers = {"Content-Type": "image/jpeg"}
                def read(self) -> bytes:
                    return payload
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False

            return _Resp()

        orig_active = hde._CF_FLUX_ACTIVE
        orig_pub_dir = hde.PUBLIC_IMAGES_DIR
        try:
            hde._CF_FLUX_ACTIVE = True
            with tempfile.TemporaryDirectory() as tmp:
                public_dir = pathlib.Path(tmp)
                images_dir = public_dir / "images"
                images_dir.mkdir(parents=True, exist_ok=True)
                hde.PUBLIC_IMAGES_DIR = images_dir
                beats = [
                    {"scene_number": 1, "beat_number": 1, "visual_prompt": "Dark server rack corridor", "narration": "Opening hook 100."},
                    {"scene_number": 2, "beat_number": 2, "visual_prompt": "Glowing copper cooling pipe", "narration": "Coolant races past nodes."},
                ]
                with mock.patch.dict(os.environ, {"CF_ACCOUNT_ID": "acc1", "CF_API_TOKEN": "tok1"}), \
                     mock.patch("urllib.request.urlopen", side_effect=_colliding_urlopen), \
                     mock.patch("story_pipeline.strict_pipeline_auditor.audit_single_visual_asset", return_value={"quality": "1080x1920", "clarity": 42.0}):
                    hde.generate_all_beat_images(beats, episode_num=97)

                self.assertEqual(len(calls), 3)
                self.assertIn(b'name="input_image_0"', calls[1]["body"])
                self.assertNotIn(b'name="input_image_0"', calls[2]["body"])
                self.assertIn(b"wide establishing shot", calls[2]["body"])
                self.assertIn(b"distinct composition from previous scene", calls[2]["body"])
                self.assertTrue(audit_visual_assets(beats, public_dir))
        finally:
            hde._CF_FLUX_ACTIVE = orig_active
            hde.PUBLIC_IMAGES_DIR = orig_pub_dir

    def test_v3_3_weekly_compilation_lazy_oauth_decoding(self) -> None:
        import base64
        import os
        import subprocess
        import sys
        import textwrap

        wf_path = pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly_compilation.yml"
        wf_txt = wf_path.read_text(encoding="utf-8")
        self.assertNotIn("base64.b64decode(yt_raw).decode", wf_txt)
        self.assertIn("except json.JSONDecodeError:", wf_txt)

        start = wf_txt.index("python3 - <<'PY'") + len("python3 - <<'PY'\n")
        end = wf_txt.index("\n          PY\n", start)
        py_snippet = textwrap.dedent(wf_txt[start:end])

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = pathlib.Path(tmp)
            raw_secret = json.dumps({"token": "tok_raw", "refresh_token": "1//ref_raw"})
            res_raw = subprocess.run(
                [sys.executable, "-c", py_snippet],
                cwd=tmp_dir,
                env={**os.environ, "YOUTUBE_TOKENS_SECRET": raw_secret},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("Configured YouTube OAuth JSON", res_raw.stdout)
            self.assertEqual(json.loads((tmp_dir / "youtube_tokens.json").read_text(encoding="utf-8"))["token"], "tok_raw")

            (tmp_dir / "youtube_tokens.json").unlink()
            unpadded_b64 = base64.b64encode(json.dumps({"token": "tok_b64", "refresh_token": "1//ref_b64"}).encode()).decode().rstrip("=")
            res_b64 = subprocess.run(
                [sys.executable, "-c", py_snippet],
                cwd=tmp_dir,
                env={**os.environ, "YOUTUBE_TOKENS_SECRET": f"  {unpadded_b64[:12]}\n{unpadded_b64[12:]}  "},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("Configured YouTube OAuth JSON", res_b64.stdout)
            self.assertEqual(json.loads((tmp_dir / "youtube_tokens.json").read_text(encoding="utf-8"))["token"], "tok_b64")

            (tmp_dir / "youtube_tokens.json").unlink()
            res_bad = subprocess.run(
                [sys.executable, "-c", py_snippet],
                cwd=tmp_dir,
                env={**os.environ, "YOUTUBE_TOKENS_SECRET": "not-json-not-valid-base64!!!"},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("Could not decode YOUTUBE_TOKENS", res_bad.stdout)
            self.assertFalse((tmp_dir / "youtube_tokens.json").exists())

    def test_v3_3_ab_title_swap_respects_min_median_guard(self) -> None:
        import datetime
        import os
        import sys
        import types
        from unittest import mock
        from story_pipeline import quota_planner as qp
        from story_pipeline import self_trainer as st

        now = datetime.datetime.now(datetime.timezone.utc)
        t_30h = (now - datetime.timedelta(hours=30)).isoformat()
        t_72h = (now - datetime.timedelta(hours=72)).isoformat()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            orig_scores = st.EPISODE_SCORES_FILE
            orig_rules = st.LEARNED_RULES_FILE
            orig_quota = qp.QUOTA_STATE_FILE
            st.EPISODE_SCORES_FILE = tmp_path / "episode_scores.jsonl"
            st.LEARNED_RULES_FILE = tmp_path / "learned_rules.json"
            qp.QUOTA_STATE_FILE = tmp_path / "quota_state.json"

            try:
                tok_file = tmp_path / "youtube_tokens.json"
                tok_file.write_text('{"token": "ok"}', encoding="utf-8")
                rows = [
                    {"episode": 90, "topic": "T1", "youtube_video_id": "v1", "published_at_utc": t_72h, "title_a": "A1 #shorts", "title_b": "B1 #shorts", "ab_swapped": False},
                    {"episode": 91, "topic": "T2", "youtube_video_id": "v2", "published_at_utc": t_72h, "title_a": "A2 #shorts", "title_b": "B2 #shorts", "ab_swapped": False},
                    {"episode": 96, "topic": "T3", "youtube_video_id": "v_low", "published_at_utc": t_30h, "title_a": "Title A (Ep 96) #shorts", "title_b": "Better Title B (Ep 96) #shorts", "ab_swapped": False},
                ]
                st.EPISODE_SCORES_FILE.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

                creds_mod = types.ModuleType("google.oauth2.credentials")
                creds_mod.Credentials = mock.MagicMock()
                creds_mod.Credentials.from_authorized_user_file.return_value = mock.MagicMock(
                    scopes=["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.force-ssl"]
                )

                fake_yt = mock.MagicMock()
                fake_yt.videos.return_value.list.return_value.execute.return_value = {
                    "items": [
                        {"id": "v1", "snippet": {"title": "A1 #shorts", "categoryId": "28"}, "statistics": {"viewCount": "1"}},
                        {"id": "v2", "snippet": {"title": "A2 #shorts", "categoryId": "28"}, "statistics": {"viewCount": "2"}},
                        {"id": "v_low", "snippet": {"title": "Title A (Ep 96) #shorts", "categoryId": "28"}, "statistics": {"viewCount": "0"}},
                    ]
                }
                disc_mod = types.ModuleType("googleapiclient.discovery")
                disc_mod.build = mock.MagicMock(return_value=fake_yt)

                stubs = {
                    "google": types.ModuleType("google"),
                    "google.oauth2": types.ModuleType("google.oauth2"),
                    "google.oauth2.credentials": creds_mod,
                    "googleapiclient": types.ModuleType("googleapiclient"),
                    "googleapiclient.discovery": disc_mod,
                }
                # Default floor (25): median of [1, 2, 0] is 1.0 < 25 -> must NOT swap or burn 50 units
                with mock.patch.dict(sys.modules, stubs):
                    swaps = st.optimize_ab_titles_24h(token_path=tok_file)
                self.assertEqual(swaps, [])
                fake_yt.videos.return_value.update.assert_not_called()
                self.assertEqual(qp.load_quota_state()["youtube_units_today"], 1)

                # Explicit env override AB_TITLE_MIN_MEDIAN_VIEWS=1 allows swap when median=1.0 >= 1
                with mock.patch.dict(os.environ, {"AB_TITLE_MIN_MEDIAN_VIEWS": "1"}), \
                     mock.patch.dict(sys.modules, stubs):
                    swaps_low_thresh = st.optimize_ab_titles_24h(token_path=tok_file)
                self.assertEqual(len(swaps_low_thresh), 1)
                self.assertEqual(swaps_low_thresh[0]["video_id"], "v_low")
                fake_yt.videos.return_value.update.assert_called_once()
            finally:
                st.EPISODE_SCORES_FILE = orig_scores
                st.LEARNED_RULES_FILE = orig_rules
                qp.QUOTA_STATE_FILE = orig_quota

    def test_v3_4_telegram_retry_backoff_on_connection_reset(self) -> None:
        from unittest import mock
        import requests
        from story_pipeline import telegram_notifier as tn

        ok_resp = mock.MagicMock(status_code=200, text="ok")

        # 1. send_telegram_message recovers on attempt 2 after ConnectionResetError(104) with 1s backoff
        with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "chat"}), \
             mock.patch("requests.post", side_effect=[ConnectionResetError(104, "Connection reset by peer"), ok_resp]) as post_mock, \
             mock.patch("story_pipeline.telegram_notifier.time.sleep") as sleep_mock:
            ok = tn.send_telegram_message("<b>Ep 98 Live</b>")
        self.assertTrue(ok)
        self.assertEqual(post_mock.call_count, 2)
        sleep_mock.assert_called_once_with(1.0)

        # 2. Exhausting all retries sleeps 1s, 3s, 6s before failing cleanly (False)
        retry_errors = [
            requests.exceptions.ConnectionError("Connection reset by peer"),
            requests.exceptions.Timeout("Read timed out"),
            ConnectionResetError(104, "Connection reset by peer"),
            requests.exceptions.ConnectionError("Still unreachable"),
        ]
        with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "chat"}), \
             mock.patch("requests.post", side_effect=retry_errors) as fail_mock, \
             mock.patch("story_pipeline.telegram_notifier.time.sleep") as sleep_fail:
            ok_exhausted = tn.send_telegram_message("<b>Exhausted</b>")
        self.assertFalse(ok_exhausted)
        self.assertEqual(fail_mock.call_count, 4)
        self.assertEqual([c.args[0] for c in sleep_fail.call_args_list], [1.0, 3.0, 6.0])

        # 3. send_telegram_photo rewinds multipart stream cleanly on retry after ConnectionResetError(104)
        with tempfile.TemporaryDirectory() as tmp:
            thumb = pathlib.Path(tmp) / "thumb.jpg"
            thumb.write_bytes(b"JPEGDATA12345")
            seen_bytes: list[bytes] = []

            def _photo_post(url, data=None, files=None, timeout=60):
                body = files["photo"].read()
                seen_bytes.append(body)
                if len(seen_bytes) == 1:
                    raise ConnectionResetError(104, "Connection reset by peer")
                return ok_resp

            with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "chat"}), \
                 mock.patch("requests.post", side_effect=_photo_post), \
                 mock.patch("story_pipeline.telegram_notifier.time.sleep") as sleep_photo:
                ok_photo = tn.send_telegram_photo(thumb, "<b>Thumb</b>")
            self.assertTrue(ok_photo)
            self.assertEqual(seen_bytes, [b"JPEGDATA12345", b"JPEGDATA12345"])
            sleep_photo.assert_called_once_with(1.0)


if __name__ == "__main__":
    unittest.main()
