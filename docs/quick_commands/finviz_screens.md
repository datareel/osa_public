Finviz Elite screener URLs that reproduce the OSA Finviz screens

Open these in a browser logged in to Finviz Elite to compare the Finviz site with OSA SIP, TAM and
FAM. The filters come from the code (python/get_market_data/finvizelite/client.py builds every
export URL; the filter values are the defaults in python/osa_sip/osa_sip/config.py and
python/osa_fam/osa_fam/elite.py). If a default or a command line flag changes, the URL changes too.

How the browser URL differs from what the code downloads:

- The code calls https://elite.finviz.com/export.ashx with the same v=, f= and o= plus the auth
  token. Swap export.ashx for screener/stocks (and drop auth) to see the same screen on the site.
- The code runs each screen once per exchange (exch_nasd, exch_nyse, exch_amex) and joins the
  results. The URLs below leave the exchange filter out, which shows all three at once. To match a
  single run exactly, add exch_nasd, exch_nyse or exch_amex to f=.
- The code downloads several views (v=) per screen and joins them by ticker. The site shows one
  view at a time; change v= (or click the view tabs) to see the other columns:
    111 overview, 121 valuation, 131 ownership, 141 performance, 161 financial, 171 technical
- Python applies a few extra filters after the download (noted per screen). ETFs are dropped by
  SIP in Python; add ind_stocksonly to f= to hide them on the site.


OSA SIP (Stocks In Play, day trade)
-----------------------------------

1. Main universe (candidate list). Step: the Finviz table download at the start of every SIP run
   (get_finvizelite_stock_table.py, --finviz-avg-volume "Over 2M"). Views: overview, technical,
   performance, ownership. Python then keeps price >= $1 and avg volume >= 1M and ranks the
   candidates by the SIP score (the blended day-trade top 10 is a SIP score, not a Finviz sort).

https://elite.finviz.com/screener/stocks?v=111&f=geo_usa,sh_avgvol_o2000
https://elite.finviz.com/screener/stocks?v=171&f=geo_usa,sh_avgvol_o2000
https://elite.finviz.com/screener/stocks?v=141&f=geo_usa,sh_avgvol_o2000
https://elite.finviz.com/screener/stocks?v=131&f=geo_usa,sh_avgvol_o2000

   Closest site view of the Python pre-screen (price over $1, stocks only):

https://elite.finviz.com/screener/stocks?v=111&f=geo_usa,ind_stocksonly,sh_avgvol_o2000,sh_price_o1

2. Movers screen (today's active names). Step: finviz_movers() in osa_sip/universe.py, feeds the
   universe and the movers that get intraday bars (--daytrade-mover-bars). Avg volume over 300K,
   relative volume over 1.5, price over $1. Same four views. No sort in the code; sorted here by
   relative volume so the most active are first. Before the open relative volume is near 0, so this
   list is often empty pre-market (that is why the gainers screen below exists).

https://elite.finviz.com/screener/stocks?v=111&f=geo_usa,sh_avgvol_o300,sh_price_o1,sh_relvol_o1.5&o=-relativevolume
https://elite.finviz.com/screener/stocks?v=171&f=geo_usa,sh_avgvol_o300,sh_price_o1,sh_relvol_o1.5&o=-relativevolume
https://elite.finviz.com/screener/stocks?v=141&f=geo_usa,sh_avgvol_o300,sh_price_o1,sh_relvol_o1.5&o=-relativevolume
https://elite.finviz.com/screener/stocks?v=131&f=geo_usa,sh_avgvol_o300,sh_price_o1,sh_relvol_o1.5&o=-relativevolume

3. Gainers screen (market-wide gainers). Step: finviz_gainers() in osa_sip/universe.py. Matches the
   SIP page gainers tab for the current phase: "Pre-market gainers" (before 9:30 ET),
   "Intraday gainers" (9:30-16:00), "After-hours gainers" (16:00 and later), files
   sip_movers_pre / _regular / _post. Its top 10 by change are analyzed (--daytrade-gainers) and,
   outside regular hours, up to 5 blended top 10 spots are held for the biggest of them
   (--daytrade-gainer-slots). Up at least 2%, avg volume over 100K, price over $1, biggest gainer
   first. Same four views; the list on the site shows the top 25 (--movers-top).

https://elite.finviz.com/screener/stocks?v=111&f=geo_usa,sh_avgvol_o100,sh_price_o1,ta_change_u2&o=-change
https://elite.finviz.com/screener/stocks?v=171&f=geo_usa,sh_avgvol_o100,sh_price_o1,ta_change_u2&o=-change
https://elite.finviz.com/screener/stocks?v=141&f=geo_usa,sh_avgvol_o100,sh_price_o1,ta_change_u2&o=-change
https://elite.finviz.com/screener/stocks?v=131&f=geo_usa,sh_avgvol_o100,sh_price_o1,ta_change_u2&o=-change

   Open check: in after hours, compare this list's Change with the SIP "After-hours gainers" tab
   to see whether Finviz's Change is the after-hours move or the regular-session day move.

4. Quote poller (live ticks for the day trade top 10). Step: osa_sip_quote_poller.sh, every 5 min
   4 AM-8 PM (osa_sip/quotes.py). Overview view, avg volume over 2M, narrowed to a price band
   around the current top 10 (lowest price - pad to highest price + pad), so the band changes every
   poll. Example with a $5-$20 band; replace the numbers with the current band. If a top 10 ticker
   is missing from the band, the poller re-downloads without the price filter (the first URL in 1).

https://elite.finviz.com/screener/stocks?v=111&f=geo_usa,sh_avgvol_o2000,sh_price_5.00to20.00


OSA TAM (technical analysis)
----------------------------

TAM does not run a Finviz screen. It analyzes the tickers on the OSA watchlists
(automate/osa_tam_watchlists.sh) with Yahoo price history. To see those tickers on Finviz, list
them directly (up to a few hundred per URL), for example:

https://elite.finviz.com/screener/stocks?v=171&t=AAPL,MSFT,NVDA


OSA FAM (fundamentals)
----------------------

Fundamentals lookup table. Step: load_elite_fundamentals() in osa_fam/elite.py, once per FAM run
(nightly 21:30). Finviz Elite is the primary fundamentals source and Yahoo fills the gaps. Avg
volume over 50K, every US stock, views overview, valuation, financial and ownership, joined by
ticker. FAM only reports the watchlist tickers, so this is a lookup table, not a ranking.

https://elite.finviz.com/screener/stocks?v=111&f=geo_usa,sh_avgvol_o50
https://elite.finviz.com/screener/stocks?v=121&f=geo_usa,sh_avgvol_o50
https://elite.finviz.com/screener/stocks?v=161&f=geo_usa,sh_avgvol_o50
https://elite.finviz.com/screener/stocks?v=131&f=geo_usa,sh_avgvol_o50

   Compare one company's FAM fundamentals with Finviz (valuation and financial views):

https://elite.finviz.com/screener/stocks?v=121&t=AAPL
https://elite.finviz.com/screener/stocks?v=161&t=AAPL


Filter codes used above
-----------------------

geo_usa            Country: USA
ind_stocksonly     Industry: Stocks only (no ETFs); site only, the code drops ETFs in Python
exch_nasd/nyse/amex  Exchange (the code runs one per exchange)
sh_avgvol_oN       Average volume over N thousand shares (o50, o100, o300, o2000)
sh_price_oN        Price over $N
sh_price_AtoB      Price between $A and $B
sh_relvol_oN       Relative volume over N
ta_change_uN       Change up N% (ta_change_u = up at all)
o=-change          Sort by change, biggest first (o=-relativevolume: relative volume)
t=A,B,C            Show only these tickers
