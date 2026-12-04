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
        "Fontsize": 90,
        "PrimaryColour": "&H00FFFFFF",   # White
        "SecondaryColour": "&H00FFD700", # Gold highlight (active word)
        "OutlineColour": "&H00000000",
        "BackColour": "&H80000000",
        "Bold": 1, "Italic": 0, "Underline": 0,
        "Alignment": 2,  # Bottom center
        "MarginL": 60, "MarginR": 60, "MarginV": 220,
        "Outline": 3, "Shadow": 2,
    },
    "modern_minimalist": {
        "Name": "Default",
        "Fontname": "Montserrat",
        "Fontsize": 80,
        "PrimaryColour": "&H00FFFFFF",
        "SecondaryColour": "&H0000FFFF",  # Cyan highlight
        "OutlineColour": "&H00000000",
        "BackColour": "&HA0000000",
        "Bold": 1, "Italic": 0, "Underline": 0,
        "Alignment": 2,
        "MarginL": 70, "MarginR": 70, "MarginV": 200,
        "Outline": 3, "Shadow": 2,
    },
    "bold_impact": {
        "Name": "Default",
        "Fontname": "Impact",
        "Fontsize": 95,
        "PrimaryColour": "&H00FFFFFF",
        "SecondaryColour": "&H00FF4444",  # Red highlight
        "OutlineColour": "&H00000000",
        "BackColour": "&H90000000",
        "Bold": 1, "Italic": 0, "Underline": 0,
        "Alignment": 2,
        "MarginL": 50, "MarginR": 50, "MarginV": 230,
        "Outline": 4, "Shadow": 3,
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
