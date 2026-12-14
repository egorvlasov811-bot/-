#!/usr/bin/env bash
# Ежедневный прогон песочницы НХЛ/НБА: снимки линий (3 кредита на вид спорта),
# кандидаты банку, итоги. Данные локального диска никуда не отправляются —
# только запросы к публичным API (NHL, ESPN, The Odds API, линии Пари).
set -uo pipefail
cd "$(dirname "$0")"
export FOOTY_CL_ONLY=1          # футбол в песочницу — только Лига чемпионов
mkdir -p logs
{
  echo "== $(date '+%F %T') =="
  ./.venv/bin/python -m footy nhl-journal run --snapshot
  ./.venv/bin/python -m footy nba-journal run --snapshot
  ./.venv/bin/python -m footy nba-journal run            # без снимка: только итоги (бесплатно)
} >> logs/daily.log 2>&1
