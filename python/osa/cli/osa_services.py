# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_services: the data programs, one group each. Every command runs once and exits. The providers read saved files;
only the twin's own data feed (--live on market, news poll, news calendar fetch and lists build; python/osa/data/feeds,
docs/own_data_feed.md) asks a provider, and only when every one of its gates is open. The groups:
  osa_services news ...        the news service (osa.data.news)
  osa_services market ...      the market data readers (osa.data.market)
  osa_services sip ...         the SIP plan producer (osa.data.sip)
  osa_services hold ...        the TAM / FAM plan runs (osa.data.hold_data)
  osa_services lists ...       the list builders (osa.data.lists)
  osa_services providers ...   the provider chains: show (each data type's chain, the feeds owner, the disabled
                            providers of etc/feeds.json), check (each service's status as PASS / WARN / FAIL / HELD /
                            NONE / DISABLED; exit 1 on a FAIL), check --probe --answers DIR (the feed probe judged
                            from saved answers: osa.data.feed_probe; the twin asks no provider)
Each group's own usage lists its commands (`osa_services <group>` with no command)."""
import importlib
import os
import sys

from osa.core.json_io import data_root

USAGE_EXIT = 64

# group -> (module with main(argv), what)
GROUPS = [
    ("news", "osa.data.news.cli", "the news service: feed, hot, backcheck, calendar, facts, poll"),
    ("market", "osa.data.market.cli", "the market data readers: feed, quotes, history, screener, fundamentals, status"),
    ("sip", "osa.data.sip.cli", "the SIP plan: gather, run, cores, compare, one-entry, outcomes, confidence, validate, charts prune"),
    ("hold", "osa.data.hold_data.cli", "the TAM / FAM plan runs: tam|fam run|follow|watchlists"),
    ("lists", "osa.data.lists.cli", "the list builders: build, show, status, picks, night"),
    ("archive", "osa.archive.replay", "the replay archive: runs, trim, pack, cap, nightly, status (a dry run unless --run)"),
    ("providers", "", "show | check [--probe --answers DIR]: the provider chains and each service's status"),
    ("repo-dir", "", "the checkout this program reads cores/ and etc/ from, and why (the twin: program; A212)"),
    ("help", "", "this list"),
]


def print_table(out, head=""):
    if head:
        out.write(head)
    for g, _, what in GROUPS:
        out.write("  osa_services %-10s %s\n" % (g, what))


def _repo():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def providers_main(argv, out):
    from osa.data import provider_chain as P
    cmd = argv[0] if argv else ""
    prod_root = data_root()
    if cmd == "show":
        path = P.providers_path(prod_root, _repo())
        cfg, errs = P.load_providers_file(path)
        if cfg is None:
            sys.stderr.write(path + " refused:\n" + "".join("  %s\n" % e for e in errs))
            return 1
        out.write("providers: %s\n" % path)
        if prod_root:
            o = P.read_feeds_owner(prod_root)
            out.write("feeds owner: %s%s%s\n" % (o.owner, "" if o.from_file else " (default: no etc/feeds_owner.json)",
                                               " " + o.error if o.error else ""))
        from osa.data import feeds_registry as FR
        reg = FR.feeds_now(prod_root, _repo())   # etc/feeds.json: a disabled provider is marked, never asked
        out.write("feeds registry: %s\n" % (reg.error() or "ok"))
        for name in P.service_names():
            c = cfg.services[name]
            stack = FR.feed_stack_of(name)

            def off(n):
                return "" if reg.is_on(stack, n) else " DISABLED"
            line = name + ":" + "".join(" %s(%s)%s" % (p.name, "paid" if p.paid else "free", off(p.name))
                                        for p in c.chain)
            if c.supplements:
                line += "  + always:" + "".join(" " + s + off(s) for s in c.supplements)
            out.write(line + "\n")
        for g in FR.paid_gaps(cfg, reg):
            out.write("FAIL: " + g.text() + "\n")
        return 0
    if cmd == "check" and len(argv) >= 2 and argv[1] == "--probe":
        from osa.data.feed_probe import probe_main
        return probe_main(argv[1:], prod_root, _repo(), out, sys.stderr)
    if cmd == "check":
        if not prod_root:
            sys.stderr.write("osa_services providers: $OSA_PUBLIC_DATA is not set\n")
            return 2
        n = {}
        for r in P.read_service_rows(prod_root):
            n[r.level] = n.get(r.level, 0) + 1
            out.write("  %s  %s\n" % (P.level_name(r.level), P.row_text(r)))
        out.write("providers: %d PASS, %d WARN, %d FAIL, %d HELD, %d NONE%s\n" % (tuple(
            n.get(x, 0) for x in (P.PASS, P.WARN, P.FAIL, P.HELD, P.NONE)) +
            (", %d DISABLED" % n[P.DISABLED] if n.get(P.DISABLED) else "",)))
        return 1 if n.get(P.FAIL) else 0
    sys.stderr.write("usage: osa_services providers show|check [--probe --answers DIR] (docs/data_providers.md)\n")
    return USAGE_EXIT


def main(argv=None, out=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    out = out or sys.stdout
    groups = {g: m for g, m, _ in GROUPS}
    if not argv or argv[0] not in groups:
        print_table(sys.stderr, "usage:\n")
        return USAGE_EXIT
    g, rest = argv[0], argv[1:]
    if g == "help":
        print_table(out)
        return 0
    if g == "providers":
        return providers_main(rest, out)
    if g == "repo-dir":
        out.write("%s program\n" % _repo())   # the twin reads its own checkout (no env or build path)
        return 0
    if g == "sip" and rest[:1] == ["gather"]:   # the SIP run inputs (osa.data.market.gather_cli)
        from osa.data.market import gather_cli
        return gather_cli.main(rest[1:], out)
    try:
        mod = importlib.import_module(groups[g])
    except ImportError:
        sys.stderr.write("osa_services %s: not in this build of the twin\n" % g)
        return USAGE_EXIT
    rc = mod.main(rest)
    return rc if isinstance(rc, int) else 0


if __name__ == "__main__":
    sys.exit(main())
