/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// ----------------------------------------------------------- //
// osa_news_archive: the news database's archive step (the nightly log rotate): store days older than --keep-days are
// gzipped into archive/YYYY-MM-DD.news.jsonl.gz and their day folders removed, under the store's lock. The C++
// production version of osa_public's `osa_news.sh archive` (python/osa_news/osa_news/store.py Store.archive, cli.py
// cmd_archive): the same days, messages, files and lock.
//
//   osa_news_archive [--keep-days 90] [--apply] [--data DIR]     without --apply: a dry run (lists the days)
// The store: $OSA_DATA/db/news/store (news/store before the 2026-11-02n move). OSA_NEWS_ARCHIVE_NOW (tests): the
// clock (Unix seconds). Exit 0, 64 usage.
// ----------------------------------------------------------- //
#include <sys/file.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <zlib.h>

#include <cstdio>
#include <ctime>
#include <filesystem>
#include <regex>
#include <string>
#include <vector>

namespace fs = std::filesystem;

static std::string env_or(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? v : d; }

int main(int argc, char **argv) {
    setenv("TZ", "America/New_York", 0);
    tzset();
    long keep = 90;
    bool apply = false;
    std::string data = env_or("OSA_DATA", env_or("OSAdata", env_or("HOME") + "/osa_data"));
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if(a == "archive") continue;
        else if(a == "--apply") apply = true;
        else if(a == "--keep-days" && i + 1 < argc) keep = std::stol(argv[++i]);
        else if(a == "--data" && i + 1 < argc) data = argv[++i];
        else { std::fprintf(stderr, "usage: osa_news_archive [--keep-days N] [--apply] [--data DIR]\n"); return 64; }
    }
    // paths.news_tree: db/news/<name>, or news/<name> while only the old tree exists
    auto tree = [&](const std::string &name) {
        std::string nw = data + "/db/news/" + name, old = data + "/news/" + name;
        return (fs::exists(nw) || !fs::exists(old)) ? nw : old;
    };
    std::string store = tree("store"), archive = tree("archive");
    double now = env_or("OSA_NEWS_ARCHIVE_NOW").empty() ? (double)std::time(nullptr) : std::stod(env_or("OSA_NEWS_ARCHIVE_NOW"));
    time_t t = (time_t)(now - keep * 86400.0);
    struct tm l;
    localtime_r(&t, &l);
    char last[16];
    strftime(last, sizeof last, "%Y-%m-%d", &l);
    static const std::regex day_re(R"(^\d{4}-\d{2}-\d{2}$)");
    std::vector<std::string> old;
    std::error_code ec;
    if(fs::is_directory(store, ec))
        for(auto &e : fs::directory_iterator(store, ec)) {
            std::string n = e.path().filename().string();
            if(std::regex_match(n, day_re) && n < last) old.push_back(n);
        }
    std::sort(old.begin(), old.end());
    if(apply && !old.empty()) {
        fs::create_directories(store, ec);
        int fd = ::open((store + "/.lock").c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
        if(fd >= 0) flock(fd, LOCK_EX);
        fs::create_directories(archive, ec);
        for(auto &day : old) {
            std::string src = store + "/" + day + "/news.jsonl", dest = archive + "/" + day + ".news.jsonl.gz";
            if(fs::exists(src)) {
                FILE *in = std::fopen(src.c_str(), "rb");
                gzFile out = gzopen((dest + ".tmp").c_str(), "wb9");
                if(!in || !out) { std::fprintf(stderr, "cannot archive %s\n", src.c_str()); if(in) std::fclose(in); if(out) gzclose(out); return 1; }
                char buf[1 << 16];
                size_t n;
                while((n = std::fread(buf, 1, sizeof buf, in)) > 0) gzwrite(out, buf, (unsigned)n);
                std::fclose(in);
                if(gzclose(out) != Z_OK) { std::fprintf(stderr, "cannot write %s\n", dest.c_str()); return 1; }
                if(std::rename((dest + ".tmp").c_str(), dest.c_str()) != 0) { std::fprintf(stderr, "cannot write %s\n", dest.c_str()); return 1; }
            }
            fs::remove_all(store + "/" + day, ec);                     // shutil.rmtree(ignore_errors=True)
        }
        if(fd >= 0) { flock(fd, LOCK_UN); ::close(fd); }
    }
    if(old.empty()) std::printf("No day older than %ld days\n", keep);
    else if(apply) std::printf("Archived %zu days: %s .. %s\n", old.size(), old.front().c_str(), old.back().c_str());
    else std::printf("DRY RUN - would archive %zu days (%s .. %s); pass --apply\n", old.size(), old.front().c_str(), old.back().c_str());
    return 0;
}
