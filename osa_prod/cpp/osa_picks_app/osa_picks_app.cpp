// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/23/2026
// Date Last Modified: 11/23/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ------------- Program Description and Details ------------- //
// ----------------------------------------------------------- //
/*
This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.

osa_picks_app: the SIP picks with their technical ratings and their news, side by side, in C++ for osa_prod (the
twin of osa_public's Tk window python/osa_sip/osa_sip/picks_gui.py over pick_tech.py; personal 11/23/2026: every
window in PROD and DEV). The table lists every pick of the SIP lists (pre-market, day, after hours, overnight,
day trade top 10) with its gate verdict, checks passed, technical and news points; the panel shows the selected
pick's checks one by one, the verdict, the SIP trader's latest technical refusal of the ticker (its ledgers), and
its headlines and links (the row's news columns and the news database's by_symbol items). Read only: nothing
here trades; a double-click opens osa_manual_trade with the ticker in its ticket (nothing is sent).

  osa_picks_app [--data DIR] [--dump] [--snapshot FILE.png]
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/listctrl.h>
#include <wx/splitter.h>

#include <dlfcn.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "view_common.h"
#include "legal_notices.h"

namespace fs = std::filesystem;
using jt = nlohmann::json;

const char *VersionString = "1.0";
const char *ProgramDescription = "OSA picks: technical ratings and news (C++)";

static std::string g_data;

// ----------------------------------------------------------- //
// pick_tech.py
// ----------------------------------------------------------- //
namespace pt {

const std::string NEWS_NOT_CONFIGURED = "News not configured - see docs/automation/osa_news_manager.md (the desktop apps need your own news keys)";
const std::string NEWS_DOCS1 = "docs/automation/osa_news_manager.md";
const std::string NO_TECH = "no technical check recorded";
const std::vector<std::string> CHECKS = { "vwap", "hold", "rvol", "higher_lows", "extension", "rsi", "trend" };
const std::map<std::string, std::string> CHECK_NAMES = { { "vwap", "above VWAP" }, { "hold", "holds the gains" }, { "rvol", "relative volume" },
                                                         { "higher_lows", "higher lows" }, { "extension", "not overextended" },
                                                         { "rsi", "RSI not overbought" }, { "trend", "daily trend" } };
const std::vector<std::string> HEADLINE_COLUMNS = { "News_Hot_Title", "Latest_News", "Latest_Catalyst", "News_Title", "Headline" };
const std::string REPORTS = "screeners/sip/reports";
const std::vector<std::pair<std::string, std::string>> LISTS = {
  { "pre-market", REPORTS + "/sip_daytrade_top10_pre.csv" }, { "day", REPORTS + "/sip_daytrade_top10_regular.csv" },
  { "after hours", REPORTS + "/sip_daytrade_top10_post.csv" }, { "overnight", REPORTS + "/sip_daytrade_top10_night.csv" },
  { "day trade top 10", REPORTS + "/sip_daytrade_top10.csv" } };

using Row = std::map<std::string, std::string>;

static bool Exists(const fs::path &p) { std::error_code ec; return fs::exists(p, ec); }
static fs::path Pick(const fs::path &fresh, const fs::path &old) { return Exists(fresh) ? fresh : Exists(old) ? old : fresh; }

static std::string Home() { const char *h = getenv("HOME"); return h ? h : "."; }
// the news keys live in the encrypted secrets store (owner 12/10/2026: no plaintext key file; only whether it is there)
static fs::path NewsKeysFile() { const char *e = getenv("DRSECRETS_DIR"); return (e && *e ? fs::path(e) : fs::path(Home()) / ".drsecrets") / "drtrade_secrets.ehd"; }
static fs::path NewsTree(const std::string &data, const std::string &name)
{
  fs::path news = fs::absolute(fs::path(data) / "news");
  fs::path fresh = news.parent_path() / "db" / "news" / name, old = news / name;
  return Exists(fresh) ? fresh : Exists(old) ? old : fresh;
}
static bool NewsConfigured(const std::string &data)
{
  std::error_code ec;
  return fs::is_regular_file(NewsKeysFile(), ec) || fs::is_directory(NewsTree(data, "store"), ec);
}
// storage.full_path: the internal twin var/internal/<path under the root> when it exists (proc/internal before 11/02)
static fs::path FullPath(const std::string &data, const std::string &rel)
{
  fs::path twin = Pick(fs::path(data) / "var" / "internal", fs::path(data) / "proc" / "internal") / rel;
  return Exists(twin) ? twin : fs::path(data) / rel;
}
static fs::path ListFile(const std::string &data, const std::string &name, const std::string &pub)
{
  if(name == "overnight") {
    fs::path full = Pick(fs::path(data) / "var/osa_sip/night", fs::path(data) / "proc/osa_sip/night") / "sip_daytrade_top10_night_full.csv";
    if(Exists(full)) return full;
  }
  return FullPath(data, pub);
}

// csv.DictReader
static std::vector<std::vector<std::string>> ReadCsv(const std::string &text)
{
  std::vector<std::vector<std::string>> rows;
  std::vector<std::string> row;
  std::string f;
  bool q = false, any = false;
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(q) {
      if(c == '"') { if(i + 1 < text.size() && text[i + 1] == '"') { f += '"'; i++; } else q = false; }
      else f += c;
      continue;
    }
    if(c == '"') { q = true; any = true; }
    else if(c == ',') { row.push_back(f); f.clear(); any = true; }
    else if(c == '\r') {}
    else if(c == '\n') { if(any || !f.empty() || !row.empty()) { row.push_back(f); rows.push_back(row); } row.clear(); f.clear(); any = false; }
    else { f += c; any = true; }
  }
  if(any || !f.empty() || !row.empty()) { row.push_back(f); rows.push_back(row); }
  return rows;
}
static std::string Trim(const std::string &s)
{
  size_t b = s.find_first_not_of(" \t\r\n");
  if(b == std::string::npos) return "";
  return s.substr(b, s.find_last_not_of(" \t\r\n") - b + 1);
}
static std::string Upper(std::string s) { for(auto &c : s) c = (char)toupper((unsigned char)c); return s; }
static std::string Lower(std::string s) { for(auto &c : s) c = (char)tolower((unsigned char)c); return s; }

static std::vector<Row> ReadRows(const fs::path &p)
{
  std::ifstream f(p, std::ios::binary);
  std::vector<Row> out;
  if(!f) return out;
  std::stringstream ss;
  ss << f.rdbuf();
  auto rows = ReadCsv(ss.str());
  if(rows.empty()) return out;
  auto &head = rows[0];
  for(size_t i = 1; i < rows.size(); i++) {
    Row r;
    for(size_t k = 0; k < head.size(); k++) r[head[k]] = k < rows[i].size() ? rows[i][k] : "";
    if(Trim(r["Ticker"]).empty()) continue;
    out.push_back(r);
  }
  return out;
}

static std::vector<Row> Picks(const std::string &data)
{
  std::vector<Row> out;
  for(auto &l : LISTS) {
    fs::path p = ListFile(data, l.first, l.second);
    for(auto r : ReadRows(p)) {
      r["Ticker"] = Upper(Trim(r["Ticker"]));
      r["_List"] = l.first;
      r["_File"] = p.string();
      out.push_back(r);
    }
  }
  return out;
}

static bool Num(const std::string &s, double &v)
{
  std::string t = Trim(s);
  if(t.empty()) return false;
  char *e = nullptr;
  v = strtod(t.c_str(), &e);
  if(!e || *e) { std::string l = Lower(t); if(l == "nan" || l == "inf" || l == "-inf") return false; return false; }
  return v == v;
}
static int Bool(const std::string &s)     // 1 true, 0 false, -1 neither
{
  std::string l = Lower(Trim(s));
  if(l == "true" || l == "1" || l == "yes" || l == "pass") return 1;
  if(l == "false" || l == "0" || l == "no" || l == "fail") return 0;
  return -1;
}
static std::string G(double v) { char b[32]; snprintf(b, sizeof b, "%g", v); return b; }

struct Tech {
  bool recorded = false;
  int passed = -1;
  std::vector<std::pair<std::string, std::string>> checks;
  std::string passed_text, reasons, refusal, verdict;
  bool has_tp = false, has_np = false;
  double tp = 0, np = 0;
};
static std::string Get(const Row &r, const std::string &k) { auto it = r.find(k); return it == r.end() ? "" : it->second; }
static Tech TechOf(const Row &r)
{
  Tech t;
  std::map<std::string, std::string> found;
  std::stringstream ss(Get(r, "Tech_Checks"));
  std::string part;
  while(std::getline(ss, part, ';')) {
    part = Trim(part);
    size_t eq = part.find('=');
    std::string name = part.substr(0, eq), st = eq == std::string::npos ? "" : part.substr(eq + 1);
    if(std::find(CHECKS.begin(), CHECKS.end(), name) != CHECKS.end() && (st == "pass" || st == "fail" || st == "na")) found[name] = st;
  }
  for(auto &c : CHECKS) if(found.count(c)) t.checks.push_back({ c, found[c] });
  t.passed = Bool(Get(r, "Tech_Pass"));
  t.recorded = !t.checks.empty() || t.passed >= 0;
  t.passed_text = Trim(Get(r, "Tech_Passed"));
  t.reasons = Trim(Get(r, "Tech_Reasons"));
  t.refusal = Trim(Get(r, "Tech_Refusal"));
  t.has_tp = Num(Get(r, "Tech_Points"), t.tp);
  t.has_np = Num(Get(r, "News_Points"), t.np);
  if(!t.recorded) t.verdict = NO_TECH;
  else if(t.passed == 1) t.verdict = "passed: listed and tradable" + (t.passed_text.empty() ? "" : " (" + t.passed_text + " checks)");
  else t.verdict = "refused: " + (t.refusal.empty() ? std::string("technical check failed") : t.refusal);
  return t;
}
static std::string PointsText(const Tech &t)
{
  return "technical " + (t.has_tp ? G(t.tp) : "n/a") + " vs news " + (t.has_np ? G(t.np) : "n/a");
}

struct Refusal { std::string time, reason, mode, api; bool night = false; };
static bool IsTechnical(const std::string &reason)
{
  std::string l = Lower(Trim(reason));
  return l.rfind("technical check", 0) == 0 || l.rfind("insufficient technical data", 0) == 0;
}
static std::vector<fs::path> LedgerFiles(const std::string &data, size_t days = 5)
{
  std::vector<fs::path> out;
  fs::path root = fs::path(data) / "trading";
  std::error_code ec;
  if(!fs::is_directory(root, ec)) return out;
  std::vector<fs::path> apis;
  for(auto &e : fs::directory_iterator(root, ec)) if(e.is_directory(ec)) apis.push_back(e.path());
  std::sort(apis.begin(), apis.end());
  for(auto &api : apis) {
    std::vector<fs::path> modes;
    for(auto &e : fs::directory_iterator(api, ec)) if(e.is_directory(ec)) modes.push_back(e.path());
    std::sort(modes.begin(), modes.end());
    for(auto &m : modes)
      for(auto folder : { m, m / "night" }) {
        if(!fs::is_directory(folder, ec)) continue;
        std::vector<fs::path> files;
        static const std::regex re(R"(\d{4}-\d{2}-\d{2}\.jsonl)");   // ????-??-??.jsonl
        for(auto &e : fs::directory_iterator(folder, ec)) {
          std::string n = e.path().filename().string();
          if(n.size() == 16 && n.compare(10, 6, ".jsonl") == 0 && n[4] == '-' && n[7] == '-') files.push_back(e.path());
        }
        std::sort(files.begin(), files.end());
        size_t from = files.size() > days ? files.size() - days : 0;
        for(size_t i = from; i < files.size(); i++) out.push_back(files[i]);
      }
  }
  return out;
}
static bool LatestRefusal(const std::string &data, const std::string &ticker_in, Refusal &best)
{
  std::string ticker = Upper(Trim(ticker_in));
  if(ticker.empty()) return false;
  bool have = false;
  for(auto &p : LedgerFiles(data)) {
    std::ifstream f(p);
    std::string line;
    while(std::getline(f, line)) {
      if(line.find("\"refused\"") == std::string::npos || line.find(ticker) == std::string::npos) continue;
      jt r = jt::parse(line, nullptr, false);
      if(!r.is_object() || r.value("event", std::string()) != "refused") continue;
      std::string tk = r.contains("ticker") && r["ticker"].is_string() ? Upper(r["ticker"].get<std::string>()) : "";
      std::string reason = r.contains("reason") ? (r["reason"].is_string() ? r["reason"].get<std::string>() : r["reason"].dump()) : "None";
      if(tk != ticker || !IsTechnical(reason)) continue;
      bool night = p.parent_path().filename() == "night";
      fs::path mode_dir = night ? p.parent_path().parent_path() : p.parent_path();
      Refusal hit{ r.contains("time") && r["time"].is_string() ? r["time"].get<std::string>() : "", reason,
                   mode_dir.filename().string(), mode_dir.parent_path().filename().string(), night };
      if(!have || hit.time >= best.time) { best = hit; have = true; }
    }
  }
  return have;
}

static std::vector<std::pair<std::string, std::string>> RowHeadlines(const Row &r)
{
  static const std::regex link(R"(https?://[^\s;,)]+)");
  std::vector<std::pair<std::string, std::string>> out;
  std::set<std::string> seen;
  std::string url = Trim(Get(r, "News_URL"));
  for(auto &col : HEADLINE_COLUMNS) {
    std::string text = Trim(Get(r, col));
    if(text.empty() || Lower(text) == "nan" || seen.count(text)) continue;
    seen.insert(text);
    std::smatch m;
    out.push_back({ text, std::regex_search(text, m, link) ? m[0].str() : (col == "News_Hot_Title" ? url : "") });
  }
  if(!url.empty()) {
    bool there = false;
    for(auto &x : out) if(x.second == url) there = true;
    if(!there) out.push_back({ url, url });
  }
  return out;
}

struct Item { std::string time, title, url, publisher, rating; };
static std::vector<Item> StoreHeadlines(const std::string &data, const std::string &ticker, size_t limit = 5)
{
  std::string safe;
  for(char c : Upper(ticker)) safe += (isalnum((unsigned char)c) || c == '.' || c == '-' || c == '^') ? c : '_';
  std::ifstream f(NewsTree(data, "by_symbol") / (safe + ".json"));
  std::vector<Item> out;
  if(!f) return out;
  std::stringstream ss;
  ss << f.rdbuf();
  jt items = jt::parse(ss.str(), nullptr, false);
  if(!items.is_array()) return out;
  size_t n = 0;
  for(auto &i : items) {
    if(n++ >= limit) break;
    if(!i.is_object() || !i.contains("title") || i["title"].is_null() || (i["title"].is_string() && i["title"].get<std::string>().empty())) continue;
    auto s = [&](const char *k) { return i.contains(k) && !i[k].is_null() ? (i[k].is_string() ? i[k].get<std::string>() : i[k].dump()) : std::string(); };
    out.push_back({ s("time"), s("title"), s("url"), s("publisher"), s("rating") });
  }
  return out;
}

using Parts = std::vector<std::pair<std::string, std::string>>;
static Parts Describe(const Row *row, const Refusal *refusal, bool news_ok, const std::vector<Item> &store, std::string ticker)
{
  Parts p;
  if(row) ticker = Get(*row, "Ticker");
  if(!news_ok) p.push_back({ NEWS_NOT_CONFIGURED + "\n", "warn" });
  if(ticker.empty()) { p.push_back({ "Pick a row or enter a ticker to see its technical check and news.\n", "dim" }); return p; }
  if(!row) { p.push_back({ ticker + "\n", "h" }); p.push_back({ "not on any SIP list now: " + NO_TECH + "\n", "dim" }); }
  else {
    Tech t = TechOf(*row);
    std::string rank = Get(*row, "DT_Rank");
    p.push_back({ ticker + "  (" + Get(*row, "_List") + (rank.empty() ? "" : ", rank " + rank) + ")\n", "h" });
    p.push_back({ "Technical check\n", "b" });
    if(!t.recorded) p.push_back({ "  " + NO_TECH + " (a list from before the technical gate)\n", "dim" });
    else {
      for(auto &c : t.checks) {
        char b[160];
        auto it = CHECK_NAMES.find(c.first);
        snprintf(b, sizeof b, "  %-12s %-5s %s\n", c.first.c_str(), c.second.c_str(), it == CHECK_NAMES.end() ? "" : it->second.c_str());
        p.push_back({ b, c.second == "pass" ? "ok" : c.second == "fail" ? "err" : "dim" });
      }
      if(!t.reasons.empty()) p.push_back({ "  " + t.reasons + "\n", "dim" });
    }
    p.push_back({ "Points\n", "b" });
    p.push_back({ "  " + PointsText(t) + "\n", "" });
    p.push_back({ "Gate verdict\n", "b" });
    p.push_back({ "  " + t.verdict + "\n", t.passed == 1 ? "ok" : (t.recorded ? "err" : "dim") });
  }
  p.push_back({ "SIP trader's latest technical refusal\n", "b" });
  if(refusal) {
    std::string tm = refusal->time;
    std::replace(tm.begin(), tm.end(), 'T', ' ');
    p.push_back({ "  " + tm.substr(0, 16) + "  " + refusal->api + " " + refusal->mode + (refusal->night ? " overnight" : "") + ": " + refusal->reason + "\n", "err" });
  }
  else p.push_back({ "  none in the latest ledgers\n", "dim" });
  p.push_back({ "Headlines\n", "b" });
  std::vector<std::pair<std::string, std::string>> lines;
  if(row) lines = RowHeadlines(*row);
  for(auto &l : lines) {
    p.push_back({ "  " + l.first + "\n", "" });
    if(!l.second.empty() && l.second != l.first) { p.push_back({ "    ", "" }); p.push_back({ l.second, "link" }); p.push_back({ "\n", "" }); }
  }
  for(auto &i : store) {
    std::string tm = i.time.substr(0, 16);
    std::replace(tm.begin(), tm.end(), 'T', ' ');
    p.push_back({ "  " + tm + "  " + i.title + (i.rating.empty() ? "" : "  [" + i.rating + "]") + (i.publisher.empty() ? "" : "  " + i.publisher) + "\n", "" });
    if(!i.url.empty()) { p.push_back({ "    ", "" }); p.push_back({ i.url, "link" }); p.push_back({ "\n", "" }); }
  }
  if(lines.empty() && store.empty())
    p.push_back({ "  " + (news_ok ? std::string("no headlines for this pick") : "none: " + NEWS_DOCS1 + " sets up the news") + "\n", "dim" });
  return p;
}

// one table row: list, rank, ticker, verdict, checks, tech pts, news pts, reasons / refusal, headline
static std::vector<std::string> TableRow(const Row &r, std::string &verdict)
{
  Tech t = TechOf(r);
  verdict = t.passed == 1 ? "passed" : (t.recorded ? "refused" : "not checked");
  auto heads = RowHeadlines(r);
  std::string why = verdict == "refused" ? t.refusal : t.reasons;
  if(why.empty()) why = t.recorded ? "" : NO_TECH;
  return { Get(r, "_List"), Get(r, "DT_Rank"), Get(r, "Ticker"), verdict, t.passed_text, t.has_tp ? G(t.tp) : "", t.has_np ? G(t.np) : "", why,
           heads.empty() ? "" : heads[0].first };
}

}  // namespace pt

// ----------------------------------------------------------- //
// the window
// ----------------------------------------------------------- //
static const std::vector<std::pair<const char *, int>> COLUMNS = { { "list", 110 }, { "rank", 45 }, { "ticker", 70 }, { "verdict", 90 }, { "checks", 60 },
                                                                   { "tech pts", 65 }, { "news pts", 65 }, { "reasons / refusal", 330 }, { "headline", 420 } };

static std::string BinDir()
{
  char exe[4096];
  ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
  if(n <= 0) return ".";
  std::string p(exe, (size_t)n);
  return p.substr(0, p.rfind('/'));
}

class PicksFrame : public wxFrame {
public:
  PicksFrame() : wxFrame(nullptr, wxID_ANY, "OSA picks: technical ratings and news")
  {
    osamon::SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    wxPanel *root = new wxPanel(this);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    wxButton *refresh = new wxButton(root, wxID_ANY, "Refresh");
    refresh->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Refresh(); });
    bar->Add(refresh, 0, wxALIGN_CENTER_VERTICAL);
    refused_only_ = new wxCheckBox(root, wxID_ANY, "Refused only");
    refused_only_->Bind(wxEVT_CHECKBOX, [this](wxCommandEvent &) { Refresh(); });
    bar->Add(refused_only_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 10);
    summary_ = new wxStaticText(root, wxID_ANY, "");
    bar->Add(summary_, 1, wxALIGN_CENTER_VERTICAL | wxLEFT, 10);
    top->Add(bar, 0, wxEXPAND | wxALL, 6);
    note_ = new wxStaticText(root, wxID_ANY, "");
    note_->SetForegroundColour(wxColour(0x9a, 0x5b, 0x00));
    top->Add(note_, 0, wxEXPAND | wxLEFT, 8);
    wxSplitterWindow *split = new wxSplitterWindow(root, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE | wxSP_3D);
    list_ = new wxListCtrl(split, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    for(auto &c : COLUMNS) list_->AppendColumn(c.first, wxLIST_FORMAT_LEFT, c.second);
    list_->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &) { ShowPanel(); });
    list_->Bind(wxEVT_LIST_ITEM_ACTIVATED, [this](wxListEvent &) { Opened(); });
    panel_ = new wxTextCtrl(split, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2 | wxTE_AUTO_URL);
    panel_->Bind(wxEVT_TEXT_URL, [this](wxTextUrlEvent &e) {
      if(!e.GetMouseEvent().LeftUp()) return;
      wxString url = panel_->GetRange(e.GetURLStart(), e.GetURLEnd());
      if(url.StartsWith("http://") || url.StartsWith("https://")) wxLaunchDefaultBrowser(url);
    });
    split->SplitHorizontally(list_, panel_, 360);
    split->SetMinimumPaneSize(80);
    top->Add(split, 1, wxEXPAND | wxALL, 4);
    root->SetSizer(top);
    CreateStatusBar();
    SetStatusText(wxString::FromUTF8(g_data + "   double-click a pick: a manual trade ticket for it (nothing is sent)"));
    SetSize(wxSize(1400, 850));
    Centre();
    Refresh();
  }

private:
  void Refresh()
  {
    long keep = list_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
    std::string keep_t = keep >= 0 && keep < (long)shown_.size() ? pt::Get(rows_[(size_t)shown_[(size_t)keep]], "Ticker") : "";
    list_->DeleteAllItems();
    rows_ = pt::Picks(g_data);
    shown_.clear();
    news_ok_ = pt::NewsConfigured(g_data);
    note_->SetLabel(news_ok_ ? "" : wxString::FromUTF8(pt::NEWS_NOT_CONFIGURED));
    long refused = 0, sel = -1;
    for(size_t i = 0; i < rows_.size(); i++) {
      pt::Tech t = pt::TechOf(rows_[i]);
      if(refused_only_->GetValue() && (t.passed == 1 || !t.recorded)) continue;
      if(t.recorded && t.passed != 1) refused++;
      std::string verdict;
      auto cells = pt::TableRow(rows_[i], verdict);
      long it = list_->InsertItem((long)shown_.size(), wxString::FromUTF8(cells[0]));
      for(size_t c = 1; c < cells.size(); c++) list_->SetItem(it, (long)c, wxString::FromUTF8(cells[c]));
      if(verdict == "refused") list_->SetItemTextColour(it, wxColour(0xb0, 0x00, 0x20));
      else if(verdict == "not checked") list_->SetItemTextColour(it, wxColour(0x77, 0x77, 0x77));
      if(!keep_t.empty() && sel < 0 && pt::Get(rows_[i], "Ticker") == keep_t) sel = it;
      shown_.push_back((long)i);
    }
    summary_->SetLabel(wxString::FromUTF8(rows_.empty() ? "no SIP lists in " + g_data + "/" + pt::REPORTS
                                                        : std::to_string(shown_.size()) + " picks, " + std::to_string(refused) + " refused by the technical gate"));
    if(sel < 0 && !shown_.empty()) sel = 0;
    if(sel >= 0) list_->SetItemState(sel, wxLIST_STATE_SELECTED | wxLIST_STATE_FOCUSED, wxLIST_STATE_SELECTED | wxLIST_STATE_FOCUSED);
    ShowPanel();
  }
  const pt::Row *Selected()
  {
    long i = list_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
    return i >= 0 && i < (long)shown_.size() ? &rows_[(size_t)shown_[(size_t)i]] : nullptr;
  }
  void ShowPanel()
  {
    const pt::Row *r = Selected();
    std::string ticker = r ? pt::Get(*r, "Ticker") : "";
    pt::Refusal ref;
    bool have = !ticker.empty() && pt::LatestRefusal(g_data, ticker, ref);
    auto items = !ticker.empty() && news_ok_ ? pt::StoreHeadlines(g_data, ticker) : std::vector<pt::Item>{};
    auto parts = pt::Describe(r, have ? &ref : nullptr, news_ok_, items, ticker);
    panel_->Clear();
    for(auto &p : parts) {
      wxColour c = p.second == "err" ? wxColour(0xb0, 0x00, 0x20) : p.second == "ok" ? wxColour(0x0b, 0x6e, 0x4f) : p.second == "warn" ? wxColour(0x9a, 0x5b, 0x00)
                 : p.second == "dim" ? wxColour(0x77, 0x77, 0x77) : p.second == "link" ? wxColour(0x1a, 0x5f, 0xb4) : GetForegroundColour();
      wxTextAttr a(c);
      if(p.second == "h" || p.second == "b") a.SetFontWeight(wxFONTWEIGHT_BOLD);
      if(p.second == "link") a.SetFontUnderlined(true);
      panel_->SetDefaultStyle(a);
      panel_->AppendText(wxString::FromUTF8(p.first));
    }
    panel_->ShowPosition(0);
  }
  void Opened()
  {
    const pt::Row *r = Selected();
    if(!r) return;
    std::string mt = BinDir() + "/osa_manual_trade";
    if(access(mt.c_str(), X_OK) != 0) { SetStatusText("no osa_manual_trade next to this program"); return; }
    std::vector<std::string> argv = { mt, "--ticker=" + pt::Get(*r, "Ticker") };
    std::vector<const char *> args;
    for(auto &a : argv) args.push_back(a.c_str());
    args.push_back(nullptr);
    long pid = wxExecute(args.data(), wxEXEC_ASYNC);
    SetStatusText(wxString::FromUTF8(pid > 0 ? "manual trade ticket for " + pt::Get(*r, "Ticker") + " (nothing is sent)" : "cannot start osa_manual_trade"));
  }

  std::vector<pt::Row> rows_;
  std::vector<long> shown_;
  bool news_ok_ = false;
  wxCheckBox *refused_only_;
  wxStaticText *summary_, *note_;
  wxListCtrl *list_;
  wxTextCtrl *panel_;
};

static std::string g_snapshot;

class PicksApp : public wxApp {
public:
  bool OnInit() override
  {
    wxInitAllImageHandlers();
    SetAppName("osa_prod_picks");
    osamon::pal.Load();
    PicksFrame *f = new PicksFrame();
    f->Show();
    if(!g_snapshot.empty()) {
      snap_.Bind(wxEVT_TIMER, [this, f](wxTimerEvent &) {
        snap_.Stop();
        wxYield();
        bool ok = false;   // GTK: the window's own pixels (a screen grab is black on Wayland)
        void *get_window = dlsym(RTLD_DEFAULT, "gtk_widget_get_window"), *from_window = dlsym(RTLD_DEFAULT, "gdk_pixbuf_get_from_window"),
             *save = dlsym(RTLD_DEFAULT, "gdk_pixbuf_save");
        if(get_window && from_window && save && f->GetHandle()) {
          void *gw = ((void *(*)(void *))get_window)(f->GetHandle());
          wxSize cs = f->GetSize();
          void *pix = gw ? ((void *(*)(void *, int, int, int, int))from_window)(gw, 0, 0, cs.x, cs.y) : nullptr;
          if(pix) ok = ((int (*)(void *, const char *, const char *, void **, ...))save)(pix, g_snapshot.c_str(), "png", nullptr, nullptr) != 0;
        }
        std::cerr << (ok ? "Snapshot written: " : "ERROR - Cannot write ") << g_snapshot << "\n";
        code_ = ok ? 0 : 1;
        f->Destroy();
      });
      snap_.Start(2000);
    }
    return true;
  }
  int OnExit() override { return code_; }
  int code_ = 0;
  wxTimer snap_;
};
wxIMPLEMENT_APP_NO_MAIN(PicksApp);

// --dump: every table row (tab separated) and the panel of every pick, as text (no display)
static int Dump()
{
  auto rows = pt::Picks(g_data);
  bool news_ok = pt::NewsConfigured(g_data);
  std::cout << "== picks (" << rows.size() << ") news " << (news_ok ? "configured" : "not configured") << "\n";
  for(auto &r : rows) {
    std::string v;
    auto cells = pt::TableRow(r, v);
    std::string line;
    for(size_t i = 0; i < cells.size(); i++) line += (i ? "\t" : "") + cells[i];
    std::cout << line << "\n";
  }
  for(auto &r : rows) {
    std::string t = pt::Get(r, "Ticker");
    pt::Refusal ref;
    bool have = pt::LatestRefusal(g_data, t, ref);
    auto items = news_ok ? pt::StoreHeadlines(g_data, t) : std::vector<pt::Item>{};
    std::cout << "== panel " << pt::Get(r, "_List") << " " << t << "\n";
    for(auto &p : pt::Describe(&r, have ? &ref : nullptr, news_ok, items, t)) std::cout << p.first;
  }
  return 0;
}

int main(int argc, char **argv)
{
  if(!getenv("TZ")) setenv("TZ", "America/New_York", 1);
  bool dump = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    bool has = eq != std::string::npos;
    if(has) { v = a.substr(eq + 1); a.erase(eq); }
    auto value = [&]() -> std::string { if(has) return v; if(i + 1 < argc) return argv[++i]; return ""; };
    if(a == "--help" || a == "-h") { std::cout << "osa_picks_app [--data DIR] [--dump] [--snapshot FILE.png]\n"; return 0; }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--data" || a == "--data-dir") g_data = value();
    else if(a == "--snapshot") g_snapshot = value();
    else if(a == "--dump") dump = true;
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; return 1; }
  }
  if(g_data.empty()) { const char *d = getenv("OSA_DATA"); g_data = d && *d ? d : pt::Home() + "/osa_data"; }
  if(dump) return Dump();
  if(void *fn = dlsym(RTLD_DEFAULT, "g_set_prgname")) ((void (*)(const char *))fn)("osa_prod_picks");
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
