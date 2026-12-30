#!/usr/bin/env python3
"""Computed name satellite for editions (Business Vault).

    python pipelines/bv_editions.py --author "Philip Roth" [--dry-run] [--review FILE]

For each edition in the author's edition hub (edition_hub.py), the edition's
name from the records that describe it: title proper, subtitle and its kind,
parts, alternative and parallel titles, language and script, a romanised
form, the uniform title, whether it is a translation (and of what, by whom),
variant titles, sort title and match key, with every source record's
reading and what cleaning changed. The rules are in
windmill/f/booklist/edition_names.py.

Writes bv.edition_names: insert-only versions `v:<edition uuid>:<load
time>:<hashdiff>`, and a pointer `cur:<edition uuid>`. A version is added
only when the name record changes. --review writes a plain-text listing by
work, for checking by eye.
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
import author_xref as AX  # noqa: E402
import edition_hub as EH  # noqa: E402
import run_flow as R  # noqa: E402

q, now = AX.q, AX.now
SAT = "edition_names"


def author_names(author):
    g = author.get("golden") or {}
    return sorted({n for n in [author.get("name"), *(author.get("names") or []),
                               *((g.get("names") or {}).get("value") or [])] if n})


def hashdiff(rec):
    raw = json.dumps({"rule": N.RULE, "version": N.VERSION, "name": rec}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def write(recs, dry):
    t = now()
    ids = sorted(recs)
    cur = {}
    for n in range(0, len(ids), 500):
        for d in q(f"SELECT META(c).id AS k, c.version, c.hashdiff FROM booklist.bv.{SAT} AS c USE KEYS $k",
                   {"k": [f"cur:{i}" for i in ids[n:n + 500]]}):
            cur[d["k"][4:]] = (d["version"], d["hashdiff"])
    docs, new = [], 0
    for eid in ids:
        rec = recs[eid]
        h = hashdiff(rec)
        prev = cur.get(eid, (None, None))
        if prev[1] == h:
            continue
        vk = f"v:{eid}:{re.sub(r'[^0-9]', '', t)}:{h}"
        new += 1
        docs.append({"k": vk, "v": {"type": "satellite", "sat": SAT, "edition_id": eid, "hub": f"edition:{eid}",
                                    "work_id": rec["work_id"], "hashdiff": h, "rule": N.RULE,
                                    "rule_version": N.VERSION, "values": rec, "previous": prev[0], "load_ts": t,
                                    "record_source": "bv_editions"}})
        docs.append({"k": f"cur:{eid}", "v": {"type": "current", "sat": SAT, "edition_id": eid,
                                              "work_id": rec["work_id"], "version": vk, "hashdiff": h,
                                              "values": {k: rec[k] for k in ("language", "script", "title_proper",
                                                                             "subtitle", "full_title", "match_key",
                                                                             "translated")},
                                              "since": t}})
    if not dry:
        for n in range(0, len(docs), 200):
            q(f"UPSERT INTO booklist.bv.{SAT} (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": docs[n:n + 200]})
    return {"new": new, "unchanged": len(ids) - new}


def review(author, eds, recs):
    lines = [f"# {author['name']}: {len(recs)} editions"]
    by_work = {}
    for e in eds:
        r = recs.get(e["hub"].split(":", 1)[1])
        if r:
            by_work.setdefault(e["work"]["title"], []).append(r)
    for title in sorted(by_work):
        rs = sorted(by_work[title], key=lambda r: (r["language"] or "zz", r["match_key"] or "", r["edition_id"]))
        lines.append(f"\n## {title} ({len(rs)})")
        for r in rs:
            flags = []
            if r["subtitle"]:
                flags.append(f"subtitle[{r['subtitle_kind']}]")
            if r["translated"]:
                flags.append("translated" + (f" from {r['translation_of']}" if r["translation_of"] else "")
                             + (f" ({r['original_title']})" if r["original_title"] else "")
                             + (f" by {', '.join(r['translators'])}" if r["translators"] else ""))
            if r.get("work_title_kept"):
                flags.append("keeps the work's title")
            if r.get("romanized_only"):
                flags.append("romanized only")
            if r["romanized"]:
                flags.append(f"romanized: {r['romanized']['title']}")
            if r["uniform_title"]:
                u = r["uniform_title"]
                flags.append(f"uniform[{u['kind']}]: {u['title']}" + (f" ({u['qualifier']})" if u["qualifier"] else ""))
            a = r["agreement"]
            if a["groups"] > 1:
                flags.append(f"agree {a['weight']}/{a['of']}; also " + "; ".join(
                    f"\"{o['title']}\"" for o in r["other_titles"]))
            cleaned = sorted({c for s in r["sources"] for c in s["cleaned"]})
            if cleaned:
                flags.append("cleaned: " + "; ".join(cleaned))
            lines.append(f"  {r['language'] or '??':3} {r['casing'][:5]:5} {r['full_title']}"
                         + (f"   [{' | '.join(flags)}]" if flags else ""))
    return "\n".join(lines) + "\n"


def run(name, dry=False, review_out=None):
    author, works, eds, stats = EH.load(name)
    names = author_names(author)
    recs = {}
    for e in eds:
        r = N.name(e, names)
        if r:
            recs[r["edition_id"]] = r
    out = write(recs, dry)
    if review_out:
        with open(review_out, "a") as f:
            f.write(review(author, eds, recs))
    langs = {}
    for r in recs.values():
        langs[r["language"]] = langs.get(r["language"], 0) + 1
    print(f"{author['name']}: {len(recs)} of {len(eds)} editions named; "
          f"{sum(1 for r in recs.values() if r['translated'])} translations; "
          f"{sum(1 for r in recs.values() if r['agreement']['groups'] > 1)} with disagreeing titles; "
          f"languages {dict(sorted(langs.items(), key=lambda kv: -kv[1]))}; versions {out}"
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
