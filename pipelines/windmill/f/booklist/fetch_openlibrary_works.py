# Fetch Open Library work records, at most one request per min_interval_s,
# through the API cache (endpoint ol:work, collection raw.openlibrary). 200s
# and 404s are cached; any other answer is listed under "failed" and not
# stored, so an earlier good copy stays.
import time

import requests

from f.booklist.api_cache import Cache

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)
ENDPOINT = "ol:work"


def main(work_ids: list, cached: list = None, policy: str = None, plan_only: bool = False,
         max_age_days: int = None, min_interval_s: float = 1.0):
    c = Cache(ENDPOINT, cached, policy, max_age_days)
    if plan_only:
        return [c.key(w) for w in work_ids]
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    ok, failed, last = [], [], 0.0
    for n, work_id in enumerate(work_ids):
        if c.get(work_id):
            ok.append(work_id)
            continue
        wait = last + min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        last = time.monotonic()
        url = f"https://openlibrary.org/works/{work_id}.json"
        try:
            r = session.get(url, timeout=30)
        except requests.RequestException as e:
            failed.append({"work_id": work_id, "error": type(e).__name__})
            continue
        if r.status_code == 429:
            # Asked to slow down: stop here; the rest stay due for next time.
            failed.extend({"work_id": w, "error": "not tried (429)"} for w in work_ids[n:])
            break
        if r.status_code not in (200, 404):
            failed.append({"work_id": work_id, "error": f"HTTP {r.status_code}"})
            continue
        try:
            body = r.json()
        except ValueError:
            body = None
        c.put(work_id, r.status_code, body, url=url)
        ok.append(work_id)
    return {"cache": c.new, "work_ids": ok, "failed": failed, "stats": c.stats()}
