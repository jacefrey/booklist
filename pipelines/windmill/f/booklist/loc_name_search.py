# Search Library of Congress name authorities (id.loc.gov suggest2, personal
# names) for authors not yet linked to Wikidata, through the API cache
# (endpoint lc:name-search, collection raw.loc). Returns the LC people whose
# heading has the same name words as ours.
import time

import requests

from f.booklist.api_cache import Cache, norm_query
from f.booklist.name_match import lc_query, name_ok

USER_AGENT = "booklist/0.1 (open-source reading-list builder)"
URL = "https://id.loc.gov/authorities/names/suggest2"
ENDPOINT = "lc:name-search"


def todo(authors, linked):
    linked = set(linked or [])
    return sorted({a["name"] for a in authors if a.get("name") and a["author_id"] not in linked})


def main(authors: list, linked: list, cached: list = None, policy: str = None,
         plan_only: bool = False, max_age_days: int = None, min_interval_s: float = 1.0):
    """authors: [{author_id, name}]; linked: author_ids that already have a Wikidata link."""
    names = todo(authors, linked)
    c = Cache(ENDPOINT, cached, policy, max_age_days)
    if plan_only:
        return [c.key(norm_query(lc_query(n))) for n in names]
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    found, last = {}, 0.0
    for n in names:
        q = lc_query(n)
        d = c.get(norm_query(q))
        if d is None:
            wait = last + min_interval_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            params = {"q": q, "count": 25, "rdftype": "PersonalName"}
            try:
                r = s.get(URL, params=params, timeout=60)
            except requests.RequestException:
                continue
            if r.status_code != 200:
                continue
            hits = [{"lccn": h["uri"].rsplit("/", 1)[-1], "label": h.get("aLabel")}
                    for h in r.json().get("hits", [])]
            d = c.put(norm_query(q), 200 if hits else 404, {"hits": hits} if hits else None,
                      url=URL, params=params)
        hits = (d.get("body") or {}).get("hits", []) if d["status"] == 200 else []
        found[n] = {"cache_key": c.key(norm_query(q)),
                    "candidates": [h for h in hits if name_ok(n, h["label"])]}
    return {"by_name": found, "cache": c.new, "stats": c.stats()}
