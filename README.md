# Monitor cen lotow Ryanair (WRO <-> PMO)

Projekt sprawdza dwa razy dziennie (przez GitHub Actions) najtansza cene lotu na wybranej trasie
i w wybranych datach, korzystajac z nieoficjalnego, publicznego endpointu "fare finder" Ryanaira
(`/api/farfnd/v4/oneWayFares/{origin}/{destination}/cheapestPerDay`). Gdy suma cen (tam + powrot)
spadnie pod ustalony prog albo pobije dotychczasowe historyczne minimum, wysylane jest powiadomienie
przez [ntfy.sh](https://ntfy.sh).

**Uwaga:** cena pochodzi z kalendarza najtanszych taryf i jest to cena bez bagazu rejestrowanego
i bez dodatkowych oplat (np. za wybor miejsca). Rzeczywista cena przy rezerwacji moze byc wyzsza -
link w powiadomieniu pozwala to zweryfikowac recznie.

## Jak to dziala

1. `check_prices.py` czyta liste lotow z `config.json` i sprawdza je po kolei.
2. Pobiera (z ponownymi probami przy 429/5xx) kalendarz cen dla miesiaca wylotu i miesiaca powrotu.
3. Jesli dana data nie wystepuje w kalendarzu albo jest oznaczona jako niedostepna/wyprzedana -
   skrypt konczy sie komunikatem informacyjnym i kodem wyjscia 0 (to nie jest blad - oznacza, ze
   trasa/termin nie sa jeszcze w sprzedazy albo Ryanair nie lata na tej trasie).
4. Jesli ceny sa dostepne - dopisuje wiersz do pliku historii `data/<ORIGIN>-<DEST>_<wylot>_<powrot>.csv` (np. `data/WRO-PMO_2027-05-22_2027-05-30.csv`) i porownuje sume cen z progiem
   oraz z historycznym minimum.
5. Jesli trzeba wyslac alert - robi POST do `https://ntfy.sh/<NTFY_TOPIC>`.
6. Workflow GitHub Actions commituje pliki historii w `data/`, jesli sie zmienily.

## Konfiguracja secreta NTFY_TOPIC

1. Wejdz w ustawienia repozytorium na GitHubie: **Settings -> Secrets and variables -> Actions**.
2. Kliknij **New repository secret**.
3. Nazwa: `NTFY_TOPIC`, wartosc: dowolny unikalny, trudny do odgadniecia ciag (np.
   `ryr-wro-pmo-8f3a1c`). Temat w ntfy.sh jest publiczny - kto zna nazwe tematu, moze czytac
   powiadomienia, wiec nie uzywaj oczywistej nazwy.
4. Zapisz.

## Subskrypcja tematu w aplikacji ntfy

1. Zainstaluj aplikacje **ntfy** ([Android](https://play.google.com/store/apps/details?id=io.heckel.ntfy),
   [iOS](https://apps.apple.com/us/app/ntfy/id1625396347)) albo uzywaj przegladarki na
   `https://ntfy.sh/<nazwa-tematu>`.
2. W aplikacji dodaj subskrypcje z taka sama nazwa tematu, jaka wpisales w secret `NTFY_TOPIC`.
3. Od tej pory powiadomienia wyslane przez workflow beda trafiac na telefon/przegladarke.

## Loty, daty i progi cen

Wszystko w `config.json`: wspolne ustawienia na gorze i lista monitorowanych lotow w `flights`.
Kazdy lot dziedziczy wspolne ustawienia i moze je nadpisac (np. wlasny `price_threshold`).

```json
{
  "adults": 1,
  "currency": "PLN",
  "price_threshold": 700,
  "ryanair_trip_url": "...",
  "flights": [
    { "origin": "WRO", "destination": "PMO", "outbound_date": "2027-05-22", "return_date": "2027-05-30" },
    { "origin": "WRO", "destination": "CTA", "outbound_date": "2027-05-22", "return_date": "2027-05-29",
      "price_threshold": 650 }
  ]
}
```

- `origin` / `destination` - kody IATA lotnisk (3 litery).
- `outbound_date` / `return_date` - format `YYYY-MM-DD`.
- `currency` - np. `EUR` lub `PLN` - zmien, jesli chcesz inna walute (endpoint farfnd zwykle
  wspiera wiele walut, ale warto sprawdzic lokalnie, czy dla danego rynku dziala poprawnie).
- `price_threshold` - prog w podanej walucie, poniewaz suma cena tam+powrot jest z nim porownywana.
- `adults` - informacyjnie (fare finder zawsze zwraca najtansza taryfe per osoba, nie mnozy przez
  liczbe pasazerow).

Kazdy lot ma osobny plik historii `data/<ORIGIN>-<DEST>_<wylot>_<powrot>.csv`, osobne alerty
i osobny kafelek na dashboardzie. Blad jednego lotu nie przerywa sprawdzania pozostalych
(poza blokada 403/429 - wtedy skrypt konczy prace, zeby nie dokladac zapytan).

Po zmianie commituj plik normalnie - workflow uzyje nowych wartosci przy nastepnym uruchomieniu.

## Lokalny test (--dry-run)

```bash
pip install -r requirements.txt
python check_prices.py --dry-run
```

Tryb `--dry-run`:
- nie zapisuje nic do pliku historii w `data/`,
- nie wysyla powiadomienia ntfy (nawet jesli `NTFY_TOPIC` jest ustawiony),
- wypisuje na stdout aktualne ceny oraz informacje, czy alert zostalby wyslany.

Zwykle uruchomienie (z zapisem i powiadomieniem) wymaga ustawienia zmiennej srodowiskowej:

```bash
export NTFY_TOPIC=twoj-temat-ntfy   # Linux/macOS
python check_prices.py
```

## Co robic przy 403/429

Skrypt przy kazdej odpowiedzi innej niz 200 wypisuje w logu (stderr):
- kod statusu HTTP i URL,
- wybrane naglowki odpowiedzi: `Server`, `Retry-After`, `CF-Ray`, `Content-Type`,
- pierwsze ~500 znakow body.

Jak to czytac:

- **403 bez strony wyzwania (challenge) i z naglowkami CDN (np. `Server: cloudflare`, `CF-Ray`
  obecny)** - to najpewniej blokada po adresie IP. GitHub Actions uzywa adresow IP data center,
  ktore Ryanair (lub jego CDN) czesto blokuje. **Skrypt w tej sytuacji konczy sie bledem i NIE
  probuje niczego obchodzic** (zadnych proxy, podszywania sie pod TLS fingerprint przegladarki,
  headless browsera). Jedyne sensowne wyjscie to przeniesc uruchamianie na maszyne z "zwyklym"
  adresem IP - np. Raspberry Pi albo maly VPS - i wywolywac skrypt z crona.
- **429** - to limit czestotliwosci zapytan. Skrypt sam probuje ponownie z exponential backoff
  (start 2 s, podwajanie, max 5 prob) i respektuje naglowek `Retry-After`, jesli jest obecny. Jesli
  429 utrzymuje sie po 5 probach, workflow zakonczy sie bledem - sprawdz w logach, czy `Retry-After`
  nie wskazuje duzo dluzszego czasu oczekiwania niz zalozony w skrypcie.
- **404/400** - zwykle oznacza, ze endpoint `farfnd` zmienil format albo adres. Sprawdz body
  odpowiedzi w logu i ewentualnie zaktualizuj URL/parametry w `check_prices.py`.
- **5xx** - problem po stronie Ryanaira, skrypt ponawia automatycznie jak przy 429.

### Przeniesienie na Raspberry Pi / VPS z cronem

1. Skopiuj repozytorium (`git clone ...`) na urzadzenie.
2. Zainstaluj zaleznosci: `pip install -r requirements.txt` (najlepiej w wirtualnym srodowisku).
3. Ustaw zmienna `NTFY_TOPIC` w srodowisku, np. w pliku `.env` wczytywanym przed uruchomieniem, albo
   wpisz ja na stale w crontabie (nie w kodzie!).
4. Dodaj wpis do crontaba (`crontab -e`), np.:

   ```
   17 6 * * * cd /home/pi/ryr-app && NTFY_TOPIC=twoj-temat /usr/bin/python3 check_prices.py >> /home/pi/ryr-app/cron.log 2>&1
   43 18 * * * cd /home/pi/ryr-app && NTFY_TOPIC=twoj-temat /usr/bin/python3 check_prices.py >> /home/pi/ryr-app/cron.log 2>&1
   ```

5. Pamietaj o `git pull` oraz recznym commitowaniu/pushowaniu pliku historii w `data/`, jesli chcesz
   trzymac historie takze w repozytorium (albo zostaw CSV tylko lokalnie na urzadzeniu).
6. Mozesz wylaczyc harmonogram w GitHub Actions (usunac/zakomentowac sekcje `schedule` w
   `.github/workflows/check-prices.yml`), zostawiajac `workflow_dispatch` do rocznych testow recznych.

## Dashboard (GitHub Pages)

`index.html` to statyczny dashboard: dla kazdego lotu z `data/flights.json` pokazuje kafelek
z aktualna cena, wykresem trendu, minimum/maksimum, progiem alertu i ostatnimi zmianami ceny.
`data/flights.json` aktualizuje `check_prices.py` przy kazdym zapisie odczytu, wiec nowy lot
(po zmianie `config.json`) sam pojawi sie na dashboardzie.

Wlaczenie: Settings -> Pages -> Source: "Deploy from a branch", branch `main`, folder `/ (root)`.
Dashboard bedzie pod adresem `https://<uzytkownik>.github.io/<repo>/`.

Lokalnie: `python -m http.server` w katalogu repo i otworz `http://localhost:8000/`
(bezposrednie otwarcie pliku z dysku nie zadziala - przegladarka blokuje wczytanie CSV).

Strona ma meta tag `noindex` (wyszukiwarki jej nie indeksuja) oraz `robots.txt` blokujacy
crawlery. To nie jest kontrola dostepu - kazdy, kto zna adres, moze ja otworzyc.

### Instalacja jako appka na iPhonie (PWA)

Otworz adres dashboardu w **Safari** -> przycisk Udostepnij -> "Do ekranu poczatkowego".
Appka otwiera sie na pelnym ekranie, bez paska Safari. Dane odswieza przycisk "Odswiez"
oraz automatycznie po powrocie do appki (jesli minelo >5 min). Bez internetu pokazuje
ostatnio wczytane ceny (cache w `sw.js`). Ikony w `icons/`.

## Struktura projektu

```
check_prices.py                      # glowny skrypt
config.json                          # lista lotow, daty, progi
requirements.txt                     # zaleznosci Pythona
data/flights.json                    # lista monitorowanych lotow (dla dashboardu)
data/WRO-PMO_2027-05-22_2027-05-30.csv  # historia odczytow dla lotu (nazwa z config.json, tworzona automatycznie)
.github/workflows/check-prices.yml   # harmonogram GitHub Actions
index.html                           # dashboard cen (GitHub Pages)
manifest.webmanifest, sw.js, icons/  # PWA: instalacja na telefonie, praca offline
```
