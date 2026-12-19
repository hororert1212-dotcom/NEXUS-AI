#!/usr/bin/env bash
# NEXUS AI — восстановление базы из резервной копии
# Использование: ./scripts/restore.sh backups/nexus_YYYYMMDD_HHMMSS.db
set -euo pipefail
cd "$(dirname "$0")/.."

SRC="${1:-}"
if [ -z "$SRC" ]; then
  echo "Использование: ./scripts/restore.sh <файл-копии.db>"
  echo "Доступные копии:"
  ls -1 backups/*.db 2>/dev/null || echo "  (нет)"
  exit 1
fi
if [ ! -f "$SRC" ]; then
  echo "❌ Файл не найден: $SRC"
  exit 1
fi

mkdir -p data
if [ -f data/nexus.db ]; then
  STAMP="$(date +%Y%m%d_%H%M%S)"
  cp data/nexus.db "data/nexus_before_restore_${STAMP}.db"
  echo "ℹ️  Текущая база сохранена как data/nexus_before_restore_${STAMP}.db"
fi

# Останавливаем WAL-файлы, если бот работает (он должен быть остановлен!)
rm -f data/nexus.db-wal data/nexus.db-shm
cp "$SRC" data/nexus.db
echo "✅ База восстановлена из: $SRC"
echo "Запустите бота: ./scripts/run.sh"
