// SPDX-License-Identifier: GPL-3.0-or-later
// finviz: the Finviz Elite news export, symbols in batches (the old OSA news_apis.cpp Finviz). Answer: CSV with a
// header (Title, Source, Date, Url, Category, Ticker); an HTML page means the token expired. Only the endpoint
// below is used (news only; no quotes or screens).
#include <set>

#include "sources.h"

namespace osa::news {
namespace {

// csv.DictReader rows (quoted fields, "" in quotes, CR LF or LF)
std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
  std::vector<std::vector<std::string>> rows;
  std::vector<std::string> row;
  std::string f;
  bool q = false, any = false;
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(q) {
      if(c == '"') {
        if(i + 1 < text.size() && text[i + 1] == '"') {
          f.push_back('"');
          i++;
        } else q = false;
      } else f.push_back(c);
      continue;
    }
    if(c == '"') {
      q = true;
      any = true;
    } else if(c == ',') {
      row.push_back(f);
      f.clear();
      any = true;
    } else if(c == '\n' || c == '\r') {
      if(c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
      if(any || !f.empty()) {
        row.push_back(f);
        rows.push_back(row);
      }
      row.clear();
      f.clear();
      any = false;
    } else {
      f.push_back(c);
      any = true;
    }
  }
  if(any || !f.empty()) {
    row.push_back(f);
    rows.push_back(row);
  }
  return rows;
}

struct Finviz : NewsSource {
  Finviz() {
    settings.poll_sec = 60;
    settings.max_symbols = 400;
    settings.batch_size = 10;
    settings.stale_min = 30;
    // A247: the news_chain job runs every minute; the three paid sources' budgets (finviz 30 + benzinga 8 + alpaca 8 s)
    // end a run well inside its slot, the rest of the watch list goes to the next runs (rotation). A request that hangs
    // ends at 15 s. A refused key (401 / 403) rests 30 min: one try each half hour, not one every minute.
    settings.poll_budget_sec = 25;   // A254: 30 -> 25 s (Alpaca 8 -> 15 s; the run stays inside its minute)
    settings.request_timeout_sec = 15;
    settings.auth_rest_sec = 1800;
  }
  std::string name() const override { return "finviz"; }
  std::string title() const override { return "Finviz Elite news export"; }
  SourceKind kind() const override { return SourceKind::Batch; }
  std::vector<Request> requests(const std::vector<std::string> &symbols, Ts since, Ts) const override {
    std::vector<Request> out;
    for(size_t i = 0; i < symbols.size(); i += static_cast<size_t>(settings.batch_size)) {
      std::vector<std::string> b(symbols.begin() + static_cast<long>(i),
                                 symbols.begin() + static_cast<long>(std::min(symbols.size(), i + settings.batch_size)));
      Request r;
      r.source = name();
      r.label = "finviz_news";
      r.url = "https://elite.finviz.com/news_export.ashx";   // public-endpoint: Finviz
      r.params = {{"v", "3"}, {"t", join(b, ",")}, {"auth", "{key:token}"}};
      r.key_record = "news/finviz";
      r.symbols = b;
      r.since = since;
      out.push_back(r);
    }
    return out;
  }
  ParseResult parse(const Request &req, const std::string &body, Ts now) const override {
    ParseResult res;
    std::string text = body.rfind("\xef\xbb\xbf", 0) == 0 ? body.substr(3) : body;
    size_t a = text.find_first_not_of(" \t\r\n");
    if(a != std::string::npos && text[a] == '<')
      return ParseResult{false, "finviz: an HTML page instead of the CSV export (token expired or not Elite?)", {}};
    auto rows = csv_rows(text);
    if(rows.empty()) return res;
    const auto &head = rows[0];
    auto col = [&](const std::vector<std::string> &r, const char *k) {
      for(size_t i = 0; i < head.size(); i++)
        if(head[i] == k) return i < r.size() ? r[i] : std::string();
      return std::string();
    };
    std::set<std::string> wanted;
    for(const auto &s : req.symbols) wanted.insert(upper(s));
    std::string since_s = iso_utc(req.since);
    for(size_t k = 1; k < rows.size(); k++) {
      const auto &r = rows[k];
      std::vector<std::string> tickers;
      std::string tk = col(r, "Ticker");
      size_t p = 0;
      while(p <= tk.size()) {
        size_t e = tk.find(',', p);
        if(e == std::string::npos) e = tk.size();
        std::string t = strip(tk.substr(p, e - p));
        if(!t.empty()) tickers.push_back(upper(t));
        p = e + 1;
      }
      if(!wanted.empty()) {
        if(!tickers.empty()) {
          std::vector<std::string> keep;
          for(auto &t : tickers)
            if(wanted.count(t)) keep.push_back(t);
          tickers = keep;
        } else if(wanted.size() == 1) tickers = {*wanted.begin()};
      }
      std::string cat = lower(col(r, "Category"));
      auto it = make_item("finviz", col(r, "Title"), When::of_text(col(r, "Date")), tickers, col(r, "Url"), "", col(r, "Source"),
                          cat == "press release" ? "press_release" : "news", nullptr, now);
      if(it && iso_utc(it->time) >= since_s) res.items.push_back(*it);
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_finviz() { return std::make_unique<Finviz>(); }
}  // namespace osa::news
