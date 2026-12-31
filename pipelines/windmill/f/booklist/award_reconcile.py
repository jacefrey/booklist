"""Award reconcile rules: Wikidata IDs for awards and categories, and our stage records checked
against what Wikidata says each category's works won or were nominated for.

Pure functions: no database or network access. pipelines/award_reconcile.py fetches (cached in the
vault as wdq: responses) and writes.

IDs. An award's ID: the one award-like item (its type's label says award or prize) whose English
label or alias is one of the award's names. A category's ID: the one award-like item named
"<award> for <category>" (any of the award's names), or one of the Master v2 list names feeding
that category. A category with no such item takes its award's ID only when it is the award's only
category here and the award's item is not a group of awards. Two candidates: none taken, listed.
A `wikidata:` pin in awards.yaml outranks all of this.

Checks. Wikidata statements on a category item: P166 award received (a win) and P1411 nominated
for, each with its P585 point in time (the cycle) and, when made on a person, P1686 for work.
A statement's work is matched to ours by Open Library work ID (the item's, or the work it is an
edition of), then by the work's Wikidata ID, then by title and the author's surname. A statement
on a person with no work is matched to our work by that author in the same category and cycle.

Each Wikidata statement then gets a verdict against our stage records of that category:
  confirmed      same work, same cycle, matching stage (a nomination matches any stage)
  other_cycle    same work and stage, but our cycle differs
  other_stage    same work and cycle, but our stage differs (e.g. we say shortlist, Wikidata won)
  missing        a work we have, with no stage record in this category
  not_ours       a work not in our master (counted, not listed)
  no_cycle       Wikidata gives no year (matched on work alone)
and each of our winners with no Wikidata win in that category is "unconfirmed" when the category
has Wikidata wins at all.
"""
import re
import unicodedata

AWARDISH = re.compile(r"award|prize|medal", re.I)
ARTICLES = re.compile(r"^(the|a|an)\s+")


def norm_title(t):
    t = re.sub(r"['\u2018\u2019\u02bc`]", "", t or "")  # apostrophes join: "Emperor’s" = "Emperor's"
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    t = re.split(r"[:;(]", t)[0].replace("&", " and ")
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return ARTICLES.sub("", re.sub(r"\s+", " ", t).strip())


def surname(name):
    name = name or ""
    if "," in name:  # "Bainbridge, Beryl": the surname comes first
        name = name.split(",")[0]
    parts = re.sub(r"[^a-z ]+", " ", unicodedata.normalize("NFKD", name).encode("ascii", "ignore")
                   .decode().lower()).split()
    parts = [p for p in parts if p not in ("jr", "sr", "ii", "iii")]
    return parts[-1] if parts else ""


def search_names(reg):
    """{award_key: [names]}, {(award_key, cat_key): [names]} to look up."""
    aw, ca = {}, {}
    for ak, a in reg["awards"].items():
        anames = [a["name"]] + [n["name"] for n in a.get("names", [])] + a.get("search", [])
        aw[ak] = sorted(set(anames))
        for ck, c in a["categories"].items():
            cnames = [c["name"]] + [n["name"] for n in c.get("names", [])]
            ns = {f"{an} for {cn}" for an in anames for cn in cnames}
            ns |= set(c.get("search", []))
            if c.get("default"):
                ns |= {l.strip() for l in a.get("lists", [])}
            ca[(ak, ck)] = sorted(ns)
    return aw, ca


def pick_ids(reg, rows):
    """rows: [{name, item, label, types}] from the label query. Returns
    ({award_key: {qid, how}}, {(award_key, cat_key): {qid, how}}, [problems])."""
    hits = {}
    for r in rows:
        if any(AWARDISH.search(t) for t in (r.get("types") or "").split("|")):
            hits.setdefault(r["name"], set()).add(r["item"])
    groupish = {r["item"] for r in rows if "group of awards" in (r.get("types") or "")}
    aw_names, ca_names = search_names(reg)
    awards, cats, problems = {}, {}, []

    def one(names):
        found = set().union(*[hits.get(n, set()) for n in names]) if names else set()
        return found

    for ak, a in reg["awards"].items():
        if a.get("wikidata"):
            awards[ak] = {"qid": a["wikidata"], "how": "pinned in awards.yaml"}
            continue
        found = one(aw_names[ak])
        if len(found) == 1:
            awards[ak] = {"qid": found.pop(), "how": "award name"}
        elif len(found) > 1:
            problems.append(f"{a['name']}: several Wikidata items ({', '.join(sorted(found))}); none taken")
    for (ak, ck), names in ca_names.items():
        a, c = reg["awards"][ak], reg["awards"][ak]["categories"][ck]
        if c.get("wikidata"):
            cats[(ak, ck)] = {"qid": c["wikidata"], "how": "pinned in awards.yaml"}
            continue
        found = one(names)
        if len(found) == 1:
            cats[(ak, ck)] = {"qid": found.pop(), "how": "category name"}
        elif len(found) > 1:
            problems.append(f"{a['name']} / {c['name']}: several Wikidata items ({', '.join(sorted(found))}); "
                            "none taken")
        elif len(a["categories"]) == 1 and ak in awards and awards[ak]["qid"] not in groupish:
            cats[(ak, ck)] = {"qid": awards[ak]["qid"], "how": "the award's own item (its only category here)"}
        else:
            problems.append(f"{a['name']} / {c['name']}: no Wikidata item found")
    return awards, cats, problems


def statements(rows):
    """Group statement-query rows by statement: [{st, kind, year, subject, human, work, work_label, ols,
    authors}]."""
    out = {}
    for r in rows:
        s = out.setdefault(r["st"], {"st": r["st"], "kind": r["kind"], "year": None, "subject": r["x"],
                                     "subject_label": r.get("xLabel"), "human": bool(r.get("human")),
                                     "work": r.get("work"), "work_label": r.get("workLabel"), "ols": set(),
                                     "authors": set()})
        if r.get("year"):
            s["year"] = str(int(float(r["year"])))
        for k in ("ol", "pol"):
            if r.get(k):
                s["ols"].add(r[k])
        if r.get("authorLabel"):
            s["authors"].add(r["authorLabel"])
    for s in out.values():
        if s["human"] and s["subject_label"]:
            s["authors"].add(s["subject_label"])
        if s["human"] and s["work"] == s["subject"]:
            s["work"], s["work_label"] = None, None
    return list(out.values())


def qid(uri):
    return uri.rsplit("/", 1)[-1] if uri else None


def match_work(s, works, by_ol, by_qid, by_title, prefer=()):
    """(work_id, how) or (None, None). Every way is tried; a work in `prefer` (ours in this
    category) wins over one found an earlier way, since the master can hold a book twice."""
    cands = []
    for o in sorted(s["ols"]):
        if o in by_ol:
            cands.append((by_ol[o], "Open Library ID"))
    if s["work"] and qid(s["work"]) in by_qid:
        cands.append((by_qid[qid(s["work"])], "Wikidata ID"))
    if s["work_label"]:
        sur = {surname(a) for a in s["authors"]}
        for wid in by_title.get(norm_title(s["work_label"]), []):
            if not sur or surname(works[wid]["author"]) in sur:
                cands.append((wid, "title and author"))
    for wid, how in cands:
        if wid in prefer:
            return wid, how
    return cands[0] if cands else (None, None)


def check(cat_id, stmts, ours, works, by_ol, by_qid, by_title):
    """stmts: statements on this category's item. ours: our stage records in this category.
    Returns (evidence {stage_key: [ev]}, findings [dict], counts)."""
    by_work = {}
    for k, s in ours.items():
        by_work.setdefault(s["work_id"], []).append((k, s))
    evidence, findings, counts = {}, [], {}

    def tally(v):
        counts[v] = counts.get(v, 0) + 1

    wd_wins, seen = set(), set()
    for s in stmts:
        wid, how = match_work(s, works, by_ol, by_qid, by_title, by_work)
        if not wid and s["human"] and not s["work"] and s["year"]:
            sur = {surname(a) for a in s["authors"]}
            cands = {st["work_id"] for st in ours.values()
                     if st["cycle"] == s["year"] and surname(works.get(st["work_id"], {}).get("author")) in sur}
            if len(cands) == 1:
                wid, how = cands.pop(), "author and cycle"
        ev = {"statement": qid(s["st"]), "kind": s["kind"], "year": s["year"], "item": qid(s["subject"]),
              "work_item": qid(s["work"]), "label": s["work_label"] or s["subject_label"], "matched_by": how}
        if not wid:
            tally("not_ours")
            continue
        # The same fact stated twice (on the book and on its author) counts once.
        if (wid, s["kind"], s["year"]) in seen:
            for k, st in by_work.get(wid, []):
                if st["cycle"] == s["year"]:
                    evidence.setdefault(k, []).append(ev)
            continue
        seen.add((wid, s["kind"], s["year"]))
        if s["kind"] == "winner":
            wd_wins.add((wid, s["year"]))
        mine = by_work.get(wid, [])
        ok_stage = (lambda st: st["stage"] == "winner") if s["kind"] == "winner" else (lambda st: True)
        same = [(k, st) for k, st in mine if st["cycle"] == s["year"] and ok_stage(st)]
        if same:
            for k, _ in same:
                evidence.setdefault(k, []).append(ev)
            tally("confirmed")
            continue
        if not s["year"]:
            hit = [(k, st) for k, st in mine if ok_stage(st)]
            for k, _ in hit:
                evidence.setdefault(k, []).append(ev)
            tally("no_cycle" if hit else "missing")
            if not hit:
                findings.append({"verdict": "missing", "category_id": cat_id, "work_id": wid, "wikidata": ev,
                                 "ours": []})
            continue
        if not mine:
            verdict = "missing"
        elif any(ok_stage(st) for _, st in mine):
            verdict = "other_cycle"
        else:
            verdict = "other_stage" if any(st["cycle"] == s["year"] for _, st in mine) else "other_cycle"
        tally(verdict)
        findings.append({"verdict": verdict, "category_id": cat_id, "work_id": wid, "wikidata": ev,
                         "ours": [{"key": k, "cycle": st["cycle"], "stage": st["stage"]} for k, st in mine]})
    if wd_wins:
        moved = {f["work_id"] for f in findings if f["verdict"] == "other_cycle"}
        for k, st in ours.items():
            if st["stage"] == "winner" and (st["work_id"], st["cycle"]) not in wd_wins \
                    and st["work_id"] not in moved:
                tally("unconfirmed")
                findings.append({"verdict": "unconfirmed", "category_id": cat_id, "work_id": st["work_id"],
                                 "wikidata": None, "ours": [{"key": k, "cycle": st["cycle"], "stage": "winner"}]})
    return evidence, findings, counts
