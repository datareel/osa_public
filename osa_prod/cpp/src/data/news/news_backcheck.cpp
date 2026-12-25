// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_backcheck.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <set>
#include <sstream>

#include "calendar.h"
#include "news_email_source.h"
#include "news_fetch_live.h"
#include "news_service.h"
#include "rate_limit.h"

namespace fs = std::filesystem;

namespace osa::news {

namespace {

std::string day_shift(const std::string &day, int n) {
  cal::Date d;
  if(!cal::parse_date(day, d)) return day;
  return cal::iso(cal::civil_from_days(cal::days_from_civil(d) + n));
}

// a day of osa_prod's store: its items by id and its source ids (api \t source id -> item id)
struct DayView {
  std::map<std::string, Item> by_id;
  std::map<std::string, std::string> by_sid;
};
class StoreView {
public:
  explicit StoreView(const Store &s) : store_(s) {}
  const Item *find(const Item &i) {
    std::string day = et_day(i.time);
    for(int n : {0, -1, 1}) {
      const DayView &d = load(day_shift(day, n));
      auto it = d.by_id.find(i.id);
      if(it != d.by_id.end()) return &it->second;
      if(!i.source_id.empty()) {
        auto s = d.by_sid.find(i.api + "\t" + i.source_id);
        if(s != d.by_sid.end()) {
          auto j = d.by_id.find(s->second);
          if(j != d.by_id.end()) return &j->second;
        }
      }
    }
    return nullptr;
  }

private:
  const DayView &load(const std::string &day) {
    auto it = days_.find(day);
    if(it != days_.end()) return it->second;
    DayView &d = days_[day];
    for(Item &i : store_.day_items(day)) d.by_id[i.id] = i;
    std::string t;
    if(read_text(store_.dir() + "/" + day + ".sid", t)) {
      std::istringstream in(t);
      std::string l;
      while(std::getline(in, l)) {
        size_t a = l.find('\t'), b = a == std::string::npos ? a : l.find('\t', a + 1);
        if(b != std::string::npos) d.by_sid[l.substr(0, b)] = l.substr(b + 1);
      }
    }
    return d;
  }
  const Store &store_;
  std::map<std::string, DayView> days_;
};

Ts parse_when(const std::string &s) {
  if(s.empty()) return 0;
  if(s.find_first_not_of("0123456789") == std::string::npos) return static_cast<Ts>(std::atoll(s.c_str()));
  Ts t = 0;
  return cal::parse_time(s, t) ? t : 0;
}

}  // namespace

void backcheck_items(BackcheckSource &out, const std::vector<Item> &answered, const Store &store, Ts from, Ts to) {
  StoreView view(store);
  std::set<std::string> done;
  for(const Item &i : answered) {
    out.answered_items++;
    if(i.time && (!out.oldest || i.time < out.oldest)) out.oldest = i.time;
    if(i.time < from || i.time > to || !done.insert(i.id).second) continue;
    out.in_window++;
    const Item *v = view.find(i);
    if(v) {
      out.latency.push_back(static_cast<long>(v->fetched - i.time));
      continue;
    }
    out.missing.push_back(J{{"id", i.id}, {"api", i.api}, {"source_id", i.source_id}, {"time", cal::et_iso(i.time)}, {"title", i.title}});
  }
}

BackcheckSource backcheck_source(NewsSource &src, Fetcher &f, const Store &store, const std::vector<std::string> &symbols, Ts from,
                                 Ts to, const BackcheckLimits &limits) {
  BackcheckSource out;
  out.source = src.name();
  std::vector<Item> answered;
  auto began = std::chrono::steady_clock::now();
  std::vector<Request> reqs = src.requests(symbols, from, to);
  bool cut = false;
  for(size_t k = 0; k < reqs.size(); k++) {
    Request req = reqs[k];
    auto now = std::chrono::steady_clock::now();
    double left_src = limits.source_timeout_sec > 0
                          ? limits.source_timeout_sec - std::chrono::duration<double>(now - began).count() : 1e9;
    double left_all = limits.deadline_sec > 0
                          ? limits.deadline_sec - std::chrono::duration<double>(now - limits.start).count() : 1e9;
    double left = std::min(left_src, left_all);
    if(left <= 0) {   // a hang never holds the run: the rest of the source is unchecked
      out.error = std::string(left_all <= 0 ? "back-check deadline " + std::to_string(limits.deadline_sec)
                                           : "source timeout " + std::to_string(limits.source_timeout_sec)) +
                  " s reached after " + std::to_string(k) + " of " + std::to_string(reqs.size()) + " requests" +
                  (out.error.empty() ? "" : "; " + out.error);
      cut = true;
      break;
    }
    int tmo = limits.request_timeout_sec > 0 ? limits.request_timeout_sec : 0;
    if(src.settings.request_timeout_sec > 0 && (tmo == 0 || src.settings.request_timeout_sec < tmo)) tmo = src.settings.request_timeout_sec;
    if(tmo == 0 || left < tmo) tmo = std::max(1, static_cast<int>(std::ceil(left)));   // never past the budget by 1 s
    req.timeout_sec = tmo;
    out.requests++;
    if(src.settings.rate_per_min > 0) f.pace(req, src.settings.rate_per_min);
    Response resp = f.get(req);
    if(resp.status != 200) {
      out.failed++;
      if(out.error.empty())
        out.error = req.label + ": " + (resp.status ? "HTTP " + std::to_string(resp.status) : resp.error.empty() ? "no answer" : resp.error);
      continue;
    }
    ParseResult p = src.parse(req, resp.body, to);
    if(!p.ok) {
      out.failed++;
      if(out.error.empty()) out.error = req.label + ": " + p.error;
      continue;
    }
    answered.insert(answered.end(), p.items.begin(), p.items.end());
  }
  out.checked = !cut && out.requests > 0 && out.failed == 0;
  if(out.requests == 0 && !cut) out.error = "no requests (no watched symbols?)";
  backcheck_items(out, answered, store, from, to);
  return out;
}

RecordedFetcher::RecordedFetcher(const std::string &dir) {
  std::vector<Recorded> rec;
  ok_ = load_recorded(dir, rec, &error_);
  for(Recorded &r : rec) answers_.push_back(Answer{r.source, r.label, r.symbols, Response{r.status, r.body, r.error}});
}

Response RecordedFetcher::get(const Request &r) {
  for(const Answer &a : answers_)
    if(a.source == r.source && a.label == r.label && (a.symbols.empty() || a.symbols == r.symbols)) return a.resp;
  return Response{0, "", "no recorded answer"};
}

std::vector<VolumeRow> volume_vs(const Store &store, const std::string &osa_data, const std::string &day, Ts from, Ts to,
                                 std::string *why) {
  std::map<std::string, VolumeRow> rows;
  auto apis_of = [](const Item &i) {
    std::vector<std::string> a = i.apis;
    if(a.empty() && !i.api.empty()) a.push_back(i.api);
    return a;
  };
  // osa_prod: every store day the window touches
  for(std::string d = et_day(from);; d = day_shift(d, 1)) {
    for(const Item &i : store.day_items(d))
      if(i.time >= from && i.time <= to)
        for(const std::string &a : apis_of(i)) rows[a].osa++;
    if(d >= et_day(to)) break;
  }
  // the old OSA: the same US Eastern clock window on day
  cal::Date dd;
  if(osa_data.empty() || !cal::parse_date(day, dd)) {
    if(why) *why = osa_data.empty() ? "$OSA_DATA is not set" : "not a day: " + day;
    return {};
  }
  cal::EtTime a = cal::to_et(from), b = cal::to_et(to);
  long span = cal::days_from_civil(b.date) - cal::days_from_civil(a.date);
  Ts ofrom = cal::from_et(dd, a.minute, a.second), oto = cal::from_et(cal::civil_from_days(cal::days_from_civil(dd) + span), b.minute, b.second);
  std::map<std::string, Item> last;   // each id's last line
  for(std::string d = day;; d = day_shift(d, 1)) {
    std::string t;
    std::string path = osa_data + "/db/news/store/" + d + "/news.jsonl";
    if(read_text(path, t)) {
      std::istringstream in(t);
      std::string l;
      Item i;
      while(std::getline(in, l))
        if(from_line(l, i)) last[i.id] = i;
    } else if(d == day && why) *why = "no " + path;
    if(d >= et_day(oto)) break;
  }
  for(const auto &kv : last)
    if(kv.second.time >= ofrom && kv.second.time <= oto)
      for(const std::string &x : apis_of(kv.second)) rows[x].old_osa++;
  std::vector<VolumeRow> out;
  for(auto &kv : rows) {
    kv.second.api = kv.first;
    kv.second.flagged = kv.second.old_osa > 0 && kv.second.osa * 2 < kv.second.old_osa;
    out.push_back(kv.second);
  }
  return out;
}

J backcheck_json(const BackcheckReport &r) {
  J src = J::array();
  for(const BackcheckSource &s : r.sources) {
    std::vector<long> l = s.latency;
    std::sort(l.begin(), l.end());
    J lat = J::object();
    if(!l.empty()) {
      long sum = 0;
      for(long x : l) sum += x;
      lat = J{{"n", l.size()}, {"median_s", l[l.size() / 2]}, {"p90_s", l[std::min(l.size() - 1, l.size() * 9 / 10)]}, {"max_s", l.back()},
              {"mean_s", sum / static_cast<long>(l.size())}};
    }
    src.push_back(J{{"source", s.source}, {"checked", s.checked}, {"error", s.error}, {"requests", s.requests}, {"failed", s.failed},
                    {"answered", s.answered_items}, {"in_window", s.in_window}, {"missing_count", s.missing.size()},
                    {"missing", s.missing}, {"oldest_answered", s.oldest ? J(cal::et_iso(s.oldest)) : J()},
                    {"reaches_from", s.oldest && s.oldest <= r.from}, {"latency", lat}, {"skipped", s.skipped}});
  }
  return J{{"from", cal::et_iso(r.from)}, {"to", cal::et_iso(r.to)}, {"missing", r.missing}, {"unchecked", r.unchecked},
           {"pass", r.missing == 0 && r.unchecked == 0}, {"sources", src}};
}

std::string backcheck_text(const BackcheckReport &r) {
  J j = backcheck_json(r);
  std::ostringstream o;
  o << "news back-check " << j["from"].get<std::string>() << " .. " << j["to"].get<std::string>() << " ET\n";
  for(const J &s : j["sources"]) {
    o << "  " << s["source"].get<std::string>() << ": ";
    if(!s["skipped"].get<std::string>().empty()) {
      o << "skipped (" << s["skipped"].get<std::string>() << ")\n";
      continue;
    }
    if(!s["checked"].get<bool>()) o << "UNCHECKED (" << s["error"].get<std::string>() << ") ";
    o << s["in_window"].get<int>() << " in window, " << s["missing_count"].get<size_t>() << " missing";
    if(s["latency"].contains("median_s"))
      o << ", latency median " << s["latency"]["median_s"].get<long>() << " s, max " << s["latency"]["max_s"].get<long>() << " s";
    if(!s["reaches_from"].get<bool>() && s["answered"].get<int>() > 0) o << " (the answer does not reach back to the window start)";
    o << "\n";
    for(const J &m : s["missing"])
      o << "    missing " << m["api"].get<std::string>() << " " << m["id"].get<std::string>()
        << (m["source_id"].get<std::string>().empty() ? "" : " (" + m["source_id"].get<std::string>() + ")") << " "
        << m["time"].get<std::string>() << " " << m["title"].get<std::string>() << "\n";
  }
  o << (j["pass"].get<bool>() ? "PASS" : "FAIL") << ": " << r.missing << " missing, " << r.unchecked << " unchecked\n";
  return o.str();
}

int backcheck_main(const std::string &prod_root, const std::vector<std::string> &live_ok, const std::string &watch_file,
                   std::map<std::string, std::string> &opt, KeyReader &keys, const std::string &repo_dir,
                   const std::vector<std::string> &backup_only) {
  BackcheckReport rep;
  BackcheckLimits limits;
  for(auto [flag, v] : {std::pair<const char *, int *>{"--request-timeout", &limits.request_timeout_sec},
                        {"--source-timeout", &limits.source_timeout_sec}, {"--deadline", &limits.deadline_sec}}) {
    if(!opt.count(flag)) continue;
    const std::string &x = opt[flag];
    if(x.empty() || x.find_first_not_of("0123456789") != std::string::npos || std::atoi(x.c_str()) < 1) {
      std::cerr << "news backcheck: " << flag << " is whole seconds, at least 1\n";
      return 64;
    }
    *v = std::atoi(x.c_str());
  }
  rep.from = parse_when(opt["--from"]);
  rep.to = parse_when(opt["--to"]);
  if(!rep.from || !rep.to || rep.to < rep.from) {
    std::cerr << "news backcheck: --from and --to are times (epoch seconds, or US Eastern YYYY-MM-DDTHH:MM[:SS]), from <= to\n";
    return 64;
  }
  bool live = opt.count("--live") > 0, recorded = opt.count("--recorded") > 0, json = opt.count("--json") > 0;
  if(live && recorded) {
    std::cerr << "news backcheck: --live or --recorded, not both\n";
    return 64;
  }
  if(!live && !recorded && !opt.count("--volume-vs")) {
    std::cerr << "news backcheck: the completeness check needs --live (the feeds owner osa_prod, each source's job enabled) or\n"
                 "--recorded DIR; --volume-vs DAY alone reads only the stores\n";
    return 64;
  }
  if(live) {   // one poller per provider: the old OSA's until the takeover. The guard comes before any provider call
    std::string why;
    if(!osa_owns_feeds(prod_root, why)) {
      std::cerr << "news fetch refused: " << why << "\n";
      return 2;
    }
  }
  Store store(prod_root, 3650);
  J out = J::object();
  int rc = 0;
  if(live || recorded) {
    const std::vector<std::string> &on = live_ok;
    std::vector<std::string> watch = load_watch(watch_file);
    std::unique_ptr<Fetcher> f;
    std::unique_ptr<CurlFetcher> curl;
    if(live) {
      curl = std::make_unique<CurlFetcher>(keys);
      f = data::live_rate_gate(*curl, prod_root, repo_dir);   // the shared provider rate limits (data/rate_limit.h)
    } else {
      auto rf = std::make_unique<RecordedFetcher>(opt["--recorded"]);
      if(!rf->ok()) std::cerr << "news backcheck: " << rf->error() << "\n";
      f = std::move(rf);
    }
    std::set<std::string> only;
    if(opt.count("--sources")) {
      std::stringstream ss(opt["--sources"]);
      for(std::string w; std::getline(ss, w, ',');)
        if(!w.empty()) only.insert(w);
    }
    for(const std::string &name : source_names()) {
      if(!only.empty() && !only.count(name)) continue;
      auto src = make_source(name);
      if(!src) continue;
      src->set_data_root(prod_root);
      if(live && std::find(on.begin(), on.end(), name) == on.end()) {
        BackcheckSource s;
        s.source = name;
        s.error = "its job (news_source_" + name + " or news_chain) is disabled";
        rep.sources.push_back(s);
        continue;
      }
      if(std::find(backup_only.begin(), backup_only.end(), name) != backup_only.end()) {
        SourceStatus st = load_status(prod_root, name);
        if(st.last_try < rep.from) {   // never tried since the window start
          BackcheckSource s;
          s.source = name;
          s.checked = true;
          s.skipped = "backup only, not used in the window";
          rep.sources.push_back(s);
          continue;
        }
      }
      rep.sources.push_back(backcheck_source(*src, *f, store, watch, rep.from, rep.to, limits));
    }
    // the e-mail source: its mailboxes and the processed mailbox, read only, into a fresh spool
    if(only.empty() || only.count("email")) {
      BackcheckSource s;
      s.source = "email";
      J file;
      read_json(prod_root + "/news/email/api_settings.json", file);
      OJ settings = email_settings(OJ::parse(file.is_object() ? file.dump() : "{}"));
      std::string processed = settings.value("processed_mailbox", "");
      if(!processed.empty() && settings.contains("rules") && settings["rules"].is_array()) {
        OJ more = OJ::array();
        for(const OJ &r : settings["rules"]) {
          more.push_back(r);
          OJ c = r;
          c["mailbox"] = processed;
          more.push_back(c);
        }
        settings["rules"] = more;
      }
      double hours = (static_cast<double>(std::time(nullptr)) - static_cast<double>(rep.from)) / 3600.0 + 24;
      settings["lookback_hours"] = std::max(hours, 24.0);
      std::string spool = prod_root + "/news/backcheck/email_spool";
      std::error_code ec;
      fs::remove_all(spool, ec);
      std::string why;
      std::unique_ptr<MailBox> box;
      if(live && std::find(on.begin(), on.end(), "email") == on.end()) why = "job news_source_email is disabled";
      else if(live) box = open_imap(settings, keys, why);
      else if(fs::is_directory(opt["--recorded"] + "/email")) box = std::make_unique<RecordedMailBox>(opt["--recorded"] + "/email");
      else why = "no recorded mailbox (" + opt["--recorded"] + "/email)";
      if(box) {
        EmailPoll p = poll_email(settings, *box, spool, static_cast<Ts>(std::time(nullptr)), true);
        box->close();
        s.requests = p.requests;
        if(!p.ok) why = p.error;
        else if(!p.errors.empty()) why = p.errors[0].first + ": " + p.errors[0].second;
        s.failed = why.empty() ? 0 : 1;
        backcheck_items(s, p.items, store, rep.from, rep.to);
      }
      s.error = why;
      s.checked = box && why.empty();
      rep.sources.push_back(s);
      fs::remove_all(spool, ec);
    }
    for(const BackcheckSource &s : rep.sources) {
      rep.missing += static_cast<int>(s.missing.size());
      rep.unchecked += !s.checked;
    }
    out = backcheck_json(rep);
    if(rep.missing || rep.unchecked) rc = 1;
  } else {
    out = J{{"from", cal::et_iso(rep.from)}, {"to", cal::et_iso(rep.to)}};
  }
  std::string vtext;
  if(opt.count("--volume-vs")) {
    std::string why;
    const char *od = std::getenv("OSA_DATA");
    std::vector<VolumeRow> rows = volume_vs(store, od ? od : "", opt["--volume-vs"], rep.from, rep.to, &why);
    J v = J::array();
    int flagged = 0;
    std::ostringstream o;
    o << "volume vs the old OSA " << opt["--volume-vs"] << " (same clock window)" << (why.empty() ? "" : ": " + why) << "\n";
    for(const VolumeRow &r : rows) {
      v.push_back(J{{"api", r.api}, {"osa", r.osa}, {"old_osa", r.old_osa}, {"flagged", r.flagged}});
      flagged += r.flagged;
      o << "  " << r.api << ": osa_prod " << r.osa << ", the old OSA " << r.old_osa << (r.flagged ? "  FLAG: more than 50% below" : "") << "\n";
    }
    out["volume"] = J{{"day", opt["--volume-vs"]}, {"error", why}, {"flagged", flagged}, {"apis", v}};
    vtext = o.str();
  }
  if(json) std::cout << out.dump() << "\n";
  else std::cout << ((live || recorded) ? backcheck_text(rep) : "") << vtext;
  return rc;
}

}  // namespace osa::news
