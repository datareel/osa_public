// SPDX-License-Identifier: GPL-3.0-or-later
// feed_probe_cal.cpp: the calendar sources' probe requests, from the calendar sources' own table
// (calendar/sources/cal_sources.h probe_request): their endpoints stay named in that folder only.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-variable"
#pragma GCC diagnostic ignored "-Wunused-function"
#include "../calendar/sources/cal_sources.h"
#pragma GCC diagnostic pop

#include "feed_probe.h"

namespace osa::probe {

bool calendar_probe_request(const std::string &name, const std::string &day, news::Request &out) {
  newscal::ProbeRequest p;
  if(!newscal::probe_request(name, day, p)) return false;
  out = news::Request{};
  out.source = "calendar_" + name;
  out.label = "calendar_" + name;
  out.url = p.url;
  out.headers = p.headers;
  out.params = p.params;
  out.key_record = p.key_record;
  return true;
}

}  // namespace osa::probe
