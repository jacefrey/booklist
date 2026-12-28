"""Assemble the book master: books, aliases, sources and appearances tables."""

import hashlib
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

from . import workbook as wbk
from .match import n, nfull, surname, title_score
from .openlibrary import check

MATCH_RANK = {"verified": 0, "verified:script": 1, "verified:redirect": 2, "auto:rematch": 3,
              "auto:pass3": 4, "merged:variant": 5, "review": 6, "unmatched": 7}

# Source-name fragments that decide a source's type.
SOURCE_TYPES = {
    "canon": ["Modern Library Board", "Modern Library Reader", "Radcliffe", "Time Magazine's All-Time",
              "Entertainment Weekly 100", "Book Riot", "Amazon.com 100 Books", "List Challenge",
              "Complex.com", "Library 500"],
    "curriculum": ["AP Literature", "Baccalaureate", "Mensa"],
    "era_list": ["21st Century", "Best Novels of the Decade", "LA Times 30 Best"],
    "reader_voted": ["Goodreads Choice", "Library Reads", "Indies Choice", "BOTM"],
    "book_club": ["Oprah"],
}


def _load(cache, name):
    with open(Path(cache) / name) as f:
        return json.load(f)


def _first(x):
    return x.iloc[0] if isinstance(x, pd.Series) else x


def resolve_ids(workbook_path, cache):
    """Map each source key to (work ID or None, match status)."""
    p3, rem = _load(cache, "pass3.json"), _load(cache, "rematch.json")
    chk = check(workbook_path, cache)

    def resolve(k):
        if k in p3:
            if p3[k]["best"]:
                return p3[k]["best"]["id"], "auto:pass3"
            return None, ("review" if p3[k]["cands"] else "unmatched")
        if k in rem and rem[k]["best"]:
            return rem[k]["best"]["id"], "auto:rematch"
        if k in chk.index and _first(chk.loc[k, "status"]) != "todo":
            return _first(chk.loc[k, "work_id"]), _first(chk.loc[k, "status"])
        return None, "unmatched"

    return resolve


def ol_metadata(cache):
    """Work ID -> {title, authors, fpy, eds, wd} from every cached lookup."""
    ver, rem, p3 = _load(cache, "verify.json"), _load(cache, "rematch.json"), _load(cache, "pass3.json")
    meta = {}
    for src in (rem, p3):
        for v in src.values():
            if v.get("best"):
                b = v["best"]
                meta[b["id"]] = {"title": b.get("title"), "authors": b.get("authors"), "fpy": b.get("fpy"),
                                 "eds": b.get("eds"), "wd": b.get("wd")}
    for k, v in ver.items():
        if "author_name" in v:
            wd = v.get("id_wikidata")
            meta.setdefault(k, {"title": v.get("title"), "authors": v.get("author_name", [])[:3],
                                "fpy": v.get("first_publish_year"), "eds": v.get("edition_count"),
                                "wd": (wd or [None])[0] if isinstance(wd, list) else wd})
    for m in meta.values():
        if isinstance(m.get("wd"), list):
            m["wd"] = m["wd"][0] if m["wd"] else None
    return meta


def edition_counts(cache):
    ver, rem, p3 = _load(cache, "verify.json"), _load(cache, "rematch.json"), _load(cache, "pass3.json")
    eds = {}
    for src in (rem, p3):
        for v in src.values():
            if v.get("best"):
                eds[v["best"]["id"]] = v["best"].get("eds") or 0
    for k, v in ver.items():
        if "edition_count" in v:
            eds.setdefault(k, v["edition_count"] or 0)
    return eds


def assign_book_ids(raw, workbook_path, cache):
    """Add ol_id, match and book_id columns to the source rows."""
    resolve = resolve_ids(workbook_path, cache)
    res = {k: resolve(k) for k in raw[wbk.KEY].unique()}
    raw["ol_id"] = raw[wbk.KEY].map(lambda k: res[k][0])
    raw["match"] = raw[wbk.KEY].map(lambda k: res[k][1])

    # Unmatched spelling variants inherit the ID of a matched variant.
    raw["nk"] = raw.Title.map(n) + "|" + raw.Author.map(surname)
    nk2ol = raw.dropna(subset=["ol_id"]).groupby("nk").ol_id.agg(lambda s: s.value_counts().index[0])
    miss = raw.ol_id.isna() & raw.nk.isin(nk2ol.index)
    raw.loc[miss, "ol_id"] = raw.loc[miss, "nk"].map(nk2ol)
    raw.loc[miss, "match"] = "merged:variant"
    # Works not in Open Library get a stable provisional ID.
    raw["book_id"] = raw.ol_id.where(
        raw.ol_id.notna(), "BK" + raw.nk.map(lambda s: hashlib.sha1(s.encode()).hexdigest()[:8].upper()))

    # Collapse duplicate Open Library works for the same full title + author:
    # keep the one with the most editions.
    raw["fk"] = raw.Title.map(nfull) + "|" + raw.Author.map(surname)
    eds = edition_counts(cache)
    remap = {}
    for _, ids in raw[~raw.book_id.str.startswith("BK")].groupby("fk").book_id.unique().items():
        if len(ids) > 1:
            keep = max(ids, key=lambda i: eds.get(i, 0))
            remap.update({i: keep for i in ids if i != keep})
    raw["book_id"] = raw.book_id.replace(remap)
    raw.loc[raw.ol_id.isin(remap.keys()), "ol_id"] = raw.ol_id.map(remap)
    print("collapsed duplicate Open Library works:", len(remap))
    raw["nk"] = raw.fk
    return raw


def _best_title(s):
    """Most common spelling; ties go to the one with more lowercase function words, then the shortest."""
    vc = s.value_counts()
    top = vc[vc == vc.max()].index
    return sorted(top, key=lambda t: (-sum(w in t.split() for w in ["of", "the", "and", "in", "a", "to"]), len(t)))[0]


def _confidence(r):
    if r.match_status.startswith("verified"):
        return "high"
    if r.match_status.startswith("auto"):
        if title_score(r.title, r.ol_title or "") == 1 and (r.ol_editions or 0) >= 2:
            return "high"
        return "medium"
    return "low"


def _review_reason(r):
    if r.confidence == "high":
        return ""
    if r.match_status == "unmatched":
        return "not found in Open Library"
    if r.match_status == "review":
        return "candidates found but none accepted automatically"
    ot = str(r.ol_title or "")
    if re.search(r"[;,] |\band\b.*\band\b|selected|collected|stories and", ot, re.I) and len(ot) > len(str(r.title)) + 8:
        return "may be an omnibus/anthology"
    if not re.search(r"[A-Za-z]", ot) or title_score(r.title, ot) < 0.85:
        return "OL work title in original language - confirm"
    if (r.ol_editions or 0) <= 1:
        return "single-edition work - may be a minor record"
    return "auto-matched - confirm"


def make_books(raw, meta):
    dup_keys = raw.groupby("nk").book_id.nunique()
    dup_keys = dup_keys[dup_keys > 1].index
    g = raw.groupby("book_id")
    books = pd.DataFrame({"title": g.Title.agg(_best_title), "author": g.Author.agg(_best_title),
                          "src_year_min": g["Year Published"].min()})
    books["ol_work_id"] = books.index.where(~books.index.str.startswith("BK"))
    m = books.ol_work_id.map(lambda k: meta.get(k) or {})
    books["ol_title"] = m.map(lambda x: x.get("title"))
    books["ol_authors"] = m.map(lambda x: "; ".join(x.get("authors") or []))
    books["ol_first_pub"] = m.map(lambda x: x.get("fpy"))
    books["ol_editions"] = m.map(lambda x: x.get("eds"))
    books["wikidata"] = m.map(lambda x: x.get("wd"))

    # First publication year: earliest of source and Open Library, ignoring
    # Open Library years before printing unless the source agrees.
    olf = pd.to_numeric(books.ol_first_pub, errors="coerce")
    sy = pd.to_numeric(books.src_year_min, errors="coerce")
    sy = sy.where(sy != 0)
    olf = olf.where((olf >= 1450) | (sy.notna() & (sy < 1450)))
    books["first_pub_year"] = np.fmin(olf, sy)
    books["year_flag"] = np.where(olf.notna() & sy.notna() & ((olf - sy).abs() > 2), "src/ol differ", "")

    books["match_status"] = g.match.agg(lambda s: min(s, key=lambda x: MATCH_RANK[x]))
    books.loc[books.index.str.startswith("BK"), "match_status"] = g.match.agg(
        lambda s: "review" if "review" in set(s) else "unmatched")
    books["ol_dup_suspect"] = g.nk.first().isin(dup_keys)
    books["confidence"] = books.apply(_confidence, axis=1)
    books["review_reason"] = books.apply(_review_reason, axis=1)
    books["form"] = raw.dropna(subset=["Form"]).groupby("book_id").Form.agg(lambda s: s.value_counts().index[0])
    books["n_sources"] = g.Award.nunique()
    books["n_rows"] = g.size()
    books["points_raw"] = g.Points.sum()
    books.index.name = "book_id"
    return books


def make_aliases(raw):
    grp = raw.groupby(["Title", "Author", "book_id"])
    aliases = grp.size().rename("rows").reset_index().rename(columns={"Title": "alias_title", "Author": "alias_author"})
    aliases["source_key"] = grp[wbk.KEY].first().values
    return aliases


def _source_type(name):
    for t, frags in SOURCE_TYPES.items():
        if any(x in name for x in frags):
            return t
    return "annual_list" if re.search(r"Best (Fiction )?Books of the Year|Best Books|Notable|Staff Picks", name) \
        else "annual_prize"


def make_sources(raw):
    src = raw.groupby("Award").agg(rows=("Points", "size"), year_min=("Year Awarded", "min"),
                                   year_max=("Year Awarded", "max"))
    src["source_type"] = [_source_type(a) for a in src.index]
    src.index.name = "source"
    return src


def make_appearances(raw):
    ac = raw["Award Class"].astype(str).str.strip()
    low = ac.str.lower()
    app = pd.DataFrame({"book_id": raw.book_id, "source": raw.Award, "year": raw["Year Awarded"],
                        "points_raw": raw.Points, "class_raw": raw["Award Class"]})
    app["rank"] = pd.to_numeric(ac.where(ac.str.fullmatch(r"\d+")), errors="coerce")
    app["votes"] = pd.to_numeric(ac.str.extract(r"^([\d,]+) votes")[0].str.replace(",", ""), errors="coerce")
    app["tier"] = np.select(
        [low.str.contains("winner|book of the year|top favorite"), low.str.contains("finalist|shortlist"),
         low.str.contains("longlist"), low.str.contains("honor|honorable"),
         low.str.contains("pick|selection|listed|best seller|top twenty")],
        ["winner", "finalist/shortlist", "longlist", "honor", "selected"], default="")
    app.loc[low.str.contains("anglais|français|allemand|inglés|/"), "language"] = ac.str.split("/").str[0]
    app.loc[raw.Award.str.contains("AP Literature"), "ap_exam_years"] = ac.where(ac.str.startswith("("))
    return app.drop_duplicates()


def build(workbook_path, cache):
    """Build all four tables from the workbook and the Open Library cache."""
    raw = assign_book_ids(wbk.load_rows(workbook_path), workbook_path, cache)
    books = make_books(raw, ol_metadata(cache))
    tables = {"books": books, "aliases": make_aliases(raw), "sources": make_sources(raw),
              "appearances": make_appearances(raw)}
    print("raw rows", len(raw), "| " + " | ".join(f"{k} {len(v)}" for k, v in tables.items()))
    print(books.match_status.value_counts().to_string())
    print(books.confidence.value_counts().to_string())
    return tables
