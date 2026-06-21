"""
Vin Pris Monitor
Tjekker priser på udvalgte vine/producenter og sender email ved prisfald.

To overvågningstyper:
1. ENKELT VIN  — fast URL + fast pris-grænse (fx Meursault Pierre Morey)
2. PRODUCENT   — gennemsøger flere webshops for alle vine fra en producent,
                 og giver besked ved ENHVER rabat (sammenlignet med sidst kendte pris,
                 eller hvis shoppen selv markerer varen som nedsat)
"""

import json
import os
import re
import smtplib
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests
from bs4 import BeautifulSoup

# ──────────────────────────────────────────────
# KONFIGURATION — ret disse værdier
# ──────────────────────────────────────────────

EMAIL_AFSENDER     = os.environ.get("EMAIL_AFSENDER", "din@gmail.com")
EMAIL_MODTAGER     = os.environ.get("EMAIL_MODTAGER", "din@gmail.com")
EMAIL_ADGANGSKODE  = os.environ.get("EMAIL_ADGANGSKODE", "")   # App-adgangskode fra Gmail

PRIS_HISTORIK_FIL = "pris_historik.json"  # Gemmer sidst kendte priser mellem kørsler

# ─── Type 1: Enkelte navngivne vine med fast pris-grænse ───
VINE = [
    {
        "navn": "2020 Meursault, Pierre Morey",
        "url": "https://www.lespritduvin.dk/products/meursault-pierre-morey-2020",
        "butik": "L'Esprit du Vin",
        "max_pris": 800,
        "nuvaerende_pris": 870,
    },
]

# ─── Type 2: Producenter — overvåg ALLE vine, besked ved ENHVER rabat ───
PRODUCENTER = [
    {
        "navn": "Philippe Bouzereau",
        "shops": [
            {"butik": "DH Wines",       "kollektion_url": "https://dhwines.dk/collections/philippe-bouzereau"},
            {"butik": "Uhrskov Vine",   "kollektion_url": "https://www.uhrskov-vine.dk/produkter/vin/producent/frankrig-producent/domaine-philippe-bouzereau"},
            {"butik": "Uhrskov Vine",   "kollektion_url": "https://www.uhrskov-vine.dk/produkter/vin/producent/frankrig-producent/domaine-philippe-bouzereau-90"},
            {"butik": "Falkensten Vin", "kollektion_url": "https://www.falkenstenvin.dk/shop/93-vine/?manufacturer=Domaine+Philippe+Bouzereau"},
            {"butik": "Oxholm Vin",     "kollektion_url": "https://oxholm-vin.dk/produkt-kategori/frankrig/bourgogne/philippe-bouzereau"},
            {"butik": "Vinoble",        "kollektion_url": "https://vinoble.dk/?s=bouzereau"},
        ],
    },
]

# ──────────────────────────────────────────────
# PRIS-UDTRÆK (scraping)
# ──────────────────────────────────────────────

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    )
}


def parse_pris(tekst: str) -> float | None:
    tekst = tekst.replace(".", "").replace(",", ".").replace("\xa0", "")
    match = re.search(r"\d+(?:\.\d+)?", tekst)
    if match:
        return float(match.group())
    return None


def hent_pris(url: str) -> float | None:
    try:
        json_url = url.rstrip("/") + ".json"
        r = requests.get(json_url, headers=HEADERS, timeout=15)
        if r.status_code == 200:
            data = r.json()
            pris_øre = data["product"]["variants"][0]["price"]
            return float(pris_øre)
    except Exception:
        pass

    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        for selektor in ['[class*="price"]', '[class*="Price"]', '[itemprop="price"]', "span.money"]:
            for el in soup.select(selektor):
                pris = parse_pris(el.get_text(strip=True))
                if pris:
                    return pris
    except Exception as e:
        print(f"  ⚠️  Kunne ikke hente {url}: {e}")

    return None


def hent_produkter_fra_kollektion(kollektion_url: str, butik: str) -> list[dict]:
    produkter = []
    try:
        r = requests.get(kollektion_url, headers=HEADERS, timeout=20)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")

        produkt_links = set()
        for a in soup.select("a[href]"):
            href = a.get("href", "")
            if any(nøgle in href.lower() for nøgle in ["/products/", "/produkt/", "/vare/", "/shop/"]):
                if href.startswith("/"):
                    base = re.match(r"https?://[^/]+", kollektion_url).group()
                    href = base + href
                produkt_links.add(href)

        for link in produkt_links:
            navn = link.rstrip("/").split("/")[-1].replace("-", " ").title()
            produkter.append({"navn": navn, "url": link, "butik": butik})

    except Exception as e:
        print(f"  ⚠️  Kunne ikke gennemsøge {kollektion_url}: {e}")

    return produkter


def hent_pris_med_evt_foerpris(url: str) -> dict | None:
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        tekst = soup.get_text(" ", strip=True)

        match = re.search(
            r"oprindelige pris var:?\s*([\d.,]+)\s*kr.*?aktuelle pris er:?\s*([\d.,]+)\s*kr",
            tekst, re.IGNORECASE
        )
        if match:
            foerpris = parse_pris(match.group(1))
            nupris = parse_pris(match.group(2))
            return {"pris": nupris, "foerpris": foerpris, "er_markeret_tilbud": True}

        pris = hent_pris(url)
        if pris:
            return {"pris": pris, "foerpris": None, "er_markeret_tilbud": False}

    except Exception as e:
        print(f"    ⚠️  Kunne ikke hente {url}: {e}")

    return None


# ──────────────────────────────────────────────
# PRIS-HISTORIK
# ──────────────────────────────────────────────

def indlæs_historik() -> dict:
    if os.path.exists(PRIS_HISTORIK_FIL):
        try:
            with open(PRIS_HISTORIK_FIL, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def gem_historik(historik: dict) -> None:
    with open(PRIS_HISTORIK_FIL, "w", encoding="utf-8") as f:
        json.dump(historik, f, ensure_ascii=False, indent=2)


# ──────────────────────────────────────────────
# EMAIL
# ──────────────────────────────────────────────

def send_email(tilbud: list[dict]) -> None:
    if not tilbud:
        return

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"🍷 Pristilbud på {len(tilbud)} vin(e)!"
    msg["From"]    = EMAIL_AFSENDER
    msg["To"]      = EMAIL_MODTAGER

    rækker = ""
    for t in tilbud:
        gammel = f"{t['gammel_pris']:.0f} kr." if t.get("gammel_pris") else "—"
        rækker += f"""
        <tr>
          <td style="padding:8px;border-bottom:1px solid #eee">{t['navn']}</td>
          <td style="padding:8px;border-bottom:1px solid #eee">{t['butik']}</td>
          <td style="padding:8px;border-bottom:1px solid #eee;text-decoration:line-through;color:#999">{gammel}</td>
          <td style="padding:8px;border-bottom:1px solid #eee;color:#c0392b;font-weight:bold">{t['ny_pris']:.0f} kr.</td>
          <td style="padding:8px;border-bottom:1px solid #eee"><a href="{t['url']}">Køb nu</a></td>
        </tr>"""

    html = f"""
    <html><body style="font-family:sans-serif;color:#333">
      <h2 style="color:#8B0000">🍷 Pristilbud på dine overvågede vine</h2>
      <table style="border-collapse:collapse;width:100%">
        <tr style="background:#f5f5f5">
          <th style="padding:8px;text-align:left">Vin</th>
          <th style="padding:8px;text-align:left">Butik</th>
          <th style="padding:8px;text-align:left">Før</th>
          <th style="padding:8px;text-align:left">Nu</th>
          <th style="padding:8px;text-align:left">Link</th>
        </tr>
        {rækker}
      </table>
      <p style="color:#666;font-size:12px;margin-top:24px">
        Denne besked er sendt automatisk af din vin-monitor.
      </p>
    </body></html>"""

    msg.attach(MIMEText(html, "html"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(EMAIL_AFSENDER, EMAIL_ADGANGSKODE)
        server.sendmail(EMAIL_AFSENDER, EMAIL_MODTAGER, msg.as_string())

    print(f"  ✅ Email sendt til {EMAIL_MODTAGER}")


# ──────────────────────────────────────────────
# HOVED
# ──────────────────────────────────────────────

def main() -> None:
    print("🍷 Vin-monitor starter...\n")
    tilbud = []
    historik = indlæs_historik()

    # ─── Type 1: Enkelte navngivne vine ───
    for vin in VINE:
        print(f"Tjekker: {vin['navn']} ({vin['butik']})")
        ny_pris = hent_pris(vin["url"])

        if ny_pris is None:
            print(f"  ⚠️  Kunne ikke hente pris — tjek URL manuelt\n")
            continue

        print(f"  Pris: {ny_pris:.0f} kr. (grænse: {vin['max_pris']} kr.)")

        if ny_pris < vin["max_pris"]:
            print(f"  🎉 Prisalarm! Under grænsen.\n")
            tilbud.append({
                "navn": vin["navn"], "butik": vin["butik"], "url": vin["url"],
                "gammel_pris": vin["nuvaerende_pris"], "ny_pris": ny_pris,
            })
        else:
            print(f"  — Ingen ændring.\n")

        time.sleep(2)

    # ─── Type 2: Producenter — alle vine, enhver rabat ───
    for producent in PRODUCENTER:
        print(f"\n📦 Gennemsøger producent: {producent['navn']}")

        for shop in producent["shops"]:
            print(f"  Shop: {shop['butik']}")
            produkter = hent_produkter_fra_kollektion(shop["kollektion_url"], shop["butik"])
            print(f"    Fandt {len(produkter)} produktlink(s)")

            for produkt in produkter:
                resultat = hent_pris_med_evt_foerpris(produkt["url"])
                if not resultat or not resultat["pris"]:
                    continue

                nøgle = produkt["url"]
                sidst_kendt_pris = historik.get(nøgle)
                ny_pris = resultat["pris"]

                if resultat["er_markeret_tilbud"] and resultat["foerpris"]:
                    print(f"    🎉 {produkt['navn']}: TILBUD {resultat['foerpris']:.0f} → {ny_pris:.0f} kr.")
                    tilbud.append({
                        "navn": f"{producent['navn']} — {produkt['navn']}",
                        "butik": produkt["butik"], "url": produkt["url"],
                        "gammel_pris": resultat["foerpris"], "ny_pris": ny_pris,
                    })
                elif sidst_kendt_pris and ny_pris < sidst_kendt_pris:
                    print(f"    🎉 {produkt['navn']}: PRISFALD {sidst_kendt_pris:.0f} → {ny_pris:.0f} kr.")
                    tilbud.append({
                        "navn": f"{producent['navn']} — {produkt['navn']}",
                        "butik": produkt["butik"], "url": produkt["url"],
                        "gammel_pris": sidst_kendt_pris, "ny_pris": ny_pris,
                    })
                else:
                    print(f"    — {produkt['navn']}: {ny_pris:.0f} kr. (uændret)")

                historik[nøgle] = ny_pris
                time.sleep(1)

    gem_historik(historik)

    if tilbud:
        print(f"\nSender email om {len(tilbud)} tilbud...")
        send_email(tilbud)
    else:
        print("\nIngen prisændringer i dag.")


if __name__ == "__main__":
    main()
