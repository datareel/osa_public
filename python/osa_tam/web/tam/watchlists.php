<?php
// watchlists.php                      the profiles that have watch list reports
// watchlists.php?p=openstock          every watch list of a profile, each a collapsible table of
//                                     buy and sell targets (OSA_DATA_DIR/profiles/openstock/reports/index.inc.html)
// watchlists.php?p=openstock&w=space  the full report of one watch list (.../reports/space.inc.html)
// The reports are written by automate/osa_tam_watchlists.sh.
require_once __DIR__ . '/lib.php';

$profile = isset($_GET['p']) ? (string)$_GET['p'] : '';
$name = isset($_GET['w']) ? (string)$_GET['w'] : 'index';

if ($profile === '') {
    $profiles = osa_watchlist_profiles();
    osa_render_page('Watch lists', 'watchlists', function () use ($profiles) {
        echo '<div class="osa osa-profiles"><h1>Watch lists</h1>';
        if (!$profiles) {
            echo '<p class="osa-sub">No watch list reports yet. Run automate/osa_tam_watchlists.sh to create them.</p>';
        }
        echo '<ul class="site-profile-list">';
        foreach ($profiles as $p) {
            echo '<li><a href="watchlists.php?p=' . rawurlencode($p) . '">' . h($p) . ' watch lists</a></li>';
        }
        echo '</ul></div>';
    });
    exit;
}

$fragment = osa_watchlist_fragment($profile, $name);
if ($fragment === null) {
    osa_render_page('Unknown watch list', 'watchlists', function () {
        echo '<div class="site-message">Unknown watch list. <a href="watchlists.php">See all watch lists</a>.</div>';
    }, 400);
    exit;
}
$title = $name === 'index' ? "$profile watch lists" : "$profile watch list $name";
osa_render_page($title, 'watchlists', function () use ($fragment) {
    osa_include($fragment);
}, osa_fragment_exists($fragment) ? 200 : 404);
