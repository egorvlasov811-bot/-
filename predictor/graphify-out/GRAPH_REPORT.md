# Graph Report - predictor  (2026-12-15)

## Corpus Check
- cluster-only mode — file stats not available

## Summary
- 2629 nodes · 7227 edges · 103 communities (84 shown, 19 thin omitted)
- Extraction: 96% EXTRACTED · 4% INFERRED · 0% AMBIGUOUS · INFERRED: 256 edges (avg confidence: 0.88)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `6730560d`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- cli.py
- tips_service.py
- lineups.py
- ratings.py
- footy/__init__.py
- backtest.py
- RuBooks
- picks.py
- test_accumulator.py
- test_hockey_reg.py
- typing
- math
- value.py
- express.py
- test_sgp.py
- pytest
- FootyService
- sandbox.py
- motivation.py
- hockey_service.py
- cards.py
- vbank.py
- context.py
- HockeyService
- journal.py
- re
- basketball_journal.py
- hockey_journal.py
- watch.py
- own_elo.py
- props.py
- digest.py
- dashboard.py
- theory.py
- alerts.py
- test_market_model.py
- basketball.py
- service.py
- Bot
- tgbot.py
- history.py
- team_score
- test_limit_lineups.py
- HttpClient
- match_recap.py
- cmd_sandbox
- test_hockey_goalies_journal.py
- nba.py
- backup.py
- EventOdds
- roles.py
- .analyze
- clubelo.py
- Coupon
- min_price
- test_teams_odds.py
- SnapStore
- test_alerts.py
- card_picks
- poisson.py
- OddsApiProvider
- NbaGame
- fpl.py
- test_combos.py
- miniapp.py
- review.py
- NbaData
- weights.py
- os
- Results
- test_journal.py
- test_sandbox.py
- moneypuck.py
- connect
- test_props.py
- tune.py
- test_review.py
- markets
- Fixture
- ApiFootballProvider
- HView
- settle
- test_miniapp.py
- RB
- make_handler
- form.py
- FootballDataProvider
- picks_clv
- ru_names.py
- Elo
- pari_lag.py
- _Memo
- _TTLCache
- test_bot_back_buttons
- DataProvider
- _no_ru_books
- test_us_ru.py
- pull_backup.sh
- safe_fraction
- run_daily.sh
- deploy.sh

## God Nodes (most connected - your core abstractions)
1. `FootyService` - 57 edges
2. `ru()` - 47 edges
3. `min_price()` - 46 edges
4. `build_parser()` - 41 edges
5. `team_score()` - 40 edges
6. `Bot` - 33 edges
7. `MatchContext` - 33 edges
8. `TeamForm` - 33 edges
9. `run_backtest()` - 33 edges
10. `card_picks()` - 32 edges

## Surprising Connections (you probably didn't know these)
- `_Data` --uses--> `NbaGame`  [INFERRED]
  tests/test_basketball_journal.py → footy/data/nba.py
- `_Data` --uses--> `NbaLine`  [INFERRED]
  tests/test_basketball_journal.py → footy/data/nba.py
- `GK` --uses--> `Goalie`  [INFERRED]
  tests/test_limit_lineups.py → footy/data/goalies.py
- `FakeOdds` --uses--> `EventOdds`  [INFERRED]
  tests/test_hockey_goalies_journal.py → footy/data/oddsapi.py
- `Svc` --uses--> `Fixture`  [INFERRED]
  tests/test_alerts.py → footy/service.py

## Import Cycles
- 2-file cycle: `footy/__init__.py -> footy/analysis.py -> footy/__init__.py`
- 3-file cycle: `footy/__init__.py -> footy/report.py -> footy/analysis.py -> footy/__init__.py`

## Communities (103 total, 19 thin omitted)

### Community 0 - "cli.py"
Cohesion: 0.05
Nodes (64): _add_history_opts(), _apply_profile(), build_parser(), _calibrate_ratings(), cmd_alerts(), cmd_backtest(), cmd_backup(), cmd_bot() (+56 more)

### Community 1 - "tips_service.py"
Cohesion: 0.05
Nodes (45): _tips_lookup(), BetBuddyRank, _DiskCache, NbBet, parse_nb_board(), parse_nb_tips(), _strip(), TipPick (+37 more)

### Community 2 - "lineups.py"
Cohesion: 0.05
Nodes (27): EspnLineups, fetch(), compare(), LineupSource, _match_get(), merge_regulars(), merge_side(), _norm() (+19 more)

### Community 3 - "ratings.py"
Cohesion: 0.05
Nodes (42): EuroMatch, EuroModel, rating(), fetch_cl_history(), walk_forward(), active_teams(), _days_between(), fit_ratings() (+34 more)

### Community 4 - "footy/__init__.py"
Cohesion: 0.07
Nodes (37): analyze(), estimate_strengths(), expected_lambdas(), injury_multiplier(), LeagueContext, MatchContext, MatchReport, MatchResult (+29 more)

### Community 5 - "backtest.py"
Cohesion: 0.06
Nodes (36): _append_history(), BacktestResult, _blend_probs(), _clv(), _first(), HistMatch, _league_baseline(), load_footballdata_csv() (+28 more)

### Community 6 - "RuBooks"
Cohesion: 0.05
Nodes (25): _dump(), _line(), _load(), _pairs(), parse_factors(), parse_line(), parse_marathon(), parse_reg() (+17 more)

### Community 7 - "picks.py"
Cohesion: 0.08
Nodes (40): cmd_picks(), candidate_days(), report(), render(), cards_calibration(), day_risk(), _f(), _find_football() (+32 more)

### Community 8 - "test_accumulator.py"
Cohesion: 0.07
Nodes (33): AccaLeg, AccaSuggestion, Accumulator, _best_per_match(), best_prob_leg(), build_accumulators(), build_prob_accumulators(), collect_legs() (+25 more)

### Community 9 - "test_hockey_reg.py"
Cohesion: 0.08
Nodes (27): estimate_ot_home(), fit_to_line(), ml_home(), share_for(), _G, HockeyModel, HockeyParams, over_line() (+19 more)

### Community 10 - "typing"
Cohesion: 0.08
Nodes (29): _candidate_bets(), settle_ah(), _settle_quarter(), implied_lambdas(), loss(), _nelder_mead(), asian_handicap(), btts() (+21 more)

### Community 11 - "math"
Cohesion: 0.08
Nodes (33): _append(), blend(), blend_1x2_with_odds(), brier(), CalibPoint, evaluate_params(), grid_search(), grid_search_ratings() (+25 more)

### Community 12 - "value.py"
Cohesion: 0.07
Nodes (26): _find_value(), _blend_note(), price_edges(), _confidence(), _pct(), render(), _verdict(), edge() (+18 more)

### Community 13 - "express.py"
Cohesion: 0.08
Nodes (22): best_leg(), build(), add(), build_target(), candidate_legs(), _esc(), Express, _fair_probs() (+14 more)

### Community 14 - "test_sgp.py"
Cohesion: 0.08
Nodes (28): _parse_pick(), _prob(), render_sgp(), same_game_parlay(), SgpResult, _key_pred(), nba_sgp(), nhl_final_matrix() (+20 more)

### Community 15 - "pytest"
Cohesion: 0.10
Nodes (25): _combos(), candidates(), lines(), ru_price(), suggest(), value(), fitted_matrix(), parse_bet() (+17 more)

### Community 16 - "FootyService"
Cohesion: 0.09
Nodes (3): report_to_dict(), FootyService, test_service_final_forecast_follows_market()

### Community 17 - "sandbox.py"
Cohesion: 0.11
Nodes (19): advice(), autobet(), BetError, bets(), Catalog, put(), _eid(), _find_outcome() (+11 more)

### Community 18 - "motivation.py"
Cohesion: 0.09
Nodes (18): _dt(), enabled(), flags(), _last_game(), _leg_flags(), lines(), record(), _standings() (+10 more)

### Community 19 - "hockey_service.py"
Cohesion: 0.11
Nodes (13): _absent_line(), render(), best_book(), bet_verdict(), _esc(), _gk(), goalie_lines(), _pct() (+5 more)

### Community 20 - "cards.py"
Cohesion: 0.12
Nodes (24): _agrees_row(), header(), _hist_txt(), league(), match_card(), outcome_lines(), _move(), overview() (+16 more)

### Community 21 - "vbank.py"
Cohesion: 0.11
Nodes (24): consensus(), sharp(), adjust(), bucket(), decide(), due(), enabled(), goalies_ok() (+16 more)

### Community 22 - "context.py"
Cohesion: 0.10
Nodes (19): _dt(), game_context(), h2h(), rest_days(), _score(), standing(), _arrow(), _collect() (+11 more)

### Community 23 - "HockeyService"
Cohesion: 0.09
Nodes (13): _name(), NhlData, NhlGame, parse_games(), _period_goals(), HockeyService, _period_shares(), test_parse_games() (+5 more)

### Community 24 - "journal.py"
Cohesion: 0.13
Nodes (22): _norm_date(), book_report(), calibration(), _closing_from_csv(), _closing_from_snapshots(), connect(), _no_margin(), _outcome() (+14 more)

### Community 25 - "re"
Cohesion: 0.11
Nodes (18): CouponError, evaluate(), Leg, _line_outcome(), _num(), parse_condition(), _prop_prob(), _side_in() (+10 more)

### Community 26 - "basketball_journal.py"
Cohesion: 0.12
Nodes (18): by_market(), connect(), _key(), _novig(), outcome(), _parse(), record(), render_markets() (+10 more)

### Community 27 - "hockey_journal.py"
Cohesion: 0.14
Nodes (19): cmd_nhl_journal(), by_market(), _closing(), connect(), _key(), outcome(), _parse(), record() (+11 more)

### Community 28 - "watch.py"
Cohesion: 0.12
Nodes (18): GoalieSource, price_for(), add(), _price(), fresh_price(), _goalies(), implied(), _pair() (+10 more)

### Community 29 - "own_elo.py"
Cohesion: 0.12
Nodes (18): _date(), Elo, elo_1x2(), expected(), _g(), league_elo(), load(), _params() (+10 more)

### Community 30 - "props.py"
Cohesion: 0.11
Nodes (18): CountModel, _date(), fair_lines(), fit(), implied_mean(), league_model(), load_counts(), main_line() (+10 more)

### Community 31 - "digest.py"
Cohesion: 0.13
Nodes (17): _lbl(), _alert_rows(), best_picks(), build_today(), _esc(), _ko(), Pick, pick_candidates() (+9 more)

### Community 32 - "dashboard.py"
Cohesion: 0.11
Nodes (16): collect(), _markets(), _markets_vb(), _my_sandbox(), open_bets(), _picks(), _premium(), _safe() (+8 more)

### Community 33 - "theory.py"
Cohesion: 0.11
Nodes (17): _pct(), theory_lines(), clv(), current_streak(), _human(), kelly(), kelly_stake(), shading() (+9 more)

### Community 34 - "alerts.py"
Cohesion: 0.11
Nodes (13): Bet, _bets(), comps_from_env(), due_fixtures(), likely_single(), line_moves(), MatchView, run() (+5 more)

### Community 35 - "test_market_model.py"
Cohesion: 0.10
Nodes (16): _collect(), _merge_fair(), net_price(), odds_map(), _robust_best(), _finalize_1x2(), _pool(), test_collect_btts() (+8 more)

### Community 36 - "basketball.py"
Cohesion: 0.15
Nodes (11): _d(), NbaModel, NbaParams, no_vig(), _phi(), rest_flags(), walk_forward(), _season() (+3 more)

### Community 37 - "service.py"
Cohesion: 0.13
Nodes (16): bet_name(), item(), _ru_best(), football_items(), item(), connect(), enabled(), record_football() (+8 more)

### Community 39 - "tgbot.py"
Cohesion: 0.12
Nodes (15): _fmt_kickoff(), parse_match_text(), st_esc(), FakeProvider, _service(), test_analyze_uses_ratings_and_fuzzy_names(), test_analyze_with_confirmed_lineups(), for_match() (+7 more)

### Community 40 - "history.py"
Cohesion: 0.17
Nodes (14): cmd_download(), current_season_start(), download(), _download_new(), league(), League, local_files(), recent_seasons() (+6 more)

### Community 41 - "team_score"
Cohesion: 0.15
Nodes (14): team_score(), bet_side(), due_matches(), same(), goalie_info(), _ko(), pari_event(), price_line() (+6 more)

### Community 42 - "test_limit_lineups.py"
Cohesion: 0.13
Nodes (13): market_ok(), add_pick(), record_card(), _db(), GK, RB, Src, test_hockey_sends_when_goalies_confirmed() (+5 more)

### Community 43 - "HttpClient"
Cohesion: 0.18
Nodes (13): _cache_key(), _default_fetch(), HttpClient, HttpError, _fetcher(), test_cache_disabled_always_fetches(), test_client_error_not_retried(), test_gives_up_after_retries() (+5 more)

### Community 44 - "match_recap.py"
Cohesion: 0.14
Nodes (16): hockey_items(), _ko(), _line(), _now(), remember(), render(), _rows(), run() (+8 more)

### Community 45 - "cmd_sandbox"
Cohesion: 0.15
Nodes (13): cmd_sandbox(), App, account(), allowed(), connect(), env_ids(), grant(), leaders() (+5 more)

### Community 46 - "test_hockey_goalies_journal.py"
Cohesion: 0.15
Nodes (15): Goalie, _goalie(), _num(), parse_page(), _status(), FakeData, FakeModel, FakeOdds (+7 more)

### Community 47 - "nba.py"
Cohesion: 0.17
Nodes (15): american_to_decimal(), game_score(), _get(), _int(), NbaLine, _num(), parse_boxscore(), parse_core_odds() (+7 more)

### Community 48 - "backup.py"
Cohesion: 0.20
Nodes (11): counts(), make(), _openssl(), prune(), render(), run(), verify(), _db() (+3 more)

### Community 49 - "EventOdds"
Cohesion: 0.12
Nodes (11): Availability, Absence, _play(), EventOdds, test_service_includes_alternate_lines(), events(), predict(), test_service_lineup_shift_and_picks() (+3 more)

### Community 50 - "roles.py"
Cohesion: 0.13
Nodes (13): _roles(), adjust_prob(), apply_to_view(), learn_roles(), load(), reset_cache(), role_mark(), slot_of() (+5 more)

### Community 51 - ".analyze"
Cohesion: 0.15
Nodes (10): _blocked_segments(), _seg_blocked(), conf_of(), group_of(), _bucket(), attach(), cheap_total(), pari_shading() (+2 more)

### Community 52 - "clubelo.py"
Cohesion: 0.14
Nodes (7): ClubElo, expected_score(), parse(), parse_links(), probs_1x2(), test_parse_country_and_fallback_club_page(), test_probs_follow_elo_gap()

### Community 53 - "Coupon"
Cohesion: 0.15
Nodes (9): Coupon, Priced, _prod(), render(), split_advice(), _verdict(), pct(), test_split_advice() (+1 more)

### Community 54 - "min_price"
Cohesion: 0.16
Nodes (13): combo_lines(), _esc(), format_text(), _half(), lineup_lines(), min_price_lines(), _p_team_over(), flag() (+5 more)

### Community 55 - "test_teams_odds.py"
Cohesion: 0.12
Nodes (13): sport_key(), match_pair(), normalize(), similarity(), _similarity_above(), test_ambiguous_prefix_is_rejected(), test_best_match_does_not_confuse_manchester_clubs(), test_missing_key_raises() (+5 more)

### Community 56 - "SnapStore"
Cohesion: 0.18
Nodes (5): _core(), _implied(), scan(), SnapStore, test_snapstore_keeps_first_and_dedups()

### Community 57 - "test_alerts.py"
Cohesion: 0.21
Nodes (12): analyze_view(), render_view(), _d(), Svc, test_btts_bet_and_credit_guard(), analyze_fixture(), test_line_move_warning(), test_model_against_line_blocks_pick_and_warns() (+4 more)

### Community 58 - "card_picks"
Cohesion: 0.12
Nodes (11): card_picks(), cheap(), price(), combo_favors(), _combos_all(), favors(), hist_prob(), rotated() (+3 more)

### Community 59 - "poisson.py"
Cohesion: 0.16
Nodes (10): score(), _dc_tau(), expected_goals(), poisson_pmf(), score_matrix(), test_dixon_coles_boosts_draws(), test_expected_goals_recovered(), test_poisson_pmf_sums_to_one() (+2 more)

### Community 60 - "OddsApiProvider"
Cohesion: 0.16
Nodes (5): OddsApiProvider, test_odds_keys_rotate_on_401(), test_live_events_are_dropped(), test_provider_events_with_fake_http(), fake_fetch()

### Community 61 - "NbaGame"
Cohesion: 0.25
Nodes (5): BasketballService, BView, NbaGame, HBet, test_rest_flags_back_to_back()

### Community 62 - "fpl.py"
Cohesion: 0.19
Nodes (5): Absence, FplInjuries, summary(), client_from_env(), test_absences_and_multiplier()

### Community 63 - "test_combos.py"
Cohesion: 0.15
Nodes (12): parse_marathon_combos(), _line_outcome(), _reg_score(), settle_football(), settle_us(), side(), test_combo_codes_settle(), test_hockey_combo_settle() (+4 more)

### Community 64 - "miniapp.py"
Cohesion: 0.18
Nodes (7): check_init_data(), _name(), fixture_dict(), make_handler(), do_GET(), _json(), _send()

### Community 65 - "review.py"
Cohesion: 0.22
Nodes (11): blocked(), get_bankroll(), is_blocked(), _ret(), run(), _save_blocked(), _seg_name(), _settled() (+3 more)

### Community 67 - "weights.py"
Cohesion: 0.23
Nodes (12): cmd_weights(), current(), fit(), logloss(), _mix(), render(), _rows(), save() (+4 more)

### Community 68 - "os"
Cohesion: 0.18
Nodes (6): download(), load(), local_files(), season_path(), XgMatch, test_understat_load_and_fit()

### Community 69 - "Results"
Cohesion: 0.22
Nodes (4): _read(), Results, _write(), test_espn_soccer_fallback()

### Community 70 - "test_journal.py"
Cohesion: 0.16
Nodes (9): render_books(), render_report(), report(), FakeProv, FakeService, test_best_book(), test_book_prices_and_report(), test_record_update_report() (+1 more)

### Community 71 - "test_sandbox.py"
Cohesion: 0.17
Nodes (10): lab_report(), _ev(), _init_data(), Res, test_advice_maps_archive_picks_to_line(), test_autobet_mirrors_bot_value_pick(), test_catalog_filters_our_leagues(), test_init_data_signature() (+2 more)

### Community 72 - "moneypuck.py"
Cohesion: 0.21
Nodes (4): MoneyPuck, _norm(), season_of(), test_moneypuck_gsax()

### Community 73 - "connect"
Cohesion: 0.25
Nodes (12): connect(), premium_state(), state(), _cand(), _pcand(), test_bank_settles_through_archive(), test_learning_shrinks_overconfident_segment(), test_premium_picks_double_from_high_prob_legs() (+4 more)

### Community 74 - "test_props.py"
Cohesion: 0.23
Nodes (8): _dutch(), market_rows(), market_verdict(), test_paper_records_once_per_match_and_grades(), _d(), test_combo_lines_win_plus_totals(), test_market_rows_skip_integer_lines_and_use_model_without_line(), test_verdict_and_text_focus_on_markets()

### Community 75 - "tune.py"
Cohesion: 0.20
Nodes (9): _csvs(), _ll(), _load(), params(), render(), tune_all(), tune_league(), holdout() (+1 more)

### Community 76 - "test_review.py"
Cohesion: 0.22
Nodes (10): calibration(), explain(), segments(), set_bankroll(), _db(), _settle(), test_explain_kinds(), test_pushes_left_out_of_calibration() (+2 more)

### Community 77 - "markets"
Cohesion: 0.18
Nodes (9): _lines(), main_odds(), markets(), add(), totals(), outcome(), _p(), public() (+1 more)

### Community 78 - "Fixture"
Cohesion: 0.21
Nodes (8): Fixture, _analysis(), test_best_picks_requires_agreement_and_price(), test_full_run_saves_and_reports_next_day(), analyze_fixture(), upcoming(), test_morning_run_without_odds_does_not_analyze(), test_results_text_none_without_digest()

### Community 80 - "HView"
Cohesion: 0.20
Nodes (4): played_on(), HView, test_bot_nhl_flow(), analyze()

### Community 81 - "settle"
Cohesion: 0.22
Nodes (3): _due(), MemoResults, settle()

### Community 82 - "test_miniapp.py"
Cohesion: 0.25
Nodes (7): _get(), _post(), server(), run(), test_dev_mode_allows_localhost_without_initdata(), test_dev_mode_off_requires_telegram_auth(), test_dev_mode_places_bet()

### Community 83 - "RB"
Cohesion: 0.27
Nodes (3): CountingRB, env(), RB

### Community 84 - "make_handler"
Cohesion: 0.42
Nodes (8): make_handler(), _dev_user(), do_GET(), do_POST(), _handle(), _json(), _page(), _send()

### Community 85 - "form.py"
Cohesion: 0.36
Nodes (3): _date(), _index(), team_form()

### Community 87 - "picks_clv"
Cohesion: 0.29
Nodes (3): settle(), _close_prob(), picks_clv()

## Knowledge Gaps
- **1 isolated node(s):** `FOOTY_CL_ONLY`
  These have ≤1 connection - possible missing edges. (Counts symbols only; 779 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **19 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `FootyService` connect `FootyService` to `cli.py`, `tips_service.py`, `lineups.py`, `miniapp.py`, `footy/__init__.py`, `service.py`, `RuBooks`, `Bot`, `history.py`, `tgbot.py`, `test_market_model.py`, `_TTLCache`, `clubelo.py`, `SnapStore`, `basketball_journal.py`, `hockey_journal.py`, `OddsApiProvider`, `fpl.py`?**
  _High betweenness centrality (0.027) - this node is a cross-community bridge._
- **Are the 11 inferred relationships involving `FootyService` (e.g. with `LeagueContext` and `MatchContext`) actually correct?**
  _`FootyService` has 11 INFERRED edges - model-reasoned connections that need verification._
- **What connects `FOOTY_CL_ONLY` to the rest of the system?**
  _1 weakly-connected nodes found - possible missing edges._
- **Should `cli.py` be split into smaller, more focused modules?**
  _Cohesion score 0.05131313131313131 - nodes in this community are weakly interconnected._
- **Why does `RuBooks` connect `RuBooks` to `cli.py`, `service.py`, `FootyService`, `sandbox.py`, `hockey_service.py`, `.analyze`?**
  _High betweenness centrality (0.027) - this node is a cross-community bridge._
- **Are the 2 inferred relationships involving `ru()` (e.g. with `.analyze()` and `record_us()`) actually correct?**
  _`ru()` has 2 INFERRED edges - model-reasoned connections that need verification._
- **Should `tips_service.py` be split into smaller, more focused modules?**
  _Cohesion score 0.053069420539300055 - nodes in this community are weakly interconnected._