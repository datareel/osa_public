# Developer workflow

How to work on the Python code base (osa_public, the `python/osa/` package): set it up, run the tests, make a change, check it against a built
engine, and move the change between the Python code and the C++ code base (osa_prod). The engine is the reference.

Production engine: [Testing](engine/testing.md)

## Set up

```sh
cd osa_public                                  # the source tree
python3 --version                              # 3.10 or later
export OSA_PUBLIC_DATA=/path/to/a/new/empty/folder
PYTHONPATH=python python3 -m osa.cli.osa_cli help
```

Nothing else is needed: the twin uses the standard library only. `pip install ./python` adds the `osa` and `osa_services`
programs to the path (`pip install -e ./python` for an editable install); running from the source tree with
`PYTHONPATH=python python3 -m` works the same. The source is `python/osa/` and the tests `python/tests/`. The program names stay `osa` and `osa_services`, the same as the C++ programs, so every command, job and doc reads the same on both code bases. See
[Getting started](getting_started.md) for every environment variable.

## Run the tests and guards

```sh
python3 -m unittest discover -s python/tests -t python           # the whole suite: the gate before any commit
python3 -m unittest discover -s python/tests/guards -t python    # the guards only (fast)
PYTHONPATH=python python3 -m unittest tests.test_sip_plan              # one file while you work
```

The guards keep the tree publishable: no private names, hosts, keys or home paths, no network module outside `python/osa/data/feeds/`, synthetic
fixtures only, and an HTML manual that matches the Markdown. A maintainer can keep a list of extra private terms in
`python/tests/guards/private_terms.local`, which git ignores; the guards read it when it is there. See [Testing](testing.md).

## Make a change

1. Read the module and its test first. Each package's docstring says what part of the engine it covers.
2. Write the test for the new behaviour: a unit test for a rule, or a new case in a fixture for a data service.
3. Change the code. Keep to the standard library, write only through `osa.core.json_io` (it refuses any path
   outside the data folder), and keep prices as integers in 1/10000 dollar.
4. Run the file's tests, then the whole suite.
5. If you changed a page in `docs/`, rebuild the manual: `python3 tools/docs/build_docs.py`.
6. Commit with a message that says what changed and why.

A change that only touches the Python code must leave every parity test green. If a parity test fails, the Python
code no longer does what the engine does: fix the code, not the expected files.

## Check parity against a built engine

The expected files of every data fixture come from the engine. To check them, or to make them again after the engine
changed, you need a built copy of the C++ code base ([Install and build](engine/install_build.md)). Each fixture's
`make_goldens.sh` runs the engine read-only on the fixture's inputs, with every folder in a new temporary folder, and
writes the engine's output into `expected/`. It keeps the engine's own exit code.

```sh
SIP_ENGINE=/path/to/built/osa_services sh tests/fixtures/sip_synth/make_goldens.sh
git status tests/fixtures/sip_synth        # nothing changed: the checked-in goldens are the engine's
PYTHONPATH=python python3 -m unittest tests.test_sip_plan    # the twin still matches
```

The variable that names the engine program differs by fixture: the table is in
[Getting started](getting_started.md#make-goldens-from-a-reference-build).

## Moving a change between the two code bases

The engine stays the reference: expected files are only ever made by running the engine.

**From Python to C++.** Use the Python code to try a rule change quickly and to write its test cases. Then:

1. Make the same change in the C++ code base, with its own tests ([Testing](engine/testing.md)).
2. Build the engine and run each affected fixture's `make_goldens.sh`.
3. Run the Python suite. The parity tests must pass with the new goldens; if they do not, the two changes differ.
4. Commit the Python change and the new goldens together.

**From C++ to Python.** When the engine changes first:

1. Read the engine's change and its tests.
2. Run the affected `make_goldens.sh` scripts against the new build. The Python parity tests now fail where the
   behaviour moved.
3. Port the change until they pass, and add unit tests for any rule without a fixture.

Never edit an expected file by hand, and never make goldens from the Python code.

## Keeping up with the production repository

The production engine is developed in its own private repository, and this source tree follows its main branch.
A sync takes every change on that branch since the last sync and carries it over, scrubbed, into both code bases.

1. List what changed. `tools/sync/prod_diff.py` reads a checkout of the production repository and changes nothing in
   it:

       python3 tools/sync/prod_diff.py /path/to/production/checkout             # since the last sync
       python3 tools/sync/prod_diff.py /path/to/production/checkout --since COMMIT   # the first time

   It prints the new commits, every changed file sorted into what the sync does with it (`cpp`, `automate`: copy
   the content after reading and scrubbing it, into `osa_prod/cpp/` and `osa_prod/automate/`; each such line shows
   its target, as in `M cpp/src/x.cpp -> osa_prod/cpp/src/x.cpp`; `fixture`: replace with a synthetic fixture, never copy;
   `python twin`: port the change to the Python package with its parity tests; `config`: the shared `etc/` and
   `cores/` files, private cores and prompts stay stubs; `docs`: follow the behaviour change in this manual;
   `takeover`: documentation only; `left out`: never copied), then the private-detail scan of every changed file,
   so the scrub work is known before anything is copied.
2. Carry each change over: the production tree's `cpp/` goes to `osa_prod/cpp/` and its `automate/` to
   `osa_prod/automate/`, and `osa_prod/COPY_REVISION` takes the commit copied; port into `python/osa/` with its tests and goldens, update
   the pages. Copy content only, never history.
3. Build and test both: from inside `osa_prod/`, `cmake --build cpp/build` and `ctest --test-dir cpp/build`; then
   `python3 -m unittest discover -s python/tests -t python` from the repository root (the guards included).
4. Commit, then record the synced commit: `python3 tools/sync/prod_diff.py /path/to/production/checkout --mark`.
   The last synced commit is kept in `tools/sync/last_synced.local`, which git ignores.

Where each part of the production tree goes here:

| Production tree | This tree |
|---|---|
| `cpp/` (sources, tests, prompts, vendored libraries) | `osa_prod/cpp/` |
| `automate/` (the engine's scripts; not the repository hooks) | `osa_prod/automate/` |
| the commit copied | `osa_prod/COPY_REVISION` |
| `cpp/tests/fixtures/` | never copied: synthetic fixtures in `tests/fixtures/` |
| `etc/`, `cores/` | `etc/`, `cores/` at the root, shared with the Python code base |
| `python/` (the private broker bridge) | never copied |
