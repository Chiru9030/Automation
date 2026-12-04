"""
prompts/script_prompts.py
─────────────────────────
Centralized prompt templates for the Script Generation Engine.
All prompt variables are uppercase constants; use format(**vars) to inject.
"""

CINEMATIC_SCRIPT_SYSTEM = """You are an elite cinematic short-form video director who has produced
hundreds of viral YouTube Shorts (1M–50M+ views). Your scripts are engineered for
the first-scroll hook, the 3-second retention test, and loop-perfect endings.
Output STRICT JSON only — never markdown, never prose outside the JSON."""

CINEMATIC_SCRIPT_USER = """
TOPIC: {topic}
REAL-WORLD NEWS CONTEXT: {news_context}
HOOK PREMISE: {hook_premise}
TOP HOOK BANNER: {banner}
CATEGORY: {category}
VISUAL ART STYLE: {style}
EPISODE: #{ep_num}

═══ CINEMATIC PACING & NARRATIVE RULES ═══
1. Generate STRICTLY 5–6 immersive scenes.
2. Each scene lasts 6–9 seconds of spoken audio.
3. TOTAL SPOKEN WORDS: strictly 90–125 words across ALL scenes.
4. Language: fluent, natural English with documentary gravitas.
5. Scientific plausibility: anchor every claim in at least ONE real mechanism, statistic, or physical law (zero vague sci-fi handwaving).
6. Loop Architecture: end the final scene with a thought-provoking question or seamless bridge clause whose grammar leads straight back into Scene 1's opening hook.

═══ NARRATIVE ARC ═══
• Scene 1 — The Hook (14–20 words): shocking question grabbing instant curiosity.
• Scene 2 — Eerie Wonder (16–22 words): surreal initial experience or illusion of control.
• Scene 3 — Physics Breakdown (16–22 words): terrifying scientific consequence.
• Scene 4 — Escalating Stakes (16–22 words): survival failure, atmospheric collapse.
• Scene 5/6 — Climax & Paradox (18–24 words): mind-bending conclusion looping back to Scene 1.

═══ REQUIRED FIELDS ═══
• top_hook_banner: bold headline under 55 characters.
• character_dna: invariant protagonist visual appearance.
• visual_anchor: unified environment + lighting palette across all scenes.
• For EVERY scene:
  - video_prompt: cinema-grade 60+ word prompt with lens token + motion + UE5 lighting.
  - visual_prompt: 30-word image fallback prompt.
  - camera_motion: one of [smooth-zoom-in, smooth-lateral-pan-right, vertical-tilt-reveal,
    dramatic-pulse, climax-pull-back, loop-convergence-zoom].
  - sfx: one of [impact_boom, whoosh, pop, riser, heartbeat, silence].
  - duration_seconds: float 6.0–9.5.

Output JSON only:
{{
  "episode_title": "...",
  "top_hook_banner": "...",
  "hook_headline": "VIRAL HOOK 3-4 WORDS",
  "character_dna": "...",
  "visual_anchor": "...",
  "total_words_count": 105,
  "loop_lead_in": "...",
  "news_inspiration": "one sentence: what real news event inspired this topic",
  "scenes": [
    {{
      "scene_number": 1,
      "beat_number": 1,
      "hook_trigger": "Opening Hook",
      "narration": "...",
      "speaker": "speaker_1",
      "speaker_name": "Narrator",
      "sfx": "impact_boom",
      "camera_motion": "smooth-zoom-in",
      "duration_seconds": 7.5,
      "video_prompt": "24mm anamorphic wide-angle shot...",
      "visual_prompt": "..."
    }}
  ],
  "seo_tags": ["viral", "reels", "shorts", "whatif", "science", "trending"],
  "hashtags": ["#shorts", "#viral", "#reels", "#whatif", "#science"],
  "pinned_comment": "..."
}}
"""

TOPIC_FROM_NEWS_PROMPT = """
You are a viral content strategist for YouTube Shorts.

Here are today's trending news headlines:
{headlines}

Your task: based on REAL, current events above, invent ONE unique, mind-blowing
"What if..." or science paradox topic for YouTube Shorts that:
1. Is inspired by or related to one of the headlines above.
2. Is NOT a direct headline — it must be a creative "What if" extrapolation.
3. Has massive curiosity appeal for 16–35 year olds.
4. Has NOT been done before (avoid: gravity off, freeze time, read minds, bank balance).

Topics already used (DO NOT repeat any of these):
{used_topics}

Output JSON ONLY:
{{
  "topic": "...",
  "top_hook_banner": "CATCHY BANNER UNDER 55 CHARS",
  "hook_premise": "2-sentence science explanation of the shocking consequence...",
  "category": "Dark Sci-Fi | Relatable Comedy | Science Paradox | Historical Mystery",
  "style": "Hyper-realistic CGI dark sci-fi Unreal Engine 5 render, 8k",
  "news_source_headline": "the headline that inspired this topic",
  "viral_angle": "why this will get millions of views"
}}
"""
