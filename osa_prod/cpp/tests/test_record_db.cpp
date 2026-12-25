// SPDX-License-Identifier: GPL-3.0-or-later
// record_db: the OODB store (DataReel POD + journal) under trade_memory: puts and reads, one writer, readers beside a
// forked writer, damage found by the reader (an index that goes backwards, a truncated data file, a bad CRC), check,
// repair (rebuilt from the records, the old files moved aside, never deleted), backup copies, and the backup role.
// Every damage test works on a COPY of a good database.
#include <sys/wait.h>
#include <unistd.h>

#include <filesystem>
#include <fstream>
#include <iterator>

#include "record_db.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

namespace {

std::string body_of(int i) { return "{\"n\":" + std::to_string(i) + ",\"text\":\"record " + std::to_string(i) + "\"}"; }
std::string key_of(int i) { return "core|2026-12-10|SYM" + std::to_string(i) + "|" + std::to_string(1000 + i); }

void fill(RecordDb &db, int n) {
  for(int i = 1; i <= n; i++) CHECK(db.put(key_of(i), body_of(i)) == RecordDb::Put::Added);
}

std::string read_file(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  return std::string(std::istreambuf_iterator<char>(f), std::istreambuf_iterator<char>());
}
void write_file(const std::string &p, const std::string &s) { std::ofstream(p, std::ios::binary | std::ios::trunc) << s; }

void copy_db(const std::string &from, const std::string &to) {
  fs::create_directories(to);
  for(const char *n : {"records.gxd", "by_seq.btx", "by_key.btx"}) fs::copy_file(fs::path(from) / n, fs::path(to) / n);
}

// the by_seq key of seq as stored: 8 bytes big endian, then 8 zero bytes
std::string seq_key(uint64_t seq) {
  std::string k(16, '\0');
  for(int i = 0; i < 8; i++) k[i] = static_cast<char>(seq >> (56 - 8 * i));
  return k;
}

}  // namespace

TEST(put_read_get_state) {
  std::string dir = osa_test::scratch("rdb_basic") + "/trades.oodb";
  RecordDb db(dir);
  DbState st;
  CHECK(db.state(st));
  CHECK(!st.exists);
  std::vector<DbRecord> all;
  CHECK(db.read_all(all));   // no database: empty, not an error
  CHECK(all.empty());
  fill(db, 25);
  CHECK(db.put(key_of(3), "something else") == RecordDb::Put::Exists);   // a stored key: nothing written
  CHECK(db.read_all(all));
  CHECK_EQ(all.size(), static_cast<size_t>(25));
  for(size_t i = 0; i < all.size(); i++) {
    CHECK_EQ(all[i].seq, static_cast<uint64_t>(i + 1));
    CHECK(all[i].key == key_of(static_cast<int>(i + 1)));
    CHECK(all[i].body == body_of(static_cast<int>(i + 1)));
  }
  std::vector<DbRecord> tail;
  CHECK(db.read_after(20, 3, tail));
  CHECK_EQ(tail.size(), static_cast<size_t>(3));
  CHECK_EQ(tail[0].seq, static_cast<uint64_t>(21));
  tail.clear();
  CHECK(db.read_after(25, 0, tail));
  CHECK(tail.empty());
  DbRecord r;
  CHECK_EQ(db.get(key_of(7), r), 1);
  CHECK(r.body == body_of(7) && r.seq == 7);
  CHECK_EQ(db.get("no such key", r), 0);
  CHECK(db.state(st));
  CHECK(st.exists && st.role == "primary" && st.count == 25 && st.last_seq == 25 && st.last_key == key_of(25));
  CHECK(!st.journal_pending);
  CHECK(db.check().ok);
  CHECK_EQ(db.name(), std::string("trades"));
  // the journal is emptied by every close: nothing pending after a put
  CHECK(!fs::exists(dir + "/records.jnl") || fs::file_size(dir + "/records.jnl") == 0);
}

TEST(one_writer_only) {
  std::string dir = osa_test::scratch("rdb_writer") + "/m.oodb";
  WriterClaim a, b;
  std::string why;
  CHECK(!writer_running(dir));
  CHECK(a.claim(dir));
  CHECK(writer_running(dir));
  CHECK(!b.claim(dir, &why));
  CHECK(why.find("writer.lock") != std::string::npos);
  // a child process cannot claim it either
  pid_t pid = fork();
  if(pid == 0) {
    WriterClaim c;
    _exit(c.claim(dir) ? 1 : 0);
  }
  int status = 0;
  waitpid(pid, &status, 0);
  CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0);
  RecordDb db(dir);
  fill(db, 3);
  std::string rep;
  CHECK(!db.repair("t1", false, rep));   // a repair is refused while the writer runs
  CHECK(rep.find("refused") != std::string::npos);
  a.release();
  CHECK(!writer_running(dir));
  CHECK(b.claim(dir));
}

// A forked writer puts 400 records while three forked readers and this process read: every read is whole (seq 1..n
// with no gap, every CRC good), never damage, and the counts only grow.
TEST(concurrent_reader_and_writer) {
  std::string dir = osa_test::scratch("rdb_conc") + "/m.oodb";
  RecordDb db(dir);
  fill(db, 1);   // the files exist before the readers start
  const int N = 400;
  pid_t writer = fork();
  if(writer == 0) {
    WriterClaim c;
    if(!c.claim(dir)) _exit(3);
    RecordDb w(dir);
    for(int i = 2; i <= N; i++)
      if(w.put(key_of(i), body_of(i)) != RecordDb::Put::Added) _exit(2);
    _exit(0);
  }
  auto reader = [&]() -> int {
    RecordDb r(dir);
    size_t last = 0;
    for(int round = 0; round < 150; round++) {
      std::vector<DbRecord> all;
      std::string why;
      if(!r.read_all(all, &why)) return 1;
      if(all.size() < last) return 2;
      for(size_t i = 0; i < all.size(); i++)
        if(all[i].seq != i + 1 || all[i].body != body_of(static_cast<int>(i + 1))) return 3;
      last = all.size();
    }
    return 0;
  };
  std::vector<pid_t> readers;
  for(int k = 0; k < 3; k++) {
    pid_t p = fork();
    if(p == 0) _exit(reader());
    readers.push_back(p);
  }
  CHECK_EQ(reader(), 0);
  int status = 0;
  for(pid_t p : readers) {
    waitpid(p, &status, 0);
    CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0);
  }
  waitpid(writer, &status, 0);
  CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0);
  std::vector<DbRecord> all;
  CHECK(db.read_all(all));
  CHECK_EQ(all.size(), static_cast<size_t>(N));
  CHECK(db.check().ok);
}

// A by_seq key changed in the file so the index goes backwards (5 -> 3): the reader stops there and says so.
TEST(reader_stops_when_the_index_goes_backwards) {
  std::string base = osa_test::scratch("rdb_back");
  RecordDb good(base + "/good.oodb");
  fill(good, 20);
  copy_db(base + "/good.oodb", base + "/bad.oodb");
  std::string ix = read_file(base + "/bad.oodb/by_seq.btx");
  size_t at = ix.find(seq_key(5));
  CHECK(at != std::string::npos);
  if(at == std::string::npos) return;
  ix.replace(at, 16, seq_key(3));
  write_file(base + "/bad.oodb/by_seq.btx", ix);
  RecordDb bad(base + "/bad.oodb");
  std::vector<DbRecord> all;
  std::string why;
  CHECK(!bad.read_all(all, &why));
  CHECK(why.find("damage") != std::string::npos);
  CHECK(why.find("backwards") != std::string::npos);
  CHECK_EQ(all.size(), static_cast<size_t>(4));   // it stopped at once: seqs 1-4 were read, nothing after
  DbCheck c = bad.check();
  CHECK(!c.ok);
  // the good database was never touched
  CHECK(good.read_all(all));
}

TEST(reader_stops_on_a_truncated_data_file) {
  std::string base = osa_test::scratch("rdb_trunc");
  RecordDb good(base + "/good.oodb");
  fill(good, 30);
  copy_db(base + "/good.oodb", base + "/bad.oodb");
  std::string gxd = base + "/bad.oodb/records.gxd";
  fs::resize_file(gxd, fs::file_size(gxd) * 2 / 3);
  RecordDb bad(base + "/bad.oodb");
  std::vector<DbRecord> all;
  std::string why;
  CHECK(!bad.read_all(all, &why));
  CHECK(why.find("damage") != std::string::npos);
  CHECK(all.size() < 30);
  CHECK(!bad.check().ok);
}

TEST(reader_stops_on_a_bad_crc) {
  std::string base = osa_test::scratch("rdb_crc");
  RecordDb good(base + "/good.oodb");
  fill(good, 10);
  copy_db(base + "/good.oodb", base + "/bad.oodb");
  std::string gxd = read_file(base + "/bad.oodb/records.gxd");
  size_t at = gxd.find("record 6\"");
  CHECK(at != std::string::npos);
  if(at == std::string::npos) return;
  gxd[at] = 'X';
  write_file(base + "/bad.oodb/records.gxd", gxd);
  RecordDb bad(base + "/bad.oodb");
  std::vector<DbRecord> all;
  std::string why;
  CHECK(!bad.read_all(all, &why));
  CHECK(why.find("CRC") != std::string::npos);
  CHECK_EQ(all.size(), static_cast<size_t>(5));
}

// repair: rebuilt from the records in the data file; the old files moved to old/<stamp>/ (kept); the result reads
// back the same records; a dry run changes nothing
TEST(repair_rebuilds_and_moves_the_old_files_aside) {
  std::string base = osa_test::scratch("rdb_repair");
  RecordDb good(base + "/good.oodb");
  fill(good, 20);
  copy_db(base + "/good.oodb", base + "/bad.oodb");
  std::string ix = read_file(base + "/bad.oodb/by_seq.btx");
  size_t at = ix.find(seq_key(5));
  CHECK(at != std::string::npos);
  if(at == std::string::npos) return;
  ix.replace(at, 16, seq_key(3));
  write_file(base + "/bad.oodb/by_seq.btx", ix);
  std::string damaged = read_file(base + "/bad.oodb/by_seq.btx");
  RecordDb bad(base + "/bad.oodb");
  std::string rep;
  CHECK(bad.repair("2026-12-14_120000", true, rep));   // dry run
  CHECK(rep.find("dry run") != std::string::npos);
  CHECK(!bad.check().ok);
  CHECK(bad.repair("2026-12-14_120000", false, rep));
  CHECK(rep.find("rebuilt 20 records") != std::string::npos);
  DbCheck c = bad.check();
  CHECK(c.ok);
  std::vector<DbRecord> a, b;
  CHECK(good.read_all(a));
  CHECK(bad.read_all(b));
  CHECK_EQ(a.size(), b.size());
  for(size_t i = 0; i < a.size() && i < b.size(); i++) CHECK(a[i].key == b[i].key && a[i].body == b[i].body && a[i].seq == b[i].seq);
  std::string old = base + "/bad.oodb/old/2026-12-14_120000";
  CHECK(fs::exists(old + "/records.gxd") && fs::exists(old + "/by_seq.btx") && fs::exists(old + "/by_key.btx"));
  CHECK(read_file(old + "/by_seq.btx") == damaged);   // kept as it was
  CHECK(!fs::exists(base + "/bad.oodb/repair-2026-12-14_120000"));
  // the same stamp again is refused (the old files are never overwritten)
  CHECK(!bad.repair("2026-12-14_120000", false, rep));
  // and puts go on after a repair
  CHECK(bad.put(key_of(21), body_of(21)) == RecordDb::Put::Added);
  CHECK(bad.check().ok);
}

// lost records (a truncated data file): repair keeps the good ones, numbered 1..n
TEST(repair_after_truncation_keeps_the_good_records) {
  std::string base = osa_test::scratch("rdb_repair_trunc");
  RecordDb good(base + "/good.oodb");
  fill(good, 30);
  copy_db(base + "/good.oodb", base + "/bad.oodb");
  std::string gxd = base + "/bad.oodb/records.gxd";
  fs::resize_file(gxd, fs::file_size(gxd) * 2 / 3);
  RecordDb bad(base + "/bad.oodb");
  std::string rep;
  CHECK(bad.repair("s1", false, rep));
  CHECK(bad.check().ok);
  std::vector<DbRecord> b;
  CHECK(bad.read_all(b));
  CHECK(b.size() > 10 && b.size() < 30);
  for(size_t i = 0; i < b.size(); i++) CHECK(b[i].body == body_of(static_cast<int>(i + 1)));
}

TEST(backup_copy_is_consistent) {
  std::string base = osa_test::scratch("rdb_backup");
  RecordDb db(base + "/m.oodb");
  fill(db, 12);
  std::string why;
  CHECK(db.backup_to(base + "/bk/2026-12-14/m.oodb", &why));
  CHECK(!db.backup_to(base + "/bk/2026-12-14/m.oodb", &why));   // never over a database
  RecordDb copy(base + "/bk/2026-12-14/m.oodb");
  CHECK(copy.check().ok);
  std::vector<DbRecord> a, b;
  CHECK(db.read_all(a) && copy.read_all(b));
  CHECK_EQ(a.size(), b.size());
}

// a backup copy is read-only: put() is refused until set_role("primary"); apply() refuses gaps and other histories
TEST(backup_role_is_read_only) {
  std::string base = osa_test::scratch("rdb_role");
  RecordDb bk(base + "/b.oodb");
  CHECK(bk.set_role("backup"));
  std::string why;
  CHECK(bk.put("k", "v", &why) == RecordDb::Put::Failed);
  CHECK(why.find("read-only") != std::string::npos);
  std::vector<DbRecord> recs;
  for(int i = 1; i <= 3; i++) recs.push_back({static_cast<uint64_t>(i), key_of(i), body_of(i)});
  CHECK(bk.apply(recs, &why));
  CHECK(bk.apply(recs, &why));   // a resend: no-op
  std::vector<DbRecord> gap{{5, key_of(5), body_of(5)}};
  CHECK(!bk.apply(gap, &why));
  CHECK(why.find("gap") != std::string::npos);
  std::vector<DbRecord> other{{2, key_of(2), "changed"}};
  CHECK(!bk.apply(other, &why));
  CHECK(why.find("differs") != std::string::npos);
  RecordDb pr(base + "/p.oodb");
  fill(pr, 1);
  CHECK(!pr.apply(recs, &why));   // a primary takes no replicated records
  CHECK(bk.set_role("primary"));
  CHECK(bk.put(key_of(4), body_of(4)) == RecordDb::Put::Added);
  std::vector<DbRecord> all;
  CHECK(bk.read_all(all));
  CHECK_EQ(all.size(), static_cast<size_t>(4));
}

TEST(backup_retention_keeps_30_days_and_month_ends) {
  // A30: today 2026-03-10, 30 days: on or after 2026-02-08 stays; before it only each month's last backup stays
  std::vector<std::string> days = {"2026-02-07", "2025-12-31", "2026-01-15", "2026-01-31", "2026-02-01", "2026-02-08",
                                   "2026-02-27", "2026-03-01", "2026-03-10", "2026-02-30", "promote-20261214", "2026-1-05",
                                   "2025-12-02", "2026-03-01"};
  BackupRetention r = backup_retention(days, "2026-03-10", 30);
  CHECK(r.recent == (std::vector<std::string>{"2026-02-08", "2026-02-27", "2026-03-01", "2026-03-10"}));   // 30 days old: kept
  CHECK(r.month_end == (std::vector<std::string>{"2025-12-31", "2026-01-31"}));   // across the year boundary too
  CHECK(r.drop == (std::vector<std::string>{"2025-12-02", "2026-01-15", "2026-02-01", "2026-02-07"}));   // 31 days old
  // the month boundary moves with the days: on 2026-04-01 February's last backup (02-27) is its month-end copy,
  // 03-01 is past 30 days but March's last backup is 03-10 (still recent)
  BackupRetention a = backup_retention(days, "2026-04-01", 30);
  CHECK(a.recent == (std::vector<std::string>{"2026-03-10"}));
  CHECK(a.month_end == (std::vector<std::string>{"2025-12-31", "2026-01-31", "2026-02-27"}));
  CHECK(a.drop == (std::vector<std::string>{"2025-12-02", "2026-01-15", "2026-02-01", "2026-02-07", "2026-02-08", "2026-03-01"}));
  // a month whose backups stopped early: its last one is its month-end copy
  BackupRetention b = backup_retention({"2026-05-03", "2026-05-11", "2026-07-20"}, "2026-08-31", 30);
  CHECK(b.month_end == (std::vector<std::string>{"2026-05-11", "2026-07-20"}));
  CHECK(b.drop == (std::vector<std::string>{"2026-05-03"}));
  // a bad today keeps everything (nothing is dropped)
  CHECK(backup_retention(days, "not a day", 30).drop.empty());
}

TEST_MAIN()
