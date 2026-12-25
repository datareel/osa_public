// SPDX-License-Identifier: GPL-3.0-or-later
// osa_launcher: the OSA app launcher, adapted from ooa_prod's ooa_launcher (itself a copy of the old OSA's C++
// launcher). One window of square tiles, one per app, from ~/.config/osa/osa_launcher.cfg (written from
// osa_prod/automate/osa_launcher.example.cfg on the first run; the format is in launcher_config.h).
//
//   osa_launcher [--config=FILE]          the window
//   osa_launcher --list [--config=FILE]   the apps, one per line (name, group, state, command); no display
//   osa_launcher --check [--config=FILE]  exit 0 when every shown app can start, 1 when one cannot (says why)
//
// Click a tile to start its app (detached: its own session, output to ~/.cache/osa_launcher/<name>.log): that
// is the launcher's only process action. Right-click for its log and command; hover for its description. The dot
// is green while the app runs, grey when it can start and red when it cannot. An app with hide_missing = yes has
// no tile until its program is there (the news window, until it is built).
#include <csignal>
#include <iostream>

#include <wx/wx.h>
#include <wx/dcbuffer.h>
#include <wx/display.h>
#include <wx/utils.h>
#include <wx/wrapsizer.h>

#include "launcher_config.h"
#include "gui_common.h"
#include "view_common.h"

using namespace osagui;
using namespace osalaunch;

const char *VersionString = "1.0";
const char *ProgramDescription = "OSA app launcher";

static const int TILE = 96, GAP = 6, PAD = 8, DEFAULT_COLUMNS = 9, MAX_HEIGHT = 380;
static const char *GROUP_COLOURS[] = {"#2f6fb0", "#b0582f", "#3c8a4a", "#7a4fa8", "#a8862f", "#2f8f8f", "#a83f6a"};

struct Options {
  std::string config = ConfigFile();
  std::string snapshot;
};
static Options options;

static std::map<std::string, std::string> ExampleLabels()
{
  std::map<std::string, std::string> out;
  Config ex = ReadConfig(ExampleFile());
  for(const App &a : ex.apps) if(!a.label.empty()) out[a.name] = a.label;
  return out;
}

// ----------------------------------------------------------- //
// One tile
// ----------------------------------------------------------- //
class Tile : public wxPanel {
public:
  Tile(wxWindow *parent, const App &app, const std::string &label, const wxColour &colour)
    : wxPanel(parent, wxID_ANY, wxDefaultPosition, wxSize(TILE, TILE)), app_(app), label_(label), colour_(colour)
  {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    SetMinSize(wxSize(TILE, TILE));
    Bind(wxEVT_PAINT, &Tile::OnPaint, this);
    Bind(wxEVT_ENTER_WINDOW, [this](wxMouseEvent &) { hover_ = true; Refresh(); });
    Bind(wxEVT_LEAVE_WINDOW, [this](wxMouseEvent &) { hover_ = false; Refresh(); });
    SetCursor(wxCursor(wxCURSOR_HAND));
  }
  const App &app() const { return app_; }
  void SetState(bool running, const std::string &problem)
  {
    if(running == running_ && problem == problem_) return;
    running_ = running;
    problem_ = problem;
    std::string tip = app_.name;
    if(!app_.description.empty()) tip += "\n" + app_.description;
    if(!problem_.empty()) tip += "\nCannot start: " + problem_;
    else if(running_) tip += "\nRunning (click to start another)";
    SetToolTip(wxString::FromUTF8(tip));
    Refresh();
  }

private:
  void OnPaint(wxPaintEvent &)
  {
    wxAutoBufferedPaintDC dc(this);
    wxSize sz = GetClientSize();
    dc.SetBackground(wxBrush(GetParent()->GetBackgroundColour()));
    dc.Clear();
    wxColour c = hover_ ? colour_.ChangeLightness(115) : colour_;
    dc.SetPen(wxPen(c.ChangeLightness(80)));
    dc.SetBrush(wxBrush(c));
    dc.DrawRoundedRectangle(0, 0, sz.x, sz.y, 8);
    wxFont big = UiFont(label_.size() > 4 ? 15 : 19, true), small = UiFont(7.5);
    dc.SetTextForeground(*wxWHITE);
    dc.SetFont(big);
    wxString l = wxString::FromUTF8(label_);
    wxSize lt = dc.GetTextExtent(l);
    dc.DrawText(l, (sz.x - lt.x) / 2, sz.y / 2 - lt.y + 4);
    dc.SetFont(small);
    std::string name = osagui::Fit(dc, TileName(app_.name), sz.x - 8, small);
    wxSize nt = dc.GetTextExtent(wxString::FromUTF8(name));
    dc.DrawText(wxString::FromUTF8(name), (sz.x - nt.x) / 2, sz.y - nt.y - 8);
    wxColour dot = !problem_.empty() ? wxColour(220, 60, 60) : running_ ? wxColour(70, 220, 90) : wxColour(200, 200, 200);
    dc.SetPen(wxPen(wxColour(255, 255, 255), 1));
    dc.SetBrush(wxBrush(dot));
    dc.DrawCircle(sz.x - 11, 11, 5);
  }

  App app_;
  std::string label_, problem_ = "\x01";
  wxColour colour_;
  bool running_ = false, hover_ = false;
};

// ----------------------------------------------------------- //
// The Add dialog
// ----------------------------------------------------------- //
class AddDialog : public wxDialog {
public:
  AddDialog(wxWindow *parent) : wxDialog(parent, wxID_ANY, "Add an app", wxDefaultPosition, wxDefaultSize,
                                         wxDEFAULT_DIALOG_STYLE | wxRESIZE_BORDER)
  {
    wxFlexGridSizer *g = new wxFlexGridSizer(2, 6, 8);
    g->AddGrowableCol(1);
    auto row = [&](const char *label, wxTextCtrl *&t, const char *hint) {
      g->Add(new wxStaticText(this, wxID_ANY, label), 0, wxALIGN_CENTER_VERTICAL);
      t = new wxTextCtrl(this, wxID_ANY, "", wxDefaultPosition, wxSize(460, -1));
      t->SetHint(hint);
      g->Add(t, 1, wxEXPAND);
    };
    row("Name", name_, "OSA My Window");
    row("Command", command_, "{repo}/osa_prod/cpp/bin/osa_cockpit");
    row("Description", description_, "one line (optional)");
    row("Group", group_, "Monitor, Trade, Settings ... (optional)");
    row("Label", label_, "big letters on the tile (optional)");
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    top->Add(g, 1, wxEXPAND | wxALL, 12);
    top->Add(new wxStaticText(this, wxID_ANY, "{repo} = " + wxString::FromUTF8(RepoDir()) + ",  {home} = your home folder,  {data} = " +
                                                wxString::FromUTF8(DataDir())), 0, wxLEFT | wxRIGHT, 12);
    top->Add(CreateStdDialogButtonSizer(wxOK | wxCANCEL), 0, wxEXPAND | wxALL, 12);
    SetSizerAndFit(top);
  }
  App Value() const
  {
    App a;
    a.name = Trim(name_->GetValue().ToStdString(wxConvUTF8));
    a.command = Trim(command_->GetValue().ToStdString(wxConvUTF8));
    a.description = Trim(description_->GetValue().ToStdString(wxConvUTF8));
    a.group = Trim(group_->GetValue().ToStdString(wxConvUTF8));
    if(a.group.empty()) a.group = "Apps";
    a.label = Trim(label_->GetValue().ToStdString(wxConvUTF8));
    return a;
  }

private:
  wxTextCtrl *name_, *command_, *description_, *group_, *label_;
};

// ----------------------------------------------------------- //
// The window
// ----------------------------------------------------------- //
class LauncherFrame : public wxFrame {
public:
  LauncherFrame() : wxFrame(nullptr, wxID_ANY, "OSA apps")
  {
    SetOsaIcons(this);
    AddOsaHelpMenu(this);
    SetBackgroundColour(pal.bg);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    grid_ = new wxScrolledWindow(this, wxID_ANY);
    grid_->SetBackgroundColour(pal.bg);
    grid_->SetScrollRate(0, 16);
    top->Add(grid_, 1, wxEXPAND);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    auto button = [&](const char *label, const char *tip, std::function<void()> fn) {
      wxButton *b = new wxButton(this, wxID_ANY, label);
      b->SetToolTip(tip);
      b->Bind(wxEVT_BUTTON, [fn](wxCommandEvent &) { fn(); });
      bar->Add(b, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    };
    button("Add...", "Add an app to the configuration", [this]() { Add(); });
    button("Edit config", "Open the configuration file in the text editor", [this]() { EditConfig(); });
    button("Reload", "Read the configuration file again", [this]() { Reload(); });
    button("Logs", "Open the folder of the apps' logs", [this]() { OpenPath(LogDir()); });
    status_ = new wxStaticText(this, wxID_ANY, "");
    status_->SetForegroundColour(pal.text2);
    bar->Add(status_, 1, wxALIGN_CENTER_VERTICAL | wxLEFT | wxRIGHT, 12);
    top->Add(bar, 0, wxEXPAND | wxTOP | wxBOTTOM, 6);
    SetSizer(top);
    Reload();
    RestoreGeometry();
    timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { UpdateStates(); });
    timer_.Start(2000);
    Bind(wxEVT_CLOSE_WINDOW, [this](wxCloseEvent &e) { SaveGeometry(); e.Skip(); });
  }

private:
  void Say(const std::string &s) { status_->SetLabel(wxString::FromUTF8(s)); }

  void Reload()
  {
    EnsureConfig(options.config, ExampleFile());
    Config c = ReadConfig(options.config);
    SetTitle(wxString::FromUTF8(c.Title()));
    grid_->DestroyChildren();
    tiles_.clear();
    wxWrapSizer *wrap = new wxWrapSizer(wxHORIZONTAL);
    std::vector<App> apps = TileOrder(c.apps);
    std::map<std::string, std::string> labels = ExampleLabels();
    std::vector<std::string> groups;
    for(const App &a : apps) {
      if(std::find(groups.begin(), groups.end(), a.group) == groups.end()) groups.push_back(a.group);
      size_t gi = std::find(groups.begin(), groups.end(), a.group) - groups.begin();
      Tile *t = new Tile(grid_, a, TileLabel(a, labels), wxColour(GROUP_COLOURS[gi % 7]));
      t->Bind(wxEVT_LEFT_UP, [this, t](wxMouseEvent &) { Start(t->app()); });
      t->Bind(wxEVT_RIGHT_UP, [this, t](wxMouseEvent &) { Menu(t); });
      wrap->Add(t, 0, wxALL, GAP / 2);
      tiles_.push_back(t);
    }
    grid_->SetSizer(wrap);
    wrap->SetMinSize(wxSize(TILE + 2 * PAD, TILE + 2 * PAD));
    grid_->FitInside();
    grid_->Layout();
    Layout();
    std::string note = std::to_string(apps.size()) + " apps from " + options.config + "   (virtual only)";
    if(!c.errors.empty()) note += "   (" + std::to_string(c.errors.size()) + " bad line(s): " + c.errors[0] + ")";
    Say(note);
    UpdateStates();
  }

  void UpdateStates()
  {
    auto procs = ProcessCommands();
    for(Tile *t : tiles_) t->SetState(IsRunning(t->app(), procs), Problem(t->app()));
  }

  void Start(const App &a)
  {
    std::string err;
    long pid = Launch(a, err);
    if(pid < 0) { Tell(this, wxString::FromUTF8(a.name), wxString::FromUTF8("Cannot start it: " + err), MsgKind::error); return; }
    Say("Started " + a.name + " (pid " + std::to_string(pid) + "), log " + LogFile(a));
    CallAfter([this]() { UpdateStates(); });
  }

  void Menu(Tile *t)
  {
    App a = t->app();
    wxMenu m;
    m.Append(1, "Start");
    m.Append(2, "Open its log");
    m.Append(3, "Show its command");
    int id = GetPopupMenuSelectionFromUser(m);
    if(id == 1) Start(a);
    else if(id == 2) {
      std::error_code ec;
      if(!fs::exists(LogFile(a), ec)) Tell(this, wxString::FromUTF8(a.name), wxString::FromUTF8("No log yet: " + LogFile(a)));
      else OpenPath(LogFile(a));
    }
    else if(id == 3) {
      std::string line;
      for(const std::string &x : Argv(a.command)) line += (line.empty() ? "" : " ") + x;
      std::string why = Problem(a);
      Tell(this, wxString::FromUTF8(a.name), wxString::FromUTF8("command = " + a.command + "\n\nruns: " + line +
                                                                (why.empty() ? "" : "\n\nCannot start: " + why)));
    }
  }

  void Add()
  {
    AddDialog d(this);
    if(d.ShowModal() != wxID_OK) return;
    std::string err = AddApp(options.config, d.Value());
    if(!err.empty()) { Tell(this, "Add an app", wxString::FromUTF8(err), MsgKind::error); return; }
    Reload();
  }

  void EditConfig()
  {
    EnsureConfig(options.config, ExampleFile());
    const char *ed = getenv("VISUAL");
    if(!ed || !*ed) ed = getenv("OSA_LAUNCHER_EDITOR");
    if(ed && *ed) {
      App e;
      e.name = "editor";
      e.command = std::string(ed) + " '" + options.config + "'";
      std::string err;
      if(Launch(e, err) > 0) return;
    }
    OpenPath(options.config);
  }

  void OpenPath(const std::string &path)
  {
    std::error_code ec;
    fs::create_directories(fs::is_directory(path, ec) || path == LogDir() ? path : fs::path(path).parent_path().string(), ec);
    App o;
    o.name = "xdg-open";
    o.command = "xdg-open '" + path + "'";
    std::string err;
    if(Launch(o, err) < 0) Tell(this, "Open", wxString::FromUTF8("Cannot open " + path + ": " + err), MsgKind::error);
  }

  void RestoreGeometry()
  {
    std::string text;
    int w = 0, h = 0, x = 0, y = 0;
    if(ReadText(WindowFile(options.config), text) && sscanf(text.c_str(), "%d %d %d %d", &w, &h, &x, &y) == 4 && w > 100 && h > 80) {
      wxRect r(x, y, w, h);
      bool on = false;
      for(unsigned i = 0; i < wxDisplay::GetCount(); i++) if(wxDisplay(i).GetGeometry().Intersects(r)) on = true;
      SetSize(on ? r : wxRect(wxDefaultPosition, wxSize(w, h)));
      if(!on) Centre();
      return;
    }
    int n = std::max<int>(1, (int)tiles_.size());
    int cols = std::max(1, std::min(DEFAULT_COLUMNS, n)), rows = (n + cols - 1) / cols;
    int gw = std::max(cols, 4) * (TILE + GAP) + 2 * PAD + 24, gh = rows * (TILE + GAP) + 2 * PAD + 200;   // + the menu and button bars
    SetSize(wxSize(gw, std::min(MAX_HEIGHT + 120, gh)));
    Centre();
  }

  void SaveGeometry()
  {
    if(IsIconized() || IsMaximized()) return;
    wxRect r = GetRect();
    WriteAtomic(WindowFile(options.config), std::to_string(r.width) + " " + std::to_string(r.height) + " " +
                                            std::to_string(r.x) + " " + std::to_string(r.y) + "\n");
  }

  wxScrolledWindow *grid_;
  wxStaticText *status_;
  std::vector<Tile *> tiles_;
  wxTimer timer_;
};

class LauncherApp : public wxApp {
public:
  bool OnInit() override
  {
    wxInitAllImageHandlers();
    SetAppName("osa_launcher");
    pal.Load();
    LauncherFrame *f = new LauncherFrame();
    f->Show();
    if(!options.snapshot.empty()) osagui::ArmSnapshot(f, options.snapshot, 2500, [] { return true; });
    return true;
  }
};

wxIMPLEMENT_APP_NO_MAIN(LauncherApp);

static void Usage()
{
  std::cout << ProgramDescription << " version " << VersionString << "\n"
            << "Usage: osa_launcher [--config=FILE] [--list | --check]\n"
            << "  --config=FILE   the apps (default $OSA_LAUNCHER_CONFIG or ~/.config/osa/osa_launcher.cfg,\n"
            << "                  written from " << ExampleFile() << " on the first run)\n"
            << "  --list          the apps, one per line (no window)\n"
            << "  --check         exit 0 when every app can start, else 1 (no window)\n"
            << "  --snapshot=FILE write the window to a PNG, then exit\n";
}

int main(int argc, char **argv)
{
  bool list = false, check = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") { Usage(); return 0; }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--config") options.config = v;
    else if(a == "--list") list = true;
    else if(a == "--check") check = true;
    else if(a == "--snapshot") options.snapshot = v;
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; Usage(); return 1; }
  }
  signal(SIGCHLD, SIG_IGN);   // the apps are detached: no zombie when one ends while the launcher runs
  if(list || check) {
    EnsureConfig(options.config, ExampleFile());
    Config c = ReadConfig(options.config);
    for(const std::string &e : c.errors) std::cerr << "WARNING - " << options.config << ": " << e << "\n";
    auto procs = ProcessCommands();
    int bad = 0;
    for(const App &a : c.apps) {
      if(Hidden(a)) {
        if(list) std::cout << a.name << "\t" << a.group << "\thidden until its program is there\t" << a.command << "\n";
        continue;
      }
      std::string why = Problem(a);
      if(!why.empty()) bad++;
      if(list) std::cout << a.name << "\t" << a.group << "\t" << (why.empty() ? (IsRunning(a, procs) ? "running" : "ready") : "cannot start: " + why)
                         << "\t" << a.command << "\n";
      else if(!why.empty()) std::cout << a.name << ": " << why << "\n";
    }
    size_t shown = TileOrder(c.apps).size();
    if(check) std::cout << shown - bad << " of " << shown << " apps can start\n";
    return bad ? 1 : 0;
  }
  int one = 1;   // the options are ours: wx sees only the program name
  return wxEntry(one, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
