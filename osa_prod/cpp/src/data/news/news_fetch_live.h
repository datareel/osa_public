// SPDX-License-Identifier: GPL-3.0-or-later
// news_fetch_live.h: the real HTTP fetch (libcurl), used only by `osa_services news poll --live` for a source whose
// job (news_source_<name>) is enabled in the jobs file. Every job ships disabled: nothing fetches until the owner's
// takeover. Keys come from a KeyReader (the key store: drsecrets / EPDB records named news/<source>); NoKeys, the
// only reader in this build, has none, so a source that needs a key gets "no key" and sends nothing. Keys are never
// logged and never written: the status shows the URL with its {key:...} placeholders.
#ifndef OSA_NEWS_FETCH_LIVE_H
#define OSA_NEWS_FETCH_LIVE_H

#include <map>
#include <string>
#include <vector>

#include "news_source.h"

namespace osa::news {

class KeyReader {
public:
  virtual ~KeyReader() = default;
  virtual bool field(const std::string &record, const std::string &field, std::string &out) = 0;
};
class NoKeys : public KeyReader {
public:
  bool field(const std::string &, const std::string &, std::string &) override { return false; }
};

// The key values filled into a request are removed from the answer (body and error) before anyone reads it, so a
// provider that echoes the request (a bad-token message, say) never puts a key in a status file, log or alert.
class CurlFetcher : public Fetcher {
public:
  CurlFetcher(KeyReader &keys, int timeout_sec = 30, const std::string &user_agent = "osa_news/1.0")
      : keys_(keys), timeout_(timeout_sec), ua_(user_agent) {}
  Response get(const Request &r) override;
  // the old OSA's rate_per_min pacing per request label (Fetcher::pace)
  void pace(const Request &r, int rate_per_min) override;
  // a cookie jar file (Yahoo's session: the crumb belongs to the cookie); "" = no cookies kept. Its folder is created
  // here (owner only) when missing: curl does not create it, and without it the cookie is never kept (no crumb).
  void set_cookie_file(const std::string &path);

protected:
  // the HTTP GET itself (url with its query, "Name: value" headers, keys filled); tests replace it with a stub.
  // https only (redirects too), no proxy from the environment, no .netrc; a request with a key in a header follows
  // no redirect (libcurl would send custom headers on to the redirect's host)
  virtual Response send(const Request &r, const std::string &url, const std::vector<std::string> &headers);
  bool key_in_header() const { return key_in_header_; }
  // the pacing clock and wait (tests replace them: no real sleep)
  virtual double mono_now();
  virtual void wait_sec(double s);

private:
  bool fill(const Request &r, std::string &value, std::string &why, std::vector<std::string> &filled);
  KeyReader &keys_;
  int timeout_;
  std::string ua_;
  std::string cookies_;
  std::map<std::string, double> next_at_;   // pacing: the earliest next request per label
  bool key_in_header_ = false;   // this request carries a key in a header: no redirect is followed (security S2)
};

// every non-empty value in values replaced by "[key]" in text
void redact_values(std::string &text, const std::vector<std::string> &values);

}  // namespace osa::news

#endif
