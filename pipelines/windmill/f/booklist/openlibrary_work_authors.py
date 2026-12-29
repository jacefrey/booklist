# Look up the authors (keys and names), title and edition count of many Open
# Library works, 100 per search request, through the API cache (endpoint
# ol:work-search, collection raw.openlibrary). A work the search doesn't
# return is cached as a 404.
import time

import requests

from f.booklist.api_cache import Cache

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)
URL = "https://openlibrary.org/search.json"
FIELDS = "key,title,author_key,author_name,edition_count,first_publish_year"
ENDPOINT = "ol:work-search"


def fetch(s, part):
    """(docs, ids that could not be asked); failing batches are split in halves."""
    q = "key:(" + " OR ".join(f"/works/{w}" for w in part) + ")"
    for attempt in range(5):
        try:
            r = s.get(URL, timeout=90, params={"q": q, "fields": FIELDS, "limit": len(part)})
            if r.status_code == 200:
                return r.json().get("docs", []), []
        except requests.RequestException:
            pass
        time.sleep(10 * (attempt + 1))
    if len(part) == 1:
        return [], part
    half = len(part) // 2
    a, fa = fetch(s, part[:half])
    b, fb = fetch(s, part[half:])
    return a + b, fa + fb


def main(work_ids: list, cached: list = None, policy: str = None, plan_only: bool = False,
         max_age_days: int = None, chunk: int = 100, min_interval_s: float = 1.0):
    ids = sorted({w for w in work_ids if w})
    c = Cache(ENDPOINT, cached, policy, max_age_days)
    if plan_only:
        return [c.key(w) for w in ids]
    works, todo = {}, []
    for w in ids:
        d = c.get(w)
        if d is None:
            todo.append(w)
        elif d["status"] == 200:
            works[w] = d["body"]
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    failed, last = [], 0.0
    for i in range(0, len(todo), chunk):
        part = todo[i:i + chunk]
        wait = last + min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        last = time.monotonic()
        docs, bad = fetch(s, part)
        failed += bad
        for d in docs:
            w = d["key"].split("/")[-1]
            works[w] = {"title": d.get("title"), "author_keys": d.get("author_key") or [],
                        "author_names": d.get("author_name") or [],
                        "edition_count": d.get("edition_count"),
                        "first_publish_year": d.get("first_publish_year")}
            c.put(w, 200, works[w], url=URL, params={"q": f"key:/works/{w}", "fields": FIELDS})
        for w in set(part) - set(bad) - {d["key"].split("/")[-1] for d in docs}:
            c.put(w, 404, None, url=URL, params={"q": f"key:/works/{w}", "fields": FIELDS})
    return {"works": works, "cache": c.new, "failed": failed, "stats": c.stats()}
