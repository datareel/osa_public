// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/29/2026
// Date Last Modified: 10/29/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ------------- Program Description and Details ------------- //
// ----------------------------------------------------------- //
/*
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

OSA monitor: the regression control tab
*/
// ----------------------------------------------------------- //
#include "regression_control.h"
#include "view_common.h"
#include "human_controls.h"

#include <stdlib.h>
#include <time.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <sstream>

namespace osamon {

static const char *PHASE_NAMES[3] = { "pre", "regular", "post" };

static std::string NowText()
{
  time_t now = time(nullptr);
  struct tm lt;
  localtime_r(&now, &lt);
  char buf[32];
  strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%S", &lt);
  return buf;
}

static json ReadJson(const std::string &path)
{
  std::ifstream in(path);
  if(!in) return json();
  std::stringstream ss;
  ss << in.rdbuf();
  json j = json::parse(ss.str(), nullptr, false);
  return j.is_discarded() ? json() : j;
}

static bool WriteJson(const std::string &path, const json &j, std::string &error)
{
  std::error_code ec;
  std::filesystem::create_directories(std::filesystem::path(path).parent_path(), ec);
  std::string tmp = path + ".tmp";
  {
    std::ofstream out(tmp, std::ios::trunc);
    out << j.dump(1) << "\n";
    if(!out) { error = "cannot write " + tmp; return false; }
  }
  std::filesystem::rename(tmp, path, ec);
  if(ec) { error = ec.message(); return false; }
  return true;
}

RegressionControlPanel::RegressionControlPanel(wxWindow *parent, const std::string &data_root,
                                               const std::string &osa_home, std::function<std::string()> mode,
                                               const std::string &api)
  : wxScrolledWindow(parent, wxID_ANY), root_(data_root), home_(osa_home), api_(api), mode_(mode)
{
  SetBackgroundColour(pal.surface);
  SetScrollRate(0, 10);
  wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
  wxStaticText *title = new wxStaticText(this, wxID_ANY, "Regression control (human correction)");
  title->SetFont(UiFont(10.5, true));
  title->SetForegroundColour(pal.text);
  s->Add(title, 0, wxALL, 8);
  wxStaticText *l = new wxStaticText(this, wxID_ANY, "Reason (recorded with the change)");
  l->SetForegroundColour(pal.muted); l->SetFont(UiFont(8.5));
  s->Add(l, 0, wxLEFT | wxRIGHT, 8);
  reason_ = new wxTextCtrl(this, wxID_ANY, "");
  reason_->SetHint("why: regime change, bad fit, ...");
  s->Add(reason_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 8);
  models_[0].name = "sip"; models_[0].title = "SIP model (scores and levels)";
  models_[1].name = "sip_trader"; models_[1].title = "SIP trader (buy price, size, score floor)";
  for(Model &m : models_) Build(m, s);
  note_ = new wxStaticText(this, wxID_ANY, "");
  note_->SetForegroundColour(pal.warn);
  note_->SetFont(UiFont(8));
  s->Add(note_, 0, wxEXPAND | wxALL, 8);
  wxStaticText *hint = new wxStaticText(this, wxID_ANY,
    "Overrides only make corrections smaller or older, never larger. SIP reads them at its next run, the "
    "trader at its next cycle.");
  hint->SetForegroundColour(pal.muted); hint->SetFont(UiFont(8)); hint->Wrap(WrapWidth());
  s->Add(hint, 0, wxALL, 8);
  SetSizer(s);
  UpdateState();
}

void RegressionControlPanel::Build(Model &m, wxSizer *s)
{
  wxStaticText *t = new wxStaticText(this, wxID_ANY, wxString::FromUTF8(m.title));
  t->SetFont(UiFont(9.5, true)); t->SetForegroundColour(pal.text);
  s->Add(t, 0, wxLEFT | wxRIGHT | wxTOP, 8);
  m.fit = new wxStaticText(this, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxST_NO_AUTORESIZE);
  m.fit->SetFont(UiFont(8)); m.fit->SetForegroundColour(pal.text2);
  s->Add(m.fit, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, 8);
  m.state = new wxStaticText(this, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxST_NO_AUTORESIZE);
  m.state->SetFont(UiFont(8.5));
  s->Add(m.state, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, 8);

  m.apply = new wxCheckBox(this, wxID_ANY, "Apply the corrections");
  m.apply->SetForegroundColour(pal.text);
  s->Add(m.apply, 0, wxLEFT | wxRIGHT | wxTOP, 8);
  wxBoxSizer *offs = new wxBoxSizer(wxHORIZONTAL);
  wxStaticText *ol = new wxStaticText(this, wxID_ANY, "Off in:");
  ol->SetForegroundColour(pal.text2);
  offs->Add(ol, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 6);
  for(int i = 0; i < 3; i++) {
    m.off[i] = new wxCheckBox(this, wxID_ANY, PHASE_NAMES[i]);
    m.off[i]->SetForegroundColour(pal.text);
    offs->Add(m.off[i], 0, wxRIGHT, 6);
  }
  s->Add(offs, 0, wxLEFT | wxRIGHT | wxTOP, 8);
  wxBoxSizer *st = new wxBoxSizer(wxHORIZONTAL);
  m.strength_label = new wxStaticText(this, wxID_ANY, "Strength 100%");
  m.strength_label->SetForegroundColour(pal.text2);
  m.strength = new wxSlider(this, wxID_ANY, 100, 0, 100);
  st->Add(m.strength_label, 0, wxALIGN_CENTER_VERTICAL);
  st->Add(m.strength, 1, wxEXPAND);
  s->Add(st, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, 8);
  m.freeze = new wxCheckBox(this, wxID_ANY, "Freeze on the current fit");
  m.freeze->SetForegroundColour(pal.text);
  s->Add(m.freeze, 0, wxLEFT | wxRIGHT | wxTOP | wxBOTTOM, 8);

  Model *mp = &m;
  m.apply->Bind(wxEVT_CHECKBOX, [this, mp](wxCommandEvent &) {
    bool on = mp->apply->GetValue();
    Save(*mp, on ? "apply the corrections again" : "stop applying the corrections (the model keeps fitting)",
         [on](json &d) { d["apply"] = on; });
  });
  for(int i = 0; i < 3; i++) {
    m.off[i]->Bind(wxEVT_CHECKBOX, [this, mp, i](wxCommandEvent &) {
      bool off = mp->off[i]->GetValue();
      std::string p = PHASE_NAMES[i];
      Save(*mp, (off ? "no corrections in the " : "corrections again in the ") + p + " session", [off, p](json &d) {
        json list = json::array();
        for(const json &x : d.value("phases_off", json::array())) if(x.is_string() && x.get<std::string>() != p) list.push_back(x);
        if(off) list.push_back(p);
        d["phases_off"] = list;
      });
    });
  }
  m.strength->Bind(wxEVT_SLIDER, [mp](wxCommandEvent &) {
    mp->strength_label->SetLabel(wxString::Format("Strength %d%%", mp->strength->GetValue()));
  });
  m.strength->Bind(wxEVT_SCROLL_CHANGED, [this, mp](wxScrollEvent &) {
    int v = mp->strength->GetValue();
    Save(*mp, wxString::Format("every correction at %d%% of its fitted size", v).ToStdString(),
         [v](json &d) { d["strength"] = v / 100.0; });
  });
  m.freeze->Bind(wxEVT_CHECKBOX, [this, mp](wxCommandEvent &) {
    bool on = mp->freeze->GetValue();
    if(on) {
      std::error_code ec;
      std::string from = Dir(*mp) + "/corrections.json";
      if(!std::filesystem::exists(from, ec)) {
        wxMessageBox("There is no fit to freeze yet.", "OSA regression control");
        UpdateState();
        return;
      }
    }
    Save(*mp, on ? "keep applying the current fit (newer fits are not used until unfrozen)"
                 : "apply the newest fit again", [this, mp, on](json &d) {
      d["freeze"] = on;
      if(on) {
        std::error_code ec;
        std::string frozen = Override(*mp, "frozen.json");     // db/regression/<model>/, else the old var/ one
        std::filesystem::create_directories(std::filesystem::path(frozen).parent_path(), ec);
        std::filesystem::copy_file(Dir(*mp) + "/corrections.json", frozen,
                                   std::filesystem::copy_options::overwrite_existing, ec);
        json fz = ReadJson(frozen);
        d["frozen_generated"] = fz.value("generated", "");
      }
    });
  });
}

std::string RegressionControlPanel::Override(const Model &m, const std::string &name) const
{
  return RegressionOverrideFile(root_, m.name, name);
}

std::string RegressionControlPanel::Dir(const Model &m) const
{
  return root_ + "/var/osa_regression/" + m.name;
}

static std::string Pct(double v) { char b[32]; snprintf(b, sizeof(b), "%+.1f%%", v * 100); return b; }

std::string RegressionControlPanel::FitText(const Model &m) const
{
  json d = ReadJson(Dir(m) + "/corrections.json");
  if(!d.is_object()) return "no fit yet";
  std::string gen = d.value("generated", "");
  std::string out = "fit " + (gen.length() >= 16 ? gen.substr(5, 11) : gen) + " (" + d.value("host", "") + ")";
  char buf[200];
  if(m.name == "sip") {
    for(const char *p : PHASE_NAMES) {
      if(!d["phases"].contains(p)) continue;
      const json &f = d["phases"][p];
      snprintf(buf, sizeof(buf), "\n%s: score %+.1f, buy x%.2f, targets x%.2f, stop x%.2f", p,
               f.value("score_offset", 0.0), f.value("dip_factor", 1.0), f.value("target_factor", 1.0),
               f.value("stop_factor", 1.0));
      out += buf;
    }
  }
  else {
    std::string mode = mode_() == "live_preview" ? "live" : mode_();
    const json fit = d.contains("apis") && d["apis"].contains(api_) && d["apis"][api_].contains(mode)
                     ? d["apis"][api_][mode] : json();
    if(!fit.is_object()) return out + "\n" + mode + ": no fit";
    if(!fit.value("active", false)) out += "\n" + mode + ": not enough trades yet (paper's careful parts apply)";
    for(const char *p : PHASE_NAMES) {
      if(!fit.contains("phases") || !fit["phases"].contains(p)) continue;
      const json &f = fit["phases"][p];
      snprintf(buf, sizeof(buf), "\n%s: buy %+.2f%%, size x%.3f, floor %+.1f (%d trades)", p,
               f.value("entry_offset_pct", 0.0), f.value("size_factor", 1.0), f.value("floor_raise", 0.0),
               f.value("trades", 0));
      out += buf;
    }
  }
  return out;
}

void RegressionControlPanel::UpdateState()
{
  std::error_code ec;
  // osa_prod reads human.json in C++ (cpp/osa_trader/corrections.h, cpp/osa_sip_inputs/sip_inputs.h)
  ok_ = std::filesystem::exists(home_ + "/cpp/bin/osa_trader", ec);
  for(Model &m : models_) {
    json d = ReadJson(Override(m, "human.json"));
    if(!d.is_object()) d = json::object();
    bool apply = d.value("apply", true), freeze = d.value("freeze", false);
    double strength = d.value("strength", 1.0);
    std::vector<std::string> off;
    for(const json &x : d.value("phases_off", json::array())) if(x.is_string()) off.push_back(x.get<std::string>());
    if(m.apply->GetValue() != apply) m.apply->SetValue(apply);
    if(m.freeze->GetValue() != freeze) m.freeze->SetValue(freeze);
    for(int i = 0; i < 3; i++) {
      bool o = std::find(off.begin(), off.end(), PHASE_NAMES[i]) != off.end();
      if(m.off[i]->GetValue() != o) m.off[i]->SetValue(o);
    }
    int sv = (int)(strength * 100 + 0.5);
    if(!m.strength->HasCapture() && m.strength->GetValue() != sv) {
      m.strength->SetValue(sv);
      m.strength_label->SetLabel(wxString::Format("Strength %d%%", sv));
    }
    for(wxWindow *w : std::initializer_list<wxWindow *>{ m.apply, m.off[0], m.off[1], m.off[2], m.strength, m.freeze })
      w->Enable(ok_);
    wxString fit = wxString::FromUTF8(FitText(m));
    if(m.fit->GetLabel() != fit) { m.fit->SetLabel(fit); m.fit->Wrap(WrapWidth()); }
    std::string state;
    if(!apply) state = "OFF (by you)";
    else {
      if(freeze) state += "frozen on " + d.value("frozen_generated", std::string("?")).substr(0, 16);
      if(strength < 1) state += (state.empty() ? "" : ", ") + std::string(wxString::Format("strength %d%%", sv).ToStdString());
      if(!off.empty()) {
        std::string o;
        for(const std::string &p : off) o += (o.empty() ? "" : ", ") + p;
        state += (state.empty() ? "" : ", ") + std::string("off in ") + o;
      }
      if(state.empty()) state = "applied as fitted";
    }
    wxString st = wxString::FromUTF8(state);
    if(m.state->GetLabel() != st) { m.state->SetLabel(st); m.state->Wrap(WrapWidth()); }
    m.state->SetForegroundColour(state == "applied as fitted" ? pal.up : pal.warn);
  }
  wxString note = ok_ ? wxString() : wxString::FromUTF8("Not read by the installed code yet:\nneeds branch human-controls.");
  if(note_->GetLabel() != note) { note_->SetLabel(note); note_->Wrap(WrapWidth()); }
  FitInside();
  Layout();
}

void RegressionControlPanel::Save(Model &m, const std::string &what, std::function<void(json &)> change)
{
  std::string mode = mode_();
  std::string text = m.title + ": " + what + "\n\nApplies to every account mode (the corrections are shared).\nFile: " +
                     Override(m, "human.json");
  wxMessageDialog dlg(this, wxString::FromUTF8(text), "Confirm regression override", wxYES_NO | wxNO_DEFAULT | wxICON_QUESTION);
  dlg.SetYesNoLabels("Apply", "Cancel");
  if(!ok_ || dlg.ShowModal() != wxID_YES) { UpdateState(); return; }
  json d = ReadJson(Override(m, "human.json"));
  if(!d.is_object()) d = json::object();
  change(d);
  std::string reason = reason_->GetValue().ToStdString();
  if(!reason.empty()) d["reason"] = reason;
  d["updated"] = NowText();
  d["by"] = "osa_monitor";
  std::string error;
  bool ok = WriteJson(Override(m, "human.json"), d, error);
  json rec = { {"time", NowText()}, {"action", "regression_override"}, {"model", m.name}, {"detail", what},
               {"override", d}, {"reason", reason}, {"rc", ok ? 0 : 1}, {"mode", mode},
               {"user", getenv("USER") ? getenv("USER") : ""} };
  AppendHumanAction(root_, rec);         // db/monitor/human_actions.jsonl, else the old var/osa_monitor one
  if(!ok) wxMessageBox(wxString::FromUTF8("Could not save: " + error), "OSA regression control", wxICON_ERROR);
  UpdateState();
}

} // namespace osamon
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
