"""FastAPI Uvicorn runner for Automation Control Plane V1."""

from __future__ import annotations

import uvicorn
from dotenv import load_dotenv

from story_pipeline.structured_log import log_pipeline_event

from .api import create_control_app
from .config import load_settings
from .storage import create_job_storage


def build_control_plane():
    load_dotenv()
    settings = load_settings()
    storage = create_job_storage(settings.sqlite_path, settings.database_url, settings.postgres_ssl)
    storage.migrate()
    return settings, create_control_app(settings, storage)


def main() -> None:
    settings, application = build_control_plane()
    log_pipeline_event("info", "control_plane_starting", port=settings.port, env=settings.app_env)
    uvicorn.run(application, host="0.0.0.0", port=settings.port, log_level="warning")


if __name__ == "__main__":
    main()
