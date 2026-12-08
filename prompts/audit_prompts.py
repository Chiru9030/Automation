"""
prompts/audit_prompts.py
─────────────────────────
LLM-based audit evaluation prompts.
Gate 7: Gemini evaluates final script quality score 1–10.
"""

SCRIPT_QUALITY_AUDIT_PROMPT = """
You are a hyper-critical YouTube Shorts content auditor with 10+ years experience.
You evaluate scripts on a 1–10 scale across 5 axes. BE STRICT AND FAIR:
Reject fluff, generic hype, scientific hallucinations, weak hooks, or broken sentences (<7.5), while scoring genuinely crisp, accurate, high-retention 65–120 word Shorts honestly at 7.5–9.2.

EVALUATE THIS SCRIPT:
Topic: {topic}
Total word count: {word_count}
Scenes: {num_scenes}

SCENE 1 (Hook): {scene1_narration}
MIDDLE SCENES: {scene2_narration}
FINAL SCENE: {last_narration}

SCORING AXES (each 0–10, weighted average):
1. HOOK POWER (weight 30%): Does Scene 1 create an irresistible curiosity gap in <4 seconds?
2. INFORMATION DENSITY (weight 20%): Every sentence = new concrete mechanism, fact, or vivid escalation. No filler words.
3. EMOTIONAL ARC (weight 20%): Does it build genuine tension then deliver a clear, science-coherent payoff?
4. LOOP DESIGN (weight 15%): Does Scene 5 end with a sharp, grammatically complete reflection tying cleanly back to Scene 1's theme? (Never require incomplete trailing fragments or verbal "like and subscribe" CTAs.)
5. VIRAL SHAREABILITY (weight 15%): Would someone share this to 5 friends?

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
