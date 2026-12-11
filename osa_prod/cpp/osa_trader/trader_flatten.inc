// trader_flatten.inc (inside class Trader, trader.h): the end of day flatten (cancel our orders, sell what we hold: a
// market order in the regular session, a limit from the sane price outside it, re-priced on the ladder while the
// sells work), the overnight carry alarm and the next day's carry adoption, and the toxic loss exit of a flagged
// loser.

    // ---- clocks (naive US Eastern seconds)

    static std::string iso_us(double secs) {
        double fl = std::floor(secs);
        long long us = std::llround((secs - fl) * 1e6);
        if(us >= 1000000) { fl += 1; us -= 1000000; }
        std::string s = secs_iso(fl);
        if(us) { char b[16]; std::snprintf(b, sizeof b, ".%06lld", us); s += b; }
        return s;
    }
    double now_s() const { return entry_discipline::naive_et(now); }
    double flat_now(double waited = 0) const {
        double clock;
        try { clock = entry_discipline::naive_et(io.clock()); } catch(const std::exception &) { clock = now_s(); }
        return std::max(clock, now_s() + waited);
    }

    // when the final marketable flatten limit must be in (session end less the lead, early closes moved)
    double final_due(double when) const {
        int close = osacal::close_minute(day, io.closes);
        std::string ph = risk::session_of(iso_us(when), close);   // the day's close (13:00-16:00 is "post" on an early close)
        int end;
        double lead;
        if(ph == "regular") { end = close; lead = sf("flatten_final_lead_sec"); }
        else if(ph == "pre") { end = 9 * 60 + 30; lead = sf("ext_flatten_final_lead_sec"); }
        else { end = osacal::extended_end_minute(day, io.closes); lead = sf("ext_flatten_final_lead_sec"); }
        return entry_discipline::naive_et(day + "T00:00:00") + end * 60.0 - (double)(long long)lead;
    }

    void alert(const std::string &subject, const std::string &text) {
        try { if(io.alert) io.alert(mode, subject, text); } catch(const std::exception &) {}
    }

    // the rate budget priority while fn runs (getattr(broker, 'priority') over the bridge)
    template <class F> auto with_priority(const std::string &p, F &&fn) {
        J before;
        bool have = false;
        if(has("priority")) { try { before = b.call("attr", J{{"name", "priority"}}); have = !before.is_null(); } catch(const std::exception &) {} }
        if(have) b.call("set_priority", J{{"priority", p}});
        try {
            auto r = fn();
            if(have) b.call("set_priority", J{{"priority", before}});
            return r;
        } catch(...) {
            if(have) { try { b.call("set_priority", J{{"priority", before}}); } catch(...) {} }
            throw;
        }
    }

    // ---- prices for a limit flatten

    std::optional<Frame> bars_1m(const std::string &ticker) {
        try {
            if(io.bars1m) { auto b1 = io.bars1m(ticker); if(!b1) return std::nullopt; return tb_frame(*b1); }
            if(cache_mode() == "off") return std::nullopt;
            auto b1 = bar_cache::frame(cache_dir(), ticker, now);
            if(!b1) return std::nullopt;
            return tb_frame(*b1);
        } catch(const std::exception &) { return std::nullopt; }
    }
    std::string cache_mode() const {
        J m = attr_or(settings, "bar_cache_mode", J("off"));
        std::string v = lower(py_truthy(m) ? py_str(m) : "off");
        return (v == "patterns" || v == "all") ? v : "off";
    }

    std::set<std::string> stale_seen;

    std::map<std::string, flatten_price::FlattenPrice> flatten_prices(const std::vector<std::pair<std::string, Opt>> &held_in, Opt when = Opt()) {
        double t_now = when ? *when : flat_now();
        std::string now_iso = iso_us(t_now);
        std::vector<std::pair<std::string, Opt>> held = held_in;
        std::sort(held.begin(), held.end(), [](const auto &a, const auto &c) { return a.first < c.first; });
        J quotes = J::object();
        bool fn = has("quote_details");
        if(fn && !held.empty()) {
            J syms = J::array();
            for(auto &h : held) syms.push_back(h.first);
            try { J q = b.call("quote_details", J{{"symbols", syms}}); if(py_truthy(q)) quotes = q; } catch(const broker::BrokerError &) {}
        }
        J dry = J::object();
        if(!fn) { try { J p = b.call("attr", J{{"name", "prices"}}); if(p.is_object()) dry = p; } catch(const std::exception &) {} }
        std::map<std::string, flatten_price::FlattenPrice> out;
        std::map<std::string, std::optional<Frame>> bars_of;
        std::map<std::string, Opt> prior_of;
        for(auto &h : held) {
            const std::string &t = h.first;
            std::optional<Frame> bars;
            if(io.bars_loader) { try { auto tb = io.bars_loader(t); if(tb) bars = tb_frame(*tb); } catch(const std::exception &) {} }
            Opt prior = bars ? flatten_price::regular_close(*bars, now_iso) : Opt();
            bars_of[t] = bars;
            prior_of[t] = prior;
            out[t] = flatten_price::assess(t, now_iso, settings, get(quotes, t), bars ? &*bars : nullptr, num(get(dry, t)), h.second, Opt(), prior,
                                           J(), nullptr);
        }
        std::vector<std::string> unconfirmed;
        for(auto &kv : out) if(kv.second.unconfirmed) unconfirmed.push_back(kv.first);
        if(!unconfirmed.empty()) {
            J sips = J::object();
            if(io.sip_quotes) { try { J s = io.sip_quotes(unconfirmed); if(py_truthy(s)) sips = s; } catch(const std::exception &) {} }
            for(auto &t : unconfirmed) {
                auto m1 = bars_1m(t);
                if(py_truthy(get(sips, t)) || m1) {
                    Opt avg;
                    for(auto &h : held) if(h.first == t) avg = h.second;
                    auto &bars = bars_of[t];
                    out[t] = flatten_price::assess(t, now_iso, settings, get(quotes, t), bars ? &*bars : nullptr, num(get(dry, t)), avg, Opt(), prior_of[t],
                                                   get(sips, t), m1 ? &*m1 : nullptr);
                }
            }
        }
        for(auto &h : held) {
            const auto &fp = out[h.first];
            if(fp.stale || fp.suspect || fp.real_drop) {
                std::string kind = fp.stale ? "STALE" : fp.suspect ? "SUSPECT" : "REAL DROP";
                std::string event = kind == "STALE" ? "flatten_price_stale" : kind == "SUSPECT" ? "flatten_price_suspect" : "flatten_price_real_drop";
                std::string fl = fp.floor ? float_str(*fp.floor) : "None";
                std::string msg = h.first + ": flatten price is " + kind + ": " + fp.note + "; floor " + fl +
                                  (kind == "REAL DROP" ? "" : ": held at the floor - sell by hand if the drop is real");
                stale_seen.insert(h.first + "|" + kind);
                bool seen = false;
                for(const auto &r : ledger.records) if(eq(r, "event", event.c_str()) && get(r, "ticker") == J(h.first)) { seen = true; break; }
                if(!seen) {
                    append(event, merge(J{{"ticker", h.first}}, fp.record()));
                    alert("OSA " + mode + ": " + lower(kind) + " flatten price " + h.first, msg);
                }
            }
        }
        return out;
    }

    // the latest price for a limit flatten: fresh bars, else the dry run's last price, else the cost
    Opt last_price(const std::string &ticker, const ledger::Holding *h) {
        if(io.bars_loader) {
            try { auto bb = io.bars_loader(ticker); if(bb && !bb->empty()) return bb->c.back(); } catch(const std::exception &) {}
        }
        try {
            J p = b.call("attr", J{{"name", "prices"}});
            if(py_truthy(get(p, ticker))) return fnum(p.at(ticker), "price");
        } catch(const std::exception &) {}
        double a = h ? h->avg_cost() : 0.0;
        return a ? Opt(a) : Opt();
    }

    // ---- the flatten

    std::pair<std::vector<std::string>, std::vector<std::string>> sell_flatten(const std::vector<std::pair<std::string, const ledger::Holding *>> &held_in,
                                                                              const ledger::DayState &s, const std::string &reason, bool limit_always = false) {
        std::vector<std::string> sold, working;
        auto held = held_in;
        std::sort(held.begin(), held.end(), [](const auto &a, const auto &c) { return a.first < c.first; });
        std::vector<std::pair<std::string, const ledger::Holding *>> todo;
        std::string fl = "flatten";
        for(auto &h : held) {
            if(!s.open_orders(&h.first, &fl).empty()) { working.push_back(h.first); continue; }
            todo.push_back(h);
        }
        bool limited = extended() || limit_always;
        std::map<std::string, flatten_price::FlattenPrice> fps;
        if(limited && st("ext_flatten_reprice")) {
            std::vector<std::pair<std::string, Opt>> hp;
            for(auto &h : todo) hp.push_back({h.first, h.second ? Opt(h.second->avg_cost()) : Opt()});
            fps = flatten_prices(hp);
        }
        const J &lp = attr(settings, "ext_flatten_ladder_pct");
        long long nsteps = py_truthy(lp) ? (long long)lp.size() : 1;
        long long first = extended() ? 0 : nsteps;
        for(auto &h : todo) {
            const std::string &ticker = h.first;
            long long version = 1;
            for(const auto &ok : s.orders.keys) { const J &ov = *s.orders.find(ok); if(eq(ov, "ticker", ticker) && eq(ov, "purpose", "flatten")) version++; }
            long long shares = (long long)h.second->shares();
            planner::OrderIntent intent;
            if(limited) {
                auto it = fps.find(ticker);
                Opt limit = it != fps.end() ? flatten_price::ladder_price(it->second, first, settings).first : Opt();
                if(limit && *limit) {
                    intent = planner::flatten_intent(ticker, shares, day, version, Opt(), Opt(), limit);
                    append("flatten_price", merge(J{{"ticker", ticker}, {"step", first}, {"limit", *limit}, {"reason", reason},
                                                    {"client_order_id", intent.client_order_id}}, it->second.record()));
                } else if(st("ext_flatten_reprice")) {
                    std::string msg = ticker + ": no price for the flatten at all: nothing placed, sell it by hand";
                    append("flatten_no_price", J{{"ticker", ticker}, {"shares", shares}, {"reason", reason}});
                    alert("OSA " + mode + ": flatten has no price for " + ticker, msg);
                    continue;
                } else {
                    intent = planner::flatten_intent(ticker, shares, day, version, last_price(ticker, h.second), Opt(sf("ext_flatten_slippage_pct")));
                }
            } else intent = planner::flatten_intent(ticker, shares, day, version);
            if(guard(ticker, [&] { place({intent}, false); })) {
                sold.push_back(ticker + " " + std::to_string(shares));
                if(tox_info()) {
                    Opt lp2 = last_price(ticker, h.second);
                    guard(ticker, [&] { toxic_loss_due(ticker, h.second, lp2, "flatten"); });
                }
            }
        }
        return {sold, working};
    }

    std::vector<std::string> flatten_ladder(double waited, bool final = false) {
        ledger::DayState s = state();
        std::string fl = "flatten";
        std::vector<J> orders;
        for(const J *o : s.open_orders(nullptr, &fl)) if(eq(*o, "order_type", "LIMIT")) orders.push_back(*o);
        if(orders.empty()) return {};
        double t = flat_now(waited);
        bool due = t + (double)(long long)sf("ext_flatten_ladder_sec") >= final_due(t);
        std::vector<std::pair<std::string, Opt>> hp;
        for(auto &o : orders) {
            std::string tk = py_str(o.at("ticker"));
            const ledger::Holding *h = s.holdings.find(tk);
            hp.push_back({tk, h ? Opt(h->avg_cost()) : Opt()});
        }
        auto fps = flatten_prices(hp, t);
        const J &lp = attr(settings, "ext_flatten_ladder_pct");
        long long nsteps = py_truthy(lp) ? (long long)lp.size() : 1;
        std::vector<std::string> out;
        for(auto &o : orders) {
            std::string tk = py_str(o.at("ticker"));
            auto it = fps.find(tk);
            if(it == fps.end() || !it->second.reference || !*it->second.reference) continue;
            const auto &fp = it->second;
            std::string cid = py_str(o.at("client_order_id"));
            long long k = 0;
            for(const auto &r : ledger.records)
                if(eq(r, "event", "flatten_price") && get(r, "client_order_id") == J(cid)) k = std::max(k, (long long)fnum(r.contains("step") ? r.at("step") : J(0), "step"));
            k = std::max(k, flat_steps.count(cid) ? flat_steps[cid] : 0LL) + 1;
            if(final || due) k = std::max(k, nsteps);
            auto lpf = flatten_price::ladder_price(fp, k, settings);
            flat_steps[cid] = k;
            Opt cur = num(get(o, "limit_price"));
            if(!lpf.first || !*lpf.first || (cur && std::fabs(*lpf.first - *cur) < 1e-9)) continue;
            double limit = *lpf.first;
            bool sent;
            try {
                sent = replace(o, J{{"limit_price", limit}});
            } catch(const broker::BrokerError &e) {
                sync();
                bool still = false;
                ledger::DayState s2 = state();
                for(const J *x : s2.open_orders(&tk, &fl)) if(get(*x, "client_order_id") == J(cid)) still = true;
                if(!still) continue;
                ticker_error(tk, e);
                continue;
            }
            if(!sent) { flat_steps[cid] = k - 1; continue; }
            append("flatten_price", merge(J{{"ticker", tk}, {"step", k}, {"final", lpf.second}, {"limit", limit}, {"previous", opt_json(cur)},
                                            {"client_order_id", cid}}, fp.record()));
            out.push_back(tk + " " + float_str(limit));
        }
        return out;
    }

    std::vector<std::string> wait_for_flatten(std::optional<double> wait_in = std::nullopt, Opt until = Opt()) {
        double wait = wait_in ? *wait_in : sf("flatten_fill_wait");
        double start = flat_now();
        double end = start + wait;
        if(until) end = std::min(end, *until);
        double waited = 0, step = 10;
        double ladder = std::max((double)(long long)sf("ext_flatten_ladder_sec"), step);
        double next_step = ladder;
        std::string fl = "flatten";
        while(true) {
            try { sync(); }
            catch(const broker::BrokerError &e) { if(e.error_class() == broker::AUTH) throw; }
            std::set<std::string> w;
            ledger::DayState sw_ = state();
            for(const J *o : sw_.open_orders(nullptr, &fl)) w.insert(py_str(o->at("ticker")));
            std::vector<std::string> working(w.begin(), w.end());
            double t = flat_now(waited);
            double elapsed = t - start;
            if(working.empty() || t >= end) return working;
            if(st("ext_flatten_reprice") && elapsed >= next_step) {
                try { flatten_ladder(elapsed); }
                catch(const broker::BrokerError &e) { if(e.error_class() == broker::AUTH) throw; }
                while(next_step <= elapsed) next_step += ladder;
            }
            double nap = std::min(step, std::max(1.0, end - t));
            io.sleep(nap);
            waited += nap;
        }
    }

    std::string flatten(const std::string &reason = "end of day") {
        return with_priority("flatten", [&] { return flatten_(reason); });
    }

    std::string flatten_(const std::string &reason) {
        try {
            reconcile_open_orders();
            try { sync(); } catch(const broker::BrokerError &e) { if(e.error_class() == broker::AUTH) throw; }   // review round 3
            {
                ledger::DayState s = state();
                std::vector<J> cancels;
                for(const J *o : s.open_orders()) if(!eq(*o, "purpose", "flatten")) cancels.push_back(*o);
                for(auto &o : cancels) {
                    // one order's cancel error (e.g. an exit that just filled: "order not found") never stops the
                    // flatten of every other ticker (review 11/20); an auth error still ends it
                    try { cancel(o, reason); }
                    catch(const broker::BrokerError &e) { if(e.error_class() == broker::AUTH) throw; }
                }
            }
            for(int i = 0; i < 5; i++) {
                try { sync(); } catch(const broker::BrokerError &e) { if(e.error_class() == broker::AUTH) throw; }
                bool left = false;
                ledger::DayState sl_ = state();
                for(const J *o : sl_.open_orders()) if(!eq(*o, "purpose", "flatten")) left = true;
                if(!left) break;
                io.sleep(2);
            }
            ledger::DayState s = state();
            // a ticker whose exit sell is still working after the cancels is not sold twice (review round 3: both could
            // fill and oversell a cash account): its exits are cancelled again, up to 20 s more; once they end it is sold.
            // One still covered at the end makes the flatten incomplete (the run exits 3, the manager runs it again and
            // alerts; review round 3 recheck: it used to stay unsold with exit 0)
            auto covered_now = [&](const ledger::DayState &st_) {
                std::set<std::string> c;
                for(const J *o : st_.open_orders())
                    if(!eq(*o, "purpose", "flatten") && eq(*o, "side", "SELL")) c.insert(py_str(get(*o, "ticker")));
                return c;
            };
            std::set<std::string> covered = covered_now(s);
            for(int round = 0; round < 10; round++) {
                bool any = false;
                for(auto &h : s.held()) if(covered.count(h.first)) any = true;
                if(!any) break;
                if(round % 5 == 0) {
                    std::vector<J> again;
                    for(const J *o : s.open_orders())
                        if(!eq(*o, "purpose", "flatten") && eq(*o, "side", "SELL") && held_of(s, py_str(get(*o, "ticker")))) again.push_back(*o);
                    for(auto &o : again) {
                        try { cancel(o, reason); }
                        catch(const broker::BrokerError &e) { if(e.error_class() == broker::AUTH) throw; }
                    }
                }
                io.sleep(2);
                try { sync(); } catch(const broker::BrokerError &e) { if(e.error_class() == broker::AUTH) throw; }
                s = state();
                covered = covered_now(s);
            }
            std::vector<std::pair<std::string, const ledger::Holding *>> to_sell;
            J skipped = J::array();
            for(auto &h : s.held()) {
                if(covered.count(h.first)) skipped.push_back(h.first);
                else to_sell.push_back(h);
            }
            if(!skipped.empty()) {
                flatten_incomplete = true;
                std::fprintf(stderr, "flatten: an exit sell is still working for %s after 20 s of cancels: not sold now (incomplete)\n", dumps_compact(skipped).c_str());
                alert("OSA " + mode + ": flatten incomplete", day + ": an exit sell is still working for " + dumps_compact(skipped) + "; the flatten runs again");
            }
            auto sw = sell_flatten(to_sell, s, reason);
            J sold = J::array();
            for(auto &x : sw.first) sold.push_back(x);
            J rec = {{"reason", reason}, {"sold", sold}};
            if(!skipped.empty()) rec["exit_still_working"] = skipped;
            append("flattened", rec);
            std::optional<double> wait;
            Opt until;
            if(reason == "end of day" && extended() && st("ext_flatten_reprice")) {
                double u = final_due(now_s()) + 30 - now_s();
                wait = (double)(long long)std::min(std::max(sf("flatten_fill_wait"), u), sf("ext_flatten_wait_max"));
                until = now_s() + (double)(long long)sf("ext_flatten_wait_max");
            }
            auto unfilled = wait_for_flatten(wait, until);
            if(reason == "end of day") carry_check("after the flatten");
            auto join = [](const std::vector<std::string> &v) { std::string s2; for(size_t i = 0; i < v.size(); i++) s2 += (i ? ", " : "") + v[i]; return s2; };
            std::string head = !sw.first.empty() ? join(sw.first) : !sw.second.empty() ? "nothing new to sell; still working: " + join(sw.second) : "nothing held";
            return "flatten (" + reason + "): " + head + (unfilled.empty() ? "" : "; not filled yet: " + join(unfilled));
        } catch(const broker::BrokerError &e) {
            return broker_error(e);
        }
    }

    std::string scheduled_flatten() {
        long long d = mtf::day_of(now_s());
        long long wd = ((d % 7) + 7 + 3) % 7;
        if(wd >= 5) return "weekend: nothing to do";
        std::string flatten_at = risk::end_times(settings)[1];
        double due = entry_discipline::naive_et(day + "T00:00:00") + risk::hhmm(flatten_at) * 60.0 - 120;
        if(now_s() < due)
            return "scheduled flatten: not yet, the flatten is at " + flatten_at + " (extended hours " + (st("extended_hours") ? "on" : "off") + ")";
        return day_end_flatten();
    }

    std::string day_end_flatten() {
        ledger::DayState s = state();
        if(s.flattened && s.held().empty() && s.open_orders().empty()) return "flattened for the day: nothing held or working";
        int mod = mtf::minute_of_day(now_s());
        if(s.flattened && mod >= 19 * 60 + 59 && extended()) {
            J snap;
            try { snap = carry_check(mod >= 20 * 60 ? "after 20:00" : "19:59"); }
            catch(const broker::BrokerError &e) { return broker_error(e); }
            if(py_truthy(snap)) return "flattened for the day; OVERNIGHT CARRY: " + carry::describe(snap);
        }
        return flatten();
    }

    // ---- the overnight carry

    J carry_check(const std::string &stage) {
        if(!st("carry_alarm")) return J();
        try { sync(); } catch(const broker::BrokerError &) {}
        ledger::DayState s = state();
        J positions;
        try { positions = b.positions(); } catch(const broker::BrokerError &) { positions = J(); }
        J refs = J::object();
        for(const auto &r : ledger.records)
            if(eq(r, "event", "flatten_price") && py_truthy(get(r, "reference"))) {
                double fl = py_truthy(get(r, "floor")) ? reg::to_float(r.at("floor"), "float") : 0.0;
                refs[py_str(r.at("ticker"))] = std::max(reg::to_float(r.at("reference"), "float"), fl);
            }
        J snap = carry::snapshot(s, positions, refs);
        // broker positions this ledger does not hold (a lost "placed" line, another book, an adoption that never
        // matched): never sold blindly (the manual / short books share the account), but named once with an alert
        // (review round 3: they were never seen at the flatten)
        if(positions.is_object()) {
            J extra = J::object();
            // long shares only (a short book's are negative), and more shares than this ledger holds counts too; each
            // ticker named once a day (review round 3 recheck: identical-set dedupe was noisy, partial mismatches missed)
            std::set<std::string> told;
            for(const auto &r : ledger.records)
                if(eq(r, "event", "unknown_broker_positions") && get(r, "positions").is_object())
                    for(auto it = r.at("positions").begin(); it != r.at("positions").end(); ++it) told.insert(it.key());
            for(auto it = positions.begin(); it != positions.end(); ++it) {
                Opt q = num(it.value());
                if(!q || *q <= 0 || told.count(it.key())) continue;
                const ledger::Holding *hh = held_of(s, it.key());
                double mine = hh ? (double)hh->shares() : 0.0;
                if(*q > mine + 1e-9) extra[it.key()] = J{{"broker", *q}, {"ledger", mine}};
            }
            if(!extra.empty()) {
                {
                    append("unknown_broker_positions", J{{"stage", stage}, {"positions", extra}});
                    alert("OSA " + mode + ": broker positions not in the ledger", day + " " + stage + ": " + dumps_compact(extra) +
                          " (not flattened by this trader: check the manual / short books and the ledger)");
                }
            }
        }
        if(!py_truthy(get(snap, "held")) && !py_truthy(get(snap, "working"))) return J();
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
            if(eq(*it, "event", "overnight_carry")) {
                if(py_eq(get(*it, "held"), get(snap, "held")) && py_eq(get(*it, "working"), get(snap, "working"))) return snap;
                break;
            }
        append("overnight_carry", merge(J{{"stage", stage}}, snap));
        carry::write(paths.mode_dir(mode), day, mode, stage, snap, io.clock().substr(0, 19));
        alert("OSA " + mode + ": overnight carry", day + " " + stage + ": " + carry::describe(snap));
        return snap;
    }

    J carry_fills_since(const J &found) {
        J out = J::object();
        const J &w = get(found, "working");
        if(!py_truthy(w)) return out;
        for(const auto &o : w) {
            J cid = get(o, "client_order_id");
            if(!py_truthy(cid)) continue;
            J d;
            try { d = b.order(py_str(cid)); if(!py_truthy(d)) d = J::object(); } catch(const broker::BrokerError &) { continue; }
            if(throttle) io.sleep(throttle);
            double a = py_truthy(get(d, "filled_qty")) ? reg::to_float(d.at("filled_qty"), "f") : 0, c = py_truthy(get(o, "filled_qty")) ? reg::to_float(o.at("filled_qty"), "f") : 0;
            long long delta = (long long)py_round(a - c, 0);
            if(delta > 0) {
                long long sign = upper(py_str(get(o, "side"))) == "SELL" ? -1 : 1;
                std::string t = py_str(o.at("ticker"));
                out[t] = (out.contains(t) ? out[t].get<long long>() : 0LL) + sign * delta;
            }
        }
        return out;
    }

    J other_books_held() {
        J out = J::object();
        try {
            std::string night = paths.night_ledger_file(mode, night_hours::evening_of(now));
            std::error_code ec;
            if(fs::exists(night, ec)) {
                ledger::DayState ns_ = ledger::fold(ledger::read_records(night));
                for(auto &h : ns_.held()) {
                    long long n = (long long)h.second->shares();
                    out[h.first] = (out.contains(h.first) ? out[h.first].get<long long>() : 0LL) + n;
                }
            }
        } catch(const std::exception &) {}
        try {
            manual::ManualPaths mp(paths.mode_dir(mode));
            std::error_code ec;
            if(fs::exists(mp.ledger_file, ec)) {
                auto book = manual::load_book(mp, io.clock);
                for(auto &st2 : book.states)
                    if(st2.ticket.side == "BUY" && st2.held() > 0) {
                        std::string t = st2.ticket.ticker;
                        out[t] = (out.contains(t) ? out[t].get<long long>() : 0LL) + st2.held();
                    }
            }
        } catch(const std::exception &) {}
        return out;
    }

    void carry_adopt() {
        std::string mdir = paths.mode_dir(mode);
        std::string prev = carry::previous_day(mdir, day);
        J found = !prev.empty() ? carry::read(mdir, prev) : J();
        if(!prev.empty() && found.is_null()) {
            found = carry::snapshot(ledger::fold(ledger::read_records(paths.ledger_file(mode, prev))), J());
            found["source"] = "ledger";
        }
        J held = py_truthy(found) && py_truthy(get(found, "held")) ? found.at("held") : J::object();
        J positions;
        bool have_pos = false;
        if(py_truthy(held)) { try { positions = b.positions(); have_pos = true; } catch(const broker::BrokerError &) {} }
        std::vector<std::string> booked;
        J marks = J::object();
        bool all_ref = true;
        for(auto it = held.begin(); it != held.end(); ++it) if(!py_truthy(get(it.value(), "reference"))) all_ref = false;
        if(py_truthy(held) && has("quote_details") && !all_ref) {
            J syms = J::array();
            for(auto it = held.begin(); it != held.end(); ++it) syms.push_back(it.key());
            J sorted = J::array();
            std::vector<std::string> v;
            for(auto &x : syms) v.push_back(py_str(x));
            std::sort(v.begin(), v.end());
            for(auto &x : v) sorted.push_back(x);
            try {
                J q = b.call("quote_details", J{{"symbols", sorted}});
                if(py_truthy(q)) for(auto it = q.begin(); it != q.end(); ++it) marks[it.key()] = get(it.value(), "prev_close");
            } catch(const broker::BrokerError &) {}
        }
        J moved = carry_fills_since(py_truthy(found) ? found : J::object());
        J others = py_truthy(held) ? other_books_held() : J::object();
        std::vector<std::string> keys;
        for(auto it = held.begin(); it != held.end(); ++it) keys.push_back(it.key());
        std::sort(keys.begin(), keys.end());
        for(auto &t : keys) {
            const J &h = held.at(t);
            long long mv = moved.contains(t) ? moved[t].get<long long>() : 0;
            long long shares = (py_truthy(get(h, "shares")) ? (long long)reg::to_float(h.at("shares"), "s") : 0) + mv;
            std::vector<std::string> why;
            if(mv) why.push_back(fmt_plus_d(mv) + " filled after the carry check");
            if(have_pos && !positions.is_null()) {
                long long oth = others.contains(t) ? others[t].get<long long>() : 0;
                J pv = get(positions, t);
                long long mine = (py_truthy(pv) ? (long long)reg::to_float(pv, "p") : 0) - oth;
                if(oth) why.push_back(std::to_string(oth) + " held by other books");
                shares = std::min(shares, mine);
            }
            if(shares <= 0) continue;
            J mark = py_truthy(get(h, "reference")) ? h.at("reference") : py_truthy(get(marks, t)) ? marks.at(t) : get(h, "avg_cost");
            std::string note;
            for(size_t i = 0; i < why.size(); i++) note += (i ? "; " : "") + why[i];
            append("adopted_carry", J{{"ticker", t}, {"shares", shares}, {"avg_cost", get(h, "avg_cost")}, {"mark", mark}, {"from_day", prev},
                                      {"source", found.contains("source") ? found.at("source") : J("carry file")}, {"note", note}});
            booked.push_back(t + " " + std::to_string(shares));
        }
        J bk = J::array();
        for(auto &x : booked) bk.push_back(x);
        J prefix = !prev.empty() && !booked.empty() ? J(prefix_of(prev)) : J();
        append("carry_checked", J{{"from_day", prev.empty() ? J() : J(prev)}, {"adopted", bk}, {"prefix", prefix}});
        if(!booked.empty()) {
            std::string list;
            for(size_t i = 0; i < booked.size(); i++) list += (i ? ", " : "") + booked[i];
            alert("OSA " + mode + ": adopted the overnight carry", day + ": adopted " + list + " from " + prev + "; flattening in the pre-market");
            reconcile_open_orders();
        }
    }
    static std::string fmt_plus_d(long long v) { return (v >= 0 ? "+" : "") + std::to_string(v); }

    std::string carry_pass() {
        if(!st("carry_adopt") || phase.empty() || mode == "live") return "";
        bool checked = false;
        for(const auto &r : ledger.records) if(eq(r, "event", "carry_checked")) { checked = true; break; }
        if(!checked) carry_adopt();
        std::set<std::string> adopted;
        for(const auto &r : ledger.records) if(eq(r, "event", "adopted_carry")) adopted.insert(py_str(r.at("ticker")));
        if(adopted.empty()) return "";
        sync();
        {
            ledger::DayState s = state();
            auto prefixes = carry::old_prefixes(ledger.records);
            std::vector<J> old;
            for(const J *o : s.open_orders()) {
                std::string cid = py_str(o->at("client_order_id"));
                for(auto &p : prefixes) if(cid.rfind(p, 0) == 0) { old.push_back(*o); break; }
            }
            for(auto &o : old) cancel(o, "overnight carry: the old day's order");
        }
        ledger::DayState s = state();
        std::vector<std::pair<std::string, const ledger::Holding *>> held;
        for(auto &h : s.held()) if(adopted.count(h.first)) held.push_back(h);
        if(held.empty()) return "";
        return with_priority("flatten", [&]() -> std::string {
            ledger::DayState s2 = state();
            std::vector<std::string> working;
            std::string fl = "flatten";
            for(auto &h : held) if(!s2.open_orders(&h.first, &fl).empty()) working.push_back(h.first);
            if(!working.empty()) { flatten_ladder(0, true); return ""; }
            std::vector<std::pair<std::string, const ledger::Holding *>> held2;
            for(auto &h : s2.held()) if(adopted.count(h.first)) held2.push_back(h);
            auto sw = sell_flatten(held2, s2, "overnight carry", true);
            J sold = J::array();
            for(auto &x : sw.first) sold.push_back(x);
            append("carry_flatten", J{{"sold", sold}});
            auto unfilled = wait_for_flatten(sf("carry_flatten_wait"), now_s() + 200);
            auto join = [](const std::vector<std::string> &v) { std::string r; for(size_t i = 0; i < v.size(); i++) r += (i ? ", " : "") + v[i]; return r; };
            return "overnight carry: flatten " + (sw.first.empty() ? std::string("nothing placed") : join(sw.first)) +
                   (unfilled.empty() ? "" : "; not filled yet: " + join(unfilled));
        });
    }

    // ---- the toxic loss exit (toxicity_mode 'info')

    std::vector<std::string> tox_flags_of(const std::string &ticker, Opt last = Opt(), bool check = true) {
        std::vector<std::string> out;
        auto add = [&](const std::string &x) { if(!x.empty() && std::find(out.begin(), out.end(), x) == out.end()) out.push_back(x); };
        J thj = attr_or(settings, "toxicity_threshold", J(60));
        double thr = py_truthy(thj) ? reg::to_float(thj, "float") : 60.0;
        bool checked = false;
        for(const auto &r : ledger.records) {
            if(get(r, "ticker") != J(ticker)) continue;
            const J &ev = get(r, "event");
            if(ev == J("toxicity_shadow")) {
                if(py_truthy(get(r, "flags"))) for(const auto &f : r.at("flags")) add(py_str(f));
                if(!py_truthy(get(r, "flags"))) {
                    std::string rs = py_truthy(get(r, "reason")) ? py_str(r.at("reason")) : "";
                    rs = news_gate::cp_slice(rs, 15, 1 << 30);
                    add(rs.substr(0, rs.find(" (")));
                }
            } else if(ev == J("entry_levels") || ev == J("session_only") || ev == J("toxicity_checked")) {
                checked = checked || ev == J("toxicity_checked");
                if(py_truthy(get(r, "session_only")) || (ev == J("session_only") && py_truthy(get(r, "reason")))) add("session_only");
                if(py_truthy(get(r, "flags"))) for(const auto &f : r.at("flags")) add(py_str(f));
                const J &tx = get(r, "toxicity");
                if(!tx.is_null() && tx != J("")) {
                    try { if(reg::to_float(tx, "float") >= thr) add("toxicity " + py_str(tx)); } catch(const std::exception &) {}
                }
            }
        }
        J info = get(pre_info, pyjson::py_upper(ticker));
        if(info.is_object()) {
            if(py_truthy(get(info, "hard_flags"))) for(const auto &f : info.at("hard_flags")) add(py_str(f));
            if(py_truthy(get(info, "session_only"))) add("session_only");
        }
        if(check && out.empty() && !checked && mode != "live") {
            std::pair<std::string, J> r;
            try { r = tox_step1(ticker, J{{"Ticker", ticker}, {"Price", opt_json(last)}}); } catch(const std::exception &) { r = {"", J::object()}; }
            J inf = py_truthy(r.second) ? r.second : J::object();
            J flags = J::array();
            if(py_truthy(get(inf, "hard_flags"))) for(const auto &f : inf.at("hard_flags")) flags.push_back(py_str(f));
            if(py_truthy(get(inf, "session_only"))) flags.push_back("session_only");
            if(!r.first.empty() && flags.empty()) for(auto &f : flags_in(r.first)) flags.push_back(f);
            append("toxicity_checked", J{{"ticker", ticker}, {"session", phase_j()}, {"flags", flags}, {"reason", r.first}, {"toxicity", get(inf, "toxicity")}});
            for(const auto &f : flags) add(py_str(f));
        }
        return out;
    }

    std::string toxic_loss_due(const std::string &ticker, const ledger::Holding *h, Opt last, const std::string &at) {
        if(mode == "live" || !h || !h->shares() || !last || !h->avg_cost() || *last >= h->avg_cost()) return "";
        auto flags = tox_flags_of(ticker, last, at != "flatten");
        if(flags.empty()) return "";
        double pnl = py_round((*last - h->avg_cost()) * double(h->shares()), 2);
        std::string fl;
        for(size_t i = 0; i < flags.size(); i++) fl += (i ? ", " : "") + flags[i];
        std::string why = "toxic_loss_exit: " + fl + " at a loss (last " + fmt("%.4g", *last) + " under the entry " + fmt("%.4g", h->avg_cost()) + ", " +
                          fmt("%+.2f", pnl) + "): sold at the " + (phase.empty() ? std::string("session") : phase) + " end, never carried";
        bool seen = false;
        for(const auto &r : ledger.records) if(eq(r, "event", "toxic_loss_exit") && get(r, "ticker") == J(ticker) && get(r, "session") == phase_j()) { seen = true; break; }
        if(!seen) {
            J fj = J::array();
            for(auto &f : flags) fj.push_back(f);
            append("toxic_loss_exit", J{{"ticker", ticker}, {"session", phase_j()}, {"at", at}, {"flags", fj}, {"pnl", pnl}, {"shares", (long long)h->shares()},
                                        {"avg_cost", h->avg_cost()}, {"last", *last}, {"reason", why}});
        }
        return why;
    }
