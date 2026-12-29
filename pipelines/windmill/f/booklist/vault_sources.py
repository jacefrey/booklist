# API vault: the outside sources whose records we keep whole, and how to read
# them. Each source has a URL for one identifier's record and a parser that
# turns the stored body (JSON, or MARC XML text for the Library of Congress)
# into the same small set of attributes: name, other names, dates, a
# description, places, cited titles and the identifiers the record links to
# (its same-as assertions). Parsing is kept separate from fetching so the
# vault's raw bodies can be read again whenever these rules change.
import re

USER_AGENT = "booklist/0.1 (open-source reading-list builder)"

# Identifier schemes we compare. Fetchable ones have a record URL below.
SCHEMES = ["openlibrary", "wikidata", "lc", "viaf", "isni", "gnd", "bnf",
           "worldcat_entity", "goodreads", "librarything"]
LABELS = {"openlibrary": "Open Library", "wikidata": "Wikidata", "lc": "Library of Congress",
          "viaf": "VIAF", "isni": "ISNI", "gnd": "GND", "bnf": "BnF", "worldcat_entity": "WorldCat",
          "goodreads": "Goodreads", "librarything": "LibraryThing", "booklist": "Booklist"}

WD_PROPS = {"P648": "openlibrary", "P214": "viaf", "P244": "lc", "P227": "gnd", "P213": "isni",
            "P268": "bnf", "P10832": "worldcat_entity", "P2963": "goodreads", "P7400": "librarything"}
OL_REMOTE = {"wikidata": "wikidata", "viaf": "viaf", "isni": "isni", "goodreads": "goodreads",
             "librarything": "librarything", "lc_naf": "lc"}
VIAF_SOURCES = {"LC": "lc", "WKP": "wikidata", "ISNI": "isni", "DNB": "gnd", "BNF": "bnf"}


def norm_id(scheme, value):
    """One spelling per identifier, so the same ID from two sources compares equal."""
    v = str(value or "").strip()
    if scheme == "lc":
        v = re.sub(r"\s+", "", v)
        v = v.rsplit("/", 1)[-1]
    elif scheme == "isni":
        v = re.sub(r"\s+", "", v).upper()
    elif scheme == "bnf":
        m = re.search(r"(\d{8})", v)  # Wikidata adds a check character; VIAF does not
        v = m.group(1) if m else v
    elif scheme == "wikidata":
        v = v.rsplit("/", 1)[-1].upper()
    elif scheme == "openlibrary":
        v = v.rsplit("/", 1)[-1].upper()
    return v or None


def ident(scheme, value):
    v = norm_id(scheme, value)
    return f"{scheme}:{v}" if v else None


BNF_ALPHABET = "0123456789bcdfghjkmnpqrstvwxz"


def bnf_ark(value):
    """BnF record IDs end in a check character (the NOID check digit), which
    norm_id drops: 11909772 -> cb11909772t."""
    s = f"cb{value}"
    if not re.fullmatch(r"cb\d{8}", s):
        return None
    return s + BNF_ALPHABET[sum((i + 1) * BNF_ALPHABET.index(ch) for i, ch in enumerate(s)) % 29]


def bnf_query(value):
    from urllib.parse import quote
    ark = bnf_ark(value)
    return ark and ("https://data.bnf.fr/sparql?query=" +
                    quote(f"SELECT ?p ?o WHERE {{ <http://data.bnf.fr/ark:/12148/{ark}#about> ?p ?o }}"))


def url(scheme, value):
    if scheme == "bnf":
        return bnf_query(value)
    return {"openlibrary": f"https://openlibrary.org/authors/{value}.json",
            "wikidata": f"https://www.wikidata.org/wiki/Special:EntityData/{value}.json",
            "lc": f"https://id.loc.gov/authorities/names/{value}.marcxml.xml",
            "viaf": f"https://viaf.org/viaf/{value}",
            "isni": ("https://isni.oclc.org/sru/?operation=searchRetrieve&recordSchema=isni-b"
                     f"&query=pica.isn+%3D+%22{value}%22")}.get(scheme)


def page(scheme, value):
    """The human page for an identifier."""
    return {"openlibrary": f"https://openlibrary.org/authors/{value}",
            "wikidata": f"https://www.wikidata.org/wiki/{value}",
            "lc": f"https://id.loc.gov/authorities/names/{value}.html",
            "viaf": f"https://viaf.org/viaf/{value}",
            "isni": f"https://isni.org/isni/{value}",
            "gnd": f"https://d-nb.info/gnd/{value}",
            "bnf": f"https://data.bnf.fr/ark:/12148/{bnf_ark(value) or 'cb' + str(value)}",
            "worldcat_entity": f"https://id.oclc.org/worldcat/entity/{value}",
            "goodreads": f"https://www.goodreads.com/author/show/{value}",
            "librarything": f"https://www.librarything.com/author/{value}"}.get(scheme)


FETCHABLE = [s for s in SCHEMES if url(s, "12345678")]
ENDPOINT = {"openlibrary": "ol:author-record", "wikidata": "wd:entity", "lc": "lc:name-marc",
            "viaf": "viaf:cluster", "bnf": "bnf:person",
            "isni": "isni:record"}
ACCEPT = {"lc": "application/xml", "isni": "application/xml", "bnf": "application/sparql-results+json"}


def empty():
    return {"name": None, "names": [], "born": None, "died": None, "description": None,
            "places": [], "titles": [], "same_as": [], "redirect": None, "see_also": []}


def add_link(a, scheme, value, prop, **extra):
    i = ident(scheme, value)
    if i and all(x["to"] != i for x in a["same_as"]):
        a["same_as"].append({"to": i, "property": prop, **{k: v for k, v in extra.items() if v}})


def first_sentence(text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    m = re.match(r"(.{20,240}?[.!?])(\s|$)", text)
    return m.group(1) if m else (text[:240] or None)


def parse_openlibrary(body):
    a = empty()
    if not isinstance(body, dict):
        return a
    if (body.get("type") or {}).get("key") == "/type/redirect":
        a["redirect"] = ident("openlibrary", body.get("location"))
        if a["redirect"]:
            a["same_as"].append({"to": a["redirect"], "property": "redirect"})
        return a
    a["name"] = body.get("name")
    a["names"] = [n for n in [body.get("personal_name"), body.get("fuller_name"), *(body.get("alternate_names") or [])]
                  if n and n != a["name"]]
    a["born"], a["died"] = body.get("birth_date"), body.get("death_date")
    bio = body.get("bio")
    a["description"] = first_sentence(bio.get("value") if isinstance(bio, dict) else bio)
    for k, v in (body.get("remote_ids") or {}).items():
        if k in OL_REMOTE:
            add_link(a, OL_REMOTE[k], v, f"remote_ids.{k}")
    return a


def wd_time(claims, prop):
    for c in claims.get(prop, []):
        dv = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}
        t, p = dv.get("time"), dv.get("precision", 11)
        if t:
            t = t.lstrip("+").split("T")[0]
            return t[:4] if p <= 9 else t[:7] if p == 10 else t
    return None


def parse_wikidata(body):
    a = empty()
    ents = (body or {}).get("entities") or {}
    if not ents:
        return a
    qid, e = next(iter(ents.items()))
    if e.get("id") and e["id"] != qid:
        a["redirect"] = ident("wikidata", e["id"])
    a["name"] = ((e.get("labels") or {}).get("en") or {}).get("value")
    a["names"] = [x["value"] for x in (e.get("aliases") or {}).get("en", [])]
    a["description"] = ((e.get("descriptions") or {}).get("en") or {}).get("value")
    claims = e.get("claims") or {}
    a["born"], a["died"] = wd_time(claims, "P569"), wd_time(claims, "P570")
    for prop, scheme in WD_PROPS.items():
        for c in claims.get(prop, []):
            v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
            if isinstance(v, str) and c.get("rank") != "deprecated":
                # P1810 "subject named as": the name the other record uses, which shows
                # pen names and personas (an ID for "Galbraith, Robert" on Rowling's item).
                named = [((q.get("datavalue") or {}).get("value")) for q in (c.get("qualifiers") or {}).get("P1810", [])]
                add_link(a, scheme, v, prop, named_as=next((n for n in named if isinstance(n, str)), None),
                         rank=c.get("rank") if c.get("rank") == "preferred" else None)
    return a


def marc_fields(xml, tag):
    out = []
    for f in re.findall(rf'<marcxml:datafield[^>]*tag="{tag}"[^>]*>(.*?)</marcxml:datafield>', xml, re.S):
        out.append([(c, re.sub(r"\s+", " ", v).strip())
                    for c, v in re.findall(r'<marcxml:subfield code="(\w)">(.*?)</marcxml:subfield>', f, re.S)])
    return out


def trim(text):
    """Drop trailing commas and full stops, but keep the stop after an initial ('A. S.')."""
    h = str(text or "").strip().rstrip(",").strip()
    while h.endswith(".") and not re.search(r"(^|[\s.])[A-Z]\.$", h):
        h = h[:-1].rstrip(", ")
    return h


def direct_order(heading):
    """'Koestler, Arthur,' -> 'Arthur Koestler'."""
    h = trim(heading)
    if "," in h:
        last, rest = h.split(",", 1)
        return f"{rest.strip()} {last.strip()}".strip()
    return h


def parse_lc(xml):
    a = empty()
    if not isinstance(xml, str) or "<marcxml:" not in xml:
        return a
    for f in marc_fields(xml, "100")[:1]:
        sub = dict(f)
        a["name"] = direct_order(sub.get("a", ""))
        if sub.get("d"):
            m = re.match(r"(\d{4})?-(\d{4})?", sub["d"])
            if m:
                a["born"], a["died"] = m.group(1), m.group(2)
    for f in marc_fields(xml, "046")[:1]:
        sub = dict(f)
        a["born"] = sub.get("f") or a["born"]
        a["died"] = sub.get("g") or a["died"]
    a["names"] = [direct_order(dict(f).get("a", "")) for f in marc_fields(xml, "400") if dict(f).get("a")]
    for f in marc_fields(xml, "500"):  # other identities: pseudonyms, real names, earlier names
        sub = dict(f)
        if sub.get("a"):
            m = re.search(r"\(DLC\)\s*(\w+)", sub.get("0", ""))
            a["see_also"].append({"name": direct_order(sub["a"]), "to": ident("lc", m.group(1)) if m else None})
    a["places"] = [v for f in marc_fields(xml, "370") for c, v in f if c in "abc"]
    occ = [v for f in marc_fields(xml, "374") for c, v in f if c == "a"]
    a["description"] = "; ".join(occ) or None
    a["titles"] = [" ".join(v for c, v in f if c == "a") for f in marc_fields(xml, "670")]
    for f in marc_fields(xml, "024"):
        sub = dict(f)
        if sub.get("2") in SCHEMES and sub.get("a"):
            add_link(a, sub["2"], sub["a"], "024")
    return a


def strip_dates(heading):
    """'Lin, Tom, 1996-' or 'Byatt, A. S. (Antonia Susan), 1936-2023.' -> the name part."""
    h = re.sub(r"\(.*?\)", " ", str(heading or ""))
    h = re.sub(r",?\s*(b\.|d\.|ca\.|active|fl\.)?\s*\d{3,4}\??-?.*$", "", h)
    return trim(re.sub(r"\s+", " ", h))


def as_list(x):
    return x if isinstance(x, list) else [] if x is None else [x]


def parse_viaf(body):
    a = empty()
    c = (body or {}).get("ns1:VIAFCluster") if isinstance(body, dict) else None
    if not c:
        return a
    heads = as_list((c.get("ns1:mainHeadings") or {}).get("ns1:data"))
    if heads:  # the heading most member libraries use
        best = max(heads, key=lambda h: len(as_list((h.get("ns1:sources") or {}).get("ns1:s"))))
        a["name"] = direct_order(strip_dates(best.get("ns1:text")))
    a["names"] = sorted({direct_order(strip_dates(h.get("ns1:text"))) for h in heads} - {a["name"], ""})
    a["born"], a["died"] = (str(x) if x and str(x) not in ("0", "0000") else None
                            for x in (c.get("ns1:birthDate"), c.get("ns1:deathDate")))
    a["places"] = [str(d.get("ns1:text")) for d in as_list((c.get("ns1:nationalityOfEntity") or {}).get("ns1:data"))
                   if d.get("ns1:text")]
    a["titles"] = [str(w.get("ns1:title")) for w in as_list((c.get("ns1:titles") or {}).get("ns1:work"))
                   if isinstance(w, dict) and w.get("ns1:title")]
    a["n_libraries"] = len(as_list((c.get("ns1:sources") or {}).get("ns1:source")))
    for s in as_list((c.get("ns1:sources") or {}).get("ns1:source")):
        code, _, value = str(s.get("content") if isinstance(s, dict) else s).partition("|")
        if code in VIAF_SOURCES:
            add_link(a, VIAF_SOURCES[code], value, f"sources.{code}")
    return a


def parse_bnf(body):
    """data.bnf.fr: every triple about the person (SPARQL JSON)."""
    a = empty()
    rows = ((body or {}).get("results") or {}).get("bindings") if isinstance(body, dict) else None
    if not rows:
        return a
    by = {}
    for r in rows:
        by.setdefault(r["p"]["value"].rsplit("/", 1)[-1].rsplit("#", 1)[-1], []).append(r["o"]["value"])
    a["name"] = (by.get("name") or [None])[0]
    a["born"] = (by.get("firstYear") or [None])[0]
    a["died"] = (by.get("lastYear") or [None])[0]
    a["description"] = (by.get("biographicalInformation") or [None])[0]
    a["places"] = sorted({x.rsplit("/", 1)[-1].upper() for x in by.get("countryAssociatedWithThePerson", [])})
    for x in by.get("sameAs", []):
        m = re.match(r"https?://viaf\.org/viaf/(\d+)", x)
        if m:
            add_link(a, "viaf", m.group(1), "owl:sameAs")
    for x in by.get("seeAlso", []):  # the person's other identities (pen names)
        m = re.search(r"/cb(\d{8})\w#about", x)
        if m:
            a["see_also"].append({"name": None, "to": ident("bnf", m.group(1))})
    return a


def parse_isni(xml):
    """ISNI SRU (isni-b): each contributing library's form of the name. The
    record's name is the form most of them use; merged ISNIs are its old IDs."""
    a = empty()
    if not isinstance(xml, str) or "<ISNIAssigned>" not in xml:
        return a
    counts, born = {}, []
    for m in re.finditer(r"<personalName>(.*?)</personalName>", xml, re.S):
        block = m.group(1)
        sur = re.search(r"<surname>(.*?)</surname>", block)
        fore = re.search(r"<forename>(.*?)</forename>", block)
        if not sur:
            continue
        n = " ".join(x for x in [fore and fore.group(1).strip(), sur.group(1).strip()] if x)
        counts[n] = counts.get(n, 0) + len(re.findall(r"<source>", block))
        d = re.search(r"<marcDate>(\d{4})", block)
        if d:
            born.append(d.group(1))
    if counts:
        ranked = sorted(counts, key=lambda n: -counts[n])
        a["name"], a["names"] = ranked[0], ranked[1:]
    a["born"] = max(set(born), key=born.count) if born else None
    for m in re.finditer(r"<mergedISNI>(\d{15}[\dX])</mergedISNI>", xml):
        add_link(a, "isni", m.group(1), "mergedISNI")
    return a


PARSERS = {"openlibrary": parse_openlibrary, "wikidata": parse_wikidata, "lc": parse_lc, "viaf": parse_viaf, "bnf": parse_bnf, "isni": parse_isni}


def parse(scheme, body):
    return PARSERS[scheme](body)


def main(scheme: str, body):
    """Windmill entry point: parse one stored record."""
    return parse(scheme, body)
