#!/usr/bin/env bash
# NEXUS AI — скрипт первоначальной настройки
set -euo pipefail

cd "$(dirname "$0")/.."

echo "=== NEXUS AI: настройка ==="

# 1. Python
if ! command -v python3 >/dev/null 2>&1; then
  echo "❌ Python 3 не найден. Установите Python 3.11+."
  exit 1
fi
echo "✅ Python: $(python3 --version)"

# 2. Зависимости
if [ ! -d .venv ]; then
  echo "→ Создаю виртуальное окружение .venv"
  python3 -m venv .venv
fi
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt -q
echo "✅ Зависимости установлены"

# 3. Файл окружения
if [ ! -f .env ]; then
  cp .env.example .env
  echo "✅ Создан .env из шаблона — заполните BOT_TOKEN и OWNER_ID!"
else
  echo "ℹ️  .env уже существует"
fi

# 4. Папки данных
mkdir -p data backups
touch data/.gitkeep 2>/dev/null || true

echo ""
echo "=== Готово. Дальше: ==="
echo "1. Откройте .env и заполните BOT_TOKEN (от @BotFather)"
echo "   и OWNER_ID (узнать свой ID: @userinfobot)."
echo "2. Запуск: ./scripts/run.sh  (или python main.py)"
