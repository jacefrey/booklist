#!/usr/bin/env python3
"""Computed satellites for authors (Business Vault) and the authors mart.

    python pipelines/bv_authors.py [--author NAME ...] [--dry-run] [--review FILE]
    python pipelines/bv_authors.py name --author NAME [--value NAME] [--sort "Family, Given"] --reason "..."

Rules in windmill/f/booklist/bv_authors.py. With no --author, refreshes
every author. --review writes a plain-text listing of the values and where
each came from.

The name command records an owner's decision (kind author_name, key
author_name:<author_id>) giving the display name, the sort name or both; it
outranks every source. It refreshes that author afterwards.
"""
import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import bv_authors as BA  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402


def review(sats, authors):
    lines = []
    show = lambda v: (v["date"] if isinstance(v, dict) and "date" in v else v)  # noqa: E731
    for a in sorted(authors, key=lambda a: sats["author_name"][a["id"]][0]["sort_name"]["value"] or ""):
        n = sats["author_name"][a["id"]][0]
        life = sats["author_life"][a["id"]][0]
        ids = sats["author_ids"][a["id"]][0]
        lines.append(f"{n['sort_name']['value']}  [{n['display_name']['source']}"
                     + (f"; lists say {a['name']}" if n["display_name"]["value"] != a["name"] else "") + "]")
        lines.append(f"    {show(life['born']['value']) or '?'} - {show(life['died']['value']) or ''}"
                     f"  ({life['born']['source'] or life['born']['reason']})"
                     + ("  DISPUTED" if "disagree" in life["born"]["reason"] + life["died"]["reason"]
                        or "another year" in life["born"]["reason"] + life["died"]["reason"] else ""))
        if n["description"]["value"]:
            lines.append(f"    {n['description']['value']}")
        lines.append("    ids: " + ", ".join(f"{s} {len(v)}" for s, v in (ids["ids"]["value"] or {}).items())
                     + (f"; conflicting: {', '.join(ids['ids_conflicting']['value'])}"
                        if ids["ids_conflicting"]["value"] else "")
                     + (f"; WIKIDATA SHARED with {len(ids['wikidata_shared_with']['value'])} other"
                        + (" (not used)" if "not used" in ids["wikidata_shared_with"]["reason"] else "")
                        if ids["wikidata_shared_with"]["value"] else ""))
    return "\n".join(lines) + "\n"


def record_name(name, value, sort, reason):
    a = AX.find_author(name)
    doc = {"k": f"author_name:{a['id']}", "v": {
        "type": "decision", "kind": "author_name", "entity": "author", "author_id": a["id"],
        "data": {"value": value or a["name"], "sort": sort, "was": a["name"], "author_id": a["id"]},
        "rule": "bv_authors.owner", "reason": reason, "status": "accepted", "decided_by": "owner",
        "decided_at": AX.now(), "finding": f"{a['name']}: display and sort name"}}
    AX.save_decisions([doc])
    print(f"{a['name']}: {value or a['name']}" + (f" (sorted as {sort})" if sort else ""))
    return a["id"]


def main():
    R.DB["host"] = R.data_api_host()
    BA.use(AX.q, AX.rule("wdq:sparql"))
    if len(sys.argv) > 1 and sys.argv[1] == "name":
        ap = argparse.ArgumentParser(prog="bv_authors.py name")
        ap.add_argument("--author", required=True)
        ap.add_argument("--value")
        ap.add_argument("--sort")
        ap.add_argument("--reason", required=True)
        args = ap.parse_args(sys.argv[2:])
        aid = record_name(args.author, args.value, args.sort, args.reason)
        r = BA.refresh({aid}, quiet=True)
        print("refreshed:", r["versions"])
        return
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--author", action="append")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--review", metavar="FILE")
    args = ap.parse_args()
    ids = {AX.find_author(n)["id"] for n in args.author} if args.author else None
    r = BA.refresh(ids, args.dry_run)
    if args.review:
        authors = BA.hubs(ids)
        Path(args.review).write_text(review(r["sats"], authors))


if __name__ == "__main__":
    main()
