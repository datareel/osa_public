// SPDX-License-Identifier: GPL-3.0-or-later
#include "tam_watchlist.h"

#include <map>

#include "json_io.h"
#include "tam_render.h"

namespace osa::tamr {

std::vector<std::string> write_watchlist_pages(const std::string &out_root, const std::vector<WatchListFile> &lists, const std::string &generated,
                                               const std::string &run_info, const LogFn &log) {
  std::vector<std::string> files;
  const fs::path all = fs::path(out_root) / "all_stocks";
  std::string csv;
  if(!osa::read_text((all / "summary_reports" / "all_stocks_summary.csv").string(), csv)) {
    if(log) log("WARNING", "watch list pages: no all_stocks_summary.csv");
    return files;
  }
  const Frame summary = read_csv(csv, {"Ticker"});
  // <stem>.inc.html (the include file) and <stem>.html (a page of its own)
  auto write = [&](const fs::path &dir, const std::string &stem, const std::string &title, const std::string &about, const std::string &frag) {
    std::error_code ec;
    fs::create_directories(dir, ec);
    const std::string css = (all / "css" / css_file_name()).lexically_relative(dir).generic_string();
    for(const auto &f : {std::make_pair(dir / (stem + ".inc.html"), frag), std::make_pair(dir / (stem + ".html"), standalone_page(title, frag, css, about))}) {
      if(write_page(f.first, f.second, log)) files.push_back(f.first.string());
      else if(log) log("ERROR", "cannot write " + f.first.string());
    }
  };
  std::map<std::string, std::vector<ListPage>> users;
  for(const WatchListFile &l : lists) {
    const fs::path dir = fs::path(out_root) / "profiles" / l.user / "reports";
    const ListPage page{l.name, l.tickers, dir / (l.stem + ".html")};
    write(dir, l.stem, l.name, "OSA TAM trend summary of the " + l.name + " watch list (" + std::to_string(l.tickers.size()) + " tickers)",
          render_watchlist(summary, page, all, l.user, generated));
    users[l.user].push_back(page);
  }
  for(const auto &u : users) {
    const fs::path dir = fs::path(out_root) / "profiles" / u.first / "reports";
    write(dir, "index", u.first + " watch lists", "OSA TAM watch lists of the " + u.first + " profile", render_index(summary, u.first, u.second, all, dir, generated, run_info));
  }
  return files;
}

}  // namespace osa::tamr
