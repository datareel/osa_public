<?php
// data.php : rows of OSA_DATA_DIR/all_stocks/summary_reports/all_stocks_summary.csv as JSON for the
// sortable table, most bullish first:  {"generated": "...", "rows": [{...}, ...]}
require_once __DIR__ . '/lib.php';

osa_headers();
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-cache');

$rows = osa_summary_rows();
if ($rows === null) {
    http_response_code(404);
    echo json_encode(array('error' => 'No summary yet: run osa_tam_analyzer.py'));
    exit;
}
$generated = '';
foreach ($rows as $row) {
    if (!empty($row['Generated']) && $row['Generated'] > $generated) {
        $generated = $row['Generated'];
    }
}
echo json_encode(array('generated' => $generated, 'rows' => $rows),
                 JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE | JSON_HEX_TAG | JSON_HEX_AMP);
