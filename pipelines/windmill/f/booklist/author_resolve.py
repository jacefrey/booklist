# Use each author's Open Library ID to propose works: search the author's
# works by title where the current work has the wrong author or there is
# none, and settle ISBN conflicts by keeping the candidates by the right
# author (the one with most editions wins). Proposals only.
import re
import time
import unicodedata
from difflib import SequenceMatcher

import requests

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)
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


def main(checks: list, conflicts: list, authors: list, ol_works: dict, min_interval_s: float = 1.0) -> list:
    out = []
    keys = {a["v"]["name_key"]: a["v"]["ids"] for a in authors}

    # 1. Wrong author or no work: search the author's own works by title.
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    last = 0.0
    for c in (x["v"] for x in checks):
        if c["status"] not in NEEDS_SEARCH or not c.get("author_ol") or not c.get("book_id"):
            continue
        wait = last + min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        last = time.monotonic()
        docs = []
        for attempt in range(3):
            try:
                r = s.get("https://openlibrary.org/search.json", timeout=60, params={
                    "q": f"{c['title']} author_key:{c['author_ol']}",
                    "fields": "key,title,edition_count", "limit": 5})
                if r.status_code == 200:
                    docs = r.json().get("docs", [])
                    break
            except requests.RequestException:
                pass
            time.sleep(5 * (attempt + 1))
        cands = [{"work": d["key"].split("/")[-1], "ol_title": d.get("title"),
                  "edition_count": d.get("edition_count")} for d in docs]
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
    return out
