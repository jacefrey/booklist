# requirements:
# requests
# couchbase
"""Computed satellites for authors (Business Vault) and the authors mart.

Three satellites on the author hub, each value with its method, source,
evidence, reason and the candidates it was chosen from (as bv_works.py):

  author_name         display_name, sort_name, description
  author_life         born, died ({date, precision}), born_year, died_year
  author_ids          ids (scheme -> [ids]), ids_conflicting

Sources, best first:
  - the owner's decisions (kind author_name: a display name, a sort name);
  - the golden record (vault.golden author:<id>), built by author_xref.py
    for the authors reviewed one by one (identifier vote, LC dates);
  - the crosswalk (core.author_ids), rows not marked as conflicting;
  - Wikidata, through the crosswalk's one non-conflicting item: English
    label and description, family name (P734), birth and death dates
    (P569, P570, with their precision; deprecated statements left out);
  - our lists' name (core.authors.name).

display_name: a decision; else the golden record's name; else Wikidata's
English label when it is our lists' name in another spelling (the same
words once accents, case and punctuation are folded, or the same surname
and first initial); else our lists' name.
sort_name: a decision; else "Family, Given" with Wikidata's family name
when the display name ends with it, or as is when it begins with it (a name
written family name first: "Mo Yan", "Han Kang"); else the last word moved
to the front, keeping particles with it (de, van, von, le ...) and suffixes
after it (Jr., III); one word as is.
born / died: the golden record's (LC dates); else Wikidata's, the most
precise statement; years that disagree between statements are shown among
the candidates. A death before birth is dropped.
ids: the golden record's identifier vote; else the crosswalk's
non-conflicting rows; the conflicting rows are kept apart.

Writes bv.author_name, bv.author_life, bv.author_ids (versions
v:<author_id>:<load time>:<hashdiff>, and cur:<author_id>), and
mart.authors_current. Wikidata answers are cached in the vault (wdq:).
"""
import hashlib
import json
import re
import unicodedata
from difflib import SequenceMatcher
from datetime import datetime, timezone
from typing import TypedDict

import requests

from f.booklist import booklist_common as C
from f.booklist import vault_sources as V

RULES = {"author_name": ("bv_authors.name", 3), "author_life": ("bv_authors.life", 3),
         "author_ids": ("bv_authors.ids", 2)}  # author_ids also gives wikidata_shared_with
PARTICLES = {"de", "del", "della", "der", "di", "da", "du", "des", "la", "le", "van", "von", "ten", "ter", "zu",
             "dos", "das", "y", "bin", "ibn", "al", "el", "st.", "mac"}
SUFFIX = re.compile(r"^(jr\.?|sr\.?|ii|iii|iv|phd|md)$", re.I)
# citizenship (P27) of names written family name first: China, Taiwan, Hong Kong, Korea (South, North)
FAMILY_FIRST = {"Q148", "Q865", "Q8646", "Q884", "Q423"}
PRECISION = {7: "century", 8: "decade", 9: "year", 10: "month", 11: "day"}

_q, _wdq_rule = None, None


def q(statement, params=None):
    return _q(statement, params)


def use(query, wdq_rule=None):
    global _q, _wdq_rule
    _q, _wdq_rule = query, wdq_rule


def now():
    return C.now()


def val(value, method, source, evidence, reason, candidates=()):
    return {"value": value, "method": method, "source": source, "evidence": list(evidence), "reason": reason,
            "candidates": list(candidates)}


def none(reason, candidates=()):
    return val(None, "none", None, [], reason, candidates)


def fold(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]+", " ", s).split()


def same_person_name(ours, theirs):
    """Wikidata's label is our lists' name in another spelling: the same letters ("J.M. Barrie", "Edward
    Bulwer Lytton"), the same words spelt a little differently ("Berthold Brecht"), or our name without
    its middle names ("Betsy Cromer Byars" -> "Betsy Byars"). Not a fuller name ("Thomas Louis Berger")."""
    a, b = fold(ours), fold(theirs)
    if not a or not b:
        return False
    if a == b or "".join(a) == "".join(b):
        return True
    if len(a) == len(b) and a[-1] == b[-1]:
        # a given name spelt a little differently ("Berthold"), or a middle name cut short ("Dea")
        ok = all(x == y or (i == 0 and SequenceMatcher(None, x, y).ratio() >= 0.75)
                 or (len(x) != len(y) and len(min(x, y, key=len)) >= 3 and max(x, y, key=len).startswith(min(x, y, key=len)))
                 for i, (x, y) in enumerate(zip(a, b)))
        if ok:
            return True
    return len(b) < len(a) and b[0] == a[0] and b[-1] == a[-1] and set(b) <= set(a)


def fuller(ours, theirs):
    """theirs is ours with middle names added ("Vladimir Vladimirovich Nabokov"); initials don't count."""
    a, b = fold(ours), fold(theirs)
    return bool(a) and len(b) > len(a) and b[0] == a[0] and b[-1] == a[-1] and set(a) <= set(b) and \
        any(len(w) > 1 for w in set(b) - set(a))


def accents(s):
    return sum(1 for ch in unicodedata.normalize("NFD", str(s or "")) if unicodedata.combining(ch))


def sort_name(name, family=None, family_first=False):
    """(sort name, how)."""
    words = str(name or "").split()
    if len(words) < 2:
        return name, "a single name, as is"
    if family:
        fw = family.split()
        if [w.lower() for w in words[:len(fw)]] == [w.lower() for w in fw]:
            return f"{' '.join(words[:len(fw)])}, {' '.join(words[len(fw):])}", \
                "family name (Wikidata P734) written first"
        if [w.lower() for w in words[-len(fw):]] == [w.lower() for w in fw]:
            return f"{family}, {' '.join(words[:-len(fw)])}", "family name (Wikidata P734) to the front"
    if family_first:
        return f"{words[0]}, {' '.join(words[1:])}", "family name written first (citizenship, Wikidata P27)"
    suffix = []
    while len(words) > 2 and SUFFIX.match(words[-1].strip(",")):
        suffix.insert(0, words.pop().strip(","))
    i = len(words) - 1
    while i > 1 and words[i - 1].lower() in PARTICLES:
        i -= 1
    out = f"{' '.join(words[i:])}, {' '.join(words[:i])}".rstrip(",")
    if suffix:
        out += ", " + " ".join(suffix)
    return out, "last word (with its particles) to the front"


# ---------------------------------------------------------------- inputs

def hubs(author_ids=None):
    f = "META(a).id AS id, a.name, a.name_variants, a.ids"
    if author_ids is None:
        return q(f"SELECT {f} FROM booklist.core.authors AS a WHERE a.type = 'author'")
    return q(f"SELECT {f} FROM booklist.core.authors AS a USE KEYS $k", {"k": sorted(author_ids)})


def by_keys(coll, keys, fields="RAW c"):
    out = []
    for n in range(0, len(keys), 500):
        out += q(f"SELECT {fields} FROM booklist.{coll} AS c USE KEYS $k", {"k": keys[n:n + 500]})
    return out


def crosswalk(ids):
    out = {}
    for n in range(0, len(ids), 300):
        for r in q("SELECT d.author_id, d.source, d.source_id, d.conflict, d.`role`, d.evidence "
                   "FROM booklist.core.author_ids AS d WHERE d.author_id IN $a", {"a": ids[n:n + 300]}):
            out.setdefault(r["author_id"], []).append(r)
    return out


def decisions(ids):
    rows = q("SELECT META(d).id AS k, d.* FROM booklist.ops.decisions AS d "
             "WHERE d.kind IN ['author_name'] AND d.status = 'accepted'")
    out = {}
    for d in rows:
        if d.get("author_id") in ids:
            out.setdefault(d["author_id"], []).append(d)
    for v in out.values():
        v.sort(key=lambda d: (str(d.get("decided_at") or ""), d["k"]), reverse=True)
    return out


def wd_date(v, p):
    m = re.match(r"\s*([+-]?)(\d{1,4})-(\d\d)-(\d\d)", str(v or ""))
    if not m:
        return None
    y = int(m.group(2)) * (-1 if m.group(1) == "-" else 1)
    prec = PRECISION.get(int(p or 9), "year") if int(p or 9) >= 7 else "millennium"
    date = {"day": f"{m.group(2)}-{m.group(3)}-{m.group(4)}", "month": f"{m.group(2)}-{m.group(3)}"}.get(prec, m.group(2))
    if m.group(1) == "-":
        date = "-" + date
    return {"date": date, "precision": prec, "year": y}


def wikidata(qids, http):
    """{qid: {label, description, family, born: [dates], died: [dates]}}, and the vault inputs read."""
    out, inputs = {}, []
    qids = sorted(set(qids))
    query = """SELECT ?a ?label ?desc ?famLabel ?cit ?born ?bp ?died ?dp WHERE { VALUES ?a { %s }
  OPTIONAL { ?a wdt:P27 ?cit }
  OPTIONAL { ?a rdfs:label ?label FILTER(LANG(?label) = "en") }
  OPTIONAL { ?a schema:description ?desc FILTER(LANG(?desc) = "en") }
  OPTIONAL { ?a wdt:P734 ?fam . ?fam rdfs:label ?famLabel FILTER(LANG(?famLabel) IN ("en", "mul")) }
  OPTIONAL { ?a p:P569 ?bs . ?bs wikibase:rank ?br FILTER(?br != wikibase:DeprecatedRank)
             ?bs psv:P569 [ wikibase:timeValue ?born ; wikibase:timePrecision ?bp ] }
  OPTIONAL { ?a p:P570 ?ds . ?ds wikibase:rank ?dr FILTER(?dr != wikibase:DeprecatedRank)
             ?ds psv:P570 [ wikibase:timeValue ?died ; wikibase:timePrecision ?dp ] } }"""
    for n in range(0, len(qids), 50):
        chunk = qids[n:n + 50]
        name = f"bv-author-facts:{C.digest(chunk + [query])}"
        rows = C.sparql(q, name, query % " ".join(f"wd:{x}" for x in chunk), http, _wdq_rule)
        inputs.append(f"wdq:{name}")
        for r in rows:
            a = out.setdefault(r["a"].rsplit("/", 1)[-1], {"label": None, "description": None, "family": set(),
                                                           "born": [], "died": [], "citizenship": set()})
            if r.get("cit"):
                a["citizenship"].add(r["cit"].rsplit("/", 1)[-1])
            a["label"] = a["label"] or r.get("label")
            a["description"] = a["description"] or r.get("desc")
            if r.get("famLabel"):
                a["family"].add(r["famLabel"])
            for f, p in (("born", "bp"), ("died", "dp")):
                d = wd_date(r.get(f), r.get(p))
                if d and d not in a[f]:
                    a[f].append(d)
    names_q = """SELECT ?a ?n WHERE { VALUES ?a { %s }
  { ?a rdfs:label ?n FILTER(LANG(?n) IN ("en", "mul")) } UNION { ?a skos:altLabel ?n FILTER(LANG(?n) IN ("en", "mul")) } }"""
    for n in range(0, len(qids), 100):
        chunk = qids[n:n + 100]
        name = f"bv-author-names:{C.digest(chunk + [names_q])}"
        rows = C.sparql(q, name, names_q % " ".join(f"wd:{x}" for x in chunk), http, _wdq_rule)
        inputs.append(f"wdq:{name}")
        for r in rows:
            a = out.get(r["a"].rsplit("/", 1)[-1])
            if a is not None:
                a.setdefault("names", set()).add(r["n"])
    return out, inputs


def same_person(ours, theirs):
    """A looser test than same_person_name, for whether a Wikidata item is our author at all (not for
    choosing a display name): the words in either order ("She Lao"), an initial for a word ("Richard B.
    Sheridan"), "Jr." dropped, a surname a letter or two off ("Arthur Ransom"), or the end of a longer
    name ("Machado de Assis")."""
    a = [w for w in fold(ours) if not SUFFIX.match(w)]
    b = [w for w in fold(theirs) if not SUFFIX.match(w)]
    if not a or not b:
        return False
    if same_person_name(ours, theirs) or sorted(a) == sorted(b) or "".join(a) == "".join(b):
        return True
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 2 and long_[-len(short):] == short:
        return True
    if SequenceMatcher(None, a[-1], b[-1]).ratio() < 0.8 or a[0][:1] != b[0][:1]:
        return False
    def like(x, y):  # the same word, an initial for it, or a letter or two off ("Harriet", "Harriette")
        return x == y or (x[:1] == y[:1] and min(len(x), len(y)) == 1) or SequenceMatcher(None, x, y).ratio() >= 0.8
    if not like(a[0], b[0]):
        return False
    mid_a, mid_b = a[1:-1], b[1:-1]
    return all(any(like(x, y) for y in mid_b) for x in mid_a) or all(any(like(x, y) for y in mid_a) for x in mid_b)


def names_match(ours, item):
    """One of the Wikidata item's names (label or aliases) is our name (or one of the names in a combined
    entry, "Amiri Baraka/Leroi Jones"). An item with no English name can't be checked, and passes."""
    theirs = (item.get("names") or set()) | ({item["label"]} if item.get("label") else set())
    if not theirs:
        return True
    parts = [p for p in re.split(r"\s*/\s*|\s+and\s+|\s*&\s*", str(ours or ""), flags=re.I) if p.strip()]
    return any(same_person(p, n) for p in parts or [ours] for n in theirs)


# ---------------------------------------------------------------- rules

RANK = {"day": 0, "month": 1, "year": 2, "decade": 3, "century": 4, "millennium": 5}


def best_date(ds):
    """The most precise statement; (date, years disagree)."""
    if not ds:
        return None, False
    ds = sorted(ds, key=lambda d: (RANK[d["precision"]], d["date"]))
    years = {d["year"] for d in ds if RANK[d["precision"]] <= 2}
    return ds[0], len(years) > 1


def lc_date(s):
    m = re.match(r"(-?\d{1,4})(?:-(\d\d))?(?:-(\d\d))?$", str(s or ""))
    if not m:
        return None
    prec = "day" if m.group(3) else "month" if m.group(2) else "year"
    return {"date": s, "precision": prec, "year": int(m.group(1))}


BYLINE_MIN = 3  # English-language editions a byline needs, and more than half of those with one


def bylines(ids):
    """{author id: [edition byline records]} from bv.edition_names, English-language editions only."""
    out = {}
    for n in range(0, len(ids), 300):
        eds = q("SELECT META(e).id AS id, e.author_id FROM booklist.core.editions AS e WHERE e.author_id IN $a",
                {"a": ids[n:n + 300]})
        if not eds:
            continue
        cur = by_keys("bv.edition_names", [f"cur:{e['id']}" for e in eds], "c.edition_id, c.version")
        vals = by_keys("bv.edition_names", [c["version"] for c in cur],
                       "META(c).id AS k, c.`values`.edition_id AS e, c.`values`.`language` AS l, c.`values`.byline AS b")
        who = {e["id"]: e["author_id"] for e in eds}
        for v in vals:
            if v.get("b") and v.get("l") in ("en", None):
                out.setdefault(who[v["e"]], []).append({**v["b"], "edition": v["e"], "version": v["k"]})
    return out


def byline_choice(bs):
    """(name, editions, of, evidence) when one byline is on BYLINE_MIN or more English editions and on more
    than half of those with a byline; else None."""
    if not bs:
        return None
    groups = {}
    for b in bs:
        groups.setdefault(b["key"], []).append(b)
    key, g = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))[0]
    if len(g) < BYLINE_MIN or len(g) * 2 <= len(bs):
        return None
    forms = {}
    for b in g:
        forms[b["name"]] = forms.get(b["name"], 0) + 1
    form = sorted(forms, key=lambda f: (-forms[f], -accents(f), f))[0]
    return form, len(g), len(bs), sorted(b["version"] for b in g)


def name_sat(a, g, wd, qid, ds, bs=None):
    out = {}
    ours = a.get("name")
    by = byline_choice(bs)
    if ds:
        d = ds[0]
        dn = (d.get("data") or {}).get("value")
        out["display_name"] = val(dn, "manual_decision", d["k"], [d["k"]], d.get("reason") or "the owner's decision",
                                  [{"value": ours, "source": "booklist_v2"}])
    elif by:
        others = sorted({b["name"] for b in bs if b["name"] != by[0]})
        out["display_name"] = val(by[0], "consensus", "editions", by[3],
                                  f"the name printed on {by[1]} of its {by[2]} English-language editions with a byline",
                                  [{"value": ours, "source": "booklist_v2"}]
                                  + [{"value": o, "source": "editions"} for o in others])
    elif g and (g.get("name") or {}).get("value") and not fuller(ours, g["name"]["value"]):
        out["display_name"] = val(g["name"]["value"], "source_selection", g["name"]["from"],
                                  [f"vault.golden:author:{a['id']}"], "the reviewed golden record's name",
                                  [{"value": ours, "source": "booklist_v2"}])
    elif wd and wd.get("label") and wd["label"] != ours and same_person_name(ours, wd["label"]) and not (
            fold(ours) == fold(wd["label"]) and accents(ours) > accents(wd["label"])):  # keep our accents
        out["display_name"] = val(wd["label"], "source_selection", f"wikidata:{qid}", [f"wikidata:{qid}"],
                                  "Wikidata's English label, our lists' name in another spelling",
                                  [{"value": ours, "source": "booklist_v2"}])
    else:
        cands = [{"value": wd["label"], "source": f"wikidata:{qid}"}] if wd and wd.get("label") else []
        why = "the name our lists use" + (
            "; Wikidata's label differs" if cands and wd["label"] != ours else "")
        out["display_name"] = val(ours, "source_selection", "booklist_v2", [f"core.authors:{a['id']}.name"], why, cands)
    dn = out["display_name"]["value"]
    sd = (ds[0].get("data") or {}).get("sort") if ds else None
    if sd:
        out["sort_name"] = val(sd, "manual_decision", ds[0]["k"], [ds[0]["k"]], "the owner's decision")
    else:
        fam = sorted((wd or {}).get("family") or [])
        ff = bool((wd or {}).get("citizenship", set()) & FAMILY_FIRST) and not (wd or {}).get("citizenship", set()) - FAMILY_FIRST
        sn, how = sort_name(dn, fam[0] if len(fam) == 1 else None, ff)
        out["sort_name"] = val(sn, "derivation", f"wikidata:{qid}" if "Wikidata" in how else None,
                               [f"wikidata:{qid}"] if "Wikidata" in how else [], how,
                               [{"value": f, "source": f"wikidata:{qid}"} for f in fam])
    if g and (g.get("description") or {}).get("value"):
        out["description"] = val(g["description"]["value"], "source_selection", g["description"]["from"],
                                 [f"vault.golden:author:{a['id']}"], "the golden record's description")
    elif wd and wd.get("description"):
        out["description"] = val(wd["description"], "source_selection", f"wikidata:{qid}", [f"wikidata:{qid}"],
                                 "Wikidata's English description")
    else:
        out["description"] = none("no description" if qid else "no Wikidata item")
    return out


def life_sat(a, g, wd, qid):
    out = {}
    for f in ("born", "died"):
        lc = lc_date(((g or {}).get(f) or {}).get("value"))
        w, disputed = best_date((wd or {}).get(f) or [])
        cands = [{"value": d, "source": f"wikidata:{qid}"} for d in (wd or {}).get(f) or []]
        if lc and w and w["year"] == lc["year"] and RANK[w["precision"]] < RANK[lc["precision"]] and not disputed:
            out[f] = val(w, "source_selection", f"wikidata:{qid}", [f"wikidata:{qid}", f"vault.golden:author:{a['id']}"],
                         f"Wikidata's date: the same year as LC's ({lc['date']}), more precise", cands)
        elif lc:
            if w and w["year"] != lc["year"]:
                disputed = True
            out[f] = val(lc, "source_selection", g[f]["from"], [f"vault.golden:author:{a['id']}"],
                         "the reviewed golden record's date (LC)" + ("; Wikidata gives another year" if disputed
                                                                      else ""), cands)
        elif w:
            out[f] = val(w, "source_selection", f"wikidata:{qid}", [f"wikidata:{qid}"],
                         "Wikidata's most precise statement" + ("; its statements disagree on the year"
                                                                if disputed else ""), cands)
        else:
            out[f] = none("no Wikidata item" if not qid else f"no {'birth' if f == 'born' else 'death'} date")
    b, d = out["born"]["value"], out["died"]["value"]
    if b and d and d["year"] < b["year"]:
        out["died"] = none(f"a death ({d['date']}) before birth ({b['date']}) dropped", [out["died"]])
        d = None
    split = {}
    for f in ("born", "died"):
        lc = lc_date(((g or {}).get(f) or {}).get("value"))
        years = {x["year"] for x in (wd or {}).get(f) or [] if RANK[x["precision"]] <= 2} | ({lc["year"]} if lc else set())
        if len(years) > 1:
            split[f] = sorted(years)
    out["dates_disputed"] = val(split, "comparison", None, [f"wikidata:{qid}"] if qid else [],
                                "the sources (Wikidata's statements, LC) give different years: to review") if split \
        else none("the sources agree on the year, or there is one")
    for f, y in (("born_year", b), ("died_year", d)):
        src = out[f[:-5] if f.startswith("born") else "died"]
        out[f] = val(y["year"], "derivation", src["source"], src["evidence"], "the year of the date") if y \
            else none(src["reason"])
    return out


def ids_sat(a, g, xw, shared=None, unused=False, mismatch=None):
    good, bad = {}, {}
    for r in xw:
        if r["source"] == "openlibrary" and r.get("role") == "duplicate":
            continue
        (bad if r.get("conflict") else good).setdefault(r["source"], set()).add(r["source_id"])
    if g and g.get("ids"):
        ids = {s: sorted(v.split(":", 1)[1] for v in vs) for s, vs in g["ids"].items() if vs}
        out = {"ids": val(ids, "source_selection", "golden", [f"vault.golden:author:{a['id']}"],
                          "the reviewed golden record's identifier vote",
                          [{"value": {s: sorted(v) for s, v in good.items()}, "source": "core.author_ids"}])}
    else:
        ids = {s: sorted(v) for s, v in sorted(good.items())}
        out = {"ids": val(ids, "source_selection", "core.author_ids", [f"core.author_ids:{a['id']}"],
                          "the crosswalk's non-conflicting identifiers") if ids else none("no identifiers")}
    out["ids_conflicting"] = val({s: sorted(v) for s, v in sorted(bad.items())}, "source_selection",
                                 "core.author_ids", [f"core.author_ids:{a['id']}"],
                                 "identifiers the crosswalk found in conflict") if bad \
        else none("no conflicting identifiers")
    out["wikidata_shared_with"] = val(shared, "comparison", "core.author_ids", [f"core.author_ids:{a['id']}"],
                                      "other authors with the same Wikidata item: a duplicate author, or a wrong "
                                      "link" + ("; its facts are not used here: our name is not the item's"
                                                if unused else "")) if shared \
        else none("no other author has its Wikidata item")
    out["wikidata_name_mismatch"] = val({"item": mismatch[0], "label": mismatch[1]}, "comparison", f"wikidata:{mismatch[0]}",
                                        [f"wikidata:{mismatch[0]}"],
                                        "none of the item's names (label, aliases) is ours: possibly another person; "
                                        "its dates and description are not used, to review") if mismatch \
        else none("the item's names include ours, or no item")
    return out


# ---------------------------------------------------------------- write

def hashdiff(rule, version, values):
    material = {k: {f: v[f] for f in ("value", "method", "source", "evidence")} for k, v in sorted(values.items())}
    raw = json.dumps({"rule": rule, "version": version, "values": material}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def write(sats, dry):
    t, stats = now(), {}
    for sat, per in sats.items():
        rule, version = RULES[sat]
        ids = sorted(per)
        cur = {d["k"][4:]: (d["version"], d["hashdiff"])
               for d in by_keys(f"bv.{sat}", [f"cur:{i}" for i in ids], "META(c).id AS k, c.version, c.hashdiff")}
        docs, new = [], 0
        for aid in ids:
            values, inputs = per[aid]
            h = hashdiff(rule, version, values)
            prev = cur.get(aid, (None, None))
            if prev[1] == h:
                continue
            vk = f"v:{aid}:{re.sub(r'[^0-9]', '', t)}:{h}"
            new += 1
            docs.append({"k": vk, "v": {"type": "satellite", "sat": sat, "author_id": aid, "hub": f"author:{aid}",
                                        "hashdiff": h, "rule": rule, "rule_version": version, "values": values,
                                        "inputs": inputs, "previous": prev[0], "load_ts": t,
                                        "record_source": "bv_authors"}})
            docs.append({"k": f"cur:{aid}", "v": {"type": "current", "sat": sat, "author_id": aid, "version": vk,
                                                  "hashdiff": h, "values": {k: v["value"] for k, v in values.items()},
                                                  "sources": {k: v["source"] for k, v in values.items()},
                                                  "since": t}})
        stats[sat] = {"new": new, "unchanged": len(ids) - new}
        if not dry:
            for n in range(0, len(docs), 200):
                q(f"UPSERT INTO booklist.bv.{sat} (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
                  {"docs": docs[n:n + 200]})
    return stats


def mart(authors, dry):
    ids = [a["id"] for a in authors]
    cur = {}
    for sat in RULES:
        for d in by_keys(f"bv.{sat}", [f"cur:{i}" for i in ids], "c.*"):
            cur.setdefault(d["author_id"], {})[sat] = d
    t, docs = now(), []
    for a in authors:
        c = cur.get(a["id"], {})
        values, sources = {}, {}
        for s in RULES:
            values.update((c.get(s) or {}).get("values") or {})
            sources.update((c.get(s) or {}).get("sources") or {})
        docs.append({"k": a["id"], "v": {"type": "author", "author_id": a["id"], "name_on_lists": a.get("name"),
                                         **values, "sources": sources,
                                         "versions": {s: (c.get(s) or {}).get("version") for s in RULES},
                                         "built_at": t}})
    if not dry:
        for n in range(0, len(docs), 200):
            q("UPSERT INTO booklist.mart.authors_current (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
              {"docs": docs[n:n + 200]})
    return len(docs)


def refresh(author_ids=None, dry=False, quiet=False):
    """Recompute the author satellites and mart rows (all authors, or these)."""
    say = (lambda *a: None) if quiet else print
    http = requests.Session()
    http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
    authors = sorted(hubs(author_ids), key=lambda a: a["id"])
    ids = [a["id"] for a in authors]
    golden = {g["author_id"]: g for g in by_keys("vault.golden", [f"author:{i}" for i in ids])}
    xw = crosswalk(ids)
    dec = decisions(set(ids))
    bls = bylines(ids)
    qid, shared = {}, {}
    for aid in ids:
        g = golden.get(aid)
        cand = ([v.split(":", 1)[1] for v in (g.get("ids") or {}).get("wikidata") or []] if g else
                sorted({r["source_id"] for r in xw.get(aid, []) if r["source"] == "wikidata" and not r.get("conflict")}))
        if len(cand) == 1:
            qid[aid] = cand[0]
    holders = {}
    for aid, x in qid.items():
        holders.setdefault(x, []).append(aid)
    names = {a["id"]: a["name"] for a in authors}
    wd, inputs = wikidata(qid.values(), http)
    for x, hs in holders.items():
        if len(hs) > 1:  # an item two hubs claim: a duplicate hub, or a wrong link
            for aid in hs:
                shared[aid] = sorted(set(hs) - {aid})
                label = (wd.get(x) or {}).get("label")
                if not (label and (same_person_name(names[aid], label) or fold(names[aid]) == fold(label)
                                   or fuller(names[aid], label) or fuller(label, names[aid]))):
                    del qid[aid]  # its name is not the item's: don't take the item's facts
    mismatch = {}
    for aid, x in list(qid.items()):
        if aid not in golden and wd.get(x) and not names_match(names[aid], wd[x]):
            mismatch[aid] = (x, wd[x].get("label"))
            del qid[aid]  # likely a link to another person: its dates and description are not used
    sats = {s: {} for s in RULES}
    for a in authors:
        aid, g = a["id"], golden.get(a["id"])
        x = qid.get(aid)
        w = wd.get(x) if x else None
        inp = inputs if x else []
        sats["author_name"][aid] = (name_sat(a, g, w, x, dec.get(aid), bls.get(aid)),
                                    inp + sorted({b["version"] for b in bls.get(aid, [])}))
        sats["author_life"][aid] = (life_sat(a, g, w, x), inp)
        sats["author_ids"][aid] = (ids_sat(a, g, xw.get(aid, []), shared.get(aid),
                                           aid in shared and aid not in qid, mismatch.get(aid)), [])
    absent = {}
    for per in sats.values():
        for values, _ in per.values():
            for k, v in values.items():
                if v["value"] in (None, [], {}):
                    absent[k] = absent.get(k, 0) + 1
    say(f"{len(authors)} authors; golden record for {len(golden)}; one usable Wikidata item for {len(qid)}; "
        f"{len(mismatch)} items whose names are not ours")
    say("absent (null with a reason):", ", ".join(f"{k} {n}" for k, n in sorted(absent.items())))
    versions = write(sats, dry)
    rows = mart(authors, dry)
    say("versions:", versions)
    say("mart rows:", rows)
    return {"authors": len(authors), "versions": versions, "mart": rows, "sats": sats}


class capella(TypedDict):  # the Windmill resource type
    connection_string: str
    username: str
    password: str


def main(capella: capella, cache_policy: str | dict | None = None, author_ids: list | None = None,
         dry_run: bool = False):
    """Refresh every author's satellites and mart row (or only author_ids'). Unchanged authors add no version."""
    rule = None
    if isinstance(cache_policy, str):  # the f/booklist/cache_policy variable holds JSON
        cache_policy = json.loads(cache_policy)
    if cache_policy:
        rule = {**(cache_policy.get("default") or {}), **(cache_policy.get("endpoints") or {}).get("wdq:sparql", {})}
    if "query" in capella:  # run_flow.py (bootstrap, outside Windmill) passes its own query function
        use(capella["query"], rule)
    else:
        from f.booklist import bv_works as B
        use(B.cluster_query(capella), rule)
    out = refresh(set(author_ids) if author_ids else None, dry_run, quiet=True)
    out.pop("sats", None)
    out["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return out
