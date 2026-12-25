// SPDX-License-Identifier: GPL-3.0-or-later
// nasdaq.cpp: the free Nasdaq screener (the old OSA cpp/osa_fetch/free_screens.h nasdaq_universe): every listed stock in
// one answer. The screener chain's first free backup; its job (market_screener) ships disabled.
#include "sources.h"

namespace osa::market::sources {

Request nasdaq_screener_request() {
  Request r;
  r.source = "nasdaq_screener";
  r.label = "nasdaq_screener";
  r.url = "https://api.nasdaq.com/api/screener/stocks";   // public-endpoint: Nasdaq
  r.params = {{"tableonly", "true"}, {"limit", "0"}, {"offset", "0"}, {"download", "true"}};
  r.headers = {{"User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36"},
               {"Accept", "application/json, text/plain, */*"},
               {"Accept-Language", "en-US,en;q=0.9"},
               {"Origin", "https://www.nasdaq.com"},   // public-endpoint: Nasdaq
               {"Referer", "https://www.nasdaq.com/"}};   // public-endpoint: Nasdaq
  return r;
}

Request nasdaq_split_calendar_request() {
  Request r = nasdaq_screener_request();
  r.source = "nasdaq_splits";
  r.label = "nasdaq_splits";
  r.url = "https://api.nasdaq.com/api/calendar/splits";   // public-endpoint: Nasdaq
  r.params.clear();
  return r;
}

}  // namespace osa::market::sources
