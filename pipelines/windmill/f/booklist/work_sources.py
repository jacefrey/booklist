"""Work and edition sources for the API vault: identifiers, URLs and parsers.

Identifiers are `<scheme>:<value>`, as for authors (vault_sources.py):
- openlibrary:OL…W   an Open Library work      (/works/{id}.json)
- ol-editions:OL…W   the editions of that work (/works/{id}/editions.json)
- wikidata:Q…        a work or edition item    (Special:EntityData)
- isbndb:978…        ISBNdb's record for an ISBN-13
- lccat:978…         Library of Congress catalogue records for an ISBN-13 (SRU, MARC XML)

ISBN witnesses (isbn_arbiter.py), each keyed by ISBN-13:
- gbooks:978…        Google Books volumes for the ISBN (only those carrying it count)
- libris:978…        LIBRIS (Swedish union catalogue) records
- dnb:978…           German National Library (SRU, Dublin Core)
- bnfcat:978…        BnF catalogue (SRU, Dublin Core)
- ia:978…            Internet Archive items with that ISBN in their metadata
- ol-isbn:978…       Open Library search: every work with an edition carrying the ISBN
Searches for a work's other editions, keyed by a normalised query:
- isbndb-title:<title>          ISBNdb title search
- gbooks-search:<title>|<author> Google Books title and author search
And isbnrange:current, ISBN International's range message (for hyphenation
and the publisher's registrant prefix).

Every parser returns plain attributes (see `work()` and `edition()`), plus
`links`: identifiers the record says it is the same as, or is related to.
"""
import html
import re
import unicodedata
from urllib.parse import quote

from f.booklist import vault_sources as V

LABELS = {"booklist": "Booklist", "openlibrary": "Open Library", "wikidata": "Wikidata",
          "isbndb": "ISBNdb", "lccat": "LC catalogue", "lc": "Library of Congress", "bnf": "BnF",
          "gbooks": "Google Books", "libris": "LIBRIS", "dnb": "DNB", "bnfcat": "BnF catalogue",
          "ia": "Internet Archive", "ol-isbn": "Open Library search",
          "goodreads_work": "Goodreads", "librarything_work": "LibraryThing", "oclc_work": "OCLC work"}

# Wikidata work properties: identifiers, then attributes.
WD_WORK_IDS = {"P648": "openlibrary", "P244": "lc", "P268": "bnf", "P8383": "goodreads_work",
               "P1085": "librarything_work", "P5331": "oclc_work"}

ENDPOINTS = {"openlibrary": "ol:work-record", "ol-editions": "ol:work-editions", "wikidata": "wd:entity",
             "isbndb": "isbndb:book", "lccat": "lc:catalog-isbn", "gbooks": "gbooks:isbn",
             "libris": "libris:isbn", "dnb": "dnb:isbn", "bnfcat": "bnfcat:isbn", "ia": "ia:isbn",
             "ol-isbn": "ol:isbn-records", "isbndb-title": "isbndb:title-search", "gbooks-search": "gbooks:search",
             "isbnrange": "isbn:ranges", "ol-title-search": "ol:title-search", "ol-q-search": "ol:title-search"}
ACCEPT = {"lccat": "application/xml", "dnb": "application/xml", "bnfcat": "application/xml",
          "isbnrange": "application/xml"}


def url(scheme, value):
    if scheme == "openlibrary" and value.endswith("W"):
        return f"https://openlibrary.org/works/{value}.json"
    if scheme == "ol-editions":
        return f"https://openlibrary.org/works/{value}/editions.json?limit=1000"
    if scheme == "isbndb":
        return f"https://api2.isbndb.com/book/{value}"
    if scheme == "gbooks":
        return f"https://www.googleapis.com/books/v1/volumes?q=isbn:{value}&maxResults=20"
    if scheme == "gbooks-search":
        t, _, a = value.partition("|")
        return ("https://www.googleapis.com/books/v1/volumes?maxResults=40&q="
                + quote(f'intitle:"{t}"' + (f' inauthor:"{a}"' if a else "")))
    if scheme == "libris":
        return f"https://libris.kb.se/xsearch?query=isbn:{value}&format=json&n=20"
    if scheme == "dnb":
        return ("https://services.dnb.de/sru/dnb?version=1.1&operation=searchRetrieve&maximumRecords=10"
                f"&recordSchema=oai_dc&query=num%3D{value}")
    if scheme == "bnfcat":
        return ("https://catalogue.bnf.fr/api/SRU?version=1.2&operation=searchRetrieve&maximumRecords=10"
                f"&recordSchema=dublincore&query=" + quote(f'bib.isbn adj "{value}"'))
    if scheme == "ia":
        return ("https://archive.org/advancedsearch.php?rows=20&output=json&q=" + quote(f"isbn:{value}")
                + "".join(f"&fl[]={f}" for f in ("identifier", "title", "creator", "publisher", "date", "isbn",
                                                  "imagecount")))
    if scheme == "ol-isbn":
        return (f"https://openlibrary.org/search.json?isbn={value}&limit=20"
                "&fields=key,title,author_name,author_key,first_publish_year")
    if scheme == "ol-title-search":  # value: title|author (author may be empty)
        t, _, a = value.partition("|")
        return ("https://openlibrary.org/search.json?limit=20&title=" + quote(t)
                + (f"&author={quote(a)}" if a else "")
                + "&fields=key,title,subtitle,author_name,author_key,first_publish_year,edition_count,language")
    if scheme == "ol-q-search":  # value: free text (title and surname)
        return ("https://openlibrary.org/search.json?limit=20&q=" + quote(value)
                + "&fields=key,title,subtitle,author_name,author_key,first_publish_year,edition_count,language")
    if scheme == "isbndb-title":
        return f"https://api2.isbndb.com/books/{quote(value)}?page=1&pageSize=100&column=title"
    if scheme == "isbnrange":
        return "https://www.isbn-international.org/export_rangemessage.xml"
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
               ("97889", "ko"), ("9785", "ru"), ("978975", "tr"), ("978605", "tr"), ("97883", "pl"), ("97882", "no"),
               ("97891", "sv"), ("97887", "da"), ("978965", "he"), ("9787", "zh"),
               ("97910", "fr"), ("97911", "ko"), ("97912", "it")]


def isbn_language(isbn):
    return next((l for p, l in ISBN_GROUPS if isbn and isbn.startswith(p)), None)


def valid_isbn(raw):
    """Is this ISBN, as written, well formed with a correct check digit?"""
    s = re.sub(r"[^0-9Xx]", "", str(raw or "")).upper()
    if len(s) == 10 and s[:9].isdigit() and (s[9].isdigit() or s[9] == "X"):
        return sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(s)) % 11 == 0
    if len(s) == 13 and s.isdigit():
        return sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(s)) % 10 == 0
    return False


def isbn10(i13):
    if not i13 or not i13.startswith("978") or len(i13) != 13:
        return None
    core = i13[3:12]
    c = (11 - sum((10 - i) * int(d) for i, d in enumerate(core)) % 11) % 11
    return core + ("X" if c == 10 else str(c))


def parse_ranges(xml):
    """ISBN International's range message: [(prefix digits, agency, [(lo, hi, length)])]."""
    out = []
    for g in re.findall(r"<Group>(.*?)</Group>", xml or "", re.S):
        pre = re.search(r"<Prefix>(.*?)</Prefix>", g).group(1)
        agency = re.search(r"<Agency>(.*?)</Agency>", g).group(1)
        rules = [(int(lo), int(hi), int(n)) for lo, hi, n in
                 re.findall(r"<Range>(\d+)-(\d+)</Range>\s*<Length>(\d+)</Length>", g)]
        out.append((pre.replace("-", ""), agency, rules))
    return sorted(out, key=lambda x: -len(x[0]))


def split_isbn(i13, ranges):
    """(hyphenated ISBN, registrant prefix, agency), or (None, None, None)."""
    for pre, agency, rules in ranges or []:
        if i13 and i13.startswith(pre):
            rest = i13[len(pre):]
            n = int(rest[:7].ljust(7, "0"))
            ln = next((L for lo, hi, L in rules if lo <= n <= hi), 0)
            if not ln:
                return None, None, agency
            reg = rest[:ln]
            p = f"{pre[:3]}-{pre[3:]}"
            return f"{p}-{reg}-{rest[ln:-1]}-{rest[-1]}", f"{p}-{reg}", agency
    return None, None, None


def isbn13(x):
    s = re.sub(r"[^0-9Xx]", "", str(x or ""))
    if not re.fullmatch(r"\d{13}|\d{9}[\dXx]", s):  # X only as an ISBN-10's check digit
        return None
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
    a["parts"] = [f"wikidata:{x}" for x in wd_values(cl, "P527")]      # has part (a collection's contents)
    a["part_of"] = [f"wikidata:{x}" for x in wd_values(cl, "P361")]    # part of
    a["awards"] = wd_values(cl, "P166")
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


def marc_fields(rec, tag):
    """[(ind1, ind2, [(code, value)])] for a datafield tag, values unescaped and in NFC."""
    out = []
    for i1, i2, f in re.findall(rf'<datafield[^>]*tag="{tag}"[^>]*?ind1="(.)"[^>]*?ind2="(.)"[^>]*>(.*?)</datafield>',
                                rec, re.S):
        out.append((i1, i2, [(c, unicodedata.normalize("NFC", html.unescape(re.sub(r"\s+", " ", v).strip())))
                             for c, v in re.findall(r'<subfield code="(\w)">(.*?)</subfield>', f, re.S)]))
    return out


def title_parts(rec):
    """The title fields of a MARC record, as recorded (ISBD punctuation kept; edition_names.py reads it):
    245 (title statement, with its non-filing count), 240/130 (uniform title), 246 (variant titles),
    041 (languages: $a text, $h original), the 880 field paired with 245 (title in the original
    script), and contributors named as translators (700 $e/$4)."""
    out = {}
    f245 = marc_fields(rec, "245")
    if f245:
        i1, i2, sub = f245[0]
        out["245"] = {"subfields": sub, "nonfiling": int(i2) if i2.isdigit() else 0}
    for tag in ("240", "130"):
        f = marc_fields(rec, tag)
        if f:
            out["uniform"] = {"tag": tag, "subfields": f[0][2]}
            break
    out["246"] = [{"ind2": i2, "subfields": sub} for i1, i2, sub in marc_fields(rec, "246")]
    f041 = marc_fields(rec, "041")
    if f041:
        out["041"] = {c: [v for c2, v in f041[0][2] if c2 == c] for c in {c for c, _ in f041[0][2]}}
    for i1, i2, sub in marc_fields(rec, "880"):
        link = dict(sub).get("6", "")
        if link.startswith("245"):
            out["880_245"] = {"subfields": [(c, v) for c, v in sub if c != "6"], "nonfiling": int(i2) if i2.isdigit() else 0}
    out["translators"] = [V.direct_order(dict(sub).get("a", "").rstrip(",. "))
                          for i1, i2, sub in marc_fields(rec, "700")
                          if any(c in ("e", "4") and v.lower().startswith(("transl", "trl")) for c, v in sub)]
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
    a["title_parts"] = title_parts(pick)
    return a


# ---------------------------------------------------------------- ISBN witnesses

def witness(src, ident, title=None, authors=None, publisher=None, year_=None, pages=None, isbns=None):
    return {"src": src, "id": ident, "title": norm(title) if title else None,
            "authors": [a for a in (authors or []) if a], "publisher": publisher, "year": year(year_),
            "pages": pages, "isbns": sorted({i for i in map(isbn13, isbns or []) if i})}


def _list(v):
    return v if isinstance(v, list) else ([v] if v else [])


def parse_gbooks(body, isbn=None):
    """Volumes that carry the ISBN (Google's ISBN search also returns near matches)."""
    out = []
    for v in (body or {}).get("items", []) if isinstance(body, dict) else []:
        i = v.get("volumeInfo", {})
        ids = [x.get("identifier") for x in i.get("industryIdentifiers", [])]
        isbns = {isbn13(x) for x in ids if x and re.fullmatch(r"[0-9Xx]{10}|\d{13}", x)}
        if isbn and isbn not in isbns:
            continue
        out.append(witness("gbooks", f"gbooks:{v.get('id')}", " ".join(x for x in (i.get("title"), i.get("subtitle")) if x)
                           if isbn is None else i.get("title"), i.get("authors"), i.get("publisher"),
                           i.get("publishedDate"), i.get("pageCount"), list(isbns)))
    return out


def parse_libris(body, isbn=None):
    out = []
    for r in ((body or {}).get("xsearch") or {}).get("list", []) if isinstance(body, dict) else []:
        isbns = _list(r.get("isbn"))
        if isbn and isbns and isbn not in {isbn13(x) for x in isbns}:
            continue
        out.append(witness("libris", f"libris:{str(r.get('identifier', '')).rsplit('/', 1)[-1]}", r.get("title"),
                           [V.direct_order(a) if "," in a else a for a in _list(r.get("creator"))],
                           "; ".join(_list(r.get("publisher"))) or None, r.get("date"), None, isbns))
    return out


def parse_dc(xml, src, isbn=None):
    """Dublin Core records in an SRU response (DNB, BnF catalogue)."""
    out = []
    for n, rec in enumerate(re.split(r"<(?:\w+:)?recordData>", xml or "")[1:]):
        f = {}
        for k, v in re.findall(r"<dc:(\w+)[^>]*>(.*?)</dc:\1>", rec, re.S):
            f.setdefault(k, []).append(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", v)).strip())
        isbns = [m for x in f.get("identifier", []) for m in re.findall(r"[0-9Xx-]{10,17}", x) if isbn13(m)]
        if isbn and isbns and isbn not in {isbn13(x) for x in isbns}:
            continue
        title = (f.get("title") or [None])[0]
        title = re.split(r" / ", title)[0] if title else None
        # "Coetzee, J. M. (1940-....)" -> "Coetzee, J. M.": drop the dates, keep the initials
        authors = [re.sub(r"[\s,]*\d{3,4}-?(\d{3,4}|\.{2,4})?\.?\s*$", "", re.sub(r"\s*\(.*?\)", "", a)).strip(" ,")
                   for a in f.get("creator", [])]
        authors = [a for a in authors if a]
        out.append(witness(src, f"{src}:{isbn}#{n + 1}", title,
                           [V.direct_order(a) if "," in a else a for a in authors],
                           "; ".join(f.get("publisher", [])) or None, (f.get("date") or [None])[0], None, isbns))
    return out


def parse_ia(body, isbn=None):
    out = []
    for d in ((body or {}).get("response") or {}).get("docs", []) if isinstance(body, dict) else []:
        out.append(witness("ia", f"ia:{d.get('identifier')}", d.get("title"),
                           [V.direct_order(a) if "," in a else a for a in _list(d.get("creator"))],
                           "; ".join(_list(d.get("publisher"))) or None, d.get("date"), d.get("imagecount"),
                           _list(d.get("isbn"))))
    return out


def parse_ol_isbn(body, isbn=None):
    """Open Library works with an edition carrying the ISBN."""
    out = []
    for d in (body or {}).get("docs", []) if isinstance(body, dict) else []:
        w = witness("ol-isbn", f"openlibrary:{ol_key(d.get('key'))}", d.get("title"), d.get("author_name"),
                    None, d.get("first_publish_year"), None, [isbn] if isbn else [])
        w["author_ids"] = [f"openlibrary:{k}" for k in d.get("author_key", [])]
        out.append(w)
    return out


def parse_isbndb_search(body):
    out = []
    for b in (body or {}).get("books", []) if isinstance(body, dict) else []:
        out.append(witness("isbndb", f"isbndb:{b.get('isbn13')}", b.get("title"), b.get("authors"), b.get("publisher"),
                           b.get("date_published"), b.get("pages"), [b.get("isbn13"), b.get("isbn10")]))
        out[-1]["format"] = b.get("binding")
    return out


WITNESSES = {"gbooks": parse_gbooks, "libris": parse_libris, "ia": parse_ia, "ol-isbn": parse_ol_isbn,
             "dnb": lambda b, i=None: parse_dc(b, "dnb", i), "bnfcat": lambda b, i=None: parse_dc(b, "bnfcat", i)}

