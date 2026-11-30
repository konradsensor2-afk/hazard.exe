# Trading 212 AutoBot

Desktopowy bot do szybkiego handlu akcjami i ETF-ami na koncie **Trading 212** (Invest / Stocks ISA).
Jedna biblioteka standardowa Pythona, zero zależności. Okno w ciemnym motywie z cenami na żywo.

> **Uwaga:** to narzędzie hobbystyczne, nie porada inwestycyjna. Bot **nie gwarantuje zysku**,
> a szybki handel zwiększa wpływ spreadu, opłat za przewalutowanie i poślizgu cenowego.
> Zaczynaj od trybu **DEMO** i do gry w LIVE przeznaczaj wyłącznie kwotę, której utrata Cię nie boli.

## Jedno ustawienie: kapitał do gry

Wpisujesz kwotę w polu **KAPITAŁ DO GRY** i klikasz **ZASTOSUJ**. Reszta ustawia się sama (tryb AUTO):

| Parametr | Wartość automatyczna |
|---|---|
| Transza (jeden zakup) | kapitał ÷ liczba obserwowanych instrumentów |
| Take profit | 0,8% (+ prowizja FX przy innej walucie) |
| Stop loss | 1,2% |
| Wejście | po spadku ok. 0,6% od lokalnego szczytu i pierwszej oznace odbicia |
| Kontrola | co 15 s |
| Ponowny zakup po sprzedaży z zyskiem | po ok. 1 min, bez czekania na spadek (przez 30 min) |
| Po stop lossie | brak szybkiego powrotu, czeka na normalny sygnał wejścia |
| Skarbiec | 10% zysku odkładane (licznik w programie) |
| Dzienny limit straty | 3% kapitału |
| Stop całkowity | 8% kapitału od szczytu wyniku bota |

Bot nigdy nie zainwestuje więcej niż zadeklarowany kapitał, nawet jeśli na koncie jest więcej gotówki.
Limity strat liczone są od **wyniku bota**, więc nie reagują na wahania innych Twoich pozycji.

Ustawienia zaawansowane (⚙) i gotowe profile (🎯) przełączają program w tryb ręczny.
Kliknięcie **ZASTOSUJ** przy kapitale przywraca automat.

## Funkcje

- tryb **DEMO** (symulacja na prawdziwych cenach, bez ryzyka) i **LIVE** (osobne potwierdzenie)
- ceny na żywo z Yahoo Finance (nieoficjalne, możliwe opóźnienia)
- okno godzin handlu, filtr trendu SMA50 (opcjonalny), globalne zabezpieczenia
- statystyki, historia transakcji (`transakcje.csv`), dziennik zdarzeń, backtest na ostatnim roku
- ręczne zlecenia KUP / SPRZEDAJ z potwierdzeniem
- powiadomienia SMS przez Twilio (opcjonalnie)
- klucze API trzymane tylko w pamięci, nigdy w plikach konfiguracyjnych

## Uruchomienie

Wymagany Python 3.9+ z Tkinter (w instalatorze Windows jest domyślnie).

```bash
python trading212_autobot.py
```

1. W Trading 212: *Ustawienia → API* wygeneruj klucz (uprawnienia: odczyt portfela, pozycje, zlecenia).
2. Wpisz **API Key** i **API Secret**, kliknij **ODCZYTAJ PORTFEL**.
3. Ustaw **KAPITAŁ DO GRY** (w LIVE nie może przekraczać wolnej gotówki).
4. Wybierz tryb **DEMO** lub **LIVE** i kliknij **URUCHOM BOTA**.

Dane programu (stan, dziennik, transakcje) leżą w `%APPDATA%\Trading212AutoBot` (Windows)
lub w katalogu domowym (Linux/macOS).

## Testy

```bash
python -m unittest discover -s tests -v
```

## Ograniczenia

- Trading 212 Public API nie obsługuje CFD. Panel CFD jest tylko informacyjny.
- Limity API T212: bot odpytuje konto i pozycje co 15 s, co mieści się w limitach.
- Zlecenia rynkowe mogą być wykonane po innej cenie niż widoczna.
- Tickery ETF-ów z listy szybkiego wyboru zweryfikuj w T212 przed pierwszym zakupem.

## Licencja

MIT, patrz [LICENSE](LICENSE).

## Podgląd interfejsu

Wizualny podgląd koncepcyjny znajduje się w `docs/interfejs-podglad.png`.

## Bezpieczeństwo kluczy

Wpisuj API Key i API Secret bezpośrednio w oknie programu. Program nie zapisuje ich w `config.json`.
Nie umieszczaj kluczy w repozytorium GitHub ani w zgłoszeniach błędów. Szczegóły: [SECURITY.md](SECURITY.md).
