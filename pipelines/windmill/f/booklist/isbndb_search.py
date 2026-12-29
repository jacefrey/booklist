# Search ISBNdb for each work by title and author, at most one request per
# min_interval_s (Basic plan: 60 a minute). Keeps only editions whose author
# and title match the work; the matching is loose on purpose (subtitles,
# "A Novel", articles), and the decide step weighs what's left. Answers go
# through the API cache (endpoint isbndb:books, collection raw.isbndb), with
# each book cut to CACHE_FIELDS to save space; a re-run filters them again.
import re
import time
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import quote

import requests

from f.booklist.api_cache import Cache, norm_query

API = "https://api2.isbndb.com"
ENDPOINT = "isbndb:books"
CACHE_FIELDS = ("title", "title_long", "authors", "isbn", "isbn13", "isbn10", "language",
                "date_published", "binding", "publisher", "edition", "pages", "other_isbns")
KEEP = ("isbn13", "title", "authors", "language", "date_published", "binding", "publisher")


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    s = re.split(r"[:;]", s)[0]
    s = re.sub(r"\b(a novel|novel|stories|and other stories)\b", " ", s)
    s = re.sub(r"^(the|a|an) ", "", re.sub(r"[^a-z0-9 ]+", " ", s).strip())
    return re.sub(r"\s+", " ", s).strip()


def title_ok(ours, theirs):
    a, b = norm(ours), norm(theirs)
    return bool(a and b) and (a == b or a in b or b in a or SequenceMatcher(None, a, b).ratio() >= 0.8)


def surname(author):
    parts = re.sub(r"[^\w\s'-]", " ", str(author or "")).split()
    return parts[-1].lower() if parts else ""


def query_for(it):
    return f"{it['title']} {it.get('author') or ''}".strip()[:150]


def main(isbndb_key: str, items: list, cached: list = None, policy: str = None,
         plan_only: bool = False, max_age_days: int = None,
         min_interval_s: float = 1.05, max_editions: int = 40):
    c = Cache(ENDPOINT, cached, policy, max_age_days)
    if plan_only:
        return [c.key(norm_query(query_for(it))) for it in items]
    s = requests.Session()
    s.headers["Authorization"] = isbndb_key
    out, last = [], 0.0
    for it in items:
        query = query_for(it)
        d = c.get(norm_query(query))
        if d is None:
            wait = last + min_interval_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            url = f"{API}/books/{quote(query)}"
            r = s.get(url, params={"pageSize": 100}, timeout=30)
            if r.status_code == 429:
                # Quota reached: stop; the rest stay due for next time.
                break
            if r.status_code not in (200, 404):
                out.append({**it, "query": query, "status": r.status_code, "hits": 0, "editions": []})
                continue
            body = None
            if r.status_code == 200:
                j = r.json()
                body = {"total": j.get("total"),
                        "books": [{k: b[k] for k in CACHE_FIELDS if b.get(k) is not None}
                                  for b in j.get("books", [])]}
            d = c.put(norm_query(query), r.status_code, body, url=url, params={"pageSize": 100})
        books = (d.get("body") or {}).get("books", []) if d["status"] == 200 else []
        sn = surname(it.get("author"))
        eds = [{k: b.get(k) for k in KEEP if b.get(k) is not None}
               for b in books
               if b.get("isbn13")
               and (not sn or sn in " ".join(b.get("authors") or []).lower())
               and title_ok(it["title"], b.get("title"))]
        out.append({**it, "query": query, "status": d["status"],
                    "hits": len(books), "editions": eds[:max_editions]})
    return {"searches": out, "cache": c.new, "stats": c.stats()}
