#!/bin/bash
# run_osa_std_key_learn_ingest_tests.sh [WORK] - the runner-learning database (osa_learn_ingest, read by osa_learn_db.h's
# Reader) on the standard index key (cpp/osa_ingest/osa_std_key.h): see automate/tests/std_key/jsonl_store_test.sh
# (STD_KEY_FIXTURES, OLD_BIN)

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

exec "$(dirname "${BASH_SOURCE[0]}")/std_key/jsonl_store_test.sh" learn "$@"
