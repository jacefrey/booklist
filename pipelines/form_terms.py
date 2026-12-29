#!/usr/bin/env python3
"""Literary form terms: a controlled vocabulary (config.yaml form_terms)
alongside the work's form class, which stays coarse and decides scope.

    python pipelines/form_terms.py vocab
    python pipelines/form_terms.py wikidata (--author NAME | --all) [--dry-run]
    python pipelines/form_terms.py assign --work TITLE --author NAME --terms a,b --reason TEXT [--by owner]
    python pipelines/form_terms.py remove --work TITLE --author NAME --terms a,b [--reason TEXT] [--by owner]
    python pipelines/form_terms.py list [--term TERM]

Terms are not mutually exclusive: a work classed as a novel can also be a
short story cycle and a novel-in-stories. Every term on a work is an
accepted decision in ops.decisions (kind form_term, key
form_term:<work_id>:<term>) that says where it came from:
- wikidata: the work's Wikidata item (found by its Open Library work ID,
  P648) names the term's item as its form (P7937), class (P31) or genre
  (P136). Rule form_terms.wikidata. "Novel" is left out: form_class has it.
- assign: a person's call, with a reason (rule form_terms.assigned).
  `remove` marks a term rejected, keeping its history; a rejected term is
  not re-added by the wikidata rule.
Each change refreshes the work's computed satellites (bv_works.py), so
mart.works_current.form_terms follows at once.

The wikidata command also lists conflicts with form_class (a work we class
as a novel whose item says short story collection), for work_decide.py.
"""
import argparse
import sys
from pathlib import Path

import requests
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import vault_sources as V  # noqa: E402
import author_xref as AX  # noqa: E402
import bv_works  # noqa: E402
import run_flow as R  # noqa: E402
import work_xref as WX  # noqa: E402

q, now = AX.q, AX.now
VOCAB = yaml.safe_load((HERE / "config.yaml").read_text())["form_terms"]
BY_QID = {v["wikidata"]: k for k, v in VOCAB.items() if v.get("wikidata")}
SKIP_FROM_WIKIDATA = {"novel"}  # form_class already says it


def find_work(title, author):
    rows = q("SELECT m.work_id AS id, m.display_title AS title, m.author, m.author_id, m.form_class "
             "FROM booklist.mart.works_current AS m WHERE LOWER(m.display_title) = LOWER($t)", {"t": title})
    rows = [r for r in rows if r.get("author") and WX.NM.ascii_low(author) in WX.NM.ascii_low(r["author"])]
    if len(rows) != 1:
        sys.exit(f"{len(rows)} works match {title!r} by {author!r}: {rows}")
    return rows[0]


def decision(work, term, rule, reason, by, status="accepted", source=None):
    if term not in VOCAB:
        sys.exit(f"unknown term {term!r}; terms: {', '.join(VOCAB)}")
    return {"k": f"form_term:{work['id']}:{term}", "v": {
        "type": "decision", "kind": "form_term", "status": status, "entity": "work", "work_id": work["id"],
        "author_id": work.get("author_id"), "title": work["title"], "data": {"work_id": work["id"], "term": term,
                                                                           "source": source},
        "reason": reason, "rule": rule, "decided_by": by, "decided_at": now()}}


def save(docs):
    """MERGE: a new decision is inserted; an existing one keeps its status unless this is a person's
    call (assign/remove), and every change is kept in history."""
    for n in range(0, len(docs), 100):
        q("MERGE INTO booklist.ops.decisions AS d USING $docs AS s ON KEY s.k "
          "WHEN MATCHED THEN UPDATE "
          "SET d.history = ARRAY_APPEND(IFMISSINGORNULL(d.history, []), "
          "  {'status': d.status, 'rule': d.rule, 'reason': d.reason, 'by': d.decided_by, 'at': d.decided_at}), "
          "d.status = CASE WHEN s.v.rule = 'form_terms.wikidata' AND d.status = 'rejected' THEN d.status "
          "  ELSE s.v.status END, "
          "d.rule = s.v.rule, d.reason = s.v.reason, d.decided_by = s.v.decided_by, d.decided_at = s.v.decided_at, "
          "d.data = s.v.data "
          "WHERE s.v.rule != 'form_terms.wikidata' OR d.rule = 'form_terms.wikidata' "
          "WHEN NOT MATCHED THEN INSERT s.v", {"docs": docs[n:n + 100]})


def wikidata(args):
    if args.all:
        works = q("SELECT m.work_id AS id, m.display_title AS title, m.author, m.author_id, m.form_class, "
                  "m.ids.openlibrary AS ol FROM booklist.mart.works_current AS m WHERE m.ids.openlibrary IS VALUED")
    else:
        a = WX.our_author(args.author)
        works = q("SELECT m.work_id AS id, m.display_title AS title, m.author, m.author_id, m.form_class, "
                  "m.ids.openlibrary AS ol FROM booklist.mart.works_current AS m USE KEYS $k",
                  {"k": [w["id"] for w in a["works"]]})
        works = [w for w in works if w.get("ol")]
    http = requests.Session()
    http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
    qids = " ".join(f"wd:{x}" for x in BY_QID)
    by_ol, docs, conflicts = {w["ol"]: w for w in works}, [], []
    ols = sorted(by_ol)
    hits = {}
    for n in range(0, len(ols), 100):
        chunk = ols[n:n + 100]
        rows = WX.sparql(f"form-terms:{WX.digest(chunk)}", """SELECT ?ol ?w ?t ?p WHERE {
  VALUES ?ol { %s } VALUES ?t { %s } ?w wdt:P648 ?ol .
  { ?w wdt:P7937 ?t BIND("P7937" AS ?p) } UNION { ?w wdt:P31 ?t BIND("P31" AS ?p) }
  UNION { ?w wdt:P136 ?t BIND("P136" AS ?p) } }""" % (" ".join(f'"{x}"' for x in chunk), qids), http)
        for r in rows:
            hits.setdefault(r["ol"], set()).add((r["w"].rsplit("/", 1)[-1], r["t"].rsplit("/", 1)[-1], r["p"]))
    for ol, hs in sorted(hits.items()):
        w = by_ol[ol]
        terms = {}
        for item, t, p in hs:
            terms.setdefault(BY_QID[t], []).append(f"{item} {p}")
        for term, via in sorted(terms.items()):
            if term in SKIP_FROM_WIKIDATA:
                continue
            docs.append(decision(w, term, "form_terms.wikidata", f"Wikidata {', '.join(sorted(via))} = {VOCAB[term]['wikidata']}",
                                 "rule", source="wikidata"))
        if w.get("form_class") == "novel" and "short_story_collection" in terms and "novel" not in terms:
            conflicts.append(f"{w['title']} ({w['author']}): form_class novel, Wikidata short story collection")
    print(f"{len(works)} works with an Open Library ID; {len(hits)} with a Wikidata form term; {len(docs)} terms")
    counts = {}
    for d in docs:
        counts[d["v"]["data"]["term"]] = counts.get(d["v"]["data"]["term"], 0) + 1
    for t, c in sorted(counts.items(), key=lambda x: -x[1]):
        print(f"  {t}: {c}")
    print(f"conflicts with form_class: {len(conflicts)}")
    for c in conflicts:
        print(f"  {c}")
    if not args.dry_run and docs:
        save(docs)
        print("saved:", bv_works.refresh(work_ids={d["v"]["work_id"] for d in docs}, quiet=True))


def assign(args, status):
    w = find_work(args.work, args.author)
    docs = [decision(w, t.strip(), "form_terms.assigned", args.reason or "", args.by, status, source="assigned")
            for t in args.terms.split(",") if t.strip()]
    save(docs)
    bv_works.refresh(work_ids={w["id"]}, quiet=True)
    for d in docs:
        print(f"{d['v']['status']}: {d['k']} ({w['title']}, {w['author']})")


def show(term):
    rows = q("SELECT d.title, d.data.term, d.rule, d.status, d.reason FROM booklist.ops.decisions AS d "
             "WHERE d.kind = 'form_term' AND d.status IS VALUED ORDER BY d.title, d.data.term")
    for r in rows:
        if not term or r["term"] == term:
            print(f"{r['status']:9} {r['term']:24} {r['title'][:40]:40} {r['rule']}: {(r['reason'] or '')[:80]}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("vocab")
    wd = sub.add_parser("wikidata")
    g = wd.add_mutually_exclusive_group(required=True)
    g.add_argument("--author")
    g.add_argument("--all", action="store_true")
    wd.add_argument("--dry-run", action="store_true")
    for name in ("assign", "remove"):
        p = sub.add_parser(name)
        p.add_argument("--work", required=True)
        p.add_argument("--author", required=True)
        p.add_argument("--terms", required=True)
        p.add_argument("--reason", required=(name == "assign"))
        p.add_argument("--by", default="owner")
    ls = sub.add_parser("list")
    ls.add_argument("--term")
    args = ap.parse_args()
    if args.cmd == "vocab":
        for k, v in VOCAB.items():
            print(f"{k:24} {v['label']:24} {v.get('wikidata') or '':10} broader: {v.get('broader') or '-'}\n"
                  f"{'':24} {v.get('definition') or ''}")
        return
    R.DB["host"] = R.data_api_host()
    if args.cmd == "wikidata":
        wikidata(args)
    elif args.cmd == "assign":
        assign(args, "accepted")
    elif args.cmd == "remove":
        assign(args, "rejected")
    else:
        show(args.term)


if __name__ == "__main__":
    main()
