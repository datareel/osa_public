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
// learn_narrative.h: the plain-words narrative of each learning object,
// built only from its own members (one template per class), so the
// words always match the numbers (design rule 11/05). Times are US Eastern.
// Rebuilt whenever an object's outcome is filled in. Header only.
// ----------------------------------------------------------- //
#ifndef OSA_LEARN_NARRATIVE_H
#define OSA_LEARN_NARRATIVE_H

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "news_narrative.h"       // et_hhmm, join, money
#include "learn_objects.h"

namespace learndb {

using newsdb::et_hhmm;
using newsdb::join;

inline std::string px(double v) {          // a price (0 = not known; NaN = not available)
  if(std::isnan(v)) return "not available";
  if(v == 0) return "?";
  char b[32];
  snprintf(b, sizeof(b), std::fabs(v) >= 1 ? "%.2f" : "%.4f", v);
  return b;
}

inline std::string usd(double v) {         // signed dollars, thousands separated
  char b[48];
  snprintf(b, sizeof(b), "%.0f", std::fabs(v));
  std::string s = b, o;
  for(size_t i = 0; i < s.size(); i++) { if(i && (s.size() - i) % 3 == 0) o += ','; o += s[i]; }
  return std::string(v < 0 ? "-$" : "+$") + o;
}

inline std::string pct(double v, int dec = 1) {
  if(std::isnan(v)) return "not available";
  char b[32];
  snprintf(b, sizeof(b), "%+.*f%%", dec, v);
  return b;
}

inline std::string session_words(const std::string &k) {
  if(k == "overnight") return "Overnight";
  if(k == "pre") return "Pre-market";
  if(k == "regular") return "Regular session";
  if(k == "post") return "After hours";
  if(k == "night") return "Night session";
  return k;
}

// The plain words of a member that was not available (the objects' `missing` lists)
inline std::string member_words(const std::string &m) {
  static const char *W[][2] = {
    {"rsi14", "RSI"}, {"spy_vs_vwap_pct", "SPY vs VWAP"}, {"sma50", "the 50-bar average"}, {"ma200", "the 200-bar average"},
    {"ema9", "EMA9"}, {"ema20", "EMA20"}, {"macd", "MACD"}, {"macd_signal", "the MACD signal"},
    {"macd_hist", "the MACD histogram"}, {"macd_slope", "the MACD slope"}, {"psar", "PSAR"}, {"psar_trend", "the PSAR trend"},
    {"vwap", "VWAP"}, {"vwap_dist_pct", "the distance from VWAP"}, {"price", "the price"}, {"rvol", "relative volume"},
    {"rel_volume", "relative volume"}, {"pct_from_hod", "the distance from the high"},
    {"pct_from_lod", "the distance from the low"}, {"prior_close", "the prior close"},
    {"pct_from_prior_close", "the move from the prior close"}, {"reward_risk", "reward / risk"},
    {"float_shares", "the float"}, {"short_float", "the short float"}, {"gap_pct", "the gap"},
    {"change_pct", "the change"}, {"atr_pct", "the ATR %"}, {"score", "the score"}, {"buy", "the buy"},
    {"add", "the add price"}, {"stop", "the stop"}, {"t1", "T1"}, {"t2", "T2"}, {"macd_hist_5m", "the MACD histogram"},
    {"mtf_align", "the timeframe alignment"}, {"toxicity", "the toxicity"}, {"htf_bias", "the 4h bias"},
    {"after_up_30m", "the 30 minute high after"}, {"after_down_30m", "the 30 minute low after"},
    {"after_up_60m", "the 60 minute high after"}, {"after_up_close", "the high to the close after"}};
  for(auto &w : W) if(m == w[0]) return w[1];
  return m;
}

// " Not available: RSI, SPY vs VWAP." for the members on `missing` (except the ones the sentence already said)
inline std::string not_available(const std::vector<std::string> &missing, const std::vector<std::string> &said = {}) {
  std::vector<std::string> w;
  for(auto &m : missing) if(std::find(said.begin(), said.end(), m) == said.end()) w.push_back(member_words(m));
  return w.empty() ? "" : " Not available: " + join(w, ", ", 40) + ".";
}

inline std::string tag_words(const std::vector<std::string> &tags) {
  return tags.empty() ? "" : " Tags: " + join(tags, ", ", 8) + ".";
}

inline std::string narrate(Object &o) {
  char b[512];
  switch(o.cls) {
    case CLS_DAY: {
      auto &d = (TradingDay &)o;
      std::string s = d.date + ": ";
      if(d.regime.find("unknown") == 0) s += "market regime unknown (no SPY bars); ";
      else s += "SPY " + pct(d.spy_change_pct) + " (" + pct(d.spy_vs_vwap_pct) + " vs VWAP at the close), QQQ " +
                pct(d.qqq_change_pct) + ", SOXX " + pct(d.soxx_change_pct) + "; regime " + d.regime + "; ";
      if(d.breadth_n) { snprintf(b, sizeof(b), "%.0f%% of %lld stocks closed over their open; ", d.breadth_up * 100,
                                 (long long)d.breadth_n); s += b; }
      snprintf(b, sizeof(b), "%lld SIP runs, %lld list picks; %lld decisions taken, %lld refused, %lld missed; "
               "%lld trades (%lld won, %lld lost) ", (long long)d.runs, (long long)d.picks, (long long)d.taken,
               (long long)d.refused, (long long)d.missed, (long long)d.trades, (long long)d.wins, (long long)d.losses);
      s += b + usd(d.pnl) + " across the accounts";
      if(d.left_on_table > 0) s += ", " + usd(d.left_on_table).substr(1) + " left on the table after exits";
      s += ".";
      if(!d.lesson.empty()) s += " Biggest lesson: " + d.lesson;
      return s;
    }
    case CLS_SESSION: {
      auto &x = (Session &)o;
      snprintf(b, sizeof(b), ": %lld SIP runs, %lld picks, %lld taken, %lld refused, %lld missed, %lld trades "
               "(%lld won, %lld lost) ", (long long)x.runs, (long long)x.picks, (long long)x.taken,
               (long long)x.refused, (long long)x.missed, (long long)x.trades, (long long)x.wins, (long long)x.losses);
      return session_words(x.kind) + b + usd(x.pnl) + ".";
    }
    case CLS_ACCOUNT: {
      auto &a = (AccountDay &)o;
      snprintf(b, sizeof(b), " %lld decisions, %lld orders, %lld fills, %lld round trips (%lld won, %lld lost) ",
               (long long)a.decisions, (long long)a.orders, (long long)a.fills, (long long)a.trades,
               (long long)a.wins, (long long)a.losses);
      std::string s = "Account " + a.account + ": started with " + usd(a.start_settled).substr(1) + " settled;" + b +
                      usd(a.pnl) + " on the fills";
      if(!a.period.empty()) s += "; " + a.period + " goal " + usd(a.goal_amount).substr(1) + ", period P&L " + usd(a.period_pnl);
      return s + ".";
    }
    case CLS_RUN: {
      auto &r = (Run &)o;
      snprintf(b, sizeof(b), "SIP run %s at %s: %lld on the day trade top 10, %lld on the session list, %lld "
               "candidates", r.stamp.c_str(), et_hhmm(r.time_us).c_str(), (long long)r.top10, (long long)r.phase_picks,
               (long long)r.candidates);
      return std::string(b) + (r.first_pick.empty() ? "." : "; first pick " + r.first_pick + ".");
    }
    case CLS_PICK: {
      auto &p = (ListPick &)o;
      std::string score = "score not available";
      if(!std::isnan(p.score)) { snprintf(b, sizeof(b), "score %.1f", p.score); score = b; }
      snprintf(b, sizeof(b), "#%lld on %s: %s %s, %s %s", (long long)p.rank, p.list.c_str(), p.ticker.c_str(),
               score.c_str(), std::isnan(p.change_pct) ? "change not available" : pct(p.change_pct).c_str(), "today");
      std::string s = b;
      if(p.buy > 0) s += "; buy " + px(p.buy) + ", stop " + px(p.stop) + ", T1 " + px(p.t1) + ", T2 " + px(p.t2);
      if(!p.entry_style.empty()) s += " (" + p.entry_style + ")";
      return s + "." + not_available(p.missing, {"score", "change_pct"}) + tag_words(p.tags);
    }
    case CLS_DECISION: {
      auto &d = (Decision &)o;
      std::string s = et_hhmm(d.time_us) + " " + d.account + ": ";
      if(d.outcome == "taken") {
        s += "took " + d.ticker;
        if(!d.entry_type.empty() || !d.model.empty()) s += " (" + d.entry_type + (d.model.empty() ? "" : ", model " + d.model) + ")";
        s += ", buy " + px(d.buy) + ", stop " + px(d.stop) + ", T1 " + px(d.t1);
        if(d.toxicity) s += "; toxicity " + std::to_string(d.toxicity) + " (" + d.toxicity_reasons + ")";
        s += ".";
      } else if(d.outcome == "refused") {
        s += "refused " + d.ticker + " (" + d.rule + "): " + d.reason;
        if(d.repeats > 1) s += ", " + std::to_string(d.repeats) + " times until " + et_hhmm(d.last_us);
        s += ".";
        if(!d.verdict.empty())
          s += " Afterwards it ran " + pct(d.after_max_up_pct) + " at best and ended " + pct(d.after_last_pct) +
               ": the refusal " + (d.verdict == "saved" ? "saved money" : d.verdict == "cost" ? "cost money" : "was flat") + ".";
      } else {
        s += d.ticker + " was on the list and no account entered it; the list's own result: " +
             (d.list_outcome.empty() ? "?" : d.list_outcome) + " (" + d.list_why + ").";
        if(!d.refused_by.empty()) s += " Refused by " + join(d.refused_by, ", ", 4) + ".";
      }
      if(!d.news.empty()) s += " " + std::to_string(d.news.size()) + " news item(s) about it were live.";
      return s + tag_words(d.tags);
    }
    case CLS_SNAPSHOT: {
      auto &x = (SetupSnapshot &)o;
      if(x.source == "none") return x.ticker + " at " + x.at + ": no bars to read the setup from.";
      std::string rsi = "RSI not available";
      if(!std::isnan(x.rsi14)) { snprintf(b, sizeof(b), "RSI %.0f", x.rsi14); rsi = b; }
      std::string vw = std::isnan(x.vwap_dist_pct) ? "VWAP not available" : pct(x.vwap_dist_pct) + " vs VWAP";
      std::string hod = std::isnan(x.pct_from_hod) ? "the high not available" : pct(x.pct_from_hod) + " from the high";
      std::string day = std::isnan(x.pct_from_prior_close) ? "the day's move not available" : pct(x.pct_from_prior_close) + " on the day";
      snprintf(b, sizeof(b), "%s at %s %s: %s, %s, %s, %s, %s (from %s).", x.ticker.c_str(), x.at.c_str(),
               et_hhmm(x.time_us).c_str(), std::isnan(x.price) ? "price not available" : px(x.price).c_str(),
               vw.c_str(), rsi.c_str(), hod.c_str(), day.c_str(), x.source.c_str());
      return b + not_available(x.missing, {"price", "vwap_dist_pct", "rsi14", "pct_from_hod", "pct_from_prior_close"});
    }
    case CLS_ORDER: {
      auto &r = (Order &)o;
      snprintf(b, sizeof(b), "%s %.0f %s %s", r.side.c_str(), r.qty, r.ticker.c_str(), r.order_type.c_str());
      std::string s = std::string(b) + (r.limit_price > 0 ? " " + px(r.limit_price) : "") + " (" + r.purpose + ", leg " +
                      r.leg + ") placed " + et_hhmm(r.time_us) + "; last status " + (r.status.empty() ? "?" : r.status);
      if(r.filled_qty > 0) { snprintf(b, sizeof(b), ", filled %.0f at %s", r.filled_qty, px(r.filled_price).c_str()); s += b; }
      if(!r.cancel_reason.empty()) s += "; cancelled: " + r.cancel_reason;
      return s + ".";
    }
    case CLS_FILL: {
      auto &f = (Fill &)o;
      snprintf(b, sizeof(b), "%s %.0f %s at %s, %s (%s).", f.side == "BUY" ? "Bought" : "Sold", f.qty, f.ticker.c_str(),
               px(f.price).c_str(), et_hhmm(f.time_us).c_str(), f.purpose.c_str());
      return b;
    }
    case CLS_TRADE: {
      auto &t = (Trade &)o;
      std::string s = t.account + " " + (t.pnl >= 0 ? "made " : "lost ") + usd(t.pnl).substr(t.pnl >= 0 ? 0 : 1) +
                      " on " + t.ticker + ": bought " + std::to_string((long long)t.shares) + " at " + px(t.avg_buy) +
                      " " + et_hhmm(t.entry_us);
      if(t.open) s += ", still held at the end of the ledger";
      else s += ", sold at " + px(t.avg_sell) + " " + et_hhmm(t.exit_us) + " (" + pct(t.pnl_pct) + ")" +
                (t.exit_reason.empty() ? "" : ", exit: " + t.exit_reason);
      return s + "." + tag_words(t.tags);
    }
    case CLS_EXIT: {
      auto &e = (ExitReview &)o;
      if(!e.bars) return "Sold " + e.ticker + " at " + px(e.sold_price) + " " + et_hhmm(e.sold_us) +
                         ": no minute bars after the exit to review.";
      std::string s = "Sold " + e.ticker + " at " + px(e.sold_price) + " " + et_hhmm(e.sold_us) + " (" + e.reason +
                      "); in the next hour it reached " + px(e.high_60m) + " (" +
                      pct(e.sold_price ? (e.high_60m / e.sold_price - 1) * 100 : 0) + "), " + usd(e.left_dollars) +
                      " on the table";
      snprintf(b, sizeof(b), "; we kept %.0f%% of the move.", e.kept_share * 100);
      s += b;
      if(!e.best_alt.empty()) s += " Best replayed exit: " + e.best_alt + ".";
      return s;
    }
    case CLS_LOSS: {
      auto &l = (LossReview &)o;
      std::string s = "Lost " + usd(l.pnl).substr(1) + " on " + l.ticker + " (" + l.account + ", " + l.entry_type +
                      "): entry " + (std::isnan(l.vwap_dist_pct) ? "VWAP not available" : pct(l.vwap_dist_pct) + " vs VWAP");
      if(std::isnan(l.rsi14)) s += ", RSI not available";
      else { snprintf(b, sizeof(b), ", RSI %.0f", l.rsi14); s += b; }
      s += std::isnan(l.pct_from_hod) ? ", the high not available" : ", " + pct(l.pct_from_hod) + " from the high";
      if(!l.likely_cause.empty()) s += "; likely cause: " + join(l.likely_cause, ", ", 3);
      s += ".";
      if(!std::isnan(l.after_up_60m) && !std::isnan(l.after_down_30m))      // else named in "Not available"
        s += " After the exit it went " + pct(l.after_up_60m) + " up / " + pct(l.after_down_30m) + " down.";
      std::vector<std::string> fired;
      for(auto &a : l.avoidance) {
        size_t p1 = a.find('|'), p2 = a.find('|', p1 + 1);
        if(p2 != std::string::npos && a.substr(p2 + 1, 1) == "1") fired.push_back(a.substr(0, p1));
      }
      snprintf(b, sizeof(b), " %zu of %zu avoidance rules would have skipped it", fired.size(), l.avoidance.size());
      s += b + std::string(fired.empty() ? "." : ": " + join(fired, "; ", 3) + ".");
      if(!l.lesson.empty()) s += " Lesson: " + l.lesson;
      if(!l.similar.empty()) s += " Nearest earlier loss: " + l.similar[0] + " (of " + std::to_string(l.similar.size()) + ").";
      if(l.same_cause_count) {
        snprintf(b, sizeof(b), " Same cause %lld time(s) before in the store, ", (long long)l.same_cause_count);
        s += b + usd(l.same_cause_pnl) + ".";
      }
      return s + not_available(l.missing, {"vwap_dist_pct", "rsi14", "pct_from_hod"});
    }
    case CLS_KEEPSTOP: {
      auto &k = (KeepStop &)o;
      std::string v = k.verdict == "keep" ? "Keep" : k.verdict == "stop" ? "Stop" : "Watch";
      if(k.subject.rfind("rule:", 0) == 0) {
        snprintf(b, sizeof(b), ": %lld refusals, %lld saved / %lld cost", (long long)k.n, (long long)k.saved,
                 (long long)k.cost);
        std::string s = v + " " + k.subject + b;
        if(k.to_date_refusals) {
          snprintf(b, sizeof(b), " (to date %lld, %.0f%% right)", (long long)k.to_date_refusals, k.to_date_right_pct);
          s += b;
        }
        return s + ".";
      }
      snprintf(b, sizeof(b), ": %lld trades, %lld won, %lld lost, ", (long long)k.n, (long long)k.wins, (long long)k.losses);
      return v + " " + k.subject + b + usd(k.pnl) + " (" + usd(k.expectancy) + " a trade)" +
             (k.left_dollars > 0 ? ", " + usd(k.left_dollars).substr(1) + " left after exits" : "") + ".";
    }
  }
  return "";
}

} // namespace learndb

#endif
