// SPDX-License-Identifier: GPL-3.0-or-later
// ai_memory_edit.h: the owner's edit of an AI core's notes (osa ai memory edit CORE --notes FILE; docs/ai_cores.md
// "Memory"). The edit is a new memory version, source "owner": the history keeps every older version (osa ai memory
// versions, rollback). The core's setups are kept as they are. When the manager holds the memory's writer claim (the
// OODB backend while it runs), the edit is queued as a file in cores/<core>/memory/owner_edits/ and the manager saves
// it on its next cycle, so the next AI decision reads the new notes without a restart.
#ifndef OSA_AI_MEMORY_EDIT_H
#define OSA_AI_MEMORY_EDIT_H

#include <string>
#include <vector>

#include "ai_memory.h"

namespace osa {

// true when `text` is valid UTF-8 (no overlong forms, no surrogates, nothing over U+10FFFF) and holds no NUL
bool valid_utf8(const std::string &text);
// The owner's notes text checked: not empty, UTF-8, within the notes cap. "" when good, else why.
std::string check_owner_notes(const std::string &text, const MemoryCaps &caps);
// cores/<core>/memory/owner_edits
std::string owner_edits_dir(const std::string &prod_data, const std::string &core);
// Saves the owner's notes as a new version now (source "owner", the current setups kept); false with why
bool save_owner_notes(AiMemory &mem, const std::string &text, Ts now, std::string &id, std::string *why = nullptr);
// Queues the edit for the manager (one file, written atomically); false with why
bool queue_owner_notes(const std::string &prod_data, const std::string &core, const std::string &text, Ts now, std::string *why = nullptr);
// The manager's part: every queued edit of the core, oldest first, saved as a version and moved to owner_edits/done/
// (a refused one to owner_edits/refused/ with its reason). Returns one note per edit.
std::vector<std::string> apply_owner_edits(AiMemory &mem, const std::string &prod_data, const std::string &core, Ts now);

}  // namespace osa

#endif
