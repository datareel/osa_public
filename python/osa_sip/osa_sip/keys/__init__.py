# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

"""OSA's encrypted key store (the dev twin of osa_prod cpp/osa_keys, itself a port of OOA's keys; 12/10/2026): EPDB
through epdb_auth_tool (keystore), the database password from a KMS, a vault or a command (unlock), where every key
and broker session token comes from (key_source), and `python3 -m osa_sip.keys` (the twin of `osa_keystore`). No key
or session token is ever kept in a plain text file; this public source accepts no live trading key.
"""
