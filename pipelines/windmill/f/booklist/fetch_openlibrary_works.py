# Fetch Open Library work records one after another, at most one request per
# min_interval_s. 200s and 404s are returned for storing; any other answer
# is listed under "failed" and not stored, so an earlier good copy stays.
import time

import requests

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)


def main(work_ids: list, min_interval_s: float = 1.0) -> dict:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    fetched, failed = [], []
    last = 0.0
    for work_id in work_ids:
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
            failed.extend({"work_id": w, "error": "not tried (429)"}
                          for w in work_ids[work_ids.index(work_id):])
            break
        if r.status_code not in (200, 404):
            failed.append({"work_id": work_id, "error": f"HTTP {r.status_code}"})
            continue
        try:
            body = r.json()
        except ValueError:
            body = None
        fetched.append({"work_id": work_id, "url": url,
                        "status": r.status_code, "body": body})
    return {"fetched": fetched,
            "work_ids": [d["work_id"] for d in fetched],
            "failed": failed}
