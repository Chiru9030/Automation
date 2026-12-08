"""
Telegram Mobile Notifier for Autonomous Video Pipeline.
Delivers EXACTLY 1 comprehensive notification per execution:
1. Unified Delivery: Exactly one message (attached 1080x1920 MP4 video preview with structured logging report as its caption).
2. Run Tracker: Collects models used, failed models (with 1-line reason), failed steps/retries (with 1-line reason), and output metrics.
3. Zero Intermediate Spam: Rejection and fallback alerts are recorded silently in-memory and summarized in the single final dispatch.
"""
from story_pipeline.structured_log import log_print

import html
import os
import subprocess
import traceback
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


def _humanize_reason(raw: str, max_len: int = 48) -> str:
    """Converts verbose API tracebacks/JSON payloads into crisp 1-line mobile reasons."""
    txt = (raw or "").strip().replace("\n", " ")
    low = txt.lower()
    if "429" in txt or "resource_exhausted" in low or "rate limit" in low:
        return "Rate/Quota limit (429)"
    if "503" in txt or "unavailable" in low or "high demand" in low:
        return "High demand (503)"
    if "504" in txt or "deadline" in low or "timed out" in low or "timeout" in low:
        return "Timeout (504)"
    if "402" in txt or "payment required" in low:
        return "Paid tier required (402)"
    if "404" in txt or "not found" in low:
        return "Model unavailable (404)"
    if "invalid_grant" in low or "expired or revoked" in low:
        return "YouTube OAuth token expired"
    if "zerogpu" in low or "maximum allowed" in low or "exceeded" in low:
        return "HF ZeroGPU daily cap hit"
    if "jsondecodeerror" in low or "valid json" in low:
        return "Malformed JSON output"
    if "weighted_score" in low or "strict critic" in low:
        return txt[:max_len]
    return txt[:max_len]


class PipelineRunTracker:
    """Structured per-stage telemetry tracker delivering one ultra-clean mobile card."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.episode_num: int = 1
        self.topic: str = ""
        self.status: str = "SUCCESS"
        self.duration: float = 0.0
        self.size_mb: float = 0.0
        self.voice: str = "Edge-TTS AndrewNeural"
        self.sfx: str = "D-Minor BGM + Stereo SFX"
        self.typography_style: str = "Hormozi Punch"
        self.link: str = "N/A"
        self.studio_link: str | None = None
        self.critic_score: float = 0.0
        self.video_mix: str = ""
        self.models_used: dict[str, str] = {}
        self.stage_meta: dict[str, dict] = {}
        self.failed_models: list[tuple[str, str]] = []
        self.failed_steps: list[tuple[str, str]] = []
        self.dispatched: bool = False

    def set_topic(self, topic: str, episode_num: int):
        self.topic = topic
        self.episode_num = episode_num

    def record_stage_model(
        self,
        stage: str,
        model_name: str,
        is_backup: bool = False,
        retries: int = 0,
    ):
        clean_name = model_name.strip()
        self.models_used[stage] = clean_name
        prev_retries = self.stage_meta.get(stage, {}).get("retries", 0)
        self.stage_meta[stage] = {
            "model": clean_name,
            "is_backup": is_backup,
            "retries": max(prev_retries, retries),
        }

    def set_model_used(self, component: str, model_name: str):
        is_bk = any(w in model_name.lower() for w in ("backup", "fallback", "parallax", "sd-turbo", "pollinations", "unsplash"))
        self.record_stage_model(component, model_name, is_backup=is_bk)

    def record_model_failure(self, model_name: str, reason: str):
        clean_reason = _humanize_reason(reason)
        short_name = model_name.strip()[:30]
        for m, r in self.failed_models:
            if m == short_name and r == clean_reason:
                return
        self.failed_models.append((short_name, clean_reason))

    def record_step_failure(self, step_name: str, reason: str):
        clean_reason = _humanize_reason(reason, max_len=65)
        self.failed_steps.append((step_name[:28], clean_reason))

    def set_metrics(
        self,
        duration: float,
        size_mb: float,
        link: str,
        voice: str | None = None,
        sfx: str | None = None,
    ):
        self.duration = duration
        self.size_mb = size_mb
        self.link = link
        if voice:
            self.voice = voice
        if sfx:
            self.sfx = sfx

    def set_typography(self, typography_style: str):
        self.typography_style = typography_style

    def _gamified_header(self) -> tuple[str, str]:
        """Builds Creator RPG rank, level bar, and upload quest telemetry safely."""
        try:
            from story_pipeline.self_trainer import load_calibration, EPISODE_SCORES_FILE
            from story_pipeline.quota_planner import load_quota_state, YOUTUBE_INSERT_COST
            import json as _json

            cal = load_calibration()
            total_scored = int(cal.get("total_episodes_scored", 0))
            avg_score = self.critic_score
            if EPISODE_SCORES_FILE.exists():
                recent = []
                for line in EPISODE_SCORES_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()[-10:]:
                    if line.strip():
                        recent.append(_json.loads(line))
                if recent and avg_score <= 0:
                    avg_score = float(recent[-1].get("llm_score", 0.0))

            xp = total_scored * 120 + (150 if self.status == "SUCCESS" else 25)
            lvl = max(1, (xp // 300) + 1)
            pct = int(((xp % 300) / 300.0) * 100)
            filled = max(1, min(10, round(pct / 10)))
            bar = "█" * filled + "░" * (10 - filled)

            q = load_quota_state()
            uploads_today = int(q.get("youtube_uploads_today", 0))
            max_cap = min(
                int(q.get("youtube_daily_max_uploads_cap", 10)),
                int(q.get("youtube_daily_quota_limit", 10000)) // YOUTUBE_INSERT_COST,
            )

            sc = self.critic_score or avg_score
            if sc >= 8.5:
                rank_badge = f"💎 RANK S ({sc:.1f})"
            elif sc >= 7.5:
                rank_badge = f"🥇 RANK A ({sc:.1f})"
            elif sc > 0:
                rank_badge = f"🥈 RANK B ({sc:.1f})"
            else:
                rank_badge = "⚔️ ARENA RUN"

            rpg_line = f"⚡ LVL {lvl} [{bar}] {pct}% • Quest {uploads_today}/{max_cap} Shorts"
            return rank_badge, rpg_line
        except Exception as exc:
            from story_pipeline.structured_log import log_recoverable_error
            log_recoverable_error("telegram_notifier.gamified_header", exc)
            return "⚔️ ARENA RUN", "⚡ Daily Shorts Quest Active"

    def build_report(self) -> str:
        esc_topic = html.escape(self.topic or f"Episode #{self.episode_num}")[:60]
        badge_map = {"SUCCESS": "🟢 LIVE", "QUOTA_EXCEEDED": "⏳ QUEUED", "AUTH_REQUIRED": "🔑 AUTH NEEDED", "BLOCKED": "🛑 BLOCKED"}
        status_badge = badge_map.get(self.status, "🚨 CRASHED")
        rank_badge, rpg_line = self._gamified_header()

        # Crisp 1-line-per-stage arena roster (fit Telegram neatly under 1000 chars)
        stage_lines = []
        total_retries = 0
        ordered_stages = ["Topic", "Script", "Critic", "Visuals", "Voice", "Video"]
        seen_keys = set()
        for key in ordered_stages + [k for k in self.models_used if k not in ordered_stages]:
            if key == "Title Variant":
                continue
            if key in self.models_used and key not in seen_keys:
                seen_keys.add(key)
                meta = self.stage_meta.get(key, {})
                badge = "🔄 Backup" if meta.get("is_backup") else "✅"
                rt = int(meta.get("retries", 0))
                total_retries += rt
                rt_txt = f" ({rt} retry)" if rt == 1 else (f" ({rt} retries)" if rt > 1 else "")
                m_val = html.escape(str(self.models_used[key])[:38])
                stage_lines.append(f"• {html.escape(key)}: {badge} {m_val}{rt_txt}")
        models_block = "\n".join(stage_lines[:6]) or "• Pending"

        # Compact K.O. / Fallbacks
        fail_items = []
        for m, r in self.failed_models[:2]:
            fail_items.append(f"{html.escape(m)} ({html.escape(r)})")
        for s, r in self.failed_steps[:2]:
            fail_items.append(f"{html.escape(s)}: {html.escape(r)}")
        fail_block = " | ".join(fail_items) if fail_items else "Zero KOs 🏆 Flawless!"

        if str(self.link).startswith("http"):
            link_block = f"▶️ <b>WATCH SHORT:</b> {self.link}"
            if getattr(self, "studio_link", None):
                link_block += f"\n🛠 <b>Studio:</b> {self.studio_link}"
        else:
            link_block = f"📍 <b>Publish:</b> {html.escape(str(self.link)[:55])}"

        mix_txt = f" | {html.escape(self.video_mix)}" if self.video_mix else ""
        retry_txt = f" | 🔁 {total_retries} retries" if total_retries else ""
        report = (
            f"🎮 <b>EP #{self.episode_num} • {status_badge}</b> | {rank_badge}\n"
            f"🔥 {esc_topic}\n"
            f"{rpg_line}\n\n"
            f"{link_block}\n\n"
            f"🕹 <b>ARENA</b> ({self.duration:.1f}s | {self.size_mb:.1f}MB{mix_txt}{retry_txt})\n"
            f"{models_block}\n\n"
            f"💀 <b>KOs:</b> {fail_block}"
        )
        if len(report) > 980:
            report = report[:975].rstrip() + "…"
        return report


# Global run tracker instance
RUN_TRACKER = PipelineRunTracker()


def get_telegram_creds() -> tuple[str | None, str | None]:
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if bot_token:
        bot_token = bot_token.strip().strip("'").strip('"')
    if chat_id:
        chat_id = chat_id.strip().strip("'").strip('"')
    return bot_token, chat_id


def send_telegram_message(text: str, parse_mode: str | None = "HTML", reply_markup: dict | None = None) -> bool:
    """Sends a text message to your mobile Telegram chat with automatic HTML-to-plain fallback."""
    bot_token, chat_id = get_telegram_creds()
    if not bot_token or not chat_id:
        log_print("⚠️ Telegram skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing in environment.")
        return False

    try:
        import requests

        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": False,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup:
            payload["reply_markup"] = reply_markup

        res = requests.post(url, json=payload, timeout=20)
        if res.status_code == 200:
            log_print("✅ Telegram notification delivered successfully!")
            return True
        else:
            log_print(f"⚠️ Telegram API error ({res.status_code}): {res.text}")
            if parse_mode:
                log_print("🔄 Retrying Telegram message in plain text format...")
                payload.pop("parse_mode", None)
                clean_text = (
                    text.replace("<b>", "")
                    .replace("</b>", "")
                    .replace("<i>", "")
                    .replace("</i>", "")
                    .replace("<code>", "")
                    .replace("</code>", "")
                )
                payload["text"] = clean_text
                res2 = requests.post(url, json=payload, timeout=20)
                if res2.status_code == 200:
                    log_print("✅ Telegram notification delivered (plain text fallback)!")
                    return True
                else:
                    log_print(f"⚠️ Telegram retry error ({res2.status_code}): {res2.text}")
            return False
    except Exception as e:
        log_print(f"⚠️ Telegram message dispatch error: {e}")
        return False


def format_safe_telegram_caption(caption: str, max_chars: int = 1000) -> str:
    """Safely bounds caption length for Telegram without severing HTML tags."""
    if len(caption) <= max_chars:
        return caption

    truncated = caption[:max_chars].rsplit("\n", 1)[0]
    for tag in ["b", "i", "code", "pre"]:
        open_count = truncated.count(f"<{tag}>")
        close_count = truncated.count(f"</{tag}>")
        if open_count > close_count:
            truncated += f"</{tag}>" * (open_count - close_count)
    return truncated


def send_telegram_video(
    video_path: Path, caption: str, protect_content: bool = True, reply_markup: dict | None = None
) -> bool:
    """Sends the rendered vertical video preview directly to your phone with the structured report caption."""
    bot_token, chat_id = get_telegram_creds()
    if not bot_token or not chat_id:
        return False

    if not video_path.exists():
        log_print(f"⚠️ Video file missing for Telegram send: {video_path}")
        return False

    file_size_mb = video_path.stat().st_size / 1_000_000
    actual_upload_path = video_path
    temp_mobile = None

    if file_size_mb > 49.0:
        log_print(f"ℹ️ Video size ({file_size_mb:.1f}MB) exceeds Telegram's 50MB direct bot limit. Transcoding fast mobile preview...")
        temp_mobile = video_path.with_name(f"mobile_{video_path.name}")
        cmd_transcode = [
            "ffmpeg", "-y", "-i", str(video_path),
            "-vf", "scale=720:1280:force_original_aspect_ratio=decrease",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
            "-c:a", "aac", "-b:a", "128k",
            str(temp_mobile),
        ]
        try:
            subprocess.run(cmd_transcode, check=True, capture_output=True)
            if temp_mobile.exists() and temp_mobile.stat().st_size < 49_000_000:
                actual_upload_path = temp_mobile
                log_print(f"📱 Compressed mobile preview ready: {temp_mobile.stat().st_size / 1_000_000:.1f} MB")
        except Exception as e_tc:
            log_print(f"⚠️ Mobile transcode note ({e_tc})")

    try:
        import requests
        import json

        url = f"https://api.telegram.org/bot{bot_token}/sendVideo"
        data = {
            "chat_id": chat_id,
            "caption": format_safe_telegram_caption(caption),
            "parse_mode": "HTML",
            "supports_streaming": True,
            "protect_content": protect_content,
        }
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)

        with open(actual_upload_path, "rb") as vf:
            files = {"video": vf}
            res = requests.post(url, data=data, files=files, timeout=180)
            if res.status_code == 200:
                log_print("✅ Telegram video preview + logging report delivered successfully!")
                return True
            else:
                log_print(f"⚠️ Telegram video upload error ({res.status_code}): {res.text}")
                # Try fallback without HTML parse_mode
                data.pop("parse_mode", None)
                data["caption"] = caption.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")[:1000]
                vf.seek(0)
                res2 = requests.post(url, data=data, files={"video": vf}, timeout=180)
                if res2.status_code == 200:
                    log_print("✅ Telegram video preview delivered (plain text fallback)!")
                    return True
                return False
    except Exception as e:
        log_print(f"⚠️ Telegram video dispatch error: {e}")
        return False
    finally:
        if temp_mobile and temp_mobile.exists():
            temp_mobile.unlink(missing_ok=True)


def send_unified_telegram_dispatch(video_path: Path | None = None) -> bool:
    """
    Delivers EXACTLY 1 concise gamified Telegram card per run with direct YouTube Short link.
    Never attaches/uploads heavy MP4 video files to Telegram.
    """
    global RUN_TRACKER
    if RUN_TRACKER.dispatched:
        log_print("ℹ️ Telegram dispatch already completed for this execution. Skipping duplicate.")
        return True

    RUN_TRACKER.dispatched = True
    report = RUN_TRACKER.build_report()

    bot_token, chat_id = get_telegram_creds()
    if not bot_token or not chat_id:
        log_print("ℹ️ Telegram skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing in environment.")
        return False

    buttons = None
    if RUN_TRACKER.link.startswith("http"):
        studio_url = getattr(RUN_TRACKER, "studio_link", "https://studio.youtube.com")
        buttons = {
            "inline_keyboard": [
                [{"text": "📺 Watch Short on YouTube", "url": RUN_TRACKER.link}],
                [{"text": "🎬 YouTube Studio", "url": studio_url}],
            ]
        }
    elif RUN_TRACKER.status == "QUOTA_EXCEEDED":
        buttons = {
            "inline_keyboard": [
                [{"text": "📦 GitHub Workflow Artifacts", "url": "https://github.com/Chiru9030/Automation/actions"}],
                [{"text": "📺 YouTube Studio Dashboard", "url": "https://studio.youtube.com"}],
            ]
        }

    log_print("📱 Sending single gamified Telegram scoreboard (YouTube link only, zero video upload)...")
    return send_telegram_message(report, reply_markup=buttons)


def notify_quota_exceeded(
    episode_num: int,
    title: str,
    duration: float,
    size_mb: float,
    video_path: Path | None = None,
) -> bool:
    """Delivers single Telegram video preview when YouTube rolling daily quota is reached."""
    RUN_TRACKER.set_topic(title, episode_num)
    RUN_TRACKER.set_metrics(duration, size_mb, "Quota Exceeded (Saved in Artifacts)")
    RUN_TRACKER.status = "QUOTA_EXCEEDED"
    RUN_TRACKER.record_step_failure(
        "Stage 7: YouTube Upload",
        "YouTube 24h upload limit reached (uploadLimitExceeded). Video certified & preserved in artifacts."
    )
    log_print(f"[RUN_TRACKER] YouTube upload quota reached for Ep #{episode_num}. Video saved to artifacts.")
    return send_unified_telegram_dispatch(video_path=video_path)


def notify_auth_required(
    episode_num: int,
    title: str,
    duration: float,
    size_mb: float,
    reason: str = "YouTube OAuth token expired",
    video_path: Path | None = None,
) -> bool:
    """Delivers single Telegram video preview when YouTube OAuth token requires renewal."""
    RUN_TRACKER.set_topic(title, episode_num)
    RUN_TRACKER.set_metrics(duration, size_mb, "OAuth Refresh Needed (Saved in Artifacts)")
    RUN_TRACKER.status = "AUTH_REQUIRED"
    RUN_TRACKER.record_model_failure("YouTube OAuth", reason)
    log_print(f"[RUN_TRACKER] YouTube OAuth refresh required for Ep #{episode_num}. Video saved to artifacts.")
    return send_unified_telegram_dispatch(video_path=video_path)


def notify_success(
    episode_num: int,
    title: str,
    duration: float,
    size_mb: float,
    youtube_res: str,
    video_path: Path | None = None,
) -> bool:
    """Updates run tracker metrics and delivers the single final Telegram dispatch."""
    import re
    yt_link = "N/A"
    vid_match = re.search(r"Video ID:\s*([a-zA-Z0-9_-]+)", youtube_res)
    if vid_match:
        vid_id = vid_match.group(1).strip()
        yt_link = f"https://www.youtube.com/shorts/{vid_id}"
        RUN_TRACKER.studio_link = f"https://studio.youtube.com/video/{vid_id}/edit"
    elif "LOCAL SAMPLE" in youtube_res:
        yt_link = "Local Sample (Verified & Certified)"
        RUN_TRACKER.studio_link = None

    RUN_TRACKER.set_topic(title, episode_num)
    RUN_TRACKER.set_metrics(duration, size_mb, yt_link)
    RUN_TRACKER.status = "SUCCESS"
    return send_unified_telegram_dispatch(video_path=video_path)


def notify_fallback(stage_name: str, details: str) -> bool:
    """Silently records engine fallback into the run tracker without sending intermediate messages."""
    RUN_TRACKER.record_model_failure(stage_name, details)
    log_print(f"[RUN_TRACKER] Recorded model fallback: {stage_name} -> {details}")
    return True


def notify_audit_rejection(
    gate_name: str,
    item_name: str,
    reason: str,
    attempt: int,
    max_attempts: int,
    action: str = "Retrying generation with enhanced parameters...",
) -> bool:
    """Silently records audit rejection into the run tracker without sending intermediate messages."""
    step_desc = f"{gate_name} [{item_name}]"
    reason_clean = f"Attempt {attempt}/{max_attempts}: {reason}"
    RUN_TRACKER.record_step_failure(step_desc, reason_clean)
    log_print(f"[RUN_TRACKER] Recorded audit retry: {step_desc} -> {reason_clean}")
    return True


def notify_zero_upload_blocked(episode_num: int, title: str, reason: str) -> bool:
    """Records zero-upload safety halt and delivers single fatal alert message."""
    RUN_TRACKER.set_topic(title, episode_num)
    RUN_TRACKER.status = "BLOCKED"
    RUN_TRACKER.record_step_failure("Zero-Upload Safety Guard", reason)
    log_print(f"[RUN_TRACKER] Zero-Upload Safety Guard blocked publication: {reason}")
    return send_unified_telegram_dispatch(video_path=None)


def notify_error(stage_name: str, error_msg: str, exc: Exception | None = None) -> bool:
    """Records fatal pipeline failure and delivers single emergency alert message."""
    RUN_TRACKER.status = "FAILED"
    clean_err = str(error_msg)[:120]
    RUN_TRACKER.record_step_failure(stage_name, clean_err)
    log_print(f"[RUN_TRACKER] Recorded fatal failure in {stage_name}: {clean_err}")
    return send_unified_telegram_dispatch(video_path=None)
