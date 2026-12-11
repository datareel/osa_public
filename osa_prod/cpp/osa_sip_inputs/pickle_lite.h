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
// pickle_lite.h: read the plain-data pickles of the SIP disk cache
// (datacache.DiskCache: {'fetched': float, 'symbol': str, 'value': ...},
// protocol 4) into JSON: dicts, lists, tuples, str, int, float, bool,
// None. Shared references (MEMOIZE / BINGET) keep their identity while
// reading, as Python's unpickler does. Any other opcode (an object, bytes,
// a class) fails the read: the caller treats it as no cache entry.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_INPUTS_PICKLE_LITE_H
#define OSA_SIP_INPUTS_PICKLE_LITE_H

#include <cstdint>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace sipinputs {

struct PNode;
using PRef = std::shared_ptr<PNode>;
struct PNode {
  enum Kind { Null, Bool, Int, Float, Str, List, Dict, Mark } kind = Null;
  bool b = false;
  int64_t i = 0;
  double f = 0;
  std::string s;
  std::vector<PRef> items;                         // List
  std::vector<std::pair<PRef, PRef>> pairs;        // Dict (insertion order; a repeated key replaces its value)
};

inline nlohmann::ordered_json pnode_json(const PRef &n, int depth = 0) {
  using J = nlohmann::ordered_json;
  if(!n || depth > 64) return J();
  switch(n->kind) {
    case PNode::Null: return J();
    case PNode::Bool: return J(n->b);
    case PNode::Int: return J(n->i);
    case PNode::Float: return J(n->f);
    case PNode::Str: return J(n->s);
    case PNode::List: { J a = J::array(); for(auto &x : n->items) a.push_back(pnode_json(x, depth + 1)); return a; }
    case PNode::Dict: {
      J o = J::object();
      for(auto &kv : n->pairs) {
        std::string k = kv.first && kv.first->kind == PNode::Str ? kv.first->s : pnode_json(kv.first, depth + 1).dump();
        o[k] = pnode_json(kv.second, depth + 1);
      }
      return o;
    }
    default: return J();
  }
}

// the whole pickle as JSON; false (why in err) on anything it does not read
inline bool read_pickle(const std::string &data, nlohmann::ordered_json &out, std::string &err) {
  std::vector<PRef> stack, memo;
  size_t p = 0;
  auto need = [&](size_t n) { if(p + n > data.size()) throw std::runtime_error("truncated"); };
  auto u8 = [&]() { need(1); return (uint8_t)data[p++]; };
  auto le = [&](int n) { need((size_t)n); uint64_t v = 0; for(int k = 0; k < n; k++) v |= (uint64_t)(uint8_t)data[p + k] << (8 * k); p += (size_t)n; return v; };
  auto mk = [](PNode::Kind k) { auto n = std::make_shared<PNode>(); n->kind = k; return n; };
  auto pop_mark = [&]() {
    size_t m = stack.size();
    while(m > 0 && stack[m - 1]->kind != PNode::Mark) m--;
    if(m == 0) throw std::runtime_error("no mark");
    std::vector<PRef> got(stack.begin() + (long)m, stack.end());
    stack.resize(m - 1);
    return got;
  };
  auto top = [&]() { if(stack.empty()) throw std::runtime_error("empty stack"); return stack.back(); };
  auto set_item = [&](const PRef &d, const PRef &k, const PRef &v) {
    if(d->kind != PNode::Dict) throw std::runtime_error("SETITEM on a non-dict");
    for(auto &kv : d->pairs)
      if(kv.first->kind == k->kind && kv.first->s == k->s && kv.first->i == k->i) { kv.second = v; return; }
    d->pairs.push_back({k, v});
  };
  auto str = [&](size_t n) { need(n); auto s = mk(PNode::Str); s->s = data.substr(p, n); p += n; stack.push_back(s); };
  try {
    for(;;) {
      uint8_t op = u8();
      switch(op) {
        case 0x80: u8(); break;                                     // PROTO
        case 0x95: le(8); break;                                    // FRAME
        case '}': stack.push_back(mk(PNode::Dict)); break;          // EMPTY_DICT
        case ']': stack.push_back(mk(PNode::List)); break;          // EMPTY_LIST
        case ')': stack.push_back(mk(PNode::List)); break;          // EMPTY_TUPLE (a list in JSON)
        case '(': stack.push_back(mk(PNode::Mark)); break;          // MARK
        case 't': { auto it = pop_mark(); auto l = mk(PNode::List); l->items = it; stack.push_back(l); break; }   // TUPLE
        case 0x85: case 0x86: case 0x87: {                          // TUPLE1..3
          size_t n = op - 0x84;
          if(stack.size() < n) throw std::runtime_error("short stack");
          auto l = mk(PNode::List);
          l->items.assign(stack.end() - (long)n, stack.end());
          stack.resize(stack.size() - n);
          stack.push_back(l);
          break;
        }
        case 'e': { auto it = pop_mark(); auto l = top(); if(l->kind != PNode::List) throw std::runtime_error("APPENDS"); for(auto &x : it) l->items.push_back(x); break; }
        case 'a': { auto x = top(); stack.pop_back(); auto l = top(); if(l->kind != PNode::List) throw std::runtime_error("APPEND"); l->items.push_back(x); break; }
        case 'u': { auto it = pop_mark(); if(it.size() % 2) throw std::runtime_error("SETITEMS"); auto d = top(); for(size_t k = 0; k < it.size(); k += 2) set_item(d, it[k], it[k + 1]); break; }
        case 's': { auto v = top(); stack.pop_back(); auto k = top(); stack.pop_back(); set_item(top(), k, v); break; }
        case 0x8c: str(u8()); break;                                // SHORT_BINUNICODE
        case 'X': str((size_t)le(4)); break;                        // BINUNICODE
        case 0x8d: str((size_t)le(8)); break;                       // BINUNICODE8
        case 0x94: memo.push_back(top()); break;                    // MEMOIZE
        case 'h': { size_t k = u8(); if(k >= memo.size()) throw std::runtime_error("memo"); stack.push_back(memo[k]); break; }
        case 'j': { size_t k = (size_t)le(4); if(k >= memo.size()) throw std::runtime_error("memo"); stack.push_back(memo[k]); break; }
        case 'G': {                                                 // BINFLOAT (big endian)
          need(8); uint64_t v = 0; for(int k = 0; k < 8; k++) v = (v << 8) | (uint8_t)data[p + k]; p += 8;
          double d; std::memcpy(&d, &v, 8); auto n = mk(PNode::Float); n->f = d; stack.push_back(n); break;
        }
        case 'J': { auto n = mk(PNode::Int); n->i = (int32_t)(uint32_t)le(4); stack.push_back(n); break; }   // BININT
        case 'K': { auto n = mk(PNode::Int); n->i = u8(); stack.push_back(n); break; }                       // BININT1
        case 'M': { auto n = mk(PNode::Int); n->i = (int64_t)le(2); stack.push_back(n); break; }             // BININT2
        case 0x8a: {                                                // LONG1 (up to 8 bytes)
          size_t n = u8();
          if(n > 8) throw std::runtime_error("long int");
          uint64_t v = n ? le((int)n) : 0;
          if(n && n < 8 && (v >> (8 * n - 1)) & 1) v |= ~0ULL << (8 * n);   // sign
          auto x = mk(PNode::Int); x->i = (int64_t)v; stack.push_back(x); break;
        }
        case 'N': stack.push_back(mk(PNode::Null)); break;
        case 0x88: { auto n = mk(PNode::Bool); n->b = true; stack.push_back(n); break; }
        case 0x89: { auto n = mk(PNode::Bool); n->b = false; stack.push_back(n); break; }
        case '.': {                                                 // STOP
          if(stack.size() != 1) throw std::runtime_error("bad stack at STOP");
          out = pnode_json(stack.back());
          return true;
        }
        default: { char b[48]; snprintf(b, sizeof(b), "unsupported opcode 0x%02x", op); throw std::runtime_error(b); }
      }
    }
  } catch(const std::exception &e) { err = e.what(); return false; }
}

}  // namespace sipinputs

#endif
