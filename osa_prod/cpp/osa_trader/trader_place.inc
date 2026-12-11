// trader_place.inc (inside class Trader, trader.h): placing orders (the screens every order passes on the way to the
// broker, the position cap and order-rate guard, the tradability check), the slot tags, the book narrative and the
// exit helpers the broker-error handling calls (stop-out, a duplicate exit, a refused target).

    // ---- news slots

    J slot_kinds() const {
        J out = J::object();
        for(const auto &r : ledger.records)
            if(eq(r, "event", "slot_entry")) out[py_str(r.at("ticker"))] = r.contains("slot") ? r.at("slot") : J("news");
        return out;
    }
    std::set<std::string> slot_tickers() const {
        std::set<std::string> out;
        J k = slot_kinds();
        for(auto it = k.begin(); it != k.end(); ++it) out.insert(it.key());
        return out;
    }
    J slot_tag(const std::string &ticker) const {
        if(fnum(attr_or(settings, "news_slots", J(0)), "news_slots") <= 0) return J::object();
        J k = slot_kinds();
        return J{{"slot", k.contains(ticker) ? k.at(ticker) : J("regular")}};
    }

    // ---- the book narrative (depth.h, depth.py's twin: memory only, NON-DISPLAY; buckets only leave it)

    bool book_narrative_on() const { return st("book_narrative") && mode != "live"; }

    // _depth: the book / tape collector, null where there is none: live (no depth reads on the live key), a broker
    // without depth reads (virtual, dry_run, the frameworks) or depth_shadow off. Made once a run; its state is the
    // process's memory (depth::memory())
    bool depth_made = false;
    std::unique_ptr<depth::Collector> depth_col;
    depth::Collector *depth_collector() {
        if(depth_made) return depth_col.get();
        depth_made = true;
        try {
            if(mode != "live" && depth::virtual_reads() && depth::virtual_reads()()) {
                // a core with etc/book_depth.on (osa_trader.sh sets the live market-data key for it): the live host's
                // 50-level book, read only (broker_webull.h DepthReader), ahead of the paper sandbox's one level
                depth_col = std::make_unique<depth::Collector>(*depth::virtual_reads()(), 50);
                depth_col->owner = true;
            } else if(mode != "live" && has("depth_quote")) {
                J opts = b.call("attr", J{{"name", "depth_options"}});
                if(opts.is_object() && py_truthy(get(opts, "depth_shadow"))) {
                    depth::Reads r;
                    broker::Broker *bp = &b;
                    r.depth_quote = [bp](const std::string &s, int n) { return bp->call("depth_quote", J{{"symbol", s}, {"depth", n}}); };
                    if(has("ticks")) r.ticks = [bp](const std::string &s, int n) { return bp->call("ticks", J{{"symbol", s}, {"count", n}}); };
                    J lv = get(opts, "depth_levels");
                    depth_col = std::make_unique<depth::Collector>(r, py_truthy(lv) ? (int)fnum(lv, "depth_levels") : 20);
                    depth_col->owner = true;
                }
            }
        } catch(const std::exception &e) {
            std::fprintf(stderr, "depth shadow off (%s)\n", e.what());
            depth_col.reset();
        }
        return depth_col.get();
    }

    // forecast_level2 (personal 11/25: "the forecast cone ... will certainly need to use level 2 data when available"):
    // the book's labels next to the cone's own files (<main data>/proc/osa_forecast/<day>/level2.jsonl), so the cone's
    // next fit can learn what the book adds. Labels only. Never throws.
    void forecast_level2(const std::string &ticker, const std::string &source, const J &nar) {
        try {
            if(py_str(get(nar, "book")) != "level2" || py_str(get(nar, "full_book")) == "unknown") return;
            const char *m = std::getenv("OSA_CORE_MAIN_DATA");
            fs::path dir = ((m && *m) ? fs::path(m) : fs::path(paths.data_dir)) / "proc" / "osa_forecast" / day;
            fs::create_directories(dir);
            J line = J{{"time", now.substr(0, 19)}, {"ticker", ticker}, {"source", source},
                       {"core", (m && *m) ? fs::path(paths.data_dir).filename().string() : std::string("main")}};
            for(const char *k : {"full_book", "imbalance", "spread", "spread_trend", "sell_wall_price_up", "buy_wall_price_down", "turnover_vs_spread",
                                 "wall_above_within_pct", "wall_below_within_pct", "spoof_seen", "tape_side"})
                line[k] = get(nar, k);
            std::ofstream f((dir / "level2.jsonl").string(), std::ios::app);
            f << line.dump() << "\n";
        } catch(const std::exception &) {}
    }

    // book_journal (personal 11/25): the narrative's one line of words, per ticker, in the core's trading journal
    // (journal/book/<TICKER>.jsonl: time, day, kind, side, text). Buckets only, never a number. Never throws.
    void book_journal(const std::string &ticker, const std::string &side, const std::string &kind, const J &nar) {
        try {
            std::string text = depth::narrative_text(nar);
            if(text.empty()) {          // every trade gets a line: say when the book was not there (personal 11/25)
                std::string b = py_str(get(nar, "book"));
                text = b == "off" ? "Level 2 not available (no book reader for this core)" : "Level 2 not available (the book read failed or was skipped)";
            }
            fs::path dir = fs::path(paths.data_dir) / "journal" / "book";
            fs::create_directories(dir);
            std::string safe;
            for(char c : upper(ticker)) safe += (std::isalnum((unsigned char)c) || c == '.' || c == '-') ? c : '_';
            std::ofstream f((dir / (safe + ".jsonl")).string(), std::ios::app);
            f << J{{"time", now.substr(0, 19)}, {"day", day}, {"kind", kind}, {"side", side}, {"text", text}}.dump() << "\n";
            forecast_level2(upper(ticker), "trade_" + kind, nar);
        } catch(const std::exception &) {}
    }

    // _book_narrative: {'book_narrative': buckets} for an entry / exit line when book_narrative is on (never live),
    // else {} (and no book read). No collector: every bucket unknown, book 'off'. Never throws.
    J book_narrative(const std::string &ticker, const J &price, const J &shares, const std::string &side = "BUY", const std::string &kind = "entry",
                     const J &stop = J(), const std::string &gate = "none", const J &reasons = J::array()) {
        if(!book_narrative_on()) return J::object();
        try {
            depth::Collector *col = depth_collector();
            J nar = col ? col->book_narrative(ticker, price, shares, side, kind, stop, gate, reasons) : depth::unknown_narrative(kind, "off", gate, reasons);
            book_journal(ticker, side, kind, nar);
            return J{{"book_narrative", nar}};
        } catch(const std::exception &) {
            J nar = depth::unknown_narrative(kind, "none", gate, reasons);
            book_journal(ticker, side, kind, nar);
            return J{{"book_narrative", nar}};
        }
    }

    // _depth_held: with book_narrative on, an in-memory book sample of each held name due one (at most once a minute,
    // a few a pass), after the pass's own work, so the wall tracker and the spread trend are warm at the exit.
    // Writes nothing (non-display). Never throws.
    void depth_held() {
        try {
            if(!book_narrative_on()) return;
            depth::Collector *col = depth_collector();
            if(!col) return;
            ledger::DayState s = state();
            std::vector<std::string> held;
            std::map<std::string, long long> shares;
            for(auto &p : s.held()) { held.push_back(p.first); shares[p.first] = p.second->shares(); }
            std::sort(held.begin(), held.end());
            for(const auto &t : col->due_held(held)) {
                const J *stop = s.stops.find(t);
                col->sample(t, get(prices, t), stop ? *stop : J(), J(shares[t]), "held");
            }
        } catch(const std::exception &) {
            std::fprintf(stderr, "depth held samples failed\n");
        }
    }

    J exit_narrative(const J &order, const J &d) {
        if(!book_narrative_on() || eq(order, "purpose", "entry")) return J::object();
        double nq = (py_truthy(get(d, "filled_qty")) ? fnum(d.at("filled_qty"), "q") : 0) - (py_truthy(get(order, "filled_qty")) ? fnum(order.at("filled_qty"), "q") : 0);
        if(nq <= 0) return J::object();
        std::string t = py_str(order.at("ticker"));
        return book_narrative(t, get(prices, t), J(nq), "SELL", "exit");
    }

    // ---- the screens

    bool no_average_down() const { return mode != "live" && st("no_average_down"); }

    J pre_info = J::object();                      // step 1's last answer per ticker (_pre_info)
    std::set<std::string> quota_forcing;          // quota forced buys (_quota_forcing)

    std::string add_flags(const std::string &ticker) {
        if(tox_info()) return "";
        std::vector<std::string> out;
        auto so = session_only(ticker);
        if(!so.first.empty()) out.push_back("session only (" + so.first + ")");
        J tox;
        for(const auto &r : ledger.records)
            if(eq(r, "event", "entry_levels") && get(r, "ticker") == J(ticker) && !get(r, "toxicity").is_null() && get(r, "toxicity") != J(""))
                tox = r.at("toxicity");
        if(!tox.is_null()) {
            try {
                double tv = reg::to_float(tox, "float");
                J thj = attr_or(settings, "toxicity_threshold", J(60));
                double th = py_truthy(thj) ? reg::to_float(thj, "float") : 60.0;
                if(tv >= th) out.push_back("toxicity " + py_str(tox));
            } catch(const std::exception &) {}
        }
        J info = get(pre_info, pyjson::py_upper(ticker));
        if(!info.is_object()) info = J::object();
        if(py_truthy(get(info, "hard_flags"))) {
            std::string f;
            for(const auto &x : info.at("hard_flags")) f += (f.empty() ? "" : ", ") + py_str(x);
            out.push_back("hard flags " + f);
        }
        if(py_truthy(get(get(info, "distressed"), "fired"))) out.push_back("distressed");
        bool china = false;
        for(auto &x : out) if(x.find("china") != std::string::npos) china = true;
        if(py_truthy(get(info, "china_small_cap")) && !china) out.push_back("china small cap");
        std::string s;
        for(size_t i = 0; i < out.size(); i++) s += (i ? "; " : "") + out[i];
        return s;
    }

    std::string add_reason(const std::string &ticker, const ledger::Holding *h, Opt price, Opt last) {
        double avg = h ? h->avg_cost() : 0.0;
        std::string flags = add_flags(ticker);
        if(!flags.empty()) return "no_average_down: never add to a flagged ticker (" + flags + ")";
        if(!avg) return "";
        if(!last) return "no_average_down: no last price to compare with the entry " + fmt_g4(avg);
        if(*last < avg) return "no_average_down: underwater (last " + fmt_g4(*last) + " under the average entry " + fmt_g4(avg) + ")";
        if(price && *price < avg) return "no_average_down: the buy " + fmt_g4(*price) + " is under the average entry " + fmt_g4(avg);
        return "";
    }
    static std::string fmt_g4(double v) { return fmt("%.4g", v); }

    const ledger::Holding *held_of(const ledger::DayState &s, const std::string &t) const {
        for(auto &h : s.held()) if(h.first == t) return h.second;
        return nullptr;
    }

    std::vector<planner::OrderIntent> no_add_screen(const std::vector<planner::OrderIntent> &intents) {
        if(!no_average_down() || intents.empty()) return intents;
        ledger::DayState s = state();
        std::vector<planner::OrderIntent> out;
        for(const auto &i : intents) {
            const ledger::Holding *h = held_of(s, i.ticker);
            if(i.purpose == "entry" && upper(i.side) == "BUY" && h && h->shares() > 0) {
                std::string why = add_reason(i.ticker, h, i.limit_price, num(get(prices, i.ticker)));
                if(!why.empty()) {
                    append("refused", J{{"ticker", i.ticker}, {"reason", why}, {"step", 3}, {"at", "place"}, {"leg", i.leg}});
                    continue;
                }
            }
            out.push_back(i);
        }
        return out;
    }

    bool plan_refused(const std::string &ticker, const J &lv, const std::vector<planner::OrderIntent> &intents) {
        std::string why = planner::invalid_plan(lv, intents);
        if(why.empty()) return false;
        bool seen = false;
        for(const auto &r : ledger.records)
            if(eq(r, "event", "invalid_plan") && get(r, "ticker") == J(ticker) && get(r, "reason") == J(why)) { seen = true; break; }
        if(!seen) {
            J levels = J::object();
            for(const auto &k : LEVEL_KEYS()) levels[k] = lv.is_object() ? get(lv, k) : J();
            J buys = J::array();
            for(const auto &i : intents) if(i.side == "BUY" && i.purpose == "entry") buys.push_back(opt_json(i.limit_price));
            append("invalid_plan", J{{"ticker", ticker}, {"reason", why}, {"levels", levels}, {"buys", buys}});
        }
        return true;
    }

    std::vector<planner::OrderIntent> plan_screen(const std::vector<planner::OrderIntent> &intents) {
        std::vector<planner::OrderIntent> out;
        for(const auto &i : intents) {
            if(i.side == "BUY" && i.purpose == "entry") {
                const J *lv = nullptr;
                for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
                    if(eq(*it, "event", "entry_levels") && get(*it, "ticker") == J(i.ticker)) { lv = &get(*it, "levels"); break; }
                if(lv && !lv->is_null() && plan_refused(i.ticker, *lv, {i})) continue;
            }
            out.push_back(i);
        }
        return out;
    }

    std::vector<planner::OrderIntent> pre_buy_screen(const std::vector<planner::OrderIntent> &intents) {
        std::vector<planner::OrderIntent> out;
        std::map<std::string, std::string> seen;
        for(const auto &i : intents) {
            if(i.purpose == "entry" && upper(i.side) == "BUY" && !quota_forcing.count(i.ticker)) {
                if(!seen.count(i.ticker)) {
                    std::string why = pre_buy_why(i.ticker, nullptr, get(prices, i.ticker));
                    if(step2_waived(i.ticker, why)) why = "";
                    seen[i.ticker] = why;
                    if(!why.empty()) {
                        bool dup = false;
                        size_t n = ledger.records.size(), from = n > 200 ? n - 200 : 0;
                        for(size_t k = from; k < n; k++) {
                            const J &r = ledger.records[k];
                            if(eq(r, "event", "refused") && get(r, "ticker") == J(i.ticker) && get(r, "reason") == J(why)) { dup = true; break; }
                        }
                        if(!dup) append("refused", merge(J{{"ticker", i.ticker}, {"reason", why}, {"step", step_of(why)}, {"at", "place"}},
                                                         mtf_refusal(i.ticker, why)));
                    }
                }
                if(!seen[i.ticker].empty()) continue;
            }
            out.push_back(i);
        }
        return out;
    }

    std::vector<planner::OrderIntent> checked(const std::vector<planner::OrderIntent> &intents) {
        ledger::DayState s = state();
        double band = risk::band_pct(settings, extended());
        std::vector<planner::OrderIntent> out;
        for(auto i : intents) {
            Opt last = num(get(prices, i.ticker));
            const ledger::Holding *h = held_of(s, i.ticker);
            Opt avg = h ? Opt(h->avg_cost()) : Opt();
            std::string why = risk::check_order(i, last, avg, band);
            if(why.empty()) out.push_back(i);
            else if(i.purpose == "exit" && !i.leg.empty() && i.leg.back() == 't') {
                double price = risk::safe_target(*i.limit_price, last, avg, band);
                append("order_check", J{{"ticker", i.ticker}, {"leg", i.leg}, {"reason", why}, {"limit_price", opt_json(i.limit_price)},
                                        {"new_limit_price", price}});
                i.limit_price = price;
                out.push_back(i);
            } else if(i.purpose == "entry") {
                append("order_check", J{{"ticker", i.ticker}, {"leg", i.leg}, {"reason", why}, {"limit_price", opt_json(i.limit_price)},
                                        {"new_limit_price", nullptr}});
            } else out.push_back(i);
        }
        std::set<std::string> resting;
        for(const J *o : s.open_orders()) {
            J k = J::array({get(*o, "ticker"), get(*o, "side"), get(*o, "order_type"), get(*o, "limit_price"), get(*o, "stop_price"), get(*o, "quantity")});
            resting.insert(twin_key(k));
        }
        return no_twins(out, resting);
    }

    // ---- the broker's per-symbol trade permission

    std::optional<tradable::Tradability> tradable_view;

    tradable::Tradability &tradability() {
        if(!tradable_view) {
            try {
                std::function<J(const J &)> fn;
                if(has("tradability")) fn = [this](const J &syms) { return b.call("tradability", J{{"symbols", syms}}); };
                tradable_view = tradable::Tradability(fn, mode, paths.mode_dir(mode), day, [this]() { return now; });
            } catch(const std::exception &e) {
                tradable_view = tradable::Tradability::make_unavailable(std::string("tradability check unavailable: ") + e.what());
            }
        }
        return *tradable_view;
    }

    std::string tradable_refusal(const std::string &ticker) {
        auto &tr = tradability();
        auto ks = tr.status(ticker);
        if(ks.first == "off" || ks.first == "open") return "";
        std::string t = pyjson::py_upper(ticker);
        std::string status = ks.second.is_null() ? "" : py_str(ks.second);
        if(ks.first == "blocked") {
            std::string why = "restricted at the broker: instrument status " + status + " (" + tradable::BLOCKED().at(status) + ")";
            bool seen = false;
            for(const auto &r : ledger.records) if(eq(r, "event", "restricted") && get(r, "ticker") == J(t)) { seen = true; break; }
            if(!seen) append("restricted", J{{"ticker", t}, {"message", why}, {"status", status}, {"source", "instrument"}});
            return why;
        }
        bool refuse = tradable::strict(mode);
        std::string what = !status.empty() ? "status " + status : (!tr.error.empty() ? tr.error : "no answer");
        std::string why = "tradability unknown at the broker (" + what + ")" + (refuse ? ": refused (live)" : ": allowed (paper)");
        bool seen = false;
        for(const auto &r : ledger.records) if(eq(r, "event", "tradable_unknown") && get(r, "ticker") == J(t)) { seen = true; break; }
        if(!seen) append("tradable_unknown", J{{"ticker", t}, {"status", ks.second}, {"reason", why}, {"refused", refuse}});
        return refuse ? why : "";
    }

    static bool entry_buy(const planner::OrderIntent &i) { return upper(i.side) == "BUY" && i.purpose == "entry"; }

    std::vector<planner::OrderIntent> tradable_screen(const std::vector<planner::OrderIntent> &intents) {
        bool any = false;
        for(auto &i : intents) if(entry_buy(i)) any = true;
        if(!any) return intents;
        std::set<std::string> refused;
        try {
            if(!tradability().enabled()) return intents;
            for(auto &i : intents) if(entry_buy(i) && !tradable_refusal(i.ticker).empty()) refused.insert(i.ticker);
        } catch(const std::exception &) {
            refused.clear();
            if(tradable::strict(mode)) for(auto &i : intents) if(entry_buy(i)) refused.insert(i.ticker);
        }
        std::vector<planner::OrderIntent> out;
        for(auto &i : intents) if(!(refused.count(i.ticker) && entry_buy(i))) out.push_back(i);
        return out;
    }

    // personal 12/01/2026: "Never buy above VWAP means all trades": the last check before any entry buy reaches the broker,
    // whatever path made it (list, runner, bounce, news slot, confirm break, add), when the core has the rule
    // (vwap_ext_block_pct > 0, mode block): a buy whose limit (a market buy: the last close) is over the session VWAP by
    // more than the limit is dropped and logged. The owner's manual tickets (osm...) are never screened.
    std::vector<planner::OrderIntent> vwap_place_screen(const std::vector<planner::OrderIntent> &intents) {
        double limit = py_truthy(attr_or(settings, "vwap_ext_block_pct", J(0))) ? sf("vwap_ext_block_pct") : 0;
        if(limit <= 0 || attr_or(settings, "vwap_ext_block_mode", J("block")) != J("block")) return intents;
        std::map<std::string, std::string> refused;
        for(auto &i : intents) {
            if(!entry_buy(i) || i.client_order_id.rfind("osm", 0) == 0 || refused.count(i.ticker)) continue;
            std::string why;
            try {
                // a limit buy: its own price against the VWAP (a pullback limit under the VWAP passes even while the last
                // close is over it); a market buy: the last close's extension (vwap_ext_gate)
                if(i.limit_price && *i.limit_price > 0) {
                    vwap_ext_gate(i.ticker, i.limit_price);                       // fills vwap_memo for this minute
                    const J &vw = vwap_memo[pyjson::py_upper(i.ticker) + "|" + now.substr(0, 16) + "|vwap"];
                    if(vw.is_number() && fnum(vw, "v") > 0 && *i.limit_price > fnum(vw, "v") * (1 + limit / 100))
                        why = "step3 vwap_ext buy " + fmt("%.4g", *i.limit_price) + " " + fmt("%.2f", 100 * (*i.limit_price / fnum(vw, "v") - 1)) +
                              "% over the VWAP " + fmt("%.4g", fnum(vw, "v"));
                } else why = vwap_ext_gate(i.ticker).first;
            } catch(const std::exception &) { why.clear(); }
            if(!why.empty()) refused[i.ticker] = why;
        }
        if(refused.empty()) return intents;
        std::vector<planner::OrderIntent> out;
        for(auto &i : intents) {
            auto it = refused.find(i.ticker);
            if(it != refused.end() && entry_buy(i) && i.client_order_id.rfind("osm", 0) != 0) continue;
            out.push_back(i);
        }
        for(auto &kv : refused)
            append("refused", J{{"ticker", kv.first}, {"reason", kv.second + " (at the order: never buy above VWAP)"}, {"step", 3}});
        return out;
    }

    J open_orders_json(const ledger::DayState &s) const {
        J out = J::array();
        for(const J *o : s.open_orders()) out.push_back(*o);
        return out;
    }

    std::vector<planner::OrderIntent> entry_buys_screen(const std::vector<planner::OrderIntent> &intents) {
        std::vector<std::pair<std::string, long long>> calls;
        for(auto &i : intents)
            if(entry_buy(i)) {
                bool found = false;
                for(auto &c : calls) if(c.first == i.ticker) { c.second++; found = true; }
                if(!found) calls.push_back({i.ticker, 1});
            }
        if(calls.empty()) return intents;
        J working = open_orders_json(state());
        std::set<std::string> refused;
        for(auto &c : calls) {
            std::string why = order_guard::entry_buys_refusal(settings, c.first, c.second, working);
            if(!why.empty()) { refused.insert(c.first); guard_refuse("place", c.first, why, false); }
        }
        std::vector<planner::OrderIntent> out;
        for(auto &i : intents) if(!(refused.count(i.ticker) && entry_buy(i))) out.push_back(i);
        return out;
    }

    // order_guard._broker_working_buys
    std::vector<std::string> broker_working_buys(const ledger::DayState &s) {
        std::set<std::string> out;
        J details;
        try {
            if(has("open_order_details")) details = b.call("open_order_details", J::object());
            else if(has("open_order_map")) details = b.call("open_order_map", J::object());
        } catch(const std::exception &) { return {}; }
        if(details.is_object())
            for(auto it = details.begin(); it != details.end(); ++it) {
                J d = py_truthy(it.value()) ? it.value() : J::object();
                const J *mine = s.orders.find(it.key());
                J m = mine && py_truthy(*mine) ? *mine : J::object();
                J sj = py_truthy(get(d, "side")) ? get(d, "side") : get(m, "side");
                std::string side = upper(py_truthy(sj) ? py_str(sj) : "");
                J tk = py_truthy(get(d, "symbol")) ? get(d, "symbol") : get(m, "ticker");
                if(side == "BUY" && py_truthy(tk)) out.insert(py_str(tk));
            }
        return std::vector<std::string>(out.begin(), out.end());
    }

    bool guard_refused(const std::vector<planner::OrderIntent> &group) {
        J buys = J::array();
        for(auto &i : group)
            if(entry_buy(i)) {
                bool found = false;
                for(auto &x : buys) if(x[0] == J(i.ticker)) { x[1] = x[1].get<long long>() + 1; found = true; }
                if(!found) buys.push_back(J::array({i.ticker, 1LL}));
            }
        if(!buys.empty()) {
            ledger::DayState s = state();
            J held = J::object();
            std::string perr;
            std::vector<std::string> working;
            if(order_guard::position_cap(settings, mode)) {
                try { held = b.positions(); } catch(const std::exception &e) { perr = e.what(); }
                if(perr.empty()) working = broker_working_buys(s);
            }
            auto r = order_guard::check_buys(settings, mode, buys, open_orders_json(s), held, working, false, perr);
            if(!r.first.empty()) { guard_refuse("place", group[0].ticker, r.first, r.second); return true; }
        }
        bool reducing = true;
        for(auto &i : group) if(upper(i.side) != "SELL") reducing = false;
        std::string why = order_rate.admit("place", (long long)group.size(), reducing);
        if(!why.empty()) { guard_refuse("place", group[0].ticker, why, true); return true; }
        return false;
    }

    // Bracket entries (the personal core 11/25: "the stop is live the moment you're in"): with <core data root>/etc/
    // entry_bracket.on, a virtual / dry-run entry buy carries its stop (osa_bracket_stop) and the virtual broker works
    // that stop from the fill until the trader's own exits replace it. No file (production, other cores): unchanged.
    bool bracket_on() const {
        if(mode != "virtual" && mode != "dry_run") return false;
        const char *d = std::getenv("OSAdata");
        struct stat st;
        return d && ::stat((std::string(d) + "/etc/entry_bracket.on").c_str(), &st) == 0;
    }
    // An all-manual day (<core data root>/etc/manual_only.on, personal 11/25: "I make all the trades for the day"): the
    // trader takes no automatic entries; it still manages its positions' exits, and the manual tickets trade as usual
    bool manual_only() const {
        const char *d = std::getenv("OSAdata");
        struct stat st;
        return d && ::stat((std::string(d) + "/etc/manual_only.on").c_str(), &st) == 0;
    }
    void cancel_brackets(const std::vector<planner::OrderIntent> &intents) {
        std::set<std::string> done;
        for(const auto &i : intents) {
            if(i.side != "SELL" || done.count(i.ticker)) continue;
            done.insert(i.ticker);
            std::string clean;
            for(char c : pyjson::py_upper(i.ticker)) if((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) clean += c;
            for(int n = 1; n < 5; n++) {
                std::string cid = prefix_of(day) + clean + "b" + std::to_string(n) + "bs";
                try {
                    J o = b.order(cid);
                    std::string stt = py_truthy(o) ? py_str(get(o, "status")) : "";
                    if(stt == "SUBMITTED" || stt == "PLACED" || stt == "PENDING" || stt == "PARTIAL_FILLED") {
                        b.cancel(cid);
                        append("cancel_requested", J{{"ticker", i.ticker}, {"client_order_id", cid}, {"reason", "bracket stop replaced by the exits"}});
                    }
                } catch(const std::exception &) {}
            }
        }
    }

    void place(std::vector<planner::OrderIntent> intents, bool preview = true, long long version = 1) {
        if(intents.empty()) return;
        intents = no_add_screen(pre_buy_screen(checked(plan_screen(intents))));
        intents = entry_buys_screen(intents);
        intents = tradable_screen(intents);
        intents = vwap_place_screen(intents);
        bool bracket = bracket_on();
        if(bracket) cancel_brackets(intents);
        std::vector<std::pair<std::string, std::vector<planner::OrderIntent>>> combos;
        for(auto &i : intents) {
            std::string k = !i.combo_id.empty() ? i.combo_id : i.client_order_id;
            bool found = false;
            for(auto &c : combos) if(c.first == k) { c.second.push_back(i); found = true; break; }
            if(!found) combos.push_back({k, {i}});
        }
        ledger::DayState s = state();
        for(auto &cg : combos) {
            auto &group = cg.second;
            bool skip = false;
            for(auto &i : group) if(ledger::reject_count(s, intent_key(i)) >= (long long)sf("reject_resend_max")) { skip = true; break; }
            if(skip) continue;
            J combo_id = group[0].combo_type == "OCO" ? J(cg.first) : J();
            J batch = J::array();
            for(auto &i : group) {
                J w = planner::to_webull(i);
                if(bracket && i.side == "BUY" && i.purpose == "entry") {
                    Opt stop = num(get(levels(i.ticker, J::object()), "Stop_Exit"));
                    if(stop && *stop > 0) w["osa_bracket_stop"] = planner::price_text(*stop);
                }
                batch.push_back(w);
            }
            if(guard_refused(group)) continue;
            J res;
            bool placing = false;
            try {
                if(preview) {
                    if(combo_id.is_null()) b.preview(batch, J());
                    else for(auto o : batch) { o["combo_type"] = "NORMAL"; b.preview(J::array({o}), J()); }
                }
                placing = true;
                res = b.place(batch, combo_id);
            } catch(const broker::BrokerError &e) {
                // the place itself failed on a timeout / network / 5xx: the broker may have the order anyway (review
                // 11/20). The intents are kept as place_unknown; reconcile_open_orders asks the broker about each one
                // and adopts it (placed, then synced) if it exists, so a fill is protected and flattened
                if(placing && e.error_class() == broker::INFRA) {
                    J recs = J::array();
                    for(auto &i : group) recs.push_back(i.record());
                    try { append("place_unknown", J{{"intents", recs}, {"version", version}, {"error", std::string(e.what()).substr(0, 200)}}); } catch(const std::exception &) {}
                }
                const planner::OrderIntent *lead = &group[0];
                for(auto &i : group) if(i.order_type == "LIMIT") { lead = &i; break; }
                OrderError oe(e, order_info(lead->record(), "place"));
                oe.intents = group;
                oe.version = version;
                throw oe;
            }
            std::set<std::string> book;
            if(news_book::enabled(settings)) book = news_book::tickers(ledger.records);
            for(auto &i : group) {
                J extra = book.count(i.ticker) ? J{{"book", "news"}} : J::object();
                extra = merge(extra, slot_tag(i.ticker));
                J r = res.is_object() ? res : J::object();
                append("placed", merge(J{{"intent", i.record()}, {"order_id", get(r, "order_id")}, {"combo_order_id", get(r, "combo_order_id")},
                                         {"version", version}}, extra));
            }
        }
    }

    // ---- exit helpers the error handling calls

    void exit_duplicate(const std::string &ticker, const broker::BrokerError &e, const std::string &session) {
        J o = error_order(e);
        const OrderError *oe = dynamic_cast<const OrderError *>(&e);
        std::vector<planner::OrderIntent> intents = oe ? oe->intents : std::vector<planner::OrderIntent>{};
        long long version = oe && oe->version ? oe->version : 0;
        if(!version) {
            ledger::DayState sv_ = state();
            const J *v = sv_.exit_versions.find(ticker);
            version = v && py_truthy(*v) ? (long long)fnum(*v, "v") : 1;
        }
        J found = J::array();
        for(auto &i : intents) {
            J d;
            try { d = b.order(i.client_order_id); } catch(const broker::BrokerError &) { d = J::object(); }
            if(py_truthy(d) && py_truthy(get(d, "status")) && !state().orders.find(i.client_order_id)) {
                append("placed", merge(J{{"intent", i.record()}, {"order_id", get(d, "order_id")}, {"combo_order_id", nullptr},
                                         {"version", version}, {"reconciled", true}}, slot_tag(ticker)));
                found.push_back(i.leg);
            }
        }
        append("exit_duplicate", J{{"ticker", ticker}, {"leg", get(o, "leg")}, {"price", get(o, "price")}, {"session", session},
                                   {"code", e.code}, {"reconciled", found}});
        if(!intents.empty() && found.size() == intents.size()) return;
        target_refused(ticker, o, session);
    }

    void target_refused(const std::string &ticker, const J &o, const std::string &session) {
        ledger::DayState s = state();
        const ledger::Holding *h = held_of(s, ticker);
        append("target_refused", J{{"ticker", ticker}, {"leg", get(o, "leg")}, {"price", get(o, "price")}, {"session", session}});
        if(!h || extended()) return;
        const J *sj = s.stops.find(ticker);
        Opt stop = sj && py_truthy(*sj) ? num(*sj) : Opt();
        if(!stop) {
            Opt lv = num(get(levels(ticker, J::object()), "Stop_Exit"));
            if(lv && *lv) stop = lv;
        }
        std::string exit = "exit";
        double covered = 0;
        std::vector<double> parts;
        for(const J *x : s.open_orders(&ticker, &exit))
            if(eq(*x, "order_type", "STOP_LOSS")) parts.push_back(fnum(x->at("quantity"), "q") - (py_truthy(get(*x, "filled_qty")) ? fnum(x->at("filled_qty"), "f") : 0));
        covered = parts.empty() ? 0 : py_sum(parts);
        long long rest = (long long)(h->shares() - covered);
        if(rest <= 0 || !stop || !*stop) return;
        Opt last = num(get(prices, ticker));
        if(last && *last <= *stop) {
            std::vector<J> exits;
            for(const J *x : s.open_orders(&ticker, &exit)) exits.push_back(*x);
            double l = *last, sp = *stop;
            guard(ticker, [&] { stop_out(ticker, exits, l, "stop " + fmt("%.2f", sp) + " at or above the market (last " + fmt("%.2f", l) + ")", Opt(sp)); });
            return;
        }
        const J *vj = s.exit_versions.find(ticker);
        long long version = (vj && py_truthy(*vj) ? (long long)fnum(*vj, "v") : 0) + 1;
        planner::OrderIntent i;
        i.ticker = ticker; i.leg = "ps"; i.side = "SELL"; i.order_type = "STOP_LOSS"; i.quantity = rest;
        i.client_order_id = planner::client_order_id(day, ticker, "psv" + std::to_string(version));
        i.stop_price = strategy::px(*stop);
        i.purpose = "exit";
        guard(ticker, [&] { place({i}, true, version); });
    }

    long long target_bump(const std::string &ticker) const {
        std::string session = phase.empty() ? "closed" : phase;
        long long n = 0;
        for(const auto &r : ledger.records) if(eq(r, "event", "target_refused") && get(r, "ticker") == J(ticker) && get(r, "session") == J(session)) n++;
        return n;
    }

    // the rate budget priority while a stop-out runs (Python _protect_priority)
    template <class F> void protect_priority(F &&fn) {
        J before;
        bool bridge = has("priority");
        if(bridge) { try { before = b.call("attr", J{{"name", "priority"}}); } catch(const std::exception &) {} }
        bool lift = before == J("fast");
        if(lift) b.call("set_priority", J{{"priority", "cycle"}});
        try { fn(); } catch(...) { if(lift) b.call("set_priority", J{{"priority", before}}); throw; }
        if(lift) b.call("set_priority", J{{"priority", before}});
    }

    void stop_out(const std::string &ticker, const std::vector<J> &open_exits, double last, const std::string &why, Opt stop = Opt(),
                  std::optional<long long> shares = std::nullopt) {
        protect_priority([&] { stop_out_now(ticker, open_exits, last, why, stop, shares); });
    }

    void stop_out_now(const std::string &ticker, const std::vector<J> &open_exits, double last, const std::string &why, Opt stop,
                      std::optional<long long> shares) {
        for(const auto &o : open_exits) cancel(o, why);
        ledger::DayState s = state();
        const ledger::Holding *h = held_of(s, ticker);
        std::string exit = "exit";
        if(!h || !s.open_orders(&ticker, &exit).empty()) return;
        const J *vj = s.exit_versions.find(ticker);
        long long version = (vj && py_truthy(*vj) ? (long long)fnum(*vj, "v") : 0) + 1;
        if(stop) append("ext_stop", J{{"ticker", ticker}, {"last", last}, {"stop", *stop}, {"session", phase_j()}});
        long long hs = (long long)h->shares();
        long long qty = shares ? std::min(*shares, hs) : hs;
        place({planner::stop_out_intent(ticker, qty, last, sf("ext_stop_slippage_pct"), day, version)}, true, version);
    }
