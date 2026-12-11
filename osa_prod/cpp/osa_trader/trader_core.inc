// trader_core.inc (inside class Trader, trader.h): the plan, the levels, the order sync and reconcile, the broker
// calls with the order guard, the per-ticker broker errors, the kill switch trip and the cash view.

    // ---- the plan

    std::string plan_path() const {
        if(!(session_plans && st("extended_hours") && !phase.empty())) return plan_file;
        std::string p = session_plan_file(phase);
        std::error_code ec;
        if(phase == "regular" && !fs::exists(p, ec)) return plan_file;
        return p;
    }
    // storage.full_path: the list's full copy (var/internal/<same path>) when it exists, else the public file
    std::string full_path(const std::string &pub) const {
        fs::path rel = fs::path(pub).lexically_relative(paths.data_dir);
        std::string twin = (fs::path(var_paths::tree("internal", paths.data_dir)) / rel).string();
        std::error_code ec;
        return fs::exists(twin, ec) ? twin : pub;
    }
    std::string session_plan_file(const std::string &ph) const {
        return full_path((fs::path(paths.data_dir) / "screeners" / "sip" / "reports" / ("sip_daytrade_top10_" + ph + ".csv")).string());
    }

    static std::string row_day(const J &rows) { return news_gate::cp_slice(py_str(rows[0].contains("Session_Day") ? rows[0].at("Session_Day") : J("")), 0, 10); }

    J session_rows() const {
        std::string path = plan_path();
        J rows = read_plan(path);
        if(!rows.empty() && phase == "regular" && path != plan_file && row_day(rows) != day) {
            J blended = read_plan(plan_file);
            if(!blended.empty() && row_day(blended) == day) {
                const J &sp = get(blended[0], "Session_Phase");
                if((py_truthy(sp) ? py_str(sp) : "regular") == "regular") return blended;
            }
        }
        if(rows.empty()) return J::array();
        if(row_day(rows) != day) return J::array();
        const J &sp = get(rows[0], "Session_Phase");
        std::string ph = py_truthy(sp) ? py_str(sp) : "";
        if((phase == "pre" || phase == "post") && ph != phase) return J::array();
        return rows;
    }

    // An ai_trader core trades only its agent's own trade plan (agent::own_trade_rows): the list rows are the base of
    // its tickers' rows, never traded on their own. A bad trade plan never stops a cycle: no own trades then.
    J own_trade_rows(const J &rows) const {
        try { return agent::own_trade_rows(agent_cfg.root, now, agent_cfg.cfg, phase, rows); }
        catch(const std::exception &e) {
            agent::warn(std::string("agent trade plan unreadable: ") + e.what());
            return J::array();
        }
    }

    J todays_plan() const {
        J rows = session_rows();
        if(agent_cfg.own) return own_trade_rows(rows);      // agent off or killed: no rows
        J untilj = attr_or(settings, "pre_list_carry_until", J(""));
        std::string until = py_truthy(untilj) ? py_str(untilj) : "";
        bool bridge = risk::bridge_open(settings, phase, now) && session_plans;
        bool past = false;
        if(!until.empty()) {
            size_t c = until.find(':');
            int h = std::stoi(until.substr(0, c)), m = std::stoi(until.substr(c + 1));
            past = risk::now_secs_of_day(now) >= h * 3600 + m * 60;
        }
        if(!bridge && (until.empty() || phase != "regular" || !session_plans || past)) return rows;
        J pre = read_plan(session_plan_file("pre"));
        if(pre.empty() || row_day(pre) != day) return rows;
        if(bridge) {
            std::set<std::string> mine;
            for(const auto &r : pre) mine.insert(py_str(get(r, "Ticker")));
            J keep = J::array();
            for(const auto &r : rows) if(!mine.count(py_str(get(r, "Ticker")))) keep.push_back(r);
            rows = keep;
        }
        std::set<std::string> have;
        for(const auto &r : rows) have.insert(py_str(get(r, "Ticker")));
        for(const auto &r : pre) {
            if(!py_truthy(get(r, "Ticker")) || have.count(py_str(r.at("Ticker")))) continue;
            J x = r;
            x["Carried_From"] = "pre";
            rows.push_back(x);
        }
        return rows;
    }

    // _levels: the plan levels recorded when the position was entered (else when its entry mode was chosen, else today's row)
    J levels(const std::string &ticker, const J &rows) const {
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
            if(eq(*it, "event", "entry_levels") && get(*it, "ticker") == J(ticker) && py_truthy(get(*it, "levels"))) return it->at("levels");
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
            if(eq(*it, "event", "entry_mode") && get(*it, "ticker") == J(ticker) && py_truthy(get(*it, "levels"))) return it->at("levels");
        J out = J::object();
        J row = rows.contains(ticker) ? rows.at(ticker) : J::object();
        for(const auto &k : LEVEL_KEYS()) out[k] = get(row, k);
        return out;
    }

    // ---- ledger lines with keyword data (Python's append(event, **data))

    void append(const std::string &event, const J &data) { ledger.append(event, data); }
    static J merge(J a, const J &b) { for(auto it = b.begin(); it != b.end(); ++it) a[it.key()] = it.value(); return a; }

    // ---- the order sync

    J status_line(const J &o, const J &d) {
        J line = J{{"client_order_id", o.at("client_order_id")}, {"ticker", o.at("ticker")}};
        for(auto it = d.begin(); it != d.end(); ++it) {
            if(it.key() == "client_order_id" || it.key() == "ticker") throw RuleError("TypeError: multiple values for keyword argument '" + it.key() + "'");
            line[it.key()] = it.value();
        }
        line = merge(line, slot_tag(py_str(o.at("ticker"))));
        return merge(line, exit_narrative(o, d));
    }

    void sync() {
        ledger::DayState s = state();
        auto open = s.open_orders();
        std::vector<J> orders;
        for(const J *o : open) orders.push_back(*o);
        J working;
        bool have_working = false;
        if(!orders.empty() && has("open_order_map")) {
            try { working = b.call("open_order_map", J::object()); have_working = true; }
            catch(const broker::BrokerError &) {}
        }
        for(const auto &o : orders) {
            std::string cid = py_str(o.at("client_order_id"));
            J d = have_working && working.is_object() && working.contains(cid) ? working.at(cid) : J();
            if(d.is_null()) {
                // one order's lookup error (a 429, a 5xx) never stops the sync of the others, nor the flatten after it
                // (review round 3); an auth error still ends the run
                try { d = b.order(cid); }
                catch(const broker::BrokerError &e) {
                    if(e.error_class() == broker::AUTH) throw;
                    if(e.error_class() == broker::INFRA) infra_seen = true;
                    continue;
                }
                if(throttle) io.sleep(throttle);
            }
            if(!py_truthy(d)) continue;
            const J &dq = get(d, "filled_qty"), &oq = get(o, "filled_qty");
            J a = py_truthy(dq) ? dq : J(0), c = py_truthy(oq) ? oq : J(0);
            if(!py_eq(get(d, "status"), get(o, "status")) || !py_eq(a, c)) {
                append("status", status_line(o, d));
                if(!py_eq(a, c) && has("invalidate_cache")) b.call("invalidate_cache", J::object());
            }
        }
    }

    // ---- a failover: the working orders the ledger lacks

    std::optional<std::pair<planner::OrderIntent, long long>> intent_from_open_order(const std::string &cid, const J &d, const std::string &prefix,
                                                                                     bool day_only = false) const {
        static const std::regex buy_leg(R"(^b\d+$)"), sell_leg(R"(^([a-z]+\d*)v(\d+)([ts]?)$)"), day_sell(R"(^(fl|xs|ps|pt|x\d+)$)");
        std::string symbol = pyjson::py_upper(py_truthy(get(d, "symbol")) ? py_str(get(d, "symbol")) : "");
        std::string clean;
        for(char c : symbol) if((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) clean += c;
        std::string side = upper(py_truthy(get(d, "side")) ? py_str(get(d, "side")) : "");
        std::string otype = upper(py_truthy(get(d, "order_type")) ? py_str(get(d, "order_type")) : "");
        const J &qty = get(d, "quantity");
        if(clean.empty() || cid.rfind(prefix + clean, 0) != 0 || !py_truthy(qty) || !(otype == "LIMIT" || otype == "STOP_LOSS" || otype == "MARKET"))
            return std::nullopt;
        std::string suffix = cid.substr((prefix + clean).size());
        const J &sj = get(d, "session");
        std::string session = (sj == J("CORE") || sj == J("ALL")) ? py_str(sj) : (phase == "regular" ? "CORE" : "ALL");
        planner::OrderIntent i;
        i.ticker = symbol;
        i.order_type = otype;
        i.quantity = (long long)fnum(qty, "quantity");
        i.client_order_id = cid;
        i.limit_price = num(get(d, "limit_price"));
        i.stop_price = num(get(d, "stop_price"));
        i.session = session;
        std::smatch m;
        if(side == "BUY" && std::regex_match(suffix, buy_leg)) {
            i.leg = suffix; i.side = "BUY"; i.purpose = "entry";
            return std::make_pair(i, 1LL);
        }
        if(side != "SELL" || !std::regex_match(suffix, m, sell_leg)) return std::nullopt;
        std::string name = m[1].str(), tail = m[3].str();
        long long version = std::stoll(m[2].str());
        if(day_only && !std::regex_match(name, day_sell)) return std::nullopt;
        i.leg = name + tail;
        i.side = "SELL";
        i.purpose = name == "fl" ? "flatten" : "exit";
        if(!tail.empty() && upper(py_truthy(get(d, "combo_type")) ? py_str(get(d, "combo_type")) : "") == "OCO") {
            i.combo_type = "OCO";
            i.combo_id = planner::client_order_id(day, symbol, name + "v" + std::to_string(version));
        }
        return std::make_pair(i, version);
    }

    std::string prefix_of(const std::string &d) const { return "osa" + d.substr(2, 2) + d.substr(5, 2) + d.substr(8, 2); }

    std::vector<std::string> adopt_filled_buys(const std::string &ticker, const std::string &prefix, const ledger::DayState &s) {
        std::string clean;
        for(char c : pyjson::py_upper(ticker)) if((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) clean += c;
        std::vector<std::string> out;
        for(int n = 1; n < 5; n++) {
            std::string cid = prefix + clean + "b" + std::to_string(n);
            if(s.orders.find(cid)) continue;
            J d;
            try { d = b.order(cid); } catch(const broker::BrokerError &) { continue; }
            if(throttle) io.sleep(throttle);
            long long qty = py_truthy(d) && py_truthy(get(d, "filled_qty")) ? (long long)fnum(d.at("filled_qty"), "q") : 0;
            if(!qty) continue;
            planner::OrderIntent i;
            i.ticker = ticker; i.leg = "b" + std::to_string(n); i.side = "BUY"; i.order_type = "LIMIT"; i.quantity = qty; i.client_order_id = cid;
            i.limit_price = num(get(d, "filled_price"));
            i.purpose = "entry";
            i.session = phase == "regular" ? "CORE" : "ALL";
            append("placed", merge(J{{"intent", i.record()}, {"order_id", get(d, "order_id")}, {"combo_order_id", nullptr}, {"version", 1},
                                     {"adopted", true}}, slot_tag(ticker)));
            out.push_back(ticker + " b" + std::to_string(n));
        }
        if(!out.empty()) sync();
        return out;
    }

    // place_unknown (a place that timed out or failed on the network / 5xx): each intent the ledger does not have is
    // asked of the broker once a pass; found (working or filled) -> adopted as placed and synced; not found -> resolved
    std::vector<std::string> adopt_unknown_places() {
        std::vector<std::string> out;
        std::set<std::string> resolved;
        std::vector<J> pending;
        for(const auto &r : ledger.records) {
            if(eq(r, "event", "place_unknown_resolved")) resolved.insert(py_str(get(r, "client_order_id")));
            if(eq(r, "event", "place_unknown") && get(r, "intents").is_array())
                for(const auto &i : r.at("intents")) {
                    J x = i;
                    x["__version"] = get(r, "version").is_number() ? get(r, "version") : J(1);
                    x["__at"] = get(r, "time");
                    pending.push_back(x);
                }
        }
        if(pending.empty()) return out;
        ledger::DayState s = state();
        bool any = false;
        for(J i : pending) {
            J ver = i.contains("__version") ? i["__version"] : J(1);   // the version the place used (recheck 11/20)
            // "not found" is final only 15 min after the failed place: the broker may not show it yet (review 11/20)
            double age = 1e9;
            if(i.contains("__at") && i["__at"].is_string() && !i["__at"].get<std::string>().empty())
                age = entry_discipline::naive_et(io.clock().substr(0, 19)) - entry_discipline::naive_et(i["__at"].get<std::string>().substr(0, 19));
            bool young = age < 900;
            i.erase("__version");
            i.erase("__at");
            std::string cid = py_str(get(i, "client_order_id"));
            if(cid.empty() || resolved.count(cid)) continue;
            resolved.insert(cid);
            if(s.orders.find(cid)) { append("place_unknown_resolved", J{{"client_order_id", cid}, {"found", true}, {"how", "already in the ledger"}}); continue; }
            J d;
            try { d = b.order(cid); }
            catch(const broker::BrokerError &e) {
                if(e.error_class() == broker::INFRA || e.error_class() == broker::RATE || e.error_class() == "bridge" || young) { resolved.erase(cid); continue; }   // ask again next pass
                append("place_unknown_resolved", J{{"client_order_id", cid}, {"found", false}, {"how", std::string(e.what()).substr(0, 120)}});
                continue;
            }
            if(throttle) io.sleep(throttle);
            if(!py_truthy(d) || !py_truthy(get(d, "order_id"))) {
                if(young) { resolved.erase(cid); continue; }
                append("place_unknown_resolved", J{{"client_order_id", cid}, {"found", false}, {"how", "the broker has no such order"}});
                continue;
            }
            append("placed", J{{"intent", i}, {"order_id", get(d, "order_id")}, {"combo_order_id", get(d, "combo_order_id")}, {"version", ver}, {"adopted", true}});
            append("place_unknown_resolved", J{{"client_order_id", cid}, {"found", true}, {"how", "adopted after a failed place"}});
            out.push_back(py_str(get(i, "ticker")) + " " + cid);
            any = true;
        }
        if(any) sync();
        return out;
    }

    std::vector<std::string> reconcile_open_orders() {
        const char *off = std::getenv("OSA_RECONCILE");
        if(off && std::string(off) == "off") return {};
        // a broker error here never ends the caller (a flatten goes on to its sells; recheck 11/20)
        try { adopt_unknown_places(); } catch(const broker::BrokerError &) {}
        if(!has("open_order_details")) return {};
        J working;
        try { working = b.call("open_order_details", J::object()); } catch(const broker::BrokerError &) { return {}; }
        std::string prefix = prefix_of(day);
        auto old = carry::old_prefixes(ledger.records);
        std::vector<std::string> prefixes{prefix};
        prefixes.insert(prefixes.end(), old.begin(), old.end());
        ledger::DayState s = state();
        std::set<std::string> reported;
        for(const auto &r : ledger.records) if(eq(r, "event", "unknown_order")) reported.insert(py_str(get(r, "client_order_id")));
        std::vector<std::string> adopted;
        std::map<std::string, J> missing;
        if(working.is_object())
            for(auto it = working.begin(); it != working.end(); ++it) {
                bool mine = false;
                for(auto &p : prefixes) if(it.key().rfind(p, 0) == 0) mine = true;
                if(mine && !s.orders.find(it.key()) && ledger::open_status(py_str(get(it.value(), "status")))) missing[it.key()] = it.value();
            }
        std::set<std::string> sells;
        for(auto &kv : missing)
            if(upper(py_truthy(get(kv.second, "side")) ? py_str(get(kv.second, "side")) : "") == "SELL")
                sells.insert(pyjson::py_upper(py_truthy(get(kv.second, "symbol")) ? py_str(get(kv.second, "symbol")) : ""));
        auto held = s.held();
        auto is_held = [&](const std::string &t) { for(auto &h : held) if(h.first == t) return true; return false; };
        for(const auto &t : sells)
            if(!t.empty() && !is_held(t)) { auto a = adopt_filled_buys(t, prefix, s); adopted.insert(adopted.end(), a.begin(), a.end()); }
        s = state();
        held = s.held();
        for(auto &kv : missing) {
            const std::string &cid = kv.first;
            std::string used = prefix;
            for(auto &p : prefixes) if(cid.rfind(p, 0) == 0) { used = p; break; }
            auto intent = intent_from_open_order(cid, kv.second, used, used != prefix);
            if(intent && intent->first.side == "SELL" && !is_held(intent->first.ticker)) intent.reset();
            if(!intent) {
                if(!reported.count(cid)) {
                    J line = J{{"client_order_id", cid}};
                    for(const char *k : {"symbol", "side", "order_type", "quantity", "limit_price", "stop_price", "status"}) line[k] = get(kv.second, k);
                    append("unknown_order", line);
                }
                continue;
            }
            append("placed", merge(J{{"intent", intent->first.record()}, {"order_id", get(kv.second, "order_id")}, {"combo_order_id", nullptr},
                                     {"version", intent->second}, {"adopted", true}}, slot_tag(intent->first.ticker)));
            adopted.push_back(intent->first.ticker + " " + intent->first.leg);
        }
        if(!adopted.empty() && has("invalidate_cache")) b.call("invalidate_cache", J::object());
        return adopted;
    }

    // ---- the order guard and the broker calls

    void guard_refuse(const std::string &action, const std::string &ticker, const std::string &why, bool trip_) {
        append("order_guard", J{{"ticker", ticker}, {"action", action}, {"reason", why}, {"trip", trip_}});
        if(trip_ && !kill->tripped()) trip("order guard: " + why, false, kill::ORDER_CAP);
    }

    // a BrokerError carrying the order it was about (Python sets error.order / error.intents / error.version)
    struct OrderError : broker::BrokerError {
        J order;
        std::vector<planner::OrderIntent> intents;
        long long version = 1;
        OrderError(const broker::BrokerError &e, J o) : broker::BrokerError(e), order(std::move(o)) {}
    };

    bool replace(const J &order, const J &change) {
        std::string why = order_rate.admit("replace", 1, protective(order));
        if(!why.empty()) { guard_refuse("replace", order.contains("ticker") ? py_str(order.at("ticker")) : "", why, true); return false; }
        try {
            b.replace(py_str(order.at("client_order_id")), get(change, "quantity"), get(change, "limit_price"), get(change, "stop_price"));
        } catch(const broker::BrokerError &e) {
            J info = order_info(order, "replace");
            info["price"] = change.contains("limit_price") ? change.at("limit_price") : change.contains("stop_price") ? change.at("stop_price") : order_price(order);
            throw OrderError(e, info);
        }
        append("replaced", merge(J{{"client_order_id", order.at("client_order_id")}, {"ticker", order.at("ticker")}}, change));
        return true;
    }

    void cancel(const J &order, const std::string &reason) {
        std::string why = order_rate.admit("cancel", 1, true);
        if(!why.empty()) { guard_refuse("cancel", order.contains("ticker") ? py_str(order.at("ticker")) : "", why, true); return; }
        J res;
        std::string cid = py_str(order.at("client_order_id"));
        try { res = b.cancel(cid); } catch(const broker::BrokerError &e) { throw OrderError(e, order_info(order, "cancel")); }
        J final = (res.is_object() && py_truthy(get(res, "cancel_refused"))) ? get(res, "final") : J();
        if(py_truthy(final)) {
            append("cancel_not_needed", J{{"client_order_id", cid}, {"ticker", order.at("ticker")}, {"reason", reason}, {"status", get(final, "status")},
                                          {"code", CANCEL_REFUSED_CODE}});
            if(!py_eq(get(final, "status"), get(order, "status"))) append("status", status_line(order, final));
            return;
        }
        append("cancel_requested", J{{"client_order_id", cid}, {"ticker", order.at("ticker")}, {"reason", reason}});
        if(throttle) io.sleep(throttle);
        J d = b.order(cid);
        if(py_truthy(d) && !py_eq(get(d, "status"), get(order, "status"))) append("status", status_line(order, d));
    }

    // ---- broker errors, per ticker, by class

    template <class F> bool guard(const std::string &ticker, F &&fn) {
        try { fn(); return true; }
        catch(const broker::BrokerError &e) { ticker_error(ticker, e); return false; }
        catch(const LedgerWriteError &) { throw; }
        catch(const std::exception &e) {       // any other error stays with this ticker: the next tickers' exits still run (review round 3)
            std::fprintf(stderr, "%s: ERROR (not a broker error, this ticker skipped this pass): %s\n", ticker.c_str(), e.what());
            return false;
        }
    }

    static J error_order(const broker::BrokerError &e) {
        const OrderError *oe = dynamic_cast<const OrderError *>(&e);
        return oe ? oe->order : J::object();
    }

    void ticker_error(const std::string &ticker, const broker::BrokerError &e) {
        std::string kind = e.error_class();
        if(kind == broker::AUTH) throw e;
        if(kind == broker::REJECT) { rejected(ticker, e); return; }
        if(kind == broker::RATE) { rate_limited(e, ticker); return; }
        append("error", J{{"ticker", ticker}, {"message", e.what()}, {"status", e.status}, {"code", e.code}, {"error_class", broker::INFRA},
                          {"counts", !infra_seen}});
        infra_seen = true;
    }

    void rate_limited(const broker::BrokerError &e, const std::string &ticker = "", const std::string &source = "") {
        if(e.code == "RATE_BUDGET") return;
        J line = J{{"message", e.what()}, {"status", e.status}, {"code", e.code}, {"error_class", broker::RATE}, {"counts", false}};
        if(!ticker.empty()) line["ticker"] = ticker;
        if(!source.empty()) line["source"] = source;
        append("error", line);
        double t = risk::now_secs_of_day(now) - RATE_WARN_MINUTES * 60;
        long long d = agbrf::day_of(day);
        if(t < 0) { d -= 1; t += 86400; }
        char b2[32];
        std::snprintf(b2, sizeof b2, "T%02d:%02d:%02d", int(t) / 3600, int(t) / 60 % 60, int(t) % 60);
        std::string since = civil_date(d) + b2;
        std::vector<const J *> rates;
        bool warned = false;
        for(const auto &r : ledger.records) {
            std::string tm = py_truthy(get(r, "time")) ? py_str(r.at("time")) : "";
            if(tm < since) continue;
            if(eq(r, "event", "error") && eq(r, "error_class", broker::RATE)) rates.push_back(&r);
            if(eq(r, "event", "rate_warning")) warned = true;
        }
        if((long long)rates.size() >= RATE_WARN_COUNT && !warned)
            append("rate_warning", J{{"count", (long long)rates.size()}, {"minutes", RATE_WARN_MINUTES}, {"first", rates[0]->at("time")}});
    }

    void rejected(const std::string &ticker, const broker::BrokerError &e) {
        J o = error_order(e);
        std::string session = phase.empty() ? "closed" : phase;
        bool through = stop_through(e);
        J line = J{{"ticker", ticker}, {"side", get(o, "side")}, {"order_type", get(o, "order_type")}, {"price", get(o, "price")},
                   {"purpose", get(o, "purpose")}, {"leg", get(o, "leg")}, {"action", get(o, "action")}, {"session", session},
                   {"code", e.code}, {"status", e.status}, {"message", e.what()}};
        if(through) { line["counts"] = false; line["stop_through"] = true; }
        append("reject", line);
        ledger::DayState s = state();
        long long count = (long long)ledger::ticker_rejects(s, ticker, phase).size();
        if(count >= (long long)sf("ticker_reject_lockout") && !risk::locked_out(s, ticker, phase)) {
            append("lockout", J{{"ticker", ticker}, {"session", session}, {"rejects", count}});
            std::string entry = "entry";
            for(const J *w : s.open_orders(&ticker, &entry)) { J wo = *w; guard(ticker, [&] { cancel(wo, "ticker locked out"); }); }
        }
        std::string storm = risk::reject_storm(state(), now, settings);
        if(!storm.empty() && !kill->tripped()) trip(storm, false, "reject_storm");
        s = state();
        const J *fb = s.fallbacks.find(ticker);
        bool held = false;
        for(auto &h : s.held()) if(h.first == ticker) held = true;
        if(eq(o, "purpose", "exit") && eq(o, "action", "place") && !through && duplicate(e) && held) { exit_duplicate(ticker, e, session); return; }
        if(eq(o, "purpose", "exit") && eq(o, "leg", "pt")) return;
        bool fb_same = fb && fb->is_array() && !fb->empty() && (*fb)[0] == J(session);
        if(eq(o, "purpose", "exit") && eq(o, "action", "place") && !eq(o, "leg", "xs") && (through || !fb_same) && held) {
            J last = get(prices, ticker);
            append("exit_fallback", J{{"ticker", ticker}, {"session", session}, {"refused_price", get(o, "price")}, {"last", last}});
            if(py_truthy(last)) {
                std::string exit = "exit";
                std::vector<J> exits;
                for(const J *x : s.open_orders(&ticker, &exit)) exits.push_back(*x);
                double l = fnum(last, "last");
                guard(ticker, [&] { stop_out(ticker, exits, l, "exit refused: marketable sell"); });
            }
        }
    }

    std::string broker_error(const broker::BrokerError &e) {
        std::string kind = e.error_class();
        if(kind == broker::RATE) { rate_limited(e); return std::string("broker busy (rate limited): ") + e.what(); }
        append("error", J{{"message", e.what()}, {"status", e.status}, {"code", e.code}, {"error_class", kind},
                          {"counts", kind != broker::REJECT && !infra_seen}});
        infra_seen = infra_seen || kind != broker::REJECT;
        ledger::DayState s = state();
        if(kill->tripped()) {
        } else if(kind == broker::AUTH) {
            trip(std::string("authentication failed: ") + e.what(), false, "auth");
        } else if(kind == broker::INFRA && s.error_streak >= (long long)sf("max_api_errors")) {
            trip(std::to_string(s.error_streak) + " broker errors in a row", false, "infra");
        }
        return std::string("broker error: ") + e.what();
    }

    // Trip the kill switch: no new buys; cancel working entries; with flatten, exit everything
    std::string trip(const std::string &reason, bool do_flatten = false, const std::string &category = kill::MANUAL) {
        std::string reset_at = kill::auto_reset_at(category, mode, now);
        kill->trip(reason, now, category, reset_at);
        append("kill", J{{"reason", reason}, {"category", category}, {"auto_reset_at", reset_at.empty() ? J() : J(reset_at.substr(0, 19))}});
        if(do_flatten) return flatten("kill: " + reason);
        try {
            std::string entry = "entry";
            ledger::DayState s = state();
            std::vector<J> entries;
            for(const J *o : s.open_orders(nullptr, &entry)) entries.push_back(*o);
            for(const auto &o : entries) cancel(o, "kill switch");
        } catch(const broker::BrokerError &e) {
            append("error", J{{"message", e.what()}, {"status", e.status}, {"code", e.code}});
            return "kill switch tripped: " + reason + "; cancelling entries failed: " + e.what();
        }
        return "kill switch tripped: " + reason;
    }

    // ---- cash

    J cash_view(const ledger::DayState &s, J broker_cash = J()) {
        if(broker_cash.is_null()) {
            try { broker_cash = b.cash_balances(); } catch(const broker::BrokerError &) { broker_cash = J::object(); }
        }
        J settled = get(broker_cash, "settled");
        auto r2 = [](const J &v) { return v.is_null() ? J() : J(py_round(fnum(v, "v"), 2)); };
        Opt sc = settled.is_null() ? Opt() : Opt(fnum(settled, "settled"));
        return J{{"settled", r2(settled)}, {"unsettled", r2(get(broker_cash, "unsettled"))}, {"cash_balance", r2(get(broker_cash, "cash_balance"))},
                 {"start_settled", r2(s.start_cash)}, {"bought_today", round_j(s.bought_cost_j(), 2)},
                 {"working_buys", round_j(s.working_buy_cost_j(), 2)}, {"sold_today", round_j(s.sold_proceeds_j(), 2)},
                 {"spendable", py_round(risk::spendable_cash(s, sc), 2)}};
    }

    // round(x, n) keeping an int an int
    static J round_j(const J &v, int n) { return v.is_number_integer() ? v : J(py_round(fnum(v, "v"), n)); }

    J track_cash() {
        J view = cash_view(state());
        const J *last = nullptr;
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it) if(eq(*it, "event", "cash")) { last = &*it; break; }
        bool same = last != nullptr;
        if(same) for(auto it = view.begin(); it != view.end(); ++it) if(!py_eq(get(*last, it.key()), it.value())) { same = false; break; }
        if(!same) append("cash", view);
        return view;
    }

    J settled_cash() {
        try { return b.settled_cash(); } catch(const broker::BrokerError &) { return J(); }
    }
