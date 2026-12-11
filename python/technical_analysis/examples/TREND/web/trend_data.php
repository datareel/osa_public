<?php
// Reads the squeeze_forecast.py / alpaca_squeeze_forecast.py summary CSV files and returns
// the newest row for every ticker as JSON for trend_table.html.
//
//   trend_data.php              newest row per ticker across every summary CSV
//   trend_data.php?file=NAME    only the rows of one summary CSV (NAME must be one of the files found)
//
// Site layout (https://ocacore.com/stocks/), filled by squeeze_forecast.py --site-dir:
//   openstock/trend_table.html, openstock/trend_data.php, openstock/data/<CSV, HTML reports, PNG charts>
// The CSV files are read from the data/ folder next to this file; when there is no data/ folder
// they are read from this file's own folder (the layout of a plain --outdir run).
// Local test:  php -S localhost:8000 -t /path/to/site   then open http://localhost:8000/trend_table.html
// Needs PHP 7.4 or newer.

$data_dir = is_dir(__DIR__ . '/data') ? __DIR__ . '/data' : __DIR__;
$data_url = is_dir(__DIR__ . '/data') ? 'data/' : '';   // link prefix for reports and charts
const SUMMARY_PATTERN = '/^(.*)squeeze_trend_forecast_summary_(\d{8}_\d{6})\.csv$/';
const MAX_FILES = 500;   // only the newest summary files are read

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: public, max-age=60');
header('X-Content-Type-Options: nosniff');
header('Referrer-Policy: same-origin');

function read_summary(string $path): array {
    $rows = [];
    $fh = fopen($path, 'r');
    if ($fh === false) {
        return $rows;
    }
    $header = fgetcsv($fh, null, ',', '"', '');
    if ($header === false) {
        fclose($fh);
        return $rows;
    }
    $header[0] = preg_replace('/^\xEF\xBB\xBF/', '', $header[0]);   // strip a UTF-8 BOM if present
    while (($values = fgetcsv($fh, null, ',', '"', '')) !== false) {
        if (count($values) === count($header)) {
            $rows[] = array_combine($header, $values);
        }
    }
    fclose($fh);
    return $rows;
}

// Every summary file in the folder, oldest first so newer runs replace older rows
$files = [];
foreach (scandir($data_dir) ?: [] as $name) {
    if (preg_match(SUMMARY_PATTERN, $name) && is_file($data_dir . '/' . $name)) {
        $files[$name] = filemtime($data_dir . '/' . $name);
    }
}
asort($files);
$files = array_slice($files, -MAX_FILES, null, true);

$only = isset($_GET['file']) ? basename((string) $_GET['file']) : null;
if ($only !== null && !array_key_exists($only, $files)) {
    http_response_code(404);
    echo json_encode(['error' => 'Unknown summary file']);
    exit;
}

$latest = [];
foreach (array_keys($files) as $name) {
    if ($only !== null && $name !== $only) {
        continue;
    }
    preg_match(SUMMARY_PATTERN, $name, $m);
    [$prefix, $stamp] = [$m[1], $m[2]];
    foreach (read_summary($data_dir . '/' . $name) as $row) {
        $ticker = strtoupper(trim($row['Ticker'] ?? ''));
        if (!preg_match('/^[A-Z0-9.^=\-]{1,20}$/', $ticker)) {
            continue;   // not a ticker symbol: skip rather than build file names from it
        }
        // Links to the HTML report and chart written by the same run, when they exist
        $report = "{$prefix}trend_report_{$stamp}.html";
        $chart = "{$row['Ticker']}_{$prefix}squeeze_forecast_{$stamp}.png";
        $row['_summary_file'] = $name;
        $row['_report'] = is_file($data_dir . '/' . $report) ? $data_url . rawurlencode($report) . '#' . rawurlencode($row['Ticker']) : '';
        $row['_chart'] = is_file($data_dir . '/' . $chart) ? $data_url . rawurlencode($chart) : '';

        $previous = $latest[$ticker]['Generated'] ?? '';
        if (($row['Generated'] ?? '') >= $previous) {
            $latest[$ticker] = $row;
        }
    }
}

echo json_encode([
    'generated' => date('Y-m-d H:i:s'),
    'files' => array_keys($files),
    'rows' => array_values($latest),
], JSON_INVALID_UTF8_SUBSTITUTE | JSON_UNESCAPED_SLASHES);
