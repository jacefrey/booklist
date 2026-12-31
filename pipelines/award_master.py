#!/usr/bin/env python3
"""Master the awards: build award, category, cycle and stage records from the awards
registry (awards.yaml) and the Master v2 award rows.

    python pipelines/award_master.py [--registry FILE] [--dry-run] [--review FILE]

Rules in windmill/f/booklist/award_master.py. Writes core.awards, core.award_categories,
core.award_cycles and core.award_stages. Rerunnable: records are keyed, a stage record keeps
evidence other sources put on it, and a record exists only while Master v2 or an accepted
decision (ops.decisions, kinds award_stage_add and award_stage_remove) says so. --review writes a plain-text summary.
"""
import argparse
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import award_master as AM  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402

CORE = "booklist.core"
# The indexed field (config.yaml) that lists a collection's records.
INDEXED = {"awards": "`key`", "award_categories": "award_id", "award_cycles": "category_id",
           "award_stages": "cycle_id"}


def read(reg):
    lists = {r["id"]: r["name"] for r in AX.q(
        f"SELECT META(l).id, l.name FROM {CORE}.lists l WHERE l.name IS NOT MISSING")}
    wanted = {AM.norm_list_name(n) for a in reg["awards"].values() for n in a.get("lists", [])}
    lists = {k: v for k, v in lists.items() if AM.norm_list_name(v) in wanted}
    rows = AX.q(f"SELECT META(a).id, a.list_id, a.work_id, a.`year`, a.class_raw, a.tier, a.votes, a.points_raw "
                f"FROM {CORE}.appearances a WHERE a.work_id IS NOT MISSING AND a.list_id IN $ids",
                {"ids": list(lists)})
    return lists, rows


# Fields other steps own (award_reconcile.py), kept when a record is rebuilt.
KEEP = {"awards": ("wikidata", "wikidata_how"), "award_categories": ("wikidata", "wikidata_how"),
        "award_cycles": ("announced",)}


def decisions():
    return AX.q("SELECT META(d).id AS k, d.kind, d.data, d.reason FROM booklist.ops.decisions AS d "
                "WHERE d.kind IN ['award_stage_add', 'award_stage_remove'] AND d.status = 'accepted'")


def write(out):
    for coll in ("awards", "award_categories", "award_cycles"):
        kept = {r["k"]: r["v"] for r in AX.q(
            f"SELECT META(x).id AS k, x AS v FROM {CORE}.{coll} x WHERE x.{INDEXED[coll]} IS NOT MISSING")}
        docs = [{"k": k, "v": {**v, **{f: kept[k][f] for f in KEEP[coll] if k in kept and kept[k].get(f)}}}
                for k, v in out[coll].items()]
        for n in range(0, len(docs), 200):
            AX.q(f"UPSERT INTO {CORE}.{coll} (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
                 {"docs": docs[n:n + 200]})
        stale = [k for k in AX.q(f"SELECT RAW META(x).id FROM {CORE}.{coll} x WHERE x.{INDEXED[coll]} IS NOT MISSING")
                 if k not in out[coll]]
        if stale:
            AX.q(f"DELETE FROM {CORE}.{coll} USE KEYS $k", {"k": stale})

    new = out["award_stages"]
    have = AX.q(f"SELECT META(s).id AS k, s.sources FROM {CORE}.award_stages s WHERE s.cycle_id IS NOT MISSING")
    have = {h["k"]: h["sources"] or {} for h in have}
    docs, drop = [], []
    for k, v in new.items():
        others = {s: e for s, e in have.get(k, {}).items() if s not in ("master_v2", "decision")}
        docs.append({"k": k, "v": {**v, "sources": {**others, **v["sources"]}}})
    # A record exists because Master v2 or a decision says so; other sources' evidence on it
    # doesn't keep it (their claims stay in vault.award_claims and the findings).
    drop = [k for k in have if k not in new]
    for n in range(0, len(docs), 200):
        AX.q(f"UPSERT INTO {CORE}.award_stages (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
             {"docs": docs[n:n + 200]})
    if drop:
        AX.q(f"DELETE FROM {CORE}.award_stages USE KEYS $k", {"k": drop})
    return len(docs), len(drop)


def review(out, n_rows):
    lines = [f"{n_rows} Master v2 award rows -> {len(out['award_stages'])} stage records, "
             f"{len(out['award_cycles'])} cycles, {len(out['award_categories'])} categories, "
             f"{len(out['awards'])} awards", ""]
    for ak, a in sorted(out["awards"].items(), key=lambda x: x[1]["name"]):
        lines.append(f"{a['name']}  [{a['kind']}" + (f"; ended {a['ended']}" if a["ended"] else "") + "]")
        if a["names"]:
            lines.append("    names: " + "; ".join(
                n["name"] + (f" ({n.get('from', '')}–{n.get('to', '')})" if n.get("from") or n.get("to") else "")
                for n in a["names"]))
        for ck in a["categories"]:
            c = out["award_categories"][ck]
            counts = {}
            for s in out["award_stages"].values():
                if s["category_id"] == ck:
                    counts[s["stage"]] = counts.get(s["stage"], 0) + 1
            lines.append(f"    {c['name']}: cycles {c['first_cycle']}–{c['last_cycle']} ({c['n_cycles']}); "
                         + ", ".join(f"{st} {counts[st]}" for st in ("winner", "shortlist", "longlist", "honor")
                                     if st in counts)
                         + (" [one-off]" if c["one_off"] else "")
                         + (f" [winners also win {c['implies'].rsplit(':', 1)[1]}]" if c["implies"] else "")
                         + (" [winner = most votes]" if c["winner_rule"] == "most_votes" else ""))
    if out["problems"]:
        lines += ["", "Problems:"] + [f"  {p}" for p in out["problems"]]
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--registry", type=Path, default=HERE / "awards.yaml")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--review", metavar="FILE")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    reg = yaml.safe_load(args.registry.read_text())
    lists, rows = read(reg)
    out = AM.build(reg, lists, rows, decisions())
    text = review(out, len(rows))
    print(text, end="")
    if args.review:
        Path(args.review).write_text(text)
    if not args.dry_run:
        n, d = write(out)
        print(f"wrote {n} stage records, removed {d}")


if __name__ == "__main__":
    main()
