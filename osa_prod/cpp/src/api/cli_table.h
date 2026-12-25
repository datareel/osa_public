// SPDX-License-Identifier: GPL-3.0-or-later
// cli_table.h: the command tables of osa and osa_services. Each program's `help` and usage text are printed from its
// table, and main() refuses (exit 64) any command whose first two words are not in it, so a new command that is not
// in the table cannot run and help cannot drift. A word may list alternatives ("tam|fam"). Words past the second
// are checked by the program's own parser (positionals may follow options there); CTest cli_help checks that every
// word a dispatcher compares against appears in help.
#ifndef OSA_API_CLI_TABLE_H
#define OSA_API_CLI_TABLE_H

#include <cstring>
#include <iostream>
#include <string>
#include <vector>

namespace osa::cli {

struct Command {
  const char *words;   // "memory repl send", "hold tam|fam run|follow|watchlists"
  const char *args;    // the options and positionals after the words ("" none)
  const char *what;    // one line
};

inline std::vector<std::string> split(const std::string &s, char sep) {
  std::vector<std::string> v;
  std::string w;
  for(char c : s) {
    if(c == sep) {
      if(!w.empty()) v.push_back(w);
      w.clear();
    } else w += c;
  }
  if(!w.empty()) v.push_back(w);
  return v;
}

inline bool word_matches(const std::string &pattern, const char *arg) {
  for(const auto &alt : split(pattern, '|'))
    if(alt == arg) return true;
  return false;
}

// the table entry whose first (up to) two words match argv[1..]; nullptr when none
template <size_t N> const Command *find(const Command (&table)[N], int argc, char **argv) {
  for(const Command &c : table) {
    std::vector<std::string> w = split(c.words, ' ');
    size_t need = w.size() < 2 ? w.size() : 2;
    if((size_t)argc < 1 + need) continue;
    bool ok = true;
    for(size_t i = 0; i < need && ok; i++) ok = word_matches(w[i], argv[1 + i]);
    if(ok) return &c;
  }
  return nullptr;
}

template <size_t N> void print(std::ostream &out, const char *prog, const Command (&table)[N], const char *head = "") {
  if(*head) out << head;
  for(const Command &c : table) {
    std::string line = std::string(prog) + " " + c.words + (*c.args ? std::string(" ") + c.args : std::string());
    out << "  " << line;
    if(*c.what) {
      if(line.size() < 54) out << std::string(54 - line.size(), ' ');
      else out << "\n" << std::string(56, ' ');
      out << "  " << c.what;
    }
    out << "\n";
  }
}

}  // namespace osa::cli

#endif
