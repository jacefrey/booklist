#!/usr/bin/env python3
"""Computed names satellite for works (Business Vault), from the editions' names.

    python pipelines/bv_work_names.py --author "Philip Roth" [--dry-run] [--review FILE]

Reads the author's edition name records (bv.edition_names, so run
bv_editions.py first; editions confirmed as holding only part of their work,
by part_editions.py, are left out), the editions' years (vault.golden), and the work
title satellite's sources (our lists' title, Wikidata's label and original
title). Rules in windmill/f/booklist/work_names.py.

Writes bv.work_names: one version per work holding all its names,
`v:<work_id>:<load time>:<hashdiff>`, and `cur:<work_id>`. A version is
added only when the names change (a new name, a changed form, role, count
or source). --review writes a plain-text listing.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import edition_names as N  # noqa: E402
from f.booklist import work_names as WN  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402

q, now = AX.q, AX.now
SAT = "work_names"


def by_keys(coll, keys, fields="RAW c"):
    out = []
    for n in range(0, len(keys), 500):
        out += q(f"SELECT {fields} FROM booklist.{coll} AS c USE KEYS $k", {"k": keys[n:n + 500]})
    return out


def inputs(author_id):
    works = q("SELECT m.work_id AS id, m.original_language, m.versions.work_title AS tv "
              "FROM booklist.mart.works_current AS m WHERE m.author_id = $a", {"a": author_id})
    ed_ids = q("SELECT RAW META(c).id FROM booklist.core.editions AS c WHERE c.author_id = $a", {"a": author_id})
    # editions the owner confirmed hold only part of their work (part_editions.py) do not count
    parts = {r["k"].split(":", 1)[1] for r in by_keys("ops.decisions", [f"edition_part:{i}" for i in ed_ids],
                                                       "META(c).id AS k, c.status")
             if r["status"] == "accepted"}
    ed_ids = [i for i in ed_ids if i not in parts]
    cur = by_keys("bv.edition_names", [f"cur:{i}" for i in ed_ids], "RAW c.version")
    recs = by_keys("bv.edition_names", cur, "RAW c.`values`")
    years = {g["edition_id"].split(":", 1)[1]: ((g.get("values") or {}).get("year") or {}).get("value")
             for g in by_keys("vault.golden", [f"edition:{i}" for i in ed_ids])}
    for r in recs:
        r["year"] = years.get(r["edition_id"])
    tv = {r["k"]: r["v"] for r in by_keys("bv.work_title", [w["tv"] for w in works], "META(c).id AS k, c.`values` AS v")}
    for w in works:
        v = tv.get(w["tv"]) or {}
        cands = (v.get("display_title") or {}).get("candidates") or []
        w["title"] = next((c["value"] for c in cands if c["source"] == "booklist_v2"), None)
        w["witnesses"] = [{"source": "booklist_v2", "title": c["value"], "language": None, "evidence": c["evidence"]}
                          for c in cands if c["source"] == "booklist_v2"]
        w["witnesses"] += [{"source": "wikidata", "title": c["value"], "language": "en", "evidence": c["evidence"]}
                           for c in cands if c["source"] == "wikidata"]
        ot = v.get("original_title") or {}
        if ot.get("value"):
            w["witnesses"].append({"source": "wikidata", "title": ot["value"],
                                   "language": (v.get("original_title_language") or {}).get("value"),
                                   "evidence": ot.get("evidence")})
    return works, recs


def hashdiff(rec):
    raw = json.dumps({"rule": WN.RULE, "version": WN.VERSION, "names": rec}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def write(recs, dry):
    t = now()
    ids = sorted(recs)
    cur = {d["k"][4:]: (d["version"], d["hashdiff"]) for d in
           by_keys(f"bv.{SAT}", [f"cur:{i}" for i in ids], "META(c).id AS k, c.version, c.hashdiff")}
    docs, new = [], 0
    for wid in ids:
        rec = recs[wid]
        h = hashdiff(rec)
        prev = cur.get(wid, (None, None))
        if prev[1] == h:
            continue
        vk = f"v:{wid}:{re.sub(r'[^0-9]', '', t)}:{h}"
        new += 1
        docs.append({"k": vk, "v": {"type": "satellite", "sat": SAT, "work_id": wid, "hub": f"work:{wid}",
                                    "hashdiff": h, "rule": WN.RULE, "rule_version": WN.VERSION, "values": rec,
                                    "previous": prev[0], "load_ts": t, "record_source": "bv_work_names"}})
        pref = {n["role"]: n["full_title"] for n in rec["names"] if n.get("preferred")}
        docs.append({"k": f"cur:{wid}", "v": {"type": "current", "sat": SAT, "work_id": wid, "version": vk,
                                              "hashdiff": h, "since": t,
                                              "values": {"original_language": rec["original_language"],
                                                         "original": pref.get("original"),
                                                         "english": pref.get("english") or (
                                                             pref.get("original") if rec["original_language"] == "en"
                                                             else None),
                                                         "names": len(rec["names"])}}})
    if not dry:
        for n in range(0, len(docs), 200):
            q(f"UPSERT INTO booklist.bv.{SAT} (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": docs[n:n + 200]})
    return {"new": new, "unchanged": len(ids) - new}


def review(author, works, recs):
    lines = [f"# {author['name']}: {len(recs)} works"]
    for w in sorted(works, key=lambda w: w["title"] or ""):
        r = recs.get(w["id"])
        if not r:
            continue
        lines.append(f"\n## {w['title']}  (original language {r['original_language']}: {r['why']})")
        for n in r["names"]:
            bits = [f"{n['editions']} ed" + (f", {n['library_editions']} LC" if n["library_editions"] else "")]
            if n["first_year"]:
                bits.append(f"{n['first_year']}" + (f"-{n['last_year']}" if n["last_year"] != n["first_year"] else ""))
            if n["used_in_languages"]:
                bits.append("also in " + ",".join(n["used_in_languages"]))
            if n["romanized"]:
                bits.append("romanized " + " / ".join(x["title"] for x in n["romanized"]))
            if n.get("language_assumed"):
                bits.append(f"language assumed for {n['language_assumed']}")
            if n["translators"]:
                bits.append("tr. " + ", ".join(n["translators"]))
            other_subs = [f"{s['subtitle']} [{s['kind']}] x{s['editions']}" for s in n["subtitles_seen"]
                          if s["subtitle"] != n["subtitle"]]
            if other_subs:
                bits.append("subtitles " + "; ".join(other_subs))
            if n["sources"]:
                bits.append("also " + ", ".join(sorted({s["source"] for s in n["sources"]})))
            if n["flags"]:
                bits += n["flags"]
            lines.append(f"  {'*' if n.get('preferred') else ' '} {n['role']:19} {n['language'] or '??':3} "
                         f"{n['full_title']}   [{' | '.join(bits)}]")
    return "\n".join(lines) + "\n"


def run(name, dry=False, review_out=None):
    author = AX.find_author(name)
    works, eds = inputs(author["id"])
    by_work = {}
    for e in eds:
        by_work.setdefault(e["work_id"], []).append(e)
    author_keys = {}
    for w in works:
        for k in {e["match_key"] for e in by_work.get(w["id"], [])} | {N.match_key(w["title"], "en")}:
            if k:
                author_keys.setdefault(k, set()).add(w["id"])
    recs = {}
    for w in works:
        names, lang0, why = WN.names(w, by_work.get(w["id"], []), w["witnesses"], author_keys)
        recs[w["id"]] = {"work_id": w["id"], "original_language": lang0, "why": why, "names": names}
    out = write(recs, dry)
    if review_out:
        with open(review_out, "a") as f:
            f.write(review(author, works, recs))
    n_names = sum(len(r["names"]) for r in recs.values())
    langs = sorted({n["language"] for r in recs.values() for n in r["names"] if n["language"]})
    print(f"{author['name']}: {len(recs)} works, {n_names} names in {len(langs)} languages; versions {out}"
          + (" (dry run)" if dry else ""))
    return recs


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--author", action="append", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--review", metavar="FILE", help="write a plain-text listing by work")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    if args.review:
        Path(args.review).write_text("")
    for a in args.author:
        run(a, args.dry_run, args.review)


if __name__ == "__main__":
    main()
