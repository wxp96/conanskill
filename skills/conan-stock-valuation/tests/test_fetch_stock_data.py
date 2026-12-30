"""Offline regression tests for currency, statement completeness and caching."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, PropertyMock, patch

import pandas as pd

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'fetch_stock_data.py'
spec = importlib.util.spec_from_file_location('fetch_stock_data', SCRIPT)
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)


def ticker():
    dates = pd.to_datetime(['2024-12-31', '2023-12-31', '2022-12-31'])
    tk = Mock()
    tk.info = dict(currency='USD', financialCurrency='USD', currentPrice=10,
                   marketCap=1e10, trailingAnnualDividendRate=1, priceToBook=2)
    tk.financials = pd.DataFrame([[2e9]*3, [3e8]*3], index=['Total Revenue', 'Net Income'], columns=dates)
    tk.balance_sheet = pd.DataFrame([[3e9, 1e9, 1e9], [5e9]*3, [1e9]*3],
                                   index=['Stockholders Equity', 'Total Assets', 'Ordinary Shares Number'], columns=dates)
    tk.cashflow = pd.DataFrame([[-2e8]*3], index=['Repurchase Of Capital Stock'], columns=dates)
    tk.quarterly_financials = tk.quarterly_balance_sheet = tk.quarterly_cashflow = pd.DataFrame()
    tk.history.return_value = pd.DataFrame()
    return tk


class FetchTests(unittest.TestCase):
    def setUp(self):
        # Any unexpected HTTP use fails immediately instead of reaching the network.
        self.net = patch.object(f.requests.sessions.Session, 'request', side_effect=AssertionError('network forbidden'))
        self.net.start()
        self.addCleanup(self.net.stop)

    def fetch(self, tk, **kwargs):
        with patch.object(f.yf, 'Ticker', return_value=tk):
            return f.fetch_yfinance_records('TEST', 5, 'US', [], **kwargs)

    def test_helpers(self):
        for sym, expected in [('sh600519', ('A', '600519')), ('700', ('HK', '00700')), ('aapl', ('US', 'AAPL')), ('vod.L', ('INTL', 'VOD.L'))]:
            self.assertEqual(f.detect_market(sym, 'auto'), expected)
        self.assertEqual(f.calc_yoy(-5, -10), 50)
        self.assertIsNone(f.calc_yoy(1, 0))
        self.assertIsNone(f.calc_yoy(None, 1))
        self.assertEqual(f.currency_unit_label('gbp'), '亿英镑 (GBP)')
        self.assertEqual(f.currency_unit_label('ZAR'), '亿 (ZAR)')

    def test_subunit(self):
        tk = ticker()
        tk.info.update(currency='GBp', financialCurrency='GBP', currentPrice=1000, trailingAnnualDividendRate=100)
        tk.history.return_value = pd.DataFrame({'Close': [500, 1500]}, index=pd.to_datetime(['2023-12-31', '2024-12-31']))
        data = self.fetch(tk)
        self.assertEqual(data['price'], 10)
        self.assertEqual(data['price_pct_5y'], 50.0)
        self.assertEqual(data['quote_currency'], 'GBP')
        self.assertEqual(data['ttm_dps'], 1)
        self.assertEqual(data['mktcap_yi'], 100)
        self.assertEqual(data['shares_yi'], 10)
        self.assertEqual(data['div_yield_pct'], 10)

    def test_fx_failure(self):
        tk = ticker()
        tk.info.update(currency='HKD', financialCurrency='CNY', priceToBook=99)
        errors = []
        with patch.object(f, 'fetch_fx_rate', return_value=None), patch.object(f, '_reconstruct_yf_pe_pb_pct', wraps=f._reconstruct_yf_pe_pb_pct) as reconstruct:
            tk.history.return_value = pd.DataFrame({'Close': [10]}, index=pd.to_datetime(['2025-05-01']))
            data = self.fetch(tk, fetch_errors=errors)
        self.assertIsNone(reconstruct.call_args.args[3])
        self.assertEqual(data['pb'], 99)
        self.assertIsNone(data['pe_ttm'])
        self.assertIsNone(data['buyback_yield_pct'])
        self.assertEqual(data['val_pct_method'], 'price_only')
        self.assertTrue(errors)

    def test_missing_balance_sheet(self):
        tk = ticker()
        tk.balance_sheet = pd.DataFrame()
        data = self.fetch(tk)
        self.assertIsNone(data['records'][0]['goodwill_yi'])
        self.assertIsNone(data['records'][0]['goodwill_ratio_pct'])
        self.assertFalse(any('[A3 商誉安全]' in s for s in f.build_checklist_signals(data, None)))

    def test_partial_quarters_annual_fallback(self):
        tk = ticker()
        dates = pd.to_datetime(['2025-12-31', '2025-09-30', '2025-06-30', '2025-03-31'])
        tk.quarterly_financials = pd.DataFrame([[5e8]*4, [1e8]*4, [1e7, None, None, None]], index=['Total Revenue', 'Net Income', 'Research And Development'], columns=dates)
        tk.quarterly_cashflow = pd.DataFrame([[-1e8, None, None, None], [1e7, None, None, None]], index=['Repurchase Of Capital Stock', 'Depreciation And Amortization'], columns=dates)
        data = self.fetch(tk)
        ttm = data['records'][0]
        self.assertTrue(ttm['is_ttm'])
        for key in ('buyback_yi', 'da_yi', 'rd_yi'):
            self.assertIsNone(ttm[key])
        self.assertEqual(data['buyback_yield_pct'], 2)

    def test_publication_lag_no_backfill(self):
        annuals = [dict(period=f'{year}-12-31', shares_yi=1, np_parent_yi=1, parent_eq_yi=1) for year in (2022, 2023, 2024)]
        effective = pd.Timestamp('2022-12-31') + pd.Timedelta(days=90)
        close = pd.Series([1, 1, 100, 100], index=[effective - pd.Timedelta(days=100), effective - pd.Timedelta(days=1), effective, pd.Timestamp('2025-05-01')])
        self.assertEqual(f._reconstruct_yf_pe_pb_pct(close, annuals, 1, 1, 50, 50), (0.0, 0.0, 'reconstructed_fy'))
        self.assertEqual(f._reconstruct_yf_pe_pb_pct(close, annuals, 1, None, 50, 50, 'HKD', 'CNY'), (None, None, 'price_only'))

    def test_average_equity_and_warning(self):
        data = self.fetch(ticker())
        self.assertEqual(data['records'][0]['roe_pct'], 15)
        self.assertEqual(data['records'][-1]['roe_pct'], 30)
        data['records'][0]['parent_eq_yi'] = -1
        self.assertTrue(any('⚠️ **[B1/D 净资产异常提示]**' in s for s in f.build_checklist_signals(data, None)))
        data['records'][0]['parent_eq_yi'] = 1
        data.update(pb=16, buyback_yield_pct=1)
        self.assertTrue(any('[B1/D 净资产异常提示]' in s for s in f.build_checklist_signals(data, None)))

    def test_isolated_statement_failure(self):
        tk = ticker()
        type(tk).financials = PropertyMock(side_effect=RuntimeError('income unavailable'))
        errors = []
        try:
            data = self.fetch(tk, fetch_errors=errors)
            self.assertTrue(errors)
            self.assertEqual(data['price'], 10)
            # All remaining statement properties are still read.
            self.assertIn('balance_sheet', tk.__dict__)
        finally:
            del type(tk).financials

    def test_retry_bound(self):
        fn = Mock(side_effect=[ConnectionResetError('connection reset'), 42])
        with patch.object(f.time, 'sleep') as sleep:
            self.assertEqual(f._call_with_retry(fn), 42)
            sleep.assert_called_once_with(1.0)
        fn = Mock(side_effect=ConnectionResetError('connection reset'))
        with patch.object(f.time, 'sleep'):
            with self.assertRaises(ConnectionResetError):
                f._call_with_retry(fn)
        self.assertEqual(fn.call_count, 3)

    def test_cache_quality_and_ttl(self):
        macro = dict(cn_10y=2, us_10y=4)
        with tempfile.TemporaryDirectory() as tmp, patch.object(f, 'CACHE_DIR', Path(tmp)), patch.object(f, 'build_checklist_signals', return_value=[]):
            def failed(*args, **kwargs):
                kwargs['fetch_errors'].append('statement failed')
                return dict(price=10, records=[{}])
            with patch.object(f, 'fetch_yfinance_records', side_effect=failed):
                result = f.fetch_stock_payload('TEST', 'US', 5, False, macro)
                self.assertTrue(result['fetch_errors'])
                self.assertEqual(list(Path(tmp).glob('*.json')), [])
            with patch.object(f, 'fetch_yfinance_records', return_value=dict(price=10, records=[{}])) as fetch:
                f.fetch_stock_payload('TEST', 'US', 5, False, macro)
                cache = next(Path(tmp).glob('*.json'))
                self.assertTrue(f.fetch_stock_payload('TEST', 'US', 5, False, macro)['cache_hit'])
                self.assertEqual(fetch.call_count, 1)
                old = f.time.time() - 3601
                os.utime(cache, (old, old))
                self.assertFalse(f.fetch_stock_payload('TEST', 'US', 5, False, macro)['cache_hit'])
                self.assertEqual(fetch.call_count, 2)
                self.assertFalse(f.fetch_stock_payload('TEST', 'US', 5, False, macro, cache_ttl_minutes=0)['cache_hit'])
            cache.unlink()
            for stock in (dict(price=None, records=[{}]), dict(price=10, records=[])):
                with patch.object(f, 'fetch_yfinance_records', return_value=stock):
                    f.fetch_stock_payload('TEST', 'US', 5, False, macro)
                    self.assertFalse(list(Path(tmp).glob('*.json')))

    def test_b4_split_awareness_and_peer_units(self):
        split_data = {
            'market': 'A',
            'split_mult': 1.4,
            'records': [
                {'period': '2025-12-31', 'is_annual': True, 'shares_yi': 20.73},
                {'period': '2021-12-31', 'is_annual': True, 'shares_yi': 14.85},
            ],
        }
        sigs_split = '\n'.join(f.build_checklist_signals(split_data, None))
        self.assertIn('B4 股本变动核查', sigs_split)
        self.assertNotIn('B4 股权稀释预警', sigs_split)

        diluted_data = {
            'market': 'A',
            'split_mult': 1.4,
            'records': [
                {'period': '2025-12-31', 'is_annual': True, 'shares_yi': 25.0},
                {'period': '2021-12-31', 'is_annual': True, 'shares_yi': 14.85},
            ],
        }
        sigs_diluted = '\n'.join(f.build_checklist_signals(diluted_data, None))
        self.assertIn('B4 股权稀释预警', sigs_diluted)

        md = f.render_markdown({
            'fetched_at': '2026-11-28T16:30:00',
            'cache_hit': False,
            'macro_rf': {'cn_10y': 1.6, 'us_10y': 4.9},
            'stock': {
                'market': 'A', 'symbol': '300274', 'name': '阳光电源', 'currency': 'CNY', 'quote_currency': 'CNY',
                'price': 77.26, 'shares_yi': 20.73, 'mktcap_yi': 1601.76, 'pe_ttm': 19.58, 'pb': 3.24,
                'pe_pct_5y': 44.1, 'pe_pct_10y': 34.8, 'pb_pct_5y': 3.5, 'pb_pct_10y': 31.9,
                'val_pct_method': 'baidu_daily', 'div_yield_pct': 1.72,
                'records': [{'period': '2025-12-31', 'is_annual': True, 'is_ttm': False, 'rev_yi': 891.84, 'rev_yoy': 14.55, 'op_inc_yi': 162.95, 'np_parent_yi': 134.61, 'np_yoy': 21.97, 'np_deduct_yi': 128.29, 'deduct_ratio_pct': 95.3, 'gross_margin_pct': 31.83, 'net_margin_pct': 15.17, 'roe_pct': 32.24, 'turnover': 0.76, 'eq_mult': 2.38, 'debt_ratio_pct': 58.06, 'interest_debt_yi': 63.66, 'interest_debt_ratio_pct': 5.36, 'cash_yi': 228.31, 'broad_cash_yi': 338.29, 'wc_rev_ratio_pct': 56.9, 'goodwill_yi': 2.97, 'goodwill_ratio_pct': 0.6, 'ocf_yi': 169.18, 'capex_yi': 30.08, 'fcf_yi': 139.10, 'ocf_np_ratio_pct': 125.7, 'da_yi': 22.33, 'da_np_ratio_pct': 16.6, 'rd_yi': 41.75, 'dev_exp_yi': None, 'buyback_yi': None, 'shares_yi': 20.73}],
            },
            'signals': [],
            'pending_checks': [],
            'peers': [{
                'stock': {
                    'market': 'US', 'symbol': 'ENPH', 'name': 'Enphase Energy, Inc.', 'currency': 'USD', 'quote_currency': 'USD',
                    'mktcap_yi': 28.70, 'pe_ttm': 32.37, 'pb': 2.31, 'pe_pct_5y': 29.3, 'div_yield_pct': 0.0, 'buyback_yield_pct': 4.53,
                    'records': [{'period': '2025-12-31', 'is_annual': True, 'is_ttm': False, 'gross_margin_pct': 45.78, 'net_margin_pct': 7.49, 'roe_pct': 17.93, 'interest_debt_ratio_pct': 20.22, 'fcf_yi': 1.35}],
                }
            }],
        })
        self.assertIn('1,601.76 亿CNY', md)
        self.assertIn('28.70 亿USD', md)
        self.assertIn('1.35 亿USD', md)

    def test_volatility_sleep_filter(self):
        # 1. High-volatility drawdown calculation
        s_high = pd.Series([100, 120, 140, 110, 90, 70, 60, 80, 65, 50, 55, 42])
        max_dd, ann_vol = f.calc_volatility_metrics(s_high, periods_per_year=52)
        self.assertEqual(max_dd, -70.0)
        self.assertIsNotNone(ann_vol)
        self.assertGreater(ann_vol, 55.0)

        # 2. Classification: 20cm board tighter threshold (-38% triggers high on 300xxx, medium on 600xxx)
        lvl_300, lbl_300 = f.classify_volatility_risk('A', '300308', -38.0, 42.0)
        lvl_600, _ = f.classify_volatility_risk('A', '600519', -38.0, 28.0)
        lvl_low, _ = f.classify_volatility_risk('A', '600900', -12.0, 15.0)
        self.assertEqual(lvl_300, 'high')
        self.assertIn('20cm高波板块', lbl_300)
        self.assertEqual(lvl_600, 'medium')
        self.assertEqual(lvl_low, 'low')

        # 3. Signals & markdown integration
        sigs_high = '\n'.join(
            f.build_checklist_signals(
                {'market': 'A', 'symbol': '300308', 'max_dd_1y_pct': -71.6, 'ann_vol_1y_pct': 68.5, 'records': []},
                None,
            )
        )
        self.assertIn('高波波动提示 / 睡眠过滤器', sigs_high)
        sigs_low = '\n'.join(
            f.build_checklist_signals(
                {'market': 'A', 'symbol': '600900', 'max_dd_1y_pct': -11.2, 'ann_vol_1y_pct': 14.3, 'records': []},
                None,
            )
        )
        self.assertIn('波动与睡眠友好', sigs_low)

    def test_fcf_calibers_cas(self):
        res = f.compute_fcf_calibers(
            100.0, 40.0,
            interest_exp=10.0, tax_rate_pct=25.0, lease_cash=5.0,
            np_total=50.0, np_parent=40.0, interest_in_ocf=False,
        )
        self.assertEqual(res['fcff_proxy'], 60.0)
        self.assertEqual(res['fcfe_proxy'], 47.5)
        self.assertEqual(res['parent_share'], 0.8)
        self.assertEqual(res['owner_fcf'], 38.0)

    def test_fcf_calibers_gaap_sbc(self):
        res = f.compute_fcf_calibers(
            100.0, 40.0,
            interest_exp=10.0, tax_rate_pct=21.0, lease_cash=0.0,
            np_total=50.0, np_parent=50.0, sbc=12.0, interest_in_ocf=True,
        )
        self.assertEqual(res['fcff_proxy'], 67.9)
        self.assertEqual(res['fcfe_proxy'], 60.0)
        self.assertEqual(res['owner_fcf'], 48.0)

    def test_fcf_calibers_missing_fields(self):
        res = f.compute_fcf_calibers(
            100.0, 40.0,
            interest_exp=10.0, tax_rate_pct=25.0, lease_cash=0.0,
            np_total=None, np_parent=40.0, interest_in_ocf=False,
        )
        self.assertIsNone(res['parent_share'])
        self.assertIsNone(res['owner_fcf'])
        self.assertTrue(any('待核查' in fl for fl in res['flags']))

    def test_fcf_calibers_hk_ifrs_and_financial_exempt(self):
        res = f.compute_fcf_calibers(
            100.0, 40.0,
            interest_exp=10.0, tax_rate_pct=16.5, lease_cash=5.0,
            np_total=50.0, np_parent=45.0, sbc=5.0, interest_in_ocf=None,
        )
        self.assertEqual(res['fcff_proxy'], 60.0)
        self.assertEqual(res['fcfe_proxy'], 55.0)
        self.assertEqual(res['owner_fcf'], 44.5)
        self.assertTrue(any('IFRS' in fl for fl in res['flags']))

        # Non-financial triggers FCF gap warning
        sigs_tech = '\n'.join(f.build_checklist_signals({
            'market': 'US', 'symbol': 'ADBE', 'name': 'Adobe Inc.',
            'records': [{'is_annual': True, 'is_ttm': False, 'fcf_yi': 100.0, 'owner_fcf_yi': 70.0}],
        }, None))
        self.assertIn('FCF 口径缺口', sigs_tech)

        # Financial is exempt from FCF gap warning
        sigs_bank = '\n'.join(f.build_checklist_signals({
            'market': 'A', 'symbol': '600036', 'name': '招商银行',
            'records': [{'is_annual': True, 'is_ttm': False, 'fcf_yi': 100.0, 'owner_fcf_yi': 50.0}],
        }, None))
        self.assertNotIn('FCF 口径缺口', sigs_bank)


if __name__ == '__main__':
    unittest.main()
