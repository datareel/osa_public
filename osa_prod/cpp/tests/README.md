# cpp/tests

The engine's C++ and shell tests (ctest). The build turns them on by itself when this folder exists
(OSA_BUILD_TESTS). Build and run them, from inside osa_prod/, in the git-ignored cpp/build/ folder:

    cmake -S cpp -B cpp/build && cmake --build cpp/build -j4 && ctest --test-dir cpp/build -j6

Every test writes only under cpp/build/ or a temp folder: none reads real data, starts a service, or touches
cron or tmux. Fixtures are synthetic only; nothing here is a recorded market day, real news, a real e-mail,
a ledger or replay data.

## Golden ctests

`golden_<fixture>` runs `run_golden.sh`: the engine on a synthetic fixture set in the repository root's tests/fixtures/<fixture>
(its make_goldens.sh, in a temp copy of the repo) and a both-ways compare with that fixture's expected/ files.

## Tests left out

| test | why |
|---|---|
| test_replay | every case replays a real recorded day |
| test_news_calendar.sh | recorded calendar answers; golden_news_calendar_2026-11 covers the job |
| test_news_feed.sh, news_feed_cases.sh | a byte compare with a real feed output; golden_news_* cover the feed |
| test_lists_cli.sh | real recorded list days; golden_lists_synth covers the CLI |
| test_hold_symbols_cli.sh | a real recorded TAM day (hold_2026-12-14) and market history day |
| test_takeover_sip_plan.sh, test_takeover_auto_undo.sh, test_takeover_feed_test.sh | the takeover scripts are not shipped |
| test_pre_commit_hook.sh | the git hooks are not shipped |
| test_public_docs.sh, test_public_docs_self.sh, test_no_feeds.sh, test_fixtures_private.sh | the Python guards in python/tests/guards do these checks |
| webull_mock_bridge.py, test_webull_watchlist_bridge.sh | the Webull SDK bridge is not shipped (Webull is not in the broker conformance list) |
| test_standby.sh, test_witness_sync.sh | the standby node and witness scripts are not shipped (docs only) |
| test_old_features.sh, test_old_features_self.sh | they compare with the first version's recorded output |
| test_install.sh, test_release_gate.sh, test_osa_cron_lines.sh | the production install, release gate and crontab scripts are not shipped |

## Cases kept as empty stubs

A case below has an empty body and a one-line comment that names the reason.

### It runs a private core's own settings, which this tree ships as a stub

- test_extended_hours.cpp: extended_regular_position_sold_at_1555
- test_extended_hours.cpp: extended_post_position_stop_watched_next_bar_open
- test_extended_hours.cpp: extended_post_gap_fills_next_open
- test_extended_hours.cpp: extended_post_trigger_then_flatten
- test_extended_hours.cpp: extended_pre_stop_watched_next_bar_open
- test_extended_hours.cpp: extended_post_position_flattened_at_1955
- test_extended_hours.cpp: extended_pre_position_stop_carries_into_regular
- test_golden.cpp: golden_private_rules_missed_entry_refused
- test_golden.cpp: golden_stop_rests_past_the_close
- test_hold.cpp: shipped_tam_cores_use_the_10_pct_disaster_stop
- test_hold.cpp: manual_buy_refused_without_manual_buys
- test_hold_memory.cpp: settings_accept_memory_on_hold_cores
- test_hold_memory.cpp: seed_from_hold_ledger_fixture
- test_switches.cpp: price_qty_tiers_on_vs_off_in_a_day
- test_switches.cpp: max_limit_drift_on_vs_off_in_a_day
- test_switches.cpp: switch_change_applies_on_the_next_cycle
- test_risk.cpp: early_close_no_entry_after_the_flatten
- test_golden.cpp: golden_below_stop_row_refused

### It reads a real-data fixture, which this tree does not ship

- test_ai_memory_oodb.cpp: a286_owner_edits_the_notes_of_a_live_memory_copy
- test_fam_calc.cpp: golden_identities_from_the_sec_ticker_map
- test_fam_calc.cpp: ai_hand_checked_ttm
- test_fam_calc.cpp: golden_ant_new_listing
- test_fam_calc.cpp: golden_mara_burning_cash_stays_at_risk
- test_fam_calc.cpp: golden_ai_funded_watch
- test_fam_calc.cpp: vendor_ratios_never_reach_osa_values
- test_fam_calc.cpp: loss_makes_pe_and_peg_na_not_zero
- test_fam_calc.cpp: no_growth_percent_from_a_loss
- test_fam_calc.cpp: the_profile_score_drives_the_plans
- test_fam_calc.cpp: report_osa_page
- test_fam_calc.cpp: report_public_copies
- test_fam_fund.cpp: hold_features_default_byte_equal
- test_fam_fund.cpp: hold_features_min_coverage_byte_equal
- test_fam_fund.cpp: hold_features_include_etfs_byte_equal
- test_fam_fund.cpp: hold_features_no_split_calendar_byte_equal
- test_fam_fund.cpp: toxic_split_history_counts
- test_fam_fund.cpp: profile_from_finviz_row_and_alpaca_split
- test_fam_fund.cpp: edgar_profile_and_statements
- test_fam_fund.cpp: key_fill_only_missing_groups
- test_fam_fund.cpp: real_cache_entries_rescore_field_equal
- test_fam_fund.cpp: cycle_paid_primary_writes_the_cache
- test_fam_fund.cpp: cycle_free_fallback_is_a_fail
- test_fam_fund.cpp: cycle_paid_partial_goes_to_the_backup_per_company_and_is_a_fail
- test_fam_fund.cpp: cycle_held_while_old_osa_owns_the_feeds
- test_feed_probe.cpp: finviz_probe_is_the_screener_jobs_request_and_parser
- test_fetchers.cpp: yahoo_gate_paces_caps_stops_and_fills_the_crumb
- test_fetchers.cpp: yahoo_parsers
- test_fetchers.cpp: bars_fall_back_to_yfinance_and_the_quotes_chain_fails
- test_fetchers.cpp: screener_finviz_tables_as_old_osa_saves_them
- test_fetchers.cpp: screener_backups_only_when_finviz_fails
- test_fetchers.cpp: a440_the_screener_falls_back_to_the_alpaca_snapshots
- test_fetchers.cpp: fundamentals_profile_and_inputs
- test_fetchers.cpp: gainers_scan_alpaca_then_yahoo
- test_fetchers.cpp: snapshots_alpaca_then_yahoo_and_boats_paid_only
- test_fetchers.cpp: snapshots_keep_the_newest_files
- test_golden.cpp: golden_private_rules_stop_cash_sizing_and_flatten
- test_hold.cpp: golden_old_osa_tam_day
- test_hold_data.cpp: plan_book_round_trips_byte_for_byte
- test_hold_data.cpp: a433_a_split_puts_a_recorded_plan_at_the_new_scale
- test_hold_data_parity.cpp: fam_full_run_uses_the_days_hot_freeze
- test_hold_data_parity.cpp: fam_dev_core_full_run_book_and_top10_csv_byte_equal
- test_hold_data_parity.cpp: tam_full_run_rows_and_issued_plans_field_equal
- test_hold_data_parity.cpp: tam_full_run_uses_its_periods_hot_freeze
- test_hold_data_parity.cpp: tam_run_with_a_stock_without_bars_still_exits_2
- test_hold_data_parity.cpp: tam_follow_contract_files_byte_equal
- test_ledger_export.cpp: public_day_reads_the_same_in_ott_compare_and_the_baseline
- test_ledger_export.cpp: short_bias_day_goes_to_the_short_ledger
- test_ledger_export.cpp: open_momentum_day
- test_lists.cpp: etf_list_parity_2026_12_14
- test_lists.cpp: a438_the_premium_universe_is_osas_newest_finished_run
- test_lists.cpp: premium_list_parity_2026_12_14
- test_lists.cpp: asset_names_parity_2026_12_14
- test_lists.cpp: build_premium_and_etf_from_recorded_bars
- test_lists.cpp: no_inputs_no_fetch_is_a_refusal_not_a_file
- test_lists.cpp: asset_names_fallback_merges_the_day_cache_over_the_last_file
- test_lists.cpp: daily_bars_fetch_pages_retries_and_failures
- test_lists.cpp: config_is_typed
- test_lists_night.cpp: night_list_parity_2026_12_14_2230
- test_lists_night.cpp: night_list_one_entry_drops_add_price
- test_lists_picks.cpp: picks_fold_parity_2026_12_14
- test_lists_picks.cpp: picks_finviz_feed_parity_2026_12_18
- test_lists_picks.cpp: picks_hot_pick_line_as_old_osa_wrote_it
- test_manager.cpp: a258_replay_of_12_21_and_12_22_enters_none_of_the_9_rows_off_the_list
- test_manager.cpp: a285_the_live_day_of_12_23_with_the_new_rules
- test_manager.cpp: pin_keeps_short_positions_short_bias_12_23
- test_manager.cpp: a285_replay_more_days_when_asked
- test_market.cpp: a433_splits_job_writes_the_file_and_keeps_it_on_a_failure
- test_market_parity.cpp: feed_prior_day_minutes_byte_equal
- test_market_parity.cpp: feed_today_poll_end_to_end
- test_market_parity.cpp: feed_adds_hold_symbols_caches_for_candidates
- test_market_parity.cpp: feed_daily_lines_byte_equal
- test_market_parity.cpp: hold_history_bars_latest_byte_equal
- test_market_parity.cpp: quotes_day_file_byte_equal
- test_market_parity.cpp: info_table_body_kept_as_is
- test_market_parity.cpp: sip_cache_mtf_htf_byte_equal
- test_market_parity.cpp: osa_market_export_dump_byte_equal
- test_market_source.cpp: fixture_source_reads_a_recorded_day
- test_market_source.cpp: missing_inputs_give_nothing_and_no_fallback
- test_news_hot.cpp: trigger_picks_as_old_osa_made_them_2026_12_18
- test_news_hot.cpp: gap_plan_picks_as_old_osa_made_them
- test_news_hot.cpp: news_hot_list_picks_follow_the_wake_rules
- test_options_lean.cpp: reader_gives_ratio_flags_short_interest_and_lean
- test_options_lean.cpp: missing_stale_torn_or_other_files_give_an_absent_lean
- test_options_lean.cpp: filter_refuses_only_entries_against_a_present_lean
- test_options_lean.cpp: reads_are_kept_and_a_restart_answers_the_same
- test_options_lean.cpp: ai_context_shows_the_lean_per_candidate
- test_rate_limit.cpp: sip_gather_exports_wait_out_a_block_and_succeed
- test_sip_charts.cpp: recorded_run_charts_match_old_osa
- test_sip_gather.cpp: screens_byte_equal_old_osa_2026_12_08
- test_sip_gather.cpp: no_finviz_answer_the_yahoo_gainers_and_the_saved_tables
- test_sip_gather.cpp: inputs_equal_old_osa_2026_12_14
- test_sip_gather.cpp: news_first_seen_after_now_is_not_seen
- test_sip_gather.cpp: driver_runs_pruned_only_after_archiving
- test_sip_pages.cpp: pre_market_top10_page_matches_old_osa
- test_sip_pages.cpp: day_top10_page_matches_old_osa
- test_sip_pages.cpp: after_hours_top10_page_matches_old_osa
- test_sip_pages.cpp: overnight_top10_page_matches_old_osa
- test_sip_pages.cpp: gainers_pages_match_old_osa
- test_sip_pages.cpp: report_page_from_published_lists_matches_old_osa
- test_sip_pages.cpp: run_pages_match_old_osa_for_a_recorded_run
- test_sip_pages.cpp: a226_run_writes_derived_copies_without_vendor_values
- test_sip_pages.cpp: one_entry_rows_rewrite_only_the_add
- test_sip_pages.cpp: session_scores_cover_all_four_sessions
- test_sip_pages.cpp: summary_timelines_match_old_osas_charts
- test_sip_pages.cpp: render_published_writes_the_page_set
- test_sip_plan.cpp: plan_parity_private_rules_post_20261214
- test_sip_plan.cpp: plan_and_short_list_parity_short_bias_post_20261214
- test_sip_plan.cpp: run_is_repeatable_byte_for_byte
- test_sip_plan.cpp: one_run_writes_its_files_within_300_s
- test_sip_plan.cpp: osa_runs_apply_no_corrections_unless_a_replay_names_the_file
- test_sip_plan.cpp: alpaca_gainers_parity_20261214
- test_sip_plan.cpp: sip_plan_settings_file_is_typed
- test_sip_plan.cpp: one_entry_files_drop_the_scale_in_columns
- test_sip_plan.cpp: apply_plan_settings_sets_the_run_option
- test_sip_validation.cpp: pages_match_old_osa_byte_for_byte
- test_sip_validation.cpp: public_copy_follows_the_site_rules
- test_sip_validation.cpp: recorded_day_against_old_osa
- test_site_export.cpp: replay_marked_days_are_never_published
- test_site_export.cpp: export_has_every_key_the_site_reads
- test_site_export.cpp: trader_page_for_the_production_core_matches_old_osa_structure
- test_site_export.cpp: trader_report_writes_every_old_osa_file_field_equal
- test_site_export.cpp: trader_report_job_is_in_the_repo_job_list
- test_site_export.cpp: carried_positions_scored_as_the_traders_summary
- test_site_export.cpp: zero_trade_is_neither_win_nor_loss
- test_site_export.cpp: hold_rows_from_the_production_hold_cores_match_old_osa
- test_site_export.cpp: hold_rows_follow_the_production_core_and_fail_closed
- test_site_export.cpp: ai_hold_rows_under_the_ai_code_name_only_with_show_ai
- test_site_export.cpp: ai_hold_rows_fail_closed
- test_site_export.cpp: a492_a_trade_after_an_early_close_is_after_hours
- test_tam_pages.cpp: tam_pages_ticker_reports_match_old_osa
- test_tam_pages.cpp: tam_pages_public_copy_and_derived_gamma_chart
- test_tam_pages.cpp: tam_pages_summary_page_matches_old_osa
- test_tam_pages.cpp: tam_pages_without_charts
- test_tam_pages.cpp: tam_pages_every_tam_card_links_both_reports
- test_tam_pages.cpp: tam_gamma_thin_chain_beem_golden
- test_tam_pages.cpp: tam_watch_list_pages_golden
- test_tam_report.cpp: tam_report_parity_with_old_osa
- test_tam_report.cpp: tam_report_watchlists_and_extra_tickers
- test_trade_report.cpp: carried_positions_and_zero_trades
- test_trade_report.cpp: cash_flows_deposit_on_the_live_public_core
- test_market_parity.cpp: a436_bars_that_could_not_be_written_come_again
- test_market_parity.cpp: feed_restart_asks_for_todays_minutes_first
- test_market_parity.cpp: feed_adds_day_core_symbols
- test_market_parity.cpp: feed_adds_the_ai_group_managers_symbols
- test_news_hot.cpp: a257_gap_plan_catalyst_on_the_osa_store
- test_sip_gather.cpp: a257_osa_store_news_reaches_the_gather
- test_sip_gather.cpp: a257_about_by_text_matches_old_osa_subjects
- test_manager.cpp: manager_live_path_equals_the_recorded_day

### It names AI model words, which this tree does not carry

- test_site_export.cpp: ticker_and_company_names_are_stock_data_not_ai_names

### The watch list job and the takeover script are not shipped

- test_webull_watchlist.cpp: job_disabled_and_not_in_the_feed_test
