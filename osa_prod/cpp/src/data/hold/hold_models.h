// SPDX-License-Identifier: GPL-3.0-or-later
// hold_models.h: the TAM swing model and the FAM long hold model (the old OSA cpp/osa_hold/tam_model.h, fam_model.h): the
// daily bar analysis of a stock (its row: score, rating, reasons, the facts the pages show), the plan levels, the sell
// warnings. Each model's rule numbers are a typed parameter table (HoldParams): a core's params file sets any of
// them, an unknown name, a value that is not a number or one out of its range refuses the file.
#ifndef OSA_HDATA_HOLD_MODELS_H
#define OSA_HDATA_HOLD_MODELS_H

#include <functional>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "hold_html.h"
#include "hold_ind.h"
#include "hold_plan.h"
#include "hold_pool.h"

namespace osa::hdata {

struct DailyBars {   // closed daily bars, oldest first
  std::vector<int64_t> day;
  Col o, h, l, c, v;
  size_t size() const { return c.size(); }
};

class DataError : public std::runtime_error {
  using std::runtime_error::runtime_error;
};

// ---- the parameters of a model: name, built-in value, range, integer or not
struct ParamField {
  const char *name;
  double dflt, lo, hi;
  bool integer;
};
const std::vector<ParamField> &tam_param_fields();
const std::vector<ParamField> &fam_param_fields();

struct HoldParams {
  std::map<std::string, double> values;
  std::string file;   // the file read ("" none)
  double get(const char *k) const;
  int geti(const char *k) const;
  // the built-in values, then the file's ({"params": {...}} or the names at the top level; "_" keys skipped).
  // An empty path or a missing file gives the built-in values; a file that does not parse, an unknown name, a value
  // that is not a number, out of range or not whole where it must be is false, with why.
  static bool load(const std::vector<ParamField> &fields, const std::string &path, HoldParams &out, std::string &why);
  static HoldParams defaults(const std::vector<ParamField> &fields);
};

// the context a run gives the model
struct ModelInputs {
  std::string osa_root;    // the old OSA's data root (read only): the tables, the earnings summary, the fundamentals cache
  std::string seed_file;   // the seed pool list
  Us now = 0;
  PoolLog log = [](const std::string &, const std::string &) {};
};

using DailyFn = std::function<std::pair<DailyBars, double>(const std::string &, int)>;

struct Model {
  std::string key, product, product_long, title, noun, card_label, description, score_help, watchlist_text;
  std::vector<Col3> table_columns;
  // A224: the table columns that are the vendor's values as received (FAM: market cap, forward P/E). With
  // vendor_free set, the pages are the web host's derived copy: those columns and the card's "cap" fact left out
  std::vector<std::string> vendor_columns;
  bool vendor_free = false;
  int history_days = 800, min_bars = 200, top = 10, keep_runs = 60, cooldown_days = 3;
  std::vector<std::string> plan_ratings;
  bool weekly_stop = false;
  int news_hot_hours = 24;
  HoldParams prm;
  ModelInputs in;
  virtual ~Model() = default;
  double P(const char *k) const { return prm.get(k); }
  virtual void use_params(const HoldParams &p) = 0;
  virtual J context(const DailyFn &daily) = 0;
  virtual std::vector<std::pair<std::string, J>> universe(J &ctx) = 0;
  virtual void prepare(const std::vector<std::string> &symbols) { (void)symbols; }
  virtual J analyze(const std::string &ticker, const DailyBars &daily, double price, const J &snap, const J &ctx) = 0;
  virtual Levels levels(const J &row) = 0;
  virtual std::vector<Warning> warnings(const J &row, const J *plan, const J &ctx) = 0;
  // FAM: the closed weekly closes of a stock (the weekly-close stop); TAM: none
  virtual std::vector<std::pair<int64_t, double>> weekly(const DailyBars &d) {
    (void)d;
    return {};
  }
  virtual std::vector<std::string> facts(const J &row) = 0;
  virtual std::string market_html(const J &ctx) = 0;
  virtual std::string intro_html() = 0;
  virtual std::string notes_html() = 0;
  bool rates_plan(const J &row) const;
};

std::unique_ptr<Model> make_model(const std::string &key);   // "tam" | "fam"; null otherwise

// pieces shared with the tests
std::pair<std::vector<int64_t>, Col> weekly_bars(const DailyBars &d, Us now);
double trend_cagr(const Col &close, size_t bars = 756);

}  // namespace osa::hdata

#endif
