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

// news_manager.h - the OSA news manager in C++ (port of python/osa_news/osa_news/manager.py), running for real:
// the schedule (news_plan.h), every plain HTTP API (news_apis.h) on a pool of `workers` threads, the store
// (news_store.h), the Alpaca news stream (news_stream.h), watch.json, state.json, history.jsonl, the commands, the
// node gate, the supervisor and the osa_ingest / osa_news_db children. The hot list side (the hot list, the instant
// check, the trader wake and SIP 'run' asks, the queue passes, the runner detector, the watch list build) is the C++
// hot list worker (cpp/bin/osa_news_hot worker, osa_prod cpp/osa_news_hot) in one persistent child; Yahoo's news
// polls run as Python children (python/osa_news/osa_news/cpp_child.py: yfinance, the vendor library). osa_ingest is
// osa_prod's cpp/bin/osa_ingest; replication is gxObjRepl through the hub (gxrepl retired 11/19).
//
// The content health check (osa_prod has no Python fallback): the manager logs NEWS CONTENT PROBLEM and sends one
// alert (mgr_core alert_trouble, at most one every 30 min) when, in the fast window,
//   - it stored no news item (new or merged, polls and stream) for OSA_NEWS_FALLBACK_QUIET_SEC (900) since the
//     window opened or it started, or
//   - the APIs that were healthy in the hour before (a success and under half their runs failing in
//     [now - 15 min - 60 min, now - 15 min]) failed more than OSA_NEWS_FALLBACK_ERR_RATE (0.5) of their runs over the
//     last OSA_NEWS_FALLBACK_ERR_SEC (900) s, with at least OSA_NEWS_FALLBACK_MIN_RUNS (6) runs, or
//   - the hot list worker has been down OSA_NEWS_FALLBACK_WORKER_SEC (300) s.
// Shadow (--shadow / OSA_NEWS_SHADOW=1) only logs it.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

namespace osam {
namespace newsmgr {

// The command line (mains.cpp news_main hands every command but news-grid / plan-only here)
int main(int argc, char **argv);

}  // namespace newsmgr
}  // namespace osam
