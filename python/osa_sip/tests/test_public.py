# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Public SIP fragments: OSA's own analysis only, never a price, chart or headline (public.py)."""
import datetime
import re
import unittest

from osa_sip import public


def row(**kw):
    r = {'DT_Rank': 1, 'Ticker': 'ABCD', 'Company': 'Abcd Corp', 'Day_Trade_Score': 61.4,
         'Sessions': ['Pre-market', 'Market hours'], 'Collapse_Risk': 'Low', 'Reference_Price': 12.37,
         'Reference_Source': 'pre-market', 'Buy_Start': 12.11, 'Add_Price': 11.53, 'Stop_Exit': 10.98,
         'Average_Entry': 11.82, 'Sell_Target_1': 13.07, 'Sell_Target_2': 13.94, 'Sell_Target_3': 14.66,
         'Sell_Target_4': 17.29, 'Resistance': 15.41, 'Risk_From_Average_Pct': 0.071, 'Reward_Risk': 2.4,
         'PM_Change': 0.183, 'RVOL': 7.7, 'RSI_14': 81.2, 'Float_Shares': 4123456, 'Short_Percent_Of_Float': 0.231,
         'Latest_News': 'Abcd wins big contract', 'News_Hot_Title': 'Abcd soars on FDA nod',
         'News_Tags': 'contract', 'Reasons': 'gapped +18.3%; volume 7.7x', 'Chart': 'ABCD_daytrade.png',
         'Warnings': ['Overbought (RSI 81): it can reverse fast; take profits early',
                      'The daily trend is bearish: only a quick bounce trade, no holding'],
         'Exit_Rules': ['EXIT the whole position if it trades below 10.98'],
         'Entry_Style': 'Scale in', 'Entry_Window': '9:35-9:50', 'Peak_Window': '10:20-10:45'}
    r.update(kw)
    return r


class PublicFragment(unittest.TestCase):
    def render(self, rows, phase='pre'):
        return public.render(rows, datetime.date(2026, 11, 4), phase, '2026-11-04 08:00:00')

    def test_no_prices_or_vendor_values(self):
        r = row()
        html = self.render([r])
        for key in ('Reference_Price', 'Buy_Start', 'Add_Price', 'Stop_Exit', 'Average_Entry', 'Resistance',
                    'Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3', 'Sell_Target_4'):
            self.assertNotIn(f"{r[key]:.2f}", html, key)
        for text in ('18.3', '7.7', '81', '4,123,456', '23.1', 'contract', 'FDA', '.png', '<img', 'Overbought'):
            self.assertNotIn(text, html, text)

    def test_keeps_osa_analysis(self):
        html = self.render([row()])
        self.assertIn('ABCD', html)
        self.assertIn('>61<', html)
        self.assertIn('Collapse risk low', html)
        self.assertIn('Entry: Scale in', html)
        self.assertIn('9:35-9:50', html)
        self.assertIn('-9.3%', html)            # stop 10.98 vs start 12.11
        self.assertIn('+42.8%', html)           # peak 17.29 vs start 12.11
        self.assertIn('daily trend is bearish', html)
        self.assertIn('9:25 AM', html)

    def test_empty_list(self):
        self.assertIn('No day trade setups', self.render([], 'post'))

    def test_switch(self):
        import os
        os.environ['OSA_PUBLIC_FRAGMENTS'] = 'off'
        try:
            self.assertFalse(public.enabled())
        finally:
            del os.environ['OSA_PUBLIC_FRAGMENTS']
        self.assertTrue(public.enabled())


class FromCsv(unittest.TestCase):
    """The C++ publish path: public copies rendered from the published session CSVs (runner.publish_cpp)."""
    def test_write_from_csv(self):
        import os
        import tempfile
        from pathlib import Path
        from osa_sip import daytrade
        with tempfile.TemporaryDirectory() as d:
            rep = Path(d)
            r = row(Session_Day='2026-11-04')
            daytrade.to_frame([r]).round(4).to_csv(rep / 'sip_daytrade_top10_pre.csv', index=False)
            (rep / 'sip_daytrade_pre.inc.html').write_text('<!-- osa-sip-run phase=pre epoch=1793790000 -->\n<div>x</div>')
            self.assertEqual(public.write_from_csv(rep), ['pre'])
            html = (rep / 'sip_daytrade_pre_public.inc.html').read_text()
            self.assertTrue(html.startswith('<!-- osa-sip-run phase=pre epoch=1793790000 -->\n'))
            self.assertIn('ABCD', html)
            self.assertIn('Wed Nov 4', html)
            self.assertIn('daily trend is bearish', html)
            for key in public._PRICE_KEYS:
                if isinstance(r.get(key), float):
                    self.assertNotIn(f"{r[key]:.2f}", html, key)
            self.assertEqual(public.write_from_csv(rep), [])        # up to date: not rewritten
            later = os.path.getmtime(rep / 'sip_daytrade_pre_public.inc.html') + 5
            os.utime(rep / 'sip_daytrade_top10_pre.csv', (later, later))
            self.assertEqual(public.write_from_csv(rep), ['pre'])   # a newer list: rewritten


class Night(unittest.TestCase):
    """The overnight list's public copy (night_list.write -> public.write_one 'night')."""
    def night_row(self):
        return {'DT_Rank': 1, 'Ticker': 'DUOL', 'Overnight': 'yes', 'Reference_Price': 142.3, 'AH_Last': 142.3,
                'AH_Change': 0.1122, 'AH_Volume': 464765, 'Session_Move': 0.1122, 'Buy_Start': 141.59,
                'Add_Price': 140.74, 'Stop_Exit': 139.46, 'Average_Entry': 141.16, 'Sell_Target_1': 143.0,
                'Sell_Target_2': 144.42, 'Sell_Target_3': 145.84, 'Sell_Target_4': 147.25, 'Reward_Risk': 1.92,
                'Tech_Passed': '3/3', 'Tech_Reasons': 'Room to 5x ADR (2.2x now), RSI 38, daily trend not bearish',
                'RSI_14': 37.8979, 'ADR_Pct': 0.0511, 'Direction': 'Sideways'}

    def test_no_vendor_values(self):
        r = self.night_row()
        html = public.render_night([r], datetime.date(2026, 11, 4), '2026-11-04 01:00')
        self.assertIn('Overnight top 1', html)
        self.assertIn('DUOL', html)
        self.assertIn('3/3', html)
        self.assertIn('-1.5%', html)            # stop 139.46 vs start 141.59
        for key in ('Reference_Price', 'AH_Last', 'Buy_Start', 'Add_Price', 'Stop_Exit', 'Average_Entry',
                    'Sell_Target_1', 'Sell_Target_2'):
            self.assertNotIn(f"{r[key]:.2f}", html, key)
        for text in ('464765', '464,765', '11.2', 'RSI', 'ADR', '37.9', '<img'):
            self.assertNotIn(text, html, text)

    def test_skipped_list_is_recorded(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            status = Path(d) / 'var' / public.STATUS_FILE
            with mock.patch.object(public, 'render_night', return_value='<p>142.30</p>'):
                with self.assertLogs('osa_sip.public', 'WARNING'):
                    self.assertFalse(public.write_one(d, 'night', [self.night_row()], datetime.date(2026, 11, 4),
                                                      'x', '', status))
            self.assertFalse((Path(d) / 'sip_daytrade_night_public.inc.html').exists())
            self.assertIn('skipped', json.loads(status.read_text())['night'])
            self.assertTrue(public.write_one(d, 'night', [self.night_row()], datetime.date(2026, 11, 4), 'x', '',
                                             status))
            self.assertNotIn('skipped', json.loads(status.read_text())['night'])


class ReportPages(unittest.TestCase):
    """The Blended tab and the gainers tabs (public.write_report_pages)."""
    def test_blended_and_gainers(self):
        import tempfile
        from pathlib import Path
        import pandas as pd
        from osa_sip import daytrade
        cand = {'Ticker': 'ABCD', 'SIP_Score': 72.4, 'Action': 'Long watch', 'Direction': 'Bullish', 'Close': 12.37,
                'Change': 0.183, 'RVOL': 7.7, 'RSI_14': 81.2, 'Entry': 12.11, 'Stop': 10.98, 'Target_1': 13.07,
                'Activity_Score': 66.0, 'Setup_Score': 58.0, 'Direction_Score': 61.0, 'Market_Cap': 412345678,
                'Float_Shares': 4123456, 'Company': 'Abcd Corp', 'Reasons': 'gapped +18.3%'}
        mover = {'Rank': 1, 'Ticker': 'ABCD', 'Company': 'Abcd Corp', 'Market_Cap': 412345678.0, 'Price': 12.37,
                 'Change': 0.183, 'Volume': 4277995.0, 'Rel_Volume': 7.7}
        with tempfile.TemporaryDirectory() as d:
            rep = Path(d)
            daytrade.to_frame([row(Session_Day='2026-11-04')]).round(4).to_csv(rep / 'sip_daytrade_top10.csv', index=False)
            daytrade.to_frame([row(Session_Day='2026-11-04')]).round(4).to_csv(rep / 'sip_daytrade_top10_regular.csv',
                                                                                index=False)
            pd.DataFrame([cand]).to_csv(rep / 'sip_candidates.csv', index=False)
            pd.DataFrame([mover]).to_csv(rep / 'sip_movers_regular.csv', index=False)
            (rep / 'sip_report.inc.html').write_text('<p>1511 stocks pre-screened from a paid market-data provider</p>')
            done = public.write_report_pages(rep)
            self.assertEqual(done, ['blended', 'gainers-regular'])
            blended = (rep / 'sip_report_public.inc.html').read_text()
            gainers = (rep / 'sip_movers_regular_public.inc.html').read_text()
            self.assertIn('Every analyzed stock', blended)
            self.assertIn('1511 stocks pre-screened', blended)
            self.assertNotIn('provider', blended)
            self.assertIn('Intraday gainers', gainers)
            self.assertIn('>61<', gainers)                  # the session list's day trade score
            for html in (blended, gainers):
                self.assertIn('ABCD', html)
                for text in ('12.37', '12.11', '10.98', '13.07', '18.3', '7.7', '81.2', '412', '4,123,456', '4277995',
                             '4,277,995'):
                    self.assertNotIn(text, html, text)
                for src in re.findall(r'<img[^>]+src="([^"]+)"', html):     # only the price-free charts
                    self.assertTrue(src.endswith('_public.png'), src)
            self.assertEqual(public.write_report_pages(rep), [])          # up to date


class Charts(unittest.TestCase):
    """Public charts (public_charts.py): the same session chart and a plan chart in %, never a price or vendor move."""
    def test_scrub_and_draw(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from osa_sip import public_charts
        r = row(Entry_Window='9:35 AM\u20139:50 AM', Peak_Window='10:20 AM-10:45 AM', Change=0.183, Gap=0.12,
                Entry_State='Entry still ok', Intraday_Trend='Bullish', Session_Day='2026-11-04')
        s = public_charts.scrub(r)
        self.assertEqual(s['Entry_Window_Min'], (575.0, 590.0))
        for key in public_charts.PRICE_KEYS + public_charts.MOVE_KEYS:
            self.assertIsNone(s.get(key), key)
        texts = []
        real_text = __import__('matplotlib.axes', fromlist=['Axes']).Axes.text
        real_ann = __import__('matplotlib.axes', fromlist=['Axes']).Axes.annotate

        def spy_text(ax, x, y, t, *a, **k):
            texts.append(str(t))
            return real_text(ax, x, y, t, *a, **k)

        def spy_ann(ax, t, *a, **k):
            texts.append(str(t))
            return real_ann(ax, t, *a, **k)
        with tempfile.TemporaryDirectory() as d, \
                mock.patch('matplotlib.axes.Axes.text', spy_text), mock.patch('matplotlib.axes.Axes.annotate', spy_ann):
            out = public_charts.write(d, 'regular', [r], datetime.datetime(2026, 11, 4, 11, 0))
            self.assertEqual(set(out), {'summary', 'ABCD'})
            for name in out.values():
                self.assertTrue((Path(d) / 'charts' / name).stat().st_size > 1000)
        joined = ' | '.join(texts)
        self.assertIn('Stop -9.3%', joined)
        for key in ('Reference_Price', 'Buy_Start', 'Add_Price', 'Stop_Exit', 'Sell_Target_1', 'Sell_Target_4'):
            self.assertNotIn(f"{r[key]:.2f}", joined, key)
        self.assertNotIn('+18.3%', joined)

    def test_cards_show_the_charts(self):
        html = public.render([row()], datetime.date(2026, 11, 4), 'regular', 'x',
                             {'summary': 'sip_daytrade_summary_regular_public.png', 'ABCD': 'ABCD_plan_regular_public.png'})
        self.assertIn('src="charts/sip_daytrade_summary_regular_public.png"', html)
        self.assertIn('src="charts/ABCD_plan_regular_public.png"', html)


if __name__ == '__main__':
    unittest.main()


class PublicValidation(unittest.TestCase):
    def test_no_prices_or_dollars(self):
        from osa_sip.report_validation import render_session_scores, render_validation
        rows = [{'DT_Rank': 1, 'Ticker': 'ABCD', 'Day_Trade_Score': 61, 'Collapse_Risk': 'Low', 'Outcome': 'Win',
                 'Net_Pct': 0.034, 'Net_Dollars': 412.37, 'Shares_Filled': 1000, 'Average_Entry': 12.11,
                 'Targets_Hit': 2, 'Max_Up_Pct': 0.08, 'Max_Down_Pct': -0.02, 'Exit_Reason': 'close'}]
        total = {'taken': 1, 'picks': 10, 'wins': 1, 'win_rate': 1.0, 'net_dollars': 412.37}
        day = datetime.date(2026, 11, 3)
        full = render_validation(day, rows, total, 1000, 'now')
        pub = render_validation(day, rows, total, 1000, 'now', public=True)
        self.assertIn('412.37', full)
        for text in ('412.37', '12.11', 'Avg entry', 'Net $'):
            self.assertNotIn(text, pub)
        self.assertIn('ABCD', pub)
        self.assertIn('+3.4%', pub)
        s = {'label': 'Day', 'status': 'final', 'score': 70, 'picks': 10, 'taken': 4, 'wins': 3, 'win_rate': 0.75,
             'avg_result': 0.012, 'net_dollars': 987.65}
        store = {'shares': 1000, 'days': {'2026-11-03': {'sessions': {'regular': s}, 'combined': s}}}
        pub = render_session_scores(store, {}, 'now', public=True)
        self.assertNotIn('987.65', pub)
        self.assertIn('75%', pub)
