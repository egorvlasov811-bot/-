#!/usr/bin/env bash
# Ежедневный прогон НХЛ/НБА: ТОЛЬКО бесплатные итоги (ESPN/NHL API).
# Снимки линий (The Odds API, кредиты) — отдельный агент ai.footy.line-snapshot
# строго в 15:00 и 00:00 МСК; здесь их нет, чтобы не тратить кредиты дважды.
set -uo pipefail
cd "$(dirname "$0")"
mkdir -p logs
{
  echo "== $(date '+%F %T') =="
  ./.venv/bin/python -m footy nhl-journal run
  ./.venv/bin/python -m footy nba-journal run
} >> logs/daily.log 2>&1
