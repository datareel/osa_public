<?php
// Site header and top menu. Opened by osa_render_page() in lib.php with $osa_title (page title)
// and $osa_active ('summary', a ticker symbol or ''). Replace with the site's own header: keep the
// two stylesheet links (css/osa_trend.css styles the included reports).
if (!defined('OSA_DATA_DIR')) {
    http_response_code(404);
    exit;
}
?><!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<meta name="author" content="Datareel Software Development">
<title><?= h($osa_title) ?> | OSA TAM</title>
<link rel="icon" href="images/favicon.ico" sizes="any">
<link rel="icon" type="image/png" sizes="192x192" href="images/osa_icon_192.png">
<link rel="apple-touch-icon" href="images/osa_icon_apple_touch.png">
<link rel="stylesheet" href="css/site.css">
<link rel="stylesheet" href="css/osa_trend.css">
</head>
<body data-osa-theme="auto">
<a class="site-skip" href="#content">Skip to content</a>
<header class="site-header">
  <a class="site-brand" href="https://ocacore.com/stocks/" title="Open Stock Analysis Technical Analysis Model">OSA <span>TAM</span></a>
  <label class="site-menu-button" for="site-menu-toggle">Menu</label>
  <input type="checkbox" id="site-menu-toggle" class="site-menu-toggle" aria-label="Show the menu">
  <nav class="site-top-menu" aria-label="Main">
    <a href="https://ocacore.com/stocks/">OSA home</a>
    <a href="./"<?= $osa_active === 'summary' ? ' aria-current="page"' : '' ?>>All stocks</a>
    <a href="watchlists.php"<?= $osa_active === 'watchlists' ? ' aria-current="page"' : '' ?>>Watch lists</a>
  </nav>
</header>
<div class="site-body">
