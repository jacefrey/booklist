# Use each author's Open Library ID to propose works: search the author's
# works by title where the current work has the wrong author or there is
# none, and settle ISBN conflicts by keeping the candidates by the right
# author (the one with most editions wins). Proposals only. The searches
# go through the API cache (endpoint ol:search, collection raw.openlibrary).
import re
import time
import unicodedata
from difflib import SequenceMatcher

import requests

from f.booklist.api_cache import Cache, norm_query

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)
URL = "https://openlibrary.org/search.json"
ENDPOINT = "ol:search"
NEEDS_SEARCH = ("author_mismatch", "no_ol_work", "ol_work_not_found")


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.split(r"[:;]", s)[0]
    s = re.sub(r"^(the|a|an) ", "", re.sub(r"[^a-z0-9 ]+", " ", s).strip())
    return re.sub(r"\s+", " ", s).strip()


def title_ok(a, b):
    a, b = norm(a), norm(b)
    return bool(a and b) and (a == b or SequenceMatcher(None, a, b).ratio() >= 0.85)


def name_key(name):
    # Same as author_master_decide.name_key (kept in step; scripts don't import each other).
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower()
    toks = re.sub(r"[^a-z0-9 ]+", " ", s.replace(".", ". ")).split()
    out, initials = [], ""
    for t in toks:
        if len(t) == 1:
            initials += t
        else:
            if initials:
                out.append(initials)
                initials = ""
            out.append(t)
    if initials:
        out.append(initials)
    return " ".join(out)


def proposal(c, status, proposed, candidates, note):
    return {"k": "author::" + c["book_id"], "v": {
        "type": "match_proposal", "method": "author", "book_id": c["book_id"],
        "work_id": c["work_id"], "title": c["title"], "author": c["author"],
        "author_ol": c.get("author_ol"), "current_ol": c.get("ol_work") or c.get("current_ol"),
        "status": status, "proposed_ol": proposed, "candidates": candidates,
        "note": note, "decision": None}}


def searches(checks):
    for c in (x["v"] for x in checks):
        if c["status"] in NEEDS_SEARCH and c.get("author_ol") and c.get("book_id"):
            q = f"{c['title']} author_key:{c['author_ol']}"
            yield c, q, norm_query(q)


def main(checks: list, conflicts: list, authors: list, ol_works: dict, cached: list = None,
         policy: str = None, plan_only: bool = False, max_age_days: int = None,
         min_interval_s: float = 1.0):
    cache = Cache(ENDPOINT, cached, policy, max_age_days)
    if plan_only:
        return sorted({cache.key(k) for _, _, k in searches(checks)})
    out = []
    keys = {a["v"]["name_key"]: a["v"]["ids"] for a in authors}

    # 1. Wrong author or no work: search the author's own works by title.
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    last = 0.0
    for c, q, key in searches(checks):
        d = cache.get(key)
        if d is None:
            wait = last + min_interval_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            params = {"q": q, "fields": "key,title,edition_count", "limit": 5}
            for attempt in range(3):
                try:
                    r = s.get(URL, timeout=60, params=params)
                    if r.status_code == 200:
                        d = cache.put(key, 200, {"docs": r.json().get("docs", [])}, url=URL, params=params)
                        break
                except requests.RequestException:
                    pass
                time.sleep(5 * (attempt + 1))
        docs = (d or {}).get("body", {}).get("docs", []) if d else []
        cands = [{"work": x["key"].split("/")[-1], "ol_title": x.get("title"),
                  "edition_count": x.get("edition_count")} for x in docs]
        good = [x for x in cands if title_ok(c["title"], x["ol_title"])]
        best = max(good, key=lambda x: x["edition_count"] or 0)["work"] if good else None
        if c["status"] == "author_mismatch":
            status = "replace" if best else "unresolve"
            note = "current work is by another author"
        else:
            status = "resolved" if best else "no_match"
            note = "no current work" if c["status"] == "no_ol_work" else "current work no longer in Open Library"
        out.append(proposal(c, status, best, cands, note))

    # 2. ISBN conflicts: keep the candidates by the right author.
    for c in conflicts:
        ids = keys.get(name_key(c["author"])) or {}
        mine = {ids.get("openlibrary"), *(ids.get("openlibrary_duplicates") or [])} - {None}
        cands = [{"work": w, "ol_title": (ol_works.get(w) or {}).get("title"),
                  "edition_count": (ol_works.get(w) or {}).get("edition_count"),
                  "by_author": bool(mine & set((ol_works.get(w) or {}).get("author_keys") or []))}
                 for w in c.get("cand") or []]
        ok = [x for x in cands if x["by_author"]]
        best = max(ok, key=lambda x: x["edition_count"] or 0)["work"] if ok else None
        status = ("confirmed" if best and best == c.get("current_ol") else
                  "replace" if best and c.get("current_ol") else
                  "resolved" if best else "no_match")
        out.append(proposal({**c, "author_ol": ids.get("openlibrary")}, status, best, cands,
                            "ISBN conflict settled by author" if best else "no ISBN candidate is by this author"))
    return {"proposals": out, "cache": cache.new, "stats": cache.stats()}
