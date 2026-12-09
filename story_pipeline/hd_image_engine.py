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


def generate_cloudflare_flux_hd(
    prompt: str,
    output_path: Path,
    seed: int = 1,
    beat_num: int = 1,
    style_hint: str = "",
) -> bool:
    """
    Primary AI image generator via Cloudflare Workers AI (@cf/black-forest-labs/flux-1-schnell).
    Uses optional CF_ACCOUNT_ID + CF_API_TOKEN free daily Workers AI quota (~10,000 Neurons/day).
    """
    global _CF_FLUX_ACTIVE
    account_id = (os.getenv("CF_ACCOUNT_ID") or "").strip().strip("'").strip('"')
    api_token = (os.getenv("CF_API_TOKEN") or "").strip().strip("'").strip('"')
    if not _CF_FLUX_ACTIVE or not account_id or not api_token:
        return False

    try:
        from io import BytesIO
        enriched = enrich_prompt(prompt, style_hint=style_hint)
        endpoint = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell"
        payload = json.dumps({"prompt": enriched[:480], "steps": 4}).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={
                "Authorization": f"Bearer {api_token}",
                "Content-Type": "application/json",
                "User-Agent": "AutonomousShortsPipeline/2.5",
            },
        )
        with urllib.request.urlopen(req, timeout=35, context=_SSL_CONTEXT) as resp:
            ctype = str(resp.headers.get("Content-Type", "")).lower()
            raw = resp.read()
        if "application/json" in ctype or raw.lstrip().startswith(b"{"):
            data = json.loads(raw.decode("utf-8"))
            b64_img = ((data.get("result") or {}).get("image") or "").strip()
            if not b64_img:
                return False
            img_bytes = base64.b64decode(b64_img)
        else:
            img_bytes = raw

        if not img_bytes or len(img_bytes) < 5_000 or Image is None:
            return False

        with Image.open(BytesIO(img_bytes)) as im:
            im_std = standardize_to_1080x1920(im.convert("RGB"))
            im_std.save(output_path, "JPEG", quality=95)
        if output_path.exists() and output_path.stat().st_size > 25_000:
            _record_image_meta(output_path, "cloudflare_flux", prompt[:120])
            log_print(f"[IMAGE-ENGINE] [CF Workers AI FLUX.1-schnell] Cohesive 1080x1920 still ready -> {output_path.name}")
            try:
                from story_pipeline.telegram_notifier import RUN_TRACKER
                RUN_TRACKER.record_stage_model("Visuals", "CF FLUX.1-schnell", is_backup=False)
            except Exception as _exc:
                log_recoverable_error("story_pipeline/hd_image_engine.py:cf_flux_tracker", _exc)
            return True
    except Exception as exc:
        err_l = str(exc).lower()
        if any(c in err_l for c in ("401", "403", "429", "quota")):
            _CF_FLUX_ACTIVE = False
        log_recoverable_error("hd_image_engine.cf_flux", exc)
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


def generate_nasa_hd(
    prompt: str,
    output_path: Path,
    beat_num: int = 1,
    narration: str = "",
    search_query: str = "",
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
        query = _build_unsplash_query(prompt, narration=narration, search_query=search_query, beat_num=beat_num)
        q_enc = urllib.parse.quote(query)
        api_url = f"https://images-api.nasa.gov/search?q={q_enc}&media_type=image&page_size=10"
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
            if nasa_id in _USED_NASA_IDS:
                continue
            title = str(data_list[0].get("title") or query)
            if any(bad in title.lower() for bad in ("chart", "diagram", "graph", "poster", "logo", "infographic")):
                continue
            img_href = next((lk.get("href") for lk in links if lk.get("href")), None)
            if not img_href:
                continue
            temp_raw = output_path.with_suffix(".nasa.jpg")
            with urllib.request.urlopen(urllib.request.Request(img_href, headers={"User-Agent": "AutonomousShortsPipeline/2.0"}), timeout=18, context=_SSL_CONTEXT) as ir:
                temp_raw.write_bytes(ir.read())
            with Image.open(temp_raw) as im:
                im_std = standardize_to_1080x1920(im.convert("RGB"))
                im_std.save(output_path, "JPEG", quality=95)
            temp_raw.unlink(missing_ok=True)
            if output_path.exists() and output_path.stat().st_size > 25_000:
                if nasa_id:
                    _USED_NASA_IDS.add(nasa_id)
                _record_image_meta(output_path, "nasa", title)
                log_print(f"[IMAGE-ENGINE] [NASA HD] Authentic photography fetched for '{query}' -> {output_path.name}")
                try:
                    from story_pipeline.telegram_notifier import RUN_TRACKER
                    RUN_TRACKER.record_stage_model("Visuals", "NASA HD Archive", is_backup=(not _POLLINATIONS_IMAGE_ACTIVE), retries=(0 if _POLLINATIONS_IMAGE_ACTIVE else 1))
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

    try:
        query = _build_unsplash_query(prompt, narration=narration, search_query=search_query, beat_num=beat_num)
        results: list[dict] = []
        search_attempts = [
            (query, "&orientation=portrait"),
            (query, ""),
            (" ".join(query.split()[:2]), ""),
        ]
        for q_try, orient_param in search_attempts:
            if not q_try or len(q_try.strip()) < 3:
                continue
            q_enc = urllib.parse.quote(q_try)
            api_url = (
                f"https://api.unsplash.com/search/photos?query={q_enc}{orient_param}"
                f"&content_filter=high&per_page=10&client_id={access_key}"
            )
            req = urllib.request.Request(api_url, headers={"User-Agent": "AutonomousShortsPipeline/2.0"})
            with urllib.request.urlopen(req, timeout=12, context=_SSL_CONTEXT) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            cand_res = payload.get("results") or []
            if cand_res:
                results = cand_res
                query = q_try
                break
        if not results:
            return False

        def _is_clean_photo(item: dict) -> bool:
            if item.get("id") in _USED_UNSPLASH_IDS:
                return False
            meta_txt = f"{item.get('alt_description') or ''} {item.get('description') or ''} {item.get('slug') or ''}".lower()
            return not any(b in meta_txt for b in graphic_ban)

        pick = next((r for r in results if _is_clean_photo(r)), None)
        if pick is None:
            pick = next((r for r in results if r.get("id") not in _USED_UNSPLASH_IDS), results[(beat_num - 1) % len(results)])
        if pick.get("id"):
            _USED_UNSPLASH_IDS.add(pick["id"])
        img_url = (pick.get("urls") or {}).get("regular") or (pick.get("urls") or {}).get("full")
        if not img_url:
            return False
        caption = str(pick.get("alt_description") or pick.get("description") or query)
        temp_raw = output_path.with_suffix(".unsplash.jpg")
        with urllib.request.urlopen(urllib.request.Request(img_url, headers={"User-Agent": "AutonomousShortsPipeline/2.0"}), timeout=20, context=_SSL_CONTEXT) as ir:
            temp_raw.write_bytes(ir.read())
        with Image.open(temp_raw) as im:
            im_std = standardize_to_1080x1920(im.convert("RGB"))
            im_std.save(output_path, "JPEG", quality=95)
        temp_raw.unlink(missing_ok=True)
        if output_path.exists() and output_path.stat().st_size > 25_000:
            _record_image_meta(output_path, "unsplash", caption)
            log_print(f"[IMAGE-ENGINE] [Unsplash HD] Crisp photography fetched for '{query}' -> {output_path.name}")
            try:
                from story_pipeline.telegram_notifier import RUN_TRACKER
                RUN_TRACKER.record_stage_model("Visuals", "Unsplash HD Photography", is_backup=True, retries=(0 if _POLLINATIONS_IMAGE_ACTIVE else 1))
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
        query = _build_unsplash_query(prompt, narration=narration, search_query=search_query, beat_num=beat_num)
        results: list[dict] = []
        for q_try in (query, " ".join(query.split()[:2])):
            if not q_try or len(q_try.strip()) < 3:
                continue
            api_url = (
                "https://api.openverse.org/v1/images/?"
                + urllib.parse.urlencode({
                    "q": q_try,
                    "license_type": "commercial,modification",
                    "mature": "false",
                    "page_size": "12",
                })
            )
            req = urllib.request.Request(
                api_url,
                headers={"User-Agent": "AutonomousShortsPipeline/2.0 (Educational Science Shorts)"},
            )
            with urllib.request.urlopen(req, timeout=12, context=_SSL_CONTEXT) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            cand_res = payload.get("results") or []
            if cand_res:
                results = cand_res
                query = q_try
                break
        if not results:
            return False

        for item in results:
            img_id = str(item.get("id") or "")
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
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(str(img_url), headers={"User-Agent": "AutonomousShortsPipeline/2.0"}),
                    timeout=18,
                    context=_SSL_CONTEXT,
                ) as ir:
                    temp_raw.write_bytes(ir.read())
                with Image.open(temp_raw) as im:
                    im_std = standardize_to_1080x1920(im.convert("RGB"))
                    im_std.save(output_path, "JPEG", quality=95)
            except Exception as dl_exc:
                log_recoverable_error("hd_image_engine.openverse_dl", dl_exc)
                continue
            finally:
                temp_raw.unlink(missing_ok=True)
            if output_path.exists() and output_path.stat().st_size > 25_000:
                if img_id:
                    _USED_OPENVERSE_IDS.add(img_id)
                _record_image_meta(output_path, "openverse", title_txt or query)
                log_print(f"[IMAGE-ENGINE] [Openverse CC0] Clean photography fetched for '{query}' -> {output_path.name}")
                try:
                    from story_pipeline.telegram_notifier import RUN_TRACKER
                    RUN_TRACKER.record_stage_model("Visuals", "Openverse CC0", is_backup=True, retries=0)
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

    # 2. Primary free-tier AI generator: Cloudflare Workers AI FLUX.1-schnell (cohesive 35mm film stills)
    if not alt_mode:
        if generate_cloudflare_flux_hd(prompt, output_path, seed=seed, beat_num=beat_num, style_hint=style_hint):
            return output_path

    # 3. Space/astronomy fallback: public NASA imagery when Cloudflare AI is absent or rate-limited
    if (not is_unreal_fantasy) and (not alt_mode):
        if generate_nasa_hd(prompt, output_path, beat_num=beat_num, narration=narration, search_query=search_query):
            return output_path

    # 4. Stock/ZeroGPU/CPU fallbacks: Unsplash -> Openverse CC0 -> HF Spaces -> SD-Turbo
    prefer_stock = (not is_unreal_fantasy) and (not alt_mode)
    if prefer_stock:
        if has_unsplash and generate_unsplash_hd(prompt, output_path, beat_num=beat_num, narration=narration, search_query=search_query):
            return output_path
        if generate_openverse_hd(prompt, output_path, beat_num=beat_num, narration=narration, search_query=search_query):
            return output_path
        if generate_flux_hf_space(enriched, output_path, seed=seed):
            return output_path
        if generate_sd_turbo_local(enriched, output_path, seed=seed, narration=narration, search_query=search_query):
            return output_path
    else:
        if generate_flux_hf_space(enriched, output_path, seed=seed):
            return output_path
        if generate_openverse_hd(prompt, output_path, beat_num=beat_num, narration=narration, search_query=search_query):
            return output_path
        if generate_sd_turbo_local(enriched, output_path, seed=seed, narration=narration, search_query=search_query):
            return output_path
        if has_unsplash and generate_unsplash_hd(prompt, output_path, beat_num=beat_num, narration=narration, search_query=search_query):
            return output_path

    # Hard Failure: Zero-upload safety guard strictly prohibits fake or missing images!
    raise RuntimeError(
        f"All AI image generation models failed for Beat #{beat_num} ('{prompt[:50]}...'). "
        f"Zero-upload safety guard strictly rejects crude drawings or missing images."
    )


def _process_single_scene_image(beat: dict, episode_num: int) -> dict:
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

    # Check if a valid, certified visual asset already exists on disk
    if out_file.exists() and out_file.stat().st_size > 25_000:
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


def generate_all_beat_images(beats: list[dict], episode_num: int) -> list[dict]:
    """Generates enhanced visuals for all scenes/beats concurrently with active quality auditing."""
    _USED_UNSPLASH_IDS.clear()
    _USED_NASA_IDS.clear()
    _USED_OPENVERSE_IDS.clear()
    PUBLIC_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    log_print(f"\n🎨 [Image Engine] Batch-generating {len(beats)} rapid-cut scene visuals...")

    # Use 2 paced workers for cloud endpoints (lazy SD-Turbo handles its own internal lock safely)
    max_workers = min(2, len(beats))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = []
        for beat in beats:
            futures.append(executor.submit(_process_single_scene_image, beat, episode_num))
            time.sleep(0.4)  # 400ms pacing prevents burst rate limiting

        for future in concurrent.futures.as_completed(futures):
            res_beat = future.result()
            sc_num = res_beat.get("scene_number") or res_beat.get("beat_number")
            log_print(f"  ✅ Scene {sc_num}/{len(beats)} visual ready -> {res_beat['image_url']}")

    return beats
