"""Work and edition sources for the API vault: identifiers, URLs and parsers.

Identifiers are `<scheme>:<value>`, as for authors (vault_sources.py):
- openlibrary:OL…W   an Open Library work      (/works/{id}.json)
- ol-editions:OL…W   the editions of that work (/works/{id}/editions.json)
- wikidata:Q…        a work or edition item    (Special:EntityData)
- isbndb:978…        ISBNdb's record for an ISBN-13
- lccat:978…         Library of Congress catalogue records for an ISBN-13 (SRU, MARC XML)

Every parser returns plain attributes (see `work()` and `edition()`), plus
`links`: identifiers the record says it is the same as, or is related to.
"""
import re

from f.booklist import vault_sources as V

LABELS = {"booklist": "Booklist", "openlibrary": "Open Library", "wikidata": "Wikidata",
          "isbndb": "ISBNdb", "lccat": "LC catalogue", "lc": "Library of Congress", "bnf": "BnF",
          "goodreads_work": "Goodreads", "librarything_work": "LibraryThing", "oclc_work": "OCLC work"}

# Wikidata work properties: identifiers, then attributes.
WD_WORK_IDS = {"P648": "openlibrary", "P244": "lc", "P268": "bnf", "P8383": "goodreads_work",
               "P1085": "librarything_work", "P5331": "oclc_work"}

ENDPOINTS = {"openlibrary": "ol:work-record", "ol-editions": "ol:work-editions", "wikidata": "wd:entity",
             "isbndb": "isbndb:book", "lccat": "lc:catalog-isbn"}
ACCEPT = {"lccat": "application/xml"}


def url(scheme, value):
    if scheme == "openlibrary" and value.endswith("W"):
        return f"https://openlibrary.org/works/{value}.json"
    if scheme == "ol-editions":
        return f"https://openlibrary.org/works/{value}/editions.json?limit=1000"
    if scheme == "isbndb":
        return f"https://api2.isbndb.com/book/{value}"
    if scheme == "lccat":
        return ("https://lx2.loc.gov/sru/lcdb?version=1.1&operation=searchRetrieve&maximumRecords=10"
                f"&recordSchema=marcxml&query=bath.isbn%3D{value}")
    return V.url(scheme, value)


def endpoint(scheme, value):
    return ENDPOINTS.get(scheme) or V.ENDPOINT.get(scheme)


def page(scheme, value):
    if scheme == "openlibrary":
        return f"https://openlibrary.org/{'works' if value.endswith('W') else 'books'}/{value}"
    if scheme == "wikidata":
        return f"https://www.wikidata.org/wiki/{value}"
    if scheme == "isbndb":
        return f"https://isbndb.com/book/{value}"
    if scheme == "lccat":
        return f"https://www.loc.gov/books/?q={value}"
    if scheme == "goodreads_work":
        return f"https://www.goodreads.com/work/editions/{value}"
    if scheme == "librarything_work":
        return f"https://www.librarything.com/work/{value}"
    return V.page(scheme, value) if scheme in V.SCHEMES else None


# ---------------------------------------------------------------- ISBNs

# ISBN-13 registration groups that imply a language (only unambiguous ones).
ISBN_GROUPS = [("97865", "pt"), ("97885", "pt"), ("978972", "pt"), ("978989", "pt"), ("9782", "fr"),
               ("97884", "es"), ("9783", "de"), ("97888", "it"), ("97890", "nl"), ("97894", "nl"), ("9784", "ja"),
               ("97889", "ko"), ("9785", "ru"), ("97875", "tr"), ("978605", "tr"), ("97883", "pl"), ("97882", "no"),
               ("97891", "sv"), ("97887", "da"), ("978965", "he"), ("9787", "zh")]


def isbn_language(isbn):
    return next((l for p, l in ISBN_GROUPS if isbn and isbn.startswith(p)), None)


def isbn13(x):
    s = re.sub(r"[^0-9Xx]", "", str(x or ""))
    if len(s) == 13 and s.isdigit():
        return s
    if len(s) == 10:
        core = "978" + s[:9]
        check = (10 - sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(core)) % 10) % 10
        return core + str(check)
    return None


def year(d):
    m = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", str(d or ""))
    return int(m.group(1)) if m else None


def norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip().rstrip(" /:;,.").strip()


# ---------------------------------------------------------------- shapes

def work():
    return {"title": None, "subtitle": None, "year": None, "form": [], "genre": [], "language": [],
            "country": [], "authors": [], "series": [], "subjects": [], "editions": [], "description": None,
            "links": []}


def edition():
    return {"title": None, "subtitle": None, "publisher": [], "date": None, "year": None, "pages": None,
            "language": [], "format": None, "authors": [], "author_names": [], "contributors": [],
            "isbn": [], "lccn": [], "oclc": [], "works": [], "edition": None, "links": []}


def link(a, scheme, value, prop):
    i = V.ident(scheme, value) if scheme in V.SCHEMES else (f"{scheme}:{value}" if value else None)
    if i and all(l["to"] != i for l in a["links"]):
        a["links"].append({"to": i, "property": prop})


# ---------------------------------------------------------------- Open Library

def ol_key(k):
    return str(k or "").rsplit("/", 1)[-1] or None


def parse_ol_work(body):
    a = work()
    if not isinstance(body, dict) or body.get("type", {}).get("key") == "/type/redirect":
        if isinstance(body, dict) and body.get("location"):
            link(a, "openlibrary", ol_key(body["location"]), "redirect")
        return a
    a["title"], a["subtitle"] = body.get("title"), body.get("subtitle")
    a["year"] = year(body.get("first_publish_date"))
    a["authors"] = [f"openlibrary:{ol_key((x.get('author') or {}).get('key'))}" for x in body.get("authors", [])
                    if (x.get("author") or {}).get("key")]
    a["subjects"] = body.get("subjects", [])
    d = body.get("description")
    a["description"] = V.first_sentence(d.get("value") if isinstance(d, dict) else d)
    for x in body.get("links", []):
        m = re.search(r"wikidata\.org/wiki/(Q\d+)", x.get("url", ""))
        if m:
            link(a, "wikidata", m.group(1), "links")
    return a


def parse_ol_edition(e):
    a = edition()
    a["key"] = f"openlibrary:{ol_key(e.get('key'))}"
    a["title"], a["subtitle"] = e.get("title"), e.get("subtitle")
    a["publisher"] = e.get("publishers", [])
    a["date"], a["year"] = e.get("publish_date"), year(e.get("publish_date"))
    a["pages"] = e.get("number_of_pages")
    a["language"] = [ol_key(x.get("key")) for x in e.get("languages", [])]
    a["format"] = e.get("physical_format")
    a["authors"] = [f"openlibrary:{ol_key(x.get('key'))}" for x in e.get("authors", []) if x.get("key")]
    a["author_names"] = [e["by_statement"]] if e.get("by_statement") else []
    a["contributors"] = [f"{c.get('name')} ({c.get('role')})" for c in e.get("contributors", []) if c.get("name")]
    a["isbn"] = sorted({i for i in map(isbn13, e.get("isbn_13", []) + e.get("isbn_10", [])) if i})
    a["lccn"], a["oclc"] = e.get("lccn", []), e.get("oclc_numbers", [])
    a["works"] = [f"openlibrary:{ol_key(x.get('key'))}" for x in e.get("works", [])]
    a["edition"] = e.get("edition_name")
    a["translation_of"] = e.get("translation_of")
    for i in a["isbn"]:
        link(a, "isbndb", i, "isbn")
        link(a, "lccat", i, "isbn")
    for k, v in (e.get("identifiers") or {}).items():
        if k in ("goodreads", "librarything") and v:
            link(a, f"{k}_edition", v[0], f"identifiers.{k}")
    return a


def parse_ol_editions(body):
    return [parse_ol_edition(e) for e in (body or {}).get("entries", [])] if isinstance(body, dict) else []


# ---------------------------------------------------------------- Wikidata

def wd_entity(body, qid):
    ents = (body or {}).get("entities") or {}
    return ents.get(qid) or (next(iter(ents.values())) if ents else None)


def wd_values(claims, prop):
    out = []
    for c in claims.get(prop, []):
        if c.get("rank") == "deprecated":
            continue
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, dict) and "id" in v:
            out.append(v["id"])
        elif isinstance(v, dict) and "time" in v:
            out.append(v["time"])
        elif isinstance(v, dict) and "text" in v:
            out.append(v["text"])
        elif isinstance(v, dict) and "amount" in v:
            out.append(v["amount"].lstrip("+"))
        elif v is not None:
            out.append(v)
    return out


def parse_wd_work(body, qid):
    a = work()
    e = wd_entity(body, qid)
    if not e:
        return a
    cl = e.get("claims") or {}
    a["title"] = (wd_values(cl, "P1476") or [None])[0] or ((e.get("labels") or {}).get("en") or {}).get("value")
    a["subtitle"] = (wd_values(cl, "P1680") or [None])[0]
    years = [year(t) for t in wd_values(cl, "P577")]
    a["year"] = min([y for y in years if y], default=None)
    a["form"] = wd_values(cl, "P7937") or [x for x in wd_values(cl, "P31") if x != "Q7725634"]
    a["genre"] = wd_values(cl, "P136")
    a["language"] = wd_values(cl, "P407")
    a["country"] = wd_values(cl, "P495")
    a["authors"] = [f"wikidata:{x}" for x in wd_values(cl, "P50")]
    a["series"] = wd_values(cl, "P179")
    a["editions"] = [f"wikidata:{x}" for x in wd_values(cl, "P747")]
    a["description"] = ((e.get("descriptions") or {}).get("en") or {}).get("value")
    a["instance_of"] = wd_values(cl, "P31")
    a["edition_of"] = [f"wikidata:{x}" for x in wd_values(cl, "P629")]
    for p, scheme in WD_WORK_IDS.items():
        for v in wd_values(cl, p):
            link(a, scheme, v, p)
    return a


def parse_wd_edition(body, qid):
    a = edition()
    e = wd_entity(body, qid)
    if not e:
        return a
    cl = e.get("claims") or {}
    a["key"] = f"wikidata:{qid}"
    a["title"] = (wd_values(cl, "P1476") or [None])[0] or ((e.get("labels") or {}).get("en") or {}).get("value")
    a["subtitle"] = (wd_values(cl, "P1680") or [None])[0]
    a["publisher"] = wd_values(cl, "P123")
    d = (wd_values(cl, "P577") or [None])[0]
    a["date"], a["year"] = (d or "").lstrip("+")[:10] or None, year(d)
    a["pages"] = (wd_values(cl, "P1104") or [None])[0]
    a["language"] = wd_values(cl, "P407")
    a["authors"] = [f"wikidata:{x}" for x in wd_values(cl, "P50")]
    a["contributors"] = [f"{x} (translator)" for x in wd_values(cl, "P655")]
    a["isbn"] = sorted({i for i in map(isbn13, wd_values(cl, "P212") + wd_values(cl, "P957")) if i})
    a["works"] = [f"wikidata:{x}" for x in wd_values(cl, "P629")]
    a["oclc"] = wd_values(cl, "P243")
    for i in a["isbn"]:
        link(a, "isbndb", i, "P212")
    return a


# ---------------------------------------------------------------- ISBNdb

def parse_isbndb(body):
    a = edition()
    b = (body or {}).get("book") if isinstance(body, dict) else None
    if not b:
        return a
    a["title"] = b.get("title")
    a["title_long"] = b.get("title_long")
    a["publisher"] = [b["publisher"]] if b.get("publisher") else []
    a["date"], a["year"] = b.get("date_published"), year(b.get("date_published"))
    a["pages"] = b.get("pages")
    a["language"] = [b["language"]] if b.get("language") else []
    a["format"] = b.get("binding")
    a["author_names"] = b.get("authors") or []
    a["isbn"] = sorted({i for i in map(isbn13, [b.get("isbn13"), b.get("isbn10")]) if i})
    a["edition"] = b.get("edition")
    return a


# ---------------------------------------------------------------- LC catalogue

def marc_records(xml):
    return re.findall(r"<record[^>]*>(.*?)</record>", xml or "", re.S)


def marc(rec, tag):
    out = []
    for f in re.findall(rf'<datafield[^>]*tag="{tag}"[^>]*>(.*?)</datafield>', rec, re.S):
        out.append([(c, re.sub(r"\s+", " ", v).strip())
                    for c, v in re.findall(r'<subfield code="(\w)">(.*?)</subfield>', f, re.S)])
    return out


def control(rec, tag):
    m = re.search(rf'<controlfield tag="{tag}">(.*?)</controlfield>', rec, re.S)
    return m.group(1) if m else ""


def parse_lccat(xml, isbn=None):
    """The catalogue record for this ISBN (the first whose 020 lists it)."""
    a = edition()
    recs = marc_records(xml) if isinstance(xml, str) else []
    a["records"] = len(recs)
    pick = None
    for r in recs:
        isbns = {isbn13(v.split(" ")[0]) for f in marc(r, "020") for c, v in f if c == "a"}
        if not isbn or isbn in isbns:
            pick, a["isbn"] = r, sorted(i for i in isbns if i)
            break
    if not pick:
        return a
    t = dict(next(iter(marc(pick, "245")), []))
    a["title"], a["subtitle"] = norm(t.get("a")), norm(t.get("b")) or None
    pub = next(iter(marc(pick, "264") or marc(pick, "260")), [])
    a["publisher"] = [norm(v) for c, v in pub if c == "b"]
    a["date"] = next((norm(v) for c, v in pub if c == "c"), None)
    f008 = control(pick, "008")
    a["year"] = year(f008[7:11]) or year(a["date"])
    a["language"] = [f008[35:38]] if len(f008) >= 38 and f008[35:38].strip() else []
    a["pages"] = next((norm(v) for f in marc(pick, "300") for c, v in f if c == "a"), None)
    a["author_names"] = [V.direct_order(v) for f in marc(pick, "100") for c, v in f if c == "a"]
    a["contributors"] = [V.direct_order(dict(f).get("a", "")) + (f" ({norm(dict(f)['e'])})" if dict(f).get("e") else "")
                         for f in marc(pick, "700") if dict(f).get("a")]
    a["edition"] = next((norm(v) for f in marc(pick, "250") for c, v in f if c == "a"), None)
    a["lccn"] = [v.strip() for f in marc(pick, "010") for c, v in f if c == "a"]
    a["oclc"] = [re.sub(r"\D", "", v) for f in marc(pick, "035") for c, v in f if c == "a" and "OCoLC" in v]
    return a
