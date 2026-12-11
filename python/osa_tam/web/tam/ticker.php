<?php
// ticker.php?t=AAPL : the latest report of one ticker (the include fragment
// OSA_DATA_DIR/all_stocks/AAPL/AAPL.inc.html and its charts) inside the site's header and menus.
require_once __DIR__ . '/lib.php';

$symbol = isset($_GET['t']) ? strtoupper(trim((string)$_GET['t'])) : '';
if (!preg_match(OSA_TICKER_RE, $symbol)) {
    osa_render_page('Unknown ticker', '', function () {
        echo '<div class="site-message">Unknown ticker symbol. <a href="./">See all stocks</a>.</div>';
    }, 400);
    exit;
}
$dir = osa_ticker_dir($symbol);   // same folder name the analyzer uses
$fragment = "all_stocks/$dir/$dir.inc.html";
osa_render_page("$symbol technical analysis", $symbol, function () use ($fragment) {
    osa_include($fragment);
}, osa_fragment_exists($fragment) ? 200 : 404);
