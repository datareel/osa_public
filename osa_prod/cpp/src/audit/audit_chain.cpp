// SPDX-License-Identifier: GPL-3.0-or-later
#include "audit_chain.h"

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <openssl/evp.h>

#include <algorithm>
#include <cerrno>
#include <cstring>
#include <ctime>
#include <filesystem>

#include "calendar.h"

namespace fs = std::filesystem;

namespace osa::audit {

const char *const kGenesis = "0000000000000000000000000000000000000000000000000000000000000000";

static const std::string kHashKey = ",\"hash\":\"";   // the last field of every line
static const size_t kSuffix = kHashKey.size() + 64 + 2;   // ,"hash":"<64 hex>"}

std::string sha256_hex(const std::string &bytes) {
  unsigned char md[EVP_MAX_MD_SIZE];
  unsigned int n = 0;
  if(!EVP_Digest(bytes.data(), bytes.size(), md, &n, EVP_sha256(), nullptr)) return std::string();
  static const char *hex = "0123456789abcdef";
  std::string out;
  out.reserve(n * 2);
  for(unsigned int i = 0; i < n; i++) {
    out += hex[(md[i] >> 4) & 0x0F];
    out += hex[md[i] & 0x0F];
  }
  return out;
}

std::string canonical_line(const J &record_without_hash) {
  J r = record_without_hash;
  r.erase("hash");
  return r.dump();   // compact; object keys sorted (std::map), so one record has one text
}

std::string chained_line(const std::string &canonical, std::string *hash_out) {
  std::string h = sha256_hex(canonical);
  if(hash_out) *hash_out = h;
  return canonical.substr(0, canonical.size() - 1) + kHashKey + h + "\"}";
}

// A written line split back into its canonical text and its hash; false when it is not a chained line
static bool split_line(const std::string &line, std::string &canonical, std::string &hash) {
  if(line.size() < kSuffix + 2 || line.back() != '}') return false;
  size_t at = line.size() - kSuffix;
  if(line.compare(at, kHashKey.size(), kHashKey) != 0 || line[line.size() - 2] != '"') return false;
  hash = line.substr(at + kHashKey.size(), 64);
  if(!std::all_of(hash.begin(), hash.end(), [](char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'); })) return false;
  canonical = line.substr(0, at) + "}";
  return true;
}

static std::string day_path(const std::string &dir, const std::string &day) { return (fs::path(dir) / (day + ".jsonl")).string(); }

std::vector<std::string> audit_days(const std::string &dir) {
  std::vector<std::string> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    cal::Date d;
    if(n.size() == 16 && n.substr(10) == ".jsonl" && cal::parse_date(n.substr(0, 10), d) && cal::iso(d) == n.substr(0, 10))
      out.push_back(n.substr(0, 10));
  }
  std::sort(out.begin(), out.end());
  return out;
}

// flock with a bounded wait (the audit trail never holds trading up for long)
static bool lock_fd(int fd, int op, int wait_ms) {
  for(int waited = 0;; waited += 5) {
    if(::flock(fd, op | LOCK_NB) == 0) return true;
    if(errno != EWOULDBLOCK && errno != EINTR) return false;
    if(waited >= wait_ms) return false;
    ::usleep(5000);
  }
}

static bool read_fd(int fd, std::string &out) {
  out.clear();
  if(::lseek(fd, 0, SEEK_SET) < 0) return false;
  char buf[65536];
  ssize_t n;
  while((n = ::read(fd, buf, sizeof buf)) > 0) out.append(buf, static_cast<size_t>(n));
  return n == 0;
}

// The last complete line of a file's text ("" when none); torn: the text does not end in a newline
static std::string last_line(const std::string &text, bool *torn = nullptr) {
  if(torn) *torn = !text.empty() && text.back() != '\n';
  size_t end = text.rfind('\n');
  if(end == std::string::npos) return "";
  size_t start = end == 0 ? std::string::npos : text.rfind('\n', end - 1);
  return text.substr(start == std::string::npos ? 0 : start + 1, end - (start == std::string::npos ? 0 : start + 1));
}

struct Tail {
  std::string hash = kGenesis;   // the last record's hash
  long long seq = 0;             // its seq (0: no record)
  bool sealed = false;
};

static bool tail_of(const std::string &text, Tail &t) {
  std::string line = last_line(text), canon, h;
  if(line.empty()) return true;
  if(!split_line(line, canon, h)) return false;
  J j = J::parse(canon, nullptr, false);
  if(!j.is_object()) return false;
  t.hash = h;
  t.seq = j.value("seq", 0LL);
  t.sealed = j.value("type", "") == kDaySeal;
  return true;
}

// The last record of the newest day file before `day` (genesis when none)
static Tail previous_tail(const std::string &dir, const std::string &day, int wait_ms) {
  Tail t;
  std::vector<std::string> days = audit_days(dir);
  for(auto it = days.rbegin(); it != days.rend(); ++it) {
    if(*it >= day) continue;
    int fd = ::open(day_path(dir, *it).c_str(), O_RDONLY | O_CLOEXEC);
    if(fd < 0) continue;
    std::string text;
    bool ok = lock_fd(fd, LOCK_SH, wait_ms) && read_fd(fd, text);
    ::close(fd);
    Tail p;
    if(ok && tail_of(text, p) && p.seq > 0) return p;   // an empty file passes the link on
  }
  return t;
}

JsonlChainSink::JsonlChainSink(ChainOptions o) : o_(std::move(o)) {
  if(!o_.clock) o_.clock = [] { return static_cast<Ts>(::time(nullptr)); };
  if(!o_.alerts_path.empty()) alerts_ = std::make_unique<AlertLog>(o_.alerts_path);
}

void JsonlChainSink::fail(const std::string &why, Ts now) {
  failures_++;
  if(alerted_) return;   // one alert until a write succeeds again
  alerted_ = true;
  try {
    if(alerts_) alerts_->raise("audit:write_failed", "error", "audit trail write failed: " + why + " (events are dropped until it writes again; trading goes on)", now);
  } catch(...) {
  }
}

// One record appended to `day` under the file's lock: seq, prev and hash are set here. A day_seal record gets its
// payload here too (and is skipped when the file is empty or already sealed).
bool JsonlChainSink::append(const std::string &day, J rec, std::string *why) {
  auto bad = [&](const std::string &w) {
    if(why) *why = w;
    return false;
  };
  std::error_code ec;
  fs::create_directories(o_.dir, ec);
  std::string path = day_path(o_.dir, day);
  int fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
  if(fd < 0) return bad("cannot open " + path + ": " + std::strerror(errno));
  struct Closer {
    int fd;
    ~Closer() {
      ::flock(fd, LOCK_UN);
      ::close(fd);
    }
  } closer{fd};
  if(!lock_fd(fd, LOCK_EX, o_.lock_wait_ms)) return bad("no lock on " + path + " within " + std::to_string(o_.lock_wait_ms) + " ms");
  std::string text;
  if(!read_fd(fd, text)) return bad("cannot read " + path);
  bool seal = rec.value("type", "") == kDaySeal;
  std::string prefix;
  if(!text.empty() && text.back() != '\n') prefix = "\n";   // a line torn by a crash is closed (verify reports it)
  Tail t;
  if(text.empty()) {
    if(seal) return true;   // nothing to seal
    t = previous_tail(o_.dir, day, o_.lock_wait_ms);
    t.seq = 0;
  } else {
    if(!tail_of(text, t)) return bad("the last line of " + path + " is not a chained record");
    if(t.sealed) {
      if(seal) return true;   // already sealed
      return bad(day + " is sealed: no record may follow its seal");
    }
  }
  if(seal) rec["payload"] = J{{"records", t.seq}, {"last_hash", t.hash}};
  rec["seq"] = t.seq + 1;
  rec["prev"] = t.hash;
  rec["day"] = day;
  rec["v"] = 1;
  std::string line = prefix + chained_line(canonical_line(rec)) + "\n";
  const char *p = line.data();
  size_t left = line.size();
  while(left > 0) {
    ssize_t n = ::write(fd, p, left);
    if(n < 0 && errno == EINTR) continue;
    if(n <= 0) return bad("cannot write " + path + ": " + std::strerror(errno));
    p += n;
    left -= static_cast<size_t>(n);
  }
  if(::fsync(fd) != 0) return bad("cannot fsync " + path + ": " + std::strerror(errno));
  return true;
}

bool JsonlChainSink::seal_before(const std::string &day, std::string *why) {
  bool ok = true;
  for(const std::string &d : audit_days(o_.dir)) {
    if(d >= day) break;
    Ts now = o_.clock();
    J rec{{"type", kDaySeal}, {"epoch", now}, {"time", cal::et_iso(now)}, {"core", ""}, {"actor", kSystem}};
    std::string w;
    if(!append(d, rec, &w)) {
      ok = false;
      if(why && why->empty()) *why = w;
    }
  }
  return ok;
}

void JsonlChainSink::tick(Ts now) noexcept {
  try {
    std::lock_guard<std::mutex> l(mu_);
    std::string day = cal::iso(cal::to_et(now).date);
    if(sealed_through_ == day) return;
    std::string why;
    if(seal_before(day, &why)) sealed_through_ = day;
    else fail(why, now);
  } catch(...) {
  }
}

void JsonlChainSink::emit(const AuditEvent &e) noexcept {
  Ts now = 0;
  try {
    std::lock_guard<std::mutex> l(mu_);
    now = o_.clock();
    std::string day = cal::iso(cal::to_et(now).date);
    std::string why;
    if(sealed_through_ != day) {   // the first record of a new day: the day before is sealed first
      if(!seal_before(day, &why)) {
        fail(why, now);
        return;
      }
      sealed_through_ = day;
    }
    Ts epoch = e.epoch ? e.epoch : now;   // an event handed straight to the sink (not through audit::emit)
    J rec{{"type", e.type},   {"epoch", epoch},
          {"time", e.time.empty() ? cal::et_iso(epoch) : e.time},
          {"core", e.core},   {"actor", e.actor.empty() ? std::string(kSystem) : e.actor},
          {"payload", e.payload.is_object() ? e.payload : J{{"value", e.payload}}}};
    if(!append(day, rec, &why)) {
      fail(why, now);
      return;
    }
    alerted_ = false;
    if(e.type == kStopFailed && alerts_) {   // a position found without its protective stop: the owner hears of it
      const J &p = rec["payload"];
      alerts_->raise("stop_failed:" + e.core + ":" + p.value("symbol", ""), "error",
                     e.core + ": " + p.value("symbol", "") + ": the protective stop was refused (" + p.value("why", "") +
                         "): the position was " + p.value("action", std::string("closed at the market")),
                     epoch);
    }
  } catch(const std::exception &x) {
    try {
      fail(std::string("exception: ") + x.what(), now);
    } catch(...) {
    }
  } catch(...) {
  }
}

// ---------------- verify ----------------

std::string VerifyResult::text() const {
  if(ok) return "OK: " + std::to_string(days) + " day(s), " + std::to_string(records) + " record(s)";
  return "BROKEN " + file + ":" + std::to_string(line) + ": " + why;
}

// One day file: every line chained from `prev` (the previous day's last hash); prev returns this day's last hash.
// sealed_required: a later day exists, so this one must end with its seal.
static bool check_file(const std::string &dir, const std::string &day, std::string &prev, bool sealed_required, VerifyResult &r) {
  std::string name = day + ".jsonl";
  auto broken = [&](int line, const std::string &why) {
    r.ok = false;
    r.file = name;
    r.line = line;
    r.why = why;
    return false;
  };
  std::string text;
  if(!read_text(day_path(dir, day), text)) return broken(0, "cannot read the file");
  r.days++;
  size_t pos = 0;
  int n = 0;
  bool sealed = false;
  while(pos < text.size()) {
    size_t nl = text.find('\n', pos);
    n++;
    if(nl == std::string::npos) return broken(n, "torn line (no newline at the end of the file)");
    std::string line = text.substr(pos, nl - pos);
    pos = nl + 1;
    std::string canon, h;
    if(!split_line(line, canon, h)) return broken(n, "not a chained record (no hash field at the end)");
    if(sha256_hex(canon) != h) return broken(n, "the hash does not match the line (the line was edited)");
    J j = J::parse(canon, nullptr, false);
    if(!j.is_object()) return broken(n, "not a JSON record");
    if(sealed) return broken(n, "a record after the day's seal");
    long long seq = j.contains("seq") && j["seq"].is_number_integer() ? j["seq"].get<long long>() : -1;
    if(seq != n) return broken(n, "seq " + std::to_string(seq) + " where " + std::to_string(n) + " belongs (a line was deleted, added or moved)");
    std::string p = j.contains("prev") && j["prev"].is_string() ? j["prev"].get<std::string>() : "";
    if(p != prev)
      return broken(n, n == 1 ? "the first record does not chain to the last record of the day before"
                              : "prev does not match the hash of the line before (a line was deleted, added or moved)");
    if(j.value("day", "") != day) return broken(n, "the record's day is not the file's day");
    std::string type = j.value("type", "");
    if(type == kDaySeal) {
      J pl = j.value("payload", J::object());
      if(pl.value("records", -1LL) != n - 1 || pl.value("last_hash", "") != prev) return broken(n, "the seal does not match the records before it");
      sealed = true;
    } else if(!known_type(type)) {
      return broken(n, "unknown event type '" + type + "'");
    } else {
      r.records++;
    }
    prev = h;
  }
  if(sealed_required && n > 0 && !sealed) return broken(n, "the day is not sealed though a later day has records");
  return true;
}

// The last hash of a day file whose own last line is intact (the link the next day must chain to)
static bool day_end_hash(const std::string &dir, const std::string &day, std::string &hash, VerifyResult &r) {
  std::string text;
  if(!read_text(day_path(dir, day), text)) {
    r = VerifyResult{false, 0, 0, day + ".jsonl", 0, "cannot read the file"};
    return false;
  }
  std::string line = last_line(text), canon, h;
  if(line.empty()) return true;   // empty: the link passes through it
  if(!split_line(line, canon, h) || sha256_hex(canon) != h) {
    int lines = static_cast<int>(std::count(text.begin(), text.end(), '\n'));
    r = VerifyResult{false, 0, 0, day + ".jsonl", lines, "the last record (the link to the next day) was edited"};
    return false;
  }
  hash = h;
  return true;
}

VerifyResult verify_all(const std::string &dir) {
  VerifyResult r;
  std::vector<std::string> days = audit_days(dir);
  std::string prev = kGenesis;
  for(size_t i = 0; i < days.size(); i++)
    if(!check_file(dir, days[i], prev, i + 1 < days.size(), r)) return r;
  return r;
}

VerifyResult verify_day(const std::string &dir, const std::string &day) {
  VerifyResult r;
  std::vector<std::string> days = audit_days(dir);
  auto it = std::find(days.begin(), days.end(), day);
  if(it == days.end()) return VerifyResult{false, 0, 0, day + ".jsonl", 0, "no audit file for this day"};
  std::string prev = kGenesis;
  for(auto b = days.begin(); b != it; ++b)   // the newest earlier day with a record gives the link
    if(!day_end_hash(dir, *b, prev, r)) return r;
  check_file(dir, day, prev, it + 1 != days.end(), r);
  return r;
}

}  // namespace osa::audit
