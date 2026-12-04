#!/usr/bin/env bash
set -euo pipefail

# Provision Ubuntu 24.04 VM with Docker + Automation Video Pipeline V1 systemd service
export DEBIAN_FRONTEND=noninteractive
apt-get update && apt-get install -y --no-install-recommends ca-certificates curl openssl

if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sh
fi

mkdir -p /opt/automation-pipeline/data
chown -R 1000:1000 /opt/automation-pipeline/data
cd /opt/automation-pipeline

if [ ! -f .env ]; then
  GENERATED_JWT="$(openssl rand -hex 32)"
  cat > .env <<EOC
APP_ENV=production
PORT=8090
AUTOMATION_JWT_SECRET=$GENERATED_JWT
AUTOMATION_SQLITE_PATH=/app/data/automation.db
ALLOWED_ORIGINS=http://localhost:8090
GEMINI_MODEL=gemini-3.5-flash-lite
EOC
  chmod 600 .env
fi

cat > /etc/systemd/system/automation-pipeline.service <<'EOS'
[Unit]
Description=Automation Video Pipeline Control Plane V1
After=docker.service
Requires=docker.service

[Service]
Restart=always
RestartSec=5
WorkingDirectory=/opt/automation-pipeline
ExecStartPre=-/usr/bin/docker rm -f automation-control-plane
ExecStart=/usr/bin/docker run --rm --name automation-control-plane \
  --env-file /opt/automation-pipeline/.env \
  -p 8090:8090 \
  -v /opt/automation-pipeline/data:/app/data \
  ghcr.io/chiru9030/automation-pipeline:v1.0.0
ExecStop=/usr/bin/docker stop -t 10 automation-control-plane

[Install]
WantedBy=multi-user.target
EOS

systemctl daemon-reload
systemctl enable automation-pipeline
systemctl restart automation-pipeline
