#!/usr/bin/env python3
"""Build the API vault for one author's works and editions, and render three
cross-reference matrices per work:

1. work x source: the work's attributes as each source records it (our
   record, the Open Library work, the Wikidata work item), with a golden
   value first;
2. work x edition: one row per edition we know of (Open Library's, plus
   Wikidata edition items), with the attributes across;
3. edition x source: for each ISBN, the edition as Open Library, ISBNdb, the
   Library of Congress catalogue and Wikidata record it.

    python pipelines/work_xref.py --author "Edwidge Danticat" --out OUT/

Run author_xref.py for the author first: the author's golden record (its
Wikidata and Open Library IDs) is what each source's credited author is
checked against. Every record fetched is kept in the vault as a response
satellite (insert-only when it changes). The script also writes:
- vault.embodiment: work -> edition, as each source says;
- vault.authorship: work or edition -> the author it credits, as each source
  says (an identifier where the source has one, else "name:<as written>");
- vault.same_as: what each record says it is the same as (Wikidata's
  Open Library and LC links, an edition's ISBN records);
- vault.represents: our work -> its Open Library work;
- vault.golden: work:<work_id>, with the findings.
"""
import argparse
import hashlib
import html
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import name_match as NM  # noqa: E402
from f.booklist import vault_sources as V  # noqa: E402
from f.booklist import work_sources as W  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402
from author_decide import works_by  # noqa: E402

q, now, esc, cell = AX.q, AX.now, AX.esc, AX.cell
VAULT = AX.VAULT
WDQ = "https://query.wikidata.org/sparql"

# Placeholder, vendor and junk author records seen in bookseller imports.
PLACEHOLDER = re.compile(r"^(n/?a|unknown|anonymous \(publisher\)|various|various artists|.*\bstaff|.*\bpublishing"
                         r"|.*\bpublishers?|.*\bbooks)$", re.I)

# Wikidata forms that match ours (core.works.form_class).
FORMS = {"novel": {"Q8261", "Q7725634", "Q1318295", "Q571", "Q47461344"},
         "stories": {"Q1279564", "Q49084", "Q7725634", "Q571", "Q47461344", "Q115027434"}}
LANG = {"eng": "en", "en": "en", "english": "en", "Q1860": "en", "fre": "fr", "fr": "fr", "french": "fr",
        "Q150": "fr", "fra": "fr", "hat": "ht", "ht": "ht", "Q33491": "ht", "spa": "es", "es": "es", "spanish": "es",
        "Q1321": "es", "deu": "de", "ger": "de", "de": "de", "Q188": "de", "ita": "it", "it": "it", "Q652": "it",
        "por": "pt", "pt": "pt", "Q5146": "pt", "dut": "nl", "nl": "nl", "Q7411": "nl", "jpn": "ja", "Q5287": "ja",
        "swe": "sv", "Q9027": "sv", "nor": "no", "nob": "no", "nno": "no", "Q9043": "no", "dan": "da", "Q9035": "da", "kor": "ko", "Q9176": "ko",
        "chi": "zh", "Q7850": "zh", "heb": "he", "Q9288": "he", "pol": "pl", "Q809": "pl", "tur": "tr", "Q256": "tr"}


def lang(x):
    return LANG.get(str(x or "").strip().lower()) or LANG.get(str(x or "").strip()) or (str(x).lower() if x else None)


# ---------------------------------------------------------------- Wikidata queries, kept in the vault

def sparql(name, query, http, max_age_days=None):
    """A Wikidata query result, stored as a response satellite under wdq:<name>."""
    ident = f"wdq:{name}"
    latest = q(f"SELECT RAW d FROM {VAULT}.response AS d USE KEYS $k", {"k": [f"latest:{ident}"]})
    if latest and AX.fresh(latest[0], "wdq:sparql", max_age_days):
        b = q(f"SELECT RAW d.body FROM {VAULT}.response AS d USE KEYS $k", {"k": [latest[0]["response"]]})
        if b:
            return b[0]
    r = None
    for attempt in range(4):
        try:
            r = http.post(WDQ, data={"query": query}, timeout=120)
        except requests.RequestException:  # a dropped connection: wait and retry
            time.sleep(10 * (attempt + 1))
            continue
        if r.status_code == 200:
            break
        time.sleep(10 * (attempt + 1))
    if r is None:
        raise RuntimeError(f"Wikidata query {name} failed")
    r.raise_for_status()
    body = [{k: v["value"] for k, v in row.items()} for row in r.json()["results"]["bindings"]]
    rk, t = f"resp:{ident}:{AX.content_hash(200, body)}", now()
    q(f"UPSERT INTO {VAULT}.response (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": [
        {"k": rk, "v": {"type": "response", "identifier": ident, "scheme": "wdq", "endpoint": "wdq:sparql",
                        "url": WDQ + "?query=" + quote(query), "status": 200, "fetched_at": t, "body": body}},
        {"k": f"latest:{ident}", "v": {"type": "latest", "identifier": ident, "response": rk, "status": 200,
                                       "checked_at": t, "changed_at": t}}]})
    time.sleep(1)
    return body


def digest(items):
    return hashlib.sha1(json.dumps(sorted(items)).encode()).hexdigest()[:12]


def wd_by_ol(ol_ids, http, max_age):
    vals = " ".join(f'"{x}"' for x in sorted(ol_ids))
    rows = sparql(f"works-by-ol:{digest(ol_ids)}",
                  f"SELECT ?w ?ol WHERE {{ VALUES ?ol {{ {vals} }} ?w wdt:P648 ?ol }}", http, max_age)
    out = {}
    for r in rows:
        out.setdefault(r["ol"], []).append(r["w"].rsplit("/", 1)[-1])
    return out


def labels(qids, http, max_age):
    qids = sorted({x for x in qids if re.fullmatch(r"Q\d+", str(x or ""))})
    if not qids:
        return {}
    out = {}
    for n in range(0, len(qids), 200):
        part = qids[n:n + 200]
        rows = sparql(f"labels:{digest(part)}",
                      "SELECT ?i ?l WHERE { VALUES ?i { %s } ?i rdfs:label ?l FILTER(LANG(?l) = 'en') }"
                      % " ".join(f"wd:{x}" for x in part), http, max_age)
        out.update({r["i"].rsplit("/", 1)[-1]: r["l"] for r in rows})
    return out


# ---------------------------------------------------------------- our author and works

def our_author(name):
    a = AX.find_author(name)
    g = q("SELECT RAW g FROM booklist.vault.golden AS g USE KEYS $k", {"k": [f"author:{a['id']}"]})
    a["golden"] = g[0] if g else {}
    if not g:
        print(f"{a['name']}: no golden author record yet; run author_xref.py first", file=sys.stderr)
    ids = (a.get("ids") or {})
    ol = {ids.get("openlibrary")} | set(ids.get("openlibrary_duplicates") or [])
    ol |= {l["source_id"] for l in a["links"] if l["source"] == "openlibrary"}
    ol |= {i.split(":", 1)[1] for i in (a["golden"].get("ids") or {}).get("openlibrary", [])}
    a["ol_ids"] = {f"openlibrary:{x}" for x in ol if x}
    a["wd_ids"] = set((a["golden"].get("ids") or {}).get("wikidata", []))
    a["wd_ids"] |= {f"wikidata:{l['source_id']}" for l in a["links"] if l["source"] == "wikidata"}
    gn = ((a["golden"].get("name") or {}).get("value")) or a["name"]
    a["names"] = [gn, a["name"], *((a["golden"].get("names") or {}).get("value") or [])]
    # current values from the mart (bv_works.py); the v2 snapshot of Open Library's
    # search year and subjects, source data, from the hub
    a["works"] = q("SELECT m.work_id AS id, m.display_title AS title, m.first_pub_year AS year, "
                   "m.sources.first_pub_year AS year_from, m.form_class AS form, m.form_terms, "
                   "m.ids.openlibrary AS ol, w.seed.ol_first_pub AS ol_search_year, w.openlibrary.subjects AS subjects "
                   "FROM booklist.mart.works_current AS m JOIN booklist.core.works AS w ON KEYS m.work_id "
                   "WHERE m.author_id = $id ORDER BY m.first_pub_year, m.display_title", {"id": a["id"]})
    return a


def credits_ours(author, ident=None, name=None):
    """True, False, or None (can't tell)."""
    if ident and ident.startswith("openlibrary:"):
        return ident in author["ol_ids"]
    if ident and ident.startswith("wikidata:"):
        return ident in author["wd_ids"] if author["wd_ids"] else None
    if name:
        n = re.sub(r"\(.*?\)|\d{4}-?(\d{4})?", "", name)
        n = V.direct_order(n) if "," in n else n
        return any(AX.same_name(o, n) for o in author["names"] if o)
    return None


# ---------------------------------------------------------------- comparing values

def same_title(a, b):
    """Titles match after case, accents, punctuation, spacing and subtitles are set aside."""
    if not a or not b:
        return None

    def forms(t):
        t = html.unescape(str(t))
        out = [NM.norm_title(t), NM.norm_title(re.split(r"\s*(?::|\(|\[|\s[-\u2013\u2014]\s)", t)[0])]  # main title
        m = re.match(r"(.+?[.!?])\s", t + " ")
        if m and not ABBREV.search(m.group(1)) and len(m.group(1).split()) >= 2:
            out.append(NM.norm_title(m.group(1)))  # a first sentence, not "Mrs." or "Dr."
        return {x for x in out if x}

    xs, ys = forms(a), forms(b)
    if not xs or not ys:
        return None  # a title in a script we can't compare
    for x in xs:
        for y in ys:
            if x == y or x.replace(" ", "") == y.replace(" ", ""):
                return True
            short, long_ = sorted((x, y), key=len)
            # a subtitle run on without punctuation ("Portnoy's Complaint Special Archive Edition"), or
            # "Goodbye, Columbus and Five Short Stories": the shorter title starts the longer at a word
            # boundary and has two significant words, so "Night" is not "Nightwood" or "Night Train"
            words = [t for t in short.split() if t not in ("the", "a", "an")]
            if len(words) >= 2 and len(short) >= 8 and long_.startswith(short + " "):
                return True
    return False


ABBREV = re.compile(r"(?:^|\s)(mr|mrs|ms|dr|st|jr|sr|no|vol|pt|ch|[a-z])\.$", re.I)


def norm_pub(p):
    p = re.sub(r"[^a-z0-9 ]", " ", str(p or "").lower())
    p = re.sub(r"\b(inc|ltd|llc|co|publishers?|publishing|books?|press|group|company|the|imprint of)\b", " ", p)
    return " ".join(p.split()[:2])


def norm_pages(p):
    m = re.search(r"\d+(?=\s*p|\s*$)", str(p or "")) or re.search(r"\d{2,}", str(p or ""))
    return int(m.group(0)) if m else None


# ---------------------------------------------------------------- building

def gather(author, args, fetcher, http, stats):
    works = [w for w in author["works"] if w.get("ol")]
    ol_ids = [w["ol"] for w in works]
    by_ol = wd_by_ol(ol_ids, http, args.max_age_days)
    wd_author = next(iter(sorted(author["wd_ids"])), None)
    by_author = works_by(wd_author.split(":", 1)[1], http) if wd_author else []
    for w in works:
        w["wd"] = [f"wikidata:{x}" for x in by_ol.get(w["ol"], [])]
        w["wd_via"] = "P648" if w["wd"] else None
        if not w["wd"]:
            hits = [x["qid"] for x in by_author if same_title(x["title"], w["title"])]
            w["wd"], w["wd_via"] = [f"wikidata:{x}" for x in hits], ("title" if hits else None)
    idents = [f"openlibrary:{w['ol']}" for w in works] + [f"ol-editions:{w['ol']}" for w in works] + \
             [i for w in works for i in w["wd"]]
    recs = AX.load_records(idents, fetcher, args.max_age_days, stats, src=W)
    for w in works:
        w["ol_rec"] = W.parse_ol_work((recs.get(f"openlibrary:{w['ol']}") or {}).get("body"))
        w["editions"] = W.parse_ol_editions((recs.get(f"ol-editions:{w['ol']}") or {}).get("body"))
        w["wd_rec"] = {i: W.parse_wd_work((recs.get(i) or {}).get("body"), i.split(":", 1)[1]) for i in w["wd"]}
        # a title match can be an edition item (P629 "edition of", or an instance of version/edition)
        w["wd_title_editions"] = [i for i, p in w["wd_rec"].items() if p["edition_of"] or "Q3331189" in p["instance_of"]]
        for i in w["wd_title_editions"]:
            w["wd_rec"].pop(i)
        # a title match can also be a part of a collection that matched too (a collection's title
        # story or novella): the collection is our work, the part one of its contents
        cands = set(w["wd_rec"])
        w["wd_title_parts"] = [i for i, p in w["wd_rec"].items()
                               if set(p["part_of"]) & cands or any(i in q["parts"] for q in w["wd_rec"].values())]
        for i in w["wd_title_parts"]:
            w["wd_rec"].pop(i)
        w["wd"] = list(w["wd_rec"])
        if not w["wd"]:
            w["wd_via"] = None
    # the contents of collections: each part, with its own form
    parts = sorted({x for w in works for p in w["wd_rec"].values() for x in p["parts"]})
    recs.update(AX.load_records(parts, fetcher, args.max_age_days, stats, src=W))
    for w in works:
        w["parts"] = []
        for p in w["wd_rec"].values():
            for x in p["parts"]:
                r = W.parse_wd_work((recs.get(x) or {}).get("body"), x.split(":", 1)[1])
                w["parts"].append({"id": x, "title": r["title"], "form": r["form"], "year": r["year"],
                                   "ol": [l["to"] for l in r["links"] if l["to"].startswith("openlibrary:")]})
    # other Open Library work records Wikidata links for the same book: duplicates?
    other_w = sorted({l["to"] for w in works for p in w["wd_rec"].values() for l in p["links"]
                      if l["to"].startswith("openlibrary:") and l["to"].endswith("W")
                      and l["to"] != f"openlibrary:{w['ol']}"})
    recs.update(AX.load_records(other_w + [f"ol-editions:{x.split(':', 1)[1]}" for x in other_w],
                                fetcher, args.max_age_days, stats, src=W))
    author["other_works"] = {x: {"rec": W.parse_ol_work((recs.get(x) or {}).get("body")),
                                 "status": (recs.get(x) or {}).get("status"),
                                 "editions": len(W.parse_ol_editions((recs.get(f"ol-editions:{x.split(':', 1)[1]}") or {}).get("body")))}
                             for x in other_w}
    wd_eds = sorted({e for w in works for p in w["wd_rec"].values() for e in p["editions"]} |
                    {i for w in works for i in w["wd_title_editions"]})
    recs.update(AX.load_records(wd_eds, fetcher, args.max_age_days, stats, src=W))
    for w in works:
        w["wd_editions"] = [W.parse_wd_edition((recs.get(e) or {}).get("body"), e.split(":", 1)[1])
                            for e in sorted({e for p in w["wd_rec"].values() for e in p["editions"]} |
                                            set(w["wd_title_editions"]))]
    isbns = sorted({i for w in works for e in w["editions"] + w["wd_editions"] for i in e["isbn"]})
    recs.update(AX.load_records([f"{s}:{i}" for i in isbns for s in ("isbndb", "lccat")],
                                fetcher, args.max_age_days, stats, src=W))
    # Open Library author records our editions credit that aren't ours: who are they?
    others = sorted({a for w in works for e in w["editions"] for a in e["authors"]} |
                    {a for w in works for a in w["ol_rec"]["authors"]})
    others = [a for a in others if a not in author["ol_ids"]]
    other_recs = AX.load_records(others, fetcher, args.max_age_days, stats)
    author["other_ol"] = {a: (V.parse_openlibrary(r["body"]) if r["status"] == 200 else V.empty())
                          for a, r in other_recs.items()}
    qids = {x for w in works for p in w["wd_rec"].values()
            for x in p["form"] + p["genre"] + p["language"] + p["country"] + p["series"] + p["awards"]}
    qids |= {x for w in works for p in w["parts"] for x in p["form"]}
    qids |= {x for w in works for e in w["wd_editions"] for x in e["publisher"] + e["language"]}
    qids |= {a.split(":", 1)[1] for w in works for p in w["wd_rec"].values() for a in p["authors"]}
    author["labels"] = labels(qids, http, args.max_age_days)
    author["isbn"] = {i: {"isbndb": W.parse_isbndb((recs.get(f"isbndb:{i}") or {}).get("body")),
                          "lccat": W.parse_lccat((recs.get(f"lccat:{i}") or {}).get("body"), i),
                          "status": {s: (recs.get(f"{s}:{i}") or {}).get("status") for s in ("isbndb", "lccat")}}
                      for i in isbns}
    author["recs"] = recs
    return works


def lab(author, x):
    return author["labels"].get(x, x) if isinstance(x, str) else x


def golden_work(author, w):
    wd = next(iter(w["wd_rec"].values()), None)
    ol = w["ol_rec"]
    g = {}
    g["title"] = next(((v, s) for v, s in [((wd or {}).get("title"), "wikidata"), (ol.get("title"), "openlibrary"),
                                           (w["title"], "booklist")] if v), (None, None))
    g["year"] = next(((v, s) for v, s in [((wd or {}).get("year"), "wikidata"), (w.get("year"), "booklist"),
                                          (ol.get("year"), "openlibrary")] if v), (None, None))
    forms = [lab(author, f) for f in (wd or {}).get("form", [])]
    g["form"] = (", ".join(forms), "wikidata") if forms else (w.get("form"), "booklist")
    langs = (wd or {}).get("language") or []
    g["language"] = (lang(langs[0]), "wikidata") if langs else (None, None)
    return g


def edition_rows(author, w, g):
    """Every edition we know of: Open Library's, then Wikidata items not matched by ISBN."""
    rows = [dict(e, src="openlibrary") for e in w["editions"]]
    seen = {i for e in rows for i in e["isbn"]}
    for e in w["wd_editions"]:
        if not seen & set(e["isbn"]):
            rows.append(dict(e, src="wikidata"))
    gy, glang = g["year"][0], g["language"][0] or "en"
    for e in rows:
        flags = []
        langs = {lang(x) for x in e["language"] if x}
        if e["src"] == "wikidata":
            e["language"] = [lab(author, x) for x in e["language"]]
            e["publisher"] = [lab(author, x) for x in e["publisher"]]
        if not langs:  # no language on the record: ISBNdb's, else the ISBN's registration group
            db = {lang(str(l).split("-")[0]) for i in e["isbn"]
                  for l in ((author["isbn"].get(i) or {}).get("isbndb") or {}).get("language") or []}
            langs = {x for x in db if x} or {x for x in map(W.isbn_language, e["isbn"]) if x}
            e["language_guess"] = sorted(langs)
        if e.get("title") and not re.search(r"[A-Za-z]", e["title"]):
            langs = langs or {"other"}
        e["translation"] = bool(langs) and glang not in langs
        if e.get("year") and gy and e["year"] < gy:
            flags.append(("diff", f"dated {e['year']}, before the work ({gy})"))
        mine = [credits_ours(author, a) for a in e["authors"]]
        if e["authors"] and not any(mine):
            flags.append(("diff", "credits another author record"))
        if not e["translation"] and e.get("title") and not same_title(e["title"], w["title"]) \
                and not same_title(e["title"], g["title"][0]):
            flags.append(("diff", "title differs from the work"))
        if not e["isbn"]:
            flags.append(("empty", "no ISBN"))
        e["flags"] = flags
        e["checks"] = {}
        for i in e["isbn"]:
            x = author["isbn"].get(i) or {}
            e["checks"][i] = {s: x.get(s) for s in ("isbndb", "lccat")}
            e["checks"][i]["status"] = x.get("status") or {}
    rows.sort(key=lambda e: (e.get("year") or 9999, e.get("title") or ""))
    return rows


def isbn_sources(eds, i):
    """The edition with this ISBN as each source records it: (label, ident, record).
    eds: our editions (Open Library, Wikidata) that carry the ISBN; two from one
    source means a duplicate edition record."""
    out = [(W.LABELS[e["src"]], e["key"], e) for e in eds]
    c = eds[0]["checks"].get(i) or {}
    for s in ("isbndb", "lccat"):
        st = (c.get("status") or {}).get(s)
        if st == 200 and (c.get(s) or {}).get("title"):
            out.append((W.LABELS[s], f"{s}:{i}", c[s]))
        elif st in (200, 404):
            out.append((W.LABELS[s], f"{s}:{i}", None))
    return out


ED_ATTRS = [("title", "Title"), ("subtitle", "Subtitle"), ("publisher", "Publisher"), ("date", "Date"),
            ("pages", "Pages"), ("language", "Language"), ("format", "Format"), ("authors", "Author"),
            ("contributors", "Contributors"), ("edition", "Edition"), ("lccn", "LCCN"), ("oclc", "OCLC")]


def ed_value(author, r, attr):
    if r is None:
        return None
    if attr == "authors":
        ids = [(a, (author["other_ol"].get(a) or {}).get("name")) for a in r.get("authors", [])]
        vals = [f"{a.split(':', 1)[1]}{' ' + n if n else ''}" for a, n in ids] + list(r.get("author_names") or [])
        return "; ".join(vals) or None
    v = r.get(attr)
    if isinstance(v, list):
        return "; ".join(str(x) for x in v) or None
    return v if v not in ("", None) else None


def ed_key(attr, v):
    if v is None:
        return None
    if attr == "title":
        return NM.norm_title(v)
    if attr == "publisher":
        return norm_pub(str(v).split(";")[0])
    if attr == "date":
        return W.year(v)
    if attr == "pages":
        return norm_pages(v)
    if attr == "language":
        return lang(str(v).split(";")[0])
    if attr == "edition":
        d = re.search(r"\d+", str(v))
        return d.group(0) if d else re.sub(r"\W", "", str(v).lower())
    if attr == "authors":
        return None  # shown, checked against our author separately
    return re.sub(r"\W", "", str(v).lower())


# ---------------------------------------------------------------- findings

def work_findings(author, w, g, rows):
    out = []

    def add(check, subject, text, **data):
        out.append({"key": f"work_{check}:{w['id']}:{subject}", "check": check, "subject": subject,
                    "text": text, "data": data})

    ol, wds = w["ol_rec"], w["wd_rec"]
    if not wds:
        add("wd_missing", w["ol"], f"No Wikidata work item links Open Library {w['ol']}, and none of the author's "
                                    f"Wikidata works has this title."
            + (f" (Wikidata has edition items: {', '.join(w['wd_title_editions'])}.)" if w["wd_title_editions"] else ""))
    for i, p in wds.items():
        ol_w = [l["to"] for l in p["links"] if l["to"].startswith("openlibrary:") and l["to"].endswith("W")]
        ol_m = [l["to"] for l in p["links"] if l["to"].startswith("openlibrary:") and l["to"].endswith("M")]
        ours = f"openlibrary:{w['ol']}"
        for x in [x for x in ol_w if x != ours]:
            o = author["other_works"].get(x) or {}
            r = o.get("rec") or {}
            red = [l["to"] for l in r.get("links", []) if l["property"] == "redirect"]
            what = (f"a redirect to {red[0]}" if red else
                    f"\"{r.get('title')}\", {o.get('editions', 0)} editions" if r.get("title") else "not found")
            add("ol_duplicate_work", x, f"Wikidata {i} links Open Library work {x.split(':', 1)[1]} ({what}); ours is "
                f"{w['ol']} ({len(w['editions'])} editions). "
                + ("Wikidata's link should follow the redirect." if red else
                   "Open Library has two work records for this book: a merge for Open Library, and Wikidata's link "
                   "should name the one kept." if r.get("title") and same_title(r["title"], w["title"]) else
                   "Check which work Wikidata means."),
                wikidata=i, theirs=x, ours=ours, their_editions=o.get("editions"), our_editions=len(w["editions"]))
        if not ol_w and w["wd_via"] == "title":
            add("wd_no_ol_link", i, f"Wikidata {i} matches by title but has no Open Library work link; "
                                    f"it could link {w['ol']}.", wikidata=i, ol=w["ol"])
        if ol_m:
            add("wd_ol_edition", i, f"Wikidata work {i} links Open Library edition{'s' if len(ol_m) > 1 else ''} "
                f"{', '.join(x.split(':', 1)[1] for x in ol_m)} (P648 on a work should name a work).",
                wikidata=i, editions=ol_m)
    for i, p in wds.items():
        if p["authors"] and author["wd_ids"] and not set(p["authors"]) & author["wd_ids"]:
            add("wd_author", i, f"Wikidata {i} credits {', '.join(lab(author, a.split(':', 1)[1]) for a in p['authors'])}, "
                                f"not our author ({', '.join(sorted(author['wd_ids']))}).")
    if ol["authors"] and not set(ol["authors"]) & author["ol_ids"]:
        add("ol_author", w["ol"], f"Open Library {w['ol']} credits {', '.join(ol['authors'])}, not our author record.")
    for i, p in wds.items():
        if p["title"] and not same_title(p["title"], w["title"]):
            add("title", i, f"Title differs: ours \"{w['title']}\", Wikidata \"{p['title']}\".")
    gy = g["year"][0]
    if gy and w.get("year") and gy != w["year"]:
        add("year", "booklist", f"First published: ours {w['year']}, {W.LABELS[g['year'][1]]} {gy}.",
            ours=w["year"], golden=gy)
    early = [e for e in rows if e["src"] == "openlibrary" and e.get("year") and gy and e["year"] < gy]
    for e in early:
        others = []
        for i, c in e["checks"].items():
            for s in ("isbndb", "lccat"):
                y = (c.get(s) or {}).get("year")
                if y:
                    others.append(f"{W.LABELS[s]} dates ISBN {i} {y}")
        add("edition_early", e["key"], f"Open Library edition {e['key'].split(':', 1)[1]} "
            f"({'; '.join(e['publisher']) or 'no publisher'}{', ISBN ' + e['isbn'][0] if e['isbn'] else ''}) is dated "
            f"\"{e.get('date')}\", before the work was published ({gy})"
            + (f"; {'; '.join(others)}" if others else "") + ". Open Library's first-publication year comes from "
            f"its earliest edition, so this edition's date is the likely cause of a wrong year.",
            edition=e["key"], date=e.get("date"), isbn=e["isbn"], others=others)
    if w.get("form") and wds:
        forms = {f for p in wds.values() for f in p["form"]}
        if forms and not forms & FORMS.get(w["form"], set()):
            add("form", w["form"], f"Form: ours \"{w['form']}\", Wikidata "
                f"\"{', '.join(lab(author, f) for f in sorted(forms))}\".", ours=w["form"], wikidata=sorted(forms))
    by_other = {}
    for e in rows:
        for a in e["authors"]:
            if a.startswith("openlibrary:") and a not in author["ol_ids"]:
                by_other.setdefault(a, []).append(e["key"])
    for a, eds in sorted(by_other.items()):
        n = (author["other_ol"].get(a) or {}).get("name")
        same = n and credits_ours(author, name=n)
        erecs = [e for e in rows if e["key"] in eds]
        audio = any(re.search(r"audio|cd|cassette|mp3", str(e.get("format") or ""), re.I) for e in erecs)
        trans = all(e["translation"] for e in erecs)
        if same:
            role, why = "duplicate", ": the same name as our author, so probably a duplicate author record."
        elif PLACEHOLDER.match(n or "") or len((n or "").strip(" .")) <= 2:
            role, why = "placeholder", ": a placeholder, vendor or junk record."
        elif audio:
            role, why = "narrator", " on an audiobook: probably the narrator, filed as an author."
        elif trans:
            role, why = "translator", " on a translation: probably the translator, filed as an author."
        else:
            role, why = "other", ": another person, or a wrong link."
        add("edition_author", a, f"{len(eds)} Open Library edition{'s' if len(eds) > 1 else ''} credit {a}"
            + (f" (\"{n}\")" if n else "") + why,
            author=a, name=n, editions=eds, duplicate=bool(same), role=role)
    by_isbn = {}
    for e in rows:
        if e["src"] == "openlibrary":
            for i in e["isbn"]:
                by_isbn.setdefault(i, []).append(e["key"])
    for i, keys in sorted(by_isbn.items()):
        if len(keys) > 1:
            add("ol_duplicate_edition", i, f"Open Library has {len(keys)} edition records for ISBN {i}: "
                f"{', '.join(k.split(':', 1)[1] for k in keys)}; a merge for Open Library.", isbn=i, editions=keys)
    dates = {}
    for e in rows:
        for i, c in e["checks"].items():
            for s in ("isbndb", "lccat"):
                r = c.get(s) or {}
                if r.get("title") and not e["translation"] and not same_title(r["title"], e["title"]) \
                        and not same_title(r.get("title_long") or "", e["title"]):
                    add("isbn_title", f"{s}:{i}", f"ISBN {i}: {W.LABELS[s]} has \"{r['title']}\", "
                        f"Open Library {e['key'].split(':', 1)[1]} has \"{e['title']}\".", isbn=i, source=s)
                if r.get("year") and e.get("year") and abs(r["year"] - e["year"]) > 1:
                    dates.setdefault(s, {})[i] = (r["year"], e["year"])
                names = r.get("author_names") or []
                contrib = [re.sub(r"\s*\(.*\)$", "", c) for c in e.get("contributors") or []]
                names = [n for n in names if not any(AX.same_name(c, n) for c in contrib if c)]
                if names and not any(credits_ours(author, name=n) for n in names) and not e["translation"]:
                    add("isbn_author", f"{s}:{i}", f"ISBN {i}: {W.LABELS[s]} credits {'; '.join(names)}.",
                        isbn=i, source=s, names=names)
    for s, d in sorted(dates.items()):
        later = sum(1 for a, b in d.values() if a > b)
        add("isbn_dates", s, f"{W.LABELS[s]} dates {len(d)} ISBN{'s' if len(d) > 1 else ''} differently from Open Library"
            + (f" ({later} of them later, as a reprint's date would be)" if later else "") + ": "
            + "; ".join(f"{i} {a} vs {b}" for i, (a, b) in sorted(d.items())) + ".",
            source=s, isbns={i: list(v) for i, v in d.items()})
    return list({f["key"]: f for f in out}.values())


# ---------------------------------------------------------------- saving

def save(author, works):
    t = now()
    recs = author["recs"]
    same, emb, auth, reps, gold, comp, idents = [], [], [], [], [], [], set()
    for w in works:
        wk = f"openlibrary:{w['ol']}"
        resp = (recs.get(wk) or {}).get("response")
        eresp = (recs.get(f"ol-editions:{w['ol']}") or {}).get("response")
        reps.append({"k": f"represents:work:{w['id']}|{wk}", "v": {"type": "represents", "hub": f"work:{w['id']}",
                     "identifier": wk, "from": "core.works", "built_at": t}})
        for a in w["ol_rec"]["authors"]:
            auth.append(("work", wk, a, "openlibrary", resp))
        for i, p in w["wd_rec"].items():
            r = (recs.get(i) or {}).get("response")
            for l in p["links"]:
                same.append((i, l["to"], l["property"], r))
            for a in p["authors"]:
                auth.append(("work", i, a, "wikidata", r))
            for e in p["editions"]:
                emb.append((i, e, "wikidata", r))
        for e in w["editions"]:
            emb.append((wk, e["key"], "openlibrary", eresp))
            for a in e["authors"]:
                auth.append(("edition", e["key"], a, "openlibrary", eresp))
            for l in e["links"]:
                same.append((e["key"], l["to"], l["property"], eresp))
        for e in w["wd_editions"]:
            r = (recs.get(e["key"]) or {}).get("response")
            for l in e["links"]:
                same.append((e["key"], l["to"], l["property"], r))
        gold.append({"k": f"work:{w['id']}", "v": {"type": "golden", "entity": "work", "work_id": w["id"],
                     "author_id": author["id"], "title": w["golden"]["title"][0], "year": w["golden"]["year"][0],
                     "form": w["golden"]["form"][0], "language": w["golden"]["language"][0],
                     "ids": {"openlibrary": [wk], "wikidata": w["wd"]},
                     "editions": {"openlibrary": len(w["editions"]), "wikidata": len(w["wd_editions"]),
                                  "isbns": len({i for e in w["rows"] for i in e["isbn"]})},
                     "parts": [{"id": x["id"], "title": x["title"], "form": [lab(author, f) for f in x["form"]],
                                "year": x["year"]} for x in w["parts"]],
                     "findings": w["findings"], "built_at": t}})
        if len(w["wd"]) == 1:  # our work is that Wikidata item
            reps.append({"k": f"represents:work:{w['id']}|{w['wd'][0]}", "v": {
                "type": "represents", "hub": f"work:{w['id']}", "identifier": w["wd"][0],
                "from": "work_xref", "via": w["wd_via"], "built_at": t}})
        for i, p in w["wd_rec"].items():
            for x in p["parts"]:
                comp.append({"k": f"composition:work:{w['id']}>{x}", "v": {
                    "type": "composition", "work_id": f"work:{w['id']}", "part_id": x, "source": "wikidata",
                    "via": i, "property": "P527", "response": (recs.get(i) or {}).get("response"), "asserted_at": t}})
    for i, x in author["isbn"].items():
        for s in ("isbndb", "lccat"):
            for n in (x.get(s) or {}).get("author_names") or []:
                auth.append(("edition", f"{s}:{i}", f"name:{n}", s, (recs.get(f"{s}:{i}") or {}).get("response")))
    docs = {"same_as": [{"k": f"same_as:{a}>{b}", "v": {"type": "same_as", "from_id": a, "to_id": b, "property": p,
                                                       "response": r, "asserted_at": t}} for a, b, p, r in same],
            "embodiment": [{"k": f"embodiment:{a}>{b}", "v": {"type": "embodiment", "work_id": a, "edition_id": b,
                                                             "source": s, "response": r, "asserted_at": t}}
                           for a, b, s, r in emb],
            "authorship": [{"k": f"authorship:{f}>{a}", "v": {"type": "authorship", "kind": k, "from_id": f,
                                                              "author_id": a, "source": s, "response": r,
                                                              "asserted_at": t}} for k, f, a, s, r in auth],
            "represents": reps, "golden": gold, "composition": comp}
    for d in docs["same_as"] + docs["embodiment"]:
        idents |= {d["v"].get("from_id") or d["v"].get("work_id"), d["v"].get("to_id") or d["v"].get("edition_id")}
    idents |= {d["v"]["part_id"] for d in comp}
    docs["identifier"] = [{"k": i, "v": {"type": "identifier", "scheme": i.split(":", 1)[0], "value": i.split(":", 1)[1],
                                         "page": W.page(*i.split(":", 1))}} for i in sorted(x for x in idents if x)]
    for coll, ds in docs.items():
        ds = list({d["k"]: d for d in ds}.values())
        docs[coll] = ds
        for n in range(0, len(ds), 200):
            q(f"UPSERT INTO {VAULT}.{coll} (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": ds[n:n + 200]})
    return {k: len(v) for k, v in docs.items()}


# ---------------------------------------------------------------- rendering

def a_link(ident, text=None):
    s, v = ident.split(":", 1)
    p = W.page(s, v)
    t = esc(text or v)
    return f'<a href="{esc(p)}">{t}</a>' if p else t


def render_work(author, w):
    g, ol = w["golden"], w["ol_rec"]
    wds = list(w["wd_rec"].items())
    cols = [("booklist", "Booklist", "our record", None), (f"openlibrary:{w['ol']}", "Open Library", w["ol"], ol)]
    cols += [(i, "Wikidata", i.split(":", 1)[1] + (" (by title)" if w["wd_via"] == "title" else ""), p) for i, p in wds]
    ol_eds = [e for e in w["rows"] if e["src"] == "openlibrary" and e.get("year")]
    earliest = min(ol_eds, key=lambda e: e["year"]) if ol_eds else None

    def val(cid, rec, attr):
        if cid == "booklist":
            return {"title": w["title"], "year": w.get("year"), "form": w.get("form"),
                    "language": None, "authors": author["name"], "editions": None}.get(attr)
        if attr == "year" and cid.startswith("openlibrary:"):
            parts = [str(rec["year"])] if rec.get("year") else []
            if earliest:
                parts.append(f"earliest edition {earliest['year']} ({earliest['key'].split(':', 1)[1]})")
            return "; ".join(parts) or None
        if attr == "form":
            return ", ".join(lab(author, f) for f in rec.get("form", [])) or (
                "; ".join(s for s in rec.get("subjects", []) if re.search(r"short stor|novel", s, re.I))[:120] or None)
        if attr == "language":
            return ", ".join(lab(author, x) for x in rec.get("language", [])) or None
        if attr == "authors":
            out = []
            for a in rec.get("authors", []):
                n = (author["other_ol"].get(a) or {}).get("name") if a.startswith("openlibrary:") else lab(author, a.split(":", 1)[1])
                mark = "✓" if credits_ours(author, a) else "✗"
                out.append(f"{mark} {a.split(':', 1)[1]}{' ' + n if n and not credits_ours(author, a) else ''}")
            return "; ".join(out) or None
        if attr == "editions":
            n = len(w["editions"]) if cid.startswith("openlibrary:") else len(rec.get("editions", []))
            return f"{n} edition{'s' if n != 1 else ''}"
        if attr == "genre":
            return ", ".join(lab(author, x) for x in rec.get("genre", [])) or None
        if attr == "series":
            return ", ".join(lab(author, x) for x in rec.get("series", [])) or None
        if attr == "ids":
            return " · ".join(a_link(l["to"], f"{W.LABELS.get(l['to'].split(':', 1)[0], l['to'].split(':', 1)[0])} "
                                               f"{l['to'].split(':', 1)[1]}") for l in rec.get("links", [])) or None
        return rec.get(attr)

    def status(attr, v, cid):
        if v in (None, ""):
            return "empty"
        if attr == "title":
            return "same" if same_title(str(v), g["title"][0]) else "diff"
        if attr == "year":
            ys = [int(x) for x in re.findall(r"\b\d{4}\b", str(v))]
            return "same" if g["year"][0] in ys[:1] else "diff"
        if attr == "form" and cid == "booklist":
            forms = {f for _, p in wds for f in p["form"]}
            return ("same" if forms & FORMS.get(v, set()) else "diff") if forms else ""
        if attr == "authors":
            return "same" if "✗" not in str(v) else "diff"
        return ""

    attrs = [("title", "Title"), ("subtitle", "Subtitle"), ("year", "First published"), ("form", "Form"),
             ("genre", "Genre"), ("language", "Original language"), ("authors", "Author"), ("series", "Series"),
             ("editions", "Editions"), ("ids", "Other IDs")]
    gv = {"title": g["title"], "year": g["year"], "form": g["form"], "language": g["language"]}
    head = '<th class="attr"></th><th class="golden">Golden</th>' + "".join(
        f'<th class="src"><span class="lab">{esc(l)}</span><span class="sub">'
        f'{a_link(c, s) if c != "booklist" else esc(s)}</span></th>' for c, l, s, _ in cols)
    body = []
    for attr, label in attrs:
        gval = gv.get(attr)
        gcell = (f'<td class="golden">{esc(gval[0])}<span class="from">{esc(W.LABELS.get(gval[1], gval[1]))}</span></td>'
                 if gval and gval[0] else '<td class="golden"></td>')
        tds = []
        for cid, _, _, rec in cols:
            v = val(cid, rec, attr)
            st = status(attr, v, cid) if gval or attr == "authors" else ("" if v else "empty")
            inner = v if attr == "ids" and v else esc(v if v not in (None, "") else "—")
            tds.append(cell(st, inner))
        body.append(f'<tr><th class="attr">{esc(label)}</th>{gcell}{"".join(tds)}</tr>')
    m1 = f'<div class="wrap"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'

    # matrix 2: editions
    eh = ["Edition", "Year", "Publisher", "ISBN-13", "Language", "Format", "Pages", "Author", "ISBNdb", "LC", "Flags"]
    erows = []
    for e in w["rows"]:
        flags = "; ".join(t for _, t in e["flags"])
        cls = "diff" if any(s == "diff" for s, _ in e["flags"]) else ""
        auth = "; ".join(("✓" if credits_ours(author, a) else "✗ " + a.split(":", 1)[1]) for a in e["authors"]) or "—"
        found = {s: [(e["checks"][i]["status"] or {}).get(s) for i in e["isbn"]] for s in ("isbndb", "lccat")}
        mark = {s: ("✓" if 200 in v and any((e["checks"][i].get(s) or {}).get("title") for i in e["isbn"]) else
                    ("✗" if v else "—")) for s, v in found.items()}
        y = e.get("year")
        ycls = "diff" if y and g["year"][0] and y < g["year"][0] else ""
        erows.append(
            f'<tr class="{"tr" if e["translation"] else ""}"><td>{a_link(e["key"])}<span class="from">{esc(W.LABELS[e["src"]])}</span></td>'
            f'<td class="{ycls}">{esc(e.get("date") or "—")}</td><td>{esc("; ".join(map(str, e["publisher"])) or "—")}</td>'
            f'<td class="mono">{"<br>".join(esc(i) for i in e["isbn"]) or "—"}</td>'
            f'<td>{esc(", ".join(map(str, e["language"])) or "—")}{" <span class=note>translation</span>" if e["translation"] else ""}</td>'
            f'<td>{esc(e.get("format") or "—")}</td><td>{esc(e.get("pages") or "—")}</td>'
            f'<td class="{"diff" if "✗" in auth else ""}">{esc(auth)}</td><td>{mark["isbndb"]}</td><td>{mark["lccat"]}</td>'
            f'<td class="{cls}">{esc(flags)}</td></tr>')
    m2 = (f'<div class="wrap"><table class="eds"><thead><tr>{"".join(f"<th>{h}</th>" for h in eh)}</tr></thead>'
          f'<tbody>{"".join(erows) or "<tr><td colspan=11>No editions</td></tr>"}</tbody></table></div>')

    # matrix 3: each ISBN across sources
    blocks = []
    isbns = []
    for e in w["rows"]:
        isbns += [i for i in e["isbn"] if i not in isbns]
    for i in isbns:
        eds = [e for e in w["rows"] if i in e["isbn"]]
        e = eds[0]
        if True:
            srcs = isbn_sources(eds, i)
            vals = {a: [ed_value(author, r, a) for _, _, r in srcs] for a, _ in ED_ATTRS}
            rows3, diffs = [], 0
            for a, label in ED_ATTRS:
                vs = vals[a]
                if not any(vs):
                    continue
                keys = [ed_key(a, v) for v in vs]
                present = [k for k in keys if k is not None]
                top = max(present.count(k) for k in present) if present else 0
                # the majority value, if one has more support than any other
                majors = {k for k in present if present.count(k) == top}
                major = next(iter(majors)) if len(majors) == 1 else None
                tds = []
                for v, k in zip(vs, keys):
                    if v is None:
                        tds.append(cell("empty", "—"))
                    elif k is None or len(present) < 2:
                        tds.append(cell("", esc(v)))
                    else:
                        st = "same" if (k == major or len(set(present)) == 1) else "diff"
                        diffs += st == "diff"
                        tds.append(cell(st, esc(v)))
                rows3.append(f'<tr><th class="attr">{esc(label)}</th>{"".join(tds)}</tr>')
            missing = [l for l, _, r in srcs if r is None]
            head3 = '<th class="attr"></th>' + "".join(f'<th class="src"><span class="lab">{esc(l)}</span>'
                                                       f'<span class="sub">{a_link(x, x.split(":", 1)[1])}</span></th>'
                                                       for l, x, _ in srcs)
            dup = f' · <b>{len(eds)} Open Library records</b>' if sum(x["src"] == "openlibrary" for x in eds) > 1 else ""
            summ = (f'{esc(i)} · {esc("; ".join(map(str, e["publisher"])) or "?")} {esc(e.get("date") or "")}{dup} · '
                    f'{len(srcs) - len(missing)} of {len(srcs)} sources'
                    + (f' · <b>{diffs} disagreement{"s" if diffs != 1 else ""}</b>' if diffs else "")
                    + (f' · not in {esc(", ".join(missing))}' if missing else ""))
            blocks.append(f'<details{" open" if diffs or dup else ""}><summary>{summ}</summary><div class="wrap">'
                          f'<table><thead><tr>{head3}</tr></thead><tbody>{"".join(rows3)}</tbody></table></div></details>')
    m3 = "".join(blocks) or "<p class='desc'>No ISBNs.</p>"
    notes = "".join(f"<li>{esc(f['text'])}</li>" for f in w["findings"]) or "<li>No disagreements found.</li>"
    contents = ""
    if w.get("parts"):
        items = "".join(f"<li>{a_link(x['id'], x['title'] or x['id'])} · "
                        f"{esc(', '.join(lab(author, f) for f in x['form']) or 'form not given')}"
                        f"{' · ' + str(x['year']) if x.get('year') else ''}</li>" for x in w["parts"])
        contents = (f'<h3>Contents <span class="more">(a collection: each part is a work with its own form; '
                    f'from Wikidata "has part")</span></h3><ul class="notes">{items}</ul>')
    hub_note = ""
    if w.get("hubs") is not None:
        m2, m3, n_ed, n_rec = hub_matrices(author, w)
        hub_note = f"{n_ed} editions from {n_rec} source records"
    return f"""
<section class="author" id="w-{esc(w['id'])}">
  <h2>{esc(g['title'][0] or w['title'])} <span class="life">{esc(g['year'][0] or '')}</span></h2>
  {contents}<h3>1 · Work × source</h3>{m1}
  <h3>What the records disagree on</h3><ul class="notes">{notes}</ul>
  <h3>2 · Work × edition <span class="more">({esc(hub_note) if hub_note else str(len(w['rows'])) + ' editions'};
  golden values, with the source each came from)</span></h3>{m2}
  <h3>3 · Edition × source <span class="more">(one block per edition: our edition first, then every source record
  it clusters; opened where they disagree)</span></h3>{m3}
</section>"""


def contributor_role(works, name):
    """The role an edition record gives this name (translator, illustrator), if any."""
    for w in works:
        for e in w["rows"]:
            for c in e.get("contributors") or []:
                m = re.match(r"(.*?)\s*\((.*)\)$", c)
                if m and AX.same_name(m.group(1), name):
                    return m.group(2).lower()
    return None


HUB_ATTRS = [("title", "Title"), ("subtitle", "Subtitle"), ("publisher", "Publisher"), ("year", "Year"),
             ("pages", "Pages"), ("language", "Language"), ("format", "Format")]


def hub_matrices(author, w):
    """Matrix 2 and 3 from the edition hub: our editions, and each one's source records."""
    hubs = [e for e in w["hubs"] if e["work"]["id"] == w["id"]]
    rows, blocks = [], []
    for e in hubs:
        g = e["golden"]
        srcs = {}
        for m in e["members"]:
            srcs[m["src"]] = srcs.get(m["src"], 0) + 1
        bad = [n for n in e["notes"] if "translated title" not in n]
        recs = " · ".join(f"{W.LABELS[k]} {v}" for k, v in sorted(srcs.items()))
        lang_ = g["language"][0]
        trans = lang_ and lang_ != (w["golden"]["language"][0] or "en")
        rows.append(
            f'<tr class="{"tr" if trans else ""}"><td class="mono">{esc(e["hub"].split(":", 1)[1][:8])}</td>'
            f'<td>{esc(g["year"][0] or "—")}<span class="from">{esc(W.LABELS.get(str(g["year"][1]).split(":")[0], ""))}</span></td>'
            f'<td>{esc(g["publisher"][0] or "—")}</td><td class="mono">{"<br>".join(esc(i) for i in e["isbns"]) or "—"}</td>'
            f'<td>{esc(lang_ or "—")}{" <span class=note>translation</span>" if trans else ""}</td>'
            f'<td>{esc(g["format"][0] or "—")}</td><td>{esc(g["pages"][0] or "—")}</td><td>{esc(recs)}</td>'
            f'<td class="{"diff" if bad else ""}">{esc("; ".join(e["notes"]))}</td></tr>')
        cols = [(W.LABELS[m["src"]], m["id"], m["rec"], False) for m in e["members"]]
        cols += [(W.LABELS[r["src"]] + " (other book)", r["id"], r["rec"], True) for r in e["rejected"]]
        body, diffs = [], 0
        for a, label in HUB_ATTRS + [("authors", "Author"), ("contributors", "Contributors"), ("lccn", "LCCN"), ("oclc", "OCLC")]:
            gv = g.get(a, (None, None))
            vals = [ed_value(author, r, "date" if a == "year" else a) for _, _, r, _ in cols]
            if not any(vals) and not gv[0]:
                continue
            gk = ed_key("date" if a == "year" else a, gv[0]) if gv[0] is not None else None
            tds = []
            for (_, _, _, rej), v in zip(cols, vals):
                k = ed_key("date" if a == "year" else a, v)
                if v is None:
                    tds.append(cell("empty", "—"))
                elif rej or gk is None or k is None:
                    tds.append(cell("self" if rej else "", esc(v)))
                else:
                    st = "same" if k == gk else "diff"
                    diffs += st == "diff"
                    tds.append(cell(st, esc(v)))
            src = str(gv[1] or "").split(":")[0]
            gcell = (f'<td class="golden">{esc(gv[0])}<span class="from">{esc(W.LABELS.get(src, src))}</span></td>'
                     if gv[0] else '<td class="golden"></td>')
            body.append(f'<tr><th class="attr">{esc(label)}</th>{gcell}{"".join(tds)}</tr>')
        head = '<th class="attr"></th><th class="golden">Our edition</th>' + "".join(
            f'<th class="src{" found" if rej else ""}"><span class="lab">{esc(l)}</span><span class="sub">{a_link(x, x.split(":", 1)[1])}</span></th>'
            for l, x, _, rej in cols)
        summ = (f'{esc(", ".join(e["isbns"]) or "no ISBN")} · {esc(g["publisher"][0] or "?")} {esc(g["year"][0] or "")} · '
                f'{len(e["members"])} record{"s" if len(e["members"]) != 1 else ""}'
                + (f' · <b>{diffs} disagreement{"s" if diffs != 1 else ""}</b>' if diffs else "")
                + (f' · <b>{esc("; ".join(bad))}</b>' if bad else ""))
        blocks.append(f'<details{" open" if diffs or bad else ""}><summary>{summ}</summary><div class="wrap">'
                      f'<table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div></details>')
    eh = ["Edition", "Year", "Publisher", "ISBN", "Language", "Format", "Pages", "Source records", "Notes"]
    m2 = (f'<div class="wrap"><table class="eds"><thead><tr>{"".join(f"<th>{h}</th>" for h in eh)}</tr></thead>'
          f'<tbody>{"".join(rows)}</tbody></table></div>')
    return m2, "".join(blocks), len(hubs), sum(len(e["members"]) for e in hubs)


def credits_table(author, works):
    """Who each source credits, across all the works and editions: the links back to the author."""
    tally = {}
    for w in works:
        for a in w["ol_rec"]["authors"]:
            tally.setdefault(("Open Library", a), set()).add(f"work {w['ol']}")
        for p in w["wd_rec"].values():
            for a in p["authors"]:
                tally.setdefault(("Wikidata", a), set()).add("work")
        for e in w["rows"]:
            for a in e["authors"]:
                tally.setdefault((W.LABELS[e["src"]], a), set()).add(e["key"])
            for i, c in e["checks"].items():
                for s in ("isbndb", "lccat"):
                    for n in (c.get(s) or {}).get("author_names") or []:
                        tally.setdefault((W.LABELS[s], f"name:{n}"), set()).add(i)
    rows = []
    for (src, a), what in sorted(tally.items(), key=lambda x: (x[0][0], -len(x[1]))):
        if a.startswith("name:"):
            ok, shown = credits_ours(author, name=a[5:]), esc(a[5:])
            role = contributor_role(works, a[5:])
            if not ok and role:
                rows.append(f'<tr><td>{esc(src)}</td><td>{shown}</td><td>{esc(role)} on the edition, '
                            f'credited as an author</td><td class="num">{len(what)}</td></tr>')
                continue
        else:
            ok = credits_ours(author, a)
            n = (author["other_ol"].get(a) or {}).get("name") if a.startswith("openlibrary:") else lab(author, a.split(":", 1)[1])
            shown = a_link(a) + (f" {esc(n)}" if n and not ok else "")
        rows.append(f'<tr><td>{esc(src)}</td><td>{shown}</td><td class="{"same" if ok else ("diff" if ok is False else "")}">'
                    f'{"ours" if ok else ("not ours" if ok is False else "?")}</td><td class="num">{len(what)}</td></tr>')
    return ('<h3>Who the sources credit</h3><p class="desc">Each author identifier or name a source attaches to these '
            'works and editions, and whether it is our author.</p><div class="wrap"><table class="sum"><thead><tr>'
            '<th>Source</th><th>Credits</th><th></th><th>Records</th></tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>")


def overview(author, works):
    rows = []
    for i, w in enumerate(works):
        isbns = {x for e in w["rows"] for x in e["isbn"]}
        hit = {s: sum(1 for x in isbns if (author["isbn"].get(x) or {}).get(s, {}).get("title")) for s in ("isbndb", "lccat")}
        rows.append(f'<tr><td class="name"><a href="#" data-i="{i}">{esc(w["golden"]["title"][0] or w["title"])}</a></td>'
                    f'<td class="num">{esc(w["golden"]["year"][0] or "")}</td><td>{esc(", ".join(x.split(":", 1)[1] for x in w["wd"]) or "—")}'
                    f'{" (title)" if w["wd_via"] == "title" else ""}</td><td class="num">{len(w["rows"])}</td><td class="num">{len(isbns)}</td>'
                    f'<td class="num">{hit["isbndb"]}</td><td class="num">{hit["lccat"]}</td>'
                    f'<td class="{"n" if w["findings"] else "z"}">{len(w["findings"]) or ""}</td></tr>')
    return ('<section class="summary"><div class="wrap"><table class="sum"><thead><tr><th class="name">Work</th><th>Year</th>'
            '<th>Wikidata</th><th>Editions</th><th>ISBNs</th><th>in ISBNdb</th><th>in LC</th><th>Findings</th></tr></thead><tbody>'
            + "".join(rows) + "</tbody></table></div>" + credits_table(author, works) + "</section>")


CSS = AX.CSS + """
table.eds td, table.eds th { min-width: 0; font-size: 13px; }
td.mono, .mono { font-family: ui-monospace, Menlo, monospace; font-size: 12px; }
tr.tr td { color: var(--mute); }
details { border: 1px solid var(--line); border-radius: 10px; margin: 6px 0; padding: 4px 10px; }
details summary { cursor: pointer; padding: 4px 0; font-size: 13px; }
details .wrap { margin: 6px 0 8px; }
"""


def render(author, works, title):
    names = [w["golden"]["title"][0] or w["title"] for w in works]
    nav = "".join(f"<button>{esc(n)}</button>" for n in names)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title><meta name="claude:search" content="Cross-reference matrices for one author's books: each work's attributes by source (Open Library, Wikidata), every edition of the work, and each edition's ISBN record across Open Library, ISBNdb, the Library of Congress catalogue and Wikidata. Disagreements are coloured and listed, like a bibliographic reconciliation or master data crosswalk."><style>{CSS}</style></head>
<body><header><h1>{esc(title)}</h1>
<p>{esc(author['name'])}'s works in booklist. For each work: (1) the work as each source records it, with a golden
value first; (2) every edition we know of; (3) each ISBN as each source records it. Green agrees, red disagrees.
All records are stored in the booklist API vault.</p></header>
{overview(author, works)}
<nav>{nav}</nav>
<div class="legend"><span style='--c:var(--gold)'>golden</span><span style='--c:var(--same)'>agrees</span>
<span style='--c:var(--diff)'>disagrees</span><span class='plain'>✓ our author's record · ✗ another record</span></div>
{''.join(render_work(author, w) for w in works)}
<footer>Built {esc(now())} by pipelines/work_xref.py.</footer>
<script>{AX.JS}</script></body></html>"""


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--author", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--max-age-days", type=float)
    ap.add_argument("--title")
    ap.add_argument("--no-hub", action="store_true", help="show the edition hub but don't save it")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    http = requests.Session()
    http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
    fetcher = AX.Fetcher(src=W)
    stats = {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}
    author = our_author(args.author)
    works = gather(author, args, fetcher, http, stats)
    for w in works:
        w["golden"] = golden_work(author, w)
        w["rows"] = edition_rows(author, w, w["golden"])
        w["findings"] = work_findings(author, w, w["golden"], w["rows"])
    import edition_hub  # imports this module, so not at the top
    hubs = edition_hub.build(author, works)
    for w in works:
        w["hubs"] = hubs
    saved = save(author, works)
    if not args.no_hub:
        saved.update(edition_hub.save(author, hubs))
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / "index.html"
    out.write_text(render(author, works, args.title or f"{author['name']}: works and editions"))
    print(f"{author['name']}: {len(works)} works; records {stats}; saved {saved}", file=sys.stderr)
    for w in works:
        print(f"{w['title']}: {len(w['rows'])} editions, Wikidata {w['wd'] or '-'} ({w['wd_via']}); "
              f"{len(w['findings'])} findings", file=sys.stderr)
        for f in w["findings"]:
            print(f"  - {f['text']}", file=sys.stderr)
    print(out)


if __name__ == "__main__":
    main()
