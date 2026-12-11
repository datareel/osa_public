# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The OSA launcher (Tk): one window to pick and start osa_public's Python apps (the journal, picks, settings and
manual trade windows, and anything added later), from a configuration file the owner edits. The C++ windows and
their C++ launcher live in osa_prod (moved 11/23/2026).

  automate/osa_launcher.sh              (or python/osa_sip/osa_launcher.py)

The apps are in ~/.config/osa/osa_launcher.ini, written from automate/osa_launcher.example.ini on the first
run. One section per app:

    [OSA Journal]
    command = {repo}/automate/osa_journal_gui.sh
    description = Every trade by date and time with its plan and loss review
    group = Monitor

  command       what to run, split like a shell line (quote arguments with spaces); {repo} is the osa_public
                checkout (OSA_PUBLIC_REPO, default ~/git/osa_public), {home} the home folder, {data} $OSA_DATA
  description   one line under the name (optional)
  group         the app's group (optional, default Apps): its tiles share a colour and the group's name, and the
                groups keep the file's order
  label         the short text in big letters on the app's tile (optional; else the example's label for the same
                app, else letters from the name)

An app added to the example later carries `added = YYYY-MM-DD`: the launcher appends it to an existing
configuration once, at the next start (~/.config/osa/osa_launcher.offered lists the ones offered, so an app
the owner deletes stays deleted).

The window is a grid of square tiles, one per app, that wraps to the window's width (resize it for more or
fewer columns). Click a tile to start the app; right-click for its log and command; hover for its description.
The dot on a tile is green while the app runs, grey when it can start and red when it cannot (hover says why).
The window's size and place are kept in osa_launcher.window.json beside the configuration.

The [launcher] section sets the window title (an old `columns` line is ignored: the columns follow the width).
Add an app with the Add button or by editing the file (Edit config, then Reload). Each app starts on its own, detached from the
launcher (closing the launcher leaves it running); its output goes to ~/.cache/osa_launcher/<name>.log.
"""

from __future__ import annotations

import configparser
import datetime
import os
import re
import shlex
import shutil
import subprocess
import json
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from .window_icon import set_window_icon

WM_CLASS = 'osa_launcher'
TITLE = 'OSA apps'


def repo_dir() -> Path:
    return Path(os.environ.get('OSA_PUBLIC_REPO') or Path.home() / 'git' / 'osa_public')


def config_file() -> Path:
    return Path(os.environ.get('OSA_LAUNCHER_CONFIG') or Path.home() / '.config' / 'osa' / 'osa_launcher.ini')


def example_file() -> Path:
    return repo_dir() / 'automate' / 'osa_launcher.example.ini'


def log_dir() -> Path:
    return Path.home() / '.cache' / 'osa_launcher'


class App:
    def __init__(self, name: str, command: str, description: str = '', group: str = 'Apps', label: str = ''):
        self.name, self.command, self.description, self.group = name, command, description, group or 'Apps'
        self.label = label

    def argv(self) -> list[str]:
        """The command with {repo}, {home} and {data} filled in, split like a shell line."""
        values = {'repo': str(repo_dir()), 'home': str(Path.home()),
                  'data': os.environ.get('OSA_DATA') or str(Path.home() / 'osa_data')}
        text = re.sub(r'\{(repo|home|data)\}', lambda m: values[m.group(1)], self.command)
        return shlex.split(os.path.expanduser(text))

    def problem(self) -> str:
        """Why the app cannot start ('' when it can)."""
        try:
            argv = self.argv()
        except ValueError as error:
            return f"the command is not a valid line: {error}"
        if not argv:
            return 'no command'
        program = argv[0]
        if os.sep in program:
            if not Path(program).exists():
                return f"{program} is not there"
            if not os.access(program, os.X_OK):
                return f"{program} is not executable"
        elif shutil.which(program) is None:
            return f"{program} is not on the PATH"
        return ''


def ensure_config(path: Path | None = None) -> Path:
    """The configuration file, written from the example on the first run; later, the example's new apps
    (merge_new_apps)."""
    path = path or config_file()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        example = example_file()
        if example.exists():
            shutil.copyfile(example, path)
        else:
            path.write_text('[launcher]\ntitle = OSA apps\n')
    try:
        merge_new_apps(path)
    except (OSError, configparser.Error):       # a broken file is shown by the window as before
        pass
    return path


def offered_file(path: Path) -> Path:
    return path.with_suffix('.offered')


def merge_new_apps(path: Path, example: Path | None = None) -> list[str]:
    """Appends the example's apps marked `added` that the configuration does not have and was never offered
    (each once: an app the owner deletes is not added again); returns their names."""
    example = example or example_file()
    if not example.exists():
        return []
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    cp.read(example, encoding='utf-8')
    new = [s for s in cp.sections() if s != 'launcher' and cp[s].get('added')]
    if not new:
        return []
    off = offered_file(path)
    offered = set(off.read_text(encoding='utf-8').splitlines()) if off.exists() else set()
    _, apps = read_config(path)
    have = {a.name for a in apps}
    added = []
    for name in new:
        if name in offered:
            continue
        if name not in have:
            add_app(path, App(name, cp[name].get('command', ''), cp[name].get('description', ''),
                              cp[name].get('group', 'Apps')))
            added.append(name)
        offered.add(name)
    write_atomic(off, ''.join(f"{n}\n" for n in sorted(offered)))
    return added


def write_atomic(path: Path, text: str) -> None:
    """Writes the whole file through a temp file renamed into place (a reader never sees half of it)."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding='utf-8')
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def read_config(path: Path) -> tuple[dict, list[App]]:
    """(launcher settings, apps in the file's order). Raises configparser.Error on a bad file."""
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    cp.read(path, encoding='utf-8')
    settings = dict(cp['launcher']) if cp.has_section('launcher') else {}
    apps = [App(s, cp[s].get('command', ''), cp[s].get('description', ''), cp[s].get('group', 'Apps'),
                cp[s].get('label', ''))
            for s in cp.sections() if s != 'launcher']
    return settings, apps


def add_app(path: Path, app: App) -> None:
    """Adds an app at the end of the file (comments and order kept). The file before the change is kept as
    <file>.bak, and the new one is written whole and renamed into place (never half written)."""
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    cp.read(path, encoding='utf-8')
    if cp.has_section(app.name):
        raise ValueError(f"there is already an app named {app.name}")
    text = path.read_text(encoding='utf-8') if path.exists() else ''
    section = f"\n[{app.name}]\ncommand = {app.command}\n"
    if app.description:
        section += f"description = {app.description}\n"
    section += f"group = {app.group}\n"
    if text:
        write_atomic(path.with_name(path.name + '.bak'), text)
    write_atomic(path, text + section)


def log_file(app: App) -> Path:
    safe = re.sub(r'[^A-Za-z0-9_.-]+', '_', app.name).strip('_') or 'app'
    return log_dir() / f"{safe}.log"


def launch(app: App) -> subprocess.Popen:
    """Starts the app detached from the launcher; its output goes to its log file."""
    log_dir().mkdir(parents=True, exist_ok=True)
    with open(log_file(app), 'a') as log:     # the app keeps its own copy of the file
        log.write(f"\n--- {datetime.datetime.now():%Y-%m-%d %H:%M:%S} {' '.join(app.argv())}\n")
        log.flush()
        return subprocess.Popen(app.argv(), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True, cwd=str(Path.home()))


# ------------------------------------------------------------------------------------------------
# The tiles: sizes, labels, order, the running check and the kept window size (no display needed)
# ------------------------------------------------------------------------------------------------
TILE = 96            # a tile's side, pixels
GAP = 6              # between tiles
PAD = 8              # around the grid
DEFAULT_COLUMNS = 8  # the default width holds this many tiles
MAX_HEIGHT = 360     # the default height stays under a third of a 1080p screen
BAR = 44             # the button and status bar under the tiles
GROUP_COLOURS = ['#2f6fb0', '#b0582f', '#3c8a4a', '#7a4fa8', '#a8862f', '#2f8f8f', '#a83f6a']
SKIP_WORDS = {'osa', 'and', 'the', 'of', 'in', 'a'}


def columns_for(width: int, tile: int = TILE, gap: int = GAP, pad: int = PAD) -> int:
    """How many tiles fit side by side in a grid width pixels wide (at least one)."""
    return max(1, (width - 2 * pad + gap) // (tile + gap))


def grid_width(columns: int, tile: int = TILE, gap: int = GAP, pad: int = PAD) -> int:
    return columns * (tile + gap) - gap + 2 * pad


def grid_height(rows: int, tile: int = TILE, gap: int = GAP, pad: int = PAD) -> int:
    return max(1, rows) * (tile + gap) - gap + 2 * pad


def default_size(count: int) -> tuple[int, int]:
    """(width, height) of a new window: DEFAULT_COLUMNS tiles wide (fewer for few apps), every row shown up to
    MAX_HEIGHT (a scroll bar shows the rest)."""
    columns = max(1, min(DEFAULT_COLUMNS, count))
    rows = -(-max(count, 1) // columns)
    return grid_width(columns), min(MAX_HEIGHT, grid_height(rows) + BAR)


def tile_order(apps: list[App]) -> list[App]:
    """The apps grouped by group, the groups and the apps in each in the file's order."""
    groups: dict[str, list[App]] = {}
    for a in apps:
        groups.setdefault(a.group, []).append(a)
    return [a for members in groups.values() for a in members]


def group_colours(apps: list[App]) -> dict[str, str]:
    groups = list(dict.fromkeys(a.group for a in apps))
    return {g: GROUP_COLOURS[i % len(GROUP_COLOURS)] for i, g in enumerate(groups)}


def short_label(name: str) -> str:
    """Letters for a tile without a label: the first letters of the name's words (OSA, and, the... left out,
    a bracketed part as a lower case suffix), or the first three letters of a one word name."""
    m = re.match(r'(.*?)\s*\(([^)]*)\)\s*$', name)
    base, extra = (m.group(1), m.group(2)) if m else (name, '')
    words = [w for w in re.findall(r'[A-Za-z0-9]+', base) if w.lower() not in SKIP_WORDS] or \
        re.findall(r'[A-Za-z0-9]+', base) or ['?']
    text = words[0][:3].upper() if len(words) == 1 else ''.join(w[0] for w in words[:4]).upper()
    if extra:
        text += '.' + extra[:2].lower()
    return text


def example_labels(example: Path | None = None) -> dict[str, str]:
    """{app name: label} from the example, for configurations copied before the labels."""
    try:
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        cp.read(example or example_file(), encoding='utf-8')
        return {s: cp[s]['label'] for s in cp.sections() if cp[s].get('label')}
    except (OSError, configparser.Error):
        return {}


def tile_name(name: str) -> str:
    """The name on a tile: without a leading OSA (the window is the OSA apps; the hover shows the whole name)."""
    return re.sub(r'^OSA\s+', '', name) or name


def tile_label(app: App, labels: dict[str, str]) -> str:
    return app.label or labels.get(app.name) or short_label(app.name)


def process_commands() -> list[list[str]]:
    """The command lines of the running processes (from /proc; [] where there is none)."""
    out = []
    try:
        pids = [d for d in os.listdir('/proc') if d.isdigit()]
    except OSError:
        return out
    for pid in pids:
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            continue
        if raw:
            out.append([x.decode(errors='replace') for x in raw.rstrip(b'\0').split(b'\0')])
    return out


def is_running(app: App, commands: list[list[str]]) -> bool:
    """True when a process runs the app's command: its command line is the app's (or the app's after an
    interpreter, as for a script: bash script.sh ...)."""
    try:
        argv = app.argv()
    except ValueError:
        return False
    if not argv:
        return False
    n = len(argv)
    return any(c[:n] == argv or c[1:n + 1] == argv for c in commands)


def window_file(path: Path) -> Path:
    """The kept window size and place, beside the configuration (osa_launcher.window.json)."""
    return path.with_name(path.stem + '.window.json')


GEOMETRY = re.compile(r'^(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)$')


def read_geometry(path: Path) -> str:
    """The kept geometry 'WxH+X+Y', or '' (no file, a bad file or a bad value)."""
    try:
        g = json.loads(window_file(path).read_text(encoding='utf-8')).get('geometry', '')
    except (OSError, ValueError, AttributeError):
        return ''
    return g if isinstance(g, str) and GEOMETRY.match(g) else ''


def save_geometry(path: Path, geometry: str) -> bool:
    """Keeps the window's geometry; False when it cannot be written (a read-only folder: no harm)."""
    if not GEOMETRY.match(geometry or ''):
        return False
    try:
        write_atomic(window_file(path), json.dumps({'geometry': geometry}) + '\n')
        return True
    except OSError:
        return False


def fit_geometry(geometry: str, screen_w: int, screen_h: int) -> str:
    """The kept geometry made to fit the screen: the size no bigger than the screen, the place on it."""
    m = GEOMETRY.match(geometry or '')
    if not m:
        return ''
    w, h = min(int(m.group(1)), screen_w), min(int(m.group(2)), screen_h)
    w, h = max(w, grid_width(1)), max(h, grid_height(1) + BAR)
    def offset(text: str, room: int) -> int:     # '+N' from the left or top (N may be negative), '-N' from the right
        return int(text[1:]) if text[0] == '+' else room - int(text[1:])
    x, y = offset(m.group(3), screen_w - w), offset(m.group(4), screen_h - h)
    x = min(max(0, x), max(0, screen_w - w))
    y = min(max(0, y), max(0, screen_h - h))
    return f"{w}x{h}+{x}+{y}"


# ------------------------------------------------------------------------------------------------
# The window
# ------------------------------------------------------------------------------------------------
class Tooltip:
    """The text shown while the pointer rests on a widget (its children share it)."""

    def __init__(self, root: tk.Misc):
        self.root, self.tip, self.after = root, None, None

    def show_later(self, widget: tk.Misc, text_of) -> None:
        self.hide()
        self.after = self.root.after(500, lambda: self.show(widget, text_of()))

    def show(self, widget: tk.Misc, text: str) -> None:
        self.after = None
        if not text:
            return
        self.tip = tk.Toplevel(self.root)
        self.tip.wm_overrideredirect(True)
        tk.Label(self.tip, text=text, justify='left', background='#ffffe0', relief='solid', borderwidth=1,
                 wraplength=360, padx=6, pady=4).pack()
        x = widget.winfo_rootx() + 10
        y = widget.winfo_rooty() + widget.winfo_height() + 4
        self.tip.wm_geometry(f"+{x}+{y}")

    def hide(self) -> None:
        if self.after:
            self.root.after_cancel(self.after)
            self.after = None
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


class Tile(tk.Frame):
    """One app: a square with its group's colour band, a status dot, its label and its name."""
    BG, HOVER, OFF = '#f6f7f9', '#e3ecf7', '#ececec'

    def __init__(self, parent: 'Launcher', master: tk.Misc, app: App, label: str, colour: str):
        super().__init__(master, width=TILE, height=TILE, background=self.BG, highlightthickness=1,
                         highlightbackground='#b8bec6', cursor='hand2')
        self.pack_propagate(False)
        self.launcher, self.app, self.why = parent, app, app.problem()
        band = tk.Frame(self, background=colour, height=16)
        band.pack(fill='x')
        band.pack_propagate(False)
        tk.Label(band, text=app.group, background=colour, foreground='white', font=('TkDefaultFont', 7, 'bold'),
                 anchor='w', padx=4).pack(side='left', fill='y')
        self.dot = tk.Label(band, text='●', background=colour, font=('TkDefaultFont', 9), padx=3)
        self.dot.pack(side='right')
        self.big = tk.Label(self, text=label, font=('TkDefaultFont', 14, 'bold'), background=self.BG,
                            foreground=colour if not self.why else '#999999')
        self.big.pack(pady=(4, 0))
        self.name = tk.Label(self, text=tile_name(app.name), font=('TkDefaultFont', 8), background=self.BG, wraplength=TILE - 8,
                             justify='center', foreground='#222222' if not self.why else '#888888')
        self.name.pack(fill='both', expand=True, padx=2)
        self.set_running(False)
        for w in (self, band, self.dot, self.big, self.name) + tuple(band.winfo_children()):
            w.bind('<ButtonRelease-1>', lambda _e: self.launcher.start(self.app))
            w.bind('<Button-3>', self.menu)
            w.bind('<Enter>', self.enter)
            w.bind('<Leave>', self.leave)

    def set_running(self, running: bool) -> None:
        self.running = running
        colour = '#e03030' if self.why else ('#3ddc5a' if running else '#d0d4d8')
        self.dot.configure(foreground=colour)

    def tip_text(self) -> str:
        text = self.app.name + ('\n' + self.app.description if self.app.description else '')
        if self.why:
            text += f"\nCannot start: {self.why}"
        elif self.running:
            text += '\nRunning'
        return text

    def paint(self, colour: str) -> None:
        for w in (self, self.big, self.name):
            w.configure(background=colour)

    def enter(self, _e=None) -> None:
        if not self.why:
            self.paint(self.HOVER)
        self.launcher.tooltip.show_later(self, self.tip_text)

    def leave(self, e=None) -> None:
        # Leave fires moving onto a child too: only a pointer outside the tile ends the hover
        if e is not None:
            x, y = e.x_root - self.winfo_rootx(), e.y_root - self.winfo_rooty()
            if 0 <= x < self.winfo_width() and 0 <= y < self.winfo_height():
                return
        self.paint(self.BG)
        self.launcher.tooltip.hide()

    def menu(self, e) -> None:
        self.launcher.tooltip.hide()
        m = tk.Menu(self, tearoff=False)
        m.add_command(label=f"Start {self.app.name}", command=lambda: self.launcher.start(self.app))
        m.add_command(label='Open its log', command=lambda: self.launcher.open_log(self.app))
        m.add_command(label='Copy its command', command=lambda: self.launcher.copy_command(self.app))
        m.tk_popup(e.x_root, e.y_root)


class Launcher(tk.Tk):
    POLL_MS = 3000

    def __init__(self, path: Path | None = None):
        super().__init__(className=WM_CLASS)
        set_window_icon(self)
        from .legal_notices import add_legal_menu
        add_legal_menu(self)   # Help > About / Legal Notices
        self.path = ensure_config(path)
        style = ttk.Style(self)
        if 'clam' in style.theme_names():
            style.theme_use('clam')
        style.configure('Dim.TLabel', foreground='#666666')
        self.configure(background=Tile.BG)
        self.tooltip = Tooltip(self)
        self.tiles: list[Tile] = []
        self.columns = 0
        self.procs: dict[str, subprocess.Popen] = {}
        self.clicked: dict[str, float] = {}
        self.save_after = self.poll_after = None

        bar = ttk.Frame(self, padding=(PAD, 4))
        bar.pack(fill='x', side='bottom')
        ttk.Button(bar, text='Add app...', command=self.add).pack(side='left')
        ttk.Button(bar, text='Edit config', command=self.edit).pack(side='left', padx=4)
        ttk.Button(bar, text='Reload', command=self.reload).pack(side='left')
        self.status = ttk.Label(bar, anchor='w', style='Dim.TLabel', padding=(10, 0))
        self.status.pack(side='left', fill='x', expand=True)

        # the tiles sit in a canvas: a window too short for every row scrolls
        holder = tk.Frame(self, background=Tile.BG)
        holder.pack(fill='both', expand=True)
        self.canvas = tk.Canvas(holder, background=Tile.BG, highlightthickness=0, borderwidth=0)
        self.scroll = ttk.Scrollbar(holder, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.body = tk.Frame(self.canvas, background=Tile.BG)
        self.body_id = self.canvas.create_window(PAD, PAD, window=self.body, anchor='nw')
        self.canvas.bind('<Configure>', lambda e: self.reflow(e.width))
        for seq in ('<Button-4>', '<Button-5>', '<MouseWheel>'):
            self.bind_all(seq, self.wheel)

        self.reload()
        self.place_window()
        self.bind('<Configure>', self.moved)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.poll_after = self.after(self.POLL_MS, self.poll)

    # --- size and place -------------------------------------------------------------------------
    def place_window(self) -> None:
        kept = fit_geometry(read_geometry(self.path), self.winfo_screenwidth(), self.winfo_screenheight())
        if kept:
            self.geometry(kept)
        else:
            w, h = default_size(len(self.tiles))
            self.geometry(f"{w}x{h}")
        self.minsize(grid_width(1) + 20, grid_height(1) + BAR)

    def moved(self, e) -> None:
        if e.widget is not self:
            return
        if self.save_after:
            self.after_cancel(self.save_after)
        self.save_after = self.after(1000, self.keep_geometry)

    def keep_geometry(self) -> None:
        self.save_after = None
        try:
            save_geometry(self.path, self.wm_geometry())
        except tk.TclError:
            pass

    def close(self) -> None:
        if self.save_after:
            self.after_cancel(self.save_after)
        if self.poll_after:
            self.after_cancel(self.poll_after)
            self.poll_after = None
        self.keep_geometry()
        self.destroy()

    # --- the tiles ------------------------------------------------------------------------------
    def say(self, text: str) -> None:
        self.status.configure(text=text)

    def reload(self) -> None:
        self.tooltip.hide()
        for t in self.tiles:
            t.destroy()
        self.tiles, self.columns = [], 0
        try:
            settings, apps = read_config(self.path)
        except configparser.Error as error:
            messagebox.showerror('Config', f"{self.path} has an error:\n{error}", parent=self)
            settings, apps = {}, []
        self.title(settings.get('title') or TITLE)
        labels, colours = example_labels(), group_colours(apps)
        self.tiles = [Tile(self, self.body, a, tile_label(a, labels), colours[a.group]) for a in tile_order(apps)]
        self.reflow(self.canvas.winfo_width() if self.canvas.winfo_width() > 1 else default_size(len(apps))[0])
        self.poll(again=False)
        self.say(f"{len(apps)} apps; click one to start it" if apps
                 else f"no apps in {self.path}: Add app... or Edit config")

    def reflow(self, width: int) -> None:
        """Puts the tiles in as many columns as the width holds (only when that number changes)."""
        columns = columns_for(width)
        if columns != self.columns:
            self.columns = columns
            for i, t in enumerate(self.tiles):
                t.grid(row=i // columns, column=i % columns, padx=(0, GAP), pady=(0, GAP))
        self.body.update_idletasks()
        h = PAD + self.body.winfo_reqheight()      # the body's last row carries its GAP: the bottom margin
        self.canvas.configure(scrollregion=(0, 0, width, h))
        if h > self.canvas.winfo_height() > 1:
            if not self.scroll.winfo_ismapped():
                self.scroll.pack(side='right', fill='y', before=self.canvas)
        elif self.scroll.winfo_ismapped():
            self.scroll.pack_forget()
            self.canvas.yview_moveto(0)

    def wheel(self, e) -> None:
        if not self.scroll.winfo_ismapped():
            return
        step = -1 if (getattr(e, 'num', 0) == 4 or getattr(e, 'delta', 0) > 0) else 1
        self.canvas.yview_scroll(step, 'units')

    def poll(self, again: bool = True) -> None:
        """The running dots: an app started here (its process alive) or found running in /proc."""
        commands = process_commands()
        for t in self.tiles:
            p = self.procs.get(t.app.name)
            mine = p is not None and p.poll() is None
            t.set_running(mine or (not t.why and is_running(t.app, commands)))
        if again:
            self.poll_after = self.after(self.POLL_MS, self.poll)

    # --- the actions ----------------------------------------------------------------------------
    def start(self, app: App) -> None:
        self.tooltip.hide()
        why = app.problem()
        if why:
            messagebox.showerror(app.name, f"Cannot start: {why}", parent=self)
            return
        now = time.monotonic()
        if now - self.clicked.get(app.name, 0) < 2:     # a double click starts it once
            return
        self.clicked[app.name] = now
        try:
            p = launch(app)
        except OSError as error:
            messagebox.showerror(app.name, f"Cannot start: {error}", parent=self)
            return
        self.procs[app.name] = p
        self.say(f"started {app.name} (pid {p.pid})")
        self.poll(again=False)

    def open_log(self, app: App) -> None:
        log = log_file(app)
        opener = shutil.which('xdg-open')
        if not log.exists() or not opener:
            self.say(f"no log yet: {log}" if not log.exists() else f"the log is {log}")
            return
        subprocess.Popen([opener, str(log)], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def copy_command(self, app: App) -> None:
        try:
            text = shlex.join(app.argv())
        except ValueError:
            text = app.command
        self.clipboard_clear()
        self.clipboard_append(text)
        self.say(f"copied: {text}")

    def edit(self) -> None:
        opener = shutil.which('xdg-open') or shutil.which('gedit') or shutil.which('gnome-text-editor')
        if not opener:
            messagebox.showinfo('Edit config', f"Open {self.path} in a text editor, then Reload.", parent=self)
            return
        subprocess.Popen([opener, str(self.path)], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.say(f"editing {self.path}: Reload when saved")

    def add(self) -> None:
        AddDialog(self)


class AddDialog(tk.Toplevel):
    def __init__(self, parent: Launcher):
        super().__init__(parent)
        self.parent = parent
        self.title('Add an app')
        self.transient(parent)
        f = ttk.Frame(self, padding=12)
        f.pack(fill='both', expand=True)
        self.vars = {k: tk.StringVar() for k in ('name', 'command', 'description', 'group')}
        self.vars['group'].set('Apps')
        rows = [('Name', 'name', 40), ('Command', 'command', 60), ('Description', 'description', 60), ('Group', 'group', 30)]
        for r, (label, key, width) in enumerate(rows):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky='w', pady=3)
            ttk.Entry(f, textvariable=self.vars[key], width=width).grid(row=r, column=1, sticky='we', pady=3)
        ttk.Label(f, text='{repo} = the osa_public checkout, {home} = your home folder, {data} = $OSA_DATA',
                  style='Dim.TLabel').grid(row=len(rows), column=1, sticky='w')
        b = ttk.Frame(f)
        b.grid(row=len(rows) + 1, column=1, sticky='e', pady=(10, 0))
        ttk.Button(b, text='Add', command=self.ok).pack(side='left')
        ttk.Button(b, text='Cancel', command=self.destroy).pack(side='left', padx=6)

    def ok(self) -> None:
        v = {k: x.get().strip() for k, x in self.vars.items()}
        if not v['name'] or not v['command']:
            messagebox.showerror('Add an app', 'A name and a command are needed.', parent=self)
            return
        app = App(v['name'], v['command'], v['description'], v['group'] or 'Apps')
        why = app.problem()
        if why and not messagebox.askyesno('Add an app', f"It cannot start as entered ({why}). Add it anyway?",
                                           parent=self):
            return
        try:
            add_app(self.parent.path, app)
        except (ValueError, OSError) as error:
            messagebox.showerror('Add an app', str(error), parent=self)
            return
        self.destroy()
        self.parent.reload()


def run(path=None) -> int:
    Launcher(Path(path) if path else None).mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(run())
