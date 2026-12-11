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

// pyre.h: Python `re` (str patterns) through PCRE2: UTF + UCP, so \w, \b, \d and IGNORECASE are Unicode-aware as in
// Python 3; search / finditer / sub with group 0; plus re.escape and str.split() on Python's whitespace.
// Link with -lpcre2-8.

#ifndef OSA_TRADER_PYRE_H
#define OSA_TRADER_PYRE_H

#define PCRE2_CODE_UNIT_WIDTH 8
#include <pcre2.h>

#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace otr {
namespace pyre {

enum Flags { NONE = 0, I = 1, S = 2 };

struct Match { size_t start = 0, end = 0; std::vector<std::string> groups; bool ok = false; std::string group(size_t i = 0) const { return i < groups.size() ? groups[i] : ""; } };

class Regex {
public:
    explicit Regex(const std::string &pattern, int flags = NONE) {
        uint32_t opts = PCRE2_UTF | PCRE2_UCP | PCRE2_MATCH_INVALID_UTF;
        if(flags & I) opts |= PCRE2_CASELESS;
        if(flags & S) opts |= PCRE2_DOTALL;
        int err;
        PCRE2_SIZE off;
        code_ = pcre2_compile((PCRE2_SPTR)pattern.c_str(), pattern.size(), opts, &err, &off, nullptr);
        if(!code_) {
            PCRE2_UCHAR buf[256];
            pcre2_get_error_message(err, buf, sizeof buf);
            throw std::runtime_error("regex: " + std::string((const char *)buf) + " in " + pattern);
        }
        pcre2_jit_compile(code_, PCRE2_JIT_COMPLETE);
    }
    ~Regex() { if(code_) pcre2_code_free(code_); }
    Regex(const Regex &) = delete;
    Regex &operator=(const Regex &) = delete;

    Match search(const std::string &text, size_t start = 0) const {
        Match m;
        if(start > text.size()) return m;
        pcre2_match_data *md = pcre2_match_data_create_from_pattern(code_, nullptr);
        int rc = pcre2_match(code_, (PCRE2_SPTR)text.data(), text.size(), start, 0, md, nullptr);
        if(rc > 0) {
            PCRE2_SIZE *ov = pcre2_get_ovector_pointer(md);
            m.ok = true;
            m.start = ov[0];
            m.end = ov[1];
            for(int i = 0; i < rc; i++) {
                if(ov[2 * i] == PCRE2_UNSET) m.groups.push_back("");
                else m.groups.push_back(text.substr(ov[2 * i], ov[2 * i + 1] - ov[2 * i]));
            }
        }
        pcre2_match_data_free(md);
        return m;
    }
    bool test(const std::string &text) const { return search(text).ok; }
    std::vector<Match> finditer(const std::string &text) const {
        std::vector<Match> out;
        size_t pos = 0;
        while(pos <= text.size()) {
            Match m = search(text, pos);
            if(!m.ok) break;
            out.push_back(m);
            if(m.end == m.start) {                       // an empty match: step one character
                if(m.end >= text.size()) break;
                pos = m.end + 1;
                while(pos < text.size() && ((unsigned char)text[pos] & 0xC0) == 0x80) pos++;
            } else pos = m.end;
        }
        return out;
    }
    // re.sub with a fixed replacement
    std::string sub(const std::string &repl, const std::string &text) const {
        std::string out;
        size_t last = 0;
        for(const auto &m : finditer(text)) { out.append(text, last, m.start - last); out += repl; last = m.end; }
        out.append(text, last, std::string::npos);
        return out;
    }

private:
    pcre2_code *code_ = nullptr;
};

// re.escape (Python 3.7+: only the special characters)
inline std::string escape(const std::string &s) {
    static const std::string special = "()[]{}?*+-|^$\\.&~# \t\n\r\v\f";
    std::string o;
    for(char c : s) { if(special.find(c) != std::string::npos) o += '\\'; o += c; }
    return o;
}

// str.split() / ' '.join(s.split()): Python's whitespace (str.isspace) on UTF-8 text
inline bool is_space_cp(uint32_t c) {
    return (c >= 0x09 && c <= 0x0D) || (c >= 0x1C && c <= 0x20) || c == 0x85 || c == 0xA0 || c == 0x1680 ||
           (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 || c == 0x202F || c == 0x205F || c == 0x3000;
}
inline std::vector<std::string> split_ws(const std::string &s) {
    std::vector<std::string> out;
    std::string cur;
    size_t i = 0;
    while(i < s.size()) {
        unsigned char c = (unsigned char)s[i];
        size_t len = c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : (c >> 3) == 30 ? 4 : 1;
        uint32_t cp = c;
        if(len == 2 && i + 1 < s.size()) cp = ((c & 0x1F) << 6) | (s[i + 1] & 0x3F);
        else if(len == 3 && i + 2 < s.size()) cp = ((c & 0x0F) << 12) | ((s[i + 1] & 0x3F) << 6) | (s[i + 2] & 0x3F);
        else if(len == 4 && i + 3 < s.size()) cp = ((c & 0x07) << 18) | ((s[i + 1] & 0x3F) << 12) | ((s[i + 2] & 0x3F) << 6) | (s[i + 3] & 0x3F);
        if(is_space_cp(cp)) { if(!cur.empty()) { out.push_back(cur); cur.clear(); } }
        else cur.append(s, i, len);
        i += len;
    }
    if(!cur.empty()) out.push_back(cur);
    return out;
}
inline std::string join_ws(const std::string &s) {
    std::string o;
    for(const auto &w : split_ws(s)) { if(!o.empty()) o += ' '; o += w; }
    return o;
}

}  // namespace pyre
}  // namespace otr

#endif
