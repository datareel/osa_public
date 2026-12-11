#!/bin/bash
#
# drtrade_node_gate_single.sh - the node gate of a single-server OSA install (automate/setup/osa_setup.sh installs it
# as automate/drtrade_node_gate.sh when the checkout has none). Every crontab line starts with the gate
# ("${DRTRADE_GATE} JOB || exit 0; ..."); on one server every job may always run, so it always answers yes.
# A two-node cluster (a primary and a standby that takes over) needs the production gate instead: it asks the cluster
# manager which node is active, so the jobs never run on both. DRTRADE_NODE_GATE=off is accepted (always yes).
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

exit 0
