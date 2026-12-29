#!/usr/bin/env python3
"""Confirm proposed records in a reference set (ops.reference).

    python pipelines/reference_confirm.py --set authors-most-works --clean
    python pipelines/reference_confirm.py --set authors-most-works --author "Philip Roth" --author "Jane Austen"
    python pipelines/reference_confirm.py --set authors-most-works --clean --dry-run

--clean takes every proposed author whose latest golden record (vault.golden)
has no findings about our links, source errors or names; other identities
(pen names) are allowed. A confirmed record is the expected answer: later
runs of author_xref.py with --reference compare with it and never replace it.
"""
import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_flow as R  # noqa: E402
from author_xref import kind  # noqa: E402

BLOCKING = {"link", "source", "name", "reference"}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", required=True, help="reference set name")
    ap.add_argument("--author", action="append", default=[], help="author name (repeatable)")
    ap.add_argument("--clean", action="store_true", help="every proposed author with no blocking findings")
    ap.add_argument("--note", default="", help="reason, kept with each confirmation")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if not (args.author or args.clean):
        ap.error("give --author or --clean")
    R.DB["host"] = R.data_api_host()
    rows = R.query_direct(
        "SELECT META(r).id AS k, r.name, r.status, r.author_id FROM booklist.ops.reference AS r "
        "WHERE r.`set` = $s ORDER BY r.n_works DESC, r.name", {"s": args.set})
    golden = {g["author_id"]: g for g in R.query_direct(
        "SELECT RAW g FROM booklist.vault.golden AS g USE KEYS $k",
        {"k": [f"author:{r['author_id']}" for r in rows]})}
    picked, skipped = [], []
    for r in rows:
        if r["status"] != "proposed":
            continue
        notes = (golden.get(r["author_id"]) or {}).get("findings", [])
        blocking = [n for n in notes if kind(n["text"] if isinstance(n, dict) else n) in BLOCKING]
        if r["name"] in args.author or (args.clean and not blocking):
            picked.append(r)
        elif args.clean:
            skipped.append((r["name"], len(blocking)))
    missing = set(args.author) - {r["name"] for r in rows}
    if missing:
        sys.exit(f"not in set {args.set}: {', '.join(sorted(missing))}")
    print(f"confirming {len(picked)}: " + ", ".join(r["name"] for r in picked))
    if skipped:
        print(f"left proposed {len(skipped)}: " + ", ".join(f"{n} ({c})" for n, c in skipped))
    if args.dry_run or not picked:
        return
    when = datetime.now(timezone.utc).isoformat(timespec="seconds")
    R.query_direct(
        "UPDATE booklist.ops.reference AS r USE KEYS $k SET r.status = 'confirmed', r.confirmed_at = $t, "
        "r.confirmed_by = 'owner', r.confirmed_how = $how, r.confirm_note = $note WHERE r.status = 'proposed'",
        {"k": [r["k"] for r in picked], "t": when, "note": args.note,
         "how": "clean: no findings on our links, sources or names" if args.clean and not args.author
         else "named by the owner"})
    print("done")


if __name__ == "__main__":
    main()
