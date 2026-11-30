"""Testy logiki silnika (bez GUI i bez internetu). Uruchom: python -m unittest discover tests"""
import datetime
import os
import sys
import tempfile
import threading
import types
import unittest

os.environ["APPDATA"] = tempfile.mkdtemp()  # nie zasmiecaj prawdziwego folderu programu
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    import tkinter  # noqa: F401
except ImportError:  # srodowisko bez Tk (np. CI) - podstawiamy atrapy, silnik ich nie uzywa
    tk = types.ModuleType("tkinter")
    tk.Tk = object
    tk.messagebox = types.ModuleType("tkinter.messagebox")
    tk.simpledialog = types.ModuleType("tkinter.simpledialog")
    tk.ttk = types.ModuleType("tkinter.ttk")
    sys.modules.update({"tkinter": tk, "tkinter.messagebox": tk.messagebox,
                        "tkinter.simpledialog": tk.simpledialog, "tkinter.ttk": tk.ttk})

import trading212_autobot as bot  # noqa: E402


class FakeFeed:
    def __init__(self, clock):
        self.clock, self.q = clock, {}

    def set(self, sym, px, closes):
        self.q[sym] = dict(px=px, ccy="PLN", prev=px, chg=0.0, closes=closes, open=True, t=self.clock())

    def get(self, sym):
        q = self.q.get(sym)
        if q:
            q["t"] = self.clock()  # ceny zawsze swieze
        return q

    def fx(self, a, b):
        return 1.0

    def sma(self, sym, days=50):
        return None


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.now = [1_000_000.0]
        clock = lambda: self.now[0]
        self.feed = FakeFeed(clock)
        self.watch = {n: {"t": f"{n}_EQ", "y": n, "entry": False} for n in ("AAA", "BBB", "CCC")}
        self.S = {**bot.DEFAULT_SET, "capital": 300.0, "paper_mode": 1}
        bot.apply_auto(self.S, len(self.watch))
        self.st = {"reserve": 0.0, "day": "", "day_start": 0.0, "paused_day": "", "last_sell": {}, "last_buy": {}}
        self.events = []
        api = bot.PaperApi(self.feed, self.watch, self.st, start_cash=self.S["paper_cash"], ccy="PLN")
        self.api = api
        self.eng = bot.Engine(api, self.feed, self.S, self.watch, self.st, threading.Lock(),
                              lambda k, t: self.events.append(t), lambda: None, lambda k, d: None, clock)

    def dip_prices(self, px=99.2):
        for n in self.watch:
            self.feed.set(n, px, [100.0] * 18 + [99.0, px])

    def cycle(self, step=20):
        self.now[0] += step
        self.eng.cycle(datetime.datetime(2026, 11, 30, 16, 0))

    def test_auto_settings_from_capital(self):
        self.assertAlmostEqual(self.S["tranche"], 100.0)
        self.assertEqual(self.S["interval"], 15)
        self.assertEqual(self.S["take_profit"], 0.8)

    def test_capital_limit_and_fast_rebuy(self):
        self.dip_prices()
        for _ in range(3):
            self.cycle()
        self.assertEqual(len(self.api.pst["pos"]), 3)  # cala pula wchodzi w trzy transze
        self.cycle()
        self.assertEqual(len(self.api.pst["pos"]), 3)
        invested = sum(p["cost"] for p in self.api.pst["pos"].values())
        self.assertLessEqual(invested, 300.0 + 1e-6)  # nigdy ponad kapital

        # AAA rosnie o ok. 1% -> take profit
        self.feed.set("AAA", 100.3, [100.3] * 20)
        self.cycle()
        self.assertNotIn("AAA_EQ", self.api.pst["pos"])
        self.assertTrue(any("TAKE PROFIT" in e for e in self.events))

        # po krotkiej przerwie bot wraca na AAA BEZ czekania na spadek (cena plaska, filtr dipu pominiety)
        self.cycle(step=60)
        self.assertNotIn("AAA_EQ", self.api.pst["pos"])  # przerwa jeszcze trwa (~72 s)
        self.cycle(step=60)
        self.assertIn("AAA_EQ", self.api.pst["pos"])

    def test_stop_loss_not_rebought_without_dip(self):
        self.dip_prices()
        for _ in range(3):
            self.cycle()
        self.feed.set("BBB", 97.9, [97.9] * 20)  # ok. -1,3% -> stop loss
        self.cycle()
        self.assertNotIn("BBB_EQ", self.api.pst["pos"])
        self.cycle(step=200)
        self.assertNotIn("BBB_EQ", self.api.pst["pos"])  # po stopie nie ma szybkiego powrotu


if __name__ == "__main__":
    unittest.main()
