#!/usr/bin/env python3
"""
Website-Audit-Tool — prüft Webseiten auf Sichtbarkeit, Vertrauen und Messbarkeit.

Prüft automatisch die Punkte aus dem Schützenausstatter-Befund:

  1. SEO-Basis          Titel, Meta-Beschreibung, H1, Canonical, hreflang
  2. GEO / KI           llms.txt, agents.md, strukturierte Daten, FAQ, zitierfähige Inhalte
  3. Messung            GA4, Google Tag Manager, Meta-Pixel, TikTok-Pixel, Consent
  4. Performance        Ladegewicht, Anzahl Abrufe, größtes Skript, Bildformate, fremde Schrift-Server
  5. Lead-Erfassung     Newsletter-Feld, Kontaktformular, Telefonnummer, B2B-Signale
  6. Vertrauen          Bewertungen, Impressum/AGB, einheitliche Kontaktadressen, Social-Links
  7. Barrierefreiheit   Alt-Texte, leere Überschriften, lang-Attribut, Erklärung
  8. Sprache            Maschinenübersetzungs-Indizien, englische Reste
  9. Technik            robots.txt, Sitemap, HTTPS, Antwortzeit
 10. Marke              verstreute Domains (Links, Mail-Adressen), verdächtige Dateinamen

Nutzung:
    python3 website_audit.py https://example.de
    python3 website_audit.py https://example.de --pages /kontakt /shop --markdown bericht.md --json befund.json

Es wird ausschließlich der öffentliche Quelltext geprüft — keine Anmeldung, kein Backend.
"""

import argparse
import json
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field, asdict
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

TIMEOUT = 15
UA = ("Mozilla/5.0 (compatible; WebsiteAudit/1.0; +https://github.com/) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# Schweregrade in Anzeige-Reihenfolge
SEVERITIES = ["KRITISCH", "HOCH", "MITTEL", "CHANCE", "STÄRKE", "INFO"]

ANSI = {
    "KRITISCH": "\033[91m",  # rot
    "HOCH": "\033[93m",      # gelb
    "MITTEL": "\033[94m",    # blau
    "CHANCE": "\033[96m",    # cyan
    "STÄRKE": "\033[92m",    # grün
    "INFO": "\033[90m",      # grau
    "reset": "\033[0m",
    "bold": "\033[1m",
}

# Englische UI-Reste, die in einem deutschen Shop nichts verloren haben
ENGLISH_FRAGMENTS = [
    "read more", "shipping & returns", "shipping and returns", "care guide",
    "pickup availability", "add to cart", "sold out", "materials", "size guide",
    "view all", "quick view", "continue shopping", "learn more", "shop now",
]

# Wörtliche Maschinenübersetzungen, die auf automatische Übersetzung hindeuten
MACHINE_TRANSLATION_HINTS = {
    "heimat": "„Heimat“ statt „Startseite“ (wörtliche Übersetzung von „Home“)",
    "geschäft": "„Geschäft“ statt „Shop“ (wörtliche Übersetzung von „Shop“)",
}

# B2B-Signale, die ein Vereins-/Firmenkunde erwartet
B2B_SIGNALS = {
    "staffelpreis": "Staffelpreise",
    "mengenrabatt": "Mengenrabatt",
    "angebot anfordern": "„Angebot anfordern“-Weg",
    "angebot anfragen": "„Angebot anfragen“-Weg",
    "auf rechnung": "Kauf auf Rechnung",
    "sammelbestellung": "Sammelbestellung",
    "größentabelle": "Größentabelle",
    "grössentabelle": "Größentabelle",
}

SOCIAL_HOSTS = ["instagram.com", "facebook.com", "tiktok.com", "linkedin.com",
                "youtube.com", "x.com", "twitter.com", "pinterest."]

TRACKER_PATTERNS = {
    "Google Analytics 4": [r"gtag\(", r"googletagmanager\.com/gtag/js\?id=G-", r"['\"]G-[A-Z0-9]{6,}['\"]"],
    "Google Tag Manager": [r"googletagmanager\.com/gtm\.js", r"GTM-[A-Z0-9]{4,}"],
    "Meta-Pixel": [r"connect\.facebook\.net/[^\"']*fbevents\.js", r"fbq\("],
    "TikTok-Pixel": [r"analytics\.tiktok\.com", r"ttq\.load"],
    "LinkedIn Insight": [r"snap\.licdn\.com"],
    "Pinterest-Tag": [r"pintrk\("],
    "Shopify-Pixel/Analytics": [r"cdn\.shopify\.com/shopifycloud/(web-pixels|trekkie)", r"trekkie", r"Shopify\.analytics"],
    "Matomo": [r"matomo\.js", r"_paq"],
}

# Fremde Schrift-/Asset-Server, die Ladezeit und Datenschutz kosten
FONT_HOSTS = ["fonts.googleapis.com", "fonts.gstatic.com", "fonts.cdnfonts.com",
              "use.typekit.net", "use.fontawesome.com"]

# Dateinamen-Muster, die Werkstatt-Reste verraten
SLOPPY_FILENAME_PATTERNS = [
    (re.compile(r"u\d{6,}_"), "unbearbeiteter KI-Bildbefehl (Midjourney-Dateiname)"),
    (re.compile(r"kopie", re.I), "„Kopie“ im Dateinamen"),
    (re.compile(r"unbenannt|untitled", re.I), "„Unbenannt/Untitled“ im Dateinamen"),
    (re.compile(r"final[_ -]?\d", re.I), "„final_2“-artiger Arbeitsstand im Dateinamen"),
    (re.compile(r"whatsapp[ _-]?image", re.I), "WhatsApp-Export als Dateiname"),
    (re.compile(r"screenshot", re.I), "Screenshot als Bilddatei"),
]

MAX_RESOURCE_DOWNLOADS = 60   # Obergrenze, wie viele Ressourcen fürs Ladegewicht geladen werden


@dataclass
class Finding:
    category: str
    severity: str
    title: str
    detail: str
    url: str = ""


@dataclass
class AuditResult:
    base_url: str
    findings: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    def add(self, category, severity, title, detail, url=""):
        self.findings.append(Finding(category, severity, title, detail, url))


class Fetcher:
    """Holt Seiten und Ressourcen, zählt dabei mit."""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = UA
        self.cache = {}

    def get(self, url, allow_redirects=True):
        if url in self.cache:
            return self.cache[url]
        try:
            resp = self.session.get(url, timeout=TIMEOUT, allow_redirects=allow_redirects)
        except requests.RequestException as exc:
            resp = None
            self.cache[url] = (None, str(exc))
            return self.cache[url]
        # Server ohne charset-Angabe: Kodierung aus dem Inhalt erkennen (sonst Umlaut-Salat)
        ctype = resp.headers.get("Content-Type", "")
        if "charset" not in ctype.lower() and ("text" in ctype or "json" in ctype or not ctype):
            resp.encoding = resp.apparent_encoding
        self.cache[url] = (resp, None)
        return self.cache[url]

    def size_of(self, url):
        """Größe einer Ressource in Bytes (HEAD, sonst GET)."""
        try:
            resp = self.session.head(url, timeout=TIMEOUT, allow_redirects=True)
            size = resp.headers.get("Content-Length")
            if size and size.isdigit():
                return int(size)
            resp = self.session.get(url, timeout=TIMEOUT, stream=True)
            total = 0
            for chunk in resp.iter_content(chunk_size=65536):
                total += len(chunk)
                if total > 30_000_000:
                    break
            return total
        except requests.RequestException:
            return 0


def norm_text(soup):
    return soup.get_text(" ", strip=True)


def same_site(url, base_host):
    host = urlparse(url).netloc.lower().removeprefix("www.")
    return host == base_host.lower().removeprefix("www.")


def collect_resources(soup, base_url):
    """Alle im HTML referenzierten Ressourcen (Skripte, Styles, Bilder, Fonts)."""
    urls = []
    for tag, attr in [("script", "src"), ("link", "href"), ("img", "src"),
                      ("source", "src"), ("source", "srcset"), ("img", "srcset")]:
        for el in soup.find_all(tag):
            val = el.get(attr)
            if not val:
                continue
            if attr == "srcset":
                for part in val.split(","):
                    u = part.strip().split(" ")[0]
                    if u:
                        urls.append(urljoin(base_url, u))
            else:
                if tag == "link" and el.get("rel") and "stylesheet" not in el.get("rel") \
                        and "preload" not in el.get("rel") and "icon" not in " ".join(el.get("rel")):
                    continue
                urls.append(urljoin(base_url, val))
    # Duplikate entfernen, Reihenfolge erhalten
    seen, out = set(), []
    for u in urls:
        if u.startswith("http") and u not in seen:
            seen.add(u)
            out.append(u)
    return out


# ---------------------------------------------------------------- Checks ---

def check_seo(result, soup, html, url):
    cat = "SEO-Basis"
    title = soup.find("title")
    title_text = title.get_text(strip=True) if title else ""
    if not title_text:
        result.add(cat, "KRITISCH", "Kein Seitentitel", "Die Seite hat kein <title>-Element — Google zeigt dann Beliebiges an.", url)
    elif len(title_text) < 15:
        result.add(cat, "HOCH", "Seitentitel zu kurz", f"Titel „{title_text}“ ({len(title_text)} Zeichen) verschenkt den wichtigsten Ranking-Platz.", url)
    elif len(title_text) > 65:
        result.add(cat, "MITTEL", "Seitentitel zu lang", f"Titel hat {len(title_text)} Zeichen — Google schneidet nach ca. 60 ab.", url)
    else:
        result.add(cat, "STÄRKE", "Seitentitel vorhanden", f"„{title_text}“ ({len(title_text)} Zeichen)", url)

    desc = soup.find("meta", attrs={"name": "description"})
    desc_text = (desc.get("content") or "").strip() if desc else ""
    if not desc_text:
        result.add(cat, "HOCH", "Keine Meta-Beschreibung", "Ohne Beschreibung schreibt Google selbst einen Text — meist einen schlechten.", url)
    elif len(desc_text) < 50:
        result.add(cat, "MITTEL", "Meta-Beschreibung sehr kurz", f"Nur {len(desc_text)} Zeichen: „{desc_text}“", url)
    else:
        result.add(cat, "STÄRKE", "Meta-Beschreibung vorhanden", f"{len(desc_text)} Zeichen.", url)

    h1s = soup.find_all("h1")
    empty_h1 = [h for h in h1s if not h.get_text(strip=True)]
    if not h1s:
        result.add(cat, "HOCH", "Keine H1-Überschrift", "Die Seite hat keine Hauptüberschrift — ein klares Signal fehlt für Google und Screenreader.", url)
    elif empty_h1:
        result.add(cat, "HOCH", f"{len(empty_h1)} leere H1-Überschrift(en)", "Leere H1s sind ein eindeutiger WCAG- und SEO-Mangel.", url)
    elif len(h1s) > 1:
        result.add(cat, "MITTEL", f"{len(h1s)} H1-Überschriften", "Mehrere H1s verwässern das wichtigste Überschriften-Signal.", url)
    else:
        result.add(cat, "STÄRKE", "Genau eine H1", f"„{h1s[0].get_text(strip=True)[:80]}“", url)

    canonical = soup.find("link", rel=lambda v: v and "canonical" in v)
    if not canonical:
        result.add(cat, "MITTEL", "Kein Canonical-Link", "Ohne Canonical drohen Dubletten-Probleme (z. B. mit/ohne Parameter).", url)

    # Leere Überschriften insgesamt (h1–h3)
    empty_heads = [h.name for h in soup.find_all(["h1", "h2", "h3"]) if not h.get_text(strip=True) and not h.find("img")]
    if empty_heads:
        result.add(cat, "HOCH", f"{len(empty_heads)} leere Überschrift(en) (h1–h3)",
                   f"Betroffen: {', '.join(sorted(set(empty_heads)))} — WCAG-Verstoß und totes SEO-Signal.", url)


def check_geo(result, fetcher, soup, html, base):
    cat = "GEO / KI-Sichtbarkeit"
    # llms.txt & agents.md
    for path, name in [("/llms.txt", "llms.txt"), ("/agents.md", "agents.md")]:
        resp, err = fetcher.get(urljoin(base, path))
        if resp is not None and resp.status_code == 200 and len(resp.text) > 40 \
                and "<html" not in resp.text[:400].lower():
            text = resp.text
            generic = ("shopify" in text.lower() and len(text) < 4000) or "boilerplate" in text.lower()
            if generic:
                result.add(cat, "CHANCE", f"{name} vorhanden, aber Standard-Boilerplate",
                           f"{name} wird ausgeliefert ({len(text)} Zeichen), enthält aber keine Markeninhalte — die Grundlage steht, sie muss gefüllt werden.", urljoin(base, path))
            else:
                result.add(cat, "STÄRKE", f"{name} vorhanden", f"{len(text)} Zeichen — Grundlage für KI-Sichtbarkeit steht.", urljoin(base, path))
        else:
            result.add(cat, "HOCH", f"Keine {name}", f"KI-Agenten finden unter {path} keine maschinenlesbare Selbstbeschreibung der Marke.", urljoin(base, path))

    # Strukturierte Daten
    ld_types = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "{}")
        except (json.JSONDecodeError, TypeError):
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict):
                t = item.get("@type")
                if isinstance(t, list):
                    ld_types.extend(t)
                elif t:
                    ld_types.append(t)
                for sub in item.get("@graph", []) if isinstance(item.get("@graph"), list) else []:
                    st = sub.get("@type")
                    if st:
                        ld_types.append(st if isinstance(st, str) else st[0])
    result.stats["structured_data_types"] = sorted(set(map(str, ld_types)))
    if ld_types:
        result.add(cat, "INFO", "Strukturierte Daten gefunden", "Typen: " + ", ".join(sorted(set(map(str, ld_types)))))
    else:
        result.add(cat, "HOCH", "Keine strukturierten Daten", "Kein JSON-LD im Quelltext — KI-Systeme und Google finden keine eindeutigen Fakten (Organisation, Produkte, FAQ).")

    wanted = {"FAQPage": "FAQ", "Organization": "Organisations-Angaben", "Product": "Produktdaten",
              "BreadcrumbList": "Brotkrumen", "AggregateRating": "Bewertungen", "Review": "Rezensionen",
              "LocalBusiness": "lokaler Eintrag"}
    missing = [label for t, label in wanted.items() if t not in ld_types]
    if missing and ld_types:
        result.add(cat, "CHANCE", "Strukturierte Daten ausbaubar", "Es fehlen: " + ", ".join(missing) + ".")

    # Zitierfähige Inhalte: Ratgeber/Blog/FAQ-Links
    text = html.lower()
    content_signals = [w for w in ["ratgeber", "blog", "faq", "häufige fragen", "wissen", "magazin", "größenberater"] if w in text]
    if not content_signals:
        result.add(cat, "KRITISCH", "Keine zitierfähigen Inhalte erkennbar",
                   "Kein Hinweis auf Ratgeber, FAQ oder Wissensseiten — es gibt nichts, was eine KI zitieren könnte.")
    else:
        result.add(cat, "INFO", "Inhalts-Signale gefunden", "Gefunden: " + ", ".join(content_signals))


def check_tracking(result, html_all):
    cat = "Messung & Werbung"
    found, missing = [], []
    for name, patterns in TRACKER_PATTERNS.items():
        if any(re.search(p, html_all, re.I) for p in patterns):
            found.append(name)
        else:
            missing.append(name)
    result.stats["tracker_found"] = found

    core = {"Google Analytics 4": "KRITISCH", "Google Tag Manager": "KRITISCH", "Meta-Pixel": "KRITISCH"}
    for name, sev in core.items():
        if name in found:
            result.add(cat, "STÄRKE", f"{name} eingebunden", "Im Quelltext gefunden.")
        else:
            reason = {
                "Google Analytics 4": "Ohne GA4 lässt sich nicht sagen, welcher Kanal einen Auftrag gebracht hat.",
                "Google Tag Manager": "Ohne Tag Manager ist jede Messungs-Änderung ein Entwickler-Einsatz.",
                "Meta-Pixel": "Keine Wiederansprache von Besuchern, keine ähnlichen Zielgruppen.",
            }[name]
            result.add(cat, sev, f"Kein {name}", reason + " (Nicht im öffentlichen Quelltext — eine serverseitige Anbindung wäre gesondert zu prüfen.)")

    others = [f for f in found if f not in core]
    if others:
        result.add(cat, "INFO", "Weitere Mess-Werkzeuge", ", ".join(others))
    if found == ["Shopify-Pixel/Analytics"]:
        result.add(cat, "HOCH", "Nur der Shopify-Standardpixel aktiv",
                   "Damit sieht man Shop-Grundzahlen, aber keine kanalübergreifende Zuordnung von Werbe-Euro zu Umsatz.")


def check_performance(result, fetcher, soup, html, url):
    cat = "Performance & Technik-Kosten"
    resources = collect_resources(soup, url)
    result.stats["resource_count"] = len(resources)
    if len(resources) > 150:
        sev = "HOCH"
    elif len(resources) > 80:
        sev = "MITTEL"
    else:
        sev = "STÄRKE"
    result.add(cat, sev, f"{len(resources)} Einzelabrufe pro Seitenaufruf",
               "Jede Ressource kostet Ladezeit — unter 80 ist gut, über 150 bremst spürbar.", url)

    # Ladegewicht: HTML + gemessene Ressourcen (mit Obergrenze)
    total = len(html.encode("utf-8", errors="ignore"))
    largest = ("", 0)
    scripts = [u for u in resources if ".js" in urlparse(u).path]
    images = [u for u in resources if re.search(r"\.(png|jpe?g|gif|webp|avif|svg)", urlparse(u).path, re.I)]
    sample = resources[:MAX_RESOURCE_DOWNLOADS]
    for res_url in sample:
        size = fetcher.size_of(res_url)
        total += size
        if size > largest[1]:
            largest = (res_url, size)
    approx = len(resources) > len(sample)
    mb = total / 1_000_000
    result.stats["page_weight_mb"] = round(mb, 2)
    note = " (Stichprobe der ersten %d Ressourcen — echter Wert liegt höher)" % len(sample) if approx else ""
    if mb > 4:
        sev = "HOCH"
    elif mb > 2:
        sev = "MITTEL"
    else:
        sev = "STÄRKE"
    result.add(cat, sev, f"Ladegewicht ca. {mb:.1f} MB", f"Startseiten über 2 MB verlieren mobile Besucher{note}.", url)
    if largest[1] > 500_000:
        result.add(cat, "MITTEL", f"Größte Einzeldatei: {largest[1]//1024} KB",
                   largest[0], url)

    # Bildformate
    png_jpg = [u for u in images if re.search(r"\.(png|jpe?g)([?#]|$)", urlparse(u).path + "?", re.I)]
    modern = [u for u in images if re.search(r"\.(webp|avif)", urlparse(u).path, re.I)]
    if png_jpg and not modern:
        result.add(cat, "MITTEL", "Bilder im falschen Format",
                   f"{len(png_jpg)} Bilder als PNG/JPG, keines als WebP/AVIF — dieselben Bilder wären deutlich leichter.", url)

    # Fremde Schrift-Server
    foreign_fonts = sorted({urlparse(u).netloc for u in resources if any(h in u for h in FONT_HOSTS)})
    if foreign_fonts:
        result.add(cat, "MITTEL", "Schriften von fremden Servern",
                   ", ".join(foreign_fonts) + " — verzögert den Seitenaufbau und ist datenschutzrechtlich angreifbar.", url)

    # Bekannte Konfigurator-/App-Dopplungen
    apps = {"Zakeke": r"zakeke\.com", "InkyBay": r"inkybay\.com", "Customily": r"customily",
            "Teeinblue": r"teeinblue", "Printful": r"printful"}
    active = [name for name, pat in apps.items() if re.search(pat, html, re.I)]
    if len(active) > 1:
        result.add(cat, "HOCH", f"{len(active)} Konfigurator-Apps parallel aktiv",
                   " + ".join(active) + " — zwei Apps mit derselben Funktion kosten doppelt Geld und Ladezeit.", url)
    elif active:
        result.add(cat, "INFO", "Konfigurator-App aktiv", active[0], url)


def check_leads(result, soup, html, url):
    cat = "Lead-Erfassung & B2B"
    text = html.lower()

    # Newsletter
    email_inputs = soup.find_all("input", attrs={"type": "email"})
    newsletter = [i for i in email_inputs if "newsletter" in str(i.parent).lower() or "newsletter" in str(i.get("name", "")).lower()
                  or "subscribe" in str(i).lower() or "anmeld" in str(i.parent).lower()]
    if not email_inputs:
        result.add(cat, "KRITISCH", "Kein E-Mail-Anmeldefeld",
                   "Kein einziges E-Mail-Eingabefeld auf der Seite — jeder Besucher, der nicht kauft, ist dauerhaft verloren.", url)
    elif not newsletter:
        result.add(cat, "MITTEL", "E-Mail-Feld vorhanden, aber kein klarer Newsletter",
                   f"{len(email_inputs)} E-Mail-Feld(er) gefunden, keines eindeutig als Newsletter-Anmeldung erkennbar.", url)
    else:
        result.add(cat, "STÄRKE", "Newsletter-Anmeldung vorhanden", f"{len(newsletter)} Anmeldefeld(er) gefunden.", url)

    # Kontaktformular-Tiefe
    forms = soup.find_all("form")
    contact_forms = [f for f in forms if re.search(r"kontakt|contact", str(f), re.I)]
    for f in contact_forms[:1]:
        fields = f.find_all(["input", "textarea", "select"])
        visible = [i for i in fields if i.get("type") not in ("hidden", "submit", "button")]
        if len(visible) <= 5:
            result.add(cat, "KRITISCH", f"Kontaktformular mit nur {len(visible)} Feldern",
                       "Ohne Felder wie Verein/Firma, Stückzahl, Termin muss jede Anfrage telefonisch von vorn qualifiziert werden.", url)
        else:
            result.add(cat, "INFO", f"Kontaktformular mit {len(visible)} Feldern", "", url)

    # Telefonnummer klickbar
    tel_links = soup.find_all("a", href=re.compile(r"^tel:"))
    if not tel_links:
        result.add(cat, "MITTEL", "Keine klickbare Telefonnummer",
                   "Kein tel:-Link — mobil ist die Anruf-Hürde damit unnötig hoch.", url)

    # B2B-Signale
    present = sorted({label for key, label in B2B_SIGNALS.items() if key in text})
    missing = sorted(set(B2B_SIGNALS.values()) - set(present))
    if missing:
        result.add(cat, "HOCH", "B2B-Weg unvollständig",
                   "Es fehlen Signale für Großabnehmer: " + ", ".join(missing) + ".", url)
    if present:
        result.add(cat, "STÄRKE", "B2B-Signale vorhanden", ", ".join(present), url)

    # Bewertungen
    if not re.search(r"aggregaterating|ratingvalue|bewertung(en)?\b|rezension|trustpilot|trusted.?shops|judge\.me|loox|yotpo", html, re.I):
        result.add(cat, "HOCH", "Keine Bewertungen erkennbar",
                   "Null Sterne, null Rezensionen — das fehlende Vertrauenssignal für jeden größeren Auftrag.", url)


def check_trust(result, soup, html, base, url):
    cat = "Vertrauen & Details"
    # Rechtliches im Footer
    legal = {"Impressum": r"impressum", "Datenschutz": r"datenschutz", "AGB": r"\bagb\b",
             "Widerruf": r"widerruf"}
    link_text = " ".join(a.get_text(" ", strip=True) + " " + (a.get("href") or "") for a in soup.find_all("a")).lower()
    missing = [name for name, pat in legal.items() if not re.search(pat, link_text)]
    if missing:
        result.add(cat, "MITTEL", "Rechtliche Pflichtseiten unvollständig verlinkt",
                   "Nicht verlinkt gefunden: " + ", ".join(missing) + ".", url)

    # Mail-Adressen: mehrere Domains?
    mails = set(re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", html))
    mails = {m for m in mails if not re.search(r"\.(png|jpg|webp|svg|js|css)$", m)}
    domains = {m.split("@")[1].lower() for m in mails}
    result.stats["email_addresses"] = sorted(mails)
    if len(domains) > 1:
        result.add(cat, "MITTEL", "Zwei verschiedene Kontakt-Domains",
                   "Gefundene Mail-Adressen: " + ", ".join(sorted(mails)) + " — uneinheitlicher Absender senkt Vertrauen.", url)

    # Social-Media-Links
    socials = sorted({h for h in SOCIAL_HOSTS for a in soup.find_all("a", href=True) if h in a["href"]})
    if not socials:
        result.add(cat, "HOCH", "Kein einziger Social-Media-Link",
                   "Weder Instagram noch Facebook noch TikTok verlinkt — die Marke findet in den Kanälen der Zielgruppe nicht statt.", url)
    else:
        result.add(cat, "STÄRKE", "Social-Profile verlinkt", ", ".join(s.rstrip(".") for s in socials), url)

    # Leere / auf die Startseite zeigende Navigations-Links
    parsed_base = urlparse(base)
    home_targets = {"#", "/", base, base + "/", f"{parsed_base.scheme}://{parsed_base.netloc}", f"{parsed_base.scheme}://{parsed_base.netloc}/"}
    dead = []
    for a in soup.find_all("a", href=True):
        label = a.get_text(strip=True)
        href = a["href"].strip()
        target = urljoin(base, href)
        if label and len(label) > 2 and (href in ("#", "") or target in home_targets):
            if label.lower() not in ("home", "startseite", "logo") and not a.find("img"):
                dead.append(label)
    dead_counter = [f"„{l}“" for l, _ in Counter(dead).most_common(8)]
    if len(dead) >= 3:
        result.add(cat, "MITTEL", f"{len(dead)} Links führen nur zur Startseite oder ins Leere",
                   "Betroffen u. a.: " + ", ".join(dead_counter) + ".", url)

    # Verdächtige Dateinamen
    sloppy = []
    for img in soup.find_all("img", src=True):
        fname = urlparse(urljoin(base, img["src"])).path.rsplit("/", 1)[-1]
        for pat, reason in SLOPPY_FILENAME_PATTERNS:
            if pat.search(fname):
                sloppy.append(f"{fname[:60]} ({reason})")
                break
    if sloppy:
        result.add(cat, "MITTEL", "Dateinamen verraten die Werkstatt",
                   "; ".join(sloppy[:5]), url)


def check_language(result, soup, html, url):
    cat = "Sprache & Übersetzung"
    lang = (soup.find("html") or {}).get("lang", "") if soup.find("html") else ""
    text = norm_text(soup).lower()

    if lang.lower().startswith("de") or (not lang and re.search(r"\b(und|oder|für|nicht)\b", text)):
        # Englische Reste
        found = sorted({frag for frag in ENGLISH_FRAGMENTS if frag in text})
        if found:
            result.add(cat, "MITTEL", "Englische Reste im deutschen Auftritt",
                       "Gefunden: " + ", ".join(f"„{f}“" for f in found[:8]) + ".", url)
        # Maschinenübersetzungs-Indizien (in Navigation/Brotkrumen)
        nav_text = " ".join(n.get_text(" ", strip=True).lower() for n in soup.find_all(["nav", "ol", "ul"], class_=re.compile(r"breadcrumb|nav", re.I)))
        hints = [msg for word, msg in MACHINE_TRANSLATION_HINTS.items() if re.search(rf"\b{word}\b", nav_text)]
        if hints:
            result.add(cat, "HOCH", "Automatisch übersetzte Menüführung", "; ".join(hints) + " — steht auf jeder Unterseite.", url)
    if not lang:
        result.add(cat, "MITTEL", "Kein lang-Attribut", "Das <html>-Element nennt keine Sprache — schlecht für Screenreader und KI.", url)

    # Simple Tippfehler-Heuristik: doppelte Buchstabendreher in Großüberschriften
    for h in soup.find_all(["h1", "h2", "h3"]):
        t = h.get_text(" ", strip=True)
        if re.search(r"telefonsiche|kundenserivce|servcie|adresss", t, re.I):
            result.add(cat, "HOCH", "Tippfehler in Überschrift", f"„{t[:80]}“", url)


def check_accessibility(result, soup, url):
    cat = "Barrierefreiheit"
    imgs = [i for i in soup.find_all("img") if not i.find_parent("noscript")]
    missing_alt = [i for i in imgs if not (i.get("alt") or "").strip() and i.get("role") != "presentation"]
    if imgs:
        share = len(missing_alt) / len(imgs)
        if share > 0.5:
            sev = "HOCH"
        elif missing_alt:
            sev = "MITTEL"
        else:
            sev = "STÄRKE"
        result.add(cat, sev, f"{len(missing_alt)} von {len(imgs)} Bildern ohne Alternativtext",
                   "Fehlende Alt-Texte sind ein eindeutiger WCAG-Verstoß — seit 28.06.2025 gilt das Barrierefreiheitsstärkungsgesetz für Online-Shops." if missing_alt else "Alle Bilder haben Alternativtexte.", url)

    # Bedienhilfe-Widget als vermeintliche Lösung
    if re.search(r"userway|accessibe|accessiway|eye-?able|equalweb", str(soup), re.I):
        result.add(cat, "MITTEL", "Bedienhilfe-Widget im Einsatz",
                   "Ein eingebautes Overlay-Widget erfüllt die gesetzlichen Anforderungen nicht — das ist inzwischen mehrfach abgemahnt worden.", url)

    # Barrierefreiheitserklärung verlinkt?
    if not re.search(r"barrierefrei|accessibility", " ".join(a.get("href", "") + a.get_text() for a in soup.find_all("a")), re.I):
        result.add(cat, "MITTEL", "Keine Barrierefreiheitserklärung verlinkt",
                   "Für Online-Shops seit Juni 2025 Pflicht.", url)


def check_tech(result, fetcher, base, response):
    cat = "Technik-Basis"
    # Antwortzeit & HTTPS
    if response is not None:
        ms = int(response.elapsed.total_seconds() * 1000)
        result.stats["response_ms"] = ms
        sev = "STÄRKE" if ms < 800 else ("MITTEL" if ms < 2000 else "HOCH")
        result.add(cat, sev, f"Serverantwort in {ms} ms", "Unter 800 ms ist gut.", base)
        if not response.url.startswith("https://"):
            result.add(cat, "KRITISCH", "Seite läuft nicht über HTTPS", response.url, base)

    # robots.txt
    resp, _ = fetcher.get(urljoin(base, "/robots.txt"))
    if resp is not None and resp.status_code == 200 and "user-agent" in resp.text.lower():
        blocked_ai = [b for b in ["gptbot", "claudebot", "perplexitybot", "google-extended"]
                      if re.search(rf"user-agent:\s*{b}[\s\S]{{0,80}}disallow:\s*/\s*$", resp.text, re.I | re.M)]
        if blocked_ai:
            result.add(cat, "HOCH", "robots.txt sperrt KI-Crawler aus",
                       "Blockiert: " + ", ".join(blocked_ai) + " — die Marke kann in KI-Antworten gar nicht auftauchen.", urljoin(base, "/robots.txt"))
        else:
            result.add(cat, "STÄRKE", "robots.txt vorhanden und offen für KI-Crawler", "", urljoin(base, "/robots.txt"))
        sitemap_urls = re.findall(r"(?im)^sitemap:\s*(\S+)", resp.text)
    else:
        result.add(cat, "MITTEL", "Keine robots.txt", "", urljoin(base, "/robots.txt"))
        sitemap_urls = []

    # Sitemap
    candidates = sitemap_urls or [urljoin(base, "/sitemap.xml")]
    ok = False
    for sm in candidates[:3]:
        resp, _ = fetcher.get(sm)
        if resp is not None and resp.status_code == 200 and "<" in resp.text[:200]:
            ok = True
            break
    if ok:
        result.add(cat, "STÄRKE", "Sitemap vorhanden", candidates[0], candidates[0])
    else:
        result.add(cat, "HOCH", "Keine Sitemap gefunden", "Google und KI-Crawler finden Unterseiten nur mühsam.", candidates[0])


def check_brand_domains(result, soup, base, url):
    cat = "Marke & Domains"
    base_host = urlparse(base).netloc.lower().removeprefix("www.")
    ext_hosts = Counter()
    for a in soup.find_all("a", href=True):
        href = urljoin(base, a["href"])
        host = urlparse(href).netloc.lower().removeprefix("www.")
        if host and host != base_host and not any(s in host for s in SOCIAL_HOSTS + ["google.", "shopify", "calendly", "apple.", "klarna", "paypal"]):
            ext_hosts[host] += 1
    result.stats["external_domains_linked"] = dict(ext_hosts.most_common(10))
    # Ähnlich benannte Domains = Indiz für verstreute Markenpräsenz
    brand_core = re.sub(r"\.(de|com|net|at|ch|shop|eu)$", "", base_host).split(".")[-1]
    tokens = [t for t in re.split(r"[-_]", brand_core) if len(t) > 4]
    related = [h for h in ext_hosts if any(t in h for t in tokens)]
    if related:
        result.add(cat, "KRITISCH", "Marke auf mehrere Domains verteilt",
                   "Verwandte Domains verlinkt: " + ", ".join(related) +
                   " — jede Verlinkung und jedes Vertrauen von Google zahlt auf eine andere Adresse ein.", url)
    if ext_hosts:
        result.add(cat, "INFO", "Meistverlinkte fremde Domains",
                   ", ".join(f"{h} ({n}×)" for h, n in ext_hosts.most_common(5)), url)


# ---------------------------------------------------------------- Runner ---

def audit(start_url, extra_paths=()):
    fetcher = Fetcher()
    result = AuditResult(base_url=start_url)

    resp, err = fetcher.get(start_url)
    if resp is None:
        result.add("Technik-Basis", "KRITISCH", "Seite nicht erreichbar", err or "Unbekannter Fehler", start_url)
        return result
    if resp.status_code >= 400:
        result.add("Technik-Basis", "KRITISCH", f"Startseite antwortet mit HTTP {resp.status_code}", "", start_url)
        return result

    base = f"{urlparse(resp.url).scheme}://{urlparse(resp.url).netloc}"
    html = resp.text
    soup = BeautifulSoup(html, "html.parser")
    result.stats["final_url"] = resp.url
    result.stats["html_kb"] = len(html.encode()) // 1024

    # Externe Skripte für Tracking-Suche mitladen (begrenzt)
    script_bodies = []
    for s in soup.find_all("script", src=True)[:15]:
        src = urljoin(base, s["src"])
        r2, _ = fetcher.get(src)
        if r2 is not None and r2.status_code == 200 and len(r2.text) < 3_000_000:
            script_bodies.append(r2.text[:200_000])
    html_all = html + "\n".join(script_bodies)

    check_seo(result, soup, html, resp.url)
    check_geo(result, fetcher, soup, html, base)
    check_tracking(result, html_all)
    check_performance(result, fetcher, soup, html, resp.url)
    check_leads(result, soup, html, resp.url)
    check_trust(result, soup, html, base, resp.url)
    check_language(result, soup, html, resp.url)
    check_accessibility(result, soup, resp.url)
    check_tech(result, fetcher, base, resp)
    check_brand_domains(result, soup, base, resp.url)

    # Zusätzliche Unterseiten (nur SEO-/Sprach-/Barrierefreiheits-Checks)
    for path in extra_paths:
        page_url = urljoin(base, path)
        r2, err2 = fetcher.get(page_url)
        if r2 is None or r2.status_code >= 400:
            result.add("Technik-Basis", "HOCH", f"Unterseite nicht erreichbar: {path}",
                       err2 or f"HTTP {r2.status_code}", page_url)
            continue
        s2 = BeautifulSoup(r2.text, "html.parser")
        check_seo(result, s2, r2.text, page_url)
        check_language(result, s2, r2.text, page_url)
        check_accessibility(result, s2, page_url)

    return result


# ---------------------------------------------------------------- Output ---

def severity_counts(result):
    c = Counter(f.severity for f in result.findings)
    return {s: c.get(s, 0) for s in SEVERITIES}


def print_report(result, color=True):
    def paint(sev, text):
        if not color:
            return text
        return f"{ANSI.get(sev, '')}{text}{ANSI['reset']}"

    bold = (lambda t: f"{ANSI['bold']}{t}{ANSI['reset']}") if color else (lambda t: t)
    print()
    print(bold(f"WEBSITE-AUDIT · {result.base_url}"))
    if result.stats.get("final_url") and result.stats["final_url"] != result.base_url:
        print(f"  → weitergeleitet auf {result.stats['final_url']}")
    counts = severity_counts(result)
    print("  " + " · ".join(paint(s, f"{s}: {counts[s]}") for s in SEVERITIES if counts[s]))
    print()

    by_cat = {}
    for f in result.findings:
        by_cat.setdefault(f.category, []).append(f)
    order = {s: i for i, s in enumerate(SEVERITIES)}
    for cat, items in by_cat.items():
        print(bold(f"── {cat} " + "─" * max(1, 60 - len(cat))))
        for f in sorted(items, key=lambda x: order.get(x.severity, 99)):
            print(f"  [{paint(f.severity, f.severity)}] {f.title}")
            if f.detail:
                print(f"      {f.detail}")
            if f.url:
                print(f"      ↳ {f.url}")
        print()


def to_markdown(result):
    counts = severity_counts(result)
    lines = [f"# Website-Audit — {result.base_url}", ""]
    lines.append("| " + " | ".join(s for s in SEVERITIES if counts[s]) + " |")
    lines.append("|" + "---|" * len([s for s in SEVERITIES if counts[s]]))
    lines.append("| " + " | ".join(str(counts[s]) for s in SEVERITIES if counts[s]) + " |")
    lines.append("")
    by_cat = {}
    for f in result.findings:
        by_cat.setdefault(f.category, []).append(f)
    order = {s: i for i, s in enumerate(SEVERITIES)}
    for cat, items in by_cat.items():
        lines.append(f"## {cat}")
        lines.append("")
        for f in sorted(items, key=lambda x: order.get(x.severity, 99)):
            lines.append(f"- **{f.severity}** — **{f.title}**" + (f": {f.detail}" if f.detail else ""))
            if f.url:
                lines.append(f"  - {f.url}")
        lines.append("")
    if result.stats:
        lines.append("## Messwerte")
        lines.append("")
        for k, v in result.stats.items():
            lines.append(f"- `{k}`: {v}")
        lines.append("")
    lines.append(f"_Geprüft am {time.strftime('%d.%m.%Y %H:%M')} — ausschließlich anhand des öffentlichen Quelltexts._")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Website-Audit: SEO, GEO/KI-Sichtbarkeit, Messung, Leads, Vertrauen, Barrierefreiheit.")
    parser.add_argument("url", help="Start-URL, z. B. https://example.de")
    parser.add_argument("--pages", nargs="*", default=[], help="Zusätzliche Pfade, z. B. /kontakt /shop")
    parser.add_argument("--markdown", metavar="DATEI", help="Bericht als Markdown speichern")
    parser.add_argument("--json", metavar="DATEI", help="Befunde als JSON speichern")
    parser.add_argument("--no-color", action="store_true", help="Ohne Farben ausgeben")
    args = parser.parse_args()

    url = args.url if args.url.startswith("http") else "https://" + args.url
    result = audit(url, args.pages)
    print_report(result, color=not args.no_color and sys.stdout.isatty())

    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as fh:
            fh.write(to_markdown(result))
        print(f"Markdown-Bericht gespeichert: {args.markdown}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({"base_url": result.base_url, "stats": result.stats,
                       "findings": [asdict(f) for f in result.findings]}, fh, ensure_ascii=False, indent=2)
        print(f"JSON gespeichert: {args.json}")

    counts = severity_counts(result)
    sys.exit(2 if counts["KRITISCH"] else (1 if counts["HOCH"] else 0))


if __name__ == "__main__":
    main()
