// trader_cycle.inc (inside class Trader, trader.h): the 5 minute cycle (Trader.cycle / _cycle), the fast pass
// between cycles, the trend refresh of the plan rows, the working-buy cancels (broken setup, average down, TTLs,
// halts, the re-check), the news book's risk and kill switch, and the owner's controls and commands.

    // ---- the plan rows' fresh reads (intraday.analyze on the SIP run's C++ port)

    static siprun::Frame sip_frame(const mtf::TB &b) {
        siprun::Frame f;
        for(size_t i = 0; i < b.size(); i++) {
            siprun::IBar x;
            double t = b.t[i];
            x.ts = (int64_t)std::llround(flatten_price::et_to_utc(t));
            x.o = b.o[i]; x.h = b.h[i]; x.l = b.l[i]; x.c = b.c[i]; x.v = b.v[i];
            x.minute = mtf::minute_of_day(t);
            std::string d = civil_date(mtf::day_of(t));
            x.day = std::stoi(d.substr(0, 4)) * 10000 + std::stoi(d.substr(5, 2)) * 100 + std::stoi(d.substr(8, 2));
            f.push_back(x);
        }
        return f;
    }

    std::map<std::string, std::optional<mtf::TB>> cycle_bars;      // this pass's 5 minute bars (_bars)

    J refresh(J &rows, const std::vector<std::string> &tickers) {
        J px_ = J::object();
        bars_.clear();
        cycle_bars.clear();
        int today = std::stoi(day.substr(0, 4)) * 10000 + std::stoi(day.substr(5, 2)) * 100 + std::stoi(day.substr(8, 2));
        for(const auto &t : tickers) {
            J *row = rows.contains(t) ? &rows[t] : nullptr;
            std::optional<mtf::TB> bars;
            if(io.bars_loader) { try { bars = io.bars_loader(t); } catch(const std::exception &) { bars.reset(); } }
            cycle_bars[t] = bars;
            bars_[t] = bars ? std::optional<Frame>(tb_frame(*bars)) : std::nullopt;
            if(row && bars && !bars->empty()) {
                siprun::Frame sf2 = sip_frame(*bars);
                J an = siprun::intraday_analyze(sf2, *row, today, "halfway", num(get(*row, "ATR_14")), 10);
                for(auto it = an.begin(); it != an.end(); ++it) (*row)[it.key()] = it.value();
                siprun::Frame sess = siprun::today_session(sf2, today);
                std::vector<double> lows;
                for(auto &x : sess) lows.push_back(x.l);
                (*row)["Higher_Low"] = strategy::higher_low(lows);
            } else if(bars && !bars->empty()) {
                px_[t] = bars->c.back();
            }
            if(row) { Opt il = num(get(*row, "Intraday_Last")); if(il && *il) px_[t] = *il; }
        }
        return px_;
    }

    // ---- the working buys

    Opt low_since(const std::string &ticker, double since) {
        std::optional<Frame> dayb;
        if(cache_mode() != "off") {
            try {
                auto b1 = bar_cache::frame(cache_dir(), ticker, now);
                if(b1) {
                    Frame f = plan_rules::bars_to(tb_frame(*b1), now);
                    f = frame_where(f, [&](size_t i) { return f.t[i].substr(0, 10) == day; });
                    if(!f.empty()) dayb = f;
                }
            } catch(const std::exception &) {}
        }
        if(!dayb) {
            auto it = cycle_bars.find(ticker);
            if(it == cycle_bars.end() || !it->second || it->second->empty()) return Opt();
            int today = std::stoi(day.substr(0, 4)) * 10000 + std::stoi(day.substr(5, 2)) * 100 + std::stoi(day.substr(8, 2));
            siprun::Frame sess = siprun::today_session(sip_frame(*it->second), today);
            Frame f;
            for(auto &x : sess) f.push(secs_iso(entry_discipline::utc_to_et(double(x.ts))), x.o, x.h, x.l, x.c, x.v);
            dayb = f;
        }
        Opt low;
        for(size_t i = 0; i < dayb->size(); i++)
            if(ts(*dayb, i) >= since && !std::isnan(dayb->l[i]) && (!low || dayb->l[i] < *low)) low = dayb->l[i];
        return low;
    }

    void cancel_broken_entries(const J &rows) {
        ledger::DayState s = state();
        std::vector<std::pair<std::string, std::vector<J>>> working;
        std::string entry = "entry";
        for(const J *o : s.open_orders(nullptr, &entry)) {
            std::string t = py_str(o->at("ticker"));
            bool f = false;
            for(auto &w : working) if(w.first == t) { w.second.push_back(*o); f = true; }
            if(!f) working.push_back({t, {*o}});
        }
        std::set<std::string> book = news_book::enabled(settings) ? news_book::tickers(ledger.records) : std::set<std::string>{};
        for(auto &w : working) {
            const std::string &ticker = w.first;
            std::vector<J> orders = w.second;
            Opt stop = num(get(levels(ticker, rows), "Stop_Exit"));
            const J *rj = s.stops.find(ticker);
            Opt raised = rj && py_truthy(*rj) ? num(*rj) : Opt();
            if(book.count(ticker) && !held_of(s, ticker)) raised.reset();
            if(raised && *raised && (!stop || !*stop || *raised > *stop)) stop = raised;
            if(!stop || !*stop) continue;
            std::vector<J> under, rest;
            for(auto &o : orders) {
                Opt lp = num(get(o, "limit_price"));
                bool buy = !o.contains("side") || eq(o, "side", "BUY");
                if(buy && lp && *lp && *stop >= *lp - 1e-9) under.push_back(o); else rest.push_back(o);
            }
            for(auto &o : under) {
                double lp = fnum(o.at("limit_price"), "l");
                std::string why = "stop " + fmt("%.4g", *stop) + " at or above the buy " + fmt("%.4g", lp);
                append("entry_broken", J{{"ticker", ticker}, {"stop", *stop}, {"leg", get(o, "leg")}, {"limit_price", o.at("limit_price")}, {"reason", why}});
                guard(ticker, [&] { cancel(o, "setup broken: " + why); });
            }
            if(rest.empty()) continue;
            Opt first_placed;
            for(const auto &r : ledger.records)
                if(eq(r, "event", "placed") && get(get(r, "intent"), "ticker") == J(ticker) && eq(get(r, "intent"), "purpose", "entry")) {
                    double t = entry_discipline::naive_et(py_str(r.at("time")));
                    if(!first_placed || t < *first_placed) first_placed = t;
                }
            Opt last = num(get(prices, ticker));
            Opt low = first_placed ? low_since(ticker, *first_placed) : Opt();
            std::string why;
            if(last && *last <= *stop) why = "last " + fmt("%.2f", *last) + " at or under the stop " + fmt("%.2f", *stop);
            else if(low && *low <= *stop) why = "traded at " + fmt("%.2f", *low) + ", at or under the stop " + fmt("%.2f", *stop) + ", since the buys went in";
            else continue;
            append("entry_broken", J{{"ticker", ticker}, {"stop", *stop}, {"last", opt_json(last)}, {"low", opt_json(low)}, {"reason", why}});
            for(auto &o : rest) cancel(o, "setup broken: " + why);
        }
        cancel_average_down();
        expire_ext_entries();
        cancel_halted_entries();
    }

    void cancel_average_down() {
        if(!no_average_down()) return;
        ledger::DayState s = state();
        std::string entry = "entry";
        std::vector<J> orders;
        for(const J *o : s.open_orders(nullptr, &entry)) orders.push_back(*o);
        for(auto &o : orders) {
            std::string t = py_str(o.at("ticker"));
            const ledger::Holding *h = held_of(s, t);
            if(!h || h->shares() <= 0 || upper(py_truthy(get(o, "side")) ? py_str(o.at("side")) : "BUY") != "BUY") continue;
            Opt last = num(get(prices, t)), price = num(get(o, "limit_price"));
            if(py_truthy(get(o, "filled_qty")) && fnum(o.at("filled_qty"), "f") > 0 && price && *price && h->avg_cost() && *price >= h->avg_cost() * 0.999 && add_flags(t).empty())
                continue;
            std::string why = add_reason(t, h, price, last ? last : Opt(h->avg_cost()));
            if(!why.empty()) {
                append("no_average_down", J{{"ticker", t}, {"leg", get(o, "leg")}, {"reason", why}});
                cancel(o, why);
            }
        }
    }

    std::set<std::string> quota_forced() const {
        std::set<std::string> out;
        for(const auto &r : ledger.records) if(eq(r, "event", "entry_levels") && py_truthy(get(get(r, "quota"), "forced"))) out.insert(py_str(r.at("ticker")));
        return out;
    }

    std::pair<std::string, J> regular_expiry(const J &o, double age_s, long long rttl, long long hard, Opt last) {
        double mins = age_s / 60;
        if(hard && mins >= hard) return {"regular-session buy still working after " + std::to_string(hard) + " min (hard limit)", J{{"hard_min", hard}}};
        if(!rttl || mins < rttl) return {"", J::object()};
        double away = py_truthy(attr_or(settings, "regular_entry_ttl_away_pct", J(0))) ? sf("regular_entry_ttl_away_pct") : 0;
        if(away <= 0) return {"regular-session buy still working after " + std::to_string(rttl) + " min", J::object()};
        Opt limit = num(get(o, "limit_price"));
        if(!last || !limit || !*limit) return {"regular-session buy still working after " + std::to_string(rttl) + " min (no price for the " + fmt_g(away) + "% away test)", J{{"away_pct", away}}};
        if(*last > *limit * (1 + away / 100))
            return {"regular-session buy still working after " + std::to_string(rttl) + " min, the price " + fmt("%.4g", *last) + " " + fmt("%.1f", 100 * (*last / *limit - 1)) +
                        "% over the limit " + fmt("%.4g", *limit) + " (> " + fmt_g(away) + "%)",
                    J{{"away_pct", away}, {"last", *last}, {"limit", *limit}}};
        return {"", J::object()};
    }

    void expire_ext_entries() {
        long long ttl = py_truthy(attr(settings, "ext_entry_ttl_min")) ? (long long)sf("ext_entry_ttl_min") : 0;
        long long rttl = py_truthy(attr_or(settings, "regular_entry_ttl_min", J(0))) ? (long long)sf("regular_entry_ttl_min") : 0;
        long long hard = py_truthy(attr_or(settings, "regular_entry_ttl_hard_min", J(0))) ? (long long)sf("regular_entry_ttl_hard_min") : 0;
        auto candle_set = model_entries("candle"), china_set = model_entries(china_timing::CHINA);
        if(!ttl && !rttl && !hard && !st("pre_entry_cancel_at_open") && candle_set.empty() && china_set.empty()) return;
        std::set<std::string> forced = (rttl || hard) ? quota_forced() : std::set<std::string>{};
        std::map<std::string, double> placed;
        std::map<std::string, std::string> placed_iso;
        for(const auto &r : ledger.records)
            if(eq(r, "event", "placed") && eq(get(r, "intent"), "purpose", "entry")) {
                std::string cid = py_str(r.at("intent").at("client_order_id"));
                placed[cid] = entry_discipline::naive_et(py_str(r.at("time")));
                placed_iso[cid] = py_str(r.at("time"));
            }
        ledger::DayState s = state();
        std::string entry = "entry";
        std::vector<J> orders;
        for(const J *o : s.open_orders(nullptr, &entry)) orders.push_back(*o);
        double t_now = now_s();
        J pom = attr_or(settings, "pre_entry_cancel_before_open_min", J(0));
        int pre_open_min = py_truthy(pom) ? int(fnum(pom, "pre_entry_cancel_before_open_min")) : 0;
        for(auto &o : orders) {
            std::string cid = py_str(o.at("client_order_id")), t = py_str(o.at("ticker"));
            bool have = placed.count(cid);
            double at = have ? placed[cid] : 0;
            double cttl = py_truthy(attr(settings, "candle_entry_ttl_min")) ? sf("candle_entry_ttl_min") : 0;
            double xttl = py_truthy(attr(settings, "china_timing_entry_ttl_min")) ? sf("china_timing_entry_ttl_min") : 0;
            std::string session = o.contains("session") ? py_str(o.at("session")) : "";
            if(have && candle_set.count(t) && t_now - at >= cttl * 60 && cttl) cancel(o, "candle buy unfilled after " + fmt_g(cttl) + " min");
            else if(have && china_set.count(t) && xttl && t_now - at >= xttl * 60) cancel(o, "China timing buy unfilled after " + fmt_g(xttl) + " min");
            else if(ttl && session == "ALL" && have && t_now - at >= ttl * 60) cancel(o, "extended-hours buy still working after " + std::to_string(ttl) + " min");
            else if((rttl || hard) && (o.contains("session") ? session : std::string("CORE")) == "CORE" &&
                    upper(o.contains("side") ? py_str(o.at("side")) : "BUY") == "BUY" && have && !candle_set.count(t) && !china_set.count(t) && !forced.count(t) &&
                    t_now - at >= double(rttl && hard ? std::min(rttl, hard) : (rttl ? rttl : hard)) * 60) {
                auto rx = regular_expiry(o, t_now - at, rttl, hard, num(get(prices, t)));
                if(rx.first.empty()) continue;
                append("entry_expired", merge(J{{"ticker", t}, {"leg", get(o, "leg")}, {"placed_at", placed_iso[cid].substr(0, 26)}, {"ttl_min", rttl}, {"reason", rx.first}}, rx.second));
                guard(t, [&] { cancel(o, rx.first); });
            } else if(st("pre_entry_cancel_at_open") && session == "ALL" && have && mtf::minute_of_day(at) < 570 &&
                      (phase == "regular" || (mtf::minute_of_day(t_now) < 570 && mtf::minute_of_day(t_now) >= 570 - pre_open_min)))
                // pre_entry_cancel_before_open_min (SIP review 12/07): before 9:30, so the opening print can't fill it first
                cancel(o, phase == "regular" ? "pre-market buy still working at the open" : "pre-market buy cancelled before the open");
        }
    }

    void cancel_halted_entries() {
        if(!st("halt_guard")) return;
        std::vector<std::pair<std::string, std::vector<J>>> working;
        ledger::DayState s = state();
        std::string entry = "entry";
        for(const J *o : s.open_orders(nullptr, &entry)) {
            if(upper(o->contains("side") ? py_str(o->at("side")) : "BUY") != "BUY" || !py_truthy(get(*o, "placed_at"))) continue;
            std::string t = py_str(o->at("ticker"));
            bool f = false;
            for(auto &w : working) if(w.first == t) { w.second.push_back(*o); f = true; }
            if(!f) working.push_back({t, {*o}});
        }
        for(auto &w : working) {
            auto halts = halt_items(w.first);
            if(halts.empty()) continue;
            double first = 1e300;
            for(auto &o : w.second) first = std::min(first, entry_discipline::naive_et(py_str(o.at("placed_at"))));
            double since = flatten_price::et_to_utc(first);
            std::vector<J> fresh;
            for(auto &h : halts) {
                try { double u = htf::utc_secs(py_str(get(h, "time"))); if(u >= since) fresh.push_back(h); } catch(const std::exception &) {}
            }
            if(fresh.empty()) continue;
            std::string why = "halted after the buy went in (" + news_gate::cp_slice(py_str(get(fresh[0], "title")), 0, 80) + ")";
            J legs = J::array();
            for(auto &o : w.second) legs.push_back(get(o, "leg"));
            append("entry_halted", J{{"ticker", w.first}, {"reason", why}, {"legs", legs}});
            for(auto &o : w.second) if(!guard(w.first, [&] { cancel(o, "halt guard: " + why); })) break;
        }
    }

    // _candle_plan (candle_mode): the list's rows and the Alpaca SIP gainers in the price range, each with a triggered
    // long book pattern on its closed bars (setups.h candles::), best score first
    J candle_plan(const J &plan) {
        if(!candle_closed().empty()) return J::array();
        std::vector<std::string> order;
        std::map<std::string, J> rows;
        for(const auto &r : plan) {
            if(!py_truthy(get(r, "Ticker"))) continue;
            std::string t = py_str(r.at("Ticker"));
            if(!rows.count(t)) order.push_back(t);
            rows[t] = r;
        }
        J gl;
        try { gl = candles::gainers(fs::path(news_root()).parent_path().string()); } catch(const std::exception &) { gl = J::array(); }
        for(const auto &g : gl) {
            std::string t = py_str(get(g, "Ticker"));
            if(rows.count(t)) continue;
            order.push_back(t);
            rows[t] = J{{"Ticker", get(g, "Ticker")}, {"Price", get(g, "Price")}, {"Gainer_Change", get(g, "Change")}, {"Source", "Alpaca SIP gainers"}};
        }
        std::vector<J> out;
        double tn = now_s();
        for(const auto &t : order) {
            const J &r = rows[t];
            if(!candles::in_range(r, settings)) continue;
            const std::optional<Frame> &bars = plan_bars(t);
            if(!bars || bars->empty()) continue;
            Frame full = plan_rules::bars_to(*bars, now);
            Frame closed = frame_where(full, [&](size_t i) { return ts(full, i) + 60 <= tn; });
            if(closed.size() < 3) continue;
            double last = full.c[full.size() - 1];
            if(!(sf("candle_min_price") <= last && last <= sf("candle_max_price"))) continue;
            auto cached = pattern_frame(t);
            if(cached) closed = frame_where(*cached, [&](size_t i) { return ts(*cached, i) + 60 <= tn; });
            J items = pattern_items(t, closed, cached ? J::array({"1m", "2m", "5m"}) : J::array({"1m", "5m"}), -1);
            J pm = attr(settings, "pattern_mode");
            if(lower(py_truthy(pm) ? py_str(pm) : "off") == "edge") {
                J keep = J::array();
                for(const auto &i : items) if(eq(i, "verdict", "EDGE")) keep.push_back(i);
                items = keep;
            }
            J item = candles::pick(items, last, settings, [](const J &i) { return pattern_use(i); });
            if(py_truthy(item)) out.push_back(candles::row(r, t, item, last, settings, day, phase));
        }
        std::stable_sort(out.begin(), out.end(), [](const J &a, const J &b) {
            auto sig = [](const J &r) { return py_truthy(get(r, "Pattern_Signal")) ? fnum(r.at("Pattern_Signal"), "s") : 0.0; };
            return -sig(a) < -sig(b);
        });
        J o = J::array();
        for(auto &r : out) o.push_back(r);
        return o;
    }

    // ---- the China timing core (china_timing_mode, china_timing.h)

    // china_timing.facts: the ticker's Finviz facts (finviz_facts: Market_Cap, Country, ...) plus Sector, Industry and
    // Company from the facts files
    J china_facts(const std::string &ticker) {
        J out = finviz_facts_of(ticker);
        if(!out.is_object()) out = J::object();
        try {
            const J &f = get(facts_all, pyjson::py_upper(ticker));
            if(f.is_object())
                for(auto kv : std::vector<std::pair<const char *, const char *>>{{"sector", "Sector"}, {"industry", "Industry"}, {"company", "Company"}}) {
                    const J &v = get(f, kv.first);
                    if(!(v.is_null() || (v.is_string() && v.get<std::string>().empty()))) out[kv.second] = v;
                }
        } catch(const std::exception &) {}
        return out;
    }

    // _china_candidates: {ticker: (row with the facts, China reason, facts)} of the list's rows and the Alpaca gainers
    // that are China small caps at or over china_timing_min_price (sorted by ticker)
    struct ChinaCand { J full; std::string why; J fx; };
    std::map<std::string, ChinaCand> china_candidates(const J &plan) {
        std::vector<std::string> order;
        std::map<std::string, J> rows;
        for(const auto &r : plan) {
            if(!py_truthy(get(r, "Ticker"))) continue;
            std::string t = py_str(r.at("Ticker"));
            if(!rows.count(t)) order.push_back(t);
            rows[t] = r;
        }
        J gl;
        try { gl = candles::gainers(fs::path(news_root()).parent_path().string()); } catch(const std::exception &) { gl = J::array(); }
        for(const auto &g : gl) {
            std::string t = py_str(get(g, "Ticker"));
            if(rows.count(t)) continue;
            order.push_back(t);
            rows[t] = J{{"Ticker", get(g, "Ticker")}, {"Price", get(g, "Price")}, {"Gainer_Change", get(g, "Change")}, {"Source", "Alpaca SIP gainers"}};
        }
        std::map<std::string, ChinaCand> out;
        double min_price = py_truthy(attr(settings, "china_timing_min_price")) ? sf("china_timing_min_price") : 0.0;
        for(const auto &t : order) {
            std::pair<std::string, J> cf;
            J fx;
            try {
                fx = china_facts(t);
                cf = china_timing::china_of(rows[t], fx);
            } catch(const std::exception &) { continue; }      // a bad fact never stops a cycle
            if(cf.first.empty()) continue;
            Opt price;
            for(const char *k : {"Intraday_Last", "Price", "Close", "Reference_Price"}) {
                Opt x = num(get(cf.second, k));
                if(x && *x != 0.0) { price = x; break; }
            }
            if(price && *price < min_price) continue;
            out[t] = ChinaCand{cf.second, cf.first, fx};
        }
        return out;
    }

    // _china_refuse: one 'refused' line per ticker and reason a day (step 3: the core's own entry filter)
    void china_refuse(const std::string &ticker, const std::string &reason, const J &row, const J &extra = J::object()) {
        for(const auto &r : ledger.records)
            if(eq(r, "event", "refused") && get(r, "ticker") == J(ticker) && get(r, "reason") == J(reason)) return;
        append("refused", merge(merge(J{{"ticker", ticker}, {"reason", reason}, {"step", 3}, {"model", china_timing::CHINA}},
                                      tox_fields(py_truthy(row) ? row : J::object())), extra));
    }

    // _china_plan (china_timing_mode): the China small caps of the list and the gainers whose grid has
    // china_timing_min_aligned+ timeframes bullish and whose last price is over the VWAP, not locked by a no-catalyst /
    // toxic first spike; their rows (Model 'china_timing') at the halt-risk size. With china_timing_short, the
    // first_spike_short rows for the short trader (china_short_rows).
    J china_short_rows = J::array();
    J china_plan(const J &plan) {
        china_short_rows = J::array();
        if(!china_closed().empty()) return J::array();
        auto cands = china_candidates(plan);
        if(cands.empty()) return J::array();
        if(mtf_feed::is_live(now_s())) {          // the candidates' minute bars up to date in one batched request
            std::vector<std::string> tks;
            for(auto &c : cands) tks.push_back(c.first);
            try { bar_cache::refresh(cache_dir(), tks, now, cache_fetch()); } catch(const std::exception &) {}
        }
        J out = J::array();
        for(auto &c : cands) {
            const std::string &t = c.first;
            const J &full = c.second.full, &fx = c.second.fx;
            std::optional<Frame> m1 = china_m1(t);
            if(!m1 || m1->size() < 3) { china_refuse(t, "china_timing: no 1 minute bars", full); continue; }
            double last = m1->c[m1->size() - 1];
            Opt vw = china_timing::vwap(*m1);
            auto pick = [&](const char *k) -> J {
                if(py_truthy(get(fx, k))) return fx.at(k);
                if(py_truthy(get(full, k))) return full.at(k);
                return J("");
            };
            J info = J{{"country", pick("Country")}, {"sector", pick("Sector")}, {"industry", pick("Industry")}, {"china", c.second.why},
                       {"vwap", (vw && *vw != 0.0) ? J(py_round(*vw, 4)) : J()}, {"size_dollars", china_timing::effective_dollars(settings)},
                       {"size_note", china_timing::sizing_note(settings)}};
            long long at = china_timing::spike(*m1, get(full, "Prev_Close"), get(full, "Avg_Volume_3M"));
            long long short_at = -1;          // the short row shares the info dict in Python: it gets aligned / mtf too
            if(at >= 0) {
                std::string at_s = m1->t[(size_t)at];
                std::string kind = china_timing::spike_kind(china_timing::fresh_headline(news_root(), t, now),
                                                            tox_info() ? J() : get(full, "Toxicity"), settings);
                if(!kind.empty()) {
                    if(st("china_timing_short")) {
                        J sr = china_timing::short_row(t, *m1, at_s, now, settings, kind, info);
                        if(py_truthy(sr)) { short_at = (long long)china_short_rows.size(); china_short_rows.push_back(sr); }
                    }
                    if(st("china_timing_post_spike_lock")) {
                        china_refuse(t, "china_timing: post-spike lock (first spike " + at_s.substr(11, 5) + ", " + kind +
                                            "): no long for the rest of the day", full);
                        continue;
                    }
                }
            }
            J m = mtf_of(t);
            std::string reason = china_timing::entry_reason(m, Opt(last), vw, settings);
            if(!reason.empty()) { china_refuse(t, reason, full, J{{"mtf", mtf::text(m)}}); continue; }
            Opt al = china_timing::aligned(m);
            info["aligned"] = al ? J((long long)*al) : J();
            info["mtf"] = mtf::text(m);
            if(short_at >= 0) china_short_rows[(size_t)short_at]["China_Info"] = info;
            out.push_back(china_timing::row(full, t, last, settings, day, phase_j(), info));
        }
        return out;
    }

    // _recheck_resting_entries (resting_entry_recheck, 11/03 loss review B): each cycle the pre-buy steps 1-2 again on
    // every working entry BUY; a refusal cancels the ticker's working buys (entry_rechecked). The the owner quota's forced
    // buys are left alone; a failed check keeps the buy resting (fail open).
    void recheck_resting_entries(const J &rows, const J &prices) {
        if(!st("resting_entry_recheck")) return;
        std::vector<std::string> order;
        std::map<std::string, std::vector<J>> working;
        std::string entry = "entry";
        ledger::DayState s = state();
        for(const J *o : s.open_orders(nullptr, &entry)) {
            std::string side = o->contains("side") ? upper(py_str(o->at("side"))) : "BUY";
            if(side != "BUY") continue;
            std::string t = py_str(o->at("ticker"));
            if(!working.count(t)) order.push_back(t);
            working[t].push_back(*o);
        }
        if(working.empty()) return;
        if(st("mtf_gate") && !phase.empty() && mtf_feed::is_live(now_s())) {
            std::vector<std::string> tks = order;
            std::sort(tks.begin(), tks.end());
            try { bar_cache::refresh(cache_dir(), tks, now, cache_fetch()); } catch(const std::exception &) {}
        }
        std::set<std::string> forced = quota_forced();
        std::map<std::string, J> etypes;
        for(const auto &r : ledger.records) if(eq(r, "event", "entry_levels")) etypes[py_str(r.at("ticker"))] = get(r, "entry_type");
        bool hard_mode = lower(py_truthy(attr_or(settings, "resting_recheck_mode", J("any"))) ? py_str(attr(settings, "resting_recheck_mode")) : "any") == "hard";
        for(const auto &ticker : order) {
            if(forced.count(ticker)) continue;
            std::string why;
            try {
                const J *row = rows.contains(ticker) ? &rows.at(ticker) : nullptr;
                auto et = etypes.find(ticker);
                std::string etype = et != etypes.end() && et->second.is_string() ? et->second.get<std::string>() : "";
                why = pre_buy_why(ticker, row, get(prices, ticker), etype);
            } catch(const std::exception &) { continue; }
            if(why.empty() || step2_waived(ticker, why)) continue;
            int step = step_of(why);
            if(hard_mode) {
                auto kh = recheck_hard(ticker, step, why);
                if(kh.first) continue;
                why = kh.second;
            }
            J legs = J::array();
            for(auto &o : working[ticker]) legs.push_back(get(o, "leg"));
            append("entry_rechecked", J{{"ticker", ticker}, {"step", step}, {"reason", why}, {"legs", legs}});
            for(auto &o : working[ticker])
                if(!guard(ticker, [&] { cancel(o, "re-check step " + std::to_string(step) + ": " + why); })) break;
        }
    }
    // _recheck_hard (resting_recheck_mode hard): (keep the buy resting?, the reason to log)
    std::pair<bool, std::string> recheck_hard(const std::string &ticker, int step, const std::string &why) {
        if(why.rfind("override block", 0) == 0 || (step == 1 && why.find("hard flags") != std::string::npos)) return {false, why};
        std::string kept;
        if(step == 2) {
            J placed = J::object();
            for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
                if(eq(*it, "event", "entry_levels") && get(*it, "ticker") == J(ticker)) { placed = py_truthy(get(*it, "mtf")) ? it->at("mtf") : J::object(); break; }
            J was = get(placed, "align");
            if(was.is_null()) return {false, why};
            J nowa = get(mtf_of(ticker), "align");
            if(!nowa.is_null() && fnum(was, "w") - fnum(nowa, "n") >= 2)
                return {false, why + " (align " + py_str(was) + " at placement, " + py_str(nowa) + " now)"};
            kept = why + " (align " + py_str(was) + " at placement, " + (nowa.is_null() ? std::string("None") : py_str(nowa)) + " now: under a drop of 2)";
        } else {
            kept = why + " (not a hard flag)";
        }
        bool seen = false;
        for(const auto &x : ledger.records)
            if(eq(x, "event", "entry_recheck_kept") && get(x, "ticker") == J(ticker) && get(x, "reason") == J(kept)) seen = true;
        if(!seen) append("entry_recheck_kept", J{{"ticker", ticker}, {"step", step}, {"reason", kept}});
        return {true, kept};
    }

    // ---- the news book's risk

    void trip_news(const std::string &reason, const std::string &category) {
        std::string reset_at = kill::auto_reset_at(category, mode, now);
        news_kill.trip(reason, now, category, reset_at);
        append("news_kill", J{{"reason", reason}, {"category", category}, {"book", "news"}, {"auto_reset_at", reset_at.empty() ? J() : J(reset_at.substr(0, 19))}});
        auto book = news_book::tickers(ledger.records);
        try {
            std::string entry = "entry";
            std::vector<J> orders;
            ledger::DayState sk_ = state();
            for(const J *o : sk_.open_orders(nullptr, &entry)) if(book.count(py_str(o->at("ticker")))) orders.push_back(*o);
            for(auto &o : orders) cancel(o, "news kill switch");
        } catch(const broker::BrokerError &e) {
            append("error", J{{"message", e.what()}, {"status", e.status}, {"code", e.code}});
        }
    }

    void news_risk(const ledger::DayState &s, const std::set<std::string> &book) {
        std::string why = news_book::floor_breached(s, prices, settings);
        if(!why.empty()) {
            if(!news_kill.tripped()) trip_news(why, kill::MANUAL);
            if(!kill->tripped()) trip(why, true, kill::MANUAL);
            return;
        }
        double loss = news_book::pnl(s, prices, book, true);
        if(!book.empty() && loss <= -std::fabs(sf("news_max_daily_loss")) && !news_kill.tripped())
            trip_news("news daily loss " + fmt("%.2f", loss) + " reached the " + fmt("%.2f", sf("news_max_daily_loss")) + " limit", risk::DAILY_LOSS);
    }

    // ---- the owner's controls and commands (broker/human.py)

    // _load_agent: the agent's valid decisions merged into the human controls, its entry caps into the settings
    // (logged in the ledger when they change). A missing, late or invalid decision changes nothing (Public's).
    void load_agent(const J &rows) {
        if(!agent_cfg.on) return;
        agent::Controls ac;
        try {
            J tickers = J::array();
            if(rows.is_object()) for(auto it = rows.begin(); it != rows.end(); ++it) tickers.push_back(it.key());
            J limits = J{{"entries", agent::entry_limits(base_settings)}, {"tickers", tickers}};
            ac = agent::controls(agent_cfg.root, now, agent_cfg.cfg, limits, phase);
        } catch(const std::exception &e) {         // a bad decision file never stops a cycle
            agent::warn(std::string("agent decisions unreadable: ") + e.what());
            return;
        }
        J clamped;
        try { clamped = agent::clamp_entries(base_settings, ac); }
        catch(const std::exception &e) {           // a non-number cap never stops a cycle: the caps are left as they are
            agent::warn(std::string("agent entry caps not applied: ") + e.what());
            clamped = base_settings;
        }
        agent::merge_human(hum, ac);
        settings = clamped;
        agent_target1.clear();
        for(auto it = ac.target1.begin(); it != ac.target1.end(); ++it) agent_target1.insert(it.key());
        J nowc = ac.summary();
        const J *seen = nullptr;
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
            if(eq(*it, "event", "agent_controls")) { seen = &*it; break; }
        if(!seen || !py_eq(get(*seen, "controls"), nowc)) append("agent_controls", J{{"controls", nowc}, {"decisions", ac.records()}});
    }

    void human_pass(const J &rows) {
        hum = human::load_into(ledger, paths.mode_dir(mode), day);
        load_agent(rows);
        std::set<std::string> done;
        std::map<std::string, bool> started;
        for(const auto &r : ledger.records) {
            if(!eq(r, "event", "human")) continue;
            if(eq(r, "status", "done") || eq(r, "status", "expired") || eq(r, "status", "refused")) done.insert(py_str(get(r, "id")));
            if(eq(r, "status", "started")) started[py_str(get(r, "id"))] = true;
        }
        auto pending = human::pending_commands(paths.mode_dir(mode), done);
        human_selling.clear();
        for(auto &c : pending) if(c.action == "sell_now") human_selling.insert(c.ticker);
        for(auto &c : pending) guard(c.ticker, [&] { human_command(c, started.count(c.id) > 0, rows); });
        std::set<std::string> ids;
        for(auto &c : pending) ids.insert(c.id);
        for(const auto &r : ledger.records)
            if(eq(r, "event", "human") && eq(r, "status", "done") && eq(r, "action", "sell_now") && ids.count(py_str(get(r, "id")))) human_selling.erase(py_str(r.at("ticker")));
    }

    void human_command(const human::Command &cmd, bool started, const J &rows) {
        ledger::DayState s = state();
        std::string act = cmd.action;
        for(auto &ch : act) if(ch == '_') ch = ' ';
        std::string why = "human: " + act + (cmd.reason.empty() ? "" : " (" + cmd.reason + ")");
        std::string entry = "entry", exit = "exit";
        std::vector<J> entries;
        for(const J *o : s.open_orders(&cmd.ticker, &entry)) entries.push_back(*o);
        std::string why_not = cmd.expired(now, started);
        if(!why_not.empty()) {
            append("human", J{{"id", cmd.id}, {"ticker", cmd.ticker}, {"action", cmd.action}, {"reason", cmd.reason}, {"status", "expired"}, {"requested_at", cmd.time},
                              {"result", "not done: " + why_not}});
            human::archive(cmd);
            return;
        }
        if(!started) append("human", J{{"id", cmd.id}, {"ticker", cmd.ticker}, {"action", cmd.action}, {"reason", cmd.reason}, {"status", "started"}, {"requested_at", cmd.time}});
        if(cmd.action == "cancel_order" || cmd.action == "reprice_buy" || cmd.action == "raise_stop") {
            auto r = human_order_command(cmd, s, rows, why);
            append("human", J{{"id", cmd.id}, {"ticker", cmd.ticker}, {"action", cmd.action}, {"order", cmd.order.empty() ? J() : J(cmd.order)},
                              {"price", opt_json(cmd.price)}, {"status", r.second ? "done" : "refused"}, {"result", r.first}});
            human::archive(cmd);
            return;
        }
        for(auto &o : entries) cancel(o, why);
        if(cmd.action == "cancel_buys") {
            append("human", J{{"id", cmd.id}, {"ticker", cmd.ticker}, {"action", cmd.action}, {"status", "done"}, {"result", std::to_string(entries.size()) + " working buys cancelled"}});
            human::archive(cmd);
            return;
        }
        s = state();
        const ledger::Holding *h = held_of(s, cmd.ticker);
        if(!h) {
            if(s.open_orders(&cmd.ticker).empty()) {
                const ledger::Holding *sold = s.holdings.find(cmd.ticker);
                append("human", J{{"id", cmd.id}, {"ticker", cmd.ticker}, {"action", cmd.action}, {"status", "done"},
                                  {"result", sold && sold->sold > 0 ? "sold" : "nothing held"}});
                human::archive(cmd);
            }
            return;
        }
        J pos = b.positions();
        long long broker_shares = py_truthy(get(pos, cmd.ticker)) ? (long long)fnum(pos.at(cmd.ticker), "q") : 0;
        long long shares = std::min((long long)h->shares(), broker_shares);
        if(shares <= 0) {
            append("human", J{{"id", cmd.id}, {"ticker", cmd.ticker}, {"action", cmd.action}, {"status", "done"},
                              {"result", "nothing to sell at the broker (ledger holds " + std::to_string((long long)h->shares()) + ")"}});
            human::archive(cmd);
            return;
        }
        for(const J *o : s.open_orders(&cmd.ticker, &exit)) if(eq(*o, "leg", "xs")) return;
        Opt last = num(get(prices, cmd.ticker));
        if(!last || !*last) last = last_price(cmd.ticker, h);
        if(!last || !*last) return;
        std::vector<J> exits;
        for(const J *o : s.open_orders(&cmd.ticker, &exit)) exits.push_back(*o);
        stop_out(cmd.ticker, exits, *last, why, Opt(), shares);
    }

    std::pair<std::string, bool> human_order_command(const human::Command &cmd, const ledger::DayState &s, const J &rows, const std::string &why) {
        if(cmd.action == "cancel_order" || cmd.action == "reprice_buy") {
            const J *op = s.orders.find(cmd.order);
            if(!op || !py_truthy(*op) || py_str(op->at("ticker")) != cmd.ticker) return {"no order " + cmd.order + " for " + cmd.ticker, false};
            J o = *op;
            if(!eq(o, "purpose", "entry") || !eq(o, "side", "BUY")) return {py_str(o.at("leg")) + " is not an entry buy (exits are the trader's: use sell now or raise stop)", false};
            if(!ledger::open_status(py_str(o.at("status")))) return {py_str(o.at("leg")) + " is " + lower(py_str(o.at("status"))) + ", not working", false};
            if(cmd.action == "cancel_order") { cancel(o, why); return {py_str(o.at("leg")) + " cancelled", true}; }
            double old = py_truthy(get(o, "limit_price")) ? fnum(o.at("limit_price"), "l") : 0;
            if(!cmd.price || !*cmd.price || !eq(o, "order_type", "LIMIT")) return {"a limit buy and a price are needed", false};
            if(*cmd.price >= old) return {fmt("%.2f", *cmd.price) + " is not under the limit " + fmt("%.2f", old) + " (a buy only moves lower)", false};
            replace(o, J{{"limit_price", strategy::px(*cmd.price)}});
            return {py_str(o.at("leg")) + " " + fmt("%.2f", old) + " -> " + fmt("%.2f", *cmd.price), true};
        }
        const ledger::Holding *h = held_of(s, cmd.ticker);
        if(!h) return {"nothing held", false};
        const J *sj = s.stops.find(cmd.ticker);
        Opt cur = sj && py_truthy(*sj) ? num(*sj) : Opt();
        if(!cur || !*cur) cur = num(get(levels(cmd.ticker, rows), "Stop_Exit"));
        double current = cur && *cur ? *cur : 0;
        Opt last = num(get(prices, cmd.ticker));
        if(!cmd.price || !*cmd.price || *cmd.price <= current)
            return {fmt("%.2f", cmd.price ? *cmd.price : 0.0) + " is not above the stop " + fmt("%.2f", current) + " (a stop only moves up)", false};
        if(last && *cmd.price >= *last) return {fmt("%.2f", *cmd.price) + " is not under the last price " + fmt("%.2f", *last) + " (use sell now to sell)", false};
        double price = strategy::px(*cmd.price);
        std::string exit = "exit";
        std::vector<J> exits;
        for(const J *o : s.open_orders(&cmd.ticker, &exit)) if(eq(*o, "order_type", "STOP_LOSS")) exits.push_back(*o);
        for(auto &o : exits) replace(o, J{{"stop_price", price}});
        append("stop_level", J{{"ticker", cmd.ticker}, {"stop_price", price}, {"note", why}});
        return {"stop " + fmt("%.2f", current) + " -> " + fmt("%.2f", price), true};
    }

    // ---- low bounce (P6) and the runner plan

    J low_bounce_plan(const J &plan) {
        double cut = entry_discipline::naive_et(day + "T00:00:00") + risk::hhmm(ss("flatten_at")) * 60.0 - sf("low_bounce_no_entry_min") * 60;
        if(now_s() >= cut) return plan;
        auto premium = explosive::premium_names(cache_dir());
        std::set<std::string> seen;
        std::map<std::string, long long> tries;
        for(const auto &r : ledger.records)
            if(eq(r, "event", "low_bounce")) { seen.insert(py_str(get(r, "ticker")) + "|" + py_str(get(r, "bar"))); tries[py_str(r.at("ticker"))]++; }
        ledger::DayState s = state();
        std::set<std::string> busy;
        for(auto &h : s.held()) busy.insert(h.first);
        std::string entry = "entry";
        for(const J *o : s.open_orders(nullptr, &entry)) busy.insert(py_str(o->at("ticker")));
        J out = J::array();
        for(const auto &row : plan) {
            std::string ticker = pyjson::py_upper(py_truthy(get(row, "Ticker")) ? py_str(row.at("Ticker")) : "");
            if(py_truthy(get(row, "Model")) || !(explosive::premium_row(row) || premium.count(ticker)) || busy.count(ticker)) continue;
            J hit, lv;
            double last, pc;
            try {
                const auto &pb = plan_bars(ticker);
                Frame dayb = low_bounce::session5(pb ? *pb : Frame(), now);
                hit = low_bounce::trigger(dayb);
                if(!py_truthy(hit) || seen.count(ticker + "|" + py_str(hit.at("bar"))) || tries[ticker] >= (long long)sf("low_bounce_max_tries")) continue;
                Opt l = num(get(prices, ticker));
                last = l && *l ? *l : fnum(hit.at("close"), "c");
                Opt p = explosive::prev_close(pb ? *pb : Frame(), now);
                if(!p || !*p) p = explosive_daily(ticker).second;
                if(!p || !*p || last >= *p) continue;
                pc = *p;
                lv = low_bounce::levels(last, settings, low_bounce::rth_vwap(dayb));
            } catch(const std::exception &) { continue; }
            append("low_bounce", J{{"ticker", ticker}, {"mode", attr(settings, "low_bounce")}, {"bar", hit.at("bar")}, {"last", last}, {"prev_close", py_round(pc, 4)},
                                   {"session_low", hit.at("session_low")}, {"flush_high", hit.at("flush_high")}, {"entry", lv.at("Buy_Start")},
                                   {"target", lv.at("Sell_Target_1")}, {"stop", lv.at("Stop_Exit")}, {"time_stop_min", attr(settings, "low_bounce_time_stop_min")}});
            if(attr(settings, "low_bounce") == J("on")) {
                J r = with_keys(row, lv);
                r["Model"] = "low_bounce"; r["Entry_Style"] = "Full size"; r["Entry_State"] = "Session low bounce"; r["Intraday_Last"] = last;
                out.push_back(r);
                bounce_now.insert(ticker);
            }
        }
        if(out.empty()) return plan;
        std::set<std::string> mine;
        for(auto &r : out) mine.insert(py_str(r.at("Ticker")));
        for(const auto &r : plan) if(!mine.count(py_str(get(r, "Ticker")))) out.push_back(r);
        return out;
    }

    J runner_plan(const J &plan) {
        J movers = J::array();
        std::string path = (fs::path(plan_file).parent_path() / ("sip_movers_" + phase + ".csv")).string();
        try {
            struct stat sb;
            if(::stat(path.c_str(), &sb) == 0) {
                std::time_t mt = sb.st_mtim.tv_sec;
                std::tm lt{};
                localtime_r(&mt, &lt);
                char d[16];
                std::snprintf(d, sizeof d, "%04d-%02d-%02d", lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday);
                if(day == d) movers = read_plan(path);
            }
        } catch(const std::exception &) { movers = J::array(); }
        if(attr(settings, "runner_entry") == J("hod_break") && !runner_hod_closed().empty()) return J::array();
        J found = st("runner_detector") ? detector_runners() : J::array();
        J all = found;
        for(const auto &m : movers) all.push_back(m);
        J cands = runner::candidates(all, plan);
        std::map<std::string, Frame> bars_for;
        for(const auto &c : cands) {
            std::string t = py_str(get(c, "Ticker"));
            const auto &pb = plan_bars(t);
            if(pb) bars_for[t] = *pb;
        }
        return runner::plan_rows(cands, bars_for, now, phase, settings, day).first;
    }

    // ---- one 5 minute cycle

    std::string cycle() {
        vwap_warned_.clear();
        std::string reset = kill->auto_reset(now);
        if(!reset.empty()) append("kill_reset", J{{"reason", reset}});
        reset = news_kill.auto_reset(now);
        if(!reset.empty()) append("news_kill_reset", J{{"reason", reset}, {"book", "news"}});
        long long wd = ((mtf::day_of(now_s()) % 7) + 7 + 3) % 7;
        if(wd >= 5) return "weekend: nothing to do";
        auto ends = risk::end_times(settings);
        double sod = risk::now_secs_of_day(now);
        if(sod >= risk::hhmm(ends[1]) * 60.0) return day_end_flatten();
        if(sod >= risk::hhmm(ends[0]) * 60.0) return "after the manage window: waiting for flatten";
        std::string carried;
        try { carried = carry_pass(); } catch(const broker::BrokerError &e) { return broker_error(e); }
        if(!carried.empty()) return carried;
        if(!st("extended_hours") && sod < risk::hhmm(ss("regular_start")) * 60.0) return "before the regular session: nothing to do (extended hours are off)";
        try { return cycle_(); } catch(const broker::BrokerError &e) { return broker_error(e); }
    }

    std::string cycle_() {
        infra_seen = false;
        if(attr_or(settings, "similar_setups", J("off")) == J("log") || attr_or(settings, "similar_setups", J("off")) == J("gate")) {
            try { similar_hook().prime(now.substr(0, 10)); }     // similar setups: start the background load now (never waits)
            catch(const std::exception &) {}
        }
        tradability().new_cycle();
        load_corrections();
        load_regime();
        ledger::DayState s = state();
        {
            std::set<std::string> tk;
            for(auto &h : s.held()) tk.insert(h.first);
            for(const J *o : s.open_orders()) tk.insert(py_str(o->at("ticker")));
            cache_refresh(std::vector<std::string>(tk.begin(), tk.end()));
        }
        if(s.start_cash.is_null()) append("start_of_day", J{{"settled_cash", b.settled_cash()}});
        J plan = todays_plan();
        J listed = plan;
        J rows = J::object();
        for(const auto &r : plan) rows[py_str(r.at("Ticker"))] = r;
        staff_prime(plan);
        crowdfunding_prime(plan);
        s = state();
        std::vector<std::string> watch;
        for(auto it = rows.begin(); it != rows.end(); ++it) if(eligible_of(it.value(), settings).empty()) watch.push_back(it.key());   // not eligible(r): the tradable rows
        for(auto &h : s.held()) if(std::find(watch.begin(), watch.end(), h.first) == watch.end()) watch.push_back(h.first);
        for(const J *o : s.open_orders()) { std::string t = py_str(o->at("ticker")); if(std::find(watch.begin(), watch.end(), t) == watch.end()) watch.push_back(t); }
        prices = refresh(rows, watch);
        // the plan rows were refreshed in place in rows (dict values in Python are the same objects as the plan's)
        for(auto &r : plan) { std::string t = py_str(r.at("Ticker")); if(rows.contains(t)) r = rows.at(t); }
        if(has("update_prices")) b.call("update_prices", J{{"prices", prices}, {"now", now}});
        reconcile_open_orders();
        sync();
        s = state();
        J positions = !s.held().empty() ? b.positions() : J();
        bool book_on = news_book::enabled(settings);
        std::set<std::string> book = book_on ? news_book::tickers(ledger.records) : std::set<std::string>{};
        J trip_s = settings;
        if(st("china_timing_mode")) { double cap = china_timing::daily_cap(settings); trip_s["max_daily_loss"] = cap ? cap : sf("max_daily_loss"); }
        auto tr = risk::auto_trip(s, trip_s, prices, positions, book);
        if(!tr.first.empty() && !kill->tripped()) trip(tr.first, false, tr.second);
        if(book_on) news_risk(s, book);
        human_pass(rows);
        manage_exits(rows);
        macro_pass();                           // macro events: the reading line, the blackout's buy cancels
        if(attr(settings, "explosive_runner") == J("shadow")) explosive_shadow_follow();
        if(bot_on() && phase == "regular") bot_shadow();
        cancel_broken_entries(rows);
        recheck_resting_entries(rows, prices);
        std::vector<std::string> entered;
        std::set<std::string> keep = quota_keep();
        auto window = risk::entry_window(settings, phase);
        bool bridge = risk::bridge_open(settings, phase, now);
        bool regular_open = (!window.empty() && risk::in_window(now, window[0], window[1])) || bridge;
        bool any_play = false;
        for(const auto &r : plan) if(news_book::is_play(r)) any_play = true;
        bool news_open_ = book_on && news_open() && (phase == "regular" || ((phase == "pre" || phase == "post") && st("extended_hours"))) &&
                          (any_play || (st("runner_detector") && !detector_runners().empty()));
        std::string note;
        std::optional<agbrf::GoalPlan> gp;
        if(kill->tripped() && !news_open_) {
            note = "kill switch: " + kill->reason();
            // tripped by another process (kill --mode off, the global KILL file): the working entry buys are cancelled
            // here too, not left resting until their TTLs (review round 3)
            std::string entry = "entry";
            std::vector<J> orders;
            ledger::DayState sk_ = state();
            for(const J *o : sk_.open_orders(nullptr, &entry)) orders.push_back(*o);
            for(auto &o : orders) {
                try { cancel(o, "kill switch: " + kill->reason()); }
                catch(const broker::BrokerError &e) { if(e.error_class() == broker::AUTH) throw; }
            }
        }
        else if(!hum.paused(phase).empty()) note = hum.paused(phase);
        else if(plan.empty() && !news_open_ && !st("china_timing_mode")) note = "no plan for today";
        else if((regular_open && !kill->tripped()) || news_open_) {
            note = "";
            if(regular_open && !kill->tripped()) gp = goal_plan(state(), prices);
            if(gp && !gp->stop.empty()) {
                if(gp->stop_kind != "entries") {
                    std::string entry = "entry";
                    std::vector<J> orders;
                    ledger::DayState sg_ = state();
                    for(const J *o : sg_.open_orders(nullptr, &entry)) { std::string t = py_str(o->at("ticker")); if(!book.count(t) && !keep.count(t)) orders.push_back(*o); }
                    for(auto &o : orders) cancel(o, "AGBRF: " + gp->stop);
                }
                note = "AGBRF: " + gp->stop;
            }
            bool regular_ok = regular_open && !kill->tripped() && !(gp && !gp->stop.empty());
            if(regular_ok || news_open_) {
                if(st("china_timing_mode") && !phase.empty()) {     // the China timing core: its own plan
                    plan = china_plan(plan);
                    for(const auto &r : plan) if(!prices.contains(py_str(r.at("Ticker")))) prices[py_str(r.at("Ticker"))] = get(r, "Intraday_Last");
                }
                else if(st("candle_mode") && !phase.empty()) {      // the candlestick-only core: the patterns' plan
                    plan = candle_plan(plan);
                    for(const auto &r : plan) if(!prices.contains(py_str(r.at("Ticker")))) prices[py_str(r.at("Ticker"))] = get(r, "Intraday_Last");
                }
                else if(st("runner_mode") && !phase.empty()) {
                    J runners = runner_plan(plan);
                    for(const auto &r : runners) if(!prices.contains(py_str(r.at("Ticker")))) prices[py_str(r.at("Ticker"))] = r.at("Intraday_Last");
                    if(st("runner_mode_merge")) {
                        std::set<std::string> mine;
                        for(auto &r : runners) mine.insert(py_str(r.at("Ticker")));
                        J np = runners;
                        for(const auto &r : plan) if(!mine.count(py_str(r.at("Ticker")))) np.push_back(r);
                        plan = np;
                    } else plan = runners;
                } else if(news_open_ && st("runner_detector") && !phase.empty()) {
                    std::set<std::string> have;
                    for(auto &p : plan) have.insert(py_str(p.at("Ticker")));
                    for(const auto &r : runner_plan(J::array())) if(!have.count(py_str(r.at("Ticker")))) plan.push_back(r);
                    for(const auto &r : plan) if(!get(r, "Intraday_Last").is_null() && !prices.contains(py_str(r.at("Ticker")))) prices[py_str(r.at("Ticker"))] = r.at("Intraday_Last");
                }
                J lb = attr(settings, "low_bounce");
                if((lb == J("shadow") || lb == J("on")) && phase == "regular" && regular_ok) plan = low_bounce_plan(plan);
                J keep_plan = J::array();
                for(const auto &r : plan) if((news_open_ && news_book::is_play(r)) || (regular_ok && !(book_on && news_book::is_play(r)))) keep_plan.push_back(r);
                plan = keep_plan;
                if(bridge) { J p2 = J::array(); for(const auto &r : plan) if(eq(r, "Carried_From", "pre")) p2.push_back(r); plan = p2; }
                std::vector<std::string> tks;
                for(const auto &r : plan) tks.push_back(py_str(r.at("Ticker")));
                tradability().prefetch(tks);
                if(manual_only()) {             // personal 11/25: an all-manual day: only the owner's manual trades enter
                    plan = J::array();
                    note = note.empty() ? "manual only: no automatic entries" : note;
                }
                entered = enter(plan);
                std::string en = entered.empty() ? "no new entries" : "entered ";
                if(!entered.empty()) for(size_t k = 0; k < entered.size(); k++) en += (k ? ", " : "") + entered[k];
                note = note.empty() ? en : note + "; " + en;
            }
            if(!regular_ok && !kill->tripped()) {
                std::string entry = "entry";
                std::vector<J> orders;
                ledger::DayState sw_ = state();
                for(const J *o : sw_.open_orders(nullptr, &entry)) {
                    std::string t = py_str(o->at("ticker"));
                    if(!book.count(t) && !keep.count(t) && !(gp && !gp->stop.empty())) orders.push_back(*o);
                }
                for(auto &o : orders) cancel(o, "entry window closed");
            }
        } else {
            std::string entry = "entry";
            std::vector<J> orders;
            ledger::DayState so_ = state();
            for(const J *o : so_.open_orders(nullptr, &entry)) if(!keep.count(py_str(o->at("ticker")))) orders.push_back(*o);
            for(auto &o : orders) cancel(o, "entry window closed");
            note = "outside the entry window";
        }
        if(quota_on() && phase == "regular") {         // the personal_quota setting's quota: forced when behind the schedule
            auto qf = quota_force(listed, prices);
            if(!qf.first.empty() || !qf.second.empty()) {
                std::string fl;
                if(!qf.first.empty()) { fl = "forced "; for(size_t k = 0; k < qf.first.size(); k++) fl += (k ? ", " : "") + qf.first[k]; }
                std::string j;
                for(const std::string &x : {note, fl, qf.second}) if(!x.empty()) j += (j.empty() ? "" : "; ") + x;
                note = j;
            }
        }
        depth_held();                           // shadow only: book samples of the held names (memory only)
        J cash = track_cash();
        s = state();
        if(infra_seen) {
            note += "; broker error this cycle";
            if(s.error_streak >= (long long)sf("max_api_errors") && !kill->tripped()) trip(std::to_string(s.error_streak) + " broker errors in a row", false, risk::INFRA);
        } else append("cycle_ok", J::object());
        s = state();
        return note + "; holding " + std::to_string(s.held().size()) + ", open orders " + std::to_string(s.open_orders().size()) + ", day P&L " +
               fmt("%.2f", s.day_pnl(prices)) + "; " + cash_line(cash);
    }

    std::set<std::string> quota_keep() {
        if(!quota_on() || phase != "regular" || now.substr(11, 5) >= ss("personal_quota_force_until")) return {};
        return quota_forced();
    }

    bool bot_on() const {
        J m = attr_or(settings, "bot_toolkit", J("off"));
        if(m == J("auto")) { const char *e = std::getenv("OSA_CORE_MAIN_DATA"); return mode == "paper" && !(e && *e); }
        return m == J("shadow");
    }
    // the bot toolkit's shadow book over today's closed 1 minute bars: the lines this ledger does not have yet
    void bot_shadow() {
        try {
            J doc = bots::read_map(cache_dir(), day);
            if(!py_truthy(doc) || !py_truthy(get(doc, "tickers"))) return;
            std::set<std::string> ts;
            for(auto it = doc.at("tickers").begin(); it != doc.at("tickers").end(); ++it) ts.insert(it.key());
            ts.insert("SPY");
            std::vector<std::string> tickers(ts.begin(), ts.end());
            cache_refresh(tickers);
            std::vector<std::pair<std::string, std::vector<bots::Row>>> per;
            for(auto &t : tickers) per.push_back({t, bots::et_rows(bar_cache::read(cache_dir(), day, t))});
            double end = std::floor(now_s() / 60) * 60;
            bots::Engine eng(doc, bots::Params::from_settings(settings));
            J out = J::array();
            for(auto &m : bots::minutes(per, entry_discipline::naive_et(day + "T04:00:00"), end))
                for(auto &x : eng.feed_minute(m.first, m.second)) out.push_back(x);
            auto ident = [](const std::string &e, const J &r) {
                return dumps_compact(J::array({e, get(r, "stage"), get(r, "side"), get(r, "ticker"), get(r, "key"), get(r, "at")}));
            };
            std::set<std::string> have;
            for(const auto &r : ledger.records)
                if(eq(r, "event", bots::EVENT) || eq(r, "event", bots::SYNC_EVENT)) have.insert(ident(py_str(r.at("event")), r));
            for(const auto &x : out) {
                std::string e = x[0].get<std::string>();
                if(!have.count(ident(e, x[1]))) append(e, x[1]);
            }
        } catch(const std::exception &) {}
    }

    void cache_refresh(const std::vector<std::string> &tickers) {
        if(cache_mode() == "off" || tickers.empty()) return;
        try { bar_cache::refresh(cache_dir(), tickers, now, cache_fetch()); } catch(const std::exception &) {}
    }

    // ---- the fast pass (every 30 s between cycles)

    bool stop_pressing(const J &rows) {
        ledger::DayState s = state();
        std::string exit = "exit";
        for(auto &h : s.held()) {
            for(const J *o : s.open_orders(&h.first, &exit)) if(eq(*o, "leg", "xs")) return true;
            Opt last = num(get(prices, h.first));
            const J *sj = s.stops.find(h.first);
            Opt stop = sj && py_truthy(*sj) ? num(*sj) : Opt();
            if(!stop) { Opt x = num(get(levels(h.first, rows), "Stop_Exit")); if(x && *x) stop = x; }
            if(last && stop && *last <= *stop) return true;
        }
        return false;
    }

    std::pair<J, std::string> fast_prices(J &rows, const std::vector<std::string> &tickers) {
        J px_ = J::object();
        if(has("quotes")) {
            J sy = J::array();
            for(auto &t : tickers) sy.push_back(t);
            try { J q = b.call("quotes", J{{"symbols", sy}}); if(py_truthy(q)) px_ = q; } catch(const broker::BrokerError &) {}
        }
        std::vector<std::string> missing;
        for(auto &t : tickers) if(!px_.contains(t)) missing.push_back(t);
        if(!missing.empty()) {
            J got = refresh(rows, missing);
            for(auto &t : missing) if(got.contains(t)) px_[t] = got.at(t);
        }
        std::string source = missing.empty() ? "Webull quotes" : missing.size() == tickers.size() ? "bars" : "Webull quotes and bars";
        return {px_, source};
    }

    std::string fast_pass() {
        long long wd = ((mtf::day_of(now_s()) % 7) + 7 + 3) % 7;
        if(wd >= 5) return "weekend: nothing to do";
        auto ends = risk::end_times(settings);
        if(risk::now_secs_of_day(now) >= risk::hhmm(ends[0]) * 60.0) return "fast: after the manage window";
        tradability().fetch = false;
        ledger::DayState s = state();
        std::set<std::string> tk;
        for(auto &h : s.held()) tk.insert(h.first);
        for(const J *o : s.open_orders()) tk.insert(py_str(o->at("ticker")));
        std::vector<std::string> tickers(tk.begin(), tk.end());
        if(tickers.empty()) return "fast: nothing held or working";
        cache_refresh(tickers);
        infra_seen = false;
        std::string source;
        try {
            J rows = J::object();
            for(const auto &r : todays_plan()) rows[py_str(r.at("Ticker"))] = r;
            auto fp = fast_prices(rows, tickers);
            prices = fp.first;
            source = fp.second;
            if(has("update_prices")) b.call("update_prices", J{{"prices", prices}, {"now", now}});
            if(stop_pressing(rows)) protect_priority([&] { sync(); });
            else sync();
            human_pass(rows);
            manage_exits(rows);
            macro_pass();
            cancel_broken_entries(rows);
            depth_held();                       // shadow only, after the pass's work; never waits or throws
        } catch(const broker::BrokerError &e) {
            std::string ec = e.error_class();
            if(ec == broker::RATE) {
                rate_limited(e, "", "fast");
                if(e.code == "RATE_BUDGET") return "fast: rate budget low, gave way to the cycle (the next pass tries again)";
                return std::string("fast: broker busy (rate limited), the next pass tries again: ") + e.what();
            }
            append("error", J{{"message", e.what()}, {"status", e.status}, {"code", e.code}, {"error_class", ec}, {"counts", false}, {"source", "fast"}});
            if(ec == broker::AUTH && !kill->tripped()) trip(std::string("authentication failed: ") + e.what(), false, risk::AUTH);
            return std::string("fast: broker error: ") + e.what();
        }
        s = state();
        return "fast: holding " + std::to_string(s.held().size()) + ", open orders " + std::to_string(s.open_orders().size()) + " (prices from " + source + ")";
    }

    J status_json() {
        ledger::DayState s = state();
        J open = J::array();
        for(const J *o : s.open_orders()) open.push_back(J::array({get(*o, "ticker"), get(*o, "leg"), get(*o, "side"), get(*o, "order_type"), get(*o, "quantity"), get(*o, "status")}));
        J held = J::object();
        for(auto &h : s.held()) held[h.first] = J::array({(long long)h.second->shares(), py_round(h.second->avg_cost(), 2)});
        J em = J::object(), xm = J::object();
        for(auto &k : s.entry_modes.keys) em[k] = *s.entry_modes.find(k);
        for(auto &k : s.exit_modes.keys) xm[k] = *s.exit_modes.find(k);
        J goal = J("off");
        if(st("goal_enabled")) { auto gp = goal_plan(s, J::object(), false); goal = gp ? J(gp->summary()) : J("off"); }
        return J{{"mode", mode}, {"day", day}, {"kill", kill->reason().empty() ? std::string("clear") : kill->reason()}, {"session", phase.empty() ? "closed" : phase},
                 {"extended_hours", attr(settings, "extended_hours")}, {"start_cash", s.start_cash}, {"orders_today", s.placed}, {"open_orders", open},
                 {"held", held}, {"entry_modes", em}, {"exit_modes", xm}, {"day_pnl", round_j(s.day_pnl_j(J::object()), 2)}, {"cash", cash_view(s)}, {"goal", goal}};
    }
