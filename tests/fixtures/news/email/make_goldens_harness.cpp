// SPDX-License-Identifier: GPL-3.0-or-later
// make_goldens_harness.cpp: compiled by make_goldens.sh against the reference engine's own news library (read only,
// in a temporary folder), never part of the twin. For each case of cases.json: the message alone in a recorded
// mailbox, one poll of the engine's e-mail source at the case's clock, and the seen.json entry it wrote (the
// Message-ID, the message time and the item it made, or null), printed as expected.json.
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>

#include "json_io.h"
#include "news_email_source.h"

using namespace osa;
using namespace osa::news;
namespace fs = std::filesystem;

static std::string slurp(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  std::stringstream s;
  s << f.rdbuf();
  return s.str();
}

int main(int argc, char **argv) {
  if(argc != 3) {
    std::cerr << "usage: harness FIXTURE_DIR TMP_DIR\n";
    return 64;
  }
  std::string fx = argv[1], tmp = argv[2];
  OJ settings = email_settings(OJ::parse(slurp(fx + "/api_settings.json")));
  OJ cases = OJ::parse(slurp(fx + "/cases.json"))["cases"];
  OJ out = OJ::array();
  int n = 0;
  for(const OJ &c : cases) {
    std::string d = tmp + "/case" + std::to_string(++n);
    std::string file = c["file"].get<std::string>(), mailbox = c["mailbox"].get<std::string>();
    fs::create_directories(d + "/mail/" + mailbox);
    fs::copy_file(fx + "/" + file, d + "/mail/" + mailbox + "/1.eml");
    RecordedMailBox box(d + "/mail");
    EmailPoll p = poll_email(settings, box, d + "/news/email", static_cast<Ts>(c["now"].get<long long>()), false);
    if(!p.ok || p.new_messages != 1) {
      std::cerr << file << ": poll failed: " << p.error << "\n";
      return 1;
    }
    OJ seen = OJ::parse(slurp(d + "/news/email/seen.json"))["seen"];
    if(seen.size() != 1) {
      std::cerr << file << ": " << seen.size() << " seen entries\n";
      return 1;
    }
    auto it = seen.begin();
    OJ item = it.value().contains("item") ? it.value()["item"] : OJ();
    OJ e = OJ::object();
    e["file"] = file;
    e["mailbox"] = mailbox;
    e["message_id"] = it.key();
    e["fetched"] = item.is_object() ? item["fetched"] : OJ();
    e["ts"] = it.value()["ts"];
    e["item"] = item;
    out.push_back(e);
  }
  OJ doc = OJ::object();
  doc["cases"] = out;
  std::cout << doc.dump(1) << "\n";
  return 0;
}
