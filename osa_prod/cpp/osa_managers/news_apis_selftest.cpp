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

// news_apis_selftest.cpp - the API stack's test driver (osa_public's python/osa_news/tests/test_manager_cpp_apis.py;
// here automate/tests/run_osa_news_selftests.sh with recorded requests and answers). osa_prod has no Python news
// child (the Yahoo slot is disabled), so osa_public's "child_test" request field is ignored here.
//
//   osa_news_apis_selftest fetch        JSON request on stdin: {"api", "symbols", "since" (unix, 0 = default),
//                                       "data", "settings" (over the defaults), "fake_now",
//                                       "responses": [{"match": url substring, "body" | "body_file", "error"}]}
//                                       -> {"items": [dumps of each item], "errors", "requests", "urls", "headers",
//                                       "error": the raised error text or null}
//   osa_news_apis_selftest parse_feed   {"body_file"} -> {"entries": [...]} or {"error"}
//   osa_news_apis_selftest available    {"api", "data", "settings"} -> {"available"}
//   osa_news_apis_selftest names        the API names in the manager's order
//   osa_news_apis_selftest email_parse  {"file", "rules" (optional)} -> the parsed message (news_email.h), the rules
//                                       that match it and each one's IMAP SEARCH criteria (12/02/2026)
//   osa_news_apis_selftest live --api NAME [--symbols A,B] [--since-hours H] [--data DIR]
//                                       one real fetch (libcurl): counts, ids and errors only (never a URL: keys)
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <sstream>

#include "news_apis.h"
#include "news_items.h"
#include "news_email.h"

using namespace osan;

static std::string slurp(const std::string &path) {
  std::ifstream f(path, std::ios::binary);
  std::ostringstream ss;
  ss << f.rdbuf();
  return ss.str();
}

static ojson read_request() {
  std::ostringstream ss;
  ss << std::cin.rdbuf();
  std::string t = ss.str();
  return t.empty() ? ojson::object() : ojson::parse(t);
}

static void apply_settings(NewsApi &api, const ojson &req) {
  if (req.contains("settings") && req["settings"].is_object())
    for (auto it = req["settings"].begin(); it != req["settings"].end(); ++it) api.settings[it.key()] = it.value();
}

static int cmd_fetch() {
  ojson req = read_request();
  if (req.contains("fake_now") && req["fake_now"].is_number()) set_fake_now(req["fake_now"].get<double>());
  ojson urls = ojson::array(), headers = ojson::array();
  ojson responses = req.value("responses", ojson::array());
  std::vector<std::string> secrets;
  HttpFetch fake = [&](const std::string &url, const std::vector<std::pair<std::string, std::string>> &hdrs,
                       double) -> HttpResponse {
    urls.push_back(url);
    ojson h = ojson::object();
    for (auto &x : hdrs)
      if (x.first != "User-Agent" && x.first != "Accept-Encoding") h[x.first] = x.second;
    headers.push_back(h);
    for (auto &r : responses) {
      std::string m = r.value("match", "");
      if (url.find(m) == std::string::npos) continue;
      if (r.contains("error")) throw HttpError(redact(r["error"].get<std::string>() + " from " + url, secrets),
                                              r.value("status", 0));
      HttpResponse out;
      out.status = 200;
      out.body = r.contains("body_file") ? slurp(r["body_file"].get<std::string>()) : r.value("body", "");
      return out;
    }
    throw HttpError(redact("HTTP 404 Not Found from " + url, secrets), 404);
  };
  ojson out = ojson::object();
  std::unique_ptr<NewsApi> api;
  try {
    api = make_api(req.value("api", ""), req.value("data", ""), fake);
  } catch (const std::exception &e) {
    out["error"] = std::string("KeyError: ") + e.what();
    std::printf("%s\n", out.dump().c_str());
    return 0;
  }
  api->no_rate = true;
  apply_settings(*api, req);
  secrets = api->secret_values();
  std::vector<std::string> symbols;
  for (auto &s : req.value("symbols", ojson::array())) symbols.push_back(s.get<std::string>());
  double since = req.value("since", 0.0);
  out["items"] = ojson::array();
  out["errors"] = ojson::array();
  out["requests"] = 0;
  out["error"] = nullptr;
  try {
    ApiResult res = api->fetch(symbols, since);
    for (auto &i : res.items) out["items"].push_back(dumps_item(i));
    for (auto &e : res.errors) out["errors"].push_back(ojson::array({e.first, e.second}));
    out["requests"] = res.requests;
  } catch (const std::exception &e) {
    out["error"] = api->redact_text(py_error_text(e));
  }
  out["urls"] = urls;
  out["headers"] = headers;
  out["available"] = api->available();
  std::printf("%s\n", out.dump().c_str());
  return 0;
}

static int cmd_parse_feed() {
  ojson req = read_request();
  ojson out = ojson::object();
  try {
    ojson entries = ojson::array();
    for (auto &e : parse_feed(slurp(req.value("body_file", "")))) entries.push_back(e);
    out["entries"] = entries;
  } catch (const std::exception &e) {
    out["error"] = py_error_text(e);
  }
  std::printf("%s\n", out.dump().c_str());
  return 0;
}

static int cmd_available() {
  ojson req = read_request();
  if (req.contains("fake_now") && req["fake_now"].is_number()) set_fake_now(req["fake_now"].get<double>());
  auto api = make_api(req.value("api", ""), req.value("data", ""));
  apply_settings(*api, req);
  ojson out = ojson::object();
  out["available"] = api->available();
  out["settings"] = api->settings;
  out["kind"] = api->kind;
  out["title"] = api->title;
  out["implemented"] = api->implemented;
  std::printf("%s\n", out.dump().c_str());
  return 0;
}

static int cmd_live(int argc, char **argv) {
  std::string name, symbols, data;
  double hours = 0;
  for (int i = 2; i + 1 < argc; i += 2) {
    std::string k = argv[i];
    if (k == "--api") name = argv[i + 1];
    else if (k == "--symbols") symbols = argv[i + 1];
    else if (k == "--since-hours") hours = std::atof(argv[i + 1]);
    else if (k == "--data") data = argv[i + 1];
  }
  auto api = make_api(name, data);
  std::string why = api->available();
  ojson out = ojson::object();
  out["api"] = name;
  out["available"] = why.empty() ? "yes" : why;
  if (!why.empty()) {
    std::printf("%s\n", out.dump().c_str());
    return 3;
  }
  std::vector<std::string> syms;
  std::stringstream ss(symbols);
  std::string s;
  while (std::getline(ss, s, ','))
    if (!s.empty()) syms.push_back(s);
  double since = hours > 0 ? utc_now() - hours * 3600 : 0;
  try {
    ApiResult res = api->fetch(syms, since);
    out["requests"] = res.requests;
    out["items"] = res.items.size();
    ojson ids = ojson::array();
    for (auto &i : res.items) ids.push_back(i["id"]);
    out["ids"] = ids;
    ojson errs = ojson::array();
    for (auto &e : res.errors) errs.push_back(ojson::array({e.first, api->redact_text(e.second)}));
    out["errors"] = errs;
  } catch (const std::exception &e) {
    out["error"] = api->redact_text(py_error_text(e));
  }
  std::printf("%s\n", out.dump().c_str());
  return 0;
}

static int cmd_email_parse() {
  ojson req = read_request();
  std::string raw = slurp(req.value("file", std::string()));
  MailMessage m = parse_mail(raw);
  ojson out = ojson::object();
  out["message_id"] = m.message_id;
  out["from"] = m.from;
  out["from_name"] = m.from_name;
  out["from_addr"] = m.from_addr;
  out["subject"] = m.subject;
  out["date"] = m.date;
  out["ts"] = m.ts ? ojson(*m.ts) : ojson();
  out["list_id"] = m.list_id;
  out["text"] = m.text;
  out["cashtags"] = mail_cashtags(m.subject + "\n" + m.text);
  ojson settings = ojson::object();
  settings["rules"] = req.value("rules", ojson::array());
  ojson matched = ojson::array(), criteria = ojson::array();
  for (auto &r : mail_rules(settings)) {
    if (mail_rule_matches(r, m)) matched.push_back(r.name);
    criteria.push_back(mail_search_criteria(r, req.value("since", 0.0)));
  }
  out["matched"] = matched;
  out["criteria"] = criteria;
  std::printf("%s\n", out.dump().c_str());
  return 0;
}

int main(int argc, char **argv) {
  std::string cmd = argc > 1 ? argv[1] : "";
  try {
    if (cmd == "fetch") return cmd_fetch();
    if (cmd == "parse_feed") return cmd_parse_feed();
    if (cmd == "available") return cmd_available();
    if (cmd == "email_parse") return cmd_email_parse();
    if (cmd == "live") return cmd_live(argc, argv);
    if (cmd == "names") {
      for (auto &n : news_api_names()) std::printf("%s\n", n.c_str());
      return 0;
    }
  } catch (const std::exception &e) {
    std::fprintf(stderr, "ERROR - %s\n", e.what());
    return 1;
  }
  std::fprintf(stderr, "usage: osa_news_apis_selftest fetch|parse_feed|available|names|email_parse|live\n");
  return 64;
}
