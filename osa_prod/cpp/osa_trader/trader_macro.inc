// trader_macro.inc: the macro event rule's trader methods (trader.py _macro_mode / _macro / _macro_log / _macro_entry /
// _macro_pass / _macro_exit), included inside the Trader class body. The logic is macro_gate::Rule (macro_gate.h);
// this lends it the trader's clock, ledger and order actions. macro_mode off (the default): nothing runs.

    std::unique_ptr<macro_gate::Rule> macro_rule;

    std::string macro_mode() const {
        J m = attr_or(settings, "macro_mode", J("off"));
        return py_truthy(m) ? py_str(m) : "off";
    }

    macro_gate::Rule &macro() {
        if(!macro_rule) {
            macro_gate::Host hs;
            hs.settings = [this]() -> const J & { return settings; };
            hs.now = [this]() { return now; };
            hs.day = day;
            hs.mode_dir = paths.mode_dir(mode);
            hs.extended = [this]() { return extended(); };
            hs.ledger = &ledger;
            hs.open_entry_orders = [this]() {
                std::vector<J> out;
                ledger::DayState s = state();
                std::string entry = "entry";
                for(const J *o : s.open_orders(nullptr, &entry)) out.push_back(*o);
                return out;
            };
            hs.cancel = [this](const std::string &t, const J &o, const std::string &why) { J oc = o; guard(t, [&] { cancel(oc, why); }); };
            hs.raise_ok = [this](const std::string &t, double level, Opt last, Opt stop) { return raise_ok(t, level, market_ref(t, last), stop, "macro"); };
            hs.stop_out = [this](const std::string &t, const std::vector<J> &ex, double last, const std::string &why) { stop_out(t, ex, last, why); };
            hs.follow_stop = [this](const std::vector<J> &ex, double level) { follow_stop(ex, level); };
            macro_rule = std::make_unique<macro_gate::Rule>(hs);
            macro_rule->rethrow_ = [](const std::exception &e) { return dynamic_cast<const broker::BrokerError *>(&e) != nullptr; };
        }
        return *macro_rule;
    }

    void macro_pass() {
        if(macro_mode() == "off") return;
        macro().pass();
    }
