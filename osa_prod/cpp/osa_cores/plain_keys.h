// plain_keys.h - the refusal of plaintext key files (owner 12/10/2026: "Nothing can stay plain text for keys").
//
// Every key comes from the environment that automate/drsecrets.sh fills from the encrypted secrets store (an AI core's
// agent key: group anthropic -> ANTHROPIC_API_KEY, gemini -> GEMINI_API_KEY; automate/osa_ai_keys.sh loads them for
// the managers). A plaintext key file is never read: a configured agent.key_file, or the old default file
// ~/.config/osa/<key_env in lower case> (anthropic_api_key, gemini_api_key, ...), is refused with the migration
// command, even when the environment has the key (no silent fallback). The one-time move is
// automate/osa_key_files_migrate.sh. osa_public's twin: python/osa_sip/osa_sip/cores/plain_keys.py (same messages).
// Header only; never reads a key file, only whether it is there.

// Copyright (c) 2022-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// Licensed under the GNU GPL v3 or later with the additional terms in
// NOTICE. Not financial advice: for data analysis only.

#ifndef OSA_CORES_PLAIN_KEYS_H
#define OSA_CORES_PLAIN_KEYS_H

#include <cctype>
#include <cstdlib>
#include <string>
#include <sys/stat.h>

namespace plainkeys {

inline const char *MIGRATE = "automate/osa_key_files_migrate.sh";

inline std::string expand(const std::string &p) {
    if(p.empty() || p[0] != '~' || (p.size() > 1 && p[1] != '/')) return p;
    const char *h = std::getenv("HOME");
    return std::string(h ? h : "") + p.substr(1);
}

inline std::string lower(std::string s) {
    for(auto &c : s) c = (char)std::tolower((unsigned char)c);
    return s;
}

// the drsecrets group of an agent key variable: ANTHROPIC_API_KEY -> anthropic, GEMINI_API_KEY -> gemini
inline std::string group_of(const std::string &key_env) {
    std::string g = lower(key_env);
    const std::string suf = "_api_key";
    if(g.size() > suf.size() && g.compare(g.size() - suf.size(), suf.size(), suf) == 0) g.resize(g.size() - suf.size());
    return g;
}

// the old default plain file of a key variable: ~/.config/osa/anthropic_api_key for ANTHROPIC_API_KEY
inline std::string old_default_file(const std::string &key_env) { return expand("~/.config/osa/" + lower(key_env)); }

inline std::string refused(const std::string &what, const std::string &path) {
    return "plaintext key file refused (" + what + "): " + path + "; move the key into the encrypted secrets store: " +
           MIGRATE + " --dry-run, then " + MIGRATE;
}

// '' when no plaintext key file is configured or present for this key, else the refusal (names the migration)
inline std::string refusal(const std::string &key_env, const std::string &configured_key_file) {
    if(!configured_key_file.empty()) return refused("agent.key_file", expand(configured_key_file));
    std::string f = old_default_file(key_env.empty() ? "ANTHROPIC_API_KEY" : key_env);
    struct stat st;
    if(::lstat(f.c_str(), &st) == 0) return refused("old key file", f);
    return "";
}

// the error when the environment has no key
inline std::string no_key(const std::string &key_env) {
    return "no API key: " + key_env + " is not set (it comes from the encrypted secrets store: automate/drsecrets.sh check " +
           group_of(key_env) + ")";
}

}  // namespace plainkeys

#endif
