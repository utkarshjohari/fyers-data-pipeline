import unittest
from backtest.config_loader import load
from backtest.costs_and_lots import charges,lot


class Costs(unittest.TestCase):
    def test_roundtrip(self):
        c = load()
        f = charges(c,10000,5000,'2024-01-01')
        self.assertAlmostEqual(f['total_charges_inr'],(40+5.3295+.015)*1.18+15+.15)
        c['cost_regime']='historical'
        for day,value in [('2026-03-31',10),('2026-04-01',15)]:
            assert charges(c,10000,5000,day)['stt_inr']==value

    def test_lots(self):
        c = load()
        assert [lot(c,'NIFTY50',d,is_monthly=d!='2026-01-06') for d in ['2025-12-30','2026-01-06','2026-01-27']]==[75,65,65]
        assert [lot(c,'BANKNIFTY',d,is_monthly=True) for d in ['2025-06-26','2025-07-31','2026-01-27']]==[30,35,30]
