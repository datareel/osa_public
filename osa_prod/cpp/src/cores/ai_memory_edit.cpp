// SPDX-License-Identifier: GPL-3.0-or-later
#include "ai_memory_edit.h"

#include "calendar.h"

#include <algorithm>
#include <filesystem>
#include <unistd.h>

namespace fs = std::filesystem;

namespace osa {

bool valid_utf8(const std::string &s) {
  size_t i = 0, n = s.size();
  while(i < n) {
    unsigned char c = static_cast<unsigned char>(s[i]);
    if(c == 0) return false;
    if(c < 0x80) {
      i++;
      continue;
    }
    int len = 0;
    unsigned cp = 0;
    if((c & 0xE0) == 0xC0) len = 2, cp = c & 0x1F;
    else if((c & 0xF0) == 0xE0) len = 3, cp = c & 0x0F;
    else if((c & 0xF8) == 0xF0) len = 4, cp = c & 0x07;
    else return false;
    if(i + len > n) return false;
    for(int k = 1; k < len; k++) {
      unsigned char d = static_cast<unsigned char>(s[i + k]);
      if((d & 0xC0) != 0x80) return false;
      cp = (cp << 6) | (d & 0x3F);
    }
    if((len == 2 && cp < 0x80) || (len == 3 && cp < 0x800) || (len == 4 && cp < 0x10000)) return false;   // overlong
    if(cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) return false;
    i += len;
  }
  return true;
}

std::string check_owner_notes(const std::string &text, const MemoryCaps &caps) {
  if(text.find_first_not_of(" \t\r\n") == std::string::npos) return "the notes file is empty";
  if(!valid_utf8(text)) return "the notes file is not UTF-8 text";
  if(static_cast<long>(text.size()) > caps.max_notes_bytes)
    return "the notes are " + std::to_string(text.size()) + " bytes, over the core's cap of " + std::to_string(caps.max_notes_bytes);
  return "";
}

std::string owner_edits_dir(const std::string &prod_data, const std::string &core) {
  return (fs::path(ai_memory_folder(prod_data, core)) / "owner_edits").string();
}

bool save_owner_notes(AiMemory &mem, const std::string &text, Ts now, std::string &id, std::string *why) {
  std::string bad = check_owner_notes(text, mem.caps());
  if(!bad.empty()) {
    if(why) *why = bad;
    return false;
  }
  J setups = mem.setups();
  std::string day = cal::iso(cal::to_et(now).date);
  return mem.write_notes_version(day, text, setups.is_null() ? "" : setups.dump(1), "owner", now, id, why);
}

bool queue_owner_notes(const std::string &prod_data, const std::string &core, const std::string &text, Ts now, std::string *why) {
  std::string dir = owner_edits_dir(prod_data, core);
  std::error_code ec;
  fs::create_directories(dir, ec);
  char name[64];
  std::snprintf(name, sizeof name, "%lld_%d.json", static_cast<long long>(now), static_cast<int>(::getpid()));
  J rec{{"schema", "ai_memory_edit/1"}, {"core", core}, {"ts", now}, {"time", cal::et_iso(now)}, {"notes", text}};
  return atomic_write((fs::path(dir) / name).string(), rec.dump(1) + "\n", why);
}

std::vector<std::string> apply_owner_edits(AiMemory &mem, const std::string &prod_data, const std::string &core, Ts now) {
  std::vector<std::string> out;
  std::string dir = owner_edits_dir(prod_data, core);
  std::error_code ec;
  if(!fs::is_directory(dir, ec)) return out;
  std::vector<fs::path> files;
  for(const auto &e : fs::directory_iterator(dir, ec))
    if(e.is_regular_file() && e.path().extension() == ".json") files.push_back(e.path());
  std::sort(files.begin(), files.end());
  for(const fs::path &f : files) {
    J j;
    std::string why, id;
    bool ok = read_json(f.string(), j, &why) && j.is_object() && j.value("schema", "") == "ai_memory_edit/1" && j.contains("notes") &&
              j["notes"].is_string();
    if(!ok && why.empty()) why = "not an ai_memory_edit/1 file";
    if(ok) ok = save_owner_notes(mem, j["notes"].get<std::string>(), now, id, &why);
    fs::path to = fs::path(dir) / (ok ? "done" : "refused");
    fs::create_directories(to, ec);
    fs::rename(f, to / f.filename(), ec);
    if(!ok) atomic_write((to / (f.stem().string() + ".why")).string(), why + "\n");
    out.push_back(core + ": owner notes edit " + f.filename().string() + (ok ? " saved as version " + id : " refused: " + why));
  }
  return out;
}

}  // namespace osa
