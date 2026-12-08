"""
prompts/image_prompts.py
─────────────────────────
Centralized prompt templates for the Image Generation Engine.
Inject using POSITIVE_TEMPLATE.format(**vars) and NEGATIVE_BASE.
"""

# ─── POSITIVE PROMPT TEMPLATE ────────────────────────────────────────────────
POSITIVE_TEMPLATE = """{visual_prompt}, {visual_anchor}, {character_dna}, \
photorealistic cinematic depth of field, atmospheric volumetric lighting, \
rich natural textures, crisp micro-detail, sharp focal subject, \
{style_tokens}, vertical 9:16 frame composition, 1080x1920"""

STYLE_TOKENS = {
    "sci-fi": "dark futuristic cinematic frame, subtle cyan rim light, volumetric atmospheric haze, IMAX filmic contrast",
    "comedy": "vibrant Pixar-inspired 3D animation, warm rim light, expressive facial detail, crisp global illumination",
    "horror": "chilling cinematic thriller lighting, deep dramatic chiaroscuro, cold beam through dark fog, analog film grain",
    "nature": "National Geographic wildlife macro photography, golden hour side-lighting, shallow depth-of-field, natural lens bokeh",
    "historical": "authentic historical documentary cinematography, natural overcast film stock, tactile period architecture, warm tungsten glow",
    "default": "IMAX documentary cinematography, razor-sharp hero subject, natural volumetric lighting, high dynamic range contrast"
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
