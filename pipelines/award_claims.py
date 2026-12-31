#!/usr/bin/env python3
"""Read an award's history from one of its ranked sources and compare it with our stage records.

    python pipelines/award_claims.py --award booker [--source ID] [--cycles 1969-2025]
        [--registry FILE] [--dry-run] [--review FILE] [--max-age-days N]

Compiling an award's history is mostly a one-off, award-by-award job, so each source has its own
small reader in pipelines/award_sources/ (named by the source's `reader` in awards.yaml). What
they share is kept here:

- every page read is saved as a response in the vault (identifier web:<url without scheme>,
  endpoint web:<source>), so the evidence outlives the site and nothing is fetched twice;
- every book the source lists at a stage is a claim in vault.award_claims
  (award_claim:<source>:<award>:<category>:<cycle>:<item>:<stage>), with the page it came from,
  the source's rank and the work it matched, if any;
- a matched claim is evidence on our stage record (sources.<source>), and disagreements go to
  ops.award_checks with the source named (rules in windmill/f/booklist/award_claims.py).

Nothing here changes which stage records exist: that stays award_master.py's job, and any
correction goes through a decision.
"""
import argparse
import importlib
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import award_claims as AC  # noqa: E402
import author_xref as AX  # noqa: E402
import award_reconcile as RC  # noqa: E402
from award_sources import pages as P  # noqa: E402
import run_flow as R  # noqa: E402

CORE = "booklist.core"


def cycle_range(spec):
    """'1969-2025', or several ranges and years separated by commas ('1950-1979,1984-2026')."""
    out = []
    for part in str(spec).split(","):
        a, _, b = part.strip().partition("-")
        out += [str(y) for y in range(int(a), int(b or a) + 1)]
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--award", required=True)
    ap.add_argument("--source", help="source id (default: the award's highest-ranked source)")
    ap.add_argument("--cycles", help="e.g. 1969-2025 (default: the source's own range)")
    ap.add_argument("--registry", type=Path, default=HERE / "awards.yaml")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--review", metavar="FILE")
    ap.add_argument("--max-age-days", type=int)
    ap.add_argument("--book-pages", action="store_true",
                    help="also read each listed book's own page (slow: one page per book at the crawl delay)")
    ap.add_argument("--accept", action="store_true",
                    help="record the owner's decision to correct our stage records to this source's findings")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    reg = yaml.safe_load(args.registry.read_text())
    ranks = reg["source_ranks"]
    award = reg["awards"][args.award]
    srcs = sorted(award.get("sources", []), key=lambda s: ranks[s["rank"]])
    src = next(s for s in srcs if not args.source or s["id"] == args.source)
    reader = importlib.import_module(f"award_sources.{src['reader']}")
    cat = src["category"]
    cid = f"award_category:{args.award}:{cat}"
    cycles = cycle_range(args.cycles or src["cycles"])

    fetcher = P.Fetcher(src.get("crawl_delay", 5))
    plan = reader.pages(src, cycles)
    stats = {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}
    ep = f"web:{src['id']}"
    got = P.load(list(dict.fromkeys((i, u) for _, i, u in plan)), fetcher, ep, args.max_age_days, stats)
    print(f"{src['id']}: pages {stats}")

    works, _, _, by_title = RC.works_maps()
    ours = {r["k"]: r for r in AX.q(
        f"SELECT META(s).id AS k, s.work_id, s.cycle, s.stage FROM {CORE}.award_stages s "
        "WHERE s.cycle_id LIKE $p", {"p": f"award_cycle:{args.award}:{cat}:%"})}
    prefer = {s["work_id"] for s in ours.values()}
    claims, covered, problems = [], set(), []
    for c, ident, url in plan:
        rec = got.get(ident)
        if not rec or rec["status"] != 200:
            problems.append(f"{c}: no page ({rec['status'] if rec else 'failed'})")
            continue
        try:
            listed = (reader.parse_cycle(rec["text"], src, c, ident) if hasattr(reader, "parse_cycle")
                      else reader.parse(rec["text"]))
        except ValueError as e:
            problems.append(f"{c}: {e}")
            continue
        covered.add(c)
        for x in listed:
            wid, how = AC.match(x, works, by_title, prefer)
            claims.append({
                "key": f"award_claim:{src['id']}:{args.award}:{cat}:{c}:{x['item']}:{x['stage']}",
                "type": "award_claim", "source": src["id"], "rank": src["rank"], "award_id": f"award:{args.award}",
                "category_id": cid, "cycle": c, "stage": x["stage"], "title": x["title"], "author": x.get("author"),
                "item": x["item"], "book_id": x.get("book_id"), "author_id": x.get("author_id"),
                "url": rec["url"], "response": rec["response"], "fetched_at": rec["fetched_at"],
                "work_id": wid, "matched_by": how,
                **{k: x[k] for k in ("before_result", "as_listed", "publisher", "label", "erratum") if x.get(k)}})

    evidence, findings, counts = AC.compare(src["id"], claims, ours, covered, src.get("stages"))
    for f in findings:
        f["category_id"] = cid
        f["rank"] = src["rank"]

    title = lambda w: (works.get(w) or {}).get("title") or w  # noqa: E731
    lines = [f"{award['name']}: {src['id']} ({src['rank']}), {len(covered)} of {len(cycles)} cycles read, "
             f"{len(claims)} claims", "  " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))]
    if problems:
        lines += ["", "Problems:"] + [f"  {p}" for p in problems]
    loose = [c for c in claims if c["matched_by"] == "title (author differs)"]
    if loose:
        lines += ["", f"Matched by title, author differs ({len(loose)}):"]
        lines += [f"  {c['cycle']} {c['title']}: source {c['author']}, ours {works[c['work_id']].get('author')}"
                  for c in loose]
    for how in ("partial title and author", "close title and author"):
        loose = {(c["cycle"], c["title"]): c for c in claims if c["matched_by"] == how}
        if loose:
            lines += ["", f"Matched by {how} ({len(loose)}):"]
            lines += [f"  {c['cycle']} {c['title']} ({c['author']}) = ours {works[c['work_id']].get('title')}"
                      for c in loose.values()]
    for verdict in ("other_cycle", "other_stage", "missing", "unlisted"):
        fs = [f for f in findings if f["verdict"] == verdict]
        if fs:
            lines += ["", f"{verdict} ({len(fs)})"]
            for f in fs:
                ours_s = "; ".join(f"{o['cycle']} {o['stage']}" for o in f["ours"]) or "none"
                theirs = ", ".join(sorted({x["stage"] for x in f["claims"]})) or "not listed"
                lines.append(f"  {f['cycle']}  {title(f['work_id'])}: source {theirs}; ours {ours_s}")
    for stage in ("winner", "shortlist"):
        miss = [c for c in claims if c["stage"] == stage and not c["work_id"]]
        if miss:
            lines += ["", f"{stage} not among our works ({len(miss)})"]
            lines += [f"  {c['cycle']} {c['title']} ({c['author']})" for c in miss]
    text = "\n".join(lines) + "\n"
    print(text, end="")
    if args.review:
        Path(args.review).write_text(text)
    if args.dry_run:
        return

    docs = [{"k": c["key"], "v": {k: v for k, v in c.items() if k != "key"} | {"checked_at": AX.now()}}
            for c in claims]
    for n in range(0, len(docs), 200):
        AX.q("UPSERT INTO booklist.vault.award_claims (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
             {"docs": docs[n:n + 200]})
    keep_claims = {c["key"] for c in claims}
    old = [r["k"] for r in AX.q(
        "SELECT META(c).id AS k FROM booklist.vault.award_claims c WHERE c.category_id = $c AND c.source = $s "
        "AND c.cycle IN $y", {"c": cid, "s": src["id"], "y": sorted(covered)}) if r["k"] not in keep_claims]
    if old:
        AX.q("DELETE FROM booklist.vault.award_claims USE KEYS $k", {"k": old})

    field = src["id"]
    AX.q(f"UPDATE {CORE}.award_stages s UNSET s.sources.`{field}` "
         f"WHERE s.cycle_id LIKE $p AND s.sources.`{field}` IS NOT MISSING",
         {"p": f"award_cycle:{args.award}:{cat}:%"})
    docs = [{"k": k, "e": ev} for k, ev in sorted(evidence.items())]
    for n in range(0, len(docs), 200):
        AX.q(f"MERGE INTO {CORE}.award_stages AS s USING $docs AS d ON KEY d.k "
             f"WHEN MATCHED THEN UPDATE SET s.sources.`{field}` = d.e", {"docs": docs[n:n + 200]})

    keep = {}
    for f in findings:
        k = check_key(args.award, cat, src, f)
        keep[k] = {"type": "award_check", **f, "status": "open", "checked_at": AX.now()}
    have = {r["k"]: r for r in AX.q(
        "SELECT META(c).id AS k, c.status, c.decision FROM booklist.ops.award_checks c "
        "WHERE c.category_id = $c AND c.source = $s", {"c": cid, "s": src["id"]})}
    for k, v in keep.items():
        if have.get(k, {}).get("decision"):
            v["status"], v["decision"] = have[k]["status"], have[k]["decision"]
    docs = [{"k": k, "v": v} for k, v in keep.items()]
    for n in range(0, len(docs), 200):
        AX.q("UPSERT INTO booklist.ops.award_checks (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
             {"docs": docs[n:n + 200]})
    stale = [k for k, r in have.items() if k not in keep and not r.get("decision")]
    if stale:
        AX.q("DELETE FROM booklist.ops.award_checks USE KEYS $k", {"k": stale})
    print(f"wrote {len(claims)} claims, evidence on {len(evidence)} stage records, {len(findings)} findings")
    identities(src, reader, claims, works, args)
    if args.accept:
        accept(args.award, cat, src, findings)


def upsert(coll, docs):
    for n in range(0, len(docs), 200):
        AX.q(f"UPSERT INTO booklist.{coll} (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": docs[n:n + 200]})


def identities(src, reader, claims, works, args):
    """The source's own book and author IDs in the vault: an identifier hub for each (with what the
    source says about it), authorship (book -> author, as the source says), and represents links
    from our work and author hubs where a claim matched. With --book-pages, each book's own page
    is read too and its record kept on the book's identifier."""
    t = AX.now()
    books, authors, auth = {}, {}, set()
    for c in claims:
        if not c.get("book_id"):
            continue
        b = books.setdefault(c["book_id"], {"title": c["title"], "author": c.get("author"), "claims": []})
        b["claims"].append(c)
        if c.get("author_id"):
            authors.setdefault(c["author_id"], c.get("author"))
            auth.add((c["book_id"], c["author_id"], c["response"]))
    # hubs: name what the source shows; a record read from the book's own page is kept
    hubs = [{"k": i, "v": {"type": "identifier", "scheme": i.split(":", 1)[0], "value": i.split(":", 1)[1],
                           "page": reader.id_page(*i.split(":", 1)), "source": src["id"],
                           "label": v["title"] if i in books else v, "seen_at": t}}
            for i, v in list(books.items()) + list(authors.items())]
    for n in range(0, len(hubs), 200):
        AX.q("MERGE INTO booklist.vault.identifier AS d USING $docs AS s ON KEY s.k "
             "WHEN MATCHED THEN UPDATE SET d.label = s.v.label, d.page = s.v.page, d.source = s.v.source, "
             "d.seen_at = s.v.seen_at WHEN NOT MATCHED THEN INSERT s.v", {"docs": hubs[n:n + 200]})

    if args.book_pages:
        fetcher = P.Fetcher(src.get("crawl_delay", 5))
        plan = [reader.book_page(i.split(":", 1)[1]) for i in sorted(books)]
        by_page = {pid: bid for pid, bid in zip((p for p, _ in plan), sorted(books))}
        stats = {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}

        def on_page(pid, page):
            bid = by_page[pid]
            if page["status"] != 200:
                return
            try:
                rec = reader.parse_book(page["text"])
            except ValueError as e:
                print(f"  {bid}: {e}")
                return
            AX.q("UPDATE booklist.vault.identifier USE KEYS $k SET record = $r, response = $p, record_at = $t",
                 {"k": bid, "r": rec, "p": page["response"], "t": AX.now()})
            docs = [{"k": a["id"], "v": {"type": "identifier", "scheme": a["id"].split(":", 1)[0],
                                         "value": a["id"].split(":", 1)[1], "page": reader.id_page(*a["id"].split(":", 1)),
                                         "source": src["id"], "label": a["name"], "seen_at": AX.now()}}
                    for a in rec["authors"]]
            if docs:
                AX.q("MERGE INTO booklist.vault.identifier AS d USING $docs AS s ON KEY s.k "
                     "WHEN NOT MATCHED THEN INSERT s.v", {"docs": docs})
            upsert("vault.authorship", [{"k": f"authorship:{bid}>{a['id']}", "v": {
                "type": "authorship", "kind": "work", "from_id": bid, "author_id": a["id"], "source": src["id"],
                "response": page["response"], "asserted_at": AX.now()}} for a in rec["authors"]])

        P.load(plan, fetcher, f"web:{src['id']}", args.max_age_days, stats, on_page)
        print(f"{src['id']}: book pages {stats}")

    upsert("vault.authorship", [{"k": f"authorship:{b}>{a}", "v": {
        "type": "authorship", "kind": "work", "from_id": b, "author_id": a, "source": src["id"],
        "response": r, "asserted_at": t}} for b, a, r in sorted(auth)])

    # represents: our work -> the source's book, our author -> the source's author
    reps = {}
    for bid, b in books.items():
        wids = {c["work_id"]: c["matched_by"] for c in b["claims"] if c.get("work_id")}
        for wid, how in wids.items():
            reps[f"represents:work:{wid}|{bid}"] = {
                "type": "represents", "hub": f"work:{wid}", "identifier": bid, "matched_by": how,
                "evidence": sorted(c["key"] for c in b["claims"]), "from": "award_claims", "built_at": t}
            aid = (works.get(wid) or {}).get("author_id")
            for c in b["claims"]:
                if aid and c.get("author_id") and how == "title and author":
                    reps[f"represents:author:{aid}|{c['author_id']}"] = {
                        "type": "represents", "hub": f"author:{aid}", "identifier": c["author_id"],
                        "matched_by": "author of a matched book", "evidence": [bid], "from": "award_claims",
                        "built_at": t}
    upsert("vault.represents", [{"k": k, "v": v} for k, v in reps.items()])
    scheme = reader.BOOK_SCHEME
    old = [k for k in AX.q("SELECT RAW META(r).id FROM booklist.vault.represents r "
                           "WHERE r.identifier LIKE $p AND r.`from` = 'award_claims'",
                           {"p": scheme.split("_")[0] + "_%"}) if k not in reps]
    if old:
        AX.q("DELETE FROM booklist.vault.represents USE KEYS $k", {"k": old})
    print(f"{src['id']}: {len(books)} book IDs, {len(authors)} author IDs, {len(reps)} links to our works and authors")


def check_key(award, cat, src, f):
    return f"award_check:{award}:{cat}:{f['work_id']}:{f['verdict']}:{src['id']}:{f['cycle']}"


def accept(award, cat, src, findings):
    """Each finding's correction becomes an accepted decision of the owner's (award_master.py applies
    them on its next run); the finding records the decision."""
    docs, marks = [], {}
    for f, kind, x in AC.corrections(findings):
        verb = "add" if kind == "award_stage_add" else "remove"
        k = f"award_decision:{verb}:{award}:{cat}:{x['cycle']}:{x['work_id']}:{x['stage']}"
        said = (f"lists it at {x['stage']} in {x['cycle']}" if verb == "add"
                else f"lists it below {x['stage']} in {x['cycle']}" if f["verdict"] == "other_stage"
                else f"does not list it in {x['cycle']}")
        docs.append({"k": k, "v": {
            "type": "decision", "kind": kind, "entity": "award_stage", "status": "accepted",
            "data": {"award": award, "category": cat, "source": src["id"], **x},
            "reason": f"{src['id']} ({src['rank']}) {said}", "finding": check_key(award, cat, src, f),
            "rule": f"award_claims.{src['id']}", "decided_by": "owner", "decided_at": AX.now()}})
        marks.setdefault(check_key(award, cat, src, f), []).append(k)
    AX.save_decisions(docs)
    for fk, dks in marks.items():
        AX.q("UPDATE booklist.ops.award_checks USE KEYS $k SET status = 'decided', decision = $d",
             {"k": fk, "d": dks})
    print(f"recorded {len(docs)} decisions on {len(marks)} findings; run award_master.py, then this again")


if __name__ == "__main__":
    main()
