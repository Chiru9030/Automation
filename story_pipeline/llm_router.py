"""
Unified Multi-Provider LLM & Multimodal Vision Router.

Provides one fault-tolerant interface across:
- Google Gemini (Flash, Flash-Lite, Omni Preview, Gemma 4)
- NVIDIA NIM (Kimi K2, Nemotron, Llama 3.3, Qwen — free developer prototyping tier)
- xAI Grok (grok-4-fast / grok-3-mini)
- Moonshot Kimi (kimi-k2 / moonshot-v1)
- Groq Cloud (llama-3.3-70b-versatile)
- OpenRouter (free tier models)
- Pollinations OpenAI Gateway (openai-fast — zero-key backup)
"""

from __future__ import annotations

import base64
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from story_pipeline.structured_log import log_print, log_recoverable_error

try:
    import certifi
    _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError as exc:
    log_recoverable_error("llm_router.certifi", exc)
    _SSL_CONTEXT = ssl.create_default_context()


def _clean_secret(env_name: str) -> str:
    return (os.getenv(env_name) or "").strip().strip("'").strip('"')


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parses JSON from an LLM response, stripping fences or <think> reasoning blocks."""
    cleaned = (raw_text or "").strip()
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", cleaned, flags=re.IGNORECASE).strip()

    if cleaned.startswith("```"):
        parts = cleaned.split("```")
        if len(parts) >= 2:
            cleaned = parts[1]
            if cleaned.lstrip().startswith("json"):
                cleaned = cleaned.lstrip()[4:]
            cleaned = cleaned.strip()

    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError as exc:
        log_recoverable_error("llm_router.extract_json_direct", exc)

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        snippet = cleaned[start : end + 1]
        snippet = re.sub(r",(\s*[}\]])", r"\1", snippet)
        data = json.loads(snippet)
        if isinstance(data, dict):
            return data

    raise ValueError(f"Response did not contain a valid JSON object: {cleaned[:140]}")


def _call_openai_compatible(
    url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    api_key: str = "",
    temperature: float = 0.7,
    max_tokens: int = 2048,
    expect_json: bool = True,
    timeout: int = 28,
) -> str:
    """Calls any OpenAI-compatible chat/completions endpoint and returns message content."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if expect_json and "pollinations" not in url:
        payload["response_format"] = {"type": "json_object"}

    headers = {
        "Content-Type": "application/json",
        "User-Agent": "AutonomousShortsPipeline/2.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = (
        data.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
    )
    if not content:
        raise ValueError(f"Empty content from {url} ({model})")
    return content


def _call_gemini_text(
    model: str,
    system_prompt: str,
    user_prompt: str,
    api_key: str,
    temperature: float = 0.7,
    max_tokens: int = 4096,
    expect_json: bool = True,
    timeout_ms: int = 16000,
) -> str:
    """Calls Google Gemini SDK with system instruction and timeout."""
    from google import genai
    from google.genai import types

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=timeout_ms),
    )
    cfg_kwargs: dict[str, Any] = {
        "temperature": temperature,
        "max_output_tokens": max_tokens,
        "system_instruction": system_prompt,
    }
    if expect_json:
        cfg_kwargs["response_mime_type"] = "application/json"

    resp = client.models.generate_content(
        model=model,
        contents=user_prompt,
        config=types.GenerateContentConfig(**cfg_kwargs),
    )
    text = (resp.text or "").strip()
    if not text:
        raise ValueError(f"Empty text returned by {model}")
    return text


def _build_provider_candidates(role: str = "general") -> list[tuple[str, str, str, str]]:
    """
    Returns ordered (provider_label, kind, url_or_model, model_id) candidates.
    Prioritizes Gemini -> NVIDIA NIM (Kimi/Nemotron) -> xAI Grok -> Kimi -> Groq -> OpenRouter -> Pollinations.
    """
    candidates: list[tuple[str, str, str, str]] = []

    gemini_key = _clean_secret("GEMINI_API_KEY")
    if gemini_key:
        gemini_models = [
            "gemini-3.1-flash-lite",
            "gemini-3.5-flash-lite",
            "gemini-3.5-flash",
            "gemini-3.8-flash",
            "gemma-4-31b-it",
            "gemini-4-hydrogen",
            "gemini-omni-flash-preview",
        ]
        for gm in gemini_models:
            candidates.append((f"Gemini ({gm})", "gemini", gemini_key, gm))

    nvidia_key = _clean_secret("NVIDIA_API_KEY")
    if nvidia_key:
        for nm in [
            "moonshotai/kimi-k2-instruct",
            "nvidia/llama-3.3-nemotron-super-49b-v1.5",
            "meta/llama-3.3-70b-instruct",
        ]:
            candidates.append((f"NVIDIA NIM ({nm})", "openai", f"https://integrate.api.nvidia.com/v1/chat/completions|{nvidia_key}", nm))

    xai_key = _clean_secret("XAI_API_KEY")
    if xai_key:
        for xm in ["grok-4-fast", "grok-3-mini"]:
            candidates.append((f"xAI Grok ({xm})", "openai", f"https://api.x.ai/v1/chat/completions|{xai_key}", xm))

    kimi_key = _clean_secret("KIMI_API_KEY") or _clean_secret("MOONSHOT_API_KEY")
    if kimi_key:
        for km in ["kimi-k2-0905-preview", "moonshot-v1-8k"]:
            candidates.append((f"Moonshot Kimi ({km})", "openai", f"https://api.moonshot.ai/v1/chat/completions|{kimi_key}", km))

    groq_key = _clean_secret("GROQ_API_KEY")
    if groq_key:
        candidates.append(("Groq (llama-3.3-70b-versatile)", "openai", f"https://api.groq.com/openai/v1/chat/completions|{groq_key}", "llama-3.3-70b-versatile"))

    or_key = _clean_secret("OPENROUTER_API_KEY")
    if or_key:
        candidates.append(("OpenRouter Free (llama-3.3-70b)", "openai", f"https://openrouter.ai/api/v1/chat/completions|{or_key}", "meta-llama/llama-3.3-70b-instruct:free"))

    # Free zero-key fallback via Pollinations OpenAI gateway
    candidates.append(("Pollinations Free (openai-fast)", "openai", "https://text.pollinations.ai/openai|", "openai-fast"))
    return candidates


def route_json_completion(
    system_prompt: str,
    user_prompt: str,
    role: str = "general",
    temperature: float = 0.7,
    max_tokens: int = 2048,
    validator: Any = None,
) -> tuple[dict[str, Any], str]:
    """
    Executes a JSON completion across configured providers with validation & failover.
    Returns (parsed_json_dict, provider_label).
    """
    errors: list[str] = []
    candidates = _build_provider_candidates(role=role)

    for label, kind, target, model_id in candidates:
        try:
            if kind == "gemini":
                raw = _call_gemini_text(
                    model=model_id,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    api_key=target,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    expect_json=True,
                )
            else:
                url, key = target.split("|", 1)
                raw = _call_openai_compatible(
                    url=url,
                    model=model_id,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    api_key=key,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    expect_json=True,
                )

            data = extract_json_object(raw)
            if validator is not None:
                validator(data)
            return data, label
        except Exception as exc:
            msg = f"{label}: {str(exc)[:110]}"
            errors.append(msg)
            log_print(f"  ⚠️ [LLM Router:{role}] {msg}")
            time.sleep(0.5)

    raise RuntimeError(f"All {len(candidates)} LLM providers failed for role='{role}': " + " | ".join(errors[-4:]))


def route_vision_json_audit(
    image_paths: list[Path],
    prompt: str,
    temperature: float = 0.1,
) -> tuple[dict[str, Any] | None, str]:
    """
    Multimodal vision audit using Gemini Omni / Flash Vision (or NVIDIA/Grok vision when key present).
    Returns (parsed_json_or_None, provider_label).
    """
    valid_paths = [p for p in image_paths if p and p.exists() and p.stat().st_size > 10_000]
    if not valid_paths:
        return None, "none"

    gemini_key = _clean_secret("GEMINI_API_KEY")
    if gemini_key:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=gemini_key, http_options=types.HttpOptions(timeout=25000))
            parts: list[Any] = [prompt]
            for img_p in valid_paths[:5]:
                mime = "image/jpeg" if img_p.suffix.lower() in (".jpg", ".jpeg") else "image/png"
                parts.append(types.Part.from_bytes(data=img_p.read_bytes(), mime_type=mime))

            for gm in ["gemini-omni-flash-preview", "gemini-3.5-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]:
                try:
                    resp = client.models.generate_content(
                        model=gm,
                        contents=parts,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=temperature,
                            max_output_tokens=600,
                        ),
                    )
                    if resp and resp.text:
                        return extract_json_object(resp.text), f"Gemini Vision ({gm})"
                except Exception as exc:
                    log_print(f"  ⚠️ [Vision Audit] {gm} skipped: {str(exc)[:90]}")
        except Exception as exc:
            log_recoverable_error("llm_router.vision_gemini", exc)

    # NVIDIA NIM / xAI Vision fallback if configured
    for env_key, url, model in [
        ("XAI_API_KEY", "https://api.x.ai/v1/chat/completions", "grok-4-fast"),
        ("NVIDIA_API_KEY", "https://integrate.api.nvidia.com/v1/chat/completions", "meta/llama-3.2-90b-vision-instruct"),
    ]:
        api_key = _clean_secret(env_key)
        if not api_key:
            continue
        try:
            content_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for img_p in valid_paths[:4]:
                b64 = base64.b64encode(img_p.read_bytes()).decode("ascii")
                mime = "image/jpeg" if img_p.suffix.lower() in (".jpg", ".jpeg") else "image/png"
                content_blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": content_blocks}],
                "temperature": temperature,
                "max_tokens": 600,
                "response_format": {"type": "json_object"},
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=25, context=_SSL_CONTEXT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            txt = data.get("choices", [{}])[0].get("message", {}).get("content", "")
            if txt:
                return extract_json_object(txt), f"{env_key} ({model})"
        except Exception as exc:
            log_recoverable_error(f"llm_router.vision_{env_key}", exc)

    return None, "unavailable"
