# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The daily indicators of the TAM / FAM models, computed as pandas computes them (ewm and rolling mean loops,
numpy's pairwise mean), so the scores, levels and plan prices in the contract files come out to the last bit: ATR,
+DI / -DI, ADX, RSI (Wilder smoothing as ewm alpha 1/14), MACD 12/26/9, the Parabolic SAR trend, the EMAs and the
simple averages. Only what the hold models read."""
import math

NAN = float("nan")


def _nan(x):
    return x != x


def ewm(x, alpha):
    """Series.ewm(alpha, adjust=False).mean()"""
    n = len(x)
    out = [NAN] * n
    if not n:
        return out
    old_wt_factor = 1.0 - alpha
    new_wt = alpha
    old_wt = 1.0
    weighted = x[0]
    out[0] = weighted
    for i in range(1, n):
        cur = x[i]
        obs = cur == cur
        if weighted == weighted:
            old_wt *= old_wt_factor
            if obs:
                if weighted != cur:
                    weighted = old_wt * weighted + new_wt * cur
                    weighted /= (old_wt + new_wt)
                old_wt = 1.0
        elif obs:
            weighted = cur
        out[i] = weighted
    return out


def ewm_span(x, span):
    return ewm(x, 2.0 / (span + 1.0))


def roll_mean(x, w):
    """Series.rolling(w).mean(), Kahan compensated as pandas"""
    n = len(x)
    out = [NAN] * n
    st = {"sum": 0.0, "ca": 0.0, "cr": 0.0, "prev": NAN, "nobs": 0, "neg": 0, "same": 0}

    def add(v):
        if v != v:
            return
        st["nobs"] += 1
        y = v - st["ca"]
        t = st["sum"] + y
        st["ca"] = t - st["sum"] - y
        st["sum"] = t
        if math.copysign(1.0, v) < 0:
            st["neg"] += 1
        if v == st["prev"]:
            st["same"] += 1
        else:
            st["same"] = 1
        st["prev"] = v

    def rem(v):
        if v != v:
            return
        st["nobs"] -= 1
        y = -v - st["cr"]
        t = st["sum"] + y
        st["cr"] = t - st["sum"] - y
        st["sum"] = t
        if math.copysign(1.0, v) < 0:
            st["neg"] -= 1

    for i in range(n):
        s = i + 1 - w if i + 1 >= w else 0
        if i == 0:
            st.update(prev=x[0], same=0, sum=0.0, ca=0.0, cr=0.0, neg=0, nobs=0)
            add(x[i])
        else:
            prev_s = i - w if i >= w else 0
            for j in range(prev_s, s):
                rem(x[j])
            add(x[i])
        nobs = st["nobs"]
        if nobs >= w and nobs > 0:
            r = st["sum"] / nobs
            if st["same"] >= nobs:
                r = st["prev"]
            elif st["neg"] == 0 and r < 0:
                r = 0.0
            elif st["neg"] == nobs and r > 0:
                r = 0.0
            out[i] = r
    return out


def _pairwise_sum_np(a, lo, n):
    if n < 8:
        r = 0.0
        for i in range(n):
            r += a[lo + i]
        return r
    if n <= 128:
        r = [a[lo + j] for j in range(8)]
        i = 8
        end = n - (n % 8)
        while i < end:
            for j in range(8):
                r[j] += a[lo + i + j]
            i += 8
        res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]))
        while i < n:
            res += a[lo + i]
            i += 1
        return res
    n2 = n // 2
    n2 -= n2 % 8
    return _pairwise_sum_np(a, lo, n2) + _pairwise_sum_np(a, lo + n2, n - n2)


def np_mean(v):
    """Series.mean() (skipna), numpy's pairwise sum"""
    x = [d if d == d else 0.0 for d in v]
    n = sum(1 for d in v if d == d)
    return _pairwise_sum_np(x, 0, len(x)) / n if n else NAN


def slice_(v, a, b):
    """v[a:b] with Python's negative indices"""
    return v[a:b]


def smax(v):
    """Series.max(): NaN when empty"""
    m = NAN
    for x in v:
        if x == x and (m != m or x > m):
            m = x
    return m


def smin(v):
    m = NAN
    for x in v:
        if x == x and (m != m or x < m):
            m = x
    return m


def _psar_trend(high, low, close):
    init_af, af_step, max_af = 0.02, 0.02, 0.2
    n = len(close)
    tr = [0] * n
    if not n:
        return tr
    trend = 1 if (n > 1 and close[1] >= close[0]) else -1
    sar = low[0] if trend == 1 else high[0]
    ep = high[0] if trend == 1 else low[0]
    af = init_af
    tr[0] = trend
    for i in range(1, n):
        sar = sar + af * (ep - sar)
        if trend == 1:
            sar = min(sar, low[i - 1], low[i - 2] if i >= 2 else low[i - 1])
            if low[i] < sar:
                trend, sar, ep, af = -1, ep, low[i], init_af
            elif high[i] > ep:
                ep = high[i]
                af = min(af + af_step, max_af)
        else:
            sar = max(sar, high[i - 1], high[i - 2] if i >= 2 else high[i - 1])
            if high[i] > sar:
                trend, sar, ep, af = 1, ep, high[i], init_af
            elif low[i] < ep:
                ep = low[i]
                af = min(af + af_step, max_af)
        tr[i] = trend
    return tr


class Ind:
    pass


def indicators(h, l, c):
    n = len(c)
    r = Ind()
    fast, slow = ewm_span(c, 12), ewm_span(c, 26)
    r.macd = [fast[i] - slow[i] for i in range(n)]
    r.macd_signal = ewm_span(r.macd, 9)
    gain, loss = [NAN] * n, [NAN] * n
    for i in range(1, n):
        d = c[i] - c[i - 1]
        gain[i] = d if d > 0 else 0.0
        loss[i] = -d if d < 0 else 0.0
    ag, al = ewm(gain, 1.0 / 14), ewm(loss, 1.0 / 14)
    r.rsi = [100.0 if al[i] == 0 else 100 - 100 / (1 + ag[i] / al[i]) for i in range(n)]
    pdm, mdm, trr = [0.0] * n, [0.0] * n, [NAN] * n
    for i in range(n):
        if i > 0:
            up, down = h[i] - h[i - 1], -(l[i] - l[i - 1])
            pdm[i] = up if (up > down and up > 0) else 0.0
            mdm[i] = down if (down > up and down > 0) else 0.0
            pc = c[i - 1]
            trr[i] = _cmax3(h[i] - l[i], abs(h[i] - pc), abs(l[i] - pc))
        else:
            trr[i] = h[i] - l[i]
    atr = ewm(trr, 1.0 / 14)
    ps, ms = ewm(pdm, 1.0 / 14), ewm(mdm, 1.0 / 14)
    r.plus_di, r.minus_di, dx = [NAN] * n, [NAN] * n, [NAN] * n
    for i in range(n):
        a = NAN if atr[i] == 0 else atr[i]
        r.plus_di[i] = 100 * ps[i] / a
        r.minus_di[i] = 100 * ms[i] / a
        s = r.plus_di[i] + r.minus_di[i]
        if s == 0:
            s = NAN
        dx[i] = 100 * abs(r.plus_di[i] - r.minus_di[i]) / s
    r.adx = ewm(dx, 1.0 / 14)
    r.atr = atr
    r.sar_trend = _psar_trend(h, l, c)
    for col, k in ((r.macd, 33), (r.macd_signal, 33), (r.rsi, 13), (r.atr, 13), (r.adx, 27), (r.plus_di, 27),
                   (r.minus_di, 27)):
        for i in range(min(k, n)):
            col[i] = NAN
    return r


def _cmax3(a, b, c):
    """std::max({a, b, c}): the first largest (a NaN compares false)"""
    m = a
    if m < b:
        m = b
    if m < c:
        m = c
    return m
