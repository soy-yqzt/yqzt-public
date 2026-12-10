#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
  echo "未检测到 docker，请先安装 Docker Engine 与 Docker Compose v2。" >&2
  exit 1
fi

if [ ! -f .env ]; then
  ./scripts/init-env.sh
fi

docker compose up -d --build
echo
docker compose ps
echo
echo "查看日志：docker compose logs -f app"
