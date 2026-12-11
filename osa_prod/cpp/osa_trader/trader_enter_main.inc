// trader_enter_main.inc (inside class Trader, trader.h): Trader._enter, the entries of one cycle, row by row.

    // An ai_trader core in live (personal 12/07): its plan is traded under the owner's limits only, not the core's trade
    // settings. Hard limits, <data>/etc/live_safety_limits.json, refuse the entry; soft limits,
    // <data>/etc/live_soft_limits.json, let it through with an alert. Keys: max_position_dollars, max_total_exposure,
    // max_open_positions, max_orders_per_day, max_risk_per_trade. No hard file (or one that is not a JSON object): every
    // live entry of the AI core is refused, no clamp (12/11 decision D2, risk::ai_live_entry_refusal); exits, stops and
    // cancels never pass here. The limits check itself: risk::ai_limit_reasons (risk.h).
    std::string ai_live_hard_path() const { return (fs::path(paths.data_dir) / "etc" / "live_safety_limits.json").string(); }
    std::string ai_core_name() const {      // the core root <data>/cores/<name>, else the main root
        fs::path d = fs::path(paths.data_dir).lexically_normal();
        if(d.filename().empty()) d = d.parent_path();
        return d.parent_path().filename() == "cores" ? d.filename().string() : std::string("main");
    }
    // A failed check refuses the entry (fails closed) and never throws out of the cycle: one row must not skip the rest
    // of the cycle (the other rows, cash tracking, the kill switch's own trips) (M1)
    std::vector<std::string> ai_live_limits(const std::string &ticker, const std::vector<planner::OrderIntent> &intents, const J &row,
                                            const ledger::DayState &st, const J &ss, Opt cash, const J &px, bool reentry, bool soft_alert = true) {
        try { return ai_live_limits_(ticker, intents, row, st, ss, cash, px, reentry, soft_alert); }
        catch(const std::exception &e) { return {std::string("AI live limits check failed: ") + e.what()}; }
    }
    std::vector<std::string> ai_live_limits_(const std::string &ticker, const std::vector<planner::OrderIntent> &intents, const J &row,
                                             const ledger::DayState &st, const J &ss, Opt cash, const J &px, bool reentry, bool soft_alert) {
        auto load = [&](const char *name) -> std::optional<J> {
            try {
                std::string p = (fs::path(paths.data_dir) / "etc" / name).string();
                if(!fs::exists(p)) return std::nullopt;
                J j = pyjson::read_json(p);
                if(j.is_object()) return j;
            } catch(const std::exception &) {}
            return std::nullopt;
        };
        (void)reentry;
        std::vector<std::string> hard;
        auto h = load("live_safety_limits.json");
        std::error_code ec;
        std::string why = risk::ai_live_entry_refusal(mode, true, ai_core_name(), ai_live_hard_path(),
                                                      h ? "ok" : fs::exists(ai_live_hard_path(), ec) ? "unreadable" : "missing");
        if(!why.empty()) return {why};
        hard = risk::ai_limit_reasons(intents, row, st, *h, ss, cash, px);
        if(!hard.empty() || !soft_alert) return hard;
        if(auto sl = load("live_soft_limits.json")) {
            auto soft = risk::ai_limit_reasons(intents, row, st, *sl, ss, cash, px);
            if(!soft.empty()) {
                std::string j;
                for(size_t k = 0; k < soft.size(); k++) j += (k ? "; " : "") + soft[k];
                append("ai_soft_limit", J{{"ticker", ticker}, {"reasons", j}});
                try { alert("OSA AI live soft limit: " + ticker, ticker + " entered over the soft limits: " + j); } catch(...) {}
            }
        }
        return {};
    }

    std::vector<std::string> enter(J plan) {
        std::vector<std::string> entered;
        std::map<std::string, std::string> refused;
        std::set<std::string> restricted;
        for(const auto &r : ledger.records) {
            if(eq(r, "event", "refused")) refused[py_str(r.at("ticker"))] = py_str(get(r, "reason"));
            if(eq(r, "event", "restricted")) restricted.insert(py_str(r.at("ticker")));
        }
        J base = corr.settings_for(settings, phase);
        double size = corr.phase(phase).size_factor;
        if(py_truthy(attr(base, "dynamic_positions"))) base["max_open_positions"] = position_slots();
        std::set<std::string> outside = py_truthy(attr(base, "skip_account_held")) ? account_held_outside() : std::set<std::string>{};
        bool book_on = news_book::enabled(settings);
        if(st("mtf_gate") && !phase.empty() && !plan.empty() && mtf_feed::is_live(now_s())) {
            std::vector<std::string> tks;
            for(const auto &r : plan) tks.push_back(py_str(r.at("Ticker")));
            bar_cache::refresh(cache_dir(), tks, now, cache_fetch());
        }
        if(st("mover_boost")) plan = mover_order(plan);
        long long today_wall = mtf::day_of(mtf_feed::wall_et()());
        for(J row : plan) {
            std::string ticker = py_str(row.at("Ticker"));
            ledger::DayState s = state();
            row = with_session_volume(row);
            row = with_patterns(row);
            row = toxicity::annotate(row, py_truthy(get(row, "Latest_News")) ? py_str(row.at("Latest_News")) : "", today_wall);
            J lastj = get(prices, ticker);
            J xq = explosive_check(row, lastj);
            bool runner_on = py_truthy(xq) && attr(settings, "explosive_runner") == J("on");
            std::string why;
            if(runner_on) {
                row = explosive_row(row, xq, lastj);
                explosive_now.insert(ticker);
            } else {
                if(py_truthy(xq)) explosive_shadow(ticker, row, xq, lastj);
                pre_vwap_hit = J();
                rfp_hit = J();
                auto lr = list_runner(row);
                row = lr.first;
                why = lr.second;
                if(why.empty()) { auto lv = leveraged_row(row); row = lv.first; why = lv.second; }
                if(py_truthy(pre_vwap_hit)) { J hit = pre_vwap_hit; pre_vwap_shadow(ticker, hit, base, size); pre_vwap_hit = J(); }
                if(py_truthy(rfp_hit)) { J hit = rfp_hit; first_pullback_shadow(ticker, hit, base, size); rfp_hit = J(); }
            }
            row = fixed_exits(row);
            if(!why.empty()) {
                if(!refused.count(ticker) || refused[ticker] != why) { append("refused", merge(J{{"ticker", ticker}, {"reason", why}}, tox_fields(row))); refused[ticker] = why; }
                continue;
            }
            bool play = book_on && news_book::is_play(row);
            std::set<std::string> news_set = book_on ? news_book::tickers(ledger.records) : std::set<std::string>{};
            bool reentry = false;
            if(s.tickers_traded().count(ticker)) {
                reentry = play && may_reenter(ticker, s, news_set);
                if(!reentry) continue;
            }
            if(restricted.count(ticker)) continue;
            if(risk::locked_out(s, ticker, phase) || !ledger::ticker_rejects(s, ticker, phase, "entry").empty()) continue;
            if(play && !news_open()) continue;
            if(!play && kill->tripped()) continue;
            if(quota_on()) {
                std::string qw = quota_gate(ticker);
                if(!qw.empty()) { if(refused[ticker] != qw) { append("refused", merge(J{{"ticker", ticker}, {"reason", qw}, {"step", 3}}, tox_fields(row))); refused[ticker] = qw; } continue; }
            }
            std::string tw = tradable_refusal(ticker);
            if(!tw.empty()) { if(tradability().status(ticker).first == "blocked") restricted.insert(ticker); continue; }
            J rbase = play ? news_book::limits(base) : base;
            bool candle = eq(row, "Model", "candle"), china = eq(row, "Model", china_timing::CHINA), bounce = eq(row, "Model", "low_bounce");
            bool hod = eq(row, "Model", "runner_hod") || candle || china || bounce;
            bool own = candle || china || bounce;
            const bool fpb = first_pullback_row(row);       // runner_first_pullback 'on': its own stop, target and size
            // personal 11/30/2026: "The AI traders should have no SIP rules or limits ... completely on their own": an ai_trader
            // core's own plan row skips every SIP gate, level rewrite and size factor below; only the owner's own manual
            // controls (hum), the account's cash and the limits the agent set itself (risk::check_entry_scoped) apply
            const bool ai = eq(row, "Model", "ai_trader");
            // personal 12/07: "The AI traders get no rules or limits on anything for virtual and paper trading, the live
            // limits trading will be the AI's plan but need the option to set soft and hard limits": ai_free = no
            // trade rule or limit at all (only the cash, the broker's restrictions and the owner's own controls)
            const bool ai_free = ai && mode != "live";
            std::string reason = ai ? std::string() : pre_buy_why(ticker, &row, lastj, entry_type(row, play));
            J skipped = J::array();
            auto skip_has = [&](const char *k) {
                const J &sk = attr(settings, "explosive_skip");
                if(py_truthy(sk)) for(const auto &x : sk) if(x == J(k)) return true;
                return false;
            };
            if(((runner_on && skip_has("step2")) || bounce) && reason.rfind("step2 ", 0) == 0) { skipped.push_back(reason); reason = ""; }
            if(reason.rfind("step2 ", 0) == 0 && align_bypass(ticker, row, reason)) { skipped.push_back(reason); reason = ""; row["Align_Bypass"] = true; }
            // personal 12/07 ("a rating is an input, never a filter by itself"; the 30-day replay: the stocks the score and
            // news gates refused did better than the buys): gate_shadow lists refusal prefixes that only log (event
            // gate_shadow) and let the entry go on to the next gates, e.g. ["step2 score", "news gate"]
            auto shadowed = [&](std::string &r) {
                if(r.empty()) return;
                J gs = attr_or(settings, "gate_shadow", J::array());
                if(!gs.is_array()) return;
                for(const auto &g : gs) {
                    if(!g.is_string() || g.get<std::string>().empty() || r.rfind(g.get<std::string>(), 0) != 0) continue;
                    append("gate_shadow", J{{"ticker", ticker}, {"reason", r}});
                    skipped.push_back(r + " (shadow)");
                    r.clear();
                    return;
                }
            };
            shadowed(reason);
            if(reason.rfind("step1", 0) == 0) {
                J inf = get(pre_info, pyjson::py_upper(ticker));
                if(inf.is_object() && py_truthy(get(inf, "row"))) row = merge(row, inf.at("row"));
            }
            if(reason.empty()) reason = hum.blocked(ticker);
            if(reason.empty() && !ai) reason = eligible_of(row, rbase);
            if(reason.empty() && !ai) { reason = gate_reason(ticker, "long", phase_j(), row); shadowed(reason); }
            if(reason.empty() && !ai) reason = price_tier_reason(ticker, row, lastj);
            bool vwap_half = false;
            if(reason.empty() && !ai) {
                auto vg = vwap_ext_gate(ticker, num(get(row, "Buy_Start")));
                reason = vg.first;
                vwap_half = vg.second;
                if(((runner_on && skip_has("vwap_ext")) || bounce || (fpb && st("runner_fp_skip_vwap_ext"))) && (!reason.empty() || vwap_half)) {
                    skipped.push_back(!reason.empty() ? reason : std::string("vwap_ext half size"));
                    reason = "";
                    vwap_half = false;
                }
            }
            if(reason.empty() && !ai) reason = halt_guard_reason(ticker);
            Opt stop = num(get(row, "Stop_Exit")), last = num(lastj);
            if(reason.empty() && stop && *stop && last && *last <= *stop) reason = "last " + fmt("%.2f", *last) + " at or under the stop " + fmt("%.2f", *stop);
            if(reason.empty() && outside.count(ticker)) reason = "already held in the account (not by the trader)";
            bool news_path = play || planner::news_pick(row) || !get(row, "Runner_Gain_Pct").is_null();
            bool folded = score_mode() || eq(override_of(ticker), "action", "allow");
            if(reason.empty() && !ai && !phase.empty() && !own &&
               (py_truthy(attr_or(base, "tech_gate", J(true))) || (news_path && py_truthy(attr(base, "news_tech_gate")) && !folded)))
                reason = tech_reason(row, ticker, lastj, base);
            if(reason.empty() && !ai && !phase.empty() && !own && news_path && py_truthy(attr(base, "news_candle_gate")) && !folded) reason = candle_gate(ticker);
            if(reason.empty() && !ai && !phase.empty() && !own && news_path && py_truthy(attr(base, "htf_resistance_block")) && !folded) reason = htf_reason(ticker, lastj, base);
            if(reason.empty() && !ai && !phase.empty() && !china && (news_path || hod) && !folded && py_truthy(attr_or(base, "no_catalyst_distribution_block", J(false))))
                reason = no_catalyst_reason(ticker, row, lastj);
            bool news = planner::news_pick(row);
            if(reason.empty() && hod && !bounce) reason = candle ? candle_closed() : china ? china_closed() : runner_hod_closed(&row);
            if(reason.empty() && !ai && !hod && (play || news || !get(row, "Runner_Gain_Pct").is_null()) &&
               (py_truthy(attr(base, "momentum_fade_block")) || py_truthy(attr(base, "extended_requires_pullback"))) && !folded)
                reason = chase_reason(ticker, lastj, base);
            if(reason.empty() && !ai && py_truthy(attr(base, "pattern_refuse_bearish")) && py_truthy(get(row, "Pattern_Bearish")) && !own && !folded)
                reason = "bearish candle at entry: " + py_str(row.at("Pattern_Bearish"));
            if(reason.empty() && !ai && !hod) {
                long long count;
                if(play) {
                    count = 0;
                    for(auto &t : bought_tickers(rbase)) if(news_set.count(t)) count++;
                } else count = trade_count(base, news, book_on ? &news_set : nullptr);
                reason = plan_rules::session_reason(row, phase, now, rbase, count);
            }
            if(reason.empty() && !ai && py_truthy(attr(base, "entry_gate")) && !play && !hod) {
                const auto &pb = plan_bars(ticker);
                reason = plan_rules::entry_gate_reason(pb ? *pb : Frame(), now, last, base);
            }
            if(reason.empty() && !ai && (phase == "pre" || phase == "post") && !play && !hod)
                reason = strategy::ext_window_reason(row, phase, double(mtf::minute_of_day(now_s())), settings);
            if(reason.empty() && !ai && extended() && !hod) { auto es = ext_stop(row); row = es.first; reason = es.second; }
            if(reason.empty() && !ai && !extended() && !hod) row = regular_min_stop(row);
            if(reason.empty() && !ai && !fpb) row = stop_tier(row);
            if(reason.empty() && !ai && !fpb) row = realistic_target(row);
            std::string emode;
            if(reason.empty()) {
                const J *mj = s.entry_modes.find(ticker);
                if(!mj || mj->is_null()) {
                    emode = strategy::entry_mode(row);
                    if(!py_truthy(attr(base, "add_enabled")) && emode == strategy::SCALE_IN) emode = strategy::FULL;
                    J lv = J::object();
                    for(const auto &k : LEVEL_KEYS()) lv[k] = get(row, k);
                    J line = J{{"ticker", ticker}, {"mode", emode}, {"reads", reads_of(row)}, {"levels", lv}};
                    if(py_truthy(get(row, "Model"))) line["model"] = row.at("Model");
                    append("entry_mode", line);
                } else emode = py_str(*mj);
                if(emode == strategy::SCALE_IN && no_average_down()) emode = strategy::FULL;
                if(runner_on || bounce || fpb) emode = strategy::FULL;
                // personal 11/30/2026: the AI traders are bound by no SIP rule: an ai_trader core's own trade plan row is bought
                // in full at the agent's price, never re-read by the SIP plan's entry modes (BOTTOM "waiting for a bottom")
                if(eq(row, "Model", "ai_trader")) emode = strategy::FULL;
                if(emode == strategy::BOTTOM && !strategy::bottom_confirmed(row)) reason = "strong downtrend: waiting for a bottom at the add price";
            }
            std::vector<planner::OrderIntent> intents;
            J ss2 = rbase;
            J slot_info;
            // the size checks this entry passed, for a re-run on a bigger size (the similar-setups boost; true = it fits)
            std::function<bool(const std::vector<planner::OrderIntent> &)> size_fits;
            if(reason.empty()) {
                std::optional<agbrf::GoalPlan> gp;
                if(!play && !ai) gp = goal_plan(s, prices);
                if(gp && !gp->stop.empty()) continue;
                if(gp) ss2["max_risk_per_trade"] = gp->risk_per_trade;
                if(extended() && !ai) ss2 = scaled(ss2, fnum(attr(ss2, "ext_size_factor"), "f"));
                if(size < 1 && !play && !ai) ss2 = scaled(ss2, size);
                double ownf = hum.size(ticker);
                if(ownf < 1) ss2 = scaled(ss2, ownf);
                double tf = ai ? 1.0 : tox_size_factor(ticker);
                if(tf < 1) ss2 = scaled(ss2, tf);
                double pf = ai ? 1.0 : planner::pick_size_factor(row, ss2);
                if(pf != 1) ss2 = scaled(ss2, pf);
                Opt cap = ai ? Opt() : plan_rules::position_cap(ss2, s.start_cash.is_null() ? Opt() : Opt(fnum(s.start_cash, "c")));
                double capped = 1.0;
                if(cap) {
                    double mpd = fnum(attr(ss2, "max_position_dollars"), "d");
                    if(mpd > *cap && *cap > 0) capped = *cap / mpd;
                    ss2["max_position_dollars"] = std::min(mpd, *cap);
                }
                if(news && fnum(attr(ss2, "news_size_factor"), "n") != 1) ss2 = scaled(ss2, std::max(0.0, fnum(attr(ss2, "news_size_factor"), "n")));
                if(candle_passed.count(ticker)) ss2 = scaled(ss2, std::max(0.0, fnum(attr(ss2, "pattern_fill_size_factor"), "p")));
                if(runner_on) ss2 = scaled(ss2, std::max(0.0, fnum(attr(ss2, "explosive_size_factor"), "e")), false);
                long long ladder = 0;
                if(china) {
                    ss2["max_risk_per_trade"] = 1e12;
                    ss2["max_position_dollars"] = china_timing::effective_dollars(ss2) + 0.01;
                } else if(candle) {
                    Opt bs = num(get(row, "Buy_Start"));
                    ss2["max_risk_per_trade"] = candles::risk_cap(rbase);
                    ss2["max_position_dollars"] = fnum(attr(ss2, "candle_shares"), "c") * (bs ? *bs : 0.0) + 0.01;
                } else if(bounce) {
                } else if(fpb) {
                    ss2 = first_pullback_sizing(ss2, rbase);        // the core's fixed dollar risk over the wide stop
                } else if(hod) {
                    bool size_cap = attr_or(ss2, "runner_size_cap", J("off")) == J("on");
                    double rb = fnum(attr(rbase, "max_position_dollars"), "d");
                    double cut = rb > 0 ? fnum(attr(ss2, "max_position_dollars"), "d") / rb / (size_cap ? capped : 1.0) : 1.0;
                    double rpd = fnum(attr(ss2, "runner_position_dollars"), "r");
                    ss2["max_position_dollars"] = size_cap ? plan_rules::runner_dollars(rpd, cut, cap) : rpd * std::max(0.0, std::min(1.0, cut));
                } else if(!get(row, "Runner_Gain_Pct").is_null() && py_truthy(attr(ss2, "runner_ladder_shares"))) {
                    auto ls = runner::ladder_shares(row, ss2, phase, s.start_cash.is_null() ? Opt() : Opt(fnum(s.start_cash, "c")));
                    ladder = ls.first;
                    if(ladder > 0) {
                        Opt bs = num(get(row, "Buy_Start"));
                        ss2["max_position_dollars"] = std::min(fnum(attr(ss2, "max_position_dollars"), "d"), double(ladder) * (bs ? *bs : 0.0) + 0.01);
                    }
                }
                if(attr_or(ss2, "runner_size_cap", J("off")) == J("on") && py_truthy(attr(ss2, "runner_mode")) && !hod && !get(row, "Runner_Gain_Pct").is_null())
                    ss2["max_position_dollars"] = std::min(fnum(attr(ss2, "max_position_dollars"), "d"), fnum(attr(ss2, "runner_position_dollars"), "r"));
                long long tier_cap = ai ? 0 : tier_shares(row, ss2, china || candle || hod);
                if(tier_cap) {
                    Opt bs = num(get(row, "Buy_Start"));
                    ss2["max_position_dollars"] = std::min(fnum(attr(ss2, "max_position_dollars"), "d"), double(tier_cap) * (bs ? *bs : 0.0) + 0.01);
                }
                if(play && py_truthy(attr(base, "news_list_limits"))) {
                    double lim = fnum(attr(base, "max_position_dollars"), "d");
                    Opt bsp = num(get(row, "Buy_Start"));
                    double price = bsp ? *bsp : 0.0;
                    if(price > 0 && price < 1 && fnum(attr(base, "news_stop_max_pct"), "n") > 0)
                        lim = std::min(lim, fnum(attr(base, "max_risk_per_trade"), "r") / (fnum(attr(base, "news_stop_max_pct"), "n") / 100));
                    ss2["max_position_dollars"] = std::min(fnum(attr(ss2, "max_position_dollars"), "d"), lim);
                }
                if(play) {
                    double room = news_room(s, ss2, news_set);
                    if(room < fnum(attr(ss2, "max_position_dollars"), "d")) ss2["max_position_dollars"] = std::max(0.0, room);
                }
                if(ai) {        // the AI's own size (shares, or dollars at its buy price): it decides, not the settings
                    Opt bs = num(get(row, "Buy_Start"));
                    long long want = 0;
                    // review 12/10 L3: bounded before the integer conversion (1e9 shares at most)
                    auto bounded = [](double v) -> long long { return std::isfinite(v) && v > 0 ? (long long)std::min(v, 1e9) : 0; };
                    if(get(row, "AI_Shares").is_number()) want = bounded(fnum(row.at("AI_Shares"), "s"));
                    else if(get(row, "AI_Dollars").is_number() && bs && *bs > 0) want = bounded(fnum(row.at("AI_Dollars"), "d") / *bs);
                    if(want > 0 && bs && *bs > 0) {
                        // the AI's size; in live with no hard limits file the entry is refused later (D2, ai_live_limits)
                        ss2["max_risk_per_trade"] = 1e12;
                        ss2["max_position_dollars"] = double(want) * *bs + 0.01;
                    } else if(ai_free) {
                        ss2["max_position_dollars"] = std::max(fnum(attr(ss2, "max_position_dollars"), "d"), 0.0);
                    }
                }
                intents = planner::entry_intents(row, emode, ss2, day, extended() ? "ALL" : "CORE");
                if(reentry) {
                    long long k = s.holdings.find(ticker)->rounds + 1;
                    for(auto &i : intents) { i.leg = i.leg + "r" + std::to_string(k); i.client_order_id = planner::client_order_id(day, ticker, i.leg); }
                }
                if(ladder > 0 && intents.size() == 1) intents[0].quantity = std::min(intents[0].quantity, ladder);
                if(vwap_half && !intents.empty()) {
                    J ext = vwap_memo[pyjson::py_upper(ticker) + "|" + now.substr(0, 16)];
                    long long sh = 0;
                    for(auto &i : intents) sh += i.quantity;
                    append("vwap_ext_half", J{{"ticker", ticker}, {"vwap_ext_pct", ext}, {"limit", attr(ss2, "vwap_ext_block_pct")}, {"shares", sh}});
                    std::vector<planner::OrderIntent> keep;
                    for(auto &i : intents) { i.quantity = i.quantity / 2; if(i.quantity > 0) keep.push_back(i); }
                    intents = keep;
                }
                if(eq(row, "Entry_State", "Missed") && attr_or(ss2, "missed_entry", J("refuse")) == J("half") && !intents.empty()) {
                    long long sh = 0;
                    for(auto &i : intents) sh += i.quantity;
                    append("missed_half", J{{"ticker", ticker}, {"shares", sh}, {"stop", get(row, "Stop_Exit")}});
                    std::vector<planner::OrderIntent> keep;
                    for(auto &i : intents) { i.quantity = i.quantity / 2; if(i.quantity > 0) keep.push_back(i); }
                    intents = keep;
                }
                if(fnum(attr(ss2, "position_lot"), "l") > 0 && intents.size() == 1) {
                    intents[0].quantity = plan_rules::round_lot(intents[0].quantity, (long long)fnum(attr(ss2, "position_lot"), "l"));
                    if(intents[0].quantity <= 0) intents.clear();
                }
                for(auto &i : intents) {
                    i.limit_price = corr.entry_price(i.limit_price, last, phase);
                    i.limit_price = hum.buy_price(ticker, i.limit_price);
                }
                std::set<std::string> slot_set = fnum(attr(base, "news_slots"), "n") > 0 ? slot_tickers() : std::set<std::string>{};
                std::function<bool(const std::string &)> scope;
                if(play) { std::set<std::string> in = news_set; in.insert(ticker); scope = [in](const std::string &t) { return in.count(t) > 0; }; }
                else if(book_on || !slot_set.empty()) { std::set<std::string> out = news_set; out.insert(slot_set.begin(), slot_set.end()); scope = [out](const std::string &t) { return !out.count(t); }; }
                J c = settled_cash();
                Opt cash = c.is_null() ? Opt() : Opt(fnum(c, "c"));
                std::vector<std::string> reasons;
                if(ai_free) {
                    // no limit but the money: the cost against the settled cash
                    double cost = 0;
                    for(auto &i : intents) cost += double(i.quantity) * (i.limit_price ? *i.limit_price : 0.0);
                    if(intents.empty()) reasons = {"position size rounds to 0 shares"};
                    else if(cash && cost > *cash + 0.01) reasons = {"cost " + fmt("%.2f", cost) + " over the cash " + fmt("%.2f", *cash)};
                } else if(ai) reasons = ai_live_limits(ticker, intents, row, s, ss2, cash, prices, reentry);
                else reasons = risk::check_entry_scoped(intents, row, s, ss2, cash, prices, scope, reentry);
                bool all_room = !reasons.empty();
                for(auto &r : reasons) if(r.find("positions already open or working") == std::string::npos && r.find("exposure would pass") == std::string::npos) all_room = false;
                J slot_settings;
                std::function<bool(const std::string &)> slot_scope;
                if(!reasons.empty() && !ai && !play && fnum(attr(base, "news_slots"), "n") > 0 && all_room) {
                    auto nsr = news_slot(row, ticker, lastj, s, base);
                    if(nsr.first) {
                        slot_info = nsr.second;
                        J own2 = ss2;
                        own2["max_open_positions"] = attr(base, "news_slots");
                        own2["max_total_exposure"] = fnum(attr(base, "news_slots"), "n") * fnum(attr(base, "max_position_dollars"), "d");
                        std::set<std::string> mine = slot_set;
                        mine.insert(ticker);
                        slot_settings = own2;
                        slot_scope = [mine](const std::string &t) { return mine.count(t) > 0; };
                        reasons = risk::check_entry_scoped(intents, row, s, own2, cash, prices, slot_scope, reentry);
                        if(reasons.empty() && double(s.placed + (long long)intents.size()) > fnum(attr(ss2, "max_orders_per_day"), "o"))
                            reasons = {"would pass " + py_str(attr(ss2, "max_orders_per_day")) + " orders today"};
                        if(!reasons.empty()) slot_info = J();
                    } else {
                        std::string j;
                        for(size_t k = 0; k < reasons.size(); k++) j += (k ? "; " : "") + reasons[k];
                        reasons = {j + "; news slot: " + py_str(nsr.second)};
                        slot_info = J();
                    }
                }
                {
                    const bool slot = py_truthy(slot_info);
                    size_fits = [this, &ticker, &row, &s, ss2, cash, scope, slot, slot_settings, slot_scope, reentry, ai, ai_free, ownf](
                                    const std::vector<planner::OrderIntent> &v) {
                        if(v.empty()) return false;
                        if(ai_free) {
                            double cost = 0;
                            for(auto &i : v) cost += double(i.quantity) * (i.limit_price ? *i.limit_price : 0.0);
                            return !(cash && cost > *cash + 0.01);
                        }
                        std::vector<std::string> r;
                        if(ai) r = ai_live_limits(ticker, v, row, s, ss2, cash, prices, reentry, false);
                        else if(slot) r = risk::check_entry_scoped(v, row, s, slot_settings, cash, prices, slot_scope, reentry);
                        else r = risk::check_entry_scoped(v, row, s, ss2, cash, prices, scope, reentry);
                        if(!r.empty()) return false;
                        return ai || ownf == 0 || liquidity_reason(ticker, v).empty();
                    };
                }
                if(reasons.empty() && !ai && ownf != 0 && !intents.empty()) {
                    std::string lw = liquidity_reason(ticker, intents);
                    if(!lw.empty()) reasons = {lw};
                }
                Opt stop_lv = num(get(row, "Stop_Exit"));
                if(reasons.empty() && stop_lv && *stop_lv && !intents.empty()) {
                    Opt low_buy;
                    for(auto &i : intents) if(i.limit_price && *i.limit_price && (!low_buy || *i.limit_price < *low_buy)) low_buy = i.limit_price;
                    if(last && *last <= *stop_lv) reasons = {"last " + fmt("%.2f", *last) + " at or under the stop " + fmt("%.2f", *stop_lv)};
                    else if(low_buy && *low_buy <= *stop_lv) reasons = {"stop " + fmt("%.2f", *stop_lv) + " at or above the buy " + fmt("%.2f", *low_buy)};
                }
                double band = risk::band_pct(ss2, extended());
                std::vector<std::string> off;
                bool any_off = false;
                for(auto &i : intents) { off.push_back(ai ? std::string() : risk::check_order(i, last, Opt(), band)); if(!off.back().empty()) any_off = true; }
                if(reasons.empty() && any_off) {
                    std::vector<planner::OrderIntent> keep;
                    for(size_t k = 0; k < intents.size(); k++) if(off[k].empty()) keep.push_back(intents[k]);
                    intents = keep;
                    if(intents.empty()) for(auto &w : off) if(!w.empty()) { reasons = {w}; break; }
                }
                std::string j;
                for(size_t k = 0; k < reasons.size(); k++) j += (k ? "; " : "") + reasons[k];
                reason = j;
            }
            if(reason.empty() && !ai && !intents.empty()) reason = rules_gate(ticker, row, lastj, entry_type(row, play, news, slot_info));
            if(reason.empty() && !ai && !intents.empty()) reason = book_gate(ticker, row, intents, s);     // the 11/23 book rules (all off by default)
            if(reason.empty() && !ai && !intents.empty()) reason = theme_gate(ticker, row, s);
            if(reason.empty() && !ai && !intents.empty()) { auto hf = hard_flags(row, ticker); row = hf.first; reason = hf.second; }
            long long pre_cone = 0;
            for(auto &i : intents) pre_cone += i.quantity;
            if(reason.empty() && !ai && !intents.empty() && attr_or(settings, "cone_mode", J("off")) != J("off")) {
                auto cc = cone_check(ticker, row, intents);
                intents = std::get<0>(cc);
                reason = std::get<1>(cc);
                row = std::get<2>(cc);
            }
            if(reason.empty() && !ai && !intents.empty() && macro_mode() != "off") {
                auto me = macro().entry(ticker, row, intents);      // macro events: blackout / smaller
                intents = me.first;
                reason = me.second;
            }
            if(plan_refused(ticker, row, intents)) continue;
            if(reason.empty() && !intents.empty()) reason = discipline(ticker, row, lastj, intents, entry_type(row, play, news, slot_info));
            if(reason.empty() && !intents.empty() && attr_or(settings, "similar_setups", J("off")) == J("gate")) {
                auto sg = similar_gate(ticker, row, lastj, intents, pre_cone, ss2, size_fits);
                intents = sg.first;
                reason = sg.second;
            }
            if(attr_or(settings, "similar_setups", J("off")) == J("log") || attr_or(settings, "similar_setups", J("off")) == J("gate"))
                similar_log(ticker, row, lastj, reason.empty() ? "entry" : "refused");
            if(!reason.empty()) {
                if(!refused.count(ticker) || refused[ticker] != reason) {
                    J line = merge(merge(J{{"ticker", ticker}, {"reason", reason}}, tox_fields(row)), J{{"step", step_of(reason)}});
                    line = merge(line, mtf_refusal(ticker, reason));
                    if(runner_on) line["runner_mode"] = true;
                    append("refused", line);
                    refused[ticker] = reason;
                }
                continue;
            }
            if(play ? !news_open() : kill->tripped()) continue;
            long long shares = 0;
            for(auto &i : intents) shares += i.quantity;
            if(py_truthy(slot_info)) append("slot_entry", merge(J{{"ticker", ticker}}, slot_info));
            if(news || play) {
                const ledger::Holding *hh = s.holdings.find(ticker);
                std::string title = py_truthy(get(row, "News_Hot_Title")) ? py_str(row.at("News_Hot_Title")) : hot_title(ticker);
                append("news_entry", J{{"ticker", ticker}, {"book", play ? "news" : ""}, {"rating", get(row, "News_Hot_Rating")}, {"runner", get(row, "Runner_Score")},
                                       {"title", news_gate::cp_slice(title, 0, 200)},
                                       {"published", py_truthy(get(row, "News_Hot_Time")) ? py_str(row.at("News_Hot_Time")) : std::string()}, {"shares", shares},
                                       {"round", hh ? hh->rounds + 1 : 1}});
            }
            if(!runner_on && !hod) row = big_gainer_plan(row, py_truthy(xq));
            if(runner_on) {
                J lv = J::object();
                for(const char *k : {"Buy_Start", "Stop_Exit", "Trail_Cap"}) lv[k] = get(row, k);
                append("runner_mode", J{{"ticker", ticker}, {"reads", xq}, {"skipped", skipped}, {"levels", lv}, {"shares", shares},
                                        {"exit_plan", "no Target 1; out on " + py_str(attr(settings, "explosive_trail_closes")) + " 5m closes under EMA9, the stop or the flatten"}});
            }
            std::string et = entry_type(row, play, news, slot_info);
            J lv = J::object();
            for(const auto &k : LEVEL_KEYS()) lv[k] = get(row, k);
            J line = J{{"ticker", ticker}, {"levels", lv}};
            if(py_truthy(get(row, "Model"))) line["model"] = row.at("Model");
            if(py_truthy(get(row, "Pattern_Names"))) {
                J pp = J::object();
                for(const char *k : {"Pattern_Names", "Pattern_Signal", "Pattern_Score_Adj", "Pattern_Stop"}) pp[k] = get(row, k);
                line["patterns"] = pp;
            }
            if(candle_passed.count(ticker)) line["candle_fill"] = true;
            line = merge(line, tox_fields(row));
            line["entry_type"] = et;
            if(py_truthy(get(htf_seen, ticker))) line["htf"] = htf_seen.at(ticker);
            bool full = intents.size() == 1 && emode != strategy::SCALE_IN;
            line = merge(line, entry_extras(ticker, row, et, full ? 1 : 0, J(shares)));
            if(py_truthy(get(tech_seen, ticker))) line["tech"] = tech_seen.at(ticker);
            if(candle) {
                J cd = J::object();
                for(const char *k : {"Pattern_Names", "Pattern_Signal", "Book_Ref", "Rule_Source", "Entry_Rule", "Stop_Rule", "Target_Rule"}) cd[k] = get(row, k);
                line["candle"] = cd;
            }
            if(china) line["china"] = py_truthy(get(row, "China_Info")) ? row.at("China_Info") : J::object();
            line = merge(line, quota_fields(ticker));
            append("entry_levels", line);
            try {
                for(auto &i : intents) place({i});
            } catch(const broker::BrokerError &e) {
                if(e.closing_only()) {
                    append("restricted", J{{"ticker", ticker}, {"message", e.what()}});
                    restricted.insert(ticker);
                } else ticker_error(ticker, e);
                continue;
            }
            entered.push_back(ticker + " (" + emode + ", " + std::to_string(shares) + " sh" + (play ? ", news" : "") + (reentry ? ", re-entry" : "") + ")");
            if(news || play) news_ordered(row, shares);
        }
        return entered;
    }

    // the virtual broker's order size limit (max_order_pct_adv of the average daily volume): '' elsewhere
    std::string liquidity_reason(const std::string &ticker, const std::vector<planner::OrderIntent> &intents) {
        if(!has("average_daily_volume")) return "";
        J model;
        try { model = b.call("attr", J{{"name", "model"}}); } catch(const std::exception &) { return ""; }
        double pct = py_truthy(get(model, "max_order_pct_adv")) ? fnum(model.at("max_order_pct_adv"), "p") : 0;
        if(pct <= 0) return "";
        J adv;
        try { adv = b.call("average_daily_volume", J{{"ticker", ticker}, {"day", day}}); } catch(const std::exception &) { return ""; }
        long long qty = 0;
        for(auto &i : intents) qty = std::max(qty, i.quantity);
        if(py_truthy(adv) && double(qty) > fnum(adv, "adv") * pct / 100)
            return "liquidity: " + fmt_commas(double(qty), 0) + " shares over " + fmt_g(pct) + "% of the average daily volume " + fmt_commas(fnum(adv, "adv"), 0);
        return "";
    }

    bar_cache::Fetch cache_fetch() {
        auto bars = io.bars_many;
        return [bars](const std::vector<std::string> &syms, double begin_utc) -> J {
            if(!bars) throw RuleError("RuntimeError: no bars source");
            mtf_feed::BarsQuery q;
            q.symbols = syms;
            q.start = mtf_feed::utc_iso(begin_utc);
            q.timeout = mtf_feed::FETCH_TIMEOUT;
            return bars(q);
        };
    }
