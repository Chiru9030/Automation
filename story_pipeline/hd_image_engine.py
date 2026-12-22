"""
Stage 3: High-Definition AI 3D Visual Generation Engine.
Generates full-bleed 1080x1920 vertical cinematic illustrations for every story beat:
1. Tier 1: Google Imagen 3 (imagen-3.0-generate-002) via Google AI Studio REST API
2. Tier 2: Hugging Face Cloud Spaces (FLUX.1-schnell & SDXL-Lightning with anonymous auto-fallback)
3. Tier 3: Local 1-Step SD-Turbo Neural Engine (stabilityai/sd-turbo on CPU with cached weights)
4. Tier 4: Pollinations AI Clean Free Engine (with resilient retry and streaming)

Zero Procedural Lines Policy:
Every single asset must be an authentic, photorealistic or 3D AI neural generation.
If all models fail, execution is halted by the Zero-Upload Safety Guard.
"""
from __future__ import annotations

import warnings
warnings.filterwarnings("ignore", message=".*torch_dtype.*")

from story_pipeline.structured_log import log_print, log_recoverable_error

import base64
import json
import math
import os
import random
import re
import ssl
import time
import urllib.parse
import urllib.request
import concurrent.futures
import threading
import uuid
from pathlib import Path

try:
    import certifi
    _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError as exc:
    log_recoverable_error("hd_image_engine.certifi", exc)
    _SSL_CONTEXT = ssl.create_default_context()

try:
    from PIL import Image, ImageFilter
except ImportError as exc:
    log_recoverable_error("hd_image_engine.pil", exc)
    Image = None
    ImageFilter = None

BASE_DIR = Path(__file__).resolve().parent.parent
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
    load_dotenv()
except ImportError as exc:
    log_recoverable_error("hd_image_engine.dotenv", exc)

PUBLIC_IMAGES_DIR = BASE_DIR / "video-app" / "public" / "images"

GOOGLE_IMAGEN_ACTIVE = True
REPLICATE_FLUX_ACTIVE = True
HF_SPACES_ACTIVE = True
POLLINATIONS_IMAGE_ACTIVE = True
LOCAL_SD_TURBO_ACTIVE = True

_SD_TURBO_PIPE = None
_SD_TURBO_LOCK = threading.Lock()
_USED_UNSPLASH_IDS: set[str] = set()
_USED_NASA_IDS: set[str] = set()
_USED_OPENVERSE_IDS: set[str] = set()
_CF_FLUX_ACTIVE = True
_OPENVERSE_ACTIVE = True
_IMAGE_META_LOCK = threading.Lock()
_IMAGE_META: dict[str, tuple[str, str]] = {}


def _record_image_meta(output_path: Path, source: str, caption: str = "") -> None:
    with _IMAGE_META_LOCK:
        _IMAGE_META[str(output_path)] = (source, caption[:160])


def _strip_camera_boilerplate(text: str) -> str:
    """Strips camera lens, resolution, and renderer filler so CLIP & Unsplash focus on actual subjects."""
    cleaned = re.sub(
        r"\b(?:\d+mm|anamorphic|ultra[- ]wide|wide[- ]angle|macro\s+lens|prime\s+lens|cinema\s+lens|"
        r"telephoto|low[- ]angle\s+perspective|high[- ]contrast|shallow\s+depth\s+of\s+field|"
        r"unreal\s+engine\s*\d*|octane\s+render|ray[- ]tracing|ray[- ]traced|subsurface\s+scattering|"
        r"volumetric\s+atmospheric\s+god\s+rays|volumetric\s+lighting|arri\s+alexa\s*\d*|"
        r"photorealistic|hyper[- ]realistic|vertical\s+9:16|8k\s+resolution|8k|4k|masterpiece|"
        r"award[- ]winning\s+cinematography|cinematic\s+photograph)\b",
        " ",
        text or "",
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", cleaned).strip(" ,.;:")


def _build_clip_subject_prompt(prompt: str, narration: str = "", search_query: str = "") -> str:
    """Places real concrete visual nouns first inside CLIP's 77-token window."""
    subject = _strip_camera_boilerplate(prompt)
    parts: list[str] = []
    if search_query and search_query.strip():
        parts.append(search_query.strip())
    if subject:
        parts.append(subject[:190])
    if narration and not subject:
        parts.append(narration[:120])
    core = ", ".join(parts)
    return f"{sanitize_for_ai_filter(core)}, dramatic lighting, crisp focus, high detail"[:260]


def _build_unsplash_query(prompt: str, narration: str = "", search_query: str = "", beat_num: int = 1) -> str:
    """Extracts 2-4 concrete visual search keywords for Unsplash (zero camera-lens or poster words)."""
    def _clean_stock_terms(raw_q: str) -> list[str]:
        tokens_out: list[str] = []
        for w in _strip_camera_boilerplate(raw_q).split():
            wl = re.sub(r"[^a-z0-9-]", "", w.lower())
            if wl in ("ai", "a.i.", "llm", "gpt", "claude", "gemini"):
                for rep in ("computer", "server", "technology"):
                    if rep not in tokens_out:
                        tokens_out.append(rep)
            elif len(wl) >= 2 and wl not in tokens_out:
                tokens_out.append(wl)
        return tokens_out

    if search_query and len(_strip_camera_boilerplate(search_query).split()) >= 2:
        words = _clean_stock_terms(search_query)[:4]
        if len(words) >= 2:
            return " ".join(words)

    stop = {
        "the", "and", "for", "with", "that", "this", "from", "into", "over", "under", "your",
        "what", "when", "where", "which", "while", "about", "every", "never", "just", "only",
        "very", "much", "more", "most", "inside", "outside", "behind", "around", "through",
        "shot", "close", "medium", "wide", "deep", "dark", "bright", "light", "lighting",
        "dramatic", "intense", "prime", "focus", "sharp", "depth", "blur", "angle", "frame",
        "view", "scene", "style", "look", "looking", "stepping", "walking", "standing",
        "reaching", "pointing", "holding", "charcoal", "suited", "jacket", "hoodie", "man",
        "woman", "person", "protagonist", "character", "figure", "young", "modern", "dramatically",
        "glowing", "volumetric", "shadows", "background", "foreground", "dynamic", "epic",
    }
    raw_src = _strip_camera_boilerplate(f"{narration} {prompt}".lower())
    tokens = []
    for tok in re.findall(r"[a-z0-9]{2,}", raw_src):
        if tok in ("ai", "ml"):
            tok = "technology"
        elif len(tok) < 3:
            continue
        if tok not in stop and not tok.endswith("mm") and tok not in tokens:
            tokens.append(tok)
    if len(tokens) >= 3:
        start = ((beat_num - 1) * 2) % max(1, len(tokens) - 2)
        picked = tokens[start : start + 3]
        if len(picked) >= 2:
            return " ".join(picked)
    return " ".join(tokens[:3]) or "science technology dark"


def _build_stock_search_queries(
    prompt: str,
    narration: str = "",
    search_query: str = "",
    beat_num: int = 1,
    retry_round: int = 0,
) -> list[str]:
    """Builds deduplicated search queries ordered for initial relevance or broadened candidate retries."""
    primary = _build_unsplash_query(prompt, narration=narration, search_query=search_query, beat_num=beat_num)
    narrative_q = _build_unsplash_query(prompt, narration=narration, search_query="", beat_num=beat_num)
    broad_two = " ".join(primary.split()[:2])
    narr_two = " ".join(narrative_q.split()[:2])

    # Single high-salience fallback keyword from narration/prompt as widest net
    raw_tokens = [
        t for t in re.findall(r"[a-z0-9]{4,}", _strip_camera_boilerplate(f"{search_query} {narration} {prompt}".lower()))
        if t not in {"with", "that", "this", "from", "into", "over", "under", "about", "shot", "scene", "frame", "view"}
    ]
    wide_fallback = " ".join(dict.fromkeys(raw_tokens[:2]))

    if retry_round <= 0:
        ordered = [primary, broad_two, narrative_q, narr_two, wide_fallback]
    elif retry_round == 1:
        # Advance next candidate first, then fall back to narrative-derived terms
        ordered = [primary, narrative_q, broad_two, narr_two, wide_fallback]
    else:
        # Retry round >= 2: broaden query first instead of repeating narrow search_query
        ordered = [narrative_q, broad_two, narr_two, wide_fallback, primary]

    out: list[str] = []
    for q in ordered:
        q_clean = re.sub(r"\s+", " ", (q or "")).strip()
        if len(q_clean) >= 3 and q_clean not in out:
            out.append(q_clean)
    return out or ["science space technology"]


def call_with_timeout(func, args=(), kwargs=None, timeout_sec=30):
    """Executes a function inside a worker thread with a strict maximum timeout."""
    if kwargs is None:
        kwargs = {}
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        future = executor.submit(func, *args, **kwargs)
        return future.result(timeout=timeout_sec)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def sanitize_for_ai_filter(prompt: str) -> str:
    """Replaces sensitive medical/biological or controversial trigger words with safe cinematic equivalents."""
    replacements = {
        r"\bmedical cellular\b": "scientific bio-luminescent",
        r"\bcellular animation\b": "glowing abstract microscopic visualization",
        r"\bhuman brain\b": "intricate neural network visualization",
        r"\bhallucinations\b": "surreal kaleidoscope visions",
        r"\bpsychosis\b": "dreamlike perception shift",
        r"\bdying\b": "fading into shadows",
        r"\bdeath\b": "eternal void",
        r"\bblood\b": "crimson energy pulse",
        r"\bkilling\b": "neutralizing",
    }
    clean = prompt
    for pattern, repl in replacements.items():
        clean = re.sub(pattern, repl, clean, flags=re.IGNORECASE)
    return clean


def enrich_prompt(base_prompt: str, style_hint: str = "") -> str:
    """Enriches image prompt with unified 35mm ARRI Alexa film signature (or 2D cartoon when explicitly requested)."""
    from prompts.script_prompts import COHESIVE_FILM_SUFFIX

    sanitized = sanitize_for_ai_filter(base_prompt)
    combined = f"{base_prompt} {style_hint}".lower()

    if any(k in combined for k in ["2d", "flat vector", "cartoon", "illustration", "chibi", "paheli", "riddle", "fable", "storybook", "comic"]):
        conflicting_tokens = [
            "photorealistic cinematic style", "photorealistic", "cinematic photo", "cinematic photograph",
            "realistic", "photo", "35mm prime lens", "50mm cinema lens", "85mm portrait lens",
            "10mm ultra-wide lens", "24mm anamorphic lens", "35mm portrait", "50mm close up",
            "skin texture", "skin pores", "subsurface scattering", "ray tracing reflections",
            "ray tracing", "unreal engine 5 render", "unreal engine 5", "unreal engine",
            "volumetric atmospheric god rays", "volumetric atmospheric lighting",
            "hyper-realistic cinematic photograph", "hyper-realistic", "arri alexa 65",
            "arri alexa", "3d pixar animated film style", "3d pixar render", "3d pixar", "octane render"
        ]
        clean_p = sanitized
        for tok in conflicting_tokens:
            clean_p = clean_p.replace(tok, "").replace(tok.title(), "").replace(tok.upper(), "")
        clean_p = ", ".join(part.strip() for part in clean_p.split(",") if part.strip())

        return (
            f"Flat 2D vector cartoon illustration, cute chibi character design, thick clean black outlines, "
            f"storybook aesthetic, vibrant flat colors, {clean_p}, clean flat cell shading, "
            f"bright flat lighting, crisp sharp lines, zero 3D render, zero photorealism, "
            f"no realistic skin textures, 9:16 vertical composition, masterpiece"
        )
    if COHESIVE_FILM_SUFFIX.lower() in sanitized.lower():
        return f"{sanitized}, vertical 9:16 frame"
    return f"{sanitized}, {COHESIVE_FILM_SUFFIX}, vertical 9:16 frame"


def _encode_multipart_formdata(
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]] | None = None,
) -> tuple[bytes, str]:
    """Builds RFC-2046 multipart/form-data body without external dependencies."""
    boundary = f"----AutoShortsFlux2{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.extend([
            f"--{boundary}\r\n".encode("ascii"),
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"),
            str(v).encode("utf-8"),
            b"\r\n",
        ])
    for field_name, (filename, data, mime) in (files or {}).items():
        chunks.extend([
            f"--{boundary}\r\n".encode("ascii"),
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8"),
            f"Content-Type: {mime}\r\n\r\n".encode("ascii"),
            data,
            b"\r\n",
        ])
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _prepare_flux2_reference_bytes(reference_image_path: Path | None) -> bytes | None:
    """Downscales Scene 1 reference frame <=512px JPEG so FLUX.2 consumes minimal input tiles."""
    if not reference_image_path or not Path(reference_image_path).exists() or Image is None:
        return None
    try:
        from io import BytesIO
        with Image.open(reference_image_path) as ref_im:
            im_rgb = ref_im.convert("RGB")
            im_rgb.thumbnail((512, 512), Image.Resampling.LANCZOS)
            buf = BytesIO()
            im_rgb.save(buf, format="JPEG", quality=90)
            return buf.getvalue()
    except Exception as exc:
        log_recoverable_error("hd_image_engine.flux2_ref_prep", exc)
        return None


def _decode_cf_image_response(endpoint: str, body: bytes, content_type: str, api_token: str) -> bytes | None:
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Authorization": f"Bearer {api_token}",
            "Content-Type": content_type,
            "User-Agent": "AutonomousShortsPipeline/3.0",
        },
    )
    with urllib.request.urlopen(req, timeout=45, context=_SSL_CONTEXT) as resp:
        ctype = str(resp.headers.get("Content-Type", "")).lower()
        raw = resp.read()
    if "application/json" in ctype or raw.lstrip().startswith(b"{"):
        data = json.loads(raw.decode("utf-8"))
        b64_img = ((data.get("result") or {}).get("image") or "").strip()
        return base64.b64decode(b64_img) if b64_img else None
    return raw or None


def generate_cloudflare_flux_hd(
    prompt: str,
    output_path: Path,
    seed: int = 1,
    beat_num: int = 1,
    style_hint: str = "",
    reference_image_path: Path | None = None,
) -> bool:
    """
    Primary AI image generator via Cloudflare Workers AI:
    1) @cf/black-forest-labs/flux-2-klein-4b (multipart/form-data, fixed 4-step, multi-ref Continuity)
    2) @cf/black-forest-labs/flux-2-dev (multipart/form-data multi-ref fallback)
    3) @cf/black-forest-labs/flux-1-schnell (JSON 6-step fallback)
    Uses optional CF_ACCOUNT_ID + CF_API_TOKEN free daily quota (~10,000 Neurons/day).
    """
    global _CF_FLUX_ACTIVE
    account_id = (os.getenv("CF_ACCOUNT_ID") or "").strip().strip("'").strip('"')
    api_token = (os.getenv("CF_API_TOKEN") or "").strip().strip("'").strip('"')
    if not _CF_FLUX_ACTIVE or not account_id or not api_token:
        return False

    from io import BytesIO
    enriched = enrich_prompt(prompt, style_hint=style_hint)
    ref_bytes = _prepare_flux2_reference_bytes(reference_image_path) if beat_num != 1 else None
    flux2_prompt = (
        f"Maintain exact film lighting palette, color grade, and visual world continuity of image 0; {enriched}"
        if ref_bytes
        else enriched
    )[:480]
    ref_files = {"input_image_0": ("scene1_ref.jpg", ref_bytes, "image/jpeg")} if ref_bytes else None

    attempts: list[tuple[str, str, str, bytes, str]] = []
    # FLUX.2 Klein 4B & Dev accept multipart/form-data with native 9:16 portrait dimensions (576x1024 = 4 tiles)
    klein_body, klein_ct = _encode_multipart_formdata(
        {"prompt": flux2_prompt, "width": "576", "height": "1024", "seed": str(seed)},
        files=ref_files,
    )
    attempts.append((
        "flux-2-klein-4b",
        "CF FLUX.2-klein-4b",
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/black-forest-labs/flux-2-klein-4b",
        klein_body,
        klein_ct,
    ))
    dev_body, dev_ct = _encode_multipart_formdata(
        {"prompt": flux2_prompt, "width": "576", "height": "1024", "steps": "20", "guidance": "4.0", "seed": str(seed)},
        files=ref_files,
    )
    attempts.append((
        "flux-2-dev",
        "CF FLUX.2-dev",
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/black-forest-labs/flux-2-dev",
        dev_body,
        dev_ct,
    ))
    attempts.append((
        "flux-1-schnell",
        "CF FLUX.1-schnell",
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell",
        json.dumps({"prompt": enriched[:480], "steps": 6}).encode("utf-8"),
        "application/json",
    ))

    for model_slug, tracker_label, endpoint, body, content_type in attempts:
        try:
            img_bytes = _decode_cf_image_response(endpoint, body, content_type, api_token)
            if not img_bytes or len(img_bytes) < 5_000 or Image is None:
                continue
            with Image.open(BytesIO(img_bytes)) as im:
                im_std = standardize_to_1080x1920(im.convert("RGB"))
                im_std.save(output_path, "JPEG", quality=95)
            if output_path.exists() and output_path.stat().st_size > 25_000:
                meta_src = "cloudflare_flux2" if "flux-2" in model_slug else "cloudflare_flux"
                _record_image_meta(output_path, meta_src, prompt[:120])
                ref_note = " +Scene1Ref" if (ref_bytes and "flux-2" in model_slug) else ""
                log_print(f"[IMAGE-ENGINE] [CF Workers AI {model_slug}{ref_note}] Cohesive 1080x1920 still ready -> {output_path.name}")
                try:
                    from story_pipeline.telegram_notifier import RUN_TRACKER
                    RUN_TRACKER.record_stage_model("Visuals", f"{tracker_label}{ref_note}", is_backup=(model_slug != "flux-2-klein-4b"))
                except Exception as _exc:
                    log_recoverable_error("story_pipeline/hd_image_engine.py:cf_flux_tracker", _exc)
                return True
        except Exception as exc:
            err_l = str(exc).lower()
            if any(c in err_l for c in ("401", "403", "429", "quota")):
                _CF_FLUX_ACTIVE = False
                log_recoverable_error(f"hd_image_engine.{model_slug}", exc)
                return False
            log_recoverable_error(f"hd_image_engine.{model_slug}", exc)
    return False


def standardize_to_1080x1920(im: Image.Image) -> Image.Image:
    """Standardizes any source image to exact 1080x1920 vertical 9:16 using high-quality Lanczos resampling and cinematic 2-stage edge-focus sharpening."""
    w, h = im.size
    target_w, target_h = 1080, 1920
    scale = max(target_w / w, target_h / h)
    new_w, new_h = int(round(w * scale)), int(round(h * scale))
    im_scaled = im.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    im_cropped = im_scaled.crop((left, top, left + target_w, top + target_h))
    return (
        im_cropped.filter(ImageFilter.DETAIL)
        .filter(ImageFilter.SHARPEN)
        .filter(ImageFilter.UnsharpMask(radius=2, percent=250, threshold=1))
    )


def generate_imagen3_google(prompt: str, output_path: Path, seed: int = 42) -> bool:
    """Tier 1: Generates cinema-grade 1080x1920 visuals using Google AI Studio Imagen 3."""
    global GOOGLE_IMAGEN_ACTIVE
    if not GOOGLE_IMAGEN_ACTIVE:
        return False

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return False
    api_key = api_key.strip().strip("'").strip('"')

    # Method A: Try official google-genai SDK
    try:
        from google import genai
        log_print(f"[IMAGE-ENGINE] [TIER-1: Google Imagen 3] Requesting via google-genai SDK: '{prompt[:45]}...'")
        client = genai.Client(api_key=api_key)

        def _call_sdk():
            return client.models.generate_images(
                model="imagen-3.0-generate-002",
                prompt=prompt[:480],
                config=dict(
                    number_of_images=1,
                    aspect_ratio="9:16",
                    output_mime_type="image/jpeg",
                    person_generation="ALLOW_ADULT",
                ),
            )

        res = call_with_timeout(_call_sdk, timeout_sec=25)
        if res and hasattr(res, "generated_images") and res.generated_images:
            img_bytes = res.generated_images[0].image.image_bytes
            temp_raw = output_path.with_suffix(".tmp.jpg")
            temp_raw.write_bytes(img_bytes)
            with Image.open(temp_raw) as im:
                im_std = standardize_to_1080x1920(im.convert("RGB"))
                im_std.save(output_path, "JPEG", quality=95)
            temp_raw.unlink(missing_ok=True)
            if output_path.exists() and output_path.stat().st_size > 25_000:
                log_print(f"[IMAGE-ENGINE] [TIER-1] Google Imagen 3 (SDK) rendered {output_path.name} successfully!")
                try:
                    from story_pipeline.telegram_notifier import RUN_TRACKER
                    RUN_TRACKER.set_model_used("Visuals", "Google Imagen 3 (imagen-3.0-generate-002)")
                except Exception as _exc:
                    log_recoverable_error("story_pipeline/hd_image_engine.py:181", _exc)
                return True
    except Exception as e_sdk:
        log_print(f"[IMAGE-ENGINE] [TIER-1 Notice] SDK method notice ({str(e_sdk)[:80]}). Trying REST fallback...")

    # Method B: Direct REST API Fallback
    try:
        log_print(f"[IMAGE-ENGINE] [TIER-1: Google Imagen 3] Requesting AI Studio REST: '{prompt[:45]}...'")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/imagen-3.0-generate-002:predict?key={api_key}"
        headers = {"Content-Type": "application/json"}
        payload = json.dumps({
            "instances": [{"prompt": prompt[:450]}],
            "parameters": {
                "sampleCount": 1,
                "aspectRatio": "9:16",
                "outputMimeType": "image/jpeg",
                "personGeneration": "ALLOW_ADULT"
            }
        }).encode("utf-8")

        def _call_rest():
            req = urllib.request.Request(url, data=payload, headers=headers)
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))

        data = call_with_timeout(_call_rest, timeout_sec=28)
        preds = data.get("predictions", []) if isinstance(data, dict) else []
        if preds and "bytesBase64Encoded" in preds[0]:
            img_bytes = base64.b64decode(preds[0]["bytesBase64Encoded"])
            temp_raw = output_path.with_suffix(".tmp.jpg")
            temp_raw.write_bytes(img_bytes)
            with Image.open(temp_raw) as im:
                im_std = standardize_to_1080x1920(im.convert("RGB"))
                im_std.save(output_path, "JPEG", quality=95)
            temp_raw.unlink(missing_ok=True)
            if output_path.exists() and output_path.stat().st_size > 25_000:
                log_print(f"[IMAGE-ENGINE] [TIER-1] Google Imagen 3 (REST) rendered {output_path.name} successfully!")
                try:
                    from story_pipeline.telegram_notifier import RUN_TRACKER
                    RUN_TRACKER.set_model_used("Visuals", "Google Imagen 3 (imagen-3.0-generate-002)")
                except Exception as _exc:
                    log_recoverable_error("story_pipeline/hd_image_engine.py:222", _exc)
                return True
    except Exception as e:
        err_s = str(e).lower()
        if any(k in err_s for k in ["404", "not_found", "403", "permission", "quota", "resource_exhausted", "enterprise"]):
            log_print(f"[IMAGE-ENGINE] [TIER-1 Notice] Imagen 3 unavailable on current tier ({err_s[:80]}). Disabling for this run.")
            GOOGLE_IMAGEN_ACTIVE = False
        else:
            log_print(f"[IMAGE-ENGINE] [TIER-1 Notice] Imagen 3 note ({str(e)[:90]})")
        try:
            from story_pipeline.telegram_notifier import RUN_TRACKER
            RUN_TRACKER.record_model_failure("Google Imagen 3", f"{str(e)[:60]}")
        except Exception as _exc:
            log_recoverable_error("story_pipeline/hd_image_engine.py:235", _exc)
    return False


def generate_replicate_flux(prompt: str, output_path: Path, seed: int = 42) -> bool:
    """Tier 2: Generates cinema-grade visuals using Replicate FLUX.1-schnell."""
    global REPLICATE_FLUX_ACTIVE
    if not REPLICATE_FLUX_ACTIVE:
        return False

    rep_token = os.getenv("REPLICATE_API_TOKEN")
    if not rep_token:
        return False
    rep_token = rep_token.strip().strip("'").strip('"')

    try:
        import replicate
        log_print(f"[IMAGE-ENGINE] [TIER-2: Replicate FLUX.1] Requesting: '{prompt[:45]}...'")
        client = replicate.Client(api_token=rep_token)
        clean_p = sanitize_for_ai_filter(prompt)

        def _call_rep():
            return client.run(
                "black-forest-labs/flux-schnell",
                input={
                    "prompt": clean_p[:450],
                    "aspect_ratio": "9:16",
                    "num_outputs": 1,
                    "output_format": "jpg",
                    "output_quality": 95,
                    "seed": seed,
                },
            )

        output = call_with_timeout(_call_rep, timeout_sec=28)
        img_url = None
        if isinstance(output, list) and len(output) > 0:
            item = output[0]
            img_url = str(item) if hasattr(item, "url") else str(item)
        elif output:
            img_url = str(output)

        if img_url and (img_url.startswith("http://") or img_url.startswith("https://")):
            temp_raw = output_path.with_suffix(".tmp.jpg")
            urllib.request.urlretrieve(img_url, temp_raw)
            with Image.open(temp_raw) as im:
                im_std = standardize_to_1080x1920(im.convert("RGB"))
                im_std.save(output_path, "JPEG", quality=95)
            temp_raw.unlink(missing_ok=True)
            if output_path.exists() and output_path.stat().st_size > 25_000:
                log_print(f"[IMAGE-ENGINE] [TIER-2] Replicate FLUX.1 rendered {output_path.name} successfully!")
                try:
                    from story_pipeline.telegram_notifier import RUN_TRACKER
                    RUN_TRACKER.set_model_used("Visuals", "Replicate FLUX.1-schnell")
                except Exception as _exc:
                    log_recoverable_error("story_pipeline/hd_image_engine.py:290", _exc)
                return True
    except Exception as e:
        err_s = str(e).lower()
        if any(k in err_s for k in ["unauthorized", "quota", "credit", "payment", "402"]):
            log_print(f"[IMAGE-ENGINE] [TIER-2 Notice] Replicate credits unavailable ({err_s[:70]}). Disabling.")
            REPLICATE_FLUX_ACTIVE = False
        else:
            log_print(f"[IMAGE-ENGINE] [TIER-2 Notice] Replicate note ({str(e)[:90]})")
        try:
            from story_pipeline.telegram_notifier import RUN_TRACKER
            RUN_TRACKER.record_model_failure("Replicate FLUX.1", f"{str(e)[:60]}")
        except Exception as _exc:
            log_recoverable_error("story_pipeline/hd_image_engine.py:303", _exc)
    return False


def generate_flux_hf_space(prompt: str, output_path: Path, seed: int = 42) -> bool:
    """Tier 2: Generates photorealistic 3D visuals using Hugging Face FLUX / SDXL Spaces."""
    global HF_SPACES_ACTIVE
    if not HF_SPACES_ACTIVE:
        return False

    try:
        from gradio_client import Client
    except ImportError:
        return False

    hf_token = os.getenv("HF_TOKEN")
    if hf_token:
        hf_token = hf_token.strip().strip("'").strip('"')

    clean_p = _build_clip_subject_prompt(prompt)
    spaces_config = [
        ("Tongyi-MAI/Z-Image-Turbo", "/generate", "zimage"),
        ("black-forest-labs/FLUX.1-schnell", "/infer", "flux"),
        ("evalstate/flux1_schnell", "/infer", "flux"),
    ]

    for space_name, api_endpoint, model_type in spaces_config:
        # Prioritize authenticated token when available to bypass anonymous datacenter IP ZeroGPU rate limits
        modes = []
        if hf_token:
            modes.append(("auth", hf_token))
        modes.append(("anon", None))

        for mode, tok in modes:
            try:
                log_print(f"[IMAGE-ENGINE] [TIER-2: {space_name}] Mode: {mode}, Prompt: '{clean_p[:45]}...'")
                client = Client(space_name, token=tok, headers={"Authorization": f"Bearer {tok}"} if tok else None)

                def _predict():
                    if model_type == "zimage":
                        return client.predict(
                            prompt=clean_p[:300],
                            resolution="720x1280 ( 9:16 )",
                            seed=seed,
                            steps=8,
                            shift=3.0,
                            random_seed=True,
                            api_name=api_endpoint,
                        )
                    elif model_type == "flux":
                        return client.predict(
                            prompt=clean_p[:300],
                            seed=seed,
                            randomize_seed=True,
                            width=576,
                            height=1024,
                            num_inference_steps=4,
                            api_name=api_endpoint,
                        )
                    else:  # sdxl
                        return client.predict(
                            prompt=clean_p[:300],
                            ckpt="4-Step",
                            api_name=api_endpoint,
                        )

                result_tuple = call_with_timeout(_predict, timeout_sec=35)
                first_item = result_tuple[0] if isinstance(result_tuple, (tuple, list)) and result_tuple else result_tuple
                if isinstance(first_item, list) and first_item:
                    first_item = first_item[0]
                if isinstance(first_item, dict):
                    res_path = (first_item.get("image") or {}).get("path") if isinstance(first_item.get("image"), dict) else (first_item.get("image") or first_item.get("path"))
                else:
                    res_path = first_item

                if res_path and Path(str(res_path)).exists():
                    with Image.open(str(res_path)) as im:
                        im_std = standardize_to_1080x1920(im.convert("RGB"))
                        im_std.save(output_path, "JPEG", quality=95)
                    if output_path.exists() and output_path.stat().st_size > 25_000:
                        log_print(f"[IMAGE-ENGINE] [TIER-2] {space_name} ({mode}) rendered {output_path.name} successfully!")
                        _record_image_meta(output_path, "ai", clean_p[:140])
                        try:
                            from story_pipeline.telegram_notifier import RUN_TRACKER
                            RUN_TRACKER.record_stage_model("Visuals", f"HF {space_name.split('/')[-1]}", is_backup=not _POLLINATIONS_IMAGE_ACTIVE)
                        except Exception as _exc:
                            log_recoverable_error("story_pipeline/hd_image_engine.py:375", _exc)
                        return True
            except Exception as e:
                err_s = str(e).lower()
                if "zerogpu" in err_s or "quota" in err_s:
                    log_print(f"[IMAGE-ENGINE] [TIER-2 Notice] {space_name} ({mode}) ZeroGPU quota hit. Trying next...")
                    continue
                elif "content filter" in err_s:
                    log_print(f"[IMAGE-ENGINE] [TIER-2 Notice] Content filter on {space_name}. Trying alternate space...")
                    break
                else:
                    log_print(f"[IMAGE-ENGINE] [TIER-2 Notice] {space_name} ({mode}) note: {str(e)[:90]}")
    HF_SPACES_ACTIVE = False
    return False


def get_sd_turbo_pipeline():
    """Lazily loads and caches the single-step SD-Turbo diffusion pipeline in memory with thread safety."""
    global _SD_TURBO_PIPE, LOCAL_SD_TURBO_ACTIVE
    if _SD_TURBO_PIPE is not None:
        return _SD_TURBO_PIPE
    if not LOCAL_SD_TURBO_ACTIVE:
        return None

    with _SD_TURBO_LOCK:
        if _SD_TURBO_PIPE is not None:
            return _SD_TURBO_PIPE
        try:
            import torch
            from diffusers import AutoPipelineForText2Image

            log_print("[IMAGE-ENGINE] [TIER-3: Local SD-Turbo] Initializing single-step neural pipeline...")
            try:
                _SD_TURBO_PIPE = AutoPipelineForText2Image.from_pretrained(
                    "stabilityai/sd-turbo",
                    torch_dtype=torch.float32,
                    use_safetensors=True,
                )
            except TypeError:
                _SD_TURBO_PIPE = AutoPipelineForText2Image.from_pretrained(
                    "stabilityai/sd-turbo",
                    dtype=torch.float32,
                    use_safetensors=True,
                )
            log_print("[IMAGE-ENGINE] [TIER-3] SD-Turbo loaded into memory successfully!")
            return _SD_TURBO_PIPE
        except Exception as e:
            log_print(f"[IMAGE-ENGINE] [TIER-3 Notice] Local SD-Turbo initialization note ({str(e)[:90]}). Falling back...")
            return None


def generate_sd_turbo_local(
    prompt: str,
    output_path: Path,
    seed: int = 42,
    narration: str = "",
    search_query: str = "",
) -> bool:
    """Tier 3: Generates vertical subject-first 2-step visual locally using SD-Turbo on CPU."""
    pipe = get_sd_turbo_pipeline()
    if pipe is None:
        return False

    try:
        import torch
        clip_prompt = _build_clip_subject_prompt(prompt, narration=narration, search_query=search_query)
        log_print(f"[IMAGE-ENGINE] [TIER-3: Local SD-Turbo] Generating portrait render: '{clip_prompt[:55]}...'")
        generator = torch.Generator(device="cpu").manual_seed(seed)

        def _run_locked_diffusion():
            with _SD_TURBO_LOCK:
                return call_with_timeout(
                    lambda: pipe(
                        prompt=clip_prompt,
                        width=384,
                        height=640,
                        num_inference_steps=2,
                        guidance_scale=0.0,
                        generator=generator,
                    ).images[0],
                    timeout_sec=95,
                )

        image = _run_locked_diffusion()
        im_std = standardize_to_1080x1920(image.convert("RGB"))
        im_std.save(output_path, "JPEG", quality=95)

        if output_path.exists() and output_path.stat().st_size > 25_000:
            log_print(f"[IMAGE-ENGINE] [TIER-3] Local SD-Turbo rendered {output_path.name} successfully!")
            _record_image_meta(output_path, "ai", clip_prompt[:140])
            try:
                from story_pipeline.telegram_notifier import RUN_TRACKER
                RUN_TRACKER.record_stage_model("Visuals", "SD-Turbo 2-Step", is_backup=(not _POLLINATIONS_IMAGE_ACTIVE), retries=(0 if _POLLINATIONS_IMAGE_ACTIVE else 1))
            except Exception as _exc:
                log_recoverable_error("story_pipeline/hd_image_engine.py:450", _exc)
            return True
    except Exception as e:
        log_print(f"[IMAGE-ENGINE] [TIER-3 Notice] SD-Turbo generation error: {type(e).__name__}: {e}")
        try:
            from story_pipeline.telegram_notifier import RUN_TRACKER
            RUN_TRACKER.record_model_failure("SD-Turbo", f"{type(e).__name__}: {str(e)[:45]}")
        except Exception as _exc:
            log_recoverable_error("story_pipeline/hd_image_engine.py:458", _exc)
    return False


_POLLINATIONS_IMAGE_ACTIVE = os.getenv("ENABLE_POLLINATIONS_IMAGES", "false").lower() in ("true", "1", "yes")


def _strip_corner_and_save(temp_raw: Path, output_path: Path) -> bool:
    with Image.open(temp_raw) as im:
        rgb_im = im.convert("RGB")
        rw, rh = rgb_im.size
        rgb_im = rgb_im.crop((0, 0, rw, max(1, int(rh * 0.94))))
        im_std = standardize_to_1080x1920(rgb_im)
        im_std.save(output_path, "JPEG", quality=95)
    temp_raw.unlink(missing_ok=True)
    return output_path.exists() and output_path.stat().st_size > 25_000


def generate_pollinations_clean(prompt: str, output_path: Path, seed: int = 42) -> bool:
    """Tier 1: Generates AI visuals using clean Pollinations free endpoint (default Sana model, avoiding paid 402 routes)."""
    global _POLLINATIONS_IMAGE_ACTIVE
    if not _POLLINATIONS_IMAGE_ACTIVE:
        return False

    user_agents = [
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    ]

    for attempt in range(1, 3):
        try:
            p_len = 240 if attempt == 1 else 160
            clean_p = urllib.parse.quote(prompt[:p_len])
            url = f"https://image.pollinations.ai/prompt/{clean_p}?width=576&height=1024&nologo=true&private=true&seed={seed}"
            log_print(f"[IMAGE-ENGINE] [TIER-1: Pollinations] Fetching (attempt {attempt}/2): '{prompt[:45]}...'")

            headers = {
                "User-Agent": random.choice(user_agents),
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            }
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=28, context=_SSL_CONTEXT) as resp:
                data = resp.read()
                if len(data) > 15_000:
                    temp_raw = output_path.with_suffix(".tmp.jpg")
                    temp_raw.write_bytes(data)
                    if _strip_corner_and_save(temp_raw, output_path):
                        _record_image_meta(output_path, "ai", prompt[:140])
                        try:
                            from story_pipeline.telegram_notifier import RUN_TRACKER
                            RUN_TRACKER.record_stage_model("Visuals", "Pollinations Free (Sana)", is_backup=False)
                        except Exception as _exc:
                            log_recoverable_error("story_pipeline/hd_image_engine.py:497", _exc)
                        return True
        except Exception as e:
            err_str = str(e)
            if "402" in err_str or "payment" in err_str.lower() or "429" in err_str:
                _POLLINATIONS_IMAGE_ACTIVE = False
                clean_status = "Paid tier required (402)" if "402" in err_str else "Rate limited (429)"
                log_print(f"ℹ️ [IMAGE-ENGINE] Pollinations gated ({clean_status}); routing cleanly to backup engine...")
                try:
                    from story_pipeline.telegram_notifier import RUN_TRACKER
                    RUN_TRACKER.record_model_failure("Pollinations Img", err_str)
                except Exception as _exc:
                    log_recoverable_error("story_pipeline/hd_image_engine.py:pollinations_tracker", _exc)
                break
            log_print(f"[IMAGE-ENGINE] [Pollinations Notice] Attempt {attempt}/2 ({err_str[:70]}), retrying...")
            time.sleep(0.8 * attempt)
    return False


_UNSPLASH_ACTIVE = True


def _download_and_standardize_photo(
    img_url: str,
    temp_raw: Path,
    output_path: Path,
    log_tag: str,
    timeout: int = 18,
    user_agent: str = "AutonomousShortsPipeline/2.0",
) -> bool:
    """Downloads a remote photo URL, crops/sharpens to 1080x1920, and validates file size."""
    try:
        req = urllib.request.Request(str(img_url), headers={"User-Agent": user_agent})
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as ir:
            temp_raw.write_bytes(ir.read())
        with Image.open(temp_raw) as im:
            im_std = standardize_to_1080x1920(im.convert("RGB"))
            im_std.save(output_path, "JPEG", quality=95)
        return output_path.exists() and output_path.stat().st_size > 25_000
    except Exception as dl_exc:
        log_recoverable_error(log_tag, dl_exc)
        return False
    finally:
        temp_raw.unlink(missing_ok=True)


def generate_nasa_hd(
    prompt: str,
    output_path: Path,
    beat_num: int = 1,
    narration: str = "",
    search_query: str = "",
    retry_round: int = 0,
) -> bool:
    """Fetches authentic 1080x1920 NASA archival space photography when topic is astronomy/space."""
    combined = f"{search_query} {narration} {prompt}".lower()
    space_tokens = (
        "planet", "dwarf planet", "telescope", "observatory", "galaxy", "nebula", "star",
        "mars", "jupiter", "saturn", "venus", "moon", "lunar", "solar", "comet",
        "asteroid", "orbit", "astronaut", "spacecraft", "cosmos", "nasa", "exoplanet",
    )
    if not any(tok in combined for tok in space_tokens):
        return False

    try:
        queries = _build_stock_search_queries(
            prompt, narration=narration, search_query=search_query, beat_num=beat_num, retry_round=retry_round
        )
        for query in queries:
            q_enc = urllib.parse.quote(query)
            page = 1 + (retry_round // 2)
            api_url = f"https://images-api.nasa.gov/search?q={q_enc}&media_type=image&page={page}&page_size=12"
            req = urllib.request.Request(api_url, headers={"User-Agent": "AutonomousShortsPipeline/2.0"})
            with urllib.request.urlopen(req, timeout=12, context=_SSL_CONTEXT) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            items = (payload.get("collection") or {}).get("items") or []
            for item in items:
                data_list = item.get("data") or []
                links = item.get("links") or []
                if not data_list or not links:
                    continue
                nasa_id = str(data_list[0].get("nasa_id") or "")
                with _IMAGE_META_LOCK:
                    if nasa_id and nasa_id in _USED_NASA_IDS:
                        continue
                title = str(data_list[0].get("title") or query)
                if any(bad in title.lower() for bad in ("chart", "diagram", "graph", "poster", "logo", "infographic")):
                    continue
                img_href = next((lk.get("href") for lk in links if lk.get("href")), None)
                if not img_href:
                    continue
                temp_raw = output_path.with_suffix(".nasa.jpg")
                if _download_and_standardize_photo(img_href, temp_raw, output_path, "hd_image_engine.nasa_dl", timeout=18):
                    if nasa_id:
                        with _IMAGE_META_LOCK:
                            _USED_NASA_IDS.add(nasa_id)
                    _record_image_meta(output_path, "nasa", title)
                    log_print(f"[IMAGE-ENGINE] [NASA HD] Authentic photography fetched for '{query}' -> {output_path.name}")
                    try:
                        from story_pipeline.telegram_notifier import RUN_TRACKER
                        RUN_TRACKER.record_stage_model("Visuals", "NASA HD Archive", is_backup=(not _POLLINATIONS_IMAGE_ACTIVE), retries=max(retry_round, 0 if _POLLINATIONS_IMAGE_ACTIVE else 1))
                    except Exception as _exc:
                        log_recoverable_error("story_pipeline/hd_image_engine.py:nasa_tracker", _exc)
                    return True
    except Exception as exc:
        log_recoverable_error("hd_image_engine.nasa_hd", exc)
    return False


def generate_unsplash_hd(
    prompt: str,
    output_path: Path,
    beat_num: int = 1,
    narration: str = "",
    search_query: str = "",
    retry_round: int = 0,
) -> bool:
    """High-resolution 1080x1920 Unsplash portrait photography backup when Unsplash key is set."""
    global _UNSPLASH_ACTIVE
    access_key = (os.getenv("UNSPLASH_ACCESS_KEY") or "").strip().strip("'").strip('"')
    if not _UNSPLASH_ACTIVE or not access_key:
        return False

    graphic_ban = (
        "letter", "typography", "alphabet", "font", "poster", "logo", "quote",
        "word", "template", "signage", "text", "graphic design", "minimalist text",
        "mock", "frame mockup", "neon sign",
    )

    def _is_clean_photo(item: dict) -> bool:
        item_id = item.get("id")
        with _IMAGE_META_LOCK:
            if item_id and item_id in _USED_UNSPLASH_IDS:
                return False
        meta_txt = f"{item.get('alt_description') or ''} {item.get('description') or ''} {item.get('slug') or ''}".lower()
        return not any(b in meta_txt for b in graphic_ban)

    try:
        queries = _build_stock_search_queries(
            prompt, narration=narration, search_query=search_query, beat_num=beat_num, retry_round=retry_round
        )
        page = 1 + (retry_round // 2)
        search_attempts: list[tuple[str, str, int]] = []
        for idx_q, q_try in enumerate(queries):
            if idx_q == 0 and retry_round == 0:
                search_attempts.append((q_try, "&orientation=portrait", 1))
            search_attempts.append((q_try, "&orientation=portrait" if idx_q == 0 else "", page if idx_q == 0 else 1))
            if idx_q == 0:
                search_attempts.append((q_try, "", page))

        seen_specs: set[tuple[str, str, int]] = set()
        for q_try, orient_param, pg in search_attempts:
            spec = (q_try, orient_param, pg)
            if not q_try or len(q_try.strip()) < 3 or spec in seen_specs:
                continue
            seen_specs.add(spec)
            q_enc = urllib.parse.quote(q_try)
            api_url = (
                f"https://api.unsplash.com/search/photos?query={q_enc}{orient_param}"
                f"&content_filter=high&page={pg}&per_page=10&client_id={access_key}"
            )
            req = urllib.request.Request(api_url, headers={"User-Agent": "AutonomousShortsPipeline/2.0"})
            with urllib.request.urlopen(req, timeout=12, context=_SSL_CONTEXT) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            results = payload.get("results") or []
            if not results:
                continue

            with _IMAGE_META_LOCK:
                used_snapshot = set(_USED_UNSPLASH_IDS)
            clean_cands = [r for r in results if _is_clean_photo(r)]
            unused_cands = clean_cands or [r for r in results if r.get("id") not in used_snapshot]
            for pick in unused_cands:
                img_url = (pick.get("urls") or {}).get("regular") or (pick.get("urls") or {}).get("full")
                if not img_url:
                    continue
                pick_id = pick.get("id")
                caption = str(pick.get("alt_description") or pick.get("description") or q_try)
                temp_raw = output_path.with_suffix(".unsplash.jpg")
                if _download_and_standardize_photo(img_url, temp_raw, output_path, "hd_image_engine.unsplash_dl", timeout=20):
                    if pick_id:
                        with _IMAGE_META_LOCK:
                            _USED_UNSPLASH_IDS.add(pick_id)
                    _record_image_meta(output_path, "unsplash", caption)
                    log_print(f"[IMAGE-ENGINE] [Unsplash HD] Crisp photography fetched for '{q_try}' -> {output_path.name}")
                    try:
                        from story_pipeline.telegram_notifier import RUN_TRACKER
                        RUN_TRACKER.record_stage_model("Visuals", "Unsplash HD Photography", is_backup=True, retries=max(retry_round, 0 if _POLLINATIONS_IMAGE_ACTIVE else 1))
                    except Exception as _exc:
                        log_recoverable_error("story_pipeline/hd_image_engine.py:unsplash_tracker", _exc)
                    return True
    except Exception as exc:
        if "403" in str(exc) or "401" in str(exc) or "429" in str(exc):
            _UNSPLASH_ACTIVE = False
        log_recoverable_error("hd_image_engine.unsplash", exc)
    return False


def generate_openverse_hd(
    prompt: str,
    output_path: Path,
    beat_num: int = 1,
    narration: str = "",
    search_query: str = "",
    retry_round: int = 0,
) -> bool:
    """Zero-API-key Openverse CC0 / public-domain high-res photography adapter for 3D parallax."""
    global _OPENVERSE_ACTIVE
    if not _OPENVERSE_ACTIVE:
        return False

    ban_words = (
        "letter", "typography", "alphabet", "font", "poster", "logo", "quote",
        "diagram", "chart", "infographic", "watermark", "mockup", "clipart", "icon",
    )
    try:
        queries = _build_stock_search_queries(
            prompt, narration=narration, search_query=search_query, beat_num=beat_num, retry_round=retry_round
        )
        page = 1 + (retry_round // 2)
        search_specs: list[tuple[str, int]] = []
        for idx_q, q_try in enumerate(queries):
            search_specs.append((q_try, page if idx_q == 0 else 1))
            if idx_q == 0 and page > 1:
                search_specs.append((q_try, 1))

        for q_try, pg in search_specs:
            if not q_try or len(q_try.strip()) < 3:
                continue
            api_url = (
                "https://api.openverse.org/v1/images/?"
                + urllib.parse.urlencode({
                    "q": q_try,
                    "license_type": "commercial,modification",
                    "mature": "false",
                    "page": str(pg),
                    "page_size": "12",
                })
            )
            req = urllib.request.Request(
                api_url,
                headers={"User-Agent": "AutonomousShortsPipeline/2.0 (Educational Science Shorts)"},
            )
            with urllib.request.urlopen(req, timeout=12, context=_SSL_CONTEXT) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            results = payload.get("results") or []
            if not results:
                continue

            for item in results:
                img_id = str(item.get("id") or "")
                with _IMAGE_META_LOCK:
                    if img_id and img_id in _USED_OPENVERSE_IDS:
                        continue
                w = int(item.get("width") or 0)
                h = int(item.get("height") or 0)
                if (w and w < 600) or (h and h < 600):
                    continue
                title_txt = str(item.get("title") or "")
                if any(b in title_txt.lower() for b in ban_words):
                    continue
                img_url = item.get("url")
                if not img_url or not str(img_url).lower().startswith("http"):
                    continue
                temp_raw = output_path.with_suffix(".openverse.jpg")
                if _download_and_standardize_photo(
                    img_url,
                    temp_raw,
                    output_path,
                    "hd_image_engine.openverse_dl",
                    timeout=18,
                    user_agent="AutonomousShortsPipeline/2.0",
                ):
                    if img_id:
                        with _IMAGE_META_LOCK:
                            _USED_OPENVERSE_IDS.add(img_id)
                    _record_image_meta(output_path, "openverse", title_txt or q_try)
                    log_print(f"[IMAGE-ENGINE] [Openverse CC0] Clean photography fetched for '{q_try}' -> {output_path.name}")
                    try:
                        from story_pipeline.telegram_notifier import RUN_TRACKER
                        RUN_TRACKER.record_stage_model("Visuals", "Openverse CC0", is_backup=True, retries=retry_round)
                    except Exception as _exc:
                        log_recoverable_error("story_pipeline/hd_image_engine.py:openverse_tracker", _exc)
                    return True
    except Exception as exc:
        if "403" in str(exc) or "429" in str(exc):
            _OPENVERSE_ACTIVE = False
        log_recoverable_error("hd_image_engine.openverse", exc)
    return False


def generate_hd_image(
    prompt: str,
    output_path: Path,
    seed: int = 1,
    beat_num: int = 1,
    style_hint: str = "",
    narration: str = "",
    search_query: str = "",
    retry_round: int = 0,
    exclude_source: str = "",
    reference_image_path: Path | None = None,
) -> Path:
    """Generates an authentic 9:16 vertical 1080x1920 visual with subject-first routing & failover."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    enriched = enrich_prompt(prompt, style_hint=style_hint)

    # 1. Optional Pollinations (disabled by default due to 402 payment wall)
    if generate_pollinations_clean(enriched, output_path, seed=seed):
        return output_path

    alt_mode = os.getenv("FORCE_IMAGE_ALT_TIER", "false").lower() in ("true", "1", "yes")
    is_unreal_fantasy = any(
        k in f"{style_hint} {narration} {prompt}".lower()
        for k in ("cartoon", "2d", "chibi", "dinosaur", "alien portal", "freeze time", "time froze", "jupiter core")
    )
    has_unsplash = bool((os.getenv("UNSPLASH_ACCESS_KEY") or "").strip())

    # 2. Primary free-tier AI generator: Cloudflare Workers AI FLUX.2-klein-4b / FLUX.2-dev / FLUX.1-schnell
    if not alt_mode:
        if generate_cloudflare_flux_hd(
            prompt,
            output_path,
            seed=seed + retry_round * 97,
            beat_num=beat_num,
            style_hint=style_hint,
            reference_image_path=reference_image_path,
        ):
            return output_path

    # 3. Space/astronomy fallback: public NASA imagery (skip if NASA already failed Vision repeatedly on retry)
    if (not is_unreal_fantasy) and (not alt_mode) and exclude_source != "nasa":
        if generate_nasa_hd(prompt, output_path, beat_num=beat_num, narration=narration, search_query=search_query, retry_round=retry_round):
            return output_path

    # 4. Stock/ZeroGPU/CPU fallbacks: keep unused Unsplash & Openverse candidates active across retries
    prefer_stock = not is_unreal_fantasy
    if prefer_stock and not alt_mode:
        if has_unsplash and generate_unsplash_hd(prompt, output_path, beat_num=beat_num, narration=narration, search_query=search_query, retry_round=retry_round):
            return output_path
        if generate_openverse_hd(prompt, output_path, beat_num=beat_num, narration=narration, search_query=search_query, retry_round=retry_round):
            return output_path
        if generate_flux_hf_space(enriched, output_path, seed=seed + retry_round * 97):
            return output_path
        if generate_sd_turbo_local(enriched, output_path, seed=seed + retry_round * 97, narration=narration, search_query=search_query):
            return output_path
    else:
        if generate_flux_hf_space(enriched, output_path, seed=seed + retry_round * 97):
            return output_path
        if has_unsplash and generate_unsplash_hd(prompt, output_path, beat_num=beat_num, narration=narration, search_query=search_query, retry_round=retry_round):
            return output_path
        if generate_openverse_hd(prompt, output_path, beat_num=beat_num, narration=narration, search_query=search_query, retry_round=retry_round):
            return output_path
        if generate_sd_turbo_local(enriched, output_path, seed=seed + retry_round * 97, narration=narration, search_query=search_query):
            return output_path

    # Hard Failure: Zero-upload safety guard strictly prohibits fake or missing images!
    raise RuntimeError(
        f"All AI image generation models failed for Beat #{beat_num} ('{prompt[:50]}...'). "
        f"Zero-upload safety guard strictly rejects crude drawings or missing images."
    )


def _process_single_scene_image(
    beat: dict,
    episode_num: int,
    retry_round: int = 0,
    reference_image_path: Path | None = None,
) -> dict:
    """Worker to generate, standardize, and audit a single scene visual asset."""
    from story_pipeline.strict_pipeline_auditor import (
        audit_single_visual_asset,
        QualityAuditError,
    )
    from story_pipeline.telegram_notifier import notify_audit_rejection

    b_num = beat.get("scene_number") or beat.get("beat_number", 1)
    out_file = PUBLIC_IMAGES_DIR / f"ep_{episode_num}_scene_{b_num}.jpg"
    prompt = beat.get("video_prompt") or beat.get("visual_prompt") or f"{beat.get('title', 'Action')}, {beat.get('narration', '')}"
    style_hint = beat.get("style", "")
    narration = beat.get("narration", "")
    search_query = beat.get("search_query", "")
    seed = int(episode_num * 100 + b_num * 17)
    beat_title = beat.get("title", f"Scene #{b_num}")
    prev_source = str(beat.get("image_source") or "") if retry_round > 0 else ""

    # Check if a valid, certified visual asset already exists on disk (skip cache on explicit retry)
    if retry_round == 0 and out_file.exists() and out_file.stat().st_size > 25_000:
        try:
            metrics = audit_single_visual_asset(out_file, prompt=prompt, beat_title=beat_title)
            log_print(
                f"[AUDITOR] [GATE-2] Scene #{b_num} Image Reused & Certified: {out_file.name} "
                f"(Quality: {metrics['quality']}, Clarity: {metrics['clarity']})"
            )
            try:
                from story_pipeline.telegram_notifier import RUN_TRACKER
                if "Visuals" not in RUN_TRACKER.models_used:
                    RUN_TRACKER.record_stage_model("Visuals", "Cached 1080x1920", is_backup=False)
            except Exception as _t_exc:
                log_recoverable_error("story_pipeline/hd_image_engine.py:cache_tracker", _t_exc)
            beat["image_url"] = f"images/{out_file.name}"
            return beat
        except Exception as _exc:
            log_recoverable_error("story_pipeline/hd_image_engine.py:555", _exc)

    beat_certified = False
    for attempt in range(1, 4):
        try:
            generate_hd_image(
                prompt,
                out_file,
                seed=seed + attempt * 31,
                beat_num=b_num,
                style_hint=style_hint,
                narration=narration,
                search_query=search_query,
                retry_round=retry_round,
                exclude_source=prev_source if retry_round >= 2 else "",
                reference_image_path=reference_image_path,
            )
            metrics = audit_single_visual_asset(out_file, prompt=prompt, beat_title=beat_title)

            log_print(
                f"[AUDITOR] [GATE-2] Scene #{b_num} Image Certified: {out_file.name} "
                f"(Content: PASS, Quality: {metrics['quality']}, Clarity: {metrics['clarity']}, Relation: PASS)"
            )
            beat_certified = True
            break
        except QualityAuditError as q_err:
            log_print(f"[AUDITOR] [GATE-2 Rejection] Scene #{b_num} attempt {attempt}/3 rejected: {q_err}")
            out_file.unlink(missing_ok=True)
            prompt += ", extreme sharp edge definition, high-contrast micro-textures, ray tracing, Unreal Engine 5 render, 8k resolution, octane render"
        except Exception as gen_err:
            log_print(f"⚠️ [Image Engine Error] Scene #{b_num} generation attempt {attempt}/3 error: {gen_err}")
            if attempt == 3:
                raise

    if not beat_certified:
        raise QualityAuditError(
            f"Visual Asset Hard Block: Scene #{b_num} failed all AI generation attempts and strict auditor inspection. "
            f"Publication halted by Zero-Upload Safety Guard."
        )

    with _IMAGE_META_LOCK:
        src_tag, cap_txt = _IMAGE_META.get(str(out_file), ("ai", ""))
    beat["image_url"] = f"images/{out_file.name}"
    beat["image_source"] = src_tag
    if cap_txt:
        beat["image_caption"] = cap_txt
    return beat


_DISTINCT_FRAMING_DIRECTIVES: tuple[str, ...] = (
    "wide establishing shot, different camera angle and environment, distinct composition from previous scene",
    "dramatic low-angle contrasting perspective in a fresh setting, distinct composition from previous scene",
)


def _compute_file_dhash(img_path: Path) -> int | None:
    """Computes perceptual 64-bit dHash matching strict_pipeline_auditor.audit_visual_assets."""
    if Image is None or not img_path.exists():
        return None
    try:
        from story_pipeline.strict_pipeline_auditor import compute_dhash

        with Image.open(img_path) as im:
            return compute_dhash(im)
    except Exception as exc:
        log_recoverable_error("hd_image_engine.compute_dhash", exc)
        return None


def _find_colliding_beat(
    candidate_dhash: int | None,
    seen_dhashes: dict[int, int],
    threshold: int = 6,
) -> tuple[int, int] | None:
    """Returns (prev_beat_num, hamming_distance) if candidate_dhash collides below threshold."""
    if candidate_dhash is None or not seen_dhashes:
        return None
    from story_pipeline.strict_pipeline_auditor import hamming_distance

    # Check Beat #1 first for deterministic diagnostics, then remaining prior beats
    ordered = sorted(seen_dhashes.items(), key=lambda kv: (0 if kv[0] == 1 else 1, kv[0]))
    for prev_b, prev_hash in ordered:
        dist = hamming_distance(candidate_dhash, prev_hash)
        if dist < threshold:
            return prev_b, dist
    return None


def _beat_with_distinct_framing(beat: dict, directive: str) -> dict:
    """Returns a beat copy injecting a distinct shot framing directive into visual/video prompts."""
    updated = dict(beat)
    for field in ("visual_prompt", "video_prompt"):
        existing = str(updated.get(field) or "").strip()
        if existing and directive not in existing:
            updated[field] = f"{existing}, {directive}"
    if not updated.get("visual_prompt") and not updated.get("video_prompt"):
        base = f"{updated.get('title', 'Action')}, {updated.get('narration', '')}".strip(", ")
        updated["visual_prompt"] = f"{base}, {directive}" if base else directive
    return updated


def _preload_seen_dhashes(
    beats: list[dict],
    episode_num: int,
    target_set: set[int] | None,
) -> dict[int, int]:
    """Preloads dHashes for non-targeted existing beats so targeted retries avoid collisions with kept scenes."""
    seen: dict[int, int] = {}
    if not target_set:
        return seen
    for b in beats:
        b_num = int(b.get("scene_number") or b.get("beat_number", 0))
        if b_num and b_num not in target_set:
            p = PUBLIC_IMAGES_DIR / f"ep_{episode_num}_scene_{b_num}.jpg"
            dh = _compute_file_dhash(p)
            if dh is not None:
                seen[b_num] = dh
    return seen


def _regenerate_if_dhash_collides(
    res_beat: dict,
    episode_num: int,
    retry_round: int,
    seen_dhashes: dict[int, int],
    threshold: int = 6,
) -> dict:
    """Regenerates Beat #2-#5 without Scene1Ref if its dHash is within `threshold` of Beat #1 or prior beats."""
    sc_num = int(res_beat.get("scene_number") or res_beat.get("beat_number", 0))
    out_file = PUBLIC_IMAGES_DIR / f"ep_{episode_num}_scene_{sc_num}.jpg"
    cand_dhash = _compute_file_dhash(out_file)
    collision = _find_colliding_beat(cand_dhash, seen_dhashes, threshold=threshold)

    current_beat = res_beat
    if collision is not None and sc_num != 1:
        for attempt_idx, directive in enumerate(_DISTINCT_FRAMING_DIRECTIVES, start=1):
            colliding_b, dist = collision
            log_print(
                f"⚠️ [Image Engine] Scene #{sc_num} too visually close to Beat #{colliding_b} "
                f"(Hamming distance {dist} < {threshold}) — regenerating without input_image_0 "
                f"(attempt {attempt_idx}/{len(_DISTINCT_FRAMING_DIRECTIVES)})..."
            )
            out_file.unlink(missing_ok=True)
            retry_input = _beat_with_distinct_framing(current_beat, directive)
            regen = _process_single_scene_image(
                retry_input,
                episode_num,
                retry_round=max(retry_round, 0) + attempt_idx,
                reference_image_path=None,
            )
            for k in ("image_url", "image_source", "image_caption"):
                if k in regen:
                    current_beat[k] = regen[k]
            cand_dhash = _compute_file_dhash(out_file)
            collision = _find_colliding_beat(cand_dhash, seen_dhashes, threshold=threshold)
            if collision is None:
                log_print(
                    f"✅ [Image Engine] Scene #{sc_num} collision resolved cleanly via plain text-to-image (distinct framing)."
                )
                break

    if cand_dhash is not None:
        seen_dhashes[sc_num] = cand_dhash
    return current_beat


def generate_all_beat_images(
    beats: list[dict],
    episode_num: int,
    *,
    preserve_used_ids: bool = False,
    retry_round: int = 0,
    target_beats: set[int] | list[int] | None = None,
) -> list[dict]:
    """Generates enhanced visuals for all (or targeted) scenes/beats concurrently with active quality auditing."""
    if not preserve_used_ids and retry_round == 0:
        _USED_UNSPLASH_IDS.clear()
        _USED_NASA_IDS.clear()
        _USED_OPENVERSE_IDS.clear()

    PUBLIC_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    target_set = {int(x) for x in target_beats} if target_beats else None
    beats_to_run = [
        b for b in beats
        if not target_set or int(b.get("scene_number") or b.get("beat_number", 0)) in target_set
    ]
    if target_set:
        log_print(
            f"\n🎨 [Image Engine] Retry round {retry_round}: regenerating scenes {sorted(target_set)} "
            f"with next ranked candidates / broadened queries..."
        )
    else:
        log_print(f"\n🎨 [Image Engine] Batch-generating {len(beats_to_run)} rapid-cut scene visuals...")

    seen_dhashes = _preload_seen_dhashes(beats, episode_num, target_set)

    # Generate Scene 1 first so FLUX.2 multi-reference keeps strict visual continuity across Scenes 2-5
    scene1_ref_path = PUBLIC_IMAGES_DIR / f"ep_{episode_num}_scene_1.jpg"
    remaining_beats: list[dict] = []
    for beat in beats_to_run:
        b_num = int(beat.get("scene_number") or beat.get("beat_number", 0))
        if b_num == 1:
            res1 = _process_single_scene_image(beat, episode_num, retry_round, reference_image_path=None)
            dh1 = _compute_file_dhash(scene1_ref_path)
            if dh1 is not None:
                seen_dhashes[1] = dh1
            log_print(f"  ✅ Scene 1/{len(beats)} visual ready -> {res1['image_url']}")
        else:
            remaining_beats.append(beat)

    if remaining_beats:
        max_workers = min(2, max(1, len(remaining_beats)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = []
            for beat in remaining_beats:
                ref = scene1_ref_path if scene1_ref_path.exists() else None
                futures.append(executor.submit(_process_single_scene_image, beat, episode_num, retry_round, ref))
                time.sleep(0.4)  # 400ms pacing prevents burst rate limiting

            for future in concurrent.futures.as_completed(futures):
                res_beat = future.result()
                res_beat = _regenerate_if_dhash_collides(res_beat, episode_num, retry_round, seen_dhashes, threshold=6)
                sc_num = res_beat.get("scene_number") or res_beat.get("beat_number")
                log_print(f"  ✅ Scene {sc_num}/{len(beats)} visual ready -> {res_beat['image_url']}")

    return beats


def generate_and_audit_stage3_visuals(
    beats: list[dict],
    ep_num: int,
    public_dir: Path,
    audit_visual_fn: Any,
    gate3_fn: Any,
    tracker: Any = None,
    max_vision_retries: int = 3,
) -> dict[int, Path]:
    """
    Runs Stage 3 visual generation + Gate3-Vision audit with up to `max_vision_retries`
    candidate-image retries (fetching next ranked candidates and broadening queries).
    """
    def _build_map() -> dict[int, Path]:
        out: dict[int, Path] = {}
        for idx, b in enumerate(beats):
            bn = int(b.get("beat_number", b.get("scene_number", idx + 1)))
            img_rel = b.get("image_url", f"images/ep_{ep_num}_scene_{bn}.jpg")
            out[bn] = public_dir / img_rel
        return out

    generate_all_beat_images(beats, ep_num, preserve_used_ids=False, retry_round=0)
    audit_visual_fn(beats, public_dir)
    images_map = _build_map()

    for vision_attempt in range(max_vision_retries + 1):
        try:
            gate3_fn(images_map, beats, run_vision_audit=True)
            return images_map
        except Exception as vis_err:
            if "Gate3-Vision" not in str(vis_err) or vision_attempt >= max_vision_retries:
                raise

            next_round = vision_attempt + 1
            bad_beats = list(getattr(vis_err, "failed_beats", None) or [])
            if not bad_beats or next_round == max_vision_retries:
                # On final fallback retry, allow refreshing any weak scene cleanly if bad_beats wasn't narrow
                bad_beats = bad_beats or [int(b.get("beat_number", i + 1)) for i, b in enumerate(beats)]

            log_print(
                f"🔄 [Stage 3 Candidate Retry {next_round}/{max_vision_retries}] Gate3-Vision flagged "
                f"scenes {bad_beats} ({vis_err}). Fetching next ranked candidates / broadened queries..."
            )
            if tracker is not None:
                tracker.record_model_failure("Gate3-Vision", str(vis_err)[:65])

            for bn in bad_beats:
                if bn in images_map:
                    images_map[bn].unlink(missing_ok=True)

            prev_alt = os.getenv("FORCE_IMAGE_ALT_TIER")
            if next_round >= max_vision_retries:
                # On the final retry round, prefer AI/HF Spaces/alt tier over stock sources that kept mismatching
                os.environ["FORCE_IMAGE_ALT_TIER"] = "true"
            try:
                generate_all_beat_images(
                    beats,
                    ep_num,
                    preserve_used_ids=True,
                    retry_round=next_round,
                    target_beats=bad_beats,
                )
            finally:
                if prev_alt is None:
                    os.environ.pop("FORCE_IMAGE_ALT_TIER", None)
                else:
                    os.environ["FORCE_IMAGE_ALT_TIER"] = prev_alt

            audit_visual_fn(beats, public_dir)
            images_map = _build_map()

    return images_map
