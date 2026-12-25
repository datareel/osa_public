# osa: the Python code base

The Python code base of OSA, for developers: the package `osa` (this folder's `osa/`) and its tests (`tests/`).
It reads the shared `cores/` and `etc/` files and the synthetic fixtures in `tests/fixtures/` at the top of the
source tree, so run it from a checkout of the whole tree.

From the top of the source tree:

    python3 -m unittest discover -s python/tests -t python      # every Python test and the guards
    python3 -m osa.cli.osa_cli help           # the osa command, from source
    pip install -e ./python                                     # or install it: the commands osa and osa_services

The commands keep the names `osa` and `osa_services`, the same as the C++ programs. See the manual in `docs/`
(`docs/getting_started.md`).
