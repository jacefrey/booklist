#!/usr/bin/env python3
"""Phase 2: add ISBNdb to editions built without it, where it's likely to add something.

    python pipelines/isbndb_backfill.py --work-dir DIR [fetch|rebuild|all] [--limit N] [--dry-run]

After run_authors.py --no-isbndb, editions have Open Library, LC catalogue
and Wikidata data. ISBNdb mostly adds format (Open Library rarely has it),
pages and language; on the first 34 authors it supplied 97%, 25% and 18% of
those values. ISBNdb counts each ISBN against its daily quota (5,000 on the
Basic plan, reset at 00:00 UTC), bulk requests included.

fetch:   editions of authors in status no_isbndb or partial that lack format,
         pages or language, have an ISBN, and none of whose ISBNs ISBNdb has
         been asked about; one ISBN per edition, works most often on our
         lists first. Asks ISBNdb until --limit or the quota runs out (the
         fetcher writes DIR/isbndb_quota), then marks the authors touched
         (ops.runs field isbndb_rebuild).
rebuild: for each marked author, reruns isbn_arbiter, edition_hub, bv_editions
         and bv_work_names with ISBNdb off (they use the records just
         stored), then bv_works --all and bv_authors once. An author with
         no edition left to ask about becomes done.
all:     fetch, then rebuild (the default).
"""
import argparse
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import work_sources as W  # noqa: E402
import author_xref as AX  # noqa: E402
import run_authors as RA  # noqa: E402
import run_flow as R  # noqa: E402

q = AX.q
WANT = ("format", "pages", "language")
REBUILD = [s for s in RA.STEPS if s[0] in ("isbn_arbiter", "edition_hub", "bv_editions", "bv_work_names")]


def chunks(xs, n=400):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def authors(statuses=("no_isbndb", "partial")):
    return q("SELECT r.author_id, r.name, r.status, r.isbndb_rebuild FROM booklist.ops.runs AS r "
             "WHERE r.type = 'author_build' AND r.status IN $s", {"s": list(statuses)})


def appearances():
    return {r["work_id"]: r["n"] for r in q(
        "SELECT a.work_id, COUNT(*) AS n FROM booklist.core.appearances AS a WHERE a.work_id IS NOT MISSING "
        "GROUP BY a.work_id")}


def candidates(author_ids):
    """(author_id, work_id, edition, isbn) for editions lacking a WANT value with no ISBN asked of ISBNdb."""
    out = []
    for aid in author_ids:
        eds = q("SELECT META(e).id AS id, e.work_id, e.isbns FROM booklist.core.editions AS e "
                "WHERE e.author_id = $a", {"a": aid})
        eds = [e for e in eds if e.get("isbns")]
        if not eds:
            continue
        gold = {}
        for ks in chunks([f"edition:{e['id']}" for e in eds]):
            for g in q("SELECT META(g).id AS k, g.`values` FROM booklist.vault.golden AS g USE KEYS $k", {"k": ks}):
                gold[g["k"]] = g.get("values") or {}
        need = [e for e in eds if any((gold.get(f"edition:{e['id']}", {}).get(a) or {}).get("value") in (None, "", [])
                                      for a in WANT)]
        asked = set()
        for ks in chunks([f"latest:isbndb:{i}" for e in need for i in e["isbns"]]):
            asked |= set(q("SELECT RAW r.identifier FROM booklist.vault.response AS r USE KEYS $k", {"k": ks}))
        for e in need:
            if not any(f"isbndb:{i}" in asked for i in e["isbns"]):
                out.append((aid, e["work_id"], e["id"], e["isbns"][0]))
    return out


def mark(aid, field, value):
    q(f"UPDATE booklist.ops.runs AS r USE KEYS $k SET r.{field} = $v", {"k": [f"author_build:{aid}"], "v": value})


def fetch(d, limit, dry):
    quota = d / "isbndb_quota"
    if quota.exists() and not dry:
        raise SystemExit(f"ISBNdb quota marker present ({quota.read_text().strip()}); delete it once the quota "
                         "has reset (00:00 UTC)")
    os.environ["ISBNDB_QUOTA_FILE"] = str(quota)
    os.environ.pop("ISBNDB_OFF", None)
    rs = authors()
    cands = candidates([a["author_id"] for a in rs])
    apps = appearances()
    cands.sort(key=lambda c: (-apps.get(c[1], 0), c[0], c[2]))
    print(f"{len(rs)} authors; {len(cands)} editions to ask ISBNdb about"
          + (f"; asking about the first {limit}" if limit else ""), flush=True)
    if dry:
        return
    fetcher, stats, touched = AX.Fetcher(src=W), {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}, set()
    t0 = time.time()
    for n, (aid, _, _, isbn) in enumerate(cands[:limit] if limit else cands, 1):
        if quota.exists():
            print(f"ISBNdb quota used up after {n - 1}: stopping", flush=True)
            break
        before = stats["fetched"]
        AX.load_records([f"isbndb:{isbn}"], fetcher, None, stats, src=W)
        if stats["fetched"] > before and aid not in touched:
            touched.add(aid)
            mark(aid, "isbndb_rebuild", True)
        if n % 250 == 0:
            print(f"  {n} asked, {round(time.time() - t0)}s; {stats}", flush=True)
    print(f"fetched: {stats}; {len(touched)} authors to rebuild", flush=True)


def rebuild(d):
    env = {**os.environ, "ISBNDB_OFF": "1", "ISBNDB_QUOTA_FILE": str(d / "isbndb_quota")}
    todo = [a for a in authors() if a.get("isbndb_rebuild")]
    print(f"rebuilding {len(todo)} authors", flush=True)
    for a in todo:
        t0 = time.time()
        _, err, tail = RA.run_steps({"id": a["author_id"], "name": a["name"]}, d, env, REBUILD)
        if err:
            print(f"  failed {a['name']}: {err}", flush=True)
            mark(a["author_id"], "isbndb_rebuild_error", {"error": err, "tail": tail})
            continue
        mark(a["author_id"], "isbndb_rebuild", False)
        left = len(candidates([a["author_id"]]))
        if not left:
            q("UPDATE booklist.ops.runs AS r USE KEYS $k SET r.status = 'done', r.isbndb_done_at = $t",
              {"k": [f"author_build:{a['author_id']}"], "t": AX.now()})
        print(f"  {round(time.time() - t0):4}s {a['name']}" + (f" ({left} editions still to ask)" if left else
                                                                " done"), flush=True)
    if todo:
        print("computed satellites for works and authors ...", flush=True)
        RA.satellites(d, env)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("action", nargs="?", default="all", choices=["fetch", "rebuild", "all"])
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--limit", type=int, help="at most this many ISBNs asked this run")
    ap.add_argument("--dry-run", action="store_true", help="fetch: only count what would be asked")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    for sub in ("logs", "out/authors", "out/works"):
        (args.work_dir / sub).mkdir(parents=True, exist_ok=True)
    if args.action in ("fetch", "all"):
        fetch(args.work_dir, args.limit, args.dry_run)
    if args.action in ("rebuild", "all") and not args.dry_run:
        rebuild(args.work_dir)


if __name__ == "__main__":
    main()
