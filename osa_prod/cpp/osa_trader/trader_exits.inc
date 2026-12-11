// trader_exits.inc (inside class Trader, trader.h): the exits of every held position (Trader._manage_exits /
// _manage_ticker): the exit mode, the target + stop pair (regular session) or limit targets and a watched stop
// (extended hours), the trails (EMA9 closes, the trailing stop, exit_trail), breakeven and ratchet raises, the time
// stops (runner HOD, candle, low bounce, China timing, the personal core quota), the session-only and toxic loss sells, a
// failed pair's protective stop, and the news book's own volatility stop.

    // ---- bars

    std::map<std::string, std::optional<Frame>> bars_;

    const std::optional<Frame> &plan_bars(const std::string &ticker) {
        auto it = bars_.find(ticker);
        if((it == bars_.end() || !it->second || it->second->empty()) && io.bars_loader) {
            std::optional<Frame> b;
            try { auto tb = io.bars_loader(ticker); if(tb) b = tb_frame(*tb); } catch(const std::exception &) { b.reset(); }
            bars_[ticker] = b;
            return bars_[ticker];
        }
        if(it == bars_.end()) bars_[ticker] = std::nullopt;
        return bars_[ticker];
    }

    static Frame frame_where(const Frame &f, const std::function<bool(size_t)> &keep) {
        Frame r;
        r.has_volume = f.has_volume;
        for(size_t i = 0; i < f.size(); i++) if(keep(i)) r.push(f.t[i], f.o[i], f.h[i], f.l[i], f.c[i], f.v[i]);
        return r;
    }
    static double ts(const Frame &f, size_t i) { return entry_discipline::naive_et(f.t[i]); }

    // when the position's current round began (the first buy fill after the ticker was last flat), naive ET seconds
    Opt round_start(const std::string &ticker) const {
        ledger::DayState s = state();
        std::map<std::string, double> seen;
        double pos = 0;
        Opt start;
        for(const auto &r : ledger.records) {
            if(!eq(r, "event", "status") || get(r, "ticker") != J(ticker)) continue;
            const J *o = s.orders.find(py_str(get(r, "client_order_id")));
            if(!o || !py_truthy(*o)) continue;
            double q = py_truthy(get(r, "filled_qty")) ? reg::to_float(r.at("filled_qty"), "q") : 0;
            std::string cid = py_str(o->at("client_order_id"));
            double d = q - (seen.count(cid) ? seen[cid] : 0.0);
            seen[cid] = q;
            if(d <= 0) continue;
            if(eq(*o, "side", "BUY")) {
                if(pos <= 1e-9) start = entry_discipline::naive_et(py_str(r.at("time")));
                pos += d;
            } else pos = std::max(0.0, pos - d);
        }
        return start;
    }

    Frame held_bars(const std::string &ticker, const std::optional<Frame> &bars) {
        Opt since = round_start(ticker);
        if(!since) return Frame();
        std::optional<Frame> dayb;
        double width = 5;
        double t_now = now_s();
        if(cache_mode() != "off") {
            std::optional<Frame> fr;
            try { auto b1 = bar_cache::frame(cache_dir(), ticker, now); if(b1) fr = tb_frame(*b1); } catch(const std::exception &) { fr.reset(); }
            if(fr) {
                Frame f2 = plan_rules::bars_to(*fr, now);
                f2 = frame_where(f2, [&](size_t i) { return f2.t[i].substr(0, 10) == day; });
                if(!f2.empty()) { dayb = f2; width = 1; }
            }
        }
        if(!dayb) {
            if(!bars) return Frame();
            dayb = plan_rules::session_bars(*bars, now);
        }
        if(dayb->empty()) return Frame();
        const Frame &d = *dayb;
        return frame_where(d, [&](size_t i) { double t = ts(d, i); return t >= *since && t + width * 60 <= t_now; });
    }

    Opt high_since_entry(const std::string &ticker, const std::optional<Frame> &bars) {
        Frame h = held_bars(ticker, bars);
        if(h.empty()) return Opt();
        double best = NaN;                    // pandas max skips NaN
        for(size_t i = 0; i < h.size(); i++) if(!std::isnan(h.h[i]) && (std::isnan(best) || h.h[i] > best)) best = h.h[i];
        return best;
    }

    Opt market_ref(const std::string &ticker, Opt last, const std::optional<Frame> *bars_in = nullptr) {
        std::vector<double> closes;
        const std::optional<Frame> &bars = bars_in ? *bars_in : plan_bars(ticker);
        if(bars) {
            Frame d = plan_rules::session_bars(*bars, now);
            double t_now = now_s();
            Frame done = frame_where(d, [&](size_t i) { return ts(d, i) + 300 <= t_now; });
            if(!done.empty()) closes.push_back(done.c.back());
        }
        if(last && *last) closes.push_back(*last);
        if(closes.empty()) return Opt();
        return *std::min_element(closes.begin(), closes.end());
    }

    bool raise_ok(const std::string &ticker, double raised, Opt market, Opt kept, const std::string &source) {
        if(market && raised < *market) return true;
        const J *last = nullptr;
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
            if(eq(*it, "event", "stop_raise_skipped") && get(*it, "ticker") == J(ticker)) { last = &*it; break; }
        if(!last || !py_eq(get(*last, "stop_price"), J(raised)) || get(*last, "source") != J(source))
            append("stop_raise_skipped", J{{"ticker", ticker}, {"stop_price", raised}, {"market", opt_json(market)}, {"kept", opt_json(kept)}, {"source", source}});
        return false;
    }

    // ---- ledger reads

    bool is_entry_order(const J &coid) const {
        if(!coid.is_string()) return false;
        ledger::DayState s_ = state();
        const J *o = s_.orders.find(coid.get<std::string>());
        return o && py_truthy(*o) && eq(*o, "purpose", "entry");
    }
    J entry_fill_time(const std::string &ticker) const {
        for(const auto &r : ledger.records)
            if(eq(r, "event", "status") && get(r, "ticker") == J(ticker) && py_truthy(get(r, "filled_qty")) && reg::to_float(r.at("filled_qty"), "q") > 0 &&
               is_entry_order(get(r, "client_order_id")))
                return r.at("time");
        return J();
    }
    std::set<std::string> runner_hod_entries() const { return model_entries("runner_hod"); }
    bool first_target_hit(const ledger::DayState &s, const std::string &ticker) const {
        for(const auto &k : s.orders.keys) {
            const J &o = *s.orders.find(k);
            if(eq(o, "ticker", ticker) && eq(o, "leg", "x1t") && eq(o, "status", "FILLED")) return true;
        }
        return false;
    }
    bool fallback_pending(const ledger::DayState &s, const std::string &ticker) const {
        const J *fb = s.fallbacks.find(ticker);
        if(!fb || !py_truthy(*fb) || (*fb)[0] != J(phase.empty() ? "closed" : phase)) return false;
        std::string at = py_str((*fb)[1]);
        for(const auto &k : s.orders.keys) {
            const J &o = *s.orders.find(k);
            if(eq(o, "ticker", ticker) && eq(o, "leg", "xs") && (py_truthy(get(o, "placed_at")) ? py_str(o.at("placed_at")) : "") >= at) return false;
        }
        return true;
    }
    bool protected_recently(const std::string &ticker) const {
        std::string since = iso_us(now_s() - sf("exit_protect_retry_min") * 60).substr(0, 19);
        for(const auto &r : ledger.records)
            if(eq(r, "event", "exit_protect") && get(r, "ticker") == J(ticker) && (py_truthy(get(r, "time")) ? py_str(r.at("time")) : "") >= since) return true;
        return false;
    }

    // ---- halts (the news database's nasdaq_halts items)

    static Opt resume_time(const J &item) {
        J ex = get(item, "extra");
        J rv = py_truthy(get(ex, "resumed")) ? ex.at("resumed") : get(item, "resumed");
        std::string text = py_truthy(rv) ? py_str(rv) : "";
        if(text.empty()) {
            static const std::regex re(R"(resumed (\S+ \S+) ET)");
            std::smatch m;
            std::string title = py_str(get(item, "title"));
            if(std::regex_search(title, m, re)) text = m[1].str();
        }
        text = strip(text);
        int a, bb, c, h, mi, se = 0;
        char tail;
        if(std::sscanf(text.c_str(), "%d/%d/%d %d:%d:%d%c", &a, &bb, &c, &h, &mi, &se, &tail) == 6 ||
           (se = 0, std::sscanf(text.c_str(), "%d/%d/%d %d:%d%c", &a, &bb, &c, &h, &mi, &tail) == 5)) {
            if(text.find('/') != std::string::npos) return double(days_from_civil(c, a, bb)) * 86400.0 + h * 3600 + mi * 60 + se;
        }
        se = 0;
        if(std::sscanf(text.c_str(), "%d-%d-%d %d:%d:%d%c", &a, &bb, &c, &h, &mi, &se, &tail) == 6 ||
           (se = 0, std::sscanf(text.c_str(), "%d-%d-%d %d:%d%c", &a, &bb, &c, &h, &mi, &tail) == 5))
            return double(days_from_civil(a, bb, c)) * 86400.0 + h * 3600 + mi * 60 + se;
        return Opt();
    }
    static std::vector<J> halt_order(std::vector<J> items) {
        auto key = [](const J &i) {
            std::string title = py_str(get(i, "title"));
            bool resumed = title.find("resumed") != std::string::npos;
            Opt when = resumed ? resume_time(i) : Opt();
            return std::make_tuple(py_truthy(get(i, "time")) ? py_str(i.at("time")) : std::string(), resumed, bool(when), when ? *when : -1e18);
        };
        std::stable_sort(items.begin(), items.end(), [&](const J &x, const J &y) { return key(x) > key(y); });
        return items;
    }
    std::vector<J> halt_items(const std::string &ticker) {
        try {
            J s = settings;
            s["news_gate_hours"] = 6.0;
            long long us = (long long)std::llround(flatten_price::et_to_utc(now_s()) * 1e6);
            news_gate::NewsGate gate(paths.data_dir, s, us);
            std::vector<J> out;
            for(const auto &i : gate.fresh(J(ticker))) if(i.is_object() && eq(i, "kind", "halt")) out.push_back(i);
            return halt_order(out);
        } catch(const std::exception &) { return {}; }
    }
    bool halt_open(const std::string &ticker) {
        auto halts = halt_items(ticker);
        if(halts.empty()) return false;
        if(py_str(get(halts[0], "title")).find("resumed") == std::string::npos) return true;
        Opt r = resume_time(halts[0]);
        return r && *r > now_s();
    }

    // ---- the exits pass

    std::set<std::string> agent_target1;
    J pattern_warned = J::array();

    void manage_exits(const J &rows) {
        std::vector<std::string> tickers;
        for(auto &h : state().held()) tickers.push_back(h.first);
        for(auto &ticker : tickers) {
            ledger::DayState s = state();
            const ledger::Holding *h = held_of(s, ticker);
            if(!h) continue;
            std::string exit = "exit", fl = "flatten";
            if(human_selling.count(ticker)) {
                bool xs = false;
                for(const J *o : s.open_orders(&ticker, &exit)) if(eq(*o, "leg", "xs")) xs = true;
                if(!xs) continue;
            }
            if(!s.open_orders(&ticker, &fl).empty()) continue;
            std::string why = session_only_due(ticker, s);
            if(!why.empty()) { guard(ticker, [&] { session_only_exit(ticker, h, s, rows, why); }); continue; }
            guard(ticker, [&] { manage_ticker(ticker, h, s, rows); });
        }
    }

    std::string session_only_due(const std::string &ticker, const ledger::DayState &s) {
        if(mode == "live" || phase.empty()) return "";
        std::string why;
        J entered;
        if(model_entries(china_timing::CHINA).count(ticker)) {
            auto so = session_only(ticker);
            why = so.first.empty() ? "china_timing: session only" : so.first;
            entered = so.second;
        } else if(tox_info()) {
            return toxic_loss_carry(ticker, s);
        } else if(!st("toxicity_hard_flags")) {
            return "";
        } else {
            auto so = session_only(ticker);
            why = so.first;
            entered = so.second;
        }
        double end = entry_discipline::naive_et(day + "T00:00:00") + risk::hhmm(SESSION_ENDS[phase]) * 60.0;
        bool near = now_s() >= end - 5 * 60;
        bool carried = !entered.is_null() && entered != J(phase);
        if(why.empty() && (near || carried)) {
            bool checked = false;
            for(const auto &r : ledger.records)
                if(eq(r, "event", "session_only_checked") && get(r, "ticker") == J(ticker) && get(r, "session") == J(phase)) { checked = true; break; }
            if(!checked) {
                auto hf = hard_flags(J{{"Price", get(prices, ticker)}}, ticker);
                why = py_truthy(get(hf.first, "Session_Only")) ? py_str(hf.first.at("Session_Only")) : "";
                append("session_only_checked", J{{"ticker", ticker}, {"session", phase}, {"reason", why}});
                if(!why.empty()) append("session_only", J{{"ticker", ticker}, {"reason", why}, {"session", phase}});
            }
        }
        if(why.empty()) return "";
        if(carried) return "session only (" + why + "): carried from the " + py_str(entered) + " session";
        if(near) return "session only (" + why + "): the " + phase + " session ends at " + SESSION_ENDS[phase];
        return "";
    }

    std::string toxic_loss_carry(const std::string &ticker, const ledger::DayState &s) {
        if(phase != "regular" || !st("extended_hours")) return "";
        double end = entry_discipline::naive_et(day + "T00:00:00") + risk::hhmm(SESSION_ENDS["regular"]) * 60.0;
        if(now_s() < end - 5 * 60) return "";
        const ledger::Holding *h = held_of(s, ticker);
        if(!h) return "";
        Opt last = num(get(prices, ticker));
        if(!last || !*last) last = last_price(ticker, h);
        return toxic_loss_due(ticker, h, last, "close");
    }

    void session_only_exit(const std::string &ticker, const ledger::Holding *h, const ledger::DayState &s, const J &rows, const std::string &why) {
        std::string exit = "exit";
        for(const J *o : s.open_orders(&ticker, &exit))
            if(eq(*o, "leg", "xs")) { manage_ticker(ticker, h, s, rows); return; }
        Opt last = num(get(prices, ticker));
        if(!last || !*last) last = last_price(ticker, h);
        if(!last || !*last) return;
        bool seen = false;
        for(const auto &r : ledger.records)
            if(eq(r, "event", "session_only_exit") && get(r, "ticker") == J(ticker) && get(r, "session") == phase_j()) { seen = true; break; }
        if(!seen) append("session_only_exit", J{{"ticker", ticker}, {"session", phase_j()}, {"reason", why}, {"last", *last}});
        std::vector<J> exits;
        for(const J *o : s.open_orders(&ticker, &exit)) exits.push_back(*o);
        stop_out(ticker, exits, *last, why);
    }

    // ---- the protective stop of a failed pair

    void pair_failed(const std::string &ticker, long long shares, double stop, Opt last, long long version, const broker::BrokerError &e, const J &lv) {
        std::string session = phase.empty() ? "closed" : phase;
        if(e.error_class() == broker::REJECT) {
            J o = error_order(e);
            append("reject", J{{"ticker", ticker}, {"side", get(o, "side")}, {"order_type", get(o, "order_type")}, {"price", get(o, "price")},
                               {"purpose", "exit"}, {"leg", get(o, "leg")}, {"action", get(o, "action")}, {"session", session}, {"code", e.code},
                               {"status", e.status}, {"message", e.what()}, {"counts", false}, {"pair_failed", true}});
        } else ticker_error(ticker, e);
        long long n = 1;
        for(const auto &r : ledger.records) if(eq(r, "event", "exit_pair_failed") && get(r, "ticker") == J(ticker) && get(r, "session") == J(session)) n++;
        append("exit_pair_failed", J{{"ticker", ticker}, {"session", session}, {"attempt", n}, {"error", news_gate::cp_slice(e.what(), 0, 200)}});
        J ep = attr(settings, "exit_protect_after");
        long long need = std::max(1LL, py_truthy(ep) ? (long long)fnum(ep, "ep") : 1LL);
        if(n < need) return;
        // a pair that timed out (infra) may be at the broker: it is kept as place_unknown and adopted next pass; a full
        // size protective stop now could double the sell (review round 3). Only a refused pair gets the protective stop.
        if(e.error_class() == broker::INFRA) {
            // only while a place_unknown of this ticker's exit is still unresolved and under 15 min old (review round 3
            // recheck: a failed preview, or a 5xx that keeps coming, must not leave it unprotected all session)
            std::set<std::string> resolved;
            for(const auto &r : ledger.records) if(eq(r, "event", "place_unknown_resolved")) resolved.insert(py_str(get(r, "client_order_id")));
            bool pending = false;
            double now_t = entry_discipline::naive_et(io.clock().substr(0, 19));
            for(const auto &r : ledger.records) {
                if(!eq(r, "event", "place_unknown") || !get(r, "intents").is_array() || !get(r, "time").is_string()) continue;
                if(now_t - entry_discipline::naive_et(py_str(r.at("time")).substr(0, 19)) >= 900) continue;
                for(const auto &i : r.at("intents"))
                    if(py_str(get(i, "ticker")) == ticker && eq(i, "purpose", "exit") && !resolved.count(py_str(get(i, "client_order_id")))) pending = true;
            }
            if(pending) {
                append("exit_protect_deferred", J{{"ticker", ticker}, {"reason", "the exit pair timed out: asking the broker before any protective stop"}});
                return;
            }
        }
        protect(ticker, shares, stop, last, version, e, lv);
    }

    void protect(const std::string &ticker, long long shares, double stop, Opt last, long long version, const broker::BrokerError &e, const J &lv) {
        Opt target = st("exit_protect_target") ? num(get(py_truthy(lv) ? lv : J::object(), "Sell_Target_1")) : Opt();
        append("exit_protect", J{{"ticker", ticker}, {"stop", stop}, {"shares", shares}, {"error", news_gate::cp_slice(e.what(), 0, 200)}, {"alert", true},
                                 {"target", opt_json(target)}});
        if(last && *last <= stop) {
            stop_out(ticker, {}, *last, "exit orders failed and the stop " + fmt("%.2f", stop) + " is at or above the market", stop);
            return;
        }
        planner::OrderIntent ps;
        ps.ticker = ticker; ps.leg = "ps"; ps.side = "SELL"; ps.order_type = "STOP_LOSS"; ps.quantity = shares;
        ps.client_order_id = planner::client_order_id(day, ticker, "psv" + std::to_string(version));
        ps.stop_price = strategy::px(stop); ps.purpose = "exit";
        place({ps}, true, version);
        if(target && *target && (!last || *target > *last)) {
            planner::OrderIntent pt;
            pt.ticker = ticker; pt.leg = "pt"; pt.side = "SELL"; pt.order_type = "LIMIT"; pt.quantity = shares;
            pt.client_order_id = planner::client_order_id(day, ticker, "ptv" + std::to_string(version));
            pt.limit_price = strategy::px(*target); pt.purpose = "exit";
            guard(ticker, [&] { place({pt}, true, version); });
        }
    }

    // ---- trails

    J trail_record(const std::string &ticker) const {
        Opt start = round_start(ticker);
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
            if(eq(*it, "event", "exit_trail") && get(*it, "ticker") == J(ticker)) {
                if(!it->contains("time")) return J();
                double at;
                try { at = entry_discipline::naive_et(py_str(it->at("time"))); } catch(const std::exception &) { return J(); }
                return (!start || at >= *start) ? *it : J();
            }
        return J();
    }

    std::string trail_due(const std::string &ticker, const std::string &tmode, const ledger::DayState &s) {
        if(tmode == "partial" && !first_target_hit(s, ticker)) return "";
        J since = entry_fill_time(ticker);
        if(!py_truthy(since)) return "";
        long long n = (long long)sf("explosive_trail_closes");
        const auto &bars = plan_bars(ticker);
        J due = explosive::trail_due(bars ? *bars : Frame(), now, py_str(since), n);
        if(!py_truthy(due)) return "";
        std::string what = tmode == "runner" ? "explosive runner" : "big gainer rest";
        return what + ": " + std::to_string(n) + " 5m closes under EMA9 (last " + py_str(due.at("bar")) + " close " + fmt("%.4g", fnum(due.at("close"), "c")) +
               " < " + fmt("%.4g", fnum(due.at("ema9"), "e")) + ")";
    }

    J exit_trail(const std::string &ticker, const ledger::Holding *h, const ledger::DayState &s, const J &lv, const std::string &emode, Opt stop, Opt last,
                 bool runner) {
        J kindj = attr_or(settings, "exit_trail", J("off"));
        std::string kind = kindj.is_string() ? kindj.get<std::string>() : "";
        if(kind != "on" && kind != "partial") return J();
        double avg = h->avg_cost();
        J rec = trail_record(ticker);
        bool fresh = false;
        if(rec.is_null()) {
            if(emode == "runner" && get(lv, "Exit_Plan") == J("runner")) return J();
            Opt init = num(get(lv, "Stop_Exit"));
            if(!init || !*init) init = stop;
            Opt risk_ = init && *init ? Opt(avg - *init) : Opt();
            if(!risk_ || *risk_ <= 0) return J();
            std::vector<double> xs;
            if(last && *last) xs.push_back(*last);
            Opt hs = high_since_entry(ticker, plan_bars(ticker));
            if(hs && *hs) xs.push_back(*hs);
            double peak = xs.empty() ? 0 : *std::max_element(xs.begin(), xs.end());
            double gain_r = peak ? (peak - avg) / *risk_ : 0.0;
            if(!runner && gain_r < sf("trail_activate_r")) return J();
            std::string to = (kind == "partial" && !first_target_hit(s, ticker) && h->shares() >= 2) ? "partial" : "runner";
            std::string why = runner ? "runner-tagged" : "high " + fmt("%.4g", peak) + " = +" + fmt("%.2f", gain_r) + "R (trail_activate_r " + fmt_g(sf("trail_activate_r")) + ")";
            append("exit_trail", J{{"ticker", ticker}, {"mode", to}, {"risk", py_round(*risk_, 6)}, {"peak", peak}, {"avg_cost", py_round(avg, 4)},
                                   {"stop", opt_json(init)}, {"reason", why}});
            rec = ledger.records.back();
            append("exit_mode", J{{"ticker", ticker}, {"mode", to}, {"note", "exit_trail: " + why}});
            std::string exit = "exit";
            std::vector<J> exits;
            for(const J *o : s.open_orders(&ticker, &exit)) if(!eq(*o, "leg", "xs")) exits.push_back(*o);
            for(auto &o : exits) cancel(o, "exit trail: the fixed target / time stop off, re-placed as a cap + the stop");
            fresh = true;
        }
        Opt cap = num(get(lv, "Trail_Cap"));
        if(!cap || !*cap) cap = explosive::cap_level(avg, settings);
        J lv2 = lv;
        lv2["Trail_Cap"] = *cap;
        return J{{"mode", py_truthy(get(rec, "mode")) ? rec.at("mode") : J("runner")}, {"levels", lv2}, {"since", get(rec, "time")},
                 {"risk", py_truthy(get(rec, "risk")) ? reg::to_float(rec.at("risk"), "r") : 0.0}, {"new", fresh}};
    }

    J guarded_trail(const std::string &ticker, const ledger::Holding *h, const ledger::DayState &s, const J &lv, const std::string &emode, Opt stop, Opt last,
                    bool runner) {
        try { return exit_trail(ticker, h, s, lv, emode, stop, last, runner); }
        catch(const broker::BrokerError &) { throw; }
        catch(const std::exception &) { return J(); }
    }

    // the resting stop order follows a raised stop (regular session)
    void follow_stop(const std::vector<J> &open_exits, double raised) {
        if(extended()) return;
        for(const auto &o : open_exits)
            if(eq(o, "order_type", "STOP_LOSS") && (py_truthy(get(o, "stop_price")) ? reg::to_float(o.at("stop_price"), "s") : 0) < raised - 0.005)
                replace(o, J{{"stop_price", raised}});
    }

    Opt raise_trail_stop(const std::string &ticker, double high, double k, double risk_, Opt stop, Opt last, const std::vector<J> &open_exits, const std::string &what) {
        double raised = strategy::px(high - k * risk_);
        if((!stop || raised > *stop + 0.005) && raise_ok(ticker, raised, market_ref(ticker, last), stop, what)) {
            append("stop_level", J{{"ticker", ticker}, {"stop_price", raised}, {"note", what + ": high " + fmt("%.4g", high) + " - " + fmt_g(k) + "R"}});
            stop = raised;
            follow_stop(open_exits, raised);
        }
        return stop;
    }

    // ---- time stops

    std::string china_exit(const std::string &ticker, const ledger::Holding *h, double last) {
        std::string why = china_timing::mental_stop(h->avg_cost(), last, settings);
        if(!why.empty()) return why;
        J fill = entry_fill_time(ticker);
        if(!py_truthy(fill)) return "";
        Opt held = china_timing::held_minutes(fill, now);
        J mh = attr(settings, "china_timing_max_hold_min");
        if(held && py_truthy(mh) && *held >= fnum(mh, "mh"))
            return "china_timing time stop: held " + fmt("%.0f", *held) + " min (china_timing_max_hold_min " + fmt_g(fnum(mh, "mh")) + ")";
        auto m1 = china_m1(ticker);
        if(!m1 || m1->size() < 3) return "";
        J items = J::array();
        items = patterns::pattern_checks(ticker, day, *m1, J::array({"1m"}), 2);
        return china_timing::reversal(*m1, py_str(fill), items);
    }
    std::optional<Frame> china_m1(const std::string &ticker) { return tb_frame(mtf_feed::today_bars(cache_dir(), ticker, now)); }

    Opt runner_hod_time_up(const std::string &ticker) {
        bool candle = model_entries("candle").count(ticker), bounce = model_entries("low_bounce").count(ticker);
        J lj = attr(settings, candle ? "candle_max_hold_min" : bounce ? "low_bounce_time_stop_min" : "runner_time_stop_min");
        double limit = py_truthy(lj) ? fnum(lj, "limit") : 0;
        if(limit <= 0 || !(candle || bounce || runner_hod_entries().count(ticker))) return Opt();
        J first = entry_fill_time(ticker);
        if(!py_truthy(first)) return Opt();
        double held;
        try { held = (now_s() - entry_discipline::naive_et(py_str(first))) / 60; } catch(const std::exception &) { return Opt(); }
        return held >= limit ? Opt(held) : Opt();
    }

    bool quota_on_cache_set = false, quota_on_cache = false;
    bool quota_on() {
        if(!quota_on_cache_set) { quota_on_cache = personal_quota::active(settings, mode); quota_on_cache_set = true; }
        return quota_on_cache;
    }

    std::string quota_time_stop(const std::string &ticker, const ledger::Holding *h, double last) {
        J tsm = attr_or(settings, "personal_quota_forced_time_stop_min", J(0));
        if((py_truthy(tsm) ? (long long)fnum(tsm, "t") : 0) <= 0 || !quota_on()) return "";
        const J *line = nullptr;
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
            if(eq(*it, "event", "entry_levels") && get(*it, "ticker") == J(ticker)) { line = &*it; break; }
        if(!line || !py_truthy(get(get(*line, "quota"), "forced"))) return "";
        std::string start = py_truthy(get(*line, "time")) ? py_str(line->at("time")) : "";
        J first;
        for(const auto &r : ledger.records)
            if(eq(r, "event", "status") && get(r, "ticker") == J(ticker) && (py_truthy(get(r, "time")) ? py_str(r.at("time")) : "") >= start &&
               py_truthy(get(r, "filled_qty")) && reg::to_float(r.at("filled_qty"), "q") > 0 && is_entry_order(get(r, "client_order_id"))) { first = r.at("time"); break; }
        Opt held;
        if(py_truthy(first)) { try { held = (now_s() - entry_discipline::naive_et(py_str(first))) / 60; } catch(const std::exception &) { held.reset(); } }
        J lv = py_truthy(get(*line, "levels")) ? line->at("levels") : J::object();
        Opt high = high_since_entry(ticker, plan_bars(ticker));
        double hi = high ? std::max(*high, last) : last;
        return personal_quota::time_stop_reason(settings, held, h->avg_cost(), num(get(lv, "Buy_Start")), num(get(lv, "Stop_Exit")), hi);
    }

    // ---- pattern_mode edge: an exit pattern on the held stock's last bars

    // _pattern_use: 'entry' or 'exit' (the allowlist row's use, else by direction)
    static std::string pattern_use(const J &i) {
        J u = py_truthy(get(i, "use")) ? i.at("use") : get(get(i, "edge"), "use");
        std::string s = lower(py_truthy(u) ? py_str(u) : "");
        if(s == "entry" || s == "exit") return s;
        return eq(i, "direction", "long") ? "entry" : "exit";
    }

    std::optional<std::tuple<std::string, Opt, std::string>> pattern_exit(const std::string &ticker) {
        J actj = attr_or(settings, "pattern_exit", J("off"));
        std::string act = lower(py_truthy(actj) ? py_str(actj) : "off");
        J pm = attr(settings, "pattern_mode");
        std::string pmode = lower(py_truthy(pm) ? py_str(pm) : "off");
        bool candle = model_entries("candle").count(ticker);
        if(!(pmode == "edge" || (pmode == "all" && (candle || !patterns_only().empty()))) || phase.empty()) return std::nullopt;
        const auto &bars = plan_bars(ticker);
        if(!bars || bars->empty()) return std::nullopt;
        Frame full = plan_rules::bars_to(*bars, now);
        double t_now = now_s();
        Frame closed = frame_where(full, [&](size_t i) { return ts(full, i) + 60 <= t_now; });
        if(closed.size() < 3) return std::nullopt;
        bool cached = false;
        if(cache_mode() != "off") {
            try {
                auto pf = bar_cache::frame(cache_dir(), ticker, now);
                if(pf) {
                    Frame f = tb_frame(*pf);
                    closed = frame_where(f, [&](size_t i) { return ts(f, i) + 60 <= t_now; });
                    cached = true;
                    if(closed.size() < 3) return std::nullopt;
                }
            } catch(const std::exception &) {}
        }
        J tfs = cached ? J::array({"1m", "2m", "5m"}) : J::array({"1m", "5m"});
        J all = keep_patterns(patterns::pattern_checks(ticker, day, closed, tfs, 3));
        std::vector<J> items;
        for(const auto &i : all) {
            std::string u = pattern_use(i);
            if((eq(i, "verdict", "EDGE") || pmode == "all") && u == "exit" && (pmode == "edge" || eq(i, "direction", "short"))) items.push_back(i);
        }
        std::vector<J> fresh;
        for(auto &i : items) {
            J k = J::array({ticker, get(i, "name"), get(i, "tf"), py_str(get(i, "time"))});
            bool seen = false;
            for(const auto &w : pattern_warned) if(w == k) seen = true;
            if(!seen) fresh.push_back(i);
        }
        if(fresh.empty()) return std::nullopt;
        std::vector<std::string> names;
        for(auto &i : fresh) {
            pattern_warned.push_back(J::array({ticker, get(i, "name"), get(i, "tf"), py_str(get(i, "time"))}));
            std::string n = py_str(get(i, "name")) + "@" + py_str(get(i, "tf"));
            if(std::find(names.begin(), names.end(), n) == names.end()) names.push_back(n);
        }
        std::string nm;
        for(size_t i = 0; i < names.size(); i++) nm += (i ? "," : "") + names[i];
        Opt low = std::isnan(closed.l.back()) ? Opt() : Opt(closed.l.back());
        append("pattern_warning", J{{"ticker", ticker}, {"patterns", nm}, {"action", act}, {"low", opt_json(low)}});
        if(act == "exit") return std::make_tuple(std::string("exit"), Opt(), "exit pattern " + nm);
        Opt trig;
        for(auto &i : fresh) { Opt x = num(get(i, "exit_trigger")); if(x && *x && (!trig || *x > *trig)) trig = x; }
        if(act == "tighten" && trig) return std::make_tuple(std::string("tighten"), Opt(strategy::px(*trig)), "exit pattern " + nm + ": stop to its exit trigger " + fmt("%.4g", *trig));
        if(act == "tighten" && low && *low) return std::make_tuple(std::string("tighten"), Opt(strategy::px(*low)), "exit pattern " + nm + ": stop to the last bar low " + fmt("%.4g", *low));
        return std::nullopt;
    }

    // ---- one held position

    void plan_exit_line(const std::string &ticker, double last, const ledger::Holding *h, const std::string &why, J extra = J::object()) {
        // Python's keyword order: model=... before reason, exit_plan=... after it
        J line = J{{"ticker", ticker}, {"last", last}, {"avg_cost", py_round(h->avg_cost(), 4)}};
        if(extra.contains("model")) line["model"] = extra.at("model");
        line["reason"] = why;
        if(extra.contains("exit_plan")) line["exit_plan"] = extra.at("exit_plan");
        append("plan_exit", line);
    }

    void manage_ticker(const std::string &ticker, const ledger::Holding *h, ledger::DayState s, const J &rows) {
        if(news_book::enabled(settings) && news_book::tickers(ledger.records).count(ticker)) { manage_news(ticker, h, s, rows); return; }
        J lv = levels(ticker, rows);
        J live = lv;
        J row = get(rows, ticker);
        if(row.is_object()) for(auto it = row.begin(); it != row.end(); ++it)
            if(std::find(READ_KEYS().begin(), READ_KEYS().end(), it.key()) != READ_KEYS().end()) live[it.key()] = it.value();
        bool china = model_entries(china_timing::CHINA).count(ticker);
        bool hod = runner_hod_entries().count(ticker) || model_entries("candle").count(ticker) || china || model_entries("low_bounce").count(ticker);
        const J *mj = s.exit_modes.find(ticker);
        std::string emode = mj && mj->is_string() ? mj->get<std::string>() : "";
        bool have_mode = mj && !mj->is_null();
        if(have_mode && (emode == "runner" || emode == "partial") && get(lv, "Exit_Plan") != J(emode) && attr_or(settings, "exit_trail", J("off")) != J("off") &&
           trail_record(ticker).is_null()) {
            bool any = false;
            for(const auto &r : ledger.records) if(eq(r, "event", "exit_trail") && get(r, "ticker") == J(ticker)) { any = true; break; }
            if(any) { have_mode = false; emode = ""; }
        }
        if(!have_mode) {
            emode = strategy::exit_mode(live, sf("split_min_reward_risk"));
            if(st("pressure_exits") || hod) emode = strategy::TARGET1;
            J plan = get(lv, "Exit_Plan");
            if((plan == J("runner") || plan == J("partial")) && !hod && !st("pressure_exits")) emode = py_str(plan);
            if(agent_target1.count(ticker) && emode != strategy::TARGET1) emode = strategy::TARGET1;
            append("exit_mode", J{{"ticker", ticker}, {"mode", emode}, {"reads", reads_of(live)}});
        }
        std::string exit = "exit";
        std::vector<J> open_exits;
        for(const J *o : s.open_orders(&ticker, &exit)) open_exits.push_back(*o);
        const J *sj = s.stops.find(ticker);
        Opt stop = sj && py_truthy(*sj) ? num(*sj) : Opt();
        if(!stop) { Opt x = num(get(lv, "Stop_Exit")); if(x && *x) stop = x; }
        Opt last = num(get(prices, ticker));
        std::vector<J> stopping;
        for(auto &o : open_exits) if(eq(o, "leg", "xs")) stopping.push_back(o);
        if(!stopping.empty()) {
            if(last && *last) {
                double price = strategy::px(*last * (1 - sf("ext_stop_slippage_pct") / 100));
                protect_priority([&] {
                    for(auto &o : stopping)
                        if((py_truthy(get(o, "limit_price")) ? reg::to_float(o.at("limit_price"), "l") : 0) > price + 0.005) replace(o, J{{"limit_price", price}});
                });
            }
            return;
        }
        if(china && last && *last) {
            std::string why = china_exit(ticker, h, *last);
            if(!why.empty()) {
                plan_exit_line(ticker, *last, h, why, J{{"model", china_timing::CHINA}});
                stop_out(ticker, open_exits, *last, why);
                return;
            }
        }
        J trail = guarded_trail(ticker, h, s, lv, emode, stop, last, hod && !china);
        if(py_truthy(trail)) {
            emode = py_str(trail.at("mode"));
            lv = trail.at("levels");
            if(py_truthy(trail.at("new"))) {
                s = state();
                h = held_of(s, ticker);
                if(!h) return;
                open_exits.clear();
                for(const J *o : s.open_orders(&ticker, &exit)) open_exits.push_back(*o);
                if(!open_exits.empty()) return;
            }
            long long n = (long long)sf("trail_closes");
            J due;
            if(last && *last) {
                const auto &pb = plan_bars(ticker);
                due = explosive::trail_due(pb ? *pb : Frame(), now, py_str(trail.at("since")), n);
            }
            if(py_truthy(due)) {
                std::string why = "exit trail: " + std::to_string(n) + " 5m closes under EMA9 (last " + py_str(due.at("bar")) + " close " +
                                  fmt("%.4g", fnum(due.at("close"), "c")) + " < " + fmt("%.4g", fnum(due.at("ema9"), "e")) + ")";
                plan_exit_line(ticker, *last, h, why, J{{"exit_plan", "exit_trail"}});
                stop_out(ticker, open_exits, *last, why);
                return;
            }
            J kr = attr(settings, "trail_stop_r");
            double k = py_truthy(kr) ? fnum(kr, "k") : 0;
            double tr = fnum(trail.at("risk"), "risk");
            Opt high = (k > 0 && tr > 0) ? high_since_entry(ticker, plan_bars(ticker)) : Opt();
            if(high && *high) stop = raise_trail_stop(ticker, *high, k, tr, stop, last, open_exits, "exit trail");
        } else if((emode == "runner" || emode == "partial") && last) {
            std::string why = trail_due(ticker, emode, s);
            if(!why.empty()) {
                plan_exit_line(ticker, *last, h, why, J{{"exit_plan", emode}});
                stop_out(ticker, open_exits, *last, why);
                return;
            }
            J kr = attr_or(settings, "explosive_trail_stop_r", J(0));
            double k = py_truthy(kr) ? fnum(kr, "k") : 0;
            if(k > 0 && emode == "runner" && get(lv, "Exit_Plan") == J("runner")) {
                Opt init = num(get(lv, "Stop_Exit"));
                double risk_ = init && *init ? h->avg_cost() - *init : 0.0;
                Opt high = risk_ > 0 ? high_since_entry(ticker, plan_bars(ticker)) : Opt();
                if(high && *high) stop = raise_trail_stop(ticker, *high, k, risk_, stop, last, open_exits, "explosive runner trail");
            }
        }
        Opt held_min = (hod && !china && !py_truthy(trail)) ? runner_hod_time_up(ticker) : Opt();
        if(held_min && last && *last) {
            bool bounce = model_entries("low_bounce").count(ticker);
            std::string why = bounce ? "low bounce time stop: held " + fmt("%.0f", *held_min) + " min (low_bounce_time_stop_min " + fmt_g(sf("low_bounce_time_stop_min")) + ")"
                                     : "runner time stop: held " + fmt("%.0f", *held_min) + " min (runner_time_stop_min " + fmt_g(sf("runner_time_stop_min")) + ")";
            plan_exit_line(ticker, *last, h, why, J{{"model", bounce ? "low_bounce" : "runner_hod"}});
            stop_out(ticker, open_exits, *last, "runner time stop (" + fmt("%.0f", *held_min) + " min)");
            return;
        }
        std::string qwhy = last && *last && !hod ? quota_time_stop(ticker, h, *last) : "";
        if(!qwhy.empty()) {
            plan_exit_line(ticker, *last, h, qwhy, J{{"model", personal_quota::FORCED_TYPE}});
            stop_out(ticker, open_exits, *last, qwhy);
            return;
        }
        if((!hod || st("runner_trail")) && (sf("resting_breakeven_pct") > 0 || sf("resting_trail_from_pct") > 0)) {
            Opt raised = plan_rules::ratchet_stop(h->avg_cost(), high_since_entry(ticker, plan_bars(ticker)), settings);
            if(raised && (!stop || *raised > *stop + 0.005) && raise_ok(ticker, *raised, market_ref(ticker, last), stop, "plan")) {
                append("stop_level", J{{"ticker", ticker}, {"stop_price", *raised}, {"note", "plan: stop raised"}});
                stop = raised;
                follow_stop(open_exits, *raised);
            }
        }
        J ber = attr_or(settings, "breakeven_at_r", J(0));
        double be_r = py_truthy(ber) ? fnum(ber, "be") : 0;
        if(be_r > 0) {
            Opt init = num(get(lv, "Stop_Exit"));
            double risk_ = init && *init ? h->avg_cost() - *init : 0.0;
            Opt high = risk_ > 0 ? high_since_entry(ticker, plan_bars(ticker)) : Opt();
            if(high && *high && *high >= h->avg_cost() + be_r * risk_) {
                double be = strategy::px(h->avg_cost() * (1 + sf("resting_breakeven_pad_pct") / 100));
                if((!stop || be > *stop + 0.005) && raise_ok(ticker, be, market_ref(ticker, last), stop, "breakeven")) {
                    append("stop_level", J{{"ticker", ticker}, {"stop_price", be},
                                           {"note", "breakeven: high " + fmt("%.4g", *high) + " = +" + fmt("%.2f", (*high - h->avg_cost()) / risk_) + "R (breakeven_at_r " + fmt_g(be_r) + ")"}});
                    stop = be;
                    follow_stop(open_exits, be);
                }
            }
        }
        // book_breakeven (personal core 11/27: "break even is important when the level2 clearly shows all the buyers are
        // leaving the trade, volume dropping, high turn over"): in profit, the stop goes to break-even when the full
        // 50-level book has sellers leading, the tape shows sellers hitting the bid or fast turnover, and the last 3
        // closed 1 minute bars' volume is under 70% of the 6 before them
        if(ss("book_breakeven") == "on" && last && *last > h->avg_cost() && mode != "live") {
            try {
                depth::Collector *col = depth_collector();
                const auto &pb = plan_bars(ticker);
                if(col && pb && pb->size() >= 10) {
                    double tn = now_s();
                    Frame f = frame_where(*pb, [&](size_t i) { return ts(*pb, i) + 60 <= tn; });
                    size_t n = f.size();
                    double recent = 0, before = 0;
                    if(n >= 9 && f.has_volume) {
                        for(size_t i = n - 3; i < n; i++) recent += f.v[i];
                        for(size_t i = n - 9; i < n - 3; i++) before += f.v[i];
                    }
                    bool fading = before > 0 && recent / 3.0 < 0.7 * before / 6.0;
                    if(fading) {
                        J nr = col->book_narrative(ticker, J(*last), J(), "SELL", "exit");
                        std::string fb = py_str(get(nr, "full_book")), tape = py_str(get(nr, "tape_side")), tv = py_str(get(nr, "turnover_vs_spread"));
                        bool leaving = fb.rfind("sellers", 0) == 0 && (tape == "sellers_hitting" || tv.rfind("fast", 0) == 0);
                        double be = strategy::px(h->avg_cost() * (1 + sf("resting_breakeven_pad_pct") / 100));
                        if(leaving && (!stop || be > *stop + 0.005) && raise_ok(ticker, be, market_ref(ticker, last), stop, "breakeven")) {
                            append("stop_level", J{{"ticker", ticker}, {"stop_price", be},
                                                   {"note", "book breakeven: full book " + fb + ", tape " + tape + ", turnover " + tv + ", volume fading"}});
                            stop = be;
                            follow_stop(open_exits, be);
                        }
                    }
                }
            } catch(const std::exception &) {}
        }
        if(macro_mode() != "off") {         // macro events: tighten / flatten before the release
            auto me = macro().exit(ticker, h->avg_cost(), stop, last, open_exits);
            stop = me.first;
            if(me.second) return;
        }
        if(last) {
            auto warn = pattern_exit(ticker);
            if(warn) {
                const std::string &kind = std::get<0>(*warn);
                Opt level = std::get<1>(*warn);
                const std::string &why = std::get<2>(*warn);
                if(kind == "exit" || (level && *last <= *level)) {
                    plan_exit_line(ticker, *last, h, why);
                    stop_out(ticker, open_exits, *last, why);
                    return;
                }
                if(level && (!stop || *level > *stop + 0.005) && raise_ok(ticker, *level, market_ref(ticker, last), stop, "pattern")) {
                    append("stop_level", J{{"ticker", ticker}, {"stop_price", *level}, {"note", "pattern: " + why}});
                    stop = level;
                    follow_stop(open_exits, *level);
                }
            }
        }
        if(risk::locked_out(s, ticker, phase)) {
            if(last && stop && *last <= *stop) stop_out(ticker, open_exits, *last, "watched stop " + fmt("%.2f", *stop) + ": last " + fmt("%.2f", *last), stop);
            return;
        }
        if(last && *last && fallback_pending(s, ticker)) { stop_out(ticker, open_exits, *last, "exit refused: marketable sell"); return; }
        if(extended() && last && stop && *last <= *stop) {
            stop_out(ticker, open_exits, *last, "watched stop " + fmt("%.2f", *stop) + ": last " + fmt("%.2f", *last), stop);
            return;
        }
        if(st("pressure_exits") && last && !hod && !py_truthy(trail)) {
            const auto &pb = plan_bars(ticker);
            Frame sb = pb ? plan_rules::session_bars(*pb, now) : Frame();
            std::string why = plan_rules::pressure_exit(h->avg_cost(), last, high_since_entry(ticker, pb), sb, settings);
            if(!why.empty()) { plan_exit_line(ticker, *last, h, why); stop_out(ticker, open_exits, *last, why); return; }
        }
        bool all_protect = !open_exits.empty();
        for(auto &o : open_exits) if(!(eq(o, "leg", "ps") || eq(o, "leg", "pt"))) all_protect = false;
        if(all_protect && !extended() && protected_recently(ticker)) return;
        double covered = 0;
        std::vector<double> cparts;
        bool has_stop = false;
        for(auto &o : open_exits) {
            double rest = fnum(o.at("quantity"), "q") - (py_truthy(get(o, "filled_qty")) ? fnum(o.at("filled_qty"), "f") : 0);
            if(eq(o, "order_type", "LIMIT")) cparts.push_back(rest);
            if(eq(o, "order_type", "STOP_LOSS")) { has_stop = true; if(eq(o, "leg", "xrs")) cparts.push_back(rest); }
        }
        covered = cparts.empty() ? 0 : py_sum(cparts);
        long long hs = (long long)h->shares();
        // a capless runner (explosive::cap_off) has no limit for its runner shares: outside 9:30-16:00 those have no order
        bool capless = (emode == "runner" || emode == "partial") && explosive::cap_off(num(get(lv, "Trail_Cap")), h->avg_cost());
        bool short_ok = capless && extended() && covered < double(hs);
        if(!open_exits.empty() && ((covered != double(hs) && !short_ok) || has_stop == extended())) {
            std::string why = covered != double(hs) ? "resize exits to " + std::to_string(hs) + " shares"
                                                    : (phase.empty() ? std::string("closed") : phase) + " session: re-place the exits as " +
                                                          (extended() ? "limit sells (no stop orders outside 9:30-16:00)" : "target + stop pairs");
            for(auto &o : open_exits) cancel(o, why);
            s = state();
            h = held_of(s, ticker);
            if(!h || !s.open_orders(&ticker, &exit).empty()) return;
            open_exits.clear();
            hs = (long long)h->shares();
        }
        bool fth = first_target_hit(s, ticker);
        if(open_exits.empty()) {
            if(!extended() && last && stop && *last <= *stop) {
                stop_out(ticker, {}, *last, "stop " + fmt("%.2f", *stop) + " at or above the market (last " + fmt("%.2f", *last) + ")", stop);
                return;
            }
            const J *vj = s.exit_versions.find(ticker);
            long long version = (vj && py_truthy(*vj) ? (long long)fnum(*vj, "v") : 0) + 1;
            J place_levels = lv;
            std::string place_mode = emode;
            if(st("pressure_exits")) {
                place_levels["Sell_Target_1"] = strategy::px(h->avg_cost() * (1 + sf("pressure_cap_pct") / 100));
                place_mode = strategy::TARGET1;
            }
            if(emode == strategy::SPLIT && fth) { place_levels = lv; place_levels["Sell_Target_1"] = get(lv, "Sell_Target_2"); place_mode = strategy::TARGET1; }
            Opt cap = num(get(lv, "Trail_Cap"));
            std::string cap_leg;            // the leg whose target is the cap, when the cap is off (no cap order)
            if(emode == "runner" || (emode == "partial" && fth)) {
                if(cap && *cap) place_levels["Sell_Target_1"] = *cap;
                place_mode = strategy::TARGET1;
                if(capless) cap_leg = "x1";
            } else if(place_mode == "partial" && capless) cap_leg = "x2";
            long long bump = target_bump(ticker);
            if(bump)
                for(const char *k : {"Sell_Target_1", "Sell_Target_2"}) {
                    Opt v = num(get(place_levels, k));
                    if(v) place_levels[k] = strategy::px(*v + bump * strategy::tick(v));
                }
            Opt over = place_mode == "partial" ? cap : Opt();
            double frac = sf("big_gainer_t1_frac");
            std::vector<planner::OrderIntent> intents = extended()
                ? planner::ext_exit_intents(ticker, hs, place_levels, place_mode, day, version, over, frac)
                : planner::exit_intents(ticker, hs, place_levels, place_mode, day, version, stop, over, frac);
            if(!cap_leg.empty()) {
                intents = planner::drop_runner_cap(intents, cap_leg, day, version);
                if(intents.empty()) return;         // outside 9:30-16:00 an all-runner position: the watched stop only
            }
            if(intents.empty() && hs > 0) {
                // held with no target / stop level (an adopted fill not in today's plan): no broker exit can be placed;
                // named once a day with an alert instead of nothing at all (review round 3)
                bool said = false;
                for(const auto &r : ledger.records) if(eq(r, "event", "no_exit_levels") && get(r, "ticker") == J(ticker)) { said = true; break; }
                if(!said) {
                    append("no_exit_levels", J{{"ticker", ticker}, {"shares", hs}});
                    alert("OSA " + mode + ": " + ticker + " is held with no exit levels",
                          ticker + " " + std::to_string(hs) + " shares: no target or stop level, so no broker exit order; the flatten sells it");
                }
            }
            protect_priority([&] {
                try { place(intents, true, version); }
                catch(const broker::BrokerError &e) {
                    std::string ec = e.error_class();
                    if(extended() || !stop || !st("exit_protect_stop") || ec == broker::AUTH || ec == broker::RATE || stop_through(e) || duplicate(e)) throw;
                    pair_failed(ticker, hs, *stop, last, version, e, place_levels);
                }
            });
            return;
        }
        if(emode == strategy::SPLIT && strategy::weakened(live)) {
            append("exit_mode", J{{"ticker", ticker}, {"mode", strategy::TARGET1}, {"reads", reads_of(live)}, {"note", "uptrend weakened: Target 2 lowered"}});
            Opt t1 = num(get(lv, "Sell_Target_1"));
            Opt pl = num(get(prices, ticker));
            double nl = strategy::px(std::max(*t1, pl && *pl ? *pl : *t1));
            nl = risk::safe_target(nl, last, h->avg_cost(), risk::band_pct(settings, extended()));
            for(auto &o : open_exits) if(eq(o, "leg", "x2t") && !py_eq(get(o, "limit_price"), J(nl))) replace(o, J{{"limit_price", nl}});
        }
        if(emode == strategy::SPLIT && fth) {
            double avg = strategy::px(h->avg_cost());
            std::vector<J> moves;
            for(auto &o : open_exits) if(eq(o, "order_type", "STOP_LOSS") && (py_truthy(get(o, "stop_price")) ? reg::to_float(o.at("stop_price"), "s") : 0) < avg) moves.push_back(o);
            double sv = stop ? *stop : 0;
            if(((extended() && sv < avg) || !moves.empty()) && !raise_ok(ticker, avg, market_ref(ticker, last), stop, "target 1: to cost")) return;
            if(extended() && sv < avg) append("stop_level", J{{"ticker", ticker}, {"stop_price", avg}, {"note", "Target 1 filled: stop to cost"}});
            for(auto &o : moves) replace(o, J{{"stop_price", avg}});
        }
    }

    // ---- the news book: a limit cap and the trader's own volatility stop

    void manage_news(const std::string &ticker, const ledger::Holding *h, const ledger::DayState &s, const J &rows) {
        std::string exit = "exit";
        std::vector<J> open_exits;
        for(const J *o : s.open_orders(&ticker, &exit)) open_exits.push_back(*o);
        Opt last = num(get(prices, ticker));
        std::vector<J> stopping;
        for(auto &o : open_exits) if(eq(o, "leg", "xs")) stopping.push_back(o);
        if(!stopping.empty()) {
            if(last && *last) {
                double price = strategy::px(*last * (1 - sf("ext_stop_slippage_pct") / 100));
                for(auto &o : stopping)
                    if((py_truthy(get(o, "limit_price")) ? reg::to_float(o.at("limit_price"), "l") : 0) > price + strategy::tick(price) / 2) replace(o, J{{"limit_price", price}});
            }
            return;
        }
        J entry = J::object();
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
            if(eq(*it, "event", "news_entry") && it->at("ticker") == J(ticker)) { entry = *it; break; }
        long long rnd = h->rounds;
        const auto &pb = plan_bars(ticker);
        Frame bars = news_stop::closed(pb ? *pb : Frame(), now);
        Frame today = bars.empty() ? bars : frame_where(bars, [&](size_t i) { return bars.t[i].substr(0, 10) == day; });
        Opt start = round_start(ticker);
        if(!start && py_truthy(get(entry, "time"))) start = entry_discipline::naive_et(py_str(entry.at("time")));
        Frame held_b = (start && !today.empty()) ? frame_where(today, [&](size_t i) { return ts(today, i) + 300 > *start; }) : today;
        Frame high_b = (start && !today.empty()) ? frame_where(today, [&](size_t i) { return ts(today, i) >= *start; }) : today;
        Opt a = news_stop::atr(today.size() >= 5 ? today : bars);
        Opt stop;
        for(const auto &r : ledger.records)
            if(eq(r, "event", "stop_level") && get(r, "ticker") == J(ticker) && eq(r, "book", "news") && py_eq(get(r, "round"), J(rnd))) stop = num(r.at("stop_price"));
        if(!stop) {
            stop = strategy::px(news_stop::start_stop(h->avg_cost(), a, news_stop::pre_news_base(bars, py_truthy(get(entry, "published")) ? py_str(entry.at("published")) : ""), settings,
                                                      num(get(levels(ticker, rows), "Stop_Exit"))));
            append("stop_level", J{{"ticker", ticker}, {"stop_price", *stop}, {"book", "news"}, {"round", rnd},
                                   {"note", "news stop: " + fmt_g(sf("news_stop_atr")) + " ATR (" + fmt("%.4f", a ? *a : 0.0) + ") / pre-news base"}});
        }
        Opt high, a_high = a;
        if(!high_b.empty()) {
            size_t at = 0;
            bool any = false;
            for(size_t i = 0; i < high_b.size(); i++) if(!std::isnan(high_b.h[i]) && (!any || high_b.h[i] > high_b.h[at])) { at = i; any = true; }
            if(any) {
                high = high_b.h[at];
                double at_t = ts(high_b, at);
                Frame upto = frame_where(today, [&](size_t i) { return ts(today, i) <= at_t; });
                Opt x = news_stop::atr(upto.size() >= 5 ? upto : frame_where(bars, [&](size_t i) { return ts(bars, i) <= at_t; }));
                a_high = x && *x ? x : a;
            }
        }
        double raised = strategy::px(news_stop::ratchet(*stop, h->avg_cost(), high, a_high, news_stop::vwap(today), settings));
        Opt close = held_b.empty() ? Opt() : Opt(held_b.c.back());
        std::vector<double> mk;
        if(close && *close) mk.push_back(*close);
        if(last && *last) mk.push_back(*last);
        Opt market = mk.empty() ? Opt() : Opt(*std::min_element(mk.begin(), mk.end()));
        if(raised > *stop + strategy::tick(*stop) / 2 && !raise_ok(ticker, raised, market, stop, "news")) raised = *stop;
        if(raised > *stop + strategy::tick(*stop) / 2) {
            append("stop_level", J{{"ticker", ticker}, {"stop_price", raised}, {"book", "news"}, {"round", rnd}, {"note", "news stop raised: high " + fmt("%.4f", *high)}});
            stop = raised;
        }
        if(!news_stop::halted(today, now, halt_open(ticker)) && news_stop::triggered(held_b, *stop)) {
            double c = held_b.c.back();
            stop_out(ticker, open_exits, last && *last ? *last : c,
                     "news stop " + fmt("%.4f", *stop) + ": the " + held_b.t.back().substr(11, 5) + " bar closed at " + fmt("%.4f", c), stop);
            return;
        }
        bool resting = st("news_resting_stop") && !extended();
        bool all_protect = !open_exits.empty();
        for(auto &o : open_exits) if(!(eq(o, "leg", "ps") || eq(o, "leg", "pt"))) all_protect = false;
        if(all_protect && resting && protected_recently(ticker)) return;
        std::vector<double> cparts;
        bool has_stop = false;
        for(auto &o : open_exits) {
            if(eq(o, "order_type", "LIMIT")) cparts.push_back(fnum(o.at("quantity"), "q") - (py_truthy(get(o, "filled_qty")) ? fnum(o.at("filled_qty"), "f") : 0));
            if(eq(o, "order_type", "STOP_LOSS")) has_stop = true;
        }
        double covered = cparts.empty() ? 0 : py_sum(cparts);
        long long hs = (long long)h->shares();
        if(!open_exits.empty() && (covered != double(hs) || (resting && !has_stop) || (has_stop && extended()))) {
            std::string why = covered != double(hs) ? "news exits re-sized" : resting ? "news exits: the resting stop pair for the regular session" : "news exits: limit only outside 9:30-16:00";
            for(auto &o : open_exits) cancel(o, why);
            return;
        }
        if(open_exits.empty()) {
            const J *vj = s.exit_versions.find(ticker);
            long long version = (vj && py_truthy(*vj) ? (long long)fnum(*vj, "v") : 0) + 1;
            double cap = strategy::px(h->avg_cost() * (1 + sf("news_target_cap_pct") / 100));
            J lv = levels(ticker, rows);
            lv["Sell_Target_1"] = cap;
            lv["Sell_Target_2"] = cap;
            if(resting && last && *last <= *stop) {
                stop_out(ticker, {}, *last, "news stop " + fmt("%.4f", *stop) + " at or above the market (last " + fmt("%.4f", *last) + ")", stop);
                return;
            }
            if(resting) {
                auto intents = planner::exit_intents(ticker, hs, lv, strategy::TARGET1, day, version, stop);
                try { place(intents, true, version); }
                catch(const broker::BrokerError &e) {
                    std::string ec = e.error_class();
                    if(!st("exit_protect_stop") || ec == broker::AUTH || ec == broker::RATE || stop_through(e) || duplicate(e)) throw;
                    pair_failed(ticker, hs, *stop, last, version, e, lv);
                }
                return;
            }
            place(planner::ext_exit_intents(ticker, hs, lv, strategy::TARGET1, day, version), true, version);
            return;
        }
        if(resting)
            for(auto &o : open_exits)
                if(eq(o, "order_type", "STOP_LOSS") && (py_truthy(get(o, "stop_price")) ? reg::to_float(o.at("stop_price"), "s") : 0) < *stop - strategy::tick(*stop) / 2)
                    replace(o, J{{"stop_price", *stop}});
    }
