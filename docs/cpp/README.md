# OSA C++ code

Build steps, the three programs (read_finviz_stocks_list, read_sar_macd_data, read_trend_forecast),
the OSA support library and the DataReel library.

Full documentation (open in a browser): ../html/cpp.html

## cpp/bin is built, not tracked

Since 2026-11-11 git tracks no programs in cpp/bin (only the placeholder `cpp/bin/bindir`; `.gitignore` ignores
the rest). Every node builds them from source after a clone or a pull that changes C++ code:

    cd ~/git/osa_public/cpp && cmake -S . -B build && nice -n 19 cmake --build build -j2

`osa_update.sh update` only pulls; it does not build. gxrepl is retired (11/19; replication is gxObjRepl): its separate build (cpp/gxrepl_build) is gone.

One-time step on a checkout that still tracks cpp/bin programs (tested 11/11 on scratch clones). A plain pull of
the commit that untracks them either fails (a rebuilt, "modified" program: "local changes would be overwritten")
or, on a node whose programs match git, DELETES them from the working tree. `git rm --cached` first does not help
either (the pull then refuses: "untracked working tree files would be removed"). Move the folder aside for the
pull and copy it back, with the jobs stopped:

    cd ~/git/osa_public && automate/osa_update.sh stop
    K=~/cpp_bin_keep_$(date +%Y%m%d_%H%M%S); mv cpp/bin $K
    git pull --ff-only <remote> main
    cp -a $K/. cpp/bin/ && git status --short cpp/bin      # no output: every program back, nothing tracked
    automate/osa_update.sh start
