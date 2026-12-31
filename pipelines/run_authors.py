#!/usr/bin/env python3
"""Source authors, their works and editions, one author at a time, resumably.

    python pipelines/run_authors.py --work-dir DIR [--limit N] [--author NAME ...] [--retry-partial]
    python pipelines/run_authors.py --status

For each author, in order (most works first, then name), runs:
  1. author_xref.py   identifiers and the author's golden record
  2. work_xref.py     works, editions, ISBNdb and LC catalogue records; the edition hub
  3. isbn_arbiter.py  verdicts on disputed ISBNs
  4. edition_hub.py   the edition hub again, with those verdicts
  5. bv_editions.py   edition names (bv.edition_names)
  6. bv_work_names.py work names (bv.work_names)
and, when the run ends (or stops), bv_works.py --all and bv_authors.py, once.

Two phases: --no-isbndb runs every author with all sources but ISBNdb
(status no_isbndb); isbndb_backfill.py then adds ISBNdb, one ISBN per
edition, where an edition lacks what only ISBNdb tends to give.

Progress is kept in ops.runs (key author_build:<author_id>): status done,
partial (ISBNdb's daily quota ran out during the author: rerun with
--retry-partial once it resets), deferred (its works have more ISBNs on
Open Library than --max-isbns, default 600: a classic with hundreds of
editions; run it by name with --author when wanted), failed (a step's error, its output's last
lines kept) or running. Authors done are skipped. Each step's output goes to
DIR/logs/<author_id>.log; the matrices author_xref.py and work_xref.py draw go
to DIR/out/ (scratch, not kept).

Capella: --wake turns the cluster on first (cluster.py on); --off-when-done
backs it up and turns it off once the run ends for the day (quota used up or
queue empty), but not when stopped by --limit or interrupted.

ISBNdb's daily quota: the fetcher writes DIR/isbndb_quota when ISBNdb refuses
for it, and stops calling ISBNdb in every step. The runner then finishes the
current author (marked partial) and stops.
"""
import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import work_sources as W  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402

q = AX.q
STEPS = [
    ("author_xref", lambda n, d: ["author_xref.py", "--author", n, "--out", str(d / "out" / "authors")], 1800),
    ("work_xref", lambda n, d: ["work_xref.py", "--author", n, "--out", str(d / "out" / "works")], 5400),
    ("isbn_arbiter", lambda n, d: ["isbn_arbiter.py", "--author", n], 1800),
    ("edition_hub", lambda n, d: ["edition_hub.py", "--author", n], 1800),
    ("bv_editions", lambda n, d: ["bv_editions.py", "--author", n], 1800),
    ("bv_work_names", lambda n, d: ["bv_work_names.py", "--author", n], 900),
]


def queue(names=None):
    authors = q("SELECT META(a).id AS id, a.name, a.n_works, a.priority FROM booklist.core.authors AS a "
                "WHERE a.type = 'author'")
    if names:
        keep = {AX.find_author(n)["id"] for n in names}
        authors = [a for a in authors if a["id"] in keep]
    keys = [f"author_build:{a['id']}" for a in authors]
    state = {}
    for n in range(0, len(keys), 500):
        for r in q("SELECT META(r).id AS k, r.status FROM booklist.ops.runs AS r USE KEYS $k", {"k": keys[n:n + 500]}):
            state[r["k"].split(":", 1)[1]] = r["status"]
    # priority first (authors of works just established), then most works first
    authors.sort(key=lambda a: (-(a.get("priority") or 0), -(a.get("n_works") or 0), a["name"]))
    return authors, state


def estimate(a, fetcher):
    """ISBNs the author's works have on Open Library: one request per work (its editions list, cached in
    the vault, which work_xref.py then reads), so an author too costly for ISBNdb's daily quota is set aside
    before any ISBNdb request."""
    ols = q("SELECT RAW m.ids.openlibrary FROM booklist.mart.works_current AS m WHERE m.author_id = $a",
            {"a": a["id"]})
    stats = {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}
    recs = AX.load_records([f"ol-editions:{o}" for o in ols if o], fetcher, None, stats, src=W)
    isbns = set()
    for r in recs.values():
        for e in W.parse_ol_editions(r.get("body")):
            isbns.update(e.get("isbn") or [])
    return len(isbns), len(ols)


def save(aid, doc):
    q("UPSERT INTO booklist.ops.runs (KEY, VALUE) VALUES ($k, $v)", {"k": f"author_build:{aid}", "v": doc})


def run_steps(a, d, env, steps):
    log = d / "logs" / f"{a['id']}.log"
    done = []
    with open(log, "a") as f:
        for name, argv, limit in steps:
            t0 = time.time()
            f.write(f"\n=== {name} {time.strftime('%H:%M:%S')}\n")
            f.flush()
            try:
                p = subprocess.run([sys.executable, str(HERE / argv(a["name"], d)[0]), *argv(a["name"], d)[1:]],
                                   stdout=f, stderr=subprocess.STDOUT, env=env, timeout=limit)
                code = p.returncode
            except subprocess.TimeoutExpired:
                code = "timeout"
            done.append({"step": name, "code": code, "seconds": round(time.time() - t0)})
            if code != 0:
                tail = log.read_text(errors="replace").splitlines()[-8:]
                return done, f"{name}: {code}", tail
    return done, None, None


def satellites(d, env):
    with open(d / "logs" / "satellites.log", "a") as f:
        for argv in (["bv_works.py", "--all"], ["bv_authors.py"]):
            f.write(f"\n=== {' '.join(argv)} {time.strftime('%H:%M:%S')}\n")
            f.flush()
            subprocess.run([sys.executable, str(HERE / argv[0]), *argv[1:]], stdout=f, stderr=subprocess.STDOUT,
                           env=env, timeout=3600)


def status():
    rows = q("SELECT r.status, COUNT(*) AS n FROM booklist.ops.runs AS r WHERE r.type = 'author_build' "
             "GROUP BY r.status")
    print({r["status"]: r["n"] for r in rows})
    for r in q("SELECT r.name, r.status, r.error FROM booklist.ops.runs AS r WHERE r.type = 'author_build' "
               "AND r.status IN ['failed', 'partial', 'deferred'] ORDER BY r.finished_at DESC LIMIT 40"):
        print(f"  {r['status']:8} {r['name']}: {r.get('error') or ''}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--work-dir", type=Path)
    ap.add_argument("--limit", type=int, help="at most this many authors this run")
    ap.add_argument("--author", action="append", help="only these authors")
    ap.add_argument("--retry-partial", action="store_true", help="also run authors left partial or failed")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--max-isbns", type=int, default=600,
                    help="set aside (status deferred) authors whose works have more ISBNs than this")
    ap.add_argument("--max-isbns-no-isbndb", type=int, default=4000,
                    help="with --no-isbndb, the same limit (about 1 s per ISBN; above this an author's "
                         "work_xref outlasts its step timeout)")
    ap.add_argument("--no-isbndb", action="store_true",
                    help="phase 1: every source but ISBNdb (records already stored are used); authors end as "
                         "no_isbndb, only authors over --max-isbns-no-isbndb are deferred, and the quota "
                         "never stops the run")
    ap.add_argument("--wake", action="store_true", help="turn the Capella cluster on first if it's off")
    ap.add_argument("--off-when-done", action="store_true",
                    help="turn the cluster off (after a backup) when the run ends because ISBNdb's quota is used up "
                         "or the queue is empty; not when stopped by --limit or interrupted")
    ap.add_argument("--no-satellites", action="store_true", help="don't run bv_works and bv_authors at the end")
    args = ap.parse_args()
    if args.wake:
        import cluster
        cluster.Cluster().turn_on()
    R.DB["host"] = R.data_api_host()
    if args.status:
        return status()
    if not args.work_dir:
        ap.error("--work-dir is required")
    d = args.work_dir
    for sub in ("logs", "out/authors", "out/works"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    quota = d / "isbndb_quota"
    env = {**os.environ, "ISBNDB_QUOTA_FILE": str(quota)}
    if args.no_isbndb:
        env["ISBNDB_OFF"] = os.environ["ISBNDB_OFF"] = "1"
    authors, state = queue(args.author)
    if args.no_isbndb:  # everyone without ISBNdb data yet; partial authors already have the rest
        # Failed authors wait for --retry-partial or --author: retried first, a big author would
        # spend every leg on its step timeout. Deferred ones are measured again against
        # --max-isbns-no-isbndb.
        todo = [a for a in authors if args.author or state.get(a["id"]) not in ("done", "no_isbndb", "partial")
                and (args.retry_partial or state.get(a["id"]) != "failed")]
    else:
        todo = [a for a in authors if state.get(a["id"]) not in ("done",)
                and (args.retry_partial or args.author or state.get(a["id"]) not in ("partial", "failed", "deferred"))]
    fetcher = AX.Fetcher(src=W)
    print(f"{len(authors)} authors; {sum(1 for s in state.values() if s == 'done')} done; {len(todo)} to run",
          flush=True)
    ran, finished = 0, False
    try:
        for a in todo:
            if args.limit and ran >= args.limit:
                break
            if quota.exists() and not args.no_isbndb:
                print(f"ISBNdb quota used up ({quota.read_text().strip()}): stopping", flush=True)
                finished = True
                break
            t0 = time.time()
            base = {"type": "author_build", "author_id": a["id"], "name": a["name"], "n_works": a.get("n_works"),
                    "started_at": AX.now()}
            n_isbn, n_ol = estimate(a, fetcher)
            base["isbns_estimated"] = n_isbn
            cap = args.max_isbns_no_isbndb if args.no_isbndb else args.max_isbns
            if n_isbn > cap and not args.author:
                save(a["id"], {**base, "status": "deferred", "finished_at": AX.now(),
                               "error": f"{n_isbn} ISBNs on Open Library for {n_ol} works: over "
                                        + ("--max-isbns-no-isbndb" if args.no_isbndb else "--max-isbns")})
                print(f"     deferred {n_isbn:5} ISBNs  {a['name']}", flush=True)
                continue
            save(a["id"], {**base, "status": "running"})
            done, err, tail = run_steps(a, d, env, STEPS)
            st = "failed" if err else "no_isbndb" if args.no_isbndb else "partial" if quota.exists() else "done"
            save(a["id"], {**base, "status": st, "steps": done, "error": err, "tail": tail,
                           "finished_at": AX.now(), "seconds": round(time.time() - t0)})
            ran += 1
            print(f"{ran:4} {st:8} {round(time.time() - t0):5}s {n_isbn:5} ISBNs  {a['name']}"
                  + (f"  ({err})" if err else ""),
                  flush=True)
        else:
            finished = not args.limit or ran < args.limit
        finished = finished or (quota.exists() and not args.no_isbndb)
    finally:
        if ran and not args.no_satellites:
            print("computed satellites for works and authors ...", flush=True)
            satellites(d, env)
            print("done", flush=True)
    if finished and args.off_when_done:
        import cluster
        print("turning the cluster off ...", flush=True)
        cluster.Cluster().turn_off()


if __name__ == "__main__":
    main()
