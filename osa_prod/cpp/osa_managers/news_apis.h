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

// news_apis.h - the news API stack in C++ (port of python/osa_news/osa_news/apis/, httpget.py and the RSS / Atom
// reader of apis/framework.py): each API's settings ($OSA_DATA/news/<NAME>/api_settings.json over its defaults),
// its keys (the environment only, like secrets.py: the wrappers load them from the encrypted secrets database),
// the daily request budget (budget.json), the rate limit, and fetch(symbols, since) -> ApiResult with the items
// of items.make_item. Yahoo (yfinance) runs as a Python child (python/osa_news/osa_news/cpp_child.py).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

#include <atomic>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "news_items.h"

namespace osan {

struct HttpError : std::runtime_error {
  int status;
  HttpError(const std::string &m, int s = 0) : std::runtime_error(m), status(s) {}
};
struct ApiError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// A Python exception of another class (ValueError, KeyError, TypeError, ParseError, JSONDecodeError,
// UnicodeDecodeError, NotImplementedError ...): `type` is its class name
struct PyError : std::runtime_error {
  std::string type;
  PyError(const std::string &t, const std::string &m) : std::runtime_error(m), type(t) {}
};
// An error whose text is already "<Type>: <message>" (a Python child's answer): py_error_text keeps it as it is
struct FormattedError : std::runtime_error {
  using std::runtime_error::runtime_error;
};
// f"{type(error).__name__}: {error}" of an exception (run_poll / the guard): HttpError, ApiError, PyError's type,
// FormattedError as is, anything else "RuntimeError"
std::string py_error_text(const std::exception &e);
std::string py_error_type(const std::exception &e);

// The API stack's log lines (load_settings warnings ...): level "WARNING" / "ERROR" / "INFO"; default: stderr
extern std::function<void(const std::string &level, const std::string &msg)> news_api_log;

struct HttpResponse {
  int status = 0;
  std::string body;                                   // decompressed
  std::map<std::string, std::string> headers;
};
// The transport: the real one is libcurl; tests and the recorded-response parity swap it
using HttpFetch = std::function<HttpResponse(const std::string &url, const std::vector<std::pair<std::string, std::string>> &headers,
                                             double timeout)>;

// The real transport: libcurl (HTTP/1.1, redirects, the per socket timeout); raises HttpError like Http.get
HttpResponse curl_get(const std::string &url, const std::vector<std::pair<std::string, std::string>> &headers,
                      double timeout);
void decode_body(HttpResponse &r, const std::string &url);    // gzip / deflate as Http.get (after any transport)
std::string url_host_path(const std::string &url);           // httpget._host
std::string redact(const std::string &text, const std::vector<std::string> &secrets);
std::string urlencode_params(const std::vector<std::pair<std::string, std::string>> &params);   // urllib.parse.urlencode
extern const char *BROWSER_UA;

struct ApiResult {
  std::vector<ojson> items;
  std::vector<std::pair<std::string, std::string>> errors;
  int requests = 0;
  std::vector<std::string> symbols;
};

class NewsApi {
 public:
  virtual ~NewsApi() = default;
  std::string name, title, kind = "per_symbol";       // kind: per_symbol | batch | market_wide
  bool implemented = true;
  std::vector<std::string> keys;
  ojson settings;                                     // the defaults with api_settings.json over them
  std::string data;                                   // $OSA_DATA
  std::atomic<bool> cancel{false};
  HttpFetch transport;                                // empty = libcurl
  std::string secret(const std::string &key) const;   // the environment only (a plain key file is refused)
  std::vector<std::string> secret_values() const;
  std::string available();                            // '' or why not
  virtual std::string configured() { return ""; }
  virtual ApiResult fetch(std::vector<std::string> symbols, double since);   // since <= 0: lookback_hours back;
                                                                             // throws ApiError (every request failed)
  bool no_rate = false;                               // tests: no rate limit waits
  std::string redact_text(const std::string &t) const { return redact(t, secret_values()); }
  // the settings helpers (Python's `int(settings.get(k) or d)` / bool(settings.get(k, d)))
  double setting_num(const std::string &k, double dflt) const;
  bool setting_bool(const std::string &k, bool dflt) const;
  // budget.json
  int budget_used();
  double budget_left();
  void spend(int n = 1);
 protected:
  virtual std::string user_agent() { return BROWSER_UA; }
  std::string get(const std::string &url, const std::vector<std::pair<std::string, std::string>> &headers = {},
                  const std::vector<std::pair<std::string, std::string>> &params = {});
  ojson get_json(const std::string &url, const std::vector<std::pair<std::string, std::string>> &headers = {},
                 const std::vector<std::pair<std::string, std::string>> &params = {});
  virtual void fetch_symbol(ApiResult &res, const std::string &symbol, double since) {}
  virtual void fetch_batch(ApiResult &res, const std::vector<std::string> &symbols, double since) {}
  virtual void fetch_market(ApiResult &res, double since) {}
  void guard(ApiResult &res, const std::string &what, const std::function<void()> &call);
  double rate_next_ = 0;
  std::mutex rate_mu_;
};

const std::vector<std::string> &news_api_names();    // apis.NEWS_API_NAMES, in the manager's order
// The API module's DOC text (the '_about' line osa_news.sh apis --init writes); '' for none
std::string news_api_doc(const std::string &name);
// The API `name` with its settings file and the keys; throws std::invalid_argument for an unknown name
std::unique_ptr<NewsApi> make_api(const std::string &name, const std::string &data_dir, HttpFetch transport = nullptr);


// framework.parse_feed: RSS 2.0 / Atom entries (each an ordered object of strings, 'categories' a list)
std::vector<ojson> parse_feed(const std::string &body);

}  // namespace osan
