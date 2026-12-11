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

// np_random.h: numpy 1.26's default_rng(seed) (SeedSequence -> PCG64) and Generator.choice(a, size, replace=False),
// draw for draw, so a C++ port that samples with a fixed seed picks the same rows as the Python (the analog study's
// per-day query sample and its random control). Checked by `osa_analogs rng-check` against recorded numpy output
// (automate/tests/run_osa_analogs_tests.sh).

#ifndef OSA_ANALOGS_NP_RANDOM_H
#define OSA_ANALOGS_NP_RANDOM_H

#include <cstdint>
#include <stdexcept>
#include <vector>

namespace osa_np {

// numpy.random.SeedSequence(entropy).generate_state(n_words32) for a non-negative integer entropy below 2**64
inline std::vector<uint32_t> seed_sequence(uint64_t entropy, size_t n_words32) {
    const uint32_t INIT_A = 0x43b0d7e5, MULT_A = 0x931e8875, INIT_B = 0x8b51f9dd, MULT_B = 0x58f38ded;
    const uint32_t MIX_MULT_L = 0xca01f9dd, MIX_MULT_R = 0x4973f715;
    const int XSHIFT = 16;
    std::vector<uint32_t> ent;                       // _coerce_to_uint32_array: little-endian 32 bit words
    if(entropy == 0) ent.push_back(0);
    while(entropy) { ent.push_back((uint32_t)(entropy & 0xffffffffu)); entropy >>= 32; }
    const size_t POOL = 4;
    uint32_t hash_const = INIT_A;
    auto hashmix = [&](uint32_t value) {
        value ^= hash_const;
        hash_const *= MULT_A;
        value *= hash_const;
        value ^= value >> XSHIFT;
        return value;
    };
    auto mix = [&](uint32_t x, uint32_t y) {
        uint32_t r = MIX_MULT_L * x - MIX_MULT_R * y;
        r ^= r >> XSHIFT;
        return r;
    };
    std::vector<uint32_t> pool(POOL);
    for(size_t i = 0; i < POOL; i++) pool[i] = hashmix(i < ent.size() ? ent[i] : 0u);
    for(size_t s = 0; s < POOL; s++)
        for(size_t d = 0; d < POOL; d++)
            if(s != d) pool[d] = mix(pool[d], hashmix(pool[s]));
    for(size_t s = POOL; s < ent.size(); s++)
        for(size_t d = 0; d < POOL; d++) pool[d] = mix(pool[d], hashmix(ent[s]));
    std::vector<uint32_t> out(n_words32);
    uint32_t hb = INIT_B;
    for(size_t i = 0; i < n_words32; i++) {
        uint32_t v = pool[i % POOL];
        v ^= hb;
        hb *= MULT_B;
        v *= hb;
        v ^= v >> XSHIFT;
        out[i] = v;
    }
    return out;
}

// PCG64 (XSL-RR 128/64) with numpy's 32 bit buffering
struct PCG64 {
    unsigned __int128 state = 0, inc = 0;
    bool has_uint32 = false;
    uint32_t uinteger = 0;
    static constexpr unsigned __int128 MULT = ((unsigned __int128)2549297995355413924ULL << 64) | 4865540595714422341ULL;
    void step() { state = state * MULT + inc; }
    uint64_t next64() {
        step();
        uint64_t hi = (uint64_t)(state >> 64), lo = (uint64_t)state;
        uint64_t x = hi ^ lo;
        unsigned rot = (unsigned)(hi >> 58);
        return (x >> rot) | (x << ((64 - rot) & 63));
    }
    uint32_t next32() {
        if(has_uint32) { has_uint32 = false; return uinteger; }
        uint64_t n = next64();
        has_uint32 = true;
        uinteger = (uint32_t)(n >> 32);
        return (uint32_t)(n & 0xffffffffu);
    }
    explicit PCG64(uint64_t seed) {
        std::vector<uint32_t> w = seed_sequence(seed, 8);        // generate_state(4, uint64)
        uint64_t v[4];
        for(int i = 0; i < 4; i++) v[i] = (uint64_t)w[2 * i] | ((uint64_t)w[2 * i + 1] << 32);
        unsigned __int128 s = ((unsigned __int128)v[0] << 64) | v[1], q = ((unsigned __int128)v[2] << 64) | v[3];
        state = 0;
        inc = (q << 1) | 1;
        step();
        state += s;
        step();
    }
    // random_bounded_uint64(off 0, rng, mask 0, use_masked false): Lemire's method
    uint64_t bounded(uint64_t rng) {
        if(rng == 0) return 0;
        if(rng <= 0xffffffffULL) {
            if(rng == 0xffffffffULL) return next32();
            uint32_t rng_excl = (uint32_t)rng + 1;
            uint64_t m = (uint64_t)next32() * rng_excl;
            uint32_t leftover = (uint32_t)m;
            if(leftover < rng_excl) {
                uint32_t threshold = (uint32_t)((0xffffffffu - (uint32_t)rng) % rng_excl);
                while(leftover < threshold) { m = (uint64_t)next32() * rng_excl; leftover = (uint32_t)m; }
            }
            return m >> 32;
        }
        if(rng == 0xffffffffffffffffULL) return next64();
        uint64_t rng_excl = rng + 1;
        unsigned __int128 m = (unsigned __int128)next64() * rng_excl;
        uint64_t leftover = (uint64_t)m;
        if(leftover < rng_excl) {
            uint64_t threshold = (0xffffffffffffffffULL - rng) % rng_excl;
            while(leftover < threshold) { m = (unsigned __int128)next64() * rng_excl; leftover = (uint64_t)m; }
        }
        return (uint64_t)(m >> 64);
    }
    void shuffle_int(int64_t n, int64_t first, int64_t *data) {
        for(int64_t i = n - 1; i >= first; i--) {
            int64_t j = (int64_t)bounded((uint64_t)i);
            int64_t t = data[j]; data[j] = data[i]; data[i] = t;
        }
    }
    // Generator.choice(pop_size, size, replace=False, shuffle=True): the positions drawn (index into a)
    std::vector<int64_t> choice(int64_t pop, int64_t size) {
        if(size > pop || size < 0) throw std::runtime_error("choice: size larger than the population");
        std::vector<int64_t> idx;
        if(size == 0) return idx;
        const int64_t cutoff = 50;
        if(pop > 10000 && size > pop / cutoff) {                     // tail shuffle
            std::vector<int64_t> all((size_t)pop);
            for(int64_t i = 0; i < pop; i++) all[(size_t)i] = i;
            shuffle_int(pop, pop - size > 1 ? pop - size : 1, all.data());
            idx.assign(all.begin() + (pop - size), all.end());
            return idx;
        }
        idx.resize((size_t)size);                                     // Floyd's algorithm with a hash set
        uint64_t set_size = (uint64_t)(1.2 * (double)size);
        uint64_t mask = set_size;
        for(int sh : {1, 2, 4, 8, 16, 32}) mask |= mask >> sh;
        set_size = 1 + mask;
        std::vector<uint64_t> hs((size_t)set_size, ~0ULL);
        for(int64_t j = pop - size; j < pop; j++) {
            uint64_t val = bounded((uint64_t)j);
            uint64_t loc = val & mask;
            while(hs[loc] != ~0ULL && hs[loc] != val) loc = (loc + 1) & mask;
            if(hs[loc] == ~0ULL) { hs[loc] = val; idx[(size_t)(j - pop + size)] = (int64_t)val; }
            else {
                loc = (uint64_t)j & mask;
                while(hs[loc] != ~0ULL) loc = (loc + 1) & mask;
                hs[loc] = (uint64_t)j;
                idx[(size_t)(j - pop + size)] = j;
            }
        }
        shuffle_int(size, 1, idx.data());
        return idx;
    }
};

}  // namespace osa_np

#endif
