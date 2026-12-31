#!/usr/bin/env python3
"""Reconcile the awards with Wikidata: IDs for awards and categories, Wikidata's evidence on our
stage records, and findings where the two disagree.

    python pipelines/award_reconcile.py [--registry FILE] [--dry-run] [--review FILE] [--max-age-days N]

Rules in windmill/f/booklist/award_reconcile.py. Run after award_master.py. Writes `wikidata` and
`wikidata_how` on core.awards and core.award_categories, `sources.wikidata` on core.award_stages
(replaced on each run for the categories it checks), and findings in ops.award_checks
(award_check:<category>:<work_id>:<verdict>:<cycle or statement>; findings of earlier runs in
those categories that no longer hold are removed, findings with a decision are kept).
Wikidata answers are cached in the vault (wdq:award-...). Ends by queuing the corrections and
additions for Wikidata and Open Library (award_upstream.py).
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

import requests
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import award_reconcile as AR  # noqa: E402
from f.booklist import booklist_common as C  # noqa: E402
from f.booklist import vault_sources as V  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402

CORE = "booklist.core"

LABELS_Q = """SELECT ?name ?item (GROUP_CONCAT(DISTINCT ?tl; separator="|") AS ?types)
  (GROUP_CONCAT(DISTINCT ?gl; separator="|") AS ?groups) WHERE {
 VALUES ?name { %s }
 ?item rdfs:label|skos:altLabel ?name .
 OPTIONAL { ?item wdt:P31 ?t . ?t rdfs:label ?tl FILTER(LANG(?tl)="en") }
} GROUP BY ?name ?item"""

STMTS_Q = """SELECT ?st ?kind ?x ?xLabel ?human ?year ?work ?workLabel ?ol ?pol ?authorLabel WHERE {
 { ?x p:P166 ?st . ?st ps:P166 wd:%(q)s . BIND("winner" AS ?kind) }
 UNION { ?x p:P1411 ?st . ?st ps:P1411 wd:%(q)s . BIND("nominated" AS ?kind) }
 OPTIONAL { ?st pq:P585 ?t . BIND(YEAR(?t) AS ?year) }
 OPTIONAL { ?st pq:P1686 ?forwork }
 BIND(COALESCE(?forwork, ?x) AS ?work)
 OPTIONAL { ?x wdt:P31 wd:Q5 . BIND(true AS ?human) }
 OPTIONAL { ?work wdt:P648 ?ol }
 OPTIONAL { ?work wdt:P629 ?parent . ?parent wdt:P648 ?pol }
 OPTIONAL { ?work wdt:P50 ?au . ?au rdfs:label ?authorLabel FILTER(LANG(?authorLabel)="en") }
 OPTIONAL { ?work rdfs:label ?workLabel FILTER(LANG(?workLabel)="en") }
 OPTIONAL { ?x rdfs:label ?xLabel FILTER(LANG(?xLabel)="en") }
}"""


def works_maps():
    works = {r["id"]: r for r in AX.q(
        "SELECT META(m).id, m.display_title AS title, m.author, m.author_id, m.ids FROM booklist.mart.works_current m "
        "WHERE m.author_id IS NOT MISSING")}
    by_ol, by_qid, by_title = {}, {}, {}
    for wid, w in works.items():
        ids = w.get("ids") or {}
        for k in ("openlibrary", "booklist_v2"):
            if ids.get(k):
                by_ol.setdefault(ids[k], wid)
        if ids.get("wikidata"):
            by_qid.setdefault(ids["wikidata"], wid)
        by_title.setdefault(AR.norm_title(w.get("title")), []).append(wid)
    for r in AX.q("SELECT r.hub, r.identifier FROM booklist.vault.represents AS r "
                  "WHERE r.hub LIKE 'work:%' AND r.identifier LIKE 'wikidata:%'"):
        by_qid.setdefault(r["identifier"][9:], r["hub"][5:])
    return works, by_ol, by_qid, by_title


def write(reg, awards, cats, evidence, checked_cats, findings, dry):
    if dry:
        return
    for ak in reg["awards"]:
        v = awards.get(ak) or {}
        AX.q(f"UPDATE {CORE}.awards USE KEYS $k SET wikidata = $q, wikidata_how = $h",
             {"k": f"award:{ak}", "q": v.get("qid"), "h": v.get("how")})
        for ck in reg["awards"][ak]["categories"]:
            v = cats.get((ak, ck)) or {}
            AX.q(f"UPDATE {CORE}.award_categories USE KEYS $k SET wikidata = $q, wikidata_how = $h",
                 {"k": f"award_category:{ak}:{ck}", "q": v.get("qid"), "h": v.get("how")})
    for cid in checked_cats:
        AX.q(f"UPDATE {CORE}.award_stages s UNSET s.sources.wikidata "
             "WHERE s.cycle_id LIKE $p AND s.sources.wikidata IS NOT MISSING",
             {"p": "award_cycle:" + cid.split(":", 1)[1] + ":%"})
    docs = [{"k": k, "e": ev} for k, ev in sorted(evidence.items())]
    for n in range(0, len(docs), 200):
        AX.q(f"MERGE INTO {CORE}.award_stages AS s USING $docs AS d ON KEY d.k "
             "WHEN MATCHED THEN UPDATE SET s.sources.wikidata = d.e", {"docs": docs[n:n + 200]})
    keep = {}
    for f in findings:
        tail = (f["wikidata"] or {}).get("statement") or f["ours"][0]["cycle"]
        k = f"award_check:{f['category_id'].split(':', 1)[1]}:{f['work_id']}:{f['verdict']}:{tail}"
        keep[k] = {"type": "award_check", "source": "wikidata", **f, "status": "open", "checked_at": AX.now()}
    have = {r["k"]: r for r in AX.q(
        "SELECT META(c).id AS k, c.status, c.decision FROM booklist.ops.award_checks c "
        "WHERE c.category_id IN $c AND (c.source IS MISSING OR c.source = 'wikidata')", {"c": list(checked_cats)})}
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


def review(reg, awards, cats, problems, per_cat, findings, works):
    title = lambda wid: (works.get(wid) or {}).get("title") or wid  # noqa: E731
    lines = ["Wikidata IDs"]
    for ak, a in sorted(reg["awards"].items(), key=lambda x: x[1]["name"]):
        v = awards.get(ak)
        lines.append(f"  {a['name']}: {v['qid'] + ' (' + v['how'] + ')' if v else '-'}")
        for ck, c in a["categories"].items():
            v = cats.get((ak, ck))
            lines.append(f"      {c['name']}: {v['qid'] + ' (' + v['how'] + ')' if v else '-'}")
    if problems:
        lines += ["", "ID problems:"] + [f"  {p}" for p in problems]
    lines += ["", "Checks by category (Wikidata statements; our winners Wikidata doesn't confirm)"]
    for cid, counts in sorted(per_cat.items()):
        lines.append(f"  {cid.split(':', 1)[1]}: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for verdict in ("other_cycle", "other_stage", "missing", "unconfirmed"):
        fs = [f for f in findings if f["verdict"] == verdict]
        if not fs:
            continue
        lines += ["", f"{verdict} ({len(fs)})"]
        for f in sorted(fs, key=lambda f: (f["category_id"], f["ours"][0]["cycle"] if f["ours"] else "")):
            wd = f["wikidata"] or {}
            ours = "; ".join(f"{o['cycle']} {o['stage']}" for o in f["ours"]) or "none"
            lines.append(f"  {f['category_id'].split(':', 1)[1]}  {title(f['work_id'])}: ours {ours}"
                         + (f"; Wikidata {wd['year'] or '?'} {wd['kind']}" if wd else ""))
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--registry", type=Path, default=HERE / "awards.yaml")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--review", metavar="FILE")
    ap.add_argument("--max-age-days", type=int)
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    reg = yaml.safe_load(args.registry.read_text())
    http = requests.Session()
    http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
    rule = AX.rule("wdq:sparql")

    aw_names, ca_names = AR.search_names(reg)
    names = sorted({n for ns in list(aw_names.values()) + list(ca_names.values()) for n in ns})
    tag = hashlib.sha1("\n".join(names).encode()).hexdigest()[:12]
    rows = C.sparql(AX.q, f"award-labels-{tag}", LABELS_Q % " ".join(json.dumps(n) + "@en" for n in names),
                    http, rule, args.max_age_days)
    rows = [{"name": r["name"], "item": AR.qid(r["item"]), "types": r.get("types", "")} for r in rows]
    awards, cats, problems = AR.pick_ids(reg, rows)

    works, by_ol, by_qid, by_title = works_maps()
    evidence, findings, per_cat, checked = {}, [], {}, set()
    for (ak, ck), v in sorted(cats.items()):
        cid = f"award_category:{ak}:{ck}"
        srows = C.sparql(AX.q, f"award-stmts-{v['qid']}", STMTS_Q % {"q": v["qid"]}, http, rule,
                         args.max_age_days)
        ours = {r["k"]: r for r in AX.q(
            f"SELECT META(s).id AS k, s.work_id, s.cycle, s.stage FROM {CORE}.award_stages s "
            "WHERE s.cycle_id LIKE $p", {"p": f"award_cycle:{ak}:{ck}:%"})}
        ev, fs, counts = AR.check(cid, AR.statements(srows), ours, works, by_ol, by_qid, by_title)
        for k, e in ev.items():
            evidence.setdefault(k, []).extend(e)
        findings += fs
        per_cat[cid] = counts
        checked.add(cid)
    text = review(reg, awards, cats, problems, per_cat, findings, works)
    print(text, end="")
    if args.review:
        Path(args.review).write_text(text)
    write(reg, awards, cats, evidence, checked, findings, args.dry_run)
    if not args.dry_run:
        print(f"wrote IDs, evidence on {len(evidence)} stage records, {len(findings)} findings")
        # the corrections and additions this gives the sources (award_upstream.py)
        import award_upstream
        award_upstream.run(reg, argparse.Namespace(award=None, dry_run=False, review=None))


if __name__ == "__main__":
    main()
