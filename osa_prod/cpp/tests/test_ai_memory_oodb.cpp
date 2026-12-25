// SPDX-License-Identifier: GPL-3.0-or-later
// The AI memory's OODB backend (A60): every AiMemory call gives the same result on files and on the OODB for one
// scripted sequence (trades, note versions, refusals, rollback, reviews, staging, a read-only open), read_context
// byte for byte; the reader stops at damage and reports it; one writer per database; store.json chooses the backend
// (strict keys, an unknown backend -> files); the switch files -> oodb -> files keeps everything; and the database
// replicates record by record like trade_memory's (send / apply, gap refused, read-only backup, resume).
// Every test works in its own scratch data root.
#include <fstream>
#include <sstream>
#include <iterator>

#include "ai_memory.h"
#include "ai_memory_edit.h"
#include "memory_repl.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

namespace {

const std::string kCore = "ai_trader";

MemoryCaps caps_kb(int notes_kb = 2, int setups_kb = 1) {
  MemoryCaps c;
  c.max_notes_bytes = notes_kb * 1024L;
  c.max_setups_bytes = setups_kb * 1024L;
  return c;
}

Ts at(int y, int mo, int d, int h, int mi) {
  Ts t = 0;
  char b[40];
  std::snprintf(b, sizeof b, "%04d-%02d-%02dT%02d:%02d:00", y, mo, d, h, mi);
  cal::parse_time(b, t);
  return t;
}

TradeRecord trade(const std::string &core, const std::string &sym, int closed_min, double pnl, const std::string &setup) {
  TradeRecord r;
  r.core = core;
  r.model = "ai_trader";
  r.day = "2026-12-14";
  r.symbol = sym;
  r.setup = setup;
  r.entry_bucket = "am";
  r.price_band = "2_5";
  r.entered = at(2026, 12, 14, 10, 0);
  r.closed = at(2026, 12, 14, 10, closed_min);
  r.hold_min = closed_min;
  r.pnl = pnl;
  r.r_mult = pnl / 50.0;
  return r;
}

void write_store_json(const std::string &prod_root, const std::string &text) {
  fs::create_directories(ai_memory_folder(prod_root, kCore));
  std::ofstream(ai_memory_store_json(prod_root, kCore)) << text;
}

std::string read_file(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  return std::string(std::istreambuf_iterator<char>(f), std::istreambuf_iterator<char>());
}

std::string ok_why(bool ok, const std::string &why) { return std::string(ok ? "ok" : "refused") + " [" + (ok ? "" : why) + "]"; }

// The scripted sequence: every call and what it gave, one line each (the paths stay as they are: both runs use the
// same data root)
std::vector<std::string> script(const std::string &prod_root) {
  std::vector<std::string> log;
  auto L = [&](const std::string &what, const std::string &s) { log.push_back(what + ": " + s); };
  auto ctx = [&](AiMemory &m, int n) { return m.read_context(n).dump(1); };
  std::unique_ptr<AiMemory> m = open_ai_memory(prod_root, kCore, caps_kb());
  L("empty context", ctx(*m, 10));
  L("empty current", m->current_version());
  L("empty setups", m->setups().dump());
  std::string why, id;
  // (a) trades: idempotent by id, the core's own only
  L("trade 1", ok_why(m->add_trade(trade(kCore, "ABC", 5, 100, "vwap reclaim"), &why), why));
  L("trade 2", ok_why(m->add_trade(trade(kCore, "DEF", 9, -40.5, "gap and go"), &why), why));
  L("trade 1 again", ok_why(m->add_trade(trade(kCore, "ABC", 5, 100, "vwap reclaim"), &why), why));
  L("trade other core", ok_why(m->add_trade(trade("someone_else", "XYZ", 7, 10, ""), &why), why));
  L("trade 3", ok_why(m->add_trade(trade(kCore, "GHI", 20, 12.25, ""), &why), why));
  // (b) + (c): versions, the refusals keep the current one
  Ts t1 = at(2026, 12, 14, 17, 0);
  L("v1", ok_why(m->write_notes_version("2026-12-14", "# lessons\n- one\n", R"({"use": ["vwap reclaim"]})", "review", t1, id, &why), why) + " " + id);
  L("osa", ok_why(m->write_notes_version("2026-12-14", "# lessons\n- one\n- two\n", "", "manual", t1 + 60, id, &why), why) + " " + id);
  L("over cap", ok_why(m->write_notes_version("2026-12-14", std::string(3000, 'x'), "", "review", t1, id, &why), why));
  L("empty", ok_why(m->write_notes_version("2026-12-14", " \n", "", "review", t1, id, &why), why));
  L("bad json", ok_why(m->write_notes_version("2026-12-14", "n\n", "{nope", "review", t1, id, &why), why));
  L("not a list", ok_why(m->write_notes_version("2026-12-14", "n\n", "42", "review", t1, id, &why), why));
  L("setups over cap", ok_why(m->write_notes_version("2026-12-14", "n\n", "[\"" + std::string(1100, 'y') + "\"]", "review", t1, id, &why), why));
  L("bad day", ok_why(m->write_notes_version("2026-13-40", "n\n", "", "review", t1, id, &why), why));
  L("not utf8", ok_why(m->write_notes_version("2026-12-14", "bad \xff\xfe bytes\n", "", "review", t1, id, &why), why));
  L("v3 null setups", ok_why(m->write_notes_version("2026-12-15", "# day two\n", "null", "review", at(2026, 12, 15, 17, 0), id, &why), why) + " " + id);
  L("v4 list", ok_why(m->write_notes_version("2026-12-15", "# day two b\n", "[1, 2]", "review", at(2026, 12, 15, 17, 5), id, &why), why) + " " + id);
  L("current", m->current_version());
  L("notes", m->notes());
  L("setups", m->setups().dump());
  // rollback: an old version saved again as the newest; an unknown one refused
  L("rollback v1", ok_why(m->rollback("2026-12-14_1", at(2026, 12, 15, 18, 0), &why), why));
  L("rollback unknown", ok_why(m->rollback("2026-01-01_9", at(2026, 12, 15, 18, 0), &why), why));
  L("current after rollback", m->current_version());
  L("setups after rollback", m->setups().dump());
  for(const MemoryVersion &v : m->versions()) {
    std::string n, s;
    bool ok = m->read_version(v.id, n, s);
    L("version " + v.id, v.to_json().dump() + " " + (ok ? "read" : "missing") + " " + J(n).dump() + " " + J(s).dump());
  }
  std::string n0, s0;
  L("read unknown version", m->read_version("2020-01-01_1", n0, s0) ? "read" : "missing");
  // the review log
  L("review 1", m->log_review(J{{"day", "2026-12-14"}, {"result", "saved"}, {"cost_usd", 0.25}, {"through", 1765000000}}) ? "ok" : "no");
  L("review 2", m->log_review(J{{"day", "2026-12-15"}, {"result", "unchanged"}, {"cost_usd", 0.0}}) ? "ok" : "no");
  J rv = J::array();
  for(const J &r : m->reviews()) rv.push_back(r);
  L("reviews", rv.dump());
  // staging
  std::string st = m->stage(&why);
  L("stage", st + " " + read_file(st + "/notes.md") + "|" + read_file(st + "/setups.json"));
  std::ofstream(st + "/notes.md") << "# edited by the review\n";
  std::ofstream(st + "/setups.json") << "{\"avoid\": [\"sub 2 dollar\"]}\n";
  std::string sn, ss;
  L("read_stage", ok_why(m->read_stage(sn, ss, &why), why) + " " + sn + "|" + ss);
  L("v5 from stage", ok_why(m->write_notes_version("2026-12-15", sn, ss, "review", at(2026, 12, 15, 18, 30), id, &why), why) + " " + id);
  L("caps", std::to_string(m->caps().max_notes_bytes) + " " + std::to_string(m->caps().max_setups_bytes));
  L("folder", m->folder());
  L("trades", std::to_string(m->trades().size()));
  L("context 1", ctx(*m, 1));
  L("context 10", ctx(*m, 10));
  // a read-only open (another core's shared notes): the same reads, every write refused
  std::unique_ptr<AiMemory> ro = open_ai_memory(prod_root, kCore, caps_kb(), true);
  L("ro context", ctx(*ro, 0));
  L("ro trade", ok_why(ro->add_trade(trade(kCore, "JKL", 30, 1, ""), &why), why));
  L("ro version", ok_why(ro->write_notes_version("2026-12-16", "x\n", "", "review", at(2026, 12, 16, 17, 0), id, &why), why));
  L("ro rollback", ok_why(ro->rollback("2026-12-14_1", at(2026, 12, 16, 17, 0), &why), why));
  L("ro review", ro->log_review(J{{"day", "x"}}) ? "ok" : "no");
  why.clear();
  L("ro stage", ro->stage(&why) + " [" + why + "]");
  L("final context", ctx(*m, 10));
  return log;
}

}  // namespace

TEST(every_call_is_the_same_on_files_and_oodb) {
  std::string prod_root = osa_test::scratch("aio_same");
  std::vector<std::string> files = script(prod_root);
  CHECK(dynamic_cast<FilesAiMemory *>(open_ai_memory(prod_root, kCore, caps_kb(), true).get()) != nullptr);
  std::string files_ctx = open_ai_memory(prod_root, kCore, caps_kb(), true)->read_context(10).dump();
  // the same data root again, on the OODB
  fs::remove_all(prod_root);
  write_store_json(prod_root, R"({"backend": "oodb", "description": "test"})");
  std::vector<std::string> oodb = script(prod_root);
  auto m = open_ai_memory(prod_root, kCore, caps_kb(), true);
  CHECK(dynamic_cast<OodbAiMemory *>(m.get()) != nullptr);
  CHECK(fs::exists(ai_memory_db_path(prod_root, kCore) + "/records.gxd"));
  CHECK_EQ(files.size(), oodb.size());
  for(size_t i = 0; i < files.size() && i < oodb.size(); i++) {
    if(files[i] != oodb[i]) std::cout << "  files: " << files[i] << "\n  oodb:  " << oodb[i] << "\n";
    CHECK(files[i] == oodb[i]);
  }
  // read_context byte for byte, and the read view holds what the files backend holds for the AI to read
  CHECK(m->read_context(10).dump() == files_ctx);
  J c = m->read_context(10);
  for(const char *k : {"notes", "setups", "trades", "versions"}) CHECK(fs::exists(c["files"][k].get<std::string>()));
  CHECK(read_file(c["files"]["notes"].get<std::string>()) == m->notes());
  // the database holds no file of the files backend's history
  CHECK(!fs::exists(ai_memory_folder(prod_root, kCore) + "/notes"));
  CHECK(!fs::exists(ai_memory_folder(prod_root, kCore) + "/reviews.jsonl"));
  // the script's sanity: the refusals are refusals
  bool saw = false;
  for(const std::string &l : oodb) saw = saw || l.rfind("over cap: refused [notes are 3000 bytes", 0) == 0;
  CHECK(saw);
}

// 12/23: a record stored before the entry-time id (its key has the close time) still reads, a second close of it is
// not a new trade, and a restart's replay of the core is written only if it stands
TEST(oodb_trades_old_ids_read_and_replays_are_held) {
  std::string prod_root = osa_test::scratch("aio_replay_hold");
  write_store_json(prod_root, R"({"backend": "oodb"})");
  TradeRecord old = trade(kCore, "CLRO", 37, 39, "");
  {
    std::unique_ptr<AiMemory> m = open_ai_memory(prod_root, kCore, caps_kb());
    CHECK(m->trades().empty());
  }
  CHECK(RecordDb(ai_memory_db_path(prod_root, kCore)).put("trade|" + old.legacy_id(), old.to_json().dump()) == RecordDb::Put::Added);
  std::unique_ptr<AiMemory> m = open_ai_memory(prod_root, kCore, caps_kb());
  auto *o = dynamic_cast<OodbAiMemory *>(m.get());
  CHECK(o != nullptr);
  CHECK(o->error().empty());
  CHECK_EQ(m->trades().size(), static_cast<size_t>(1));
  TradeRecord again = trade(kCore, "CLRO", 47, -40, "");   // the same entry, another close
  std::string why;
  CHECK(m->add_trade(again, &why));
  CHECK_EQ(m->trades().size(), static_cast<size_t>(1));
  DbState st;
  CHECK(RecordDb(ai_memory_db_path(prod_root, kCore)).state(st) && st.count == 1);
  // a replay that is dropped leaves the database as it was; one that stands is written
  TradeRecord nthi = trade(kCore, "NTHI", 50, -209.1, "");
  hold_replay_records(kCore);
  CHECK(m->add_trade(nthi, &why));
  CHECK_EQ(m->trades().size(), static_cast<size_t>(2));   // the replay sees its own trade
  CHECK(RecordDb(ai_memory_db_path(prod_root, kCore)).state(st) && st.count == 1);
  drop_replay_records(kCore);
  CHECK_EQ(m->trades().size(), static_cast<size_t>(1));
  CHECK(RecordDb(ai_memory_db_path(prod_root, kCore)).state(st) && st.count == 1);
  hold_replay_records(kCore);
  CHECK(m->add_trade(nthi, &why));
  commit_replay_records(kCore);
  CHECK(RecordDb(ai_memory_db_path(prod_root, kCore)).state(st) && st.count == 2);
  CHECK_EQ(m->trades().size(), static_cast<size_t>(2));
}

TEST(store_json_chooses_the_backend_strictly) {
  std::string prod_root = osa_test::scratch("aio_store");
  AiMemoryBackend b;
  std::string why;
  CHECK(load_ai_memory_backend(prod_root, kCore, b, &why) && b == AiMemoryBackend::Files);   // no file: files
  write_store_json(prod_root, R"({"backend": "oodb"})");
  CHECK(load_ai_memory_backend(prod_root, kCore, b, &why) && b == AiMemoryBackend::Oodb);
  write_store_json(prod_root, R"({"backend": "sqlite"})");
  CHECK(!load_ai_memory_backend(prod_root, kCore, b, &why) && b == AiMemoryBackend::Files);
  CHECK(why.find("\"backend\" must be") != std::string::npos);
  write_store_json(prod_root, R"({"backend": "oodb", "extra": 1})");
  CHECK(!load_ai_memory_backend(prod_root, kCore, b, &why) && b == AiMemoryBackend::Files);
  CHECK(why.find("unknown key \"extra\"") != std::string::npos);
  write_store_json(prod_root, "not json");
  CHECK(!load_ai_memory_backend(prod_root, kCore, b, &why) && b == AiMemoryBackend::Files);
  std::vector<std::string> notes;
  auto m = open_ai_memory(prod_root, kCore, caps_kb(), false, &notes);
  CHECK(dynamic_cast<FilesAiMemory *>(m.get()) != nullptr);   // a refused store.json -> files, said
  CHECK(!notes.empty() && notes[0].find("stays on files") != std::string::npos);
  // files data not in the database: an oodb store.json is not followed (never a view over data it does not hold)
  std::string id;
  CHECK(m->write_notes_version("2026-12-14", "kept\n", "", "manual", at(2026, 12, 14, 17, 0), id, &why));
  write_store_json(prod_root, R"({"backend": "oodb"})");
  notes.clear();
  auto m2 = open_ai_memory(prod_root, kCore, caps_kb(), false, &notes);
  CHECK(dynamic_cast<FilesAiMemory *>(m2.get()) != nullptr);
  CHECK(m2->notes() == "kept\n");
  CHECK(!notes.empty() && notes[0].find("ai-migrate") != std::string::npos);
  CHECK(!fs::exists(ai_memory_db_path(prod_root, kCore)));
}

TEST(the_reader_stops_at_damage_and_says_so) {
  std::string prod_root = osa_test::scratch("aio_damage");
  write_store_json(prod_root, R"({"backend": "oodb"})");
  std::string why, id;
  {
    auto m = open_ai_memory(prod_root, kCore, caps_kb());
    CHECK(m->add_trade(trade(kCore, "ABC", 5, 100, "vwap reclaim"), &why));
    CHECK(m->write_notes_version("2026-12-14", "# marker-of-version-one\n", "", "review", at(2026, 12, 14, 17, 0), id, &why));
    CHECK(m->write_notes_version("2026-12-14", "# two\n", "", "review", at(2026, 12, 14, 17, 5), id, &why));
  }
  std::string db = ai_memory_db_path(prod_root, kCore), gxd = read_file(db + "/records.gxd");
  size_t pos = gxd.find("marker-of-version-one");
  CHECK(pos != std::string::npos);
  if(pos == std::string::npos) return;
  gxd[pos] = 'X';
  std::ofstream(db + "/records.gxd", std::ios::binary | std::ios::trunc) << gxd;
  std::vector<std::string> notes;
  auto m = open_ai_memory(prod_root, kCore, caps_kb(), false, &notes);
  auto *o = dynamic_cast<OodbAiMemory *>(m.get());
  CHECK(o != nullptr);
  if(!o) return;
  CHECK(o->error().find("damage") != std::string::npos);
  bool noted = false;
  for(const std::string &n : notes) noted = noted || n.find("damage") != std::string::npos;
  CHECK(noted);
  // nothing partial: the damaged store reads as empty (never the first half), and refuses writes until repaired
  CHECK(m->trades().empty());
  CHECK(m->notes().empty() && m->current_version().empty() && m->versions().empty());
  CHECK(!m->write_notes_version("2026-12-15", "x\n", "", "review", at(2026, 12, 15, 17, 0), id, &why));
  CHECK(why.find("damaged") != std::string::npos);
  CHECK(!m->log_review(J{{"day", "2026-12-15"}}));
  CHECK(!m->add_trade(trade(kCore, "NEW", 40, 1, ""), &why));
  // a key this backend never writes is damage too
  std::string prod_root_b = osa_test::scratch("aio_damage_key");
  write_store_json(prod_root_b, R"({"backend": "oodb"})");
  CHECK(RecordDb(ai_memory_db_path(prod_root_b, kCore)).put("something|1", "{}") == RecordDb::Put::Added);
  auto mb = open_ai_memory(prod_root_b, kCore, caps_kb(), true);
  CHECK(dynamic_cast<OodbAiMemory *>(mb.get())->error().find("a key this store does not write") != std::string::npos);
}

TEST(one_writer_per_database) {
  std::string prod_root = osa_test::scratch("aio_writer");
  write_store_json(prod_root, R"({"backend": "oodb"})");
  std::string db = ai_memory_db_path(prod_root, kCore), why, id;
  {
    WriterClaim other;   // another process holding writer.lock (flock is per open file: this stands for it)
    CHECK(other.claim(db, &why));
    std::vector<std::string> notes;
    auto m = open_ai_memory(prod_root, kCore, caps_kb(), false, &notes);
    auto *o = dynamic_cast<OodbAiMemory *>(m.get());
    CHECK(o && !o->writer());
    CHECK(o && o->error().find("read-only: another process is the writer") == 0);
    CHECK(!m->write_notes_version("2026-12-14", "x\n", "", "review", at(2026, 12, 14, 17, 0), id, &why));
    CHECK(why.find("read-only here") != std::string::npos);
    CHECK(!m->add_trade(trade(kCore, "ABC", 5, 1, ""), &why));
    CHECK(!m->log_review(J{{"day", "2026-12-14"}}));
    AiMigrateResult r = migrate_ai_memory(prod_root, kCore, caps_kb(), AiMemoryBackend::Files, "s1");
    CHECK(!r.ok && r.error.find("stop the manager") != std::string::npos);
  }
  // released: this process is the writer; every open in it shares the claim (a day's strategy and the next one)
  auto a = open_ai_memory(prod_root, kCore, caps_kb());
  auto b = open_ai_memory(prod_root, kCore, caps_kb());
  CHECK(dynamic_cast<OodbAiMemory *>(a.get())->writer() && dynamic_cast<OodbAiMemory *>(b.get())->writer());
  CHECK(a->write_notes_version("2026-12-14", "from a\n", "", "review", at(2026, 12, 14, 17, 0), id, &why));
  CHECK(b->current_version() == id && b->notes() == "from a\n");   // b sees a's commit
  CHECK(b->write_notes_version("2026-12-14", "from b\n", "", "review", at(2026, 12, 14, 17, 5), id, &why));
  CHECK(id == "2026-12-14_2" && a->notes() == "from b\n");
  CHECK(writer_running(db));
  WriterClaim late;
  CHECK(!late.claim(db, &why));   // a second process is refused while this one writes
}

TEST(migrate_round_trip_keeps_everything) {
  std::string prod_root = osa_test::scratch("aio_migrate");
  std::vector<std::string> before = script(prod_root);   // a files memory with trades, versions, a rollback, reviews
  std::string ctx0 = open_ai_memory(prod_root, kCore, caps_kb(), true)->read_context(10).dump();
  std::string folder = ai_memory_folder(prod_root, kCore);
  std::string notes_1 = read_file(folder + "/notes/2026-12-14_1.md");
  // files -> oodb
  AiMigrateResult r = migrate_ai_memory(prod_root, kCore, caps_kb(), AiMemoryBackend::Oodb, "2026-12-15_200000");
  CHECK(r.ok);
  if(!r.ok) std::cout << "  " << r.to_json().dump() << "\n";
  CHECK(r.from == "files" && r.to == "oodb" && r.trades == 3 && r.versions == 6 && r.reviews == 2);
  AiMemoryBackend b;
  CHECK(load_ai_memory_backend(prod_root, kCore, b) && b == AiMemoryBackend::Oodb);
  // the files are kept as a dated backup, and are gone from the folder (only the read view and staging are there)
  std::string bk = prod_root + "/backup/memory/ai-ai_trader-files-2026-12-15_200000";
  CHECK(r.backup == bk);
  CHECK(read_file(bk + "/notes/2026-12-14_1.md") == notes_1);
  CHECK(fs::exists(bk + "/reviews.jsonl") && fs::exists(bk + "/versions.jsonl") && fs::exists(bk + "/trades.jsonl"));
  CHECK(!fs::exists(folder + "/notes") && !fs::exists(folder + "/reviews.jsonl"));
  auto m = open_ai_memory(prod_root, kCore, caps_kb());
  CHECK(dynamic_cast<OodbAiMemory *>(m.get()) != nullptr);
  CHECK(m->read_context(10).dump() == ctx0);   // byte for byte
  // a second run: on oodb already
  AiMigrateResult again = migrate_ai_memory(prod_root, kCore, caps_kb(), AiMemoryBackend::Oodb, "x");
  CHECK(!again.ok && again.error.find("already") != std::string::npos);
  // work on the database, then back to files
  std::string id, why;
  CHECK(m->write_notes_version("2026-12-16", "# on the database\n", "{\"k\": 1}", "review", at(2026, 12, 16, 17, 0), id, &why));
  CHECK(m->add_trade(trade(kCore, "NEW", 45, 7, "late"), &why));
  CHECK(m->log_review(J{{"day", "2026-12-16"}, {"result", "saved"}}));
  std::string ctx1 = m->read_context(10).dump();
  std::vector<MemoryVersion> vs1 = m->versions();
  m.reset();
  AiMigrateResult back = migrate_ai_memory(prod_root, kCore, caps_kb(), AiMemoryBackend::Files, "2026-12-16_200000");
  CHECK(back.ok);
  if(!back.ok) std::cout << "  " << back.to_json().dump() << "\n";
  CHECK(back.from == "oodb" && back.to == "files" && back.versions == 7 && back.trades == 4 && back.reviews == 3);
  CHECK(load_ai_memory_backend(prod_root, kCore, b) && b == AiMemoryBackend::Files);
  CHECK(!fs::exists(ai_memory_db_path(prod_root, kCore)));
  CHECK(fs::exists(prod_root + "/backup/memory/ai-ai_trader-oodb-2026-12-16_200000/ai_ai_trader.oodb/records.gxd"));
  CHECK(!fs::exists(folder + "/oodb_view.json"));
  auto f = open_ai_memory(prod_root, kCore, caps_kb());
  CHECK(dynamic_cast<FilesAiMemory *>(f.get()) != nullptr);
  CHECK(f->read_context(10).dump() == ctx1);
  CHECK(f->versions().size() == vs1.size());
  CHECK(f->reviews().size() == 3);
  // the files backend works on as before: a rollback to a version made on the database
  CHECK(f->rollback(vs1.back().id, at(2026, 12, 17, 9, 0), &why));
  CHECK(f->notes() == "# on the database\n");
  // and over again to the OODB: the same once more
  std::string ctx2 = f->read_context(10).dump();
  f.reset();
  AiMigrateResult third = migrate_ai_memory(prod_root, kCore, caps_kb(), AiMemoryBackend::Oodb, "2026-12-17_090500");
  CHECK(third.ok);
  CHECK(open_ai_memory(prod_root, kCore, caps_kb(), true)->read_context(10).dump() == ctx2);
}

TEST(an_empty_memory_migrates_to_an_empty_database) {
  // the takeover's step: a new data root's AI cores put on the OODB before the seed
  std::string prod_root = osa_test::scratch("aio_empty");
  AiMigrateResult r = migrate_ai_memory(prod_root, kCore, caps_kb(), AiMemoryBackend::Oodb, "s");
  CHECK(r.ok && r.trades == 0 && r.versions == 0);
  CHECK(r.backup.empty() && !fs::exists(prod_root + "/backup/memory/ai-ai_trader-files-s"));   // nothing to keep
  DbState st;
  CHECK(RecordDb(ai_memory_db_path(prod_root, kCore)).state(st) && st.exists && st.role == "primary" && st.count == 0);
  auto m = open_ai_memory(prod_root, kCore, caps_kb());
  CHECK(dynamic_cast<OodbAiMemory *>(m.get()) != nullptr);
  std::string id, why;
  CHECK(m->write_notes_version("2026-12-15", "# seeded\n", "", "old_osa seed", at(2026, 12, 15, 8, 0), id, &why));
  CHECK(RecordDb(ai_memory_db_path(prod_root, kCore)).state(st) && st.count == 1);
}

TEST(the_database_replicates_record_by_record) {
  std::string prod_root = osa_test::scratch("aio_repl");
  write_store_json(prod_root, R"({"backend": "oodb"})");
  std::string id, why, name = ai_memory_db_name(kCore);
  CHECK(valid_db_name(name));
  auto m = open_ai_memory(prod_root, kCore, caps_kb());
  CHECK(m->add_trade(trade(kCore, "ABC", 5, 100, "vwap reclaim"), &why));
  CHECK(m->write_notes_version("2026-12-14", "# one\n", "{\"a\": 1}", "review", at(2026, 12, 14, 17, 0), id, &why));
  CHECK(m->log_review(J{{"day", "2026-12-14"}, {"result", "saved"}}));
  RecordDb p(ai_memory_db_path(prod_root, kCore));
  std::string bnode = osa_test::scratch("aio_repl_backup");   // the backup node's data root
  DirTarget t(bnode + "/memory");
  SendResult r = repl_send(p, t, 2);
  CHECK(r.ok && r.sent == 3 && r.backup_after == 3);
  RecordDb b(bnode + "/memory/" + name + ".oodb");
  DbState bs;
  CHECK(b.state(bs) && bs.role == "backup");
  // the backup copy reads the same (the same core folder given, read_context byte for byte)
  OodbAiMemory copy(b.dir(), m->folder(), kCore, caps_kb(), true);
  CHECK(copy.error().empty());
  CHECK(same_ai_memory(*m, copy, &why));
  CHECK(copy.read_context(10).dump() == m->read_context(10).dump());
  // a writer on the backup node is refused: the copy is read-only until promote
  OodbAiMemory local(b.dir(), bnode + "/cores/" + kCore + "/memory", kCore, caps_kb(), false);
  CHECK(!local.write_notes_version("2026-12-15", "a local write\n", "", "review", at(2026, 12, 15, 17, 0), id, &why));
  CHECK(why.find("read-only") != std::string::npos || why.find("backup") != std::string::npos);
  CHECK(!local.log_review(J{{"day", "x"}}));
  // new records go at the next send, a restarted sender resumes at the backup's own last seq
  CHECK(m->write_notes_version("2026-12-15", "# two\n", "", "review", at(2026, 12, 15, 17, 0), id, &why));
  CHECK(m->rollback("2026-12-14_1", at(2026, 12, 15, 17, 5), &why));
  DirTarget restarted(bnode + "/memory");
  SendResult r2 = repl_send(p, restarted);
  CHECK(r2.ok && r2.backup_before == 3 && r2.sent == 2);
  CHECK(same_ai_memory(*m, copy, &why));
  CHECK(copy.notes() == "# one\n" && copy.versions().back().note == "rollback of 2026-12-14_1");
  // a batch that would leave a gap is refused whole
  CHECK(m->log_review(J{{"day", "2026-12-15"}}));
  CHECK(m->write_notes_version("2026-12-16", "# three\n", "", "review", at(2026, 12, 16, 17, 0), id, &why));
  std::vector<DbRecord> all;
  CHECK(p.read_all(all) && all.size() == 7);
  std::string text;
  CHECK(make_batch(name, 7, std::vector<DbRecord>(all.begin() + 6, all.end()), text));
  CHECK(!apply_batch(b, name, text, &why));
  CHECK(why.find("gap") != std::string::npos);
  CHECK(copy.versions().size() == 3);   // nothing of the refused batch applied
  SendResult r3 = repl_send(p, t);
  CHECK(r3.ok && r3.sent == 2);
  CHECK(same_ai_memory(*m, copy, &why));
  // the match check, as for trades
  DbState ps;
  CHECK(p.state(ps) && b.state(bs));
  CHECK_EQ(repl_match(name, ps, bs, "", 100).level, 0);
}

// A286 (owner 12/23): osa ai memory edit on a copy of ai_trader's live memory (the OODB of 12/23, its store.json and
// core.json): the owner's notes, without the core's own position-count and early-entry lines, become a new version,
// source "owner"; every older version stays readable. While another process (the manager) is the writer the edit is
// queued and that writer saves it; bad text (not UTF-8, empty, over the cap) is refused.
TEST(a286_owner_edits_the_notes_of_a_live_memory_copy) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
