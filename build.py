"""Holt Sets aus der Google-Tabelle und Fotos aus Google Drive.  Aufruf: python build.py"""
import base64, csv, hashlib, html, io, json, os, re, sys, time, urllib.request
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

def quellen():  # IDs kommen aus GitHub-Secrets oder lokal aus local_config.json (nicht im Code)
    if "LEGO_SHEET_ID" in os.environ:
        return os.environ["LEGO_SHEET_ID"], os.environ["LEGO_DRIVE_ID"]
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "local_config.json"), encoding="utf-8") as f:
        c = json.load(f)
    return c["sheet"], c["drive"]
# Falsches Motiv bzw. private Räume
WEGLASSEN = {"76126 (2).jpg", "75019 (1).jpeg", "75019 (2).jpeg"}
SPALTEN = {2: "Name", 5: "Originalpreis", 6: "VK-Preis", 7: "Zustand", 8: "Bauanleitung", 13: "Verkauft", 14: "Hinweise"}
HIER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "website")


def lade(url, bild=False):
    for versuch in range(4):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                daten = r.read()
                if bild and not r.headers["Content-Type"].startswith("image/"):
                    raise OSError("kein Bild erhalten")
                return daten
        except OSError as fehler:
            if versuch == 3:
                raise SystemExit(f"Abbruch, sets.js bleibt unverändert: {url}\n{fehler}")
            time.sleep(2 ** versuch)


def auf_website(zeile):  # Spalte M (EBAY) = TRUE und Spalte N (Verkauft) = FALSE
    return zeile[12].strip().upper() == "TRUE" and zeile[13].strip().upper() == "FALSE"


def gehoert_zu(datei, nr):
    return re.match(re.escape(nr) + r"(\D|$)", datei) is not None


def preis(text):
    return text.replace("€", "").strip()


def drive_bilder(ordner):
    seite = lade("https://drive.google.com/embeddedfolderview?id=" + ordner).decode()
    for fid, name in re.findall(r'id="entry-([\w-]+)".*?flip-entry-title">(.*?)</div>', seite, re.S):
        name = html.unescape(name)
        if re.search(r"\.(jpe?g|png|webp)$", name, re.I):
            if name not in WEGLASSEN and "(klein)" not in name.lower():
                yield name, fid
        elif "." not in name and not name.startswith("Lego "):  # die beiden Tabellen heißen "Lego …"
            yield from drive_bilder(fid)


def bild_url(fid, kante):
    return f"https://drive.google.com/thumbnail?id={fid}&sz=w{kante}-h{kante}"


def ohne_exif(b):  # entfernt Aufnahmeort, Kamera und Zeit, die Bilddaten bleiben unverändert
    if b[:2] != b"\xff\xd8":
        return b
    aus, i = b[:2], 2
    while b[i + 1] != 0xDA:  # bis zum Beginn der Bilddaten
        ende = i + 2 + int.from_bytes(b[i + 2:i + 4], "big")
        if b[i + 1] != 0xE1:
            aus += b[i:ende]
        i = ende
    return aus + b[i:]


def bildname(nr, fid):  # Hash statt Drive-Kennung, damit niemand die Originale findet
    return f"images/{nr}_{hashlib.sha256(fid.encode()).hexdigest()[:12]}.jpg"


def hole_foto(ziel_fid):
    ziel, fid = ziel_fid
    pfad = os.path.join(HIER, ziel)
    if not os.path.exists(pfad):
        daten = lade(bild_url(fid, 1200), bild=True)
        with open(pfad + ".part", "wb") as f:
            f.write(ohne_exif(daten))
        os.replace(pfad + ".part", pfad)


def vorschau(fid):  # als Data-URI, weil Chrome bei file:// keine Bilddateien als 3D-Textur erlaubt
    return "data:image/jpeg;base64," + base64.b64encode(ohne_exif(lade(bild_url(fid, 500), bild=True))).decode() if fid else ""


def main():
    sheet, ordner = quellen()
    zeilen = list(csv.reader(io.StringIO(lade(f"https://docs.google.com/spreadsheets/d/{sheet}/export?format=csv").decode("utf-8"))))
    for i, name in SPALTEN.items():
        if len(zeilen[0]) <= i or zeilen[0][i].strip() != name:
            sys.exit(f"Abbruch: Spalte {i + 1} der Tabelle heißt nicht mehr „{name}“. sets.js bleibt unverändert.")
    auswahl = [z for z in zeilen[1:] if auf_website(z)]
    dateien = sorted(drive_bilder(ordner), key=lambda d: [int(x) for x in re.findall(r"\d+", d[0])])
    if not auswahl or not dateien:
        sys.exit("Abbruch: keine Sets oder keine Bilder gefunden. sets.js bleibt unverändert.")

    os.makedirs(os.path.join(HIER, "images"), exist_ok=True)
    sets, fotos = [], []
    for z in auswahl:
        nr = z[0].strip()
        ids = [fid for name, fid in dateien if gehoert_zu(name, nr)]
        ziele = [bildname(nr, fid) for fid in ids]
        fotos += zip(ziele, ids)
        thema = z[1].strip()
        sets.append({
            "nr": nr, "thema": "Star Wars" if thema == "Starwars" else thema, "name": z[2].strip(),
            "op": preis(z[5]).removesuffix(",00"), "vk": preis(z[6]),
            "zustand": z[7].strip(), "anleitung": z[8].strip(),
            "hinweis": re.sub("zertifiziert", "", z[14], flags=re.I).strip(),
            "bilder": ziele,
            "mini": ids[0] if ids else "",
        })
    print(f"{len(sets)} Sets, {len(fotos)} Fotos. Neue Fotos werden geladen …", flush=True)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(hole_foto, dict(fotos).items()))
        for s, mini in zip(sets, pool.map(vorschau, [s["mini"] for s in sets])):
            s["mini"] = mini
    assert all(os.path.getsize(os.path.join(HIER, b)) for s in sets for b in s["bilder"])

    ziel = os.path.join(HIER, "sets.js")
    try:
        from zoneinfo import ZoneInfo
        jetzt = datetime.now(ZoneInfo("Europe/Berlin"))
    except Exception:  # Windows ohne Zeitzonendaten
        jetzt = datetime.now(timezone.utc)
    with open(ziel + ".part", "w", encoding="utf-8") as f:
        f.write("const STAND=" + json.dumps(jetzt.strftime("%d.%m.%Y, %H:%M")) + ";\nconst SETS=" + json.dumps(sets, ensure_ascii=False, indent=0) + ";\n")
    os.replace(ziel + ".part", ziel)
    for s in sets:
        fehlt = [t for t, leer in (("VK-Preis", not s["vk"]), ("Fotos", not s["bilder"])) if leer]
        if fehlt:
            print(f"  {s['nr']} {s['name']}: ohne {' und '.join(fehlt)}")
    print("Fertig: sets.js geschrieben.")


def selbsttest():
    z = lambda m, n, o: [""] * 12 + [m, n, o]
    assert auf_website(z("TRUE", "FALSE", "")) and auf_website(z("true", "false", "Hinweis"))
    assert not auf_website(z("FALSE", "FALSE", "ZERTIFIZIERT")) and not auf_website(z("TRUE", "TRUE", ""))
    assert not auf_website(z("TRUE", "", "ZERTIFIZIERT"))
    assert gehoert_zu("7915 (2).jpg", "7915") and gehoert_zu("7915.jpg", "7915") and not gehoert_zu("79150.jpg", "7915")
    assert preis("  99,95 € ") == "99,95"
    assert ohne_exif(b"\xff\xd8\xff\xe1\0\x04GP\xff\xdb\0\x03Q\xff\xdaBild") == b"\xff\xd8\xff\xdb\0\x03Q\xff\xdaBild"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    selbsttest()
    main()
