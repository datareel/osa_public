<?php
// https://ocacore.com/stocks/tam/ : the all stocks summary with the sortable table, shown inside
// the site's header, top, left and bottom menus (inc/). The include fragment is written by
// osa_tam_analyzer.py to OSA_DATA_DIR/all_stocks/summary_reports/all_stocks_summary.inc.html;
// its table rows come from data.php (the current all_stocks_summary.csv).
require_once __DIR__ . '/lib.php';

osa_render_page('All stocks trend summary', 'summary', function () {
    osa_include(OSA_SUMMARY_INC);
}, osa_fragment_exists(OSA_SUMMARY_INC) ? 200 : 404);
