#!/usr/bin/env bash
# Ежедневный прогон НХЛ/НБА: ТОЛЬКО бесплатные итоги (ESPN/NHL API).
# Снимки линий (The Odds API, кредиты) — отдельные агенты: фикс 19:00 МСК
# (ai.footy.line-snapshot-fixed) + динамик каждый час за 1–3 ч до матча
# (ai.footy.line-snapshot-dynamic); здесь их нет, чтобы не тратить кредиты дважды.
set -uo pipefail
cd "$(dirname "$0")"
mkdir -p logs
{
  echo "== $(date '+%F %T') =="
  ./.venv/bin/python -m footy nhl-journal run
  ./.venv/bin/python -m footy nba-journal run
} >> logs/daily.log 2>&1
