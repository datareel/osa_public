// trader_gates.inc (inside class Trader, trader.h): the shared pre-buy checks every buy passes (broker/pre_buy.py and
// tox_flags.py through Trader._pre_buy): step 1 the hard toxicity flags (or the China small cap check), a manual
// override, step 2 the 4-chart grid (mtf_gate) or the entry type's weighted score; the toxicity 'info' shadow lines,
// the session-only reading of a held ticker and the step 2 waivers (explosive runner, align bypass, low bounce).

    // ---- roots

    std::string news_root() const {
        const char *main = std::getenv("OSA_CORE_MAIN_DATA");
        return ((main && *main) ? fs::path(main) : fs::path(paths.data_dir)) / "news";
    }
    std::string cache_dir() const { return fs::path(news_root()).parent_path().string(); }

    // ---- toxicity

    bool tox_info() const {
        J m = attr_or(settings, "toxicity_mode", J("info"));
        std::string v = lower(strip(py_truthy(m) ? py_str(m) : "info"));
        return v != "gate";
    }

    void tox_shadow(const std::string &ticker, const std::string &why, const J &info_in, const J &step) {
        J info = py_truthy(info_in) ? info_in : J::object();
        std::string reason = "toxicity flag: " + why;
        for(const auto &r : ledger.records)
            if(eq(r, "event", "toxicity_shadow") && get(r, "ticker") == J(ticker) && py_eq(get(r, "step"), step) && get(r, "reason") == J(reason)) return;
        J row = py_truthy(get(info, "row")) ? info.at("row") : J::object();
        J flags = J::array();
        if(py_truthy(get(info, "hard_flags"))) for(const auto &f : info.at("hard_flags")) flags.push_back(py_str(f));
        if(flags.empty()) for(auto &f : flags_in(why)) flags.push_back(f);
        auto first = [](const J &a, const J &b) { return py_truthy(a) ? a : (py_truthy(b) ? b : J("")); };
        append("toxicity_shadow", J{{"ticker", ticker}, {"step", step}, {"reason", reason}, {"flags", flags},
                                    {"toxicity", info.contains("toxicity") ? info.at("toxicity") : get(row, "Toxicity")},
                                    {"reasons", first(get(info, "toxicity_reasons"), get(row, "Toxicity_Reasons"))},
                                    {"session_only", first(get(info, "session_only_reason"), get(row, "Session_Only"))},
                                    {"session", phase_j()}, {"mode", "info"}});
    }

    J borrow_status(const std::string &ticker) {
        if(!has("borrow_status")) return J();
        J r = b.call("borrow_status", J{{"symbols", J::array({ticker})}});
        return py_truthy(r) ? get(r, ticker) : J();
    }

    std::unique_ptr<tox_flags::Checker> own_checker;
    tox_flags::Checker *tox_checker = nullptr;            // set by the caller (a test); else the run's own
    J facts_all;
    bool facts_loaded = false;

    tox_flags::Checker &checker() {
        if(tox_checker) return *tox_checker;
        if(!own_checker) {
            std::vector<std::pair<std::string, tox_flags::Source>> sources;
            if(io.tox_sources) sources = io.tox_sources(news_root());
            own_checker = std::make_unique<tox_flags::Checker>(news_root(), sources);
        }
        return *own_checker;
    }
    J finviz_facts_of(const std::string &ticker) {
        if(!facts_loaded) { facts_all = facts::load(fs::path(news_root()).parent_path().string()); facts_loaded = true; }
        return facts::finviz_facts(facts_all, ticker);
    }

    static Frame tb_frame(const mtf::TB &b) {
        Frame f;
        for(size_t i = 0; i < b.size(); i++) f.push(secs_iso(b.t[i]), b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]);
        return f;
    }

    tox_flags::PreBuyInputs tox_inputs(bool night = false) {
        tox_flags::PreBuyInputs in;
        in.news_root = news_root();
        in.chk = &checker();
        in.threshold = st("toxicity_no_buy") ? J(sf("toxicity_threshold")) : J();
        in.night = night;
        in.points = toxicity::points_from(settings);
        in.china_no_long = st("china_small_cap_no_long");
        std::string root_parent = fs::path(news_root()).parent_path().string(), t_now = now;
        in.facts_fn = [this](const std::string &t) { return finviz_facts_of(t); };
        in.borrow_fn = [this](const std::string &t) { return borrow_status(t); };
        return in;
    }

    std::pair<std::string, J> pre_buy_toxicity_of(const std::string &ticker, const J &row, bool night = false) {
        auto in = tox_inputs(night);
        std::string root_parent = fs::path(news_root()).parent_path().string(), t_now = now, tk = ticker;
        in.bars_fn = [root_parent, tk, t_now]() -> std::optional<Frame> {
            auto b = bar_cache::frame(root_parent, tk, t_now, 1e9);
            if(!b) return std::nullopt;
            return tb_frame(*b);
        };
        return tox_flags::pre_buy_toxicity(ticker, row, now, in);
    }

    std::pair<std::string, J> china_check(const std::string &ticker, const J &row) {
        if(mode == "live" || !st("china_small_cap_no_long")) return {"", J::object()};
        std::string china;
        J full;
        try {
            full = tox_flags::enrich(py_truthy(row) ? row : J::object(), finviz_facts_of(ticker), J::object());
            china = toxicity::china_small_cap(full);
        } catch(const std::exception &) {
            china = "";
        }
        if(!china.empty())
            return {"china_small_cap: " + china + " (no long)", J{{"hard_flags", J::array({"china_small_cap"})}, {"china_small_cap", china}, {"row", full}}};
        return {"", J::object()};
    }

    std::pair<std::string, J> tox_step1(const std::string &ticker, const J &row) {
        if(mode == "live") return {"", J::object()};              // pre_buy.pre_buy_toxicity: the no-op hook
        if(!st("toxicity_hard_flags")) {
            auto c = china_check(ticker, row);
            if(!c.first.empty()) return c;
            return {"", J::object()};
        }
        return pre_buy_toxicity_of(ticker, row);
    }

    // _hard_flags: (the row with its toxicity, why it is not bought or '')
    std::pair<J, std::string> hard_flags(J row, const std::string &ticker, bool night = false) {
        if(mode == "live") return {row, ""};
        std::string why;
        if(!st("toxicity_hard_flags")) {
            auto c = china_check(ticker, row);
            why = c.first;
            if(!why.empty() && py_truthy(get(c.second, "row"))) row = c.second.at("row");
        } else {
            auto r = pre_buy_toxicity_of(ticker, row, night);
            row = r.second.at("row");
            why = r.first;
        }
        if(!why.empty() && tox_info()) {
            J fl = J::array();
            for(auto &f : flags_in(why)) fl.push_back(f);
            tox_shadow(ticker, why, J{{"hard_flags", fl}, {"row", row}}, J(night ? "night" : "place"));
            why = "";
        }
        return {row, why};
    }

    // ---- a manual override

    std::set<std::string> override_seen;

    J override_of(const std::string &ticker) {
        J o;
        try { o = get(overrides::load(paths.mode_dir(mode), now), pyjson::py_upper(ticker)); } catch(const std::exception &) { return J::object(); }
        if(!py_truthy(o)) return J::object();
        std::string t = pyjson::py_upper(ticker);
        std::string k = dumps_compact(J::array({t, get(o, "set"), get(o, "action")}));
        if(!override_seen.count(k)) {
            bool seen = false;
            for(const auto &r : ledger.records)
                if(eq(r, "event", "override") && get(r, "ticker") == J(t) && py_eq(get(r, "set"), get(o, "set")) && py_eq(get(r, "action"), get(o, "action"))) { seen = true; break; }
            if(!seen) {
                J line = J{{"ticker", t}};
                for(auto it = o.begin(); it != o.end(); ++it) {
                    if(it.key() == "ticker") throw RuleError("TypeError: multiple values for keyword argument 'ticker'");
                    line[it.key()] = it.value();
                }
                append("override", line);
            }
        }
        override_seen.insert(k);
        return o;
    }

    // ---- the grid (mtf_matrix) and the score

    bool score_mode() const {
        J m = attr_or(settings, "pre_buy_mode", J("vetoes"));
        return lower(py_truthy(m) ? py_str(m) : "vetoes") == "score";
    }
    bool mtf_on() const { return st("mtf_matrix_record") || st("mtf_gate"); }

    J mtf_of(const std::string &ticker) {
        try { return mtf_feed::for_ticker(ticker, now, cache_dir(), io.bars_many); }
        catch(const std::exception &e) { return mtf::na(std::string("RuntimeError: ") + e.what()); }
    }

    // book_gate (personal core 11/27: "just use the 7 indicators and level2 data"; personal 11/25: "When there are more
    // sellers than buyers the price will drop ... that is only clear on 50 levels"): with book_gate "on", a buy waits
    // while the full 50-level book has sellers leading (sellers_lead / sellers_strong). No book read: no refusal
    std::string book_gate_of(const std::string &ticker, const J &last) {
        J g = attr_or(settings, "book_gate", J("off"));
        if(!g.is_string() || g.get<std::string>() != "on" || mode == "live") return "";
        try {
            depth::Collector *col = depth_collector();
            if(!col) return "";
            J n = col->book_narrative(ticker, last, J(), "BUY", "entry");
            std::string fb = py_str(get(n, "full_book"));
            if(fb == "sellers_strong") return "step3 book: sellers strong across the 50-level book";
            if(fb == "sellers_lead") return "step3 book: sellers lead the 50-level book";
        } catch(const std::exception &) {}
        return "";
    }

    std::string mtf_gate_of(const std::string &ticker) {
        if(!st("mtf_gate")) return "";
        J bt = attr_or(settings, "mtf_gate_bear_tfs", J(3)), al = attr_or(settings, "mtf_gate_min_align", J(0));
        J m = mtf_of(ticker);
        J ck = attr_or(settings, "mtf_checks", J(""));
        bool daily = py_truthy(attr_or(settings, "mtf_gate_daily", J(false)));
        std::vector<std::string> checks;
        if(py_truthy(ck)) {
            std::string c = py_str(ck);
            for(size_t a = 0, b; a <= c.size(); a = b + 1) {
                b = c.find(',', a);
                if(b == std::string::npos) b = c.size();
                std::string n = lower(c.substr(a, b - a));
                n.erase(0, n.find_first_not_of(" \t"));
                n.erase(n.find_last_not_of(" \t") + 1);
                if(n == "ma50") n = "sma50";
                if(n == "ma200") n = "sma200";
                if(!n.empty()) checks.push_back(n);
            }
        }
        if(!checks.empty() || daily) m = mtf::rescore(m, checks, daily);
        std::string why = mtf::gate(m, py_truthy(bt) ? (int)fnum(bt, "bt") : 0, py_truthy(attr_or(settings, "mtf_gate_4h_5m", J(true))),
                                    py_truthy(al) ? (int)fnum(al, "al") : 0);
        if(!why.empty() && py_truthy(attr_or(settings, "mtf_gate_volume_ok", J(false)))) {
            std::string vol = volume_holds(ticker);
            if(!vol.empty()) {
                append("mtf_waived", J{{"ticker", ticker}, {"gate", why}, {"volume", vol}});
                return "";
            }
        }
        return why;
    }

    // mtf_gate_volume_ok (personal core 11/25: "we don't want to count out a stock for being bearish especially when the
    // volume remains high at the bottom"): the volume of the session's last 3 closed bars against its average bar;
    // the read ('3 bar avg X vs session avg Y') when it holds at or over it, '' when not or unknown
    std::string volume_holds(const std::string &ticker) {
        try {
            const auto &pb = plan_bars(ticker);
            if(!pb || pb->empty() || phase.empty()) return "";
            Frame full = plan_rules::bars_to(*pb, now);
            double tn = now_s();
            Frame closed = frame_where(full, [&](size_t i) { return ts(full, i) + 60 <= tn; });
            Frame sess = runner::phase_bars(runner::today_of(closed, now), phase);
            if(sess.size() < 6 || !sess.has_volume) return "";
            Col v = runner::vol0(sess);
            size_t n = v.size();
            double all = 0, last = 0;
            for(size_t i = 0; i < n; i++) all += v[i];
            for(size_t i = n - 3; i < n; i++) last += v[i];
            all /= double(n);
            last /= 3.0;
            if(!(all > 0) || last < all) return "";
            return "3 bar avg " + fmt("%.0f", last) + " vs session avg " + fmt("%.0f", all);
        } catch(const std::exception &) { return ""; }
    }

    std::pair<std::string, J> profile_of(const std::string &etype) const {
        std::string ptype = pre_buy::profile_type(etype.empty() ? "plan_limit" : etype);
        J all = pre_buy::profiles(attr_or(settings, "pre_buy_profiles", J::object()));
        return {ptype, all.contains(ptype) ? all.at(ptype) : J::object()};
    }

    Opt turnover(const std::string &ticker, const J &row) {
        J info = get(pre_info, pyjson::py_upper(ticker));
        if(!info.is_object()) info = J::object();
        if(!get(info, "turnover_pct").is_null()) {
            try { return reg::to_float(info.at("turnover_pct"), "float"); } catch(const std::exception &) {}
        }
        J fl = py_truthy(get(info, "float")) ? info.at("float") : get(py_truthy(row) ? row : J::object(), "Float_Shares");
        J t = mtf::turnover_pct(mtf_feed::today_bars(cache_dir(), ticker, now), fl);
        return num(t);
    }

    J score_seen = J::object();

    J score_info(const std::string &ticker, const J &row_in, const J &last, const std::string &etype) {
        auto pp = profile_of(etype);
        const std::string &ptype = pp.first;
        const J &prof = pp.second;
        try {
            J row = row_in;
            J m = mtf_of(ticker);
            mtf::TB m1 = mtf_feed::today_bars(cache_dir(), ticker, now);
            Opt price = py_truthy(last) ? Opt(reg::to_float(last, "float")) : (m1.size() ? Opt(m1.c.back()) : num(get(py_truthy(row) ? row : J::object(), "Close")));
            std::optional<Frame> b5;
            if(m1.size()) b5 = tb_frame(mtf::resample(m1, 5, entry_discipline::naive_et(now)));
            Opt turn = turnover(ticker, row);
            int htf_block = -1;
            if(price && *price) {
                try {
                    auto pair = mtf_feed::htf_fetch({ticker}, day, cache_dir(), io.bars_many).at(ticker);
                    J ctx = htf::context_at(ticker, now, *price, htf::from_bars(pair.first), htf::from_bars(pair.second));
                    if(py_truthy(ctx)) htf_block = htf::htf_blocks(ctx, fnum(attr_or(settings, "htf_resistance_pct", J(5.0)), "htf")).empty() ? 0 : 1;
                } catch(const std::exception &) {}
            }
            J info = get(pre_info, pyjson::py_upper(ticker));
            if(!info.is_object()) info = J::object();
            if(tox_info()) {
                J f = J::object();
                for(auto it = info.begin(); it != info.end(); ++it) if(it.key() != "toxicity" && it.key() != "flags") f[it.key()] = it.value();
                info = f;
                J r = py_truthy(row) ? row : J::object();
                r["Toxicity"] = nullptr;
                row = r;
            }
            pre_buy::Limits lim = pre_buy::Limits::from_settings(settings);
            J comps = pre_buy::components(m, row, info, price, b5 ? &*b5 : nullptr, turn, htf_block, lim);
            J sw = pre_buy::switch_context(m, price, turn, info, row, lim);
            auto sc = pre_buy::score(comps, prof, sw);
            J parts = J::array();
            for(const auto &p : sc.parts) parts.push_back(J::array({p.first, p.second}));
            J sws = J::array();
            for(auto it = sw.begin(); it != sw.end(); ++it) if(py_truthy(it.value())) sws.push_back(it.key());
            return J{{"type", ptype}, {"score", sc.total}, {"threshold", prof.contains("threshold") ? prof.at("threshold") : J(pre_buy::BASE)},
                     {"veto", sc.veto}, {"parts", parts}, {"components", comps}, {"switches", sws},
                     {"reason", pre_buy::score_reason(comps, prof, sw)}, {"daily_bearish", get(m, "daily_bearish")},
                     {"exits", py_truthy(get(prof, "exits")) ? prof.at("exits") : J::object()}};
        } catch(const std::exception &e) {
            return J{{"type", ptype}, {"na", news_gate::cp_slice(mtf_feed::py_str_error(e), 0, 120)}, {"reason", ""}};
        }
    }

    std::string score_reason_of(const std::string &ticker, const J &row, const J &last, const std::string &etype) {
        J sc = score_info(ticker, row, last, etype);
        score_seen[pyjson::py_upper(ticker)] = sc;
        return py_truthy(get(sc, "reason")) ? "step2 " + py_str(sc.at("reason")) : "";
    }

    // ---- the shared pre-buy check

    std::map<std::string, std::string> pre_memo;

    std::string pre_buy_why(const std::string &ticker, const J *row, const J &last, const std::string &etype = "") {
        std::string up = pyjson::py_upper(ticker);
        std::string key = up + "|" + now.substr(0, 16);
        auto hit = pre_memo.find(key);
        if(hit != pre_memo.end()) return hit->second;
        std::pair<std::string, J> s1;
        try { s1 = tox_step1(ticker, row && py_truthy(*row) ? *row : J::object()); }
        catch(const std::exception &) { s1 = {"", J::object()}; }
        std::string why = s1.first;
        J info = py_truthy(s1.second) ? s1.second : J::object();
        pre_info[up] = info;
        if(info.contains("hard_flags")) {
            if(py_truthy(info.at("hard_flags"))) {
                std::string f;
                for(const auto &x : info.at("hard_flags")) f += (f.empty() ? "" : ", ") + py_str(x);
                why = "hard flags " + f + (why.empty() ? "" : " (" + why + ")");
            } else why = "";
        }
        if(!why.empty() && tox_info()) { tox_shadow(ticker, why, info, J(1)); why = ""; }
        J ov = override_of(ticker);
        std::string out;
        if(!why.empty()) out = "step1 toxicity: " + why;
        else if(eq(ov, "action", "block"))
            out = "override block: " + (py_truthy(get(ov, "reason")) ? py_str(ov.at("reason")) : std::string("manual")) + " (by " + py_str(get(ov, "actor")) +
                  ", until " + py_str(get(ov, "until")) + ")";
        else if(eq(ov, "action", "allow")) out = "";
        else if(score_mode()) out = score_reason_of(ticker, row ? *row : J(), last, etype);
        else {
            std::string g = mtf_gate_of(ticker);
            if(!g.empty()) out = "step2 mtf: " + (g.rfind("mtf gate: ", 0) == 0 ? g.substr(10) : g);
        }
        if(out.empty()) out = book_gate_of(ticker, last);
        if(pre_memo.size() > 5000) pre_memo.clear();
        pre_memo[key] = out;
        return out;
    }

    J mtf_refusal(const std::string &ticker, const std::string &reason) {
        if(reason.rfind("step2 mtf", 0) == 0) return J{{"mtf", mtf::compact(mtf_of(ticker))}};
        if(reason.rfind("step2 ", 0) == 0) {
            J sc = get(score_seen, pyjson::py_upper(ticker));
            if(!sc.is_object()) sc = J::object();
            J pb = J::object();
            for(const char *k : {"type", "score", "threshold", "veto", "parts", "components"}) pb[k] = get(sc, k);
            return J{{"mtf", mtf::compact(mtf_of(ticker))}, {"pre_buy", pb}};
        }
        return J::object();
    }

    // ---- session only and the step 2 waivers

    // (why the held ticker is session_only or '', the session it was entered in)
    std::pair<std::string, J> session_only(const std::string &ticker) const {
        std::string why;
        J ph;
        for(const auto &r : ledger.records) {
            if(get(r, "ticker") != J(ticker)) continue;
            if(eq(r, "event", "entry_levels")) {
                ph = py_truthy(get(r, "session")) ? r.at("session") : J(risk::session_of(py_str(r.at("time")), osacal::close_minute(day, io.closes)));
                if(py_truthy(get(r, "session_only"))) why = py_str(r.at("session_only"));
            } else if(eq(r, "event", "session_only")) {
                if(py_truthy(get(r, "reason"))) why = py_str(r.at("reason"));
            }
        }
        return {why, ph};
    }

    std::set<std::string> align_now, bounce_now, explosive_now;

    std::set<std::string> model_entries(const std::string &model) const {
        std::set<std::string> out;
        for(const auto &r : ledger.records)
            if(eq(r, "event", "entry_levels") && (get(r, "model") == J(model) || get(get(r, "levels"), "Model") == J(model))) out.insert(py_str(r.at("ticker")));
        return out;
    }

    bool step2_waived(const std::string &ticker, const std::string &why) {
        if(why.rfind("step2 ", 0) != 0) return false;
        if(attr_or(settings, "align_bypass", J("off")) == J("on") && (align_now.count(ticker) || py_truthy(get(levels(ticker, J::object()), "Align_Bypass"))))
            return true;
        if(bounce_now.count(ticker) || (attr(settings, "low_bounce") == J("on") && model_entries("low_bounce").count(ticker))) return true;
        if(attr(settings, "explosive_runner") != J("on")) return false;
        const J &skip = attr(settings, "explosive_skip");
        bool in = false;
        if(py_truthy(skip)) for(const auto &x : skip) if(x == J("step2")) in = true;
        if(!in) return false;
        if(explosive_now.count(ticker)) return true;
        return get(levels(ticker, J::object()), "Exit_Plan") == J("runner");
    }
