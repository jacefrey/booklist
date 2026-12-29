# Master our authors to Open Library author IDs. Each of our author names
# (normalised) gets the Open Library author key found on most of its works;
# other keys on those works with the same name are Open Library duplicate
# author records. Then check every work against its author's key.
# No network: inputs are the works and the work -> authors map.
import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher


def ascii_lower(s):
    return unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()


def name_key(name):
    toks = re.sub(r"[^a-z0-9 ]+", " ", ascii_lower(name).replace(".", ". ")).split()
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


def similar(a, b):
    # "Morton, Brian" and "Brian Morton", "Kang Han" and "Han Kang" match.
    a, b = name_key(a), name_key(b)
    if not a or not b:
        return 0.0
    if a == b or sorted(a.split()) == sorted(b.split()):
        return 1.0
    # same surname and compatible first name/initials
    sa, sb = a.split(), b.split()
    if sa[-1] == sb[-1] and sa[0][0] == sb[0][0]:
        return 0.9
    return SequenceMatcher(None, a, b).ratio()


def best_ol(r):
    if r.get("status") in ("resolved", "replace") and r.get("proposed_ol"):
        return r["proposed_ol"]
    return r.get("current_ol")


def main(rows: list, ol_works: dict) -> dict:
    by_author = defaultdict(list)
    for r in rows:
        if r.get("author"):
            by_author[name_key(r["author"])].append(r)

    authors, links, checks = [], [], []
    for nk, works in sorted(by_author.items()):
        display = Counter(w["author"] for w in works).most_common(1)[0][0]
        votes, names, pos, eds = Counter(), {}, {}, Counter()
        checked = 0
        for w in works:
            ol = ol_works.get(best_ol(w) or "")
            if not ol:
                continue
            checked += 1
            for i, (k, n) in enumerate(zip(ol["author_keys"], ol["author_names"])):
                votes[k] += 1
                names[k] = n
                pos[k] = min(pos.get(k, 9), i)
                eds[k] += ol.get("edition_count") or 0
        if votes:
            # Most works; then a name like ours; then more editions (the main
            # record of a duplicated author usually has most); then first listed.
            master = max(votes, key=lambda k: (votes[k], similar(display, names[k]) >= 0.85, eds[k], -pos[k]))
            dups = sorted(k for k in votes if k != master and similar(names[k], names[master]) >= 0.85
                          or k != master and similar(names[k], display) >= 0.85 and pos[k] == 0)
        else:
            master, dups = None, []
        authors.append({"name_key": nk, "v": {
            "type": "author", "name": display, "name_key": nk,
            "name_variants": sorted({w["author"] for w in works}),
            "ids": {"openlibrary": master, "openlibrary_duplicates": dups},
            "openlibrary_names": {k: names[k] for k in [master, *dups] if k},
            "n_works": len(works), "n_works_checked": checked,
            "agreement": round(votes[master] / checked, 2) if master else None,
            "method": "majority of Open Library author keys on its works"}})
        for w in works:
            links.append({"work_id": w["work_id"], "name_key": nk})
            ol_id = best_ol(w)
            ol = ol_works.get(ol_id or "")
            if not ol_id:
                status = "no_ol_work"
            elif not ol:
                status = "ol_work_not_found"
            elif master in ol["author_keys"]:
                status = "agrees"
            elif set(dups) & set(ol["author_keys"]):
                status = "agrees_via_duplicate_author"
            else:
                status = "author_mismatch"
            checks.append({"k": "author::" + w["work_id"], "v": {
                "type": "author_check", "work_id": w["work_id"], "book_id": w.get("book_id"),
                "title": w["title"],
                "author": w["author"], "ol_work": ol_id, "ol_work_title": (ol or {}).get("title"),
                "ol_work_authors": (ol or {}).get("author_names"), "author_ol": master,
                "proposal_status": w.get("status"), "status": status}})
    # Open Library duplicate author records, to propose merging.
    corrections = [{"k": "duplicate_authors::" + "+".join(sorted([a["v"]["ids"]["openlibrary"], *a["v"]["ids"]["openlibrary_duplicates"]])),
                    "v": {"type": "ol_correction", "status": "proposed", "kind": "duplicate_authors",
                          "authors": sorted([a["v"]["ids"]["openlibrary"], *a["v"]["ids"]["openlibrary_duplicates"]]),
                          "names": a["v"]["openlibrary_names"], "keep": a["v"]["ids"]["openlibrary"],
                          "evidence": f"works of {a['v']['name']} are split across these author records"}}
                   for a in authors if a["v"]["ids"]["openlibrary_duplicates"]]
    # Several of our author names on one Open Library author: a typo or
    # name form on our side, or a wrong match (another person, a translator).
    shared = defaultdict(list)
    for a in authors:
        if a["v"]["ids"]["openlibrary"]:
            shared[a["v"]["ids"]["openlibrary"]].append(a["v"]["name"])
    for key, names in shared.items():
        if len(names) > 1:
            checks.append({"k": "shared_ol_author::" + key, "v": {
                "type": "author_check", "status": "names_share_ol_author", "author_ol": key,
                "names": sorted(names),
                "evidence": "a spelling or name form to merge on our side, or a wrong match"}})
    return {"authors": authors, "links": links, "checks": checks, "corrections": corrections}
