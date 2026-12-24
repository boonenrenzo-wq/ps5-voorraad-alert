#!/usr/bin/env python3
"""PS5-scanner voor Coolblue België: elke PS5-console onder MAX_PRIJS, nieuw of Tweedekans.

Leest één openbare pagina per ronde: de PS5-categorie, gesorteerd op laagste prijs.
  - Nieuw:      schema.org-lijst (JSON-LD ItemList) met prijs en "availability" per product.
  - Tweedekans: het blokje "Voordelige Tweedekans van <naam> van <prijs>" bij een product.
De Tweedekans-pagina's zelf worden niet opgevraagd (Coolblue wil daar geen bots, zie robots.txt).
De scanner maakt zich eerlijk bekend en vraagt bij een weigering minder vaak, nooit via een omweg.

Omgevingsvariabelen: NTFY_TOPIC, HC_PING_URL, TEST_NOTIFY (zie monitor.py) en
  MAX_PRIJS (900, exclusief), LOOP_SECONDS (0 = één controle), INTERVAL (60), EINDDATUM, STAAT_PAD.
"""
from __future__ import annotations

import html as htmllib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from monitor import env_true, klok, log, notify, ping

PAGINA = "https://www.coolblue.be/nl/consoles/playstation5?sorteren=laagste-prijs"
UA = "ps5-voorraad-alert/2.0 (+https://github.com/boonenrenzo-wq/ps5-voorraad-alert)"
NIET_TE_KOOP = {"OutOfStock", "SoldOut", "Discontinued"}
WEG_NA = 2               # pas 'weg' na 2 controles op rij (vangt een haperende pagina op)
BLIND_NA_S = 300         # waarschuwen als de pagina 5 min onleesbaar blijft
BLIND_HERHAAL_S = 6 * 3600
PAUZE_GEWEIGERD_S = 300  # Coolblue weigert (403/429): rustig aan, om de 5 min

LD_RE = re.compile(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', re.S)
TK_RE = re.compile(r'<a [^>]*href="(?:https://www\.coolblue\.be)?/nl/product-tweedekans/(\d+)[^"]*"')
TK_TEKST_RE = re.compile(r'Tweedekans\s+van\s+(.+?)\s+van\s+(\d[\d.]*),(\d{2}|-)')


class Onleesbaar(Exception):
    def __init__(self, reden: str, geweigerd: bool = False):
        super().__init__(reden)
        self.geweigerd = geweigerd


def haal_op() -> str:
    req = urllib.request.Request(PAGINA, headers={"User-Agent": UA, "Accept-Language": "nl-BE,nl"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise Onleesbaar(f"HTTP {e.code}", e.code in (403, 429)) from e
    except Exception as e:
        raise Onleesbaar(f"netwerkfout: {type(e).__name__}") from e


def lees(pagina: str, max_prijs: float) -> tuple[dict[str, dict], int]:
    """Geeft (te koop onder max_prijs, aantal gelezen producten)."""
    producten = []
    for blok in LD_RE.findall(pagina):
        try:
            data = json.loads(blok)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "ItemList":
            producten = data.get("itemListElement") or []
    if not producten or "</html>" not in pagina:
        raise Onleesbaar("productlijst niet gevonden (pagina veranderd of onvolledig)")

    te_koop: dict[str, dict] = {}
    for p in producten:
        try:
            prijs = float(p["offers"]["price"])
            voorraad = p["offers"]["availability"].rsplit("/", 1)[-1]
            pid, naam, url = str(p["productID"]), p["name"], p["url"]
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise Onleesbaar(f"productgegevens veranderd ({type(e).__name__})") from e
        if prijs < max_prijs and voorraad not in NIET_TE_KOOP:
            te_koop[f"nieuw-{pid}"] = {"naam": htmllib.unescape(naam), "prijs": prijs, "url": url,
                                       "soort": "nieuw"}

    for m in TK_RE.finditer(pagina):
        stuk = re.sub(r"<!--.*?-->", "", pagina[m.start():m.start() + 2500], flags=re.S)
        tekst = re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]*>", " ", stuk)))
        t = TK_TEKST_RE.search(tekst)
        if not t:
            raise Onleesbaar("Tweedekans-blokje veranderd")
        prijs = float(t[2].replace(".", "") + "." + (t[3] if t[3] != "-" else "00"))
        if prijs < max_prijs:
            te_koop[f"tweedekans-{m[1]}"] = {
                "naam": t[1], "prijs": prijs, "soort": "Tweedekans",
                "url": f"https://www.coolblue.be/nl/product-tweedekans/{m[1]}"}
    return te_koop, len(producten)


def euro(x: float) -> str:
    return "€" + (f"{x:.0f}" if x == int(x) else f"{x:.2f}".replace(".", ","))


def verwerk(te_koop: dict[str, dict], staat: dict[str, dict]) -> None:
    """Meldt nieuw opgedoken, goedkoper geworden en verdwenen exemplaren; werkt `staat` bij."""
    for sleutel, a in te_koop.items():
        oud = staat.get(sleutel)
        if oud and a["prijs"] >= oud["prijs"]:
            staat[sleutel] = {**a, "gemist": 0}
            continue
        kop = "📉 Goedkoper" if oud else "🚨 TE KOOP"
        log(f"  {kop}: {a['naam']} ({a['soort']}) {euro(a['prijs'])} {a['url']}")
        tekst = f"{a['soort'].capitalize()} bij Coolblue"
        tekst += f", was {euro(oud['prijs'])}" if oud else ""
        # Niet aangenomen door ntfy? Dan niet onthouden: de volgende ronde probeert opnieuw.
        if notify(f"{kop} {euro(a['prijs'])} ({klok()}): {a['naam']}",
                  tekst + ". Tik NU om te bestellen (max. 1 per klant).",
                  priority=5, tags=["rotating_light"], click=a["url"]):
            staat[sleutel] = {**a, "gemist": 0}
    for sleutel in [s for s in staat if s not in te_koop]:
        a = staat[sleutel]
        a["gemist"] = a.get("gemist", 0) + 1
        if a["gemist"] >= WEG_NA:
            del staat[sleutel]
            log(f"  weg: {a['naam']} ({a['soort']})")
            notify(f"Weer weg ({klok()}): {a['naam']}",
                   f"{a['soort'].capitalize()}, {euro(a['prijs'])}. Ik blijf kijken.", priority=2, tags=["x"])


def laad(pad: str) -> dict:
    try:
        with open(pad, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def main() -> int:
    max_prijs = float(os.environ.get("MAX_PRIJS", "900"))
    loop_s = int(os.environ.get("LOOP_SECONDS", "0"))
    interval = max(30, int(os.environ.get("INTERVAL", "60")))
    pad = os.environ.get("STAAT_PAD", "coolblue_staat.json")
    eind = os.environ.get("EINDDATUM", "").strip()
    if eind and datetime.now(timezone.utc).date().isoformat() > eind:
        log(f"Einddatum {eind} voorbij: scanner gestopt.")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write("stop=true\n")
        return 0
    if env_true("TEST_NOTIFY"):
        notify("Testmelding Coolblue-scanner", f"Werkt! Ik zoek een PS5 onder {euro(max_prijs)}.",
               priority=4, tags=["white_check_mark"], click=PAGINA)

    geheugen = laad(pad)
    staat: dict[str, dict] = geheugen.get("staat", {})
    begin = time.monotonic()
    blind_sinds: float | None = None
    laatste_waarschuwing = -1e9
    gewaarschuwd = False
    vorige_regel = ""
    gelukt = False
    while True:
        t0, wacht = time.monotonic(), interval
        try:
            te_koop, aantal = lees(haal_op(), max_prijs)
            regel = f"{aantal} producten gelezen, {len(te_koop)} te koop onder {euro(max_prijs)}"
            if regel != vorige_regel:
                log(regel)
                vorige_regel = regel
            verwerk(te_koop, staat)
            gelukt, blind_sinds = True, None
            ping()
            if gewaarschuwd:
                notify("Coolblue-scanner ziet de pagina weer", "Alles werkt opnieuw.", priority=2)
                gewaarschuwd, laatste_waarschuwing = False, -1e9
            vandaag = datetime.now(timezone.utc)
            if vandaag.hour >= 9 and geheugen.get("dagbericht") != vandaag.date().isoformat():
                lijst = "\n".join(f"• {a['naam']} ({a['soort']}) {euro(a['prijs'])}" for a in staat.values())
                if notify("✅ Coolblue-scanner draait nog", lijst or f"Nog geen PS5 onder {euro(max_prijs)}.",
                          priority=2, tags=["eyes"], click=PAGINA):
                    geheugen["dagbericht"] = vandaag.date().isoformat()
        except Onleesbaar as e:
            log(f"  onleesbaar: {e}")
            vorige_regel = ""
            if e.geweigerd:
                wacht = max(interval, PAUZE_GEWEIGERD_S)
            blind_sinds = t0 if blind_sinds is None else blind_sinds
            if t0 - blind_sinds >= BLIND_NA_S and t0 - laatste_waarschuwing >= BLIND_HERHAAL_S:
                notify("⚠️ Coolblue-scanner ziet de pagina niet",
                       f"Reden: {e}. Kijk even zelf en vraag Claude om de scanner na te kijken.",
                       priority=4, tags=["warning"], click=PAGINA)
                laatste_waarschuwing, gewaarschuwd = t0, True
        geheugen["staat"] = staat
        with open(pad, "w", encoding="utf-8") as f:
            json.dump(geheugen, f, ensure_ascii=False, indent=1)
        if time.monotonic() - begin + wacht > loop_s:
            return 0 if gelukt else 1
        time.sleep(max(0.0, wacht - (time.monotonic() - t0)))


if __name__ == "__main__":
    sys.exit(main())
