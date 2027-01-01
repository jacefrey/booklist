#!/usr/bin/env python3
"""Queue corrections and additions for Wikidata and Open Library from the award work.

    python pipelines/award_upstream.py [--award KEY ...] [--dry-run] [--review FILE]

Rules in windmill/f/booklist/award_upstream.py. Run after award_master.py and award_reconcile.py
(whose findings and evidence it reads). Proposals go into ops.upstream (see upstream_queue.py),
which keeps the status and history of those already there. Nothing is sent.

Only categories with a source of rank official or press are used, and only for the cycles those
sources read. Works' Wikidata items come from the works mart, the vault's represents links, the
reconcile evidence and, for the rest, one Wikidata query by Open Library ID (cached in the vault as
wdq:award-upstream-...).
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
from f.booklist import award_master as AM  # noqa: E402
from f.booklist import award_upstream as AU  # noqa: E402
from f.booklist import booklist_common as C  # noqa: E402
from f.booklist import vault_sources as V  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402
import upstream_queue as U  # noqa: E402

OL_Q = """SELECT ?ol ?item WHERE { VALUES ?ol { %s } ?item wdt:P648 ?ol . }"""
# An item can be an edition (P31 version, edition or translation) of the work (P629): award
# statements belong on the work's item.
WORK_Q = """SELECT ?x ?work ?edition WHERE { VALUES ?x { %s }
 OPTIONAL { ?x wdt:P629 ?work } OPTIONAL { ?x wdt:P31 wd:Q3331189 . BIND(true AS ?edition) } }"""


def cycle_range(spec):
    out = []
    for part in str(spec).split(","):
        a, _, b = part.strip().partition("-")
        out += [str(y) for y in range(int(a), int(b or a) + 1)]
    return out


def chunks(xs, n):
    return [xs[i:i + n] for i in range(0, len(xs), n)]


def work_items(work_ids, records, http, rule):
    """{work_id: QID}"""
    ids = list(work_ids)
    out = {}
    for part in chunks(ids, 300):
        for m in AX.q("SELECT META(m).id AS id, m.ids FROM booklist.mart.works_current m USE KEYS $k", {"k": part}):
            if (m.get("ids") or {}).get("wikidata"):
                out[m["id"]] = m["ids"]["wikidata"]
    for r in AX.q("SELECT r.hub, r.identifier FROM booklist.vault.represents AS r "
                  "WHERE r.hub LIKE 'work:%' AND r.identifier LIKE 'wikidata:%'"):
        out.setdefault(r["hub"][5:], r["identifier"][9:])
    for rec in records:  # a statement on the work's own item (not on its author)
        for e in (rec.get("sources") or {}).get("wikidata") or []:
            if e.get("matched_by") in ("Open Library ID", "title and author") and e.get("item") == e.get("work_item"):
                out.setdefault(rec["work_id"], e["item"])
    rest = [w for w in ids if w not in out]
    ol = {}
    for part in chunks(rest, 300):
        for w in AX.q("SELECT META(w).id AS id, w.ids FROM booklist.core.works w USE KEYS $k", {"k": part}):
            if (w.get("ids") or {}).get("openlibrary"):
                ol[w["ids"]["openlibrary"]] = w["id"]
    for part in chunks(sorted(ol), 200):
        tag = hashlib.sha1("\n".join(part).encode()).hexdigest()[:12]
        rows = C.sparql(AX.q, f"award-upstream-ol-{tag}", OL_Q % " ".join(json.dumps(o) for o in part), http, rule)
        for r in rows:
            q = r["item"].rsplit("/", 1)[-1]
            out.setdefault(ol[r["ol"]], q)
    items = sorted(set(out.values()))
    work_of = {}
    for part in chunks(items, 300):
        tag = hashlib.sha1("\n".join(part).encode()).hexdigest()[:12]
        for r in C.sparql(AX.q, f"award-upstream-work-{tag}", WORK_Q % " ".join("wd:" + q for q in part), http, rule):
            x = r["x"].rsplit("/", 1)[-1]
            if r.get("work"):
                work_of[x] = r["work"].rsplit("/", 1)[-1]
            elif r.get("edition"):
                work_of.setdefault(x, None)  # an edition with no work: no item to state the award on
    return {w: work_of.get(q, q) for w, q in out.items() if work_of.get(q, q)}


def current_statement(entity, sid):
    """The statement with ID sid in an EntityData body, or None."""
    e = next(iter(((entity or {}).get("entities") or {}).values()), {}) if entity else {}
    for cs in (e.get("claims") or {}).values():
        for c in cs:
            if c.get("id") == sid:
                return c
    return None


def keep_citations(p, held):
    """Give a replacing award_fix the old statement's qualifiers and references, as Wikidata holds
    them now (entity JSON, at most a day old). A statement that is gone is held, not proposed."""
    d = p["v"]["data"]
    if p["v"]["kind"] != "award_fix":
        return p
    stats = {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}
    ident = f"wikidata:{d['item']}"
    rec = AX.load_records([ident], FETCHER, 1, stats).get(ident)
    if not rec or rec["status"] != 200:
        raise RuntimeError(f"Wikidata {d['item']} could not be read; not queuing a fix without its statement")
    claim = current_statement(rec["body"], d["statement"])
    qs = d.get("quickstatements") or []
    clash = []
    if claim and len(qs) > 1:
        _, pid, val = qs[1].split("|")[:3]
        e = next(iter((rec["body"].get("entities") or {}).values()), {})
        clash = [c["id"] for c in (e.get("claims") or {}).get(pid, [])
                 if c["id"] != d["statement"] and AU.qs_value(c.get("mainsnak") or {}) == val]
    out = AU.keep_citations(p, claim, clash)
    if out is None:
        held.append(f"Wikidata {d['item']} {d.get('label')}: statement {d['statement']} is no longer there")
    return out


FETCHER = None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--award", action="append", help="award key (default: every award with a backed source)")
    ap.add_argument("--registry", type=Path, default=HERE / "awards.yaml")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--review", metavar="FILE")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    run(yaml.safe_load(args.registry.read_text()), args)


def run(reg, args):
    """Also called at the end of award_reconcile.py (args: award, dry_run, review)."""
    global FETCHER
    FETCHER = FETCHER or AX.Fetcher()
    http = requests.Session()
    http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
    rule = AX.rule("wdq:sparql")

    props, held, lines = [], [], []
    for ak, award in reg["awards"].items():
        if args.award and ak not in args.award:
            continue
        backed = [s for s in award.get("sources", []) if s.get("rank") in AU.BACKED]
        for ck in sorted({s["category"] for s in backed}):
            regcat = award["categories"][ck]
            cid = f"award_category:{ak}:{ck}"
            covered = {}
            for s in (s for s in backed if s["category"] == ck):
                for c in cycle_range(s["cycles"]):
                    covered.setdefault(c, set()).update(s.get("stages") or AM.held(regcat, c))
            qid = (AX.q("SELECT RAW c.wikidata FROM booklist.core.award_categories c USE KEYS $k", {"k": [cid]})
                   or [None])[0]
            records = [dict(r, k=r["k"]) for r in AX.q(
                "SELECT META(s).id AS k, s.work_id, s.cycle, s.stage, s.sources FROM booklist.core.award_stages s "
                "WHERE s.cycle_id LIKE $p", {"p": f"award_cycle:{ak}:{ck}:%"})]
            urls = {}
            for r in records:
                b = AU.backing(r)
                if b and b[0].get("url"):
                    urls.setdefault(r["cycle"], b[0]["url"])
            name = f"{award['name']}" + ("" if len(award["categories"]) == 1 else f" ({regcat.get('name', ck)})")
            cat = {"id": cid, "qid": qid, "name": name, "urls": urls}
            work_ids = sorted({r["work_id"] for r in records if AU.backing(r)})
            qids = work_items(work_ids, records, http, rule)
            if qid:
                findings = AX.q("SELECT c.* FROM booklist.ops.award_checks c WHERE c.category_id = $c "
                                "AND c.source = 'wikidata'", {"c": cid})
                p, h, n = AU.wikidata(cat, records, findings, qids, covered, lambda c: AM.held(regcat, c),
                                      regcat.get("wikidata_misfiled"))
                props += p
                held += h
                kinds = {}
                for x in p:
                    kinds[x["v"]["kind"]] = kinds.get(x["v"]["kind"], 0) + 1
                lines.append(f"{name}: Wikidata {kinds or 'nothing'}; backed works with no Wikidata item: {n['no_item']}")
            else:
                lines.append(f"{name}: no Wikidata item for the category")

            # Open Library years of the backed works
            if True:
                first = {}
                for r in records:
                    if AU.backing(r):
                        first[r["work_id"]] = min(first.get(r["work_id"], r["cycle"]), r["cycle"])
                ws = {}
                for part in chunks(sorted(first), 300):
                    for w in AX.q("SELECT META(w).id AS id, w.ids, w.first_pub_year FROM booklist.core.works w "
                                  "USE KEYS $k", {"k": part}):
                        ws[w["id"]] = {"ol": (w.get("ids") or {}).get("openlibrary"), "ol_year": w.get("first_pub_year")}
                    for m in AX.q("SELECT META(m).id AS id, m.display_title, m.author, m.first_pub_year, m.sources "
                                  "FROM booklist.mart.works_current m USE KEYS $k", {"k": part}):
                        ws.setdefault(m["id"], {}).update(
                            work_id=m["id"], title=m["display_title"], author=m["author"], year=m.get("first_pub_year"),
                            year_source=(m.get("sources") or {}).get("first_pub_year"))
                for wid, c in sorted(first.items()):
                    if "title" not in ws.get(wid, {}):
                        continue
                    p, h = AU.ol_year(ws[wid], c, regcat.get("new_books"), name)
                    if p:
                        props.append(p)
                    if h:
                        held.append(h)

    # Open Library: works the award work established
    entries = AX.q("SELECT META(w).id AS k, w.* FROM booklist.ops.wanted_works w WHERE w.status = 'established'")
    by_ol = {}
    for part in chunks(sorted({e["new_work"]["work_id"] for e in entries if e.get("new_work")}), 300):
        for w in AX.q("SELECT META(w).id AS id, w.title, w.author, w.author_id, w.ids FROM booklist.core.works w "
                      "USE KEYS $k", {"k": part}):
            by_ol[w["id"]] = w
    ours_ol = {(w.get("ids") or {}).get("openlibrary") for w in by_ol.values()}
    for e in entries:
        w = by_ol.get((e.get("new_work") or {}).get("work_id"))
        if w and not (w.get("ids") or {}).get("openlibrary"):
            a = (AX.q("SELECT RAW a.ids.openlibrary FROM booklist.core.authors a USE KEYS $k", {"k": [w["author_id"]]})
                 or [None])[0]
            keys = [r["claim"] for r in e.get("reasons") or []]
            claims = AX.q("SELECT c.* FROM booklist.vault.award_claims c USE KEYS $k", {"k": keys})
            for c in claims:
                aw = reg["awards"].get((c.get("award_id") or "").split(":", 1)[-1]) or {}
                c["award_name"] = aw.get("name")
            props.append(AU.ol_add_work({"claims": claims}, {"work_id": w["id"], "title": w["title"],
                                                             "author": w["author"]}, {"ol": a}))
        p, h = AU.ol_merges(e, ours_ol - {None})
        props += p
        if h:
            held.append(h)

    props = list({p["k"]: p for p in reversed(props)}.values())[::-1]  # one per key: the first
    props = [p for p in props if keep_citations(p, held)]
    kinds = {}
    for p in props:
        k = f"{p['v']['source']}:{p['v']['kind']}"
        kinds[k] = kinds.get(k, 0) + 1
    print("\n".join(lines))
    print(f"proposals: {len(props)} {kinds}; left for review: {len(held)}")
    if args.review:
        with open(args.review, "w") as fh:
            for p in sorted(props, key=lambda p: p["k"]):
                fh.write(f"{p['k']}\n    {p['v']['text']}\n")
                for qs in p["v"]["data"].get("quickstatements") or []:
                    fh.write(f"    QS {qs}\n")
            fh.write(f"\nleft for review ({len(held)})\n" + "".join(f"  {h}\n" for h in held))
    if not args.dry_run:
        U.enqueue(props, by="award_upstream")
        print("queued")


if __name__ == "__main__":
    main()
