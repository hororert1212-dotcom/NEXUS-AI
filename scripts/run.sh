#!/usr/bin/env bash
# NEXUS AI — запуск бота
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d .venv ]; then
  echo "Сначала выполните: ./scripts/setup.sh"
  exit 1
fi

# Проверка обязательных переменных
if ! grep -qE '^BOT_TOKEN=.+' .env 2>/dev/null; then
  echo "❌ В .env не задан BOT_TOKEN. Заполните его и повторите."
  exit 1
fi

exec .venv/bin/python main.py
