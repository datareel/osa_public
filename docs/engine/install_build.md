# Install and build

How to build the C++ code base (`osa_prod/`) and run its test suite: the system packages, the CMake build, the
programs it makes and the one test gate before any install.

Python twin: [Getting started](../getting_started.md)

## System packages

| Package | Why | Required |
|---|---|---|
| a C++17 compiler (GCC or Clang) | the whole engine | yes |
| CMake 3.16 or newer, make or ninja | the build | yes |
| pkg-config | finds the libraries below | yes |
| OpenSSL 1.1.1 or newer (libcrypto) | SHA-256 for the audit trail, the record database | yes |
| libcurl | the news and market fetchers, the brokers' HTTPS transport | yes |
| expat | the news feeds (XML) | yes |
| PCRE2 (8-bit) | the news rating rules | yes |
| cairo and pango (pangocairo) | the SIP charts and timelines | yes |
| a static wxWidgets 3.3 build | the windows | no: without it the windows are skipped and everything else builds |
| Python 3 | the broker bridge of one broker API, and some test helpers | only for that bridge and its tests |
| git | the build stamp of the test gate | recommended |
| DejaVu fonts (or another sans font) | chart text | recommended |

On an RPM system that is `gcc-c++ cmake pkgconf openssl-devel libcurl-devel expat-devel pcre2-devel cairo-devel
pango-devel`; on a Debian-style system `g++ cmake pkg-config libssl-dev libcurl4-openssl-dev libexpat1-dev
libpcre2-dev libcairo2-dev libpango1.0-dev`.

The record database (the DataReel object database) and the header-only third-party code are vendored under
`cpp/3plibs/`; nothing else is downloaded by the build.

## Build

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
    nice -n 10 cmake --build cpp/build -j4
    ctest --test-dir cpp/build --output-on-failure -j4

or, all three in one step:

    automate/osa_build.sh              # configure (the first time), build, test
    automate/osa_build.sh --no-test    # build only

The programs go to `cpp/bin/` (`cpp/build/` and `cpp/bin/` are git-ignored). `automate/osa_build.sh` does the same three steps. For the windows, point the build at a static wxWidgets build:

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release -DOSA_WX_CONFIG=/path/to/wx-config

The CMake output says which window programs it will build, or that they are skipped.

## The test gate

The whole CTest suite must pass before any install, and before any commit that changes code. Every run of the
build script writes `cpp/build/ctest_stamp.txt`: the git tree it tested and pass or fail. In production a
pre-commit hook (`automate/hooks/pre-commit`, installed by `automate/install_hooks.sh`) lets a commit that touches
`cpp/` through only when that stamp names the staged tree and says pass; neither file is in the public tree. The suite itself: [Testing](testing.md).

## Programs

| Program | What it is |
|---|---|
| `osa` | the command line and the manager |
| `osa_services` | the data services |
| `osa_market` | the bar reader other programs run by name |
| `osa_learn` | the learning database |
| `osa_cockpit`, `osa_sip`, `osa_news`, `osa_manual_trade`, `osa_launcher` | the windows (optional) |

## First commands

None of these trades or fetches anything:

    cpp/bin/osa check ../cores/public/core.json     # load a core file through the loader
    cpp/bin/osa cores ..                            # every core under ../cores, and the production core
    cpp/bin/osa replay --core ../cores/public/core.json --fixture <fixture folder> --day <day>
    cpp/bin/osa ready --print                       # the readiness check, writing nothing
    cpp/bin/osa help                                # every command
    cpp/bin/osa_services help

## Build once, copy the binaries

On a set of servers, build and test on one machine and copy `cpp/bin/` to the others with the same checkout of the
source, then compare checksums (for example `sha256sum cpp/bin/*`) on both ends. Each server then runs the same
tested binaries. See [Deployment](deployment.md).
