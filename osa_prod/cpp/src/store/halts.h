// SPDX-License-Identifier: GPL-3.0-or-later
// halts.h: a stock's newest trading halt of the day, from the halts osa_prod's news service already keeps
// ($OSA_PROD_DATA/news/items/<US Eastern day>.jsonl, items of kind "halt": Nasdaq's halt list; CHANGELOG A493). Read
// only, no request. Used by the rules day cores: halt_cancel and halt_wait_min (cpp/src/cores/switches.h).
#ifndef OSA_HALTS_H
#define OSA_HALTS_H

#include <map>
#include <string>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "types.h"

namespace osa {

struct Halt {
  Ts halted = 0;      // 0: no halt known
  Ts resumed = 0;     // when trading resumes or resumed (0: not said yet; it may be later than now)
  std::string text;   // the item's title
};

class HaltSource {
public:
  virtual ~HaltSource() = default;
  // the newest halt of `symbol` known at `now` (halted 0: none)
  virtual Halt get(const std::string &symbol, Ts now) = 0;
};

// One store line: false when it is no halt item. fetched: when the news service got it (it is known from then on)
bool parse_halt_item(const J &item, std::string &symbol, Halt &h, Ts &fetched);

// The live source. record: the core's inputs.jsonl: the first time a halt is given out, a "halt" record says at which
// minute, so a restart's replay of the day sees it at the same minute
class FileHaltSource : public HaltSource {
public:
  FileHaltSource(std::string prod_data, cal::Date day, std::string record = "");
  Halt get(const std::string &symbol, Ts now) override;

private:
  void refresh();
  struct Seen {
    Halt h;
    Ts from = 0;   // known from this time on
  };
  std::string file_, record_;
  long long offset_ = 0;   // the file is only appended to: whole lines read so far
  std::map<std::string, std::vector<Seen>> items_;   // symbol -> in file order
  std::map<std::string, Ts> given_;                  // symbol|halted|resumed -> the minute it was first given out
};

// Tests
class FixedHaltSource : public HaltSource {
public:
  std::map<std::string, std::vector<std::pair<Ts, Halt>>> items;   // symbol -> (known from, halt), in order
  Halt get(const std::string &symbol, Ts now) override {
    Halt h;
    for(const auto &x : items[symbol])
      if(x.first <= now) h = x.second;
    return h;
  }
};

}  // namespace osa

#endif
