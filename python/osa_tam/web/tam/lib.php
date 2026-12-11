<?php
// Shared functions for the OSA trend pages. Report fragments and charts are read from
// OSA_DATA_DIR/all_stocks, and the watch list fragments from OSA_DATA_DIR/profiles/<profile>/reports;
// nothing else can be reached. Files are output with readfile() or
// as text (the safe form of include: the data files are shown, never run as PHP).

// Only included by the page scripts: a direct request gets a 404
if (isset($_SERVER['SCRIPT_FILENAME']) && realpath($_SERVER['SCRIPT_FILENAME']) === __FILE__) {
    http_response_code(404);
    exit;
}

require_once __DIR__ . '/config.php';

// Where these pages are on the web site, for the links written into the reports. The default ''
// gives links relative to this folder. A site that shows the reports on pages in other folders sets
// absolute paths in config.php, for example OSA_TAM_URL '/stocks/tam/' and
// OSA_WATCHLIST_URL '/stocks/profiles/' (the page that shows ?p=<profile>&w=<watch list>).
if (!defined('OSA_TAM_URL')) {
    define('OSA_TAM_URL', '');
}
if (!defined('OSA_WATCHLIST_URL')) {
    define('OSA_WATCHLIST_URL', OSA_TAM_URL . 'watchlists.php');
}

const OSA_TYPES = array('html' => 'text/html; charset=utf-8', 'png' => 'image/png');
const OSA_SUMMARY_DIR = 'all_stocks/summary_reports/';
const OSA_SUMMARY_INC = 'all_stocks/summary_reports/all_stocks_summary.inc.html';
const OSA_SUMMARY_CSV = 'all_stocks/summary_reports/all_stocks_summary.csv';
const OSA_TICKER_RE = '/^[A-Z0-9][A-Z0-9.\-=^]{0,19}$/';
// Profile folder and watch list report names (file names without .html)
const OSA_NAME_RE = '/^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$/';
// Columns of all_stocks_summary.csv used by the pages and data.php
const OSA_COLUMNS = array('Rank', 'Ticker', 'Report', 'Bullish_Score', 'Final_Action', 'Trend', 'Close',
    'Buy_Target_1', 'Sell_Target_1', 'Stop', 'Squeeze_Target_1', 'Trend_Age_Bars', 'Expected_Remaining_Bars',
    'Expected_End', 'Prob_Continue', 'Score', 'RSI_14', 'ADX_14', 'Options_Bias', 'Put_Call_Volume_Ratio',
    'Gamma_Squeeze_Risk', 'Short_Squeeze_Risk', 'Short_Percent_Of_Float', 'Short_Interest_Pattern',
    'Next_Earnings', 'Latest_Catalyst', 'As_Of', 'Generated');

function h($text) {
    return htmlspecialchars((string)$text, ENT_QUOTES, 'UTF-8');
}

function osa_headers() {
    header('X-Content-Type-Options: nosniff');
    header('Referrer-Policy: same-origin');
    header('X-Frame-Options: SAMEORIGIN');
}

// Folder name the analyzer uses for a ticker (^GSPC is written to IDX_GSPC) and back
function osa_ticker_dir($symbol) {
    return str_replace('^', 'IDX_', $symbol);
}

function osa_dir_ticker($dir) {
    return strncmp($dir, 'IDX_', 4) === 0 ? '^' . substr($dir, 4) : $dir;
}

// Resolves a path relative to OSA_DATA_DIR (for example all_stocks/AAPL/AAPL.inc.html) to a real
// .html or .png file inside OSA_DATA_DIR/all_stocks, or returns null.
function osa_resolve($relative) {
    if (!is_string($relative) || $relative === '' || strlen($relative) > 300) {
        return null;
    }
    $relative = str_replace('\\', '/', $relative);
    if (strpos($relative, "\0") !== false || $relative[0] === '/') {
        return null;
    }
    foreach (explode('/', $relative) as $part) {
        if ($part === '' || $part[0] === '.') {   // no "..", hidden files or empty parts
            return null;
        }
    }
    $ext = strtolower(pathinfo($relative, PATHINFO_EXTENSION));
    if (!isset(OSA_TYPES[$ext])) {
        return null;
    }
    $base = realpath(OSA_DATA_DIR . '/all_stocks');
    $real = realpath(OSA_DATA_DIR . '/' . $relative);
    if ($base === false || $real === false || !is_file($real)) {
        return null;
    }
    if (strncmp($real, $base . DIRECTORY_SEPARATOR, strlen($base) + 1) !== 0) {
        return null;   // a symbolic link that points outside all_stocks
    }
    return $real;
}

// Normalizes "a/b/../c" without touching the file system. Returns null if it climbs above the top.
function osa_normalize($path) {
    $out = array();
    foreach (explode('/', $path) as $part) {
        if ($part === '' || $part === '.') {
            continue;
        }
        if ($part === '..') {
            if (!$out) {
                return null;
            }
            array_pop($out);
        } else {
            $out[] = $part;
        }
    }
    return implode('/', $out);
}

// Where a relative link of a report should point on this site
function osa_site_link($target) {
    if (strncmp($target, OSA_SUMMARY_DIR, strlen(OSA_SUMMARY_DIR)) === 0
        && preg_match('/\.html$/', $target)) {
        return OSA_TAM_URL === '' ? './' : OSA_TAM_URL;        // the summary page
    }
    if (preg_match('#^all_stocks/([^/]+)/\1(\.inc)?\.html$#', $target, $m)) {
        return OSA_TAM_URL . 'ticker.php?t=' . rawurlencode(osa_dir_ticker($m[1]));   // a ticker report
    }
    if (preg_match('/\.png$/i', $target)) {
        return OSA_TAM_URL . 'file.php?f=' . rawurlencode($target);   // a chart
    }
    if (preg_match('#^profiles/([^/]+)/reports/([^/]+?)(\.inc)?\.html$#', $target, $m)
        && preg_match(OSA_NAME_RE, $m[1]) && preg_match(OSA_NAME_RE, $m[2])) {
        $link = OSA_WATCHLIST_URL . '?p=' . rawurlencode($m[1]);   // a watch list index or report
        return $m[2] === 'index' ? $link : $link . '&w=' . rawurlencode($m[2]);
    }
    return null;
}

// Rewrites the relative src/href links of a fragment read from OSA_DATA_DIR/$relative.
// Script blocks are left alone: their strings may hold href="..." pieces of markup.
function osa_rewrite_links($html, $relative) {
    $dir = dirname($relative);
    $parts = preg_split('#(<script\b.*?</script>)#is', $html, -1, PREG_SPLIT_DELIM_CAPTURE);
    foreach ($parts as $i => $part) {
        if ($i % 2 !== 0) {
            continue;
        }
        $parts[$i] = preg_replace_callback('/\b(src|href)=(["\'])(.*?)\2/i', function ($m) use ($dir) {
            $url = html_entity_decode($m[3], ENT_QUOTES, 'UTF-8');
            if ($url === '' || $url[0] === '#' || $url[0] === '/' || $url[0] === '?'
                || preg_match('/^[a-z][a-z0-9+.\-]*:/i', $url)) {
                return $m[0];                                  // external, absolute or in-page links
            }
            $fragment = '';
            if (($hash = strpos($url, '#')) !== false) {
                $fragment = substr($url, $hash);
                $url = substr($url, 0, $hash);
            }
            $target = osa_normalize($dir . '/' . rawurldecode($url));
            $link = $target === null ? null : osa_site_link($target);
            return $m[1] . '=' . $m[2] . h($link === null ? '#' : $link . $fragment) . $m[2];
        }, $part);
    }
    return implode('', $parts);
}

// True when a report fragment exists (call before any output, to send a 404 status)
function osa_fragment_exists($relative) {
    return osa_fragment_real($relative) !== null;
}

// Path relative to OSA_DATA_DIR of a watch list fragment: profiles/<profile>/reports/<name>.inc.html
// ($name 'index' is the index of every watch list of the profile), or null for a bad name
function osa_watchlist_fragment($profile, $name = 'index') {
    if (!is_string($profile) || !is_string($name) || !preg_match(OSA_NAME_RE, $profile)
        || !preg_match(OSA_NAME_RE, $name)) {
        return null;
    }
    return "profiles/$profile/reports/$name.inc.html";
}

// Real path of a fragment: all_stocks/... or a watch list fragment inside OSA_DATA_DIR/profiles
function osa_fragment_real($relative) {
    if (!is_string($relative) || substr($relative, -9) !== '.inc.html') {
        return null;
    }
    if (strncmp($relative, 'profiles/', 9) !== 0) {
        return osa_resolve($relative);
    }
    if (!preg_match('#^profiles/([^/]+)/reports/([^/]+)\.inc\.html$#', $relative, $m)
        || osa_watchlist_fragment($m[1], $m[2]) !== $relative) {
        return null;
    }
    $base = realpath(OSA_DATA_DIR . '/profiles');
    $real = realpath(OSA_DATA_DIR . '/' . $relative);
    if ($base === false || $real === false || !is_file($real)
        || strncmp($real, $base . DIRECTORY_SEPARATOR, strlen($base) + 1) !== 0) {
        return null;   // missing, or a symbolic link that points outside profiles
    }
    return $real;
}

// Profiles that have a watch list index, sorted by name
function osa_watchlist_profiles() {
    $profiles = array();
    foreach (glob(OSA_DATA_DIR . '/profiles/*/reports/index.inc.html') ?: array() as $path) {
        $profile = basename(dirname(dirname($path)));
        if (osa_fragment_real(osa_watchlist_fragment($profile)) !== null) {
            $profiles[] = $profile;
        }
    }
    sort($profiles, SORT_NATURAL | SORT_FLAG_CASE);
    return $profiles;
}

// Outputs a report fragment inside the current page (between the site's own header, menus and footer)
function osa_include($relative) {
    $real = osa_fragment_real($relative);
    if ($real === null) {
        echo '<div class="site-message">This report is not available yet. Run osa_tam_analyzer.py to create it.</div>';
        return;
    }
    // Settings the summary fragment reads: live rows from data.php and links to ticker.php
    echo '<script>window.OSA_SUMMARY_URL=' . json_encode(OSA_TAM_URL . 'data.php', JSON_UNESCAPED_SLASHES)
        . ';window.OSA_TICKER_URL=' . json_encode(OSA_TAM_URL . 'ticker.php?t=', JSON_UNESCAPED_SLASHES)
        . ";</script>\n";
    echo osa_rewrite_links(file_get_contents($real), $relative);
}

// Rows of all_stocks_summary.csv (the OSA_COLUMNS only), most bullish first, or null if there is no summary
function osa_summary_rows() {
    $real = realpath(OSA_DATA_DIR . '/' . OSA_SUMMARY_CSV);
    $base = realpath(OSA_DATA_DIR . '/all_stocks');
    if ($real === false || $base === false || strncmp($real, $base . DIRECTORY_SEPARATOR, strlen($base) + 1) !== 0) {
        return null;
    }
    $fh = fopen($real, 'r');
    $header = $fh ? fgetcsv($fh, 0, ',', '"', '') : false;
    if (!$header) {
        if ($fh) {
            fclose($fh);
        }
        return array();
    }
    $header[0] = preg_replace('/^\xEF\xBB\xBF/', '', $header[0]);   // strip a UTF-8 BOM
    $wanted = array_flip(OSA_COLUMNS);
    $rows = array();
    while (($values = fgetcsv($fh, 0, ',', '"', '')) !== false) {
        if (count($values) !== count($header)) {
            continue;
        }
        $row = array();
        foreach ($header as $i => $name) {
            if (isset($wanted[$name])) {
                $row[$name] = $values[$i] === '' ? null : $values[$i];
            }
        }
        if (!empty($row['Ticker']) && preg_match(OSA_TICKER_RE, $row['Ticker'])) {
            $rows[] = $row;
        }
    }
    fclose($fh);
    usort($rows, function ($a, $b) {
        $x = isset($a['Bullish_Score']) ? (float)$a['Bullish_Score'] : -1;
        $y = isset($b['Bullish_Score']) ? (float)$b['Bullish_Score'] : -1;
        return $y <=> $x ?: strcmp($a['Ticker'], $b['Ticker']);
    });
    return $rows;
}

function osa_not_modified($real, $max_age) {
    $mtime = filemtime($real);
    $etag = '"' . dechex($mtime) . '-' . dechex(filesize($real)) . '"';
    header('Last-Modified: ' . gmdate('D, d M Y H:i:s', $mtime) . ' GMT');
    header('ETag: ' . $etag);
    header('Cache-Control: ' . ($max_age > 0 ? "public, max-age=$max_age" : 'no-cache'));
    $inm = isset($_SERVER['HTTP_IF_NONE_MATCH']) ? trim($_SERVER['HTTP_IF_NONE_MATCH']) : '';
    if ($inm !== '' && $inm === $etag) {
        http_response_code(304);
        return true;
    }
    return false;
}

// Sends a chart (the only kind of data file served directly)
function osa_send_png($relative) {
    $real = strtolower(pathinfo((string)$relative, PATHINFO_EXTENSION)) === 'png' ? osa_resolve($relative) : null;
    osa_headers();
    if ($real === null) {
        http_response_code(404);
        header('Content-Type: text/plain; charset=utf-8');
        echo "Chart not found\n";
        return;
    }
    header('Content-Type: image/png');
    if (osa_not_modified($real, 86400)) {
        return;
    }
    header('Content-Length: ' . filesize($real));
    readfile($real);
}

// Renders a page of this site: the header and top menu, the left menu, $content (a callable that
// outputs the main column) and the bottom menu. Replace the files in inc/ with the site's own.
function osa_render_page($title, $active, $content, $status = 200) {
    http_response_code($status);
    osa_headers();
    header('Content-Type: text/html; charset=utf-8');
    header('Cache-Control: no-cache');
    $osa_title = $title;
    $osa_active = $active;
    $osa_rows = osa_summary_rows();
    include __DIR__ . '/inc/header.php';
    include __DIR__ . '/inc/menu_left.php';     // ends by opening the main column
    $content();
    include __DIR__ . '/inc/footer.php';        // starts by closing it
}
