# Fetch Open Library author records (/authors/{key}.json), at most one
# request per min_interval_s, through the API cache (endpoint ol:author,
# collection raw.openlibrary). Their remote_ids link authors to Wikidata,
# VIAF, ISNI, LC and others.
import time

import requests

from f.booklist.api_cache import Cache

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)
ENDPOINT = "ol:author"


def main(keys: list, cached: list = None, policy: str = None, plan_only: bool = False,
         max_age_days: int = None, min_interval_s: float = 1.0):
    keys = sorted({k for k in keys if k})
    c = Cache(ENDPOINT, cached, policy, max_age_days)
    if plan_only:
        return [c.key(k) for k in keys]
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    authors, failed, last = {}, [], 0.0
    for n, k in enumerate(keys):
        d = c.get(k)
        if d is None:
            wait = last + min_interval_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            url = f"https://openlibrary.org/authors/{k}.json"
            try:
                r = s.get(url, timeout=30)
            except requests.RequestException as e:
                failed.append({"key": k, "error": type(e).__name__})
                continue
            if r.status_code == 429:
                failed.extend({"key": x, "error": "not tried (429)"} for x in keys[n:])
                break
            if r.status_code not in (200, 404):
                failed.append({"key": k, "error": f"HTTP {r.status_code}"})
                continue
            try:
                body = r.json() if r.status_code == 200 else None
            except ValueError:
                body = None
            d = c.put(k, r.status_code, body, url=url)
        if d["status"] == 200:
            # Only what the crosswalk uses: step results are capped at 2 MB.
            b = d["body"] or {}
            authors[k] = {"name": b.get("name"), "type": b.get("type"), "remote_ids": b.get("remote_ids")}
    return {"authors": authors, "cache": c.new, "failed": failed, "stats": c.stats()}
