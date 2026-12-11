# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the OSA launcher (osa_sip/launcher.py): python3 -m unittest tests.test_launcher
The window itself runs with OSA_LAUNCHER_GUI_TEST=1 and a display.
"""

import ast
import importlib
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import launcher  # noqa: E402

REPO = HERE.parents[2]


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / 'osa_launcher.ini'
        self.env = mock.patch.dict(os.environ, {'OSA_PUBLIC_REPO': str(REPO), 'HOME': self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_first_run_copies_the_example(self):
        launcher.ensure_config(self.cfg)
        settings, apps = launcher.read_config(self.cfg)
        self.assertEqual(settings['title'], 'OSA apps')
        names = [a.name for a in apps]
        self.assertIn('OSA Journal', names)
        self.assertIn('SIP Settings', names)
        journal = next(a for a in apps if a.name == 'OSA Journal')
        self.assertEqual(journal.argv(), [str(REPO / 'automate' / 'osa_journal_gui.sh')])
        self.assertEqual(journal.group, 'Monitor')
        # the C++ windows moved to osa_prod (11/23/2026): none in osa_public's launcher
        self.assertFalse([a.name for a in apps if '/cpp/bin/' in a.command])

    def test_news_apps_in_the_example(self):
        launcher.ensure_config(self.cfg)
        _, apps = launcher.read_config(self.cfg)
        by = {a.name: a for a in apps}
        self.assertEqual(by['News Queue and Hot List Settings'].argv()[1:], ['gui', '--window', 'news'])
        self.assertEqual(by['News Queue and Hot List Settings'].group, 'Settings')
        self.assertEqual(by['News Queue and Hot List Settings'].problem(), '')   # there and executable

    def test_new_example_apps_join_an_old_config_once(self):
        # a configuration copied from the example before the news apps, with one app the owner deleted
        old = [line for line in launcher.example_file().read_text().split('\n\n')
               if 'added = ' not in line and '[OSA Manual Trades (Python)]' not in line]
        self.cfg.write_text('\n\n'.join(old) + '\n')
        launcher.ensure_config(self.cfg)
        _, apps = launcher.read_config(self.cfg)
        names = [a.name for a in apps]
        self.assertEqual(names[-14:], ['OSA Journal', 'OSA Cockpit', 'OSA SIP Trader Flow', 'OSA SIP Trader Trades',
                                       'OSA Regression Models', 'OSA SIP Confidence Model', 'OSA SIP Day Trade Validation',
                                       'OSA Stocks in Play', 'OSA Forecast Cone', 'OSA News', 'OSA News Learning',
                                       'OSA Picks (Python)', 'TAM / FAM Manual Trades (Python)',
                                       'News Queue and Hot List Settings'])
        self.assertNotIn('OSA Manual Trades (Python)', names)                  # a deleted original stays deleted
        # the owner deletes a new one: it is not added again
        text = self.cfg.read_text().replace('\n[OSA Picks (Python)]\n', '\n[gone]\n')
        self.cfg.write_text(text.replace('[gone]', '[OSA Picks removed]'))
        launcher.ensure_config(self.cfg)
        launcher.ensure_config(self.cfg)
        names = [a.name for a in launcher.read_config(self.cfg)[1]]
        self.assertNotIn('OSA Picks (Python)', names)
        self.assertEqual(names.count('OSA Journal'), 1)

    def test_placeholders_and_quoting(self):
        a = launcher.App('x', '{home}/bin/run "two words" {data}')
        with mock.patch.dict(os.environ, {'OSA_DATA': '/d'}):
            self.assertEqual(a.argv(), [f"{self.tmp.name}/bin/run", 'two words', '/d'])

    def test_problems(self):
        self.assertIn('not there', launcher.App('x', '/no/such/program').problem())
        self.assertIn('not on the PATH', launcher.App('x', 'no_such_program_osa').problem())
        self.assertIn('not a valid line', launcher.App('x', 'echo "open').problem())
        self.assertEqual(launcher.App('x', 'true').problem(), '')

    def test_add_app_keeps_the_file(self):
        launcher.ensure_config(self.cfg)
        before = self.cfg.read_text()
        launcher.add_app(self.cfg, launcher.App('My tool', 'true --x', 'a test', 'Tools'))
        self.assertTrue(self.cfg.read_text().startswith(before))   # comments and order kept
        self.assertEqual(Path(str(self.cfg) + '.bak').read_text(), before)   # the file before the change
        self.assertEqual([p.name for p in self.cfg.parent.iterdir() if p.name.endswith('.tmp')], [])
        _, apps = launcher.read_config(self.cfg)
        self.assertEqual((apps[-1].name, apps[-1].command, apps[-1].group), ('My tool', 'true --x', 'Tools'))
        with self.assertRaises(ValueError):
            launcher.add_app(self.cfg, launcher.App('My tool', 'true'))

    def test_launch_detached_with_a_log(self):
        p = launcher.launch(launcher.App('Echo test', 'echo launched'))
        p.wait(10)
        log = Path(self.tmp.name) / '.cache' / 'osa_launcher' / 'Echo_test.log'
        for _ in range(20):
            if 'launched' in log.read_text():
                break
            time.sleep(0.1)
        self.assertIn('launched', log.read_text())

    def test_picks_app_in_the_example(self):
        launcher.ensure_config(self.cfg)
        by = {a.name: a for a in launcher.read_config(self.cfg)[1]}
        self.assertEqual(by['OSA Picks (Python)'].argv(), [str(REPO / 'automate' / 'osa_picks_gui.sh')])
        self.assertEqual(by['OSA Picks (Python)'].problem(), '')

    # --- the tiles (design rule 2026-11-02: "too big vertically, need to tile squares horizontally") ---------------
    def test_columns_follow_the_width(self):
        self.assertEqual(launcher.columns_for(launcher.grid_width(8)), 8)
        self.assertEqual(launcher.columns_for(launcher.grid_width(8) - 1), 7)
        self.assertEqual(launcher.columns_for(launcher.grid_width(3) + 50), 3)
        self.assertEqual(launcher.columns_for(10), 1)                     # never zero
        for cols in range(1, 15):
            self.assertEqual(launcher.columns_for(launcher.grid_width(cols)), cols)

    def test_default_size_fits_a_third_of_1080p(self):
        launcher.ensure_config(self.cfg)
        count = len(launcher.read_config(self.cfg)[1])
        w, h = launcher.default_size(count)
        self.assertLessEqual(h, 360)
        self.assertIn(launcher.columns_for(w), range(6, 9))
        rows = -(-count // launcher.columns_for(w))
        self.assertLessEqual(launcher.grid_height(rows) + launcher.BAR, 360)   # every row shown, no scrolling
        self.assertEqual(launcher.default_size(2)[0], launcher.grid_width(2))  # few apps: a narrow window

    def test_every_app_gets_a_tile_in_group_order(self):
        launcher.ensure_config(self.cfg)
        launcher.add_app(self.cfg, launcher.App('My tool', 'true', 'x', 'Monitor'))
        apps = launcher.read_config(self.cfg)[1]
        order = launcher.tile_order(apps)
        self.assertEqual(sorted(a.name for a in order), sorted(a.name for a in apps))
        groups = [a.group for a in order]
        self.assertEqual(groups, sorted(groups, key=[a.group for a in apps].index))   # groups together, file order
        self.assertEqual(order[groups.count('Monitor') - 1].name, 'My tool')   # last of its group
        colours = launcher.group_colours(apps)
        self.assertEqual(len(set(colours.values())), len(colours))

    def test_tile_labels(self):
        labels = launcher.example_labels()
        _, apps = launcher.read_config(launcher.example_file())
        for a in apps:
            self.assertTrue(labels.get(a.name), f"{a.name}: no label in the example")
            self.assertLessEqual(len(labels[a.name]), 5, a.name)
        # a configuration copied before the labels gets the example's; a label in the file wins
        self.assertEqual(launcher.tile_label(launcher.App('OSA Journal', 'x'), labels), 'JRNL')
        self.assertEqual(launcher.tile_label(launcher.App('OSA Journal', 'x', label='J'), labels), 'J')
        self.assertEqual(launcher.short_label('OSA Cockpit'), 'COC')
        self.assertEqual(launcher.short_label('OSA Manual Trades (Python)'), 'MT.py')
        self.assertEqual(launcher.short_label('News Queue and Hot List Settings'), 'NQHL')
        self.assertEqual(launcher.tile_name('OSA SIP Trader Flow'), 'SIP Trader Flow')
        self.assertEqual(launcher.tile_name('SIP Settings'), 'SIP Settings')

    def test_running_check(self):
        app = launcher.App('x', '{repo}/automate/osa_settings_gui.sh gui --window sip')
        argv = app.argv()
        self.assertTrue(launcher.is_running(app, [['bash'] + argv]))           # a script under its interpreter
        self.assertTrue(launcher.is_running(app, [argv + ['--more']]))
        self.assertFalse(launcher.is_running(app, [argv[:-1] + ['trader']]))   # another settings window
        self.assertFalse(launcher.is_running(launcher.App('x', 'echo "open'), [['echo']]))
        self.assertTrue(launcher.process_commands())                            # this test, at least

    def test_window_geometry_is_kept(self):
        self.assertEqual(launcher.read_geometry(self.cfg), '')                  # none yet: the default
        self.assertTrue(launcher.save_geometry(self.cfg, '700x300+40+50'))
        self.assertEqual(launcher.window_file(self.cfg).name, 'osa_launcher.window.json')
        self.assertEqual(launcher.read_geometry(self.cfg), '700x300+40+50')
        self.assertFalse(launcher.save_geometry(self.cfg, 'junk'))
        self.assertEqual(launcher.read_geometry(self.cfg), '700x300+40+50')
        launcher.window_file(self.cfg).write_text('{not json')
        self.assertEqual(launcher.read_geometry(self.cfg), '')
        launcher.window_file(self.cfg).write_text('["700x300+0+0"]')
        self.assertEqual(launcher.read_geometry(self.cfg), '')
        ro = Path(self.tmp.name) / 'ro'
        ro.mkdir()
        ro.chmod(0o500)
        try:
            self.assertFalse(launcher.save_geometry(ro / 'osa_launcher.ini', '700x300+0+0'))   # no harm
        finally:
            ro.chmod(0o700)
        # a size kept on a bigger screen is made to fit, and the window stays on the screen
        self.assertEqual(launcher.fit_geometry('3000x900+2500+800', 1920, 1080), '1920x900+0+180')
        self.assertEqual(launcher.fit_geometry('700x300+-50+40', 1920, 1080), '700x300+0+40')
        self.assertEqual(launcher.fit_geometry('700x300-0-0', 1920, 1080), '700x300+1220+780')
        self.assertEqual(launcher.fit_geometry('', 1920, 1080), '')

    @unittest.skipUnless(os.environ.get('OSA_LAUNCHER_GUI_TEST'), 'set OSA_LAUNCHER_GUI_TEST=1 (needs a display)')
    def test_window(self):
        launcher.ensure_config(self.cfg)
        names = [a.name for a in launcher.read_config(self.cfg)[1]]
        self.assertIn('OSA Journal', names)
        w = launcher.Launcher(self.cfg)
        try:
            w.update()
            self.assertEqual(sorted(t.app.name for t in w.tiles), sorted(names))     # a tile per app
            self.assertIn('apps', w.status.cget('text'))
            width, height = launcher.default_size(len(names))
            self.assertEqual((w.winfo_width(), w.winfo_height()), (width, height))   # nothing kept: the default
            self.assertLessEqual(height, 360)
            self.assertIn(w.columns, range(6, 9))
            for t in w.tiles:                                                       # nothing cut off in a tile
                for label in (t.big, t.name):
                    self.assertLessEqual(label.winfo_y() + label.winfo_reqheight(), launcher.TILE, t.app.name)
                    self.assertLessEqual(label.winfo_reqwidth(), launcher.TILE, t.app.name)
            self.assertFalse(w.scroll.winfo_ismapped())                             # every row shown
            w.geometry('450x420')
            for _ in range(20):
                w.update()
                time.sleep(0.05)
            self.assertEqual(w.columns, launcher.columns_for(w.canvas.winfo_width()))
            self.assertLess(w.columns, 6)                                           # reflowed
            w.close()
            self.assertTrue(launcher.read_geometry(self.cfg).startswith('450x420'))
        finally:
            try:
                w.destroy()
            except Exception:
                pass
        w = launcher.Launcher(self.cfg)                                             # the kept size comes back
        try:
            w.update()
            self.assertEqual((w.winfo_width(), w.winfo_height()), (450, 420))
        finally:
            w.destroy()


# ------------------------------------------------------------------------------------------------
# Every Tk window is in the launcher and has a desktop file (design rule 2026-11-01). A new Tk window without an entry
# fails here: add it to automate/osa_launcher.example.ini (with `added = YYYY-MM-DD`) and to WINDOWS in
# automate/osa_desktop_files.sh. The C++ windows live in osa_prod (11/23/2026): a C++ GUI here fails too.
# ------------------------------------------------------------------------------------------------
PYTHON = REPO / 'python'


def cpp_guis() -> set[str]:
    """The C++ GUI programs: the monitor programs of cpp/CMakeLists.txt, any cpp/bin program whose source uses
    wxWidgets, and osa_monitor when it is built."""
    text = (REPO / 'cpp' / 'CMakeLists.txt').read_text()
    m = re.search(r'set\(OSA_MONITOR_PROGRAMS([^)]*)\)', text)
    names = set(m.group(1).split()) if m else set()
    bin_dir = REPO / 'cpp' / 'bin'
    for prog in (bin_dir.iterdir() if bin_dir.is_dir() else []):
        src = REPO / 'cpp' / prog.name
        if src.is_dir() and any(re.search(r'#include\s*[<"](wx/|view_common)', f.read_text(errors='replace'))
                                for f in src.glob('*.cpp')):
            names.add(prog.name)
    if (REPO / 'cpp' / 'bin' / 'osa_monitor').exists():
        names.add('osa_monitor')
    return names


def tk_modules() -> list[Path]:
    """Every Python file (tests left out) with a Tk main window: a class derived from tk.Tk / tkinter.Tk."""
    out = []
    for path in sorted(PYTHON.rglob('*.py')):
        if 'tests' in path.parts or path.name.startswith('test_'):
            continue
        text = path.read_text(errors='replace')
        if 'Tk' not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ClassDef) and any(ast.unparse(b) in ('tk.Tk', 'tkinter.Tk', 'Tk')
                                                      for b in node.bases):
                out.append(path)
                break
    return out


def desktop_dry_run(home: str) -> dict:
    """{desktop id: {Exec, StartupWMClass, Icon, Name}} from osa_desktop_files.sh's dry run (writes nothing)."""
    env = dict(os.environ, OSA_PUBLIC_REPO=str(REPO), HOME=home)
    env.pop('XDG_DATA_HOME', None)
    out = subprocess.run(['bash', str(REPO / 'automate' / 'osa_desktop_files.sh')], env=env, capture_output=True,
                         text=True, timeout=60, check=True).stdout
    files, cur = {}, None
    for line in out.splitlines():
        m = re.match(r'Would write .*/applications/(\S+)\.desktop:$', line)
        if m:
            cur = files.setdefault(m.group(1), {})
        elif cur is not None and line.startswith('    ') and '=' in line:
            k, _, v = line.strip().partition('=')
            cur[k] = v
        elif not line.startswith('    '):
            cur = None
    assert 'Dry run: nothing written' in out
    return files


def obsolete_ids() -> set[str]:
    m = re.search(r'^OBSOLETE="([^"]*)"', (REPO / 'automate' / 'osa_desktop_files.sh').read_text(), re.M)
    return set(m.group(1).split())


class EveryGuiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {'OSA_PUBLIC_REPO': str(REPO), 'HOME': self.tmp.name})
        self.env.start()
        cp = launcher.read_config(launcher.example_file())
        self.apps = cp[1]
        self.commands = {a.command.replace('{repo}', str(REPO)): a for a in self.apps}
        self.desktop = desktop_dry_run(self.tmp.name)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_the_lists_are_found(self):
        names = {p.name for p in tk_modules()}
        self.assertTrue({'launcher.py', 'settings_gui.py', 'manual_gui.py', 'picks_gui.py', 'journal_app.py'} <= names,
                        names)

    def test_no_cpp_gui_in_osa_public(self):
        # personal 11/23/2026: osa_prod is the only home of the C++ windows; osa_public keeps the Python Tk windows
        self.assertEqual(cpp_guis(), set())
        self.assertFalse([c for c in self.commands if '/cpp/bin/' in c])
        self.assertFalse([d['Exec'] for d in self.desktop.values() if '/cpp/bin/' in d['Exec']])

    def test_every_tk_window_has_an_entry(self):
        obsolete = obsolete_ids()
        for path in tk_modules():
            rel = path.relative_to(PYTHON / 'osa_sip')
            module = importlib.import_module('.'.join(rel.with_suffix('').parts))
            with self.subTest(module=module.__name__):
                self.assertIn('set_window_icon(self)', path.read_text(), 'the OSA icon on the window')
                classes = {module.WM_CLASS}
                windows = getattr(module, 'WINDOWS', None)
                if windows:                         # settings_gui: one task bar entry per window
                    classes = {wm for wm, _title in windows.values()}
                    self.assertTrue(classes - obsolete)
                    classes -= obsolete              # windows replaced by the split ones (no entry on purpose)
                for wm in sorted(classes):
                    d = self.desktop.get(wm)
                    self.assertIsNotNone(d, f"{module.__name__}: no desktop file {wm}.desktop")
                    self.assertEqual(d['Icon'], 'osa')
                    if wm == launcher.WM_CLASS:
                        continue                     # the launcher itself: a desktop file, no entry in itself
                    self.assertTrue(d['Exec'] in self.commands, f"{wm}: no launcher entry runs {d['Exec']}")

    def test_every_entry_has_a_desktop_file_and_its_fields(self):
        execs = {d['Exec'] for d in self.desktop.values()}
        for command, app in self.commands.items():
            with self.subTest(app=app.name):
                self.assertTrue(command in execs, f"{app.name}: no desktop file runs it")
                self.assertTrue(app.description, f"{app.name}: no description")
                self.assertIn(app.group, ('Monitor', 'Trade', 'Settings'))
                self.assertEqual(app.problem(), '', app.name)


if __name__ == '__main__':
    unittest.main()
