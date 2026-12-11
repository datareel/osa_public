<?php
// file.php?f=all_stocks/AAPL/AAPL_trend_<stamp>.png : a chart of a report.
// Only .png files inside OSA_DATA_DIR/all_stocks are served; data files are not downloadable.
require_once __DIR__ . '/lib.php';

osa_send_png(isset($_GET['f']) ? (string)$_GET['f'] : '');
