# Find the Open Library work for each ISBN, many ISBNs per request through
# Open Library's search (one request per chunk, min_interval_s apart).
import time

import requests

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)


def main(searches: list, chunk: int = 80, min_interval_s: float = 1.0) -> dict:
    isbns = sorted({e["isbn13"] for s in searches for e in s.get("editions", [])})
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    found, last = {}, 0.0
    for i in range(0, len(isbns), chunk):
        part = isbns[i:i + chunk]
        wait = last + min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        last = time.monotonic()
        for attempt in range(3):
            try:
                r = s.get("https://openlibrary.org/search.json", timeout=60, params={
                    "q": "isbn:(" + " OR ".join(part) + ")",
                    "fields": "key,title,author_name,edition_count,first_publish_year,isbn",
                    "limit": 200})
                break
            except requests.RequestException:
                time.sleep(5 * (attempt + 1))
        else:
            continue
        if r.status_code != 200:
            continue
        want = set(part)
        for d in r.json().get("docs", []):
            work = {"work": d["key"].split("/")[-1], "title": d.get("title"),
                    "authors": d.get("author_name"), "edition_count": d.get("edition_count"),
                    "first_publish_year": d.get("first_publish_year")}
            for isbn in want.intersection(d.get("isbn") or []):
                found[isbn] = work
    return found
