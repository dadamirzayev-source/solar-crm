#!/bin/bash
# Обновление программы: копия базы -> свежий код с GitHub -> перезапуск
set -e
cd "$(dirname "$0")"
mkdir -p backups
[ -f data/solar.db ] && cp data/solar.db "backups/solar-$(date +%F-%H%M).db" && echo "✅ Копия базы сохранена"
git pull
docker compose up -d --build
echo "✅ Программа обновлена. Версия: $(git log -1 --format='%h %s')"
