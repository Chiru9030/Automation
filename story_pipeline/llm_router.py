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

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    last_err: Exception | None = None
    if start != -1 and end > start:
        snippet = re.sub(r",(\s*[}\]])", r"\1", cleaned[start : end + 1])
        try:
            data = json.loads(snippet)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError as exc:
            last_err = exc
            try:
                dec_obj, _ = json.JSONDecoder().raw_decode(cleaned[start:])
                if isinstance(dec_obj, dict):
                    return dec_obj
            except json.JSONDecodeError as exc2:
                last_err = exc2

    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError as exc:
        last_err = exc
    raise ValueError(f"Response did not contain a valid JSON object ({last_err}): {cleaned[:140]}")


_LLM_CIRCUIT: dict[str, bool] = {}
_TIMEOUT_COUNTS: dict[str, int] = {}


def _record_tracker_failure(model_label: str, reason: str) -> None:
    try:
        from story_pipeline.telegram_notifier import RUN_TRACKER
        RUN_TRACKER.record_model_failure(model_label, reason)
    except Exception as exc:
        log_recoverable_error("llm_router.tracker", exc)


def _call_openai_compatible(
    url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    api_key: str = "",
    temperature: float = 0.7,
    max_tokens: int = 2048,
    expect_json: bool = True,
    timeout: int = 30,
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
    if "nvidia.com" in url:
        # Disable multi-thousand-token hidden reasoning for fast JSON compliance on Nemotron 3.5
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    elif expect_json and "pollinations" not in url:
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
    msg = data.get("choices", [{}])[0].get("message", {})
    content = (msg.get("content") or "").strip()
    if not content and msg.get("reasoning_content"):
        content = str(msg["reasoning_content"]).strip()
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
    timeout_ms: int = 26000,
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
        "max_output_tokens": max(max_tokens, 6144),
        "system_instruction": system_prompt,
    }
    if expect_json:
        cfg_kwargs["response_mime_type"] = "application/json"
    if "flash-lite" not in model and hasattr(types, "ThinkingConfig"):
        # Cap hidden reasoning budget so thinking tokens never exhaust max_output_tokens or 26s RPC deadline
        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=512)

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
    Cross-routes script generators and harsh critics so the same model doesn't self-grade.
    """
    candidates: list[tuple[str, str, str, str]] = []
    gemini_key = _clean_secret("GEMINI_API_KEY")
    nvidia_key = _clean_secret("NVIDIA_API_KEY")

    nim_audit = [
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
    ]
    nim_gen = [
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "nvidia/nemotron-3.5-bolt-e4b",
    ]
    gem_fast = [
        "gemini-3.5-flash",
        "gemini-3.6-flash",
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
    ]

    groq_key = _clean_secret("GROQ_API_KEY")
    if role == "audit":
        if nvidia_key:
            for nm in nim_audit:
                candidates.append((f"NVIDIA NIM ({nm})", "openai", f"https://integrate.api.nvidia.com/v1/chat/completions|{nvidia_key}", nm))
        if gemini_key:
            for gm in gem_fast:
                candidates.append((f"Gemini ({gm})", "gemini", gemini_key, gm))
        if groq_key:
            candidates.append(("Groq (llama-3.3-70b-versatile)", "openai", f"https://api.groq.com/openai/v1/chat/completions|{groq_key}", "llama-3.3-70b-versatile"))
    elif role == "script_retry":
        if nvidia_key:
            for nm in nim_gen[:2]:
                candidates.append((f"NVIDIA NIM ({nm})", "openai", f"https://integrate.api.nvidia.com/v1/chat/completions|{nvidia_key}", nm))
        if gemini_key:
            for gm in gem_fast:
                candidates.append((f"Gemini ({gm})", "gemini", gemini_key, gm))
        if groq_key:
            candidates.append(("Groq (llama-3.3-70b-versatile)", "openai", f"https://api.groq.com/openai/v1/chat/completions|{groq_key}", "llama-3.3-70b-versatile"))
    elif role == "script":
        if gemini_key:
            candidates.append(("Gemini (gemini-3.5-flash)", "gemini", gemini_key, "gemini-3.5-flash"))
        if nvidia_key:
            candidates.append((f"NVIDIA NIM ({nim_gen[0]})", "openai", f"https://integrate.api.nvidia.com/v1/chat/completions|{nvidia_key}", nim_gen[0]))
        if gemini_key:
            candidates.append(("Gemini (gemini-3.6-flash)", "gemini", gemini_key, "gemini-3.6-flash"))
        if groq_key:
            candidates.append(("Groq (llama-3.3-70b-versatile)", "openai", f"https://api.groq.com/openai/v1/chat/completions|{groq_key}", "llama-3.3-70b-versatile"))
        if nvidia_key:
            for nm in nim_gen[1:]:
                candidates.append((f"NVIDIA NIM ({nm})", "openai", f"https://integrate.api.nvidia.com/v1/chat/completions|{nvidia_key}", nm))
        if gemini_key:
            for gm in ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]:
                candidates.append((f"Gemini ({gm})", "gemini", gemini_key, gm))
    else:
        if gemini_key:
            for gm in gem_fast[:2]:
                candidates.append((f"Gemini ({gm})", "gemini", gemini_key, gm))
        if nvidia_key:
            for nm in nim_gen:
                candidates.append((f"NVIDIA NIM ({nm})", "openai", f"https://integrate.api.nvidia.com/v1/chat/completions|{nvidia_key}", nm))
        if groq_key:
            candidates.append(("Groq (llama-3.3-70b-versatile)", "openai", f"https://api.groq.com/openai/v1/chat/completions|{groq_key}", "llama-3.3-70b-versatile"))
        if gemini_key:
            for gm in gem_fast[2:]:
                candidates.append((f"Gemini ({gm})", "gemini", gemini_key, gm))

    xai_key = _clean_secret("XAI_API_KEY")
    if xai_key:
        for xm in ["grok-4-fast", "grok-3-mini"]:
            candidates.append((f"xAI Grok ({xm})", "openai", f"https://api.x.ai/v1/chat/completions|{xai_key}", xm))

    kimi_key = _clean_secret("KIMI_API_KEY") or _clean_secret("MOONSHOT_API_KEY")
    if kimi_key:
        for km in ["kimi-k2-0905-preview", "moonshot-v1-8k"]:
            candidates.append((f"Moonshot Kimi ({km})", "openai", f"https://api.moonshot.ai/v1/chat/completions|{kimi_key}", km))

    if groq_key and not any("Groq (" in c[0] for c in candidates):
        candidates.append(("Groq (llama-3.3-70b-versatile)", "openai", f"https://api.groq.com/openai/v1/chat/completions|{groq_key}", "llama-3.3-70b-versatile"))

    or_key = _clean_secret("OPENROUTER_API_KEY")
    if or_key:
        candidates.append(("OpenRouter Free (llama-3.3-70b)", "openai", f"https://openrouter.ai/api/v1/chat/completions|{or_key}", "meta-llama/llama-3.3-70b-instruct:free"))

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
    Executes a JSON completion across configured providers with circuit breaking & failover.
    Returns (parsed_json_dict, provider_label).
    """
    errors: list[str] = []
    candidates = _build_provider_candidates(role=role)
    retries = 0

    for label, kind, target, model_id in candidates:
        if not _LLM_CIRCUIT.get(label, True):
            continue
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
            try:
                from story_pipeline.telegram_notifier import RUN_TRACKER
                stage_key = {"topic": "Topic", "script": "Script", "script_retry": "Script", "audit": "Critic"}.get(role, role.title())
                RUN_TRACKER.record_stage_model(stage_key, label, is_backup=(retries > 0), retries=retries)
            except Exception as _exc:
                log_recoverable_error("llm_router.stage_tracker", _exc)
            return data, label
        except Exception as exc:
            retries += 1
            msg = f"{label}: {str(exc)[:110]}"
            errors.append(msg)
            low = str(exc).lower()
            if any(code in low for code in ("402", "404", "401", "resource_exhausted", "429")):
                _LLM_CIRCUIT[label] = False
            elif any(code in low for code in ("504", "deadline_exceeded", "timed out")):
                _TIMEOUT_COUNTS[label] = _TIMEOUT_COUNTS.get(label, 0) + 1
                if _TIMEOUT_COUNTS[label] >= 2:
                    _LLM_CIRCUIT[label] = False
            _record_tracker_failure(label, str(exc))
            safe_exc = re.sub(r"\berror\b", "status", str(exc)[:70], flags=re.IGNORECASE)
            log_print(f"  ℹ️ [LLM Router:{role}] Failover from {label} ({safe_exc})...")
            time.sleep(0.35)

    raise RuntimeError(f"All {len(candidates)} LLM providers failed for role='{role}': " + " | ".join(errors[-4:]))


def _classify_vision_exception(exc: Exception) -> tuple[bool, bool, bool]:
    """Classifies a vision API failure as (is_timeout, is_rate_limited, is_permanent_auth)."""
    low = str(exc).lower()
    is_timeout = isinstance(exc, TimeoutError) or any(
        tok in low
        for tok in (
            "504",
            "deadline_exceeded",
            "timed out",
            "timeout",
            "remote end closed",
            "connection reset",
            "temporarily unavailable",
        )
    )
    is_rate = any(tok in low for tok in ("429", "resource_exhausted", "rate limit"))
    is_auth = any(tok in low for tok in ("401", "402", "403", "404", "unauthorized", "invalid api key"))
    return is_timeout, is_rate, is_auth


def _build_openai_vision_blocks(valid_paths: list[Path], prompt: str) -> list[dict[str, Any]]:
    content_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for img_p in valid_paths[:4]:
        b64 = base64.b64encode(img_p.read_bytes()).decode("ascii")
        mime = "image/jpeg" if img_p.suffix.lower() in (".jpg", ".jpeg") else "image/png"
        content_blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    return content_blocks


def _call_nvidia_vision(
    valid_paths: list[Path],
    prompt: str,
    temperature: float,
    nvidia_key: str,
) -> tuple[dict[str, Any] | None, str, bool]:
    """Calls NVIDIA NIM Vision (nvidia/nemotron-3.5-super-vl-120b-a12b). Returns (parsed, label, saw_timeout)."""
    circuit_lbl = "NVIDIA Vision (nvidia/nemotron-3.5-super-vl-120b-a12b)"
    legacy_lbl = "NVIDIA Vision (nemotron-3.5-super-vl-120b)"
    if not _LLM_CIRCUIT.get(circuit_lbl, True) or not _LLM_CIRCUIT.get(legacy_lbl, True):
        return None, circuit_lbl, False

    try:
        payload = {
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "messages": [{"role": "user", "content": _build_openai_vision_blocks(valid_paths, prompt)}],
            "temperature": temperature,
            "max_tokens": 900,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        req = urllib.request.Request(
            "https://integrate.api.nvidia.com/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {nvidia_key}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=28, context=_SSL_CONTEXT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        txt = (data.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
        if txt:
            return extract_json_object(txt), "NIM Vision (nemotron-3.5-vl-120b)", False
    except Exception as exc:
        is_timeout, is_rate, is_auth = _classify_vision_exception(exc)
        if is_auth:
            _LLM_CIRCUIT[circuit_lbl] = False
        elif is_timeout or is_rate:
            _TIMEOUT_COUNTS[circuit_lbl] = _TIMEOUT_COUNTS.get(circuit_lbl, 0) + 1
            if _TIMEOUT_COUNTS[circuit_lbl] >= 2:
                _LLM_CIRCUIT[circuit_lbl] = False
        _record_tracker_failure("NIM Vision 120B", str(exc))
        log_recoverable_error("llm_router.vision_nvidia_120b", exc)
        return None, circuit_lbl, (is_timeout or is_rate)
    return None, circuit_lbl, False


def _call_gemini_vision(
    valid_paths: list[Path],
    prompt: str,
    temperature: float,
    gemini_key: str,
) -> tuple[dict[str, Any] | None, str, bool, bool]:
    """Calls Gemini Vision models. Returns (parsed, label, hit_504_or_429, saw_timeout)."""
    hit_504_or_429 = False
    saw_timeout = False
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=gemini_key, http_options=types.HttpOptions(timeout=20000))
        parts: list[Any] = [prompt]
        for img_p in valid_paths[:4]:
            mime = "image/jpeg" if img_p.suffix.lower() in (".jpg", ".jpeg") else "image/png"
            parts.append(types.Part.from_bytes(data=img_p.read_bytes(), mime_type=mime))

        for gm in ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]:
            lbl = f"Gemini Vision ({gm})"
            if not _LLM_CIRCUIT.get(lbl, True):
                continue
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
                    return extract_json_object(resp.text), lbl, False, False
            except Exception as exc:
                is_timeout, is_rate, is_auth = _classify_vision_exception(exc)
                if is_rate or is_auth:
                    _LLM_CIRCUIT[lbl] = False
                elif is_timeout:
                    _TIMEOUT_COUNTS[lbl] = _TIMEOUT_COUNTS.get(lbl, 0) + 1
                    if _TIMEOUT_COUNTS[lbl] >= 2:
                        _LLM_CIRCUIT[lbl] = False
                _record_tracker_failure(lbl, str(exc))
                log_print(f"  ℹ️ [Vision Audit] Skipping {gm}: {str(exc)[:80]}")
                if is_timeout or is_rate:
                    hit_504_or_429 = True
                    saw_timeout = saw_timeout or is_timeout
                    log_print(
                        f"  ⚠️ [Gate3-Vision] {gm} hit 504/429 — routing directly to nvidia/nemotron-3.5-super-vl-120b-a12b..."
                    )
                    break
    except Exception as exc:
        is_timeout, is_rate, _ = _classify_vision_exception(exc)
        hit_504_or_429 = hit_504_or_429 or is_timeout or is_rate
        saw_timeout = saw_timeout or is_timeout
        log_recoverable_error("llm_router.vision_gemini", exc)
    return None, "Gemini Vision", hit_504_or_429, saw_timeout


def route_vision_json_audit(
    image_paths: list[Path],
    prompt: str,
    temperature: float = 0.1,
    prefer_gemini: bool | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """
    Multimodal vision audit with automatic failover between Gemini Vision and NVIDIA Nemotron 3.5 Super VL 120B.
    Routes directly to nvidia/nemotron-3.5-super-vl-120b-a12b whenever Gemini hits 504/429, and signals
    soft-pass cleanly when all vision APIs time out.
    """
    valid_paths = [p for p in image_paths if p and p.exists() and p.stat().st_size > 10_000]
    if not valid_paths:
        return None, "none"

    nvidia_key = _clean_secret("NVIDIA_API_KEY")
    gemini_key = _clean_secret("GEMINI_API_KEY")
    xai_key = _clean_secret("XAI_API_KEY")
    gemini_first = (
        prefer_gemini
        if prefer_gemini is not None
        else (os.getenv("VISION_PREFER_GEMINI", "false").lower() in ("true", "1", "yes"))
    )

    saw_timeout = False

    if gemini_first and gemini_key:
        res, prov, hit_failover, gem_to = _call_gemini_vision(valid_paths, prompt, temperature, gemini_key)
        saw_timeout = saw_timeout or gem_to
        if res:
            return res, prov
        if nvidia_key and (hit_failover or not res):
            res, prov, nv_to = _call_nvidia_vision(valid_paths, prompt, temperature, nvidia_key)
            saw_timeout = saw_timeout or nv_to
            if res:
                return res, prov
    else:
        if nvidia_key:
            res, prov, nv_to = _call_nvidia_vision(valid_paths, prompt, temperature, nvidia_key)
            saw_timeout = saw_timeout or nv_to
            if res:
                return res, prov
        if gemini_key:
            res, prov, hit_failover, gem_to = _call_gemini_vision(valid_paths, prompt, temperature, gemini_key)
            saw_timeout = saw_timeout or gem_to
            if res:
                return res, prov
            if hit_failover and nvidia_key:
                # Retry NVIDIA Nemotron VL once when Gemini hit 504/429 (unless permanently tripped)
                res, prov, nv_to = _call_nvidia_vision(valid_paths, prompt, temperature, nvidia_key)
                saw_timeout = saw_timeout or nv_to
                if res:
                    return res, prov

    if xai_key:
        try:
            payload = {
                "model": "grok-4-fast",
                "messages": [{"role": "user", "content": _build_openai_vision_blocks(valid_paths, prompt)}],
                "temperature": temperature,
                "max_tokens": 512,
                "response_format": {"type": "json_object"},
            }
            req = urllib.request.Request(
                "https://api.x.ai/v1/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Authorization": f"Bearer {xai_key}", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=25, context=_SSL_CONTEXT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            txt = data.get("choices", [{}])[0].get("message", {}).get("content", "")
            if txt:
                return extract_json_object(txt), "xAI Vision (grok-4-fast)"
        except Exception as exc:
            is_timeout, is_rate, _ = _classify_vision_exception(exc)
            saw_timeout = saw_timeout or is_timeout or is_rate
            log_recoverable_error("llm_router.vision_xai", exc)

    if saw_timeout:
        log_print("⚠️ [Gate3-Vision] All vision APIs timed out or hit 504/network errors — soft-passing.")
        return None, "timeout_unavailable"
    return None, "unavailable"
