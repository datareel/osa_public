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

// pickle.h: a reader of the plain-data pickles OSA's Python side writes (protocol 2-5: dicts, lists, tuples, text,
// numbers, True / False / None), e.g. the SIP run's Yahoo profile disk cache (datacache.py, protocol 4). Anything
// else (a class, a global, a reduce) is refused with an error, as an unreadable file. Tuples load as arrays, a dict's
// non-text keys as their str(). No code ever runs: only data opcodes are read.

#ifndef OSA_TRADER_PICKLE_H
#define OSA_TRADER_PICKLE_H

#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include "trader_py.h"

namespace otr {
namespace pickle {

struct Error : std::runtime_error { using std::runtime_error::runtime_error; };

// the objects of one load: containers are shared (a memo get refers to the same list / dict), scalars are values
struct Arena {
    struct Node { int kind = 0; J scalar; std::vector<int> items; std::vector<std::pair<std::string, int>> kv; };  // 0 scalar 1 list 2 dict
    std::vector<Node> nodes;
    int add(int kind, J scalar = J()) { nodes.push_back(Node{kind, std::move(scalar), {}, {}}); return (int)nodes.size() - 1; }
    J build(int i, int depth = 0) const {
        if(depth > 200) throw Error("pickle: nested too deep (a cycle?)");
        const Node &n = nodes[i];
        if(n.kind == 0) return n.scalar;
        if(n.kind == 1) { J a = J::array(); for(int x : n.items) a.push_back(build(x, depth + 1)); return a; }
        J o = J::object();
        for(auto &kv : n.kv) o[kv.first] = build(kv.second, depth + 1);
        return o;
    }
    std::string key_of(int i) const {
        const Node &n = nodes[i];
        if(n.kind == 0) return n.scalar.is_string() ? n.scalar.get<std::string>() : py_str(n.scalar);
        throw Error("pickle: unhashable dict key");
    }
    void set(int dict, const std::string &k, int v) {
        auto &kv = nodes[dict].kv;
        for(auto &x : kv) if(x.first == k) { x.second = v; return; }
        kv.push_back({k, v});
    }
};

inline J loads(const std::string &d) {
    size_t p = 0;
    Arena A;
    std::vector<int> stack;
    std::vector<size_t> marks;
    std::vector<int> memo;
    auto need = [&](size_t n) { if(p + n > d.size()) throw Error("pickle data was truncated"); };
    auto u8 = [&]() { need(1); return (unsigned char)d[p++]; };
    auto le = [&](size_t n) { need(n); unsigned long long v = 0; for(size_t i = 0; i < n; i++) v |= (unsigned long long)(unsigned char)d[p + i] << (8 * i); p += n; return v; };
    auto text = [&](size_t n) { need(n); std::string s = d.substr(p, n); p += n; return s; };
    auto push = [&](J v) { stack.push_back(A.add(0, std::move(v))); };
    auto pop = [&]() { if(stack.empty()) throw Error("unpickling stack underflow"); int v = stack.back(); stack.pop_back(); return v; };
    auto pop_mark = [&]() {
        if(marks.empty()) throw Error("could not find MARK");
        size_t m = marks.back();
        marks.pop_back();
        if(m > stack.size()) throw Error("bad MARK");
        std::vector<int> items(stack.begin() + m, stack.end());
        stack.resize(m);
        return items;
    };
    auto top_kind = [&](int k, const char *what) { if(stack.empty() || A.nodes[stack.back()].kind != k) throw Error(what); return stack.back(); };
    auto put = [&](size_t i) { if(stack.empty()) throw Error("memo of an empty stack"); if(memo.size() <= i) memo.resize(i + 1, -1); memo[i] = stack.back(); };
    while(true) {
        unsigned char op = u8();
        switch(op) {
        case 0x80: u8(); break;                                   // PROTO
        case 0x95: le(8); break;                                  // FRAME
        case '.': if(stack.size() != 1) throw Error("bad pickle stack at STOP"); return A.build(stack.back());
        case '}': stack.push_back(A.add(2)); break;               // EMPTY_DICT
        case ']': case ')': stack.push_back(A.add(1)); break;     // EMPTY_LIST / EMPTY_TUPLE
        case '(': marks.push_back(stack.size()); break;           // MARK
        case 'N': push(J()); break;
        case 0x88: push(true); break;                             // NEWTRUE
        case 0x89: push(false); break;                            // NEWFALSE
        case 'K': push((long long)u8()); break;                   // BININT1
        case 'M': push((long long)le(2)); break;                  // BININT2
        case 'J': push((long long)(int32_t)(uint32_t)le(4)); break;    // BININT
        case 0x8a: case 0x8b: {                                   // LONG1 / LONG4
            size_t n = op == 0x8a ? u8() : (size_t)le(4);
            need(n);
            if(n > 8) throw Error("pickle: integer too large");
            unsigned long long v = 0;
            for(size_t i = 0; i < n; i++) v |= (unsigned long long)(unsigned char)d[p + i] << (8 * i);
            if(n && n < 8 && ((unsigned char)d[p + n - 1] & 0x80)) v |= ~0ULL << (8 * n);
            p += n;
            push((long long)v);
            break;
        }
        case 'G': {                                               // BINFLOAT (big endian)
            need(8);
            unsigned long long v = 0;
            for(int i = 0; i < 8; i++) v = (v << 8) | (unsigned char)d[p + i];
            p += 8;
            double x;
            std::memcpy(&x, &v, 8);
            push(x);
            break;
        }
        case 0x8c: push(text(u8())); break;                       // SHORT_BINUNICODE
        case 'X': push(text((size_t)le(4))); break;               // BINUNICODE
        case 0x8d: push(text((size_t)le(8))); break;              // BINUNICODE8
        case 'C': push(text(u8())); break;                        // SHORT_BINBYTES (as text)
        case 'B': push(text((size_t)le(4))); break;               // BINBYTES
        case 0x94: put(memo.size()); break;                       // MEMOIZE
        case 'q': put(u8()); break;                               // BINPUT
        case 'r': put((size_t)le(4)); break;                      // LONG_BINPUT
        case 'h': case 'j': {                                     // BINGET / LONG_BINGET
            size_t i = op == 'h' ? u8() : (size_t)le(4);
            if(i >= memo.size() || memo[i] < 0) throw Error("memo key missing");
            stack.push_back(memo[i]);
            break;
        }
        case 'a': { int v = pop(); int l = top_kind(1, "APPEND to a non-list"); A.nodes[l].items.push_back(v); break; }
        case 'e': { auto items = pop_mark(); int l = top_kind(1, "APPENDS to a non-list"); for(int x : items) A.nodes[l].items.push_back(x); break; }
        case 's': { int v = pop(), k = pop(); int o = top_kind(2, "SETITEM to a non-dict"); A.set(o, A.key_of(k), v); break; }
        case 'u': {
            auto items = pop_mark();
            if(items.size() % 2) throw Error("odd SETITEMS");
            int o = top_kind(2, "SETITEMS to a non-dict");
            for(size_t i = 0; i < items.size(); i += 2) A.set(o, A.key_of(items[i]), items[i + 1]);
            break;
        }
        case 't': case 'l': { auto items = pop_mark(); int l = A.add(1); A.nodes[l].items = items; stack.push_back(l); break; }   // TUPLE / LIST
        case 0x85: { int a = pop(); int l = A.add(1); A.nodes[l].items = {a}; stack.push_back(l); break; }             // TUPLE1
        case 0x86: { int b = pop(), a = pop(); int l = A.add(1); A.nodes[l].items = {a, b}; stack.push_back(l); break; }
        case 0x87: { int c = pop(), b = pop(), a = pop(); int l = A.add(1); A.nodes[l].items = {a, b, c}; stack.push_back(l); break; }
        case 'd': {                                               // DICT
            auto items = pop_mark();
            if(items.size() % 2) throw Error("odd DICT");
            int o = A.add(2);
            for(size_t i = 0; i < items.size(); i += 2) A.set(o, A.key_of(items[i]), items[i + 1]);
            stack.push_back(o);
            break;
        }
        default: {
            char b[64];
            std::snprintf(b, sizeof b, "pickle: unsupported opcode 0x%02x", op);
            throw Error(b);
        }
        }
    }
}

inline J load_file(const std::string &path) {
    std::ifstream f(path, std::ios::binary);
    if(!f) throw Error("cannot open " + path);
    std::stringstream ss;
    ss << f.rdbuf();
    return loads(ss.str());
}

}  // namespace pickle
}  // namespace otr

#endif
