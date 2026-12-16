"""
prompts/script_prompts.py
─────────────────────────
Centralized prompt templates for the Script Generation Engine.
All prompt variables are uppercase constants; use format(**vars) to inject.
"""

CINEMATIC_SCRIPT_SYSTEM = """You are a top 0.1% short-form documentary creator (Kurzgesagt + Veritasium + Zack D. Films retention craft).
Every Scene 1 line opens an irresistible curiosity gap within 2 seconds; every middle scene escalates with a concrete physical mechanism or verifiable surprise; and every final scene delivers a sharp complete punchline locking back into Scene 1.
NEVER use stale cliches ("What if you accidentally...", "Have you ever wondered...", "Imagine if...") or vague AI filler ("digital footprint", "invisible line", "rare commodity", "unseen war", "everything we knew").
Output STRICT JSON only — zero markdown, zero prose outside the JSON."""

COHESIVE_FILM_SUFFIX = (
    "cinematic still, shot on 35mm ARRI Alexa, dramatic volumetric lighting, "
    "shallow depth of field, moody film color grade, hyper-realistic, "
    "no text, no screens, no UI labels, no signage"
)

CINEMATIC_SCRIPT_USER = """
TOPIC: {topic}
REAL-WORLD NEWS CONTEXT: {news_context}
HOOK PREMISE: {hook_premise}
TOP HOOK BANNER: {banner}
CATEGORY: {category}
VISUAL ART STYLE: {style}
EPISODE: #{ep_num}

═══ VIRAL STORYTELLING & PACING RULES ═══
1. Generate STRICTLY 5 high-impact scenes (or 6 if needed for climax payoff).
2. Each scene MUST contain 16–22 spoken words (5.5–8.0 seconds) — NEVER write short 8–10 word stubs.
3. TOTAL SPOKEN WORDS: strictly 80–115 words across ALL 5 scenes (~30–46 seconds runtime).
4. Vary your opening style dynamically — start mid-action or with a startling fact/measurement ("Right now, deep beneath...", "A single gram of...", "Scientists just caught...", "Four seconds after...").
5. CONCRETE SPECIFICITY & BAN VAGUE FLUFF: Anchor the story in exact verifiable facts, numbers, dates, specs, and causal mechanisms from REAL-WORLD NEWS CONTEXT & HOOK PREMISE. NEVER use filler clichés like "rewrote the laws of physics", "shattered everything we knew", or "deadliest war is won through comments".
6. Loop & Grammar Rule: EVERY scene — especially the final scene — MUST be 100% grammatically complete sentences ending cleanly with `.` or `?`. Never cut off mid-sentence. End with a razor-sharp twist that thematically echoes Scene 1.
7. Numeric Figures Rule: ALWAYS write numbers and currency using digits across ALL scenes (e.g. "$7.4 billion", "122,000 km/h", "6,000", "25%") — NEVER spell them out in words like "Seven point four billion" so kinetic captions stay punchy on screen while Kokoro reads them cleanly.

═══ NARRATIVE ARC ═══
• Scene 1 — The Hook (12–20 words): scroll-stopping opening with explicit numerical digits (0-9, e.g. '6,000' or '$7.4 billion', NEVER spell out numbers in words!) OR ending cleanly with '?' or '!' (zero bland declarative sentences).
• Scene 2 — Beneath the Surface (16–22 words): concrete mechanism, scale, or hidden reality behind the headline.
• Scene 3 — The Turning Point (16–22 words): surprising bottleneck, conflict, or verified consequence faithful to the subject domain.
• Scene 4 — High-Stakes Impact (16–22 words): real-world stakes for technology, science, or human behavior (ONLY mention physical/atmospheric disaster if the topic itself is physics/cosmos).
• Scene 5/6 — Climax & Loop (14–22 words): memorable complete punchline echoing Scene 1's theme.

═══ REQUIRED FIELDS ═══
• top_hook_banner: bold headline under 55 characters.
• title_a: primary YouTube Short title under 82 chars (crisp factual/numeric hook, zero clickbait clichés).
• title_b: distinct alternate A/B test YouTube Short title under 82 chars (curiosity-gap or stakes-question angle for 24h auto-swap).
• description_hook: 1 crisp factual hook sentence + 1 topic-specific engagement question for Line 1 of the YouTube Short description.
• character_dna: invariant visual subject signature (for science/space/tech stories without a human hero, describe the central recurring subject/environment & palette in >=20 chars instead of inventing a random human).
• visual_anchor: unified environment + lighting palette across all scenes.
• For EVERY scene:
  - search_query: 2-4 concrete real-world photography nouns for stock/NASA lookup (never abstract words like "AI" or camera words — e.g. "server room glowing racks", "astronomical observatory telescope stars", "microscope petri dish bacteria").
  - video_prompt: 35-55 word prompt putting the CORE CONCRETE VISUAL SUBJECT & NATURAL PHYSICAL MOTION FIRST (match documentaries naturally; do NOT force fake people into astronomy/hardware shots). Strictly AVOID computer monitors, laptop screens, dashboards, terminal UIs, holographic HUDs, charts, or signs/labels (renderers garble screen text) — prefer physical hardware, gold silicon wafers, glowing optical fibers, abstract light waveforms, or macro textures, plus lens token at the end.
  - visual_prompt: concise 20-30 word subject-first visual description avoiding readable screens/monitors/UI labels (prefer abstract glowing waveforms, physical hardware, or macro shots) and ending with unified film aesthetic (`cinematic still, shot on 35mm ARRI Alexa, dramatic volumetric lighting, shallow depth of field, moody film color grade, hyper-realistic, no text, no screens, no UI labels, no signage`).
  - camera_motion: one of [smooth-zoom-in, smooth-lateral-pan-right, vertical-tilt-reveal,
    dramatic-pulse, climax-pull-back, loop-convergence-zoom].
  - sfx: one of [impact_boom, whoosh, pop, riser, heartbeat, silence].
  - duration_seconds: float 6.0–9.5.
{analytics_rules}

Output JSON only:
{{
  "episode_title": "...",
  "top_hook_banner": "...",
  "title_a": "...",
  "title_b": "...",
  "description_hook": "...",
  "hook_headline": "VIRAL HOOK 3-4 WORDS",
  "character_dna": "...",
  "visual_anchor": "...",
  "total_words_count": 105,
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
      "search_query": "concrete 3-word visual subject",
      "video_prompt": "24mm anamorphic wide-angle shot...",
      "visual_prompt": "..."
    }}
  ],
  "seo_tags": ["science", "discovery", "space", "technology", "curiosity"],
  "hashtags": ["#shorts", "#science", "#discovery", "#technology"],
  "pinned_comment": "..."
}}
"""

TOPIC_FROM_NEWS_PROMPT = """
You are a viral content strategist for YouTube Shorts.

Here are today's trending news headlines:
{headlines}

Your task: based on REAL current events above, invent ONE irresistible, surprising
viral YouTube Shorts concept that sparks instant curiosity for 16–38 year olds:
1. Inspired by a concrete, verifiable headline above (spaceflight, deep ocean, history mystery, computer hardware, extreme physics, or real wildlife).
2. Vary your hook format — do NOT default every topic to "What if you accidentally...". Mix sharp real-world revelations ("Why Earth's core...", "How a tiny microchip...", "Inside the physics of...") with mind-bending experiments!
3. Strictly concrete & empirically real — NEVER fabricate fictional features, invented names, nonexistent sounds, or physical impossibilities not present in the source headline (e.g. no "singing canyons on Mars" from rocky slope photos). Avoid ambiguous pop-health or speculative pseudoscience.
4. Has NOT been covered before (avoid: gravity off, freeze time, read minds, bank balance, cells acting like radios/antennas).
5. TOPIC LENGTH <= 60 chars (short punchy hook that never clips mid-phrase in YouTube titles).

Topics already used (DO NOT repeat any of these):
{used_topics}

Output JSON ONLY:
{{
  "topic": "CONCISE PUNCHY CONCEPT UNDER 60 CHARS",
  "top_hook_banner": "CATCHY BANNER UNDER 55 CHARS",
  "hook_premise": "2-sentence science explanation of the shocking consequence...",
  "category": "Dark Sci-Fi | Relatable Comedy | Science Paradox | Historical Mystery",
  "style": "Hyper-realistic CGI dark sci-fi Unreal Engine 5 render, 8k",
  "news_source_headline": "the headline that inspired this topic",
  "news_source_name": "Publisher name from headline (e.g. The Guardian, NASA, TechCrunch)",
  "viral_angle": "why this will get millions of views"
}}
"""

import re as _re

_DANGLING_TAIL_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for",
    "from", "in", "into", "is", "its", "of", "on", "or", "over",
    "that", "the", "their", "this", "to", "under", "was", "with",
}


def clip_clean_words(txt: str, limit: int) -> str:
    """Clips headline text on word boundaries while stripping dangling articles/prepositions/possessives."""
    t = (txt or "").strip("?!.,: ")
    if len(t) <= limit:
        return t
    cut = t[:limit].rsplit(" ", 1)[0].strip("?!.,: ")
    if not cut:
        cut = t[:limit].strip()
    words = cut.split()
    while words:
        tail_clean = words[-1].strip("?!.,:;—–-")
        tail_lower = tail_clean.lower()
        if tail_lower.endswith(("'s", "’s", "s'", "s’")):
            stripped = _re.sub(r"(?:'s|’s|'|’)$", "", tail_clean)
            if stripped:
                words[-1] = stripped
            elif len(words) > 1:
                words.pop()
            else:
                break
            continue
        if len(words) > 1 and tail_lower in _DANGLING_TAIL_WORDS:
            words.pop()
            continue
        break
    return " ".join(words).strip("?!.,: ") or cut
