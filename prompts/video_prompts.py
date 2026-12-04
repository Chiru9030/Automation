"""
prompts/video_prompts.py
─────────────────────────
Centralized cinematic video generation prompt templates.
Used by text_to_video_engine.py when calling Wan2.1, CogVideoX, etc.
"""

# ─── CAMERA MOTION TO CINEMATIC DESCRIPTION ──────────────────────────────────
CAMERA_MOTION_MAP = {
    "smooth-zoom-in": "slow dramatic camera dolly forward push-in into the scene, smooth continuous motion, 60fps",
    "smooth-lateral-pan-right": "cinematic 24mm tracking pan shot moving smoothly from left to right",
    "vertical-tilt-reveal": "Dutch-angle 35mm vertical tilt reveal moving dynamically from low to high",
    "climax-pull-back": "high-velocity wide-angle epic scope pull-back revealing catastrophic scale",
    "loop-convergence-zoom": "centered 50mm portrait camera convergence zoom matching opening framing",
    "dramatic-pulse": "suspenseful high-tension camera zoom with rapid focus pull and intense lighting",
    "pan-right": "cinematic slow tracking pan shot moving smoothly left to right",
    "rapid-push-in-shake": "rapid 10mm push-in punch with subtle handheld micro-shake and motion blur",
}

# ─── MASTER STYLE TOKENS (appended to every video prompt) ────────────────────
VIDEO_MASTER_SUFFIX = (
    "continuous fluid motion, physically accurate dynamics, "
    "Unreal Engine 5 cinematic render, volumetric god-rays, ray-traced reflections, "
    "physically-based lighting, 8k resolution, vivid saturated colors, "
    "vertical 9:16 frame composition 1080x1920, masterpiece quality"
)

VIDEO_NEGATIVE_PROMPT = (
    "static image, no motion, frozen, text overlay, watermark, "
    "horizontal letterbox, 16:9, bad anatomy, blurry, artifacts, "
    "abrupt cut, flash, strobing, duplicate frames, low quality"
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
