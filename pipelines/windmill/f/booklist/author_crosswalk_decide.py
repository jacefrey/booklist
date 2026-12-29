# Build the author crosswalk: one row per (our author, source, source ID),
# with the evidence for it, each pointing at the cached record that holds
# the details (raw.openlibrary "ol:author:<key>", raw.wikidata
# "wd:ol-author:<key>"). Sources: our own Open Library match, the Open
# Library author record's remote_ids, and Wikidata items linking that key.
# Fallback for authors that gives no Wikidata link: a Library of Congress
# name search; a candidate is taken only when it is the one LC person with
# the name whose LC record cites one of our titles for the author. A name
# alone isn't enough: common names match other people. Nor is an Open
# Library author's bibliography, which often merges people with the same
# name (seen for Noel O'Regan and Tom Lin). Its LC record's links (ISNI, VIAF, Wikidata) and the
# Wikidata item for its LCCN are added. No network.

# Open Library remote_ids name -> our source name.
from f.booklist.name_match import title_in

LC_LINKS = {"isni": "isni", "viaf": "viaf", "wikidata": "wikidata", "gnd": "gnd", "bnf": "bnf"}
OL_REMOTE = {"wikidata": "wikidata", "viaf": "viaf", "lc_naf": "lc", "gnd": "gnd", "isni": "isni",
             "bnf": "bnf", "goodreads": "goodreads", "librarything": "librarything"}


def clean(source, value):
    v = str(value).strip()
    if source in ("isni", "lc"):
        v = v.replace(" ", "")
    if source == "bnf":
        v = v.removeprefix("cb")
    return v


def lc_pick(name, titles, lc_search, lc_records):
    """(lccn, match, cache key) for one author, or (None, reason, None)."""
    s = (lc_search or {}).get(name)
    if not s or not s["candidates"]:
        return None, "no_lc_match", None
    cands = [h["lccn"] for h in s["candidates"]]
    cites = [x for x in cands if any(title_in(t, src) for t in titles
                                     for src in ((lc_records or {}).get(x) or {}).get("sources", []))]
    if len(cites) == 1:
        return cites[0], "name_and_title", f"lc:name:{cites[0]}"
    return None, "ambiguous" if len(cites) > 1 else "no_title_cited", None


def main(authors: list, ol_authors: dict, wd_by_ol: dict, lc_search: dict = None,
         lc_records: dict = None, wd_by_lc: dict = None, titles: list = None) -> dict:
    rows = {}
    titles_of = {t["author_id"]: t["titles"] for t in titles or []}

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

    # Fallback through the Library of Congress for authors still without Wikidata.
    linked = {r["author_id"] for r in rows.values() if r["source"] == "wikidata"}
    outcome = {}
    if lc_search is not None:
        for a in authors:
            if a["author_id"] in linked or not a.get("name"):
                continue
            lccn, match, cache_key = lc_pick(a["name"], titles_of.get(a["author_id"], []),
                                             lc_search, lc_records)
            outcome[match] = outcome.get(match, 0) + 1
            if not lccn:
                continue
            aid = a["author_id"]
            add(aid, "lc", lccn, "lc_name_search", cache_key, match=match)
            for name, src in LC_LINKS.items():
                v = ((lc_records or {}).get(lccn) or {}).get("ids", {}).get(name)
                add(aid, src, v, "lc", cache_key, match=match)
            for item in (wd_by_lc or {}).get(lccn) or []:
                wd_cache = f"wd:lc-author:{lccn}"
                add(aid, "wikidata", item["qid"], "wikidata_by_lc", wd_cache, match=match)
                for src, values in (item.get("ids") or {}).items():
                    for v in values:
                        add(aid, src, v, "wikidata_by_lc", wd_cache, match=match)

    out = list(rows.values())
    # Two different IDs from one source for one author: worth a look.
    seen = {}
    for r in out:
        if r["source"] != "openlibrary":
            seen.setdefault((r["author_id"], r["source"]), []).append(r)
    for group in seen.values():
        for r in group:
            r["conflict"] = len(group) > 1
    return {"rows": [{"k": f"{r['author_id']}::{r['source']}::{r['source_id']}", "v": r} for r in out],
            "lc_fallback": outcome}
