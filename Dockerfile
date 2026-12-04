FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    PORT=8090 \
    AUTOMATION_SQLITE_PATH=/app/data/automation.db

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -r -g 1000 autouser && useradd -r -u 1000 -g autouser autouser \
    && mkdir -p /app/data /tmp && chown -R autouser:autouser /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=autouser:autouser app ./app
COPY --chown=autouser:autouser static ./static
COPY --chown=autouser:autouser story_pipeline ./story_pipeline
COPY --chown=autouser:autouser main.py story_runner.py ./

USER 1000
EXPOSE 8090

HEALTHCHECK --interval=20s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"8090\")}/healthz', timeout=3)"

CMD ["python3", "-m", "app.main"]
