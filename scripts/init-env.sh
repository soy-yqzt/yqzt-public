#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [ -f .env ]; then
  echo ".env 已存在，未覆盖。管理员令牌见 .env 中的 ADMIN_TOKEN。"
  exit 0
fi

cp .env.example .env

if command -v openssl >/dev/null 2>&1; then
  TOKEN="$(openssl rand -hex 24)"
else
  TOKEN="$(tr -dc 'a-f0-9' </dev/urandom | head -c 48)"
fi

sed -i "s|^ADMIN_TOKEN=.*|ADMIN_TOKEN=${TOKEN}|" .env

echo "已生成 .env"
echo "管理员令牌（请妥善保存）：${TOKEN}"
echo
echo "下一步：编辑 .env 中的 SITE_ADDRESS，然后执行："
echo "  docker compose up -d --build"
