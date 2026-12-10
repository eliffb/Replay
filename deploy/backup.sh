#!/usr/bin/env bash
# Dumps the database to a compressed file and keeps the last 7 days.
#   bash deploy/backup.sh                  # from the repository directory
# Cron (every night at 03:15):
#   15 3 * * * cd ~/Replay && bash deploy/backup.sh >> ~/backups/backup.log 2>&1
# Restore into an empty database:
#   gunzip -c ~/backups/replay-YYYYMMDD-HHMMSS.sql.gz | docker compose ... exec -T postgres psql -U replay replay
set -euo pipefail
cd "$(dirname "$0")/.."

dir="${BACKUP_DIR:-$HOME/backups}"
mkdir -p "$dir"
file="$dir/replay-$(date +%Y%m%d-%H%M%S).sql.gz"
compose=(docker compose --env-file .env.prod -f docker-compose.prod.yml)

"${compose[@]}" exec -T postgres pg_dump -U replay replay | gzip > "$file.part"
# An empty or tiny file means the dump failed: do not keep it as a backup.
[ "$(stat -c %s "$file.part")" -gt 1000 ] || { rm -f "$file.part"; echo "backup failed" >&2; exit 1; }
mv "$file.part" "$file"
find "$dir" -name 'replay-*.sql.gz' -mtime +7 -delete
echo "$(date -Is) saved $file ($(stat -c %s "$file") bytes)"
