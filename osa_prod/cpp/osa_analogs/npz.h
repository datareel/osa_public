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

// npz.h: numpy .npy arrays in a .npz zip, read and written without Python, so the C++ analog corpus files are the
// same files as osa_public's (np.savez_compressed / np.load). Reads what numpy writes (deflate or stored members,
// zip64 extras); writes deflated members with plain zip headers, which np.load reads. Types: <f4 <f8 <i4 <i8 <i2
// |i1 |b1 and <U<n> (UTF-32, ASCII text here), C order only.

#ifndef OSA_ANALOGS_NPZ_H
#define OSA_ANALOGS_NPZ_H

#include <zlib.h>

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

namespace osa_npz {

struct Array {
    std::string descr;                  // '<f4', '|i1', '<U12', ...
    std::vector<size_t> shape;
    std::string data;                   // raw little-endian bytes, C order
    size_t count() const { size_t n = 1; for(size_t s : shape) n *= s; return n; }
    size_t itemsize() const {
        if(descr.size() < 3) return 0;
        size_t n = std::stoul(descr.substr(2));
        return descr[1] == 'U' ? 4 * n : n;
    }
    template<class T> const T *as() const { return reinterpret_cast<const T *>(data.data()); }
    // one <U string element
    std::string str(size_t i) const {
        size_t w = itemsize() / 4;
        std::string s;
        const uint32_t *p = reinterpret_cast<const uint32_t *>(data.data()) + i * w;
        for(size_t k = 0; k < w && p[k]; k++) s += (char)p[k];
        return s;
    }
};

template<class T> inline Array make(const std::string &descr, std::vector<size_t> shape, const std::vector<T> &v) {
    Array a;
    a.descr = descr;
    a.shape = std::move(shape);
    a.data.assign(reinterpret_cast<const char *>(v.data()), v.size() * sizeof(T));
    return a;
}
inline Array make_str(const std::vector<std::string> &v, size_t min_width = 1) {
    size_t w = min_width;
    for(auto &s : v) w = std::max(w, s.size());
    Array a;
    a.descr = "<U" + std::to_string(w);
    a.shape = {v.size()};
    std::vector<uint32_t> buf(v.size() * w, 0);
    for(size_t i = 0; i < v.size(); i++)
        for(size_t k = 0; k < v[i].size(); k++) buf[i * w + k] = (unsigned char)v[i][k];
    a.data.assign(reinterpret_cast<const char *>(buf.data()), buf.size() * 4);
    return a;
}

// ---------------------------------------------------------------- .npy
inline std::string npy_bytes(const Array &a) {
    std::string shape = "(";
    for(size_t i = 0; i < a.shape.size(); i++) shape += std::to_string(a.shape[i]) + (a.shape.size() == 1 || i + 1 < a.shape.size() ? ", " : "");
    if(a.shape.size() == 1) shape.resize(shape.size() - 1);       // (n,)
    shape += ")";
    std::string hdr = "{'descr': '" + a.descr + "', 'fortran_order': False, 'shape': " + shape + ", }";
    size_t total = 10 + hdr.size() + 1;
    size_t pad = (64 - total % 64) % 64;                            // numpy 1.26: ARRAY_ALIGN 64
    hdr += std::string(pad, ' ') + "\n";
    std::string out = std::string("\x93NUMPY\x01\x00", 8);
    out += (char)(hdr.size() & 0xff);
    out += (char)(hdr.size() >> 8);
    return out + hdr + a.data;
}

inline Array npy_parse(const std::string &b) {
    if(b.size() < 10 || b.compare(0, 6, "\x93NUMPY") != 0) throw std::runtime_error("not a .npy member");
    size_t hl, off;
    if((unsigned char)b[6] == 1) { hl = (unsigned char)b[8] | ((size_t)(unsigned char)b[9] << 8); off = 10; }
    else { hl = (unsigned char)b[8] | ((size_t)(unsigned char)b[9] << 8) | ((size_t)(unsigned char)b[10] << 16) | ((size_t)(unsigned char)b[11] << 24); off = 12; }
    std::string h = b.substr(off, hl);
    Array a;
    size_t p = h.find("'descr':");
    size_t q1 = h.find('\'', p + 8), q2 = h.find('\'', q1 + 1);
    a.descr = h.substr(q1 + 1, q2 - q1 - 1);
    if(h.find("'fortran_order': True") != std::string::npos) throw std::runtime_error("fortran order .npy");
    size_t s = h.find("'shape':"), o = h.find('(', s), c = h.find(')', o);
    std::string sh = h.substr(o + 1, c - o - 1);
    size_t at = 0;
    while(at < sh.size()) {
        while(at < sh.size() && (sh[at] == ' ' || sh[at] == ',')) at++;
        if(at >= sh.size()) break;
        size_t e = at;
        while(e < sh.size() && isdigit((unsigned char)sh[e])) e++;
        a.shape.push_back(std::stoul(sh.substr(at, e - at)));
        at = e;
    }
    a.data = b.substr(off + hl);
    if(a.data.size() != a.count() * a.itemsize()) throw std::runtime_error("short .npy data");
    return a;
}

// ---------------------------------------------------------------- zip
inline uint32_t rd32(const std::string &b, size_t p) { return (uint32_t)(unsigned char)b[p] | ((uint32_t)(unsigned char)b[p + 1] << 8) | ((uint32_t)(unsigned char)b[p + 2] << 16) | ((uint32_t)(unsigned char)b[p + 3] << 24); }
inline uint16_t rd16(const std::string &b, size_t p) { return (uint16_t)((unsigned char)b[p] | ((unsigned char)b[p + 1] << 8)); }
inline uint64_t rd64(const std::string &b, size_t p) { return (uint64_t)rd32(b, p) | ((uint64_t)rd32(b, p + 4) << 32); }
inline void wr16(std::string &o, uint32_t v) { o += (char)(v & 0xff); o += (char)((v >> 8) & 0xff); }
inline void wr32(std::string &o, uint32_t v) { wr16(o, v & 0xffff); wr16(o, v >> 16); }

inline std::string inflate_raw(const std::string &in, size_t out_size) {
    std::string out(out_size, '\0');
    z_stream z;
    std::memset(&z, 0, sizeof z);
    if(inflateInit2(&z, -15) != Z_OK) throw std::runtime_error("inflateInit2");
    z.next_in = (Bytef *)in.data();
    z.avail_in = (uInt)in.size();
    z.next_out = (Bytef *)out.data();
    z.avail_out = (uInt)out.size();
    int rc = inflate(&z, Z_FINISH);
    inflateEnd(&z);
    if(rc != Z_STREAM_END || z.total_out != out_size) throw std::runtime_error("bad deflate member");
    return out;
}

// np.load(path): {name without .npy: array}
inline std::map<std::string, Array> load(const std::string &path) {
    FILE *f = std::fopen(path.c_str(), "rb");
    if(!f) throw std::runtime_error("cannot open " + path);
    std::string b;
    char buf[65536];
    size_t n;
    while((n = std::fread(buf, 1, sizeof buf, f)) > 0) b.append(buf, n);
    std::fclose(f);
    if(b.size() < 22) throw std::runtime_error("not a zip: " + path);
    size_t eocd = std::string::npos;
    for(size_t p = b.size() - 22 + 1; p-- > 0 && b.size() - p <= 22 + 65535;)
        if(rd32(b, p) == 0x06054b50) { eocd = p; break; }
    if(eocd == std::string::npos) throw std::runtime_error("no zip directory: " + path);
    uint64_t entries = rd16(b, eocd + 10), cd = rd32(b, eocd + 16);
    if(cd == 0xffffffffu || entries == 0xffff) {                     // zip64 end of central directory
        size_t loc = eocd - 20;
        if(rd32(b, loc) != 0x07064b50) throw std::runtime_error("bad zip64 locator");
        size_t z64 = (size_t)rd64(b, loc + 8);
        entries = rd64(b, z64 + 32);
        cd = rd64(b, z64 + 48);
    }
    std::map<std::string, Array> out;
    size_t p = (size_t)cd;
    for(uint64_t e = 0; e < entries; e++) {
        if(rd32(b, p) != 0x02014b50) throw std::runtime_error("bad zip central entry");
        uint16_t method = rd16(b, p + 10), nl = rd16(b, p + 28), xl = rd16(b, p + 30), cl = rd16(b, p + 32);
        uint64_t csize = rd32(b, p + 20), usize = rd32(b, p + 24), lho = rd32(b, p + 42);
        std::string name = b.substr(p + 46, nl);
        size_t x = p + 46 + nl, xe = x + xl;
        while(x + 4 <= xe) {                                          // zip64 extra: the fields that were 0xffffffff
            uint16_t id = rd16(b, x), sz = rd16(b, x + 2);
            if(id == 1) {
                size_t q = x + 4;
                if(usize == 0xffffffffu) { usize = rd64(b, q); q += 8; }
                if(csize == 0xffffffffu) { csize = rd64(b, q); q += 8; }
                if(lho == 0xffffffffu) { lho = rd64(b, q); q += 8; }
            }
            x += 4 + sz;
        }
        p = xe + cl;
        size_t lp = (size_t)lho;
        if(rd32(b, lp) != 0x04034b50) throw std::runtime_error("bad zip local header");
        size_t data = lp + 30 + rd16(b, lp + 26) + rd16(b, lp + 28);
        std::string raw = b.substr(data, (size_t)csize);
        std::string member = method == 0 ? raw : method == 8 ? inflate_raw(raw, (size_t)usize) : throw std::runtime_error("zip method");
        if(name.size() > 4 && name.compare(name.size() - 4, 4, ".npy") == 0) name.resize(name.size() - 4);
        out[name] = npy_parse(member);
    }
    return out;
}

// np.savez_compressed(path, **arrays) in the given order; written to path (the caller renames it into place)
inline void save_compressed(const std::string &path, const std::vector<std::pair<std::string, Array>> &arrays) {
    std::string z, cdir;
    time_t now = std::time(nullptr);
    struct tm lt;
    localtime_r(&now, &lt);
    uint16_t dtime = (uint16_t)((lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec / 2));
    uint16_t ddate = (uint16_t)(((lt.tm_year - 80) << 9) | ((lt.tm_mon + 1) << 5) | lt.tm_mday);
    for(auto &kv : arrays) {
        std::string name = kv.first + ".npy";
        std::string raw = npy_bytes(kv.second);
        uLong crc = crc32(0L, Z_NULL, 0);
        crc = crc32(crc, (const Bytef *)raw.data(), (uInt)raw.size());
        std::string comp(compressBound((uLong)raw.size()) + 64, '\0');
        z_stream s;
        std::memset(&s, 0, sizeof s);
        if(deflateInit2(&s, Z_DEFAULT_COMPRESSION, Z_DEFLATED, -15, 8, Z_DEFAULT_STRATEGY) != Z_OK) throw std::runtime_error("deflateInit2");
        s.next_in = (Bytef *)raw.data(); s.avail_in = (uInt)raw.size();
        s.next_out = (Bytef *)comp.data(); s.avail_out = (uInt)comp.size();
        if(deflate(&s, Z_FINISH) != Z_STREAM_END) { deflateEnd(&s); throw std::runtime_error("deflate"); }
        comp.resize(s.total_out);
        deflateEnd(&s);
        uint32_t off = (uint32_t)z.size();
        auto common = [&](std::string &o) {
            wr16(o, 20); wr16(o, 0); wr16(o, 8); wr16(o, dtime); wr16(o, ddate);
            wr32(o, (uint32_t)crc); wr32(o, (uint32_t)comp.size()); wr32(o, (uint32_t)raw.size());
            wr16(o, (uint32_t)name.size()); wr16(o, 0);
        };
        wr32(z, 0x04034b50);
        common(z);
        z += name + comp;
        wr32(cdir, 0x02014b50);
        wr16(cdir, 20);                                              // made by
        common(cdir);
        wr16(cdir, 0); wr16(cdir, 0); wr16(cdir, 0); wr32(cdir, 0x81a40000u); wr32(cdir, off);
        cdir += name;
    }
    uint32_t cd_off = (uint32_t)z.size();
    z += cdir;
    wr32(z, 0x06054b50); wr16(z, 0); wr16(z, 0); wr16(z, (uint32_t)arrays.size()); wr16(z, (uint32_t)arrays.size());
    wr32(z, (uint32_t)cdir.size()); wr32(z, cd_off); wr16(z, 0);
    FILE *f = std::fopen(path.c_str(), "wb");
    if(!f) throw std::runtime_error("cannot write " + path);
    bool ok = std::fwrite(z.data(), 1, z.size(), f) == z.size();
    ok = std::fclose(f) == 0 && ok;
    if(!ok) throw std::runtime_error("short write " + path);
}

}  // namespace osa_npz

#endif
