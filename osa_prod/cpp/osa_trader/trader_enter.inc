// trader_enter.inc (inside class Trader, trader.h): new entries (Trader._enter) and what it reads: the positions
// by conditions, the AGBRF goal plan, the explosive runner / list runner / low bounce rows, the news book and news
// slots, the step 3 gates (price tier, VWAP extension, halts, technicals, candles, higher timeframe, no catalyst,
// chase, the plan's rules, extended-hours stop room), the sizing cuts, the rules / theme / cone / discipline checks
// and the entry line with its evidence.

    // a hook a production setting needs that is not ported yet: a parity run refuses it loudly
    [[noreturn]] static void not_ported(const std::string &what) { throw RuleError("NotImplementedError: not ported to C++ yet: " + what); }

    static J with_keys(J s, const J &kv) { for(auto it = kv.begin(); it != kv.end(); ++it) s[it.key()] = it.value(); return s; }
    static J scaled(const J &s, double f, bool risk_too = true) {
        J o = s;
        if(risk_too) o["max_risk_per_trade"] = fnum(attr(s, "max_risk_per_trade"), "r") * f;
        o["max_position_dollars"] = fnum(attr(s, "max_position_dollars"), "d") * f;
        return o;
    }

    // ---- regression corrections and the market regime (each cycle)

    corrections::TraderCorrections corr;
    J market_regime_rec;

    void load_corrections() {
        try { corr = corrections::trader_corrections(paths.data_dir, mode, ss("api")); }
        catch(const std::exception &e) { corr = corrections::TraderCorrections(); corr.source = "none (" + mtf_feed::py_str_error(e) + ")"; }
        const J *seen = nullptr;
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it) if(eq(*it, "event", "corrections")) { seen = &*it; break; }
        J ph = corr.summary();
        if(!seen || !py_eq(get(*seen, "phases"), ph) || (ph.empty() && get(*seen, "source") != J(corr.source)))
            append("corrections", J{{"source", corr.source}, {"phases", ph}});
    }

    void load_regime() {
        J rec;
        try {
            if(regime::read_config(paths.data_dir).at("trader_mode") == J("off")) return;
            rec = regime::read(paths.data_dir);
        } catch(const std::exception &) { return; }
        market_regime_rec = rec;
        J now_ = J{{"state", rec.is_null() ? J("unknown") : rec.at("state")},
                   {"drawdown_pct", rec.is_null() ? J() : J(py_round(reg::to_float(rec.at("drawdown_pct"), "f"), 1))},
                   {"high_date", rec.is_null() ? J() : get(rec, "high_date")}};
        const J *seen = nullptr;
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it) if(eq(*it, "event", "market_regime")) { seen = &*it; break; }
        if(!seen || !py_eq(get(*seen, "state"), now_.at("state"))) append("market_regime", now_);
    }

    // ---- positions by conditions (broker/conditions.py)

    std::string market_trend(const std::optional<mtf::TB> &tb) {
        if(!tb || tb->empty() || phase.empty()) return "Neutral";
        long long today = mtf::day_of(now_s());
        long long last_day = today;
        bool any = false;
        for(double t : tb->t) if(mtf::day_of(t) == today) any = true;
        if(!any) { last_day = -1; for(double t : tb->t) last_day = std::max(last_day, mtf::day_of(t)); }
        auto mask = [](double t, const std::string &ph) {
            int m = mtf::minute_of_day(t);
            int a = ph == "pre" ? 240 : ph == "regular" ? 570 : ph == "post" ? 960 : 240, b = ph == "pre" ? 570 : ph == "regular" ? 960 : ph == "post" ? 1200 : 1200;
            return m >= a && m < b;
        };
        std::vector<size_t> sess;
        double t_now = now_s();
        for(size_t i = 0; i < tb->size(); i++) if(mtf::day_of(tb->t[i]) == last_day && tb->t[i] <= t_now && mask(tb->t[i], phase)) sess.push_back(i);
        if(sess.empty()) return "Neutral";
        double first = tb->t[sess[0]];
        Opt prior;
        for(size_t i = 0; i < tb->size(); i++) if(tb->t[i] < first && mask(tb->t[i], "regular")) prior = tb->c[i];
        double prior_close = prior ? *prior : tb->o[sess[0]];
        Col typ, vol;
        for(size_t i : sess) { typ.push_back((tb->h[i] + tb->l[i] + tb->c[i]) / 3); vol.push_back(std::isnan(tb->v[i]) ? NaN : std::max(0.0, tb->v[i])); }
        auto nsum = [](const Col &x) { Col y = x; for(auto &v : y) if(std::isnan(v)) v = 0; return np_sum(y); };
        Col tv(typ.size());
        for(size_t i = 0; i < typ.size(); i++) tv[i] = typ[i] * vol[i];
        double vs = nsum(vol), vwap;
        if(vs > 0) vwap = nsum(tv) / vs;
        else { size_t n = 0; for(double v : typ) if(!std::isnan(v)) n++; vwap = nsum(typ) / double(n); }
        double last = tb->c[sess.back()];
        double change = prior_close ? (last / prior_close - 1) * 100 : 0.0;
        if(last > vwap && change >= 0) return "Bullish";
        if(last < vwap && change <= -0.5) return "Bearish";
        return "Neutral";
    }

    std::pair<Opt, std::string> session_score(int days) {
        fs::path dir = fs::path(paths.data_dir) / "screeners" / "sip" / "validation";
        try {
            J store = pyjson::read_json((dir / "sip_session_scores.json").string());
            std::vector<double> scores;
            J dd = store.is_object() ? get(store, "days") : J();
            if(dd.is_object()) {
                std::vector<std::string> keys;
                for(auto it = dd.begin(); it != dd.end(); ++it) keys.push_back(it.key());
                std::sort(keys.rbegin(), keys.rend());
                std::string ph = phase.empty() ? "regular" : phase;
                for(auto &k : keys) {
                    J s = get(get(dd.at(k), "sessions"), ph);
                    if(eq(s, "status", "final") && !get(s, "score").is_null()) scores.push_back(reg::to_float(s.at("score"), "f"));
                    if((int)scores.size() >= days) break;
                }
                if(!scores.empty()) return {py_round(py_sum(scores) / double(scores.size()), 1), "last " + std::to_string(scores.size()) + " " + ph + " sessions"};
            }
        } catch(const std::exception &) {}
        try {
            J conf = pyjson::read_json((dir / "sip_confidence.json").string());
            J sc = get(get(conf, "confidence"), "score");
            if(!sc.is_null()) return {reg::to_float(sc, "f"), "confidence level"};
        } catch(const std::exception &) {}
        return {Opt(), ""};
    }

    long long position_slots() {
        std::optional<mtf::TB> bars;
        if(io.bars_loader) { try { bars = io.bars_loader(ss("market_symbol")); } catch(const std::exception &) { bars.reset(); } }
        std::string trend = market_trend(bars);
        auto sc = session_score((int)sf("score_days"));
        ledger::DayState s = state();
        std::set<std::string> open;
        for(auto &h : s.held()) open.insert(h.first);
        std::string entry = "entry";
        for(const J *o : s.open_orders(nullptr, &entry)) open.insert(py_str(o->at("ticker")));
        double mf = trend == "Bullish" ? sf("market_factor_bullish") : trend == "Bearish" ? sf("market_factor_bearish") : sf("market_factor_neutral");
        double scf = !sc.first ? sf("score_factor_unknown") : *sc.first >= sf("score_good") ? 1.0 : *sc.first >= sf("score_fair") ? sf("score_factor_fair") : sf("score_factor_poor");
        long long slots = (long long)std::floor(sf("position_slots_max") * mf * scf + 0.5);
        J by_capital;
        J cash = settled_cash();
        double spendable = risk::spendable_cash(s, cash.is_null() ? Opt() : Opt(fnum(cash, "cash")));
        if(sf("max_position_dollars") > 0) {
            long long bc = (long long)open.size() + (long long)py_floordiv(spendable, sf("max_position_dollars"));   // spendable // max_position_dollars
            by_capital = bc;
            slots = std::min(slots, bc);
        }
        slots = std::max(0LL, std::min(slots, (long long)sf("position_slots_max")));
        J rec = J{{"slots", slots}, {"market", trend}, {"market_factor", mf}, {"score", opt_json(sc.first)}, {"score_source", sc.second}, {"score_factor", scf},
                  {"by_capital", by_capital}};
        const J *last = nullptr;
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it) if(eq(*it, "event", "positions")) { last = &*it; break; }
        if(!last || !py_eq(get(*last, "slots"), J(slots)) || get(*last, "market") != J(trend)) append("positions", rec);
        return slots;
    }

    std::set<std::string> account_held_outside() {
        J pos;
        try { pos = b.positions(); } catch(const broker::BrokerError &) { return {}; }
        ledger::DayState s = state();
        std::set<std::string> out;
        if(pos.is_object())
            for(auto it = pos.begin(); it != pos.end(); ++it) {
                const ledger::Holding *h = held_of(s, it.key());
                if(fnum(it.value(), "q") > (h ? double(h->shares()) : 0.0) + 1e-9) out.insert(it.key());
            }
        return out;
    }

    // ---- AGBRF

    std::optional<agbrf::History> goal_history;

    std::optional<agbrf::GoalPlan> goal_plan(const ledger::DayState &s, const J &px_, bool record = true) {
        if(!st("goal_enabled")) return std::nullopt;
        long long today = agbrf::day_of(day);
        if(!goal_history) goal_history = agbrf::fold(agbrf::ledger_day_pnls(paths.mode_dir(mode), today), today, settings);
        J entries = s.entries();
        long long in_session = 0;
        if(!phase.empty())
            for(auto it = entries.begin(); it != entries.end(); ++it)
                if(py_truthy(it.value()) && risk::session_of(py_str(it.value()), osacal::close_minute(day, io.closes)) == phase) in_session++;
        auto gp = agbrf::plan(settings, today, *goal_history, s.day_pnl(px_), (long long)entries.size(), phase, in_session);
        gp.today_pnl_int = s.day_pnl_j(px_).is_number_integer();
        if(record) {
            const J *last = nullptr;
            for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it) if(eq(*it, "event", "goal")) { last = &*it; break; }
            if(!last || !py_eq(get(*last, "risk_per_trade"), J(gp.risk_per_trade)) || get(*last, "stop") != J(gp.stop)) append("goal", gp.record());
        }
        return gp;
    }

    // ---- row transforms

    J with_session_volume(const J &row) {
        J sv = get(row, "Session_Volume");
        if(sf("sub1_min_dollar_volume") <= 0 || !(sv.is_null() || sv == J(""))) return row;
        Opt price = num(get(row, "Reference_Price"));
        if(!price || !*price) price = num(get(row, "Close"));
        if(!price || *price >= 1 || phase.empty()) return row;
        try {
            const auto &pb = plan_bars(py_str(row.at("Ticker")));
            if(!pb) throw RuleError("no bars");
            Frame full = plan_rules::bars_to(*pb, now);
            Frame td = frame_where(full, [&](size_t i) { return full.t[i].substr(0, 10) == day; });
            Frame sess = runner::phase_bars(td, phase);
            double vol = 0;
            if(sess.has_volume) { Col v = sess.v; for(auto &x : v) if(std::isnan(x)) x = 0; vol = np_sum(v); }
            if(vol > 0) { J o = row; o["Session_Volume"] = vol; return o; }
        } catch(const std::exception &) {}
        return row;
    }

    // patterns_only (personal core 11/25, "only the ABCD candle stick pattern"): a comma list of pattern names; when set,
    // every other pattern is dropped from entries, scores and exits. Empty: all patterns (unchanged)
    std::set<std::string> patterns_only() {
        std::set<std::string> out;
        J v = attr_or(settings, "patterns_only", J(""));
        std::string s = py_truthy(v) ? py_str(v) : "";
        size_t a = 0;
        while(a <= s.size()) {
            size_t b = s.find(',', a);
            if(b == std::string::npos) b = s.size();
            std::string n = lower(s.substr(a, b - a));
            n.erase(0, n.find_first_not_of(" \t"));
            n.erase(n.find_last_not_of(" \t") + 1);
            if(!n.empty()) out.insert(n);
            a = b + 1;
        }
        return out;
    }

    J keep_patterns(const J &items) {
        auto only = patterns_only();
        if(only.empty() || !items.is_array()) return items;
        J out = J::array();
        for(const auto &i : items) if(only.count(lower(py_str(get(i, "name"))))) out.push_back(i);
        return out;
    }

    J pattern_items(const std::string &ticker, const Frame &bars, const J &tfs, int lookback, Opt prev_close = Opt()) {
        return keep_patterns(patterns::pattern_checks(ticker, day, bars, tfs, lookback < 0 ? 3 : lookback, prev_close));
    }

    std::optional<Frame> pattern_frame(const std::string &ticker) {
        if(cache_mode() == "off") return std::nullopt;
        try { auto b1 = bar_cache::frame(cache_dir(), ticker, now); if(!b1) return std::nullopt; return plan_rules::bars_to(tb_frame(*b1), now); }
        catch(const std::exception &) { return std::nullopt; }
    }

    J with_patterns(const J &row) {
        J pm = attr(settings, "pattern_mode");
        std::string pmode = lower(py_truthy(pm) ? py_str(pm) : "off");
        if((pmode != "all" && pmode != "edge") || phase.empty()) return row;
        const auto &pb = plan_bars(py_str(row.at("Ticker")));
        if(!pb || pb->empty()) return row;
        Frame full = plan_rules::bars_to(*pb, now);
        auto cached = pattern_frame(py_str(row.at("Ticker")));
        if(cached) full = *cached;
        J all = pattern_items(py_str(row.at("Ticker")), full, cached ? J::array({"1m", "2m", "5m"}) : J::array({"5m"}), -1, num(get(row, "Prev_Close")));
        std::vector<J> items;
        for(const auto &i : all) if(pmode != "edge" || (eq(i, "verdict", "EDGE") && pattern_use(i) == "entry")) items.push_back(i);
        if(items.empty()) return row;
        std::vector<double> scs;
        for(auto &i : items) scs.push_back(py_truthy(get(i, "score")) ? reg::to_float(i.at("score"), "f") : 0.0);
        double total = std::max(-1.0, std::min(1.0, py_sum(scs)));
        double bump = py_round(total * sf("pattern_score_weight") * 100, 2);
        const J *best = nullptr;
        double bs = 0;
        for(auto &i : items)
            if(eq(i, "direction", "long") && py_truthy(get(i, "stop"))) {
                double v = py_truthy(get(i, "score")) ? reg::to_float(i.at("score"), "f") : 0.0;
                if(!best || v > bs) { best = &i; bs = v; }
            }
        std::vector<std::string> bear, names;
        for(auto &i : items) {
            std::string n = py_str(get(i, "name")) + "@" + py_str(get(i, "tf"));
            if(eq(i, "direction", "short") && std::find(bear.begin(), bear.end(), n) == bear.end()) bear.push_back(n);
            if(std::find(names.begin(), names.end(), n) == names.end()) names.push_back(n);
        }
        auto join = [](const std::vector<std::string> &v) { std::string s; for(size_t k = 0; k < v.size(); k++) s += (k ? "," : "") + v[k]; return s; };
        J out = row;
        out["Pattern_Bearish"] = join(bear);
        out["Pattern_Names"] = join(names);
        out["Pattern_Signal"] = py_round(total, 3);
        out["Pattern_Score_Adj"] = bump;
        out["Pattern_Stop"] = best ? (best->contains("pattern_stop") ? best->at("pattern_stop") : get(*best, "stop")) : J();
        for(const char *k : {"Day_Trade_Score", "Session_Score"}) { Opt v = num(get(row, k)); if(v) out[k] = py_round(*v + bump, 2); }
        return out;
    }

    J fixed_exits(const J &row) {
        double sp = py_truthy(attr(settings, "entry_stop_pct")) ? sf("entry_stop_pct") : 0, tp = py_truthy(attr(settings, "entry_target_pct")) ? sf("entry_target_pct") : 0;
        Opt buy = num(get(row, "Buy_Start"));
        if(!buy || !*buy || (sp <= 0 && tp <= 0)) return row;
        J out = row;
        if(sp > 0) out["Stop_Exit"] = strategy::px(*buy * (1 - sp / 100));
        if(tp > 0) for(const char *k : {"Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Sell_Target_4"}) out[k] = strategy::px(*buy * (1 + tp / 100));
        Opt stop = num(get(out, "Stop_Exit")), t1 = num(get(out, "Sell_Target_1"));
        if(stop && *stop && t1 && *t1 && *buy > *stop) out["Reward_Risk"] = py_round((*t1 - *buy) / (*buy - *stop), 2);
        return out;
    }

    // ---- explosive runner mode

    std::map<std::string, std::pair<Opt, Opt>> adv_memo;
    std::map<std::string, J> explosive_memo;

    std::pair<Opt, Opt> explosive_daily(const std::string &ticker) {
        std::string key = pyjson::py_upper(ticker) + "|" + day;
        auto it = adv_memo.find(key);
        if(it != adv_memo.end()) return it->second;
        std::pair<Opt, Opt> v;
        try {
            auto pair = mtf_feed::htf_fetch({pyjson::py_upper(ticker)}, day, cache_dir(), io.bars_many).at(pyjson::py_upper(ticker));
            Frame d = daily_frame(pair.first);
            v = {explosive::avg_daily_volume(d, day), explosive::daily_close(d, day)};
        } catch(const std::exception &) { v = {Opt(), Opt()}; }
        adv_memo[key] = v;
        return v;
    }
    // htf_context._frame of daily bars as a naive ET frame (the explosive helpers read it that way)
    static Frame daily_frame(const J &bars) {
        Frame f;
        for(const auto &r : mtf_feed::alpaca_rows(bars, true)) {
            double t = entry_discipline::utc_to_et(htf::utc_secs(py_str(r[0])));
            auto d = [&](size_t i) { Opt x = num(r[i]); return x ? *x : NaN; };
            f.push(secs_iso(t), d(1), d(2), d(3), d(4), d(5));
        }
        return f;
    }

    bool fast_etf(const std::string &ticker) {
        return etf_fast::fast_etfs(flatten_price::et_to_utc(now_s()), cache_dir()).count(pyjson::py_upper(ticker)) > 0;
    }

    std::optional<news_gate::NewsGate> news_gate_;
    news_gate::NewsGate &news_gate_of() {
        if(!news_gate_) news_gate_.emplace(paths.data_dir, settings, (long long)std::llround(flatten_price::et_to_utc(now_s()) * 1e6));
        return *news_gate_;
    }

    J explosive_check(const J &row, const J &last) {
        J er = attr(settings, "explosive_runner");
        bool in_sess = false;
        if(py_truthy(attr(settings, "explosive_sessions"))) for(const auto &x : attr(settings, "explosive_sessions")) if(x == J(phase)) in_sess = true;
        if(!(er == J("shadow") || er == J("on")) || !in_sess || py_truthy(get(row, "Model")) || !get(row, "Runner_Gain_Pct").is_null()) return J::object();
        std::string ticker = pyjson::py_upper(py_truthy(get(row, "Ticker")) ? py_str(row.at("Ticker")) : "");
        std::string key = ticker + "|" + now.substr(0, 16);
        auto it = explosive_memo.find(key);
        if(it != explosive_memo.end()) return it->second;
        J out = J::object();
        try {
            const auto &bars = plan_bars(ticker);
            Frame bf = bars ? *bars : Frame();
            bool etf = fast_etf(ticker);
            J f = explosive::features(bf, now, Opt(), Opt());
            if(!py_truthy(f) || fnum(f.at("gain_pct"), "g") >= explosive::thresholds(settings, etf).first) {
                auto ac = explosive_daily(ticker);
                f = explosive::features(bf, now, ac.first, ac.second);
            }
            if(py_truthy(f) && fnum(f.at("gain_pct"), "g") >= explosive::thresholds(settings, etf).first) {
                bool news = false;
                try { news = !news_gate_of().qualifying(J(ticker)).is_null(); } catch(const std::exception &) {}
                J miss = explosive::misses(f, settings, phase, etf, news);
                if(!py_truthy(miss)) { out = f; out["etf"] = etf; out["news"] = news; }
            }
        } catch(const std::exception &) { out = J::object(); }
        explosive_memo[key] = out;
        return out;
    }

    std::tuple<double, double, double> explosive_levels(const J &f, const J &last) {
        double entry = explosive::entry_price(py_truthy(last) ? fnum(last, "l") : fnum(f.at("close"), "c"), settings);
        return {entry, explosive::stop_level(f, entry, settings), explosive::cap_level(entry, settings)};
    }

    // explosive_target "cone" (personal core 11/27: "get rid of any hard cap", "The sell needs to be realistic"): the runner's
    // Sell 1 from the forecast cone, the pick's explosive_target_quantile (q75) at explosive_target_horizon_min (60), when
    // the cone has the pick, it is not a baseline cone and that price is over the entry; else the list row's own Sell 1;
    // else explosive_target_fallback_pct over the entry. "cap" (the default): explosive_cap_pct over the entry, as before
    double runner_target(const J &row, double entry, double cap) {
        if(ss("explosive_target") != "cone") return cap;
        try {
            J doc = cone_doc();
            const J *pk = cone_gate::pick_of(doc, py_str(row.at("Ticker")));
            if(pk && !py_truthy(get(*pk, "baseline"))) {
                auto hn = cone_gate::horizon(*pk, cone_gate::iattr_or(settings, "explosive_target_horizon_min", 60));
                std::string qk = ss("explosive_target_quantile");
                Opt q = hn.second ? num(get(*hn.second, qk.empty() ? "q75" : qk.c_str())) : Opt();
                if(q && *q > entry * 1.005) return strategy::px(*q);
            }
        } catch(const std::exception &) {}
        Opt t1 = num(get(row, "Sell_Target_1"));
        if(t1 && *t1 > entry * 1.005) return strategy::px(*t1);
        return strategy::px(entry * (1 + sf("explosive_target_fallback_pct") / 100));
    }

    // the runner's stop with explosive_target "cone" (personal core 11/27: "The stop was way too tight"): the lower of its
    // own stop and the cone's 10th percentile at the same horizon (a price the stock goes under within the hour only
    // 1 time in 10), when that is under the entry; else its own stop
    double runner_stop(const J &row, double entry, double stop) {
        if(ss("explosive_target") != "cone") return stop;
        try {
            J doc = cone_doc();
            const J *pk = cone_gate::pick_of(doc, py_str(row.at("Ticker")));
            if(pk && !py_truthy(get(*pk, "baseline"))) {
                auto hn = cone_gate::horizon(*pk, cone_gate::iattr_or(settings, "explosive_target_horizon_min", 60));
                Opt q = hn.second ? num(get(*hn.second, "q10")) : Opt();
                if(q && *q > 0 && *q < entry && *q < stop) return strategy::px(*q);
            }
        } catch(const std::exception &) {}
        return stop;
    }

    J explosive_row(const J &row, const J &f, const J &last) {
        auto [entry, stop0, cap0] = explosive_levels(f, last);
        double cap = runner_target(row, entry, cap0), stop = runner_stop(row, entry, stop0);
        J out = row;
        out["Buy_Start"] = entry; out["Add_Price"] = entry; out["Stop_Exit"] = stop; out["Sell_Target_1"] = cap; out["Sell_Target_2"] = cap;
        out["Reward_Risk"] = entry > stop ? J(py_round((cap - entry) / (entry - stop), 2)) : J();
        out["Entry_Style"] = "Full size"; out["Exit_Plan"] = "runner"; out["Trail_Cap"] = cap;
        out["Entry_State"] = "Explosive runner +" + fmt("%.0f", fnum(f.at("gain_pct"), "g")) + "% (volume " + py_str(get(f, "rvol")) + "x)";
        bool skip_dir = false;
        if(py_truthy(attr(settings, "explosive_skip"))) for(const auto &x : attr(settings, "explosive_skip")) if(x == J("direction")) skip_dir = true;
        if(skip_dir && eq(row, "Direction", "Bearish")) { out["Direction"] = "Runner"; out["List_Direction"] = get(row, "Direction"); }
        return out;
    }

    J explosive_shadows(const std::string &ticker = "") const {
        J out = J::object();
        for(const auto &r : ledger.records) {
            if(eq(r, "event", "runner_shadow") && (ticker.empty() || get(r, "ticker") == J(ticker))) out[py_str(r.at("ticker"))] = r;
            else if(eq(r, "event", "runner_shadow_exit") && (ticker.empty() || get(r, "ticker") == J(ticker))) out.erase(py_str(r.at("ticker")));
        }
        return out;
    }

    void explosive_shadow(const std::string &ticker, const J &row, const J &f, const J &last) {
        if(!explosive_shadows(ticker).empty()) return;
        long long n = 0;
        for(const auto &r : ledger.records) if(eq(r, "event", "runner_shadow") && get(r, "ticker") == J(ticker)) n++;
        if(n >= 2) return;
        auto [entry, stop, cap] = explosive_levels(f, last);
        J sized = settings;
        sized["max_position_dollars"] = sf("max_position_dollars") * std::max(0.0, sf("explosive_size_factor"));
        long long shares = planner::position_size({entry}, stop, sized);
        J ll = J::object();
        for(const char *k : {"Buy_Start", "Stop_Exit", "Sell_Target_1"}) ll[k] = get(row, k);
        append("runner_shadow", J{{"ticker", ticker}, {"entry", entry}, {"stop", stop}, {"cap", cap}, {"shares", shares}, {"session", phase_j()}, {"reads", f},
                                  {"list_levels", ll},
                                  {"exit_plan", "no Target 1; out on " + py_str(attr(settings, "explosive_trail_closes")) + " 5m closes under EMA9, the stop " +
                                                    float_str(stop) + " or the flatten; cap " + float_str(cap)}});
    }

    void explosive_shadow_follow() {
        J opened;
        try { opened = explosive_shadows(); } catch(const std::exception &) { return; }
        long long n = (long long)sf("explosive_trail_closes");
        std::string manage_end = risk::end_times(settings)[0];
        for(auto it = opened.begin(); it != opened.end(); ++it) {
            const std::string &ticker = it.key();
            const J &r = it.value();
            try {
                double since = entry_discipline::naive_et(py_str(r.at("time")));
                since = std::floor(since / 300.0) * 300.0;
                const auto &pb = plan_bars(ticker);
                auto td = explosive::today(pb ? *pb : Frame(), now);
                std::optional<std::tuple<double, double, std::string>> out;
                long long count = 0;
                double stopv = fnum(r.at("stop"), "s");
                for(size_t i = 0; i < td.f.size(); i++) {
                    double t = entry_discipline::naive_et(td.f.t[i]);
                    if(t < since) continue;
                    if(td.f.l[i] <= stopv) { out = std::make_tuple(t + 300, std::min(stopv, td.f.o[i]), std::string("stop")); break; }
                    count = td.f.c[i] < td.ema9[i] ? count + 1 : 0;
                    if(count >= n) { out = std::make_tuple(t + 300, td.f.c[i], std::to_string(n) + " 5m closes under EMA9"); break; }
                }
                if(!out && mtf::minute_of_day(now_s()) * 60 + (long long)(now_s() - std::floor(now_s() / 60) * 60) >= risk::hhmm(manage_end) * 60) {
                    Opt price = num(get(prices, ticker));
                    if(!price) {
                        for(size_t i = td.f.size(); i-- > 0;) if(entry_discipline::naive_et(td.f.t[i]) >= since) { price = td.f.c[td.f.size() - 1]; break; }
                    }
                    if(price) out = std::make_tuple(now_s(), *price, std::string("flatten"));
                }
                if(!out) continue;
                auto [at, price, why] = *out;
                long long shares = py_truthy(get(r, "shares")) ? (long long)fnum(r.at("shares"), "s") : 0;
                double entry = fnum(r.at("entry"), "e");
                append("runner_shadow_exit", J{{"ticker", ticker}, {"entry_time", r.at("time")}, {"entry", r.at("entry")}, {"exit", strategy::px(price)},
                                               {"exit_time", iso_us(at)}, {"why", why}, {"shares", shares}, {"pnl", py_round(double(shares) * (price - entry), 2)},
                                               {"pct", entry ? J(py_round((price / entry - 1) * 100, 2)) : J()}});
            } catch(const std::exception &) {}
        }
    }

    // ---- the list runner (pre-market HOD break / VWAP hold, regular-session wide stop)

    J pre_vwap_hit;                     // _pre_vwap_hit
    std::set<std::string> vwap_warned_;

    // Trader._confirm_row (confirm_entry 'on'): (the confirmation entry row, '') or (row, why not yet) for a plain list row in
    // the regular session whose price ran confirm_min_run_pct+ over its Buy_Start; none when it does not apply. Never throws.
    // Trader._leveraged_row (leveraged_mode 'on'): a leveraged sector ETF row read against its holdings (refused when too
    // few agree) and sized by its catastrophe stop; other rows, off, or a failed read (fails open): unchanged
    std::pair<J, std::string> leveraged_row(const J &row) {
        try {
            if(ss("leveraged_mode") != "on" || phase.empty()) return {row, ""};
            auto got = leveraged::info(py_str(get(row, "Ticker")));
            if(!got) return {row, ""};
            std::vector<int> votes;
            for(const auto &sym : got->members) {
                const auto &b = plan_bars(sym);
                Frame full = plan_rules::bars_to(b ? *b : Frame(), now);
                if(full.empty()) { votes.push_back(-1); continue; }
                Frame td = frame_where(full, [&](size_t i) { return full.t[i].substr(0, 10) == day; });
                Frame before = frame_where(full, [&](size_t i) { return full.t[i].substr(0, 10) < day; });
                Frame sess = runner::phase_bars(td, phase);
                if(sess.empty() || before.empty()) { votes.push_back(-1); continue; }
                votes.push_back(leveraged::agrees(Opt(sess.c.back()), Opt(before.c.back()), runner::session_vwap(sess), got->direction));
            }
            std::string why = leveraged::breadth_reason(votes, settings);
            if(!why.empty()) return {row, why};
            return {leveraged::sized_row(row, settings), ""};
        } catch(const std::exception &) {
            return {row, ""};
        }
    }

    // confirm_entry 'only' (personal 11/25, "buy strength, not dips"): every plain list row in the regular session enters only
    // on a confirmation break, whatever its price against Buy_Start; until then it waits, never a dip-limit buy
    std::optional<std::pair<J, std::string>> confirm_row(const J &row, const Frame &bars) {
        try {
            std::string mode = ss("confirm_entry");
            bool only = mode == "only";
            if((mode != "on" && !only) || phase != "regular" || py_truthy(get(row, "Model"))) return std::nullopt;
            std::string t = now.substr(11, 5);
            if(!(ss("regular_entry_not_before") <= t && t < ss("confirm_until")))
                return only ? std::optional<std::pair<J, std::string>>(std::make_pair(row, std::string("confirm only: outside ") +
                              ss("regular_entry_not_before") + "-" + ss("confirm_until"))) : std::nullopt;
            Opt buy = num(get(row, "Buy_Start"));
            Frame full = plan_rules::bars_to(bars, now);
            Frame td = frame_where(full, [&](size_t i) { return full.t[i].substr(0, 10) == day; });
            Frame sess = runner::phase_bars(td, phase);
            if(!buy || !*buy || sess.empty())
                return only ? std::optional<std::pair<J, std::string>>(std::make_pair(row, std::string("confirm only: no session bars yet"))) : std::nullopt;
            double last = sess.c.back();
            if(!only && last < *buy * (1 + sf("confirm_min_run_pct") / 100)) return std::nullopt;
            auto pb = runner::pullback_break(sess, py_truthy(attr_or(settings, "confirm_vwap", J(true))));
            if(!pb.second.empty()) return std::make_pair(row, pb.second);
            J out = row;
            J lv = runner::confirm_levels(pb.first, row, settings);
            for(auto it = lv.begin(); it != lv.end(); ++it) out[it.key()] = it.value();
            out["Entry_State"] = "Confirmation break";
            return std::make_pair(out, std::string());
        } catch(const std::exception &) {
            if(ss("confirm_entry") == "only") return std::make_pair(row, std::string("confirm only: no read"));
            return std::nullopt;
        }
    }

    std::pair<J, std::string> list_runner(const J &row) {
        const std::string only_runner = "pre-market list row: only its runners carry into the regular session";
        bool carried_off = eq(row, "Carried_From", "pre");
        if(sf("list_runner_min_gain_pct") <= 0 || phase.empty() || py_truthy(get(row, "Model")) || !get(row, "Runner_Gain_Pct").is_null()) {
            // runner_first_pullback on a core without the list runner (list_runner_min_gain_pct 0): a plain pre-market list row
            if(phase == "pre" && !carried_off && !py_truthy(get(row, "Model")) && get(row, "Runner_Gain_Pct").is_null() &&
               runner::first_pullback_mode(settings) != "off") {
                try {
                    const auto &pb = plan_bars(py_str(row.at("Ticker")));
                    Opt g = runner::session_gain(pb ? *pb : Frame(), now, phase);
                    Frame full = plan_rules::bars_to(pb ? *pb : Frame(), now);
                    if(g && !full.empty()) {
                        Frame td = frame_where(full, [&](size_t i) { return full.t[i].substr(0, 10) == day; });
                        J f = first_pullback_try(row, *g, full, runner::phase_bars(td, phase));
                        if(!f.is_null()) return {f, ""};
                    }
                } catch(const std::exception &) {}
            }
            return {row, carried_off ? only_runner : ""};
        }
        std::string ticker = py_str(row.at("Ticker"));
        const auto &bars = plan_bars(ticker);
        if(!carried_off) {                      // a plain list row that ran away from its limit: the confirmation entry
            auto cr = confirm_row(row, bars ? *bars : Frame());
            if(cr) return *cr;
        }
        Opt gain = runner::session_gain(bars ? *bars : Frame(), now, phase);
        if(!gain || *gain < sf("list_runner_min_gain_pct")) return {row, carried_off ? only_runner : ""};
        bool carried = carried_off && phase == "regular";
        std::string lrp = ss("list_runner_pre");
        if(carried && lrp != "hod_break") return {row, only_runner};
        if((phase == "pre" || carried) && lrp == "hod_break") {
            Frame full = plan_rules::bars_to(bars ? *bars : Frame(), now);
            Frame td = frame_where(full, [&](size_t i) { return full.t[i].substr(0, 10) == day; });
            Frame sess = carried ? frame_where(td, [&](size_t i) { return mtf::minute_of_day(ts(td, i)) >= 240; }) : runner::phase_bars(td, phase);
            auto hb = runner::hod_break(sess, settings);
            J read = hb.first;
            std::string why = hb.second;
            std::string vmode = settings::pre_vwap_mode(attr_or(settings, "list_runner_pre_vwap", J("off")));
            if(!why.empty() && phase == "pre" && !carried && vmode != "off" && *gain >= sf("list_runner_vwap_min_gain_pct")) {
                J vread, vlevels;
                std::string vwhy;
                try {
                    auto vh = runner::vwap_hold(sess, settings);
                    vread = vh.first;
                    vwhy = vh.second;
                    vlevels = vwhy.empty() ? runner::vwap_levels(vread, settings) : J();
                } catch(const std::exception &e) {
                    vwap_warned_.insert(ticker);
                    vread = J(); vlevels = J();
                    std::string w = e.what();
                    std::string tn = w.substr(0, w.find(':'));
                    vwhy = "VWAP hold check failed (" + tn + ")";
                }
                if(vwhy.empty()) {
                    J vrow = with_keys(row, vlevels);
                    vrow["Runner_Gain_Pct"] = py_round(*gain, 2);
                    vrow["Entry_State"] = "List runner VWAP hold";
                    if(vmode == "on") return {vrow, ""};
                    // the bar as Python's str(sess.index[-1]) writes it ("YYYY-MM-DD HH:MM:SS", a space, not ISO's T)
                    std::string vbar = sess.size() ? sess.t.back() : std::string();
                    if(vbar.size() > 10 && vbar[10] == 'T') vbar[10] = ' ';
                    pre_vwap_hit = J{{"row", vrow}, {"read", vread}, {"gain", *gain}, {"bar", vbar}};
                }
                if(vmode == "on") why = why + "; " + vwhy;
            }
            // runner_first_pullback (12/08): the runner that will not make a new session high, bought on its first pullback
            if(!why.empty()) {
                J f = first_pullback_try(row, *gain, full, sess);
                if(!f.is_null()) return {f, ""};
            }
            if(!why.empty()) {
                std::string w = why;
                for(size_t p; (p = w.find("runner: ")) != std::string::npos;) w.erase(p, 8);
                return {row, "list runner (+" + fmt("%.0f", *gain) + "%): " + w};
            }
            J out = with_keys(row, runner::hod_levels(read, settings));
            out["Runner_Gain_Pct"] = py_round(*gain, 2);
            out["Entry_State"] = "List runner HOD break";
            return {out, ""};
        }
        std::string until = ss("list_runner_regular_until");
        if(phase == "regular" && sf("list_runner_stop_mult") > 1 && risk::now_secs_of_day(now) < risk::hhmm(until) * 60.0) {
            Opt buy = num(get(row, "Buy_Start")), stop = num(get(row, "Stop_Exit"));
            if(buy && *buy && stop && *stop && *stop < *buy) {
                double wide = *buy - sf("list_runner_stop_mult") * (*buy - *stop);
                if(sf("list_runner_max_stop_pct") > 0) wide = std::max(wide, *buy * (1 - sf("list_runner_max_stop_pct") / 100));
                J out = row;
                out["Stop_Exit"] = strategy::px(wide);
                out["Entry_State"] = (py_truthy(get(row, "Entry_State")) ? py_str(row.at("Entry_State")) : std::string()) + " (list runner: stop x" +
                                     fmt_g(sf("list_runner_stop_mult")) + ")";
                return {out, ""};
            }
        }
        return {row, ""};
    }

    // ---- runner_first_pullback (12/08): the row helpers and the shadow record (event runner_first_pullback_shadow: the
    // would-be entry, its size at the fixed dollar risk and the gates that would refuse it; never an order)

    static constexpr const char *FIRST_PULLBACK_STATE = "List runner first pullback";
    J rfp_hit;                          // the shadow hit of this row (list_runner -> enter)

    // the first pullback row when runner_first_pullback is 'on' and the read fires; in 'shadow' the hit goes to rfp_hit (the
    // caller records it) and null comes back, as it does when nothing fires. full = the bars to now, sess = the session's.
    J first_pullback_try(const J &row, double gain, const Frame &full, const Frame &sess) {
        std::string fmode = runner::first_pullback_mode(settings);
        if(fmode == "off" || full.empty()) return J();
        J frow;
        try {
            double ref = full.c.back() / (1 + gain / 100);
            auto fp = runner::first_pullback(sess, ref, settings);
            if(!fp.second.empty()) return J();
            auto lv = runner::first_pullback_levels(fp.first, settings);
            if(!lv.second.empty()) return J();
            frow = with_keys(row, lv.first);
            frow["Runner_Gain_Pct"] = py_round(gain, 2);
            frow["Entry_State"] = std::string(FIRST_PULLBACK_STATE) + " (" + py_str(fp.first.at("trigger")) + ")";
            frow["Runner_FP_Read"] = fp.first;
        } catch(const std::exception &) {
            return J();
        }
        if(fmode == "on") return frow;
        rfp_hit = J{{"row", frow}, {"gain", gain}};
        return J();
    }

    static bool first_pullback_row(const J &row) {
        if(!row.is_object() || !eq(row, "Model", "runner_hod")) return false;
        const J &st_ = get(row, "Entry_State");
        return st_.is_string() && st_.get<std::string>().rfind(FIRST_PULLBACK_STATE, 0) == 0;
    }

    // the sizing settings of a first pullback entry: the core's own max_risk_per_trade and max_position_dollars (already cut
    // by the session / owner / toxicity factors in s2), with runner_fp_risk_dollars in place of the risk when it is set
    J first_pullback_sizing(J s2, const J &rbase) const {
        double rd = py_truthy(attr_or(settings, "runner_fp_risk_dollars", J(0))) ? sf("runner_fp_risk_dollars") : 0.0;
        if(rd > 0) {
            double br = fnum(attr(rbase, "max_risk_per_trade"), "r");
            double cut = br > 0 ? fnum(attr(s2, "max_risk_per_trade"), "r") / br : 1.0;
            s2["max_risk_per_trade"] = rd * std::max(0.0, std::min(1.0, cut));
        }
        return s2;
    }

    void first_pullback_shadow(const std::string &ticker, const J &hit, const J &base, double size) {
        try {
            J row = hit.at("row");
            J read = get(row, "Runner_FP_Read");
            std::string bar = py_str(get(read, "bar"));
            long long seen = 0;
            for(const auto &r : ledger.records) {
                if(!eq(r, "event", "runner_first_pullback_shadow") || get(r, "ticker") != J(ticker) || get(r, "session") != phase_j()) continue;
                if(get(r, "bar") == J(bar)) return;
                seen++;
            }
            double mx = py_truthy(attr_or(settings, "runner_fp_shadow_max", J(6))) ? fnum(attr_or(settings, "runner_fp_shadow_max", J(6)), "m") : 6;
            if(double(seen) >= mx) return;
            J last = get(prices, ticker);
            J st2 = base;
            for(double f : {extended() ? sf("ext_size_factor") : 1.0, size < 1 ? size : 1.0, hum.size(ticker), tox_size_factor(ticker)})
                if(f < 1) st2 = scaled(st2, f);
            ledger::DayState s = state();
            Opt cap = plan_rules::position_cap(st2, s.start_cash.is_null() ? Opt() : Opt(fnum(s.start_cash, "c")));
            if(cap) st2["max_position_dollars"] = std::min(fnum(st2.at("max_position_dollars"), "d"), *cap);
            st2 = first_pullback_sizing(st2, base);
            std::vector<planner::OrderIntent> intents = planner::entry_intents(row, strategy::FULL, st2, day, extended() ? "ALL" : "CORE");
            long long shares = 0;
            for(auto &i : intents) shares += i.quantity;
            double entry = fnum(row.at("Buy_Start"), "b"), stop = fnum(row.at("Stop_Exit"), "s");
            J news = J::object();
            J gates = pre_vwap_gates(ticker, row, last, intents, st2, base, news);
            side_effect_free([&] {
                auto check = [&](const char *name, const std::function<std::string()> &fn) {
                    std::string why;
                    try { why = fn(); } catch(const std::exception &e) { why = "check failed: " + mtf_feed::py_str_error(e); }
                    if(!why.empty()) gates[name] = why;
                };
                if(!st("runner_fp_skip_vwap_ext")) check("vwap_ext", [&] { return vwap_ext_gate(ticker, Opt(entry)).first; });
                check("halt", [&] { return halt_guard_reason(ticker); });
                if(!intents.empty()) {
                    check("rules", [&] { return rules_gate(ticker, row, last, "runner_first_pullback"); });
                    check("book", [&] { return book_gate(ticker, row, intents, s); });
                } else gates["size"] = "position size rounds to 0 shares";
            });
            J rec = J{{"ticker", ticker}, {"session", phase_j()}, {"bar", bar}, {"trigger", get(read, "trigger")},
                      {"last", pvs_f(!last.is_null() ? last : get(read, "last"))}, {"gain_pct", py_round(fnum(hit.at("gain"), "g"), 2)},
                      {"ref_close", pvs_f(get(read, "ref"))}, {"session_high", pvs_f(get(read, "high"))}, {"high_bar", get(read, "high_bar")},
                      {"run_pct", get(read, "run_pct")}, {"pullback_low", pvs_f(get(read, "low"))}, {"low_bar", get(read, "low_bar")},
                      {"pullback_pct", get(read, "pullback_pct")}, {"vwap", get(read, "vwap")}, {"dollars", get(read, "dollars")},
                      {"entry", pvs_f(entry)}, {"stop", pvs_f(stop)}, {"stop_pct", get(row, "Runner_FP_Stop_Pct")},
                      {"target", pvs_f(get(row, "Sell_Target_1"))}, {"reward_risk", get(row, "Reward_Risk")},
                      {"time_stop_min", py_truthy(attr_or(settings, "runner_time_stop_min", J(0))) ? sf("runner_time_stop_min") : 0.0},
                      {"shares", shares}, {"risk_dollars", py_round(double(shares) * (entry - stop), 2)},
                      {"risk_per_trade", attr(st2, "max_risk_per_trade")}, {"cost", py_round(double(shares) * entry, 2)},
                      {"would_refuse", gates}, {"would_place", gates.empty()}};
            append("runner_first_pullback_shadow", merge(rec, tox_fields(row)));
        } catch(const std::exception &) {}
    }

    // ---- list_runner_pre_vwap shadow (broker/pre_vwap_shadow.py): a record of the would-be entry, never an order

    std::string pvs_path() const { return (fs::path(paths.mode_dir(mode)) / "pre_vwap_shadow" / (day + ".jsonl")).string(); }

    std::vector<J> pvs_read(const std::string &path, const std::string &ticker, const std::string &ph) const {
        std::vector<J> out;
        std::ifstream f(path);
        if(!f) return out;
        std::string line;
        while(std::getline(f, line)) {
            J r;
            try { r = pyjson::loads(line); } catch(const std::exception &) { continue; }
            if(!r.is_object()) continue;
            if(get(r, "ticker") != J(ticker) || get(r, "session") != J(ph)) continue;
            out.push_back(r);
        }
        return out;
    }

    static void pvs_append(const std::string &path, const J &rec) {
        std::error_code ec;
        fs::create_directories(fs::path(path).parent_path(), ec);
        std::string line = dumps_compact(rec) + "\n";
        std::fstream f(path, std::ios::in | std::ios::out | std::ios::binary | std::ios::app);
        if(!f) { std::ofstream o(path, std::ios::binary); o << line; return; }
        f.seekg(0, std::ios::end);
        std::streamoff n = f.tellg();
        if(n > 0) {
            f.seekg(n - 1);
            char c;
            f.get(c);
            if(c != '\n') line = "\n" + line;
        }
        f.clear();
        f.seekp(0, std::ios::end);
        f << line;
    }

    static J pvs_f(const J &v, int nd = 4) {
        try { return py_round(reg::to_float(v, "f"), nd); } catch(const std::exception &) { return J(); }
    }

    J pre_vwap_size(const J &row, const J &base, double size, std::vector<planner::OrderIntent> &intents) {
        ledger::DayState s = state();
        J st2 = base;
        std::string tk = py_str(row.at("Ticker"));
        for(double f : {extended() ? sf("ext_size_factor") : 1.0, size < 1 ? size : 1.0, hum.size(tk), tox_size_factor(tk)})
            if(f < 1) st2 = scaled(st2, f);
        Opt cap = plan_rules::position_cap(st2, s.start_cash.is_null() ? Opt() : Opt(fnum(s.start_cash, "c")));
        if(cap) st2["max_position_dollars"] = std::min(fnum(st2.at("max_position_dollars"), "d"), *cap);
        double bm = fnum(attr(base, "max_position_dollars"), "d");
        double cut = bm > 0 ? fnum(st2.at("max_position_dollars"), "d") / bm : 1.0;
        st2["max_position_dollars"] = fnum(attr(st2, "runner_position_dollars"), "r") * std::max(0.0, std::min(1.0, cut));
        intents = planner::entry_intents(row, strategy::FULL, st2, day, extended() ? "ALL" : "CORE");
        return st2;
    }

    // the trader's member state a shadow check may touch, put back afterwards (_side_effect_free)
    int quiet = 0;
    template <class F> void side_effect_free(F &&fn) {
        auto a1 = pre_memo; auto a2 = pre_info; auto a3 = score_seen; auto a4 = override_seen; auto a5 = align_now; auto a6 = bounce_now;
        auto a7 = explosive_now; auto a8 = bars_; auto a9 = stale_seen; auto a10 = pattern_warned; auto a11 = tech_seen; auto a12 = htf_seen;
        auto a13 = candle_passed; auto a14 = explosive_memo; auto a15 = adv_memo; auto a16 = vwap_memo; auto a17 = themes;
        quiet++;
        try { fn(); } catch(...) {}
        quiet--;
        pre_memo = a1; pre_info = a2; score_seen = a3; override_seen = a4; align_now = a5; bounce_now = a6; explosive_now = a7; bars_ = a8;
        stale_seen = a9; pattern_warned = a10; tech_seen = a11; htf_seen = a12; candle_passed = a13; explosive_memo = a14; adv_memo = a15;
        vwap_memo = a16; themes = a17;
    }

    J pre_vwap_gates(const std::string &ticker, const J &row, const J &last, const std::vector<planner::OrderIntent> &intents, const J &st2,
                     const J &base, J &news) {
        J out = J::object();
        ledger::DayState s = state();
        auto check = [&](const char *name, const std::function<std::string()> &fn) {
            std::string why;
            try { why = fn(); } catch(const std::exception &e) { why = "check failed: " + mtf_feed::py_str_error(e); }
            if(!why.empty()) out[name] = why;
        };
        side_effect_free([&] {
            check("kill", [&] { return kill->tripped() ? std::string("kill switch tripped") : std::string(); });
            check("traded", [&] { return s.tickers_traded().count(ticker) ? std::string("already traded today") : std::string(); });
            check("locked_out", [&] { return (risk::locked_out(s, ticker, phase) || !ledger::ticker_rejects(s, ticker, phase, "entry").empty()) ? std::string("broker refused it this session") : std::string(); });
            check("pre_buy", [&] { return pre_buy_why(ticker, &row, last, entry_type(row)); });
            check("human", [&] { return hum.blocked(ticker); });
            check("eligible", [&] { return eligible_of(row, base); });
            check("news", [&] { return gate_reason(ticker, "long", phase_j(), row); });
            check("price_tier", [&] { return price_tier_reason(ticker, row, last); });
            if(py_truthy(attr_or(base, "tech_gate", J(true))) || py_truthy(attr(base, "news_tech_gate"))) check("tech", [&] { return tech_reason(row, ticker, last, base); });
            check("runner", [&] { return runner_hod_closed(&row); });
            check("positions", [&] {
                auto rs = risk::check_entry(intents, row, s, st2, Opt(), prices);
                std::string j;
                for(size_t k = 0; k < rs.size(); k++) j += (k ? "; " : "") + rs[k];
                return j;
            });
            try { news["strict_gate"] = news_gate_of().reason(J(ticker), "long", phase_j(), true); }
            catch(const std::exception &e) { news["strict_gate"] = "check failed: " + mtf_feed::py_str_error(e); }
        });
        return out;
    }

    void pre_vwap_shadow(const std::string &ticker, const J &hit, const J &base, double size) {
        try {
            J row = hit.at("row"), read = hit.at("read");
            std::string path = pvs_path();
            J last = get(prices, ticker);
            std::vector<planner::OrderIntent> intents;
            J st2 = pre_vwap_size(row, base, size, intents);
            long long shares = 0;
            for(auto &i : intents) shares += i.quantity;
            J entry = pvs_f(get(row, "Buy_Start"));
            J targets = J::array();
            for(const char *k : {"Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Sell_Target_4"}) { J v = pvs_f(get(row, k)); if(!v.is_null()) targets.push_back(v); }
            J rec = J{{"time", now.substr(0, 19)}, {"ticker", ticker}, {"session", phase_j()}, {"bar", hit.at("bar")},
                      {"last", pvs_f(!last.is_null() ? last : get(read, "last"))}, {"gain_pct", py_round(fnum(hit.at("gain"), "g"), 2)},
                      {"vwap", pvs_f(get(read, "vwap"))}, {"session_high", pvs_f(get(read, "high"))}, {"pullback_low", pvs_f(get(read, "low"))},
                      {"dollars", (long long)py_round(py_truthy(get(read, "dollars")) ? reg::to_float(read.at("dollars"), "d") : 0.0, 0)},
                      {"entry", entry}, {"stop", pvs_f(get(row, "Stop_Exit"))}, {"target", targets.empty() ? J() : targets[0]}, {"targets", targets},
                      {"reward_risk", pvs_f(get(row, "Reward_Risk"), 2)},
                      {"time_stop_min", py_truthy(attr_or(settings, "runner_time_stop_min", J(0))) ? sf("runner_time_stop_min") : 0.0},
                      {"shares", shares}, {"cost", py_round(double(shares) * (entry.is_null() ? 0.0 : entry.get<double>()), 2)}};
            auto prior = pvs_read(path, ticker, phase);
            std::string kind;
            if(prior.empty()) kind = "entry";
            else {
                const J &lst = prior.back();
                long long ups = 0;
                for(auto &p : prior) if(eq(p, "kind", "update")) ups++;
                if(py_eq(get(lst, "bar"), get(rec, "bar"))) kind = "";
                else if(py_eq(get(lst, "entry"), get(rec, "entry")) && py_eq(get(lst, "stop"), get(rec, "stop"))) kind = "";
                else if(ups >= 12) kind = "";
                else kind = "update";
            }
            if(kind.empty()) return;
            J news = J::object();
            J gates = pre_vwap_gates(ticker, row, last, intents, st2, base, news);
            rec["kind"] = kind;
            rec["would_refuse"] = gates;
            rec["would_place"] = gates.empty();
            auto sv = [&](const char *k) -> J { J v = get(row, k); std::string s = py_truthy(v) ? py_str(v) : ""; return s.empty() ? J() : J(s); };
            J ns = J::object();
            ns["hot_rating"] = sv("News_Hot_Rating");
            ns["hot_time"] = sv("News_Hot_Time");
            J title = sv("News_Hot_Title");
            ns["hot_title"] = title.is_null() ? J() : J(news_gate::cp_slice(title.get<std::string>(), 0, 160));
            if(ns["hot_title"] == J("")) ns["hot_title"] = nullptr;
            ns["exempt"] = py_truthy(attr_or(settings, "list_runner_vwap_news_exempt", J(true)));
            ns["gate"] = py_str(get(gates, "news").is_null() ? J("") : gates.at("news"));
            ns["strict_gate"] = py_truthy(get(news, "strict_gate")) ? py_str(news.at("strict_gate")) : std::string();
            J nf = J::object();
            for(auto it = ns.begin(); it != ns.end(); ++it) if(!(it.value().is_null() || it.value() == J("nan"))) nf[it.key()] = it.value();
            rec["news"] = nf;
            rec["toxicity"] = tox_fields(row);
            pvs_append(path, rec);
        } catch(const std::exception &) {}
    }

    // ---- the step 3 gates

    std::string eligible_of(const J &row, const J &s) {
        std::string why = etf_fast::trader_exclusion(row,
            // the replay: the wall clock, as the Python replay's trader_exclusion (datetime.now()) ages the nightly file
            etf_guard_root.empty() ? flatten_price::et_to_utc(now_s()) : std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(),
            etf_guard_root.empty() ? cache_dir() : etf_guard_root, "", etf_overrides_path,
                                                     py_truthy(attr_or(s, "etf_unnamed_refuse", J())));
        return planner::eligible(row, s, why);
    }
    std::string etf_guard_root;                 // the ETF guard's data root (replay: etf_fast::trader_root(), with the wall clock); '' = cache_dir()
    std::string etf_overrides_path = [] {
        const char *e = std::getenv("OSA_ETF_OVERRIDES_FILE");
        return std::string(e ? e : "");
    }();

    std::string gate_reason(const std::string &ticker, const std::string &side, const J &ph, const J &row) {
        try {
            bool etf = py_truthy(attr_or(settings, "etf_news_only_exempt", J(false))) && fast_etf(ticker);
            bool vwap = row.is_object() && eq(row, "Entry_State", "List runner VWAP hold") &&
                        settings::pre_vwap_mode(attr_or(settings, "list_runner_pre_vwap", J("off"))) != "off" &&
                        py_truthy(attr_or(settings, "list_runner_vwap_news_exempt", J(true)));
            return news_gate_of().reason(J(ticker), side, ph, !(etf || vwap));
        } catch(const std::exception &) { return ""; }
    }

    std::string price_tier_reason(const std::string &ticker, const J &row, const J &last) {
        double cap = py_truthy(attr_or(settings, "price_tier_max", J(0))) ? sf("price_tier_max") : 0;
        if(cap <= 0 || phase.empty() || (attr_or(settings, "price_tier_sessions", J("all")) == J("pre") && phase != "pre")) return "";
        Opt price;
        for(const J &v : {get(row, "Buy_Start"), last, get(row, "Reference_Price"), get(row, "Close")}) { Opt x = num(v); if(x && *x) { price = x; break; } }
        if(!price || *price <= cap) return "";
        if(explosive::premium_row(row) || explosive::premium_names(cache_dir()).count(pyjson::py_upper(ticker)) || fast_etf(ticker)) return "";
        J exempt = J::array();
        std::string ex = py_truthy(attr_or(settings, "price_tier_exempt", J(""))) ? ss("price_tier_exempt") : "", cur;
        for(size_t i = 0; i <= ex.size(); i++) {
            if(i == ex.size() || ex[i] == ',') { std::string x = strip(cur); if(!x.empty()) exempt.push_back(x); cur.clear(); }
            else cur += ex[i];
        }
        if(!explosive::exempt_slot(row, exempt).empty()) return "";
        return "price tier: over $" + fmt_g(cap) + ", not premium (" + fmt("%.2f", *price) + ")";
    }

    std::map<std::string, J> vwap_memo;
    J fuel_shadow(const std::string &ticker, int full, Opt max_stale = Opt()) {
        try { return pre_buy::fuel_shadow(tb_frame(mtf_feed::today_bars(cache_dir(), ticker, now)), now, full, max_stale); }
        catch(const std::exception &) { J o = J::object(); for(const char *k : {"vwap_ext_gt8", "full_size_after_peak", "vwap_ext_pct", "burst_age_min", "min_since_peak", "pct_under_peak"}) o[k] = nullptr; return o; }
    }
    std::pair<std::string, bool> vwap_ext_gate(const std::string &ticker, Opt buy = Opt()) {
        double limit = py_truthy(attr_or(settings, "vwap_ext_block_pct", J(0))) ? sf("vwap_ext_block_pct") : 0;
        if(limit <= 0) return {"", false};
        std::string key = pyjson::py_upper(ticker) + "|" + now.substr(0, 16);
        if(!vwap_memo.count(key)) { J fs = fuel_shadow(ticker, -1); vwap_memo[key] = get(fs, "vwap_ext_pct"); vwap_memo[key + "|vwap"] = get(fs, "vwap"); }
        // personal 11/30/2026 "we never buy above VWAP": the price we pay counts, not only the last close (DOGZ: last
        // close 0.09% under the VWAP, the buy 0.445 2.9% over it)
        const J &vw = vwap_memo[key + "|vwap"];
        if(buy && *buy > 0 && vw.is_number() && fnum(vw, "v") > 0 && *buy > fnum(vw, "v") * (1 + limit / 100)) {
            double over = 100 * (*buy / fnum(vw, "v") - 1);
            if(attr_or(settings, "vwap_ext_block_mode", J("block")) == J("half")) return {"", true};
            return {"step3 vwap_ext buy " + fmt("%.4g", *buy) + " " + fmt("%.2f", over) + "% over the VWAP " + fmt("%.4g", fnum(vw, "v")) + " (> " + fmt_g(limit) + "%)", false};
        }
        const J &ext = vwap_memo[key];
        if(ext.is_null() || fnum(ext, "e") <= limit) return {"", false};
        if(attr_or(settings, "vwap_ext_block_mode", J("block")) == J("half")) return {"", true};
        return {"step3 vwap_ext " + fmt("%.2f", fnum(ext, "e")) + "% > " + fmt_g(limit) + "%", false};
    }

    std::string halt_guard_reason(const std::string &ticker) {
        if(!st("halt_guard")) return "";
        auto halts = halt_items(ticker);
        if(halts.empty()) return "";
        std::string title = py_str(get(halts[0], "title"));
        if(title.find("resumed") == std::string::npos) return "step3 halt: halted (" + news_gate::cp_slice(title, 0, 80) + ")";
        double n = py_truthy(attr_or(settings, "halt_guard_resume_min", J(0))) ? sf("halt_guard_resume_min") : 0;
        Opt resumed = resume_time(halts[0]);
        if(resumed && *resumed > now_s()) return "step3 halt: halted (resumes at " + secs_iso(*resumed).substr(11, 8) + " ET)";
        if(n <= 0 || !resumed) return "";
        double age = (now_s() - *resumed) / 60;
        if(age < n) return "step3 halt: resumed " + ago(age) + " ago (halt_guard_resume_min " + fmt_g(n) + ")";
        return "";
    }

    J tech_seen = J::object(), htf_seen = J::object();

    std::string tech_reason(const J &row, const std::string &ticker, const J &last, const J &s) {
        const auto &pb = plan_bars(ticker);
        if(!pb || pb->empty()) {
            const J &listed = get(row, "Tech_Pass");
            if(listed == J(false) || (!listed.is_null() && py_str(listed) == "False"))
                return py_truthy(get(row, "Tech_Refusal")) ? py_str(row.at("Tech_Refusal")) : std::string("technical check failed on the list");
            return "";
        }
        mtf::TB tb;
        for(size_t i = 0; i < pb->size(); i++) tb.push(entry_discipline::naive_et(pb->t[i]), pb->o[i], pb->h[i], pb->l[i], pb->c[i], pb->v[i]);
        J out = techcheck::evaluate(row, phase, s, now_s(), tb, num(last));
        tech_seen[ticker] = J{{"pass", py_truthy(get(out, "Tech_Pass"))}, {"reasons", get(out, "Tech_Reasons")},
                              {"refusal", py_truthy(get(out, "Tech_Refusal")) ? out.at("Tech_Refusal") : J("")}};
        J pm = attr_or(settings, "pattern_mode", J("off"));
        std::string pmode = lower(py_truthy(pm) ? py_str(pm) : "off");
        if(!py_truthy(get(out, "Tech_Pass")) && (pmode == "all" || pmode == "edge")) {
            J filled = candle_fill(out, ticker, *pb, s);
            if(py_truthy(filled) && py_truthy(get(filled, "Tech_Pass"))) { candle_passed.insert(ticker); return ""; }
        }
        return py_truthy(get(out, "Tech_Pass")) ? std::string() : py_str(get(out, "Tech_Refusal"));
    }

    J candle_fill(const J &out, const std::string &ticker, const Frame &bars, const J &s) {
        J pc;
        try {
            auto cached = pattern_frame(ticker);
            Frame full = plan_rules::bars_to(cached ? *cached : bars, now);
            Frame td = frame_where(full, [&](size_t i) { return full.t[i].substr(0, 10) == day; });
            pc = patterns::candle_checks(runner::phase_bars(td, phase));
        } catch(const std::exception &) { return J(); }
        J detail = py_truthy(get(out, "Tech_Detail")) ? out.at("Tech_Detail") : J::object();
        std::vector<std::string> changed;
        for(const char *c : {"vwap", "hold", "rvol", "higher_lows"}) {
            J d = detail.contains(c) ? detail.at(c) : J::array({"na", nullptr});
            if(d[0] == J("na") && (get(pc, c) == J("pass") || get(pc, c) == J("fail"))) changed.push_back(c);
        }
        if(changed.empty()) return J();
        for(auto &c : changed) detail[c] = J::array({pc.at(c), nullptr});
        std::map<std::string, techcheck::Check> dm;
        for(auto it = detail.begin(); it != detail.end(); ++it) dm[it.key()] = techcheck::Check{py_str(it.value()[0]), it.value().size() > 1 ? it.value()[1] : J()};
        for(const auto &c : techcheck::CHECKS()) if(!dm.count(c)) dm[c] = techcheck::Check{"na", J()};
        J filled = techcheck::verdict(dm, s);
        std::vector<std::string> parts;
        if(py_truthy(get(filled, "Tech_Reasons"))) parts.push_back(py_str(filled.at("Tech_Reasons")));
        if(py_truthy(get(pc, "reasons"))) for(const auto &r : pc.at("reasons")) if(py_truthy(r)) parts.push_back(py_str(r));
        std::string j;
        for(size_t k = 0; k < parts.size(); k++) j += (k ? "; " : "") + parts[k];
        filled["Tech_Reasons"] = j;
        return filled;
    }

    std::string candle_gate(const std::string &ticker) {
        auto bars = pattern_frame(ticker);
        if(!bars) {
            const auto &pb = plan_bars(ticker);
            if(!pb || pb->empty()) return "";
            bars = plan_rules::bars_to(*pb, now);
        }
        double t_now = now_s();
        Frame closed = frame_where(*bars, [&](size_t i) { return ts(*bars, i) + 60 <= t_now; });
        std::vector<std::string> names;
        for(const auto &i : keep_patterns(patterns::pattern_checks(ticker, day, closed, J::array({"5m"}), 2)))
            if(eq(i, "verdict", "EDGE") && pattern_use(i) == "exit") names.push_back(py_str(i.at("name")) + "@5m");
        if(names.empty()) return "";
        std::string j;
        for(size_t k = 0; k < names.size(); k++) j += (k ? "," : "") + names[k];
        return "exit candle at entry: " + j;
    }

    std::string htf_reason(const std::string &ticker, const J &last, const J &base) {
        J ctx;
        try {
            auto pair = mtf_feed::htf_fetch({ticker}, day, fs::path(news_root()).parent_path().string(), io.bars_many).at(ticker);
            htf::HB d = htf::from_bars(pair.first), h = htf::from_bars(pair.second);
            double price = py_truthy(last) ? fnum(last, "l") : (h.c.empty() ? throw RuleError("IndexError: single positional indexer is out-of-bounds") : h.c.back());
            ctx = htf::context_at(ticker, now, price, d, h);
        } catch(const std::exception &) { return ""; }
        htf_seen[ticker] = ctx;
        std::string why = htf::htf_blocks(ctx, fnum(attr(base, "htf_resistance_pct"), "h"));
        return why.empty() ? "" : "higher timeframe: " + why;
    }

    std::string no_catalyst_reason(const std::string &ticker, const J &row, const J &last) {
        try {
            J info = get(pre_info, pyjson::py_upper(ticker));
            if(!info.is_object()) info = J::object();
            Opt price = py_truthy(last) ? Opt(fnum(last, "l")) : num(get(row, "Close"));
            mtf::TB m1 = mtf_feed::today_bars(cache_dir(), ticker, now);
            std::optional<Frame> b5;
            if(!m1.empty()) b5 = tb_frame(mtf::resample(m1, 5, now_s()));
            J grid = mtf_on() ? mtf_of(ticker) : J();
            return pre_buy::no_catalyst_reason(info, price, b5 ? *b5 : Frame(), turnover(ticker, row), grid, pre_buy::Limits::from_settings(settings));
        } catch(const std::exception &) { return ""; }
    }

    std::string candle_closed() {
        if(st("candle_kill")) return "candle_kill is on: no new candle entries";
        long long n = (long long)model_entries("candle").size();
        if(sf("candle_max_entries") > 0 && n >= (long long)sf("candle_max_entries"))
            return std::to_string(n) + " candle entries today (candle_max_entries " + py_str(attr(settings, "candle_max_entries")) + ")";
        return "";
    }
    std::string china_closed() {
        if(st("china_timing_kill")) return "china_timing_kill is on: no new China timing entries";
        long long n = (long long)model_entries(china_timing::CHINA).size();
        if(sf("china_timing_max_entries") > 0 && n >= (long long)sf("china_timing_max_entries"))
            return std::to_string(n) + " China timing entries today (china_timing_max_entries " + py_str(attr(settings, "china_timing_max_entries")) + ")";
        J ends = J::object();
        for(auto &kv : SESSION_ENDS) ends[kv.first] = kv.second;
        return china_timing::session_room(now, phase, settings, ends);
    }
    std::string runner_hod_closed(const J *row = nullptr) {
        std::string ph = row && eq(*row, "Carried_From", "pre") ? "pre" : phase;
        if(st("runner_kill")) return "runner_kill is on: no new runner entries";
        const J &rs = attr(settings, "runner_sessions");
        if(py_truthy(rs)) {
            bool in = false;
            std::string list;
            for(const auto &x : rs) { if(x == J(ph)) in = true; list += (list.empty() ? "" : ", ") + py_str(x); }
            if(!in) return "not in runner_sessions (" + list + ")";
        }
        long long n = (long long)runner_hod_entries().size();
        if(sf("runner_max_entries") > 0 && n >= (long long)sf("runner_max_entries"))
            return std::to_string(n) + " runner entries today (runner_max_entries " + py_str(attr(settings, "runner_max_entries")) + ")";
        return "";
    }

    std::string chase_reason(const std::string &ticker, const J &last, const J &base) {
        const auto &pb = plan_bars(ticker);
        if(!pb || pb->empty()) return "";
        Frame full = plan_rules::bars_to(*pb, now);
        double t_now = now_s();
        Frame b5 = frame_where(full, [&](size_t i) { return ts(full, i) + 300 <= t_now; });
        if(py_truthy(attr(base, "momentum_fade_block"))) {
            std::string why = plan_rules::momentum_fade(b5, fnum(attr(base, "momentum_fade_move_pct"), "m"), (long long)fnum(attr(base, "momentum_fade_decline_bars"), "d"));
            if(!why.empty()) return why;
        }
        if(py_truthy(attr(base, "extended_requires_pullback")) && py_truthy(last))
            return plan_rules::extended_wait(b5, fnum(last, "l"), fnum(attr(base, "extended_wait_ext_pct"), "e"), fnum(attr(base, "extended_wait_near_pct"), "n"));
        return "";
    }

    std::set<std::string> bought_tickers(const J &s) {
        ledger::DayState stt = state();
        std::vector<std::pair<std::string, std::string>> first;
        for(const auto &r : ledger.records) {
            if(!eq(r, "event", "status") || !(py_truthy(get(r, "filled_qty")) && reg::to_float(r.at("filled_qty"), "q") > 0)) continue;
            const J *o = stt.orders.find(py_str(get(r, "client_order_id")));
            if(o && py_truthy(*o) && eq(*o, "purpose", "entry")) {
                std::string t = py_str(o->at("ticker"));
                bool have = false;
                for(auto &f : first) if(f.first == t) have = true;
                if(!have) first.push_back({t, py_str(r.at("time"))});
            }
        }
        std::set<std::string> out;
        bool sess = attr(s, "max_tickers_scope") == J("session");
        for(auto &f : first) if(!sess || risk::session_of(f.second, osacal::close_minute(day, io.closes)) == phase) out.insert(f.first);
        return out;
    }
    std::set<std::string> news_tickers() const {
        std::set<std::string> out;
        for(const auto &r : ledger.records) if(eq(r, "event", "news_entry")) out.insert(py_str(r.at("ticker")));
        return out;
    }
    long long trade_count(const J &s, bool news, const std::set<std::string> *book) {
        std::set<std::string> bought = bought_tickers(s);
        if(book && !book->empty()) for(auto &t : *book) bought.erase(t);
        if(py_truthy(attr(s, "news_outside_trade_counts"))) {
            if(news) bought.clear();
            else for(auto &t : news_tickers()) bought.erase(t);
        }
        return (long long)bought.size();
    }

    // The 11/23 book rules gates (Trader._book_gate): max_losses_per_day, no_reentry_after_stop, max_stop_pct and
    // min_entry_reward_risk. A refusal reason, "" when the buy may go on (also without the levels it needs).
    std::string book_gate(const std::string &ticker, const J &row, const std::vector<planner::OrderIntent> &intents, const ledger::DayState &st_) {
        std::vector<std::string> lost;
        for(const auto &k : st_.holdings.keys) {
            const ledger::Holding &h = *st_.holdings.find(k);
            if(h.bought > 0 && h.shares() == 0 && h.realized() < 0) lost.push_back(k);
        }
        long long ml = (long long)sf("max_losses_per_day");
        if(ml > 0 && (long long)lost.size() >= ml)
            return std::to_string(lost.size()) + " losing trades today (max_losses_per_day " + std::to_string(ml) + ")";
        if(py_truthy(attr(settings, "no_reentry_after_stop")) && std::find(lost.begin(), lost.end(), ticker) != lost.end())
            return ticker + " closed at a loss today (no_reentry_after_stop)";
        double msp = sf("max_stop_pct"), mrr = sf("min_entry_reward_risk");
        if(!(msp > 0 || mrr > 0)) return "";
        double q = 0, qp = 0;
        for(auto &i : intents) if(i.limit_price && *i.limit_price && i.quantity > 0) { q += double(i.quantity); qp += double(i.quantity) * *i.limit_price; }
        Opt stop = num(get(row, "Stop_Exit"));
        if(q <= 0 || !stop || !*stop) return "";
        double avg = qp / q;
        if(avg <= *stop) return "";
        double dist = (avg - *stop) / avg * 100;
        if(msp > 0 && dist > msp && !first_pullback_row(row))         // runner_first_pullback: runner_fp_max_stop_pct instead
            return "stop " + fmt("%.4g", *stop) + " is " + fmt("%.1f", dist) + "% under the average buy " + fmt("%.4g", avg) + " (max_stop_pct " + fmt_g(msp) + ")";
        Opt t1 = num(get(row, "Sell_Target_1"));
        std::string tname = "Target 1";
        // SIP review 12/07 rank 14 (BWAY, DNLI, CORT, HROW refused at 0.6-1.2 to a 15 min target; the 30-day replay: the
        // stocks this gate refused did +0.44% vs -0.22% for the buys): a news play measures its reward to Target 2, the
        // catalyst's measured move (the cone's q90 / one more step), when news_entry_rr_target is "t2"
        if(planner::news_pick(row) && ss("news_entry_rr_target") == "t2") {
            Opt t2 = num(get(row, "Sell_Target_2"));
            if(t2 && *t2 && (!t1 || *t2 > *t1)) { t1 = t2; tname = "Target 2 (news)"; }
        }
        if(mrr > 0 && t1 && *t1) {
            double rr = (*t1 - avg) / (avg - *stop);
            if(rr < mrr)
                return "reward:risk " + fmt("%.2f", rr) + " to " + tname + " " + fmt("%.4g", *t1) + " (min_entry_reward_risk " + fmt_g(mrr) + ")";
        }
        return "";
    }

    std::string rules_gate(const std::string &ticker, const J &row, const J &last, const std::string &etype) {
        auto types = [](const J &v) {
            std::set<std::string> out;
            std::string s = py_truthy(v) ? py_str(v) : "", cur;
            for(size_t i = 0; i <= s.size(); i++) {
                if(i == s.size() || s[i] == ',') { std::string x = strip(cur); if(!x.empty()) out.insert(x); cur.clear(); }
                else cur += s[i];
            }
            return out;
        };
        if(types(attr_or(settings, "entry_types_off", J(""))).count(etype)) return "entry type " + etype + " off (entry_types_off)";
        J uj = attr_or(settings, "regular_entry_not_before", J("09:30"));
        std::string until = py_truthy(uj) ? py_str(uj) : "09:30";
        if(phase == "regular" && until > "09:30" && risk::in_window(now, "09:30", until) && !types(attr_or(settings, "regular_entry_not_before_exempt", J(""))).count(etype))
            return "no new regular-session " + etype + " entry before " + until + " (regular_entry_not_before)";
        double limit = py_truthy(attr_or(settings, "big_day_gain_pct", J(0))) ? sf("big_day_gain_pct") : 0;
        if(limit <= 0) return "";
        try {
            const auto &pb = plan_bars(ticker);
            auto td = explosive::today(pb ? *pb : Frame(), now);
            if(td.f.empty()) return "";
            Opt pc = explosive_daily(ticker).second;
            if(!pc || !*pc) pc = explosive::prev_close(pb ? *pb : Frame(), now);
            double price = py_truthy(last) ? fnum(last, "l") : td.f.c.back();
            double high = std::max(td.hod.back(), price);
            if(!pc || !*pc || (high / *pc - 1) * 100 <= limit) return "";
            double off = (1 - price / high) * 100;
            if(off >= sf("big_day_gain_pullback_pct")) return "";
            double vwap = td.vwap.back();
            if(st("big_day_gain_vwap_ok") && price < vwap) return "";
            return "big day gain: high " + fmt("%.4g", high) + " is +" + fmt("%.0f", (high / *pc - 1) * 100) + "% over the previous close " + fmt("%.4g", *pc) +
                   ", the price " + fmt("%.4g", price) + " only " + fmt("%.1f", off) + "% under it (big_day_gain_pullback_pct " + fmt_g(sf("big_day_gain_pullback_pct")) + ")";
        } catch(const std::exception &) { return ""; }
    }

    std::string discipline(const std::string &ticker, const J &row, const J &last, const std::vector<planner::OrderIntent> &intents, const std::string &etype) {
        J mj = attr_or(settings, "entry_discipline", J("off"));
        std::string dm = lower(strip(py_truthy(mj) ? py_str(mj) : "off"));
        if((dm != "shadow" && dm != "on") || phase.empty()) return "";
        try {
            Frame m1 = tb_frame(mtf_feed::today_bars(cache_dir(), ticker, now));
            Opt lo;
            for(auto &i : intents) if(i.limit_price && *i.limit_price && (!lo || *i.limit_price < *lo)) lo = i.limit_price;
            J price = lo ? J(*lo) : last;
            J verdicts = entry_discipline::evaluate(row, phase, price, m1, now, settings);
            for(const auto &v : verdicts) {
                const J *prior = nullptr;
                for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
                    if(eq(*it, "event", "discipline_shadow") && get(*it, "ticker") == J(ticker) && py_eq(get(*it, "rule"), get(v, "rule"))) { prior = &*it; break; }
                J tg = J::array();
                for(auto &x : entry_discipline::tags(v)) tg.push_back(x);
                if(prior && py_eq(get(*prior, "would"), get(v, "would")) && py_eq(get(*prior, "tags"), tg) && get(*prior, "session") == J(phase)) continue;
                append("discipline_shadow", J{{"ticker", ticker}, {"mode", dm}, {"session", phase}, {"entry_type", etype}, {"rule", get(v, "rule")},
                                              {"would", get(v, "would")}, {"reasons", get(v, "reasons")}, {"tags", tg},
                                              {"enforce", py_truthy(get(v, "enforce")) && dm == "on"}, {"numbers", get(v, "numbers")}});
            }
            return dm == "on" ? entry_discipline::refusal(verdicts) : "";
        } catch(const std::exception &) { return ""; }
    }

    std::map<std::string, std::string> themes;
    std::string theme_of(const std::string &ticker, const J &row) {
        std::string key = pyjson::py_upper(ticker) + "|" + day;
        auto it = themes.find(key);
        if(it != themes.end() && !it->second.empty()) return it->second;
        std::string theme;
        try {
            J fx = finviz_facts_of(ticker);
            if(!fx.is_object()) fx = J::object();
            auto cf = china_timing::china_of(py_truthy(row) ? row : J::object(), fx);
            if(!cf.first.empty()) theme = "china_small_cap";
            else {
                auto clean = [](const J &v) { std::string s = v.is_null() ? "" : py_str(v); std::string l = lower(strip(s)); return (l.empty() || l == "nan" || l == "none" || l == "-") ? std::string() : strip(s); };
                std::string industry = clean(get(row, "Industry"));
                if(industry.empty()) industry = clean(get(fx, "Industry"));
                std::string sector = clean(get(row, "Sector"));
                if(sector.empty()) sector = clean(get(fx, "Sector"));
                sector = lower(sector);
                theme = lower(industry) == "exchange traded fund" ? "fund" : sector == "financial services" ? "financial" : sector;
            }
        } catch(const std::exception &) {}
        themes[key] = theme;
        return theme;
    }

    std::string theme_gate(const std::string &ticker, const J &row, const ledger::DayState &s) {
        long long cap = py_truthy(attr_or(settings, "max_positions_per_theme", J(0))) ? (long long)sf("max_positions_per_theme") : 0;
        if(cap <= 0) return "";
        try {
            std::string t = pyjson::py_upper(ticker);
            std::set<std::string> held;
            for(auto &h : s.held()) held.insert(pyjson::py_upper(h.first));
            if(held.count(t)) return "";
            std::string theme = theme_of(ticker, row);
            if(theme.empty()) return "";
            std::set<std::string> others = held;
            std::string entry = "entry";
            for(const J *o : s.open_orders(nullptr, &entry)) others.insert(pyjson::py_upper(py_str(o->at("ticker"))));
            others.erase(t);
            std::vector<std::string> same;
            for(auto &x : others) if(theme_of(x, J()) == theme) same.push_back(x);
            if((long long)same.size() >= cap) {
                std::string j;
                for(size_t k = 0; k < same.size(); k++) j += (k ? ", " : "") + same[k];
                return "theme cap: " + std::to_string(same.size()) + " " + theme + " positions already open or working (" + j + "; max_positions_per_theme " +
                       std::to_string(cap) + ")";
            }
        } catch(const std::exception &) {}
        return "";
    }

    // ---- the forecast cone

    std::optional<std::pair<std::pair<std::string, double>, J>> cone_memo;
    J cone_doc() {
        std::string path = full_path(cone_gate::cone_path((fs::path(paths.data_dir) / "screeners" / "sip" / "reports").string()));
        double mt;
        try { mt = facts::mtime(path); if(!mt) { struct stat sb; if(::stat(path.c_str(), &sb) != 0) return J(); } } catch(const std::exception &) { return J(); }
        struct stat sb;
        if(::stat(path.c_str(), &sb) != 0) return J();
        if(cone_memo && cone_memo->first.first == path && cone_memo->first.second == mt) return cone_memo->second;
        J doc = cone_gate::read_doc(path);
        cone_memo = std::make_pair(std::make_pair(path, mt), doc);
        return doc;
    }

    std::tuple<std::vector<planner::OrderIntent>, std::string, J> cone_check(const std::string &ticker, const J &row, const std::vector<planner::OrderIntent> &intents) {
        std::string cmode = ss("cone_mode");
        Opt entry;
        cone_gate::ConeDecision d;
        try {
            J plan_mtime;
            struct stat sb;
            std::string pp = plan_path();
            if(::stat(pp.c_str(), &sb) == 0) plan_mtime = double(sb.st_mtim.tv_sec) + double(sb.st_mtim.tv_nsec) * 1e-9;
            for(auto &i : intents) if(i.limit_price && *i.limit_price && (!entry || *i.limit_price < *entry)) entry = i.limit_price;
            d = cone_gate::decide(cone_doc(), ticker, row, opt_json(entry), settings, now, day, phase, plan_mtime);
        } catch(const std::exception &e) {
            d = cone_gate::ConeDecision();
            d.decision = cone_gate::NO_CONE;
            std::string w = e.what();
            d.reason = "cone check failed: " + w;
        }
        bool seen = false;
        for(auto it = ledger.records.rbegin(); it != ledger.records.rend(); ++it)
            if(eq(*it, "event", "cone") && get(*it, "ticker") == J(ticker) && get(*it, "stamp") == J(d.stamp) && get(*it, "decision") == J(d.decision) && get(*it, "mode") == J(cmode)) { seen = true; break; }
        if(!seen) append("cone", d.record(ticker, cmode));
        long long before = 0;
        for(auto &i : intents) before += i.quantity;
        auto ap = cone_gate::apply(d, intents, cmode);
        long long after = 0;
        for(auto &i : ap.first) after += i.quantity;
        if(after > before || ap.first.size() > intents.size()) return {intents, "", row};
        if(!ap.second.empty()) return {ap.first, ap.second, row};
        J nw = cone_gate::apply_row(d, row, opt_json(entry), cmode);
        Opt t1 = num(get(row, "Sell_Target_1")), t1n = num(get(nw, "Sell_Target_1"));
        Opt buy = entry && *entry ? entry : num(get(row, "Buy_Start"));
        if(nw != row && !(t1 && *t1 && t1n && *t1n && buy && *buy && *buy < *t1n && *t1n < *t1 && py_eq(get(nw, "Stop_Exit"), get(row, "Stop_Exit")))) nw = row;
        return {ap.first, ap.second, nw};
    }

    // ---- the entry line's evidence

    J emp_record, cf_record;
    std::string emp_day, cf_day;

    void staff_prime(const J &plan) {
        try {
            if(emp_day == day) return;
            bool all = true;
            for(const auto &r : plan) if(!(r.contains("Employees") || r.contains("Tiny_Staff"))) all = false;
            if(all) return;
            const char *m = std::getenv("OSA_CORE_MAIN_DATA");
            std::string main = (m && *m) ? m : paths.data_dir;
            emp_record = evidence::employees::read_record(main, now);
            emp_day = day;
        } catch(const std::exception &) {}
    }
    void crowdfunding_prime(const J &plan) {
        try {
            if(cf_day == day) return;
            bool all = true;
            for(const auto &r : plan) if(!r.contains("Crowdfunded_Origin")) all = false;
            if(all) return;
            const char *m = std::getenv("OSA_CORE_MAIN_DATA");
            std::string main = (m && *m) ? m : paths.data_dir;
            cf_record = evidence::crowdfunding::read_record(main, now);
            cf_day = day;
        } catch(const std::exception &) {}
    }
    J staff_fields(const std::string &ticker, const J &row) {
        try {
            long long mx = evidence::employees::max_of(settings);
            if(row.contains("Employees") || row.contains("Tiny_Staff")) return evidence::employees::ledger_fields(row, ticker, J(), mx);
            return evidence::employees::ledger_fields(row, ticker, emp_day == day ? emp_record : J(), mx);
        } catch(const std::exception &) { return J::object(); }
    }
    J crowdfunding_fields(const std::string &ticker, const J &row) {
        try {
            if(row.contains("Crowdfunded_Origin")) return evidence::crowdfunding::ledger_fields(row, ticker, J());
            return evidence::crowdfunding::ledger_fields(row, ticker, cf_day == day ? cf_record : J());
        } catch(const std::exception &) { return J::object(); }
    }

    // The process's similar-setups hook (similar.h hook_for: one per data root and window)
    similar::TraderHook &similar_hook() {
        if(!similar_hook_obj) {
            J d = attr_or(settings, "similar_days", J(5));
            similar_hook_obj = &similar::trader_hook(paths.data_dir, (int)std::trunc(fnum(d, "similar_days")));
        }
        return *similar_hook_obj;
    }

    // similar_setups 'log' (similar.h): one 'similar' ledger line per ticker, decision and summary, written when n, a
    // win count or the top labels change (not on price / age). The past days load in the hook's background thread (no
    // line until then); the decision only reads memory. A log line only: it never changes a decision. Throws only a LedgerWriteError.
    // similar_setups 'gate' (Trader._similar_gate, 11/24): the nearest past setups' win rate refuses the entry or halves
    // it (similar::gate); with the cone's cut the total never goes under half of pre_cone. One 'similar_gate' ledger
    // line per ticker and decision. No answer yet (loading) or too few results: no effect. Never throws (but a ledger
    // write failure).
    // boost (personal 12/10, release gate decision 3): planner::boost_intents, capped by the entry's own `entry_settings` (the
    // trader's ss2: the per-entry max_position_dollars / max_risk_per_trade / share limits the unboosted size had), then
    // `fits` (the cash / position / liquidity checks the unboosted entry passed) re-run on the boosted size; shrinks to
    // fit, else the unboosted size. Before 12/10 it was capped by the base max_position_dollars only, after the checks.
    std::pair<std::vector<planner::OrderIntent>, std::string> similar_gate(const std::string &ticker, const J &row, const J &last,
                                                                           const std::vector<planner::OrderIntent> &intents, long long pre_cone,
                                                                           const J &entry_settings = J(),
                                                                           const std::function<bool(const std::vector<planner::OrderIntent> &)> &fits = {}) {
        try {
            auto r = similar_hook().result(ticker, row, phase, last, now);
            if(!r) return {intents, ""};
            auto g = similar::gate(r->nearest, (long long)sf("similar_gate_min"), sf("similar_skip_win_rate"), sf("similar_half_win_rate"),
                                  sf("similar_boost_win_rate"));
            auto it = similar_gate_seen.find(ticker);
            if(it == similar_gate_seen.end() || it->second != g) {
                similar_gate_seen[ticker] = g;
                append("similar_gate", J{{"ticker", ticker}, {"action", g.first}, {"reason", g.second}});
            }
            if(g.first == "skip") return {intents, g.second};
            if(g.first == "half") {
                long long now_q = 0;
                for(auto &i : intents) now_q += i.quantity;
                double f = now_q ? std::max(0.5, 0.5 * double(pre_cone) / double(now_q)) : 1.0;
                if(f < 1.0) {
                    std::vector<planner::OrderIntent> out;
                    for(auto i : intents) {
                        long long q = (long long)(double(i.quantity) * f);
                        if(0 < q && q <= i.quantity) { i.quantity = q; out.push_back(i); }
                    }
                    return {out, out.empty() ? g.second : std::string()};
                }
            }
            if(g.first == "boost") {
                const J &es = entry_settings.is_object() ? entry_settings : settings;
                double gap = 0;
                if(!intents.empty() && intents[0].session == "ALL") {
                    J gp = attr_or(es, "ext_gap_risk_pct", J(0));
                    if(py_truthy(gp)) gap = fnum(gp, "ext_gap_risk_pct");
                }
                return {planner::boost_intents(intents, sf("similar_boost_factor"), es, num(get(row, "Stop_Exit")), gap, fits), ""};
            }
            return {intents, ""};
        } catch(const LedgerWriteError &) {
            throw;
        } catch(const std::exception &) {
            return {intents, ""};
        }
    }

    void similar_log(const std::string &ticker, const J &row, const J &last, const std::string &decision) {
        try {
            auto line = similar::log_line(similar_hook(), similar_seen, ledger.records, ticker, row, phase, last, now, decision);
            if(line) append("similar", *line);
        } catch(const LedgerWriteError &) {
            throw;      // a failed ledger write ends the run, as every other append (review 11/20)
        } catch(const std::exception &) {}
    }

    // The setup analogs shadow fields of an entry (broker/trader.py _analogs_shadow, osa_sip/analogs shadow_fields;
    // OSA_ANALOGS_SHADOW=on): {} when off, else analog_n / _win / _fade / _ev / _mae / _dist from today's cached 1 minute
    // bars closed by now (osa_analogs/analogs.h shadow_fields: the 50 nearest rows of the analog corpus,
    // $OSA_ANALOGS_DIR, else $OSA_DATA/var/osa_analogs/corpus/<day>.npz, the 20 days before today, an even sample of
    // at most 300,000 rows with default_rng(11)); null fields when there is no answer (no bars, no corpus day, no
    // vector yet). Shadow only: never refuses, never changes an order. Never throws.
    J analogs_shadow(const std::string &ticker, const J &row) {
        if(!analogs::shadow_enabled()) return J::object();
        return analogs_shadow_at(cache_dir(), ticker, row, now);
    }
    // the same for a cache root, ticker, list row and naive ET now (the parity harness calls it directly)
    static J analogs_shadow_at(const std::string &cache_root, const std::string &ticker, const J &row, const std::string &now_iso,
                               size_t max_rows = 300000) {
        try {
            mtf::TB m1 = mtf_feed::today_bars(cache_root, ticker, now_iso);
            patterns::Bars b;
            for(size_t i = 0; i < m1.size(); i++) {
                b.t.push_back(m1.t[i]);
                b.o.push_back(m1.o[i]); b.h.push_back(m1.h[i]); b.l.push_back(m1.l[i]); b.c.push_back(m1.c[i]); b.v.push_back(m1.v[i]);
            }
            // float(row['Prev_Close']) unless None or ''; a text that is not a number -> None (frame_context reads a
            // NaN or a price <= 0 as none)
            Opt pc;
            if(row.is_object()) {
                const J &v = get(row, "Prev_Close");
                if(!v.is_null() && !(v.is_string() && v.get_ref<const std::string &>().empty())) pc = num(v);
            }
            return analogs::shadow_fields(b, now_iso.substr(0, 10), ticker, pc, 50, 20, max_rows);
        } catch(const std::exception &) {
            return J::object();
        }
    }

    J entry_extras(const std::string &ticker, const J &row, const std::string &etype, int full, const J &shares) {
        J out = J::object();
        J fuel = fuel_shadow(ticker, full);          // _depth_shadow: {} without a collector (memory only, never written here)
        try {
            Opt turn = turnover(ticker, row);
            out["mover"] = J{{"turnover_pct_float", opt_json(turn)}};
            if(mtf_on() || score_mode()) {
                J m = mtf_of(ticker);
                J c = mtf::compact(m);
                c["turnover_pct_float"] = opt_json(turn);
                out["mtf"] = c;
                J sc = get(score_seen, pyjson::py_upper(ticker));
                if(!py_truthy(sc)) sc = score_info(ticker, row, get(prices, ticker), etype);
                J pb = J::object();
                for(const char *k : {"type", "score", "threshold", "parts", "components", "daily_bearish", "exits"}) if(sc.contains(k)) pb[k] = sc.at(k);
                out["pre_buy"] = pb;
                out["shadow"] = pre_buy::shadow(m, num(get(prices, ticker)), turn, pre_buy::Limits::from_settings(settings));
            }
        } catch(const std::exception &) {}
        J sh = py_truthy(get(out, "shadow")) ? out.at("shadow") : J::object();
        for(auto it = fuel.begin(); it != fuel.end(); ++it) sh[it.key()] = it.value();
        J an = analogs_shadow(ticker, row);
        for(auto it = an.begin(); it != an.end(); ++it) sh[it.key()] = it.value();
        out["shadow"] = sh;
        out = merge(out, book_narrative(ticker, get(prices, ticker), shares, "BUY", "entry", get(row, "Stop_Exit")));
        out = merge(out, staff_fields(ticker, row));
        out = merge(out, crowdfunding_fields(ticker, row));
        return out;
    }

    // ---- news slots, the news book's room and its order timing

    std::map<std::string, std::pair<std::vector<news_slots::Bar>, std::string>> slot_bars;
    long long slot_n = 0;
    double slot_start = -1;

    std::pair<bool, J> news_slot(const J &row, const std::string &ticker, const J &last, const ledger::DayState &s, const J &base) {
        std::vector<std::string> open;
        std::string entry = "entry";
        std::set<std::string> working;
        for(const J *o : s.open_orders(nullptr, &entry)) working.insert(py_str(o->at("ticker")));
        for(auto &t : slot_tickers()) if(held_of(s, t) || working.count(t)) open.push_back(t);
        long long ns = (long long)fnum(attr(base, "news_slots"), "n");
        if((long long)open.size() >= ns) {
            std::sort(open.begin(), open.end());
            std::string j;
            for(size_t k = 0; k < open.size(); k++) j += (k ? ", " : "") + open[k];
            return {false, J("all " + py_str(attr(base, "news_slots")) + " in use (" + j + ")")};
        }
        Opt price = !last.is_null() ? num(last) : num(get(row, "Buy_Start"));
        std::string why = news_slots::precheck(row, price, base);
        if(!why.empty()) return {false, J(why)};
        if(!slot_bars.count(ticker)) {
            double t0 = std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
            if(slot_start < 0) slot_start = t0;
            double spent = t0 - slot_start;
            if(slot_n >= 6 || spent >= 30.0) return {false, J("this cycle's " + std::to_string(slot_n) + " volume lookups used (" + fmt("%.0f", spent) + " s): next cycle")};
            slot_n++;
            slot_bars[ticker] = slot_fetch_bars(ticker);
        }
        auto &bs = slot_bars[ticker];
        return news_slots::qualifies(row, price, base, bs.first, now_s(), bs.second);
    }

    // news_slots.fetch_bars: the baseline days from the day's cache file (written once a day), today's bars fetched
    std::pair<std::vector<news_slots::Bar>, std::string> slot_fetch_bars(const std::string &ticker) {
        if(!io.slot_fetch) not_ported("news_slots._fetch (Alpaca / Yahoo 5 minute volumes)");
        fs::path dir = fs::path(var_paths::sip_cache(paths.data_dir)) / "slot_bars";
        fs::path path = dir / day / (ticker + ".json");
        std::optional<std::pair<J, std::string>> cached;
        try {
            J doc = pyjson::read_json(path.string());
            J bars = doc.at("bars");
            for(const auto &x : bars) htf::utc_secs(py_str(x.at(0)));          // datetime.fromisoformat: a bad time is a miss
            cached = std::make_pair(bars, py_str(doc.at("source")));
        } catch(const std::exception &) { cached.reset(); }
        double now_utc = flatten_price::et_to_utc(now_s());
        double day_start = flatten_price::et_to_utc(entry_discipline::naive_et(day + "T04:00:00"));
        if(!cached) {
            cached = io.slot_fetch(ticker, now_utc - 30 * 86400.0, day_start, "1mo");
            if(!cached->first.empty()) {
                // prune_cache: the day folders older than 2 days
                std::string oldest = civil_date(mtf::day_of(now_s()) - 2);
                std::error_code ec;
                if(fs::is_directory(dir, ec))
                    for(const auto &e : fs::directory_iterator(dir, ec)) {
                        std::string n = e.path().filename().string();
                        if(e.is_directory() && n.size() == 10 && n < oldest) fs::remove_all(e.path(), ec);
                    }
                fs::create_directories(path.parent_path(), ec);
                fs::path tmp = path;
                tmp.replace_extension(".tmp");
                { std::ofstream o(tmp); o << dumps_compact(J{{"source", cached->second}, {"bars", cached->first}}); }
                fs::rename(tmp, path, ec);
            }
        }
        auto todays = io.slot_fetch(ticker, day_start, Opt(), "1d");
        std::vector<std::pair<double, double>> all;
        for(const auto &x : cached->first) all.push_back({htf::utc_secs(py_str(x.at(0))), fnum(x.at(1), "v")});
        for(const auto &x : todays.first) all.push_back({htf::utc_secs(py_str(x.at(0))), fnum(x.at(1), "v")});
        std::sort(all.begin(), all.end());
        std::vector<news_slots::Bar> out;
        for(auto &p : all) out.push_back(news_slots::Bar{entry_discipline::utc_to_et(p.first), p.second});
        return {out, todays.second + "; baseline " + cached->second};
    }

    double news_room(const ledger::DayState &s, const J &st2, const std::set<std::string> &book) {
        J c = settled_cash();
        double cash = risk::spendable_cash(s, c.is_null() ? Opt() : Opt(fnum(c, "c")));
        std::vector<double> a, bb;
        for(auto &h : s.held()) if(book.count(h.first)) a.push_back(double(h.second->shares()) * ledger::price_or(prices, h.first, h.second->avg_cost()));
        std::string entry = "entry";
        for(const J *o : s.open_orders(nullptr, &entry))
            if(book.count(py_str(o->at("ticker"))))
                bb.push_back((ledger::f_or0(get(*o, "quantity")) - ledger::f_or0(get(*o, "filled_qty"))) * ledger::f_or0(get(*o, "limit_price")));
        double used = (a.empty() ? 0.0 : py_sum(a)) + (bb.empty() ? 0.0 : py_sum(bb));
        double cap = fnum(attr(st2, "max_total_exposure"), "e");
        if(!s.start_cash.is_null()) cap = std::min(cap, fnum(s.start_cash, "c"));
        return std::max(0.0, std::min(cash, cap - used) * 0.999);
    }

    std::string hot_title(const std::string &ticker) {
        try {
            J doc = pyjson::read_json((fs::path(paths.data_dir) / "news" / "hot" / "hot_list.json").string());
            std::vector<J> items;
            if(py_truthy(get(doc, "items"))) for(const auto &e : doc.at("items")) if(pyjson::py_upper(py_str(get(e, "symbol").is_null() ? J("") : e.at("symbol"))) == ticker) items.push_back(e);
            std::stable_sort(items.begin(), items.end(), [](const J &x, const J &y) {
                return (py_truthy(get(x, "published")) ? py_str(x.at("published")) : "") > (py_truthy(get(y, "published")) ? py_str(y.at("published")) : ""); });
            return items.empty() ? "" : (py_truthy(get(items[0], "title")) ? py_str(items[0].at("title")) : "");
        } catch(const std::exception &) { return ""; }
    }

    void news_ordered(const J &row, long long shares) {
        try {
            std::string published = py_truthy(get(row, "News_Hot_Time")) ? py_str(row.at("News_Hot_Time")) : "";
            double now_utc = std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
            Opt pub;
            if(!published.empty()) pub = htf::utc_secs(published);
            fs::path events = fs::path(news_root()) / "hot" / "events.jsonl";
            std::error_code ec;
            if(!fs::is_directory(events.parent_path(), ec)) return;
            std::time_t tt = (std::time_t)now_utc;
            std::tm g{};
            gmtime_r(&tt, &g);
            char b[32];
            std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%SZ", &g);
            J rec = J{{"event", "ordered"}, {"symbol", row.at("Ticker")}, {"rating", get(row, "News_Hot_Rating")}, {"ordered", b}, {"mode", mode},
                      {"shares", shares}, {"ordered_sec", pub ? J(py_round(now_utc - *pub, 1)) : J()}};
            std::ofstream f(events, std::ios::app);
            f << dumps_compact(rec) << "\n";
        } catch(const std::exception &) {}
    }

    bool news_open() {
        if(news_kill.tripped()) return false;
        const char *dis = std::getenv("OSA_TRADING_DISABLED");
        std::string d = dis ? strip(dis) : "";
        std::error_code ec;
        if(!(d.empty() || d == "0") || (fs::exists(paths.kill_file(), ec) && kill->path() != paths.kill_file())) return false;
        // any trip of the main kill switch stops the news book too (review round 3: a manual, daily loss, order cap or
        // broker-off trip let the news book keep entering)
        if(kill->tripped()) return false;
        return true;
    }

    bool may_reenter(const std::string &ticker, const ledger::DayState &s, const std::set<std::string> &news_set) {
        if(!st("news_unlimited_trades") || !news_set.count(ticker)) return false;
        const ledger::Holding *h = s.holdings.find(ticker);
        if(!h || h->shares() > 0 || !s.open_orders(&ticker).empty()) return false;
        return !(sf("news_max_reentries") > 0 && h->rounds >= (long long)sf("news_max_reentries"));
    }

    double tox_size_factor(const std::string &ticker) {
        if(tox_info()) return 1.0;
        J info = get(pre_info, pyjson::py_upper(ticker));
        if(!info.is_object()) info = J::object();
        try { return std::max(0.0, std::min(1.0, reg::to_float(info.contains("size_factor") ? info.at("size_factor") : J(1.0), "f"))); }
        catch(const std::exception &) { return 1.0; }
    }

    long long tier_shares(const J &row, const J &s2, bool own_model) {
        if(attr_or(settings, "tier_sizing", J("off")) != J("on") || mode == "live" || own_model) return 0;
        Opt buy = num(get(row, "Buy_Start"));
        double cap = py_truthy(attr_or(settings, "price_tier_max", J(0))) ? sf("price_tier_max") : 10.0;
        if(!buy || !*buy || *buy > cap) return 0;
        std::vector<long long> ladder;
        if(py_truthy(attr(settings, "runner_ladder_shares"))) for(const auto &x : attr(settings, "runner_ladder_shares")) if((long long)fnum(x, "x") > 0) ladder.push_back((long long)fnum(x, "x"));
        long long shares = ladder.empty() ? (long long)sf("tier_shares") : ladder[0];
        Opt vol = num(get(row, "Session_Volume"));
        if(!vol || !*vol) vol = num(get(row, "Volume"));
        if(vol && *vol && sf("runner_max_volume_pct") > 0) shares = std::min(shares, (long long)(*vol * sf("runner_max_volume_pct") / 100));
        (void)s2;
        return std::max(0LL, shares);
    }

    J big_gainer_plan(const J &row, bool qualified) {
        if(attr(settings, "big_gainer_exit") != J("on")) return row;
        Opt buy = num(get(row, "Buy_Start")), t1 = num(get(row, "Sell_Target_1"));
        if(!buy || !*buy || !t1 || !*t1) return row;
        Opt gain;
        try {
            const auto &pb = plan_bars(py_str(row.at("Ticker")));
            Frame bf = pb ? *pb : Frame();
            gain = explosive::gain_pct(bf, now, J(), Opt());
            if(!gain) gain = explosive::gain_pct(bf, now, row, explosive_daily(py_str(row.at("Ticker"))).second);
        } catch(const std::exception &) { gain.reset(); }
        if(!qualified && (!gain || *gain < sf("big_gainer_min_gain_pct"))) return row;
        J out = row;
        out["Exit_Plan"] = "partial";
        out["Trail_Cap"] = explosive::cap_level(*buy, settings);
        out["Big_Gainer_Pct"] = opt_json(gain);
        return out;
    }

    std::set<std::string> align_seen;
    bool align_bypass(const std::string &ticker, const J &row, const std::string &why) {
        J mj = attr_or(settings, "align_bypass", J("off"));
        std::string am = mj.is_string() ? mj.get<std::string>() : "";
        if((am != "shadow" && am != "on") || why.rfind("step2 score", 0) != 0 || !py_truthy(row)) return false;
        J exempt = J::array();
        std::string ex = py_truthy(attr_or(settings, "price_tier_exempt", J(""))) ? ss("price_tier_exempt") : "", cur;
        for(size_t i = 0; i <= ex.size(); i++) {
            if(i == ex.size() || ex[i] == ',') { std::string x = strip(cur); if(!x.empty()) exempt.push_back(x); cur.clear(); }
            else cur += ex[i];
        }
        for(const char *k : {"gainer", "news", "etf", "pick", "gainer_screen"}) exempt.push_back(k);
        std::string why_row = explosive::exempt_slot(row, exempt);
        if(why_row.empty()) return false;
        J sc = get(score_seen, pyjson::py_upper(ticker));
        if(!sc.is_object()) sc = J::object();
        double align = 0;
        if(py_truthy(get(sc, "parts"))) for(const auto &p : sc.at("parts")) if(p[0] == J("align")) align = py_truthy(p[1]) ? reg::to_float(p[1], "f") : 0.0;
        J score = get(sc, "score"), th = get(sc, "threshold");
        const J &veto = get(sc, "veto");
        if(score.is_null() || th.is_null() || !(veto.is_null() || veto == J("") || veto == J("align"))) return false;
        double without = py_round(reg::to_float(score, "f") - align, 1);
        bool ok;
        std::string guard;
        if(without < reg::to_float(th, "f")) { ok = false; guard = "score without align " + fmt_g(without) + " < " + fmt_g(reg::to_float(th, "f")); }
        else {
            const auto &pb = plan_bars(ticker);
            auto vg = explosive::vwap_guard(pb ? *pb : Frame(), now, settings);
            ok = vg.first;
            guard = vg.second;
        }
        std::string key = pyjson::py_upper(ticker) + "|" + (ok ? "1" : "0") + "|" + now.substr(11, 5);
        if(!align_seen.count(key)) {
            align_seen.insert(key);
            append("align_bypass", J{{"ticker", ticker}, {"mode", am}, {"passed", ok}, {"spot", why_row}, {"reason", why}, {"score", score}, {"align", align},
                                     {"without_align", without}, {"threshold", th}, {"guard", guard}});
        }
        if(ok && am == "on") { align_now.insert(ticker); return true; }
        return false;
    }

    // entry_type: how an entry was made (the entry line's entry_type)
    static std::string entry_type(const J &row, bool play = false, bool news = false, const J &slot = J()) {
        std::string state = py_truthy(get(row, "Entry_State")) ? py_str(row.at("Entry_State")) : "";
        if(eq(row, "Model", "candle")) return "candle";
        if(eq(row, "Model", "china_timing")) return "china_timing";
        if(eq(row, "Model", "low_bounce")) return "low_bounce";
        if(first_pullback_row(row)) return "runner_first_pullback";
        if(eq(row, "Model", "runner_hod")) return state.rfind("List runner", 0) == 0 ? "list_runner_hod" : "runner_hod";
        if(eq(row, "Model", runner::CONFIRM_BREAK)) return "confirm_break";
        if(!get(row, "Runner_Gain_Pct").is_null()) return "runner_pullback";
        if(play) return "news_play";
        if(py_truthy(slot)) return eq(slot, "slot", "surge") ? "surge_slot" : "news_slot";
        if(state.find("(list runner:") != std::string::npos) return "list_runner_wide";
        return news ? "news_pick" : "plan_limit";
    }

    // ext_stop / regular_min_stop (module functions of trader.py)
    std::pair<J, std::string> ext_stop(const J &row) {
        Opt buy = num(get(row, "Buy_Start")), stop = num(get(row, "Stop_Exit")), t1 = num(get(row, "Sell_Target_1"));
        if(!buy || !stop || *buy <= 0) return {row, ""};
        Opt price = num(get(row, "Reference_Price"));
        if(!price || !*price) price = num(get(row, "Close"));
        if(!price || !*price) price = buy;
        Opt atr = num(get(row, "ATR_14"));
        double need = std::max(sf("ext_min_stop_pct"), (atr && *atr && *price) ? sf("ext_stop_atr_mult") * 100 * *atr / *price : 0.0);
        if(need <= 0 || (*buy - *stop) / *buy * 100 >= need - 1e-9) return {row, ""};
        double wide = strategy::px(*buy * (1 - need / 100));
        if(t1 && py_truthy(attr(settings, "ext_min_reward_risk")) && (*t1 - *buy) / (*buy - wide) < sf("ext_min_reward_risk"))
            return {row, "extended-hours stop " + fmt("%.1f", need) + "% under the buy leaves Target 1 reward / risk " + fmt("%.2f", (*t1 - *buy) / (*buy - wide)) +
                             " under " + fmt_g(sf("ext_min_reward_risk"))};
        J out = row;
        out["Stop_Exit"] = wide;
        return {out, ""};
    }
    // stop_tiers (personal core 11/27: "Stops 3%, 7%, 10%", "The stop level set based on how high the risk is for the
    // ticker and what is realistic for current setup"): the stop goes to the smallest tier at or past the setup's
    // realistic dip: the forecast cone's 10th percentile at 60 min when the cone has the pick (a spike), else the
    // ticker's risk from its daily ATR % (under 6: the first tier, under 15: the second, else the last). Empty: off
    J stop_tier(const J &row) {
        std::string spec = ss("stop_tiers");
        if(spec.empty()) return row;
        std::vector<double> tiers;
        for(size_t a = 0, b; a <= spec.size(); a = b + 1) {
            b = spec.find(',', a);
            if(b == std::string::npos) b = spec.size();
            try { double x = std::stod(spec.substr(a, b - a)); if(x > 0) tiers.push_back(x); } catch(const std::exception &) {}
        }
        std::sort(tiers.begin(), tiers.end());
        Opt buy = num(get(row, "Buy_Start"));
        if(tiers.empty() || !buy || *buy <= 0) return row;
        double need = -1;
        std::string why;
        int ending = 0;                     // the run near its end: Level 2 sellers, the cone leaning down, off the high late
        std::vector<std::string> end_why;
        try {
            J doc = cone_doc();
            const J *pk = cone_gate::pick_of(doc, py_str(row.at("Ticker")));
            if(pk && !py_truthy(get(*pk, "baseline"))) {
                auto hn = cone_gate::horizon(*pk, 60);
                Opt q = hn.second ? num(get(*hn.second, "q10")) : Opt();
                if(q && *q > 0 && *q < *buy) { need = (1 - *q / *buy) * 100; why = "cone 60 min dip " + fmt("%.1f", need) + "%"; }
                std::string fb = py_str(get(get(*pk, "level2"), "full_book"));
                if(fb.rfind("sellers", 0) == 0) { ending++; end_why.push_back("Level 2 " + fb); }
                Opt pu = num(get(*pk, "p_up_60"));
                if(pu && *pu < 0.45) { ending++; end_why.push_back("cone up odds " + fmt("%.0f", *pu * 100) + "%"); }
                Opt off = num(get(get(*pk, "spike"), "off_high_pct")), age = num(get(get(*pk, "spike"), "age_min"));
                if(off && age && *off <= -10 && *age >= 90) { ending++; end_why.push_back(fmt("%.0f", *off) + "% off the high after " + fmt("%.0f", *age) + " min"); }
            }
        } catch(const std::exception &) {}
        if(need < 0) {
            Opt atr = num(get(row, "ATR_Pct"));
            double a = atr ? *atr : 10;
            size_t k = a < 6 ? 0 : a < 15 ? std::min<size_t>(1, tiers.size() - 1) : tiers.size() - 1;
            need = tiers[k];
            why = "ATR " + fmt("%.1f", a) + "%";
        }
        double tier = tiers.back();
        for(double t : tiers) if(t >= need - 1e-9) { tier = t; break; }
        // personal 11/27: "if the chart and level 2 is telling us the run is near the end a 10% stop will be costly": two
        // or more end signals take the stop one tier tighter (never under the first)
        if(ending >= 2) {
            auto it = std::find(tiers.begin(), tiers.end(), tier);
            if(it != tiers.begin()) {
                tier = *(it - 1);
                std::string w;
                for(size_t i = 0; i < end_why.size(); i++) w += (i ? ", " : "") + end_why[i];
                why += "; one tier tighter: the run near its end (" + w + ")";
            }
        }
        J out = row;
        out["Stop_Exit"] = strategy::px(*buy * (1 - tier / 100));
        out["Stop_Tier"] = fmt_g(tier) + "% (" + why + ")";
        Opt t1 = num(get(out, "Sell_Target_1"));
        if(t1 && *t1 > *buy) out["Reward_Risk"] = py_round((*t1 - *buy) / (*buy - out["Stop_Exit"].get<double>()), 2);
        return out;
    }

    // target_mode "realistic" (personal core 11/27: "set realistic stops and sell targets based on what the chart and
    // numbers are telling us"): Sell 1 from the forecast cone when it has the pick (a spike): its 60 min q75, leaned by
    // the pick's latest Level 2 read (buyers lead: q90, sellers lead: q50); else from the chart: the nearest of the
    // list's Resistance and Session_High over the buy, else half a daily ATR over it. Sell 2: the cone's q90, else one
    // more step of the same size. Target_Basis says which. Off ("" or "plan"): the targets as they come
    J realistic_target(const J &row) {
        if(ss("target_mode") != "realistic") return row;
        Opt buy = num(get(row, "Buy_Start")), stop = num(get(row, "Stop_Exit"));
        if(!buy || *buy <= 0) return row;
        double b = *buy, t1 = 0, t2 = 0;
        std::string basis;
        try {
            J doc = cone_doc();
            const J *pk = cone_gate::pick_of(doc, py_str(row.at("Ticker")));
            if(pk && !py_truthy(get(*pk, "baseline"))) {
                auto hn = cone_gate::horizon(*pk, cone_gate::iattr_or(settings, "target_horizon_min", 60));   // personal 11/27: "take profits quickly"
                if(hn.second) {
                    std::string fb = py_str(get(get(*pk, "level2"), "full_book"));
                    const char *qk = fb.rfind("buyers", 0) == 0 ? "q90" : fb.rfind("sellers", 0) == 0 ? "q50" : "q75";
                    Opt q = num(get(*hn.second, qk)), q90 = num(get(*hn.second, "q90"));
                    if(q && *q > b * 1.005) {
                        t1 = *q;
                        t2 = q90 && *q90 > t1 ? *q90 : t1 + (t1 - b);
                        basis = std::string("cone 60 min ") + qk + (fb.empty() ? "" : " (Level 2 " + fb + ")");
                    }
                }
            }
        } catch(const std::exception &) {}
        if(t1 <= 0) {
            std::vector<double> lv;
            for(const char *k : {"Resistance", "Session_High"}) { Opt x = num(get(row, k)); if(x && *x > b * 1.01) lv.push_back(*x); }
            std::sort(lv.begin(), lv.end());
            if(!lv.empty()) { t1 = lv[0]; t2 = lv.size() > 1 ? lv[1] : t1 + (t1 - b); basis = "chart: the nearest resistance / session high"; }
            else {
                Opt atr = num(get(row, "ATR_14"));
                double step = atr && *atr > 0 ? *atr / 2 : b * 0.05;
                t1 = b + step; t2 = b + 2 * step; basis = atr ? "half a daily ATR" : "5% (no ATR)";
            }
        }
        J out = row;
        out["Sell_Target_1"] = strategy::px(t1);
        out["Sell_Target_2"] = strategy::px(t2);
        if(out.contains("Trail_Cap")) out["Trail_Cap"] = strategy::px(t1);
        out["Target_Basis"] = basis;
        if(stop && *stop < b) out["Reward_Risk"] = py_round((t1 - b) / (b - *stop), 2);
        return out;
    }

    J regular_min_stop(const J &row) {
        double pct = py_truthy(attr_or(settings, "min_stop_pct", J(0))) ? sf("min_stop_pct") : 0;
        Opt buy = num(get(row, "Buy_Start")), stop = num(get(row, "Stop_Exit"));
        if(pct <= 0 || !buy || !stop || *buy <= 0 || (*buy - *stop) / *buy * 100 >= pct - 1e-9) return row;
        J out = row;
        out["Stop_Exit"] = strategy::px(*buy * (1 - pct / 100));
        return out;
    }

    // ---- the personal core's per-session trade quota (personal_quota.h; trader.py _quota_*): virtual / dry run only,
    // quota_on() is false in paper and live

    std::map<std::string, J> quota_seen;       // _quota_seen: the news item an organic pre / post entry rode on

    long long quota_count(const std::string &session) {
        return (long long)personal_quota::session_entries(ledger.records, state(), session).size();
    }
    // _quota_news: the qualifying fresh news item (fails closed: no news, no trade)
    J quota_news(const std::string &ticker) {
        try { return news_gate_of().qualifying(J(ticker), "long"); } catch(const std::exception &) { return J(); }
    }
    // _quota_gate: '' or why the quota refuses an organic entry now
    std::string quota_gate(const std::string &ticker) {
        auto cp = personal_quota::cap(settings, phase);
        if(cp) {
            long long n = quota_count(phase);
            if(n >= *cp) return "personal_quota: " + std::to_string(n) + " " + phase + " entries, the " + phase + " cap " + std::to_string(*cp) + " reached";
        }
        if(phase == "pre" || phase == "post") {
            J item = quota_news(ticker);
            if(!py_truthy(item))
                return "personal_quota: no news basis (" + phase + " is news only: no fresh explode / up_lot item in " +
                       fmt_g(fnum(attr_or(settings, "news_gate_hours", J(6.0)), "h")) + " h)";
            quota_seen[ticker] = personal_quota::news_info(item);
        }
        return "";
    }
    // _quota_fields: the entry line's 'quota' tag ({} without the quota)
    J quota_fields(const std::string &ticker, bool forced = false, const J &failed = J::array()) {
        if(!quota_on()) return J::object();
        auto it = quota_seen.find(ticker);
        J news = it == quota_seen.end() ? J() : it->second;
        std::string basis = forced ? "forced" : (phase == "pre" || phase == "post") ? "news" : "organic";
        return J{{"quota", personal_quota::tag(phase_j(), forced, basis, failed, forced ? J() : news)}};
    }
    // _quota_skip: one 'quota_skip' line per ticker and reason a day
    void quota_skip(const std::string &ticker, const std::string &why) {
        for(const auto &r : ledger.records) if(eq(r, "event", "quota_skip") && get(r, "ticker") == J(ticker) && get(r, "reason") == J(why)) return;
        append("quota_skip", J{{"ticker", ticker}, {"reason", why}});
    }
    // _quota_last: (last price, today's bars) of a candidate
    std::pair<Opt, std::optional<Frame>> quota_last(const std::string &ticker, const J &row, const J &prices) {
        const std::optional<Frame> &bars = plan_bars(ticker);
        std::optional<Frame> today;
        if(bars && !bars->empty()) today = frame_where(*bars, [&](size_t i) { return bars->t[i].substr(0, 10) == day; });
        Opt last;
        const J &pj = get(prices, ticker);
        if(!pj.is_null()) last = fnum(pj, "price");
        if(!last && today && today->size()) last = today->c[today->size() - 1];
        if(!last && !io.bars_loader) last = num(get(row, "Intraday_Last"));
        return {last, today};
    }
    // _quota_halt: '' or the halt that skips a forced candidate
    std::string quota_halt(const std::string &ticker) {
        if(halt_open(ticker)) return "halted";
        if(st("halt_guard")) {
            std::string why = halt_guard_reason(ticker);
            if(!why.empty()) return "halt_guard: " + why;
        }
        auto halts = halt_items(ticker);
        if(halts.empty() || py_str(get(halts[0], "title")).find("resumed") == std::string::npos) return "";
        Opt resumed = resume_time(halts[0]);
        if(!resumed) return "";
        double hg = fnum(attr_or(settings, "halt_guard_resume_min", J(0)), "h");
        double n = hg ? hg : personal_quota::HALT_RESUME_MIN;
        double age = (now_s() - *resumed) / 60;
        return age < n ? "halt resumed " + ago(age) + " ago (resume window " + fmt_g(n) + " min)" : "";
    }
    // _quota_fresh: (price, '') from a fresh bar just before a forced buy, else (none, why)
    std::pair<Opt, std::string> quota_fresh(const std::string &ticker, double last, const std::optional<Frame> &today) {
        if(cache_mode() != "off") {
            std::optional<Frame> fr;
            try {
                cache_refresh({ticker});
                auto b1 = bar_cache::frame(cache_dir(), ticker, now);
                if(b1) fr = tb_frame(*b1);
            } catch(const std::exception &) { fr.reset(); }
            if(fr) {
                Frame f2 = plan_rules::bars_to(*fr, now);
                std::string d = now.substr(0, 10);
                f2 = frame_where(f2, [&](size_t i) { return f2.t[i].substr(0, 10) == d; });
                if(!f2.empty() && f2.c[f2.size() - 1] > 0) return {f2.c[f2.size() - 1], ""};
            }
        }
        if(!today || !today->size()) {
            if(!io.bars_loader) return {last, ""};
            return {Opt(), "stale quote: no bars today"};
        }
        const Frame &f = *today;
        double tn = now_s();
        long long done = 0;
        for(size_t i = 0; i < f.size(); i++) if(ts(f, i) <= tn) done++;
        if(!done) return {Opt(), "stale quote: no bars up to now"};
        double width = 300;
        for(size_t i = 1; i < f.size(); i++) { double d = ts(f, i) - ts(f, i - 1); if(d > 0 && d < width) width = d; }
        double last_t = 0;
        for(size_t i = 0; i < f.size(); i++) if(ts(f, i) <= tn) last_t = ts(f, i);
        double age = tn - (last_t + width);
        if(age > personal_quota::QUOTE_MAX_AGE_SEC)
            return {Opt(), "stale quote: the last bar (" + secs_iso(last_t).substr(11, 5) + ") closed " + fmt("%.0f", age) + " s ago (over " +
                               std::to_string(personal_quota::QUOTE_MAX_AGE_SEC) + " s)"};
        double price = f.c[(size_t)done - 1];
        return price > 0 ? std::pair<Opt, std::string>{price, ""} : std::pair<Opt, std::string>{Opt(), "no quote"};
    }
    // _quota_impossible: ('', last) when a forced buy is technically possible, else (why, none)
    std::pair<std::string, Opt> quota_impossible(const std::string &ticker, const J &row, J &prices, const std::set<std::string> &restricted,
                                                const ledger::DayState &s) {
        if(restricted.count(ticker)) return {"restricted to closing orders at the broker", Opt()};
        std::string why = tradable_refusal(ticker);
        if(!why.empty()) return {why, Opt()};
        if(risk::locked_out(s, ticker, phase) || !ledger::ticker_rejects(s, ticker, phase, "entry").empty())
            return {"the broker refused it this session", Opt()};
        why = hum.blocked(ticker);
        if(!why.empty()) return {why, Opt()};
        auto lt = quota_last(ticker, row, prices);
        if(!lt.first || *lt.first <= 0) return {"no quote", Opt()};
        if(mode == "virtual" && io.bars_loader && (!lt.second || !lt.second->size())) return {"no bars today: the virtual broker can't fill it", Opt()};
        why = quota_halt(ticker);
        if(!why.empty()) return {why, Opt()};
        auto fr = quota_fresh(ticker, *lt.first, lt.second);
        if(!fr.second.empty()) return {fr.second, Opt()};
        prices[ticker] = *fr.first;
        return {"", *fr.first};
    }
    // _quota_size: the normal sizing of a regular-session buy (no AGBRF stop for a forced entry)
    std::pair<J, std::optional<agbrf::GoalPlan>> quota_size(const std::string &ticker, const J &base, const ledger::DayState &s, const J &prices) {
        J sz = base;
        auto gp = goal_plan(s, prices);
        if(gp && gp->risk_per_trade) sz["max_risk_per_trade"] = gp->risk_per_trade;
        for(double f : {corr.phase(phase).size_factor, hum.size(ticker), tox_size_factor(ticker)})
            if(f < 1) sz = scaled(sz, std::max(0.0, f));
        Opt cap = plan_rules::position_cap(sz, s.start_cash.is_null() ? Opt() : Opt(fnum(s.start_cash, "c")));
        if(cap) sz["max_position_dollars"] = std::min(fnum(attr(sz, "max_position_dollars"), "d"), *cap);
        return {sz, gp};
    }
    // _quota_explain: the gates a forced entry would have failed ['<gate>: <reason>', ...]; never throws
    J quota_explain(const std::string &ticker, J row, double last, const J &base, const ledger::DayState &s, const J &prices,
                    const std::vector<planner::OrderIntent> &intents, const J &sz, const std::optional<agbrf::GoalPlan> &gp,
                    const std::map<std::string, std::string> &refused) {
        J out = J::array();
        auto add = [&](const char *name, const std::function<std::string()> &fn) {
            std::string why;
            try { why = fn(); } catch(const std::exception &e) { why = "not checked (" + mtf_feed::py_str_error(e) + ")"; }
            if(!why.empty()) out.push_back(std::string(name) + ": " + why);
        };
        std::string pre = pre_buy_why(ticker, &row, J(last), entry_type(row));
        if(!pre.empty()) out.push_back("pre_buy step" + std::to_string(step_of(pre)) + ": " + pre);
        add("list", [&] { return eligible_of(row, base); });
        add("news_gate", [&] { return gate_reason(ticker, "long", phase_j(), J()); });
        if(py_truthy(attr_or(base, "tech_gate", J(true)))) add("tech", [&] { return tech_reason(row, ticker, J(last), base); });
        if(py_truthy(attr(base, "pattern_refuse_bearish")) && py_truthy(get(row, "Pattern_Bearish")))
            out.push_back("pattern: bearish candle at entry: " + py_str(row.at("Pattern_Bearish")));
        add("plan_rules", [&] { return plan_rules::session_reason(row, phase, now, base, trade_count(base, planner::news_pick(row), nullptr)); });
        if(py_truthy(attr(base, "entry_gate")))
            add("entry_gate", [&] { const auto &pb = plan_bars(ticker); return plan_rules::entry_gate_reason(pb ? *pb : Frame(), now, Opt(last), base); });
        if(gp && !gp->stop.empty()) out.push_back("agbrf: " + gp->stop);
        add("risk", [&] {
            J c = settled_cash();
            auto r = risk::check_entry(intents, row, s, sz, c.is_null() ? Opt() : Opt(fnum(c, "c")), prices);
            std::string j;
            for(size_t k = 0; k < r.size(); k++) j += (k ? "; " : "") + r[k];
            return j;
        });
        add("hard_flags", [&] { return hard_flags(row, ticker).second; });
        auto rf = refused.find(ticker);
        if(rf != refused.end() && !rf->second.empty()) out.push_back("refused_today: " + rf->second);
        return out;
    }
    // _quota_force: the regular session's forced entries while behind the schedule; (entered, note)
    std::pair<std::vector<std::string>, std::string> quota_force(const J &listed, J &prices) {
        std::vector<std::string> entered;
        std::string note;
        if(kill->tripped()) return {entered, note};
        if(!hum.paused(phase).empty()) return {entered, note};
        if(now.substr(11, 5) >= ss("personal_quota_force_until")) return {entered, note};
        long long done = quota_count("regular");
        long long need = personal_quota::required(settings, now);
        if(done >= need) return {entered, note};
        std::map<std::string, std::string> refused;
        std::set<std::string> restricted;
        for(const auto &r : ledger.records) {
            if(eq(r, "event", "refused")) refused[py_str(r.at("ticker"))] = py_str(get(r, "reason"));
            if(eq(r, "event", "restricted")) restricted.insert(py_str(r.at("ticker")));
        }
        J gainers;
        try { gainers = candles::gainers(fs::path(news_root()).parent_path().string()); } catch(const std::exception &) { gainers = J::array(); }
        J base = corr.settings_for(settings, phase);
        J ranked = personal_quota::ranked(listed, gainers);
        std::vector<std::string> tks;
        for(const auto &c : ranked) tks.push_back(py_str(get(c, "Ticker")));
        tradability().prefetch(tks);
        long long today_wall = mtf::day_of(mtf_feed::wall_et()());
        for(const auto &cand : ranked) {
            ledger::DayState s = state();
            if(done + (long long)entered.size() >= need) break;
            std::set<std::string> busy;
            for(auto &p : s.held()) busy.insert(p.first);
            std::string entry = "entry";
            for(const J *o : s.open_orders(nullptr, &entry)) busy.insert(py_str(o->at("ticker")));
            J mo = attr(settings, "personal_quota_max_open");
            long long maxo = std::max(1LL, py_truthy(mo) ? personal_quota::py_int(mo, "personal_quota_max_open") : 1LL);
            if((long long)busy.size() >= maxo) {
                note = "personal_quota: behind (" + std::to_string(done + (long long)entered.size()) + " of " + std::to_string(need) + " due): waiting, " +
                       std::to_string(busy.size()) + " position(s) open or working";
                break;
            }
            std::string ticker = upper(py_str(cand.at("Ticker")));
            if(s.tickers_traded().count(ticker)) continue;
            J row0 = cand;
            row0["Ticker"] = ticker;
            J row = toxicity::annotate(row0, py_truthy(get(cand, "Latest_News")) ? py_str(cand.at("Latest_News")) : "", today_wall);
            auto im = quota_impossible(ticker, row, prices, restricted, s);
            if(!im.first.empty()) { quota_skip(ticker, im.first); continue; }
            double last = *im.second;
            if(!prices.contains(ticker)) prices[ticker] = last;
            row = personal_quota::forced_row(row, last, settings);
            auto szgp = quota_size(ticker, base, s, prices);
            J sz = szgp.first;
            std::vector<planner::OrderIntent> intents = planner::entry_intents(row, strategy::FULL, sz, day, "CORE");
            double lot = fnum(attr(sz, "position_lot"), "l");
            if(lot > 0 && intents.size() == 1) {
                intents[0].quantity = plan_rules::round_lot(intents[0].quantity, (long long)lot);
                std::vector<planner::OrderIntent> keep;
                for(auto &i : intents) if(i.quantity > 0) keep.push_back(i);
                intents = keep;
            }
            if(intents.empty()) { quota_skip(ticker, "the position size rounds to 0 shares"); continue; }
            if(plan_refused(ticker, row, intents)) { quota_skip(ticker, "invalid plan"); continue; }
            std::vector<double> parts;
            long long shares = 0;
            for(auto &i : intents) { parts.push_back(double(i.quantity) * (i.limit_price ? *i.limit_price : 0.0)); shares += i.quantity; }
            double cost = reg::py_sum(parts);
            J c = settled_cash();
            double cash = risk::spendable_cash(s, c.is_null() ? Opt() : Opt(fnum(c, "c")));
            if(cost > cash + 0.01) {
                quota_skip(ticker, "cash: cost " + fmt("%.2f", cost) + " over the settled cash available today " + fmt("%.2f", cash));
                continue;
            }
            std::string lw = liquidity_reason(ticker, intents);
            if(!lw.empty()) { quota_skip(ticker, lw); continue; }
            J failed = quota_explain(ticker, row, last, base, s, prices, intents, sz, szgp.second, refused);
            if(kill->tripped()) break;
            const J *em = s.entry_modes.find(ticker);
            if(!em || em->is_null()) {
                J lv = J::object();
                for(const auto &k : LEVEL_KEYS()) lv[k] = get(row, k);
                append("entry_mode", J{{"ticker", ticker}, {"mode", strategy::FULL}, {"reads", reads_of(row)}, {"levels", lv}});
            }
            J rank = py_truthy(get(cand, "Gainer_Rank")) ? cand.at("Gainer_Rank") : get(cand, "DT_Rank");
            J source = py_truthy(get(cand, "Source")) ? cand.at("Source") : J("session list");
            append("quota_force", J{{"ticker", ticker}, {"due", need}, {"done", done + (long long)entered.size()}, {"rank", rank}, {"source", source},
                                    {"score", get(cand, "Day_Trade_Score")}, {"last", last}, {"shares", shares}, {"failed_gates", failed}});
            J lv = J::object();
            for(const auto &k : LEVEL_KEYS()) lv[k] = get(row, k);
            J line = J{{"ticker", ticker}, {"levels", lv}};
            line = merge(line, tox_fields(row));
            line["entry_type"] = personal_quota::FORCED_TYPE;
            line = merge(line, entry_extras(ticker, row, personal_quota::FORCED_TYPE, 1, J(shares)));
            line = merge(line, quota_fields(ticker, true, failed));
            append("entry_levels", line);
            size_t n_placed = ledger.records.size();
            quota_forcing.insert(ticker);
            bool refused_buy = false;
            try {
                for(auto &i : intents) place({i});
            } catch(const broker::BrokerError &e) {
                if(e.closing_only()) {
                    append("restricted", J{{"ticker", ticker}, {"message", e.what()}});
                    restricted.insert(ticker);
                } else ticker_error(ticker, e);
                quota_forcing.erase(ticker);
                quota_skip(ticker, std::string("the broker refused the buy: ") + e.what());
                refused_buy = true;
            }
            if(refused_buy) continue;
            quota_forcing.erase(ticker);
            bool placed = false;
            for(size_t k = n_placed; k < ledger.records.size(); k++) {
                const J &r = ledger.records[k];
                if(eq(r, "event", "placed") && get(get(r, "intent"), "ticker") == J(ticker)) placed = true;
            }
            if(!placed) { quota_skip(ticker, "not placed (the order check refused the price)"); continue; }
            entered.push_back(ticker + " (forced, " + std::to_string(shares) + " sh)");
        }
        return {entered, note};
    }

    std::map<std::string, double> mover_turn;
    J mover_order(const J &plan) {
        try {
            std::map<std::string, size_t> first;
            auto tie = [](const J &r) { const J &d = get(r, "Day_Trade_Score"); return py_str(!(d.is_null() || d == J("")) ? d : get(r, "DT_Rank")); };
            for(size_t i = 0; i < plan.size(); i++) first.emplace(tie(plan[i]), i);
            std::vector<std::tuple<size_t, double, size_t>> keys;
            for(size_t i = 0; i < plan.size(); i++) {
                Opt t = turnover(py_str(plan[i].at("Ticker")), plan[i]);
                keys.push_back({first[tie(plan[i])], -(t ? *t : 0.0), i});
            }
            std::stable_sort(keys.begin(), keys.end(), [](const auto &x, const auto &y) {
                if(std::get<0>(x) != std::get<0>(y)) return std::get<0>(x) < std::get<0>(y);
                return std::get<1>(x) < std::get<1>(y);
            });
            J out = J::array();
            for(auto &k : keys) out.push_back(plan[std::get<2>(k)]);
            return out;
        } catch(const std::exception &) { return plan; }
    }

    J detector_runners(double max_age = 180) {
        try {
            J doc = pyjson::read_json((fs::path(news_root()) / "hot" / "runners.json").string());
            double t = std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
            if(t - (py_truthy(get(doc, "time")) ? reg::to_float(doc.at("time"), "f") : 0.0) > max_age) return J::array();
            J out = J::array();
            if(py_truthy(get(doc, "runners"))) for(const auto &r : doc.at("runners")) if(py_truthy(get(r, "Ticker"))) out.push_back(r);
            return out;
        } catch(const std::exception &) { return J::array(); }
    }
