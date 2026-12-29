import json
import os
import re
from pathlib import Path
from urllib.parse import urlencode
from bs4 import BeautifulSoup
from curl_cffi import requests

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

CHECKIN = "2026-12-31"
CHECKOUT = "2027-01-03"
ADULTS = 2
CHILD_AGES = [16, 13]
MIN_SCORE_BOOKING = 8.0
MIN_SCORE_AIRBNB = 4.6

STATE_FILE = Path("precios.json")


def build_booking_url() -> str:
    params = [
        ("ss", "Madrid Centro, Madrid, España"),
        ("checkin", CHECKIN),
        ("checkout", CHECKOUT),
        ("group_adults", str(ADULTS)),
        ("group_children", str(len(CHILD_AGES))),
        ("no_rooms", "1"),
        ("selected_currency", "EUR"),
        ("order", "review_score_and_price"),
        ("nflt", "privacy_type=3;property_type=201;roomfacility=999;review_score=80"),
    ]
    for age in CHILD_AGES:
        params.append(("age", str(age)))
    return f"https://booking.com?{urlencode(params)}"


def build_airbnb_url() -> str:
    params = {
        "checkin": CHECKIN,
        "checkout": CHECKOUT,
        "adults": str(ADULTS),
        "children": str(len(CHILD_AGES)),
        "room_types[]": "Entire home/apt",
        "amenities[]": "8",
        "min_bedrooms": "1",
        "currency": "EUR",
        "locale": "es",
    }
    return (
        "https://airbnb.es?"
        f"{urlencode(params)}"
    )


def parse_price_eur(text: str) -> int | None:
    cleaned = text.replace("\xa0", " ").replace(".", "").replace(",", "")
    match = re.search(r"(\d{2,5})", cleaned)
    return int(match.group(1)) if match else None


def fetch_booking() -> dict[str, dict]:
    url = build_booking_url()
    results: dict[str, dict] = {}
    resp = requests.get(
        url,
        impersonate="chrome124",
        headers={"Accept-Language": "es-ES,es;q=0.9"},
        timeout=30,
    )
    if resp.status_code != 200:
        print(f"Booking devolvió estado {resp.status_code}")
        return results

    soup = BeautifulSoup(resp.text, "html.parser")
    for card in soup.select('[data-testid="property-card"]')[:15]:
        title_el = card.select_one('[data-testid="title"]')
        price_el = card.select_one('[data-testid="price-and-discounted-price"]')
        score_el = card.select_one('[data-testid="review-score"]')
        link_el = card.select_one('a[data-testid="title-link"]')
        if not (title_el and price_el and link_el):
            continue

        score_num = None
        if score_el:
            m = re.search(r"(\d+[.,]\d+)", score_el.get_text(" ", strip=True))
            if m:
                score_num = float(m.group(1).replace(",", "."))
        if score_num is not None and score_num < MIN_SCORE_BOOKING:
            continue

        price = parse_price_eur(price_el.get_text(" ", strip=True))
        if not price:
            continue

        href = link_el.get("href", "").split("?")[0]
        key = f"booking:{href or title_el.get_text(strip=True)}"
        results[key] = {
            "plataforma": "Booking",
            "nombre": title_el.get_text(" ", strip=True),
            "precio": price,
            "nota": score_num,
            "url": href or url,
        }
    return results


def fetch_airbnb() -> dict[str, dict]:
    url = build_airbnb_url()
    results: dict[str, dict] = {}
    resp = requests.get(
        url,
        impersonate="chrome124",
        headers={"Accept-Language": "es-ES,es;q=0.9"},
        timeout=30,
    )
    if resp.status_code != 200:
        print(f"Airbnb devolvió estado {resp.status_code}")
        return results

    soup = BeautifulSoup(resp.text, "html.parser")
    for card in soup.select('[itemprop="itemListElement"]')[:15]:
        link_el = card.select_one('a[href*="/rooms/"]')
        if not link_el:
            continue
        room_path = link_el.get("href", "").split("?")[0]
        full_url = (
            f"https://airbnb.es{room_path}"
            if room_path.startswith("/")
            else room_path
        )
        card_text = card.get_text(" | ", strip=True)
        price_match = re.search(r"(\d[\d.\s]{1,6})\s*€", card_text)
        if not price_match:
            continue
        price = parse_price_eur(price_match.group(1))
        if not price:
            continue

        rating_match = re.search(r"([45][.,]\d{1,2})\s*\(", card_text)
        score_num = (
            float(rating_match.group(1).replace(",", ".")) if rating_match else None
        )
        if score_num is not None and score_num < MIN_SCORE_AIRBNB:
            continue

        title_el = card.select_one('[data-testid="listing-card-title"]')
        name = (
            title_el.get_text(" ", strip=True)
            if title_el
            else f"Apartamento {room_path.split('/')[-1]}"
        )
        results[f"airbnb:{room_path}"] = {
            "plataforma": "Airbnb",
            "nombre": name,
            "precio": price,
            "nota": score_num,
            "url": full_url,
        }
    return results


def send_telegram(text: str) -> None:
    host = "api." + "telegram.org"
    endpoint = "https://" + host + "/bot" + TELEGRAM_TOKEN.strip() + "/sendMessage"
    for start in range(0, len(text), 3800):
        resp = requests.post(
            endpoint,
            json={
                "chat_id": TELEGRAM_CHAT_ID.strip(),
                "text": text[start : start + 3800],
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        resp.raise_for_status()


def load_previous() -> dict[str, dict]:
    if not STATE_FILE.exists():
        return {}
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def save_current(data: dict[str, dict]) -> None:
    STATE_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def main() -> None:
    previous = load_previous()
    current: dict[str, dict] = {}
    errors: list[str] = []

    for label, fn in (("Booking", fetch_booking), ("Airbnb", fetch_airbnb)):
        try:
            current.update(fn())
        except Exception as exc:
            errors.append(f"{label}: {exc}")

    if not current:
        send_telegram(
            "Revisión Madrid Centro (31 dic 2026 - 3 ene 2027): "
            "no se pudieron leer resultados en esta pasada.\n"
            f"Booking: {build_booking_url()}\n"
            f"Airbnb: {build_airbnb_url()}"
            + (f"\nErrores: {'; '.join(errors)}" if errors else "")
        )
        return

    drops: list[str] = []
    listing_lines: list[str] = []

    ordered = sorted(current.items(), key=lambda kv: kv[1]["precio"])
    for key, item in ordered:
        old_price = previous.get(key, {}).get("precio")
        new_price = item["precio"]
        nota_txt = f" | Nota: {item['nota']}" if item.get("nota") else ""
        if old_price is not None and new_price < old_price:
            diff = old_price - new_price
            drops.append(
                f"BAJADA (-{diff} €): [{item['plataforma']}] {item['nombre']} -> "
                f"{new_price} € (antes {old_price} €){nota_txt}\n{item['url']}"
            )
            estado = f"BAJA -{diff} € (antes {old_price} €)"
        elif old_price is None:
            estado = "NUEVO"
        elif new_price > old_price:
            estado = f"SUBE +{new_price - old_price} € (antes {old_price} €)"
        else:
            estado = "Sin cambio"

        listing_lines.append(
            f"- [{item['plataforma']}] {item['nombre']}: {new_price} € ({estado}){nota_txt}\n  {item['url']}"
        )

    header = (
        "Apartamentos Madrid Centro (31/12/2026 - 03/01/2027)\n"
        "2 adultos + 2 menores (16 y 13 años) | Entero con cocina\n"
    )
    parts = [header]
    if drops:
        parts.append("BAJADAS DETECTADAS:\n" + "\n".join(drops) + "\n")
    parts.append("PRECIOS ACTUALES:\n" + "\n".join(listing_lines[:16]))
    if errors:
        parts.append("\nAvisos: " + "; ".join(errors))

    send_telegram("\n".join(parts))

    merged = dict(previous)
    merged.update(current)
    save_current(merged)


if __name__ == "__main__":
    main()
