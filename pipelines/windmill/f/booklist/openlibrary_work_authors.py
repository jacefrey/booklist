# Look up the authors (keys and names), title and edition count of many Open
# Library works, 100 per search request.
import time

import requests

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)
FIELDS = "key,title,author_key,author_name,edition_count,first_publish_year"


def main(work_ids: list, chunk: int = 100, min_interval_s: float = 1.0) -> dict:
    ids = sorted({w for w in work_ids if w})
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    found, last = {}, 0.0
    for i in range(0, len(ids), chunk):
        part = ids[i:i + chunk]
        wait = last + min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        last = time.monotonic()
        q = "key:(" + " OR ".join(f"/works/{w}" for w in part) + ")"
        for attempt in range(3):
            try:
                r = s.get("https://openlibrary.org/search.json", timeout=60,
                          params={"q": q, "fields": FIELDS, "limit": chunk})
                if r.status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(5 * (attempt + 1))
        else:
            continue
        for d in r.json().get("docs", []):
            found[d["key"].split("/")[-1]] = {
                "title": d.get("title"), "author_keys": d.get("author_key") or [],
                "author_names": d.get("author_name") or [],
                "edition_count": d.get("edition_count"),
                "first_publish_year": d.get("first_publish_year")}
    return found
