#!/bin/sh
# Mac: забирает свежую зашифрованную копию footy.db с сервера и проверяет её
# восстановлением (расшифровка + integrity_check + архив ставок не пуст).
# Запускается launchd раз в день (deploy/com.footy.pullbackup.plist).
# Ключ — FOOTY_BACKUP_KEY из .env проекта (тот же, что на сервере).
set -eu
HOST="${FOOTY_HOST:-tgpanel-backup}"
DEST="${FOOTY_BACKUP_LOCAL:-$HOME/footy-backups}"
KEEP=60
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$DEST/pull.log"
mkdir -p "$DEST"
chmod 700 "$DEST"

fail() {
  echo "$(date '+%F %T') FAIL: $1" >> "$LOG"
  osascript -e "display notification \"$1\" with title \"footy: бэкап не прошёл проверку\"" 2>/dev/null || true
  exit 1
}

KEY=$(grep '^FOOTY_BACKUP_KEY=' "$ROOT/.env" | cut -d= -f2-) || fail "нет FOOTY_BACKUP_KEY в .env"
[ -n "$KEY" ] || fail "пустой FOOTY_BACKUP_KEY"

LATEST=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" \
  'ls -1t /opt/footy/backups/footy-*.db.gz.enc 2>/dev/null | head -1') || fail "сервер недоступен"
[ -n "$LATEST" ] || fail "на сервере нет копий"
NAME=$(basename "$LATEST")
if [ ! -f "$DEST/$NAME" ]; then
  scp -q -o BatchMode=yes "$HOST:$LATEST" "$DEST/$NAME.part" || fail "не скачалась $NAME"
  mv "$DEST/$NAME.part" "$DEST/$NAME"
  chmod 600 "$DEST/$NAME"
fi

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
FOOTY_BACKUP_KEY="$KEY" openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 \
  -pass env:FOOTY_BACKUP_KEY -in "$DEST/$NAME" -out "$TMP/f.db.gz" 2>/dev/null \
  || fail "$NAME не расшифровалась"
gunzip "$TMP/f.db.gz" || fail "$NAME: битый архив"
OK=$(sqlite3 "$TMP/f.db" 'PRAGMA integrity_check;') || fail "$NAME: не база SQLite"
[ "$OK" = "ok" ] || fail "$NAME: integrity_check $OK"
N=$(sqlite3 "$TMP/f.db" 'SELECT COUNT(*) FROM picks;') || fail "$NAME: нет таблицы picks"
[ "$N" -gt 0 ] || fail "$NAME: архив ставок пуст"

ls -1t "$DEST"/footy-*.db.gz.enc | tail -n +$((KEEP + 1)) | while read -r f; do rm -f "$f"; done
echo "$(date '+%F %T') ok: $NAME восстановлена, ставок $N" >> "$LOG"
echo "ok: $NAME восстановлена, ставок $N"
