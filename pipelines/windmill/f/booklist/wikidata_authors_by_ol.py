# Find the Wikidata items that link each Open Library author key (P648), or
# with by="lc" each Library of Congress name ID (P244), with their
# identifiers in other authorities, through the API cache (endpoint
# wd:ol-author or wd:lc-author, collection raw.wikidata). One SPARQL request
# per chunk of keys; each key's answer is stored on its own (none: a 404).
import time

import requests

from f.booklist.api_cache import Cache

USER_AGENT = "booklist/0.1 (open-source reading-list builder)"
URL = "https://query.wikidata.org/sparql"
BY = {"openlibrary": ("P648", "wd:ol-author"), "lc": ("P244", "wd:lc-author")}
PROPS = {"P648": "openlibrary", "P214": "viaf", "P244": "lc", "P227": "gnd", "P213": "isni", "P268": "bnf",
         "P10832": "worldcat_entity", "P2963": "goodreads", "P7400": "librarything"}


def query(keys, prop="P648"):
    opt = " ".join(f"OPTIONAL {{ ?a wdt:{p} ?{v} }}" for p, v in PROPS.items())
    vals = " ".join(f'"{k}"' for k in keys)
    return (f"SELECT ?ol ?a ?label {' '.join('?' + v for v in PROPS.values())} WHERE {{ "
            f"VALUES ?ol {{ {vals} }} ?a wdt:{prop} ?ol . "
            f'OPTIONAL {{ ?a rdfs:label ?label FILTER(LANG(?label) = "en") }} {opt} }}')


def main(keys: list, by: str = "openlibrary", cached: list = None, policy: str = None,
         plan_only: bool = False, max_age_days: int = None, chunk: int = 200,
         min_interval_s: float = 1.0):
    prop, endpoint = BY[by]
    keys = sorted({k for k in keys if k})
    c = Cache(endpoint, cached, policy, max_age_days)
    if plan_only:
        return [c.key(k) for k in keys]
    by_ol, todo = {}, []
    for k in keys:
        d = c.get(k)
        if d is None:
            todo.append(k)
        elif d["status"] == 200:
            by_ol[k] = d["body"]
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept": "application/sparql-results+json"})
    failed, last = [], 0.0
    for i in range(0, len(todo), chunk):
        part = todo[i:i + chunk]
        wait = last + min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        last = time.monotonic()
        rows = None
        for attempt in range(3):
            try:
                r = s.post(URL, data={"query": query(part, prop)}, timeout=120)
                if r.status_code == 200:
                    rows = r.json()["results"]["bindings"]
                    break
            except (requests.RequestException, ValueError):
                pass
            time.sleep(10 * (attempt + 1))
        if rows is None:
            failed += part
            continue
        found = {}
        for row in rows:
            v = {k: x["value"] for k, x in row.items()}
            qid = v["a"].rsplit("/", 1)[-1]
            item = found.setdefault(v["ol"], {}).setdefault(qid, {"qid": qid, "label": v.get("label"), "ids": {}})
            for name in PROPS.values():
                if name in v:
                    ids = item["ids"].setdefault(name, [])
                    if v[name] not in ids:
                        ids.append(v[name])
        for k in part:
            items = list(found.get(k, {}).values())
            c.put(k, 200 if items else 404, items or None, url=URL,
                  params={"query": f"?a wdt:{prop} \"{k}\""})
            if items:
                by_ol[k] = items
    return {"by_ol": by_ol, "cache": c.new, "failed": failed, "stats": c.stats()}
