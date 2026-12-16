"""
Monthly & Daily Quota, Credit & Publishing Cadence Planner.

Tracks and enforces safe daily maximum throughput across:
1. YouTube Data API v3 daily quota (default 10,000 units/day -> resets 00:00 PT)
   - Upload = 1,600 units, Thumbnail = 50 units, Pinned comment = 50 units
   - Supports 5 full Shorts/day (8,500 units) or 6/day cleanly (~9,900 units skipping
     comment on 6th upload), and automatically scales up to 10/day when
     YOUTUBE_DAILY_QUOTA_UNITS >= 17000 is configured.
2. Google Flow / AI Video Credits reference ledger (50 daily free + 1,000/month bonus)
   and Hugging Face ZeroGPU I2V usage stats.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from story_pipeline.structured_log import log_print, log_recoverable_error

BASE_DIR = Path(__file__).resolve().parent.parent
QUOTA_STATE_FILE = BASE_DIR / "story_pipeline" / "quota_state.json"

PT_TZ = ZoneInfo("America/Los_Angeles")
YOUTUBE_INSERT_COST = 1600
YOUTUBE_THUMB_COST = 50
YOUTUBE_COMMENT_COST = 50


def _today_pt() -> str:
    return datetime.now(PT_TZ).strftime("%Y-%m-%d")


def _month_pt() -> str:
    return datetime.now(PT_TZ).strftime("%Y-%m")


def _default_state() -> dict[str, Any]:
    return {
        "pt_date": _today_pt(),
        "pt_month": _month_pt(),
        "youtube_daily_quota_limit": int(os.getenv("YOUTUBE_DAILY_QUOTA_UNITS", "10000")),
        "youtube_daily_max_uploads_cap": int(os.getenv("YOUTUBE_DAILY_MAX_UPLOADS", "10")),
        "youtube_uploads_today": 0,
        "youtube_units_today": 0,
        "youtube_quota_exhausted_today": False,
        "monthly_youtube_uploads": 0,
        "monthly_episodes_rendered": 0,
        "daily_i2v_clips": 0,
        "daily_t2v_clips": 0,
        "daily_parallax_clips": 0,
        "plan_notes": {
            "flow_daily_free_credits": 50,
            "flow_monthly_extra_credits": 1000,
            "cadence_target": "Every ~4h (at least every 5h), max valid daily quota",
        },
        "last_updated_utc": datetime.now(timezone.utc).isoformat(),
    }


def load_quota_state() -> dict[str, Any]:
    """Loads quota_state.json and rolls over daily/monthly counters on PT boundaries."""
    state = _default_state()
    if QUOTA_STATE_FILE.exists():
        try:
            loaded = json.loads(QUOTA_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state.update(loaded)
        except Exception as exc:
            log_recoverable_error("quota_planner.load_quota_state", exc)

    today = _today_pt()
    month = _month_pt()

    # Env vars can raise quota ceiling dynamically if YouTube API quota was increased
    state["youtube_daily_quota_limit"] = int(os.getenv("YOUTUBE_DAILY_QUOTA_UNITS", str(state.get("youtube_daily_quota_limit", 10000))))
    state["youtube_daily_max_uploads_cap"] = int(os.getenv("YOUTUBE_DAILY_MAX_UPLOADS", str(state.get("youtube_daily_max_uploads_cap", 10))))

    if state.get("pt_date") != today:
        log_print(f"📅 [Quota Planner] New YouTube quota day ({today} PT). Resetting daily counters.")
        state["pt_date"] = today
        state["youtube_uploads_today"] = 0
        state["youtube_units_today"] = 0
        state["youtube_quota_exhausted_today"] = False
        state["daily_i2v_clips"] = 0
        state["daily_t2v_clips"] = 0
        state["daily_parallax_clips"] = 0

    if state.get("pt_month") != month:
        log_print(f"🗓️ [Quota Planner] New monthly cycle ({month}). Resetting monthly counters.")
        state["pt_month"] = month
        state["monthly_youtube_uploads"] = 0
        state["monthly_episodes_rendered"] = 0

    return state


def save_quota_state(state: dict[str, Any]) -> None:
    state["last_updated_utc"] = datetime.now(timezone.utc).isoformat()
    QUOTA_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    QUOTA_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def use_custom_thumbnails() -> bool:
    """Custom thumbnail API uploads are skipped on Shorts by default (saves 50 units & avoids 403)."""
    return os.getenv("SKIP_CUSTOM_THUMBNAILS", "true").lower() not in ("true", "1", "yes")


def can_upload_youtube_today() -> tuple[bool, str, bool]:
    """
    Returns (allowed_to_upload, reason, allow_optional_comment).
    Calculates whether YouTube Data API units allow another upload today and whether
    optional 50-unit comment call should be skipped to squeeze max daily uploads.
    """
    state = load_quota_state()
    if state.get("youtube_quota_exhausted_today"):
        return False, "YouTube API returned uploadLimitExceeded earlier today (awaiting PT midnight reset).", False

    limit = int(state.get("youtube_daily_quota_limit", 10000))
    used = int(state.get("youtube_units_today", 0))
    uploads_today = int(state.get("youtube_uploads_today", 0))
    max_cap = min(int(state.get("youtube_daily_max_uploads_cap", 10)), limit // YOUTUBE_INSERT_COST)

    if uploads_today >= max_cap:
        return False, f"Daily maximum upload target reached ({uploads_today}/{max_cap} Shorts for {state['pt_date']} PT).", False

    remaining = limit - used
    thumb_cost = YOUTUBE_THUMB_COST if use_custom_thumbnails() else 0
    if remaining < YOUTUBE_INSERT_COST + thumb_cost:
        return False, f"Insufficient YouTube API quota units remaining today ({remaining} < {YOUTUBE_INSERT_COST + thumb_cost}).", False

    allow_comment = remaining >= (YOUTUBE_INSERT_COST + thumb_cost + YOUTUBE_COMMENT_COST)
    reason = f"Quota OK ({uploads_today + 1}/{max_cap} today, {used}/{limit} units used)"
    return True, reason, allow_comment


def record_youtube_upload(used_thumbnail: bool = True, used_comment: bool = True) -> dict[str, Any]:
    state = load_quota_state()
    cost = YOUTUBE_INSERT_COST + (YOUTUBE_THUMB_COST if used_thumbnail else 0) + (YOUTUBE_COMMENT_COST if used_comment else 0)
    state["youtube_uploads_today"] = int(state.get("youtube_uploads_today", 0)) + 1
    state["youtube_units_today"] = int(state.get("youtube_units_today", 0)) + cost
    state["monthly_youtube_uploads"] = int(state.get("monthly_youtube_uploads", 0)) + 1
    save_quota_state(state)
    return state


def mark_youtube_quota_exhausted() -> dict[str, Any]:
    state = load_quota_state()
    state["youtube_quota_exhausted_today"] = True
    save_quota_state(state)
    return state


def can_afford_youtube_units(units: int) -> bool:
    """Checks whether remaining daily YouTube quota cleanly covers an optional API call."""
    state = load_quota_state()
    if state.get("youtube_quota_exhausted_today"):
        return False
    limit = int(state.get("youtube_daily_quota_limit", 10000))
    used = int(state.get("youtube_units_today", 0))
    return (limit - used) >= max(0, int(units))


def record_youtube_api_units(units: int) -> dict[str, Any]:
    """Records arbitrary YouTube Data API unit spend (e.g., 50 units for videos.update)."""
    state = load_quota_state()
    state["youtube_units_today"] = int(state.get("youtube_units_today", 0)) + max(0, int(units))
    save_quota_state(state)
    return state


def record_render_stats(i2v_count: int = 0, t2v_count: int = 0, parallax_count: int = 0) -> dict[str, Any]:
    state = load_quota_state()
    state["monthly_episodes_rendered"] = int(state.get("monthly_episodes_rendered", 0)) + 1
    state["daily_i2v_clips"] = int(state.get("daily_i2v_clips", 0)) + i2v_count
    state["daily_t2v_clips"] = int(state.get("daily_t2v_clips", 0)) + t2v_count
    state["daily_parallax_clips"] = int(state.get("daily_parallax_clips", 0)) + parallax_count
    save_quota_state(state)
    return state


def print_daily_monthly_budget_banner() -> None:
    state = load_quota_state()
    limit = int(state.get("youtube_daily_quota_limit", 10000))
    max_cap = min(int(state.get("youtube_daily_max_uploads_cap", 10)), limit // YOUTUBE_INSERT_COST)
    log_print(
        f"📊 [Quota Planner] Date={state['pt_date']} PT | Today YT Uploads: {state['youtube_uploads_today']}/{max_cap} "
        f"({state['youtube_units_today']}/{limit} units) | Month: {state['monthly_youtube_uploads']} uploaded / {state['monthly_episodes_rendered']} rendered | "
        f"Clips today: I2V={state['daily_i2v_clips']}, T2V={state['daily_t2v_clips']}, Parallax={state['daily_parallax_clips']}"
    )
