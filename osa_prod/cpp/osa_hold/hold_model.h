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

// hold_model.h: what a hold model (TAM, FAM) gives the shared run (osa_public python/osa_hold/osa_hold/run.py
// HoldModel). Rows are the Python's row dicts as JSON objects (key order kept); '_daily' bars stay on the C++ side.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_MODEL_H
#define OSA_HOLD_MODEL_H

#include "hold_html.h"
#include "hold_plans.h"

namespace hold {

struct DailyBars {                      // closed daily bars, oldest first (date = the bar's day)
  std::vector<int64_t> day;
  std::vector<double> o, h, l, c, v;
  size_t size() const { return c.size(); }
};

class DataError : public std::runtime_error { using std::runtime_error::runtime_error; };

struct Model {
  std::string key, product, product_long, title, noun, card_label, description, score_help, watchlist_text;
  std::vector<Col3> table_columns;
  int history_days = 800, min_bars = 200, top = 10, keep_runs = 60;
  std::vector<std::string> plan_ratings = {"BUY"};
  bool weekly_stop = false;
  int news_days = 7, news_hot_hours = 24;
  fs::path root;
  virtual ~Model() = default;
  using DailyFn = std::function<std::pair<DailyBars, double>(const std::string &, int)>;
  // the market context (run.py HoldModel.context) and the candidate stocks with their pool facts (universe)
  virtual J context(const DailyFn &daily) { (void)daily; return J::object(); }
  virtual std::vector<std::pair<std::string, J>> universe(J &ctx) { (void)ctx; return {}; }
  virtual void prepare(const std::vector<std::string> &symbols, const J &ctx) { (void)symbols; (void)ctx; }
  // the closed daily closes of the stocks about to be analyzed (FAM: the trend lines, fitted by numpy in one child)
  virtual void prepare_closes(const std::map<std::string, std::vector<double>> &closes) { (void)closes; }
  // a full run, once every stock is analyzed and before any page is written (FAM: the company reports)
  std::function<void(const std::vector<std::string> &tickers, const std::vector<std::string> &picks, const J &book)> after_run;
  virtual J analyze(const std::string &ticker, const DailyBars &daily, double price, const J &snap, const J &ctx, Ts now) = 0;
  virtual Levels levels(const J &row, Ts now) = 0;
  virtual std::vector<Warning> warnings(const J &row, const J *plan, const J &ctx, Ts now) { return {}; }
  virtual std::vector<std::string> facts(const J &row) { return {}; }
  virtual std::string market_html(const J &ctx) { return ""; }
  virtual std::string intro_html() { return ""; }
  virtual std::string notes_html() { return ""; }
  bool rates_plan(const J &row) const {
    std::string r = sv(row, "Rating");
    for(auto &x : plan_ratings) if(x == r) return true;
    return false;
  }
};

}  // namespace hold

#endif
