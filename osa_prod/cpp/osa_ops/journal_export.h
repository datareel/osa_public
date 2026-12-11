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

// journal_export.h: the journal's exports in C++ (the production twin of osa_public's python/osa_sip/osa_sip/
// journal_export.py and docx_lite.py; design rule 11/02): a Word file of a day for people and trade packets for an
// analysis session. Read only on the trading data; internal (news headlines inside): never under a web upload tree.
//
//   osa_journal export --day YYYY-MM-DD [--core NAME|all|public] [--out DIR] [--data DIR]
//       $OSA_DATA/journal/exports/journal_<day>_<core>.docx: the daily summary (P&L, win rate, payoff per model and
//       entry type), every round trip (losers red, winners green, open grey), the indicator checklist at entry, every
//       fill, the loss reviews (journal/losses/<day>.jsonl) and the notes (journal/notes/<day>.json); landscape.
//   osa_journal packet --day YYYY-MM-DD [--core NAME|all] [--losses] [--trade ID] [--out DIR] [--data DIR]
//       $OSA_DATA/journal/packets/<day>/<core>_<ticker>_<entryHHMM>.json (schema_version 1) + a .md summary with a
//       suggested prompt, per round trip.
// --core: 'all' (default), 'public' / 'production' (the main paper and night accounts) or a core's name. The last
// stdout line is `OUTPUT <absolute path>`; exit 0 written, 2 nothing to write (no trades that day), 1 an error (stderr).
// The packets' commit at entry: osa_prod's reflog (OSA_REPO, else ~/git/osa_prod). The packets' minute bars: Alpaca
// SIP (osa_market_keys.sh), an hour either side of the trade; OSA_JOURNAL_BARS_FILE (tests: {ticker: [bars]}) instead.
// Included by osa_journal.cpp after the jr namespace (ledgers, day_rows, entry_types, scrub_shadow, read_json).
#ifndef OSA_OPS_JOURNAL_EXPORT_H
#define OSA_OPS_JOURNAL_EXPORT_H

#include <zlib.h>

namespace jx {
using otr::J;
namespace fs = std::filesystem;
const int SCHEMA_VERSION = 1;
const char *GREEN = "00803C", *RED = "C00000", *GREY = "808080";

// ---- Python's str() / truthiness / formats
std::string pstr(const J &v) { return v.is_array() || v.is_object() ? otr::py_repr(v) : otr::py_str(v); }
bool truthy(const J &v) { return otr::py_truthy(v); }
J get(const J &o, const std::string &k) { return o.is_object() && o.contains(k) ? o[k] : J(); }
std::string sget(const J &o, const std::string &k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }
std::optional<double> fnum(const J &v) {              // float(v) for a number (TypeError / ValueError: none)
    if(v.is_number()) return v.get<double>();
    if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
    return std::nullopt;
}
std::string cp_prefix(const std::string &s, size_t n) {    // s[:n] in code points
    size_t i = 0, c = 0;
    while(i < s.size() && c < n) { unsigned char b = (unsigned char)s[i]; i += b < 0x80 ? 1 : b < 0xE0 ? 2 : b < 0xF0 ? 3 : 4; c++; }
    return s.substr(0, std::min(i, s.size()));
}
std::string slice(const std::string &s, size_t a, size_t b) { return a >= s.size() ? "" : s.substr(a, b - a); }   // ASCII times
std::string grouped(double v, int decimals) {               // f"{v:,.Nf}"
    char b[64];
    std::snprintf(b, sizeof b, "%.*f", decimals, std::fabs(v));
    std::string s = b, ip = s.substr(0, s.find('.')), fp = s.find('.') == std::string::npos ? "" : s.substr(s.find('.'));
    std::string g;
    for(size_t i = 0; i < ip.size(); i++) { if(i && (ip.size() - i) % 3 == 0) g += ','; g += ip[i]; }
    return (std::signbit(v) ? "-" : "") + g + fp;
}
std::string money(const J &v) {                             // _money
    auto x = fnum(v);
    if(!x) return "";
    return (*x > 0 ? "+" : "") + grouped(*x, 2);
}
std::string money(double x) { return money(J(x)); }
std::string pct(const J &v) {                               // _pct: f"{100 * v:+.2f}%"
    auto x = fnum(v);
    if(!x) return "";
    char b[64];
    std::snprintf(b, sizeof b, "%+.2f%%", 100 * *x);
    return b;
}
bool empty_value(const J &v) { return v.is_null() || (v.is_string() && v.get<std::string>().empty()) || (v.is_array() && v.empty()); }   // in (None, '', [])
std::string json_dumps(const J &v) { std::string o; otr::dump_compact(o, v); return o; }               // json.dumps(v)
std::string under_to_space(std::string s) { std::replace(s.begin(), s.end(), '_', ' '); return s; }

// ---- docx_lite: headings, paragraphs, tables, landscape; a stored + deflated zip of five parts
const char *W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
const char *CONTENT_TYPES = R"(<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>)";
const char *RELS = R"(<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>)";
const char *DOC_RELS = R"(<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>)";
std::string styles() {
    return std::string(R"(<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w=")") + W_NS + R"(">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/><w:sz w:val="18"/></w:rPr></w:rPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="200" w:after="80"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="160" w:after="60"/><w:outlineLvl w:val="2"/></w:pPr><w:rPr><w:b/><w:sz w:val="22"/></w:rPr></w:style>
<w:style w:type="table" w:styleId="Grid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders>
<w:top w:val="single" w:sz="4" w:color="BFBFBF"/><w:left w:val="single" w:sz="4" w:color="BFBFBF"/>
<w:bottom w:val="single" w:sz="4" w:color="BFBFBF"/><w:right w:val="single" w:sz="4" w:color="BFBFBF"/>
<w:insideH w:val="single" w:sz="4" w:color="BFBFBF"/><w:insideV w:val="single" w:sz="4" w:color="BFBFBF"/>
</w:tblBorders></w:tblPr></w:style>
</w:styles>)";
}
std::string xml_escape(const std::string &s) {             // xml.sax.saxutils.escape: & < >
    std::string o;
    for(char c : s) { if(c == '&') o += "&amp;"; else if(c == '<') o += "&lt;"; else if(c == '>') o += "&gt;"; else o += c; }
    return o;
}
std::string run_xml(const std::string &text, bool bold = false, const std::string &color = "") {
    std::string props = std::string(bold ? "<w:b/>" : "") + (color.empty() ? "" : "<w:color w:val=\"" + color + "\"/>");
    std::string body;
    size_t a = 0;
    while(true) {
        size_t b = text.find('\n', a);
        if(a) body += "<w:br/>";
        body += "<w:t xml:space=\"preserve\">" + xml_escape(text.substr(a, b == std::string::npos ? std::string::npos : b - a)) + "</w:t>";
        if(b == std::string::npos) break;
        a = b + 1;
    }
    return "<w:r>" + (props.empty() ? "" : "<w:rPr>" + props + "</w:rPr>") + body + "</w:r>";
}
using Cell = std::optional<std::string>;                 // nullopt: None (an empty cell)
using Row = std::vector<Cell>;
Cell cell(const J &v) { return v.is_null() ? Cell() : Cell(pstr(v)); }
Cell cell(const std::string &s) { return Cell(s); }
Cell cell(const char *s) { return Cell(std::string(s)); }
struct Docx {
    bool landscape = false;
    std::vector<std::string> body;
    void heading(const std::string &text, int level) { body.push_back("<w:p><w:pPr><w:pStyle w:val=\"Heading" + std::to_string(level) + "\"/></w:pPr>" + run_xml(text) + "</w:p>"); }
    void paragraph(const std::string &text = "", bool bold = false, const std::string &color = "") { body.push_back("<w:p>" + run_xml(text, bold, color) + "</w:p>"); }
    void table(const std::vector<Row> &rows, const std::vector<std::string> &colors = {}, const std::set<size_t> &align_right = {}) {
        std::string out = "<w:tbl><w:tblPr><w:tblStyle w:val=\"Grid\"/><w:tblW w:w=\"0\" w:type=\"auto\"/></w:tblPr>";
        for(size_t i = 0; i < rows.size(); i++) {
            bool header = i == 0;
            out += std::string("<w:tr>") + (header ? "<w:trPr><w:tblHeader/></w:trPr>" : "");
            for(size_t j = 0; j < rows[i].size(); j++) {
                std::string shade = header ? "<w:shd w:val=\"clear\" w:color=\"auto\" w:fill=\"D9E2F3\"/>" : "";
                std::string jc = align_right.count(j) && !header ? "<w:jc w:val=\"right\"/>" : "";
                std::string color = header || i >= colors.size() ? "" : colors[i];
                out += "<w:tc><w:tcPr>" + shade + "</w:tcPr><w:p><w:pPr>" + jc + "</w:pPr>" + run_xml(rows[i][j] ? *rows[i][j] : "", header, color) + "</w:p></w:tc>";
            }
            out += "</w:tr>";
        }
        out += "</w:tbl>";
        body.push_back(out);
        paragraph("");
    }
    std::string xml() const {
        std::string w = landscape ? "16838" : "11906", h = landscape ? "11906" : "16838";     // A4 in twentieths of a point
        std::string sect = "<w:sectPr><w:pgSz w:w=\"" + w + "\" w:h=\"" + h + "\"" + (landscape ? " w:orient=\"landscape\"" : "") + "/>"
                           "<w:pgMar w:top=\"720\" w:right=\"720\" w:bottom=\"720\" w:left=\"720\" w:header=\"360\" w:footer=\"360\" w:gutter=\"0\"/></w:sectPr>";
        std::string o = std::string("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><w:document xmlns:w=\"") + W_NS + "\"><w:body>";
        for(auto &b : body) o += b;
        return o + sect + "</w:body></w:document>";
    }
};
// a zip (deflated entries) of the parts; true when written
void le16(std::string &o, unsigned v) { o += char(v & 0xff); o += char((v >> 8) & 0xff); }
void le32(std::string &o, unsigned long v) { for(int i = 0; i < 4; i++) o += char((v >> (8 * i)) & 0xff); }
bool write_zip(const std::string &path, const std::vector<std::pair<std::string, std::string>> &parts) {
    time_t now = time(nullptr);
    struct tm l;
    localtime_r(&now, &l);
    unsigned dtime = (unsigned)((l.tm_hour << 11) | (l.tm_min << 5) | (l.tm_sec / 2));
    unsigned ddate = (unsigned)(((l.tm_year - 80) << 9) | ((l.tm_mon + 1) << 5) | l.tm_mday);
    std::string out, central;
    for(auto &p : parts) {
        uLong crc = crc32(0L, (const Bytef *)p.second.data(), (uInt)p.second.size());
        std::string comp(compressBound((uLong)p.second.size()) + 64, '\0');
        z_stream zs = {};
        if(deflateInit2(&zs, Z_DEFAULT_COMPRESSION, Z_DEFLATED, -15, 8, Z_DEFAULT_STRATEGY) != Z_OK) return false;
        zs.next_in = (Bytef *)p.second.data(); zs.avail_in = (uInt)p.second.size();
        zs.next_out = (Bytef *)&comp[0]; zs.avail_out = (uInt)comp.size();
        int rc = deflate(&zs, Z_FINISH);
        size_t clen = zs.total_out;
        deflateEnd(&zs);
        if(rc != Z_STREAM_END) return false;
        comp.resize(clen);
        unsigned long offset = (unsigned long)out.size();
        std::string hdr;
        le32(hdr, 0x04034b50); le16(hdr, 20); le16(hdr, 0); le16(hdr, 8); le16(hdr, dtime); le16(hdr, ddate);
        le32(hdr, crc); le32(hdr, (unsigned long)clen); le32(hdr, (unsigned long)p.second.size()); le16(hdr, (unsigned)p.first.size()); le16(hdr, 0);
        out += hdr + p.first + comp;
        le32(central, 0x02014b50); le16(central, 20); le16(central, 20); le16(central, 0); le16(central, 8); le16(central, dtime); le16(central, ddate);
        le32(central, crc); le32(central, (unsigned long)clen); le32(central, (unsigned long)p.second.size()); le16(central, (unsigned)p.first.size());
        le16(central, 0); le16(central, 0); le16(central, 0); le16(central, 0); le32(central, 0x81a4UL << 16); le32(central, offset);
        central += p.first;
    }
    unsigned long cd_at = (unsigned long)out.size();
    out += central;
    le32(out, 0x06054b50); le16(out, 0); le16(out, 0); le16(out, (unsigned)parts.size()); le16(out, (unsigned)parts.size());
    le32(out, (unsigned long)central.size()); le32(out, cd_at); le16(out, 0);
    std::ofstream f(path, std::ios::binary | std::ios::trunc);
    f << out;
    return (bool)f;
}
bool save_docx(const Docx &d, const std::string &path) {
    return write_zip(path, {{"[Content_Types].xml", CONTENT_TYPES}, {"_rels/.rels", RELS}, {"word/_rels/document.xml.rels", DOC_RELS},
                            {"word/styles.xml", styles()}, {"word/document.xml", d.xml()}});
}

// ---- the trades
std::string data_root() { return jr::envne("OSA_DATA", jr::envne("OSAdata", jr::envne("HOME") + "/osa_data")); }
std::string core_of(const std::string &account) {           // 'public' for production's accounts, else the core's name
    if(account.rfind("core:", 0) != 0) return "public";
    std::string rest = account.substr(5);
    return rest.substr(0, rest.find(':'));
}
std::string lower(std::string s) { for(auto &c : s) c = (char)std::tolower((unsigned char)c); return s; }
bool want_core(const std::string &core_in, const std::string &name) {
    std::string core = lower(core_in.empty() ? "all" : core_in);
    return core == "all" || name == (core == "production" ? "public" : core);
}
bool core_off(const std::string &data, const std::string &name) {
    std::error_code ec;
    return name != "public" && fs::exists(fs::path(data) / "cores" / name / "var" / "managers.off", ec);
}
J trades(const std::string &data, const std::string &day, const std::string &core) {
    static const std::set<std::string> EXIT_EVENTS = {"plan_exit", "ext_stop", "exit_fallback", "exit_protect", "target_refused", "flattened"};
    J out = J::array();
    for(auto &al : jr::ledgers(data, day)) {
        std::string name = core_of(al.first);
        if(!want_core(core, name)) continue;
        J recs = otr::ledger::read_records(al.second);
        std::vector<J> rows = jr::day_rows(day, recs);
        auto types = jr::entry_types(recs);
        otr::ledger::DayState state = otr::ledger::fold(recs);
        for(auto &r : rows) {
            std::string t = sget(r, "Ticker");
            J fills = J::array();
            for(auto &x : recs) {
                if(sget(x, "event") != "status" || sget(x, "ticker") != t) continue;
                std::string st = sget(x, "status");
                auto q = fnum(get(x, "filled_qty"));
                if((st != "FILLED" && st != "PARTIALLY_FILLED") || !(truthy(get(x, "filled_qty")) && q && *q > 0)) continue;
                J coid = get(x, "client_order_id");
                const J *o = coid.is_string() ? state.orders.find(coid.get<std::string>()) : nullptr;
                J ord = o ? *o : J::object();
                fills.push_back({{"time", get(x, "time")}, {"client_order_id", coid}, {"leg", get(ord, "leg")}, {"side", get(ord, "side")},
                                 {"order_type", get(ord, "order_type")}, {"qty", get(x, "filled_qty")}, {"price", get(x, "filled_price")}});
            }
            J levels = J::object(), mtf;
            bool have_levels = false, have_mtf = false;
            for(auto it = recs.rbegin(); it != recs.rend(); ++it) {
                if(sget(*it, "event") != "entry_levels" || sget(*it, "ticker") != t) continue;
                if(!have_levels) { have_levels = true; J lv = get(*it, "levels"); levels = truthy(lv) ? lv : J::object(); }
                if(!have_mtf && truthy(get(*it, "mtf"))) { have_mtf = true; mtf = (*it)["mtf"]; }
            }
            J exits = J::array();
            for(auto &x : recs) {
                if(sget(x, "ticker") != t || !EXIT_EVENTS.count(sget(x, "event"))) continue;
                J reason = truthy(get(x, "reason")) ? x["reason"] : truthy(get(x, "note")) ? x["note"] : J("");
                J stop = truthy(get(x, "stop")) ? x["stop"] : get(x, "stop_price");
                exits.push_back({{"time", get(x, "time")}, {"event", get(x, "event")}, {"reason", reason}, {"stop", stop}});
            }
            J plan = J::object();
            for(const char *k : {"Buy_Start", "Add_Price", "Stop_Exit", "Sell_Target_1", "Sell_Target_2", "Reward_Risk"}) plan[k] = get(levels, k);
            J tr = J::object();
            tr["account"] = al.first; tr["core"] = name; tr["off"] = core_off(data, name); tr["ticker"] = t;
            tr["entry_type"] = types.count(t) ? types[t] : "plan_limit"; tr["session"] = get(r, "Session");
            tr["result"] = get(r, "Result"); tr["net"] = get(r, "Net"); tr["net_pct"] = get(r, "Net_Pct");
            tr["shares"] = get(r, "Shares"); tr["avg_buy"] = get(r, "Avg_Buy"); tr["avg_sell"] = get(r, "Avg_Sell");
            tr["plan"] = plan; tr["fills"] = fills; tr["exits"] = exits; tr["ledger"] = al.second; tr["mtf"] = mtf;
            out.push_back(tr);
        }
    }
    return out;
}
std::vector<J> loss_reviews(const std::string &data, const std::string &day) {
    std::vector<std::string> order;
    std::map<std::string, J> by;
    std::ifstream f(data + "/journal/losses/" + day + ".jsonl");
    std::string line;
    while(std::getline(f, line)) {
        J r;
        if(!reg::loads(line, r) || !r.is_object()) continue;
        // append only: a later line of the same id is the newer one (it keeps the first one's place)
        std::string key = truthy(get(r, "id")) ? "i" + json_dumps(r["id"]) : "n" + std::to_string(order.size());
        if(!by.count(key)) order.push_back(key);
        by[key] = r;
    }
    std::vector<J> out;
    for(auto &k : order) out.push_back(by[k]);
    return out;
}
J review_for(const std::vector<J> &reviews, const J &t) {
    for(auto &r : reviews) {
        std::string acct = truthy(get(r, "account")) ? pstr(r["account"]) : "";
        if(pstr(get(r, "ticker")) == sget(t, "ticker") && core_of(acct) == sget(t, "core") && acct == sget(t, "account")) return r;
    }
    return J::object();
}
double net_or0(const J &t) { auto x = fnum(get(t, "net")); return truthy(get(t, "net")) && x ? *x : 0.0; }
std::vector<Row> summary(const J &rows) {
    auto stats = [](const std::string &name, const std::vector<J> &xs) {
        std::vector<double> wins, losses;
        double total = 0;
        size_t closed = 0;
        for(auto &x : xs) {
            std::string res = sget(x, "result");
            if(res != "Win" && res != "Loss") continue;
            closed++;
            double n = net_or0(x);
            total += n;
            (n > 0 ? wins : losses).push_back(n);
        }
        double aw = 0, al = 0;
        for(double w : wins) aw += w;
        for(double l : losses) al += l;
        if(!wins.empty()) aw /= (double)wins.size();
        if(!losses.empty()) al /= (double)losses.size();
        char b[64];
        std::string winp = "-", payoff = "-";
        if(closed) { std::snprintf(b, sizeof b, "%.0f%%", 100.0 * (double)wins.size() / (double)closed); winp = b; }
        if(!wins.empty() && !losses.empty() && al != 0) { std::snprintf(b, sizeof b, "%.2f", aw / -al); payoff = b; }
        return Row{name, std::to_string(xs.size()), std::to_string(wins.size()), std::to_string(losses.size()), winp, money(closed ? total : 0.0),
                   wins.empty() ? Cell("-") : Cell(money(aw)), losses.empty() ? Cell("-") : Cell(money(al)), payoff};
    };
    std::vector<Row> out;
    for(auto &kl : std::vector<std::pair<std::string, std::string>>{{"account", "model"}, {"entry_type", "entry type"}}) {
        std::set<std::string> names;
        for(auto &x : rows) names.insert(sget(x, kl.first));
        for(auto &n : names) {
            std::vector<J> xs;
            bool off = false;
            for(auto &x : rows) if(sget(x, kl.first) == n) { xs.push_back(x); if(truthy(get(x, "off"))) off = true; }
            off = off && kl.first == "account";
            out.push_back(stats(kl.second + ": " + n + (off ? " (off)" : ""), xs));
        }
    }
    return out;
}
std::string first_fill_time(const J &t) { return t["fills"].empty() ? "" : pstr(t["fills"][0]["time"]); }

// The trade driver scorecard of a day (cpp/osa_core_scoreboard drivers.h, written with the scoreboard: $OSA_DATA/var/
// osa_core_scoreboard/drivers.jsonl): every attempted entry of the core(s), filled or not, with its scores and parts.
// core: all, public / production (the production core "public") or a core's name. Missing file: none.
inline const std::vector<std::string> &DRIVER_NAMES() {
    static const std::vector<std::string> v{"technical", "fundamentals", "news", "cone", "learned", "instinct", "intuition", "discipline"};
    return v;
}
inline std::vector<J> drivers_of(const std::string &data, const std::string &day, const std::string &core) {
    std::vector<J> out;
    std::ifstream f(data + "/var/osa_core_scoreboard/drivers.jsonl");
    std::string line, want = (core == "production") ? "public" : core;
    while(std::getline(f, line)) {
        if(line.empty()) continue;
        J d;
        try { d = J::parse(line); } catch(const std::exception &) { continue; }
        if(sget(d, "day") != day) continue;
        if(want != "all" && !want.empty() && sget(d, "core") != want) continue;
        out.push_back(d);
    }
    return out;
}
inline std::string drivers_key(const J &d) { return sget(d, "core") + "|" + sget(d, "day") + "|" + sget(d, "ticker"); }

std::optional<std::string> export_docx(const std::string &data, const std::string &day, const std::string &core, const std::string &out_dir) {
    J rows = trades(data, day, core);
    auto reviews = loss_reviews(data, day);
    if(rows.empty()) return std::nullopt;
    Docx doc;
    doc.landscape = true;
    doc.heading("OSA journal " + day + " (" + core + ")", 1);
    doc.paragraph("Internal: news headlines and trade data. Not for publication.", false, GREY);
    doc.heading("Summary", 2);
    std::vector<Row> sum = {Row{"Group", "Trades", "Wins", "Losses", "Win %", "Net $", "Avg win", "Avg loss", "Payoff"}};
    for(auto &r : summary(rows)) sum.push_back(r);
    doc.table(sum, {}, {1, 2, 3, 5, 6, 7, 8});
    doc.heading("Round trips", 2);
    std::vector<Row> table = {Row{"Account", "Ticker", "Entry type", "Session", "Shares", "Avg buy", "Avg sell", "Net $", "Net %", "Plan buy / stop / T1", "Exit"}};
    std::vector<std::string> colors = {""};
    std::vector<J> sorted(rows.begin(), rows.end());
    std::stable_sort(sorted.begin(), sorted.end(), [](const J &a, const J &b) {
        std::string fa = first_fill_time(a), fb = first_fill_time(b);
        return fa != fb ? fa < fb : sget(a, "ticker") < sget(b, "ticker");
    });
    for(auto &t : sorted) {
        const J &p = t["plan"];
        std::string plan;
        for(const char *k : {"Buy_Start", "Stop_Exit", "Sell_Target_1"}) plan += (plan.empty() ? "" : " / ") + (get(p, k).is_null() ? std::string("-") : pstr(p[k]));
        std::string ex;
        const J &exits = t["exits"];
        for(size_t i = exits.size() > 2 ? exits.size() - 2 : 0; i < exits.size(); i++)
            ex += (ex.empty() ? "" : "; ") + slice(pstr(exits[i]["time"]), 11, 16) + " " + pstr(exits[i]["event"]);
        Cell exit_cell = !ex.empty() ? Cell(ex) : cell(t["result"]);       // ... or t['result']
        table.push_back(Row{cell(t["account"]), cell(t["ticker"]), cell(t["entry_type"]), cell(t["session"]), cell(t["shares"]), cell(t["avg_buy"]),
                            cell(t["avg_sell"]), money(t["net"]), pct(t["net_pct"]), plan, exit_cell});
        colors.push_back(sget(t, "result") == "Open" ? GREY : net_or0(t) > 0 ? GREEN : RED);
    }
    doc.table(table, colors, {4, 5, 6, 7, 8});
    std::vector<std::pair<J, J>> mtfs;                 // the owner's 9 x 4 checklist at the entry, one compact row per trade
    for(auto &t : rows) {
        J m = truthy(t["mtf"]) ? t["mtf"] : get(review_for(reviews, t), "mtf_entry");
        if(truthy(m)) mtfs.push_back({t, m});
    }
    if(!mtfs.empty()) {
        doc.heading("Indicator checklist at entry (1m / 5m / 15m / 4h)", 2);
        std::vector<Row> g = {Row{"Account", "Ticker", "Net $", "1m", "5m", "15m", "4h", "Align"}};
        for(auto &tm : mtfs) {
            const J &t = tm.first, &m = tm.second;
            Row r = {cell(t["account"]), cell(t["ticker"]), money(t["net"])};
            for(auto &tf : otr::mtf::TFS()) {
                if(truthy(get(m, "na"))) { r.push_back(Cell("na")); continue; }
                if(!m.is_object() || !m.contains(tf)) { r.push_back(Cell("na")); continue; }
                const J &x = m[tf];
                r.push_back(pstr(get(x, "s")) + "/" + pstr(get(x, "n")) + " " + pstr(get(x, "l")) + " " + pstr(get(x, "c")));
            }
            r.push_back(get(m, "align").is_null() ? Cell("na") : Cell(pstr(m["align"]) + "/4"));
            g.push_back(r);
        }
        doc.table(g, {}, {2});
        std::string checks;
        for(auto &c : otr::mtf::CHECKS()) checks += (checks.empty() ? "" : ", ") + c;
        doc.paragraph("Checks in order: " + checks + " (1 bullish, 0 not, - warming up). bull: 6+ of 9 (2/3 of the counted checks), bear: 3 or fewer (1/3).", false, GREY);
    }
    {                                                       // the trade driver scorecard: every attempt, filled or not
        auto ds = drivers_of(data, day, core);
        if(!ds.empty()) {
            doc.heading("Trade drivers (every attempted entry, filled or not)", 2);
            Row head = {"Time ET", "Core", "Ticker", "Entry type", "Filled", "Exit", "Net $", "R"};
            for(auto &n : DRIVER_NAMES()) head.push_back(Cell(n));
            std::vector<Row> dt = {head};
            std::vector<std::string> dc = {""};
            for(auto &d : ds) {
                const J &sc = get(d, "scores");
                Row r = {slice(pstr(get(d, "time")), 11, 16), cell(get(d, "core")), cell(get(d, "ticker")), cell(get(d, "entry_type")),
                         Cell(truthy(get(d, "filled")) ? "yes" : "no"), cell(get(d, "exit")), get(d, "net").is_null() ? Cell("-") : money(d["net"]),
                         get(d, "r").is_null() ? Cell("-") : Cell(pstr(get(d, "r")))};
                for(auto &n : DRIVER_NAMES()) r.push_back(get(sc, n).is_null() ? Cell("-") : Cell(pstr(sc[n])));
                dt.push_back(r);
                double nv = fnum(get(d, "net")).value_or(0);
                dc.push_back(!truthy(get(d, "filled")) || get(d, "net").is_null() ? GREY : nv > 0 ? GREEN : RED);
            }
            std::set<size_t> right = {6, 7};
            for(size_t i = 0; i < DRIVER_NAMES().size(); i++) right.insert(8 + i);
            doc.table(dt, dc, right);
            doc.paragraph("Scores 0-100 (50 neutral or unknown). technical: the trend grid and indicators; fundamentals: toxicity, market cap, "
                          "float, short float; news: catalyst; cone: odds of Sell 1 before the stop; learned: the learning database's similar "
                          "setups; instinct: the plan's own score and reasons; intuition: the market state and daily trend; discipline: stop at "
                          "entry, entry at the plan's level, gates passed, exit by a rule. Grey: not filled or still open.", false, GREY);
        }
    }
    doc.heading("Fills", 2);
    std::vector<Row> fills;
    for(auto &t : rows)
        for(auto &f : t["fills"])
            fills.push_back(Row{slice(pstr(f["time"]), 11, 19), cell(t["account"]), cell(t["ticker"]), cell(f["leg"]), cell(f["side"]), cell(f["order_type"]),
                                cell(f["qty"]), cell(f["price"]), cell(f["client_order_id"])});
    std::stable_sort(fills.begin(), fills.end(), [](const Row &a, const Row &b) { return *a[0] < *b[0]; });
    fills.insert(fills.begin(), Row{"Time ET", "Account", "Ticker", "Leg", "Side", "Type", "Qty", "Price", "Order id"});
    doc.table(fills, {}, {6, 7});
    std::vector<J> losers;
    for(auto &t : rows) if(sget(t, "result") == "Loss") losers.push_back(t);
    if(!losers.empty()) doc.heading("Loss reviews", 2);
    static const std::set<std::string> SKIP = {"likely_cause", "exit_reason", "toxicity", "toxicity_reasons", "ticker", "account", "mtf_entry"};
    for(auto &t : losers) {
        J rv = review_for(reviews, t);
        doc.heading(sget(t, "ticker") + " (" + sget(t, "account") + ", " + sget(t, "entry_type") + "): " + money(t["net"]), 3);
        if(!truthy(rv)) { doc.paragraph("No loss review yet (the loss review runs with the journal job).", false, GREY); continue; }
        for(const char *k : {"likely_cause", "exit_reason", "toxicity", "toxicity_reasons"}) {
            J v = get(rv, k);
            if(empty_value(v)) continue;
            std::string text;
            if(v.is_array()) { for(auto &x : v) text += (text.empty() ? "" : "; ") + pstr(x); }
            else text = pstr(v);
            doc.paragraph(under_to_space(k) + ": " + text, std::string(k) == "likely_cause");
        }
        for(auto it = rv.begin(); it != rv.end(); ++it) {
            const std::string &k = it.key();
            const J &v = it.value();
            if(SKIP.count(k)) continue;
            if(v.is_object()) {
                std::vector<Row> tb = {Row{"Field", k}};
                for(auto jt = v.begin(); jt != v.end(); ++jt)
                    tb.push_back(Row{jt.key(), jt.value().is_object() || jt.value().is_array() ? Cell(cp_prefix(json_dumps(jt.value()), 200)) : cell(jt.value())});
                doc.table(tb);
            } else if(v.is_array() && !v.empty() && v[0].is_object()) {
                std::vector<std::string> keys;
                for(size_t i = 0; i < v.size() && i < 50; i++)
                    if(v[i].is_object()) for(auto jt = v[i].begin(); jt != v[i].end(); ++jt) if(std::find(keys.begin(), keys.end(), jt.key()) == keys.end()) keys.push_back(jt.key());
                if(keys.size() > 8) keys.resize(8);
                doc.paragraph(under_to_space(k), true);
                std::vector<Row> tb;
                Row head;
                for(auto &kk : keys) head.push_back(kk);
                tb.push_back(head);
                for(size_t i = 0; i < v.size() && i < 50; i++) {
                    Row r;
                    for(auto &kk : keys) r.push_back(cp_prefix(v[i].is_object() && v[i].contains(kk) ? pstr(v[i][kk]) : "", 120));
                    tb.push_back(r);
                }
                doc.table(tb);
            } else if(!empty_value(v)) doc.paragraph(under_to_space(k) + ": " + pstr(v));
        }
    }
    {
        bool ok;
        std::string notes_path = data + "/journal/notes/" + day + ".json";
        std::error_code ec;
        if(fs::exists(notes_path, ec)) {
            J n = jr::read_json(notes_path, ok);
            if(ok && truthy(n) && n.is_object()) {
                doc.heading("Notes", 2);
                std::vector<std::pair<std::string, J>> items;
                for(auto it = n.begin(); it != n.end(); ++it) items.push_back({it.key(), it.value()});
                std::sort(items.begin(), items.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
                std::vector<Row> tb = {Row{"Trade", "Note"}};
                for(auto &kv : items) tb.push_back(Row{kv.first, cell(kv.second)});
                doc.table(tb);
            }
        }
    }
    std::error_code ec;
    fs::create_directories(out_dir, ec);
    std::string path = out_dir + "/journal_" + day + "_" + core + ".docx";
    if(!save_docx(doc, path)) throw std::runtime_error("OSError: cannot write " + path);
    return path;
}

// ---- the packets
// a program's stdout with an argv (no shell); "" when it cannot run
std::string run_out(const std::vector<std::string> &argv, int timeout_sec = 10) {
    int p[2];
    if(pipe(p) != 0) return "";
    pid_t pid = fork();
    if(pid < 0) { close(p[0]); close(p[1]); return ""; }
    if(pid == 0) {
        dup2(p[1], 1);
        int dn = open("/dev/null", O_RDWR);
        if(dn >= 0) { dup2(dn, 0); dup2(dn, 2); }
        close(p[0]); close(p[1]);
        std::vector<char *> a;
        for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
        a.push_back(nullptr);
        alarm((unsigned)timeout_sec);
        execvp(a[0], a.data());
        _exit(127);
    }
    close(p[1]);
    std::string out;
    char b[4096];
    ssize_t n;
    while((n = read(p[0], b, sizeof b)) > 0) out.append(b, (size_t)n);
    close(p[0]);
    int st;
    waitpid(pid, &st, 0);
    return out;
}
std::string strip_nl(std::string s) { while(!s.empty() && (s.back() == '\n' || s.back() == '\r' || s.back() == ' ')) s.pop_back(); return s; }
// the osa_prod commit checked out at a time (the reflog), else HEAD
std::string git_commit_at(const std::string &when) {
    std::string repo = jr::envne("OSA_REPO", jr::envne("HOME") + "/git/osa_prod");
    std::string log = run_out({"git", "-C", repo, "reflog", "--date=iso", "--format=%h %gd"});
    std::string stamp = when;
    std::replace(stamp.begin(), stamp.end(), 'T', ' ');
    stamp = stamp.substr(0, 19);
    std::stringstream ss(log);
    std::string line;
    while(std::getline(ss, line)) {                  // newest first: the first checkout at or before the time
        size_t sp = line.find(' ');
        std::string h = line.substr(0, sp), rest = sp == std::string::npos ? "" : line.substr(sp + 1);
        size_t a = rest.find('{');
        std::string at = a == std::string::npos ? "" : rest.substr(a + 1, rest.find('}') == std::string::npos ? std::string::npos : rest.find('}') - a - 1).substr(0, 19);
        if(!at.empty() && at <= stamp) return h;
    }
    return strip_nl(run_out({"git", "-C", repo, "rev-parse", "--short", "HEAD"}));
}
J settings_snapshot(const J &t) {
    fs::path mode_dir = fs::path(sget(t, "ledger")).parent_path();          // .../trading/<api>/<mode>
    std::string m = mode_dir.filename().string();
    fs::path f = mode_dir.parent_path().parent_path() / ("trade_settings_" + std::string(m == "paper" || m == "virtual" ? "paper" : m) + ".json");
    bool ok;
    J s = jr::read_json(f.string(), ok);
    if(ok) return {{"source", "current"}, {"path", f.string()}, {"settings", s}};
    return {{"source", "none"}, {"path", f.string()}, {"settings", J::object()}};
}
J bars(const std::string &ticker, double start, double end) {
    try {
        J got;
        std::string file = jr::envne("OSA_JOURNAL_BARS_FILE");
        if(!file.empty()) {
            bool ok;
            J all = jr::read_json(file, ok);
            got = ok ? get(all, ticker) : J::array();
        } else {
            otr::mtf_feed::BarsQuery q;
            q.symbols = {ticker};
            q.start = jr::utc_iso(start).substr(0, 19) + "Z";
            q.end = jr::utc_iso(end).substr(0, 19) + "Z";
            q.timeout = 30;
            got = get(otr::alpaca_data::bars_many(q), ticker);
        }
        J out = J::array();
        if(got.is_array())
            for(auto &b : got) out.push_back({{"t", get(b, "t")}, {"o", get(b, "o")}, {"h", get(b, "h")}, {"l", get(b, "l")}, {"c", get(b, "c")}, {"v", get(b, "v")}});
        return out;
    } catch(...) { return J::array(); }          // a packet without bars is still a packet
}
bool same_trip(const std::string &key, const std::string &ticker, const std::string &first) {
    // the journal app's row key ('account|TICKER|entry time') names this round trip: the same ticker and entry minute
    std::vector<std::string> parts;
    size_t a = 0;
    while(true) { size_t b = key.find('|', a); parts.push_back(key.substr(a, b == std::string::npos ? std::string::npos : b - a)); if(b == std::string::npos) break; a = b + 1; }
    return parts.size() == 3 && parts[1] == ticker && !parts[2].empty() && parts[2].substr(0, 16) == first.substr(0, 16);
}
J scrub_record(const J &r) {
    if(!r.is_object() || sget(r, "event") == "depth_sample" || sget(r, "event") == "depth_wall") return J();
    if(!get(r, "shadow").is_object()) return r;
    J o = r;
    o["shadow"] = jr::scrub_shadow(r["shadow"]);
    return o;
}
std::vector<std::string> packets(const std::string &data, const std::string &day, const std::string &core, const std::string &out_dir, bool losses_only,
                                 const std::string &trade_id) {
    static const std::set<std::string> EVENTS = {"placed", "replaced", "cancel_requested", "status", "reject", "error", "entry_levels", "entry_mode", "stop_level",
                                                 "plan_exit", "ext_stop", "exit_fallback", "exit_protect", "target_refused", "news_entry", "refused", "flattened", "human"};
    J rows = trades(data, day, core);
    auto reviews = loss_reviews(data, day);
    J notes = J::object();
    { bool ok; J n = jr::read_json(data + "/journal/notes/" + day + ".json", ok); if(ok && n.is_object()) notes = n; }
    std::vector<std::string> written;
    for(auto &t : rows) {
        if(losses_only && sget(t, "result") != "Loss") continue;
        std::string ticker = sget(t, "ticker");
        std::string first = t["fills"].empty() ? day + "T00:00:00" : pstr(t["fills"][0]["time"]);
        std::string tid = sget(t, "core") + "_" + ticker + "_" + slice(first, 11, 13) + slice(first, 14, 16);
        if(!trade_id.empty() && trade_id != tid && !same_trip(trade_id, ticker, first)) continue;
        J events = J::array();
        {
            std::ifstream f(sget(t, "ledger"));
            std::string line;
            while(std::getline(f, line)) {
                if(strip_nl(line).empty()) continue;
                J r;
                if(!reg::loads(line, r) || !r.is_object()) continue;   // a torn line (the trader writing) is skipped
                J tk = truthy(get(r, "ticker")) ? r["ticker"] : get(get(r, "intent"), "ticker");
                if(!(tk.is_string() && tk.get<std::string>() == ticker) || !EVENTS.count(sget(r, "event"))) continue;
                events.push_back(scrub_record(r));              // old lines: never the Webull book / tick fields
            }
        }
        std::string last = t["fills"].empty() ? first : pstr(t["fills"].back()["time"]);
        auto fa = jr::parse_time(first, true), fb = jr::parse_time(last, true);
        if(!fa || !fb) throw std::runtime_error("ValueError: Invalid isoformat string: " + otr::py_repr_str(!fa ? first : last));
        J rv = review_for(reviews, t);
        J pkt = J::object();
        pkt["schema_version"] = SCHEMA_VERSION; pkt["id"] = tid; pkt["day"] = day; pkt["account"] = t["account"]; pkt["core"] = t["core"];
        pkt["entry_type"] = t["entry_type"]; pkt["ticker"] = ticker; pkt["result"] = t["result"]; pkt["net"] = t["net"];
        pkt["net_pct"] = t["net_pct"]; pkt["shares"] = t["shares"]; pkt["avg_buy"] = t["avg_buy"]; pkt["avg_sell"] = t["avg_sell"];
        pkt["plan"] = t["plan"]; pkt["fills"] = t["fills"]; pkt["exits"] = t["exits"]; pkt["events"] = events;
        pkt["settings"] = settings_snapshot(t); pkt["git_commit"] = git_commit_at(first);
        pkt["bars_1m"] = bars(ticker, *fa - 3600, *fb + 3600);
        pkt["review"] = rv;
        pkt["htf"] = truthy(get(rv, "htf_entry")) ? rv["htf_entry"] : J::object();
        pkt["mtf"] = truthy(t["mtf"]) ? t["mtf"] : truthy(get(rv, "mtf_entry")) ? rv["mtf_entry"] : J::object();
        pkt["likely_cause"] = get(rv, "likely_cause");
        pkt["notes"] = truthy(get(notes, tid)) ? notes[tid] : get(notes, ticker);
        pkt["internal"] = "news headlines and trade data: never publish";
        fs::path d = fs::path(out_dir) / day;
        std::error_code ec;
        fs::create_directories(d, ec);
        std::string jp = (d / (tid + ".json")).string();
        { std::ofstream o(jp, std::ios::trunc); o << jr::dumps_indent1(pkt); if(!o) throw std::runtime_error("OSError: cannot write " + jp); }
        const J &plan = t["plan"];
        std::string ex;
        for(auto &e : t["exits"]) ex += (ex.empty() ? "" : "; ") + slice(pstr(e["time"]), 11, 19) + " " + pstr(e["event"]) + " " + cp_prefix(pstr(e["reason"]), 60);
        J lc = get(rv, "likely_cause");
        std::string cause;
        if(lc.is_array()) { for(auto &x : lc) cause += (cause.empty() ? "" : "; ") + pstr(x); }
        else cause = truthy(lc) ? pstr(lc) : "(no loss review yet)";
        std::vector<std::string> md = {
            "# " + ticker + " " + sget(t, "account") + " " + day + " (" + sget(t, "entry_type") + "): " + pstr(t["result"]) + " " + money(t["net"]) + " (" + pct(t["net_pct"]) + ")",
            "", "Entry " + slice(first, 11, 19) + " ET, " + pstr(t["shares"]) + " shares, avg buy " + pstr(t["avg_buy"]) + ", avg sell " + pstr(t["avg_sell"]) + ".",
            "Plan: buy " + pstr(get(plan, "Buy_Start")) + ", stop " + pstr(get(plan, "Stop_Exit")) + ", T1 " + pstr(get(plan, "Sell_Target_1")) + ".",
            "Exits: " + (ex.empty() ? std::string("-") : ex),
            "Likely cause: " + cause,
            "Indicator checklist at entry: " + (truthy(pkt["mtf"]) ? otr::mtf::text(pkt["mtf"]) : std::string("-")),
            "Commit at entry: " + pstr(pkt["git_commit"]),
            "Settings snapshot: " + pstr(pkt["settings"]["source"]) + " (" + pstr(pkt["settings"]["path"]) + ")", "",
            "## Suggested prompt", "",
            "Analyze this trade packet (" + tid + ".json): what went wrong, what rule would have avoided it, and replay that rule on the other trades of the same "
            "day and since 10/26 (the ledgers under ~/osa_data); report the effect on net and trade count before proposing a setting.", "",
            "(Internal: news headlines and trade data. Never publish.)"};
        std::string mdt;
        for(auto &l : md) mdt += l + "\n";
        { std::ofstream o((d / (tid + ".md")).string(), std::ios::trunc); o << mdt; }
        written.push_back(jp);
    }
    return written;
}

std::string day_error(const std::string &day) {          // datetime.date.fromisoformat's ValueError, "" when valid
    static const std::regex re(R"(^(\d{4})-(\d{2})-(\d{2})$)");
    std::smatch m;
    if(!std::regex_match(day, m, re)) return "Invalid isoformat string: " + otr::py_repr_str(day);
    int y = std::stoi(m[1]), mo = std::stoi(m[2]), d = std::stoi(m[3]);
    if(y < 1) return "year 0 is out of range";
    if(mo < 1 || mo > 12) return "month must be in 1..12";
    static const int DAYS[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    int dim = DAYS[mo - 1] + (mo == 2 && ((y % 4 == 0 && y % 100 != 0) || y % 400 == 0) ? 1 : 0);
    return d < 1 || d > dim ? "day is out of range for month" : "";
}
std::string expanduser(const std::string &p) { return p.rfind("~", 0) == 0 && (p.size() == 1 || p[1] == '/') ? jr::envne("HOME") + p.substr(1) : p; }
std::string resolved(const std::string &p) { std::error_code ec; auto r = fs::weakly_canonical(fs::absolute(p, ec), ec); return ec ? fs::absolute(p).string() : r.string(); }

// osa_journal export|packet ... (journal_export.main)
int main(int argc, char **argv) {
    std::string what = argv[1], day = jr::today_et(), core = "all", out, data, trade;
    bool losses = false;
    for(int i = 2; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&](std::string &v) {
            size_t eq = a.find('=');
            if(a.rfind("--", 0) == 0 && eq != std::string::npos) { v = a.substr(eq + 1); return true; }
            if(i + 1 >= argc) return false;
            v = argv[++i];
            return true;
        };
        std::string opt = a.substr(0, a.find('='));
        bool ok = true;
        if(opt == "--day") ok = val(day);
        else if(opt == "--core") ok = val(core);
        else if(opt == "--out") ok = val(out);
        else if(opt == "--trade") ok = val(trade);
        else if(opt == "--data") ok = val(data);
        else if(a == "--losses") losses = true;
        else if(a == "-h" || a == "--help") {
            std::printf("usage: osa_journal export|packet [--day DAY] [--core CORE] [--out OUT] [--losses] [--trade TRADE] [--data DATA]\n");
            return 0;
        } else {
            std::fprintf(stderr, "usage: osa_journal export|packet [--day DAY] [--core CORE] [--out OUT] [--losses] [--trade TRADE] [--data DATA]\n"
                                 "osa_journal: error: unrecognized arguments: %s\n", a.c_str());
            return 2;
        }
        if(!ok) { std::fprintf(stderr, "osa_journal: error: argument %s: expected one argument\n", opt.c_str()); return 2; }
    }
    std::string root = data.empty() ? data_root() : expanduser(data);
    try {
        std::string bad = day_error(day);
        if(!bad.empty()) throw std::runtime_error("ValueError: " + bad);
        if(what == "export") {
            std::string dir = out.empty() ? root + "/journal/exports" : expanduser(out);
            auto path = export_docx(root, day, core, dir);
            if(!path) { std::printf("no trades for %s (%s)\n", day.c_str(), core.c_str()); return 2; }
            std::printf("OUTPUT %s\n", resolved(*path).c_str());
            return 0;
        }
        std::string dir = out.empty() ? root + "/journal/packets" : expanduser(out);
        auto got = packets(root, day, core, dir, losses, trade);
        if(got.empty()) { std::printf("no trades for %s (%s)\n", day.c_str(), core.c_str()); return 2; }
        for(auto &p : got) std::printf("%s\n", p.c_str());
        std::printf("OUTPUT %s\n", resolved(dir + "/" + day).c_str());
        return 0;
    } catch(const std::exception &e) {           // the GUI shows stderr
        std::string m = e.what();
        if(m.find(": ") == std::string::npos || !std::isupper((unsigned char)m[0])) m = "Exception: " + m;
        std::fprintf(stderr, "journal %s failed: %s\n", what.c_str(), m.c_str());
        return 1;
    }
}
}  // namespace jx

#endif
