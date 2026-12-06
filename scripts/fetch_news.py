#!/usr/bin/env python3
"""Liest die Meldungen von www.loehningen.ch und schreibt sie als JSON fuer die App.

Laeuft per GitHub Actions zweimal taeglich (siehe .github/workflows/news.yml).
Schreibt die Datei nur, wenn sich der Inhalt geaendert hat.
Aufruf: python scripts/fetch_news.py data/news.json
"""
import base64
import datetime as dt
import html as htmlmod
import json
import re
import sys
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

BASE = "https://www.loehningen.ch"
LIST_URL = BASE + "/home/news"
MAX_ITEMS = 15
UA = {"User-Agent": "Loehningen-App-Prototyp (github.com/6jkw57kngm-cyber/loehningen-app)"}
MONTHS = {m: i for i, m in enumerate(
    ["januar", "februar", "märz", "april", "mai", "juni", "juli", "august",
     "september", "oktober", "november", "dezember"], 1)}
KEEP = {"p", "h2", "h3", "h4", "h5", "ul", "ol", "li", "strong", "b", "em", "i", "a", "br",
        "table", "thead", "tbody", "tr", "td", "th", "blockquote"}
DROP = {"script", "style", "iframe", "noscript", "form", "button", "input", "svg", "img"}


def get(url):
    r = requests.get(url, headers=UA, timeout=30)
    r.raise_for_status()
    if not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = "utf-8"
    return r.text


def parse_date(text):
    m = re.search(r"(\d{1,2})\.\s*([A-Za-zÄÖÜäöü]+)\s+(\d{4})", text)
    if not m:
        return None
    month = MONTHS.get(m.group(2).lower())
    if not month:
        return None
    return dt.date(int(m.group(3)), month, int(m.group(1)))


def parse_list(page):
    soup = BeautifulSoup(page, "html.parser")
    items, seen = [], set()
    for h in soup.select("h1, h2, h3"):
        box = (h.find_parent(attrs={"itemprop": "blogPost"})
               or h.find_parent(class_=re.compile(r"(^|\s)(item|blog-item|items-row)(\s|$)"))
               or h.parent)
        text = box.get_text(" ", strip=True)
        m = re.search(r"Erstellt:\s*(\d{1,2}\.\s*[A-Za-zÄÖÜäöü]+\s+\d{4})", text)
        if not m:
            continue
        a = (h.find("a", href=True)
             or box.find("a", class_="readmore", href=True)
             or box.find("a", href=re.compile(r"/home/news/|\.pdf($|\?)", re.I)))
        if not a:
            continue
        href = urljoin(LIST_URL, a["href"])
        if href in seen:
            continue
        seen.add(href)
        date = parse_date(m.group(1))
        nid = re.search(r"/news/(\d+)", href)
        items.append({
            "id": nid.group(1) if nid else href,
            "t": " ".join(h.get_text(" ", strip=True).split()),
            "iso": date.isoformat() if date else "",
            "u": href.replace(BASE, ""),
            "pdf": bool(re.search(r"\.pdf($|\?)", href, re.I)),
        })
    return items


def decode_cloak(span):
    """Joomla-Spamschutz fuer E-Mail-Adressen aufloesen (Joomla 3 und 4)."""
    if span.name == "joomla-hidden-mail":
        try:
            first = base64.b64decode(span.get("first", "")).decode()
            last = base64.b64decode(span.get("last", "")).decode()
            return f"{first}@{last}" if first and last else None
        except Exception:
            return None
    script = span.find_next("script")
    if not script or not script.string:
        return None
    parts = re.findall(r"addy[\w]*\s*=\s*(?:addy[\w]*\s*\+\s*)?((?:'[^']*'\s*\+?\s*)+);", script.string)
    if not parts:
        return None
    raw = "".join("".join(re.findall(r"'([^']*)'", p)) for p in parts)
    mail = htmlmod.unescape(raw)
    return mail if "@" in mail else None


def clean(node, base, out_soup, out):
    for ch in list(node.children):
        if isinstance(ch, NavigableString):
            if ch.__class__.__name__ in ("Comment", "Doctype", "Declaration"):
                continue
            out.append(str(ch))
            continue
        if not isinstance(ch, Tag):
            continue
        name = ch.name.lower()
        if name in DROP:
            continue
        if name == "joomla-hidden-mail" or (ch.get("id") or "").startswith("cloak"):
            mail = decode_cloak(ch)
            if mail:
                a = out_soup.new_tag("a", href="mailto:" + mail)
                a.string = mail
                out.append(a)
            else:
                out.append("(E-Mail auf loehningen.ch)")
            continue
        if name in KEEP:
            tag = out_soup.new_tag("h4" if re.fullmatch(r"h[2-5]", name) else name)
            if name == "a":
                href = urljoin(base, ch.get("href", ""))
                if re.match(r"^(https?:|mailto:|tel:)", href):
                    tag["href"] = href
            clean(ch, base, out_soup, tag)
            out.append(tag)
        else:
            clean(ch, base, out_soup, out)


def parse_article(page, url, title=""):
    soup = BeautifulSoup(page, "html.parser")
    body = (soup.select_one('[itemprop="articleBody"]') or soup.select_one(".item-page .article-body")
            or soup.select_one(".item-page") or soup.select_one("article"))
    if body is None or len(body.get_text(" ", strip=True)) < 40:
        # andere Seitenvorlage: gemeinsamer Bereich aller laengeren Absaetze (ohne Menues, Cookie-Hinweis usw.)
        for junk in soup.select("nav, header, footer, script, style, .breadcrumb, ul.menu, ul.nav"):
            junk.decompose()
        for junk in soup.find_all(lambda t: isinstance(t, Tag) and t.attrs is not None and re.search(
                r"cookie|consent|menu|navbar|footer|sidebar|moduletable",
                " ".join([t.get("id") or ""] + (t.get("class") or [])), re.I)):
            if not junk.decomposed:
                junk.decompose()
        paras = [p for p in soup.find_all("p") if len(p.get_text(" ", strip=True)) > 60]
        body = None
        if paras:
            chains = [[a for a in p.parents] for p in paras]
            common = [a for a in chains[0] if all(a in c for c in chains[1:])]
            body = common[0] if common else None
    if not body:
        return None, ""
    for junk in body.select("h1, .page-header, .article-info, dl.article-info, .pager, .icons, .tags, ul.pagenav"):
        junk.decompose()
    norm = lambda x: " ".join(x.split()).casefold()
    for hd in body.find_all(["h2", "h3", "h4", "h5"]):  # Titel steht in der App schon oben
        if title and norm(hd.get_text(" ")) == norm(title):
            hd.decompose()
    out_soup = BeautifulSoup("", "html.parser")
    wrap = out_soup.new_tag("div")
    clean(body, url, out_soup, wrap)
    for el in wrap.find_all(["p", "li", "h4"]):
        if not el.get_text(strip=True) and not el.find("a"):
            el.decompose()
    text = " ".join(wrap.get_text(" ", strip=True).split())
    if len(text) < 20:
        return None, ""
    teaser = text if len(text) <= 170 else text[:170].rsplit(" ", 1)[0] + " …"
    return "".join(str(c) for c in wrap.children).strip(), teaser


PAGES = {  # feste Seiten, deren ganzer Text in der App erscheint
    "zahlen": ("Löhningen in Zahlen", "/portrait/gemeinde-loehningen-in-zahlen"),
    "geschichte": ("Geschichte", "/portrait/geschichte"),
    "weinbau": ("Weinbau", "/portrait/weinbau"),
    "rundgang": ("Rundgang", "/portrait/rundgang"),
}


def write_if_changed(path, data):
    try:
        current = json.load(open(path, encoding="utf-8"))
        current.pop("updated", None)
    except Exception:
        current = None
    if current == data:
        print(path, "keine Aenderung")
        return
    data = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **data}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print(path, "geschrieben")


def update_pages(path):
    try:
        old = json.load(open(path, encoding="utf-8")).get("pages", {})
    except Exception:
        old = {}
    pages = {}
    for key, (title, u) in PAGES.items():
        try:
            html, _ = parse_article(get(BASE + u), BASE + u, title)
        except Exception as e:
            print("Fehler", u, e, file=sys.stderr)
            html = None
        pages[key] = {"t": title, "u": u, "html": html or (old.get(key) or {}).get("html")}
    write_if_changed(path, {"pages": pages})


def main(path):
    items = parse_list(get(LIST_URL))[:MAX_ITEMS]
    if not items:
        sys.exit("Keine Meldungen gefunden – Aufbau der Homepage geaendert?")
    try:
        old = {i["id"]: i for i in json.load(open(path, encoding="utf-8")).get("items", [])}
    except Exception:
        old = {}
    for it in items:
        if it["pdf"]:
            continue
        prev = old.get(it["id"])
        try:
            html, teaser = parse_article(get(BASE + it["u"]), BASE + it["u"], it["t"])
        except Exception as e:  # einzelne Meldung nicht erreichbar: alten Stand behalten
            print("Fehler", it["u"], e, file=sys.stderr)
            html, teaser = (prev or {}).get("html"), (prev or {}).get("s", "")
        it["html"], it["s"] = html, teaser
    new = {"source": LIST_URL, "items": items}
    try:
        current = json.load(open(path, encoding="utf-8"))
        current.pop("updated", None)
    except Exception:
        current = None
    if current == new:
        print("Keine Aenderung")
        return
    new = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **new}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(new, f, ensure_ascii=False, indent=1)
    print(f"{len(items)} Meldungen geschrieben")


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "data/news.json"
    main(out)
    update_pages(out.replace("news.json", "pages.json"))
