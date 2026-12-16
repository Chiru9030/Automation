"""
Autonomous Self-Training & Calibration Feedback Loop.

Instead of inventing ad-hoc prompt strategies on every run, the pipeline records
both audit rejections and top-scoring episodes into structured memory:
  - story_pipeline/learned_rules.json      (distilled DOs & DON'Ts injected into prompts)
  - story_pipeline/episode_scores.jsonl    (rolling quality scores + engine metrics)
  - story_pipeline/pipeline_calibration.json (dynamic numeric guardrails)
  - story_pipeline/training_failures.jsonl (full incident log for diagnosis)
"""

from __future__ import annotations

import datetime
import json
import math
import re
from pathlib import Path
from typing import Any

from story_pipeline.structured_log import log_print, log_recoverable_error

BASE_DIR = Path(__file__).resolve().parent.parent
CALIBRATION_FILE = BASE_DIR / "story_pipeline" / "pipeline_calibration.json"
LEARNED_RULES_FILE = BASE_DIR / "story_pipeline" / "learned_rules.json"
EPISODE_SCORES_FILE = BASE_DIR / "story_pipeline" / "episode_scores.jsonl"

DEFAULT_CALIBRATION: dict[str, Any] = {
    "max_script_words": 120,
    "min_script_words": 80,
    "image_retry_delay_seconds": 25,
    "primary_gemini_model": "gemini-3.5-flash",
    "audio_speed_rate": "+0%",
    "strict_llm_min_score": 7.5,
    "video_min_motion_diff": 3.5,
    "total_failures_triaged": 0,
    "total_episodes_scored": 0,
    "last_failure_timestamp": None,
}

DEFAULT_RULES: dict[str, Any] = {
    "avoid_patterns": [
        "Never open with slow filler ('Today we...', 'In this video...') — hit immediate tension or discovery on word 1.",
        "Keep spoken script total strictly between 75 and 125 words so pacing stays punchy under 50 seconds.",
        "Keep consistent visual subject and lighting anchor (character_dna + visual_anchor) across scenes without forcing human characters into pure science/cosmos visuals.",
        "Never include watermark words, logos, or text badges in visual_prompt / video_prompt.",
    ],
    "winning_patterns": [
        "Rotate scroll-stopping hooks: startling real discovery, hidden design flaw, counter-intuitive body/history fact, or extreme physics paradox.",
        "Pair specific optical lens framing (24mm anamorphic, 35mm macro, 10mm ultra-wide) with kinetic motion verbs.",
    ],
    "top_retention_hooks": [],
    "retention_anti_patterns": [],
    "analytics_summary": {},
    "best_episodes": [],
    "updated_utc": None,
}


def load_calibration() -> dict[str, Any]:
    data = dict(DEFAULT_CALIBRATION)
    if CALIBRATION_FILE.exists():
        try:
            loaded = json.loads(CALIBRATION_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
        except Exception as exc:
            log_recoverable_error("self_trainer.load_calibration", exc)
    return data


def save_calibration(data: dict[str, Any]) -> None:
    CALIBRATION_FILE.parent.mkdir(parents=True, exist_ok=True)
    CALIBRATION_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_learned_rules() -> dict[str, Any]:
    rules = {
        "avoid_patterns": list(DEFAULT_RULES["avoid_patterns"]),
        "winning_patterns": list(DEFAULT_RULES["winning_patterns"]),
        "best_episodes": [],
        "updated_utc": None,
    }
    if LEARNED_RULES_FILE.exists():
        try:
            loaded = json.loads(LEARNED_RULES_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                rules.update(loaded)
                # Strip any old polluted single-episode title rules accidentally appended in earlier runs
                rules["avoid_patterns"] = [
                    r for r in rules.get("avoid_patterns", [])
                    if isinstance(r, str) and " on '" not in r and len(r) <= 180
                ][-10:]
        except Exception as exc:
            log_recoverable_error("self_trainer.load_learned_rules", exc)
    return rules


def save_learned_rules(rules: dict[str, Any]) -> None:
    rules["updated_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    LEARNED_RULES_FILE.parent.mkdir(parents=True, exist_ok=True)
    LEARNED_RULES_FILE.write_text(json.dumps(rules, indent=2), encoding="utf-8")


def get_analytics_rules_block(limit: int = 3) -> str:
    """Returns top 3 empirically proven retention rules from 48h+ YouTube Analytics for script prompts."""
    rules = load_learned_rules()
    summary = rules.get("analytics_summary") or {}
    hooks = [str(h) for h in (rules.get("top_retention_hooks") or []) if h]
    anti = [str(a) for a in (rules.get("retention_anti_patterns") or []) if a]
    if not hooks and not anti:
        return ""

    out = ["", "═══ 48H YOUTUBE RETENTION TELEMETRY RULES (EMPIRICAL) ═══"]
    if summary.get("avg_retention_pct"):
        out.append(
            f"Channel 48h+ Avg Retention: {float(summary['avg_retention_pct']):.1f}% across "
            f"{int(summary.get('video_count', 0))} Shorts."
        )
    # Mix top high-retention hooks with top anti-pattern within the 3-rule prompt budget
    if anti and limit >= 2:
        combined = hooks[: max(1, limit - 1)] + anti[:1]
        for extra in hooks[max(1, limit - 1) :] + anti[1:]:
            if len(combined) >= limit:
                break
            combined.append(extra)
    else:
        combined = (hooks + anti)[:limit]
    for item in combined[:limit]:
        out.append(f"  - {item}")
    return "\n".join(out)


def get_prompt_training_context() -> str:
    """
    Returns compact empirical guidance distilled from prior episode audits and scores,
    injected directly into Topic and Script generation prompts.
    """
    cal = load_calibration()
    rules = load_learned_rules()

    avoid = rules.get("avoid_patterns", [])[-8:]
    winning = rules.get("winning_patterns", [])[-5:]
    best_eps = rules.get("best_episodes", [])[-3:]
    ret_hooks = rules.get("top_retention_hooks", [])[-3:]

    lines = [
        f"CALIBRATED TARGETS: script={cal['min_script_words']}-{cal['max_script_words']} words, "
        f"minimum critic pass bar={cal['strict_llm_min_score']}/10.",
        "MANDATORY AVOID RULES (LEARNED FROM PRIOR AUDIT FAILURES):",
    ]
    for r in avoid:
        lines.append(f"  - {r}")
    if winning:
        lines.append("PROVEN HIGH-RETENTION PATTERNS:")
        for w in winning:
            lines.append(f"  + {w}")
    if ret_hooks:
        lines.append("TOP 48H ANALYTICS RETENTION HOOKS:")
        for rh in ret_hooks[:3]:
            lines.append(f"  * {rh}")
    if best_eps:
        lines.append("TOP SCORING REFERENCE TOPICS:")
        for ep in best_eps:
            lines.append(f"  * {ep.get('topic', '')} (score={ep.get('score', 0):.1f})")
    return "\n".join(lines)


def learn_from_rejection(gate_name: str, reason: str, script_data: dict | None = None) -> dict[str, Any]:
    """Extracts an actionable rule from an audit rejection and updates calibration."""
    cal = load_calibration()
    rules = load_learned_rules()
    low = (reason or "").lower()

    new_rule: str | None = None
    if "too short" in low or "pacing rejection" in low:
        cal["min_script_words"] = max(72, min(85, int(cal.get("min_script_words", 80)) + 2))
        new_rule = f"Increase narration richness: ensure total word count >= {cal['min_script_words']} across 5-6 scenes."
    elif "too long" in low or "exceed" in low:
        cal["max_script_words"] = min(122, int(cal.get("max_script_words", 120)) - 4)
        new_rule = f"Tighten phrasing: keep total spoken words <= {cal['max_script_words']} to guarantee <55s duration."
    elif "hook" in low:
        new_rule = "Open Scene 1 with an immediate stakes-first discovery, paradox, or tension fact under 18 words (no slow throat-clearing)."
    elif "continuity" in low or "dna" in low:
        new_rule = "Keep consistent visual subject and lighting anchor (character_dna + visual_anchor) across scenes matching the topic domain."
    elif "frozen" in low or "diff=" in low or ("clip" in low and "motion" in low):
        new_rule = "Every video_prompt must specify bold camera movement plus moving foreground elements (sparks, waves, debris)."
    elif "sync" in low or "subtitle" in low or "marginv" in low:
        new_rule = "Ensure natural punctuation without ellipsis pauses so edge-tts emits clean word boundaries."
    elif "quality score" in low or "strict critic score" in low:
        if "hallucinat" in low or "contradict" in low or "pseudoscien" in low:
            new_rule = "Never extrapolate or invent unverified statistics or domain-alien disasters; cite ONLY exact facts from the headline."
        elif "repetitive" in low or "density" in low:
            new_rule = "Give every scene a unique physical setting, concrete cause-and-effect mechanism, and zero repeated filler lines."
        else:
            new_rule = "Ensure Scene 1 opens with sharp stakes, Beats 2-4 escalate concretely, and Scene 5 completes the opening loop."

    if new_rule:
        avoid = [a for a in rules.get("avoid_patterns", []) if a != new_rule]
        avoid.append(new_rule)
        rules["avoid_patterns"] = avoid[-12:]
        save_learned_rules(rules)
        log_print(f"🧠 [Self-Trainer] Learned new rule from [{gate_name}]: {new_rule}")

    save_calibration(cal)
    return {"calibration": cal, "learned_rule": new_rule}


def record_episode_outcome(
    episode_num: int,
    topic: str,
    llm_score: float,
    audit_verdict: str,
    gates: dict[str, str],
    video_stats: dict[str, int] | None = None,
    highlight_note: str = "",
    youtube_video_id: str = "",
    category: str = "",
    hook_headline: str = "",
) -> None:
    """Records structured episode telemetry and reinforces top-scoring creative patterns."""
    cal = load_calibration()
    cal["total_episodes_scored"] = int(cal.get("total_episodes_scored", 0)) + 1
    save_calibration(cal)

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    entry = {
        "timestamp": now_iso,
        "episode": episode_num,
        "topic": topic,
        "llm_score": round(float(llm_score), 2),
        "verdict": audit_verdict,
        "gates": gates,
        "video_stats": video_stats or {},
    }
    if youtube_video_id:
        entry["youtube_video_id"] = youtube_video_id
        entry["published_at_utc"] = now_iso
    if category:
        entry["category"] = category
    if hook_headline:
        entry["hook_headline"] = hook_headline
    try:
        EPISODE_SCORES_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(EPISODE_SCORES_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception as exc:
        log_recoverable_error("self_trainer.write_episode_score", exc)

    if audit_verdict == "PASS" and llm_score >= 8.0:
        rules = load_learned_rules()
        best = [b for b in rules.get("best_episodes", []) if b.get("topic") != topic]
        best.append({"episode": episode_num, "topic": topic, "score": round(float(llm_score), 2)})
        best = sorted(best, key=lambda x: x.get("score", 0), reverse=True)[:6]
        rules["best_episodes"] = best
        if highlight_note and highlight_note not in rules.get("winning_patterns", []):
            wins = rules.get("winning_patterns", []) + [highlight_note]
            rules["winning_patterns"] = wins[-8:]
        save_learned_rules(rules)
        log_print(f"🏆 [Self-Trainer] Reinforced Episode #{episode_num} (score={llm_score:.2f}/10) into winning memory.")


def attach_youtube_video_id(
    episode_num: int,
    video_id: str,
    topic: str = "",
    category: str = "",
    hook_headline: str = "",
) -> None:
    """Stamps youtube_video_id and published_at_utc onto the matching episode_scores.jsonl record."""
    if not video_id or not EPISODE_SCORES_FILE.exists():
        return
    try:
        lines = EPISODE_SCORES_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
        parsed = []
        updated = False
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        for ln in lines:
            if not ln.strip():
                continue
            item = json.loads(ln)
            parsed.append(item)
        for item in reversed(parsed):
            if int(item.get("episode", -1)) == int(episode_num):
                item["youtube_video_id"] = video_id
                item["published_at_utc"] = now_iso
                if category and not item.get("category"):
                    item["category"] = category
                if hook_headline and not item.get("hook_headline"):
                    item["hook_headline"] = hook_headline
                updated = True
                break
        if not updated:
            parsed.append({
                "timestamp": now_iso,
                "published_at_utc": now_iso,
                "episode": episode_num,
                "topic": topic or f"Episode {episode_num}",
                "youtube_video_id": video_id,
                "category": category,
                "hook_headline": hook_headline,
                "verdict": "PASS",
                "llm_score": 8.0,
            })
        EPISODE_SCORES_FILE.write_text("\n".join(json.dumps(x) for x in parsed) + "\n", encoding="utf-8")
    except Exception as exc:
        log_recoverable_error("self_trainer.attach_youtube_video_id", exc)


def _load_episode_video_metadata() -> dict[str, dict[str, Any]]:
    """Indexes episode_scores.jsonl by youtube_video_id for analytics correlation."""
    meta: dict[str, dict[str, Any]] = {}
    if not EPISODE_SCORES_FILE.exists():
        return meta
    try:
        for ln in EPISODE_SCORES_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not ln.strip():
                continue
            item = json.loads(ln)
            vid = str(item.get("youtube_video_id") or "").strip()
            if vid:
                meta[vid] = item
    except Exception as exc:
        log_recoverable_error("self_trainer.load_video_meta", exc)
    return meta


def analyze_youtube_analytics_rows(
    rows: list[Any],
    metadata_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Parses YouTube Analytics rows ([video_id, views, averageViewPercentage, averageViewDuration, likes]
    or dicts), ranks retention, and writes empirical hook rules + anti-patterns to learned_rules.json.
    """
    meta = metadata_by_id or {}
    records: list[dict[str, Any]] = []
    for row in rows or []:
        if isinstance(row, dict):
            vid = str(row.get("video") or row.get("video_id") or "").strip()
            views = int(row.get("views") or 0)
            avg_pct = float(row.get("averageViewPercentage") or 0.0)
            avg_dur = float(row.get("averageViewDuration") or 0.0)
            likes = int(row.get("likes") or 0)
        elif isinstance(row, (list, tuple)) and len(row) >= 5:
            vid = str(row[0] or "").strip()
            views = int(row[1] or 0)
            avg_pct = float(row[2] or 0.0)
            avg_dur = float(row[3] or 0.0)
            likes = int(row[4] or 0)
        else:
            continue
        if not vid or (views == 0 and avg_pct == 0.0):
            continue
        info = meta.get(vid, {})
        topic = str(info.get("topic") or info.get("title") or vid).strip()
        hook = str(info.get("hook_headline") or "").strip()
        category = str(info.get("category") or "").strip()
        rank_score = round(avg_pct * 0.75 + min(25.0, math.log1p(views) * 3.5) + min(10.0, likes * 0.5), 2)
        records.append({
            "video_id": vid,
            "topic": topic,
            "hook": hook,
            "category": category,
            "views": views,
            "avg_pct": round(avg_pct, 1),
            "avg_dur": round(avg_dur, 1),
            "likes": likes,
            "rank_score": rank_score,
        })

    if not records:
        return {}

    records.sort(key=lambda r: r["rank_score"], reverse=True)
    avg_ret = round(sum(r["avg_pct"] for r in records) / len(records), 1)
    avg_dur = round(sum(r["avg_dur"] for r in records) / len(records), 1)
    tot_views = sum(r["views"] for r in records)

    anti_patterns: list[str] = []
    flop_ids: set[str] = set()
    if len(records) >= 2:
        bottom = sorted(records, key=lambda r: (r["avg_pct"], r["rank_score"]))[0]
        if bottom["avg_pct"] < max(68.0, records[0]["avg_pct"] - 10.0):
            flop_ids.add(bottom["video_id"])
            anti_patterns.append(
                f"Avoid low-retention pacing/framing ({bottom['avg_pct']:.0f}% retention, {bottom['views']} views): {bottom['topic'][:58]}"
            )
    for rec in records:
        if rec["avg_pct"] < 55.0:
            flop_ids.add(rec["video_id"])
            if len(anti_patterns) < 3:
                msg = f"Tighten opening hook & drop stagnant angle ({rec['avg_pct']:.0f}% retention): {rec['topic'][:58]}"
                if msg not in anti_patterns:
                    anti_patterns.append(msg)

    top_pool = [r for r in records if r["video_id"] not in flop_ids and r["avg_pct"] >= 60.0] or records[:1]
    top_hooks: list[str] = []
    for rec in top_pool[:3]:
        label = f"{rec['topic'][:58]}" + (f" [{rec['category']}]" if rec["category"] else "")
        top_hooks.append(
            f"Emulate high-retention Short ({rec['avg_pct']:.0f}% retention, {rec['views']} views): {label}"
        )

    rules = load_learned_rules()
    rules["top_retention_hooks"] = top_hooks[:3]
    rules["retention_anti_patterns"] = anti_patterns[:3]
    summary = {
        "avg_retention_pct": avg_ret,
        "avg_view_duration_sec": avg_dur,
        "total_views": tot_views,
        "video_count": len(records),
        "best_topic": records[0]["topic"],
        "best_video_id": records[0]["video_id"],
        "updated_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    rules["analytics_summary"] = summary

    existing_wins = [w for w in rules.get("winning_patterns", []) if "Emulate high-retention Short" not in w]
    rules["winning_patterns"] = (existing_wins + top_hooks[:2])[-6:]
    if anti_patterns:
        existing_avoid = [a for a in rules.get("avoid_patterns", []) if "low-retention" not in a and "stagnant angle" not in a]
        rules["avoid_patterns"] = (existing_avoid + anti_patterns[:2])[-10:]

    save_learned_rules(rules)
    return summary


def _parse_utc_iso(ts_raw: Any) -> datetime.datetime | None:
    if not ts_raw:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)
    except ValueError as exc:
        log_recoverable_error("self_trainer.parse_utc_iso", exc)
        return None


def sync_youtube_analytics_feedback(
    token_path: Path | None = None,
    min_age_hours: float = 48.0,
) -> dict[str, Any] | None:
    """
    Queries YouTube Analytics API at startup for Shorts published 48–72+ hours ago.
    Gracefully skips if credentials are missing, lack yt-analytics.readonly scope, or no aged Shorts exist.
    """
    tok_p = token_path or (BASE_DIR / "youtube_tokens.json")
    if not tok_p.exists():
        log_print("ℹ️ [Analytics Self-Trainer] Skipping 48h YouTube Analytics sync (youtube_tokens.json absent).")
        return None
    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
    except ImportError as exc:
        log_recoverable_error("self_trainer.analytics_imports", exc)
        return None

    try:
        creds = Credentials.from_authorized_user_file(str(tok_p))
        granted_scopes = set(creds.scopes or [])
        if granted_scopes and "https://www.googleapis.com/auth/yt-analytics.readonly" not in granted_scopes:
            log_print(
                "ℹ️ [Analytics Self-Trainer] Skipping 48h retention sync (token lacks yt-analytics.readonly scope — "
                "re-run `python3 generate_tokens.py --youtube --push-gh` once to activate)."
            )
            return None

        meta_by_id = _load_episode_video_metadata()
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        cutoff_dt = now_utc - datetime.timedelta(hours=min_age_hours)

        # Identify videos recorded locally that have already crossed the >= 48h threshold
        aged_ids: set[str] = set()
        for vid, item in meta_by_id.items():
            pub_dt = _parse_utc_iso(item.get("published_at_utc") or item.get("timestamp"))
            if pub_dt and pub_dt <= cutoff_dt:
                aged_ids.add(vid)

        end_date = cutoff_dt.date().isoformat()
        start_date = (now_utc - datetime.timedelta(days=30)).date().isoformat()
        analytics = build("youtubeAnalytics", "v2", credentials=creds)
        resp = (
            analytics.reports()
            .query(
                ids="channel==MINE",
                startDate=start_date,
                endDate=end_date,
                metrics="views,averageViewPercentage,averageViewDuration,likes",
                dimensions="video",
                sort="-views",
                maxResults=25,
            )
            .execute()
        )
        rows = resp.get("rows") or []
        if not rows:
            log_print("ℹ️ [Analytics Self-Trainer] No Shorts >48h old with finalized YouTube Analytics data yet; skipping.")
            return None

        # Filter out locally known videos under 48h old
        filtered_rows = []
        for r in rows:
            vid = str(r[0]) if r else ""
            if vid in meta_by_id:
                pub_dt = _parse_utc_iso(meta_by_id[vid].get("published_at_utc") or meta_by_id[vid].get("timestamp"))
                if pub_dt and vid not in aged_ids and pub_dt > cutoff_dt:
                    continue
            filtered_rows.append(r)

        if not filtered_rows:
            log_print("ℹ️ [Analytics Self-Trainer] Published videos have not reached the 48h maturity window yet.")
            return None

        # Enrich missing titles cleanly if Data API read access is available
        missing_title_ids = [str(r[0]) for r in filtered_rows if str(r[0]) not in meta_by_id][:15]
        if missing_title_ids:
            try:
                yt_data = build("youtube", "v3", credentials=creds)
                v_resp = yt_data.videos().list(part="snippet", id=",".join(missing_title_ids)).execute()
                for v_item in v_resp.get("items") or []:
                    vid = v_item.get("id", "")
                    snip = v_item.get("snippet") or {}
                    pub_at = snip.get("publishedAt")
                    pub_dt = _parse_utc_iso(pub_at)
                    if pub_dt and pub_dt > cutoff_dt:
                        continue
                    meta_by_id[vid] = {"topic": snip.get("title", vid), "published_at_utc": pub_at}
            except Exception as exc_v:
                log_recoverable_error("self_trainer.analytics_video_lookup", exc_v)

        summary = analyze_youtube_analytics_rows(filtered_rows, metadata_by_id=meta_by_id)
        if summary:
            log_print(
                f"📈 [Analytics Self-Trainer] Synced {summary['video_count']} Shorts (>48h) — "
                f"Avg Retention: {summary['avg_retention_pct']:.0f}%, Views: {summary['total_views']}"
            )
        return summary
    except Exception as exc:
        err_text = " ".join(str(exc).split())
        err_l = err_text.lower()
        if any(k in err_l for k in ("insufficient", "forbidden", "403", "401", "unauthorized", "accessnotconfigured")):
            log_print(f"ℹ️ [Analytics Self-Trainer] Skipping analytics sync ({err_text[:240]}).")
        else:
            log_recoverable_error("self_trainer.sync_youtube_analytics", exc)
        return None
