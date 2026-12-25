// SPDX-License-Identifier: GPL-3.0-or-later
#include "ext_exit.h"

#include <algorithm>
#include <cmath>

namespace osa {

namespace {
Px scaled(Px p, double f) { return static_cast<Px>(std::llround(static_cast<double>(p) * f)); }
std::string usd(Px p) { return J(dollars(p)).dump(); }
}  // namespace

J ExtExitPrice::record() const {
  J r{{"reference", reference}, {"anchor", anchor}, {buy ? "ceiling" : "floor", bound}, {"suspect", suspect}};
  if(prior > 0) r["prior_close"] = prior;
  if(!note.empty()) r["note"] = note;
  return r;
}

ExtExitPrice ext_exit_assess(Side side, Px reference, Px prior_close, const ExtExitSettings &s) {
  ExtExitPrice p;
  p.buy = side == Side::Buy || side == Side::Cover;
  p.reference = reference > 0 ? reference : 0;
  p.prior = prior_close > 0 ? prior_close : 0;
  if(!s.reprice) return p;   // no band (the old OSA without ext_flatten_reprice)
  double band = s.band_pct / 100.0;
  if(!p.buy) {
    p.anchor = std::max(p.reference, p.prior);   // the old OSA: max of (the reference, the prior close)
    if(p.anchor > 0) p.bound = tick_round(scaled(p.anchor, 1.0 - band));
    if(p.reference > 0 && p.bound > 0 && p.reference < p.bound) {
      p.suspect = true;
      p.note = "the last " + usd(p.reference) + " is " +
               std::to_string(static_cast<int>(std::lround(100.0 * (1.0 - static_cast<double>(p.reference) / p.anchor)))) +
               " % under " + usd(p.anchor) + ": suspect, the floor " + usd(p.bound) + " stands (sell by hand if the drop is real)";
    }
  } else {
    p.anchor = p.reference > 0 && p.prior > 0 ? std::min(p.reference, p.prior) : std::max(p.reference, p.prior);
    if(p.anchor > 0) p.bound = tick_round(scaled(p.anchor, 1.0 + band));
    if(p.reference > 0 && p.bound > 0 && p.reference > p.bound) {
      p.suspect = true;
      p.note = "the last " + usd(p.reference) + " is " +
               std::to_string(static_cast<int>(std::lround(100.0 * (static_cast<double>(p.reference) / p.anchor - 1.0)))) +
               " % over " + usd(p.anchor) + ": suspect, the ceiling " + usd(p.bound) + " stands (cover by hand if the rise is real)";
    }
  }
  return p;
}

ExtExitStep ext_exit_step(const ExtExitPrice &p, int step, const ExtExitSettings &s) {
  ExtExitStep r;
  if(p.reference <= 0) return r;
  double sgn = p.buy ? 1.0 : -1.0;   // a sale goes down the ladder, a buy up
  Px target = scaled(p.reference, 1.0 + sgn * s.slippage_pct / 100.0);
  if(!s.reprice) {
    r.limit = std::max<Px>(tick_round(target), 1);
    return r;
  }
  auto clamp = [&](Px x) {
    if(p.bound > 0) x = p.buy ? std::min(x, p.bound) : std::max(x, p.bound);
    return std::max<Px>(tick_round(x), 1);   // the old OSA: never under 0.0001
  };
  const std::vector<double> &lad = s.ladder_pct;
  if(step < static_cast<int>(lad.size())) {
    r.limit = clamp(scaled(target, 1.0 + sgn * lad[static_cast<size_t>(step)] / 100.0));
    return r;
  }
  // the old OSA FlattenPrice::final_price: base - max(base x final_pct %, final_cents), at most base x (1 - last step %)
  double last = lad.empty() ? 0.0 : lad.back();
  Px off = std::max(scaled(target, s.final_pct / 100.0), px(s.final_cents));
  Px fin = p.buy ? std::max(target + off, scaled(target, 1.0 + last / 100.0)) : std::min(target - off, scaled(target, 1.0 - last / 100.0));
  r.limit = clamp(fin);
  r.final = true;
  return r;
}

bool ext_exit_final_due(Ts now, const ExtExitSettings &s) {
  cal::Session ss = cal::session_at(now);
  if(ss == cal::Session::Regular) return false;
  if(ss == cal::Session::Closed) return true;   // past the post-market (or a closed day): the final limit at once
  cal::EtTime e = cal::to_et(now);
  Ts end = cal::from_et(e.date, cal::session_end_minute(e.date, ss));
  return now + s.ladder_sec >= end - s.final_lead_sec;
}

}  // namespace osa
