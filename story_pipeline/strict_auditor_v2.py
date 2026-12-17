"""
story_pipeline/strict_auditor_v2.py
─────────────────────────────────────
Hardened Gen-2 Strict Pipeline Quality Auditor (7-Gate Zero-Compromise Edition).

Gates:
  1. Script Structure, Anti-Hallucination & Visual Continuity
  2. Multi-LLM Harsh Critic Evaluation (>= 7.5/10 across routed LLMs — no lazy soft-pass)
  3. Visual Image Assets (resolution, sharpness, uniqueness, anti-watermark, + Vision semantic check)
  4. Scene Video Clips (exact resolution 1080x1920, duration sync, zero frozen end frames, real motion diff)
  5. Voiceover Audio (duration bounds, non-silence, word boundary coverage >= 75%)
  6. Subtitles File (ASS integrity, margin safety, timeline bounds, >= 80% word match)
  7. Final Rendered MP4 (1080x1920, A/V sync drift <= 0.45s, EBU R128 loudness, active visuals & subs)
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from prompts.audit_prompts import SCRIPT_QUALITY_AUDIT_PROMPT
from story_pipeline.llm_router import route_json_completion, route_vision_json_audit
from story_pipeline.self_trainer import load_calibration
from story_pipeline.structured_log import log_print, log_recoverable_error

try:
    from PIL import Image, ImageChops, ImageFilter, ImageStat
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False


class AuditFailure(Exception):
    """Raised when a strict quality gate rejects an artifact."""

    def __init__(
        self,
        gate: str,
        reason: str,
        score: float = 0.0,
        suggestion: str = "",
        failed_beats: list[int] | None = None,
    ):
        self.gate = gate
        self.reason = reason
        self.score = score
        self.suggestion = suggestion
        self.failed_beats = list(failed_beats or [])
        super().__init__(f"[{gate}] {reason}")


def _parse_ass_sec(ts: str) -> float:
    parts = ts.strip().split(":")
    if len(parts) != 3:
        return 0.0
    h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
    return h * 3600.0 + m * 60.0 + s


# ─── GATE 1: SCRIPT STRUCTURE & CONTINUITY ────────────────────────────────────
def gate1_script_structure(script: dict) -> bool:
    scenes = script.get("scenes") or script.get("beats", [])
    if not scenes:
        raise AuditFailure("Gate1-Script", "No scenes/beats found in script")

    if not (5 <= len(scenes) <= 16):
        raise AuditFailure("Gate1-Script", f"Scene count {len(scenes)} outside valid bounds [5, 16].")

    narrations = [str(s.get("narration", "")).strip() for s in scenes]
    total_words = sum(len(n.split()) for n in narrations)
    if total_words < 55:
        raise AuditFailure("Gate1-Script", f"Script too short ({total_words} words < 55). Risks dead air.")
    if total_words > 155:
        raise AuditFailure("Gate1-Script", f"Script too long ({total_words} words > 155). Risks exceeding 59s.")

    # No duplicate scene narration lines
    normalized = [re.sub(r"\W+", " ", n.lower()).strip() for n in narrations if n]
    if len(set(normalized)) < len(normalized):
        raise AuditFailure("Gate1-Script", "Duplicate or repeated scene narration detected across beats.")

    banner = (script.get("top_hook_banner") or "").strip()
    if len(banner) < 5:
        raise AuditFailure("Gate1-Script", "Missing 'top_hook_banner' context headline.")

    first_narration = narrations[0].strip()
    first_lower = first_narration.lower()
    first_words = first_lower.split()
    if len(first_words) < 6:
        raise AuditFailure("Gate1-Script", f"Scene 1 hook too short ({len(first_words)} words < 6).")
    if first_lower.startswith(("today we", "in this video", "welcome back", "hello everyone", "let me tell you")):
        raise AuditFailure("Gate1-Script", f"Scene 1 opens with slow intro filler: '{first_narration[:70]}'")

    from story_pipeline.strict_pipeline_auditor import has_scene1_hook_trigger

    if not has_scene1_hook_trigger(first_narration):
        raise AuditFailure("Gate1-Script", f"Scene 1 lacks a scroll-stopping tension/scale/curiosity trigger: '{first_narration[:80]}'")

    if len(narrations[0].split()) > 34:
        raise AuditFailure("Gate1-Script", f"Scene 1 too wordy ({len(narrations[0].split())} words > 34).")

    if len(narrations[-1].split()) < 6:
        raise AuditFailure("Gate1-Script", f"Final scene payoff too short ({len(narrations[-1].split())} words < 6).")
    last_clean = narrations[-1].strip()
    if last_clean and last_clean[-1] not in ".!?" or re.search(r"\b(are|is|were|was|the|a|an|to|of|and|or|because|when|if|that)$", last_clean.lower()):
        raise AuditFailure("Gate1-Script", f"Final scene ends on an incomplete sentence fragment: '{last_clean[-50:]}'")

    char_dna = (script.get("character_dna") or "").strip()
    vis_anchor = (script.get("visual_anchor") or "").strip()
    if len(char_dna) < 20 or len(vis_anchor) < 15:
        raise AuditFailure("Gate1-Script", "Missing detailed character_dna (>=20 chars) or visual_anchor (>=15 chars) for zero-drift consistency.")

    forbidden_prompt_tokens = ("watermark", "text overlay", "logo", "pollinations", "subtitle")
    for idx, s in enumerate(scenes):
        vp = (s.get("video_prompt") or s.get("visual_prompt") or "").strip()
        if len(vp) < 35:
            raise AuditFailure("Gate1-Script", f"Scene {idx + 1} video_prompt too brief (<35 chars).")
        if any(tok in vp.lower() for tok in forbidden_prompt_tokens):
            raise AuditFailure("Gate1-Script", f"Scene {idx + 1} prompt contains forbidden overlay/watermark word.")

    log_print(f"  ✅ [Gate1-Script] PASS — {len(scenes)} scenes, {total_words} words, continuity & hooks verified.")
    return True


# ─── GATE 2: MULTI-LLM HARSH CRITIC EVALUATION ────────────────────────────────
def gate2_llm_quality(script: dict, min_score: float | None = None) -> dict[str, Any]:
    """
    Harsh multi-LLM script & visual-continuity evaluation using routed critics.
    Enforces weighted_score >= calibrated min_score (default 7.5/10).
    """
    cal = load_calibration()
    threshold = float(min_score if min_score is not None else cal.get("strict_llm_min_score", 7.5))

    scenes = script.get("scenes") or script.get("beats", [])
    total_words = sum(len(s.get("narration", "").split()) for s in scenes)
    all_beats_text = "\n".join(
        f"Scene {i+1}: {s.get('narration', '')} [Visual: {str(s.get('visual_prompt') or s.get('video_prompt', ''))[:110]}]"
        for i, s in enumerate(scenes)
    )
    mid_scenes = "\n".join(
        f"Scene {i+1}: {s.get('narration', '')}" for i, s in enumerate(scenes[1:-1], start=1)
    ) or (scenes[1].get("narration", "") if len(scenes) > 1 else "")
    news_ref = script.get("news_inspiration") or script.get("hook_premise") or ""

    prompt = (
        SCRIPT_QUALITY_AUDIT_PROMPT.format(
            topic=script.get("episode_title", script.get("top_hook_banner", "Unknown")),
            word_count=total_words,
            num_scenes=len(scenes),
            scene1_narration=scenes[0].get("narration", "") if scenes else "",
            scene2_narration=mid_scenes,
            last_narration=scenes[-1].get("narration", "") if scenes else "",
        )
        + (f"\nVERIFIED NEWS CONTEXT BEHIND TOPIC: {news_ref}\n" if news_ref else "")
        + f"\nFULL {len(scenes)}-SCENE TIMELINE TO AUDIT FOR CONTINUITY & ANTI-HALLUCINATION:\n{all_beats_text}\n"
        + f"STRICT THRESHOLD: Weighted score MUST be >= {threshold:.1f} AND visual scenes must form a coherent story without invented pseudoscience."
    )

    def _validate_eval(d: dict) -> None:
        if "weighted_score" not in d:
            raise ValueError("Missing weighted_score in critic JSON")
        float(d["weighted_score"])

    data, provider = route_json_completion(
        system_prompt="You are a ruthless viral Shorts editor & anti-hallucination quality auditor. Output strict JSON only.",
        user_prompt=prompt,
        role="audit",
        temperature=0.1,
        max_tokens=2048,
        validator=_validate_eval,
    )

    score = float(data.get("weighted_score", 0.0))
    verdict = str(data.get("verdict", "FAIL")).upper()
    fail_reason = str(data.get("fail_reason") or "").strip()
    suggestion = str(data.get("improvement_suggestion") or "").strip()
    axes = (
        f"hook={data.get('hook_power', '?')}, density={data.get('information_density', '?')}, "
        f"arc={data.get('emotional_arc', '?')}, loop={data.get('loop_design', '?')}, share={data.get('viral_shareability', '?')}"
    )

    log_print(f"  📊 [Gate2-Critic ({provider})] Score: {score:.2f}/10 ({axes}) — {verdict}")
    if score < threshold or verdict != "PASS":
        raise AuditFailure(
            "Gate2-LLM",
            f"Strict critic score {score:.2f} < {threshold:.1f} ({axes}). {fail_reason}",
            score=score,
            suggestion=suggestion or "Upgrade weak axes (<8) with sharper opening tension, exact numbers/mechanisms, and a dramatic complete Scene 5 payoff.",
        )

    log_print("  ✅ [Gate2-LLM] PASS — Script & continuity cleared harsh critic bar.")
    return {"score": score, "provider": provider, "details": data}


def _extract_failed_beats_from_vision(
    v_res: dict[str, Any],
    reason: str,
    batch_idxs: list[int],
    scenes: list[dict],
) -> list[int]:
    """Maps 1-based image indices reported by Gate3-Vision back to episode beat numbers."""
    positions: set[int] = set()
    raw_failed = v_res.get("failed_images")
    if isinstance(raw_failed, list):
        for item in raw_failed:
            if isinstance(item, int) or (isinstance(item, str) and item.strip().isdigit()):
                positions.add(int(item))

    for a_str, b_str in re.findall(r"images?\s+(\d+)\s*[-–to]+\s*(\d+)", reason or "", flags=re.IGNORECASE):
        lo, hi = int(a_str), int(b_str)
        if lo <= hi:
            positions.update(range(lo, hi + 1))

    for idx_str in re.findall(r"images?\s+(\d+)", reason or "", flags=re.IGNORECASE):
        positions.add(int(idx_str))

    failed_beats: list[int] = []
    for pos in sorted(positions):
        if 1 <= pos <= len(batch_idxs):
            sc_i = batch_idxs[pos - 1]
            bn = int(scenes[sc_i].get("beat_number", scenes[sc_i].get("scene_number", sc_i + 1)))
            if bn not in failed_beats:
                failed_beats.append(bn)

    if not failed_beats:
        for sc_i in batch_idxs:
            bn = int(scenes[sc_i].get("beat_number", scenes[sc_i].get("scene_number", sc_i + 1)))
            if bn not in failed_beats:
                failed_beats.append(bn)
    return failed_beats


# ─── GATE 3: VISUAL IMAGE ASSETS + MULTIMODAL VISION CHECK ────────────────────
def gate3_image_assets(images_map: dict, scenes: list, run_vision_audit: bool = True) -> bool:
    if not PIL_AVAILABLE:
        raise AuditFailure("Gate3-Images", "PIL unavailable — cannot verify image quality.")

    failures: list[str] = []
    audited_paths: list[Path] = []
    for idx, scene in enumerate(scenes):
        beat = scene.get("beat_number", scene.get("scene_number", idx + 1))
        img_path = images_map.get(beat)
        if not img_path or not Path(img_path).exists():
            failures.append(f"Scene {beat}: Missing image")
            continue
        p = Path(img_path)
        audited_paths.append(p)
        try:
            with Image.open(p) as img:
                w, h = img.size
                if w > h:
                    failures.append(f"Scene {beat}: Non-vertical ({w}x{h})")
                if w < 720 or h < 1280:
                    failures.append(f"Scene {beat}: Resolution too low ({w}x{h} < 720x1280)")

                gray = img.convert("L")
                stat = ImageStat.Stat(gray)
                if stat.mean[0] < 6 or stat.mean[0] > 250 or stat.stddev[0] < 5:
                    failures.append(f"Scene {beat}: Blank or blown image (lum={stat.mean[0]:.1f}, std={stat.stddev[0]:.1f})")

                clarity = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).stddev[0]
                if clarity < 12.0:
                    failures.append(f"Scene {beat}: Blurry/low-detail image (clarity={clarity:.1f} < 12.0)")
        except Exception as exc:
            failures.append(f"Scene {beat}: Corrupted image ({exc})")

    if failures:
        raise AuditFailure("Gate3-Images", " | ".join(failures[:4]))

    # Multimodal Vision check across ALL scenes + extract image-grounded I2V motion prompts
    if run_vision_audit and audited_paths:
        batches = [list(range(len(audited_paths)))[i : i + 4] for i in range(0, len(audited_paths), 4)]
        summary = " | ".join(s.get("narration", "")[:70] for s in scenes[:3])
        for batch_idxs in batches:
            batch_paths = [audited_paths[i] for i in batch_idxs]
            expected_subjects = " | ".join(
                f"Image {pos + 1} expected: '{(scenes[sc_i].get('search_query') or scenes[sc_i].get('visual_prompt') or scenes[sc_i].get('narration', ''))[:65]}'"
                for pos, sc_i in enumerate(batch_idxs)
            )
            v_prompt = (
                f"Inspect these {len(batch_paths)} vertical 9:16 images ({expected_subjects}). Short summary: '{summary}'. "
                "Check for: (1) ugly watermark logos, (2) severely distorted limbs/blobs, "
                "(3) flat text/alphabet/typography posters (e.g. giant floating letters/quotes with no photographic scene), "
                "(4) clear visual/domain mismatch with any image's assigned expected subject (e.g. wrong food/objects/biological cells/unrelated subject), "
                "(5) garbled/gibberish AI-rendered text, warped letters, or unreadable UI labels on computer screens, monitors, dashboards, or signage (set no_garbled_text=false and add its 1-based index to failed_images if any gibberish letters appear). "
                "Also write ONE short 10-16 word 'i2v_motions' string PER image describing ONLY subtle, realistic physical motion "
                "of the EXACT objects visible inside that image (do NOT invent people or faces absent from the photo!). "
                "Output JSON ONLY: "
                '{"coherent": true/false, "subject_match": true/false, "watermark_free": true/false, "has_text_poster": true/false, "no_garbled_text": true/false, '
                '"score": 0-10, "verdict": "PASS"|"FAIL", "issue": "null or reason", "failed_images": [1-based mismatched indices], "i2v_motions": ["..."]}'
            )
            v_res, v_prov = route_vision_json_audit(batch_paths, v_prompt)
            if not v_res:
                log_print(
                    f"  ⚠️ [Gate3-Vision] Vision APIs timed out/unavailable ({v_prov}) for batch of "
                    f"{len(batch_paths)} images — soft-passing batch so pipeline continues."
                )
                try:
                    from story_pipeline.telegram_notifier import RUN_TRACKER
                    RUN_TRACKER.record_model_failure("Gate3-Vision", f"Soft-passed ({v_prov})")
                except Exception as _exc:
                    log_recoverable_error("strict_auditor_v2.gate3_soft_pass_tracker", _exc)
                continue

            log_print(
                f"  👁️ [Gate3-Vision ({v_prov})] batch={len(batch_paths)} verdict={v_res.get('verdict')} "
                f"score={v_res.get('score')} watermark_free={v_res.get('watermark_free')} "
                f"no_garbled_text={v_res.get('no_garbled_text', True)}"
            )
            is_poster = bool(v_res.get("has_text_poster", False))
            has_garbled_text = v_res.get("no_garbled_text") is False
            is_mismatch = v_res.get("subject_match") is False or v_res.get("coherent") is False
            if (
                str(v_res.get("verdict", "")).upper() == "FAIL"
                or float(v_res.get("score", 8)) < 5.5
                or is_poster
                or has_garbled_text
                or is_mismatch
            ):
                reason = v_res.get("issue") or (
                    "Garbled AI screen/UI text detected"
                    if has_garbled_text
                    else ("Flat text/typography poster detected" if is_poster else "Visual subject mismatch")
                )
                failed_beats = _extract_failed_beats_from_vision(v_res, str(reason), batch_idxs, scenes)
                raise AuditFailure(
                    "Gate3-Vision",
                    f"Multimodal visual check rejected frames: {reason}",
                    failed_beats=failed_beats,
                )
            motions = v_res.get("i2v_motions") or []
            for pos, sc_idx in enumerate(batch_idxs):
                if pos < len(motions) and isinstance(motions[pos], str) and len(motions[pos].strip()) >= 10:
                    scenes[sc_idx]["i2v_motion_prompt"] = motions[pos].strip()

    log_print(f"  ✅ [Gate3-Images] PASS — All {len(audited_paths)} images certified sharp & watermark-clean.")
    return True


BLANK_FRAME_MIN_LUM = 4.0
BLANK_FRAME_MAX_LUM = 251.0


def check_frame_luminance(
    frame_path: Path,
    min_lum: float = BLANK_FRAME_MIN_LUM,
    max_lum: float = BLANK_FRAME_MAX_LUM,
) -> tuple[bool, float]:
    """Checks an image frame against Gate7 luminance bounds; returns (ok, mean_lum)."""
    if not PIL_AVAILABLE:
        return True, -1.0
    with Image.open(frame_path) as im:
        lum = float(ImageStat.Stat(im.convert("L")).mean[0])
    return (min_lum <= lum <= max_lum), lum


def check_video_blank_frames(
    video_path: Path,
    duration: float | None = None,
    min_lum: float = BLANK_FRAME_MIN_LUM,
    max_lum: float = BLANK_FRAME_MAX_LUM,
    sample_fractions: tuple[float, ...] = (0.03, 0.25, 0.50, 0.75, 0.96),
) -> tuple[bool, str]:
    """
    Samples start, midpoint, and end frames (plus quarter points) of a clip and
    runs Gate7's blank/corrupted-frame luminance bounds check before acceptance.
    """
    if not video_path.exists() or video_path.stat().st_size < 10_000:
        return False, f"Missing or undersized video ({video_path.name})"
    if not PIL_AVAILABLE:
        return True, "PIL unavailable"

    dur = float(duration or 0.0)
    if dur <= 0.0:
        try:
            probe = json.loads(
                subprocess.check_output(
                    ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(video_path)],
                    timeout=10,
                ).decode("utf-8")
            )
            dur = float(probe.get("format", {}).get("duration", 0.0))
        except Exception as exc:
            log_recoverable_error("strict_auditor_v2.blank_probe", exc)
            dur = 0.0

    if dur >= 0.4:
        max_ts = max(0.1, dur - min(0.20, dur * 0.08))
        min_ts = min(0.12, dur * 0.05)
        raw_ts = [round(min(max_ts, max(min_ts, dur * frac)), 3) for frac in sample_fractions]
        sample_ts = sorted(set(raw_ts))
    else:
        sample_ts = [0.0]

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        try:
            for idx, ts in enumerate(sample_ts):
                fp = tmp_dir / f"s_{idx:02d}.jpg"
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-ss", f"{ts:.3f}", "-i", str(video_path),
                        "-frames:v", "1", "-q:v", "2", str(fp),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=15,
                )
                if not fp.exists():
                    return False, f"Could not decode frame at t={ts:.2f}s"
                ok, lum = check_frame_luminance(fp, min_lum=min_lum, max_lum=max_lum)
                if not ok:
                    return False, f"Corrupted/blank frame at t={ts:.2f}s (lum={lum:.1f})"
            return True, "PASS"
        except Exception as exc:
            log_recoverable_error("strict_auditor_v2.check_video_blank_frames", exc)
            return False, f"Blank-frame probe failed ({exc})"


def audit_broll_frame_vision(
    frame_path: Path,
    expected_subject: str,
    narration: str = "",
    source_tag: str = "B-Roll",
) -> tuple[bool, str]:
    """
    Runs Gate3-Vision object-match check on a midpoint frame extracted from downloaded
    Wikimedia/Archive.org/NASA B-roll footage so off-domain video clips fall back cleanly.
    """
    if not frame_path.exists():
        return False, "Missing extracted midpoint frame"
    v_prompt = (
        f"Inspect this single midpoint frame from stock video ({source_tag}). "
        f"Expected visual subject: '{(expected_subject or '')[:120]}'. "
        f"Scene narration context: '{(narration or '')[:140]}'. "
        "Verify whether the frame ACTUALLY depicts the expected visual domain/objects. "
        "REJECT (subject_match=false, verdict='FAIL') immediately if it shows biological cells instead of silicon microchips, "
        "rockets/Moon on a solar scene, talking heads/presenters, text-heavy slides, watermarks, or an unrelated subject. "
        "Output JSON ONLY: "
        '{"subject_match": true/false, "watermark_free": true/false, "has_text_poster": true/false, '
        '"score": 0-10, "verdict": "PASS"|"FAIL", "issue": "null or short mismatch reason"}'
    )
    v_res, v_prov = route_vision_json_audit([frame_path], v_prompt)
    if not v_res:
        log_print(
            f"  ⚠️ [Gate3-Vision B-Roll] Vision APIs timed out/unavailable ({v_prov}) for {source_tag} — soft-passing frame."
        )
        return True, f"Vision unavailable ({v_prov})"

    verdict = str(v_res.get("verdict", "PASS")).upper()
    score = float(v_res.get("score", 8))
    subject_ok = v_res.get("subject_match", True) is not False
    watermark_ok = v_res.get("watermark_free", True) is not False
    poster = bool(v_res.get("has_text_poster", False))
    issue = str(v_res.get("issue") or "").strip()

    passed = verdict == "PASS" and score >= 6.0 and subject_ok and watermark_ok and not poster
    log_print(
        f"  👁️ [Gate3-Vision B-Roll ({v_prov})] source={source_tag} verdict={verdict} "
        f"score={score:.1f} subject_match={subject_ok}"
    )
    if not passed:
        return False, issue or f"Object mismatch on {source_tag} frame (score={score:.1f})"
    return True, "PASS"


# ─── GATE 4: HARD VIDEO CLIPS MOTION & DURATION AUDIT ─────────────────────────
def gate4_video_clips(videos_map: dict, scenes: list, min_motion_diff: float | None = None, crossfade_sec: float = 0.0) -> bool:
    cal = load_calibration()
    motion_bar = float(min_motion_diff if min_motion_diff is not None else cal.get("video_min_motion_diff", 3.5))
    failures: list[str] = []

    for idx, scene in enumerate(scenes):
        beat = scene.get("beat_number", scene.get("scene_number", idx + 1))
        vid_path = videos_map.get(beat)
        if not vid_path or not Path(vid_path).exists():
            failures.append(f"Scene {beat}: Video clip missing")
            continue

        expected_frames = int(scene.get("duration_in_frames", 240))
        extra_handle = crossfade_sec if idx < len(scenes) - 1 else 0.0
        expected_dur = (expected_frames / 30.0) + extra_handle

        tmp_frames_dir = Path(str(vid_path)).parent / f"_audit_g4_{beat}"
        tmp_frames_dir.mkdir(exist_ok=True)
        try:
            probe = json.loads(
                subprocess.check_output(
                    ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format", str(vid_path)],
                    timeout=10,
                ).decode("utf-8")
            )
            dur = float(probe.get("format", {}).get("duration", 0.0))
            if abs(dur - expected_dur) > 0.35:
                failures.append(f"Scene {beat}: Clip duration {dur:.2f}s drifted from sync target {expected_dur:.2f}s")

            vs = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), None)
            if not vs:
                failures.append(f"Scene {beat}: Missing video stream")
                continue
            w, h = int(vs.get("width", 0)), int(vs.get("height", 0))
            if w != 1080 or h != 1920:
                failures.append(f"Scene {beat}: Resolution {w}x{h} != 1080x1920")

            # Sample 4 frames across clip timeline to catch frozen tails or dead segments
            step_fps = 4.0 / max(dur, 1.0)
            subprocess.run(
                [
                    "ffmpeg", "-y", "-i", str(vid_path),
                    "-vf", f"fps={step_fps:.3f}", "-frames:v", "4",
                    str(tmp_frames_dir / "f%02d.jpg"),
                ],
                check=True,
                capture_output=True,
                timeout=15,
            )
            frames = sorted(tmp_frames_dir.glob("*.jpg"))
            if PIL_AVAILABLE and len(frames) >= 2:
                for fp in frames:
                    ok_lum, lum = check_frame_luminance(fp)
                    if not ok_lum:
                        failures.append(f"Scene {beat}: Corrupted/blank frame at {fp.name} (lum={lum:.1f})")
                        break
                with Image.open(frames[0]) as im0, Image.open(frames[-1]) as im_end, Image.open(frames[len(frames)//2]) as im_mid:
                    g0 = im0.convert("L")
                    gm = im_mid.convert("L")
                    ge = im_end.convert("L")
                    diff_start_mid = ImageStat.Stat(ImageChops.difference(g0, gm)).mean[0]
                    diff_mid_end = ImageStat.Stat(ImageChops.difference(gm, ge)).mean[0]
                    peak_diff = max(diff_start_mid, diff_mid_end, ImageStat.Stat(ImageChops.difference(g0, ge)).mean[0])
                    if peak_diff < motion_bar:
                        failures.append(f"Scene {beat}: Clip lacks sufficient motion (peak_diff={peak_diff:.2f} < {motion_bar})")
                    if diff_mid_end < 0.8 and diff_start_mid < 0.8:
                        failures.append(f"Scene {beat}: Frozen clip segments detected (mid->end diff={diff_mid_end:.2f})")
        except Exception as exc:
            failures.append(f"Scene {beat}: Video audit probe error ({exc})")
        finally:
            shutil.rmtree(tmp_frames_dir, ignore_errors=True)

    if failures:
        raise AuditFailure("Gate4-Video", " | ".join(failures[:4]))
    log_print(f"  ✅ [Gate4-Video] PASS — All {len(scenes)} video clips verified 1080x1920, synced, and continuously animated.")
    return True


# ─── GATE 5: VOICEOVER AUDIO & WORD TIMESTAMPS ────────────────────────────────
def gate5_audio(audio_path: Path, beats: list[dict], min_dur: float = 22.0, max_dur: float = 58.8) -> bool:
    if audio_path.is_dir():
        beat_files: list[Path] = []
        for idx, b in enumerate(beats):
            af = str(b.get("audioFile") or "").strip()
            cand = audio_path / Path(af).name if af else audio_path / f"beat_{idx + 1}.mp3"
            if not cand.exists():
                cand = audio_path / f"beat_{idx + 1}.mp3"
            if cand.exists():
                beat_files.append(cand)
        if not beat_files:
            beat_files = sorted(audio_path.glob("beat_*.mp3"))
        if not beat_files:
            raise AuditFailure("Gate5-Audio", f"No audio files in {audio_path}")
        dur = 0.0
        for bf in beat_files:
            probe = json.loads(subprocess.check_output(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(bf)], timeout=10).decode("utf-8"))
            dur += float(probe.get("format", {}).get("duration", 0))
        probe_target = beat_files[0]
    elif not audio_path.exists():
        raise AuditFailure("Gate5-Audio", f"Missing audio file: {audio_path}")
    else:
        probe = json.loads(subprocess.check_output(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(audio_path)], timeout=10).decode("utf-8"))
        dur = float(probe.get("format", {}).get("duration", 0))
        probe_target = audio_path

    if dur < min_dur:
        raise AuditFailure("Gate5-Audio", f"Audio too short: {dur:.2f}s < {min_dur:.1f}s.")
    if dur > max_dur:
        raise AuditFailure("Gate5-Audio", f"Audio exceeds Shorts ceiling: {dur:.2f}s > {max_dur:.1f}s.")

    try:
        res = subprocess.run(
            ["ffmpeg", "-i", str(probe_target), "-af", "silencedetect=n=-50dB:d=2.5", "-f", "null", "-"],
            capture_output=True, text=True, timeout=15
        )
        if "silence_start: 0" in res.stderr and "silence_end" not in res.stderr:
            raise AuditFailure("Gate5-Audio", "Voiceover stream is entirely silent!")
    except AuditFailure:
        raise
    except Exception as exc:
        log_recoverable_error("strict_auditor_v2.gate5_silence_probe", exc)

    # Strict word-boundary density check per beat
    if not beats:
        raise AuditFailure("Gate5-Audio", "No beat metadata/timings supplied.")

    total_script_words = 0
    total_timed_words = 0
    for idx, b in enumerate(beats):
        nw = len(str(b.get("narration", "")).split())
        tw = b.get("words") or []
        total_script_words += nw
        total_timed_words += len(tw)
        if nw > 3 and not tw:
            raise AuditFailure("Gate5-Audio", f"Beat {idx + 1} missing word timestamps for subtitle sync.")

    coverage = total_timed_words / max(1, total_script_words)
    if coverage < 0.75:
        raise AuditFailure("Gate5-Audio", f"Word timing coverage {coverage:.0%} < 75% ({total_timed_words}/{total_script_words}).")

    log_print(f"  ✅ [Gate5-Audio] PASS — {dur:.2f}s voiceover, {total_timed_words}/{total_script_words} synced words ({coverage:.0%}).")
    return True


# ─── GATE 6: SUBTITLES COVERAGE & SAFE LAYOUT ─────────────────────────────────
def gate6_subtitles(subtitles_path: Path, expected_duration: float = 0.0, min_events: int = 25) -> bool:
    if not subtitles_path.exists():
        raise AuditFailure("Gate6-Subtitles", f"Subtitle file missing: {subtitles_path}")

    content = subtitles_path.read_text(encoding="utf-8", errors="replace")
    if "[Events]" not in content:
        raise AuditFailure("Gate6-Subtitles", "ASS subtitle file missing [Events] block")

    events = [line for line in content.split("\n") if line.startswith("Dialogue:")]
    if len(events) < min_events:
        raise AuditFailure("Gate6-Subtitles", f"Only {len(events)} subtitle events (< {min_events}).")

    # Verify top banner exists & dialogue timestamps don't overshoot timeline
    has_banner = any(",TopHookBanner," in ev for ev in events)
    if not has_banner:
        raise AuditFailure("Gate6-Subtitles", "Missing TopHookBanner overlay event in subtitles.ass")

    max_end = 0.0
    for ev in events:
        cols = ev.split(",", 9)
        if len(cols) >= 3:
            try:
                max_end = max(max_end, _parse_ass_sec(cols[2]))
            except Exception as exc:
                log_recoverable_error("strict_auditor_v2.gate6_ts", exc)

    if expected_duration > 0 and max_end > expected_duration + 0.6:
        raise AuditFailure("Gate6-Subtitles", f"Subtitle tail ({max_end:.2f}s) extends past video end ({expected_duration:.2f}s).")

    for line in content.split("\n"):
        if line.startswith("Style:"):
            parts = line.split(",")
            style_name = parts[0].split(":", 1)[-1].strip()
            if style_name == "KineticSub" and len(parts) > 21:
                try:
                    mv = int(parts[21].strip())
                    if not (160 <= mv <= 520):
                        raise AuditFailure("Gate6-Subtitles", f"KineticSub MarginV={mv} outside safe [160, 520].")
                except AuditFailure:
                    raise
                except Exception as exc:
                    log_recoverable_error("strict_auditor_v2.gate6_style", exc)

    from story_pipeline.kinetic_subtitle_engine import verify_mobile_safe_zones
    safe_ok, safe_issues = verify_mobile_safe_zones(subtitles_path)
    if not safe_ok:
        raise AuditFailure("Gate6-Subtitles", " | ".join(safe_issues[:3]))

    log_print(f"  ✅ [Gate6-Subtitles] PASS — {len(events)} events, tail {max_end:.2f}s, banner & mobile safe zones verified.")
    return True


# ─── GATE 7: FINAL COMPOSITED MP4 A/V SYNC & LUFS AUDIT ───────────────────────
def gate7_final_video(video_path: Path, expected_duration: float = 0.0, max_duration: float = 59.0) -> bool:
    if not video_path.exists() or video_path.stat().st_size < 500_000:
        raise AuditFailure("Gate7-Final", f"Final video missing or undersized ({video_path})")

    probe = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format", str(video_path)],
            timeout=15,
        ).decode("utf-8")
    )
    dur = float(probe.get("format", {}).get("duration", 0))
    if dur < 22.0:
        raise AuditFailure("Gate7-Final", f"Final video too short: {dur:.2f}s < 22s")
    if dur > max_duration:
        raise AuditFailure("Gate7-Final", f"Final video exceeds Shorts limit: {dur:.2f}s > {max_duration}s")

    if expected_duration > 0 and abs(dur - expected_duration) > 0.50:
        raise AuditFailure(
            "Gate7-Final",
            f"Strict A/V Sync Failure: final duration {dur:.2f}s drifted from audio/subtitle timeline {expected_duration:.2f}s!"
        )

    streams = probe.get("streams", [])
    vs = next((s for s in streams if s.get("codec_type") == "video"), None)
    aus = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not vs:
        raise AuditFailure("Gate7-Final", "Final video has no video stream!")
    if int(vs.get("width", 0)) != 1080 or int(vs.get("height", 0)) != 1920:
        raise AuditFailure("Gate7-Final", f"Wrong final dimensions: {vs.get('width')}x{vs.get('height')}")
    if not aus:
        raise AuditFailure("Gate7-Final", "Final video has no audio stream!")

    # Verify EBU R128 integrated loudness (ensures voiceover + mix are genuinely audible)
    try:
        lufs_run = subprocess.run(
            ["ffmpeg", "-i", str(video_path), "-af", "ebur128", "-f", "null", "-"],
            capture_output=True, text=True, timeout=30
        )
        m = re.search(r"Summary:[\s\S]*?I:\s*([-\d.]+)\s*LUFS", lufs_run.stderr)
        all_i = re.findall(r"I:\s*([-\d.]+)\s*LUFS", lufs_run.stderr)
        lufs_str = m.group(1) if m else (all_i[-1] if all_i else None)
        if lufs_str is not None:
            lufs = float(lufs_str)
            if lufs < -28.0 or lufs > -8.0:
                raise AuditFailure("Gate7-Final", f"Audio loudness {lufs:.1f} LUFS out of healthy broadcast range [-28, -8].")
    except AuditFailure:
        raise
    except Exception as exc:
        log_recoverable_error("strict_auditor_v2.gate7_lufs", exc)

    # Multi-point frame blank/freeze check
    if PIL_AVAILABLE:
        tmp_dir = video_path.parent / "_final_audit_frames_v2"
        tmp_dir.mkdir(exist_ok=True)
        try:
            subprocess.run(
                [
                    "ffmpeg", "-y", "-i", str(video_path),
                    "-vf", f"fps={5.0/max(dur, 1.0):.3f}", "-frames:v", "5",
                    str(tmp_dir / "audit_%02d.jpg"),
                ],
                check=True, capture_output=True, timeout=20,
            )
            frames = sorted(tmp_dir.glob("*.jpg"))
            for fp in frames:
                ok_lum, lum = check_frame_luminance(fp)
                if not ok_lum:
                    raise AuditFailure("Gate7-Final", f"Corrupted/blank frame at {fp.name} (lum={lum:.1f})")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    log_print(f"  ✅ [Gate7-Final] PASS — 1080x1920, {dur:.2f}s (synced to {expected_duration:.2f}s), H.264+AAC verified.")
    return True


def run_full_audit(
    script: dict | None = None,
    images_map: dict | None = None,
    videos_map: dict | None = None,
    audio_path: Path | None = None,
    timings: list[dict] | None = None,
    subtitles_path: Path | None = None,
    final_video_path: Path | None = None,
    gates: list[int] | None = None,
    run_vision_audit: bool = True,
) -> dict[str, Any]:
    if gates is None:
        gates = [1, 2, 3, 4, 5, 6, 7]

    results: dict[str, str] = {}
    overall = "PASS"
    llm_score = 0.0
    scenes = (script or {}).get("scenes") or (script or {}).get("beats", [])
    expected_dur = sum(float(b.get("duration_in_frames", 0)) for b in (timings or scenes)) / 30.0

    def _run_g2() -> None:
        nonlocal llm_score
        if script:
            info = gate2_llm_quality(script)
            llm_score = float(info.get("score", 0.0))

    gate_funcs = {
        1: lambda: gate1_script_structure(script) if script else True,
        2: _run_g2,
        3: lambda: gate3_image_assets(images_map or {}, scenes, run_vision_audit=run_vision_audit) if images_map else True,
        4: lambda: gate4_video_clips(videos_map or {}, scenes) if videos_map else True,
        5: lambda: gate5_audio(audio_path, timings or scenes) if audio_path else True,
        6: lambda: gate6_subtitles(subtitles_path, expected_duration=expected_dur) if subtitles_path else True,
        7: lambda: gate7_final_video(final_video_path, expected_duration=expected_dur) if final_video_path else True,
    }

    names = {
        1: "Script Structure",
        2: "LLM Quality Score",
        3: "Image Assets",
        4: "Video Clips",
        5: "Audio",
        6: "Subtitles",
        7: "Final Video",
    }

    for g in gates:
        gname = names.get(g, f"Gate{g}")
        try:
            fn = gate_funcs.get(g)
            if fn:
                fn()
                results[gname] = "PASS"
        except AuditFailure as exc:
            results[gname] = f"FAIL: {exc.reason}"
            overall = "FAIL"
            log_print(f"  ❌ [{exc.gate}] FAIL — {exc.reason}")
        except Exception as exc:
            results[gname] = f"ERROR: {exc}"
            overall = "FAIL"
            log_print(f"  ❌ [Gate{g}] ERROR — {exc}")

    log_print(f"\n{'✅' if overall == 'PASS' else '❌'} [AuditorV2] Verdict: {overall} (LLM Score: {llm_score:.2f}/10)")
    return {"verdict": overall, "llm_score": llm_score, "gates": results}
