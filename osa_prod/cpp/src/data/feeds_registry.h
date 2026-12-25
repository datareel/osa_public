// SPDX-License-Identifier: GPL-3.0-or-later
// feeds_registry.h: the one registry of every provider of the three API stacks (docs/data_providers.md "The feeds
// registry"), and whether each is in use.
//
// Owner rule (12/15): "When we disable a feed we should have a way to tell the API stack the feed is no longer used."
//
//   stack   market   the market data chains of etc/providers.json (quotes, screener, fundamentals, options, calendar),
//                    their supplements, and the list builders' Alpaca reads (key record lists/alpaca)
//           news     the news chain and its supplements (cpp/src/data/news/sources), and the mailbox source
//           broker   the broker accounts of cpp/src/brokerapi (apis())
//
// The file is etc/feeds.json (schema feeds/1): one entry per provider, {"stack", "name", "enabled", "reason",
// "changed"}. The repo's copy is the catalog: it lists every provider once, all enabled. `osa feeds enable|disable`
// writes $OSA_PROD_DATA/etc/feeds.json (atomically, the whole list) and records each change in the audit trail; an
// entry there wins over the repo's. The loader refuses unknown keys, a stack outside the three, a provider the repo's
// catalog does not list, a name twice, a disabled entry without a reason, a bad date, and a host in the reason.
// A bad data root copy keeps the last good registry and is reported (as core.json does).
//
// Every reader re-reads the file on its own cycle when its mtime (or size) changed: no restart (owner rule 7). A
// disabled provider is
//   skipped in its chain without a try (not a fallback, not a FAIL: ProviderChain, status "disabled");
//   not probed by the daily feed probe (probe_skip below; the hook for `providers check --probe`);
//   shown as DISABLED, not failed, in `osa ready` and `osa_services providers check`;
//   never given its key: a key record whose every feed is disabled is not loaded (etc/key_map.json "feeds").
// Disabling the last enabled paid provider of a chain (or the last broker) is a FAIL: the CLI warns and raises the
// alert feeds_paid_disabled:<chain>, and the chain raises it again once a day while it runs on free providers only.
//
// Provider names only: no host, no key, no vendor name in this code (CTest no_market_data_feeds).
#ifndef OSA_FEEDS_REGISTRY_H
#define OSA_FEEDS_REGISTRY_H

#include <ctime>
#include <map>
#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa::data {

struct ProvidersConfig;

const std::vector<std::string> &feed_stacks();   // market, news, broker
// The stack of a provider chain's service or data type: news and news_<source> are news, every other data type
// (quotes, screener, fundamentals, options, calendar and the job services built on them) is market
std::string feed_stack_of(const std::string &service_or_type);

struct FeedEntry {
  std::string stack, name;
  bool enabled = true;
  std::string reason;    // why it is disabled (required then); "" when enabled
  std::string changed;   // YYYY-MM-DD of the last change
  std::string id() const { return stack + "/" + name; }
  J to_json() const;
};

// Check a feeds/1 file. catalog: the repo's entries (every entry of the file must be one of them); nullptr when the
// file is the catalog itself.
bool load_feeds(const J &file, std::vector<FeedEntry> &out, std::vector<std::string> &errs,
                const std::vector<FeedEntry> *catalog = nullptr);

class FeedsRegistry {
public:
  FeedsRegistry(std::string prod_data, std::string repo_dir);
  // Re-read the files when their mtime or size changed (the hot reload); true when anything was (re)loaded. A refused
  // data root copy keeps the last good one (error() says why).
  bool refresh();
  // A provider the catalog does not list is enabled (nothing to say about it); why: "<reason> (since <changed>)"
  bool enabled(const std::string &stack, const std::string &name, std::string *why = nullptr) const;
  const FeedEntry *find(const std::string &stack, const std::string &name) const;
  const std::vector<FeedEntry> &entries() const { return eff_; }   // the effective list, the catalog's order
  const std::vector<FeedEntry> &catalog() const { return cat_; }
  const std::string &error() const { return error_; }              // "" = both files good
  std::string data_path() const;                                   // $OSA_PROD_DATA/etc/feeds.json
  std::string repo_path() const;                                   // <repo>/etc/feeds.json
  int loads() const { return loads_; }                             // how many times the files were read (tests)

private:
  struct Mark {
    bool exists = false;
    long long mtime_ns = 0, size = 0, ino = 0;
    bool operator==(const Mark &o) const { return exists == o.exists && mtime_ns == o.mtime_ns && size == o.size && ino == o.ino; }
  };
  static Mark mark_of(const std::string &path);
  void rebuild();
  std::string prod_data_, repo_;
  Mark repo_mark_, data_mark_;
  bool first_ = true;
  std::vector<FeedEntry> cat_, data_, eff_;
  std::string repo_error_, data_error_, error_;
  int loads_ = 0;
};

// The process's registry of a data root (one cached per data root and repo), refreshed on every call: each cycle of
// a chain, a key read or a check sees the file as it is now. Returns a copy (a few dozen entries), so threads never
// share one. repo_dir "" = $OSA_REPO, else the build's repo.
FeedsRegistry feeds_now(const std::string &prod_data, const std::string &repo_dir = "");
// One question: is <stack>/<name> enabled now? (why: the reason when not)
bool feed_enabled(const std::string &prod_data, const std::string &stack, const std::string &name, std::string *why = nullptr,
                  const std::string &repo_dir = "");

// The daily feed probe's hook (`osa_services providers check --probe`): true when the provider of
// that data type (service: quotes .. calendar, news) is disabled, so the probe does not ask it; why: "disabled: ..."
bool probe_skip(const std::string &prod_data, const std::string &service, const std::string &provider, std::string &why);

// A chain (or the broker stack) whose every paid provider is disabled
struct PaidGap {
  std::string stack, chain;              // chain: the data type, or "broker"
  std::vector<std::string> paid;         // its paid providers (all disabled)
  bool free_left = false;                // a free provider is still enabled (the chain runs on free data only)
  std::string text() const;
};
std::vector<PaidGap> paid_gaps(const ProvidersConfig &pc, const FeedsRegistry &reg);

// osa feeds enable|disable: the change, written atomically to $OSA_PROD_DATA/etc/feeds.json (the whole list) under a
// lock. Refused: an unknown provider, an ambiguous bare name (in two stacks: say stack/name), disable without a reason.
struct FeedChange {
  FeedEntry before, after;
  bool changed = false;                  // false: it already was so (nothing written)
  std::string path;
};
// name: "<provider>" or "<stack>/<provider>"
bool set_feed(const std::string &prod_data, const std::string &repo_dir, const std::string &name, bool enable,
              const std::string &reason, const std::string &day, FeedChange &out, std::string &why);
// "<provider>" or "<stack>/<provider>" -> the catalog entry; why says unknown / ambiguous
bool resolve_feed(const FeedsRegistry &reg, const std::string &name, FeedEntry &out, std::string &why);

}  // namespace osa::data

#endif
