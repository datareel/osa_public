#!/usr/bin/env python3
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Build the HTML manual (docs/html/) from the Markdown pages in docs/.

    python3 tools/docs/build_docs.py           write docs/html/
    python3 tools/docs/build_docs.py --check   exit 1 when docs/html/ is not what the pages make (a guard test runs it)

Python standard library only. The Markdown is the small set the pages use: headings, paragraphs, lists (two levels),
tables, fenced code, block quotes (a "**Note:**" or "**Warning:**" quote is a callout), inline code, bold, italics
and links. A link to another page (`cores.md`, `cores.md#models`) becomes a link to its HTML page.

A page's title is its "# " heading and its summary the first paragraph after it. The manual has three sections,
each with its own groups in the side menu: Overview, Production engine (C++) (docs/engine/*.md, written to
docs/html/engine/) and Public code (Python) (docs/*.md). PAGES sets the order of the Overview and Python pages: a
docs/*.md page missing from it, or listed and missing, stops the build. ENGINE_PAGES sets the order of the engine
pages; an engine page not listed there comes last in its own group. Every relative link of every built page must
name a built file, or the build (and --check) fails.
"""
import argparse
import html
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
DOCS = os.path.join(REPO, "docs")
OUT = os.path.join(DOCS, "html")
ASSETS = os.path.join(HERE, "assets")
ASSET_FILES = ("ocacore.css", "ocacore.js", "docs.css", "docs.js", "ocacore_mark.svg")

OVERVIEW = "Overview"
ENGINE = "Production engine (C++)"
PYTHON = "Public code (Python)"

PAGES = [
    (OVERVIEW, "Overview", ["overview"]),
    (PYTHON, "Start", ["index", "getting_started", "developer_workflow", "operations", "testing"]),
    (PYTHON, "Cores", ["cores", "core_settings", "manual_switches", "ai_cores", "ticker_cap", "brokers", "live_path"]),
    (PYTHON, "Manager", ["manager_jobs", "health", "readiness", "reports", "audit", "gui"]),
    (PYTHON, "Data", ["data_providers", "market_data", "news_service", "sip_plan", "sip_pages", "sip_charts",
              "sip_confidence", "hold_plans", "lists", "own_data_feed"]),
    (PYTHON, "Files and memory", ["osa_inputs", "osa_outputs", "memory", "memory_store", "memory_replication", "replay_archive",
                          "takeover", "engine_only"]),
]

ENGINE_PAGES = [
    ("Start", ["index", "install_build", "deployment", "configuration", "testing", "cli_reference"]),
    ("Trading", ["cores", "edge_cores", "screeners", "manual_switches", "level2", "virtual_fills", "brokers_live_path"]),
    ("Manager", ["manager_jobs", "health_alerts", "readiness", "reports", "audit", "site_export", "core_admin",
                 "learning_db"]),
    ("Data", ["data_providers", "market_data", "news", "sip_plan", "sip_pages", "sip_charts", "sip_confidence",
              "hold_plans", "lists"]),
    ("Operations", ["memory_replication", "takeover_operations", "retention_replay_archive", "file_contracts",
                    "windows"]),
]
SECTIONS = (OVERVIEW, ENGINE, PYTHON)


def version():
    try:
        return read_text(os.path.join(REPO, "version.txt")).strip()
    except OSError:
        return ""


# ---- inline -------------------------------------------------------------------------------------------------------

def link_target(t):
    if re.match(r"^[a-z]+:", t) or t.startswith("#"):
        return t
    m = re.match(r"^((?:\.\./|[A-Za-z0-9_]+/)*[A-Za-z0-9_]+)\.md(#.*)?$", t)
    if m:
        return m.group(1) + ".html" + (m.group(2) or "")
    return t


def inline(text):
    parts = re.split(r"(`[^`]+`)", text)
    out = []
    for p in parts:
        if len(p) > 1 and p.startswith("`") and p.endswith("`"):
            out.append("<code>" + html.escape(p[1:-1].replace("\\|", "|"), quote=False) + "</code>")
            continue
        p = html.escape(p, quote=False)
        p = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)",
                   lambda m: '<a href="' + html.escape(link_target(html.unescape(m.group(2)))) + '">' + m.group(1) + "</a>", p)
        p = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", p)
        p = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", p)
        p = p.replace("\\|", "|")
        out.append(p)
    return "".join(out)


def slugify(text, seen):
    s = re.sub(r"<[^>]+>", "", text)
    s = html.unescape(s).lower()
    s = re.sub(r"[^a-z0-9 _-]", "", s).strip().replace(" ", "-")
    s = re.sub(r"-+", "-", s) or "section"
    base, n = s, 1
    while s in seen:
        n += 1
        s = f"{base}-{n}"
    seen.add(s)
    return s


# ---- blocks -------------------------------------------------------------------------------------------------------

def code_block(code, lang):
    return (f'<div class="code"><div class="code-bar"><span>{html.escape(lang or "text")}</span>'
            '<button class="copy" type="button" aria-label="Copy" title="Copy">Copy</button></div>'
            f'<pre><code>{html.escape(code.rstrip())}</code></pre></div>')


def table(rows):
    def cells(line):
        line = line.strip()
        if line.startswith("|"):
            line = line[1:]
        if line.endswith("|") and not line.endswith("\\|"):
            line = line[:-1]
        return [c.strip() for c in re.split(r"(?<!\\)\|", line)]
    head = cells(rows[0])
    body = [cells(r) for r in rows[2:]]
    h = ['<div class="table-wrap"><table><thead><tr>']
    h += ["<th>" + inline(c) + "</th>" for c in head]
    h.append("</tr></thead><tbody>")
    for r in body:
        h.append("<tr>" + "".join("<td>" + inline(c) + "</td>" for c in r) + "</tr>")
    h.append("</tbody></table></div>")
    return "".join(h)


LIST_ITEM = re.compile(r"^( *)([-*]|\d+\.) (.*)$")


def lists(lines):
    """Lines of one list (two levels: an item indented 2+ spaces under another is its child)."""
    items = []   # [indent, tag, raw text]: continuation lines join the item before, then each item is inlined once
    for line in lines:
        m = LIST_ITEM.match(line)
        if not m:
            items[-1][2] += " " + line.strip()
            continue
        items.append([len(m.group(1)), "ol" if m.group(2)[0].isdigit() else "ul", m.group(3)])
    out = []
    stack = []   # (indent, tag)
    for ind, tag, text in items:
        if not stack or ind > stack[-1][0]:
            out.append(f"<{tag}>")
            stack.append((ind, tag))
        else:
            while stack and ind < stack[-1][0]:
                out.append("</li></" + stack.pop()[1] + ">")
            out.append("</li>")
        out.append("<li>" + inline(text))
    while stack:
        out.append("</li></" + stack.pop()[1] + ">")
    return "".join(out)


def render(src):
    """(html, toc [(level, id, text)]) of a page body."""
    lines = src.split("\n")
    out, toc, seen = [], [], set()
    i = 0
    para = []

    def flush():
        if para:
            out.append("<p>" + inline(" ".join(l.strip() for l in para)) + "</p>")
            para.clear()

    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            flush()
            lang = line[3:].strip()
            j = i + 1
            while j < len(lines) and not lines[j].startswith("```"):
                j += 1
            out.append(code_block("\n".join(lines[i + 1:j]), lang))
            i = j + 1
            continue
        m = re.match(r"^(#{2,4}) (.*)$", line)
        if m:
            flush()
            lvl = len(m.group(1))
            text = inline(m.group(2))
            hid = slugify(text, seen)
            if lvl <= 3:
                toc.append((lvl, hid, re.sub(r"<[^>]+>", "", text)))
            out.append(f'<h{lvl} id="{hid}">{text}<a class="anchor" href="#{hid}" title="Permanent link">#</a></h{lvl}>')
            i += 1
            continue
        if line.startswith("|"):
            flush()
            j = i
            while j < len(lines) and lines[j].startswith("|"):
                j += 1
            out.append(table(lines[i:j]))
            i = j
            continue
        if LIST_ITEM.match(line) and not line.startswith("    "):
            flush()
            j = i + 1
            while j < len(lines) and lines[j].strip() and (LIST_ITEM.match(lines[j]) or lines[j].startswith("  ")):
                j += 1
            out.append(lists(lines[i:j]))
            i = j
            continue
        if line.startswith(">"):
            flush()
            j = i
            while j < len(lines) and lines[j].startswith(">"):
                j += 1
            inner, _ = render("\n".join(re.sub(r"^> ?", "", l) for l in lines[i:j]))
            kind = "warn" if re.search(r"<strong>(Warning|Caution)", inner) else "note"
            out.append(f'<aside class="callout {kind}" role="note">{inner}</aside>')
            i = j
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        para.append(line)
        i += 1
    flush()
    return "\n".join(out), toc


def page_of(slug, section, group, path):
    text = read_text(path)
    m = re.match(r"# (.+)\n\n((?:.+\n)+)\n", text)
    if not m:
        sys.exit(f"build_docs: {slug}.md must start with '# Title', a blank line and a summary paragraph")
    return {"slug": slug, "section": section, "group": group, "title": m.group(1).strip(),
            "lede": " ".join(l.strip() for l in m.group(2).splitlines()), "src": text[m.end():]}


def read_pages():
    listed = [(sec, g, s) for sec, g, slugs in PAGES for s in slugs]
    names = {n[:-3] for n in os.listdir(DOCS) if n.endswith(".md")}
    missing = [s for _, _, s in listed if s not in names]
    extra = sorted(names - {s for _, _, s in listed})
    if missing or extra:
        sys.exit(f"build_docs: pages listed but missing {missing}, pages not listed {extra}")
    pages = [page_of(slug, sec, g, os.path.join(DOCS, slug + ".md")) for sec, g, slug in listed]
    edir = os.path.join(DOCS, "engine")
    enames = sorted(n[:-3] for n in os.listdir(edir) if n.endswith(".md")) if os.path.isdir(edir) else []
    order = [(g, s) for g, slugs in ENGINE_PAGES for s in slugs if s in enames]
    order += [("More", s) for s in enames if s not in {x for _, x in order}]
    engine = [page_of("engine/" + slug, ENGINE, g, os.path.join(edir, slug + ".md")) for g, slug in order]
    # the order of the manual: Overview, the engine, the Python pages
    return [p for p in pages if p["section"] == OVERVIEW] + engine + [p for p in pages if p["section"] == PYTHON]


def root_of(slug):
    """The relative path from a page's HTML file to docs/html/."""
    return "../" * slug.count("/")


def groups_of(pages, section):
    seen = []
    for q in pages:
        if q["section"] == section and q["group"] not in seen:
            seen.append(q["group"])
    return seen


def text_of(h):
    t = re.sub(r"<[^>]+>", " ", h)
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


LAYOUT = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} - OSA public docs</title>
<meta name="description" content="{description}">
<meta name="theme-color" content="#04060d">
<link rel="stylesheet" href="{root}assets/ocacore.css">
<link rel="stylesheet" href="{root}assets/docs.css">
</head>
<body class="p-osa docs-page">
<a class="skip" href="#main">Skip to the content</a>
<div class="bg-grid" aria-hidden="true"></div>
<div class="bg-glow" aria-hidden="true"></div>
<canvas id="net" aria-hidden="true"></canvas>
<header class="site-header">
  <nav class="wrap nav" aria-label="Main">
    <a class="brand" href="{root}overview.html" aria-label="OSA public docs home">
      <img src="{root}assets/ocacore_mark.svg" alt="" width="34" height="34">
      <span>OSA<b>public</b></span>
    </a>
    <ul class="menu"><li><a href="{root}overview.html"{on_overview}><span class="dot osa"></span>Overview</a></li><li><a href="{root}engine/index.html"{on_engine}>Production engine (C++)</a></li><li><a href="{root}index.html"{on_python}>Public code (Python)</a></li></ul>
  </nav>
</header>
<main id="main">
{body}
</main>
<footer><div class="wrap"><div class="disclaimer"><b>Not financial advice.</b> OSA public is software for data
analysis and education. It does not trade. GPL-3.0-or-later with the additional terms in NOTICE. Source code only;
nothing in this project is trademarked.</div><div class="foot-bottom" style="margin-top:18px"><span>&copy; 2026
DataReel Software Development</span><span>OSA public {version}</span></div></div></footer>
<script>window.DOCS_ROOT = "{root}";</script>
<script src="{root}assets/ocacore.js"></script>
<script src="{root}assets/search_index.js"></script>
<script src="{root}assets/docs.js"></script>
</body>
</html>
"""


def page_html(pages, i, body, toc):
    p = pages[i]
    side = ['<nav class="docs-nav" aria-label="Documentation">',
            '<div class="docs-search"><input type="search" id="docs-q" placeholder="Search the docs  ( / )" '
            'aria-label="Search the docs" autocomplete="off"><div id="docs-hits" class="docs-hits" hidden></div></div>']
    root = root_of(p["slug"])
    for sec in SECTIONS:
        if not any(q["section"] == sec for q in pages):
            continue
        side.append(f'<div class="nav-section"><div class="nav-title">{html.escape(sec)}</div>')
        for g in groups_of(pages, sec):
            if sec != OVERVIEW:
                side.append(f'<div class="nav-group"><div class="nav-title">{html.escape(g)}</div>')
            side.append("<ul>")
            for q in pages:
                if q["section"] != sec or q["group"] != g:
                    continue
                on = ' class="on" aria-current="page"' if q is p else ""
                side.append(f'<li><a href="{root}{q["slug"]}.html"{on}>{html.escape(q["title"])}</a></li>')
            side.append("</ul>")
            if sec != OVERVIEW:
                side.append("</div>")
        side.append("</div>")
    side.append("</nav>")
    home = {OVERVIEW: "overview.html", ENGINE: "engine/index.html", PYTHON: "index.html"}[p["section"]]
    crumbs = (f'<nav class="crumbs" aria-label="Breadcrumbs"><a href="{root}overview.html">Docs</a><span>/</span>'
              f'<a href="{root}{home}">{html.escape(p["section"])}</a><span>/</span>'
              f'<span>{html.escape(p["group"])}</span><span>/</span><span aria-current="page">{html.escape(p["title"])}</span></nav>')
    prev_p = pages[i - 1] if i > 0 else None
    next_p = pages[i + 1] if i + 1 < len(pages) else None
    pn = ['<nav class="prevnext" aria-label="Previous and next">',
          f'<a class="prev" href="{root}{prev_p["slug"]}.html"><small>Previous</small>{html.escape(prev_p["title"])}</a>' if prev_p else "<span></span>",
          f'<a class="next" href="{root}{next_p["slug"]}.html"><small>Next</small>{html.escape(next_p["title"])}</a>' if next_p else "<span></span>",
          "</nav>"]
    toc_h = ""
    if toc:
        items, open_sub = [], False
        for lvl, hid, text in toc:
            if lvl == 2:
                if open_sub:
                    items.append("</ul>")
                    open_sub = False
                items.append(f'<li><a href="#{hid}">{html.escape(text)}</a></li>')
            else:
                if not open_sub:
                    items.append("<ul>")
                    open_sub = True
                items.append(f'<li><a href="#{hid}">{html.escape(text)}</a></li>')
        if open_sub:
            items.append("</ul>")
        toc_h = ('<aside class="docs-toc" aria-label="On this page"><div class="nav-title">On this page</div><ul>'
                 + "".join(items) + "</ul></aside>")
    lede = inline(p["lede"])
    main = (f'<section class="docs wrap">'
            f'<button class="docs-menu" type="button" aria-expanded="false" aria-controls="docs-side">Docs menu</button>'
            f'<div class="docs-grid"><div id="docs-side" class="docs-side">{"".join(side)}</div>'
            f'<article class="docs-main">{crumbs}<h1 class="docs-h1">{html.escape(p["title"])}</h1>'
            f'<p class="docs-lede">{lede}</p>\n{body}\n{"".join(pn)}</article>{toc_h}</div></section>')
    on = ' class="active"'
    return LAYOUT.format(title=html.escape(p["title"]), description=html.escape(text_of(lede)), body=main,
                         version=html.escape(version()), root=root,
                         on_overview=on if p["section"] == OVERVIEW else "",
                         on_engine=on if p["section"] == ENGINE else "",
                         on_python=on if p["section"] == PYTHON else "")


def build():
    pages = read_pages()
    files, index = {}, []
    for i, p in enumerate(pages):
        body, toc = render(p["src"])
        files[p["slug"] + ".html"] = page_html(pages, i, body, toc)
        index.append({"u": p["slug"] + ".html", "t": p["title"], "g": p["section"] + " / " + p["group"], "d": text_of(inline(p["lede"])),
                      "h": [[hid, text] for _, hid, text in toc], "x": text_of(body)[:6000]})
    files["assets/search_index.js"] = ("window.DOCS_INDEX = " + json.dumps(index, separators=(",", ":"), ensure_ascii=False)
                                       + ";\n")
    for a in ASSET_FILES:
        files["assets/" + a] = read_text(os.path.join(ASSETS, a))
    return pages, files


HREF = re.compile(r'(?:href|src)="([^"]+)"')


def broken_links(files):
    """Every relative href / src of the built pages that names no built file (anchors are not checked)."""
    bad = []
    for name, text in files.items():
        if not name.endswith(".html"):
            continue
        base = os.path.dirname(name)
        for h in HREF.findall(text):
            h = html.unescape(h)
            if re.match(r"^[a-z]+:", h) or h.startswith("#") or h.startswith("/"):
                continue
            target = os.path.normpath(os.path.join(base, h.split("#", 1)[0])).replace(os.sep, "/")
            if target not in files:
                bad.append(f"{name}: {h}")
    return bad


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    pages, files = build()
    bad = broken_links(files)
    if bad:
        print("docs: links to no page: " + "; ".join(bad[:20]) + (f" (and {len(bad) - 20} more)" if len(bad) > 20 else ""))
        return 1
    have = set()
    if os.path.isdir(OUT):
        for root, _, fs in os.walk(OUT):
            for f in fs:
                have.add(os.path.relpath(os.path.join(root, f), OUT).replace(os.sep, "/"))
    if a.check:
        stale = [n for n, t in files.items()
                 if not os.path.exists(os.path.join(OUT, n)) or read_text(os.path.join(OUT, n)) != t]
        stale += [n + " (not from a page)" for n in sorted(have - set(files))]
        if stale:
            print("docs/html is out of date (python3 tools/docs/build_docs.py): " + ", ".join(stale[:10]))
            return 1
        print(f"ok   docs/html matches docs/*.md ({len(pages)} pages)")
        return 0
    for n, t in files.items():
        path = os.path.join(OUT, n)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.exists(path) or read_text(path) != t:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(t)
    for n in sorted(have - set(files)):
        os.remove(os.path.join(OUT, n))
    print(f"docs/html: {len(pages)} pages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
