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
#          accepted      the owner accepted its Open Library candidate (a decision); the work is
#                        being established
#          established   a claim for the book now matches one of our works (work_id)
#          out_of_scope  the owner decided it doesn't belong (kept on every rebuild)
# Fields other steps own (candidate: an Open Library match proposed for review) are kept.
import hashlib

from f.booklist import award_reconcile as AR

LADDER = {"longlist": 1, "shortlist": 2, "winner": 3}
KEEP = ("candidate", "decision", "first_seen", "new_work")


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
        elif not matched and old and old.get("status") == "accepted":
            e["status"] = "accepted"  # the owner took the candidate; the work isn't built yet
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


# ---------------------------------------------------------------- Open Library candidates
#
# For a wanted book, Open Library search results (title and author name; title alone if that
# finds nothing) are judged:
#   title   the same normalised title, or a close spelling (0.9 similar); in a title search, a
#           result by the author whose own title differs matched an edition's title (weak)
#   author  the author's surname among the result's authors
#   year    first published no later than a year after the book's first cycle
# A result already linked to one of our works means the book is ours under another record:
# the claim missed it (another title or byline), which is the better answer.
# verdict  ours       a matching result is one of our works (work_id)
#          strong     one result fits title and author (the most editions, if Open Library has
#                     duplicates of the work, the rest kept as alternatives)
#          weak       results fit only partly (title without author, or the year doesn't fit)
#          none       nothing fits
from difflib import SequenceMatcher  # noqa: E402


def judge(entry, docs, by_ol, title_search=False):
    """title_search: the docs answered a title search, so one whose own title differs was found by
    an edition's title (Open Library's work title can be another edition's, even another
    language's): kept as weak, for review."""
    t = AR.norm_title(entry["title"])
    sur = AR.surname(entry.get("author"))
    first = min(r["cycle"] for r in entry["reasons"])
    rows = []
    for d in docs or []:
        dt = AR.norm_title(d.get("title"))
        title = "same" if dt == t else "close" if SequenceMatcher(None, dt, t).ratio() >= 0.9 else None
        author = bool(sur) and sur in {AR.surname(a) for a in d.get("author_name") or []}
        fy = d.get("first_publish_year")
        fits = fy is None or not first.isdigit() or fy <= int(first) + 1
        if not title and not (title_search and author):
            continue
        ol = (d.get("key") or "").rsplit("/", 1)[-1]
        rows.append({"work": f"openlibrary:{ol}", "title": d.get("title"), "authors": d.get("author_name") or [],
                     "author_keys": d.get("author_key") or [],
                     "first_publish_year": fy, "edition_count": d.get("edition_count") or 0,
                     "title_match": title or "an edition's", "author_match": author, "year_fits": fits,
                     "ours": by_ol.get(ol)})
    good = [r for r in rows if r["author_match"]]
    ours = [r for r in good if r["ours"] and r["title_match"] != "an edition's"]
    if ours:
        return {"verdict": "ours", "work_id": ours[0]["ours"], "best": ours[0], "alternatives": rows[:8]}
    strong = sorted((r for r in good if r["year_fits"] and r["title_match"] == "same"),
                    key=lambda r: -r["edition_count"])
    if strong:
        # Open Library often has the same book as several work records: the one with the most
        # editions is proposed, the others counted (merges for Open Library)
        return {"verdict": "strong", "best": strong[0], "duplicates": len(strong) - 1,
                "alternatives": [r for r in rows if r is not strong[0]][:8]}
    if rows:
        best = sorted(rows, key=lambda r: (not r["author_match"], not r["year_fits"], -r["edition_count"]))[0]
        return {"verdict": "weak", "best": best, "alternatives": [r for r in rows if r is not best][:8]}
    return {"verdict": "none", "best": None, "alternatives": []}


# ---------------------------------------------------------------- establishing a work
#
# An accepted entry becomes a work hub (core.works) like the Master v2 ones, seeded from the
# accepted Open Library work and the award claims. Its author is ours if one of our authors has
# the Open Library author key, else a new author hub (core.authors) with an Open Library link
# (core.author_ids), which the author sourcing run then crosswalks. form_class comes from the
# scope of the categories listing it (the registry's forms), when they agree on exactly one form;
# else it is left unset for the work's own sources (form_of). The work's sources can overrule it.


def form_of(e, forms_by_category):
    """The one form every category listing the book admits, else None."""
    sets = [set(forms_by_category.get(r["category_id"]) or []) for r in e["reasons"]]
    common = set.intersection(*sets) if sets else set()
    return next(iter(common)) if len(common) == 1 else None


def new_work(key, e, author_id, author_name, now, form=None):
    """A work hub from the accepted Open Library candidate, or, accepted with none (the book is not
    in Open Library), from the award claims alone: no Open Library id, no publication year."""
    best = (e.get("candidate") or {}).get("best") or {}
    ol = best["work"].split(":", 1)[1] if best.get("work") else None
    return {"type": "work", "title": e["title"], "author": author_name, "author_id": author_id,
            "first_pub_year": best.get("first_publish_year"), "form_class": form, "in_scope": True,
            "ids": {"openlibrary": ol, "booklist_v2": None, "wikidata": None},
            "openlibrary": ({"title": best.get("title"), "authors": [f"/authors/{k}" for k in best.get("author_keys") or []]}
                            if ol else None),
            "match": {"status": "verified", "confidence": "high",
                      "reason": "owner accepted the Open Library candidate" if ol else
                      "owner accepted the book from its award listing (not in Open Library)",
                      "form_basis": "award scope" if form else None, "year_flag": None},
            "form_class_basis": "award_scope" if form else None,
            "seed": {"source": "award_claims", "wanted": key, "book_ids": e.get("book_ids", []),
                     "claims": [r["claim"] for r in e["reasons"]], "ol_title": best.get("title"),
                     "ol_authors": ", ".join(best.get("authors") or []), "ol_editions": best.get("edition_count"),
                     "ol_first_pub": best.get("first_publish_year"), "decision": e.get("decision")},
            "checked_at": now}


def new_author(name, ol_key, name_key):
    return {"type": "author", "name": name, "name_key": name_key, "name_variants": [name],
            "ids": {"openlibrary": ol_key, "openlibrary_duplicates": []},
            "openlibrary_names": {ol_key: name} if ol_key else {},
            "method": "Open Library author of an award-listed work" if ol_key else "author of an award-listed work", "n_works": 1, "n_works_checked": 1,
            "agreement": 1, "seed": {"source": "award_claims"}}
