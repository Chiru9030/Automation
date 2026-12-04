"""
prompts/voice_prompts.py
─────────────────────────
Centralized voice selection and SSML direction templates.
All voices are from edge-tts (Microsoft Neural TTS — 100% free).
"""

# ─── VOICE ROSTER ────────────────────────────────────────────────────────────
VOICE_ROSTER = {
    # Primary cinematic English narrators
    "christopher": {"voice": "en-US-ChristopherNeural", "style": "documentary", "rate": "-4%", "pitch": "-2Hz"},
    "guy": {"voice": "en-US-GuyNeural", "style": "newscast-casual", "rate": "-3%", "pitch": "0Hz"},
    "aria": {"voice": "en-US-AriaNeural", "style": "documentary", "rate": "-5%", "pitch": "+2Hz"},
    "jenny": {"voice": "en-US-JennyNeural", "style": "chat", "rate": "-3%", "pitch": "+1Hz"},
    "ryan": {"voice": "en-GB-RyanNeural", "style": "documentary", "rate": "-4%", "pitch": "-1Hz"},
    "sonia": {"voice": "en-GB-SoniaNeural", "style": "documentary", "rate": "-4%", "pitch": "+1Hz"},
    # High-energy / dramatic
    "davis": {"voice": "en-US-DavisNeural", "style": "chat", "rate": "-2%", "pitch": "-3Hz"},
    "tony": {"voice": "en-US-TonyNeural", "style": "excited", "rate": "0%", "pitch": "0Hz"},
}

# Default voice for a given category
CATEGORY_VOICE_MAP = {
    "Dark Sci-Fi": "christopher",
    "Science Paradox": "ryan",
    "Relatable Comedy": "guy",
    "Historical Mystery": "sonia",
    "Horror": "davis",
    "default": "christopher",
}

# ─── SSML TEMPLATE ───────────────────────────────────────────────────────────
SSML_SCENE_TEMPLATE = """<speak>
  <voice name="{voice_name}">
    <prosody rate="{rate}" pitch="{pitch}">
      {narration_text}
    </prosody>
  </voice>
</speak>"""

# ─── VOICE DIRECTION PROMPTS (For LLM to annotate pauses in scripts) ─────────
VOICE_ANNOTATION_PROMPT = """
You are a professional voiceover director.
Given this narration scene, add SSML pause markers <break time="Xs"/> at natural
breath points, sentence boundaries, and dramatic pauses. Keep all original words.

Scene narration:
{narration}

Output the annotated narration text with SSML break tags ONLY. No other output.
Example output: "What if gravity<break time="0.3s"/> simply... vanished?<break time="0.5s"/> Every object on Earth<break time="0.2s"/> would launch into space."
"""
