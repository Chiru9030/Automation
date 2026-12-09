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
) -> None:
    """Records structured episode telemetry and reinforces top-scoring creative patterns."""
    cal = load_calibration()
    cal["total_episodes_scored"] = int(cal.get("total_episodes_scored", 0)) + 1
    save_calibration(cal)

    entry = {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "episode": episode_num,
        "topic": topic,
        "llm_score": round(float(llm_score), 2),
        "verdict": audit_verdict,
        "gates": gates,
        "video_stats": video_stats or {},
    }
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
