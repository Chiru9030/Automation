"""Configuration loader with strict production secret validation."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class ControlPlaneSettings:
    port: int
    app_env: str
    jwt_signing_key: str
    ephemeral_jwt_active: bool
    sqlite_path: str
    database_url: str | None
    postgres_ssl: bool
    allowed_origins: tuple[str, ...]
    gemini_api_key: str | None
    gemini_model: str
    rate_limit_max: int
    rate_limit_window_sec: int


def load_settings(env: Mapping[str, str] | None = None) -> ControlPlaneSettings:
    src = os.environ if env is None else env
    app_env = (src.get("APP_ENV") or "development").strip().lower()
    raw_port = (src.get("PORT") or "8090").strip()
    try:
        port = int(raw_port)
    except ValueError:
        port = 8090
    if not (1 <= port <= 65535):
        port = 8090

    raw_jwt = (src.get("AUTOMATION_JWT_SECRET") or "").strip()
    if app_env == "production" and len(raw_jwt) < 32:
        raise RuntimeError("AUTOMATION_JWT_SECRET (>= 32 chars) must be configured when APP_ENV=production")

    ephemeral = len(raw_jwt) < 16
    jwt_signing_key = raw_jwt if not ephemeral else secrets.token_hex(32)

    default_origin = f"http://127.0.0.1:{port}"
    default_origins = f"{default_origin},http://localhost:{port}"
    raw_origins = (src.get("ALLOWED_ORIGINS") or default_origins).strip()
    origins = tuple(o.strip() for o in raw_origins.split(",") if o.strip() and o.strip() != "*")
    if not origins:
        origins = (default_origin,)

    rl_max = max(5, int((src.get("RATE_LIMIT_MAX") or "40").strip() or "40"))
    rl_win = max(5, int((src.get("RATE_LIMIT_WINDOW_SEC") or "60").strip() or "60"))

    return ControlPlaneSettings(
        port=port,
        app_env=app_env,
        jwt_signing_key=jwt_signing_key,
        ephemeral_jwt_active=ephemeral,
        sqlite_path=(src.get("AUTOMATION_SQLITE_PATH") or "./data/automation.db").strip(),
        database_url=(src.get("DATABASE_URL") or "").strip() or None,
        postgres_ssl=(src.get("POSTGRES_SSL") or "false").strip().lower() == "true",
        allowed_origins=origins,
        gemini_api_key=(src.get("GEMINI_API_KEY") or "").strip() or None,
        gemini_model=(src.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite",
        rate_limit_max=rl_max,
        rate_limit_window_sec=rl_win,
    )
