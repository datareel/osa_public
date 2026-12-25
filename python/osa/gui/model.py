# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""What the windows show, read from the twin's own files, with no GUI code (the tests run it with no display). A
window only draws these rows.

Every reader is read only and fail safe: a missing file is "no data" (a note), never an error dialog; JSON lines are
read with read_jsonl (a torn last line skipped). The one place a window writes:
  * core.json, through save_core_text / set_core_enabled: the text is checked by the SAME loader the manager uses
    (load_core_config + CoreHost's rules: the folder name, virtual only) and written with atomic_write; a refused text
    leaves the file as it was. The manager picks the change up on its next cycle; nothing is restarted.
  * a manual order request (manual_order/1), through write_manual_request: one JSON file written atomically to
    cores/<core>/manual/requests/<id>.json. The manager runs it through the core's normal risk gate on its next cycle
    and moves it to manual/done/<id>.json with a result. The window never talks to a broker.
Files read (under the data dir): var/manager_status.json, var/manager.pid, var/alerts.jsonl, cores/registry.json,
cores/<c>/core.json, cores/<c>/var/status.json, cores/<c>/var/config_journal.jsonl,
cores/<c>/<day>/{journal,decisions,inputs}.jsonl and summary.json, cores/<c>/hold/{status.json,book.json,
journal.jsonl}, cores/<c>/manual/{requests,done}/*.json. The engine's SIP report and validation CSVs are read from its
data dir, read only."""
import json
import math
import os
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import dollars, px, side_name
from osa.broker.broker import Purpose, order_type_name, purpose_name
from osa.cores.ai_memory import strict_loads
from osa.cores.core_host import VIRTUAL_ONLY, content_hash
from osa.data.provider_chain import NONE as LEVEL_NONE, PASS as LEVEL_PASS, read_service_rows, row_text
from osa.manager.health import count_refusals
from osa.report import scorecard as S
from osa.report.gate import read_gate
from osa.report.ready_guard import read_ready_block, read_ready_latest, ready_line
from osa.settings.settings import CoreConfig, is_hold_model, load_core_config
from osa.store.market_source import csv_rows
from osa.trading.session import Session

NAN = float("nan")


# ---------------- small helpers ----------------

def jdump(v):
    """A JSON value as the engine's dump() writes it (compact, keys sorted)."""
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def js(j, k):
    """A field as text: a string as it is, null or missing "", anything else its JSON."""
    if not isinstance(j, dict) or k not in j or j[k] is None:
        return ""
    v = j[k]
    return v if isinstance(v, str) else jdump(v)


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def jd(j, k, d=0.0):
    return float(j[k]) if isinstance(j, dict) and _isnum(j.get(k)) else d


def jll(j, k, d=0):
    return int(j[k]) if isinstance(j, dict) and _isnum(j.get(k)) else d


def pxd(j, k):
    """A Px field (1/10000 dollar) as dollars."""
    return dollars(jll(j, k))


def hhmmss(iso):
    return iso[11:19] if len(iso) >= 19 else iso


def mtime_of(p):
    try:
        return int(os.stat(p).st_mtime)
    except OSError:
        return 0


def jsonl(path):
    return [r for r in json_io.read_jsonl(path)[0] if isinstance(r, dict)]


def default_data_dir():
    """$OSA_PUBLIC_DATA, else <home>/osa_public_data."""
    v = os.environ.get("OSA_PUBLIC_DATA", "")
    return v or os.path.join(os.path.expanduser("~"), "osa_public_data")


def default_osa_data_dir():
    """$OSA_PUBLIC_OSA_DATA (the engine's data, read only), else <home>/osa_data."""
    v = os.environ.get("OSA_PUBLIC_OSA_DATA", "")
    return v or os.path.join(os.path.expanduser("~"), "osa_data")


def core_file(data, core):
    return os.path.join(data, "cores", core, "core.json")


def day_folder(data, core, day):
    return os.path.join(data, "cores", core, day)


def today_et(now):
    return cal.iso(cal.to_et(now).date)


def money(v):
    """1,234.56 / -12.30 (a value under half a cent is 0.00)."""
    s = "{:,.2f}".format(abs(v))
    return ("-" if v < 0 and abs(v) >= 0.005 else "") + s


def num(v, decimals):
    if v is None or not math.isfinite(v):
        return "-"
    return "%.*f" % (decimals, v)


def join(v, sep):
    return sep.join(v)


# ---------------- cores ----------------

def production_core(data):
    j, _ = json_io.read_json(os.path.join(data, "cores", "registry.json"))
    return js(j, "production") if isinstance(j, dict) else ""


def list_cores(data):
    """Every folder under cores/ with a core.json (the registry's production core first, then by name)."""
    base = os.path.join(data, "cores")
    try:
        names = os.listdir(base)
    except OSError:
        return []
    out = sorted(n for n in names if os.path.isdir(os.path.join(base, n)) and os.path.exists(os.path.join(base, n, "core.json")))
    prod = production_core(data)
    if prod in out:
        out.remove(prod)
        out.insert(0, prod)
    return out


def core_days(data, core):
    """The core's day folders (YYYY-MM-DD), newest first."""
    base = os.path.join(data, "cores", core)
    try:
        names = os.listdir(base)
    except OSError:
        return []
    out = [n for n in names if len(n) == 10 and os.path.isdir(os.path.join(base, n)) and cal.parse_date(n) is not None]
    return sorted(out, reverse=True)


@dataclass
class CheckResult:
    ok: bool = False
    errors: list = field(default_factory=list)
    cfg: object = None


def check_core_text(core, text):
    """The manager's own check of a core.json text (CoreHost.begin_cycle): valid JSON, load_core_config, the name is the
    folder name, virtual only."""
    r = CheckResult()
    try:
        j = strict_loads(text)
    except ValueError:
        r.errors = ["core.json is not valid JSON"]
        return r
    cfg, errs = load_core_config(j)
    if cfg is None:
        r.errors = list(errs)
        return r
    if cfg.name != core:
        r.errors = ['name "%s" is not the folder name "%s"' % (cfg.name, core)]
        return r
    if cfg.run_mode != "virtual":
        r.errors = [VIRTUAL_ONLY % cfg.run_mode]
        return r
    r.ok, r.cfg = True, cfg
    return r


def load_core(data, core):
    """(cfg, why): the core's config as the loader reads it; cfg None when missing or refused."""
    text = json_io.read_text(core_file(data, core))
    if text is None:
        return None, "no core.json"
    r = check_core_text(core, text)
    if not r.ok:
        return None, "; ".join(r.errors)
    return r.cfg, ""


def parse_prices(text):
    """"12.5 14, 16": prices split on spaces or commas; None on anything that is not a number."""
    out = []
    for w in text.replace(",", " ").replace("\t", " ").split(" "):
        if not w:
            continue
        try:
            d = float(w)
        except ValueError:
            return None
        if not math.isfinite(d):
            return None
        out.append(d)
    return out


def core_manual_buys(data, core):
    raw, _ = json_io.read_json(core_file(data, core))
    return isinstance(raw, dict) and isinstance(raw.get("hold"), dict) and raw["hold"].get("manual_buys") is True


def hold_buy_refusal(data, core):
    """Why a hold core takes no manual buy ticket ("" when it does): a tam_rules / fam_rules core in virtual with
    hold.manual_buys true."""
    cfg, why = load_core(data, core)
    if cfg is None:
        return "core %s: its core.json is refused (%s)" % (core, why)
    if cfg.model not in ("tam_rules", "fam_rules"):
        return "manual buys are for tam_rules / fam_rules cores only"
    if cfg.run_mode != "virtual":
        return "manual buys are virtual only"
    if not core_manual_buys(data, core):
        return "this core takes no manual buys (hold.manual_buys is false in its core.json)"
    return ""


# ---------------- the manager ----------------

@dataclass
class ManagerView:
    have: bool = False
    time: str = ""
    age_sec: int = -1
    pid: int = 0
    running: bool = False
    jobs_error: str = ""
    flags: list = field(default_factory=list)
    status: dict = field(default_factory=dict)
    note: str = ""


def _pid_alive(pid):
    try:
        os.kill(pid, 0)   # signal 0: only asks whether it lives
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def read_manager(data, now):
    m = ManagerView()
    j, _ = json_io.read_json(os.path.join(data, "var", "manager_status.json"))
    if not isinstance(j, dict):
        m.note = "no manager status yet (var/manager_status.json)"
    else:
        m.have, m.status = True, j
        m.time = js(j, "time")
        t = cal.parse_time(m.time) if m.time else None
        if t is not None:
            m.age_sec = now - t
        m.jobs_error = js(j, "jobs_error")
        h = j.get("health")
        if isinstance(h, dict) and isinstance(h.get("flags"), list):
            m.flags = [f for f in h["flags"] if isinstance(f, str)]
    pid = json_io.read_text(os.path.join(data, "var", "manager.pid"))
    if pid is not None:
        try:
            m.pid = int(pid.strip().split()[0]) if pid.strip() else 0
        except ValueError:
            m.pid = 0
        m.running = m.pid > 1 and _pid_alive(m.pid)
    return m


@dataclass
class ReadyView:
    have: bool = False
    verdict: str = ""
    blocks_prod: bool = False
    line: str = ""


def read_ready(data, now):
    """The readiness line: the newest run of var/ready/latest.json, and whether a FAIL holds the production core's new
    entries today."""
    v = ReadyView()
    r = read_ready_latest(data)
    today = today_et(now)
    b = read_ready_block(data, today)
    v.blocks_prod = b.block
    if not isinstance(r, dict):
        v.line = "Readiness: no run yet (osa ready)"
        return v
    v.have = True
    v.verdict = r.get("verdict", "") if isinstance(r.get("verdict"), str) else ""
    v.line = "Readiness: " + ready_line(r) + ("" if r.get("day", "") == today else " (not today)")
    if b.block and not r.get("blocks_prod", False):
        v.line += "; PROD new entries held since " + b.run + " (an earlier run today failed)"
    return v


def data_service_flags(data):
    """One text per data service that needs the owner's eye (on a backup, no answer, held)."""
    return [row_text(r) for r in read_service_rows(data) if r.level not in (LEVEL_PASS, LEVEL_NONE)]


@dataclass
class AlertRow:
    time: str = ""
    level: str = ""
    key: str = ""
    text: str = ""


def read_alerts(data, max_=200):
    """The newest `max_` alerts of var/alerts.jsonl, newest first."""
    recs = jsonl(os.path.join(data, "var", "alerts.jsonl"))
    return [AlertRow(js(r, "time"), js(r, "level"), js(r, "key"), js(r, "text")) for r in reversed(recs)][:max_]


# ---------------- a core's card ----------------

@dataclass
class PositionRow:
    core: str = ""
    symbol: str = ""
    state: str = ""      # held | waiting (a hold plan waiting for its entry)
    shares: int = 0
    avg: float = 0.0
    cost: float = 0.0
    stop: float = 0.0
    manual: bool = False


@dataclass
class TicketRow:
    id: str = ""
    symbol: str = ""
    entry_by: str = ""
    shares: int = 0
    limit: float = 0.0
    stop: float = 0.0
    targets: list = field(default_factory=list)


@dataclass
class OrderRow:
    core: str = ""
    symbol: str = ""
    side: str = ""
    type: str = ""
    purpose: str = ""
    tag: str = ""
    placed: str = ""
    qty: int = 0
    limit: float = 0.0
    stop: float = 0.0
    id: int = 0


@dataclass
class ScoreView:
    have: bool = False
    production: bool = False
    day_net: float = 0.0
    week_net: float = 0.0
    day_color: str = ""
    week_color: str = ""
    week: str = ""
    day_finished: bool = False
    week_complete: bool = False
    win_pct: float = NAN
    r10_win_pct: float = NAN
    traded: int = 0
    green: int = 0
    red_streak: int = 0
    longest_red_streak: int = 0
    red_weeks_in_row: int = 0
    gate_status: str = ""
    gate_day: str = ""
    gate_reason: str = ""

    def lines(self):
        out = []
        if not self.have:
            out.append("score: no day to score yet")
        else:
            out.append("day " + ("-" if not self.day_color else S.fmt_dollars(self.day_net) + " " + self.day_color +
                                 ("" if self.day_finished else " (so far)")) +
                       "; win " + S.fmt_pct(self.win_pct) + " %d/%d" % (self.green, self.traded) + "; 10d " +
                       S.fmt_pct(self.r10_win_pct))
            out.append("week of " + self.week + ": " + ("-" if not self.week_color else S.fmt_dollars(self.week_net) +
                                                       " " + self.week_color) + ("" if self.week_complete else " (open)"))
            out.append("red streak %d days (max %d), %d weeks" % (self.red_streak, self.longest_red_streak,
                                                                 self.red_weeks_in_row))
        gl = "not scored yet" if not self.gate_status else "FAIL" if self.gate_status == "fail" else self.gate_status
        if self.gate_day:
            gl += " (" + self.gate_day + ")"
        if self.gate_status == "fail" and self.gate_reason:
            gl += ": " + self.gate_reason
        out.append(("PROD " if self.production else "") + "gate: " + gl)
        return out


def read_core_score(data, core, day):
    """The core's scorecard on its card: computed from the day folders on each read (today's day in progress
    included), the gate from var/gate.json."""
    v = ScoreView()
    v.production = production_core(data) == core
    cfg, _ = load_core(data, core)
    days = S.read_core_days(data, core, day)
    g, _ = read_gate(data, core)
    if g is not None:
        v.gate_status, v.gate_day = g.status, g.day
        v.gate_reason = g.reasons[0] if g.reasons else ""
    if not days:
        return v
    v.have = True
    sc = S.score_days(core, days, day, cfg.trade.max_daily_loss if cfg is not None else NAN)
    if sc.have_today:
        v.day_net, v.day_color, v.day_finished = sc.today.net, sc.today.color(), sc.today.finished
    v.week = S.week_of(day)
    for w in sc.weeks:
        if w.week == v.week:
            v.week_net, v.week_color, v.week_complete = w.net, w.color(), w.complete
    v.win_pct, v.r10_win_pct = sc.win_pct, sc.r10.win_pct
    v.traded, v.green = sc.traded, sc.green
    v.red_streak, v.longest_red_streak, v.red_weeks_in_row = sc.red_streak, sc.longest_red_streak, sc.red_weeks_in_row
    return v


@dataclass
class CoreCard:
    name: str = ""
    model: str = ""
    run_mode: str = ""
    description: str = ""
    day: str = ""
    hold: bool = False
    enabled: bool = False
    config_bad: bool = False
    pending: bool = False
    config_status: str = ""
    has_day: bool = False
    cash: float = 0.0
    realized: float = 0.0
    equity: float = 0.0
    unrealized: float = 0.0
    fills: int = 0
    round_trips: int = 0
    wins: int = 0
    losses: int = 0
    refusals: int = 0
    decisions: int = 0
    next_minute: str = ""
    finished: bool = False
    positions: list = field(default_factory=list)
    working: list = field(default_factory=list)
    tickets: list = field(default_factory=list)
    manual_buys: bool = False
    flags: list = field(default_factory=list)
    note: str = ""
    score: ScoreView = field(default_factory=ScoreView)


def _config_state(data, core, c):
    st, _ = json_io.read_json(os.path.join(data, "cores", core, "var", "status.json"))
    have = isinstance(st, dict)
    raw = None
    try:
        with open(core_file(data, core), "rb") as f:
            raw = f.read()
    except OSError:
        raw = b""
    text = raw.decode("utf-8", "replace")
    now = check_core_text(core, text)
    hx = "%016x" % content_hash(raw)
    if not have:
        c.config_bad = not now.ok
        c.config_status = ("file ok; no status yet (the manager has not read it)" if now.ok
                           else "file refused by the loader: " + "; ".join(now.errors))
        return
    if not st.get("config_ok", True):
        c.config_bad = True
        c.config_status = "REFUSED (keeps its last good config): " + js(st, "config_error")
        return
    if not now.ok:
        c.config_bad = True
        c.config_status = "edited file refused by the loader (the last good config stays): " + "; ".join(now.errors)
        return
    if js(st, "hash") != hx:
        c.pending = True
        c.config_status = "edited: applies on the manager's next cycle"
        return
    c.config_status = "ok, applied " + js(st, "applied_at")


def read_core_card(data, core, day, mgr):
    """day "": the core's newest day folder."""
    c = CoreCard(name=core)
    cfg, why = load_core(data, core)
    raw, _ = json_io.read_json(core_file(data, core))   # the raw file still tells the model when the loader refuses it
    if cfg is not None:
        c.model, c.run_mode, c.description, c.enabled = cfg.model, cfg.run_mode, cfg.description, cfg.enabled
    else:
        c.model, c.run_mode, c.description = js(raw, "model"), js(raw, "run_mode"), js(raw, "description")
        c.enabled = isinstance(raw, dict) and raw.get("enabled", False) is True
    c.hold = c.model in ("tam_rules", "fam_rules", "hold_ai")
    c.manual_buys = c.hold and not hold_buy_refusal(data, core)
    _config_state(data, core, c)
    c.flags = [f for f in mgr.flags if f.startswith("core " + core + ":")]
    if c.hold:
        folder = os.path.join(data, "cores", core, "hold")
        st, _ = json_io.read_json(os.path.join(folder, "status.json"))
        book, _ = json_io.read_json(os.path.join(folder, "book.json"))
        have_st, have_book = isinstance(st, dict), isinstance(book, dict)
        if not have_st and not have_book:
            c.note = "no hold book yet"
            return c
        c.has_day = True
        c.day = js(st, "last_close") or js(st, "last_open")
        sm = st if have_st else (book.get("summary") if isinstance(book.get("summary"), dict) else {})
        c.cash, c.realized, c.equity, c.unrealized = jd(sm, "cash"), jd(sm, "realized"), jd(sm, "equity"), jd(sm, "unrealized")
        if have_book and isinstance(book.get("positions"), dict):
            for _k, p in book["positions"].items():
                plan = p.get("plan") if isinstance(p.get("plan"), dict) else {}
                r = PositionRow(core=core, symbol=js(plan, "product"), shares=jll(p, "shares"),
                                cost=dollars(jll(p, "cost")), stop=pxd(p, "stop"),
                                state="held" if p.get("open", False) else "waiting", manual=plan.get("manual") is True)
                r.avg = r.cost / r.shares if r.shares > 0 else 0.0
                c.positions.append(r)
        if have_book and isinstance(book.get("tickets"), dict):   # the owner's buy tickets not adopted yet
            for k, t in book["tickets"].items():
                c.tickets.append(TicketRow(id=k, symbol=js(t, "product"), shares=jll(t, "shares"), limit=jd(t, "entry_high"),
                                           stop=jd(t, "stop"), entry_by=js(t, "entry_by"),
                                           targets=[jd(x, "price") for x in t.get("targets") or [] if isinstance(x, dict)]))
        if have_book and isinstance(book.get("orders"), list):
            for o in book["orders"]:
                c.working.append(OrderRow(core, js(o, "symbol"), js(o, "side"), js(o, "type"), js(o, "purpose"),
                                          js(o, "tag"), "", jll(o, "qty"), pxd(o, "limit"), pxd(o, "stop"), jll(o, "id")))
        if have_book and isinstance(book.get("closed"), list):
            for x in book["closed"]:
                c.round_trips += 1
                r = jll(x, "realized")
                c.wins += r > 0
                c.losses += r < 0
        for r in jsonl(os.path.join(folder, "journal.jsonl")):
            t = js(r, "type")
            c.fills += t == "fill"
            c.refusals += t == "refused"
        return c
    days = core_days(data, core)
    c.day = day or (days[0] if days else "")
    if c.day:
        c.score = read_core_score(data, core, c.day)
    if not c.day:
        c.note = "no trading day yet"
        return c
    folder = day_folder(data, core, c.day)
    d = cal.parse_date(c.day)
    if not os.path.isdir(folder) or d is None:
        c.note = "no data for " + c.day
        return c
    c.has_day = True
    # the books, rebuilt from the day's journal by the Session's own recovery (the same arithmetic as the manager)
    s = Session(cfg if cfg is not None else CoreConfig(), folder, d)
    rec = s.recover()
    if not rec.ok:
        c.note = "journal: " + rec.why
    ds = s.day_state()
    c.cash, c.realized = dollars(ds.cash), dollars(ds.realized)
    c.equity = c.cash
    for sym in sorted(ds.positions):
        p = ds.positions[sym]
        if p.qty > 0:
            r = PositionRow(core, sym, "held", p.qty, dollars(p.avg()), dollars(p.cost), 0.0)
            c.equity += r.cost
            c.positions.append(r)
    for o in s.open_orders():
        i = o.in_
        c.working.append(OrderRow(core, i.symbol, side_name(i.side), order_type_name(i.type), purpose_name(i.purpose),
                                  i.tag, hhmmss(cal.et_iso(o.placed)), i.qty, dollars(i.limit), dollars(i.stop), o.id))
        if i.purpose == Purpose.Stop:
            for p in c.positions:
                if p.symbol == i.symbol:
                    p.stop = dollars(i.stop)
    for t in ds.closed:
        c.round_trips += 1
        c.wins += t.pnl > 0
        c.losses += t.pnl < 0
    c.fills = sum(1 for r in jsonl(os.path.join(folder, "journal.jsonl")) if js(r, "type") == "fill")
    c.decisions = len(jsonl(os.path.join(folder, "decisions.jsonl")))
    c.refusals, _placed = count_refusals(folder)
    mc = (mgr.status.get("cores") or {}).get(core) if isinstance(mgr.status.get("cores"), dict) else None
    if isinstance(mc, dict):
        if js(mc, "day") == c.day:
            c.next_minute = js(mc, "next_minute")
            c.finished = mc.get("finished", False) is True
        h = mc.get("health")
        if isinstance(h, dict) and h.get("all_refused", False) and not c.flags:
            c.flags.append("every entry refused")
    return c


# ---------------- trades of a day ----------------

@dataclass
class FillRow:
    time: str = ""
    symbol: str = ""
    side: str = ""
    purpose: str = ""
    tag: str = ""
    qty: int = 0
    price: float = 0.0


@dataclass
class TripRow:
    symbol: str = ""
    opened: str = ""
    closed: str = ""
    exit: str = ""
    shares: int = 0
    avg_buy: float = 0.0
    avg_sell: float = 0.0
    pnl: float = 0.0
    open: bool = False


@dataclass
class DayTrades:
    fills: list = field(default_factory=list)
    trips: list = field(default_factory=list)
    realized: float = 0.0
    wins: int = 0
    losses: int = 0
    note: str = ""


class _Open:
    def __init__(self):
        self.qty = self.cost = self.buy_value = self.sell_value = self.pnl = 0
        self.bought = self.sold = 0
        self.opened = self.symbol = self.exit = ""


def _cdiv(a, b):
    """C++ integer division (toward zero)."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def read_day_trades(folder, hold=False):
    """From a day folder's journal.jsonl (a SIP core) or a hold folder's journal.jsonl (hold: prices in dollars); round
    trips use the same average-cost arithmetic as the Session."""
    out = DayTrades()
    path = os.path.join(folder, "journal.jsonl")
    if not os.path.exists(path):
        out.note = "no trades (no journal.jsonl)"
        return out
    opens, order = {}, []
    for r in jsonl(path):
        if js(r, "type") != "fill":
            continue
        price = px(jd(r, "price")) if hold else jll(r, "price")
        f = FillRow(js(r, "time"), js(r, "symbol"), js(r, "side"), js(r, "leg") if hold else js(r, "purpose"), js(r, "tag"),
                    jll(r, "qty"), dollars(price))
        out.fills.append(f)
        key = js(r, "plan_id") if hold and js(r, "plan_id") else f.symbol
        p = opens.setdefault(key, _Open())
        if f.side == "BUY":
            if p.qty == 0:
                p = opens[key] = _Open()
                p.opened, p.symbol = f.time, f.symbol
                order.append(key)
            p.qty += f.qty
            p.cost += price * f.qty
            p.buy_value += price * f.qty
            p.bought += f.qty
            continue
        q = min(f.qty, p.qty)
        if q <= 0:
            continue
        basis = _cdiv(p.cost * q, p.qty)   # the Session's average cost
        p.pnl += price * q - basis
        p.cost -= basis
        p.qty -= q
        p.sold += q
        p.sell_value += price * q
        p.exit = f.purpose
        if p.qty == 0:
            t = TripRow(p.symbol, p.opened, f.time, p.exit, p.bought, dollars(p.buy_value) / p.bought,
                        dollars(p.sell_value) / p.sold, dollars(p.pnl), False)
            out.trips.append(t)
            out.realized += t.pnl
            out.wins += t.pnl > 0
            out.losses += t.pnl < 0
    for k in order:
        p = opens[k]
        if p.qty > 0 and not any(t.opened == p.opened and t.symbol == p.symbol for t in out.trips):
            out.trips.append(TripRow(p.symbol, p.opened, "", "held", p.bought, dollars(p.buy_value) / max(1, p.bought),
                                     dollars(p.sell_value) / p.sold if p.sold else 0.0, dollars(p.pnl), True))
    if not out.fills:
        out.note = "no fills that day"
    return out


# ---------------- the journal of one core's day ----------------

@dataclass
class JournalRow:
    time: str = ""
    source: str = ""   # journal | decision | config | memory
    kind: str = ""
    symbol: str = ""
    text: str = ""
    raw: object = None


def journal_text(r):
    t = js(r, "type")
    if t == "order":
        return (js(r, "side") + " " + js(r, "qty") + " " + js(r, "otype") +
                (" limit " + num(pxd(r, "limit"), 4) if jll(r, "limit") else "") +
                (" stop " + num(pxd(r, "stop"), 4) if jll(r, "stop") else "") + " (" + js(r, "purpose") + ")")
    if t == "fill":
        p = jd(r, "price") if "leg" in r else pxd(r, "price")
        return "%s %s at %s (%s)" % (js(r, "side"), js(r, "qty"), num(p, 4), js(r, "leg") if "leg" in r else js(r, "purpose"))
    if t == "refused":
        return js(r, "purpose") + " refused: " + js(r, "reason")
    if t == "cancel":
        return "order " + js(r, "id") + " cancelled" + (": " + js(r, "why") if js(r, "why") else "")
    if t == "config":
        ch = []
        for x in r.get("changes") or []:
            if isinstance(x, dict):
                ch.append(js(x, "key") + " " + (jdump(x["old"]) if "old" in x else "") + " -> " +
                          (jdump(x["new"]) if "new" in x else ""))
        pre = ("enabled; " if r.get("enabled", True) else "disabled; ") if "enabled" in r else ""
        return pre + ", ".join(ch) + (" (" + js(r, "detail") + ")" if js(r, "detail") else "")
    if t == "snapshot":
        return ("day end: cash " + money(pxd(r, "cash")) + ", realized " + money(pxd(r, "realized")) + ", " +
                js(r, "closed") + " round trips")
    copy = {k: v for k, v in r.items() if k not in ("time", "type", "symbol")}
    return jdump(copy)


def read_core_journal(data, core, day):
    """journal.jsonl + decisions.jsonl of the day + the config journal's records of that day, by time (day "hold": a
    hold core's hold/journal.jsonl, every day, with every config record)."""
    out = []
    hold = day == "hold"
    folder = os.path.join(data, "cores", core, "hold") if hold else day_folder(data, core, day)
    for r in jsonl(os.path.join(folder, "journal.jsonl")):
        t = js(r, "type")
        out.append(JournalRow(js(r, "time"), "config" if t == "config" else "journal", t, js(r, "symbol"), journal_text(r), r))
    for r in jsonl(os.path.join(folder, "decisions.jsonl")):
        kind = js(r, "result") or js(r, "action")
        memory = js(r, "type") == "memory" or js(r, "kind") == "memory" or "memory" in r
        if memory and not kind:
            kind = "memory"
        text = js(r, "why")
        if js(r, "reason"):
            text += ("  |  " if text else "") + js(r, "reason")
        if not text:
            copy = {k: v for k, v in r.items() if k not in ("time", "symbol", "model", "result", "action", "why", "reason")}
            text = jdump(copy) if copy else ""
        out.append(JournalRow(js(r, "time"), "memory" if memory else "decision", kind, js(r, "symbol"), text, r))
    for r in jsonl(os.path.join(data, "cores", core, "var", "config_journal.jsonl")):
        t = js(r, "time")
        if not hold and not t.startswith(day):
            continue
        out.append(JournalRow(t, "config", js(r, "action"), "", js(r, "action") + ": " + journal_text(r), r))
    out.sort(key=lambda x: x.time)   # stable
    return out


# ---------------- settings ----------------

BOOL, NUMBER, TEXT = "bool", "number", "text"


@dataclass
class FormField:
    key: str = ""   # "enabled", "settings.max_shares", "hold.plan_dollars"
    kind: str = TEXT
    value: str = ""


def form_fields(core_json):
    """The editable leaves of a core.json (the top level and its objects one level down; "name" is not editable)."""
    out = []
    if not isinstance(core_json, dict):
        return out

    def leaf(key, v):
        if isinstance(v, bool):
            out.append(FormField(key, BOOL, "true" if v else "false"))
        elif _isnum(v):
            out.append(FormField(key, NUMBER, jdump(v)))
        elif isinstance(v, str):
            out.append(FormField(key, TEXT, v))
        # null, arrays: raw editor only
    for k in sorted(core_json):
        if k == "name":
            continue
        v = core_json[k]
        if isinstance(v, dict):
            for k2 in sorted(v):
                if not isinstance(v[k2], dict):
                    leaf(k + "." + k2, v[k2])
        else:
            leaf(k, v)
    return out


def apply_form(base, fields):
    """(out, errors): the core.json with the form's values, each parsed as its kind; out None when any does not."""
    out = json.loads(json.dumps(base))
    errors = []
    for f in fields:
        if f.kind == BOOL:
            if f.value not in ("true", "false"):
                errors.append(f.key + ": not true or false")
                continue
            v = f.value == "true"
        elif f.kind == NUMBER:
            s = f.value.strip()
            if not s:
                errors.append(f.key + ": empty (a number)")
                continue
            try:
                v = float(s) if any(ch in s for ch in ".eE") else int(s, 10)
            except ValueError:
                errors.append('%s: "%s" is not a number' % (f.key, f.value))
                continue
        else:
            v = f.value
        if "." in f.key:
            a, b = f.key.split(".", 1)
            if not isinstance(out.get(a), dict):
                out[a] = {}
            out[a][b] = v
        else:
            out[f.key] = v
    return (out if not errors else None), errors


@dataclass
class SaveResult:
    ok: bool = False
    errors: list = field(default_factory=list)
    path: str = ""


def save_core_text(data, core, text, opened_text):
    """Check `text`, then write it atomically to cores/<core>/core.json. opened_text: the file as it was when the editor
    read it; if the file changed since, nothing is written (reload first)."""
    s = SaveResult(path=core_file(data, core))
    if not os.path.isdir(os.path.join(data, "cores", core)):
        s.errors = ["no core folder " + core]
        return s
    c = check_core_text(core, text)
    if not c.ok:
        s.errors = c.errors
        return s
    disk = json_io.read_text(s.path) or ""
    if disk != opened_text:
        s.errors = ["core.json changed on disk since it was opened: reload it, then edit again"]
        return s
    body = text if text.endswith("\n") else text + "\n"
    ok, why = json_io.atomic_write(s.path, body)
    if not ok:
        s.errors = [why]
        return s
    again = json_io.read_text(s.path)   # read back through the loader: what the manager reads next cycle
    back = check_core_text(core, again) if again is not None else CheckResult(errors=["cannot read back " + s.path])
    if not back.ok:
        s.errors = back.errors
        return s
    s.ok = True
    return s


def set_core_enabled(data, core, enabled):
    """Disable / Enable: core.json with "enabled" set, through save_core_text."""
    text = json_io.read_text(core_file(data, core))
    if text is None:
        return SaveResult(errors=["no core.json for " + core])
    try:
        j = json.loads(text)
    except ValueError:
        j = None
    if not isinstance(j, dict):
        return SaveResult(errors=["core.json is not valid JSON: fix it in the raw editor first"])
    j["enabled"] = enabled
    return save_core_text(data, core, json.dumps(j, indent=2, ensure_ascii=False), text)


# ---------------- SIP plan rows ----------------

@dataclass
class PlanSeen:
    time: str = ""
    ticker: str = ""
    direction: str = ""
    entry_style: str = ""
    outcome: str = ""
    why: str = ""
    buy: float = 0.0
    add: float = 0.0
    stop: float = 0.0
    t1: float = 0.0
    t2: float = 0.0
    rr: float = NAN
    score: float = NAN
    entered: bool = False
    pnl: float = 0.0


def read_plan_rows(data, core, day):
    """The plan rows a core saw that day (inputs.jsonl "rows"), each with the model's last decision about its ticker."""
    out = []
    folder = day_folder(data, core, day)
    for r in jsonl(os.path.join(folder, "inputs.jsonl")):
        if js(r, "type") != "minute" or not isinstance(r.get("rows"), list):
            continue
        for x in r["rows"]:
            if not isinstance(x, dict):
                continue
            out.append(PlanSeen(time=hhmmss(cal.et_iso(jll(x, "time"))), ticker=js(x, "ticker"), buy=pxd(x, "buy"),
                                add=pxd(x, "add"), stop=pxd(x, "stop"), t1=pxd(x, "t1"), t2=pxd(x, "t2"),
                                rr=jd(x, "rr", NAN), score=jd(x, "score", NAN), direction=js(x, "direction"),
                                entry_style=js(x, "entry_style")))
    last = {}
    for r in jsonl(os.path.join(folder, "decisions.jsonl")):
        s = js(r, "symbol")
        if s:
            last[s] = (js(r, "result") or js(r, "action"), js(r, "why"))
    entered = {js(r, "symbol") for r in jsonl(os.path.join(folder, "journal.jsonl"))
               if js(r, "type") == "fill" and js(r, "side") == "BUY" and js(r, "purpose") == "entry"}
    pnl = {}
    for t in read_day_trades(folder).trips:
        if not t.open:
            pnl[t.symbol] = pnl.get(t.symbol, 0.0) + t.pnl
    for p in out:
        if p.ticker in last:
            p.outcome, p.why = last[p.ticker]
        p.entered = p.ticker in entered
        p.pnl = pnl.get(p.ticker, 0.0)
        if not p.outcome:
            p.outcome = "entered" if p.entered else "seen"
    return out


def last_price(data, core, day, symbol):
    """The last close of a symbol in the day's inputs.jsonl bars (0 = none)."""
    last = 0.0
    for r in jsonl(os.path.join(day_folder(data, core, day), "inputs.jsonl")):
        if js(r, "type") != "minute" or not isinstance(r.get("bars"), list):
            continue
        for b in r["bars"]:
            if isinstance(b, list) and len(b) >= 6 and b[0] == symbol and _isnum(b[5]):
                last = dollars(int(b[5]))
    return last


@dataclass
class CsvTable:
    path: str = ""
    note: str = ""
    mtime: int = 0
    header: list = field(default_factory=list)
    rows: list = field(default_factory=list)

    def col(self, name):
        return self.header.index(name) if name in self.header else -1

    def get(self, row, name):
        c = self.col(name)
        if c < 0 or row >= len(self.rows) or c >= len(self.rows[row]):
            return ""
        return self.rows[row][c]


def read_csv_table(path):
    t = CsvTable(path=path)
    text = json_io.read_text(path)
    if text is None:
        t.note = "no file " + os.path.basename(path)
        return t
    t.mtime = mtime_of(path)
    rows = csv_rows(text)
    if not rows:
        t.note = "empty file"
        return t
    t.header, t.rows = list(rows[0]), [list(r) for r in rows[1:]]
    if not t.rows:
        t.note = "no rows"
    return t


def hidden_plan_column(name):
    """No scaling in: a plan is shown as one entry at its start price, one stop and targets. The scale-in columns the
    engine's files still carry (Entry_Style, Add_Price, Add_Zone*, Scale_*) are read but never shown."""
    lo = name.lower()
    return lo in ("entry_style", "add_price") or lo.startswith("add_zone") or lo.startswith("scale")


def shown_plan_value(column, value):
    """The value as shown: "" for a hidden column or a state text about the add zone or scaling in."""
    if hidden_plan_column(column):
        return ""
    lo = value.lower()
    if any(w in lo for w in ("add zone", "scale in", "scale-in", "scaling in")):
        return ""
    return value


def _osa_root(osa_data, osa_core):
    return osa_data if not osa_core else os.path.join(osa_data, "cores", osa_core)


def sip_reports_dir(osa_data, osa_core):
    return os.path.join(_osa_root(osa_data, osa_core), "screeners", "sip", "reports")


def sip_validation_dir(osa_data, osa_core):
    return os.path.join(_osa_root(osa_data, osa_core), "screeners", "sip", "validation")


def validation_days(d):
    """The days with a sip_validation_<day>.csv, newest first."""
    try:
        names = os.listdir(d)
    except OSError:
        return []
    out = [n[15:25] for n in names if len(n) == 29 and n.startswith("sip_validation_") and n.endswith(".csv")
           and cal.parse_date(n[15:25]) is not None]
    return sorted(out, reverse=True)


# ---------------- manual orders (manual_order/1) ----------------

@dataclass
class ManualOrder:
    core: str = ""
    action: str = ""    # buy | short | sell | flatten | cancel | levels | pause | resume | block | unblock |
                        # size (A485)
    symbol: str = ""
    note: str = ""
    shares: int = 0     # buy: shares or dollars; sell: 0 = every share held
    dollars: float = 0.0
    limit: float = 0.0  # 0: marketable (JSON null)
    stop: float = 0.0   # required for a day core's buy or short; optional for a hold ticket (0: none)
    target: float = 0.0
    last: float = 0.0   # the last price known to the window (a marketable buy's check)
    targets: list = field(default_factory=list)   # a hold ticket: target prices, each over the limit
    session: str = ""   # pause / resume: all | pre | regular | post ("" = all; a hold core has only all)
    percent: float = 0.0   # size: the part of the usual size, over 0 to 100 (100 = full again)
    days: int = 0       # a hold ticket: trading days to buy (1-60; 0 = the default 5)


def _good_symbol(s):
    return 0 < len(s) <= 12 and all(ch.isascii() and (ch.isupper() or ch.isdigit() or ch in ".-") for ch in s)


def _jnum(v):
    """A price as JSON: whole numbers as the engine's double (12 -> 12.0)."""
    return float(v)


MANUAL_ACTIONS = ("buy", "short", "sell", "flatten", "cancel", "levels", "pause", "resume", "block", "unblock", "size")


def build_manual_request(data, o, now, rand16):
    """(request, errors): the request as the manager reads it; request None with every reason (nothing is written).
    A hold core (tam_rules, fam_rules, hold_ai) takes sell (the whole position, at the next open; no part sale), cancel
    (a plan or ticket waiting for its entry), flatten and, where hold_buy_refusal allows, a buy ticket: whole shares at
    a limit, an optional stop under it, `targets` over it and `days` (default 5), as the manager does. A485: levels (a
    held position's new stop or target) and the owner's controls (pause, resume, block, unblock, size)."""
    errors = []
    cfg = None
    if not o.core or not os.path.exists(core_file(data, o.core)):
        errors.append('unknown core "%s"' % o.core)
    else:
        cfg, why = load_core(data, o.core)
        if cfg is None:
            errors.append("core %s: its core.json is refused (%s)" % (o.core, why))
        elif cfg.run_mode != "virtual":
            errors.append("core %s is not virtual: manual orders are virtual only" % o.core)
    if o.action not in MANUAL_ACTIONS:
        errors.append("action must be buy, short, sell, flatten, cancel, levels, pause, resume, block, unblock or size")
    needs_symbol = o.action in ("buy", "short", "sell", "cancel", "levels", "block", "unblock")
    if needs_symbol and not _good_symbol(o.symbol):
        errors.append("a symbol (capital letters, digits, . or -) is needed")
    if o.action in ("flatten", "size") and o.symbol and not _good_symbol(o.symbol):
        errors.append("not a symbol: " + o.symbol)
    if o.shares < 0 or o.dollars < 0 or o.limit < 0 or o.stop < 0 or o.target < 0:
        errors.append("sizes and prices cannot be negative")
    hold = not errors and is_hold_model(cfg.model)
    if o.action == "buy" and hold:
        # a hold core's manual buy ticket (docs/hold_plans.md "Manual buy tickets"): whole shares at a limit, a DAY
        # limit each day for `days` trading days; an optional stop under the limit and optional targets over it
        # (neither = buy and hold)
        no = hold_buy_refusal(data, o.core)
        if no:
            errors.append(no)
        if o.dollars > 0:
            errors.append("a hold core's manual buy is sized in shares")
        if o.shares < 1:
            errors.append("a hold core's manual buy needs whole shares >= 1")
        if o.limit <= 0:
            errors.append("a hold core's manual buy needs a limit (a DAY limit order each day)")
        else:
            if 0 < o.stop and o.stop >= o.limit:
                errors.append("the stop must be under the limit")
            under = 0 < o.target <= o.limit or any(t <= o.limit for t in o.targets)
            if under:
                errors.append("targets must be over the limit")
        for t in o.targets:
            if not t > 0:
                errors.append("targets: must be a list of prices")
        if o.days != 0 and not 1 <= o.days <= 60:
            errors.append("days: must be a whole number from 1 to 60")
    elif o.action == "short" and hold:
        errors.append("a hold core sells nothing short")
    elif o.action in ("buy", "short"):
        # a short sale mirrors a buy: its stop is over the price and its target under it
        is_short = o.action == "short"
        if is_short and not errors and not cfg.trade.allow_short:
            errors.append("core %s sells nothing short (trade.allow_short is off in its core.json)" % o.core)
        if o.targets or o.days != 0:
            errors.append("targets and days are for a hold core's ticket")
        if (o.shares > 0) == (o.dollars > 0):
            errors.append("a %s needs a size: shares or dollars (one of them)" % o.action)
        if o.stop <= 0:
            errors.append("a %s needs a stop" % o.action)
        ref = o.limit if o.limit > 0 else o.last
        if ref <= 0:
            errors.append("a marketable %s needs a last price: give a limit" % o.action)
        at = "limit" if o.limit > 0 else "last price"
        if ref > 0 and o.stop > 0 and (o.stop <= ref if is_short else o.stop >= ref):
            errors.append("the stop must be %s the %s" % ("over" if is_short else "under", at))
        if ref > 0 and o.target > 0 and (o.target >= ref if is_short else o.target <= ref):
            errors.append("the target must be %s the %s" % ("under" if is_short else "over", at))
    # A485: new levels of a held position, and the owner's controls. The core checks a level against its own position
    if o.action == "levels" and o.stop <= 0 and o.target <= 0 and not o.targets:
        errors.append("give a new stop, a new target or both")
    if o.action == "levels" and len(o.targets) + (1 if o.target > 0 else 0) > 1:
        errors.append("one new target: it replaces those not sold yet")
    if o.action in ("pause", "resume"):
        if o.symbol:
            errors.append("a %s is for the whole core: block holds one stock" % o.action)
        if o.session not in ("", "all", "pre", "regular", "post"):
            errors.append("session must be all, pre, regular or post")
        elif hold and o.session not in ("", "all"):
            errors.append("a TAM or FAM core has no sessions: %s it whole (all)" % o.action)
    if o.action == "size" and not 0 < o.percent <= 100:
        errors.append("the size is a percent of the usual one: over 0 and at most 100 (100 = full again)")
    if o.action == "sell" and o.dollars > 0:
        errors.append("a sell is sized in shares (empty = every share held)")
    # a hold core (TAM / FAM): the manager sells whole positions at the next open and buys only its plans, so the
    # ticket says so before anything is written
    if hold and o.action == "sell" and o.shares > 0:
        errors.append("a hold core sells the whole position at the next open: leave the size empty")
    # A450: a day core takes orders at its minutes only (04:00-20:00 ET); one written at another time would lie there
    # and be refused as stale the next morning, so it is refused here, where the person still sees it
    et = cal.to_et(now)
    if not errors and not hold and (not cal.is_trading_day(et.date) or et.minute < 240 - 25 or et.minute >= 1199):
        errors.append("core %s takes orders from 04:00 to 20:00 ET on a trading day: now it would only be refused as "
                      "stale later" % o.core)
    if errors:
        return None, errors
    d = et.date
    sec = (now - cal.from_et(d, et.minute)) % 60
    rid = "%04d%02d%02dT%02d%02d%02d-%04x" % (d.y, d.m, d.d, et.minute // 60, et.minute % 60, sec, rand16 & 0xffff)
    out = {"schema": "manual_order/1", "id": rid, "core": o.core, "created": cal.et_iso(now), "action": o.action,
           "symbol": o.symbol}
    if o.action in ("buy", "short", "sell"):
        if o.shares > 0:
            out["shares"] = o.shares
        elif o.dollars > 0:
            out["dollars"] = _jnum(o.dollars)
        out["limit"] = _jnum(o.limit) if o.limit > 0 else None
    if o.action == "buy" and hold:
        out["stop"] = _jnum(o.stop) if o.stop > 0 else None
        tg = [_jnum(t) for t in o.targets] + ([_jnum(o.target)] if o.target > 0 else [])
        out["targets"] = sorted(tg)
        out["days"] = o.days if o.days > 0 else 5
    elif o.action in ("buy", "short"):
        out["stop"] = _jnum(o.stop)
        out["target"] = _jnum(o.target) if o.target > 0 else None
    if o.action == "levels":
        t = o.target if o.target > 0 else (o.targets[0] if o.targets else 0)
        out["stop"] = _jnum(o.stop) if o.stop > 0 else None
        out["target"] = _jnum(t) if t > 0 else None
    if o.action in ("pause", "resume"):
        out["session"] = o.session or "all"
    if o.action == "size":
        out["part"] = o.percent / 100.0
    out["note"] = o.note
    return out, []


def write_manual_request(data, request):
    """(ok, path, why): written to cores/<core>/manual/requests/<id>.json (atomic: temp + rename), never over one."""
    core, rid = js(request, "core"), js(request, "id")
    if not core or not rid or "/" in rid or "/" in core:
        return False, "", "a request needs its core and id"
    path = os.path.join(data, "cores", core, "manual", "requests", rid + ".json")
    if os.path.exists(path):
        return False, path, "a request %s is already there" % rid
    ok, why = json_io.atomic_write(path, json.dumps(request, indent=2, ensure_ascii=False) + "\n")
    return ok, path, why


@dataclass
class ManualRow:
    id: str = ""
    created: str = ""
    action: str = ""
    symbol: str = ""
    size: str = ""
    limit: str = ""
    stop: str = ""
    target: str = ""
    note: str = ""
    status: str = ""
    reason: str = ""
    at: str = ""
    done: bool = False


def _manual_row(r, done):
    m = ManualRow(id=js(r, "id"), created=js(r, "created"), action=js(r, "action"), symbol=js(r, "symbol"),
                  stop=js(r, "stop"), note=js(r, "note"), done=done)
    m.size = js(r, "shares") + " sh" if "shares" in r else ("$" + js(r, "dollars") if "dollars" in r else "")
    m.limit = ("marketable" if r["limit"] is None else js(r, "limit")) if "limit" in r else ""
    m.target = js(r, "target") if r.get("target") is not None else ""
    if isinstance(r.get("targets"), list) and r["targets"]:
        m.target = " ".join(jdump(x) for x in r["targets"])
    if _isnum(r.get("days")):
        m.target += (", " if m.target else "") + js(r, "days") + " days"
    if _isnum(r.get("part")):
        m.size = num(float(r["part"]) * 100, 0) + "%"
    if isinstance(r.get("session"), str):
        m.size = js(r, "session")
    if done and isinstance(r.get("result"), dict):
        m.status, m.reason, m.at = js(r["result"], "status"), js(r["result"], "reason"), js(r["result"], "at")
    else:
        m.status = "done (no result)" if done else "pending"
    return m


def read_controls(data, core, now):
    """A485: the owner's own controls in force on a core now, one line each (empty: none)."""
    from osa.trading.owner_controls import read_owner_controls
    c = read_owner_controls(os.path.join(data, "cores", core), cal.iso(cal.to_et(now).date))
    v = ["paused: no new entries" if s == "all" else "paused in the " + s + " session" for s in sorted(c.paused)]
    v += ["blocked: " + s for s in sorted(c.blocked)]
    v += ["size %s%%: %s" % (num(c.size[k] * 100, 0), k or "every stock") for k in sorted(c.size)]
    return v


def read_manual(data, core):
    """Pending requests then answered ones, newest first."""
    groups = []
    for sub, done in (("requests", False), ("done", True)):
        d = os.path.join(data, "cores", core, "manual", sub)
        rows = []
        try:
            names = os.listdir(d)
        except OSError:
            names = []
        for n in names:
            if not n.endswith(".json"):   # the temp files of a write in progress are not requests
                continue
            j, _ = json_io.read_json(os.path.join(d, n))
            if isinstance(j, dict):
                rows.append(_manual_row(j, done))
        rows.sort(key=lambda m: m.id, reverse=True)
        groups.append(rows)
    return groups[0] + groups[1]
