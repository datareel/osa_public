/*
Copyright (c) 2022-2026 DataReel Software Development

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
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// ----------------------------------------------------------- //
// launcher_config.h: the OSA app launcher's plain text configuration, no GUI (osa_launcher.cpp draws it;
// osa_launcher --list / --check print it, so the tests need no display).
//
// The file (~/.config/osa/osa_prod_launcher.cfg, written from <repo>/automate/osa_launcher.example.cfg on the
// first run) has one section per app, in the order the tiles show:
//
//   [launcher]
//   title = OSA prod apps
//
//   [OSA SIP Trader Flow]
//   command = {repo}/cpp/bin/osa_trader_flow
//   description = What the SIP trader is doing, ticker by ticker
//   group = Monitor
//   label = FLOW
//   added = 2026-11-23
//
//   command      what to run, split like a shell line ("..." or '...' around an argument with spaces);
//                {repo} = the osa_prod checkout ($OSA_REPO, default ~/git/osa_prod), {home} = the home folder,
//                {data} = $OSA_DATA (default ~/osa_data); a leading ~/ is the home folder
//   description  one line shown when the mouse is over the tile (optional)
//   group        the tile's group (optional, default Apps): a group's tiles share a colour, groups keep the order
//   label        the big letters on the tile (optional; else the example's label, else letters from the name)
//   added        the day an app joined the example: an existing configuration gets it once, at the next start
//                (<config>.offered lists the apps offered, so an app the owner deletes stays deleted)
//
// Lines starting with # or ; are comments. The same format as osa_public's Python launcher (osa_launcher.ini),
// with osa_prod's {repo}: the two launchers keep separate files.
// ----------------------------------------------------------- //
#ifndef __OSA_LAUNCHER_CONFIG_HPP__
#define __OSA_LAUNCHER_CONFIG_HPP__

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include <unistd.h>

namespace osalaunch {

namespace fs = std::filesystem;

inline std::string Home()
{
  const char *h = getenv("HOME");
  return h && *h ? h : ".";
}

inline std::string RepoDir()
{
  const char *r = getenv("OSA_REPO");
  return r && *r ? r : Home() + "/git/osa_prod";
}

inline std::string DataDir()
{
  const char *d = getenv("OSA_DATA");
  return d && *d ? d : Home() + "/osa_data";
}

inline std::string ConfigFile()
{
  const char *c = getenv("OSA_LAUNCHER_CONFIG");
  return c && *c ? c : Home() + "/.config/osa/osa_prod_launcher.cfg";
}

inline std::string ExampleFile() { return RepoDir() + "/automate/osa_launcher.example.cfg"; }
inline std::string LogDir() { return Home() + "/.cache/osa_prod_launcher"; }
inline std::string OfferedFile(const std::string &cfg) { return fs::path(cfg).replace_extension(".offered").string(); }
inline std::string WindowFile(const std::string &cfg)
{
  fs::path p(cfg);
  return (p.parent_path() / (p.stem().string() + ".window")).string();
}

inline std::string Trim(const std::string &s)
{
  size_t b = s.find_first_not_of(" \t\r\n");
  if(b == std::string::npos) return "";
  size_t e = s.find_last_not_of(" \t\r\n");
  return s.substr(b, e - b + 1);
}

struct App {
  std::string name, command, description, group = "Apps", label, added;
};

struct Config {
  std::map<std::string, std::string> launcher;   // the [launcher] section
  std::vector<App> apps;                         // the file's order
  std::vector<std::string> errors;               // "line N: ..." for lines it could not read
  std::string Title() const
  {
    auto it = launcher.find("title");
    return it == launcher.end() || it->second.empty() ? "OSA prod apps" : it->second;
  }
};

// Reads the configuration text (never throws: a bad line is in errors and skipped)
inline Config ParseConfig(const std::string &text)
{
  Config c;
  std::istringstream in(text);
  std::string line, section;
  App *app = nullptr;
  int n = 0;
  std::set<std::string> names;
  while(std::getline(in, line)) {
    n++;
    std::string t = Trim(line);
    if(t.empty() || t[0] == '#' || t[0] == ';') continue;
    if(t[0] == '[') {
      size_t e = t.find(']');
      if(e == std::string::npos || e < 2) { c.errors.push_back("line " + std::to_string(n) + ": a section without ]"); app = nullptr; section.clear(); continue; }
      section = Trim(t.substr(1, e - 1));
      if(section == "launcher") { app = nullptr; continue; }
      if(names.count(section)) { c.errors.push_back("line " + std::to_string(n) + ": [" + section + "] again (the first one is kept)"); app = nullptr; section = "\x01"; continue; }
      names.insert(section);
      c.apps.push_back(App());
      app = &c.apps.back();
      app->name = section;
      continue;
    }
    size_t eq = t.find('=');
    if(eq == std::string::npos) eq = t.find(':');
    if(eq == std::string::npos) { c.errors.push_back("line " + std::to_string(n) + ": not key = value"); continue; }
    std::string k = Trim(t.substr(0, eq)), v = Trim(t.substr(eq + 1));
    for(char &ch : k) ch = (char)std::tolower((unsigned char)ch);
    if(section == "launcher") { c.launcher[k] = v; continue; }
    if(!app) { if(section != "\x01") c.errors.push_back("line " + std::to_string(n) + ": " + k + " outside a section"); continue; }
    if(k == "command") app->command = v;
    else if(k == "description") app->description = v;
    else if(k == "group") app->group = v.empty() ? "Apps" : v;
    else if(k == "label") app->label = v;
    else if(k == "added") app->added = v;
    // other keys (an old columns line, a future key) are ignored
  }
  return c;
}

inline bool ReadText(const std::string &path, std::string &out)
{
  std::ifstream f(path, std::ios::binary);
  if(!f) return false;
  std::ostringstream s;
  s << f.rdbuf();
  out = s.str();
  return true;
}

// The whole file through a temp file renamed into place (a reader never sees half of it)
inline bool WriteAtomic(const std::string &path, const std::string &text)
{
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  std::string tmp = (fs::path(path).parent_path() / ("." + fs::path(path).filename().string() + "." +
                                                     std::to_string(getpid()) + ".tmp")).string();
  {
    std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
    if(!f) return false;
    f << text;
    if(!f.good()) { f.close(); fs::remove(tmp, ec); return false; }
  }
  fs::rename(tmp, path, ec);
  if(ec) { fs::remove(tmp, ec); return false; }
  return true;
}

inline Config ReadConfig(const std::string &path)
{
  std::string text;
  if(!ReadText(path, text)) { Config c; c.errors.push_back("cannot read " + path); return c; }
  return ParseConfig(text);
}

inline std::string AppSection(const App &a)
{
  std::string s = "\n[" + a.name + "]\ncommand = " + a.command + "\n";
  if(!a.description.empty()) s += "description = " + a.description + "\n";
  s += "group = " + (a.group.empty() ? std::string("Apps") : a.group) + "\n";
  if(!a.label.empty()) s += "label = " + a.label + "\n";
  return s;
}

// Adds an app at the end of the file (comments and order kept; the old file kept as <file>.bak).
// Returns "" when done, else why not.
inline std::string AddApp(const std::string &path, const App &a)
{
  if(Trim(a.name).empty() || a.name.find_first_of("[]\n") != std::string::npos) return "the name is empty or has [ ] in it";
  if(Trim(a.command).empty()) return "the command is empty";
  std::string text;
  ReadText(path, text);
  Config c = ParseConfig(text);
  for(const App &x : c.apps) if(x.name == a.name) return "there is already an app named " + a.name;
  if(!text.empty() && !WriteAtomic(path + ".bak", text)) return "cannot write " + path + ".bak";
  if(!text.empty() && text.back() != '\n') text += "\n";
  return WriteAtomic(path, text + AppSection(a)) ? "" : "cannot write " + path;
}

// Appends the example's apps marked "added" that the configuration does not have and was never offered (each
// once: an app the owner deletes is not added again). Returns their names.
inline std::vector<std::string> MergeNewApps(const std::string &path, const std::string &example)
{
  std::vector<std::string> added;
  std::string etext;
  if(!ReadText(example, etext)) return added;
  Config ex = ParseConfig(etext);
  std::set<std::string> offered;
  std::string otext;
  if(ReadText(OfferedFile(path), otext)) {
    std::istringstream in(otext);
    std::string l;
    while(std::getline(in, l)) if(!Trim(l).empty()) offered.insert(Trim(l));
  }
  Config have = ReadConfig(path);
  std::set<std::string> names;
  for(const App &a : have.apps) names.insert(a.name);
  bool any = false;
  for(const App &a : ex.apps) {
    if(a.added.empty() || offered.count(a.name)) continue;
    if(!names.count(a.name) && AddApp(path, a).empty()) added.push_back(a.name);
    offered.insert(a.name);
    any = true;
  }
  if(any) {
    std::string out;
    for(const std::string &n : offered) out += n + "\n";
    WriteAtomic(OfferedFile(path), out);
  }
  return added;
}

// The configuration file, written from the example on the first run; later, the example's new apps
inline std::string EnsureConfig(const std::string &path, const std::string &example)
{
  std::error_code ec;
  if(!fs::exists(path, ec)) {
    std::string text;
    if(!ReadText(example, text)) text = "[launcher]\ntitle = OSA prod apps\n";
    WriteAtomic(path, text);
    // the first copy has every app: mark the example's "added" apps as offered
    Config ex = ParseConfig(text);
    std::string out;
    for(const App &a : ex.apps) if(!a.added.empty()) out += a.name + "\n";
    if(!out.empty()) WriteAtomic(OfferedFile(path), out);
  }
  else MergeNewApps(path, example);
  return path;
}

// {repo}, {home}, {data} filled in, ~/ expanded, then split like a shell line (quotes and backslashes).
// ok false: an unclosed quote.
inline std::vector<std::string> Argv(const std::string &command, bool *ok = nullptr)
{
  std::string t;
  for(size_t i = 0; i < command.size();) {
    if(command.compare(i, 6, "{repo}") == 0) { t += RepoDir(); i += 6; }
    else if(command.compare(i, 6, "{home}") == 0) { t += Home(); i += 6; }
    else if(command.compare(i, 6, "{data}") == 0) { t += DataDir(); i += 6; }
    else t += command[i++];
  }
  std::vector<std::string> out;
  std::string cur;
  bool have = false, good = true;
  char q = 0;
  for(size_t i = 0; i < t.size(); i++) {
    char ch = t[i];
    if(q) {
      if(ch == q) q = 0;
      else if(ch == '\\' && q == '"' && i + 1 < t.size() && (t[i + 1] == '"' || t[i + 1] == '\\')) cur += t[++i];
      else cur += ch;
    }
    else if(ch == '"' || ch == '\'') { q = ch; have = true; }
    else if(ch == '\\' && i + 1 < t.size()) { cur += t[++i]; have = true; }
    else if(std::isspace((unsigned char)ch)) { if(have) { out.push_back(cur); cur.clear(); have = false; } }
    else { cur += ch; have = true; }
  }
  if(q) good = false;
  if(have) out.push_back(cur);
  for(std::string &a : out) if(a.rfind("~/", 0) == 0) a = Home() + a.substr(1);
  if(ok) *ok = good;
  return out;
}

inline bool OnPath(const std::string &prog)
{
  const char *p = getenv("PATH");
  std::string path = p ? p : "";
  std::stringstream ss(path);
  std::string d;
  while(std::getline(ss, d, ':')) {
    if(d.empty()) d = ".";
    std::string f = d + "/" + prog;
    if(access(f.c_str(), X_OK) == 0) return true;
  }
  return false;
}

// Why the app cannot start ("" when it can)
inline std::string Problem(const App &a)
{
  bool ok = true;
  std::vector<std::string> argv = Argv(a.command, &ok);
  if(!ok) return "the command has a quote that is not closed";
  if(argv.empty()) return "no command";
  const std::string &prog = argv[0];
  if(prog.find('/') != std::string::npos) {
    std::error_code ec;
    if(!fs::exists(prog, ec)) return prog + " is not there";
    if(access(prog.c_str(), X_OK) != 0) return prog + " is not executable";
  }
  else if(!OnPath(prog)) return prog + " is not on the PATH";
  return "";
}

// The command lines of the running processes (/proc)
inline std::vector<std::vector<std::string>> ProcessCommands()
{
  std::vector<std::vector<std::string>> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator("/proc", ec)) {
    std::string n = e.path().filename().string();
    if(n.empty() || !std::all_of(n.begin(), n.end(), ::isdigit)) continue;
    std::string raw;
    if(!ReadText(e.path().string() + "/cmdline", raw) || raw.empty()) continue;
    std::vector<std::string> argv;
    size_t s = 0;
    while(s < raw.size()) {
      size_t z = raw.find('\0', s);
      if(z == std::string::npos) z = raw.size();
      argv.push_back(raw.substr(s, z - s));
      s = z + 1;
    }
    out.push_back(argv);
  }
  return out;
}

// True when a process runs the app's command (its command line, or the same after an interpreter: bash x.sh ...)
inline bool IsRunning(const App &a, const std::vector<std::vector<std::string>> &commands)
{
  std::vector<std::string> argv = Argv(a.command);
  if(argv.empty()) return false;
  size_t n = argv.size();
  for(const auto &c : commands) {
    if(c.size() >= n && std::equal(argv.begin(), argv.end(), c.begin())) return true;
    if(c.size() >= n + 1 && std::equal(argv.begin(), argv.end(), c.begin() + 1)) return true;
  }
  return false;
}

// Letters for a tile without a label: the first letters of the name's words (OSA, and, the... left out; a bracketed
// part as a lower case suffix), or the first three letters of a one word name
inline std::string ShortLabel(const std::string &name)
{
  static const std::set<std::string> SKIP = {"osa", "and", "the", "of", "in", "a"};
  std::string base = name, extra;
  size_t o = name.rfind('(');
  if(o != std::string::npos && name.find(')', o) != std::string::npos && Trim(name.substr(name.find(')', o) + 1)).empty()) {
    extra = name.substr(o + 1, name.find(')', o) - o - 1);
    base = Trim(name.substr(0, o));
  }
  std::vector<std::string> all, words;
  std::string w;
  for(char ch : base + " ") {
    if(std::isalnum((unsigned char)ch)) w += ch;
    else if(!w.empty()) { all.push_back(w); w.clear(); }
  }
  for(const std::string &x : all) {
    std::string l = x;
    for(char &ch : l) ch = (char)std::tolower((unsigned char)ch);
    if(!SKIP.count(l)) words.push_back(x);
  }
  if(words.empty()) words = all;
  if(words.empty()) words.push_back("?");
  std::string t;
  if(words.size() == 1) t = words[0].substr(0, 3);
  else for(size_t i = 0; i < words.size() && i < 4; i++) t += words[i][0];
  for(char &ch : t) ch = (char)std::toupper((unsigned char)ch);
  if(!extra.empty()) {
    std::string e = extra.substr(0, 2);
    for(char &ch : e) ch = (char)std::tolower((unsigned char)ch);
    t += "." + e;
  }
  return t;
}

inline std::string TileLabel(const App &a, const std::map<std::string, std::string> &example_labels)
{
  if(!a.label.empty()) return a.label;
  auto it = example_labels.find(a.name);
  return it != example_labels.end() ? it->second : ShortLabel(a.name);
}

// The name on a tile: without a leading "OSA " (the window is the OSA apps; the hover shows the whole name)
inline std::string TileName(const std::string &name)
{
  if(name.size() > 4 && name.compare(0, 4, "OSA ") == 0) return name.substr(4);
  return name;
}

// The apps grouped by group, the groups and the apps in each in the file's order
inline std::vector<App> TileOrder(const std::vector<App> &apps)
{
  std::vector<std::string> groups;
  for(const App &a : apps) if(std::find(groups.begin(), groups.end(), a.group) == groups.end()) groups.push_back(a.group);
  std::vector<App> out;
  for(const std::string &g : groups) for(const App &a : apps) if(a.group == g) out.push_back(a);
  return out;
}

inline std::string LogFile(const App &a)
{
  std::string safe;
  for(char ch : a.name) safe += (std::isalnum((unsigned char)ch) || ch == '_' || ch == '.' || ch == '-') ? ch : '_';
  while(!safe.empty() && safe.front() == '_') safe.erase(0, 1);
  while(!safe.empty() && safe.back() == '_') safe.pop_back();
  std::string out;           // runs of _ as one
  for(char ch : safe) if(!(ch == '_' && !out.empty() && out.back() == '_')) out += ch;
  return LogDir() + "/" + (out.empty() ? "app" : out) + ".log";
}

// Starts the app detached from the launcher (its own session, the home folder, output to its log file).
// Returns the pid, or -1 with why in err.
inline long Launch(const App &a, std::string &err)
{
  std::string why = Problem(a);
  if(!why.empty()) { err = why; return -1; }
  std::vector<std::string> argv = Argv(a.command);
  std::error_code ec;
  fs::create_directories(LogDir(), ec);
  std::string log = LogFile(a);
  {
    std::ofstream f(log, std::ios::app);
    char ts[32];
    time_t now = time(nullptr);
    strftime(ts, sizeof(ts), "%Y-%m-%d %H:%M:%S", localtime(&now));
    std::string line;
    for(const std::string &x : argv) line += (line.empty() ? "" : " ") + x;
    f << "\n--- " << ts << " " << line << "\n";
  }
  pid_t pid = fork();
  if(pid < 0) { err = "fork failed"; return -1; }
  if(pid == 0) {
    setsid();
    if(chdir(Home().c_str()) != 0) {}
    FILE *in = freopen("/dev/null", "r", stdin);
    (void)in;
    FILE *out = freopen(log.c_str(), "a", stdout);
    (void)out;
    dup2(fileno(stdout), fileno(stderr));
    for(int fd = 3; fd < 1024; fd++) close(fd);   // nothing of the launcher's (its display socket) in the app
    std::vector<char *> args;
    for(const std::string &x : argv) args.push_back(const_cast<char *>(x.c_str()));
    args.push_back(nullptr);
    execvp(args[0], args.data());
    fprintf(stderr, "osa_launcher: cannot run %s\n", args[0]);
    _exit(127);
  }
  return (long)pid;
}

} // namespace osalaunch

#endif // __OSA_LAUNCHER_CONFIG_HPP__
