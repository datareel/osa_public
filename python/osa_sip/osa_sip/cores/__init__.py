# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP cores: a core is a named SIP model - its stage code, its settings, its own data folder and its own
regression. Today's model is the core 'public'. One core in the registry holds the production role: it runs
on today's paths (the main $OSA_DATA) and only it can reach live mode. Every other core is a dev core with its
own data root under DEV's data root, $OSA_DEV_DATA/cores/<name>/ (12/04/2026: never production's cores/).

  registry.py   $OSA_DEV_DATA/cores/registry.json and cores/<name>/core.json: resolve a core name to its manifest
                and data root, the environment a dev core runs in, the live gate and promotion
                (standard library only: the managers import it on the system python3)
  base.py       the Core class, one method per stage of the SIP model and the SIP trader
  public.py     Public, today's model: every method calls today's function unchanged

This package imports nothing heavy: base.py and public.py (pandas) are imported only where they are used.
"""
