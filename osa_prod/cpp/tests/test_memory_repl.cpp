// SPDX-License-Identifier: GPL-3.0-or-later
// memory_repl (A26, prepared and disabled): replication of a memory database between two local folders standing for
// the primary and the backup node: send, apply, the read-only backup, near-real-time sends of new records, a
// gap / an interrupted send / a restart that resume from the backup's own last seq, the match check, and promote
// with its backup-first step. Nothing here touches a network: the far side is a folder or a local command.
#include <filesystem>

#include "memory_repl.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

namespace {

std::string body_of(int i) { return "{\"n\":" + std::to_string(i) + "}"; }
std::string key_of(int i) { return "core|2026-12-11|S" + std::to_string(i) + "|" + std::to_string(2000 + i); }

void add(RecordDb &db, int from, int to) {
  for(int i = from; i <= to; i++) CHECK(db.put(key_of(i), body_of(i)) == RecordDb::Put::Added);
}

bool same(const RecordDb &a, const RecordDb &b) {
  std::vector<DbRecord> x, y;
  if(!a.read_all(x) || !b.read_all(y) || x.size() != y.size()) return false;
  for(size_t i = 0; i < x.size(); i++)
    if(x[i].seq != y[i].seq || x[i].key != y[i].key || x[i].body != y[i].body) return false;
  return true;
}

MatchResult match(const RecordDb &p, const RecordDb &b, uint64_t max_lag = 100) {
  DbState ps, bs;
  p.state(ps);
  b.state(bs);
  std::string key_at;
  if(bs.last_seq && bs.last_seq <= ps.last_seq) {
    std::vector<DbRecord> one;
    if(p.read_after(bs.last_seq - 1, 1, one) && !one.empty()) key_at = one[0].key;
  }
  return repl_match("trades", ps, bs, key_at, max_lag);
}

}  // namespace

TEST(send_apply_and_match) {
  std::string base = osa_test::scratch("repl_send");
  RecordDb p(base + "/primary/memory/trades.oodb");
  add(p, 1, 50);
  DirTarget t(base + "/backup/memory");
  SendResult r = repl_send(p, t, 7);   // small batches: 8 round trips
  CHECK(r.ok);
  CHECK_EQ(r.sent, static_cast<uint64_t>(50));
  CHECK_EQ(r.backup_before, static_cast<uint64_t>(0));
  CHECK_EQ(r.backup_after, static_cast<uint64_t>(50));
  RecordDb b(base + "/backup/memory/trades.oodb");
  CHECK(same(p, b));
  DbState bs;
  CHECK(b.state(bs));
  CHECK(bs.role == "backup");
  CHECK(b.check().ok);
  MatchResult m = match(p, b);
  CHECK_EQ(m.level, 0);
  CHECK(m.line.rfind("OK", 0) == 0);
  // nothing new: a send sends nothing
  SendResult again = repl_send(p, t);
  CHECK(again.ok && again.sent == 0);
}

// each committed record goes at the next send
TEST(new_records_go_at_the_next_send) {
  std::string base = osa_test::scratch("repl_nrt");
  RecordDb p(base + "/p/trades.oodb");
  DirTarget t(base + "/b");
  RecordDb b(base + "/b/trades.oodb");
  for(int i = 1; i <= 5; i++) {
    add(p, i, i);
    SendResult r = repl_send(p, t);
    CHECK(r.ok && r.sent == 1 && r.backup_after == static_cast<uint64_t>(i));
    CHECK_EQ(match(p, b).level, 0);
  }
}

TEST(backup_is_read_only_until_promote) {
  std::string base = osa_test::scratch("repl_ro");
  RecordDb p(base + "/p/trades.oodb");
  add(p, 1, 10);
  DirTarget t(base + "/b");
  CHECK(repl_send(p, t).ok);
  RecordDb b(base + "/b/trades.oodb");
  std::string why;
  CHECK(b.put("a local write", "x", &why) == RecordDb::Put::Failed);
  CHECK(why.find("read-only") != std::string::npos);
  // a backup never sends
  DirTarget back(base + "/p");
  SendResult r = repl_send(b, back);
  CHECK(!r.ok && r.error.find("backup copy") != std::string::npos);
}

// an interrupted send (half the records applied), a batch with a gap, and a restarted sender: every send starts at
// the backup's own last seq, so the copy ends equal with no record twice and none missing
TEST(gap_and_restart_resume) {
  std::string base = osa_test::scratch("repl_gap");
  RecordDb p(base + "/p/trades.oodb");
  add(p, 1, 40);
  RecordDb b(base + "/b/trades.oodb");
  std::vector<DbRecord> all;
  CHECK(p.read_all(all));
  // the first 12 arrived before the link dropped
  std::string text, why;
  CHECK(make_batch("trades", 40, std::vector<DbRecord>(all.begin(), all.begin() + 12), text));
  CHECK(apply_batch(b, "trades", text, &why));
  // a batch that starts past the backup's end is refused whole (nothing applied)
  CHECK(make_batch("trades", 40, std::vector<DbRecord>(all.begin() + 20, all.begin() + 25), text));
  CHECK(!apply_batch(b, "trades", text, &why));
  CHECK(why.find("gap") != std::string::npos);
  DbState bs;
  CHECK(b.state(bs) && bs.last_seq == 12);
  // a batch cut short in the middle of a line is refused
  CHECK(make_batch("trades", 40, std::vector<DbRecord>(all.begin() + 12, all.begin() + 15), text));
  CHECK(!apply_batch(b, "trades", text.substr(0, text.size() - 5), &why));
  CHECK(why.find("cut short") != std::string::npos);
  // a record changed on the way fails its check
  std::string bad = text;
  size_t at = bad.find("\\\"n\\\":14");
  CHECK(at != std::string::npos);
  if(at != std::string::npos) {
    bad.replace(at, 8, "\\\"n\\\":99");
    CHECK(!apply_batch(b, "trades", bad, &why));
    CHECK(why.find("check") != std::string::npos);
  }
  // a restarted sender resumes at 13
  DirTarget t(base + "/b");
  MatchResult m = match(p, b);
  CHECK_EQ(m.level, 1);   // behind on the same history: WARN
  CHECK(m.line.find("28 records behind") != std::string::npos);
  CHECK_EQ(match(p, b, 10).level, 2);   // more than max_lag behind: FAIL
  SendResult r = repl_send(p, t, 5);
  CHECK(r.ok && r.backup_before == 12 && r.sent == 28);
  CHECK(same(p, b));
  CHECK_EQ(match(p, b).level, 0);
  // a resend of records the backup holds is a no-op
  CHECK(make_batch("trades", 40, std::vector<DbRecord>(all.begin(), all.begin() + 40), text));
  CHECK(apply_batch(b, "trades", text, &why));
  CHECK(same(p, b));
}

// another history (the backup holds a different record at a seq) and a backup ahead: refused and FAIL in the check
TEST(other_history_is_refused) {
  std::string base = osa_test::scratch("repl_hist");
  RecordDb p(base + "/p/trades.oodb");
  add(p, 1, 10);
  RecordDb b(base + "/b/trades.oodb");
  std::vector<DbRecord> other{{1, "some other key", "{}"}};
  CHECK(b.apply(other));
  DirTarget t(base + "/b");
  SendResult r = repl_send(p, t);
  CHECK(!r.ok && r.error.find("another history") != std::string::npos);
  CHECK_EQ(match(p, b).level, 2);
  // a backup ahead of its primary
  std::string base2 = osa_test::scratch("repl_ahead");
  RecordDb p2(base2 + "/p/trades.oodb");
  add(p2, 1, 3);
  DirTarget t2(base2 + "/b");
  CHECK(repl_send(p2, t2).ok);
  RecordDb b2(base2 + "/b/trades.oodb");
  std::vector<DbRecord> extra{{4, key_of(4), body_of(4)}};
  CHECK(b2.apply(extra));
  SendResult r2 = repl_send(p2, t2);
  CHECK(!r2.ok && r2.error.find("ahead") != std::string::npos);
  CHECK_EQ(match(p2, b2).level, 2);
}

// promote on takeover: the backup copy first (checked), then role primary; the new primary takes writes; the old
// primary can no longer send to it (two primaries)
TEST(promote_backs_up_first) {
  std::string base = osa_test::scratch("repl_promote");
  RecordDb p(base + "/p/trades.oodb");
  add(p, 1, 20);
  DirTarget t(base + "/b");
  CHECK(repl_send(p, t).ok);
  RecordDb b(base + "/b/trades.oodb");
  std::string rep;
  CHECK(repl_promote(b, base + "/b_backup/promote-1", false, rep));   // dry run
  CHECK(rep.rfind("WOULD", 0) == 0);
  DbState bs;
  CHECK(b.state(bs) && bs.role == "backup");
  CHECK(!fs::exists(base + "/b_backup/promote-1"));
  CHECK(repl_promote(b, base + "/b_backup/promote-1", true, rep));
  CHECK(rep.rfind("DONE", 0) == 0);
  RecordDb copy(base + "/b_backup/promote-1/trades.oodb");
  CHECK(copy.check().ok);
  CHECK(same(b, copy));
  DbState cs;
  CHECK(copy.state(cs) && cs.role == "backup");   // the copy is the database as it was before the promote
  CHECK(b.state(bs) && bs.role == "primary");
  CHECK(b.put(key_of(21), body_of(21)) == RecordDb::Put::Added);
  SendResult r = repl_send(p, t);
  CHECK(!r.ok && r.error.find("two primaries") != std::string::npos);
  // a second promote leaves it
  CHECK(repl_promote(b, base + "/b_backup/promote-2", true, rep));
  CHECK(rep.rfind("skip", 0) == 0);
  // a failed backup copy changes nothing: the destination already holds a database
  RecordDb b2(base + "/c/trades.oodb");
  std::vector<DbRecord> one{{1, key_of(1), body_of(1)}};
  CHECK(b2.apply(one));
  CHECK(!repl_promote(b2, base + "/b_backup/promote-1", true, rep));
  CHECK(rep.find("nothing changed") != std::string::npos);
  DbState s2;
  CHECK(b2.state(s2) && s2.role == "backup");
}

TEST(run_command_pipes_and_times_out) {
  std::string out, err;
  CHECK_EQ(run_command({"cat"}, "hello\n", out, 10, &err), 0);
  CHECK(out == "hello\n");
  CHECK_EQ(run_command({"sh", "-c", "exit 3"}, "", out, 10, &err), 3);
  CHECK_EQ(run_command({"sleep", "5"}, "", out, 1, &err), -2);
  CHECK(err.find("timed out") != std::string::npos);
  CHECK_EQ(run_command({"/no/such/program"}, "x", out, 5, &err), 127);
}

TEST(db_names_are_checked) {
  CHECK(valid_db_name("trades"));
  CHECK(valid_db_name("ai_trader-1"));
  CHECK(!valid_db_name("../etc"));
  CHECK(!valid_db_name("a/b"));
  CHECK(!valid_db_name(""));
  DirTarget t("/nonexistent");
  DbState st;
  std::string why;
  CHECK(!t.status("../x", st, &why));
}

TEST_MAIN()
