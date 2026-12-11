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

// ----------------------------------------------------------- //
// osa_core: the SIP cores on osa_prod (cores.h; the C++ twin of osa_public's `python -m osa_sip.cores.registry`).
//
//   osa_core list                          every core, its role, run / data mode and data root
//   osa_core devcores                      the names of the cores that are not production (the candidates), one a line
//   osa_core show [NAME] [--json]          one core's manifest and paths (default: OSA_CORE, else production)
//   osa_core env [--core NAME]             shell exports that select a core (nothing for the production core); a
//                                          candidate's lines also unset the broker variables (names only)
//   osa_core webinfo [--core NAME]         name, owner and modes for the website (no secrets)
//   osa_core keygate CORE                  may this core's managers run (an AI core needs an API key)? exit 0 / 1
//   osa_core init NAME [--owner U] [--run-mode virtual|paper|replay] [--data-mode shadow|independent] [--preset P]
//   osa_core preset NAME --preset P [--apply]   lay a preset's trade settings over a candidate (dry run default)
//   osa_core promote NAME --when now|weekend|"YYYY-MM-DD HH:MM" [--force] [--note TEXT] [--dry-run]
//                                          make NAME the production core with its settings (promote.h); a later time
//                                          is a request in cores/promotions.json that promote-due (cron) carries out
//   osa_core promotions | promote-cancel [NAME] | promote-due
//   osa_core registry-switch NAME [--force] [--note TEXT]   the registry alone (the Python registry's promote)
//   osa_core paper-files [--include-off]   the paper settings files the paper settings scripts may change
//   osa_core gate live|paper               '' (exit 0) or why the selected core may not trade that mode (exit 1)
//   osa_core managers stop|start|status NAME   a candidate's C++ managers: stop = write var/managers.off and stop its
//                                          SIP and trader managers (osa_prod's wrappers); start = remove managers.off
//                                          and ensure them; status = on / off and their pids (the halt / resume steps)
//
// Exit 0 fine, 1 a refused gate, 2 a core error (ERROR: on stderr), 64 bad options. `replay` stays the Python
// development tool (osa_public automate/osa_core.sh replay, through osa_study.sh).
// ----------------------------------------------------------- //
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

#include <cstdio>
#include <fstream>
#include <iostream>
#include <regex>
#include <string>
#include <vector>

#include "promote.h"

static const double SIP_START_CAPITAL = 25000.0;     // personal 11/30/2026: SIP 25K, TAM 50K, FAM 100K

using namespace osacore;

static std::string self_repo() {
    std::string r = env_get("OSA_REPO");
    if(!r.empty()) return r;
    char buf[4096];
    ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
    if(n <= 0) return "";
    buf[n] = 0;
    return fs::path(buf).parent_path().parent_path().parent_path().string();
}

static std::string pad(const std::string &s, size_t w) { return s.size() >= w ? s : s + std::string(w - s.size(), ' '); }

static std::string shell_quote(const std::string &v) {
    std::string o = "'";
    for(char c : v) o += c == '\'' ? std::string("'\\''") : std::string(1, c);
    return o + "'";
}

static std::string logs_file(const std::string &main) {
    std::string l = env_get("OSAlogs").empty() ? main + "/logs" : env_get("OSAlogs");
    fs::create_directories(l);
    return l + "/osa_core_promote.log";
}

static int usage() {
    std::fprintf(stderr,
                 "usage: osa_core {list,devcores,managers,keygate,webinfo,show,env,init,preset,promote,promotions,promote-cancel,promote-due,registry-switch,paper-files,gate} ...\n");
    return 64;
}

int main(int argc, char **argv) {
    std::vector<std::string> a(argv + 1, argv + argc);
    if(a.empty() || a[0] == "-h" || a[0] == "--help") return usage();
    std::string cmd = a[0];
    std::vector<std::string> pos;
    std::map<std::string, std::string> opt;
    std::set<std::string> flags;
    static const std::set<std::string> with_value = {"--core", "--owner", "--run-mode", "--data-mode", "--preset", "--note", "--when", "--template"};
    for(size_t i = 1; i < a.size(); i++) {
        const std::string &s = a[i];
        if(s.rfind("--", 0) == 0) {
            size_t eq = s.find('=');
            std::string k = eq == std::string::npos ? s : s.substr(0, eq);
            if(with_value.count(k)) {
                if(eq != std::string::npos) opt[k] = s.substr(eq + 1);
                else if(i + 1 < a.size()) opt[k] = a[++i];
                else return usage();
            } else if(eq == std::string::npos) flags.insert(s);
            else return usage();
        } else pos.push_back(s);
    }
    auto o = [&](const char *k) { auto it = opt.find(k); return it == opt.end() ? std::string() : it->second; };
    try {
        if(cmd == "env") {
            Core c = resolve(o("--core"));
            for(auto &kv : core_env(c)) std::cout << "export " << kv.first << "=" << shell_quote(kv.second) << "\n";
            for(auto &k : scrub_names(c)) std::cout << "unset " << k << "\n";
            return 0;
        }
        std::string main_root = main_data_dir();
        if(cmd == "webinfo") {
            Core c = resolve(o("--core"));
            J w = J::object();
            w["name"] = c.name;
            w["role"] = c.role();
            w["owner"] = c.manifest["owner"];
            w["run_mode"] = c.manifest["run_mode"];
            w["data_mode"] = c.manifest["data_mode"];
            w["side"] = "long";
            std::cout << pydumps(w, -1, true) << "\n";
            return 0;
        }
        if(cmd == "keygate") {
            if(pos.size() != 1) return usage();
            Core c = resolve(pos[0]);
            std::string why = key_gate(c.manifest);
            std::cout << (why.empty() ? "ok" : why) << "\n";
            return why.empty() ? 0 : 1;
        }
        if(cmd == "managers") {
            if(pos.size() != 2 || !(pos[0] == "stop" || pos[0] == "start" || pos[0] == "status")) return usage();
            const std::string &name = pos[1];
            static const std::regex ok("^[A-Za-z0-9_]+$");
            J reg = load_registry(main_root);
            if(!std::regex_match(name, ok) || !reg["cores"].contains(name)) { std::fprintf(stderr, "ERROR: no core %s\n", name.c_str()); return 2; }
            if(J(name) == reg["production"]) { std::fprintf(stderr, "ERROR: %s is the production core (its managers are not a candidate's)\n", name.c_str()); return 2; }
            std::string repo;
            if(const char *r = std::getenv("OSA_REPO"); r && *r) repo = r;
            else {
                char buf[4096];
                ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
                buf[n > 0 ? n : 0] = 0;
                repo = buf;
                for(int i = 0; i < 3; i++) repo = repo.substr(0, repo.rfind('/'));
            }
            std::string var = main_root + "/cores/" + name + "/var", off = var + "/managers.off";
            auto sh = [&](const std::string &c) { return std::system(("OSA_REPO=" + shell_quote(repo) + " " + c + " > /dev/null 2>&1").c_str()); };
            std::string sipm = shell_quote(repo + "/automate/osa_sip_manager.sh") + " --core " + name;
            std::string trm = shell_quote(repo + "/automate/osa_trader_manager.sh") + " --core " + name;
            if(pos[0] == "status") {
                std::cout << name << ": " << (fs::exists(off) ? "off (managers.off)" : "on") << "\n";
                return 0;
            }
            if(pos[0] == "stop") {
                fs::create_directories(var);
                { std::ofstream f(off); f << "managers off: osa_core managers stop (" << (std::getenv("USER") ? std::getenv("USER") : "?") << ")\n"; }
                int rc = 0;
                rc |= sh(sipm + " stop");
                for(const char *m : {"virtual", "paper"}) rc |= sh(trm + " --mode " + m + " stop");
                std::cout << name << ": managers.off written, its SIP and trader managers stopped" << (rc ? " (a stop reported an error)" : "") << "\n";
                return rc ? 2 : 0;
            }
            std::error_code ec;
            fs::remove(off, ec);
            std::cout << name << ": managers.off removed; the production managers start its C++ managers within a minute\n";
            return 0;
        }
        if(cmd == "devcores") {
            J reg = load_registry(main_root);
            for(auto &n : core_names(reg)) if(J(n) != reg["production"]) std::cout << n << "\n";
            return 0;
        }
        if(cmd == "list") {
            J reg = load_registry(main_root);
            std::cout << pad("core", 16) << " " << pad("role", 10) << " " << pad("run", 8) << " " << pad("data", 12) << " root\n";
            for(auto &n : core_names(reg)) {
                Core c = resolve(n);
                std::cout << pad(n, 16) << " " << pad(c.role(), 10) << " " << pad(c.run_mode(), 8) << " "
                          << pad(c.data_mode(), 12) << " " << c.root << "\n";
            }
            if(!fs::exists(registry_path(main_root)))
                std::cout << "(no " << registry_path(main_root) << ": the default, one production core 'public' on today's paths)\n";
            return 0;
        }
        if(cmd == "show") {
            if(pos.size() > 1) return usage();
            Core c = resolve(pos.empty() ? o("--core") : pos[0]);
            if(flags.count("--json")) {
                std::cout << pydumps(c.record(), 2, true) << "\n";
                return 0;
            }
            std::cout << "core " << c.name << " (" << c.role() << "), root " << c.root << "\n";
            std::vector<std::string> keys;
            for(auto it = c.manifest.begin(); it != c.manifest.end(); ++it) keys.push_back(it.key());
            std::sort(keys.begin(), keys.end());
            for(auto &k : keys) std::cout << "  " << pad(k, 16) << " " << pydumps(c.manifest[k]) << "\n";
            for(auto &w : c.warnings) std::cout << "WARNING: " << w << "\n";
            return 0;
        }
        if(cmd == "init") {
            if(pos.size() != 1) return usage();
            std::string rm = opt.count("--run-mode") ? o("--run-mode") : "virtual";
            std::string dm = opt.count("--data-mode") ? o("--data-mode") : "shadow";
            if(rm == "live" || !has(RUN_MODES, rm) || !has(DATA_MODES, dm)) return usage();
            J presets = load_presets(self_repo());
            std::string root;
            auto made = init_core(main_root, pos[0], o("--owner"), rm, dm, presets, o("--preset"), root, eastern_now());
            std::cout << "core " << pos[0] << " added: " << root << " (run_mode " << rm << ", data_mode " << dm << ")\n";
            for(auto &p : made) std::cout << "  trading profile from production: " << p << "\n";
            // personal 11/27: "for new cores we also start with a blank slate with the option to select a template as a
            // starting point": --template CORE copies that core's trade settings and AI playbook; --blank starts an
            // AI core on a blank slate (its own playbook, any-setting self-tune)
            if(!o("--template").empty()) {
                std::string src = main_root + "/cores/" + o("--template");
                std::error_code ec;
                for(const char *f : {"/trading/trade_settings_paper.json", "/agent/playbook.md"})
                    if(fs::exists(src + f, ec)) {
                        fs::create_directories(fs::path(root + f).parent_path(), ec);
                        fs::copy_file(src + f, root + f, fs::copy_options::overwrite_existing, ec);
                        std::cout << "  template " << o("--template") << ": " << std::string(f).substr(1) << "\n";
                    }
            }
            {   // personal 11/30/2026: "SIP = 25K, TAM = 50K and FAM = 100K ... on all cores when they start": every new SIP
                // core's virtual account starts with $25K (and its exposure and goal base capital match it)
                std::string sp = root + "/trading/trade_settings_paper.json";
                J s = read_settings(sp);
                s["virtual_cash"] = SIP_START_CAPITAL;
                s["goal_base_capital"] = SIP_START_CAPITAL;
                if(!s.contains("max_total_exposure") || !s["max_total_exposure"].is_number() || s["max_total_exposure"].get<double>() < SIP_START_CAPITAL)
                    s["max_total_exposure"] = SIP_START_CAPITAL;
                std::error_code ec;
                fs::create_directories(root + "/trading", ec);
                atomic_write(sp, pydumps(s, 2, true) + "\n");
                std::cout << "  start capital: $25,000 (virtual_cash, goal_base_capital, max_total_exposure)\n";
            }
            if(flags.count("--blank")) {
                std::error_code ec;
                fs::create_directories(root + "/etc", ec);
                for(const char *f : {"agent_blank_slate.on", "agent_self_tune_any.on", "agent_self_tune.on"})
                    std::ofstream(root + "/etc/" + f) << "blank slate (osa_core init --blank)\n";
                std::cout << "  blank slate: its own playbook, any-setting self-tune\n";
            }
            return 0;
        }
        if(cmd == "preset") {
            if(pos.size() != 1 || o("--preset").empty()) return usage();
            J presets = load_presets(self_repo());
            bool apply = flags.count("--apply") > 0;
            std::string path;
            auto changes = apply_preset(main_root, pos[0], presets, o("--preset"), apply, path, eastern_now());
            std::string verb = apply ? "set" : "would set";
            for(auto &ch : changes)
                std::cout << "  " << verb << " " << ch.key << ": " << pydumps(ch.old) << " -> " << pydumps(ch.now) << "\n";
            std::cout << path << ": " << changes.size() << " change(s) " << (apply ? "written" : "found")
                      << ((apply || changes.empty()) ? "" : " (dry run: --apply)") << "\n";
            return 0;
        }
        // promote / promote-due / promote-cancel / registry-switch hold cores/promotions.lock for their whole run (review
        // 11/20: cron's promote-due and a manual promote could run the same promotion twice); a second one waits 300 s
        int plock = -1;
        if(cmd == "promote" || cmd == "promote-due" || cmd == "promote-cancel" || cmd == "registry-switch") {
            fs::create_directories(main_root + "/cores");
            plock = ::open((main_root + "/cores/promotions.lock").c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
            bool got = false;
            int tries = cmd == "promote-due" ? 1 : 600;            // cron's run never queues behind another (the next minute tries)
            for(int i = 0; plock >= 0 && i < tries && !(got = ::flock(plock, LOCK_EX | LOCK_NB) == 0); i++) if(i + 1 < tries) usleep(500000);
            if(!got) {
                if(cmd == "promote-due") return 0;                  // the next minute's run tries again
                std::fprintf(stderr, "ERROR: another promotion holds %s/cores/promotions.lock\n", main_root.c_str());
                return 2;
            }
        }
        if(cmd == "registry-switch") {      // the registry alone (the Python registry's promote; tests and repairs)
            if(pos.size() != 1) return usage();
            for(auto &m : set_production(main_root, pos[0], flags.count("--force") > 0, o("--note"), eastern_now()))
                std::cout << m << "\n";
            return 0;
        }
        if(cmd == "promote") {
            if(pos.size() != 1 || o("--when").empty()) {
                std::fprintf(stderr, "usage: osa_core promote NAME --when now|weekend|\"YYYY-MM-DD HH:MM\" [--force] [--note TEXT] [--dry-run]\n");
                return 64;
            }
            Eastern now = eastern_now();
            std::string name = pos[0];
            Core c = resolve(name);
            if(c.production) throw CoreError(name + " is already the production core");
            load_manifest(main_root, name, true);              // valid as production
            time_t at = when_epoch(o("--when"), now);
            bool force = flags.count("--force") > 0, dry = flags.count("--dry-run") > 0;
            std::string scripts = self_repo() + "/automate";
            if(!env_get("OSA_CORE_SCRIPTS").empty()) scripts = env_get("OSA_CORE_SCRIPTS");
            if(at <= epoch_of(now) + 30) {
                PromoteResult r = run_promotion(main_root, name, force, o("--note"), scripts, logs_file(main_root), now, dry);
                for(auto &n : r.notes) std::cout << n << "\n";
                if(!r.done) { std::fprintf(stderr, "ERROR: promote %s refused: %s\n", name.c_str(), r.why.c_str()); return 2; }
                return 0;
            }
            Eastern ae = eastern_at(at);
            if(dry) { std::cout << "dry run: promote " << name << " would be scheduled for " << ae.iso(false) << "\n"; return 0; }
            J p = load_promotions(main_root);
            for(auto &e : p) if(e["status"] == J("pending")) { e["status"] = "replaced"; e["finished"] = now.iso(false); }
            J e = J::object();
            e["core"] = name;
            e["when"] = o("--when");
            e["at"] = ae.iso(false);
            e["at_epoch"] = (long long)at;
            e["force"] = force;
            e["note"] = o("--note");
            e["requested"] = now.iso(false);
            e["user"] = login_user();
            e["status"] = "pending";
            p.push_back(e);
            while(p.size() > 50) p.erase(p.begin());
            save_promotions(main_root, p);
            std::cout << "promote " << name << " scheduled for " << ae.iso(false) << " (" << o("--when") << "; osa_core promote-due runs it)\n";
            return 0;
        }
        if(cmd == "promotions") {
            J p = load_promotions(main_root);
            if(p.empty()) { std::cout << "no promotion requests\n"; return 0; }
            for(auto &e : p)
                std::cout << pad(reg::py_str(e["status"]), 9) << " " << pad(reg::py_str(e["core"]), 14) << " at " << reg::py_str(e["at"])
                          << " (" << reg::py_str(e["when"]) << (reg::truthy(e["force"]) ? ", force" : "") << ")"
                          << (e.contains("result") ? " - " + reg::py_str(e["result"]) : std::string()) << "\n";
            return 0;
        }
        if(cmd == "promote-cancel") {
            J p = load_promotions(main_root);
            int n = 0;
            for(auto &e : p)
                if(e["status"] == J("pending") && (pos.empty() || e["core"] == J(pos[0]))) { e["status"] = "cancelled"; e["finished"] = eastern_now().iso(false); n++; }
            save_promotions(main_root, p);
            std::cout << n << " pending promotion(s) cancelled\n";
            return 0;
        }
        if(cmd == "promote-due") {          // cron every minute: a pending request whose time came
            J p = load_promotions(main_root);
            Eastern now = eastern_now();
            time_t t = epoch_of(now);
            std::string scripts = env_get("OSA_CORE_SCRIPTS").empty() ? self_repo() + "/automate" : env_get("OSA_CORE_SCRIPTS");
            bool changed = false;
            for(auto &e : p) {
                if(e["status"] != J("pending") || e["at_epoch"].get<long long>() > (long long)t) continue;
                std::string name = reg::py_str(e["core"]);
                PromoteResult r;
                try {
                    r = run_promotion(main_root, name, reg::truthy(e["force"]), reg::py_str(e["note"]), scripts, logs_file(main_root), now);
                } catch(const std::exception &x) { r.why = x.what(); }
                for(auto &n : r.notes) std::cout << now.iso(false) << " " << n << "\n";
                if(r.done) { e["status"] = "done"; e["finished"] = now.iso(false); e["result"] = "promoted"; changed = true; }
                else if(r.retry && t - e["at_epoch"].get<long long>() < 3600) {
                    if(!e.contains("waiting") || e["waiting"] != J(r.why)) { e["waiting"] = r.why; changed = true; }
                    std::cout << now.iso(false) << " promote " << name << " waits: " << r.why << "\n";
                } else { e["status"] = "failed"; e["finished"] = now.iso(false); e["result"] = r.why; changed = true;
                    std::cout << now.iso(false) << " promote " << name << " FAILED: " << r.why << "\n"; }
                break;                       // one promotion a minute
            }
            if(changed) save_promotions(main_root, p);
            return 0;
        }
        if(cmd == "paper-files") {
            for(auto &p : paper_settings_files(main_root, flags.count("--include-off") > 0)) std::cout << p << "\n";
            return 0;
        }
        if(cmd == "gate") {
            if(pos.size() != 1 || (pos[0] != "live" && pos[0] != "paper")) return usage();
            std::string why = pos[0] == "live" ? live_refusal() : paper_refusal();
            if(!why.empty()) std::cout << why << "\n";
            return why.empty() ? 0 : 1;
        }
        if(cmd == "replay") {
            std::fprintf(stderr, "ERROR: replay is the Python development tool: osa_public automate/osa_core.sh replay "
                                 "(through automate/osa_study.sh)\n");
            return 2;
        }
        return usage();
    } catch(const CoreError &e) {
        std::fprintf(stderr, "ERROR: %s\n", e.what());
        return 2;
    } catch(const std::exception &e) {
        std::fprintf(stderr, "ERROR: %s\n", e.what());
        return 2;
    }
}
