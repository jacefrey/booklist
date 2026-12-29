#!/usr/bin/env python3
"""Computed satellites for works (Business Vault), and the current-state mart.

    python pipelines/bv_works.py --all [--dry-run] [--changes FILE] [--propose]
    python pipelines/bv_works.py --author "Philip Roth" [--dry-run]

The rules and their documentation are in windmill/f/booklist/bv_works.py,
which Windmill runs as the last step of apply_decisions. This is its command
line, and refresh() for the tools that record decisions (form_terms.py,
work_decide.py, author_decide.py), over the Data API.
"""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import bv_works as B  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402

RULES = B.RULES


def refresh(all_=False, author=None, work_ids=None, dry=False, quiet=False, changes_out=None, propose=False):
    """Recompute the satellites and mart rows for these works, so the mart follows a decision at once."""
    if not R.DB["host"]:
        R.DB["host"] = R.data_api_host()
    B.use(AX.q, AX.rule("wdq:sparql"))
    aid = AX.find_author(author)["id"] if author else None

    def enqueue(props):
        import upstream_queue as U
        U.enqueue(props, by="bv_works")

    out = B.refresh(all_, aid, work_ids, dry=dry, quiet=quiet, propose=enqueue if propose else None)
    if changes_out:
        Path(changes_out).write_text(json.dumps(out.get("conflicts") or [], indent=1, ensure_ascii=False))
    return {k: out[k] for k in ("versions", "mart") if k in out}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--author")
    g.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--changes", metavar="FILE", help="write the works whose year differs from v2 (JSON)")
    ap.add_argument("--propose", action="store_true",
                    help="queue the Wikidata corrections found (ops.upstream, as proposed: nothing is sent)")
    args = ap.parse_args()
    refresh(args.all, args.author, dry=args.dry_run, changes_out=args.changes, propose=args.propose)


if __name__ == "__main__":
    main()
