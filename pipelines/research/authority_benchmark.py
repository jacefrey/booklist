"""Benchmark authority sources for authors and works on a sample of our books.

    python pipelines/research/authority_benchmark.py sample --out OUT/   # from Capella (via Windmill)
    python pipelines/research/authority_benchmark.py run --sample OUT/sample.json --cache CACHE/ --out OUT/

For each book, each source is asked on its own (by name or title, where it
offers a search) and, where it doesn't, through identifiers found elsewhere
(Wikidata, VIAF). Every HTTP answer is cached in CACHE/, so a rerun makes no
requests. Writes OUT/results.json (one record per book) and OUT/summary.md.
Sources: Wikidata, Library of Congress, VIAF, ISNI, BnF, GND (DNB SPARQL),
WorldCat Entities, Open Library.
"""

import argparse
import hashlib
import json
import random
import re
import sys
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlparse

import requests

UA = "booklist/0.1 (open-source reading-list builder; https://openlibrary.org/developers/api)"
WM = "https://app.windmill.dev/api/w/booklist-windmill"
PRIZES = ["Man Booker Prize", "National Book Award for Fiction", "Pulitzer Prize for Fiction",
          "National Book Critics Circle", "PEN/Faulkner Award for Fiction",
          "Women's Prize for Fiction (Bailey's / Orange)", "Dylan Thomas Prize", "Goldsmiths Prize",
          "Kirkus Prize Fiction & Literature", "International IMPAC Dublin Literary Award",
          "James Tait Black", "Costa (Whitbread) Novel Award ", "LA Times Book Prize for Fiction",
          "Andrew Carnegie Medal for Excellence in Fiction"]
WD_IDS = {"P214": "viaf", "P244": "lc", "P268": "bnf", "P227": "gnd", "P213": "isni",
          "P10832": "worldcat_entity", "P648": "openlibrary"}
WD_WORK_IDS = {**WD_IDS, "P5331": "oclc_work", "P1085": "librarything", "P8383": "goodreads_work"}


# ---------- HTTP with a file cache and a per-host pace ----------

class Http:
    def __init__(self, cache, interval=1.0):
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.interval, self.last, self.lock = interval, defaultdict(float), defaultdict(threading.Lock)
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self.made = Counter()

    def get(self, url, params=None, accept="application/json", kind="json"):
        key = hashlib.sha1(json.dumps([url, params, accept], sort_keys=True).encode()).hexdigest()
        f = self.cache / f"{key}.json"
        if f.exists():
            return json.loads(f.read_text())
        host = urlparse(url).netloc
        with self.lock[host]:
            wait = self.last[host] + self.interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            out = {"status": None, "body": None, "ms": None}
            for attempt in range(4):
                t0 = time.monotonic()
                try:
                    r = self.s.get(url, params=params, headers={"Accept": accept}, timeout=60)
                    out = {"status": r.status_code, "ms": round((time.monotonic() - t0) * 1000)}
                    if r.status_code == 429 or r.status_code >= 500:
                        time.sleep(5 * (attempt + 1))
                        continue
                    if r.status_code == 200:
                        out["body"] = r.json() if kind == "json" else r.text
                    break
                except (requests.RequestException, ValueError) as e:
                    out = {"status": None, "error": type(e).__name__, "body": None, "ms": None}
                    time.sleep(5 * (attempt + 1))
            self.last[host] = time.monotonic()
            self.made[host] += 1
        if out["status"] in (200, 404):  # don't cache failures
            f.write_text(json.dumps(out))
        return out


# ---------- names and titles ----------

def ascii_low(s):
    return unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()


def norm_title(s):
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", ascii_low(s))
    s = re.split(r"[:;/]| \. ", s)[0]
    s = re.sub(r"\b(a novel|roman)\b", " ", s)
    s = re.sub(r"^(the|a|an) ", "", re.sub(r"[^a-z0-9 ]+", " ", s).strip())
    return re.sub(r"\s+", " ", s).strip()


def title_ok(a, b):
    a, b = norm_title(a), norm_title(b)
    return bool(a and b) and (a == b or SequenceMatcher(None, a, b).ratio() >= 0.88)


def name_parts(name):
    toks = name.replace(",", " ").split()
    return " ".join(toks[:-1]), toks[-1] if toks else ""


def name_ok(ours, theirs):
    a = sorted(re.sub(r"[^a-z ]", " ", ascii_low(ours)).split())
    b = sorted(re.sub(r"[^a-z ]", " ", ascii_low(theirs)).split())
    return bool(a) and (a == b or set(a) <= set(b))


# ---------- sources ----------

def sparql(http, endpoint, q):
    r = http.get(endpoint, params={"query": q}, accept="application/sparql-results+json")
    b = r.get("body") or {}
    return [{k: v["value"] for k, v in row.items()} for row in b.get("results", {}).get("bindings", [])], r


WDQS = "https://query.wikidata.org/sparql"


def wd_author_by_ol(http, ol_keys):
    vals = " ".join(f'"{k}"' for k in ol_keys)
    opt = " ".join(f"OPTIONAL{{?a wdt:{p} ?{v}}}" for p, v in WD_IDS.items() if p != "P648")
    rows, _ = sparql(http, WDQS, f"SELECT ?ol ?a {' '.join('?'+v for p,v in WD_IDS.items() if p!='P648')} "
                                 f"WHERE {{ VALUES ?ol {{{vals}}} ?a wdt:P648 ?ol . {opt} }}")
    out = defaultdict(dict)
    for r in rows:
        d = out[r["ol"]]
        d["qid"] = r["a"].rsplit("/", 1)[-1]
        for v in WD_IDS.values():
            if v in r:
                d.setdefault(v, set()).add(r[v])
    return {k: {kk: (sorted(vv) if isinstance(vv, set) else vv) for kk, vv in v.items()} for k, v in out.items()}


def wd_author_by_name(http, name):
    q = (f'SELECT DISTINCT ?a WHERE {{ VALUES ?n {{"{name}"@en "{name}"@mul}} '
         f'{{ ?a rdfs:label ?n }} UNION {{ ?a skos:altLabel ?n }} ?a wdt:P31 wd:Q5 . }} LIMIT 20')
    rows, r = sparql(http, WDQS, q)
    return [x["a"].rsplit("/", 1)[-1] for x in rows], r


def wd_author_ids(http, qid):
    opt = " ".join(f"OPTIONAL{{wd:{qid} wdt:{p} ?{v}}}" for p, v in WD_IDS.items())
    rows, _ = sparql(http, WDQS, f"SELECT * WHERE {{ {opt} }}")
    d = {"qid": qid}
    for r in rows:
        for v in WD_IDS.values():
            if v in r:
                d.setdefault(v, set()).add(r[v])
    return {k: (sorted(v) if isinstance(v, set) else v) for k, v in d.items()}


def wd_work(http, author_qid, title):
    opt = " ".join(f"OPTIONAL{{?w wdt:{p} ?{v}}}" for p, v in WD_WORK_IDS.items())
    q = (f"SELECT ?w ?l {' '.join('?'+v for v in WD_WORK_IDS.values())} WHERE {{ ?w wdt:P50 wd:{author_qid} . "
         f"{{ ?w rdfs:label ?l }} UNION {{ ?w skos:altLabel ?l }} FILTER(LANG(?l) IN (\"en\", \"mul\")) {opt} }}")
    rows, _ = sparql(http, WDQS, q)
    hits = defaultdict(dict)
    for r in rows:
        if title_ok(title, r["l"]):
            d = hits[r["w"].rsplit("/", 1)[-1]]
            for v in WD_WORK_IDS.values():
                if v in r:
                    d.setdefault(v, set()).add(r[v])
    return {k: {kk: sorted(vv) for kk, vv in v.items()} for k, v in hits.items()}


def loc_people(http, name):
    first, last = name_parts(name)
    r = http.get("https://id.loc.gov/authorities/names/suggest2",
                 params={"q": f"{last}, {first}", "count": 20, "rdftype": "PersonalName"})
    hits = (r.get("body") or {}).get("hits", [])
    ok = [h for h in hits if name_ok(name, re.sub(r",?\s*\d{4}.*$", "", h.get("aLabel", "")))]
    return [{"lccn": h["uri"].rsplit("/", 1)[-1], "label": h.get("aLabel")} for h in ok], r


def loc_name_title(http, name, title):
    first, last = name_parts(name)
    r = http.get("https://id.loc.gov/authorities/names/suggest2",
                 params={"q": f"{last}, {first} {title}", "count": 20})
    hits = (r.get("body") or {}).get("hits", [])
    # Name/title headings are "Surname, Forename, dates. Title. Language"
    out = [h for h in hits if any(title_ok(title, part) for part in re.split(r"\.\s+", h.get("aLabel", ""))[1:])]
    return [{"lccn": h["uri"].rsplit("/", 1)[-1], "label": h.get("aLabel")} for h in out], r


def viaf_cluster(http, viaf_id):
    r = http.get(f"https://viaf.org/viaf/{viaf_id}")
    c = (r.get("body") or {}).get("ns1:VIAFCluster") or {}
    src = c.get("ns1:sources", {}).get("ns1:source", [])
    src = src if isinstance(src, list) else [src]
    works = c.get("ns1:titles", {}).get("ns1:work", []) if isinstance(c.get("ns1:titles"), dict) else []
    works = works if isinstance(works, list) else [works]
    sources = sorted({str((s.get("content") or s.get("#text") or "") if isinstance(s, dict) else s).split("|")[0] for s in src} - {""})
    return {"sources": sources, "work_titles": [w.get("ns1:title") for w in works if isinstance(w, dict)]}, r


def isni_people(http, name):
    first, last = name_parts(name)
    r = http.get("https://isni.oclc.org/sru/", kind="text", accept="text/xml", params={
        "query": f'pica.nw="{first} {last}"', "operation": "searchRetrieve",
        "recordSchema": "isni-b", "maximumRecords": 20})
    body = r.get("body") or ""
    m = re.search(r"<numberOfRecords>(\d+)", body)
    return {"n": int(m.group(1)) if m else None,
            "isnis": sorted(set(re.findall(r"<isniUnformatted>([0-9X]{16})", body)))}, r


BNF = "https://data.bnf.fr/sparql"


def bnf_people(http, name):
    first, last = name_parts(name)
    rows, r = sparql(http, BNF, 'SELECT DISTINCT ?p WHERE { ?p <http://xmlns.com/foaf/0.1/name> ?n '
                                f'FILTER(?n IN ("{first} {last}", "{last}, {first}")) '
                                '?p a <http://xmlns.com/foaf/0.1/Person> } LIMIT 20')
    return [re.search(r"cb(\w+)#about", x["p"]).group(1) for x in rows if "#about" in x["p"]], r


def bnf_works(http, ark):
    p = f"<http://data.bnf.fr/ark:/12148/cb{ark}#about>"
    w, r1 = sparql(http, BNF, f"SELECT ?w ?t WHERE {{ ?w <http://purl.org/dc/terms/creator> {p} ; "
                              "<http://purl.org/dc/terms/title> ?t }")
    e, r2 = sparql(http, BNF, f"SELECT (COUNT(DISTINCT ?s) AS ?n) WHERE {{ ?s <http://data.bnf.fr/vocabulary/roles/r70> {p} }}")
    return {"works": [x["t"] for x in w], "expressions": int(e[0]["n"]) if e else 0}, r1


GND = "https://sparql.dnb.de/api/gnd"
GNDO = "<https://d-nb.info/standards/elementset/gnd#"


def gnd_people(http, name):
    first, last = name_parts(name)
    rows, r = sparql(http, GND, f'SELECT DISTINCT ?p WHERE {{ VALUES ?n {{"{last}, {first}"}} '
                                f'{{ ?p {GNDO}preferredNameForThePerson> ?n }} UNION '
                                f'{{ ?p {GNDO}variantNameForThePerson> ?n }} }} LIMIT 20')
    return [x["p"].rsplit("/", 1)[-1] for x in rows], r


def gnd_works(http, gnd_id):
    rows, r = sparql(http, GND, f"SELECT ?w ?t WHERE {{ ?w {GNDO}firstAuthor> <https://d-nb.info/gnd/{gnd_id}> . "
                                f"{{ ?w {GNDO}preferredNameForTheWork> ?t }} UNION {{ ?w {GNDO}variantNameForTheWork> ?t }} }}")
    return [x["t"] for x in rows], r


def worldcat_entity(http, eid):
    r = http.get(f"https://id.oclc.org/worldcat/entity/{eid}", accept="application/ld+json")
    return r.get("status") == 200, r


def ol_author_name(http, key):
    r = http.get(f"https://openlibrary.org/authors/{key}.json")
    return (r.get("body") or {}).get("name"), r


# ---------- one book ----------

def check(http, b, wd_by_ol):
    name, title = b["author"], b["title"]
    res = {"book": {k: b[k] for k in ("title", "author", "prize", "year", "tier", "ol_work", "ol_author")},
           "author": {}, "work": {}}
    A, W = res["author"], res["work"]

    # Wikidata: by our Open Library author key, and on its own by name.
    wd = wd_by_ol.get(b["ol_author"] or "") or {}
    by_name, _ = wd_author_by_name(http, name)
    A["wikidata"] = {"via_ol": wd.get("qid"), "by_name": by_name,
                     "agree": bool(wd.get("qid")) and wd.get("qid") in by_name}
    qid = wd.get("qid") or (by_name[0] if len(by_name) == 1 else None)
    ids = wd_author_ids(http, qid) if qid else {}
    A["wikidata"]["qid"] = qid
    A["wikidata"]["ids"] = {k: v for k, v in ids.items() if k != "qid"}

    lc, _ = loc_people(http, name)
    A["lc"] = {"candidates": [x["lccn"] for x in lc], "wikidata": ids.get("lc", []),
               "agree": bool(set(ids.get("lc", [])) & {x["lccn"] for x in lc})}

    viaf = None
    for v in ids.get("viaf", [])[:1]:
        viaf, _ = viaf_cluster(http, v)
    A["viaf"] = {"id": (ids.get("viaf") or [None])[0], "sources": (viaf or {}).get("sources", []),
                 "n_work_titles": len((viaf or {}).get("work_titles", []))}

    isni, _ = isni_people(http, name)
    A["isni"] = {"n": isni["n"], "candidates": isni["isnis"], "wikidata": ids.get("isni", []),
                 "agree": bool(set(i.replace(" ", "") for i in ids.get("isni", [])) & set(isni["isnis"]))}

    bnf, _ = bnf_people(http, name)
    A["bnf"] = {"candidates": bnf, "wikidata": ids.get("bnf", []),
                "agree": bool(set(i.lstrip("cb")[:8] for i in ids.get("bnf", [])) & set(x[:8] for x in bnf))}

    gnd, _ = gnd_people(http, name)
    A["gnd"] = {"candidates": gnd, "wikidata": ids.get("gnd", []),
                "agree": bool(set(ids.get("gnd", [])) & set(gnd))}

    wce = (ids.get("worldcat_entity") or [None])[0]
    A["worldcat_entity"] = {"id": wce, "resolves": worldcat_entity(http, wce)[0] if wce else None}

    oln, _ = ol_author_name(http, b["ol_author"]) if b["ol_author"] else (None, None)
    A["openlibrary"] = {"id": b["ol_author"], "name": oln, "name_ok": bool(oln) and name_ok(name, oln),
                        "wikidata": ids.get("openlibrary", []),
                        "agree": b["ol_author"] in ids.get("openlibrary", [])}

    # Works.
    wdw = wd_work(http, qid, title) if qid else {}
    wid = next(iter(wdw), None)
    W["wikidata"] = {"qids": list(wdw), "ids": wdw.get(wid, {}) if wid else {}}
    W["openlibrary"] = {"id": b["ol_work"], "wikidata": (wdw.get(wid, {}) or {}).get("openlibrary", []),
                        "agree": b["ol_work"] in (wdw.get(wid, {}) or {}).get("openlibrary", [])}
    nt, _ = loc_name_title(http, name, title)
    W["lc_name_title"] = {"found": [x["label"] for x in nt]}
    W["viaf"] = {"found": [t for t in (viaf or {}).get("work_titles", []) if title_ok(title, t)]}
    bw = {"works": [], "expressions": 0}
    bark = (ids.get("bnf") or [None])[0] or (bnf[0] if len(bnf) == 1 else None)
    if bark:
        bw, _ = bnf_works(http, bark.lstrip("cb"))
    W["bnf"] = {"found": [t for t in bw["works"] if title_ok(title, t)], "n_works": len(bw["works"]),
                "author_expressions": bw["expressions"]}
    gid = (ids.get("gnd") or [None])[0] or (gnd[0] if len(gnd) == 1 else None)
    gw = gnd_works(http, gid)[0] if gid else []
    W["gnd"] = {"found": sorted({t for t in gw if title_ok(title, t)}), "n_titles": len(set(gw))}
    wwce = (W["wikidata"]["ids"].get("worldcat_entity") or [None])[0]
    W["worldcat_entity"] = {"id": wwce, "resolves": worldcat_entity(http, wwce)[0] if wwce else None}
    return res


# ---------- commands ----------

def cmd_sample(a):
    s = requests.Session()
    s.headers["Authorization"] = "Bearer set-by-proxy"
    names = ", ".join(json.dumps(p) for p in PRIZES)
    st = f"""SELECT w.title, w.author, w.ids.openlibrary AS ol_work, l.name AS prize, ap.`year`, ap.tier,
              META(w).id AS work_id, au.ids.openlibrary AS ol_author
       FROM booklist.core.appearances AS ap
       JOIN booklist.core.lists AS l ON KEYS ap.list_id
       JOIN booklist.core.works AS w ON KEYS ap.work_id
       LEFT JOIN booklist.core.authors AS au ON KEYS w.author_id
       WHERE l.name IN [{names}] AND ap.`year` >= {a.since} AND w.in_scope"""
    r = s.post(f"{WM}/jobs/run_wait_result/p/f/booklist/capella_query",
               json={"capella": "$res:f/booklist/capella", "statement": st}, timeout=300)
    r.raise_for_status()
    rows, seen, by_prize = r.json(), set(), defaultdict(list)
    for x in sorted(rows, key=lambda x: (x["prize"], -x["year"], x["title"])):
        if x["work_id"] not in seen:
            seen.add(x["work_id"])
            by_prize[x["prize"]].append(x)
    rnd = random.Random(a.seed)
    for v in by_prize.values():
        rnd.shuffle(v)
    pick = []
    while len(pick) < a.n and any(by_prize.values()):  # round-robin across prizes
        for p in sorted(by_prize):
            if by_prize[p] and len(pick) < a.n:
                pick.append(by_prize[p].pop())
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "sample.json").write_text(json.dumps(pick, indent=1, ensure_ascii=False))
    print(f"{len(rows)} prize appearances since {a.since}, {len(seen)} works; sampled {len(pick)}:",
          dict(Counter(x["prize"] for x in pick)))


def pct(n, d):
    return f"{n} ({100 * n / d:.0f}%)" if d else "0"


def summarize(results, http):
    n = len(results)
    A = lambda src, f: sum(1 for r in results if f(r["author"].get(src, {})))
    W = lambda src, f: sum(1 for r in results if f(r["work"].get(src, {})))
    with_wd = A("wikidata", lambda x: x.get("qid"))
    lines = [f"# Authority benchmark: {n} books", "",
             "## Authors", "",
             "| Source | Found on its own (by name) | Several candidates for the name | Has an ID in Wikidata | Search agrees with Wikidata |",
             "|---|---|---|---|---|"]
    def row(label, src, cand_key, wd_key):
        found = A(src, lambda x: x.get(cand_key))
        amb = A(src, lambda x: len(x.get(cand_key) or []) > 1)
        wd = A(src, lambda x: x.get(wd_key))
        agree = A(src, lambda x: x.get("agree"))
        lines.append(f"| {label} | {pct(found, n)} | {pct(amb, n)} | {pct(wd, n)} | {pct(agree, n)} |")
    row("Wikidata", "wikidata", "by_name", "via_ol")
    row("Library of Congress (LCNAF)", "lc", "candidates", "wikidata")
    row("ISNI", "isni", "candidates", "wikidata")
    row("BnF", "bnf", "candidates", "wikidata")
    row("GND", "gnd", "candidates", "wikidata")
    lines += [f"| VIAF | no search access | | {pct(A('viaf', lambda x: x.get('id')), n)} | |",
              f"| WorldCat Entities | no search access | | {pct(A('worldcat_entity', lambda x: x.get('id')), n)} (resolve: {A('worldcat_entity', lambda x: x.get('resolves'))}) | |",
              f"| Open Library (ours) | | | {pct(A('openlibrary', lambda x: x.get('wikidata')), n)} | {pct(A('openlibrary', lambda x: x.get('agree')), n)} |", ""]
    vs = Counter(s for r in results for s in r["author"].get("viaf", {}).get("sources", []))
    nv = A("viaf", lambda x: x.get("id"))
    lines += [f"Authors with a Wikidata item: {pct(with_wd, n)}. "
              f"VIAF clusters: {nv}; median sources per cluster "
              f"{sorted(len(r['author']['viaf']['sources']) for r in results if r['author']['viaf'].get('id'))[nv // 2] if nv else 0}. "
              "Most common VIAF sources: " + ", ".join(f"{k} {v}" for k, v in vs.most_common(15)) + ".", "",
              "## Works", "",
              "| Source | Work found | Note |", "|---|---|---|",
              f"| Wikidata (work item by this author, title match) | {pct(W('wikidata', lambda x: x.get('qids')), n)} | |",
              f"| Open Library (ours) matches Wikidata's link | {pct(W('openlibrary', lambda x: x.get('agree')), n)} | Wikidata work has an Open Library link: {W('openlibrary', lambda x: x.get('wikidata'))} |",
              f"| Library of Congress name/title authority | {pct(W('lc_name_title', lambda x: x.get('found')), n)} | |",
              f"| VIAF (work titles in the author's cluster) | {pct(W('viaf', lambda x: x.get('found')), n)} | |",
              f"| BnF work record | {pct(W('bnf', lambda x: x.get('found')), n)} | authors with any BnF work record: {W('bnf', lambda x: x.get('n_works'))}; with French editions: {W('bnf', lambda x: x.get('author_expressions'))} |",
              f"| GND work record | {pct(W('gnd', lambda x: x.get('found')), n)} | authors with any GND work: {W('gnd', lambda x: x.get('n_titles'))} |",
              f"| WorldCat Entities (via Wikidata work) | {pct(W('worldcat_entity', lambda x: x.get('id')), n)} | resolve: {W('worldcat_entity', lambda x: x.get('resolves'))} |", ""]
    wk = Counter(k for r in results for k in r["work"]["wikidata"].get("ids", {}))
    lines += ["IDs on the Wikidata work items found: " + ", ".join(f"{k} {v}" for k, v in wk.most_common()) + ".",
              "", f"Requests made this run: {dict(http.made)}"]
    return "\n".join(lines)


def cmd_run(a):
    books = json.loads(Path(a.sample).read_text())
    http = Http(a.cache, a.interval)
    wd_by_ol = wd_author_by_ol(http, sorted({b["ol_author"] for b in books if b.get("ol_author")}))
    results = [None] * len(books)
    def one(i):
        results[i] = check(http, books[i], wd_by_ol)
        print(f"  {i + 1}/{len(books)} {books[i]['title'][:40]}", flush=True)
    with ThreadPoolExecutor(a.workers) as ex:  # pace is per host, so books overlap across hosts
        list(ex.map(one, range(len(books))))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))
    (out / "summary.md").write_text(summarize(results, http))
    print((out / "summary.md").read_text())


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--out", required=True)
    s.add_argument("--n", type=int, default=100)
    s.add_argument("--since", type=int, default=2020)
    s.add_argument("--seed", type=int, default=1)
    r = sub.add_parser("run")
    r.add_argument("--sample", required=True)
    r.add_argument("--cache", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--interval", type=float, default=1.0, help="seconds between requests to one host")
    r.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    {"sample": cmd_sample, "run": cmd_run}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
