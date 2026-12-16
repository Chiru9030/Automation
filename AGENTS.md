# Repository Agent & Release Guidelines

## Versioning & Release Policy (Permanent)
- Increment the **minor version** (`v3.1`, `v3.2`, `v3.3`, …) in `story_runner.py` (`PIPELINE_VERSION`) on **every** incremental upgrade, bug fix, or polish release, and publish a matching GitHub Release tag (`gh release create v3.x`).
- Reserve **major version bumps** (`v4.0`, etc.) strictly for massive architectural overhauls or explicit user requests.

## Code & Testing Guardrails
- Never commit or stage credentials/tokens (`youtube_tokens.json`, `.env`, API keys).
- Preserve all non-swallowed exception logging (`tests/test_automation_v1.py::test_zero_swallowed_exceptions_in_codebase`).
- Keep `story_pipeline` tests compatible with the lightweight CI dependency set (`fastapi`, `uvicorn`, `pydantic`, `httpx`, `python-dotenv`, `pillow`, `requests`, `pytest`).
