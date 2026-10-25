#!/bin/sh
# Деплой footy на сервер: ./deploy/deploy.sh [ssh-хост]   (деф. tgpanel-backup)
# Код -> /opt/footy/app, venv -> /opt/footy/venv, сервисы footy-bot/footy-web.
# .env копируется с правами 600 (ключи в git не попадают).
set -eu
HOST="${1:-tgpanel-backup}"
cd "$(dirname "$0")/.."

ssh "$HOST" 'set -e
  command -v rsync >/dev/null && python3 -c "import ensurepip" 2>/dev/null || {
    apt-get update -qq && DEBIAN_FRONTEND=noninteractive \
      apt-get install -y -qq rsync python3-venv >/dev/null; }
  id footy >/dev/null 2>&1 || useradd --system --home /opt/footy --shell /usr/sbin/nologin footy
  mkdir -p /opt/footy/app /opt/footy/backups'

rsync -az --delete \
  --exclude '.venv' --exclude '__pycache__' --exclude '.pytest_cache' \
  --exclude '.footy_cache' --exclude 'hist' --exclude '.env' --exclude '*.db' \
  --exclude '*.db-wal' --exclude '*.db-shm' --exclude '*.db-journal' --exclude 'backups' \
  --exclude '.footy_profile.json' \
  ./ "$HOST:/opt/footy/app/"
scp -q .env "$HOST:/opt/footy/app/.env"
scp -q deploy/*.service deploy/*.timer "$HOST:/etc/systemd/system/"

ssh "$HOST" 'set -e
  [ -x /opt/footy/venv/bin/pip ] || { rm -rf /opt/footy/venv; python3 -m venv /opt/footy/venv; }
  /opt/footy/venv/bin/pip install -q -r /opt/footy/app/requirements.txt
  chown -R footy:footy /opt/footy
  chmod 600 /opt/footy/app/.env
  systemctl daemon-reload
  systemctl enable -q footy-bot footy-web footy-miniapp
  systemctl restart footy-bot footy-web footy-miniapp
  # HTTPS для мини-аппа (Telegram открывает только https): Caddy + Lets Encrypt (без апострофа: скрипт внутри одинарных кавычек)
  command -v caddy >/dev/null || { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq caddy >/dev/null; }
  if ! cmp -s /opt/footy/app/deploy/Caddyfile /etc/caddy/Caddyfile; then
    cp /opt/footy/app/deploy/Caddyfile /etc/caddy/Caddyfile
    systemctl reload caddy || systemctl restart caddy
  fi
  # утренний снимок журнала теперь делает footy-digest (те же кэфы)
  if [ -f /etc/systemd/system/footy-journal.timer ]; then
    systemctl disable -q --now footy-journal.timer || true
    rm -f /etc/systemd/system/footy-journal.timer /etc/systemd/system/footy-journal.service
    systemctl daemon-reload
  fi
  # снимок перед ЛЧ и уведомления за час по таймеру убраны: кредиты The Odds
  # API — только по запросу (18.10: таймер уведомлений съедал большую часть)
  for u in footy-journal-cl footy-alerts; do
    if [ -f /etc/systemd/system/$u.timer ]; then
      systemctl disable -q --now $u.timer || true
      rm -f /etc/systemd/system/$u.timer /etc/systemd/system/$u.service
    fi
  done
  systemctl daemon-reload
  systemctl enable -q --now footy-digest.timer
  # сигнал «Пари отстала»: только линия Пари/Фонбета, кредиты не тратит
  systemctl enable -q --now footy-watch.timer
  # НХЛ: один снимок линии перед играми (~3 кредита в день, разрешено 24.10)
  systemctl enable -q --now footy-nhl.timer
  # бэкап базы: шифрованные версии + проверка восстановлением (Mac забирает сам)
  chmod 700 /opt/footy/backups
  systemctl enable -q --now footy-backup.timer
  sleep 2
  systemctl --no-pager --lines=0 status footy-bot footy-web footy-miniapp caddy | grep -E "●|Active"'
echo "Готово. Веб: ssh -L 8050:127.0.0.1:8050 $HOST  ->  http://127.0.0.1:8050"
