# Build the author crosswalk: one row per (our author, source, source ID),
# with the evidence for it, each pointing at the cached record that holds
# the details (raw.openlibrary "ol:author:<key>", raw.wikidata
# "wd:ol-author:<key>"). Sources: our own Open Library match, the Open
# Library author record's remote_ids, and Wikidata items linking that key.
# No network.

# Open Library remote_ids name -> our source name.
OL_REMOTE = {"wikidata": "wikidata", "viaf": "viaf", "lc_naf": "lc", "gnd": "gnd", "isni": "isni",
             "bnf": "bnf", "goodreads": "goodreads", "librarything": "librarything"}


def clean(source, value):
    v = str(value).strip()
    if source in ("isni", "lc"):
        v = v.replace(" ", "")
    if source == "bnf":
        v = v.removeprefix("cb")
    return v


def main(authors: list, ol_authors: dict, wd_by_ol: dict) -> dict:
    rows = {}

    def add(author_id, source, source_id, via, cache_key, **extra):
        if not source_id:
            return
        source_id = clean(source, source_id)
        k = f"{author_id}::{source}::{source_id}"
        row = rows.setdefault(k, {"type": "author_id", "author_id": author_id, "source": source,
                                  "source_id": source_id, "evidence": [], **extra})
        ev = {"found_via": via, "cache_key": cache_key}
        if ev not in row["evidence"]:
            row["evidence"].append(ev)

    for a in authors:
        aid, main_key = a["author_id"], a.get("ol")
        for key in [main_key, *(a.get("dups") or [])]:
            if not key:
                continue
            rec = ol_authors.get(key)
            ol_cache = f"ol:author:{key}" if rec is not None else None
            # Our own match: the author key most of this author's works carry.
            add(aid, "openlibrary", key, "booklist_author_master", ol_cache,
                role="main" if key == main_key else "duplicate")
            if rec and (rec.get("type") or {}).get("key") == "/type/author":
                for name, src in OL_REMOTE.items():
                    add(aid, src, (rec.get("remote_ids") or {}).get(name), "openlibrary", ol_cache)
            for item in wd_by_ol.get(key) or []:
                wd_cache = f"wd:ol-author:{key}"
                add(aid, "wikidata", item["qid"], "wikidata", wd_cache)
                for src, values in (item.get("ids") or {}).items():
                    for v in values:
                        add(aid, src, v, "wikidata", wd_cache)

    out = list(rows.values())
    # Two different IDs from one source for one author: worth a look.
    seen = {}
    for r in out:
        if r["source"] != "openlibrary":
            seen.setdefault((r["author_id"], r["source"]), []).append(r)
    for group in seen.values():
        for r in group:
            r["conflict"] = len(group) > 1
    return {"rows": [{"k": f"{r['author_id']}::{r['source']}::{r['source_id']}", "v": r} for r in out]}
