#!/usr/bin/env python3
"""Turn work findings (work_xref.py) into decisions, by explicit rules.

    python pipelines/work_decide.py --author "Philip Roth" [--dry-run]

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


def main():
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
        q("UPSERT INTO booklist.ops.decisions (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": decisions})
        print("saved:", bv_works.refresh(work_ids={d["v"]["work_id"] for d in decisions}, quiet=True))


if __name__ == "__main__":
    main()
