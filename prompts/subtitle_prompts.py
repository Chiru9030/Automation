"""
prompts/subtitle_prompts.py
─────────────────────────────
Centralized subtitle style and timing prompt configurations.
Covers ASS/SSA styling and Remotion JSON subtitle schemas.
"""

# ─── ASS SUBTITLE STYLE DEFINITIONS ─────────────────────────────────────────
ASS_STYLES = {
    "hormozi_highlight": {
        "Name": "Default",
        "Fontname": "Anton",
        "Fontsize": 86,
        "PrimaryColour": "&H00FFFFFF",   # White
        "SecondaryColour": "&H0000E5FF", # Electric Gold highlight
        "OutlineColour": "&H00000000",
        "BackColour": "&H96000000",
        "Bold": 0, "Italic": 0, "Underline": 0,
        "Alignment": 2,
        "MarginL": 60, "MarginR": 60, "MarginV": 485,
        "Outline": 7, "Shadow": 4,
    },
    "modern_minimalist": {
        "Name": "Default",
        "Fontname": "Anton",
        "Fontsize": 84,
        "PrimaryColour": "&H00FFFFFF",
        "SecondaryColour": "&H00FFE600",  # Cyan highlight
        "OutlineColour": "&H00000000",
        "BackColour": "&H96000000",
        "Bold": 0, "Italic": 0, "Underline": 0,
        "Alignment": 2,
        "MarginL": 60, "MarginR": 60, "MarginV": 485,
        "Outline": 7, "Shadow": 4,
    },
    "bold_impact": {
        "Name": "Default",
        "Fontname": "Anton",
        "Fontsize": 88,
        "PrimaryColour": "&H00FFFFFF",
        "SecondaryColour": "&H0066FF55",  # Neon mint highlight
        "OutlineColour": "&H00000000",
        "BackColour": "&H96000000",
        "Bold": 0, "Italic": 0, "Underline": 0,
        "Alignment": 2,
        "MarginL": 55, "MarginR": 55, "MarginV": 485,
        "Outline": 7, "Shadow": 4,
    }
}

# Default theme
DEFAULT_SUBTITLE_STYLE = "hormozi_highlight"

# ─── TOP HOOK BANNER STYLE ───────────────────────────────────────────────────
TOP_BANNER_STYLE = {
    "Fontname": "Anton",
    "Fontsize": 68,
    "PrimaryColour": "&H00000000",   # Black text
    "BackColour": "&H00FFD700",      # Gold background box
    "Bold": 1,
    "Alignment": 8,                  # Top center
    "MarginV": 80,
    "Outline": 0, "Shadow": 1,
}

# ─── SUBTITLE TIMING RULES ───────────────────────────────────────────────────
# Controls when each word appears relative to its TTS timestamp
SUBTITLE_TIMING_CONFIG = {
    "pre_roll_ms": 50,       # Show word 50ms before TTS speaks it
    "hold_ms": 80,           # Keep word highlighted for 80ms after spoken
    "max_chars_per_line": 28, # Force line break after this many chars
    "max_words_simultaneous": 2, # Max words shown at same time
}
