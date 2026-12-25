// SPDX-License-Identifier: GPL-3.0-or-later
// news_email_re.h: a small PCRE2 pattern with groups for the e-mail source (the alert formats need the groups that
// news_rating.h's Regex does not give). Case sensitive unless asked; ASCII \b and \w (the mail patterns are ASCII).
#ifndef OSA_NEWS_EMAIL_RE_H
#define OSA_NEWS_EMAIL_RE_H

#include <optional>
#include <string>
#include <vector>

namespace osa::news {

class Re {
public:
  explicit Re(const std::string &pattern, bool ignore_case = false);
  ~Re();
  Re(const Re &) = delete;
  Re &operator=(const Re &) = delete;
  bool ok() const { return code_ != nullptr; }
  bool search(const std::string &s) const;
  std::optional<std::vector<std::string>> groups(const std::string &s) const;   // the first match's groups
  std::vector<std::vector<std::string>> all(const std::string &s) const;         // re.finditer
  std::string sub(const std::string &repl, const std::string &s) const;          // re.sub, a plain replacement

private:
  void *code_ = nullptr;
};

}  // namespace osa::news

#endif
