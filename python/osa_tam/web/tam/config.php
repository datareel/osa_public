<?php
// Settings for the OSA trend pages at https://ocacore.com/stocks/tam/
//
// OSA_DATA_DIR is the data folder written by osa_tam_analyzer.py (~/osa_data of the user that
// runs the analyzer). PHP does not expand "~" and the web server usually runs as another user,
// so set the full path here, or set the OSA_DATA environment variable for the web server
// (Apache: SetEnv OSA_DATA /home/youruser/osa_data). The web server user needs read access
// to OSA_DATA_DIR/all_stocks and execute (search) access to every parent folder.

// Only included by the page scripts: a direct request gets a 404
if (isset($_SERVER['SCRIPT_FILENAME']) && realpath($_SERVER['SCRIPT_FILENAME']) === __FILE__) {
    http_response_code(404);
    exit;
}

$osa_data_dir = getenv('OSA_DATA');
if (!$osa_data_dir) {
    // Default: osa_data in the home folder of the user that owns this file (the site owner)
    $owner_home = '';
    if (function_exists('posix_getpwuid')) {
        $owner = posix_getpwuid(fileowner(__FILE__));
        $owner_home = $owner ? $owner['dir'] : '';
    }
    $osa_data_dir = ($owner_home !== '' ? $owner_home : (getenv('HOME') ?: '')) . '/osa_data';
}
define('OSA_DATA_DIR', rtrim($osa_data_dir, '/'));

// Optional, when the reports are shown on pages outside this folder (see lib.php):
// define('OSA_TAM_URL', '/stocks/tam/');          // this folder on the web site
// define('OSA_WATCHLIST_URL', '/stocks/profiles/');  // page showing ?p=<profile>&w=<watch list>

