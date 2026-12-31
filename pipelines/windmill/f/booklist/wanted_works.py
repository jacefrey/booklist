# Wanted works: books the award sources list that aren't among our works yet, one entry per
# book across all sources and awards. Pure rules; pipelines/wanted_works.py reads the claims
# (vault.award_claims) and writes ops.wanted_works.
#
# A book's claims are grouped by normalised title and author's surname across sources; the entry
# is keyed by the source's own book ID (the best-ranked source's, e.g. wanted_work:booker_book:
# offshore), or by a hash of title and surname where no source gives one. Every stage counts,
# longlists included.
#
# status   wanted        no work of ours matches any claim for the book
#          established   a claim for the book now matches one of our works (work_id)
#          out_of_scope  the owner decided it doesn't belong (kept on every rebuild)
# Fields other steps own (candidate: an Open Library match proposed for review) are kept.
import hashlib

from f.booklist import award_reconcile as AR

LADDER = {"longlist": 1, "shortlist": 2, "winner": 3}
KEEP = ("candidate", "decision", "first_seen")


def book_key(title, author):
    base = f"{AR.norm_title(title)}|{AR.surname(author)}"
    return "wanted_work:" + hashlib.sha1(base.encode()).hexdigest()[:16]


RANK = {"official": 1, "press": 2, "wikipedia": 3, "other": 4}


def build(claims, have, now):
    """claims: every award claim. have: {key: existing entry}. Returns {key: entry}."""
    groups = {}
    for c in claims:
        groups.setdefault(book_key(c["title"], c.get("author")), []).append(c)
    out = {}
    for hk, cs in groups.items():
        ids = sorted({(RANK.get(c.get("rank"), 9), c["book_id"]) for c in cs if c.get("book_id")})
        k = f"wanted_work:{ids[0][1]}" if ids else hk
        wanted = [c for c in cs if not c.get("work_id")]
        matched = sorted({c["work_id"] for c in cs if c.get("work_id")})
        old = have.get(k)
        if not wanted and not old:
            continue  # always ours: never wanted
        top = max(cs, key=lambda c: (LADDER.get(c["stage"], 0), c["cycle"]))
        e = {"type": "wanted_work", "title": top["title"], "author": top.get("author"),
             "top_stage": top["stage"],
             "reasons": sorted(({"award_id": c["award_id"], "category_id": c["category_id"], "cycle": c["cycle"],
                                 "stage": c["stage"], "source": c["source"], "item": c.get("item"),
                                 "claim": c["key"]} for c in cs),
                               key=lambda r: (r["category_id"], r["cycle"], LADDER.get(r["stage"], 0))),
             "n_awards": len({c["category_id"] for c in cs}), "book_ids": [i for _, i in ids],
             "work_id": matched[0] if matched else None, "updated_at": now}
        if old and old.get("status") == "out_of_scope":
            e["status"] = "out_of_scope"
        elif matched:
            e["status"] = "established"
            if len(matched) > 1:
                e["problem"] = f"claims match {len(matched)} works: {', '.join(matched)}"
        else:
            e["status"] = "wanted"
        for f in KEEP:
            if old and old.get(f) is not None:
                e[f] = old[f]
        e.setdefault("first_seen", now)
        out[k] = e
    for k, old in have.items():  # its claims are gone (a source reread): kept only if decided
        if k not in out and old.get("status") == "out_of_scope":
            out[k] = old
    return out
