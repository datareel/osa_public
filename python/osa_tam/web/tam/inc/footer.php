<?php
// Bottom menu and the end of the page (closes the site-body opened in header.php).
// Replace with the site's own footer.
if (!defined('OSA_DATA_DIR')) {
    http_response_code(404);
    exit;
}
?>
</main>
</div>
<footer class="site-footer">
  <nav class="site-bottom-menu" aria-label="Footer">
    <a href="https://ocacore.com/stocks/">OSA home</a>
    <a href="./">All stocks</a>
    <a href="watchlists.php">Watch lists</a>
    <a href="#content">Top</a>
  </nav>
  <p>OSA TAM (Open Stock Analysis Technical Analysis Model) by Datareel Software Development.
     Rules based estimates from public market data. Not financial advice.</p>
</footer>
</body>
</html>
