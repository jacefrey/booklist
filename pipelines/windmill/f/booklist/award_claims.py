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
import re
from difflib import SequenceMatcher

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
    # a spelling variant of a title we have in the category, by the same author
    t = AR.norm_title(claim["title"])
    close = [w for w in prefer if sur and AR.surname(works.get(w, {}).get("author")) == sur
             and SequenceMatcher(None, t, AR.norm_title(works[w].get("title"))).ratio() >= 0.9]
    if len(close) == 1:
        return close[0], "close title and author"
    # one title cut short of the other (ours "Enemies" for "Enemies, A Love Story", "Stories of" for
    # "The Stories of John Cheever"), or a looser spelling variant: same author, ours in the
    # category, and only one such work. Flagged by how, for review.
    part = [w for w in prefer if sur and AR.surname(works.get(w, {}).get("author")) == sur
            and partial(t, AR.norm_title(works[w].get("title")))]
    if len(part) == 1:
        return part[0], "partial title and author"
    return None, None


ARTICLES = {"the", "a", "an"}


def partial(a, b):
    """One title's words appear in order, together, in the other (articles aside), or the two
    are near spellings (ratio >= 0.8)."""
    ta = [x for x in re.findall(r"\w+", a or "") if x not in ARTICLES]
    tb = [x for x in re.findall(r"\w+", b or "") if x not in ARTICLES]
    if not ta or not tb:
        return False
    short, long_ = sorted((ta, tb), key=len)
    if any(long_[i:i + len(short)] == short for i in range(len(long_) - len(short) + 1)):
        return True
    return SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio() >= 0.8


def corrections(findings):
    """The stage-record changes that make ours agree with the source, per finding:
    [(finding, kind, {cycle, work_id, stage, claim})]. other_stage and missing add the source's
    top stage (other_cycle in the source's cycle); unlisted removes ours from a cycle the source
    covers without listing the work (an other_cycle's wrong cycle shows up as unlisted too)."""
    out = []
    for f in findings:
        tops = [c for c in f["claims"] if c["stage"] == top({x["stage"] for x in f["claims"]})] if f["claims"] else []
        if f["verdict"] in ("other_stage", "missing", "other_cycle"):
            out.append((f, "award_stage_add", {"cycle": f["cycle"], "work_id": f["work_id"],
                                               "stage": tops[0]["stage"], "claim": tops[0].get("key")}))
        if f["verdict"] == "other_stage":
            # ours went higher than the source's top stage (a finalist recorded as winner): remove it
            src_top = LADDER.get(tops[0]["stage"], 0) if tops else 0
            for o in f["ours"]:
                if o["cycle"] == f["cycle"] and LADDER.get(o["stage"], 0) > src_top:
                    out.append((f, "award_stage_remove", {"cycle": o["cycle"], "work_id": f["work_id"],
                                                          "stage": o["stage"], "claim": None}))
        if f["verdict"] == "unlisted":
            for o in f["ours"]:
                if o["cycle"] != f["cycle"]:
                    continue
                out.append((f, "award_stage_remove", {"cycle": o["cycle"], "work_id": f["work_id"],
                                                      "stage": o["stage"], "claim": None}))
    return out


def top(stages):
    return max(stages, key=lambda s: LADDER.get(s, 0))


def compare(source, claims, ours, cycles, stages=None):
    """claims: this source's claims in one category, each with work_id (or None).
    ours: {stage_key: {work_id, cycle, stage}} for the category. cycles: the cycles the source
    covers; stages: the stages it lists (None: all). A source that lists only winners says
    nothing about our shortlists: only our records of its stages can be unlisted.
    Returns (evidence {stage_key: [ev]}, findings [dict], counts)."""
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
                "claims": [{"key": c["key"], "stage": c["stage"], "title": c["title"], "author": c.get("author"), "url": c["url"],
                            "rank": c["rank"], "matched_by": c["matched_by"]} for c in cls],
                "ours": sorted(({"cycle": c, "stage": s} for c in sorted(our_w.get(w, ()))
                                for s in our_wc[(w, c)]), key=lambda x: (x["cycle"], LADDER.get(x["stage"], 0)))}

    for (w, c), cls in sorted(src_wc.items()):
        theirs = top({x["stage"] for x in cls})
        mine = our_wc.get((w, c))
        if mine:
            if top(mine) == theirs or (LADDER.get(top(mine), 0) > LADDER.get(theirs, 0)
                                       and all(x.get("before_result") for x in cls)):
                # a list published before the result (a shortlist announcement) agrees with a win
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
            if stages is not None and not set(our_wc[(w, c)]) & set(stages):
                continue
            tally("unlisted")
            f = finding("unlisted", w, c, [])
            if stages is not None:
                f["ours"] = [o for o in f["ours"] if o["stage"] in stages or o["cycle"] != c]
            findings.append(f)
    return evidence, findings, counts
