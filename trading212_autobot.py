"""Trading 212 AutoBot v10 - automatyczne pilnowanie i handel akcjami (konto LIVE lub TESTOWE).
Tylko biblioteka standardowa. Po wpisaniu kluczy dziala sam.

STRATEGIA (prosta, BEZ gwarancji zysku):
  - pilnuje obserwowanych akcji (domyslnie NVDA, AAPL, MSFT),
  - sprzedaje cala pozycje po zysku >= TAKE_PROFIT%+prowizja FX albo stracie <= -STOP_LOSS%,
  - dokupuje transze po spadku o DIP% od sredniej ceny, tylko gdy cena >= SMA50 (filtr trendu),
  - z kazdego zysku odklada RESERVE% do "skarbca" (licznik w programie; gotowka
    zostaje na koncie T212, ale bot jej nie uzywa),
  - zlecenia sklada tylko w oknie czasowym (domyslnie 08:00-23:59),
  - po dziennej stracie >= DAILY_LOSS_LIMIT% wstrzymuje kupowanie do jutra,
  - po spadku konta >= MAX_DRAWDOWN% od historycznego szczytu wstrzymuje kupowanie do odbicia,
  - kazda zamknieta transakcja trafia do transakcje.csv i do statystyk (win rate, zysk netto).
TRYB TESTOWY: symuluje konto na prawdziwych cenach na zywo, bez ryzykowania pieniedzy.
BACKTEST: sprawdza te sama logike na danych historycznych (wymaga internetu na Twoim komputerze).
Ceny na zywo: Yahoo Finance (nieoficjalne, moze miec opoznienie).
"""
import base64, copy, datetime, json, math, os, queue, threading, time
import tkinter as tk
import urllib.error, urllib.parse, urllib.request
from tkinter import messagebox, simpledialog, ttk

BASE = "https://live.trading212.com/api/v0"
APP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Trading212AutoBot")
os.makedirs(APP_DIR, exist_ok=True)
P = lambda n: os.path.join(APP_DIR, n)

MAX_WATCH = 6
DEFAULT_WATCH = {
    "NVIDIA": {"t": "NVDA_US_EQ", "y": "NVDA", "entry": False},
    "Apple": {"t": "AAPL_US_EQ", "y": "AAPL", "entry": False},
    "Microsoft": {"t": "MSFT_US_EQ", "y": "MSFT", "entry": False},
}
# Popularne, szeroko zdywersyfikowane ETF-y (nie oznacza to gwarancji zysku - to tylko
# znane, plynne fundusze indeksowe z dluga historia). Tickery T212 to najlepsze przyblizenie
# z mojej strony - PRZED pierwszym zakupem zweryfikuj je w T212 (nazwa instrumentu musi sie
# zgadzac), bo zly ticker moze oznaczac kupno czegos innego niz myslisz.
POPULAR_ETFS = {
    "Vanguard S&P 500 (VUAA, akum.)": {"t": "VUAAl_EQ", "y": "VUAA.L"},
    "Vanguard FTSE All-World (VWCE, akum.)": {"t": "VWCEd_EQ", "y": "VWCE.DE"},
    "iShares Core MSCI World (SWDA, akum.)": {"t": "SWDAl_EQ", "y": "SWDA.L"},
    "iShares Core S&P 500 (CSPX, akum.)": {"t": "CSPXl_EQ", "y": "CSPX.L"},
    "Invesco QQQ (Nasdaq-100, USA)": {"t": "QQQ_US_EQ", "y": "QQQ"},
    "iShares Core MSCI EM IMI (EIMI, akum.)": {"t": "EIMIl_EQ", "y": "EIMI.L"},
}
# Ostrożniejsze ustawienia startowe. Nadal nie gwarantują ochrony kapitału ani zysku.
DEFAULT_SET = dict(tranche=100.0, take_profit=8.0, stop_loss=4.0, dip=5.0, max_invested=60.0,
                   reserve=20.0, daily_loss_limit=2.0, interval=60, entry_dip_pct=0.0, win_start="08:00", win_end="23:59",
                   sell_offhours=0, cooldown_h=12.0, buy_cooldown_min=240.0, qty_decimals=4, account_ccy="PLN",
                   fx_fee_pct=0.3, max_drawdown=8.0, trend_filter=1, paper_mode=1,
                   paper_cash=1000.0, dd_cooldown_h=72.0, auto_entry=1,
                   capital=500.0, auto_tune=1, rebuy_window_min=30.0)

# Gotowe profile strategii. Wartości są punktami startowymi, nie prognozą wyników.
# Profile dotyczą wyłącznie akcji/ETF obsługiwanych przez obecny silnik.
STRATEGY_PROFILES = {
    "Zrównoważona": dict(tranche=100.0, take_profit=8.0, stop_loss=4.0, dip=5.0, max_invested=40.0,
                         reserve=20.0, daily_loss_limit=2.0, interval=60, cooldown_h=12.0,
                         buy_cooldown_min=240.0, max_drawdown=6.0, trend_filter=1),
    "Agresywna": dict(tranche=125.0, take_profit=5.0, stop_loss=3.0, dip=2.5, max_invested=60.0,
                      reserve=10.0, daily_loss_limit=2.0, interval=30, cooldown_h=3.0,
                      buy_cooldown_min=60.0, max_drawdown=7.0, trend_filter=0),
    "Pasywna": dict(tranche=50.0, take_profit=12.0, stop_loss=6.0, dip=7.0, max_invested=30.0,
                    reserve=25.0, daily_loss_limit=1.5, interval=300, cooldown_h=24.0,
                    buy_cooldown_min=720.0, max_drawdown=5.0, trend_filter=1),
    "Konserwatywna": dict(tranche=30.0, take_profit=6.0, stop_loss=2.5, dip=6.0, max_invested=20.0,
                          reserve=30.0, daily_loss_limit=1.0, interval=300, cooldown_h=48.0,
                          buy_cooldown_min=1440.0, max_drawdown=3.0, trend_filter=1),
    "Krótkoterminowa": dict(tranche=40.0, take_profit=2.5, stop_loss=1.5, dip=2.0, max_invested=25.0,
                            reserve=15.0, daily_loss_limit=1.0, interval=30, cooldown_h=1.0,
                            buy_cooldown_min=30.0, max_drawdown=3.0, trend_filter=1),
    "Szybki handel": dict(tranche=20.0, take_profit=0.8, stop_loss=1.2, dip=0.7, entry_dip_pct=0.6,
                          max_invested=20.0, reserve=10.0, daily_loss_limit=1.0, interval=30,
                          cooldown_h=0.08, buy_cooldown_min=5.0, max_drawdown=2.5, trend_filter=0),
}
PROFILE_DESCRIPTIONS = {
    "Zrównoważona": "Umiarkowane tempo i limity ryzyka. Dobry profil startowy do testów DEMO.",
    "Agresywna": "Większe transze i częstsze sygnały. Wyższa ekspozycja i możliwość szybszych strat.",
    "Pasywna": "Rzadsze sprawdzanie, mniejsze transze i dłuższe odstępy między zakupami.",
    "Konserwatywna": "Najmniejsze zaangażowanie i ciaśniejsze limity. Nadal możliwa jest utrata kapitału.",
    "Krótkoterminowa": "Krótsze cele i częstsza kontrola. To nie jest giełdowy scalping ani gwarancja szybkiego zysku.",
    "Szybki handel": "Czeka na spadek ok. 0,6% od lokalnego maksimum i próbę odbicia; sprzedaje po celu 0,8% lub stopie 1,2%. Częste transakcje zwiększają wpływ spreadu, opłat i poślizgu.",
}


# Tryb AUTO: uzytkownik ustawia tylko kapital do gry, reszta jest wyliczana. To punkt startowy, nie gwarancja zysku.
FAST_AUTO = dict(take_profit=0.8, stop_loss=1.2, dip=0.7, entry_dip_pct=0.6, reserve=10.0, interval=15,
                 cooldown_h=0.02, buy_cooldown_min=1.0, trend_filter=0, daily_loss_limit=3.0, max_drawdown=8.0,
                 max_invested=100.0, sell_offhours=0, rebuy_window_min=30.0, auto_entry=1, dd_cooldown_h=24.0)


def apply_auto(S, n_watch):
    """Wylicza ustawienia z kapitalu: transza = kapital / liczba obserwowanych instrumentow."""
    cap = max(1.0, float(S.get("capital", 0) or 0))
    S.update(FAST_AUTO)
    S["tranche"] = math.floor(cap / max(1, n_watch) * 100) / 100
    S["paper_cash"] = cap
    return S


def state_file(paper):
    """Osobny stan dla trybu papierowego i LIVE - zeby szczyt konta, skarbiec i statystyki sie nie mieszaly."""
    return "state_paper.json" if paper else "state_live.json"


def apply_withdrawal(st, amt):
    """Wyplata ze skarbca: obniza skarbiec, start dnia ORAZ szczyt konta (inaczej bot widzialby fikcyjne obsuniecie)."""
    st["reserve"] = max(0.0, st.get("reserve", 0.0) - amt)
    st["day_start"] = max(0.0, st.get("day_start", 0.0) - amt)
    if st.get("equity_peak"):
        st["equity_peak"] = max(0.0, st["equity_peak"] - amt)

BG, PANEL, PANEL2, FG, MUTED = "#08111b", "#111d29", "#192a38", "#edf5fb", "#91a4b5"
ACCENT, GREEN, RED, BORDER = "#20d6c2", "#35d68a", "#ff6474", "#263b4b"
GREEN_BG, RED_BG = "#103b35", "#421f2a"
HOVER = {ACCENT: "#4ee8d6", "#192a38": "#223a4c", RED: "#ff8896", GREEN: "#5fe5a4"}
UNHOVER = {v: k for k, v in HOVER.items()}


def jload(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def jsave(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def fmt(x, d=2):
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",")


def parse_hhmm(s, default):
    try:
        h, m = str(s).strip().split(":")
        h, m = int(h), int(m)
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except Exception:
        pass
    return default


# ======================= API TRADING 212 =======================
class Api:
    def __init__(self, key, secret):
        t = base64.b64encode(f"{key}:{secret}".encode()).decode()
        self.h = {"Authorization": f"Basic {t}", "Content-Type": "application/json"}

    def call(self, method, path, body=None):
        req = urllib.request.Request(BASE + path, method=method, headers=self.h,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read().decode()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            hint = {401: " (nieprawidlowy API Key lub Secret)", 403: " (klucz API nie ma uprawnien do tej funkcji)",
                    429: " (za duzo zapytan - odczekaj chwile)"}.get(e.code, "")
            raise RuntimeError(f"{path} -> HTTP {e.code}{hint}: {e.read().decode(errors='ignore')[:200]}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"Brak polaczenia: {e.reason}")

    def account(self):
        """(wartosc konta, wolna gotowka, waluta konta lub None)"""
        try:
            s = self.call("GET", "/equity/account/summary")
            return float(s.get("totalValue", 0)), float((s.get("cash") or {}).get("availableToTrade", 0)), s.get("currency")
        except RuntimeError as e:
            if "HTTP 401" in str(e) or "HTTP 403" in str(e):
                raise  # zly klucz/uprawnienia - zapasowy endpoint nic nie zmieni
            c = self.call("GET", "/equity/account/cash")
            return float(c.get("total", 0)), float(c.get("free", 0)), None

    def positions(self):
        """Pozycje w jednolitym formacie (ticker, quantity, averagePrice, currentPrice, ppl, currency).
        Obsluguje nowy format T212 (instrument.ticker, averagePricePaid, walletImpact) i stary (ticker, averagePrice, ppl)."""
        out = []
        for p in self.call("GET", "/equity/positions") or []:
            inst = p.get("instrument") or {}
            wi = p.get("walletImpact") or {}
            qty = p.get("quantity")
            avail = p.get("quantityAvailableForTrading")
            out.append({
                "ticker": p.get("ticker") or inst.get("ticker"),
                "quantity": qty,
                # do sprzedazy tylko akcje dostepne (bez tych w Pie)
                "sellQuantity": avail if avail is not None else qty,
                "averagePrice": p.get("averagePrice", p.get("averagePricePaid")),
                "currentPrice": p.get("currentPrice"),
                "ppl": p.get("ppl", wi.get("unrealizedProfitLoss")),
                "currency": inst.get("currency"),
            })
        return out

    def order(self, ticker, qty):  # qty < 0 = sprzedaz
        return self.call("POST", "/equity/orders/market", {"ticker": ticker, "quantity": qty})

    def instruments(self):
        return self.call("GET", "/equity/metadata/instruments")


# ======================= POWIADOMIENIA SMS (Twilio) =======================
NOTIFY_KEYWORDS = ("KUPNO:", "DOKUP:", "TAKE PROFIT", "STOP LOSS", "STOP CALKOWITY", "LIMIT DZIENNEJ", "BLAD")


def valid_phone(s):
    s = str(s).strip()
    return s.startswith("+") and s[1:].isdigit() and 8 <= len(s) - 1 <= 15


class Notifier:
    """Wysyla SMS przez Twilio w osobnym watku (nie blokuje bota). Limit: 10 SMS/godz., ta sama wiadomosc max co 10 min.
    SID i token Twilio trzymane tylko w pamieci (nie trafiaja do config.json)."""
    def __init__(self, log):
        self.cfg, self.log = {}, log
        self.q, self.sent, self.last = queue.Queue(), [], {}
        threading.Thread(target=self._run, daemon=True).start()

    def configured(self):
        c = self.cfg
        return bool(c.get("enabled") and c.get("sid") and c.get("token") and c.get("from_") and valid_phone(c.get("to", "")))

    def push(self, text):
        if not self.configured():
            return
        now, key = time.time(), text[:25]
        self.sent = [t for t in self.sent if now - t < 3600]
        if len(self.sent) >= 10 or now - self.last.get(key, 0) < 600:
            return
        self.sent.append(now)
        self.last[key] = now
        self.q.put(text)

    def send_now(self, text):
        c = self.cfg
        url = f"https://api.twilio.com/2010-04-01/Accounts/{c['sid']}/Messages.json"
        data = urllib.parse.urlencode({"To": c["to"], "From": c["from_"], "Body": text[:300]}).encode()
        auth = base64.b64encode(f"{c['sid']}:{c['token']}".encode()).decode()
        req = urllib.request.Request(url, data=data, method="POST", headers={"Authorization": f"Basic {auth}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Twilio HTTP {e.code}: {e.read().decode(errors='ignore')[:150]}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"brak polaczenia: {e.reason}")

    def _run(self):
        while True:
            text = self.q.get()
            try:
                self.send_now(text)
            except Exception as e:
                self.log(f"SMS: nie wyslano ({e})")  # celowo bez slowa kluczowego, zeby nie wywolac petli


# ======================= KONTO PAPIEROWE (symulacja, bez prawdziwych zlecen) =======================
class PaperApi:
    """Udaje Api: ceny bierze z Feed (prawdziwe, na zywo), ale pieniadze i pozycje sa wirtualne.
    Jak w T212: averagePrice/currentPrice w walucie instrumentu, ppl w walucie konta.
    Symuluje oplate za przewalutowanie (fee_pct na kazdej stronie transakcji w innej walucie)."""
    def __init__(self, feed, watch, state, start_cash=1000.0, ccy="PLN", fee_pct=0.15):
        self.feed, self.watch, self.ccy, self.fee = feed, watch, ccy, fee_pct / 100
        state.setdefault("paper2", {"cash": start_cash, "pos": {}})
        self.pst = state["paper2"]

    def _quote(self, ticker):
        """(cena w walucie instrumentu, waluta instrumentu, kurs na walute konta) albo None."""
        for w in self.watch.values():
            if w["t"] == ticker:
                q = self.feed.get(w["y"])
                if q and q["px"] > 0:
                    rate = self.feed.fx(q["ccy"], self.ccy)
                    if rate:
                        return q["px"], q["ccy"], rate
        return None

    def account(self):
        val = self.pst["cash"]
        for t, p in self.pst["pos"].items():
            q = self._quote(t)
            val += p["qty"] * q[0] * q[2] if q else p["cost"]
        return val, self.pst["cash"], self.ccy

    def positions(self):
        out = []
        for t, p in self.pst["pos"].items():
            q = self._quote(t)
            cur, val = (q[0], p["qty"] * q[0] * q[2]) if q else (p["avg"], p["cost"])
            out.append({"ticker": t, "quantity": p["qty"], "averagePrice": p["avg"], "currentPrice": cur, "ppl": val - p["cost"]})
        return out

    def order(self, ticker, qty):
        q = self._quote(ticker)
        if q is None:
            raise RuntimeError(f"PAPER: brak ceny lub kursu dla {ticker}")
        px, ccy, rate = q
        fee = self.fee if ccy != self.ccy else 0.0
        if qty > 0:
            cost = qty * px * rate * (1 + fee)
            if cost > self.pst["cash"] + 1e-9:
                raise RuntimeError(f"PAPER: za malo wirtualnej gotowki (potrzeba {cost:.2f}, jest {self.pst['cash']:.2f})")
            p = self.pst["pos"].setdefault(ticker, {"qty": 0.0, "avg": px, "cost": 0.0})
            p["avg"] = (p["avg"] * p["qty"] + px * qty) / (p["qty"] + qty)
            p["qty"] += qty
            p["cost"] += cost
            self.pst["cash"] -= cost
        else:
            p = self.pst["pos"].get(ticker)
            if not p or -qty > p["qty"] + 1e-9:
                raise RuntimeError("PAPER: sprzedaż przekracza posiadaną ilość")
            frac = min(1.0, -qty / p["qty"])
            self.pst["cash"] += -qty * px * rate * (1 - fee)
            p["cost"] -= p["cost"] * frac
            p["qty"] += qty  # qty ujemne
            if p["qty"] <= 1e-9:
                del self.pst["pos"][ticker]
        return {"status": "PAPER_OK"}


# ======================= CENY NA ZYWO (Yahoo) =======================
class Feed:
    def __init__(self):
        self.q, self.fxc, self.lock = {}, {}, threading.Lock()

    @staticmethod
    def _get(sym, rng="1d", interval="1m"):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval={interval}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())["chart"]["result"][0]

    def quote(self, sym):
        res = self._get(sym)
        m = res["meta"]
        px, ccy = float(m["regularMarketPrice"]), m.get("currency", "USD")
        closes = [c for c in ((res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []) if c is not None][-60:]
        if ccy == "GBp":
            px, closes, ccy = px / 100, [c / 100 for c in closes], "GBP"
        prev = float(m.get("chartPreviousClose") or m.get("previousClose") or px)
        reg = (m.get("currentTradingPeriod") or {}).get("regular") or {}
        now = time.time()
        d = dict(px=px, ccy=ccy, prev=prev, chg=(px / prev - 1) * 100 if prev else 0.0, closes=closes,
                 open=bool(reg) and reg.get("start", 0) <= now <= reg.get("end", 0), t=now)
        with self.lock:
            self.q[sym] = d
        return d

    def get(self, sym):
        with self.lock:
            return self.q.get(sym)

    def sma(self, sym, days=50):
        """Srednia krocząca z dziennych zamkniec (do filtra trendu); None gdy brak danych."""
        c = self._dcache.get(sym) if hasattr(self, "_dcache") else None
        if not c or time.time() - c[1] > 6 * 3600:
            try:
                res = self._get(sym, f"{days + 10}d", "1d")
                closes = [x for x in (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or [] if x is not None]
                if not hasattr(self, "_dcache"):
                    self._dcache = {}
                self._dcache[sym] = (closes, time.time())
                c = self._dcache[sym]
            except Exception:
                return None
        closes = c[0]
        return sum(closes[-days:]) / days if len(closes) >= days else None

    def daily_closes(self, sym, days=400):
        """Dzienne zamkniecia do backtestu. Wymaga internetu (dziala na komputerze uzytkownika)."""
        res = self._get(sym, f"{days}d", "1d")
        ts = res.get("timestamp") or []
        closes = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
        return [(datetime.date.fromtimestamp(t), c) for t, c in zip(ts, closes) if c is not None]

    def fx(self, frm, to):
        if frm == to:
            return 1.0
        key = frm + to
        c = self.fxc.get(key)
        if c and time.time() - c[1] < 300:
            return c[0]
        try:
            rate = float(self._get(f"{frm}{to}=X", "1d", "5m")["meta"]["regularMarketPrice"])
            self.fxc[key] = (rate, time.time())
            return rate
        except Exception:
            return c[0] if c else None  # stary kurs lepszy niz brak


# ======================= SILNIK (bez GUI) =======================
class Engine:
    def __init__(self, api, feed, S, watch, st, lock, emit, save, ui, clock=time.time):
        self.api, self.feed, self.S, self.watch, self.st = api, feed, S, watch, st
        self.lock, self.emit, self.save, self.ui, self.clock = lock, emit, save, ui, clock
        self.warned, self.last_err = set(), None

    # --- pomocnicze ---
    def warn_once(self, key, msg):
        if key not in self.warned:
            self.warned.add(key)
            self.emit("event", "UWAGA: " + msg)

    def in_window(self, now):
        m = now.hour * 60 + now.minute
        a, b = parse_hhmm(self.S["win_start"], 480), parse_hhmm(self.S["win_end"], 1439)
        return a <= m <= b

    def market_open(self, now):
        fresh = [q for q in (self.feed.get(w["y"]) for w in list(self.watch.values())) if q and self.clock() - q["t"] < 180]
        if fresh:
            return any(q["open"] for q in fresh)
        return now.weekday() < 5 and 15 * 60 + 30 <= now.hour * 60 + now.minute < 22 * 60  # zapasowo

    def ccy_of(self, ticker, acc):
        for w in self.watch.values():
            if w["t"] == ticker:
                q = self.feed.get(w["y"])
                if q:
                    return q["ccy"]
        return "USD" if ticker.endswith("_US_EQ") else acc

    def qty_for(self, price_acc):
        d = int(self.S["qty_decimals"])
        return math.floor(self.S["tranche"] / price_acc * 10 ** d) / 10 ** d

    def ok_cd(self, key, ticker, seconds):
        return self.clock() - self.st.get(key, {}).get(ticker, 0) >= seconds

    def mark(self, key, ticker):
        with self.lock:
            self.st.setdefault(key, {})[ticker] = self.clock()
            self.save()

    def error(self, msg):
        if msg != self.last_err:
            self.last_err = msg
            self.emit("event", "BLAD: " + msg)

    def ok(self):
        if self.last_err:
            self.last_err = None
            self.emit("event", "Polaczenie przywrocone.")

    def trend_ok(self, y):
        """True = kupowanie zgodne z trendem, False = ponizej sredniej 50-dniowej, None = brak danych (nie blokuje)."""
        q = self.feed.get(y)
        if not q or q["px"] <= 0 or self.clock() - q["t"] > 180:
            self.warn_once("stale" + y, f"brak swiezej ceny {y} (starsza niz 3 min) - zakupy wstrzymane do czasu odswiezenia")
            return False
        if not self.S.get("trend_filter"):
            return True
        sma = self.feed.sma(y)
        if sma is None:
            self.warn_once("trend" + y, f"brak kompletnych danych SMA50 dla {y} - zakup zablokowany do czasu uzyskania danych")
            return False
        return q["px"] >= sma

    def record_trade(self, t, name, qty, avg, cur, profit, ccy, why):
        row = [datetime.datetime.now().isoformat(timespec="seconds"), t, name, f"{qty}", f"{avg:.4f}", f"{cur:.4f}", f"{profit:.2f}", ccy, why]
        try:
            fname = "transakcje_paper.csv" if self.S.get("paper_mode") else "transakcje.csv"
            new = not os.path.exists(P(fname))
            with open(P(fname), "a", encoding="utf-8", newline="") as f:
                if new:
                    f.write("data;ticker;nazwa;ilosc;srednia;cena_sprzedazy;zysk;waluta;powod\n")
                f.write(";".join(row) + "\n")
        except Exception:
            pass
        with self.lock:
            s = self.st.setdefault("stats", {"n": 0, "wins": 0, "gross_win": 0.0, "gross_loss": 0.0})
            s["n"] += 1
            if profit >= 0:
                s["wins"] += 1
                s["gross_win"] += profit
            else:
                s["gross_loss"] += -profit
            self.save()

    # --- jeden cykl ---
    def cycle(self, now=None):
        now, S = now or datetime.datetime.now(), self.S
        total, free, ccy = self.api.account()
        ccy = ccy or S.get("account_ccy", "PLN")
        today = str(now.date())
        with self.lock:
            if self.st.get("day") != today:
                self.st.update(day=today, day_start=total, paused_day="")
                self.emit("event", f"Nowy dzien. Start: {fmt(total)} {ccy}")
                self.save()
            if total > self.st.get("equity_peak", 0):
                self.st["equity_peak"] = total
                self.save()
            reserve, day_start, peak = self.st["reserve"], self.st["day_start"], self.st.get("equity_peak", total)
        day_pl = total - day_start
        drawdown = (peak - total) / peak * 100 if peak > 0 else 0.0
        raw = self.api.positions()
        self.ok()

        held = {}
        for p in raw:
            try:
                t, q = p["ticker"], float(p["quantity"])
                avg, cur = float(p["averagePrice"]), float(p["currentPrice"])
            except (KeyError, TypeError, ValueError):
                self.warn_once("badpos" + str(p.get("ticker")), f"pominieto pozycje z niepelnymi danymi: {p.get('ticker')}")
                continue
            if q <= 0 or avg <= 0:
                continue
            rate = self.feed.fx(p.get("currency") or self.ccy_of(t, ccy), ccy)
            if rate is None:
                self.warn_once("nofx" + t, f"brak kursu walut dla {t} - pomijam")
                continue
            ppl = p.get("ppl")
            try:
                sq = float(p.get("sellQuantity", q))
            except (TypeError, ValueError):
                sq = q
            held[t] = dict(t=t, q=q, sq=min(sq, q), avg=avg, cur=cur, rate=rate, chg=(cur / avg - 1) * 100,
                           profit=float(ppl) if ppl is not None else (cur - avg) * q * rate)
        if raw and not held:
            self.warn_once("noread", "Trading 212 zwrocil pozycje, ale bot nie umie ich odczytac - zakupy wstrzymane (sprawdz wersje programu).")
        self.ui("acct", dict(total=total, free=free, day=day_pl, reserve=reserve, ccy=ccy))
        self.ui("positions", list(held.values()))

        window, mopen = self.in_window(now), self.market_open(now)
        cap = float(S.get("capital") or 0)
        mine_t = {w["t"] for w in self.watch.values()}
        stt = self.st.get("stats") or {}
        bot_pnl = (stt.get("gross_win", 0.0) - stt.get("gross_loss", 0.0)) + sum(
            p["profit"] for t, p in held.items() if t in mine_t)
        if cap > 0:  # limity strat liczone od wyniku BOTA i jego kapitalu, nie od calego konta
            with self.lock:
                if self.st.get("bot_day") != today:
                    self.st["bot_day"], self.st["bot_day_start"] = today, bot_pnl
                self.st["bot_peak"] = max(self.st.get("bot_peak", bot_pnl), bot_pnl)
                bot_day_start, bot_peak = self.st["bot_day_start"], self.st["bot_peak"]
                self.save()
            daily_paused = bot_pnl - bot_day_start <= -cap * S["daily_loss_limit"] / 100
            drawdown = (bot_peak - bot_pnl) / cap * 100
        else:
            daily_paused = day_start > 0 and day_pl / day_start * 100 <= -S["daily_loss_limit"]
        if daily_paused and self.st.get("paused_day") != today:
            with self.lock:
                self.st["paused_day"] = today
                self.save()
            self.emit("event", f"LIMIT DZIENNEJ STRATY ({S['daily_loss_limit']}%) - kupowanie wstrzymane do jutra.")
        dd_paused = drawdown >= S["max_drawdown"]
        if dd_paused:
            self.warn_once("dd" + today, f"STOP CALKOWITY: spadek {drawdown:.1f}% od szczytu wyniku - kupowanie wstrzymane.")
            with self.lock:
                since = self.st.setdefault("dd_since", self.clock())
            # Bez pozycji konto samo nie odbije - po przerwie ustawiamy nowy szczyt, inaczej bot stoi na zawsze.
            if not held and self.clock() - since >= S["dd_cooldown_h"] * 3600:
                with self.lock:
                    self.st["equity_peak"] = total
                    self.st["bot_peak"] = bot_pnl
                    self.st.pop("dd_since", None)
                    self.save()
                self.emit("event", f"Stop calkowity zdjety po {S['dd_cooldown_h']:.0f} h bez pozycji - nowy szczyt konta {fmt(total)} {ccy}.")
                dd_paused, drawdown = False, 0.0
        elif "dd_since" in self.st:
            with self.lock:
                self.st.pop("dd_since", None)

        action = self.act(held, total, free, reserve, ccy, window, mopen, daily_paused, dd_paused)
        self.emit("status", self.summary(action, total, day_pl, reserve, ccy, mopen, window, drawdown))

    def act(self, held, total, free, reserve, ccy, window, mopen, daily_paused, dd_paused):
        S = self.S
        mine = {w["t"]: n for n, w in self.watch.items()}
        # 1) sprzedaz (stop loss / drawdown dzialaja zawsze - tylko kupowanie bywa wstrzymane)
        for t, p in held.items():
            if t not in mine:
                continue
            cross_ccy = self.ccy_of(t, ccy) != ccy
            eff_tp = S["take_profit"] + (S["fx_fee_pct"] if cross_ccy else 0.0)  # prog z zapasem na przewalutowanie
            if not (p["chg"] >= eff_tp or p["chg"] <= -S["stop_loss"]):
                continue
            why = "TAKE PROFIT" if p["chg"] > 0 else "STOP LOSS"
            if not window:
                return f"sygnal {why} {mine[t]}, ale poza oknem zlecen"
            if not mopen and not S["sell_offhours"]:
                return f"sygnal {why} {mine[t]}, czekam na sesje"
            if p.get("sq", p["q"]) <= 0:
                self.warn_once("pie" + t, f"{mine[t]}: akcje sa w Pie - bot nie moze ich sprzedac")
                continue
            r = self.api.order(t, -p.get("sq", p["q"]))
            if p["profit"] > 0:
                add = p["profit"] * S["reserve"] / 100
                with self.lock:
                    self.st["reserve"] += add
                self.emit("event", f"Do skarbca odlozono {fmt(add)} {ccy}")
            self.mark("last_sell", t)
            with self.lock:
                self.st.setdefault("last_sell_why", {})[t] = why
                self.save()
            self.record_trade(t, mine[t], p["q"], p["avg"], p["cur"], p["profit"], ccy, why)
            q_txt = "" if mopen else " (zlecenie w kolejce do otwarcia sesji)"
            self.emit("event", f"{why}: sprzedaz {p.get('sq', p['q'])} x {t} ({p['chg']:+.2f}%, ~{p['profit']:+.2f} {ccy}). status={r.get('status')}{q_txt}")
            return f"{why}: sprzedano {mine[t]}"
        # 2) zakup
        if dd_paused:
            return "STOP CALKOWITY (zbyt duza strata od szczytu konta)"
        if daily_paused:
            return "kupowanie wstrzymane (limit dziennej straty)"
        if not window:
            return "poza oknem zlecen"
        if not mopen:
            return "czekam na otwarcie sesji"
        if "noread" in self.warned and not held:
            return "nie moge odczytac pozycji - zakupy wstrzymane"
        usable = free - reserve
        if usable < S["tranche"]:
            return "za malo wolnej gotowki"
        cap, room = float(S.get("capital") or 0), float("inf")
        if cap > 0:  # bot gra tylko zadeklarowana pula
            room = cap - sum(p["cur"] * p["q"] * p["rate"] for t, p in held.items() if t in mine)
            if room < S["tranche"] * 0.98:
                return "cala pula kapitalu jest w grze"
        elif total > 0 and ((total - free) + S["tranche"]) / total * 100 > S["max_invested"]:
            return "limit zainwestowania konta"
        for name, w in self.watch.items():
            t, p = w["t"], held.get(w["t"])
            if not self.ok_cd("last_sell", t, S["cooldown_h"] * 3600):
                continue
            if not self.trend_ok(w["y"]):
                continue
            if p:
                if p["chg"] > -S["dip"] or not self.ok_cd("last_buy", t, S["buy_cooldown_min"] * 60):
                    continue
                price_acc, kind = p["cur"] * p["rate"], "DOKUP"
            elif S.get("auto_entry"):  # jawny przelacznik automatycznego otwierania pozycji (DEMO i LIVE)
                q = self.feed.get(w["y"])
                rate = self.feed.fx(q["ccy"], ccy) if q else None
                if not q or rate is None or q["px"] <= 0:
                    continue
                # Opcjonalny filtr szybkiego wejscia: lokalny spadek od maksimum + pierwsza oznaka odbicia.
                entry_dip = float(S.get("entry_dip_pct", 0.0) or 0.0)
                # Szybki ponowny zakup: po TAKE PROFIT nie czekamy na spadek, tylko po krotkiej przerwie wchodzimy znowu.
                fast_rebuy = (self.st.get("last_sell_why", {}).get(t) == "TAKE PROFIT" and
                              self.clock() - self.st.get("last_sell", {}).get(t, 0) <= S.get("rebuy_window_min", 0) * 60)
                if entry_dip > 0 and not fast_rebuy:
                    closes = [float(x) for x in (q.get("closes") or []) if x is not None]
                    if len(closes) < 3:
                        continue  # brak wystarczajacych danych - nie zgaduj wejscia
                    local_high = max(closes[-20:])
                    previous = closes[-2]
                    dipped = q["px"] <= local_high * (1.0 - entry_dip / 100.0)
                    bounce = q["px"] > previous
                    if not (dipped and bounce):
                        continue
                if not self.ok_cd("last_buy", t, S["buy_cooldown_min"] * 60):
                    continue  # zabezpieczenie: nie kupuj tej samej spolki drugi raz zaraz po zakupie
                price_acc, kind = q["px"] * rate, "KUPNO PO SPADKU"
            else:
                continue
            qty = self.qty_for(price_acc)
            cost = qty * price_acc
            if qty <= 0 or cost > usable or cost > room * 1.02:
                self.warn_once("small" + t, f"kwota {S['tranche']} {ccy} za mala/duza na zakup {name} (cena {fmt(price_acc)} {ccy})")
                continue
            r = self.api.order(t, qty)
            self.mark("last_buy", t)
            self.emit("event", f"{kind}: {qty} x {t} (~{fmt(cost)} {ccy}). status={r.get('status')}")
            return f"{kind}: kupiono {name}"
        return "czekam, brak sygnalu"

    def summary(self, action, total, day_pl, reserve, ccy, mopen, window, drawdown=0.0):
        parts = ["Sesja USA otwarta" if mopen else "Sesja USA zamknieta"]
        for n, w in self.watch.items():
            q = self.feed.get(w["y"])
            parts.append(f"{w['y']} {fmt(q['px'])} ({q['chg']:+.1f}%)" if q else f"{w['y']} --")
        parts += [f"Konto {fmt(total)} {ccy}", f"Dzis {day_pl:+.2f}", f"Skarbiec {fmt(reserve)}", f"Obsuniecie {drawdown:.1f}%", action]
        return " | ".join(parts)


def run_backtest(watch, S, feed, days=365):
    """Uproszczony backtest na dziennych zamknieciach (bez prowizji FX, bez dziennego/globalnego stopa -
    sprawdza tylko logike kupna/sprzedazy/trendu). Wymaga internetu (dziala na komputerze uzytkownika)."""
    start_cash = S["tranche"] * len(watch) * 2
    cash, pos, trades, last_sell = start_cash, {}, [], {}
    series, sma_map = {}, {}
    for name, w in watch.items():
        data = feed.daily_closes(w["y"], days)
        if len(data) < 10:
            raise RuntimeError(f"Za malo danych historycznych dla {w['y']}")
        data.sort()
        series[w["t"]] = dict(data)
        closes = [c for _, c in data]
        dates = [d for d, _ in data]
        sma_map[w["t"]] = {dates[i]: sum(closes[i - 49:i + 1]) / 50 for i in range(49, len(closes))}
    mine = {w["t"]: n for n, w in watch.items()}
    all_dates = sorted(set(d for s in series.values() for d in s))
    equity_curve = []
    for d in all_dates:
        for t, name in mine.items():
            px = series[t].get(d)
            if px is None:
                continue
            p = pos.get(t)
            if p:
                chg = (px / p["avg"] - 1) * 100
                if chg >= S["take_profit"] or chg <= -S["stop_loss"]:
                    profit = (px - p["avg"]) * p["qty"]
                    cash += p["qty"] * px
                    trades.append((d, t, chg, profit))
                    last_sell[t] = d
                    del pos[t]
                    continue
            cd_ok = t not in last_sell or (d - last_sell[t]).days >= S["cooldown_h"] / 24
            tr_ok = (not S["trend_filter"]) or sma_map[t].get(d) is None or px >= sma_map[t][d]
            if not (cd_ok and tr_ok):
                continue
            if p:
                chg = (px / p["avg"] - 1) * 100
                if chg <= -S["dip"]:
                    qty = S["tranche"] / px
                    cost = qty * px
                    if cost <= cash:
                        p["avg"] = (p["avg"] * p["qty"] + px * qty) / (p["qty"] + qty)
                        p["qty"] += qty
                        cash -= cost
            else:
                qty = S["tranche"] / px
                cost = qty * px
                if cost <= cash:
                    pos[t] = {"qty": qty, "avg": px}
                    cash -= cost
        equity = cash + sum(pos[t]["qty"] * series[t].get(d, pos[t]["avg"]) for t in pos)
        equity_curve.append((d, equity))
    final = equity_curve[-1][1] if equity_curve else start_cash
    peak, maxdd = start_cash, 0.0
    for _, e in equity_curve:
        peak = max(peak, e)
        maxdd = max(maxdd, (peak - e) / peak * 100 if peak > 0 else 0)
    wins = sum(1 for tr in trades if tr[3] > 0)
    n = len(trades)
    return dict(start=start_cash, final=final, ret_pct=(final / start_cash - 1) * 100 if start_cash else 0,
               max_dd=maxdd, trades=n, win_rate=(wins / n * 100 if n else 0), days=len(all_dates))


# ======================= OKNO =======================
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Trading 212 AutoBot v10 • Smart Trading Terminal")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        # Większy, proporcjonalny pulpit; ograniczenie do dostępnego ekranu.
        width, height = min(1180, max(760, sw - 40)), min(820, max(560, sh - 80))
        self.geometry(f"{width}x{height}+10+10")
        # Nie wymuszaj rozmiaru większego niż ekran; na mniejszych ekranach
        # elementy pozostają dostępne bez wychodzenia poza okno.
        self.minsize(min(760, sw - 20), min(560, sh - 40))
        self.configure(bg=BG)
        self.cfg = jload(P("config.json"), {})
        # Migracja: usuń jawnie zapisane klucze ze starszej wersji konfiguracji.
        if "key" in self.cfg or "secret" in self.cfg:
            self.cfg.pop("key", None)
            self.cfg.pop("secret", None)
            jsave(P("config.json"), self.cfg)
        self.S = {**DEFAULT_SET, **self.cfg.get("settings", {})}
        # Każde uruchomienie zaczyna w PAPER, nawet jeśli stary config zawierał paper_mode=0.
        self.S["paper_mode"] = 1
        self.notifier = Notifier(lambda t: self.q.put(("event", t)))
        self.notifier.cfg.update(self.cfg.get("notify", {}))
        self.watch = self.cfg.get("watch") or copy.deepcopy(DEFAULT_WATCH)
        if self.S.get("auto_tune"):
            apply_auto(self.S, len(self.watch))
        self.st = {}
        self.load_state(True)  # program zawsze startuje w trybie papierowym
        self.lock, self.q, self.feed = threading.Lock(), queue.Queue(), Feed()
        self.api, self.engine, self.running = None, None, False
        self.stop_ev, self.next_check, self.last_price_t, self.err_price = threading.Event(), 0, 0, None
        self.tiles, self.pos_pct, self.prev_px, self.pulse = {}, {}, {}, False
        self._style()
        self._build()
        self.rebuild_tiles()
        self.emit_local("event", "Program uruchomiony.")
        threading.Thread(target=self.price_loop, daemon=True).start()
        self.after(150, self.pump)
        self.after(1000, self.tick)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        # Nigdy nie uruchamiaj automatycznie handlu po otwarciu aplikacji.
        # Klucze API są wpisywane tylko na czas sesji i nie są zapisywane w config.json.

    def load_state(self, paper):
        """Wczytuje stan wlasciwy dla trybu (ten sam obiekt self.st, bo trzymaja go Engine i PaperApi)."""
        self.st.clear()
        self.st.update({"reserve": 0.0, "day": "", "day_start": 0.0, "paused_day": "", "last_sell": {}, "last_buy": {}})
        self.state_path = P(state_file(paper))
        data = jload(self.state_path, None)
        if data is None and not paper:  # migracja ze starszych wersji (jeden wspolny state.json)
            data = jload(P("state.json"), {})
            for k in ("paper", "paper2", "equity_peak"):
                data.pop(k, None)
        self.st.update(data or {})

    # ---------- styl ----------
    def _style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure("Treeview", background="#101820", fieldbackground="#101820",
                    foreground=FG, borderwidth=0, rowheight=30,
                    font=("Segoe UI", 10), relief="flat")
        s.configure("Treeview.Heading", background="#1b2935", foreground="#9fb4c5",
                    borderwidth=0, padding=(9, 8), font=("Segoe UI", 9, "bold"))
        s.map("Treeview", background=[("selected", "#174b50")],
              foreground=[("selected", "#ffffff")])
        s.configure("TNotebook", background=BG, borderwidth=0)
        s.configure("TNotebook.Tab", background="#18232d", foreground=FG,
                    padding=(14, 8), font=("Segoe UI", 10, "bold"))
        s.map("TNotebook.Tab", background=[("selected", "#087f78")],
              foreground=[("selected", "#ffffff")])
        s.configure("TCombobox", fieldbackground="#101820", background="#1b2935",
                    foreground=FG, arrowcolor=ACCENT, padding=6)

    def lbl(self, parent, text="", fg=FG, bg=PANEL, size=10, bold=False, **kw):
        return tk.Label(parent, text=text, fg=fg, bg=bg, font=("Segoe UI", size, "bold" if bold else "normal"), **kw)

    def btn(self, parent, text, cmd, bg=PANEL2, fg=FG, bold=False):
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg,
                      activebackground="#245064", activeforeground="#ffffff",
                      relief="flat", bd=0, padx=13, pady=8, cursor="hand2",
                      font=("Segoe UI", 9, "bold" if bold else "normal"),
                      highlightthickness=1, highlightbackground=BORDER,
                      highlightcolor=ACCENT)
        b.bind("<Enter>", lambda e: b.config(bg=HOVER.get(b.cget("bg"), b.cget("bg"))) if b["state"] == "normal" else None)
        b.bind("<Leave>", lambda e: b.config(bg=UNHOVER.get(b.cget("bg"), b.cget("bg"))) if b["state"] == "normal" else None)
        return b

    def panel(self, parent, **kw):
        return tk.Frame(parent, bg=PANEL, highlightbackground=BORDER, highlightthickness=1, **kw)

    # ---------- budowa ----------
    def _build(self):
        px = {"padx": 14}
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", pady=(7, 3), **px)
        tk.Label(top, text="◆", fg=ACCENT, bg=BG, font=("Segoe UI", 22, "bold")).pack(side="left", padx=(0, 8))
        tk.Label(top, text="TRADING 212", fg=FG, bg=BG, font=("Segoe UI", 17, "bold")).pack(side="left")
        tk.Label(top, text="  AUTOBOT", fg=ACCENT, bg=BG, font=("Segoe UI", 17, "bold")).pack(side="left")
        tk.Label(top, text="  SMART TRADING TERMINAL", fg=MUTED, bg=BG,
                 font=("Segoe UI", 9, "bold")).pack(side="left", padx=(12, 0), pady=(6, 0))
        live = tk.Frame(top, bg=PANEL2, padx=8, pady=3)
        live.pack(side="right")
        self.mode_badge = tk.Label(top, text=" DEMO ", fg="#000", bg=ACCENT, font=("Segoe UI", 10, "bold"), padx=8, pady=4)
        self.mode_badge.pack(side="right", padx=(0, 10))
        self.state_lbl = tk.Label(top, text=" ○ ZATRZYMANY ", fg=MUTED, bg=PANEL2, font=("Segoe UI", 10, "bold"), padx=8, pady=4)
        self.state_lbl.pack(side="right", padx=(0, 10))
        self.dot = tk.Label(live, text="●", fg=GREEN, bg=PANEL2, font=("Segoe UI", 12))
        self.dot.pack(side="left")
        self.live_lbl = tk.Label(live, text=" CENY • czekam na dane", fg=FG, bg=PANEL2, font=("Segoe UI", 10))
        self.live_lbl.pack(side="left")
        self.market_lbl = tk.Label(self, text="", fg=MUTED, bg=BG, font=("Segoe UI", 10), anchor="w")
        self.market_lbl.pack(fill="x", **px)

        self.keybox = self.panel(self)
        self.keybox.pack(fill="x", pady=(3, 0), **px)
        inner = tk.Frame(self.keybox, bg=PANEL)
        inner.pack(fill="x", padx=10, pady=6)
        self.lbl(inner, "API Key", MUTED, size=9).grid(row=0, column=0, sticky="w")
        self.lbl(inner, "API Secret", MUTED, size=9).grid(row=0, column=1, sticky="w", padx=(10, 0))
        ek = dict(bg="#0f0f12", fg=FG, insertbackground=FG, relief="flat", show="•", font=("Consolas", 10))
        self.key, self.secret = tk.Entry(inner, **ek), tk.Entry(inner, **ek)
        self.key.grid(row=1, column=0, sticky="we", ipady=3)
        self.secret.grid(row=1, column=1, sticky="we", padx=(10, 0), ipady=3)
        # Celowo nie wczytujemy kluczy z pliku konfiguracyjnego.
        self.wallet_key = None
        self.connect_btn = self.btn(inner, "ODCZYTAJ PORTFEL", self.connect_wallet, PANEL2, FG, True)
        self.connect_btn.grid(row=1, column=2, padx=(10, 0))
        self.main_btn = self.btn(inner, "URUCHOM BOTA", self.toggle, ACCENT, "#000", True)
        self.main_btn.grid(row=1, column=3, padx=(10, 0))
        for e in (self.key, self.secret):
            e.bind("<Return>", lambda ev: self.connect_wallet())
        self.paper_var = tk.BooleanVar(value=bool(self.S.get("paper_mode")))
        modes = tk.Frame(inner, bg=PANEL)
        modes.grid(row=2, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.lbl(modes, "TRYB", MUTED, size=9).pack(side="left", padx=(0, 8))
        self.demo_btn = self.btn(modes, "DEMO  (symulacja, bez ryzyka)", lambda: self.set_mode(True), ACCENT, "#000", True)
        self.demo_btn.pack(side="left")
        self.live_btn = self.btn(modes, "LIVE  (prawdziwe pieniądze)", lambda: self.set_mode(False), PANEL2, FG, False)
        self.live_btn.pack(side="left", padx=6)
        self.reset_btn = self.btn(modes, "↺ Resetuj konto DEMO", self.reset_demo)
        self.reset_btn.pack(side="left", padx=(14, 0))
        self.credentials_visible = False
        self.show_keys_btn = self.btn(modes, "Pokaż API", self.toggle_api_visibility, PANEL2, FG)
        self.show_keys_btn.pack(side="left", padx=(8, 0))
        self.wallet_lbl = self.lbl(inner, "Portfel: wpisz API Key i Secret, potem kliknij „Odczytaj portfel”.", MUTED, size=9, anchor="w")
        self.wallet_lbl.grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))
        inner.columnconfigure((0, 1), weight=1)

        self.capbox = self.panel(self)
        self.capbox.configure(highlightbackground=ACCENT)
        self.capbox.pack(fill="x", pady=(6, 0), **px)
        ci = tk.Frame(self.capbox, bg=PANEL)
        ci.pack(fill="x", padx=10, pady=8)
        self.lbl(ci, "KAPITAŁ DO GRY", ACCENT, size=10, bold=True).pack(side="left")
        self.cap_var = tk.StringVar(value=f"{self.S['capital']:g}")
        self.cap_entry = tk.Entry(ci, textvariable=self.cap_var, width=9, bg="#0f0f12", fg=FG, insertbackground=FG,
                                  relief="flat", font=("Consolas", 14, "bold"), justify="right")
        self.cap_entry.pack(side="left", padx=(10, 4), ipady=3)
        self.lbl(ci, self.S.get("account_ccy", "PLN"), MUTED, size=10).pack(side="left")
        self.btn(ci, "ZASTOSUJ", self.apply_capital, ACCENT, "#000", True).pack(side="left", padx=10)
        self.auto_lbl = self.lbl(ci, "", MUTED, size=9, anchor="w", justify="left", wraplength=520)
        self.auto_lbl.pack(side="left", fill="x", expand=True)
        self.cap_entry.bind("<Return>", lambda e: self.apply_capital())
        self.refresh_auto_label()

        cards = tk.Frame(self, bg=BG)
        cards.pack(fill="x", pady=(6, 4), **px)
        self.cv = {}
        for i, (k, t) in enumerate([("total", "WARTOŚĆ KONTA"), ("day", "ZYSK DZISIAJ"), ("reserve", "SKARBIEC"), ("next", "NASTĘPNE SPRAWDZENIE")]):
            c = self.panel(cards)
            c.configure(highlightbackground="#294456", highlightthickness=1)
            c.grid(row=0, column=i, sticky="we", padx=(0 if i == 0 else 10, 0), ipady=5)
            cards.columnconfigure(i, weight=1, uniform="c")
            tk.Frame(c, bg=(ACCENT, GREEN, "#f5b942", "#8b7cff")[i], height=3).pack(fill="x")
            self.lbl(c, t, MUTED, size=8).pack(anchor="w", padx=8, pady=(4, 0))
            v = self.lbl(c, "—", FG, size=15, bold=True)
            v.pack(anchor="w", padx=10)
            sub = self.lbl(c, " ", MUTED, size=8)
            sub.pack(anchor="w", padx=8, pady=(0, 4))
            self.cv[k] = (v, sub)

        self.lbl(self, "RYNEK NA ŻYWO  /  OBSERWOWANE INSTRUMENTY", ACCENT, BG, size=9, bold=True, anchor="w").pack(fill="x", pady=(4, 2), **px)
        self.tile_box = tk.Frame(self, bg=BG)
        self.tile_box.pack(fill="x", **px)

        self.lbl(self, "OTWARTE POZYCJE", ACCENT, BG, size=9, bold=True, anchor="w").pack(fill="x", pady=(5, 2), **px)
        cols = ("t", "q", "avg", "cur", "res", "st")
        self.tree = ttk.Treeview(self, columns=cols, show="headings", height=3)
        for c, (h, w) in zip(cols, [("SPÓŁKA", 160), ("ILOŚĆ", 90), ("ŚR. CENA", 100), ("CENA", 100), ("WYNIK", 100), ("STATUS", 140)]):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, anchor="w")
        self.tree.tag_configure("up", foreground=GREEN)
        self.tree.tag_configure("down", foreground=RED)
        self.tree.pack(fill="x", **px)

        row = tk.Frame(self, bg=BG)
        row.pack(fill="x", pady=3, **px)
        self.btn(row, "⚡ Handel / Auto / CFD", self.trading_dialog, ACCENT, "#000", True).pack(side="left")
        self.btn(row, "🎯 Gotowe strategie", self.profiles_dialog, ACCENT, "#000", True).pack(side="left", padx=5)
        self.btn(row, "⚙  Ustawienia strategii", self.settings_dialog).pack(side="left", padx=5)
        self.btn(row, "+  Wybierz akcje", self.picker).pack(side="left", padx=5)
        self.btn(row, "Wypłaciłem ze skarbca", self.withdraw).pack(side="left")
        self.btn(row, "📊 Statystyki", self.stats_dialog).pack(side="left", padx=5)
        self.btn(row, "Backtest (rok wstecz)", self.backtest_dialog).pack(side="left")
        self.btn(row, "📱 Powiadomienia SMS", self.notify_dialog).pack(side="left", padx=5)
        tools_row = tk.Frame(self, bg=BG)
        tools_row.pack(fill="x", pady=(0, 2), **px)
        self.btn(tools_row, "🤖 POMOCNIK AI", self.ai_dialog, ACCENT, "#000", True).pack(side="left")
        self.btn(tools_row, "📖 CZYTELNY DZIENNIK ZDARZEŃ", self.journal_dialog, PANEL2, FG, True).pack(side="left", padx=7)

        # Dziennik pakowany od dolu i "przed" reszta - przy malym oknie zawsze zostaje widoczny.
        self.logbox = tk.Text(self, bg="#0d1822", fg=FG, relief="flat", height=5, wrap="word", font=("Consolas", 9),
                              state="disabled", padx=8, pady=4, highlightbackground=BORDER, highlightthickness=1)
        self.logbox.pack(side="bottom", fill="both", expand=True, pady=(1, 4), before=top, **px)
        self.lbl(self, "DZIENNIK  (podsumowanie co minutę)", MUTED, BG, size=8, bold=True, anchor="w").pack(
            side="bottom", fill="x", before=top, **px)
        row.pack_configure(side="bottom", before=top)  # przyciski tez zawsze widoczne (nad dziennikiem)
        for tag, col in (("status", MUTED), ("event", FG), ("good", GREEN), ("bad", RED), ("accent", ACCENT)):
            self.logbox.tag_configure(tag, foreground=col)

    def rebuild_tiles(self):
        if self.S.get("auto_tune"):
            apply_auto(self.S, len(self.watch))
            if hasattr(self, "auto_lbl"):
                self.refresh_auto_label()
        for w in self.tile_box.winfo_children():
            w.destroy()
        self.tiles = {}
        names = list(self.watch)
        for i, n in enumerate(names):
            w = self.watch[n]
            f = self.panel(self.tile_box)
            f.grid(row=i // 3, column=i % 3, sticky="we", padx=(0 if i % 3 == 0 else 10, 0), pady=(0 if i < 3 else 6, 0))
            self.tile_box.columnconfigure(i % 3, weight=1, uniform="t")
            head = tk.Frame(f, bg=PANEL)
            head.pack(fill="x", padx=8, pady=(4, 0))
            self.lbl(head, w["y"], FG, size=10, bold=True).pack(side="left")
            chg = self.lbl(head, "—", MUTED, size=10, bold=True)
            chg.pack(side="right")
            sub = tk.Frame(f, bg=PANEL)
            sub.pack(fill="x", padx=10)
            self.lbl(sub, n, MUTED, size=8).pack(side="left")
            posl = self.lbl(sub, "", MUTED, size=8)
            posl.pack(side="right")
            price = self.lbl(f, "—", FG, size=12, bold=True)
            price.pack(anchor="w", padx=10)
            cv = tk.Canvas(f, height=22, bg=PANEL, highlightthickness=0)
            cv.pack(fill="x", padx=8, pady=(0, 4))
            self.tiles[w["t"]] = dict(y=w["y"], chg=chg, pos=posl, price=price, cv=cv, closes=[], up=True)
            cv.bind("<Configure>", lambda e, t=w["t"]: self.draw_spark(t))

    def draw_spark(self, t):
        tile = self.tiles.get(t)
        if not tile:
            return
        cv, pts = tile["cv"], tile["closes"]
        cv.delete("all")
        W, H = cv.winfo_width(), cv.winfo_height()
        if len(pts) < 2 or W < 10:
            return
        lo, hi = min(pts), max(pts)
        span = (hi - lo) or 1
        xy = [((W - 8) * i / (len(pts) - 1) + 2, H - 4 - (H - 10) * (p - lo) / span) for i, p in enumerate(pts)]
        col, bgc = (GREEN, GREEN_BG) if tile["up"] else (RED, RED_BG)
        cv.create_polygon(xy + [(xy[-1][0], H), (xy[0][0], H)], fill=bgc, outline="")
        cv.create_line(*[c for pt in xy for c in pt], fill=col, width=2, smooth=True)
        x, y = xy[-1]
        cv.create_oval(x - 4, y - 4, x + 4, y + 4, fill=col, outline="")

    # ---------- komunikacja miedzy watkami ----------
    def emit_local(self, kind, text):
        self.q.put((kind, text))
        up = text.upper() if kind == "event" else ""
        if up and "BLAD CEN" not in up and any(k in up for k in NOTIFY_KEYWORDS):
            self.notifier.push(("[PAPER] " if self.S.get("paper_mode") else "[LIVE] ") + text)

    def post(self, kind, payload):
        self.q.put((kind, payload))

    def pump(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind in ("event", "status"):
                    self.add_log(kind, data)
                elif kind == "prices":
                    self.update_prices(data)
                elif kind == "acct":
                    self.update_acct(data)
                elif kind == "positions":
                    self.update_positions(data)
                elif kind == "next":
                    self.next_check = data
                elif kind == "call":
                    data()
        except queue.Empty:
            pass
        self.after(150, self.pump)

    def add_log(self, kind, text):
        line = f"[{datetime.datetime.now():%H:%M:%S}] {text}\n"
        tag = "status" if kind == "status" else "event"
        if kind == "event":
            up = text.upper()
            tag = "good" if ("TAKE PROFIT" in up or "SKARBCA" in up and "ODLOZONO" in up) else \
                  "bad" if ("BLAD" in up or "STOP LOSS" in up or "LIMIT" in up) else "event"
            try:
                with open(P("dziennik.log"), "a", encoding="utf-8") as f:
                    f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {text}\n")
            except Exception:
                pass
        self.logbox.config(state="normal")
        self.logbox.insert("end", line, tag)
        if int(self.logbox.index("end-1c").split(".")[0]) > 500:
            self.logbox.delete("1.0", "50.0")
        self.logbox.see("end")
        self.logbox.config(state="disabled")

    def update_prices(self, data):
        self.last_price_t = time.time()
        for t, tile in self.tiles.items():
            q = data.get(tile["y"])
            if not q:
                continue
            tile["closes"], tile["up"] = q["closes"], q["chg"] >= 0
            tile["price"].config(text=f"{fmt(q['px'])}  {q['ccy']}")
            tile["chg"].config(text=f"{q['chg']:+.2f}%".replace(".", ","), fg=GREEN if q["chg"] >= 0 else RED)
            old = self.prev_px.get(t)
            if old is not None and old != q["px"]:
                tile["price"].config(fg=GREEN if q["px"] > old else RED)
                tile["price"].after(600, lambda lb=tile["price"]: lb.config(fg=FG))
            self.prev_px[t] = q["px"]
            self.draw_spark(t)

    def update_acct(self, a):
        v, sub = self.cv["total"]
        v.config(text=f"{fmt(a['total'])} {a['ccy']}")
        sub.config(text=f"wolna gotówka {fmt(a['free'])}")
        v, sub = self.cv["day"]
        base = a["total"] - a["day"]
        v.config(text=f"{a['day']:+,.2f} {a['ccy']}".replace(",", " ").replace(".", ","), fg=GREEN if a["day"] >= 0 else RED)
        sub.config(text=f"{(a['day'] / base * 100 if base else 0):+.2f}%".replace(".", ","))
        v, sub = self.cv["reserve"]
        v.config(text=f"{fmt(a['reserve'])} {a['ccy']}", fg=ACCENT)
        sub.config(text=f"{self.S['reserve']:.0f}% zysku odkładane")

    def update_positions(self, rows):
        self.tree.delete(*self.tree.get_children())
        self.pos_pct = {}
        for p in rows:
            self.pos_pct[p["t"]] = p["chg"]
            cd = " (po sprzedaży)" if self.engine and not self.engine.ok_cd("last_sell", p["t"], self.S["cooldown_h"] * 3600) else ""
            self.tree.insert("", "end", tags=("up" if p["chg"] >= 0 else "down",),
                             values=(p["t"], p["q"], f"{p['avg']:.2f}", f"{p['cur']:.2f}", f"{p['chg']:+.2f}%", ("● pilnuję" if self.running else "○ odczyt") + cd))
        for t, tile in self.tiles.items():
            c = self.pos_pct.get(t)
            tile["pos"].config(text="" if c is None else f"twoja pozycja {c:+.1f}%".replace(".", ","),
                               fg=MUTED if c is None else (GREEN if c >= 0 else RED))

    # ---------- watki ----------
    def price_loop(self):
        while True:
            data, errs = {}, []
            for w in list(self.watch.values()):
                try:
                    data[w["y"]] = self.feed.quote(w["y"])
                except Exception as e:
                    errs.append(f"{w['y']}: {e}")
            if data:
                self.post("prices", data)
            msg = "; ".join(errs) or None
            if msg != self.err_price:
                self.err_price = msg
                self.emit_local("event", ("BLAD cen na zywo: " + msg) if msg else "Ceny na zywo dzialaja.")
            time.sleep(5)

    def loop(self):
        eng = self.engine
        while not self.stop_ev.is_set():
            try:
                eng.cycle()
            except Exception as e:
                eng.error(str(e))
            iv = max(10, int(self.S["interval"]))
            self.post("next", time.time() + iv)
            self.stop_ev.wait(iv)

    def tick(self):
        self.pulse = not self.pulse
        self.dot.config(fg=GREEN if self.pulse else "#1f6b3f")
        if self.last_price_t:
            self.live_lbl.config(text=f" CENY • odświeżono {datetime.datetime.fromtimestamp(self.last_price_t):%H:%M:%S}")
        now = datetime.datetime.now()
        eng = self.engine or Engine(None, self.feed, self.S, self.watch, self.st, self.lock, None, None, None)
        mo, win = eng.market_open(now), eng.in_window(now)
        self.market_lbl.config(text=f"Giełda USA: {'OTWARTA' if mo else 'zamknięta'}   •   zlecenia dozwolone {self.S['win_start']}–{self.S['win_end']}"
                                    f" ({'teraz tak' if win else 'teraz nie'})")
        v, sub = self.cv["next"]
        if self.running and self.next_check:
            left = max(0, int(self.next_check - time.time()))
            v.config(text=f"{left // 60:02d}:{left % 60:02d}")
            sub.config(text=f"co {int(self.S['interval'])} s")
        else:
            v.config(text="—")
            sub.config(text="bot zatrzymany")
        self.after(1000, self.tick)

    # ---------- start/stop ----------
    def lock_mode(self, locked):
        for b in (self.demo_btn, self.live_btn, self.reset_btn):
            b.config(state="disabled" if locked else "normal")

    def set_mode(self, paper, quiet=False):
        if self.running:
            if not quiet:
                messagebox.showinfo("Tryb", "Zatrzymaj bota, żeby zmienić tryb.")
            return
        self.paper_var.set(bool(paper))
        self.S["paper_mode"] = int(paper)
        self.load_state(paper)
        on, off, bd = (self.demo_btn, self.live_btn, (" DEMO ", ACCENT)) if paper else (self.live_btn, self.demo_btn, (" LIVE ", RED))
        on.config(bg=bd[1], fg="#000", font=("Segoe UI", 9, "bold"))
        off.config(bg=PANEL2, fg=FG, font=("Segoe UI", 9))
        self.mode_badge.config(text=bd[0], bg=bd[1], fg="#000")
        self.cv["reserve"][0].config(text=f"{fmt(self.st['reserve'])} {self.S.get('account_ccy', 'PLN')}", fg=ACCENT)
        self.emit_local("event", "Tryb: DEMO (symulacja)." if paper else
                        "Tryb: LIVE - po uruchomieniu bot będzie handlował prawdziwymi pieniędzmi.")

    def reset_demo(self):
        if self.running or not self.paper_var.get():
            messagebox.showinfo("Reset DEMO", "Reset działa tylko w trybie DEMO przy zatrzymanym bocie.")
            return
        if not messagebox.askyesno("Reset DEMO", f"Wyzerować konto DEMO do {fmt(self.S['paper_cash'])} {self.S.get('account_ccy', 'PLN')}?\n"
                                                  "Statystyki i skarbiec DEMO zostaną skasowane."):
            return
        with self.lock:
            self.st.clear()
            self.st.update({"reserve": 0.0, "day": "", "day_start": 0.0, "paused_day": "", "last_sell": {}, "last_buy": {}})
            jsave(self.state_path, self.st)
        self.cv["reserve"][0].config(text=f"{fmt(0)} {self.S.get('account_ccy', 'PLN')}")
        self.emit_local("event", "Konto DEMO zresetowane.")

    def connect_wallet(self):
        """Odczyt portfela T212 (tylko GET: saldo i pozycje) - nie sklada zadnych zlecen."""
        k, s = self.key.get().strip(), self.secret.get().strip()
        if not k or not s:
            messagebox.showwarning("Brak kluczy", "Wpisz API Key i API Secret.")
            return
        self.connect_btn.config(state="disabled", text="ŁĄCZĘ…")
        self.wallet_lbl.config(text="Portfel: łączenie z Trading 212…", fg=MUTED)

        def done(ok, txt, rows=None):
            def ui():
                self.wallet_key = (k, s) if ok else None
                self.wallet_lbl.config(text=txt, fg=GREEN if ok else RED)
                self.connect_btn.config(state="normal", text="ODCZYTAJ PORTFEL")
                if ok and not self.running:
                    self.update_positions(rows or [])
                self.emit_local("event", txt.lstrip("✔✘ "))
            self.post("call", ui)

        def work():
            try:
                api = Api(k, s)
                total, free, ccy = api.account()
                self.wallet_free = free
                raw = api.positions()
                ccy = ccy or self.S.get("account_ccy", "PLN")
                rows = []
                for p in raw:
                    try:
                        q, avg, cur = float(p["quantity"]), float(p["averagePrice"]), float(p["currentPrice"])
                        if q > 0 and avg > 0:
                            rows.append(dict(t=p["ticker"], q=q, avg=avg, cur=cur, chg=(cur / avg - 1) * 100))
                    except (KeyError, TypeError, ValueError):
                        continue
                done(True, f"✔ Połączono • wartość {fmt(total)} {ccy} • wolna gotówka {fmt(free)} • pozycje: {len(rows)}", rows)
            except Exception as exc:
                done(False, f"✘ Odczyt portfela nieudany: {exc}")
        threading.Thread(target=work, daemon=True).start()

    def refresh_auto_label(self):
        S = self.S
        if S.get("auto_tune"):
            txt = (f"AUTO • transza {fmt(S['tranche'])} • zysk {S['take_profit']}% • stop {S['stop_loss']}% • "
                   f"kontrola co {int(S['interval'])} s • ponowny zakup po ok. {max(1, round(S['cooldown_h'] * 60))} min")
        else:
            txt = "USTAWIENIA RĘCZNE (profil / zaawansowane) • ZASTOSUJ przywraca automat"
        self.auto_lbl.config(text=txt)

    def apply_capital(self, auto=True):
        """Zapisuje kapital do gry; przy auto=True przelicza resztę ustawień (tryb AUTO)."""
        if self.running:
            messagebox.showinfo("Kapitał", "Zatrzymaj bota, żeby zmienić kapitał.")
            return False
        try:
            cap = float(self.cap_var.get().strip().replace(",", "."))
            if not (1 <= cap <= 100000000):
                raise ValueError()
        except ValueError:
            messagebox.showwarning("Kapitał", "Podaj kwotę od 1 w górę, np. 500.")
            return False
        changed = cap != self.S.get("capital")
        self.S["capital"] = cap
        if auto:
            self.S["auto_tune"] = 1
            apply_auto(self.S, len(self.watch))
        self.save_cfg()
        self.refresh_auto_label()
        if changed or auto:
            self.emit_local("event", f"Kapitał do gry: {fmt(cap)} {self.S.get('account_ccy', 'PLN')}"
                            + (f" • transza {fmt(self.S['tranche'])}" if auto else ""))
        return True

    def toggle(self):
        self.stop() if self.running else self.start()

    def save_cfg(self):
        # Klucze API nie trafiają do pliku JSON (wcześniejsze wersje zapisywały je jawnie).
        jsave(P("config.json"), {"settings": self.S, "watch": self.watch,
                                 "notify": {k: self.notifier.cfg.get(k) for k in ("to", "from_", "enabled") if k in self.notifier.cfg}})
        with self.lock:
            jsave(self.state_path, self.st)

    def start(self):
        k, s = self.key.get().strip(), self.secret.get().strip()
        paper = self.paper_var.get()
        if not self.apply_capital(auto=bool(self.S.get("auto_tune", 1))):
            return
        if not paper and (not k or not s):
            messagebox.showwarning("Brak kluczy", "Wpisz API Key i API Secret (albo wybierz tryb DEMO).")
            return
        if not paper and self.wallet_key != (k, s):
            messagebox.showwarning("Odczytaj portfel", "Przed startem LIVE kliknij „ODCZYTAJ PORTFEL”, żeby sprawdzić klucze i zobaczyć saldo.")
            return
        if not paper and self.S["capital"] > getattr(self, "wallet_free", 0.0):
            messagebox.showwarning("Kapitał", f"Kapitał do gry ({fmt(self.S['capital'])}) jest większy niż wolna gotówka "
                                              f"na koncie ({fmt(getattr(self, 'wallet_free', 0.0))}). Zmniejsz kapitał.")
            return
        if not paper:
            confirmed = messagebox.askyesno(
                "Potwierdź handel LIVE",
                f"UWAGA: bot będzie składał prawdziwe zlecenia na rachunku Trading 212.\n\nKapitał do gry: {fmt(self.S['capital'])} {self.S.get('account_ccy', 'PLN')}\n\n"
                + ("Bot SAM OTWIERA nowe pozycje (kupuje transze obserwowanych akcji), sprzedaje po take profit / stop loss "
                   "i dokupuje po spadkach.\n\n" if self.S.get("auto_entry") else
                   "Bot tylko pilnuje istniejących pozycji (otwieranie nowych wyłączone w ustawieniach).\n\n") +
                "Sprawdź uprawnienia klucza API, limity ryzyka i instrumenty. Zlecenia rynkowe mogą mieć poślizg cenowy.\n\n"
                "Czy świadomie uruchomić handel na prawdziwych środkach?",
                icon="warning")
            if not confirmed:
                return
        self.S["paper_mode"] = int(paper)
        self.load_state(paper)
        self.save_cfg()
        if paper:
            self.api = PaperApi(self.feed, self.watch, self.st, start_cash=self.S["paper_cash"], ccy=self.S.get("account_ccy", "PLN"))
        else:
            self.api = Api(k, s)
        self.engine = Engine(self.api, self.feed, self.S, self.watch, self.st, self.lock,
                             self.emit_local, lambda: jsave(self.state_path, self.st), self.post)
        self.lock_mode(True)
        self.running = True
        self.stop_ev.clear()
        self.main_btn.config(text="■  ZATRZYMAJ BOTA", bg=RED, fg="#000")
        self.state_lbl.config(text=" ● BOT DZIAŁA ", fg="#000", bg=GREEN)
        self.emit_local("event", "BOT URUCHOMIONY (DEMO - symulacja)." if paper else
                        "BOT URUCHOMIONY - handluje automatycznie na koncie LIVE.")
        threading.Thread(target=self.loop, daemon=True).start()

    def stop(self):
        self.running = False
        self.stop_ev.set()
        self.main_btn.config(text="URUCHOM BOTA", bg=ACCENT, fg="#000")
        self.state_lbl.config(text=" ○ ZATRZYMANY ", fg=MUTED, bg=PANEL2)
        self.lock_mode(False)
        self.emit_local("event", "Bot zatrzymany (otwarte pozycje zostaja na koncie).")

    def on_close(self):
        if self.running and not messagebox.askyesno("Zamknąć?", "Bot jest uruchomiony. Po zamknięciu przestanie pilnować pozycji. Zamknąć?"):
            return
        self.destroy()

    # ---------- handel reczny / automatyzacja / CFD ----------
    def trading_dialog(self):
        w = tk.Toplevel(self, bg=BG)
        w.title("Centrum handlu • akcje / automat / CFD")
        w.geometry("650x500")
        w.minsize(580, 440)

        nb = ttk.Notebook(w)
        nb.pack(fill="both", expand=True, padx=12, pady=12)

        stock = tk.Frame(nb, bg=BG)
        auto = tk.Frame(nb, bg=BG)
        cfd = tk.Frame(nb, bg=BG)
        nb.add(stock, text="AKCJE • KUP / SPRZEDAJ")
        nb.add(auto, text="AUTOMATYCZNY HANDEL")
        nb.add(cfd, text="CFD")

        # --- reczne zlecenia akcji / ETF ---
        tk.Label(stock, text="RĘCZNE ZLECENIE", fg=ACCENT, bg=BG,
                 font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=16, pady=(16, 4))
        tk.Label(stock, text="Wybierz instrument z obserwowanych i wpisz ilość. Sprzedaż jest ograniczona do posiadanej pozycji.",
                 fg=MUTED, bg=BG, wraplength=570, justify="left").pack(anchor="w", padx=16, pady=(0, 12))
        names = list(self.watch.keys())
        selected = tk.StringVar(value=names[0] if names else "")
        qty_var = tk.StringVar(value="1")
        form = tk.Frame(stock, bg=BG)
        form.pack(fill="x", padx=16)
        tk.Label(form, text="Instrument", fg=FG, bg=BG).grid(row=0, column=0, sticky="w", pady=5)
        combo = ttk.Combobox(form, textvariable=selected, values=names, state="readonly", width=38)
        combo.grid(row=0, column=1, sticky="ew", padx=10, pady=5)
        tk.Label(form, text="Ilość (ułamkowa dozwolona)", fg=FG, bg=BG).grid(row=1, column=0, sticky="w", pady=5)
        qty_entry = tk.Entry(form, textvariable=qty_var, bg=PANEL, fg=FG, insertbackground=FG,
                             relief="flat", width=18)
        qty_entry.grid(row=1, column=1, sticky="w", padx=10, pady=5, ipady=5)
        form.columnconfigure(1, weight=1)
        feedback = tk.Label(stock, text="Zlecenia ręczne wymagają potwierdzenia przed wysłaniem.",
                            fg=MUTED, bg=BG, wraplength=570, justify="left")
        feedback.pack(anchor="w", padx=16, pady=12)

        def manual_order(side):
            name = selected.get()
            if name not in self.watch:
                messagebox.showwarning("Instrument", "Wybierz instrument z listy obserwowanych.", parent=w)
                return
            try:
                qty = float(qty_var.get().strip().replace(",", "."))
                if not math.isfinite(qty) or qty <= 0 or qty > 1000000:
                    raise ValueError()
            except Exception:
                messagebox.showwarning("Ilość", "Podaj dodatnią ilość, np. 0,5 lub 1.", parent=w)
                return
            paper = bool(self.paper_var.get())
            ticker = self.watch[name]["t"]
            api_key, api_secret = self.key.get().strip(), self.secret.get().strip()
            if not paper and self.wallet_key != (api_key, api_secret):
                messagebox.showwarning("LIVE", "Najpierw wpisz klucze i kliknij ODCZYTAJ PORTFEL.", parent=w)
                return
            if not messagebox.askyesno(
                "Potwierdź zlecenie",
                f"Tryb: {'DEMO' if paper else 'LIVE — PRAWDZIWE PIENIĄDZE'}\n"
                f"Operacja: {'KUP' if side > 0 else 'SPRZEDAJ'}\nInstrument: {name} ({ticker})\nIlość: {qty:g}\n\n"
                "Zlecenie rynkowe może zostać wykonane po innej cenie niż widoczna.\nCzy wysłać?",
                parent=w, icon="warning" if not paper else "question"
            ):
                return

            feedback.config(text="Wysyłam zlecenie…", fg=MUTED)

            def work():
                try:
                    if self.running:
                        api = self.api
                    elif paper:
                        api = PaperApi(self.feed, self.watch, self.st,
                                       start_cash=self.S["paper_cash"],
                                       ccy=self.S.get("account_ccy", "PLN"))
                    else:
                        api = Api(api_key, api_secret)
                    # Odśwież cenę przed zleceniem; nie polegaj na starym cache.
                    self.feed.quote(self.watch[name]["y"])
                    if side < 0:
                        positions = api.positions()
                        pos = next((p for p in positions if p.get("ticker") == ticker), None)
                        available = float((pos or {}).get("sellQuantity", (pos or {}).get("quantity", 0)) or 0)
                        if qty > available + 1e-9:
                            raise RuntimeError(f"Nie masz wystarczającej ilości do sprzedaży. Dostępne: {available:g}.")
                    result = api.order(ticker, qty if side > 0 else -qty)
                    if paper:
                        jsave(P("state_paper.json"), self.st)
                    status = result.get("status", "wysłano")
                    msg = f"{'KUPNO' if side > 0 else 'SPRZEDAŻ'} {qty:g} × {ticker} • {status} • {'DEMO' if paper else 'LIVE'}"
                    self.post("call", lambda: feedback.config(text=msg, fg=GREEN))
                    self.emit_local("event", msg)
                except Exception as exc:
                    msg = f"Nie wysłano zlecenia: {exc}"
                    self.post("call", lambda: feedback.config(text=msg, fg=RED))
                    self.emit_local("event", "BŁĄD ZLECENIA: " + str(exc))

            threading.Thread(target=work, daemon=True).start()

        buttons = tk.Frame(stock, bg=BG)
        buttons.pack(anchor="w", padx=16, pady=4)
        self.btn(buttons, "KUP", lambda: manual_order(1), GREEN, "#000", True).pack(side="left", padx=(0, 8))
        self.btn(buttons, "SPRZEDAJ", lambda: manual_order(-1), RED, "#000", True).pack(side="left", padx=8)
        self.btn(buttons, "DOKUP", lambda: manual_order(1), PANEL2, FG, True).pack(side="left", padx=8)

        # --- automat ---
        tk.Label(auto, text="AUTOMATYCZNY HANDEL — STEROWANIE",
                 fg=ACCENT, bg=BG, font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=16, pady=(16, 6))
        tk.Label(auto, text="Silnik używa ustawień strategii: Take Profit, Stop Loss, dokupienia po spadku, filtr SMA50 i limity ryzyka.",
                 fg=MUTED, bg=BG, wraplength=570, justify="left").pack(anchor="w", padx=16, pady=(0, 12))
        auto_entry = tk.BooleanVar(value=bool(self.S.get("auto_entry", 1)))
        tk.Checkbutton(auto, text="Automatycznie otwieraj nowe pozycje (KUP)", variable=auto_entry,
                       fg=FG, bg=BG, selectcolor=PANEL2, activebackground=BG,
                       activeforeground=FG).pack(anchor="w", padx=18, pady=5)
        tk.Label(auto, text="Automatyczna sprzedaż po TAKE PROFIT / STOP LOSS jest częścią aktywnego silnika.",
                 fg=MUTED, bg=BG, wraplength=560, justify="left").pack(anchor="w", padx=18, pady=5)
        auto_status = tk.Label(auto, text=("BOT DZIAŁA" if self.running else "BOT ZATRZYMANY"),
                               fg=GREEN if self.running else MUTED, bg=BG,
                               font=("Segoe UI", 11, "bold"))
        auto_status.pack(anchor="w", padx=18, pady=(14, 8))

        def save_auto():
            self.S["auto_entry"] = int(auto_entry.get())
            self.save_cfg()
            self.emit_local("event", "Automatyczne otwieranie nowych pozycji: " +
                            ("WŁĄCZONE" if auto_entry.get() else "WYŁĄCZONE"))
            messagebox.showinfo("Automatyzacja", "Zapisano ustawienie automatycznego kupowania.", parent=w)

        def toggle_bot():
            if self.running:
                self.stop()
            else:
                self.start()
            auto_status.config(text=("BOT DZIAŁA" if self.running else "BOT ZATRZYMANY"),
                               fg=GREEN if self.running else MUTED)
            run_btn.config(text=("■ ZATRZYMAJ BOTA" if self.running else "URUCHOM BOTA"),
                           bg=RED if self.running else ACCENT)

        self.btn(auto, "ZAPISZ USTAWIENIE KUPNA", save_auto, PANEL2, FG, True).pack(anchor="w", padx=18, pady=(10, 8))
        run_btn = self.btn(auto, "■ ZATRZYMAJ BOTA" if self.running else "URUCHOM BOTA",
                           toggle_bot, RED if self.running else ACCENT, "#000", True)
        run_btn.pack(anchor="w", padx=18, pady=4)
        tk.Label(auto, text="Wskazówka: zacznij od DEMO. LIVE składa prawdziwe zlecenia i wymaga osobnego potwierdzenia.",
                 fg=MUTED, bg=BG, wraplength=560, justify="left").pack(anchor="w", padx=18, pady=12)

        # --- CFD: jawna informacja o ograniczeniu oficjalnego API ---
        tk.Label(cfd, text="CFD • MODUŁ INFORMACYJNY", fg=ACCENT, bg=BG,
                 font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=16, pady=(18, 8))
        tk.Label(cfd, text="Trading 212 Public API nie obsługuje rachunków CFD. Oficjalna dokumentacja ogranicza API do kont Invest i Stocks ISA.\n\n"
                           "Dlatego przyciski kupna/sprzedaży CFD są celowo nieaktywne — nie będę wysyłał zleceń akcji jako CFD ani symulował, że transakcja CFD została wykonana.\n\n"
                           "Gdy Trading 212 udostępni oficjalny interfejs API dla CFD, ten panel będzie można podłączyć. Do tego czasu CFD obsługuj bezpośrednio w aplikacji Trading 212.",
                 fg=FG, bg=BG, wraplength=570, justify="left").pack(anchor="w", padx=16, pady=8)
        tk.Label(cfd, text="UWAGA: CFD wykorzystują dźwignię. Możliwa jest szybka utrata całego zaangażowanego kapitału.",
                 fg=RED, bg=BG, wraplength=570, justify="left").pack(anchor="w", padx=16, pady=8)
        return w

    # ---------- okna ----------
    def withdraw(self):
        amt = simpledialog.askfloat("Skarbiec", "Ile wypłaciłeś z konta T212 (w walucie konta)?", parent=self, minvalue=0.01)
        if not amt:
            return
        with self.lock:
            apply_withdrawal(self.st, amt)
        self.save_cfg()
        self.emit_local("event", f"Wypłata {fmt(amt)} - skarbiec i punkt startowy dnia pomniejszone.")

    def profiles_dialog(self):
        """Wybór gotowego profilu. Zastosowanie jest możliwe tylko przy zatrzymanym bocie."""
        w = tk.Toplevel(self, bg=BG)
        w.title("Gotowe strategie")
        w.geometry("560x520")
        w.transient(self)
        self.lbl(w, "WYBIERZ PROFIL HANDLOWY", FG, BG, 13, True).pack(anchor="w", padx=16, pady=(14, 4))
        self.lbl(w, "Profil zmienia parametry strategii; nie przewiduje rynku ani nie gwarantuje zysku.", MUTED, BG, 9).pack(anchor="w", padx=16, pady=(0, 10))
        current = tk.StringVar(value=self.S.get("strategy_profile", "Zrównoważona"))
        if current.get() not in STRATEGY_PROFILES:
            current.set("Zrównoważona")
        detail = tk.Label(w, text="", fg=FG, bg=PANEL, justify="left", anchor="nw", padx=12, pady=10,
                          font=("Segoe UI", 9), wraplength=500)
        detail.pack(fill="both", expand=True, padx=16, pady=8)

        def show(*_):
            name = current.get()
            cfg = STRATEGY_PROFILES[name]
            txt = (PROFILE_DESCRIPTIONS[name] + "\n\n" +
                   f"Transza: {fmt(cfg['tranche'])} {self.S.get('account_ccy', 'PLN')}\n" +
                   f"Take profit: {cfg['take_profit']}%   |   Stop loss: {cfg['stop_loss']}%\n" +
                   f"Dokup po spadku: {cfg['dip']}%   |   Wejście po spadku: {cfg.get('entry_dip_pct', 0.0)}%   |   Maks. zaangażowanie: {cfg['max_invested']}%\n" +
                   f"Dzienny limit straty: {cfg['daily_loss_limit']}%   |   Max drawdown: {cfg['max_drawdown']}%\n" +
                   f"Kontrola co: {cfg['interval']} s   |   Przerwa między zakupami: {cfg['buy_cooldown_min']} min")
            detail.config(text=txt)

        for name in STRATEGY_PROFILES:
            tk.Radiobutton(w, text=name, variable=current, value=name, command=show, bg=BG, fg=FG,
                           activebackground=BG, activeforeground=ACCENT, selectcolor=PANEL2,
                           font=("Segoe UI", 10, "bold" if name == "Agresywna" else "normal")).pack(anchor="w", padx=20, pady=2)
        show()

        def apply():
            if self.running:
                messagebox.showwarning("Bot pracuje", "Zatrzymaj bota przed zmianą strategii.", parent=w)
                return
            name = current.get()
            self.S.update(STRATEGY_PROFILES[name])
            self.S["strategy_profile"] = name
            self.S["auto_tune"] = 0
            self.refresh_auto_label()
            self.save_cfg()
            self.emit_local("event", f"Zastosowano profil strategii: {name}. Sprawdź parametry przed startem.")
            w.destroy()
            messagebox.showinfo("Strategia zapisana", f"Zastosowano profil: {name}\nBot pozostaje zatrzymany. Uruchom go ręcznie po sprawdzeniu ustawień.")

        buttons = tk.Frame(w, bg=BG)
        buttons.pack(fill="x", padx=16, pady=12)
        self.btn(buttons, "ZASTOSUJ STRATEGIĘ", apply, ACCENT, "#000", True).pack(side="right")
        self.btn(buttons, "Zamknij", w.destroy).pack(side="right", padx=6)

    def settings_dialog(self):
        w = tk.Toplevel(self, bg=BG)
        w.title("Ustawienia strategii")
        spec = [("capital", "Kapitał do gry (waluta konta)"), ("rebuy_window_min", "Szybki ponowny zakup po take profit (okno, min)"),
                ("tranche", "Kwota jednego zakupu (waluta konta)"), ("take_profit", "Take profit %"), ("stop_loss", "Stop loss %"),
                ("dip", "Dokup po spadku o %"), ("entry_dip_pct", "Nowe wejście po spadku od lokalnego szczytu % (0=wyłączone)"), ("max_invested", "Maks. zainwestowane % konta"), ("reserve", "% zysku do skarbca"),
                ("daily_loss_limit", "Dzienny limit straty %"), ("interval", "Sprawdzaj co (sek., min 10)"),
                ("win_start", "Zlecenia od (GG:MM)"), ("win_end", "Zlecenia do (GG:MM)"),
                ("sell_offhours", "Sprzedawaj poza sesją USA (1/0)"), ("cooldown_h", "Przerwa po sprzedaży (godz.)"),
                ("buy_cooldown_min", "Przerwa między dokupieniami (min)"), ("qty_decimals", "Miejsca po przecinku w ilości"),
                ("account_ccy", "Waluta konta (jeśli nie wykryje)"), ("fx_fee_pct", "Prowizja przewalutowania % (dolicz. do take profit)"),
                ("max_drawdown", "Globalny stop: strata % od szczytu konta"), ("trend_filter", "Filtr trendu - kupuj tylko pow. SMA50 (1/0)"),
                ("dd_cooldown_h", "Po stopie całkowitym: nowy start po (godz., bez pozycji)"), ("paper_cash", "Kapitał konta papierowego (przy pierwszym starcie)"),
                ("auto_entry", "Sam otwieraj nowe pozycje także w LIVE (1/0)")]
        ents = {}
        for i, (k, t) in enumerate(spec):
            tk.Label(w, text=t, fg=FG, bg=BG).grid(row=i, column=0, padx=14, pady=3, sticky="w")
            e = tk.Entry(w, width=12, bg=PANEL, fg=FG, insertbackground=FG, relief="flat")
            e.insert(0, str(self.S[k]))
            e.grid(row=i, column=1, padx=14, ipady=3)
            ents[k] = e

        def ok():
            try:
                new = {}
                for k, e in ents.items():
                    v = e.get().strip().replace(",", ".")
                    if k in ("win_start", "win_end"):
                        assert parse_hhmm(v, -1) >= 0
                        new[k] = v
                    elif k == "account_ccy":
                        new[k] = v.upper()
                    else:
                        new[k] = float(v)
                for k in ("interval", "qty_decimals", "sell_offhours", "trend_filter", "auto_entry"):
                    new[k] = int(new[k])
                c = {**self.S, **new}  # najpierw sprawdzamy kopie - zle wartosci nie moga trafic do dzialajacego bota
                if not (0.01 <= c["tranche"] <= 1000000):
                    raise ValueError("Kwota transzy poza zakresem")
                for k in ("take_profit", "stop_loss", "dip", "daily_loss_limit", "max_drawdown"):
                    if not (0.1 <= float(c[k]) <= 50):
                        raise ValueError(f"Nieprawidłowa wartość: {k}")
                if not (0 <= float(c.get("entry_dip_pct", 0.0)) <= 20):
                    raise ValueError("Spadek wejścia musi wynosić 0–20%")
                if not (1 <= c["max_invested"] <= 100):
                    raise ValueError("Maksymalne zaangażowanie musi być 1–100%")
                if not (0 <= c["reserve"] <= 100):
                    raise ValueError("Skarbiec musi być 0–100%")
                if not (10 <= c["interval"] <= 3600):
                    raise ValueError("Interwał musi wynosić 10–3600 sekund")
                if not (1 <= c["capital"] <= 100000000):
                    raise ValueError("Kapitał poza zakresem")
                if not (0 <= c["cooldown_h"] <= 720 and 0 <= c["buy_cooldown_min"] <= 10080):
                    raise ValueError("Nieprawidłowy czas przerwy")
                if not (0 <= c["qty_decimals"] <= 6):
                    raise ValueError("Miejsca po przecinku: 0–6")
                if not (0 <= c["fx_fee_pct"] <= 5):
                    raise ValueError("Prowizja FX: 0–5%")
                if not (0 <= c["dd_cooldown_h"] <= 2160):
                    raise ValueError("Przerwa po stopie całkowitym: 0–2160 h")
                if not (1 <= c["paper_cash"] <= 100000000):
                    raise ValueError("Kapitał papierowy poza zakresem")
                if c["sell_offhours"] not in (0, 1) or c["trend_filter"] not in (0, 1) or c["auto_entry"] not in (0, 1):
                    raise ValueError("Pola 1/0 przyjmują tylko 0 lub 1")
                self.S.update(new)
                self.S["auto_tune"] = 0
                self.cap_var.set(f"{self.S['capital']:g}")
                self.refresh_auto_label()
                self.save_cfg()
                self.emit_local("event", "Zapisano ustawienia strategii (tryb ręczny).")
                w.destroy()
            except Exception as exc:
                messagebox.showwarning("Błąd ustawień", f"Sprawdź wartości: {exc}", parent=w)
        self.btn(w, "Zapisz", ok, ACCENT, "#000", True).grid(columnspan=2, pady=12)

    def picker(self):
        k, s = self.key.get().strip(), self.secret.get().strip()
        api = self.api if isinstance(self.api, Api) else (Api(k, s) if k and s else None)  # PaperApi nie ma listy instrumentow
        w = tk.Toplevel(self, bg=BG)
        w.title("Wybierz akcje i ETF-y")
        w.geometry("680x600")

        tk.Label(w, text="POPULARNE ETF-Y (szybki wybór)", fg=MUTED, bg=BG, font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=14, pady=(12, 0))
        tk.Label(w, text="Znane, szeroko zdywersyfikowane fundusze indeksowe. To NIE jest gwarancja zysku - tylko\n"
                         "płynne, popularne wybory. Tickery T212 zweryfikuj przy pierwszym zakupie (dziennik pokaże błąd, jeśli są złe).",
                fg=MUTED, bg=BG, justify="left", font=("Segoe UI", 9)).pack(anchor="w", padx=14, pady=(2, 6))
        etf_lb = tk.Listbox(w, height=6, bg=PANEL, fg=FG, relief="flat", selectbackground=ACCENT,
                            selectforeground="#000", font=("Consolas", 10), highlightthickness=0)
        etf_lb.pack(fill="x", padx=14)
        etf_names = list(POPULAR_ETFS)
        for n in etf_names:
            mark = "  [już obserwujesz]" if n in self.watch else ""
            etf_lb.insert("end", f"{n}{mark}")

        def add_etf(_=None):
            sel = etf_lb.curselection()
            if not sel:
                return
            name = etf_names[sel[0]]
            if name in self.watch:
                return
            if len(self.watch) >= MAX_WATCH:
                messagebox.showwarning("Limit", f"Maksymalnie {MAX_WATCH} pozycji naraz.", parent=w)
                return
            self.watch[name] = {**POPULAR_ETFS[name], "entry": True}
            self.save_cfg()
            self.rebuild_tiles()
            refresh_cur()
            etf_lb.delete(0, "end")
            for n in etf_names:
                etf_lb.insert("end", f"{n}{'  [już obserwujesz]' if n in self.watch else ''}")
            self.emit_local("event", f"Dodano ETF do obserwowanych: {name} [{POPULAR_ETFS[name]['t']}] - bot kupi transzę przy otwartej sesji.")

        etf_lb.bind("<Double-Button-1>", add_etf)
        self.btn(w, "Dodaj zaznaczony ETF", add_etf, ACCENT, "#000", True).pack(anchor="w", padx=14, pady=(6, 14))

        tk.Frame(w, bg=BORDER, height=1).pack(fill="x", padx=14, pady=(0, 10))
        tk.Label(w, text="SZUKAJ WŚRÓD AKCJI Z USA", fg=MUTED, bg=BG, font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=14)
        tk.Label(w, text="Szukaj spółki (ticker lub nazwa) i naciśnij Enter. Dwuklik = obserwuj i kupuj startowo.", fg=MUTED, bg=BG).pack(anchor="w", padx=14, pady=(4, 4))
        q = tk.Entry(w, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", font=("Segoe UI", 11))
        q.pack(fill="x", padx=14, ipady=6)
        lbk = dict(bg=PANEL, fg=FG, relief="flat", selectbackground=ACCENT, selectforeground="#000", font=("Consolas", 10), highlightthickness=0)
        res = tk.Listbox(w, height=10, **lbk)
        res.pack(fill="x", padx=14, pady=8)
        tk.Label(w, text="Obserwowane (zaznacz i usuń; pozycje na koncie zostają):", fg=MUTED, bg=BG).pack(anchor="w", padx=14)
        cur = tk.Listbox(w, height=6, **lbk)
        cur.pack(fill="x", padx=14, pady=6)
        cache = {"items": None, "shown": []}

        def refresh_cur():
            cur.delete(0, "end")
            for n, x in self.watch.items():
                cur.insert("end", f"{x['y']:8} | {x['t']:14} | {n}" + ("  [kupuj startowo]" if x.get("entry") else ""))

        def load():
            c = jload(P("instruments.json"), {})
            if c.get("t", 0) > time.time() - 86400 and c.get("items"):
                items = c["items"]
            else:
                items = [dict(ticker=i.get("ticker"), name=i.get("name"), short=i.get("shortName")) for i in api.instruments()
                         if i.get("type") == "STOCK" and str(i.get("ticker", "")).endswith("_US_EQ")]
                jsave(P("instruments.json"), {"t": time.time(), "items": items})
            cache["items"] = items
            self.post("call", find)

        def find():
            if cache["items"] is None:
                if api is None:
                    messagebox.showwarning("Brak kluczy", "Do wyszukiwania akcji wpisz API Key i Secret (ETF-y z listy działają bez kluczy).", parent=w)
                    return
                self.emit_local("event", "Pobieram liste akcji z T212 (raz na dobe, moze potrwac ~1 min)...")
                threading.Thread(target=lambda: self.safe(load), daemon=True).start()
                return
            txt = q.get().strip().lower()
            res.delete(0, "end")
            cache["shown"] = [i for i in cache["items"] if txt and txt in f"{i['ticker']} {i['name']} {i['short']}".lower()][:60]
            for i in cache["shown"]:
                res.insert("end", f"{i['ticker']:16} | {i['name']}")

        def add(_=None):
            sel = res.curselection()
            if not sel:
                return
            i = cache["shown"][sel[0]]
            if len(self.watch) >= MAX_WATCH:
                messagebox.showwarning("Limit", f"Maksymalnie {MAX_WATCH} spółek naraz.", parent=w)
                return
            name = i["name"] or i["ticker"]
            self.watch[name] = {"t": i["ticker"], "y": (i["short"] or i["ticker"].split("_")[0]), "entry": True}
            self.save_cfg()
            self.rebuild_tiles()
            refresh_cur()
            self.emit_local("event", f"Dodano do obserwowanych: {name} [{i['ticker']}] - bot kupi transzę przy otwartej sesji.")

        def remove():
            sel = cur.curselection()
            if sel:
                self.watch.pop(list(self.watch)[sel[0]], None)
                self.save_cfg()
                self.rebuild_tiles()
                refresh_cur()

        q.bind("<Return>", lambda e: find())
        res.bind("<Double-Button-1>", add)
        row = tk.Frame(w, bg=BG)
        row.pack(pady=6)
        self.btn(row, "Szukaj", find).pack(side="left", padx=4)
        self.btn(row, "Dodaj zaznaczoną", add, ACCENT, "#000", True).pack(side="left", padx=4)
        self.btn(row, "Usuń z obserwowanych", remove).pack(side="left", padx=4)
        refresh_cur()

    def safe(self, fn):
        try:
            fn()
        except Exception as e:
            self.emit_local("event", f"BLAD: {e}")

    def toggle_api_visibility(self):
        self.credentials_visible = not self.credentials_visible
        mode = "normal" if self.credentials_visible else "•"
        self.key.config(show=mode)
        self.secret.config(show=mode)
        self.show_keys_btn.config(text="Ukryj API" if self.credentials_visible else "Pokaż API")

    def journal_dialog(self):
        w = tk.Toplevel(self, bg=BG)
        w.title("Dziennik zdarzeń • Trading 212 AutoBot")
        w.geometry("820x540")
        w.minsize(620, 380)
        head = tk.Frame(w, bg=BG)
        head.pack(fill="x", padx=12, pady=10)
        tk.Label(head, text="HISTORIA ZDARZEŃ", fg=ACCENT, bg=BG,
                 font=("Segoe UI", 12, "bold")).pack(side="left")
        status = tk.StringVar(value="Wszystkie zdarzenia • najnowsze na dole")
        tk.Label(head, textvariable=status, fg=MUTED, bg=BG).pack(side="right")
        body = tk.Frame(w, bg=BG)
        body.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        view = tk.Text(body, bg=PANEL, fg=FG, insertbackground=FG, relief="flat",
                       wrap="word", font=("Consolas", 9), padx=10, pady=8)
        scroll = ttk.Scrollbar(body, orient="vertical", command=view.yview)
        view.configure(yscrollcommand=scroll.set)
        view.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        def refresh():
            try:
                with open(P("dziennik.log"), "r", encoding="utf-8") as f:
                    content = f.read()
            except FileNotFoundError:
                content = "Brak zapisanych zdarzeń. Zdarzenia pojawią się po uruchomieniu programu."
            view.config(state="normal")
            view.delete("1.0", "end")
            view.insert("end", content)
            view.see("end")
            view.config(state="disabled")
            status.set(f"{len(content.splitlines())} wpisów • odświeżono {datetime.datetime.now():%H:%M:%S}")
        foot = tk.Frame(w, bg=BG)
        foot.pack(fill="x", padx=12, pady=(0, 12))
        self.btn(foot, "ODŚWIEŻ", refresh, ACCENT, "#000", True).pack(side="left")
        self.btn(foot, "ZAMKNIJ", w.destroy).pack(side="right")
        refresh()

    def ai_dialog(self):
        w = tk.Toplevel(self, bg=BG)
        w.title("AI Trading Assistant • analiza pomocnicza")
        w.geometry("680x540")
        w.minsize(560, 420)
        tk.Label(w, text="🤖 AI TRADING ASSISTANT", fg=ACCENT, bg=BG,
                 font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=16, pady=(14, 3))
        tk.Label(w, text="Asystent regułowy: interpretuje dane cenowe i ustawienia bota. Nie jest modelem predykcyjnym i nie składa zleceń.",
                 fg=MUTED, bg=BG, wraplength=630, justify="left").pack(anchor="w", padx=16, pady=(0, 10))
        report = tk.Text(w, bg=PANEL, fg=FG, relief="flat", wrap="word", height=14,
                         font=("Segoe UI", 10), padx=12, pady=10)
        report.pack(fill="both", expand=True, padx=16, pady=6)
        def analyze():
            lines = [f"Czas analizy: {datetime.datetime.now():%Y-%m-%d %H:%M:%S}",
                     f"Tryb rachunku: {'DEMO' if self.paper_var.get() else 'LIVE'}",
                     f"Bot: {'URUCHOMIONY' if self.running else 'ZATRZYMANY'}",
                     f"Profil/parametry: TP {self.S.get('take_profit')}% • SL {self.S.get('stop_loss')}% • maks. zaangażowanie {self.S.get('max_invested')}%",
                     "", "OBSERWOWANE INSTRUMENTY:"]
            for name, item in self.watch.items():
                tile = self.tiles.get(item.get("t"), {})
                closes = tile.get("closes", [])
                if len(closes) >= 2:
                    change = (closes[-1] / closes[0] - 1) * 100 if closes[0] else 0
                    verdict = "momentum dodatnie" if change > 0.3 else "momentum ujemne" if change < -0.3 else "ruch niewielki"
                    lines.append(f"• {item.get('y', name)}: {change:+.2f}% w dostępnej próbce — {verdict}.")
                else:
                    lines.append(f"• {item.get('y', name)}: za mało danych do oceny.")
            lines += ["", "WSKAZÓWKI:"]
            if not self.paper_var.get():
                lines.append("• Jesteś w LIVE. Sprawdź wielkość zlecenia i limity przed każdą zmianą.")
            if not self.running:
                lines.append("• Bot jest zatrzymany — nie wykonuje automatycznych transakcji.")
            if not self.S.get("auto_entry", 1):
                lines.append("• Automatyczne otwieranie nowych pozycji jest wyłączone.")
            lines.append("• Nie zwiększaj ryzyka tylko dlatego, że ostatnie notowania były dodatnie.")
            lines.append("• Wynik krótkiej próbki cen nie przewiduje przyszłych notowań.")
            report.config(state="normal")
            report.delete("1.0", "end")
            report.insert("end", "\n".join(lines))
            report.config(state="disabled")
            self.emit_local("event", "Pomocnik AI wygenerował analizę pomocniczą (bez składania zleceń).")
        askrow = tk.Frame(w, bg=BG)
        askrow.pack(fill="x", padx=16, pady=8)
        question = tk.Entry(askrow, bg=PANEL, fg=FG, insertbackground=FG, relief="flat")
        question.pack(side="left", fill="x", expand=True, ipady=6)
        question.insert(0, "Np. dlaczego bot nie kupuje?")
        def answer_question():
            q = question.get().strip().lower()
            if not q:
                return
            if "nie kup" in q or "kupuje" in q:
                ans = ("Sprawdź: czy bot działa, czy włączono automatyczne otwieranie pozycji, czy trwa okno handlu, "
                       "czy filtr trendu/SMA50 przepuszcza sygnał oraz czy limity kapitału i dziennej straty nie blokują zakupu.")
            elif "strat" in q or "stop" in q:
                ans = "Sprawdź Stop Loss, dzienny limit straty i globalny limit obsunięcia. Nie wyłączaj zabezpieczeń, aby wymusić transakcję."
            elif "strateg" in q or "profil" in q:
                ans = "Profil zmienia parametry silnika. Przed LIVE porównaj jego limity i przetestuj go w DEMO."
            else:
                ans = "Mogę pomóc sprawdzić sygnały, ustawienia strategii, blokady zakupów i limity ryzyka. Uruchom też ANALIZUJ TERAZ, aby odświeżyć raport."
            report.config(state="normal")
            report.insert("end", f"\n\nPYTANIE: {question.get()}\nPOMOCNIK: {ans}\n")
            report.see("end")
            report.config(state="disabled")
        self.btn(askrow, "ZAPYTAJ", answer_question, PANEL2, FG, True).pack(side="left", padx=(8, 0))
        self.btn(w, "ANALIZUJ TERAZ", analyze, ACCENT, "#000", True).pack(anchor="w", padx=16, pady=(0, 14))
        analyze()

    def stats_dialog(self):
        s = self.st.get("stats", {"n": 0, "wins": 0, "gross_win": 0.0, "gross_loss": 0.0})
        n, wins = s["n"], s["wins"]
        net = s["gross_win"] - s["gross_loss"]
        avg_win = s["gross_win"] / wins if wins else 0
        losses = n - wins
        avg_loss = s["gross_loss"] / losses if losses else 0
        w = tk.Toplevel(self, bg=BG)
        w.title("Statystyki")
        lines = [
            f"Liczba zamknietych transakcji: {n}",
            f"Trafione (zysk): {wins}  ({(wins / n * 100 if n else 0):.1f}%)",
            f"Nietrafione (strata): {losses}",
            f"Sredni zysk na trafionej: {fmt(avg_win)}",
            f"Srednia strata na nietrafionej: {fmt(avg_loss)}",
            f"Zysk brutto: {fmt(s['gross_win'])}   Strata brutto: {fmt(s['gross_loss'])}",
            f"WYNIK NETTO: {net:+,.2f}".replace(",", " ").replace(".", ","),
            "",
            "Pelna historia transakcji: plik transakcje.csv w folderze programu.",
        ]
        for t in lines:
            tk.Label(w, text=t, fg=FG, bg=BG, font=("Segoe UI", 10), anchor="w").pack(fill="x", padx=16, pady=2)
        if n == 0:
            tk.Label(w, text="Brak jeszcze zamknietych transakcji.", fg=MUTED, bg=BG).pack(padx=16, pady=(6, 14))

    def notify_dialog(self):
        c = self.notifier.cfg
        w = tk.Toplevel(self, bg=BG)
        w.title("Powiadomienia SMS (Twilio)")
        tk.Label(w, text="SMS przy zakupie, sprzedazy, stop lossie, limitach i bledach.\n"
                         "Wymaga konta Twilio (platne, numer nadawcy). SID i token zyja tylko\n"
                         "do zamkniecia programu - numery i przelacznik sa zapamietywane.",
                 fg=MUTED, bg=BG, justify="left").grid(row=0, column=0, columnspan=2, padx=14, pady=10, sticky="w")
        fields = [("to", "Twoj numer (+48...)", False), ("from_", "Numer nadawcy Twilio (+1...)", False),
                  ("sid", "Account SID", True), ("token", "Auth Token", True)]
        ents = {}
        for i, (k, t, secret) in enumerate(fields, start=1):
            tk.Label(w, text=t, fg=FG, bg=BG).grid(row=i, column=0, padx=14, pady=3, sticky="w")
            e = tk.Entry(w, width=34, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", show="•" if secret else "")
            e.insert(0, c.get(k, ""))
            e.grid(row=i, column=1, padx=14, ipady=3)
            ents[k] = e
        on = tk.BooleanVar(value=bool(c.get("enabled")))
        tk.Checkbutton(w, text="Wlacz powiadomienia SMS", variable=on, fg=ACCENT, bg=BG, selectcolor=PANEL2,
                       activebackground=BG, activeforeground=ACCENT).grid(row=5, column=0, columnspan=2, padx=14, pady=6, sticky="w")

        def collect():
            vals = {k: e.get().strip() for k, e in ents.items()}
            if not valid_phone(vals["to"]) or not valid_phone(vals["from_"]):
                messagebox.showwarning("Numer", "Podaj numery w formacie miedzynarodowym, np. +48123456789.", parent=w)
                return None
            if not vals["sid"] or not vals["token"]:
                messagebox.showwarning("Twilio", "Wpisz Account SID i Auth Token.", parent=w)
                return None
            vals["enabled"] = bool(on.get())
            return vals

        def save():
            v = collect()
            if v:
                self.notifier.cfg.update(v)
                self.save_cfg()
                self.emit_local("event", "Zapisano ustawienia SMS.")
                w.destroy()

        def test():
            v = collect()
            if not v:
                return
            self.notifier.cfg.update(v)

            def go():
                try:
                    self.notifier.send_now("Trading212 AutoBot: test powiadomien OK")
                    self.post("call", lambda: messagebox.showinfo("SMS", "Wyslano SMS testowy.", parent=w))
                except Exception as e:
                    self.post("call", lambda: messagebox.showwarning("SMS", f"Nie udalo sie: {e}", parent=w))
            threading.Thread(target=go, daemon=True).start()
        row = tk.Frame(w, bg=BG)
        row.grid(row=6, column=0, columnspan=2, pady=12)
        self.btn(row, "Wyslij test", test).pack(side="left", padx=4)
        self.btn(row, "Zapisz", save, ACCENT, "#000", True).pack(side="left", padx=4)

    def backtest_dialog(self):
        w = tk.Toplevel(self, bg=BG)
        w.title("Backtest")
        tk.Label(w, text="Sprawdza te sama logike (take profit / stop loss / dokup / filtr trendu) na\n"
                         "ostatnim roku dziennych notowan. UPROSZCZONY: bez prowizji przewalutowania,\n"
                         "bez dziennego i globalnego limitu straty, ceny dzienne a nie co 60 s.\n"
                         "Wymaga internetu - dziala tylko na Twoim komputerze.",
                fg=MUTED, bg=BG, justify="left").pack(padx=16, pady=14)
        out = tk.Label(w, text="", fg=FG, bg=BG, justify="left", font=("Consolas", 10))
        out.pack(padx=16, pady=(0, 10))

        def run():
            out.config(text="Pobieram dane historyczne i licze...", fg=MUTED)
            try:
                r = run_backtest(self.watch, self.S, self.feed)
                txt = (f"Okres: {r['days']} dni sesyjnych\n"
                      f"Kapital startowy: {fmt(r['start'])}\n"
                      f"Kapital koncowy:  {fmt(r['final'])}\n"
                      f"Wynik: {r['ret_pct']:+.1f}%\n"
                      f"Najwieksze obsuniecie: {r['max_dd']:.1f}%\n"
                      f"Transakcje: {r['trades']}   Win rate: {r['win_rate']:.0f}%")
                self.post("call", lambda: out.config(text=txt, fg=FG))
            except Exception as e:
                self.post("call", lambda: out.config(text=f"Nie udalo sie: {e}", fg=RED))
        threading.Thread(target=run, daemon=True).start()
        self.btn(w, "Uruchom ponownie", run, ACCENT, "#000", True).pack(pady=(0, 14))


if __name__ == "__main__":
    App().mainloop()
