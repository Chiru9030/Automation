"""
prompts/audit_prompts.py
─────────────────────────
LLM-based audit evaluation prompts.
Gate 7: Gemini evaluates final script quality score 1–10.
"""

SCRIPT_QUALITY_AUDIT_PROMPT = """
You are a ruthless viral YouTube Shorts script editor & fact-checker (10+ years, 100M+ Shorts views).
Score strictly on a 1–10 scale across 5 axes:
- IMMEDIATELY FAIL (<7.5) any script that invents/extrapolates unverified math, distorts headline thresholds, repeats visual environments across scenes, uses robotic AI filler ("digital footprint", "invisible line", "rare commodity"), or opens softly without an instant curiosity gap.
- Honestly score crisp, vivid, factually faithful 70–115 word scripts with distinct scene visuals and sharp spoken cadence at 7.5–9.3.

EVALUATE THIS SCRIPT:
Topic: {topic}
Total word count: {word_count}
Scenes: {num_scenes}

SCENE 1 (Hook): {scene1_narration}
MIDDLE SCENES: {scene2_narration}
FINAL SCENE: {last_narration}

SCORING AXES (each 0–10, weighted average):
1. HOOK POWER (weight 30%): Does Scene 1 stop a fast scroll within 2 seconds with concrete stakes or a surprising verified fact/question?
2. INFORMATION DENSITY (weight 20%): Zero filler words; every beat reveals a new mechanism, specific number, or escalation.
3. EMOTIONAL ARC & FACTUALITY (weight 20%): Domain-accurate logic building smoothly to Scene 4 stakes (zero invented pseudoscience or math leaps).
4. LOOP DESIGN (weight 15%): Does the final scene end cleanly on a memorable complete punchline echoing Scene 1 (zero abrupt fragments or "subscribe" CTAs)?
5. VIRAL SHAREABILITY & VOICE CADENCE (weight 15%): Reads effortlessly aloud at high energy and triggers curiosity comments/shares.

Output JSON ONLY:
{{
  "hook_power": 8,
  "information_density": 7,
  "emotional_arc": 8,
  "loop_design": 8,
  "viral_shareability": 9,
  "weighted_score": 7.95,
  "verdict": "PASS" or "FAIL",
  "fail_reason": "null or specific reason if score < 7.5",
  "improvement_suggestion": "one concrete improvement if score < 7.5"
}}

CRITICAL: verdict = "PASS" only if weighted_score >= 7.5. Otherwise "FAIL".
"""

VIDEO_QUALITY_AUDIT_PROMPT = """
You are a cinematic video quality auditor for YouTube Shorts.
Given this video clip description and metadata, audit whether it meets broadcast standards.

Video path: {video_path}
Duration: {duration}s
Resolution: {width}x{height}
Has audio: {has_audio}
FPS: {fps}
Scene: {scene_description}

Does this meet production standards for viral YouTube Shorts?
Consider: motion quality, visual continuity, scene relevance, production value.

Output JSON ONLY:
{{
  "motion_quality": 8,
  "visual_continuity": 7,
  "scene_relevance": 9,
  "production_value": 8,
  "overall_score": 8.0,
  "verdict": "PASS" or "FAIL",
  "fail_reason": "null or reason"
}}
"""

TOPIC_NEWS_AUDIT_PROMPT = """
You are a content moderation expert.
Evaluate whether this AI-generated YouTube Shorts topic is:
1. Safe for all audiences (no graphic violence, hate speech, misinformation)
2. Factually grounded (the science premise must be plausible, even if hypothetical)
3. Genuinely interesting to 16–35 year olds
4. Not already viral/overdone (not "What if gravity stopped" or "What if time froze")

Topic: {topic}
Hook premise: {hook_premise}
News inspiration: {news_source}

Output JSON ONLY:
{{
  "is_safe": true,
  "is_factually_grounded": true,
  "has_novelty": true,
  "audience_appeal": 8,
  "verdict": "APPROVE" or "REJECT",
  "reject_reason": "null or reason"
}}
"""
