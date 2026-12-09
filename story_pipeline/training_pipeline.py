"""
Autonomous Pipeline Quality Auditor & Self-Training Triage Pipeline.
Activated immediately whenever any pipeline stage or audit gate fails:
1. Enforces strict zero-tolerance: IMMEDIATELY halts execution and blocks progression.
2. Captures full telemetry and stack traces into training_failures.jsonl.
3. Invokes self_trainer.learn_from_rejection() so future scripts/prompts improve automatically.
4. Dispatches real-time training alerts to Telegram on mobile.
"""

from __future__ import annotations

import datetime
import json
import traceback
from pathlib import Path
from typing import Any

from story_pipeline.self_trainer import (
    learn_from_rejection,
    load_calibration,
    load_learned_rules,
    save_calibration,
    save_learned_rules,
)
from story_pipeline.structured_log import log_print, log_recoverable_error

BASE_DIR = Path(__file__).resolve().parent.parent
TRAINING_FAILURES_FILE = BASE_DIR / "story_pipeline" / "training_failures.jsonl"


def auto_heal_pipeline_state() -> list[str]:
    """
    Runs at startup to inspect recent incident logs, repair stale model calibrations,
    remove polluted learned rules, and trim oversized failure history automatically.
    """
    actions: list[str] = []
    cal = load_calibration()
    dirty_cal = False

    stale_models = ("gemini-2.0", "gemini-3.5-flash-lite", "gemini-4-hydrogen", "gemini-3.8-flash")
    if any(s in str(cal.get("primary_gemini_model", "")).lower() for s in stale_models):
        cal["primary_gemini_model"] = "gemini-3.5-flash"
        dirty_cal = True
        actions.append("Upgraded stale primary_gemini_model -> gemini-3.5-flash")

    if TRAINING_FAILURES_FILE.exists():
        lines = [l for l in TRAINING_FAILURES_FILE.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
        recent = []
        for l in lines[-12:]:
            try:
                recent.append(json.loads(l))
            except Exception as exc:
                log_recoverable_error("training_pipeline.parse_failure", exc)

        rate_hits = sum(1 for r in recent if any(k in str(r.get("error_message", "")).lower() for k in ("429", "resource_exhausted", "rate")))
        if rate_hits >= 2 and int(cal.get("image_retry_delay_seconds", 25)) < 35:
            cal["image_retry_delay_seconds"] = 35
            dirty_cal = True
            actions.append("Raised image_retry_delay_seconds -> 35s after recurring 429")

        g2_hits = sum(1 for r in recent if "gate2" in str(r.get("error_message", "")).lower())
        existing_rules = load_learned_rules().get("avoid_patterns", [])
        target_g2_rule = "Never extrapolate or invent unverified statistics or domain-alien disasters; cite ONLY exact facts from the headline."
        if g2_hits >= 2 and target_g2_rule not in existing_rules:
            learn_from_rejection("Auto-Heal Gate2", "strict critic score quality density hallucination")
            actions.append("Reinforced anti-hallucination/density rule from Gate2 history")

        if len(lines) > 50:
            TRAINING_FAILURES_FILE.write_text("\n".join(lines[-50:]) + "\n", encoding="utf-8")
            actions.append(f"Trimmed {TRAINING_FAILURES_FILE.name} to latest 50 entries")

    rules = load_learned_rules()
    if rules:
        save_learned_rules(rules)

    if dirty_cal:
        save_calibration(cal)

    if actions:
        log_print(f"🛠️ [Self-Heal Startup] Applied {len(actions)} automatic repair(s): {' | '.join(actions)}")
    return actions


def diagnose_root_cause(stage_name: str, error: Exception, payload: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    """Diagnoses root cause and determines corrective calibration."""
    err_str = str(error).lower()
    calibration = load_calibration()
    remedy: dict[str, Any] = {}

    if "404" in err_str or "not_found" in err_str or "no longer available" in err_str:
        diagnosis = "Deprecated or unavailable AI model endpoint."
        calibration["primary_gemini_model"] = "gemini-3.5-flash"
        remedy = {"action": "fallback_model_redirect", "model": "gemini-3.5-flash"}
    elif "429" in err_str or "resource_exhausted" in err_str or "quota" in err_str or "rate limit" in err_str:
        diagnosis = "API Rate Limit Exhaustion / Concurrency Quota hit."
        calibration["image_retry_delay_seconds"] = max(25, calibration.get("image_retry_delay_seconds", 20) + 10)
        remedy = {"action": "increase_backoff_delay", "new_delay_seconds": calibration["image_retry_delay_seconds"]}
    elif "pacing rejection" in err_str or "script too short" in err_str:
        diagnosis = "Generated script failed minimum word count requirement for retention."
        calibration["min_script_words"] = max(75, min(85, calibration.get("min_script_words", 80)))
        remedy = {"action": "enforce_longer_hook_narration", "min_words": calibration["min_script_words"]}
    elif "duration rejection" in err_str or "script too long" in err_str or "exceed" in err_str:
        diagnosis = "Generated script exceeded safe word count or duration ceiling."
        calibration["max_script_words"] = min(122, calibration.get("max_script_words", 120))
        remedy = {"action": "tighten_script_word_budget", "max_words": calibration["max_script_words"]}
    elif "visual rejection" in err_str or "file not found" in err_str:
        diagnosis = "Visual asset missing or failed strict visual inspection."
        remedy = {"action": "engage_multi_tier_visual_fallback", "ensure_disk_write": True}
    elif "frozen" in err_str or "gate4" in err_str or ("clip" in err_str and "motion" in err_str):
        diagnosis = "Video clip motion/sync check failed strict threshold."
        remedy = {"action": "enforce_ltx_wan_motion_or_smooth_boomerang"}
    elif "remotion" in err_str or "render" in err_str:
        diagnosis = "Video compositor rendering process failed or timed out."
        remedy = {"action": "enable_isolated_render_retries", "cleanup_stale_bundles": True}
    else:
        diagnosis = f"Stage failure in {stage_name}: {str(error)[:120]}"
        remedy = {"action": "general_stage_triage", "details": str(error)[:180]}

    calibration["total_failures_triaged"] = calibration.get("total_failures_triaged", 0) + 1
    calibration["last_failure_timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    save_calibration(calibration)

    script_payload = payload if isinstance(payload, dict) else None
    learn_from_rejection(stage_name, str(error), script_data=script_payload)
    return diagnosis, remedy


def trigger_failure_training(
    stage_name: str,
    error: Exception,
    payload: dict[str, Any] | None = None,
    episode_num: int | None = None,
    topic: str | None = None,
) -> None:
    """
    Executes instant training & triage pipeline upon any failure:
    1. Distills failure rule into learned_rules.json + calibration.
    2. Formats failure incident into training_failures.jsonl.
    3. Notifies mobile via Telegram.
    """
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    diagnosis, remedy = diagnose_root_cause(stage_name, error, payload)

    training_entry = {
        "timestamp": now_iso,
        "episode": episode_num,
        "topic": topic,
        "stage": stage_name,
        "error_type": type(error).__name__,
        "error_message": str(error),
        "traceback": traceback.format_exc(),
        "diagnosis": diagnosis,
        "remedy": remedy,
        "payload_snippet": str(payload)[:500] if payload else None,
    }

    try:
        TRAINING_FAILURES_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(TRAINING_FAILURES_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(training_entry) + "\n")
        log_print(f"📊 [Training Pipeline] Incident logged to dataset: {TRAINING_FAILURES_FILE.name}")
        log_print(f"🔬 [Diagnostic Triage] Root cause: {diagnosis}")
        log_print(f"⚙️ [Pipeline Calibration] Applied remedy: {remedy}")
    except Exception as log_err:
        log_print(f"⚠️ Failed to write training incident: {log_err}")

    try:
        from story_pipeline.telegram_notifier import notify_error
        alert_msg = (
            f"❌ Gate Failed: {stage_name}\n"
            f"⚠️ Error: {str(error)[:180]}\n"
            f"🔬 Diagnosis: {diagnosis}\n"
            f"⚙️ Calibration: {remedy.get('action')}\n\n"
            f"🛑 Execution halted immediately. Next steps blocked."
        )
        notify_error(
            stage_name=f"Training Pipeline [{stage_name}]",
            error_msg=alert_msg,
            exc=error,
            episode_num=episode_num,
            topic=topic,
        )
    except Exception as tele_err:
        log_recoverable_error("training_pipeline.telegram_notify", tele_err)

    log_print("🛑 [Strict Auditor] Execution halted. Process will NOT proceed to next stage.\n")
