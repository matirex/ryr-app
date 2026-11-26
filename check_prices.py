#!/usr/bin/env python3
"""Sprawdza ceny lotow Ryanair (nieoficjalny endpoint farfnd) i wysyla alert przez ntfy.sh,
gdy cena spadnie pod prog z config.json albo pobije historyczne minimum z pliku historii w data/ (np. data/WRO-PMO_2027-05-22_2027-05-30.csv)."""

import argparse
import csv
import json
import os
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
DATA_DIR = BASE_DIR / "data"
MANIFEST_PATH = DATA_DIR / "flights.json"
CSV_FIELDS = [
    "timestamp_utc",
    "outbound_date",
    "return_date",
    "price_outbound",
    "price_return",
    "price_total",
    "currency",
]

FARFND_URL_TEMPLATE = "https://www.ryanair.com/api/farfnd/v4/oneWayFares/{origin}/{destination}/cheapestPerDay"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
)
REQUEST_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.ryanair.com/pl/pl/",
}
REQUEST_TIMEOUT_SECONDS = 15
MAX_ATTEMPTS = 5
INITIAL_BACKOFF_SECONDS = 2


class FetchError(Exception):
    """Trwaly blad pobierania danych z Ryanair (po wyczerpaniu ponownych prob albo przy 403/404/400)."""


class BlockedError(FetchError):
    """Zapytanie zablokowane (403) - prawdopodobnie IP datacenter GitHub Actions jest blokowane."""


def log_response_diagnostics(resp: requests.Response) -> None:
    headers_of_interest = ["Server", "Retry-After", "CF-Ray", "Content-Type"]
    headers_snapshot = {h: resp.headers.get(h) for h in headers_of_interest if resp.headers.get(h)}
    body_preview = resp.text[:500] if resp.text else ""
    print(f"[DIAG] status={resp.status_code} url={resp.url}", file=sys.stderr)
    print(f"[DIAG] response headers: {headers_snapshot}", file=sys.stderr)
    print(f"[DIAG] body preview (first 500 chars): {body_preview!r}", file=sys.stderr)


def fetch_with_retry(session: requests.Session, url: str, params: dict) -> requests.Response:
    delay = INITIAL_BACKOFF_SECONDS
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            resp = session.get(url, params=params, headers=REQUEST_HEADERS, timeout=REQUEST_TIMEOUT_SECONDS)
        except requests.RequestException as exc:
            print(f"[DIAG] request exception on attempt {attempt}/{MAX_ATTEMPTS}: {exc}", file=sys.stderr)
            if attempt == MAX_ATTEMPTS:
                raise FetchError(f"Request do {url} nie powiodl sie po {MAX_ATTEMPTS} probach: {exc}") from exc
            time.sleep(delay + random.uniform(0, 1))
            delay *= 2
            continue

        if resp.status_code == 200:
            return resp

        log_response_diagnostics(resp)

        if resp.status_code == 403:
            raise BlockedError(
                "Otrzymano HTTP 403 (Forbidden). Prawdopodobnie adres IP uzywany przez GitHub Actions "
                "jest blokowany przez Ryanair (typowe dla IP datacenter). Skrypt NIE probuje obchodzic "
                "zabezpieczen (brak proxy / spoofingu TLS / headless browsera). Uruchom skrypt z domowego "
                "lacza, np. na Raspberry Pi lub VPS z cronem - patrz README, sekcja 'Co robic przy 403/429'."
            )

        if resp.status_code == 429 or 500 <= resp.status_code < 600:
            if attempt == MAX_ATTEMPTS:
                break
            retry_after = resp.headers.get("Retry-After")
            if retry_after is not None:
                try:
                    wait = float(retry_after)
                except ValueError:
                    wait = delay
            else:
                wait = delay
            wait += random.uniform(0, 1)
            print(
                f"[DIAG] status {resp.status_code}, retrying in {wait:.1f}s "
                f"(attempt {attempt}/{MAX_ATTEMPTS})",
                file=sys.stderr,
            )
            time.sleep(wait)
            delay *= 2
            continue

        raise FetchError(
            f"Nieoczekiwany status HTTP {resp.status_code} dla {url}. Mozliwe, ze endpoint sie zmienil "
            f"(sprawdz diagnostyke powyzej)."
        )

    raise FetchError(
        f"Wyczerpano {MAX_ATTEMPTS} prob dla {url} (ostatni status: {resp.status_code}, 429/5xx)."
    )


def extract_price_for_day(payload: dict, date_str: str):
    """Zwraca (price_value, available: bool) albo (None, False) jesli dnia nie znaleziono / nieoczekiwana struktura."""
    try:
        fares = payload["outbound"]["fares"]
    except (KeyError, TypeError) as exc:
        raise FetchError(
            f"Nieoczekiwany format odpowiedzi farfnd (brak outbound.fares): {exc}. "
            f"Fragment odpowiedzi: {json.dumps(payload)[:500]}"
        ) from exc

    for entry in fares:
        day = entry.get("day") or (entry.get("arrivalDate") or "")[:10]
        if day != date_str:
            continue
        if entry.get("unavailable") or entry.get("soldOut"):
            return None, False
        price = entry.get("price")
        if not price or price.get("value") is None:
            return None, False
        return float(price["value"]), True

    # Dzien nie wystepuje w ogole w kalendarzu miesiaca -> na razie niedostepny / poza horyzontem sprzedazy.
    return None, False


def get_cheapest_price(session: requests.Session, origin: str, destination: str, date_str: str, currency: str):
    month_start = date_str[:7] + "-01"
    url = FARFND_URL_TEMPLATE.format(origin=origin, destination=destination)
    params = {"outboundMonthOfDate": month_start, "currency": currency}
    resp = fetch_with_retry(session, url, params)
    try:
        payload = resp.json()
    except ValueError as exc:
        raise FetchError(f"Odpowiedz z {url} nie jest poprawnym JSON-em: {exc}") from exc
    return extract_price_for_day(payload, date_str)


def history_path(config: dict) -> Path:
    """Plik historii dla konkretnego lotu, np. data/WRO-PMO_2027-05-22_2027-05-30.csv."""
    name = f"{config['origin']}-{config['destination']}_{config['outbound_date']}_{config['return_date']}.csv"
    return DATA_DIR / name


def read_history(csv_path: Path):
    if not csv_path.exists():
        return []
    with csv_path.open("r", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_history(csv_path: Path, row: dict) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow(row)


def update_manifest(config: dict, csv_path: Path) -> None:
    """Dopisuje/aktualizuje lot w data/flights.json - z tej listy korzysta dashboard (index.html)."""
    flights = json.loads(MANIFEST_PATH.read_text(encoding="utf-8")) if MANIFEST_PATH.exists() else []
    entry = {
        "file": csv_path.relative_to(BASE_DIR).as_posix(),
        "origin": config["origin"],
        "destination": config["destination"],
        "outbound_date": config["outbound_date"],
        "return_date": config["return_date"],
        "currency": config["currency"],
        "price_threshold": config["price_threshold"],
    }
    flights = [f for f in flights if f.get("file") != entry["file"]] + [entry]
    # Kolejnosc kafelkow na dashboardzie = kolejnosc lotow w config.json.
    # Loty usuniete z config.json (zostaje im historia) laduja na koncu.
    order = {history_path(f).relative_to(BASE_DIR).as_posix(): i for i, f in enumerate(load_flights())}
    flights.sort(key=lambda f: order.get(f["file"], len(order)))
    MANIFEST_PATH.write_text(json.dumps(flights, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def send_ntfy_alert(topic: str, title: str, message: str) -> None:
    resp = requests.post(
        f"https://ntfy.sh/{topic}",
        data=message.encode("utf-8"),
        headers={
            "Title": title,
            "Priority": "high",
            "Tags": "airplane,moneybag",
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()


def build_ryanair_link(config: dict) -> str:
    template = config.get("ryanair_trip_url", "")
    return template.format(
        outbound_date=config["outbound_date"],
        return_date=config["return_date"],
        origin=config["origin"],
        destination=config["destination"],
    )


def load_flights() -> list:
    """Czyta config.json: wspolne ustawienia na gorze + lista "flights".
    Kazdy lot dziedziczy wspolne ustawienia i moze je nadpisac (np. price_threshold)."""
    raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    defaults = {k: v for k, v in raw.items() if k != "flights"}
    return [{**defaults, **flight} for flight in raw["flights"]]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Nie zapisuje do CSV i nie wysyla powiadomienia ntfy - tylko wypisuje wynik.",
    )
    args = parser.parse_args()

    session = requests.Session()
    exit_code = 0
    for i, config in enumerate(load_flights()):
        if i:
            time.sleep(random.uniform(2.0, 5.0))
        print(f"=== {config['origin']}-{config['destination']} {config['outbound_date']} / {config['return_date']} ===")
        try:
            exit_code = max(exit_code, check_flight(session, config, args.dry_run))
        except BlockedError as exc:
            # Blokada dotyczy calego ruchu do Ryanair - nie probujemy kolejnych lotow.
            print(f"BLAD: {exc}", file=sys.stderr)
            return 1
        except FetchError as exc:
            print(f"BLAD: {exc}", file=sys.stderr)
            exit_code = 1
    return exit_code


def check_flight(session: requests.Session, config: dict, dry_run: bool) -> int:
    origin = config["origin"]
    destination = config["destination"]
    outbound_date = config["outbound_date"]
    return_date = config["return_date"]
    currency = config["currency"]
    threshold = config["price_threshold"]
    csv_path = history_path(config)

    price_out, out_available = get_cheapest_price(session, origin, destination, outbound_date, currency)
    time.sleep(random.uniform(1.0, 3.0))
    price_ret, ret_available = get_cheapest_price(session, destination, origin, return_date, currency)

    if not out_available or not ret_available:
        print(
            f"Loty na trasie {origin}-{destination} w terminie {outbound_date} / {return_date} "
            f"nie sa jeszcze w sprzedazy albo trasa nie jest obslugiwana w kalendarzu Ryanair. "
            f"Brak alertu, brak zapisu do historii. To nie jest blad."
        )
        return 0

    price_total = round(price_out + price_ret, 2)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")

    history = [r for r in read_history(csv_path) if r["currency"] == currency]
    prev_min = min((float(r["price_total"]) for r in history), default=None)
    last_sum = float(history[-1]["price_total"]) if history else None

    print(
        f"{origin}->{destination} {outbound_date} / {destination}->{origin} {return_date}: "
        f"{price_out:.2f} + {price_ret:.2f} = {price_total:.2f} {currency} "
        f"(prog={threshold} {currency}, poprzednie minimum={prev_min})"
    )
    print("Uwaga: cena to najtansza taryfa bez bagazu i dodatkowych oplat.")

    should_alert = price_total < threshold or (prev_min is not None and price_total < prev_min)
    if should_alert and last_sum is not None and price_total == last_sum:
        should_alert = False
        print("Cena nie zmienila sie od ostatniego sprawdzenia - alert pominiety (brak duplikatu).")

    if dry_run:
        print("[--dry-run] Pominieto zapis do CSV i wyslanie powiadomienia ntfy.")
        print(f"[--dry-run] Alert bylby wyslany: {should_alert}")
        return 0

    append_history(
        csv_path,
        {
            "timestamp_utc": timestamp,
            "outbound_date": outbound_date,
            "return_date": return_date,
            "price_outbound": f"{price_out:.2f}",
            "price_return": f"{price_ret:.2f}",
            "price_total": f"{price_total:.2f}",
            "currency": currency,
        }
    )
    update_manifest(config, csv_path)

    if should_alert:
        topic = os.environ.get("NTFY_TOPIC")
        if not topic:
            print("BLAD: brak zmiennej srodowiskowej NTFY_TOPIC - nie moge wyslac alertu.", file=sys.stderr)
            return 1
        link = build_ryanair_link(config)
        reason = "spadek pod prog" if price_total < threshold else "nowe historyczne minimum"
        title = f"Ryanair {origin}-{destination}: {price_total:.2f} {currency} ({reason})"
        prev_min_line = (
            f"Poprzednie minimum: {prev_min:.2f} {currency}\n"
            if prev_min is not None
            else "Poprzednie minimum: brak danych (pierwszy odczyt)\n"
        )
        message = (
            f"Trasa: {origin} -> {destination} -> {origin}\n"
            f"Wylot: {outbound_date}\n"
            f"Powrot: {return_date}\n"
            f"Cena tam: {price_out:.2f} {currency}\n"
            f"Cena powrot: {price_ret:.2f} {currency}\n"
            f"Suma: {price_total:.2f} {currency}\n"
            f"Prog alertu: {threshold:.2f} {currency}\n"
            f"{prev_min_line}"
            "Uwaga: to najtansza taryfa bez bagazu i dodatkowych oplat.\n"
            f"Sprawdz recznie: {link}"
        )
        send_ntfy_alert(topic, title, message)
        print("Alert ntfy wyslany.")
    else:
        print("Brak powodu do alertu.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
