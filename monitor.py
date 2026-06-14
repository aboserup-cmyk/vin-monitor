"""
Vin Pris Monitor
Tjekker priser på udvalgte vine og sender email hvis prisen falder.
"""

import json
import os
import smtplib
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests
from bs4 import BeautifulSoup

# ──────────────────────────────────────────────
# KONFIGURATION — ret disse værdier
# ──────────────────────────────────────────────

EMAIL_AFSENDER  = os.environ.get("EMAIL_AFSENDER", "din@gmail.com")
EMAIL_MODTAGER  = os.environ.get("EMAIL_MODTAGER", "din@gmail.com")
EMAIL_ADGANGSKODE = os.environ.get("EMAIL_ADGANGSKODE", "")   # App-adgangskode fra Gmail

VINE = [
    {
        "navn": "2020 Meursault, Pierre Morey",
        "url": "https://www.lespritduvin.dk/products/meursault-pierre-morey-2020",
        "butik": "L'Esprit du Vin",
        "max_pris": 800,          # Send besked hvis prisen falder UNDER denne pris (kr.)
        "nuvaerende_pris": 870,   # Kendt pris lige nu — bruges til sammenligning
    },
    # Tilføj flere vine her:
    # {
    #     "navn": "Navn på vin",
    #     "url": "https://...",
    #     "butik": "Butikkens navn",
    #     "max_pris": 500,
    #     "nuvaerende_pris": 600,
    # },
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


def hent_pris(url: str) -> float | None:
    """
    Forsøger at hente prisen fra en produktside.
    Understøtter Shopify-baserede webshops (de fleste danske vinhandlere).
    """
    try:
        # Mange Shopify-shops har en .json endpoint — prøv det først
        json_url = url.rstrip("/") + ".json"
        r = requests.get(json_url, headers=HEADERS, timeout=15)
        if r.status_code == 200:
            data = r.json()
            pris_øre = data["product"]["variants"][0]["price"]
            return float(pris_øre)
    except Exception:
        pass

    # Fallback: scrape HTML
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")

        # Prøv almindelige CSS-selektorer for pris
        selektorer = [
            '[class*="price"]',
            '[class*="Price"]',
            '[itemprop="price"]',
            "span.money",
        ]
        for selektor in selektorer:
            elementer = soup.select(selektor)
            for el in elementer:
                tekst = el.get_text(strip=True)
                pris = parse_pris(tekst)
                if pris:
                    return pris
    except Exception as e:
        print(f"  ⚠️  Kunne ikke hente {url}: {e}")

    return None


def parse_pris(tekst: str) -> float | None:
    """Udtræk tal fra en prisstreng som '870 kr.' eller '1.249,00 kr.'"""
    import re
    tekst = tekst.replace(".", "").replace(",", ".").replace("\xa0", "")
    match = re.search(r"\d+(?:\.\d+)?", tekst)
    if match:
        return float(match.group())
    return None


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

    # Byg HTML-email
    rækker = ""
    for t in tilbud:
        rækker += f"""
        <tr>
          <td style="padding:8px;border-bottom:1px solid #eee">{t['navn']}</td>
          <td style="padding:8px;border-bottom:1px solid #eee">{t['butik']}</td>
          <td style="padding:8px;border-bottom:1px solid #eee;text-decoration:line-through;color:#999">{t['gammel_pris']:.0f} kr.</td>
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
                "navn":       vin["navn"],
                "butik":      vin["butik"],
                "url":        vin["url"],
                "gammel_pris": vin["nuvaerende_pris"],
                "ny_pris":    ny_pris,
            })
        else:
            print(f"  — Ingen ændring.\n")

        time.sleep(2)  # Vær pæn mod serverne

    if tilbud:
        print(f"Sender email om {len(tilbud)} tilbud...")
        send_email(tilbud)
    else:
        print("Ingen prisændringer i dag.")


if __name__ == "__main__":
    main()
