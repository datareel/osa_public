// SPDX-License-Identifier: GPL-3.0-or-later
// news_backcheck.h: `osa_services news backcheck --from T --to T [--json] [--volume-vs DAY]`, the pass rule of the
// takeover gate news_reliable (docs/news_service.md "Back-check").
//
// Completeness: each news source (the live sources of news_source.h, and the e-mail source) is asked again for the
// window's items through its own code (requests + parse; the e-mail source re-reads its mailboxes and the processed
// mailbox read only, into a fresh spool), and every answered item published in [from, to] is looked up in osa_prod's
// store by its source key: the item id (title + day), or the source's own id (api + source id, the day's .sid file),
// on the item's day and the days next to it. Per source: the items in the window, the ones missing from osa_prod (with
// their keys) and the latency (osa_prod's first seen time - the published time). A source that could not be asked (no
// answer, job disabled) is unchecked. Live answers need --live, the feeds owner osa_prod and the source's job enabled
// (one poller per provider: the guard comes before any fetch); tests use recorded answers only.
//
// Volume: per api, the items osa_prod's store has in [from, to] against the old OSA's news store on DAY in the same US
// Eastern clock window ($OSA_DATA/db/news/store/DAY/news.jsonl, read only). A source with osa_prod more than 50%
// below the old OSA is flagged (a check, not the pass rule).
#ifndef OSA_NEWS_BACKCHECK_H
#define OSA_NEWS_BACKCHECK_H

#include <chrono>
#include <map>
#include <string>
#include <vector>

#include "news_fetch_live.h"
#include "news_source.h"
#include "news_store.h"

namespace osa::news {

struct BackcheckSource {
  std::string source;
  bool checked = false;        // every request answered
  std::string error;           // why not (the first failure)
  int requests = 0, failed = 0, answered_items = 0;
  int in_window = 0;           // answered items published in [from, to] (one per item id)
  Ts oldest = 0;               // the oldest item answered: later than from means the answer did not reach back
  std::vector<J> missing;      // {id, api, source_id, time, title}
  std::vector<long> latency;   // seconds, per item found
  std::string skipped;         // not asked, and not a failure: a backup-only source that did not run in the window
};
// The hard limits of a back-check, so it never hangs: each request's own timeout (connect included), each source's
// wall-clock budget, and the whole run's deadline. A source cut by either is unchecked ("deadline")
struct BackcheckLimits {
  int request_timeout_sec = 20;   // --request-timeout
  int source_timeout_sec = 120;   // --source-timeout: no request of a source starts after this
  int deadline_sec = 480;         // --deadline: no request starts after this (under the takeover's 600 s backstop)
  std::chrono::steady_clock::time_point start = std::chrono::steady_clock::now();
};
struct BackcheckReport {
  Ts from = 0, to = 0;
  std::vector<BackcheckSource> sources;
  int missing = 0, unchecked = 0;
};

// The items of a window found or not in the store (the source's answers already parsed)
void backcheck_items(BackcheckSource &out, const std::vector<Item> &answered, const Store &store, Ts from, Ts to);
// One source asked through f for [from, to] (symbols: the watch list for per-symbol and batch sources)
BackcheckSource backcheck_source(NewsSource &src, Fetcher &f, const Store &store, const std::vector<std::string> &symbols, Ts from,
                                 Ts to, const BackcheckLimits &limits = BackcheckLimits());
J backcheck_json(const BackcheckReport &r);
std::string backcheck_text(const BackcheckReport &r);

// Recorded answers (tests, never the network): the replay format of news_service.h load_recorded (<dir>/index.jsonl
// {source, label, symbols, status, body file}); a request is answered by the record of its source and label (and
// its symbols when the record names some); one with no record gets status 0 "no recorded answer"
class RecordedFetcher : public Fetcher {
public:
  explicit RecordedFetcher(const std::string &dir);
  Response get(const Request &r) override;
  bool ok() const { return ok_; }
  std::string error() const { return error_; }

private:
  struct Answer {
    std::string source, label;
    std::vector<std::string> symbols;
    Response resp;
  };
  std::vector<Answer> answers_;
  bool ok_ = true;
  std::string error_;
};

// Volume: per api, items in [from, to] in osa_prod's store against the old OSA's on day in the same clock window
struct VolumeRow {
  std::string api;
  int osa = 0, old_osa = 0;
  bool flagged = false;        // osa_prod < 50% of the old OSA
};
std::vector<VolumeRow> volume_vs(const Store &store, const std::string &osa_data, const std::string &day, Ts from, Ts to,
                                 std::string *why = nullptr);

// the CLI (news_cli.cpp routes `backcheck` here)
// live_ok: the sources whose job is enabled (news_source_<name>, or the news_chain job for a source in the provider
// chain); a live back-check asks only those (the others are unchecked)
// keys: the key store reader of a live run (the e-mail login, keyed sources); never printed
// backup_only: the free backups of the provider chain (news: nasdaq); asked only when their status shows a try in
// [from, to], skipped (not unchecked) otherwise
// opt: --request-timeout, --source-timeout, --deadline (seconds; BackcheckLimits)
int backcheck_main(const std::string &prod_root, const std::vector<std::string> &live_ok, const std::string &watch_file,
                   std::map<std::string, std::string> &opt, KeyReader &keys, const std::string &repo_dir = "",
                   const std::vector<std::string> &backup_only = {});

}  // namespace osa::news

#endif
