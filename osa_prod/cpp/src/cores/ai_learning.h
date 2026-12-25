// SPDX-License-Identifier: GPL-3.0-or-later
// What an AI core gets from the learning database (CHANGELOG A472, docs/learning_db.md): the folder of its tables, to
// read or to ignore, and a place for the settings it suggests. A suggestion is written down and never applied.
#ifndef OSA_AI_LEARNING_H
#define OSA_AI_LEARNING_H

#include <string>
#include "json_io.h"
#include "types.h"

namespace osa {

// $OSA_PROD_DATA/learning when osa_learn has written its tables there, "" before
std::string learning_tables_dir(const std::string &prod_data);
// The context's "learning": {"folder", "start_with", "files", "written"}; null before the first tables
J learning_context(const std::string &prod_data);

// A decision's "suggest": [{"setting", "value", "why"}]. One without a setting is left out alone (*left_out: how many).
J clean_suggestions(const J &list, int *left_out = nullptr);
std::string suggestions_path(const std::string &prod_data, const std::string &core);   // cores/<core>/suggestions.jsonl
// One line per suggestion. A day built again after a restart writes nothing twice: `t` not later than the last line's.
bool write_suggestions(const std::string &prod_data, const std::string &core, Ts t, const J &list, std::string *why = nullptr);

}  // namespace osa

#endif
