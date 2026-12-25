// SPDX-License-Identifier: GPL-3.0-or-later
// email: e-mail as a news source (news_email_source.h; the old OSA cpp/osa_managers/news_apis.cpp Email, the reference).
// The live mailbox is IMAP over TLS (imap.gmail.com:993 by default, from api_settings.json "host" / "port") through
// DataReel's gxsIMAPClient. It is opened only by `osa_services news poll --source email --live` with the job
// news_source_email enabled and the feeds owner osa_prod (news_cli.cpp); tests use RecordedMailBox.
#include <algorithm>
#include <cmath>
#include <filesystem>
#include <memory>
#include <set>

#include "gxsimap.h"
#include "json_io.h"
#include "news_email_re.h"
#include "news_email_source.h"
#include "sources.h"

namespace fs = std::filesystem;

namespace osa::news {

namespace {

std::string lower_s(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}
std::string pstrip(const std::string &s) {
  size_t a = 0, b = s.size();
  while(a < b && std::isspace(static_cast<unsigned char>(s[a]))) ++a;
  while(b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) --b;
  return s.substr(a, b - a);
}
std::string set_text(const std::vector<unsigned> &nums) {
  std::string s;
  for(unsigned n : nums) s += (s.empty() ? "" : ",") + std::to_string(n);
  return s;
}
double num(const OJ &s, const char *k, double d) { return s.contains(k) && s[k].is_number() ? s[k].get<double>() : d; }
bool flag(const OJ &s, const char *k, bool d) {
  if(!s.contains(k) || s[k].is_null()) return d;
  if(s[k].is_boolean()) return s[k].get<bool>();
  if(s[k].is_number()) return s[k].get<double>() != 0;
  return d;
}
std::string text(const OJ &s, const char *k, const std::string &d) { return s.contains(k) && s[k].is_string() ? s[k].get<std::string>() : d; }

std::string strip_prefixes(const std::string &s) {
  static const Re re(R"(^\s*(?:(?:re|fw|fwd|aw)\s*:\s*)+)", true);
  return pstrip(re.sub("", s));
}

// the listed tickers: the SEC's company_tickers.json the sec source keeps (never fetched here)
std::set<std::string> listed(const std::string &prod_news) {
  std::set<std::string> out;
  std::string t;
  if(!read_text(prod_news + "/sec/company_tickers.json", t)) return out;
  try {
    OJ doc = OJ::parse(t);
    for(const auto &r : doc)
      if(r.is_object() && r.contains("ticker") && r["ticker"].is_string()) out.insert(upper(r["ticker"].get<std::string>()));
  } catch(...) {
  }
  return out;
}

std::vector<std::string> symbols_of(const MailRule &r, const MailMessage &m, const std::set<std::string> &listed_set) {
  std::vector<std::string> out;
  auto add = [&](const std::string &s) {
    std::string u = upper(s);
    if(std::find(out.begin(), out.end(), u) == out.end()) out.push_back(u);
  };
  for(const auto &s : r.symbols) add(s);
  std::string subject = strip_prefixes(m.subject);
  std::vector<std::string> texts = {subject};
  if(r.body_tickers) texts.push_back(m.text);
  for(const auto &t : texts) {
    if(r.exchange_tickers)
      for(const auto &s : exchange_tickers(t)) add(s);
    if(r.cashtags)
      for(const auto &s : mail_cashtags(t)) add(s);
  }
  if(r.subject_tickers && !listed_set.empty()) {
    static const std::set<std::string> common = {"A",   "I",   "AI",  "AM",  "AN",  "ARE", "AT",  "BE",  "BIG", "CEO",
                                                 "CFO", "EPS", "ETF", "FDA", "FED", "FOR", "GDP", "IPO", "IT",  "NEW",
                                                 "NOW", "ON",  "ONE", "OR",  "PM",  "SEC", "SO",  "THE", "TOP", "UK",
                                                 "UP",  "US",  "USA", "ALL", "CAN", "HAS", "OUT", "TV",  "EU",  "CPI", "PPI"};
    static const Re word(R"((?<![A-Za-z0-9$.])([A-Z]{1,5})(?![A-Za-z0-9]))");
    for(const auto &g : word.all(subject))
      if(!common.count(g[1]) && listed_set.count(g[1])) add(g[1]);
  }
  return out;
}

}  // namespace

AddStats store_email_items(Store &store, const std::string &email_dir, const std::vector<Item> &items, Ts now) {
  std::string pending = email_dir + "/pending.jsonl", text;
  std::vector<Item> all;
  if(read_text(pending, text)) {
    size_t pos = 0;
    while(pos < text.size()) {
      size_t nl = text.find('\n', pos);
      Item it;
      if(from_line(text.substr(pos, nl == std::string::npos ? std::string::npos : nl - pos), it)) all.push_back(std::move(it));
      if(nl == std::string::npos) break;
      pos = nl + 1;
    }
  }
  all.insert(all.end(), items.begin(), items.end());
  AddStats a = store.add(all, now);
  std::error_code ec;
  if(a.ok) {
    std::filesystem::remove(pending, ec);
    return a;
  }
  std::string out;
  for(const auto &it : all) out += to_line(it) + "\n";
  std::string why;
  std::filesystem::create_directories(email_dir, ec);
  if(!atomic_write(pending, out, &why)) a.error += "; pending items not kept: " + why;
  return a;
}

OJ email_settings(const OJ &file) {
  OJ s = OJ::parse(R"({"enabled": false, "poll_sec": 120, "slow_poll_sec": 900, "host": "imap.gmail.com",
      "port": 993, "mailbox": "INBOX", "timeout_sec": 30, "lookback_hours": 48, "max_messages": 2000,
      "keep_days": 30, "screen_inbox": true, "mark_seen": false, "processed_mailbox": "", "rules": []})");
  if(file.is_object())
    for(auto it = file.begin(); it != file.end(); ++it) s[it.key()] = it.value();
  return s;
}

EmailPoll poll_email(const OJ &settings, MailBox &c, const std::string &email_dir, Ts now, bool read_only) {
  EmailPoll res;
  std::vector<MailRule> rules = mail_rules(settings);
  if(rules.empty()) {
    res.ok = false;
    res.error = "no rules in its api_settings.json (rules: [{\"name\", \"from\", \"subject\" ...}])";
    return res;
  }
  double since = static_cast<double>(now) - num(settings, "lookback_hours", 48) * 3600.0;
  MailSpool spool(email_dir, static_cast<int>(num(settings, "keep_days", 30)));
  std::string mailbox = text(settings, "mailbox", "INBOX");
  std::string processed = text(settings, "processed_mailbox", "");
  bool changes = !read_only && (flag(settings, "mark_seen", false) || !processed.empty());
  if(read_only) processed.clear();
  bool created = false;
  std::set<std::string> listed_set;
  bool listed_loaded = false;
  size_t max_messages = static_cast<size_t>(std::max(1.0, num(settings, "max_messages", 2000)));
  size_t done = 0;
  std::vector<std::string> boxes;
  for(const auto &r : rules) {
    std::string b = r.mailbox.empty() ? mailbox : r.mailbox;
    if(std::find(boxes.begin(), boxes.end(), b) == boxes.end()) boxes.push_back(b);
  }
  bool screen = flag(settings, "screen_inbox", true);
  if(screen && std::find(boxes.begin(), boxes.end(), "INBOX") == boxes.end()) boxes.push_back("INBOX");
  auto give_seen = [&](const OJ &item) {
    Item i;
    if(item.is_object() && from_line(item.dump(), i)) res.items.push_back(i);
  };
  for(const auto &box : boxes) {
    bool change = changes && box != processed;
    std::string err;
    res.requests++;
    if(!c.open(box, change, err)) {
      res.errors.emplace_back(box, (change ? "select: " : "examine: ") + err);
      continue;
    }
    std::map<unsigned, std::vector<size_t>, std::greater<unsigned>> found;
    for(size_t i = 0; i < rules.size(); ++i) {
      if((rules[i].mailbox.empty() ? mailbox : rules[i].mailbox) != box && !(screen && box == "INBOX")) continue;
      std::string criteria = mail_search_criteria(rules[i], since);
      if(criteria.empty()) criteria = mail_search_criteria(MailRule(), since);
      std::vector<unsigned> numbers;
      res.requests++;
      if(!c.search(criteria, numbers, err)) {
        res.errors.emplace_back(rules[i].name, "search: " + err);
        continue;
      }
      for(unsigned n : numbers) found[n].push_back(i);
    }
    std::vector<unsigned> all;
    for(const auto &f : found) all.push_back(f.first);
    std::map<unsigned, std::string> ids = all.empty() ? std::map<unsigned, std::string>() : c.message_ids(all);
    std::vector<unsigned> want;
    size_t n_new = done;
    for(const auto &f : found) {
      auto known = ids.find(f.first);
      if(known != ids.end() && !known->second.empty() && spool.seen(known->second)) continue;
      if(n_new++ >= max_messages) break;
      want.push_back(f.first);
    }
    std::map<unsigned, std::string> bodies = want.empty() ? std::map<unsigned, std::string>() : c.fetch(want);
    std::vector<unsigned> handled;
    for(const auto &f : found) {
      auto known = ids.find(f.first);
      std::string mid = known != ids.end() ? known->second : "";
      if(!mid.empty() && spool.seen(mid)) {
        give_seen(spool.item(mid));
        handled.push_back(f.first);
        continue;
      }
      if(done >= max_messages) continue;
      ++done;
      std::string raw;
      auto got = bodies.find(f.first);
      if(got != bodies.end()) raw = got->second;
      else {
        res.requests++;
        if(!c.message(f.first, raw, err)) {
          res.errors.emplace_back("message " + std::to_string(f.first), "fetch: " + err);
          continue;
        }
      }
      MailMessage m = parse_mail(raw);
      std::string key = MailSpool::key_of(m, raw);
      if(spool.seen(key)) {
        give_seen(spool.item(key));
        handled.push_back(f.first);
        continue;
      }
      const MailRule *rule = nullptr;
      for(size_t i : f.second)
        if(!rules[i].gmail_raw.empty() || mail_rule_matches(rules[i], m)) {
          rule = &rules[i];
          break;
        }
      if(!rule) continue;   // the server's search is wider than the rule: not this one
      double ts = m.ts ? *m.ts : 0;
      if(!ts) {
        std::string idate;
        if(c.internal_date(f.first, idate)) {
          auto t = mail_parse_date(idate);
          if(t) ts = *t;
        }
      }
      if(!ts) ts = static_cast<double>(now);
      ++res.new_messages;
      spool.spool(key, raw, ts);
      if(rule->subject_tickers && !listed_loaded) {
        listed_set = listed(fs::path(email_dir).parent_path().string());
        listed_loaded = true;
      }
      std::vector<std::string> symbols = symbols_of(*rule, m, listed_set);
      OJ extra = OJ::object();
      extra["email"] = OJ::object();
      extra["email"]["from"] = m.from_addr;
      extra["email"]["rule"] = rule->name;
      if(!m.message_id.empty()) extra["email"]["message_id"] = m.message_id;
      std::string title = strip_prefixes(m.subject), summary = m.text, url;
      if(rule->format == "benzinga") {   // the alert format (the old OSA's format name, from api_settings.json)
        static const Re head(R"(^([A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)(?:\s*[+-]\d+)?:\s*(.+)$)");
        static const Re quote(R"(benzinga\.com/quote/([A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)\b)");
        static const Re link(R"((https://(?:www\.)?benzinga\.com/(?!quote/)[^\s)>\]"]+))");   // public-endpoint: Benzinga (a link in a message, never fetched)
        auto g = head.groups(title);
        symbols.clear();
        if(g) {
          symbols.push_back((*g)[1]);
          title = pstrip((*g)[2]);
          for(const auto &q : quote.all(m.text))
            if(std::find(symbols.begin(), symbols.end(), q[1]) == symbols.end()) symbols.push_back(q[1]);
          if(auto l = link.groups(m.text)) url = (*l)[1];
        }
        summary.clear();
      }
      std::string publisher = !rule->publisher.empty() ? rule->publisher : !m.from_name.empty() ? m.from_name : m.from_addr;
      auto item = make_item("email", title, When::at(static_cast<Ts>(std::floor(ts))), symbols, url, summary, publisher,
                            rule->kind, nullptr, now, extra);
      if(item) res.items.push_back(*item);
      else ++res.no_symbol;
      spool.mark(key, ts, item ? OJ::parse(to_line(*item)) : OJ());
      handled.push_back(f.first);
    }
    if(change && !handled.empty()) {
      spool.save(static_cast<double>(now));   // the items first: a message moved away is never read again
      res.requests++;
      if(flag(settings, "mark_seen", false) && !c.mark_seen(handled, err)) res.errors.emplace_back(box, "mark read: " + err);
      if(!processed.empty()) {
        bool ok = created;
        if(!created) {
          res.requests++;
          ok = c.ensure_mailbox(processed, err);
          if(!ok) res.errors.emplace_back(box, "create " + processed + ": " + err);
          created = ok;
        }
        if(ok) {
          res.requests++;
          if(!c.move(handled, processed, err)) res.errors.emplace_back(box, "move to " + processed + ": " + err);
        }
      }
    }
  }
  c.close();
  spool.save(static_cast<double>(now));
  spool.prune(static_cast<double>(now));
  return res;
}

// ---------------- the recorded mailbox (tests) ----------------

std::string RecordedMailBox::path(unsigned n) const { return (fs::path(dir_) / box_ / (std::to_string(n) + ".eml")).string(); }

bool RecordedMailBox::open(const std::string &box, bool change, std::string &err) {
  ops_.push_back(std::string(change ? "SELECT " : "EXAMINE ") + box);
  if(!fs::is_directory(fs::path(dir_) / box)) {
    err = "NO no such mailbox";
    return false;
  }
  box_ = box;
  change_ = change;
  return true;
}

bool RecordedMailBox::search(const std::string &criteria, std::vector<unsigned> &nums, std::string &) {
  ops_.push_back("SEARCH " + criteria);
  // the quoted strings after FROM, HEADER List-Id and SUBJECT; the SINCE day
  std::vector<std::string> from, lid, subj;
  std::string since_day;
  for(size_t p = 0; p < criteria.size();) {
    auto take = [&](const std::string &key, std::vector<std::string> &into) {
      if(criteria.compare(p, key.size(), key) != 0) return false;
      size_t q = p + key.size();
      size_t e = criteria.find('"', q);
      if(e == std::string::npos) return false;
      into.push_back(criteria.substr(q, e - q));
      p = e + 1;
      return true;
    };
    if(take("FROM \"", from) || take("HEADER List-Id \"", lid) || take("SUBJECT \"", subj)) continue;
    if(criteria.compare(p, 6, "SINCE ") == 0) {
      size_t e = criteria.find(' ', p + 6);
      since_day = criteria.substr(p + 6, e == std::string::npos ? std::string::npos : e - p - 6);
      p = e == std::string::npos ? criteria.size() : e;
      continue;
    }
    p++;
  }
  std::optional<double> since = mail_parse_date(since_day.empty() ? "" : since_day + " 00:00:00 +0000");
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(fs::path(dir_) / box_, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() < 5 || n.substr(n.size() - 4) != ".eml") continue;
    std::string raw;
    if(!read_text(e.path().string(), raw)) continue;
    MailMessage m = parse_mail(raw);
    if(since && m.ts && *m.ts < *since) continue;
    auto has = [](const std::string &hay, const std::string &w) { return lower_s(hay).find(lower_s(w)) != std::string::npos; };
    bool any = from.empty() && lid.empty();
    for(const auto &f : from) any = any || has(m.from, f);
    for(const auto &l : lid) any = any || has(m.list_id, l);
    for(const auto &s : subj) any = any && has(m.subject, s);
    if(any) nums.push_back(static_cast<unsigned>(std::stoul(n.substr(0, n.size() - 4))));
  }
  std::sort(nums.begin(), nums.end());
  return true;
}

std::map<unsigned, std::string> RecordedMailBox::message_ids(const std::vector<unsigned> &nums) {
  ops_.push_back("FETCH " + set_text(nums) + " (BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])");
  std::map<unsigned, std::string> out;
  for(unsigned n : nums) {
    std::string raw;
    if(read_text(path(n), raw)) out[n] = parse_mail(raw).message_id;
  }
  return out;
}

std::map<unsigned, std::string> RecordedMailBox::fetch(const std::vector<unsigned> &nums) {
  ops_.push_back("FETCH " + set_text(nums) + " (BODY.PEEK[])");
  std::map<unsigned, std::string> out;
  for(unsigned n : nums) {
    std::string raw;
    if(read_text(path(n), raw)) out[n] = raw;
  }
  return out;
}

bool RecordedMailBox::message(unsigned n, std::string &raw, std::string &err) {
  ops_.push_back("FETCH " + std::to_string(n) + " BODY.PEEK[]");
  if(read_text(path(n), raw)) return true;
  err = "NO no such message";
  return false;
}

bool RecordedMailBox::mark_seen(const std::vector<unsigned> &nums, std::string &err) {
  ops_.push_back("STORE " + set_text(nums) + " +FLAGS.SILENT (\\Seen)");
  if(!change_) {
    err = "NO the mailbox is read only (EXAMINE)";
    return false;
  }
  for(unsigned n : nums) seen_[box_].push_back(n);
  return true;
}

std::vector<unsigned> RecordedMailBox::seen_flags(const std::string &box) const {
  auto it = seen_.find(box);
  return it == seen_.end() ? std::vector<unsigned>() : it->second;
}

bool RecordedMailBox::ensure_mailbox(const std::string &name, std::string &) {
  if(fs::is_directory(fs::path(dir_) / name)) {
    ops_.push_back("LIST \"\" " + name);
    return true;
  }
  ops_.push_back("CREATE " + name);
  std::error_code ec;
  fs::create_directories(fs::path(dir_) / name, ec);
  return !ec;
}

bool RecordedMailBox::move(const std::vector<unsigned> &nums, const std::string &to, std::string &err) {
  ops_.push_back("MOVE " + set_text(nums) + " " + to);
  if(!change_) {
    err = "NO the mailbox is read only (EXAMINE)";
    return false;
  }
  std::error_code ec;
  fs::path dest = fs::path(dir_) / to;
  unsigned next = 1;
  for(const auto &e : fs::directory_iterator(dest, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() > 4 && n.substr(n.size() - 4) == ".eml") next = std::max(next, static_cast<unsigned>(std::stoul(n)) + 1);
  }
  for(unsigned n : nums) {
    fs::rename(path(n), dest / (std::to_string(next++) + ".eml"), ec);
    if(ec) {
      err = "NO " + ec.message();
      return false;
    }
  }
  return true;
}

// ---------------- the live IMAP mailbox ----------------

namespace {

class ImapMailBox : public MailBox {
public:
  bool connect(const OJ &s, KeyReader &keys, std::string &why) {
    std::string host = text(s, "host", "imap.gmail.com");
    int port = static_cast<int>(num(s, "port", 993));
    c_.SetTimeout(static_cast<int>(num(s, "timeout_sec", 30)));
    std::string user, pass_raw;
    // etc/key_map.json record alerts/gmail: fields user, app_password (variables OSA_GMAIL_USER, OSA_GMAIL_APP_PASSWORD)
    if(!keys.field("alerts/gmail", "user", user) || !keys.field("alerts/gmail", "app_password", pass_raw) || user.empty() ||
       pass_raw.empty()) {
      why = "email: no user / app_password in the key store (record alerts/gmail): no connection";
      return false;
    }
    if(c_.Connect(host, port) != 0) {
      why = "email: connect " + host + ":" + std::to_string(port) + ": " + c_.Error();
      return false;
    }
    std::string pass;   // an app password is shown in groups of 4: the spaces are not part of it
    for(char ch : pass_raw)
      if(ch != ' ') pass += ch;
    if(c_.Login(user, pass) != 0) {
      why = "email: login refused";   // the server's text may echo the user: not shown
      c_.Logout();
      return false;
    }
    return true;
  }
  bool open(const std::string &box, bool change, std::string &err) override {
    int count = 0;
    if((change ? c_.SelectMailbox(box, count) : c_.Examine(box, count)) != 0) {
      err = c_.Error();
      return false;
    }
    return true;
  }
  bool search(const std::string &criteria, std::vector<unsigned> &nums, std::string &err) override {
    if(c_.Search(criteria, nums) != 0) {
      err = c_.Error();
      return false;
    }
    return true;
  }
  std::map<unsigned, std::string> fetch_items(const std::vector<unsigned> &nums, size_t batch, const std::string &what,
                                              const std::string &item, bool header) {
    std::map<unsigned, std::string> out;
    for(size_t i = 0; i < nums.size(); i += batch) {
      std::vector<unsigned> part(nums.begin() + i, nums.begin() + std::min(nums.size(), i + batch));
      if(c_.Command("FETCH " + set_text(part) + " (" + what + ")") != 0) break;
      for(const auto &u : c_.Untagged()) {
        size_t k = 0;
        while(k < u.text.size() && std::isdigit(static_cast<unsigned char>(u.text[k]))) ++k;
        if(!k) continue;
        std::string v;
        if(datareel::gxsIMAPClient::FetchItem(u, item, v) != 0) continue;
        unsigned n = static_cast<unsigned>(std::stoul(u.text.substr(0, k)));
        out[n] = header ? parse_mail(v + "\r\n").message_id : v;
      }
    }
    return out;
  }
  std::map<unsigned, std::string> message_ids(const std::vector<unsigned> &nums) override {
    return fetch_items(nums, 200, "BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)]", "BODY[HEADER.FIELDS (MESSAGE-ID)]", true);
  }
  std::map<unsigned, std::string> fetch(const std::vector<unsigned> &nums) override {
    return fetch_items(nums, 50, "BODY.PEEK[]", "BODY[]", false);
  }
  bool message(unsigned n, std::string &raw, std::string &err) override {
    if(c_.FetchMessage(static_cast<int>(n), raw) != 0) {
      err = c_.Error();
      return false;
    }
    return true;
  }
  bool internal_date(unsigned n, std::string &date) override { return c_.FetchInternalDate(static_cast<int>(n), date) == 0; }
  bool mark_seen(const std::vector<unsigned> &nums, std::string &err) override {
    if(c_.Command("STORE " + set_text(nums) + " +FLAGS.SILENT (\\Seen)") != 0) {
      err = c_.Error();
      return false;
    }
    return true;
  }
  bool ensure_mailbox(const std::string &name, std::string &err) override {
    std::string q;
    if(!datareel::gxsIMAPClient::Quote(name, q)) {
      err = "processed_mailbox cannot be sent as a quoted name: " + name;
      return false;
    }
    std::vector<std::string> names;
    if(c_.ListMailboxes(names, name) == 0 && names.empty() && c_.Command("CREATE " + q) != 0) {
      err = c_.Error();
      return false;
    }
    return true;
  }
  bool move(const std::vector<unsigned> &nums, const std::string &to, std::string &err) override {
    std::string q;
    if(!datareel::gxsIMAPClient::Quote(to, q)) {
      err = "not a quotable name: " + to;
      return false;
    }
    if(!c_.HasCapability("MOVE")) {   // the list from before the login may be the pre-login one: ask again
      std::vector<std::string> caps;
      c_.Capability(caps);
    }
    if(!c_.HasCapability("MOVE")) {
      err = "the server has no MOVE (RFC 6851): the messages stay";
      return false;
    }
    if(c_.Command("MOVE " + set_text(nums) + " " + q) != 0) {
      err = c_.Error();
      return false;
    }
    return true;
  }
  void close() override { c_.Logout(); }

private:
  datareel::gxsIMAPClient c_;
};

}  // namespace

std::unique_ptr<MailBox> open_imap(const OJ &settings, KeyReader &keys, std::string &why) {
  auto m = std::make_unique<ImapMailBox>();
  if(!m->connect(settings, keys, why)) return nullptr;
  return m;
}

}  // namespace osa::news
