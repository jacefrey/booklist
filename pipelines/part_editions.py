#!/usr/bin/env python3
"""Find editions that may hold only part of their work, and record the owner's call.

    python pipelines/part_editions.py --author "Philip Roth"
    python pipelines/part_editions.py confirm --edition EDITION_ID [--part wikidata:Q108558054] --reason "..."
    python pipelines/part_editions.py reject --edition EDITION_ID --reason "..."

The listing shows, per work, printed editions far shorter than the work's
other printed editions (rules in windmill/f/booklist/part_editions.py), and
page counts that look wrong. Editions with a decision already are left out.

confirm records an edition_part decision (key edition_part:<edition_id>,
status accepted): the edition holds a part of the work (or an abridgement
or excerpt), the part named when known. reject records the same decision
with status rejected: the edition is the whole work. A confirmed edition no
longer counts toward its work's names (bv_work_names.py); rerun that for
the author afterwards.
"""
import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import part_editions as P  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402

q = AX.q


def by_keys(coll, keys, fields="RAW c"):
    out = []
    for n in range(0, len(keys), 500):
        out += q(f"SELECT {fields} FROM booklist.{coll} AS c USE KEYS $k", {"k": keys[n:n + 500]})
    return out


def decided(edition_ids):
    """{edition id: decision} for edition_part decisions on these editions."""
    rows = by_keys("ops.decisions", [f"edition_part:{i}" for i in edition_ids], "META(c).id AS k, c.status, c.data")
    return {r["k"].split(":", 1)[1]: r for r in rows}


def findings(author):
    works = q("SELECT m.work_id AS id, m.display_title AS title FROM booklist.mart.works_current AS m "
              "WHERE m.author_id = $a", {"a": author["id"]})
    eds = q("SELECT RAW META(c).id FROM booklist.core.editions AS c WHERE c.author_id = $a", {"a": author["id"]})
    golden = by_keys("vault.golden", [f"edition:{i}" for i in eds])
    parts = {g["work_id"]: g.get("parts") or [] for g in by_keys("vault.golden", [f"work:{w['id']}" for w in works])}
    by_work = {}
    for g in golden:
        by_work.setdefault(g["work_id"], []).append(g)
    out = []
    for w in sorted(works, key=lambda w: w["title"] or ""):
        out += [{**f, "work_title": w["title"]} for f in P.check(w, by_work.get(w["id"], []), parts.get(w["id"]))]
    done = decided([f["edition_id"] for f in out])
    return [f for f in out if f["edition_id"] not in done], len(done)


def record(edition_id, status, part, reason):
    g = by_keys("vault.golden", [f"edition:{edition_id}"])
    if not g:
        raise SystemExit(f"no edition {edition_id}")
    g = g[0]
    doc = {"k": f"edition_part:{edition_id}", "v": {
        "type": "decision", "kind": "edition_part", "entity": "edition", "edition_id": edition_id,
        "work_id": g["work_id"], "author_id": g.get("author_id"),
        "data": {"edition_id": edition_id, "work_id": g["work_id"], "value": status == "accepted", "part": part,
                 "members": g.get("members") or []},
        "rule": "part_editions.owner", "reason": reason, "status": status, "decided_by": "owner",
        "decided_at": AX.now(), "finding": f"edition {edition_id}: part of its work?"}}
    AX.save_decisions([doc])
    print(f"{edition_id}: {'holds a part' if status == 'accepted' else 'the whole work'}"
          + (f" ({part})" if part else "") + f": {reason}")


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("confirm", "reject"):
        cmd = sys.argv[1]
        ap = argparse.ArgumentParser(prog=f"part_editions.py {cmd}")
        ap.add_argument("--edition", required=True)
        if cmd == "confirm":
            ap.add_argument("--part", help="the part it holds, e.g. wikidata:Q108558054")
        ap.add_argument("--reason", required=True)
        args = ap.parse_args(sys.argv[2:])
        R.DB["host"] = R.data_api_host()
        record(args.edition, "accepted" if cmd == "confirm" else "rejected", getattr(args, "part", None), args.reason)
        return
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--author", action="append", required=True)
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    for name in args.author:
        author = AX.find_author(name)
        fs, n_done = findings(author)
        print(f"# {author['name']}: {sum(f['kind'] == 'part' for f in fs)} possible part editions, "
              f"{sum(f['kind'] == 'pages' for f in fs)} page counts that look wrong; {n_done} already decided")
        for f in fs:
            print(f"  [{f['kind']}] {f['work_title']}: {f['edition_id']}  {f['title']} ({f['publisher']}, "
                  f"{f['year']}, {f['language']})  {', '.join(f['members'])}\n      {f['reason']}")


if __name__ == "__main__":
    main()
