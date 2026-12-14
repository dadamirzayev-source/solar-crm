#!/bin/bash
# Ежедневная копия базы, хранятся последние 30 копий
cd "$(dirname "$0")"
mkdir -p backups
[ -f data/solar.db ] && cp data/solar.db "backups/solar-$(date +%F).db"
ls -1t backups/solar-*.db 2>/dev/null | tail -n +31 | xargs -r rm --
