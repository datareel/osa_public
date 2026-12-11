# Releasing osa_public

How a tagged osa_public source release is made. OSA is released as **source code only** (GPL-3.0-or-later with the
terms in NOTICE): no binaries, wheels, RPMs or installers are published. Nothing here tags, pushes or uploads by
itself; the owner does each of those steps.

## Checks (all must pass on the release commit)

    automate/osa_prod_staging_sync.sh --check-tree .      # private names and leak patterns in every tracked file
    automate/tests/run_osa_prod_staging_sync_tests.sh     # the copy tool itself
    cd python/osa_sip && python3 -m unittest discover -s tests     # and the other packages (docs/BUILDING.md section 4)

The safeguards ([safeguards.md](safeguards.md)) must hold on the release commit:

    python3 -m unittest tests.test_live_switch           # in python/osa_sip: live off by default, the confirm, throttles, halt, the logs
    automate/tests/run_osa_keys_tests.sh                 # live keys load only on the primary while the switch is view / on
    automate/tests/run_kill_all_osa_tests.sh             # the kill files and the switch-level kill
    automate/tests/run_osa_halt_tests.sh                 # halt: switches off, then the live kill (cancels, KILL_live)
    grep -n 'PROD_LIMITS = false' osa_prod/cpp/osa_trader/live_switch.h    # the copy carries the published throttles
    grep -n '^PROD_LIMITS = False' python/osa_sip/osa_sip/broker/live_switch.py

As released, every live switch is off; any core, AI included, may go live only behind that switch (`AI_CORES_MAY_TRADE_LIVE` true, 8.1 Option B);
live trade keys for the user's own account are accepted from the encrypted store (no source switch and no owner's
record, retired 12/10/2026 as in OCA and OOA; the copy tool only leaves out an old `OWNER_EXCEPTION_*.md` if one is
present). Nothing in the release turns a live switch on.

The production source in `osa_prod/` is built and tested in its own tree before the copy is refreshed
(`automate/osa_prod_staging_sync.sh --run`); the copy is never edited in this repository. A build of both trees from
a clean checkout of the release commit (docs/BUILDING.md) must succeed.

## Version and tag

The version is `version.txt` (for example `2026.206`). The release commit sets it; the tag is the version itself
(annotated). A beta adds `-betaN` to the version and the tag, and its GitHub release is marked pre-release.

## The first public release: 2026.206-beta1 (a beta) from a fresh repository

The public repository starts with release `2026.206-beta1` (a beta: the GitHub release is a pre-release, the owner
12/11/2026) as **one commit** holding the tree of the release commit: the
history of the development repository is not published. A later release is a new commit in the public repository,
its tree made the same way from that release commit. The fresh tree comes from `git archive` (tracked files only):

    R=<release commit of the development repository>; V=$(git show $R:version.txt | tr -d '[:space:]')
    automate/osa_prod_staging_sync.sh --check-tree .      # 0 findings, on a checkout of $R
    mkdir ../osa_public_release && git archive $R | tar -x -C ../osa_public_release
    cd ../osa_public_release && git init -b master && git add -A
    git -C <development checkout> ls-tree -r --name-only $R | sort > /tmp/want; git ls-files | sort | comm -23 /tmp/want - | xargs -r -d '\n' git add -f
    test "$(git write-tree)" = "$(git -C <development checkout> rev-parse $R^{tree})"   # same tree (.gitignore drops core.json fixtures)
    git commit -m "OSA (Open Stock Analysis) public source $V: ..."
    <the checks above, run on the fresh tree>; then the tag and the assets below from the fresh commit

## Release assets

Made from the tagged commit with `git archive` (tracked files only), never from a working tree:

    V=$(git show <tag>:version.txt | tr -d '[:space:]'); N=osa_public-$V
    mkdir release-$V
    git archive --format=tar.gz --prefix=$N/ -o release-$V/$N.tar.gz <tag>
    git archive --format=zip    --prefix=$N/ -o release-$V/$N.zip    <tag>
    cd release-$V && for f in $N.tar.gz $N.zip; do sha256sum $f > $f.sha256; done && cat ./*.sha256 > SHA256SUMS && sha256sum -c SHA256SUMS

| Asset | What |
|---|---|
| `osa_public-<version>.tar.gz`, `.zip` | the source of the tag (both trees) |
| `<archive>.sha256`, `SHA256SUMS` | SHA-256 checksums |

Before publishing, unpack the tar.gz and check it holds no binary (no ELF file, no `*.o`, `*.a`, `*.so`, `*.whl`,
`*.pyc`). There is no signature file; the checksums are published on GitHub and on the downloads page.

The archives go on the GitHub release of the tag and, with their `.sha256` files, in the website's `/downloads/osa/`
folder, where the ocacore.com downloads page lists them while its OSA source switch is on.

## Check a download

    sha256sum -c osa_public-<version>.tar.gz.sha256
