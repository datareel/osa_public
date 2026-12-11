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

// osa_core_agent: runs the AI agent core's agent at one decision point (agent_runner.h; automate/osa_core_agent.sh).
//
//   osa_core_agent run --core NAME --point session_plan|pick_review|sizing|exits|nightly_tune [--key K]
//
// The command line of python/osa_sip/osa_sip/cores/agent_runner.py main(), argparse's messages and exit codes
// included: prints the run's JSON (indent 1); exit 0 when the core applies the decision, 1 when it falls back to
// Public's, 2 for a core or runner refusal (ERROR: on stderr) or bad options, 64 without a command. Errors the Python
// runner does not catch (a missing claude binary, an API error) print their class and message on stderr, exit 1.
// Tests only: OSA_AGENT_TEST_NOW=YYYY-MM-DDTHH:MM:SS[.ffffff] (naive local time) is the clock of the run.

#include <cstdio>

#include "agent_runner.h"

using namespace otr;

static const char *PROG = "osa_core_agent";
static const char *TOP_USAGE = "usage: osa_core_agent [-h] {run} ...\n";
static const char *RUN_USAGE =
    "usage: osa_core_agent run [-h] --core CORE --point\n"
    "                          {session_plan,pick_review,sizing,exits,nightly_tune,trade_plan}\n"
    "                          [--key KEY]\n";

static int top_error(const std::string &m) {
    std::fprintf(stderr, "%s%s: error: %s\n", TOP_USAGE, PROG, m.c_str());
    return 2;
}
static int run_error(const std::string &m) {
    std::fprintf(stderr, "%s%s run: error: %s\n", RUN_USAGE, PROG, m.c_str());
    return 2;
}

struct Args {
    bool have_core = false, have_point = false, have_key = false;
    std::string core, point, key;
};

// a long option or a unique prefix of one ('' when none; '?' when ambiguous)
static std::string match_long(const std::string &a, const std::vector<std::string> &opts) {
    std::string name = a.substr(0, a.find('='));
    for(const auto &o : opts) if(o == name) return o;
    std::string hit;
    for(const auto &o : opts)
        if(o.rfind(name, 0) == 0) { if(!hit.empty()) return "?"; hit = o; }
    return hit;
}

int main(int argc, char **argv) {
    std::vector<std::string> a(argv + 1, argv + argc);
    std::vector<std::string> extras;
    size_t i = 0;
    bool command = false;
    for(; i < a.size(); i++) {
        const std::string &s = a[i];
        if(s == "-h" || (s.size() > 2 && s.rfind("--", 0) == 0 && std::string("--help").rfind(s, 0) == 0)) {
            std::printf("%s\nRun the Claude_AI core agent at a decision point\n\npositional arguments:\n  {run}\n\noptions:\n"
                        "  -h, --help  show this help message and exit\n", TOP_USAGE);
            return 0;
        }
        if(!s.empty() && s[0] == '-' && s != "-") { extras.push_back(s); continue; }
        if(s != "run") return top_error("argument command: invalid choice: " + pyjson::py_repr(s) + " (choose from run)");
        command = true;
        i++;
        break;
    }
    if(!command) {
        if(!extras.empty()) {
            std::string j;
            for(size_t k = 0; k < extras.size(); k++) j += (k ? " " : "") + extras[k];
            return top_error("unrecognized arguments: " + j);
        }
        std::fprintf(stderr, "%s", TOP_USAGE);
        return 64;
    }
    Args args;
    const std::vector<std::string> opts{"--help", "--core", "--point", "--key"};
    for(; i < a.size(); i++) {
        const std::string &s = a[i];
        if(s == "-h") {
            std::printf("%s\noptions:\n  -h, --help            show this help message and exit\n  --core CORE\n"
                        "  --point {session_plan,pick_review,sizing,exits,nightly_tune,trade_plan}\n"
                        "  --key KEY             session_plan: pre | regular | post\n", RUN_USAGE);
            return 0;
        }
        if(s.size() > 2 && s.rfind("--", 0) == 0) {
            std::string o = match_long(s, opts);
            if(o == "?") {
                std::string name = s.substr(0, s.find('=')), m;
                for(const auto &x : opts) if(x.rfind(name, 0) == 0) m += (m.empty() ? "" : ", ") + x;
                return run_error("ambiguous option: " + name + " could match " + m);
            }
            if(o == "--help") { a[i] = "-h"; i--; continue; }
            if(!o.empty()) {
                std::string v;
                size_t eq = s.find('=');
                if(eq != std::string::npos) v = s.substr(eq + 1);
                else {
                    if(i + 1 >= a.size() || (a[i + 1].size() > 1 && a[i + 1][0] == '-'))
                        return run_error("argument " + o + ": expected one argument");
                    v = a[++i];
                }
                if(o == "--core") { args.core = v; args.have_core = true; }
                else if(o == "--point") {
                    if(!agent::has(agent::POINTS(), v))
                        return run_error("argument --point: invalid choice: " + pyjson::py_repr(v) +
                                         " (choose from session_plan, pick_review, sizing, exits, nightly_tune, trade_plan)");
                    args.point = v;
                    args.have_point = true;
                } else { args.key = v; args.have_key = true; }
                continue;
            }
        }
        extras.push_back(s);
    }
    std::vector<std::string> missing;
    if(!args.have_core) missing.push_back("--core");
    if(!args.have_point) missing.push_back("--point");
    if(!missing.empty()) {
        std::string j;
        for(size_t k = 0; k < missing.size(); k++) j += (k ? ", " : "") + missing[k];
        return run_error("the following arguments are required: " + j);
    }
    if(!extras.empty()) {
        std::string j;
        for(size_t k = 0; k < extras.size(); k++) j += (k ? " " : "") + extras[k];
        return top_error("unrecognized arguments: " + j);
    }

    curl_global_init(CURL_GLOBAL_DEFAULT);
    try {
        osacore::Core core = osacore::activate(args.core);
        J settings;
        try {
            settings = settings::load_for_mode(settings::TradePaths{agent::py_path(core.root)}, "virtual");
        } catch(...) {          // the context just has no limits then; the trader's own still hold
            settings = J();
        }
        long long now = agent::wall_now_us();
        if(const char *tn = std::getenv("OSA_AGENT_TEST_NOW")) {
            if(!agent::parse_wall(tn, now)) { std::fprintf(stderr, "ERROR: OSA_AGENT_TEST_NOW %s\n", tn); return 2; }
        }
        J out = agent::run(core, args.point, now, args.have_key ? &args.key : nullptr, settings);
        std::printf("%s\n", agent::dumps_indent1(out).c_str());
        return py_eq(get(out, "status"), J("applied")) ? 0 : 1;
    } catch(const osacore::CoreError &e) {
        std::fprintf(stderr, "ERROR: %s\n", e.what());
        return 2;
    } catch(const agent::AgentRunError &e) {
        std::fprintf(stderr, "ERROR: %s\n", e.what());
        return 2;
    } catch(const agent::Uncaught &e) {
        std::fprintf(stderr, "%s: %s\n", e.kind.c_str(), e.what());
        return 1;
    } catch(const std::exception &e) {
        std::fprintf(stderr, "Error: %s\n", e.what());
        return 1;
    }
}
