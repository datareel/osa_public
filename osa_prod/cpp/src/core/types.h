// SPDX-License-Identifier: GPL-3.0-or-later
// types.h: the basic value types of the C++ engine (osa_public cpp/). Prices are integers (1/10000 of a dollar) so a replay gives the
// same answer bit for bit on every node; quantities are whole shares; times are UTC seconds.
#ifndef OSA_CORE_TYPES_H
#define OSA_CORE_TYPES_H

#include <cmath>
#include <cstdint>
#include <string>

namespace osa {

using Px = std::int64_t;     // price in 1/10000 dollar
using Qty = std::int64_t;    // shares
using Ts = std::int64_t;     // UTC seconds since 1970
using Money = std::int64_t;  // dollars x 10000 (Px x shares)

constexpr Px PX_SCALE = 10000;

inline Px px(double dollars) { return static_cast<Px>(std::llround(dollars * PX_SCALE)); }
inline double dollars(std::int64_t v) { return static_cast<double>(v) / PX_SCALE; }
// a price rounded to a valid tick: whole cents at $1 and over, 1/100 cent under
inline Px tick_round(Px p) {
  if(p >= PX_SCALE) return ((p + 50) / 100) * 100;
  return p;
}

// One 1 minute bar (t = the minute's start)
struct Bar {
  Ts t = 0;
  Px o = 0, h = 0, l = 0, c = 0;
  std::int64_t v = 0;
};

// Buy / Sell: a long position's entry and exits. Short: a sale of borrowed shares (opens a short position); Cover: a
// buy that closes a short position (its stop is a buy stop over the price, its targets buy limits under it).
enum class Side { Buy, Sell, Short, Cover };
inline const char *side_name(Side s) {
  switch(s) {
    case Side::Buy: return "BUY";
    case Side::Short: return "SHORT";
    case Side::Cover: return "COVER";
    default: return "SELL";
  }
}
inline Side side_of(const std::string &s) {
  if(s == "BUY") return Side::Buy;
  if(s == "SHORT") return Side::Short;
  if(s == "COVER") return Side::Cover;
  return Side::Sell;
}
// buys (Buy, Cover) pay the price; sales (Sell, Short) take it
inline bool buys(Side s) { return s == Side::Buy || s == Side::Cover; }

// The direction of a plan or a position: long (buy, then sell) or short (sell short, then buy to cover)
enum class Dir { Long, Short };
inline const char *dir_name(Dir d) { return d == Dir::Short ? "short" : "long"; }

}  // namespace osa

#endif
