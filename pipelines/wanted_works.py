#!/usr/bin/env python3
"""Keep the list of wanted works: books the award sources list that aren't among our works yet.

    python pipelines/wanted_works.py [--dry-run] [--review FILE]

Rules in windmill/f/booklist/wanted_works.py. Reads every claim in vault.award_claims and writes
ops.wanted_works (one entry per book across sources and awards, with every stage that puts it
there, longlists included). Run after award_claims.py. An entry turns established once a claim
for the book matches one of our works; entries the owner marked out_of_scope stay so.
"""
import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import wanted_works as WW  # noqa: E402
import author_xref as AX  # noqa: E402
import award_reconcile as RC  # noqa: E402
from f.booklist import work_sources as WS  # noqa: E402
import run_flow as R  # noqa: E402


ORDER = {"ours": 0, "strong": 1, "weak": 2, "none": 3}


def candidates(out, max_age_days):
    """An Open Library candidate on each wanted entry (searches cached in the vault, ol:title-search)."""
    _, by_ol, _, _ = RC.works_maps()
    fetcher = AX.Fetcher(src=WS)
    stats = {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}
    for e in out.values():
        if e["status"] != "wanted":
            continue
        sur = (e.get("author") or "").split(",")[0].split()[-1:] or [""]
        tries = [f"ol-title-search:{e['title']}|{e.get('author') or ''}", f"ol-title-search:{e['title']}|",
                 f"ol-q-search:{e['title']} {sur[0]}"]
        searches, verdict = [], None
        for ident in tries:  # until one finds something that fits
            recs = AX.load_records([ident], fetcher, max_age_days, stats, src=WS)
            docs = ((recs.get(ident) or {}).get("body") or {}).get("docs") or []
            searches.append(ident)
            v = WW.judge(e, docs, by_ol, title_search=ident.startswith("ol-title-search:"))
            if verdict is None or ORDER[v["verdict"]] < ORDER[verdict["verdict"]]:
                verdict = v  # the best any search gave
            if verdict["verdict"] in ("ours", "strong"):
                break
        e["candidate"] = {**verdict, "searches": searches, "judged_at": AX.now()}
    print(f"Open Library searches {stats}")


def accept_strong(out, keys=(), reason=None):
    """Record the owner's acceptance of each strong candidate, or of the named entries' candidates
    whatever their verdict (keys: wanted_work:... or the source book ID)."""
    keys = {k if k.startswith("wanted_work:") else f"wanted_work:{k}" for k in keys}
    docs = []
    for k, e in out.items():
        c = e.get("candidate") or {}
        if e["status"] != "wanted" or not (c.get("best") or k in keys):
            continue  # a named entry may be accepted with no candidate: built from its claims alone
        if keys and k not in keys or not keys and c.get("verdict") != "strong":
            continue
        dk = f"wanted_work_accept:{k.split(':', 1)[1]}"
        docs.append({"k": dk, "v": {
            "type": "decision", "kind": "wanted_work_accept", "entity": "wanted_work", "status": "accepted",
            "data": {"wanted": k, "openlibrary": (c.get("best") or {}).get("work"), "title": e["title"],
                     "author": e.get("author")},
            "reason": reason or "strong Open Library candidate (title and author fit)",
            "rule": "wanted_works.accept" if keys else "wanted_works.accept_strong",
            "decided_by": "owner", "decided_at": AX.now()}})
        e["status"], e["decision"] = "accepted", dk
    AX.save_decisions(docs)
    print(f"accepted {len(docs)} candidates")


def category_forms(registry=HERE / "awards.yaml"):
    """{category_id: forms it admits}, from the awards registry."""
    import yaml
    from f.booklist import award_master as AM
    reg = yaml.safe_load(Path(registry).read_text())
    return {f"award_category:{a}:{c}": AM.forms_of(reg, cat)
            for a, aw in reg["awards"].items() for c, cat in aw["categories"].items()}


def form_scope():
    """Bring the award-scope forms of established works in line with the registry (a category's
    forms can change): set where the categories now agree on one form, clear where they no longer do.
    Only works whose form came from the award scope; returns the changed work ids."""
    forms = category_forms()
    rows = AX.q("SELECT META(w).id AS id, w.form_class, w.form_class_basis, w.seed.wanted AS wanted "
                "FROM booklist.core.works AS w WHERE w.seed.source = 'award_claims'")
    entries = {e["k"]: e for e in AX.q("SELECT META(e).id AS k, e.reasons FROM booklist.ops.wanted_works AS e "
                                       "USE KEYS $k", {"k": [r["wanted"] for r in rows if r.get("wanted")]})}
    changed = []
    for r in rows:
        e = entries.get(r.get("wanted"))
        if not e or r.get("form_class_basis") not in ("award_scope", None):
            continue
        if r.get("form_class_basis") is None and r.get("form_class") not in (None, "novel"):
            continue  # set some other way
        f = WW.form_of(e, forms)
        basis = "award_scope" if f else None
        if (r.get("form_class"), r.get("form_class_basis")) != (f, basis):
            AX.q("UPDATE booklist.core.works USE KEYS $k SET form_class = $f, form_class_basis = $b, "
                 "`match`.form_basis = $mb", {"k": [r["id"]], "f": f, "b": basis, "mb": "award scope" if f else None})
            changed.append(r["id"])
    return changed


def establish(out):
    """A work hub for each accepted entry (once: the entry keeps new_work), its author ours by Open
    Library key or name, else a new author hub with its Open Library link. Those authors go to the
    front of the author sourcing queue (priority), and the new works get their mart rows."""
    import uuid
    import bv_works
    _, by_ol, _, _ = RC.works_maps()
    forms = category_forms()
    authors = AX.q("SELECT META(a).id AS id, a.name, a.name_key, a.ids.openlibrary AS ol, a.ids.openlibrary_duplicates AS dups "
                   "FROM booklist.core.authors a WHERE a.type = 'author'")
    by_key, by_name = {}, {}
    for a in authors:
        for k in [a.get("ol")] + list(a.get("dups") or []):
            if k:
                by_key.setdefault(k, a)
        by_name.setdefault(a["name_key"], a)
    works, new_authors, links, prio, made = [], [], [], set(), []
    for k, e in sorted(out.items()):
        if e["status"] != "accepted" or e.get("new_work"):
            continue
        best = (e.get("candidate") or {}).get("best") or {}
        ol = best["work"].split(":", 1)[1] if best.get("work") else None
        if ol and ol in by_ol:  # already a work of ours under this Open Library record
            e["new_work"] = {"work_id": by_ol[ol], "how": "existing work with this Open Library record"}
            continue
        sur = WW.AR.surname(e.get("author"))
        pairs = list(zip(best.get("author_keys") or [], best.get("authors") or []))
        key, name = next(((kk, n) for kk, n in pairs if WW.AR.surname(n) == sur), pairs[0] if pairs else (None, e["author"]))
        a = (key and by_key.get(key)) or by_name.get(AX.name_key(e.get("author") or name))
        how = "Open Library author key" if key and key in by_key else "name"
        if not a:
            aid = str(uuid.uuid4())
            a = {"id": aid, "name": e.get("author") or name}
            new_authors.append({"k": aid, "v": WW.new_author(a["name"], key, AX.name_key(a["name"]))})
            if key:
                links.append({"k": f"{aid}::openlibrary::{key}", "v": {
                    "type": "author_id", "author_id": aid, "source": "openlibrary", "source_id": key, "conflict": False,
                    "evidence": [{"found_via": "award_claims", "wanted": k}], "built_at": AX.now()}})
            if key:
                by_key[key] = a
            by_name[AX.name_key(a["name"])] = a
            how = "new author"
        wid = str(uuid.uuid4())
        works.append({"k": wid, "v": WW.new_work(k, e, a["id"], a["name"], AX.now(), WW.form_of(e, forms))})
        if ol:
            by_ol[ol] = wid
        e["new_work"] = {"work_id": wid, "author_id": a["id"], "author_how": how, "at": AX.now()}
        prio.add(a["id"])
        made.append(wid)
    for coll, docs in (("core.authors", new_authors), ("core.author_ids", links), ("core.works", works)):
        for n in range(0, len(docs), 200):
            AX.q(f"INSERT INTO booklist.{coll} (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": docs[n:n + 200]})
    if prio:
        AX.q("UPDATE booklist.core.authors USE KEYS $k SET priority = 1", {"k": sorted(prio)})
        # authors already built: run again for their new works
        AX.q("UPDATE booklist.ops.runs USE KEYS $k SET status = 'queued', queued_for = 'new works'",
             {"k": [f"author_build:{a}" for a in sorted(prio)]})
    if made:
        bv_works.refresh(work_ids=made, quiet=True)
    print(f"established {len(made)} works ({len(new_authors)} new authors); {len(prio)} authors queued first")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--review", metavar="FILE")
    ap.add_argument("--candidates", action="store_true",
                    help="search Open Library for each wanted book and keep the best candidate for review")
    ap.add_argument("--max-age-days", type=int)
    ap.add_argument("--accept-strong", action="store_true",
                    help="record the owner's acceptance of every strong candidate (a decision each)")
    ap.add_argument("--accept", metavar="KEY", action="append", default=[],
                    help="record the owner's acceptance of this entry's candidate, whatever its verdict")
    ap.add_argument("--reason", help="with --accept: why")
    ap.add_argument("--form-scope", action="store_true",
                    help="set established works' award-scope form from the registry's category forms")
    ap.add_argument("--establish", action="store_true",
                    help="build a work (and a new author where needed) for each accepted entry")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    claims = AX.q("SELECT META(c).id AS `key`, c.award_id, c.category_id, c.cycle, c.stage, c.title, c.author, "
                  "c.source, c.rank, c.item, c.book_id, c.work_id FROM booklist.vault.award_claims c WHERE c.category_id IS NOT MISSING")
    have = {r["k"]: r["v"] for r in AX.q(
        "SELECT META(w).id AS k, w AS v FROM booklist.ops.wanted_works w WHERE w.status IS NOT MISSING")}
    out = WW.build(claims, have, AX.now())
    if args.candidates:
        candidates(out, args.max_age_days)

    counts = {}
    for e in out.values():
        counts[e["status"]] = counts.get(e["status"], 0) + 1
    authors = {r["name"].lower() for r in AX.q("SELECT a.name FROM booklist.core.authors a WHERE a.type = 'author'")}
    wanted = [e for e in out.values() if e["status"] == "wanted"]
    lines = [f"{len(claims)} claims -> {len(out)} entries: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())),
             f"wanted by top stage: " + ", ".join(
                 f"{s} {sum(e['top_stage'] == s for e in wanted)}" for s in ("winner", "shortlist", "longlist")),
             f"wanted whose author we already have (by name): "
             f"{sum((e['author'] or '').lower() in authors for e in wanted)}"]
    cands = [e["candidate"] for e in wanted if e.get("candidate")]
    if cands:
        lines.append("Open Library candidates: " + ", ".join(
            f"{v} {sum(c['verdict'] == v for c in cands)}" for v in ("ours", "strong", "weak", "none")))
    problems = [e for e in out.values() if e.get("problem")]
    if problems:
        lines += ["", "Problems:"] + [f"  {e['title']} ({e['author']}): {e['problem']}" for e in problems]
    for s in ("winner", "shortlist", "longlist"):
        es = sorted((e for e in wanted if e["top_stage"] == s), key=lambda e: e["reasons"][-1]["cycle"])
        if es:
            lines += ["", f"wanted, top stage {s} ({len(es)})"]
            for e in es:
                lines.append(f"  {e['title']} ({e['author']}): " + "; ".join(
                    f"{r['category_id'].split(':', 1)[1]} {r['cycle']} {r['stage']}" for r in e["reasons"]))
                c = e.get("candidate")
                if c and c["best"]:
                    b_ = c["best"]
                    lines.append(f"      {c['verdict']}: {b_['work']} \"{b_['title']}\" by {', '.join(b_['authors'][:2])}"
                                 f" ({b_['first_publish_year']}, {b_['edition_count']} editions)"
                                 + (f" = our work {c['work_id']}" if c.get("work_id") else ""))
                elif c:
                    lines.append(f"      none")
    text = "\n".join(lines) + "\n"
    print(text, end="")
    if args.review:
        Path(args.review).write_text(text)
    if args.dry_run:
        return
    if args.accept_strong or args.accept:
        accept_strong(out, args.accept, args.reason)
    if args.establish:
        establish(out)
    if args.form_scope:
        import bv_works
        changed = form_scope()
        if changed:
            bv_works.refresh(work_ids=changed, quiet=True)
        print(f"award-scope form: {len(changed)} works changed")
    docs = [{"k": k, "v": v} for k, v in out.items()]
    for n in range(0, len(docs), 200):
        AX.q("UPSERT INTO booklist.ops.wanted_works (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
             {"docs": docs[n:n + 200]})
    stale = [k for k in have if k not in out]
    if stale:
        AX.q("DELETE FROM booklist.ops.wanted_works USE KEYS $k", {"k": stale})
    print(f"wrote {len(docs)} entries, removed {len(stale)}")


if __name__ == "__main__":
    main()
