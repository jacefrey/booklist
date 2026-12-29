# Find the Open Library work for each ISBN, many ISBNs per request through
# Open Library's search (one request per chunk, min_interval_s apart), through
# the API cache (endpoint ol:isbn-search, collection raw.openlibrary). An ISBN
# the search doesn't know is cached as a 404.
import time

import requests

from f.booklist.api_cache import Cache

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)
URL = "https://openlibrary.org/search.json"
FIELDS = "key,title,author_name,edition_count,first_publish_year,isbn"
ENDPOINT = "ol:isbn-search"


def main(searches: list, cached: list = None, policy: str = None, plan_only: bool = False,
         max_age_days: int = None, chunk: int = 80, min_interval_s: float = 1.0):
    isbns = sorted({e["isbn13"] for s in searches for e in s.get("editions", [])})
    c = Cache(ENDPOINT, cached, policy, max_age_days)
    if plan_only:
        return [c.key(i) for i in isbns]
    found, todo = {}, []
    for i in isbns:
        d = c.get(i)
        if d is None:
            todo.append(i)
        elif d["status"] == 200:
            found[i] = d["body"]
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    last = 0.0
    for n in range(0, len(todo), chunk):
        part = todo[n:n + chunk]
        wait = last + min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        last = time.monotonic()
        r = None
        for attempt in range(3):
            try:
                r = s.get(URL, timeout=60, params={
                    "q": "isbn:(" + " OR ".join(part) + ")", "fields": FIELDS, "limit": 200})
                break
            except requests.RequestException:
                time.sleep(5 * (attempt + 1))
        if r is None or r.status_code != 200:
            continue  # not cached; asked again next run
        want, got = set(part), {}
        for d in r.json().get("docs", []):
            work = {"work": d["key"].split("/")[-1], "title": d.get("title"),
                    "authors": d.get("author_name"), "edition_count": d.get("edition_count"),
                    "first_publish_year": d.get("first_publish_year")}
            for isbn in want.intersection(d.get("isbn") or []):
                got[isbn] = work
        for isbn in part:
            c.put(isbn, 200 if isbn in got else 404, got.get(isbn), url=URL,
                  params={"q": f"isbn:{isbn}", "fields": FIELDS})
        found.update(got)
    return {"works": found, "cache": c.new, "stats": c.stats()}
