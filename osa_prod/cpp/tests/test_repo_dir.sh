#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# A212: the built osa and osa_services find the checkout they read (cores/, etc/, automate/) from where the program
# sits, so a copy put in another <repo>/osa_prod/cpp/bin reads that checkout and not the one it was built in; $OSA_REPO
# still wins; a copy outside any <repo>/osa_prod/cpp/bin falls back to the build path. Copies in a scratch folder only.
bindir="${1:?usage: test_repo_dir.sh BIN_DIR}"
tmp=$(mktemp -d) || exit 2
trap 'rm -rf "$tmp"' EXIT
bad=0
fail() { echo "FAIL: $*"; bad=1; }
mkdir -p "$tmp/live/osa_prod/cpp/bin" "$tmp/live/etc" "$tmp/noetc/osa_prod/cpp/bin" "$tmp/loose"
live="$(cd "$tmp/live" && pwd -P)"
for p in osa osa_services; do
  [ -x "$bindir/$p" ] || { fail "no $bindir/$p"; continue; }
  cp -p "$bindir/$p" "$tmp/live/osa_prod/cpp/bin/$p"; cp -p "$bindir/$p" "$tmp/live/osa_prod/cpp/bin/$p.new"
  cp -p "$bindir/$p" "$tmp/noetc/osa_prod/cpp/bin/$p"; cp -p "$bindir/$p" "$tmp/loose/$p"
  got="$(env -u OSA_REPO "$tmp/live/osa_prod/cpp/bin/$p" repo-dir)"
  [ "$got" = "$live program" ] || fail "$p copied into another checkout reads '$got', not '$live program'"
  got="$(env -u OSA_REPO "$tmp/live/osa_prod/cpp/bin/$p.new" repo-dir)"
  [ "$got" = "$live program" ] || fail "$p.new (the install's staged copy) reads '$got'"
  got="$(OSA_REPO=/some/repo "$tmp/live/osa_prod/cpp/bin/$p" repo-dir)"
  [ "$got" = "/some/repo env" ] || fail "$p ignores \$OSA_REPO: '$got'"
  got="$(env -u OSA_REPO "$tmp/noetc/osa_prod/cpp/bin/$p" repo-dir)"
  case "$got" in *" build") ;; *) fail "$p under a folder with no etc/ did not fall back to the build path: '$got'" ;; esac
  got="$(env -u OSA_REPO "$tmp/loose/$p" repo-dir)"
  case "$got" in *" build") ;; *) fail "$p outside cpp/bin did not fall back to the build path: '$got'" ;; esac
done
[ $bad -eq 0 ] && echo "PASS repo_dir"
exit $bad
