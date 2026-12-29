# Look up the authors (keys and names), title and edition count of many Open
# Library works, 100 per search request.
import time

import requests

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)
FIELDS = "key,title,author_key,author_name,edition_count,first_publish_year"


def fetch(s, part):
    q = "key:(" + " OR ".join(f"/works/{w}" for w in part) + ")"
    for attempt in range(5):
        try:
            r = s.get("https://openlibrary.org/search.json", timeout=90,
                      params={"q": q, "fields": FIELDS, "limit": len(part)})
            if r.status_code == 200:
                return r.json().get("docs", [])
        except requests.RequestException:
            pass
        time.sleep(10 * (attempt + 1))
    # Still failing: try the halves, down to single works.
    if len(part) > 1:
        half = len(part) // 2
        return fetch(s, part[:half]) + fetch(s, part[half:])
    return []


def main(work_ids: list, chunk: int = 100, min_interval_s: float = 1.0) -> dict:
    ids = sorted({w for w in work_ids if w})
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    found, last = {}, 0.0
    for i in range(0, len(ids), chunk):
        wait = last + min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        last = time.monotonic()
        for d in fetch(s, ids[i:i + chunk]):
            found[d["key"].split("/")[-1]] = {
                "title": d.get("title"), "author_keys": d.get("author_key") or [],
                "author_names": d.get("author_name") or [],
                "edition_count": d.get("edition_count"),
                "first_publish_year": d.get("first_publish_year")}
    return found
