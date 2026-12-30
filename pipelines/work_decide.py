#!/usr/bin/env python3
"""Turn work findings (work_xref.py) into decisions, by explicit rules.

    python pipelines/work_decide.py --author "Philip Roth" [--dry-run]
    python pipelines/work_decide.py year --work WORK_ID --value 1865 \
        --evidence wikidata:Q92640 --reason "Wikidata Q92640 ... gives 1865"

    python pipelines/work_decide.py relink --work WORK_ID --to OL19549764W \
        --evidence isbndb:9781435122963 --reason "..."

    python pipelines/work_decide.py title --work WORK_ID --value "Goodbye, Columbus" \
        [--subtitle "and Five Short Stories"] --evidence ... --reason "..."

The title command records an owner's display-title decision (kind
work_title, key work_title:<work_id>), with an optional subtitle; it
outranks the editions' consensus and every source.

The relink command records a work_relink decision: the hub's Open Library
work ID changes from its current one to --to. The apply_decisions flow's
relink_works step writes it to core.works (keeping the old ID in
ids.openlibrary_was); the command runs that step, then refreshes the work.

The year command records an owner's first-publication-year decision for one
work (kind work_year, key work_year:<work_id>), with the evidence it rests
on, and refreshes the work's computed satellites. Use it where the rules in
bv_works.py leave a year null or wrong; a decision outranks every source.

Reads the golden work records work_xref.py saved for the author (and the
Wikidata records in the vault) and writes accepted decisions to
ops.decisions, keyed by the finding, then refreshes those works' computed
satellites and mart rows (bv_works.py).

Rules
- form, ours "novel": Wikidata's work item (the one our work is, not a part
  of it) is a collection (form "short story collection", or it lists two or
  more parts with "has part"), and Open Library's subjects say short
  stories too, or the item lists its parts. Decision work_form = "stories".
  A collection is not a novel because its title piece is one; its parts
  are works of their own (vault.composition).
- form, ours "stories", Wikidata "novel": not decided by rule (whether a
  story cycle is a novel is our call); left open.
"""
import argparse
import sys

import yaml
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
import author_xref as AX  # noqa: E402
import bv_works  # noqa: E402
import run_flow as R  # noqa: E402
import work_xref as WX  # noqa: E402

q, now = AX.q, AX.now
COLLECTION = {"Q1279564"}  # short story collection


def record_year(work_id, value, evidence, reason, dry=False):
    w = q("SELECT META(w).id AS id, w.title, w.author_id, w.first_pub_year FROM booklist.core.works AS w "
          "USE KEYS $k", {"k": [work_id]})
    if not w:
        raise SystemExit(f"no work {work_id}")
    w = w[0]
    cur = q("SELECT RAW m.first_pub_year FROM booklist.mart.works_current AS m USE KEYS $k", {"k": [work_id]})
    doc = {"k": f"work_year:{work_id}", "v": {
        "type": "decision", "kind": "work_year", "entity": "work", "work_id": work_id, "author_id": w["author_id"],
        "data": {"value": value, "was": cur[0] if cur else w["first_pub_year"], "work_id": work_id,
                 "evidence": evidence, "wikidata": [e.split(":", 1)[1] for e in evidence if e.startswith("wikidata:")]},
        "rule": "work_decide.year", "reason": reason, "status": "accepted", "decided_by": "owner",
        "decided_at": AX.now(), "finding": f"{w['title']}: first-publication year left "
                                          f"{'null' if not cur or cur[0] is None else cur[0]} by bv_works"}}
    print(f"{w['title']}: {doc['v']['data']['was']} -> {value} ({reason})")
    if not dry:
        AX.save_decisions([doc])
    return doc


def record_title(work_id, value, subtitle, evidence, reason, dry=False):
    w = q("SELECT META(w).id AS id, w.title, w.author_id FROM booklist.core.works AS w USE KEYS $k", {"k": [work_id]})
    if not w:
        raise SystemExit(f"no work {work_id}")
    w = w[0]
    cur = q("SELECT RAW m.display_title FROM booklist.mart.works_current AS m USE KEYS $k", {"k": [work_id]})
    doc = {"k": f"work_title:{work_id}", "v": {
        "type": "decision", "kind": "work_title", "entity": "work", "work_id": work_id, "author_id": w["author_id"],
        "data": {"value": value, "subtitle": subtitle, "was": cur[0] if cur else w["title"], "work_id": work_id,
                 "evidence": evidence},
        "rule": "work_decide.title", "reason": reason, "status": "accepted", "decided_by": "owner",
        "decided_at": AX.now(), "finding": f"{w['title']}: display title"}}
    print(f"{w['title']}: {doc['v']['data']['was']} -> {value}" + (f" / {subtitle}" if subtitle else "") + f" ({reason})")
    if not dry:
        AX.save_decisions([doc])
    return doc


def record_relink(work_id, to, evidence, reason, dry=False):
    w = q("SELECT META(w).id AS id, w.title, w.author_id, w.ids FROM booklist.core.works AS w USE KEYS $k",
          {"k": [work_id]})
    if not w:
        raise SystemExit(f"no work {work_id}")
    w = w[0]
    frm = (w.get("ids") or {}).get("openlibrary")
    if frm == to:
        raise SystemExit(f"{w['title']} is already linked to {to}")
    doc = {"k": f"work_relink:{work_id}", "v": {
        "type": "decision", "kind": "work_relink", "entity": "work", "work_id": work_id, "author_id": w["author_id"],
        "data": {"scheme": "openlibrary", "from": frm, "to": to, "work_id": work_id, "evidence": evidence},
        "rule": "work_decide.relink", "reason": reason, "status": "accepted", "decided_by": "owner",
        "decided_at": AX.now(), "finding": f"{w['title']}: linked to Open Library {frm}, a different book"}}
    print(f"{w['title']}: Open Library {frm} -> {to} ({reason})")
    if not dry:
        AX.save_decisions([doc])
        flow = yaml.safe_load((HERE / "windmill/f/booklist/apply_decisions.flow/flow.yaml").read_text())
        step = next(m for m in flow["value"]["modules"] if m["id"] == "relink_works")
        q(step["value"]["input_transforms"]["statement"]["value"])  # the flow's own statement, run here
    return doc


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "relink":
        ap = argparse.ArgumentParser(prog="work_decide.py relink", description="Relink a work to an Open Library work.")
        ap.add_argument("--work", required=True)
        ap.add_argument("--to", required=True, help="Open Library work ID, e.g. OL19549764W")
        ap.add_argument("--evidence", required=True, action="append")
        ap.add_argument("--reason", required=True)
        ap.add_argument("--dry-run", action="store_true")
        args = ap.parse_args(sys.argv[2:])
        R.DB["host"] = R.data_api_host()
        record_relink(args.work, args.to, args.evidence, args.reason, args.dry_run)
        if not args.dry_run:
            print("refreshed:", bv_works.refresh(work_ids={args.work}, quiet=True))
        return
    if len(sys.argv) > 1 and sys.argv[1] == "title":
        ap = argparse.ArgumentParser(prog="work_decide.py title", description="Record a work's display title.")
        ap.add_argument("--work", required=True)
        ap.add_argument("--value", required=True)
        ap.add_argument("--subtitle", help="the display subtitle, if any")
        ap.add_argument("--evidence", required=True, action="append")
        ap.add_argument("--reason", required=True)
        ap.add_argument("--dry-run", action="store_true")
        args = ap.parse_args(sys.argv[2:])
        R.DB["host"] = R.data_api_host()
        record_title(args.work, args.value, args.subtitle, args.evidence, args.reason, args.dry_run)
        if not args.dry_run:
            print("refreshed:", bv_works.refresh(work_ids={args.work}, quiet=True))
        return
    if len(sys.argv) > 1 and sys.argv[1] == "year":
        ap = argparse.ArgumentParser(prog="work_decide.py year", description="Record a first-publication year.")
        ap.add_argument("--work", required=True, action="append", help="work ID (repeat for several)")
        ap.add_argument("--value", required=True, type=int)
        ap.add_argument("--evidence", required=True, action="append", help="e.g. wikidata:Q92640 (repeatable)")
        ap.add_argument("--reason", required=True)
        ap.add_argument("--dry-run", action="store_true")
        args = ap.parse_args(sys.argv[2:])
        R.DB["host"] = R.data_api_host()
        for wid in args.work:
            record_year(wid, args.value, args.evidence, args.reason, args.dry_run)
        if not args.dry_run:
            print("refreshed:", bv_works.refresh(work_ids=set(args.work), quiet=True))
        return
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--author", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    author = WX.our_author(args.author)
    works = {w["id"]: w for w in author["works"]}
    golden = q("SELECT RAW g FROM booklist.vault.golden AS g USE KEYS $k", {"k": [f"work:{i}" for i in works]})
    t, decisions, held = now(), [], []
    for g in golden:
        w = works.get(g["work_id"]) or {}
        for f in g.get("findings", []):
            if f["check"] != "form":
                continue
            d = f.get("data") or {}
            wd = (g.get("ids") or {}).get("wikidata") or []
            parts = g.get("parts") or []
            subjects = " ".join(w.get("subjects") or []).lower()
            if d.get("ours") == "novel" and len(wd) == 1 and set(d.get("wikidata") or []) <= COLLECTION | {"Q7725634"} \
                    and set(d.get("wikidata") or []) & COLLECTION and (len(parts) >= 2 or "short stories" in subjects):
                why = (f"Wikidata {wd[0].split(':', 1)[1]} is a short story collection"
                       + (f" with {len(parts)} parts ({', '.join(p['title'] + ': ' + ', '.join(p['form']) for p in parts)})"
                          if parts else "")
                       + ("; Open Library's subjects say short stories" if "short stories" in subjects else ""))
                decisions.append({"k": f["key"], "v": {
                    "type": "decision", "kind": "work_form", "status": "accepted", "entity": "work",
                    "author_id": author["id"], "work_id": g["work_id"], "finding": f["text"], "check": "form",
                    "data": {"work_id": g["work_id"], "value": "stories", "was": "novel", "parts": parts},
                    "reason": why, "rule": "work_decide.form_collection", "decided_by": "owner", "decided_at": t}})
            else:
                held.append(f"{g['title']}: {f['text']}")
    print(f"{author['name']}: {len(decisions)} decisions")
    for d in decisions:
        print(f"  {d['k']}: {d['v']['data']['was']} -> {d['v']['data']['value']}\n      {d['v']['reason']}")
    print(f"left open: {len(held)}")
    for h in held:
        print(f"  {h}")
    if not args.dry_run and decisions:
        AX.save_decisions(decisions)  # a rule never overrides a decision the owner rejected
        print("saved:", bv_works.refresh(work_ids={d["v"]["work_id"] for d in decisions}, quiet=True))


if __name__ == "__main__":
    main()
