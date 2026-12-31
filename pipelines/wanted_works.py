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


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--review", metavar="FILE")
    ap.add_argument("--candidates", action="store_true",
                    help="search Open Library for each wanted book and keep the best candidate for review")
    ap.add_argument("--max-age-days", type=int)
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
