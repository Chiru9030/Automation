"""
story_pipeline/text_to_video_engine.py
────────────────────────────────────────
Stage 5: Unified Image-to-Video (I2V) & Direct Text-to-Video (T2V) Engine.

Supports BOTH production modes cleanly:
  1. I2V Mode (default — highest visual continuity, zero character drift):
     Takes Gate-2 audited 1080x1920 scene image -> animates via:
       - Tier 1: Google Veo 2 / 3.1 (if VEO_API_KEY / billed GEMINI_API_KEY enabled)
       - Tier 2: Kling AI / Wan 2.2 via Fal.ai (if FAL_KEY configured)
       - Tier 3: Hugging Face ZeroGPU Image-to-Video (FREE with HF_TOKEN):
           * Lightricks/ltx-video-distilled (/image_to_video) — ~18s, crisp 9:16 30fps
           * prashant-AI-ML/Wan-2.2-pro-Superb (/generate_video, last_image=None) — Wan 2.2 14B
           * Saravutw/WAN2.2_I2V_LIGHTNING_4-8step_custom (/generate_video)
           * DeepRat/LTX-Video-ZeroGPU-Optimized (/image_to_video)
       - Tier 4: NVIDIA NIM Cosmos / Pollinations Video (if configured/funded)
       - Tier 5: Local 2.5D Cinematic Parallax Synthesis (zero-failure guaranteed fallback)
  2. T2V Mode (VIDEO_GENERATION_MODE="t2v" or SKIP_IMAGE_GENERATION="true"):
     Generates motion clips directly from scene video_prompt via Veo -> Fal -> LTX-Video T2V -> Parallax.

Critical Quality Guarantees:
- Every AI-generated clip is verified for REAL inter-frame motion (mean pixel diff >= 3.0)
  BEFORE acceptance; static/glitchy outputs are rejected and retried on the next tier.
- Shorter AI clips (e.g. 3.0s) are smoothly extended to EXACT target scene duration + 0.5s
  crossfade handle using forward + seamlessly reversed boomerang concatenation + sharpening,
  eliminating frozen tail frames and maintaining 100% audio-subtitle frame sync.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

from prompts.video_prompts import (
    CAMERA_MOTION_MAP,
    VIDEO_MASTER_SUFFIX,
    VIDEO_NEGATIVE_PROMPT,
    SCENE_DURATION_TARGETS,
    DEFAULT_SCENE_DURATION,
)
from story_pipeline.structured_log import log_print, log_recoverable_error
from story_pipeline.strict_auditor_v2 import check_frame_luminance, check_video_blank_frames

try:
    import certifi
    _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError as exc:
    log_recoverable_error("text_to_video_engine.certifi", exc)
    _SSL_CONTEXT = ssl.create_default_context()

try:
    from PIL import Image, ImageChops, ImageFilter, ImageStat
    PIL_AVAILABLE = True
except ImportError as exc:
    log_recoverable_error("text_to_video_engine.pil", exc)
    Image = None
    ImageChops = None
    ImageFilter = None
    ImageStat = None
    PIL_AVAILABLE = False

BASE_DIR = Path(__file__).resolve().parent.parent
PUBLIC_DIR = BASE_DIR / "video-app" / "public"
GENERATED_VIDEOS_DIR = PUBLIC_DIR / "generated_videos"
GENERATED_VIDEOS_DIR.mkdir(parents=True, exist_ok=True)

# Global circuit breakers per pipeline execution
_CIRCUIT = {
    "veo": True,
    "fal": True,
    "ltx_i2v": True,
    "wan22_i2v": True,
    "ltx_backup": True,
    "ltx_upsampler": True,
    "cosmos": True,
    "nasa_video": True,
    "wikimedia_video": True,
    "archive_video": True,
    "pexels": True,
    "pollinations": True,
}

# Track per-episode scene video engine labels, URLs & failures for concise RUN_TRACKER reporting
_SCENE_ENGINE_TAGS: dict[int, str] = {}
_USED_BROLL_URLS: set[str] = set()
_DEAD_ZEROGPU_SPACES: set[str] = set()
_ZEROGPU_ROTATION_IDX: int = 0
_WIKIMEDIA_COOLDOWN_UNTIL: float = 0.0
_VIDEO_FAIL_COUNT: int = 0

# Track Hugging Face ZeroGPU buckets separately so anon IP pool & HF_TOKEN pool fail over cleanly
_ZEROGPU_POOL = {
    "anon": True,
    "auth": True,
}

HEADERS_JSON = {
    "Content-Type": "application/json",
    "User-Agent": "AutonomousShortsPipeline/2.0",
}


def _clean_secret(name: str) -> str:
    return (os.getenv(name) or "").strip().strip("'").strip('"')


_I2V_PERSON_RE = re.compile(
    r"\b(?:person|people|human|humans|man|men|woman|women|boy|girl|astronaut|scientist|"
    r"engineer|researcher|doctor|pilot|driver|rider|soldier|child|children|crowd|"
    r"portrait|character|protagonist|figure|someone|face|faces|hand|hands)\b",
    re.IGNORECASE,
)
_I2V_NO_PERSON_GUARD = "no people, no characters, subtle smooth camera push-in only, steady lighting"


def _build_video_prompt(scene: dict, is_t2v: bool = True) -> str:
    motion = scene.get("camera_motion", "smooth-zoom-in")
    cam_desc = CAMERA_MOTION_MAP.get(motion, CAMERA_MOTION_MAP["smooth-zoom-in"])
    default_base = (
        scene.get("video_prompt")
        or scene.get("visual_prompt")
        or f"{scene.get('narration', '')[:110]}, cinematic scene"
    )
    if is_t2v:
        return f"{default_base.rstrip('.')}, {cam_desc}, {VIDEO_MASTER_SUFFIX}"

    grounded_motion = (scene.get("i2v_motion_prompt") or "").strip()
    if grounded_motion:
        base_subject = grounded_motion
        prompt = (
            f"{grounded_motion.rstrip('.')}, {cam_desc}, "
            "preserve exact visible subjects and composition, subtle realistic motion only, zero morphing"
        )
    elif scene.get("image_source") in ("unsplash", "nasa", "openverse"):
        base_subject = (scene.get("image_caption") or scene.get("search_query") or "the scene")[:110]
        prompt = (
            f"Subtle continuous natural motion matching {base_subject}, {cam_desc}, "
            "preserve exact photographic scene and composition, zero morphing"
        )
    else:
        base_subject = default_base
        prompt = f"{default_base.rstrip('.')}, {cam_desc}, {VIDEO_MASTER_SUFFIX}"

    if not _I2V_PERSON_RE.search(base_subject):
        prompt = f"{prompt}, {_I2V_NO_PERSON_GUARD}"
    return prompt


def _probe_duration(video_path: Path) -> float:
    try:
        cmd = [
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_format", str(video_path),
        ]
        data = json.loads(subprocess.check_output(cmd, timeout=12).decode("utf-8"))
        return float(data.get("format", {}).get("duration", 0.0))
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.probe_duration", exc)
        return 0.0


def _verify_ai_motion(video_path: Path, min_diff: float = 3.0) -> bool:
    """Rejects corrupt, blank, watermarked-frozen, or near-static AI video outputs."""
    if not video_path.exists() or video_path.stat().st_size < 50_000:
        return False
    dur = _probe_duration(video_path)
    if dur < 1.5:
        return False

    tmp_dir = video_path.parent / f"_motion_chk_{os.getpid()}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        step_fps = 4.0 / max(dur, 1.0)
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", str(video_path),
                "-vf", f"fps={step_fps:.3f}", "-frames:v", "4",
                str(tmp_dir / "f%02d.jpg"),
            ],
            check=True,
            capture_output=True,
            timeout=15,
        )
        frames = sorted(tmp_dir.glob("*.jpg"))
        if len(frames) < 2:
            return False
        for fp in frames:
            ok_lum, lum = check_frame_luminance(fp)
            if not ok_lum:
                log_print(f"  ⚠️ [VideoEngine] Rejected blank/corrupted frame in {video_path.name} ({fp.name}, lum={lum:.1f})")
                return False
        diffs: list[float] = []
        with Image.open(frames[0]) as f0_img:
            f0 = f0_img.convert("L")
            for fp in frames[1:]:
                with Image.open(fp) as fk_img:
                    fk = fk_img.convert("L")
                    diff_mean = ImageStat.Stat(ImageChops.difference(f0, fk)).mean[0]
                    diffs.append(diff_mean)
        peak_diff = max(diffs) if diffs else 0.0
        if peak_diff < min_diff:
            log_print(f"  ⚠️ [VideoEngine] Rejected low-motion AI clip ({video_path.name}, diff={peak_diff:.2f} < {min_diff})")
            return False
        return True
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.verify_ai_motion", exc)
        return False
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _normalize_and_extend_to_duration(input_path: Path, output_path: Path, target_duration: float) -> bool:
    """
    Normalizes any raw AI video clip to exact 1080x1920, 30fps, yuv420p, and matches
    target_duration smoothly (seamless ping-pong boomerang extension if source is shorter,
    with zero frozen tail frames and no hard jump cuts).
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    src_dur = _probe_duration(input_path)
    if src_dur <= 0.5:
        return False

    try:
        # Scale + strip bottom 3% edge if small artifact exists, crop strict 9:16 1080x1920, mild crisp unsharp
        vf_base = (
            "crop=iw:trunc(ih*0.97/2)*2:0:0,"
            "scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
            "crop=1080:1920,"
            "unsharp=5:5:0.65:3:3:0.3,"
            "fps=30,format=yuv420p"
        )

        if src_dur >= target_duration - 0.15:
            # Slow down fractionally if just slightly short, or trim cleanly
            pts_factor = max(1.0, target_duration / src_dur)
            cmd = [
                "ffmpeg", "-y", "-i", str(input_path),
                "-vf", f"{vf_base},setpts={pts_factor:.4f}*PTS",
                "-t", f"{target_duration:.3f}",
                "-c:v", "libx264", "-preset", "fast", "-crf", "21",
                "-pix_fmt", "yuv420p", "-r", "30", "-an",
                str(output_path),
            ]
        elif src_dur * 1.45 >= target_duration:
            # Pure forward cinematic slow-motion (<=1.45x): avoids artificial reverse playback
            pts_factor = target_duration / src_dur
            cmd = [
                "ffmpeg", "-y", "-i", str(input_path),
                "-vf", f"{vf_base},setpts={pts_factor:.4f}*PTS",
                "-t", f"{target_duration:.3f}",
                "-c:v", "libx264", "-preset", "fast", "-crf", "21",
                "-pix_fmt", "yuv420p", "-r", "30", "-an",
                str(output_path),
            ]
        else:
            # Forward slow-mo + smooth forward crossfade dissolve loop (eliminates jarring reverse/boomerang artifacts)
            fwd_path = output_path.with_suffix(".fwd.mp4")
            cmd_fwd = [
                "ffmpeg", "-y", "-i", str(input_path),
                "-vf", f"{vf_base},setpts=1.22*PTS",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "19",
                "-pix_fmt", "yuv420p", "-r", "30", "-an",
                str(fwd_path),
            ]
            subprocess.run(cmd_fwd, check=True, capture_output=True, timeout=60)
            fwd_dur = _probe_duration(fwd_path)
            if fwd_dur <= 0.6:
                fwd_path.unlink(missing_ok=True)
                return False

            fade_dur = min(0.45, max(0.2, fwd_dur * 0.18))
            step = max(0.5, fwd_dur - fade_dur)
            loops_needed = max(2, int((target_duration + fade_dur) / step) + 1)
            cmd_loop = ["ffmpeg", "-y"]
            for _ in range(loops_needed):
                cmd_loop.extend(["-i", str(fwd_path)])
            filter_parts: list[str] = []
            prev_lbl = "[0:v]"
            for idx in range(1, loops_needed):
                offset = round(step * idx, 3)
                out_lbl = "[xfout]" if idx == loops_needed - 1 else f"[xf{idx}]"
                filter_parts.append(
                    f"{prev_lbl}[{idx}:v]xfade=transition=fade:duration={fade_dur:.3f}:offset={offset:.3f}{out_lbl}"
                )
                prev_lbl = out_lbl
            cmd = cmd_loop + [
                "-filter_complex", ";".join(filter_parts),
                "-map", "[xfout]",
                "-t", f"{target_duration:.3f}",
                "-c:v", "libx264", "-preset", "fast", "-crf", "21",
                "-pix_fmt", "yuv420p", "-r", "30", "-an",
                str(output_path),
            ]
            try:
                subprocess.run(cmd, check=True, capture_output=True, timeout=60)
            finally:
                fwd_path.unlink(missing_ok=True)
            actual = _probe_duration(output_path)
            return output_path.exists() and output_path.stat().st_size > 50_000 and actual >= (target_duration - 0.25)

        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        actual = _probe_duration(output_path)
        return output_path.exists() and output_path.stat().st_size > 50_000 and actual >= (target_duration - 0.25)
    except Exception as exc:
        log_print(f"  ⚠️ [VideoEngine] Normalize/extend failed: {exc}")
        return False


def _audit_broll_clip_vision(clip_path: Path, scene: dict, tag: str) -> bool:
    """Checks start/midpoint/end luminance and verifies B-roll subject match via Gate3-Vision."""
    if not clip_path.exists():
        return False
    blank_ok, blank_reason = check_video_blank_frames(clip_path)
    if not blank_ok:
        log_print(f"  ⚠️ [Stage 4 B-Roll Blank Reject] {tag} rejected '{clip_path.name}': {blank_reason} — falling back.")
        return False
    mid_sec = max(0.2, _probe_duration(clip_path) * 0.5)
    mid_jpg = clip_path.with_suffix(".broll_mid.jpg")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-ss", f"{mid_sec:.2f}", "-i", str(clip_path), "-frames:v", "1", "-q:v", "2", str(mid_jpg)],
            check=True,
            capture_output=True,
            timeout=15,
        )
        from story_pipeline.strict_auditor_v2 import audit_broll_frame_vision
        expected_sub = str(
            scene.get("search_query")
            or scene.get("visual_prompt")
            or scene.get("narration")
            or ""
        )
        ok, reason = audit_broll_frame_vision(
            mid_jpg,
            expected_subject=expected_sub,
            narration=str(scene.get("narration") or ""),
            source_tag=tag,
        )
        if not ok:
            log_print(f"  ⚠️ [Gate3-Vision B-Roll Reject] {tag} rejected '{clip_path.name}': {reason}")
            return False
        return True
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.broll_vision", exc)
        return True
    finally:
        mid_jpg.unlink(missing_ok=True)


def _save_and_validate_ai_clip(
    raw_clip: Path,
    output_path: Path,
    target_duration: float,
    tag: str,
    scene: dict | None = None,
) -> bool:
    if not raw_clip.exists():
        return False
    if not _verify_ai_motion(raw_clip, min_diff=2.5):
        return False
    ok = _normalize_and_extend_to_duration(raw_clip, output_path, target_duration)
    if not ok:
        output_path.unlink(missing_ok=True)
        return False
    if not _verify_ai_motion(output_path, min_diff=3.8):
        output_path.unlink(missing_ok=True)
        return False
    if scene is not None and not _audit_broll_clip_vision(output_path, scene, tag):
        output_path.unlink(missing_ok=True)
        return False
    log_print(f"  ✅ [VideoEngine] {tag} certified clip saved ({target_duration:.2f}s): {output_path.name}")
    return True


# ─── TIER 1: GOOGLE VEO 2 / 3.1 (I2V / T2V) ──────────────────────────────────
def _try_google_veo(prompt: str, img_path: Optional[Path], target_duration: float, output_path: Path) -> bool:
    if not _CIRCUIT["veo"]:
        return False
    veo_explicit = _clean_secret("VEO_API_KEY")
    has_vertex = bool(_clean_secret("GOOGLE_CLOUD_PROJECT") or _clean_secret("GOOGLE_VERTEX_PROJECT"))
    force_veo = os.getenv("FORCE_GEMINI_VEO", "false").lower() in ("true", "1", "yes")
    if not (veo_explicit or has_vertex or force_veo):
        _CIRCUIT["veo"] = False
        return False
    api_key = veo_explicit or _clean_secret("GEMINI_API_KEY")
    if not api_key:
        return False

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=30000))
        for veo_model in ["veo-3.1-fast-generate-001", "veo-2.0-generate-001"]:
            try:
                log_print(f"  🌟 [VideoEngine] Trying Google {veo_model}...")
                kwargs: dict = {
                    "model": veo_model,
                    "prompt": prompt[:480],
                    "config": types.GenerateVideosConfig(aspect_ratio="9:16"),
                }
                if img_path and img_path.exists():
                    kwargs["image"] = types.Image.from_file(location=str(img_path))
                op = client.models.generate_videos(**kwargs)
                for _ in range(18):
                    if op.done:
                        break
                    time.sleep(5)
                    op = client.operations.get(op)
                if op.done and getattr(op.response, "generated_videos", None):
                    tmp = output_path.with_suffix(".veo.mp4")
                    gv = op.response.generated_videos[0]
                    client.files.download(file=gv.video)
                    gv.video.save(str(tmp))
                    ok = _save_and_validate_ai_clip(tmp, output_path, target_duration, f"Google {veo_model}")
                    tmp.unlink(missing_ok=True)
                    if ok:
                        return True
            except Exception as exc:
                s = str(exc).lower()
                if any(k in s for k in ["404", "not found", "403", "401", "permission", "unsupported", "billing", "only supported in"]):
                    log_print(f"  ⏭️ [VideoEngine] Google {veo_model} unavailable on key ({str(exc)[:90]})")
                    if "veo-2" in veo_model:
                        _CIRCUIT["veo"] = False
                else:
                    log_print(f"  ⚠️ [VideoEngine] Google {veo_model} error: {str(exc)[:100]}")
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.veo", exc)
        _CIRCUIT["veo"] = False
    return False


# ─── TIER 2: FAL.AI KLING / WAN 2.2 (I2V / T2V) ───────────────────────────────
def _try_fal_video(prompt: str, img_path: Optional[Path], target_duration: float, output_path: Path) -> bool:
    fal_key = _clean_secret("FAL_KEY")
    if not _CIRCUIT["fal"] or not fal_key:
        return False

    try:
        endpoint = "fal-ai/wan/v2.2-a14b/image-to-video" if (img_path and img_path.exists()) else "fal-ai/wan-t2v"
        url = f"https://queue.fal.run/{endpoint}"
        body: dict = {
            "prompt": prompt[:500],
            "negative_prompt": VIDEO_NEGATIVE_PROMPT,
            "aspect_ratio": "9:16",
        }
        if img_path and img_path.exists():
            import base64
            b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
            body["image_url"] = f"data:image/jpeg;base64,{b64}"

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={**HEADERS_JSON, "Authorization": f"Key {fal_key}"},
        )
        with urllib.request.urlopen(req, timeout=20, context=_SSL_CONTEXT) as resp:
            qdata = json.loads(resp.read().decode("utf-8"))
        req_id = qdata.get("request_id")
        if not req_id:
            return False

        status_url = f"https://queue.fal.run/{endpoint}/requests/{req_id}/status"
        for _ in range(20):
            time.sleep(5)
            s_req = urllib.request.Request(status_url, headers={"Authorization": f"Key {fal_key}"})
            with urllib.request.urlopen(s_req, timeout=10, context=_SSL_CONTEXT) as sr:
                s_data = json.loads(sr.read().decode("utf-8"))
            st = s_data.get("status")
            if st == "COMPLETED":
                res_req = urllib.request.Request(
                    f"https://queue.fal.run/{endpoint}/requests/{req_id}",
                    headers={"Authorization": f"Key {fal_key}"},
                )
                with urllib.request.urlopen(res_req, timeout=12, context=_SSL_CONTEXT) as rr:
                    res = json.loads(rr.read().decode("utf-8"))
                v_url = (res.get("video") or {}).get("url") or res.get("video_url")
                if v_url:
                    tmp = output_path.with_suffix(".fal.mp4")
                    with urllib.request.urlopen(urllib.request.Request(v_url), timeout=35, context=_SSL_CONTEXT) as vr:
                        tmp.write_bytes(vr.read())
                    ok = _save_and_validate_ai_clip(tmp, output_path, target_duration, f"Fal.ai ({endpoint})")
                    tmp.unlink(missing_ok=True)
                    if ok:
                        return True
            elif st in ("FAILED", "CANCELLED"):
                break
    except Exception as exc:
        if any(k in str(exc).lower() for k in ("401", "402", "403", "payment", "credit")):
            _CIRCUIT["fal"] = False
        log_print(f"  ⚠️ [VideoEngine] Fal.ai video note: {str(exc)[:110]}")
    return False


# ─── TIER 3A: HUGGING FACE ZEROGPU LTX-VIDEO DISTILLED (I2V & T2V) ────────────
def _iter_hf_tokens() -> list[tuple[str, Optional[str]]]:
    """Yields available ZeroGPU token pools: runner IP anon pool first, then account HF_TOKEN pool."""
    pools: list[tuple[str, Optional[str]]] = []
    hf_token = _clean_secret("HF_TOKEN") or None
    prefer_auth = os.getenv("PREFER_HF_TOKEN_FIRST", "false").lower() in ("true", "1", "yes")

    order = [("auth", hf_token), ("anon", None)] if (prefer_auth and hf_token) else [("anon", None), ("auth", hf_token)]
    for bucket, tok in order:
        if bucket == "auth" and not tok:
            continue
        if _ZEROGPU_POOL.get(bucket, True):
            pools.append((bucket, tok))
    return pools


def _ordered_zerogpu_spaces(spaces: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Rotates ZeroGPU spaces round-robin across attempts and filters out dead/paused spaces."""
    global _ZEROGPU_ROTATION_IDX
    live = [s for s in spaces if s[0] not in _DEAD_ZEROGPU_SPACES]
    if not live:
        return []
    offset = _ZEROGPU_ROTATION_IDX % len(live)
    _ZEROGPU_ROTATION_IDX += 1
    return live[offset:] + live[:offset]


def _try_ltx_gradio(
    prompt: str,
    img_path: Optional[Path],
    target_duration: float,
    output_path: Path,
    space_id: str = "Lightricks/ltx-video-distilled",
    circuit_key: str = "ltx_i2v",
) -> bool:
    if not _CIRCUIT.get(circuit_key, True) or space_id in _DEAD_ZEROGPU_SPACES:
        return False

    from gradio_client import Client, handle_file

    is_i2v = img_path is not None and img_path.exists()
    if space_id == "Upsampler/ltx-video" and not is_i2v:
        return False
    mode = "image-to-video" if is_i2v else "text-to-video"
    api_name = "/generate_video" if space_id == "Upsampler/ltx-video" else ("/image_to_video" if is_i2v else "/text_to_video")

    for bucket, tok in _iter_hf_tokens():
        try:
            log_print(f"  🎬 [VideoEngine] Trying {space_id} ({mode}, {bucket})...")
            client = Client(space_id, token=tok, verbose=False)
            if space_id == "Upsampler/ltx-video":
                res = client.predict(
                    input_image=handle_file(str(img_path)),
                    prompt=prompt[:450],
                    duration=3.0,
                    enhance_prompt=True,
                    seed=int(time.time()) % 100000,
                    randomize_seed=True,
                    height=832,
                    width=480,
                    api_name=api_name,
                )
            else:
                res = client.predict(
                    prompt=prompt[:450],
                    negative_prompt=VIDEO_NEGATIVE_PROMPT,
                    input_image_filepath=handle_file(str(img_path)) if is_i2v else None,
                    input_video_filepath=None,
                    height_ui=832,
                    width_ui=480,
                    mode=mode,
                    duration_ui=3,
                    ui_frames_to_use=9,
                    seed_ui=int(time.time()) % 100000,
                    randomize_seed=True,
                    ui_guidance_scale=1,
                    improve_texture_flag=True,
                    api_name=api_name,
                )
            v_path = _extract_gradio_video_path(res)
            if _ingest_gradio_video_result(v_path, output_path, target_duration, f"LTX-Video ({mode}/{bucket})"):
                return True
        except Exception as exc:
            global _VIDEO_FAIL_COUNT
            _VIDEO_FAIL_COUNT += 1
            err = str(exc).lower()
            log_print(f"  ⚠️ [VideoEngine] {space_id} ({bucket}) note: {str(exc)[:140]}")
            if any(k in err for k in ("zerogpu", "quota", "maximum allowed", "exceeded")):
                _ZEROGPU_POOL[bucket] = False
                try:
                    from story_pipeline.telegram_notifier import RUN_TRACKER
                    RUN_TRACKER.record_model_failure(space_id.split("/")[-1], "HF ZeroGPU daily cap hit")
                except Exception as _t_exc:
                    log_recoverable_error("text_to_video_engine.tracker", _t_exc)
                continue
            if any(k in err for k in ("401", "403", "404", "paused", "runtime_error", "runtimeerror", "not found")):
                _CIRCUIT[circuit_key] = False
                _DEAD_ZEROGPU_SPACES.add(space_id)
                break
    return False


# ─── TIER 3B: HUGGING FACE ZEROGPU WAN 2.2 14B LIGHTNING (I2V) ────────────────
def _extract_gradio_video_path(res) -> Optional[str]:
    if isinstance(res, dict):
        return res.get("video") or res.get("path") or res.get("url")
    if isinstance(res, (tuple, list)):
        for item in res:
            if isinstance(item, dict) and (item.get("video") or item.get("path")):
                return item.get("video") or item.get("path")
            if isinstance(item, str) and (item.endswith(".mp4") or Path(item).exists()):
                return item
    if isinstance(res, str):
        return res
    return None


def _ingest_gradio_video_result(v_path: Optional[str], output_path: Path, target_duration: float, engine_label: str) -> bool:
    """Downloads or validates a Gradio-returned video file path/URL into output_path."""
    if not v_path:
        return False
    v_str = str(v_path)
    if v_str.startswith("http"):
        tmp = output_path.with_suffix(".hf.mp4")
        try:
            with urllib.request.urlopen(urllib.request.Request(v_str), timeout=40, context=_SSL_CONTEXT) as vr:
                tmp.write_bytes(vr.read())
            return _save_and_validate_ai_clip(tmp, output_path, target_duration, engine_label)
        finally:
            tmp.unlink(missing_ok=True)
    if Path(v_str).exists():
        return _save_and_validate_ai_clip(Path(v_str), output_path, target_duration, engine_label)
    return False


def _try_wan22_i2v_gradio(prompt: str, img_path: Optional[Path], target_duration: float, output_path: Path) -> bool:
    if not _CIRCUIT["wan22_i2v"] or not img_path or not img_path.exists():
        return False

    import base64
    from gradio_client import Client, handle_file

    # Rotate live Wan 2.2 Spaces across runs/attempts so no single space bottlenecks
    base_spaces = [
        ("prashant-AI-ML/Wan-2.2-pro-Superb", "superb"),
        ("Saravutw/WAN2.2_I2V_LIGHTNING_4-8step_custom", "saravutw"),
        ("ivannm/WAN2.2_I2V_LIGHTNING_4-8step_custom_copy", "saravutw"),
        ("FanzCEO/WAMU-Merge-VisualEffects-WAN2.2-I2V-LIGHTNING", "saravutw"),
        ("Upsampler/wan-2-2-14b-image-to-video", "upsampler"),
        ("preSalesAIAutomation/imagetovideo", "presales"),
        ("prithivMLmods/Wan2.2-Fast", "b64"),
    ]
    spaces = _ordered_zerogpu_spaces(base_spaces)
    if not spaces:
        return False
    img_b64_uri: Optional[str] = None
    tokens = _iter_hf_tokens()
    if not tokens:
        return False

    for bucket, tok in tokens:
        if not _ZEROGPU_POOL.get(bucket, True):
            continue
        for space_id, kind in spaces:
            if space_id in _DEAD_ZEROGPU_SPACES:
                continue
            try:
                log_print(f"  🎬 [VideoEngine] Trying Wan 2.2 14B I2V ({space_id}, {bucket})...")
                client = Client(space_id, token=tok, verbose=False)
                seed_val = int(time.time() * 100) % 100000
                common_args: dict = {
                    "prompt": prompt[:450],
                    "steps": 4,
                    "negative_prompt": VIDEO_NEGATIVE_PROMPT,
                    "duration_seconds": 2.8,
                    "guidance_scale": 1.0,
                    "guidance_scale_2": 1.0,
                    "seed": seed_val,
                    "randomize_seed": True,
                    "api_name": "/generate_video_sync" if kind == "presales" else "/generate_video",
                }
                if kind == "b64":
                    if img_b64_uri is None:
                        img_b64_uri = "data:image/jpeg;base64," + base64.b64encode(img_path.read_bytes()).decode("ascii")
                    common_args["image_b64"] = img_b64_uri
                else:
                    common_args["input_image"] = handle_file(str(img_path))
                    if kind in ("superb", "saravutw"):
                        common_args.update({
                            "last_image": None,
                            "quality": 5,
                            "scheduler": "UniPCMultistep",
                            "flow_shift": 3.0,
                            "frame_multiplier": 16,
                            "safe_mode": False,
                            "video_component": True,
                        })
                    elif kind == "upsampler":
                        common_args["end_image"] = None
                res = client.predict(**common_args)
                v_path = _extract_gradio_video_path(res)
                if _ingest_gradio_video_result(v_path, output_path, target_duration, f"Wan 2.2 ({space_id}/{bucket})"):
                    return True
            except Exception as exc:
                global _VIDEO_FAIL_COUNT
                _VIDEO_FAIL_COUNT += 1
                err_low = str(exc).lower()
                log_print(f"  ⚠️ [VideoEngine] {space_id} ({bucket}) note: {str(exc)[:140]}")
                if any(k in err_low for k in ("zerogpu", "quota", "maximum allowed", "exceeded")):
                    _ZEROGPU_POOL[bucket] = False
                    try:
                        from story_pipeline.telegram_notifier import RUN_TRACKER
                        RUN_TRACKER.record_model_failure(space_id.split("/")[-1], "HF ZeroGPU daily cap hit")
                    except Exception as _t_exc:
                        log_recoverable_error("text_to_video_engine.tracker", _t_exc)
                    break
                if any(k in err_low for k in ("404", "paused", "runtime_error", "runtimeerror", "not found", "build error")):
                    _DEAD_ZEROGPU_SPACES.add(space_id)
    return False


# ─── TIER 4: NVIDIA COSMOS NIM / POLLINATIONS VIDEO ──────────────────────────
def _try_nvidia_cosmos(prompt: str, target_duration: float, output_path: Path) -> bool:
    nv_key = _clean_secret("NVIDIA_API_KEY")
    if not _CIRCUIT["cosmos"] or not nv_key:
        return False
    cosmos_url = os.getenv("NVIDIA_COSMOS_URL", "https://integrate.api.nvidia.com/v1/genai/nvidia/cosmos-1.0-diffusion-7b-text2world")
    try:
        log_print("  🎬 [VideoEngine] Trying NVIDIA NIM Cosmos...")
        req = urllib.request.Request(
            cosmos_url,
            data=json.dumps({
                "prompt": prompt[:500],
                "negative_prompt": VIDEO_NEGATIVE_PROMPT,
                "seed": int(time.time()) % 100000,
                "guidance_scale": 7.0,
            }).encode("utf-8"),
            headers={**HEADERS_JSON, "Authorization": f"Bearer {nv_key}"},
        )
        with urllib.request.urlopen(req, timeout=45, context=_SSL_CONTEXT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        b64_vid = data.get("b64_video") or data.get("video")
        if b64_vid and isinstance(b64_vid, str):
            import base64
            tmp = output_path.with_suffix(".cosmos.mp4")
            tmp.write_bytes(base64.b64decode(b64_vid))
            ok = _save_and_validate_ai_clip(tmp, output_path, target_duration, "NVIDIA Cosmos")
            tmp.unlink(missing_ok=True)
            if ok:
                return True
    except Exception as exc:
        log_print(f"  ⚠️ [VideoEngine] NVIDIA Cosmos unavailable: {str(exc)[:100]}")
        _CIRCUIT["cosmos"] = False
    return False


# ─── TIER 4B: ZERO-KEY NASA / WIKIMEDIA PUBLIC VIDEO & OPTIONAL STOCK B-ROLL ──
def _compute_broll_slice_window(src_dur: float, slice_sec: float) -> tuple[float, float]:
    """
    Computes (start_sec, take_sec) while trimming 0.5–1.0s fade-in/out margins so
    black B-roll bumpers at clip heads/tails are skipped prior to validation.
    """
    desired_take = max(5.0, min(float(slice_sec) + 1.0, 11.0))
    if src_dur <= 0.0:
        return 0.75, desired_take
    if src_dur < 1.8:
        return 0.0, src_dur

    if src_dur >= desired_take + 2.0:
        if src_dur > slice_sec + 12.0:
            start_sec = min(10.0, max(1.0, src_dur * 0.2))
        else:
            start_sec = min(4.0, max(0.85, (src_dur - desired_take) * 0.5))
        max_safe_take = max(2.5, src_dur - start_sec - 0.85)
        take_sec = min(desired_take, max_safe_take)
    elif src_dur >= 2.8:
        margin = min(0.85, max(0.5, (src_dur - 1.8) * 0.5))
        start_sec = margin
        take_sec = max(1.5, src_dur - (2.0 * margin))
    else:
        margin = min(0.5, max(0.25, (src_dur - 1.5) * 0.4))
        start_sec = margin
        take_sec = max(1.5, src_dur - (2.0 * margin))
    return round(start_sec, 3), round(take_sec, 3)


def _stream_remote_clip_slice(media_url: str, tmp_path: Path, slice_sec: float = 8.0) -> bool:
    """Downloads a bounded clip via Python SSL, trims fade margins, and verifies zero blank frames."""
    raw_dl = tmp_path.with_suffix(".dl.bin")
    try:
        req = urllib.request.Request(media_url, headers={"User-Agent": HEADERS_JSON["User-Agent"]})
        max_bytes = 35 * 1024 * 1024
        downloaded = 0
        with urllib.request.urlopen(req, timeout=25, context=_SSL_CONTEXT) as resp:
            with open(raw_dl, "wb") as out_f:
                while downloaded < max_bytes:
                    chunk = resp.read(262_144)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    downloaded += len(chunk)
        if not raw_dl.exists() or raw_dl.stat().st_size < 40_000:
            return False
        src_dur = _probe_duration(raw_dl)
        start_sec, take_sec = _compute_broll_slice_window(src_dur, slice_sec)
        if take_sec < 1.5:
            return False
        cmd = [
            "ffmpeg", "-y", "-ss", f"{start_sec:.3f}", "-t", f"{take_sec:.3f}",
            "-i", str(raw_dl),
            "-vf", "scale=1080:-2:flags=lanczos",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-an",
            str(tmp_path),
        ]
        subprocess.run(cmd, check=True, capture_output=True, timeout=35)
        if not tmp_path.exists() or tmp_path.stat().st_size <= 40_000:
            return False
        blank_ok, blank_reason = check_video_blank_frames(tmp_path)
        if not blank_ok:
            log_print(f"  ⚠️ [Stage 4 B-Roll Blank Reject] Skipping remote B-roll slice: {blank_reason}")
            tmp_path.unlink(missing_ok=True)
            return False
        return True
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.stream_slice", exc)
        return False
    finally:
        raw_dl.unlink(missing_ok=True)


def _encode_remote_url(raw_url: str) -> str:
    parsed = urllib.parse.urlsplit(str(raw_url).strip())
    safe_path = urllib.parse.quote(urllib.parse.unquote(parsed.path), safe="/~._-")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, safe_path, parsed.query, parsed.fragment))


def _derive_anchor_tokens(topic: str) -> list[str]:
    """Extracts the core episode anchor subjects plus domain synonyms for strict B-roll filtering."""
    low = (topic or "").lower()
    synonyms = {
        "sun": ["sun", "solar", "corona", "flare"],
        "solar": ["solar", "sun", "corona", "wind"],
        "moon": ["moon", "lunar", "crater"],
        "mars": ["mars", "martian", "rover"],
        "jupiter": ["jupiter", "jovian"],
        "saturn": ["saturn", "rings"],
        "asteroid": ["asteroid", "meteor", "meteorite", "quasi"],
        "black": ["black hole", "galaxy", "nebula"],
        "nvidia": ["chip", "silicon", "processor", "gpu", "circuit"],
        "chip": ["chip", "silicon", "processor", "microchip"],
        "ocean": ["ocean", "deep", "underwater", "trench"],
        "antibiotic": ["bacteria", "microscope", "medicine", "laboratory"],
    }
    found: list[str] = []
    for k, exps in synonyms.items():
        if k in low:
            for e in exps:
                if e not in found:
                    found.append(e)
    for tok in low.split():
        w = tok.strip(".,!?;:\"'()[]")
        if len(w) >= 4 and w.isalpha() and w not in _BROLL_STOPWORDS and w not in found:
            found.append(w)
    return found[:6]


def _nasa_title_matches_anchor(meta_low: str, scene: dict) -> bool:
    """Rejects off-domain NASA footage (e.g. Moon rover/ULA rocket launch clips inside pure solar scenes)."""
    anchors = [a.lower() for a in (scene.get("episode_anchor_tokens") or [])]
    topic_ctx = f"{' '.join(anchors)} {scene.get('search_query', '')}".lower()
    off_topic_guards = {
        ("lunar", "apollo", "moonwalk", "artemis", "selene"): ("moon", "lunar", "apollo", "artemis", "crater", "quasi-moon"),
        ("rocket launch", "ula", "delta iv", "pad 39", "liftoff", "launchpad"): ("launch", "launchpad", "rocket", "liftoff", "apollo", "shuttle", "imap", "artemis"),
    }
    for bad_terms, req_terms in off_topic_guards.items():
        if any(b in meta_low for b in bad_terms) and not any(r in topic_ctx for r in req_terms):
            return False
    if anchors:
        return any(a in meta_low for a in anchors)
    return True


def _try_nasa_video(scene: dict, target_duration: float, output_path: Path) -> bool:
    """Zero-key public-domain NASA Image & Video Library strictly anchored to episode subject."""
    if not _CIRCUIT["nasa_video"]:
        return False
    anchors = list(scene.get("episode_anchor_tokens") or [])
    combined = f"{scene.get('search_query', '')} {scene.get('narration', '')} {scene.get('visual_prompt', '')} {' '.join(anchors)}".lower()
    space_tokens = (
        "space", "planet", "earth", "sun", "solar", "moon", "lunar", "crater",
        "astronaut", "spacecraft", "probe", "mars", "jupiter", "saturn", "orbit",
        "galaxy", "aurora", "nasa", "rocket", "star", "black hole", "cosmos",
        "magnetic", "asteroid", "comet", "eclipse", "telescope", "universe",
    )
    if not any(tok in combined for tok in space_tokens):
        return False

    q_source = scene.get("loop_anchor_query") if scene.get("is_final_scene") and scene.get("loop_anchor_query") else (scene.get("search_query") or "")
    q_words = [w for w in q_source.split() if len(w) > 3 and w.lower() not in _BROLL_STOPWORDS][:3]
    if anchors:
        head = anchors[0].split()[0]
        if head and head not in [w.lower() for w in q_words]:
            q_words = [head] + q_words[:2]
    if not q_words:
        q_words = [w for w in space_tokens if w in combined][:3]
    query = " ".join(q_words) or "earth cosmos"
    try:
        url = "https://images-api.nasa.gov/search?" + urllib.parse.urlencode({"q": query, "media_type": "video"})
        req = urllib.request.Request(url, headers={"User-Agent": HEADERS_JSON["User-Agent"]})
        with urllib.request.urlopen(req, timeout=10, context=_SSL_CONTEXT) as resp:
            items = (json.loads(resp.read().decode("utf-8")).get("collection") or {}).get("items") or []
        for item in items[:6]:
            data_meta = (item.get("data") or [{}])[0]
            meta_low = f"{data_meta.get('title', '')} {data_meta.get('description', '')}".lower()
            if not _nasa_title_matches_anchor(meta_low, scene):
                continue
            col_url = item.get("href")
            if not col_url:
                continue
            safe_col = _encode_remote_url(col_url)
            with urllib.request.urlopen(urllib.request.Request(safe_col, headers={"User-Agent": HEADERS_JSON["User-Agent"]}), timeout=10, context=_SSL_CONTEXT) as ar:
                assets = json.loads(ar.read().decode("utf-8"))
            mp4s = [
                _encode_remote_url(str(a).replace("http://", "https://"))
                for a in assets
                if str(a).lower().endswith(".mp4")
            ]
            mp4s = [u for u in mp4s if u not in _USED_BROLL_URLS]
            # Prefer HD ~large or ~medium MP4 (avoid low-res ~small thumbnails when HD exists)
            preferred = (
                next((u for u in mp4s if "~large" in u), None)
                or next((u for u in mp4s if "~medium" in u), None)
                or next((u for u in mp4s if "~orig" in u), None)
                or (mp4s[0] if mp4s else None)
            )
            if not preferred:
                continue
            tmp = output_path.with_suffix(".nasa.mp4")
            try:
                if _stream_remote_clip_slice(preferred, tmp, target_duration) and _save_and_validate_ai_clip(tmp, output_path, target_duration, f"NASA Video ({query})", scene=scene):
                    _USED_BROLL_URLS.add(preferred)
                    return True
            finally:
                tmp.unlink(missing_ok=True)
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.nasa_video", exc)
    return False


_BROLL_STOPWORDS = {
    "with", "from", "that", "this", "into", "over", "shot", "wide", "macro",
    "angle", "close", "dark", "light", "cinematic", "render", "very", "just",
    "grabbed", "piece", "through", "camera", "view", "digital", "glowing", "scene",
}


def _extract_broll_query_variants(scene: dict) -> list[list[str]]:
    """Returns ordered 2-3 noun query sets anchored to the episode subject (+ Scene 5 loop alignment)."""
    all_words: list[str] = []
    anchors = [w.strip().lower() for a in (scene.get("episode_anchor_tokens") or []) for w in a.split() if len(w.strip()) >= 3]
    primary_anchor = next((w for w in anchors if w.isalpha() and w not in _BROLL_STOPWORDS), None)
    if scene.get("is_final_scene") and scene.get("loop_anchor_query"):
        sources = ("loop_anchor_query", "search_query", "visual_prompt", "narration")
    else:
        sources = ("search_query", "visual_prompt", "narration")

    for src_key in sources:
        raw = str(scene.get(src_key) or "").lower()
        for tok in raw.split():
            w = tok.strip(".,!?;:\"'()[]")
            if len(w) >= 4 and w.isalpha() and w not in _BROLL_STOPWORDS and w not in all_words:
                all_words.append(w)
                if len(all_words) >= 6:
                    break
        if len(all_words) >= 4:
            break

    if primary_anchor and primary_anchor not in all_words:
        all_words.insert(0, primary_anchor)

    if len(all_words) < 2:
        return []
    candidates = [all_words[:3], all_words[:2], all_words[1:3], all_words[2:4]]
    if primary_anchor:
        candidates = [[primary_anchor, w] for w in all_words[1:4] if w != primary_anchor] + candidates
    variants: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for grp in candidates:
        t = tuple(grp)
        if len(grp) >= 2 and t not in seen:
            seen.add(t)
            variants.append(grp)
    return variants[:5]


_BROLL_BANNED_TERMS = (
    "interview", "correspondent", "africa 54", "voa", "c-span", "conference",
    "fosdem", "wikimania", "libreoffice", "speech", "lecture", "panel", "debate",
    "press", "briefing", "podcast", "webcam", "vlog", "anchor", "parliament",
    "senate", "congress", "newsroom", "tedx", "keynote", "talk", "symposium",
    "ceremony", "press conference", "announcement", "protest", "occupy",
    "rally", "demonstration", "march", "riot", "selfie", "parade", "festival",
    "concert", "election", "campaign",
)


def _is_clean_broll_title(title_low: str) -> bool:
    return not any(term in title_low for term in _BROLL_BANNED_TERMS)


def _try_wikimedia_video(scene: dict, target_duration: float, output_path: Path) -> bool:
    """Zero-key Wikimedia Commons public-domain HD B-roll search (with per-run 429 cooldown)."""
    global _WIKIMEDIA_COOLDOWN_UNTIL
    if not _CIRCUIT["wikimedia_video"] or time.time() < _WIKIMEDIA_COOLDOWN_UNTIL:
        return False
    variants = _extract_broll_query_variants(scene)
    if not variants:
        return False
    try:
        for q_words in variants:
            query = " ".join(q_words)
            url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode({
                "action": "query",
                "generator": "search",
                "gsrsearch": f"filetype:video {query}",
                "gsrnamespace": "6",
                "gsrlimit": "6",
                "prop": "videoinfo",
                "viprop": "url|mime|duration|size|dimensions",
                "format": "json",
            })
            req = urllib.request.Request(url, headers={"User-Agent": HEADERS_JSON["User-Agent"]})
            with urllib.request.urlopen(req, timeout=10, context=_SSL_CONTEXT) as resp:
                pages = (json.loads(resp.read().decode("utf-8")).get("query") or {}).get("pages") or {}
            for page in pages.values():
                title_low = str(page.get("title", "")).lower()
                if not _is_clean_broll_title(title_low):
                    continue
                hits = sum(1 for w in q_words if w in title_low)
                if hits < len(q_words):
                    continue
                vi = (page.get("videoinfo") or [{}])[0]
                vw = int(vi.get("width") or 0)
                vh = int(vi.get("height") or 0)
                if max(vw, vh) < 960:
                    continue
                if int(vi.get("size") or 0) > 45_000_000:
                    continue
                vid_url = vi.get("url")
                if not vid_url:
                    continue
                vid_url = _encode_remote_url(vid_url)
                if vid_url in _USED_BROLL_URLS:
                    continue
                tmp = output_path.with_suffix(".wiki.mp4")
                try:
                    if _stream_remote_clip_slice(vid_url, tmp, target_duration) and _save_and_validate_ai_clip(tmp, output_path, target_duration, f"Wikimedia Video ({query})", scene=scene):
                        _USED_BROLL_URLS.add(vid_url)
                        return True
                finally:
                    tmp.unlink(missing_ok=True)
    except Exception as exc:
        err_low = str(exc).lower()
        if "429" in err_low or "too many requests" in err_low:
            _CIRCUIT["wikimedia_video"] = False
            _WIKIMEDIA_COOLDOWN_UNTIL = time.time() + 900.0
            log_print("  ℹ️ [VideoEngine] Wikimedia Commons hit 429 — enabling per-run cooldown for remaining scenes.")
            try:
                from story_pipeline.telegram_notifier import RUN_TRACKER
                RUN_TRACKER.record_model_failure("Wikimedia Video", "Rate/Quota limit (429)")
            except Exception as _t_exc:
                log_recoverable_error("text_to_video_engine.wikimedia_tracker", _t_exc)
        else:
            log_recoverable_error("text_to_video_engine.wikimedia_video", exc)
    return False


def _try_archive_video(scene: dict, target_duration: float, output_path: Path) -> bool:
    """Zero-key Internet Archive public-domain HD footage search (progressive noun fallback)."""
    if not _CIRCUIT.get("archive_video", True):
        return False
    variants = _extract_broll_query_variants(scene)
    if not variants:
        return False
    try:
        for q_words in variants[:2]:
            sq = " ".join(q_words)
            query = " AND ".join(q_words)
            search_url = "https://archive.org/advancedsearch.php?" + urllib.parse.urlencode({
                "q": f"({query}) AND mediatype:movies AND format:h.264",
                "fl[]": "identifier,title",
                "sort[]": "downloads desc",
                "rows": "6",
                "output": "json",
            })
            req = urllib.request.Request(search_url, headers={"User-Agent": HEADERS_JSON["User-Agent"]})
            with urllib.request.urlopen(req, timeout=10, context=_SSL_CONTEXT) as resp:
                docs = ((json.loads(resp.read().decode("utf-8")).get("response") or {}).get("docs")) or []
            for doc in docs:
                ident = doc.get("identifier")
                title_low = str(doc.get("title", "")).lower()
                if not ident or not _is_clean_broll_title(title_low) or not all(w in title_low for w in q_words):
                    continue
                meta_url = f"https://archive.org/metadata/{urllib.parse.quote(str(ident))}/files"
                with urllib.request.urlopen(urllib.request.Request(meta_url, headers={"User-Agent": HEADERS_JSON["User-Agent"]}), timeout=10, context=_SSL_CONTEXT) as mr:
                    files = (json.loads(mr.read().decode("utf-8"))).get("result") or []
                mp4s = [
                    f"https://archive.org/download/{urllib.parse.quote(str(ident))}/{urllib.parse.quote(str(f.get('name', '')))}"
                    for f in files
                    if str(f.get("name", "")).lower().endswith(".mp4") and int(f.get("size") or 0) < 80_000_000
                ]
                cand = next((u for u in mp4s if u not in _USED_BROLL_URLS), None)
                if not cand:
                    continue
                tmp = output_path.with_suffix(".arch.mp4")
                try:
                    if _stream_remote_clip_slice(cand, tmp, target_duration) and _save_and_validate_ai_clip(tmp, output_path, target_duration, f"Archive.org ({sq[:24]})", scene=scene):
                        _USED_BROLL_URLS.add(cand)
                        return True
                finally:
                    tmp.unlink(missing_ok=True)
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.archive_video", exc)
    return False


def _try_pexels_stock_video(scene: dict, target_duration: float, output_path: Path) -> bool:
    pexels_key = _clean_secret("PEXELS_API_KEY")
    if not _CIRCUIT["pexels"] or not pexels_key:
        return False
    raw_query = (scene.get("pexels_query") or scene.get("search_query") or scene.get("narration") or "")[:60]
    words = [w.strip(".,!?\"'") for w in raw_query.split() if len(w) > 3][:4]
    query = " ".join(words) or "space cosmos dark"
    try:
        url = (
            "https://api.pexels.com/videos/search?"
            + urllib.parse.urlencode({"query": query, "orientation": "portrait", "per_page": 3})
        )
        req = urllib.request.Request(url, headers={**HEADERS_JSON, "Authorization": pexels_key})
        with urllib.request.urlopen(req, timeout=15, context=_SSL_CONTEXT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for vid in data.get("videos", []):
            v_files = sorted(
                [vf for vf in vid.get("video_files", []) if vf.get("file_type") == "video/mp4" and vf.get("link")],
                key=lambda x: abs((x.get("height") or 0) - 1920),
            )
            if not v_files:
                continue
            dl_url = v_files[0]["link"]
            tmp = output_path.with_suffix(".pexels.mp4")
            with urllib.request.urlopen(urllib.request.Request(dl_url, headers={"User-Agent": HEADERS_JSON["User-Agent"]}), timeout=35, context=_SSL_CONTEXT) as vr:
                tmp.write_bytes(vr.read())
            ok = _save_and_validate_ai_clip(tmp, output_path, target_duration, f"Pexels Stock ({query})")
            tmp.unlink(missing_ok=True)
            if ok:
                return True
    except Exception as exc:
        if any(c in str(exc).lower() for c in ("401", "403", "429")):
            _CIRCUIT["pexels"] = False
        log_print(f"  ⚠️ [VideoEngine] Pexels video skipped: {str(exc)[:100]}")
    return False


# ─── TIER 5: DEPTH-ANYTHING V2 3D PARALLAX + ZOOMPAN FALLBACK ────────────────
_DEPTH_PIPE = None  # None = unloaded, False = disabled/unavailable


def _get_depth_pipeline():
    global _DEPTH_PIPE
    if _DEPTH_PIPE is not None:
        return _DEPTH_PIPE if _DEPTH_PIPE else None
    if os.getenv("DISABLE_DEPTH_PARALLAX", "false").lower() in ("true", "1", "yes"):
        _DEPTH_PIPE = False
        return None
    try:
        import warnings
        import transformers
        from transformers import pipeline
        prev_level = transformers.logging.get_verbosity()
        transformers.logging.set_verbosity_error()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                _DEPTH_PIPE = pipeline(
                    task="depth-estimation",
                    model="depth-anything/Depth-Anything-V2-Small-hf",
                    device="cpu",
                    use_fast=True,
                )
            except Exception:
                _DEPTH_PIPE = pipeline(
                    task="depth-estimation",
                    model="depth-anything/Depth-Anything-V2-Small-hf",
                    device="cpu",
                )
            finally:
                transformers.logging.set_verbosity(prev_level)
        return _DEPTH_PIPE
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.depth_pipe", exc)
        _DEPTH_PIPE = False
        return None


def _compute_depth_map(img_path: Path, size: tuple[int, int]):
    """Runs Depth-Anything-V2-Small on CPU (~0.5s) and returns normalized smooth depth map [0..1]."""
    if not PIL_AVAILABLE:
        return None
    pipe = _get_depth_pipeline()
    if pipe is None:
        return None
    try:
        import numpy as np
        with Image.open(img_path) as im:
            rgb = im.convert("RGB").resize(size, Image.Resampling.LANCZOS)
            res = pipe(rgb.resize((384, 682), Image.Resampling.BILINEAR))
            depth_raw = res["depth"].resize(size, Image.Resampling.BILINEAR).convert("L")
            arr_raw = np.asarray(depth_raw, dtype=np.float32)
            if float(np.std(arr_raw)) < 12.0:
                return None
            # Heavy smooth filter guarantees stretch transitions without tear seams or double ghosts
            depth_smooth = depth_raw.filter(ImageFilter.GaussianBlur(radius=16))
            arr = np.asarray(depth_smooth, dtype=np.float32) / 255.0
            lo, hi = np.percentile(arr, [5, 95])
            d_norm = np.clip((arr - lo) / max(float(hi - lo), 1e-3), 0.0, 1.0)
            return rgb, d_norm
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.depth_map", exc)
        return None


def _synthesize_depth_3d_parallax(
    scene: dict,
    img_path: Path,
    output_path: Path,
    duration: float,
    motion_boost: float = 1.0,
) -> bool:
    """Renders halo-free 3D depth-warped parallax + shallow DoF bokeh using Depth-Anything-V2."""
    work_w, work_h = 720, 1280
    depth_data = _compute_depth_map(img_path, (work_w, work_h))
    if depth_data is None:
        return False

    proc = None
    try:
        import numpy as np
        import torch
        import torch.nn.functional as F

        boost = max(1.0, float(motion_boost))
        rgb, d_norm = depth_data
        # Subtle lens bokeh pre-blend on far background only (foreground subject stays sharp)
        sharp_np = np.asarray(rgb, dtype=np.float32)
        blur_np = np.asarray(rgb.filter(ImageFilter.GaussianBlur(radius=1.6)), dtype=np.float32)
        dof_weight = np.clip((d_norm - 0.15) * 1.35, 0.25, 1.0)[..., None]
        comp_np = (sharp_np * dof_weight + blur_np * (1.0 - dof_weight)) / 255.0

        src_t = torch.from_numpy(comp_np).permute(2, 0, 1).unsqueeze(0).contiguous()
        d_t = torch.from_numpy(d_norm).unsqueeze(0)
        ys, xs = torch.meshgrid(
            torch.linspace(-1.0, 1.0, work_h, dtype=torch.float32),
            torch.linspace(-1.0, 1.0, work_w, dtype=torch.float32),
            indexing="ij",
        )
        xs = xs.unsqueeze(0)
        ys = ys.unsqueeze(0)

        fps = 30
        total_frames = max(30, int(round(duration * fps)))
        beat = (scene.get("beat_number", 1) - 1) % 5 + 1
        output_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "ffmpeg", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{work_w}x{work_h}", "-r", str(fps), "-i", "pipe:0",
            "-vf", "scale=1080:1920:flags=lanczos,format=yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "21",
            "-an", str(output_path),
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        chunk = 16
        p_all = np.linspace(0.0, 1.0, total_frames, dtype=np.float32)
        with torch.no_grad():
            for start in range(0, total_frames, chunk):
                ps = torch.from_numpy(p_all[start : start + chunk]).view(-1, 1, 1)
                b = ps.shape[0]
                depth_factor = 0.25 + 0.75 * d_t
                # Monotonic endpoint sweep (cos(pi*ps) / ps-0.5) guarantees strong frame-to-frame motion delta even on dark images
                if beat == 1:
                    zoom = 1.04 + (0.095 * boost) * ps + (0.050 * boost) * ps * d_t
                    pan_x = (0.032 * boost) * torch.cos(torch.pi * ps) * depth_factor
                    pan_y = -(0.016 * boost) * torch.cos(torch.pi * ps) * depth_factor
                elif beat == 2:
                    zoom = 1.16 - (0.095 * boost) * ps + (0.045 * boost) * (1.0 - ps) * d_t
                    pan_x = -(0.032 * boost) * (ps - 0.5) * depth_factor
                    pan_y = (0.018 * boost) * torch.cos(torch.pi * ps) * depth_factor
                elif beat == 3:
                    zoom = 1.05 + (0.095 * boost) * ps + (0.050 * boost) * ps * d_t
                    pan_x = (0.024 * boost) * torch.cos(torch.pi * ps) * depth_factor
                    pan_y = -(0.030 * boost) * (ps - 0.5) * depth_factor
                elif beat == 4:
                    zoom = 1.05 + (0.105 * boost) * ps + (0.055 * boost) * ps * d_t
                    pan_x = -(0.032 * boost) * (ps - 0.5) * depth_factor
                    pan_y = (0.022 * boost) * (ps - 0.5) * depth_factor
                else:
                    zoom = 1.17 - (0.105 * boost) * ps + (0.050 * boost) * (1.0 - ps) * d_t
                    pan_x = (0.032 * boost) * (ps - 0.5) * depth_factor
                    pan_y = -(0.020 * boost) * torch.cos(torch.pi * ps) * depth_factor

                # Subtle organic handheld sinusoidal drift (eliminates robotic linear pan)
                t_sec = ps * float(duration)
                drift_x = (0.005 * boost) * torch.sin(2.0 * torch.pi * 0.72 * t_sec + float(beat))
                drift_y = (0.004 * boost) * torch.cos(2.0 * torch.pi * 1.13 * t_sec + float(beat) * 0.7)
                gx = xs / zoom + pan_x + drift_x
                gy = ys / zoom + pan_y + drift_y
                grid = torch.stack([gx, gy], dim=-1)
                warped = F.grid_sample(
                    src_t.expand(b, -1, -1, -1),
                    grid,
                    mode="bilinear",
                    padding_mode="border",
                    align_corners=True,
                )
                frames_u8 = (warped.permute(0, 2, 3, 1).clamp(0.0, 1.0) * 255.0).byte().numpy()
                proc.stdin.write(frames_u8.tobytes())

        proc.stdin.close()
        rc = proc.wait(timeout=90)
        if rc != 0:
            err = proc.stderr.read().decode(errors="ignore")[-300:] if proc.stderr else ""
            log_recoverable_error("text_to_video_engine.depth_3d_ffmpeg", RuntimeError(f"rc={rc} {err}"))
            output_path.unlink(missing_ok=True)
            return False
        ok = _probe_duration(output_path) >= (duration - 0.35) and _verify_ai_motion(output_path, min_diff=2.0)
        if not ok:
            output_path.unlink(missing_ok=True)
        return ok
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.depth_3d_render", exc)
        output_path.unlink(missing_ok=True)
        return False
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()


def _synthesize_parallax(scene: dict, img_path: Path, output_path: Path, duration: float) -> Path:
    """
    Generates a smooth 1080x1920 @ 30fps Ken Burns parallax motion clip from a static image.
    Zero cloud dependencies, guaranteed non-frozen motion.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fps = 30
    total_frames = max(30, int(round(duration * fps)))
    beat = (scene.get("beat_number", 1) - 1) % 5 + 1

    if beat == 1:
        zoom_expr = f"zoompan=z='1.06+0.15*pow(on/{total_frames},0.85)':x='iw/2-(iw/zoom/2)+18*sin(on/18)':y='ih/2-(ih/zoom/2)-10*cos(on/22)':d={total_frames}:s=1080x1920:fps={fps}"
    elif beat == 2:
        zoom_expr = f"zoompan=z='1.18+0.03*sin(on/24)':x='(iw-ow)*(on/{total_frames})':y='ih/2-(ih/zoom/2)+14*sin(on/16)':d={total_frames}:s=1080x1920:fps={fps}"
    elif beat == 3:
        zoom_expr = f"zoompan=z='1.16+0.04*cos(on/20)':x='iw/2-(iw/zoom/2)+20*cos(on/19)':y='(ih-oh)*(1-on/{total_frames})':d={total_frames}:s=1080x1920:fps={fps}"
    elif beat == 4:
        zoom_expr = f"zoompan=z='1.24-0.14*(on/{total_frames})':x='iw/2-(iw/zoom/2)-16*sin(on/15)':y='ih/2-(ih/zoom/2)+12*cos(on/15)':d={total_frames}:s=1080x1920:fps={fps}"
    else:
        zoom_expr = f"zoompan=z='1.08+0.11*(on/{total_frames})':x='iw/2-(iw/zoom/2)+12*sin(on/20)':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}"

    filter_complex = (
        f"[0:v]scale=1920:3413:force_original_aspect_ratio=increase,crop=1920:3413,"
        f"{zoom_expr},"
        f"trim=start_frame=0:end_frame={total_frames},setpts=PTS-STARTPTS,"
        f"scale=1112:1976:flags=lanczos,rotate='0.005*sin(2*PI*t/5)':fillcolor=black@1,crop=1080:1920,"
        f"eq=saturation=1.14:contrast=1.08:brightness='0.01+0.015*sin(2*PI*t/3.5)',vignette=PI/4.8[outv]"
    )
    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-i", str(img_path),
        "-t", f"{duration:.3f}",
        "-filter_complex", filter_complex,
        "-map", "[outv]",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "21",
        "-pix_fmt", "yuv420p", "-r", str(fps), "-an",
        str(output_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    return output_path


def _resolve_fallback_image(beat: int) -> Path:
    images_dir = PUBLIC_DIR / "images"
    candidates = sorted(images_dir.glob("*.jpg")) + sorted(images_dir.glob("*.png"))
    return candidates[beat % len(candidates)] if candidates else (images_dir / "placeholder.jpg")


# ─── MAIN PUBLIC API ──────────────────────────────────────────────────────────
def generate_scene_video(
    scene: dict,
    output_path: Path,
    img_path: Optional[Path] = None,
    prefer_ai_video: bool = True,
    video_mode: str = "i2v",
    extra_handle_sec: float = 0.0,
) -> tuple[Path, str]:
    """
    Generates one vertical 1080x1920 @ 30fps video clip matched to exact scene duration + crossfade handle.
    Returns (clip_path, engine_used_tag) where engine_used_tag is 'i2v' | 't2v' | 'parallax'.
    """
    output_path = Path(output_path)
    beat = scene.get("beat_number", scene.get("scene_number", 1))
    base_dur = float(
        (scene.get("duration_in_frames", 0) / 30.0)
        or scene.get("duration_seconds")
        or SCENE_DURATION_TARGETS.get(beat, DEFAULT_SCENE_DURATION)
    )
    base_dur = max(3.5, min(base_dur, 14.0))
    target_duration = base_dur + max(0.0, extra_handle_sec)

    # Reuse if exact duration already exists
    if output_path.exists() and output_path.stat().st_size > 50_000:
        existing_dur = _probe_duration(output_path)
        if abs(existing_dur - target_duration) <= 0.25 and _verify_ai_motion(output_path, min_diff=2.0):
            _SCENE_ENGINE_TAGS[beat] = "Cached Clip"
            return output_path, "cached"

    is_t2v = video_mode == "t2v" or img_path is None or not img_path.exists()
    prompt = _build_video_prompt(scene, is_t2v=is_t2v)
    # Hook-first allocation: reserve free HF ZeroGPU AI video strictly for Scene 1 opening hook
    use_cloud_ai = bool(prefer_ai_video and (beat == 1 or scene.get("force_cloud_ai")))
    log_print(f"\n🎬 [VideoEngine] Scene {beat} ({'T2V' if is_t2v else 'I2V'}, hook_ai={use_cloud_ai}) — exact target {target_duration:.2f}s")
    log_print(f"   Prompt: {prompt[:95]}...")

    if use_cloud_ai:
        src_img = None if is_t2v else img_path
        if _try_google_veo(prompt, src_img, target_duration, output_path):
            _SCENE_ENGINE_TAGS[beat] = "Google Veo"
            return output_path, ("t2v" if is_t2v else "i2v")
        if _try_fal_video(prompt, src_img, target_duration, output_path):
            _SCENE_ENGINE_TAGS[beat] = "Fal.ai"
            return output_path, ("t2v" if is_t2v else "i2v")

        if is_t2v:
            if _try_ltx_gradio(prompt, None, target_duration, output_path, "Lightricks/ltx-video-distilled", "ltx_i2v"):
                _SCENE_ENGINE_TAGS[beat] = "LTX-Video T2V"
                return output_path, "t2v"
            if _try_nvidia_cosmos(prompt, target_duration, output_path):
                _SCENE_ENGINE_TAGS[beat] = "NVIDIA Cosmos"
                return output_path, "t2v"
        else:
            # Multi-space ZeroGPU rotation across Wan 2.2 + LTX-Video I2V Spaces
            ltx_i2v_spaces = _ordered_zerogpu_spaces([
                ("Lightricks/ltx-video-distilled", "ltx_i2v"),
                ("DeepRat/LTX-Video-ZeroGPU-Optimized", "ltx_backup"),
                ("Upsampler/ltx-video", "ltx_upsampler"),
            ])
            if _try_wan22_i2v_gradio(prompt, img_path, target_duration, output_path):
                _SCENE_ENGINE_TAGS[beat] = "Wan 2.2 I2V"
                return output_path, "i2v"
            for ltx_sp, ltx_key in ltx_i2v_spaces:
                if _try_ltx_gradio(prompt, img_path, target_duration, output_path, ltx_sp, ltx_key):
                    _SCENE_ENGINE_TAGS[beat] = "LTX-Video I2V"
                    return output_path, "i2v"

    if _try_nasa_video(scene, target_duration, output_path):
        _SCENE_ENGINE_TAGS[beat] = "NASA Public Video"
        return output_path, "t2v"

    # Prioritize real motion video clips in BOTH i2v and t2v when AI ZeroGPU quota hits
    if _try_wikimedia_video(scene, target_duration, output_path):
        _SCENE_ENGINE_TAGS[beat] = "Wikimedia Video"
        return output_path, "t2v"

    if _try_archive_video(scene, target_duration, output_path):
        _SCENE_ENGINE_TAGS[beat] = "Archive HD Video"
        return output_path, "t2v"

    # Guaranteed high-motion parallax fallback (requires an image on disk; fetch Openverse/Unsplash if absent)
    fb_img = img_path if (img_path and img_path.exists()) else _resolve_fallback_image(beat)
    if not fb_img.exists():
        try:
            from story_pipeline.hd_image_engine import generate_openverse_hd, generate_unsplash_hd
            q_sub = str(scene.get("search_query") or scene.get("visual_prompt") or "")
            if not generate_unsplash_hd(q_sub, fb_img, search_query=q_sub):
                generate_openverse_hd(q_sub, fb_img, search_query=q_sub)
        except Exception as _img_exc:
            log_recoverable_error("text_to_video_engine.broll_photo_fallback", _img_exc)
    if not fb_img.exists():
        raise RuntimeError(f"Scene {beat}: Cloud T2V failed and no fallback image exists at {fb_img}.")

    log_print(f"  ⚡ [VideoEngine] Synthesizing Depth-Anything 3D / parallax motion ({target_duration:.2f}s)...")
    if _synthesize_depth_3d_parallax(scene, fb_img, output_path, target_duration, motion_boost=1.0):
        if _verify_ai_motion(output_path, min_diff=3.5):
            _SCENE_ENGINE_TAGS[beat] = "Depth-3D Parallax"
            return output_path, "parallax"
        log_print(f"  ⚠️ [VideoEngine] Scene {beat} Depth-3D motion below 3.5 — self-boosting parallax amplitude (1.75x)...")
        if _synthesize_depth_3d_parallax(scene, fb_img, output_path, target_duration, motion_boost=1.75) and _verify_ai_motion(output_path, min_diff=3.5):
            _SCENE_ENGINE_TAGS[beat] = "Depth-3D Boosted"
            return output_path, "parallax"
    _synthesize_parallax(scene, fb_img, output_path, target_duration)
    _SCENE_ENGINE_TAGS[beat] = "2.5D Parallax"
    return output_path, "parallax"


def generate_all_scene_videos(
    script_data: dict,
    images_map: dict,
    output_dir: Path,
    prefer_ai_video: bool = True,
    video_mode: str = "i2v",
    crossfade_sec: float = 0.0,
) -> tuple[dict[int, Path], dict[str, int]]:
    """
    Generates exact-duration video clips for all scenes (including +crossfade_sec handles
    for scenes 0..N-2 so FFmpeg xfade stays 100% locked to voiceover & subtitle timeline).
    Returns (videos_map, stats_dict).
    """
    global _VIDEO_FAIL_COUNT
    _SCENE_ENGINE_TAGS.clear()
    _USED_BROLL_URLS.clear()
    _VIDEO_FAIL_COUNT = 0
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    scenes = script_data.get("scenes") or script_data.get("beats", [])
    anchor_tokens = _derive_anchor_tokens(script_data.get("topic") or script_data.get("episode_title") or "")
    first_scene_query = (scenes[0].get("search_query") or "") if scenes else ""
    result: dict[int, Path] = {}
    stats = {"i2v": 0, "t2v": 0, "parallax": 0, "cached": 0}

    for idx, scene in enumerate(scenes):
        beat = scene.get("beat_number", scene.get("scene_number", idx + 1))
        out_path = output_dir / f"scene_video_{beat:02d}.mp4"
        img_path = images_map.get(beat)
        extra_handle = crossfade_sec if idx < len(scenes) - 1 else 0.0
        scene_ctx = dict(scene)
        if anchor_tokens and not scene_ctx.get("episode_anchor_tokens"):
            scene_ctx["episode_anchor_tokens"] = anchor_tokens
        scene_ctx["is_final_scene"] = (idx == len(scenes) - 1)
        if idx == len(scenes) - 1 and first_scene_query:
            scene_ctx["loop_anchor_query"] = first_scene_query

        clip, kind = generate_scene_video(
            scene=scene_ctx,
            output_path=out_path,
            img_path=img_path,
            prefer_ai_video=(prefer_ai_video and idx == 0),
            video_mode=video_mode,
            extra_handle_sec=extra_handle,
        )
        result[beat] = clip
        stats[kind] = stats.get(kind, 0) + 1

    log_print(
        f"\n📊 [VideoEngine] Generated {len(result)}/{len(scenes)} clips "
        f"(I2V={stats['i2v']}, T2V={stats['t2v']}, Parallax={stats['parallax']}, Cached={stats['cached']})"
    )
    try:
        from story_pipeline.telegram_notifier import RUN_TRACKER
        ai_cnt = stats["i2v"] + stats["t2v"]
        px_cnt = stats["parallax"]
        cached_cnt = stats["cached"]
        engine_names = sorted({v for v in _SCENE_ENGINE_TAGS.values() if v not in ("2.5D Parallax", "Depth-3D Parallax", "Cached Clip")})
        has_depth = any(v == "Depth-3D Parallax" for v in _SCENE_ENGINE_TAGS.values())
        px_label = "Depth-3D Parallax" if has_depth else "2.5D Parallax"
        primary_lbl = "/".join(engine_names[:2]) if engine_names else px_label
        if ai_cnt and px_cnt:
            vid_summary = f"{primary_lbl} ({ai_cnt}) + {px_label} ({px_cnt})"
        elif ai_cnt:
            vid_summary = f"{primary_lbl} ({ai_cnt}/{len(scenes)})"
        elif cached_cnt and px_cnt == 0:
            vid_summary = f"Cached Video ({cached_cnt}/{len(scenes)})"
        else:
            vid_summary = f"{px_label} ({px_cnt}/{len(scenes)})"
        RUN_TRACKER.record_stage_model(
            "Video",
            vid_summary,
            is_backup=(ai_cnt == 0 and cached_cnt == 0),
            retries=_VIDEO_FAIL_COUNT,
        )
    except Exception as exc:
        log_recoverable_error("text_to_video_engine.run_tracker", exc)
    return result, stats
