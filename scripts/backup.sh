#!/usr/bin/env bash
# NEXUS AI — резервное копирование базы данных
# Использование: ./scripts/backup.sh
set -euo pipefail
cd "$(dirname "$0")/.."

DB_FILE="data/nexus.db"
if [ ! -f "$DB_FILE" ]; then
  echo "❌ База данных не найдена: $DB_FILE"
  exit 1
fi

mkdir -p backups
STAMP="$(date +%Y%m%d_%H%M%S)"
DEST="backups/nexus_${STAMP}.db"

# Корректный снимок SQLite (через python sqlite3 backup API)
if [ -x .venv/bin/python ]; then
  .venv/bin/python - "$DB_FILE" "$DEST" <<'PY'
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
source = sqlite3.connect(src)
target = sqlite3.connect(dst)
with target:
    source.backup(target)
target.close()
source.close()
print(f"Снимок создан: {dst}")
PY
else
  cp "$DB_FILE" "$DEST"
  echo "Скопировано: $DEST (без WAL — убедитесь, что бот остановлен)"
fi

# Архивируем вместе с .env-шаблоном (без секретов!) и логами
tar -czf "backups/nexus_${STAMP}.tar.gz" -C data "nexus_${STAMP}.db" 2>/dev/null \
  || tar -czf "backups/nexus_${STAMP}.tar.gz" -C backups "nexus_${STAMP}.db"

echo "✅ Резервная копия: backups/nexus_${STAMP}.tar.gz"
echo "Храните копии в безопасном месте. Файл .env в архив не входит."
