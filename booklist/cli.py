"""Command line: python -m booklist {fetch,build} ..."""

import argparse
from pathlib import Path

import pandas as pd

from . import openlibrary as ol
from .build import build
from .forms import classify


def cmd_fetch(a):
    """Network step: query Open Library and fill the cache directory."""
    cache = Path(a.cache)
    cache.mkdir(parents=True, exist_ok=True)
    ol.verify(a.workbook, cache)
    ol.resolve_redirects(cache)
    ol.verify_redirect_targets(a.workbook, cache)
    ol.check(a.workbook, cache)
    ol.rematch(cache, workers=a.workers)
    if a.refresh or not (cache / "pass3.json").exists():
        ol.pass3(cache, workers=a.workers)


def cmd_build(a):
    """Offline step (unless --fetch-subjects): build the master tables."""
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    t = build(a.workbook, a.cache)
    if a.fetch_subjects:
        ol.fetch_subjects(a.cache, t["books"].ol_work_id.dropna().tolist())
    books = classify(t["books"], t["appearances"], t["sources"], a.cache)
    books.to_csv(out / "books.csv")
    t["aliases"].to_csv(out / "aliases.csv", index=False)
    t["sources"].to_csv(out / "sources.csv")
    t["appearances"].to_csv(out / "appearances.csv", index=False)
    print("in scope:", int(books.in_scope.sum()), "of", len(books))
    if a.xlsx:
        inscope = books[books.in_scope]
        with pd.ExcelWriter(out / a.xlsx) as xw:
            inscope.to_excel(xw, sheet_name="books")
            inscope[inscope.confidence != "high"].to_excel(xw, sheet_name="review_queue")
            books[~books.in_scope].to_excel(xw, sheet_name="out_of_scope")
            t["aliases"].to_excel(xw, sheet_name="aliases", index=False)
            t["sources"].to_excel(xw, sheet_name="sources")
            t["appearances"].to_excel(xw, sheet_name="appearances", index=False)
        print("wrote", out / a.xlsx)


def main(argv=None):
    p = argparse.ArgumentParser(prog="booklist", description=__doc__)
    sub = p.add_subparsers(required=True)

    f = sub.add_parser("fetch", help="query Open Library and fill the cache (resumable)")
    f.add_argument("--workbook", required=True, help="source .xlsx")
    f.add_argument("--cache", required=True, help="Open Library cache directory")
    f.add_argument("--workers", type=int, default=4)
    f.add_argument("--refresh", action="store_true", help="re-run the last-chance search even if cached")
    f.set_defaults(func=cmd_fetch)

    b = sub.add_parser("build", help="build the master tables from the workbook and cache")
    b.add_argument("--workbook", required=True, help="source .xlsx")
    b.add_argument("--cache", required=True, help="Open Library cache directory (from fetch)")
    b.add_argument("--out", required=True, help="output directory for the CSVs")
    b.add_argument("--xlsx", metavar="NAME", help="also write a workbook with this file name to --out")
    b.add_argument("--fetch-subjects", action="store_true",
                   help="fetch missing Open Library subjects before classifying (network)")
    b.set_defaults(func=cmd_build)

    a = p.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
