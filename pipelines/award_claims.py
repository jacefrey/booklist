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
import time
from pathlib import Path

import requests
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import award_claims as AC  # noqa: E402
from f.booklist import vault_sources as V  # noqa: E402
import author_xref as AX  # noqa: E402
import award_reconcile as RC  # noqa: E402
import run_flow as R  # noqa: E402

CORE = "booklist.core"


class Fetcher:
    """Pages of one source, at the source's crawl delay."""

    def __init__(self, src):
        self.http = requests.Session()
        self.http.headers.update({"User-Agent": V.USER_AGENT})
        self.delay = src.get("crawl_delay", 5)
        self.urls = {}
        self.last = 0.0

    def get(self, scheme, value):
        wait = self.last + self.delay - time.time()
        if wait > 0:
            time.sleep(wait)
        url = self.urls[value]
        try:
            r = self.http.get(url, timeout=60)
        except requests.RequestException:
            self.last = time.time()
            return url, None, None
        self.last = time.time()
        if r.status_code not in (200, 404):
            return url, None, None
        return url, r.status_code, r.text if r.status_code == 200 else None


class Endpoints:
    def __init__(self, ep):
        self.ep = ep

    def endpoint(self, scheme, value):
        return self.ep


def cycle_range(spec):
    a, _, b = str(spec).partition("-")
    return [str(y) for y in range(int(a), int(b or a) + 1)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--award", required=True)
    ap.add_argument("--source", help="source id (default: the award's highest-ranked source)")
    ap.add_argument("--cycles", help="e.g. 1969-2025 (default: the source's own range)")
    ap.add_argument("--registry", type=Path, default=HERE / "awards.yaml")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--review", metavar="FILE")
    ap.add_argument("--max-age-days", type=int)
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

    fetcher = Fetcher(src)
    plan = reader.pages(src, cycles)
    for c, value, url in plan:
        fetcher.urls[value] = url
    stats = {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}
    ep = f"web:{src['id']}"
    got = {}
    for c, value, url in plan:  # one at a time, so an interrupted run keeps what it read
        got.update(AX.load_records([f"web:{value}"], fetcher, args.max_age_days, stats, Endpoints(ep)))
    print(f"{src['id']}: pages {stats}")

    works, _, _, by_title = RC.works_maps()
    ours = {r["k"]: r for r in AX.q(
        f"SELECT META(s).id AS k, s.work_id, s.cycle, s.stage FROM {CORE}.award_stages s "
        "WHERE s.cycle_id LIKE $p", {"p": f"award_cycle:{args.award}:{cat}:%"})}
    prefer = {s["work_id"] for s in ours.values()}
    claims, covered, problems = [], set(), []
    for c, value, url in plan:
        rec = got.get(f"web:{value}")
        if not rec or rec["status"] != 200:
            problems.append(f"{c}: no page ({rec['status'] if rec else 'failed'})")
            continue
        try:
            listed = reader.parse(rec["body"])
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
                "item": x["item"], "url": rec["url"], "response": rec["response"], "fetched_at": rec["fetched_at"],
                "work_id": wid, "matched_by": how})

    evidence, findings, counts = AC.compare(src["id"], claims, ours, covered)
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
    if args.accept:
        accept(args.award, cat, src, findings)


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
