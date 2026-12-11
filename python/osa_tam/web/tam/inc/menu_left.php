<?php
// Left menu: every ticker of the summary, most bullish first ($osa_rows from osa_summary_rows(),
// null when there is no summary yet), then the start of the main column. Replace with the site's
// own left menu if it has one (keep opening the main column, which inc/footer.php closes).
if (!defined('OSA_DATA_DIR')) {
    http_response_code(404);
    exit;
}
$osa_action_class = array('BUY' => 'site-buy', 'SELL' => 'site-sell', 'SHORT SELL' => 'site-sell');
?>
<aside class="site-left" aria-label="Stocks">
  <details class="site-left-box" open>
    <summary>Stocks<?= $osa_rows ? ' (' . count($osa_rows) . ')' : '' ?></summary>
    <ul class="site-left-menu">
      <li><a href="./"<?= $osa_active === 'summary' ? ' aria-current="page"' : '' ?>>All stocks summary</a></li>
      <li><a href="watchlists.php"<?= $osa_active === 'watchlists' ? ' aria-current="page"' : '' ?>>Watch lists</a></li>
<?php foreach ((array)$osa_rows as $osa_row):
    $osa_action = isset($osa_row['Final_Action']) ? (string)$osa_row['Final_Action'] : '';
    $osa_score = isset($osa_row['Bullish_Score']) ? round((float)$osa_row['Bullish_Score']) : null;
    $osa_cls = isset($osa_action_class[$osa_action]) ? ' ' . $osa_action_class[$osa_action] : ''; ?>
      <li><a href="ticker.php?t=<?= rawurlencode($osa_row['Ticker']) ?>"<?= $osa_active === $osa_row['Ticker'] ? ' aria-current="page"' : '' ?>>
        <span class="site-tick"><?= h($osa_row['Ticker']) ?></span>
        <span class="site-score" title="Bullish score"><?= $osa_score === null ? '' : h($osa_score) ?></span>
        <span class="site-action<?= $osa_cls ?>"><?= h($osa_action) ?></span></a></li>
<?php endforeach; ?>
    </ul>
  </details>
</aside>
<main class="site-main" id="content">
