"""
prompts/video_prompts.py
─────────────────────────
Centralized cinematic video generation prompt templates.
Used by text_to_video_engine.py when calling Wan2.1, CogVideoX, etc.
"""

# ─── CAMERA MOTION TO CINEMATIC DESCRIPTION ──────────────────────────────────
CAMERA_MOTION_MAP = {
    "smooth-zoom-in": "smooth steady gimbal dolly push-in toward the foreground subject with drifting foreground dust and depth separation",
    "smooth-lateral-pan-right": "fluid 24mm Steadicam lateral tracking glide from left to right across multi-layered depth planes",
    "vertical-tilt-reveal": "cinematic 35mm crane tilt upward from floor detail to looming upper scale with moving light rays",
    "climax-pull-back": "dynamic wide-angle drone pullback revealing vast environmental scale and active motion",
    "loop-convergence-zoom": "controlled 50mm push-in converging cleanly on core subject with subtle rim-light sweep",
    "dramatic-pulse": "tense optical rack focus shifting from blurred foreground object to sharp moving hero subject",
    "pan-right": "smooth documentary tracking pan gliding left to right with parallax depth offset",
    "rapid-push-in-shake": "energetic low-angle push-in punch with kinetic energy and atmospheric particle drift",
}

# ─── MASTER STYLE TOKENS (appended to every video prompt) ────────────────────
VIDEO_MASTER_SUFFIX = (
    "continuous natural physical motion, moving environment elements, dynamic lighting shift, "
    "photorealistic cinema camera movement, razor-sharp focus on foreground subject, "
    "vertical 9:16 composition 1080x1920, zero static frames"
)

VIDEO_NEGATIVE_PROMPT = (
    "static image, no motion, frozen, text overlay, watermark, "
    "horizontal letterbox, 16:9, bad anatomy, blurry, artifacts, "
    "morphing, melted face, extra limbs, hallucinated person, floating blobs, "
    "ghosting, typography, poster, abrupt cut, flash, strobing, duplicate frames, low quality"
)

LENS_TOKENS = (
    "10mm", "12mm", "14mm", "16mm", "24mm", "28mm", "35mm", "50mm", "85mm",
    "anamorphic", "ultra-wide", "macro", "telephoto", "wide-angle", "wide angle",
)

KINEMATICS_TOKENS = (
    "falling", "fall", "tumbling", "tumble", "plunging", "plunge", "surging", "surge",
    "filtering", "filter", "swirling", "swirl", "fracturing", "fracture", "collapsing", "collapse",
    "rippling", "ripple", "lunging", "lunge", "sweeping", "sweep", "moving", "move",
    "pushing", "push", "running", "run", "descending", "descend", "accelerating", "accelerate",
    "drifting", "drift", "shattering", "shatter", "spinning", "spin", "plummeting", "plummet",
    "floating", "float", "racing", "race", "diving", "dive", "cutting", "cut", "vibrating", "vibrate",
    "hovering", "hover", "turning", "turn", "stepping", "step", "walking", "walk", "reaching", "reach",
    "stumbling", "stumble", "reacting", "react", "gesturing", "gesture", "holding", "hold",
    "pointing", "point", "shaking", "shake", "leaning", "lean", "looking", "look",
    "gliding", "glide", "tilting", "tilt", "pulling", "pull", "tracking", "track",
    "shimmering", "shimmer", "rotating", "rotate", "orbiting", "orbit", "zooming", "zoom",
    "panning", "pan", "rising", "rise", "crashing", "crash", "flowing", "flow",
)

# ─── DURATION TARGETS BY SCENE NUMBER ────────────────────────────────────────
# Target video clip duration in seconds for each scene position
SCENE_DURATION_TARGETS = {
    1: 7.0,   # Hook — slightly shorter for instant impact
    2: 8.0,   # Wonder
    3: 8.5,   # Breakdown
    4: 8.5,   # Escalation
    5: 9.0,   # Climax
    6: 7.0,   # Loop lead-in
}
DEFAULT_SCENE_DURATION = 8.0

# ─── MODEL-SPECIFIC PARAMETER CONFIGS ────────────────────────────────────────
MODEL_PARAMS = {
    "wan2.1": {
        "num_inference_steps": 20,
        "guidance_scale": 7.5,
        "fps": 16,
        "num_frames": 81,  # ~5s at 16fps
        "resolution": "480x832",  # Wan2.1 1.3B native (upscale to 1080x1920)
    },
    "cogvideox": {
        "num_inference_steps": 50,
        "guidance_scale": 6.0,
        "fps": 8,
        "num_frames": 49,
        "resolution": "480x720",
    },
    "pollinations": {
        "fps": 24,
        "duration": 8,
    },
}
