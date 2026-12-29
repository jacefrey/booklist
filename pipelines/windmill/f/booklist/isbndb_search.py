# Search ISBNdb for each work by title and author, at most one request per
# min_interval_s (Basic plan: 60 a minute). Keeps only editions whose author
# and title match the work; the matching is loose on purpose (subtitles,
# "A Novel", articles), and the decide step weighs what's left.
import re
import time
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import quote

import requests

API = "https://api2.isbndb.com"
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


def main(isbndb_key: str, items: list, min_interval_s: float = 1.05, max_editions: int = 40) -> list:
    s = requests.Session()
    s.headers["Authorization"] = isbndb_key
    out, last = [], 0.0
    for n, it in enumerate(items):
        wait = last + min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        last = time.monotonic()
        query = f"{it['title']} {it.get('author') or ''}".strip()[:150]
        r = s.get(f"{API}/books/{quote(query)}", params={"pageSize": 100}, timeout=30)
        if r.status_code == 429:
            # Quota reached: stop; the rest stay due for next time.
            break
        if r.status_code not in (200, 404):
            out.append({**it, "query": query, "status": r.status_code, "hits": 0, "editions": []})
            continue
        books = r.json().get("books", []) if r.status_code == 200 else []
        sn = surname(it.get("author"))
        eds = [{k: b.get(k) for k in KEEP if b.get(k) is not None}
               for b in books
               if b.get("isbn13")
               and (not sn or sn in " ".join(b.get("authors") or []).lower())
               and title_ok(it["title"], b.get("title"))]
        out.append({**it, "query": query, "status": r.status_code,
                    "hits": len(books), "editions": eds[:max_editions]})
    return out
