#!/usr/bin/env python3
"""The queue of corrections for the sources (ops.upstream), and its log.

    python pipelines/upstream_queue.py list [--source S] [--status S]
    python pipelines/upstream_queue.py set KEY... --status approved [--note TEXT]
    python pipelines/upstream_queue.py normalize

Each document is one proposed correction to one source record, keyed
<source>:<kind>:<subject>. Its `route` says how it would be sent and `page`
links the record. `status` moves proposed -> approved -> sent ->
fixed_upstream (or rejected, or withdrawn), and every change is appended to
`history` with who, when and a note. Nothing here sends anything.

`enqueue` (used by author_decide.py) adds new proposals and refreshes the
text and evidence of existing ones; it never touches their status or history.
`normalize` gives older documents a route, page and history; it is idempotent.
"""
import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_flow as R  # noqa: E402

STATUSES = ["proposed", "approved", "rejected", "sent", "fixed_upstream", "withdrawn"]

# How each kind of correction reaches its source.
ROUTES = {
    ("openlibrary", "first_publish_date"): "openlibrary_edit",       # edit through the API (find the edition first)
    ("openlibrary", "merge_authors"): "openlibrary_merge_request",   # librarians merge; anyone can request
    ("viaf", "wrong_death_date"): "report_to_member_library",        # VIAF isn't editable
    ("worldcat_entity", "duplicate"): "report_to_oclc",
    ("openlibrary", "merge_editions"): "openlibrary_merge_request",
    ("openlibrary", "merge_works"): "openlibrary_merge_request",
    ("openlibrary", "add_work"): "openlibrary_add_book",           # the add-a-book form (or import API)
    ("openlibrary", None): "openlibrary_edit",
    ("wikidata", "create_item"): "wikidata_create",
    ("wikidata", None): "wikidata_edit",
    ("isbndb", None): "report_to_isbndb",       # ISBNdb's data-correction form
    ("lccat", None): "report_to_lc",            # LC catalogue: a report to the cataloguing division
}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def q(statement, params=None):
    return R.query_direct(statement, params or {})


def route(source, kind):
    return ROUTES.get((source, kind)) or ROUTES.get((source, None)) or "report"


def page(source, kind, subject, data):
    bare = subject.split(":", 1)[1] if subject.startswith(source + ":") else subject
    if data.get("item"):
        return f"https://www.wikidata.org/wiki/{data['item']}"
    if kind == "add_work":
        return "https://openlibrary.org/books/add"
    if kind == "create_item" and data.get("work"):
        return f"https://openlibrary.org/works/{data['work']}"
    if source == "openlibrary":
        if re.fullmatch(r"\d{13}", bare):
            return f"https://openlibrary.org/isbn/{bare}"
        kinds = {"W": "works", "M": "books", "A": "authors"}
        return f"https://openlibrary.org/{kinds.get(bare[-1:], 'works')}/{bare}"
    if source == "openlibrary" and data.get("edition"):
        return f"https://openlibrary.org/books/{data['edition']}"
    if source == "isbndb":
        return f"https://isbndb.com/book/{bare}"
    if source == "lccat":
        return f"https://www.loc.gov/books/?q={bare}"
    if source == "viaf":
        return f"https://viaf.org/viaf/{bare}"
    if source == "wikidata":
        return f"https://www.wikidata.org/wiki/{bare}"
    if source == "worldcat_entity":
        return " ".join(f"https://id.oclc.org/worldcat/entity/{i.split(':', 1)[1]}" for i in data.get("ids", []))
    return None


def enqueue(docs, by="author_decide"):
    """docs: [{"k": key, "v": {source, kind, subject, text, data, ...}}]"""
    t = now()
    rows = [{"k": d["k"], "v": {**d["v"], "type": "upstream", "status": "proposed", "proposed_at": t,
                                "route": route(d["v"]["source"], d["v"]["kind"]),
                                "page": page(d["v"]["source"], d["v"]["kind"], d["v"]["subject"], d["v"].get("data") or {}),
                                "history": [{"status": "proposed", "at": t, "by": by}]}} for d in docs]
    for i in range(0, len(rows), 100):
        q("MERGE INTO booklist.ops.upstream AS u USING $rows AS r ON KEY r.k "
          "WHEN MATCHED THEN UPDATE SET u.text = r.v.text, u.data = r.v.data, u.route = r.v.route, "
          "u.page = r.v.page, u.refreshed_at = r.v.proposed_at "
          "WHEN NOT MATCHED THEN INSERT r.v", {"rows": rows[i:i + 100]})


def rekey(pairs, by):
    """Move proposals to new keys (when a tool's key scheme changes), keeping status and history.
    pairs: [(old key, new key)]. A new key that exists already is left alone."""
    t = now()
    for old, new in pairs:
        d = q("SELECT RAW u FROM booklist.ops.upstream AS u USE KEYS $k", {"k": [old]})
        if not d or q("SELECT RAW 1 FROM booklist.ops.upstream AS u USE KEYS $k", {"k": [new]}):
            continue
        v = d[0]
        v["history"] = (v.get("history") or []) + [{"status": v.get("status"), "at": t, "by": by,
                                                     "note": f"key changed from {old}"}]
        v["subject"] = new.split(":", 2)[2]
        q("UPSERT INTO booklist.ops.upstream (KEY k, VALUE v) SELECT $k AS k, $v AS v", {"k": new, "v": v})
        q("DELETE FROM booklist.ops.upstream USE KEYS $k", {"k": [old]})


def normalize():
    docs = q("SELECT META(u).id AS k, u.source, u.kind, u.subject, u.data, u.status, u.proposed_at, u.history "
             "FROM booklist.ops.upstream AS u WHERE u.source IS VALUED")
    fixes = [{"k": d["k"], "route": route(d["source"], d["kind"]),
              "page": page(d["source"], d["kind"], d["subject"], d.get("data") or {}),
              "history": d.get("history") or [{"status": d["status"], "at": d.get("proposed_at"), "by": "author_decide"}]}
             for d in docs]
    for i in range(0, len(fixes), 100):
        q("UPDATE booklist.ops.upstream AS u USE KEYS (SELECT RAW f.k FROM $f AS f) "
          "SET u.route = FIRST f.route FOR f IN $f WHEN f.k = META(u).id END, "
          "u.page = FIRST f.page FOR f IN $f WHEN f.k = META(u).id END, "
          "u.history = FIRST f.history FOR f IN $f WHEN f.k = META(u).id END",
          {"f": fixes[i:i + 100]})
    print(f"normalized {len(fixes)}")


def set_status(keys, status, note, by):
    if status not in STATUSES:
        raise SystemExit(f"status must be one of {STATUSES}")
    entry = {"status": status, "at": now(), "by": by, "note": note}
    done = q("UPDATE booklist.ops.upstream AS u USE KEYS $k SET u.status = $s, "
             "u.history = ARRAY_APPEND(IFMISSINGORNULL(u.history, []), $e) RETURNING RAW META(u).id",
             {"k": keys, "s": status, "e": entry})
    for k in keys:
        print(f"{'set' if k in done else 'not found'}: {k}")


def show(source, status):
    where = ["u.source IS VALUED"] + (["u.source = $src"] if source else []) + (["u.status = $st"] if status else [])
    rows = q(f"SELECT META(u).id AS k, u.status, u.route, u.text, ARRAY_LENGTH(u.history) AS n "
             f"FROM booklist.ops.upstream AS u WHERE {' AND '.join(where)} ORDER BY u.source, u.kind, META(u).id",
             {"src": source, "st": status})
    for r in rows:
        print(f"{r['status']:15} {r['route']:26} {r['k']}\n{'':16}{r['text']}")
    counts = {}
    for r in rows:
        counts[(r["route"], r["status"])] = counts.get((r["route"], r["status"]), 0) + 1
    print("\n" + "\n".join(f"{n:4}  {rt} / {st}" for (rt, st), n in sorted(counts.items())))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--source")
    ls.add_argument("--status")
    st = sub.add_parser("set")
    st.add_argument("keys", nargs="+")
    st.add_argument("--status", required=True)
    st.add_argument("--note")
    st.add_argument("--by", default="owner")
    sub.add_parser("normalize")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    if args.cmd == "list":
        show(args.source, args.status)
    elif args.cmd == "set":
        set_status(args.keys, args.status, args.note, args.by)
    else:
        normalize()


if __name__ == "__main__":
    main()
