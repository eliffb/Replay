#!/usr/bin/env bash
# Copies the server's new backups to this machine, so that losing the server
# does not lose them. Run it from your own computer, by hand or on a schedule.
#   REPLAY_SSH=ubuntu@<server ip> REPLAY_SSH_KEY=~/.ssh/replay_vps bash deploy/pull-backups.sh
# Backups go to ~/replay-backups (BACKUP_PULL_DIR); 30 days are kept there.
# A file that is not a readable gzip is deleted again and counts as a failure.
set -euo pipefail

: "${REPLAY_SSH:?set REPLAY_SSH, e.g. ubuntu@203.0.113.7}"
key="${REPLAY_SSH_KEY:-$HOME/.ssh/id_ed25519}"
dest="${BACKUP_PULL_DIR:-$HOME/replay-backups}"
ssh_opts=(-i "$key" -o BatchMode=yes)
mkdir -p "$dest"

copied=0
while IFS= read -r name; do
  [ -f "$dest/$name" ] && continue
  scp -q "${ssh_opts[@]}" "$REPLAY_SSH:backups/$name" "$dest/$name.part"
  if gzip -t "$dest/$name.part" 2>/dev/null; then
    mv "$dest/$name.part" "$dest/$name"
    copied=$((copied + 1))
  else
    rm -f "$dest/$name.part"
    echo "damaged copy of $name, deleted" >&2
    exit 1
  fi
done < <(ssh "${ssh_opts[@]}" "$REPLAY_SSH" 'ls -1 backups | grep "^replay-.*\.sql\.gz$"')

find "$dest" -name 'replay-*.sql.gz' -mtime +30 -delete
echo "$(date -Is) copied $copied new, $(ls "$dest" | grep -c '^replay-') kept in $dest"
