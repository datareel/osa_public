// SPDX-License-Identifier: GPL-3.0-or-later
// json_io.h: the ONE place osa_prod reads and writes files: atomic replace (temp + fsync + rename), JSON object reads,
// appends of JSON lines under an exclusive flock. JSON is used only at I/O boundaries; programs work on typed structs.
#ifndef OSA_CORE_JSON_IO_H
#define OSA_CORE_JSON_IO_H

#include <functional>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osa {

using J = nlohmann::json;

// The whole file as text; false when it cannot be read
bool read_text(const std::string &path, std::string &out);
// Parse a JSON file; false (with why) when missing or not valid JSON
bool read_json(const std::string &path, J &out, std::string *why = nullptr);
// Replace path atomically: write path.tmp.<pid>, fsync, rename over path. Creates the parent folder.
bool atomic_write(const std::string &path, const std::string &text, std::string *why = nullptr);
// Append one compact JSON line (exclusive flock on the file while writing). Creates the parent folder.
bool append_jsonl(const std::string &path, const J &record, std::string *why = nullptr);
// Every JSON line of a file (bad lines are skipped and counted)
std::vector<J> read_jsonl(const std::string &path, int *bad_lines = nullptr);
// Where a reader got to in an append-only file: its inode and the byte offset of the first byte not read yet
struct FileMark {
  unsigned long long ino = 0;
  long long off = 0;
};
// Read-then-append under one exclusive flock (the news store: dedupe against every line, then append, with no
// other writer in between). The bytes from mark.off to the end are passed to decide(tail, reset) (reset: the file
// was replaced or is shorter than the mark, so tail is the whole file); decide returns the text to append ("" =
// nothing). A file that does not end in a newline (a crash mid-write) gets one first, so a torn line is closed and
// never glued to the next record. The append is fsync'ed before the lock is released; mark moves to the new end.
bool locked_read_append(const std::string &path, FileMark &mark,
                        const std::function<std::string(const std::string &tail, bool reset)> &decide,
                        std::string *why = nullptr);
// Run fn while holding an exclusive flock on path + ".lock" (a check-then-write that must not race another process)
bool with_lock(const std::string &path, const std::function<void()> &fn, std::string *why = nullptr);
// The data root: $OSA_PROD_DATA, or "" when it is not set (osa_prod never guesses a path)
std::string data_root();

// A record's "source", or the feeds owner, as written before this program took the name osa_prod: "v2" is this program
// ("osa"), "osa_prod" was the old one ("old_osa"). Any other value is returned as it is.
inline std::string renamed_source(const std::string &s) { return s == "v2" ? "osa" : s == "osa_prod" || s == "osa_v1" ? "old_osa" : s; }

}  // namespace osa

#endif
