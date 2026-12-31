# Award claims: what one source says about an award's history (a book reached a stage in a
# cycle), kept apart from our stage records and compared with them by the source's rank.
# Pure rules; pipelines/award_claims.py reads the sources and writes the results.
#
# A claim matched to one of our works is evidence on our stage record for that stage, if we
# have one. The comparison is made per (work, cycle) on the highest stage each side has:
#   agrees       the same top stage in the same cycle
#   other_stage  the same cycle, a different top stage
#   other_cycle  the source puts the work in a cycle where we don't, and we have it elsewhere
#   missing      the source lists one of our works that we don't record in this category
#   unlisted     we record the work in a cycle the source covers, and the source doesn't list it
# Claims that match none of our works are kept (they are the award's full history) and counted.
from f.booklist import award_reconcile as AR

LADDER = {"longlist": 1, "shortlist": 2, "winner": 3}


def match(claim, works, by_title, prefer=()):
    """(work_id, how) or (None, None): by title and author surname; a work in `prefer` (ours in
    this category) also matches by title alone, flagged, since bylines differ in form."""
    sur = AR.surname(claim.get("author"))
    cands = by_title.get(AR.norm_title(claim["title"]), [])
    hits = [w for w in cands if sur and AR.surname(works[w].get("author")) == sur]
    for w in hits:
        if w in prefer:
            return w, "title and author"
    if hits:
        return hits[0], "title and author"
    loose = [w for w in cands if w in prefer]
    if len(loose) == 1:
        return loose[0], "title (author differs)"
    return None, None


def top(stages):
    return max(stages, key=lambda s: LADDER.get(s, 0))


def compare(source, claims, ours, cycles):
    """claims: this source's claims in one category, each with work_id (or None).
    ours: {stage_key: {work_id, cycle, stage}} for the category. cycles: the cycles the source
    covers. Returns (evidence {stage_key: [ev]}, findings [dict], counts)."""
    counts, evidence, findings = {}, {}, []

    def tally(v, n=1):
        counts[v] = counts.get(v, 0) + n

    our_wc = {}
    for k, s in ours.items():
        our_wc.setdefault((s["work_id"], s["cycle"]), {})[s["stage"]] = k
    our_w = {}
    for (w, c) in our_wc:
        our_w.setdefault(w, set()).add(c)

    src_wc = {}
    for cl in claims:
        if not cl.get("work_id"):
            tally("not_ours")
            continue
        src_wc.setdefault((cl["work_id"], cl["cycle"]), []).append(cl)
        k = our_wc.get((cl["work_id"], cl["cycle"]), {}).get(cl["stage"])
        if k:
            evidence.setdefault(k, []).append({
                "claim": cl["key"], "stage": cl["stage"], "title": cl["title"], "author": cl.get("author"),
                "url": cl["url"], "response": cl["response"], "rank": cl["rank"], "matched_by": cl["matched_by"]})

    def finding(verdict, w, cycle, cls):
        return {"source": source, "category_id": None, "work_id": w, "verdict": verdict, "cycle": cycle,
                "claims": [{"stage": c["stage"], "title": c["title"], "author": c.get("author"), "url": c["url"],
                            "rank": c["rank"], "matched_by": c["matched_by"]} for c in cls],
                "ours": sorted(({"cycle": c, "stage": s} for c in sorted(our_w.get(w, ()))
                                for s in our_wc[(w, c)]), key=lambda x: (x["cycle"], LADDER.get(x["stage"], 0)))}

    for (w, c), cls in sorted(src_wc.items()):
        theirs = top({x["stage"] for x in cls})
        mine = our_wc.get((w, c))
        if mine:
            if top(mine) == theirs:
                tally("agrees")
            else:
                tally("other_stage")
                findings.append(finding("other_stage", w, c, cls))
        elif w in our_w:
            tally("other_cycle")
            findings.append(finding("other_cycle", w, c, cls))
        else:
            tally("missing")
            findings.append(finding("missing", w, c, cls))
    for (w, c) in sorted(our_wc):
        if c in cycles and (w, c) not in src_wc:
            tally("unlisted")
            findings.append(finding("unlisted", w, c, []))
    return evidence, findings, counts
