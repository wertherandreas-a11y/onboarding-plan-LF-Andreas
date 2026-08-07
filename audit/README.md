# Website-Audit-Tool

Prüft eine beliebige Website automatisch auf die Punkte aus dem Schützenausstatter-Befund —
damit dieselbe Analyse per Knopfdruck auf jede Kundenseite anwendbar ist.

## Was geprüft wird

| Bereich | Prüfpunkte |
|---|---|
| **SEO-Basis** | Seitentitel, Meta-Beschreibung, H1 (vorhanden/leer/mehrfach), Canonical, leere Überschriften |
| **GEO / KI-Sichtbarkeit** | `llms.txt` & `agents.md` (vorhanden? Boilerplate?), strukturierte Daten (JSON-LD: Organisation, Produkt, FAQ, Bewertungen, Brotkrumen), zitierfähige Inhalte (Ratgeber/FAQ/Blog) |
| **Messung & Werbung** | Google Analytics 4, Tag Manager, Meta-Pixel, TikTok-Pixel, LinkedIn, Shopify-Pixel — was fehlt, ist Blindflug |
| **Performance** | Ladegewicht, Anzahl Einzelabrufe, größte Skriptdatei, Bildformate (PNG statt WebP), fremde Schrift-Server, doppelte Konfigurator-Apps (Zakeke, InkyBay …) |
| **Lead-Erfassung & B2B** | Newsletter-Anmeldefeld, Kontaktformular-Tiefe, klickbare Telefonnummer, Staffelpreise / Angebot anfordern / Kauf auf Rechnung / Größentabelle, Bewertungen |
| **Vertrauen & Details** | Impressum/AGB/Widerruf verlinkt, uneinheitliche Mail-Domains, tote Links (führen nur zur Startseite), Social-Media-Links, verräterische Dateinamen (KI-Bildbefehle, „Kopie“, „final_2“) |
| **Sprache** | Englische Reste („Read more“, „Care Guide“ …), Maschinenübersetzungs-Indizien („Heimat/Geschäft“), Tippfehler-Muster, `lang`-Attribut |
| **Barrierefreiheit** | Alt-Texte (Quote), leere Überschriften, Overlay-Widgets (erfüllen das BFSG nicht), Barrierefreiheitserklärung |
| **Technik-Basis** | HTTPS, Antwortzeit, robots.txt (sperrt sie KI-Crawler aus?), Sitemap |
| **Marke & Domains** | Verwandte Domains verlinkt (Marke auf mehrere Adressen verteilt), meistverlinkte Fremd-Domains |

Geprüft wird **ausschließlich der öffentliche Quelltext** — keine Anmeldung, kein Backend-Zugriff.

## Installation

```bash
pip install requests beautifulsoup4
```

## Nutzung

```bash
# Standard-Audit der Startseite
python3 website_audit.py https://beispiel-shop.de

# Zusätzliche Unterseiten mitprüfen (SEO, Sprache, Barrierefreiheit)
python3 website_audit.py https://beispiel-shop.de --pages /kontakt /shop /ueber-uns

# Bericht als Markdown und JSON speichern
python3 website_audit.py https://beispiel-shop.de --markdown bericht.md --json befund.json
```

## Ausgabe

Jeder Befund bekommt einen Schweregrad wie im Original-Audit:

- **KRITISCH** — kostet nachweislich Geld oder Sichtbarkeit
- **HOCH** — deutlicher Mangel mit direkter Wirkung
- **MITTEL** — Detail, das in Summe Vertrauen kostet
- **CHANCE** — Grundlage vorhanden, muss nur genutzt werden
- **STÄRKE** — funktioniert bereits
- **INFO** — Messwert ohne Wertung

Der Exit-Code eignet sich für Automatisierung: `2` = mindestens ein KRITISCH,
`1` = mindestens ein HOCH, `0` = sauber. Damit lässt sich das Audit z. B.
monatlich per Cron laufen lassen und nur bei Verschlechterung alarmieren.

## Grenzen

- Es wird der ausgelieferte HTML-Quelltext geprüft, kein JavaScript ausgeführt.
  Rein clientseitig nachgeladene Inhalte (z. B. per App eingefügte Widgets)
  können daher unentdeckt bleiben — im Zweifel steht das im Befundtext dabei.
- Das Ladegewicht wird über eine Stichprobe der ersten 60 Ressourcen gemessen;
  bei sehr großen Seiten liegt der echte Wert höher (wird ausgewiesen).
- Serverseitiges Tracking (z. B. GA4 server-side) ist von außen nicht sichtbar.
