// SPDX-License-Identifier: GPL-3.0-or-later
// hold_ind.h: the daily indicators of the TAM / FAM models, computed exactly as the old OSA computes them (pandas' ewm
// and rolling mean loops, numpy's pairwise mean), so the scores, levels and plan prices in the contract files come
// out to the last bit: ATR, +DI / -DI, ADX, RSI (Wilder smoothing as ewm alpha 1/14), MACD 12/26/9, the Parabolic SAR
// trend, the 21 day EMA, the 50 / 200 day averages. Only what the hold models read (the old OSA osa_core_lib.h
// indicators() also made VWAP, EMA 9 / 20 and its own SMAs: not used by TAM / FAM, not ported).
#ifndef OSA_HDATA_HOLD_IND_H
#define OSA_HDATA_HOLD_IND_H

#include <cstddef>
#include <vector>

namespace osa::hdata {

using Col = std::vector<double>;

Col ewm(const Col &x, double alpha);           // Series.ewm(alpha, adjust=False).mean()
Col ewm_span(const Col &x, double span);       // alpha = 2 / (span + 1)
Col roll_mean(const Col &x, size_t w);         // Series.rolling(w).mean(), Kahan compensated as pandas
double np_mean(const Col &v);                  // Series.mean() (skipna), numpy's pairwise sum
Col slice(const Col &v, long a, long b);       // v[a:b] with Python's negative indices
double smax(const Col &v);                     // Series.max(): NaN when empty
double smin(const Col &v);

struct Ind {
  Col macd, macd_signal, rsi, atr, plus_di, minus_di, adx;
  std::vector<int> sar_trend;                  // +1 / -1
};
Ind indicators(const Col &h, const Col &l, const Col &c);

}  // namespace osa::hdata

#endif
