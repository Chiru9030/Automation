"""
Weekly Best-Of Shorts Compilation Builder.

Every Sunday, ranks the past 7 days' Shorts by YouTube retention + score,
downloads the top 8 MP4 artifacts (skipping cleanly if fewer than 4 exist),
stitches them with 1.5s chapter title cards and -14 LUFS loudness normalization,
and publishes a weekly compilation with auto-generated YouTube chapter timestamps.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from story_pipeline.fast_video_engine import (
    _YOUTUBE_MASTER_BASE_VIDEO_FLAGS,
    YOUTUBE_MASTER_AUDIO_FLAGS,
)
from story_pipeline.kinetic_subtitle_engine import format_ass_time
from story_pipeline.quota_planner import (
    can_upload_youtube_today,
    record_youtube_upload,
    use_custom_thumbnails,
)
from story_pipeline.self_trainer import (
    EPISODE_SCORES_FILE,
    _parse_utc_iso,
    sync_youtube_analytics_feedback,
)
from story_pipeline.structured_log import log_print, log_recoverable_error

BASE_DIR = Path(__file__).resolve().parent.parent
VIDEO_APP_DIR = BASE_DIR / "video-app"
PUBLIC_DIR = VIDEO_APP_DIR / "public"
OUTPUT_DIR = VIDEO_APP_DIR / "out"


def _probe_duration(mp4_path: Path) -> float:
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(mp4_path),
            ],
            text=True,
            timeout=15,
        ).strip()
        return max(0.0, float(out))
    except Exception as exc:
        log_recoverable_error("compilation_builder.probe_duration", exc)
        return 0.0


def _format_yt_timestamp(seconds: float) -> str:
    """Formats YouTube description timestamp (MM:SS or H:MM:SS) cleanly."""
    tot = max(0, int(round(seconds)))
    hrs, rem = divmod(tot, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def select_top_weekly_episodes(
    days: int = 7,
    top_n: int = 8,
    scores_path: Path | None = None,
    analytics_by_video: dict[str, dict[str, Any]] | None = None,
    now_utc: datetime.datetime | None = None,
) -> list[dict[str, Any]]:
    """
    Ranks Shorts from the past `days` by retention (when available) + view velocity + LLM critic score.
    Returns up to `top_n` unique episodes sorted highest rank first.
    """
    sc_file = scores_path or EPISODE_SCORES_FILE
    if not sc_file.exists():
        return []

    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(days=max(1, int(days)))
    by_ep: dict[int, dict[str, Any]] = {}
    metrics_map = analytics_by_video or {}

    try:
        for ln in sc_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not ln.strip():
                continue
            item = json.loads(ln)
            ts_dt = _parse_utc_iso(item.get("published_at_utc") or item.get("timestamp"))
            if not ts_dt or ts_dt < cutoff:
                continue
            ep = int(item.get("episode", 0) or 0)
            if ep <= 0:
                continue
            vid = str(item.get("youtube_video_id") or "").strip()
            a_info = metrics_map.get(vid, {})
            ret_pct = float(a_info.get("averageViewPercentage") or item.get("retention_pct") or 0.0)
            views = int(a_info.get("views") or item.get("views") or 0)
            llm_sc = float(item.get("llm_score") or 7.5)
            # Retention dominates when present; falls back cleanly to published status + critic score
            rank = (ret_pct * 2.0) + (math.log1p(max(0, views)) * 10.0) + (llm_sc * 5.0) + (15.0 if vid else 0.0)

            cand = dict(item)
            cand["episode"] = ep
            cand["retention_pct"] = ret_pct
            cand["views"] = views
            cand["compilation_rank"] = round(rank, 2)
            prev = by_ep.get(ep)
            if prev is None or (bool(vid) and not prev.get("youtube_video_id")) or rank >= prev.get("compilation_rank", 0):
                by_ep[ep] = cand
    except Exception as exc:
        log_recoverable_error("compilation_builder.select_top_weekly", exc)
        return []

    ranked = sorted(by_ep.values(), key=lambda x: (x.get("compilation_rank", 0), x.get("episode", 0)), reverse=True)
    return ranked[:max(1, int(top_n))]


def download_weekly_episode_artifacts(
    episodes: list[dict[str, Any]],
    download_dir: Path,
    repo: str | None = None,
    local_out_dir: Path | None = None,
    days: int = 8,
) -> list[tuple[dict[str, Any], Path]]:
    """
    Resolves rendered `story_episode_<N>.mp4` clips for `episodes` from local cache or GitHub
    Actions `story-episode-mp4` artifacts from the past `days` days.
    """
    download_dir.mkdir(parents=True, exist_ok=True)
    local_dir = local_out_dir or OUTPUT_DIR
    found: dict[int, Path] = {}

    for ep_info in episodes:
        ep = int(ep_info["episode"])
        local_mp4 = local_dir / f"story_episode_{ep}.mp4"
        if local_mp4.exists() and local_mp4.stat().st_size > 200_000:
            found[ep] = local_mp4

    missing_eps = {int(e["episode"]) for e in episodes if int(e["episode"]) not in found}
    gh_repo = (repo or os.getenv("GITHUB_REPOSITORY") or "").strip()
    if missing_eps and gh_repo:
        try:
            raw = subprocess.check_output(
                ["gh", "api", f"repos/{gh_repo}/actions/artifacts?name=story-episode-mp4&per_page=100"],
                text=True,
                timeout=30,
            )
            artifacts = json.loads(raw).get("artifacts") or []
            cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=max(1, days))
            run_ids_seen: set[str] = set()
            for art in artifacts:
                if art.get("expired"):
                    continue
                created = _parse_utc_iso(art.get("created_at"))
                if created and created < cutoff:
                    continue
                run_id = str((art.get("workflow_run") or {}).get("id") or "")
                if not run_id or run_id in run_ids_seen:
                    continue
                run_ids_seen.add(run_id)
                sub_dir = download_dir / f"run_{run_id}"
                sub_dir.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["gh", "run", "download", run_id, "-n", "story-episode-mp4", "-D", str(sub_dir)],
                    check=False,
                    capture_output=True,
                    timeout=90,
                )
                for mp4 in sub_dir.rglob("story_episode_*.mp4"):
                    stem_parts = mp4.stem.rsplit("_", 1)
                    if len(stem_parts) == 2 and stem_parts[1].isdigit():
                        ep_num = int(stem_parts[1])
                        if ep_num in missing_eps and mp4.stat().st_size > 200_000 and ep_num not in found:
                            found[ep_num] = mp4
                if not (missing_eps - set(found.keys())):
                    break
        except Exception as exc:
            log_recoverable_error("compilation_builder.download_artifacts", exc)

    resolved: list[tuple[dict[str, Any], Path]] = []
    for ep_info in episodes:
        ep = int(ep_info["episode"])
        if ep in found:
            resolved.append((ep_info, found[ep]))
    return resolved


def render_chapter_card(
    part_idx: int,
    topic: str,
    out_path: Path,
    duration_sec: float = 1.5,
    fonts_dir: Path | None = None,
) -> Path:
    """Renders a sleek 1.5s 1080x1920 vertical chapter title card via libass + Anton."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wrapped_topic = textwrap.fill(str(topic or f"Episode {part_idx}").strip().upper(), width=24)
    ass_lines = wrapped_topic.replace("\n", r"\N")
    dur_ts = format_ass_time(duration_sec)
    ass_path = out_path.with_suffix(".ass")
    ass_content = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: ChapterTag,Anton,58,&H00FFE600,&H00FFFFFF,&H00050814,&H00000000,1,0,0,0,100,100,4,0,1,4,0,5,80,80,0,1
Style: ChapterTitle,Anton,74,&H00FFFFFF,&H00FFFFFF,&H00050814,&H00000000,1,0,0,0,100,100,2,0,1,6,3,5,90,90,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 1,0:00:00.00,{dur_ts},ChapterTag,,0,0,0,,{{\\an5\\pos(540,740)\\fad(120,120)}}STORY #{part_idx:02d}
Dialogue: 2,0:00:00.00,{dur_ts},ChapterTitle,,0,0,0,,{{\\an5\\pos(540,940)\\fad(120,150)}}{ass_lines}
"""
    ass_path.write_text(ass_content, encoding="utf-8")
    fdir = fonts_dir or (PUBLIC_DIR / "fonts")
    esc_ass = str(ass_path.resolve()).replace(":", "\\:")
    esc_fonts = str(fdir.resolve()).replace(":", "\\:")

    try:
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "lavfi", "-i", f"color=c=#080C18:s=1080x1920:d={duration_sec:.2f}:r=30",
                "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={duration_sec:.2f}",
                "-filter_complex", f"[0:v]vignette=PI/4,ass=filename='{esc_ass}':fontsdir='{esc_fonts}',format=yuv420p[vout];[1:a]atrim=0:{duration_sec:.2f}[aout]",
                "-map", "[vout]", "-map", "[aout]",
                *_YOUTUBE_MASTER_BASE_VIDEO_FLAGS, "-crf", "17", "-preset", "veryfast",
                *YOUTUBE_MASTER_AUDIO_FLAGS,
                "-shortest", str(out_path),
            ],
            check=True,
            capture_output=True,
            timeout=45,
        )
    finally:
        ass_path.unlink(missing_ok=True)
    return out_path


def normalize_segment_for_compilation(clip_path: Path, out_path: Path) -> Path:
    """Normalizes Short resolution, FPS, SAR, colorspace & loudness (-14 LUFS) for seamless stitching."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-i", str(clip_path),
            "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p",
            "-af", "loudnorm=I=-14:TP=-1.0:LRA=7,aresample=48000",
            *_YOUTUBE_MASTER_BASE_VIDEO_FLAGS, "-crf", "17", "-preset", "veryfast",
            *YOUTUBE_MASTER_AUDIO_FLAGS, "-ac", "2",
            str(out_path),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    return out_path


def build_chapter_timestamps_and_description(
    chapters: list[dict[str, Any]],
    compilation_title: str,
) -> str:
    """Builds YouTube compilation description with compliant 0:00 chapter timestamps."""
    chapter_lines = [
        f"{_format_yt_timestamp(float(ch.get('start_sec', 0.0)))} {ch.get('label', f'Chapter {i + 1}')}"
        for i, ch in enumerate(chapters)
    ]
    topics_summary = ", ".join(str(ch.get("topic") or "")[:40] for ch in chapters[:5])
    return (
        f"{compilation_title}\n\n"
        f"The top science, space & tech discoveries from this week stitched into one uninterrupted marathon.\n"
        f"Featuring: {topics_summary}\n\n"
        f"⏱️ CHAPTERS:\n"
        + "\n".join(chapter_lines)
        + "\n\nSubscribe for daily mind-bending drops! 🚀\n"
        + "#science #space #technology #curiosity #compilation"
    )


def build_weekly_compilation(
    days: int = 7,
    top_n: int = 8,
    min_clips: int = 4,
    publish: bool = True,
    work_dir: Path | None = None,
    local_out_dir: Path | None = None,
) -> dict[str, Any]:
    """End-to-end weekly Best-Of compilation builder & uploader."""
    log_print("\n==================================================================")
    log_print(" 🎬 Weekly Best-Of Compilation Builder Initiated")
    log_print("==================================================================")

    analytics_rows_map: dict[str, dict[str, Any]] = {}
    try:
        a_summary = sync_youtube_analytics_feedback()
        if isinstance(a_summary, dict) and isinstance(a_summary.get("video_metrics"), dict):
            analytics_rows_map = a_summary["video_metrics"]
    except Exception as exc:
        log_recoverable_error("compilation_builder.analytics_sync", exc)

    top_eps = select_top_weekly_episodes(days=days, top_n=top_n, analytics_by_video=analytics_rows_map)
    if len(top_eps) < min_clips:
        log_print(f"ℹ️ [Weekly Compilation] Found only {len(top_eps)} episode record(s) (< {min_clips}); skipping compilation gracefully.")
        return {"status": "SKIPPED_INSUFFICIENT_CLIPS", "clip_count": len(top_eps)}

    with tempfile.TemporaryDirectory() as tmp_str:
        wdir = work_dir or Path(tmp_str)
        wdir.mkdir(parents=True, exist_ok=True)
        resolved = download_weekly_episode_artifacts(top_eps, wdir / "downloads", local_out_dir=local_out_dir, days=days + 1)
        if len(resolved) < min_clips:
            log_print(f"ℹ️ [Weekly Compilation] Only {len(resolved)} MP4 artifact(s) available (< {min_clips}); skipping compilation gracefully.")
            return {"status": "SKIPPED_INSUFFICIENT_CLIPS", "clip_count": len(resolved)}

        resolved = resolved[:top_n]
        segment_paths: list[Path] = []
        chapters: list[dict[str, Any]] = []
        running_sec = 0.0

        for idx, (ep_info, src_mp4) in enumerate(resolved, 1):
            topic = str(ep_info.get("topic") or f"Episode #{ep_info['episode']}").strip()
            card_p = wdir / f"card_{idx:02d}.mp4"
            norm_p = wdir / f"clip_{idx:02d}.mp4"
            render_chapter_card(idx, topic, card_p, duration_sec=1.5)
            normalize_segment_for_compilation(src_mp4, norm_p)

            card_dur = _probe_duration(card_p) or 1.5
            clip_dur = _probe_duration(norm_p) or 32.0
            chapters.append({
                "part": idx,
                "episode": ep_info["episode"],
                "topic": topic,
                "label": f"Part {idx}: {topic[:55]}",
                "start_sec": running_sec,
            })
            running_sec += card_dur + clip_dur
            segment_paths.extend([card_p, norm_p])

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        date_slug = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        master_mp4 = OUTPUT_DIR / f"weekly_compilation_{date_slug}.mp4"
        concat_txt = wdir / "compilation_concat.txt"
        concat_txt.write_text("\n".join(f"file '{p.resolve()}'" for p in segment_paths), encoding="utf-8")

        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", "-movflags", "+faststart", str(master_mp4)],
            check=True,
            capture_output=True,
            timeout=180,
        )

        comp_title = f"Best Mind-Blowing Science & Tech Stories This Week ({len(resolved)} Clips)"[:95]
        desc = build_chapter_timestamps_and_description(chapters, comp_title)
        total_dur = _probe_duration(master_mp4) or running_sec
        size_mb = round(master_mp4.stat().st_size / 1_000_000, 2) if master_mp4.exists() else 0.0
        log_print(f"✅ [Weekly Compilation] Built {master_mp4.name} ({len(resolved)} clips, {total_dur:.1f}s, {size_mb} MB)")

        yt_res = "[SAMPLE] Upload skipped"
        if publish:
            ok_quota, q_reason, allow_comment = can_upload_youtube_today()
            if not ok_quota:
                log_print(f"⚠️ [Weekly Compilation] Skipped YouTube upload: {q_reason}")
                return {"status": "QUOTA_SKIPPED", "video_path": str(master_mp4), "chapters": chapters, "description": desc}
            from main import upload_to_youtube
            yt_res = upload_to_youtube(
                str(master_mp4),
                comp_title,
                desc,
                ["science facts", "space compilation", "weekly recap", "tech discoveries", "educational video"],
                thumbnail_path=None,
                pinned_comment="Which story blew your mind the most? Vote by part number below!",
                allow_comment=allow_comment,
            )
            log_print(f"YouTube Compilation: {yt_res}")
            if "Video ID:" in yt_res:
                record_youtube_upload(used_thumbnail=(False and use_custom_thumbnails()), used_comment=allow_comment)

        return {
            "status": "SUCCESS",
            "video_path": str(master_mp4),
            "clip_count": len(resolved),
            "duration": total_dur,
            "size_mb": size_mb,
            "chapters": chapters,
            "description": desc,
            "youtube_res": yt_res,
        }


if __name__ == "__main__":
    should_publish = os.getenv("PUBLISH_COMPILATION", "true").lower() in ("true", "1", "yes")
    min_c = int(os.getenv("COMPILATION_MIN_CLIPS", "4") or "4")
    result = build_weekly_compilation(min_clips=min_c, publish=should_publish)
    log_print(f"Weekly Compilation Result: {result.get('status')}")
    sys.exit(0)
