"""
prompts/image_prompts.py
─────────────────────────
Centralized prompt templates for the Image Generation Engine.
Inject using POSITIVE_TEMPLATE.format(**vars) and NEGATIVE_BASE.
"""

# ─── POSITIVE PROMPT TEMPLATE ────────────────────────────────────────────────
POSITIVE_TEMPLATE = """{visual_prompt}, {visual_anchor}, {character_dna}, \
Unreal Engine 5 cinematic render, volumetric god-rays, ray-traced reflections, \
physically-based lighting, subsurface scattering, 8k resolution, \
ultra-detailed textures, {style_tokens}, \
vertical 9:16 frame composition, 1080x1920, masterpiece"""

STYLE_TOKENS = {
    "sci-fi": "hyper-realistic dark sci-fi, cold cyan volumetric rim lighting, neon atmospheric haze, moody contrast",
    "comedy": "3D Pixar animation, vibrant saturated colors, Disney cinematic lighting, expressive character design",
    "horror": "unsettling cinematic horror, deep shadows, single cold spotlight, volumetric fog, Blender Cycles render",
    "nature": "photorealistic nature documentary, golden hour warm sunlight, shallow depth-of-field, National Geographic",
    "historical": "period-accurate historical render, warm sepia-toned cinematic, detailed environment design",
    "default": "cinematic photoreal render, balanced studio lighting, high color fidelity, IMAX quality"
}

# ─── NEGATIVE PROMPT ─────────────────────────────────────────────────────────
NEGATIVE_BASE = """\
blurry, out of focus, low quality, jpeg artifact, watermark, text overlay, \
distorted anatomy, extra limbs, deformed hands, missing fingers, face smear, \
flat lighting, oversaturated cartoon, low resolution, pixelated, grainy, \
letterbox bars, black bars, horizontal frame, 16:9 aspect ratio, \
duplicate subjects, cloned faces, copy-paste errors"""

# ─── POLLINATIONS FLUX TEMPLATE ──────────────────────────────────────────────
POLLINATIONS_URL_TEMPLATE = (
    "https://image.pollinations.ai/prompt/{encoded_prompt}"
    "?width=1080&height=1920&nologo=true&model=flux&enhance=true&seed={seed}"
)

# ─── VIDEO PROMPT ENHANCEMENT ───────────────────────────────────────────────
# Applied on top of scene.video_prompt before sending to Wan/CogVideoX
VIDEO_CINEMATIC_SUFFIX = """, \
continuous fluid motion, physically accurate dynamics, 30fps, \
no scene cuts, no flash transitions, smooth camera only, \
vertical 9:16 composition, 1080x1920, masterpiece quality, \
perfect lighting continuity throughout clip"""

VIDEO_NEGATIVE = """\
static image, frozen, no motion, text overlay, watermark, \
horizontal bars, bad anatomy, blurry, low quality, artifacts, \
abrupt cut, flash transition, strobing, duplicate frame"""
