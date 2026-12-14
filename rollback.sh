#!/bin/bash
# Откат на предыдущую версию кода (данные не трогаются)
set -e
cd "$(dirname "$0")"
mkdir -p backups
[ -f data/solar.db ] && cp data/solar.db "backups/solar-$(date +%F-%H%M).db"
git log --oneline -5
git checkout HEAD~1
docker compose up -d --build
echo "✅ Откат выполнен. Вернуться на последнюю версию: git checkout main && ./update.sh"
