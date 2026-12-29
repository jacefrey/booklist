#!/usr/bin/env python3
"""Build the edition hub for one author: our own edition records, each
clustering the source records that describe it.

    python pipelines/edition_hub.py --author "Edwidge Danticat" --dry-run
    python pipelines/edition_hub.py --author "Edwidge Danticat"

Reads the author's works and editions from the vault (as work_xref.py does;
nothing is fetched while the vault is fresh) and clusters, per author:
- Open Library edition records and Wikidata edition items that share an
  ISBN (so duplicate Open Library records become one edition);
- the ISBNdb and LC catalogue records for those ISBNs, unless their title
  disagrees with the cluster's (an ISBN the source gives to another book).

Each cluster is one edition, `core.editions` key `edition:<uuid>`. Its UUID
is kept from run to run: a cluster takes over the hub that most of its
identifiers already represent. Writes:
- core.editions: work_id, author_id, isbns, ids per source, and the golden
  values;
- vault.represents: edition:<uuid> -> each member record;
- vault.embodiment: work:<work_id> -> edition:<uuid> (source "booklist");
- vault.golden: edition:<uuid>, with each value's source and the notes.

Golden values, first source that has one (LC cataloguers first, then
ISBNdb's publisher feeds, then Open Library and Wikidata):
- title, subtitle: LC, Open Library, ISBNdb, Wikidata
- year: LC, Open Library unless it predates the work, ISBNdb, Wikidata
- publisher, pages: LC, Open Library, ISBNdb, Wikidata
- language: Open Library, LC, ISBNdb, Wikidata, else the ISBN's group
- format: ISBNdb, Open Library
"""
import argparse
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import vault_sources as V  # noqa: E402
from f.booklist import work_sources as W  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402
import work_upstream as WU  # noqa: E402
import work_xref as WX  # noqa: E402

q, now = AX.q, AX.now
ORDER = {"title": ["lccat", "openlibrary", "isbndb", "wikidata"],
         "subtitle": ["lccat", "openlibrary", "isbndb", "wikidata"],
         "year": ["lccat", "openlibrary", "isbndb", "wikidata"],
         "publisher": ["lccat", "openlibrary", "isbndb", "wikidata"],
         "pages": ["lccat", "openlibrary", "isbndb", "wikidata"],
         "language": ["openlibrary", "lccat", "isbndb", "wikidata"],
         "format": ["isbndb", "openlibrary"]}


class Union:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def join(self, a, b):
        self.p[self.find(a)] = self.find(b)


def members_by_work(author, works):
    """Every source edition record, with the work it is filed under."""
    out = []
    for w in works:
        for e in w["editions"]:
            out.append({"id": e["key"], "src": "openlibrary", "rec": e, "work": w})
        for e in w["wd_editions"]:
            if e.get("key"):
                e["language"] = [WX.lab(author, x) for x in e["language"]]
                e["publisher"] = [WX.lab(author, x) for x in e["publisher"]]
                out.append({"id": e["key"], "src": "wikidata", "rec": e, "work": w})
    return out


def verdicts_for(author):
    """ISBN arbiter verdicts for this author: {"<source>:<isbn>": verdict doc}."""
    try:
        rows = q("SELECT v.* FROM booklist.ops.isbn_verdicts AS v WHERE v.author_id = $a", {"a": author["id"]})
    except Exception:  # the collection or its index may not exist yet
        return {}
    return {f"{v['source']}:{v['isbn']}": v for v in rows}


OL_WRONG = ("ol_typo", "ol_wrong")
VERDICT_TEXT = {"ol_typo": "Open Library's ISBN is mistyped (bad check digit)",
                "ol_wrong": "Open Library has the wrong ISBN",
                "source_wrong": "the other source is wrong", "same_book": "the same book",
                "undecided": "undecided"}


def cluster(author, works, verdicts=None):
    """verdicts (from the ISBN arbiter) settle the disputed ISBNs: Open Library's ISBN dropped from
    its record (ol_typo, ol_wrong); the other source's record joined (same_book) or kept out."""
    verdicts = verdicts or {}
    drop = {(o, v["isbn"]): v for v in verdicts.values() if v["verdict"] in OL_WRONG for o in v["ol_records"]}
    members = members_by_work(author, works)
    u = Union()
    for m in members:
        u.find(m["id"])
        m["isbns"] = [i for i in m["rec"]["isbn"] if (m["id"], i) not in drop]
        m["dropped"] = [drop[(m["id"], i)] for i in m["rec"]["isbn"] if (m["id"], i) in drop]
        for i in m["isbns"]:
            u.join(m["id"], f"isbn:{i}")
    groups = {}
    for m in members:
        groups.setdefault(u.find(m["id"]), []).append(m)
    eds = []
    for ms in groups.values():
        isbns = sorted({i for m in ms for i in m["isbns"]})
        title = next((m["rec"]["title"] for m in ms if m["src"] == "openlibrary" and m["rec"].get("title")),
                     next((m["rec"]["title"] for m in ms if m["rec"].get("title")), None))
        extra, rejected = [], []
        for i in isbns:
            for s in ("isbndb", "lccat"):
                r = (author["isbn"].get(i) or {}).get(s) or {}
                if not r.get("title"):
                    continue
                same = WX.same_title(r["title"], title) or WX.same_title(r.get("title_long") or "", title) \
                    or any(WX.same_title(r["title"], m["rec"].get("title") or "") for m in ms)
                names = r.get("author_names") or []
                ours = any(WX.credits_ours(author, name=n) for n in names)
                elsewhere = not same and other_work(author, r["title"], ms[0]["work"]["id"])
                # a different title is a translation's when the record credits our author (unless it is
                # another of our author's works); with another author, or none, the arbiter decides
                ok = same or (ours and not elsewhere)
                v = verdicts.get(f"{s}:{i}")
                if v and v["verdict"] == "same_book":
                    ok = True
                elif v:
                    ok = False
                m = {"id": f"{s}:{i}", "src": s, "rec": r, "isbn": i, "title_differs": not same, "verdict": v}
                (extra if ok else rejected).append(m)
        eds.append({"members": ms + extra, "rejected": rejected, "isbns": isbns,
                    "works": sorted({m["work"]["id"] for m in ms}), "work": ms[0]["work"]})
    return eds


def pick(ed, attr, work_year):
    for s in ORDER[attr]:
        for m in sorted((m for m in ed["members"] if m["src"] == s), key=lambda m: m["id"]):  # stable tie-break
            r = m["rec"]
            v = r.get("year") if attr == "year" else r.get(attr)
            if attr == "year" and s == "openlibrary" and v and work_year and v < work_year:
                continue  # an Open Library date before the work: the known error
            if isinstance(v, list):
                v = "; ".join(str(x) for x in v if x) or None
            if v not in (None, ""):
                return v, m["id"]
    return None, None


def golden(author, ed):
    w = ed["work"]
    wy = (w.get("golden") or {}).get("year", (None,))[0] or w.get("year")
    g = {a: pick(ed, a, wy) for a in ORDER}
    lang_v, lang_from = g["language"]
    if lang_v:
        g["language"] = (WX.lang(str(lang_v).split(";")[0].strip().split("-")[0]), lang_from)
    elif ed["isbns"]:
        grp = next((l for p, l in WU.ISBN_GROUPS if ed["isbns"][0].startswith(p)), None)
        g["language"] = (grp, "isbn group") if grp else (None, None)
    notes = []
    ol = [m for m in ed["members"] if m["src"] == "openlibrary"]
    if len(ol) > 1:
        notes.append(f"{len(ol)} Open Library records: {', '.join(m['id'].split(':', 1)[1] for m in ol)}")
    for r in ed["rejected"]:
        v = r.get("verdict")
        notes.append(f"{W.LABELS[r['src']]} gives ISBN {r['isbn']} to another book: \"{r['rec']['title']}\""
                     + (f" (ISBN arbiter: {VERDICT_TEXT[v['verdict']]})" if v else ""))
    for m in ed["members"]:
        for v in m.get("dropped") or []:
            notes.append(f"ISBN {v['isbn']} taken off Open Library {m['id'].split(':', 1)[1]}: "
                         f"{VERDICT_TEXT[v['verdict']]}, it is \"{v['other_title']}\"")
    early = [m for m in ol if m["rec"].get("year") and wy and m["rec"]["year"] < wy]
    for m in early:
        notes.append(f"Open Library {m['id'].split(':', 1)[1]} is dated {m['rec'].get('date')}, before the work ({wy}); not used")
    for m in ed["members"]:
        if m.get("title_differs") and not m.get("verdict"):
            notes.append(f"{W.LABELS[m['src']]} titles it \"{m['rec']['title']}\" (a translated title?)")
    if len(ed["works"]) > 1:
        notes.append(f"filed under {len(ed['works'])} of our works")
    credits = [a for m in ed["members"] for a in m["rec"].get("authors", [])]
    others = sorted({a for a in credits if WX.credits_ours(author, a) is False})
    if others:
        notes.append("also credits " + ", ".join(f"{a.split(':', 1)[1]} ({(author['other_ol'].get(a) or {}).get('name')})"
                                                  for a in others))
    contrib = sorted({c for m in ed["members"] for c in m["rec"].get("contributors") or []})
    return g, notes, contrib


def assign_ids(eds):
    idents = sorted({m["id"] for e in eds for m in e["members"]})
    have = {}
    for n in range(0, len(idents), 200):
        for r in q("SELECT r.hub, r.identifier FROM booklist.vault.represents AS r "
                   "WHERE r.identifier IN $i AND r.hub LIKE 'edition:%'", {"i": idents[n:n + 200]}):
            have.setdefault(r["identifier"], []).append(r["hub"])
    taken = set()
    for e in sorted(eds, key=lambda e: -len(e["members"])):
        votes = {}
        for m in e["members"]:
            for h in have.get(m["id"], []):
                votes[h] = votes.get(h, 0) + 1
        best = next((h for h, _ in sorted(votes.items(), key=lambda x: -x[1]) if h not in taken), None)
        e["hub"] = best or f"edition:{uuid.uuid4()}"
        taken.add(e["hub"])


def build(author, works, verdicts=None):
    """verdicts: None reads the ISBN arbiter's from the database; {} builds without them."""
    for w in works:
        w.setdefault("golden", WX.golden_work(author, w))
    eds = cluster(author, works, verdicts_for(author) if verdicts is None else verdicts)
    for e in eds:
        e["golden"], e["notes"], e["contributors"] = golden(author, e)
    assign_ids(eds)
    eds.sort(key=lambda e: (e["work"]["title"], e["golden"]["year"][0] or 9999))
    return eds


def save(author, eds):
    t = now()
    core, reps, emb, gold = [], [], [], []
    for e in eds:
        g = {a: v for a, (v, _) in e["golden"].items()}
        ids = {}
        for m in e["members"]:
            ids.setdefault(m["src"], []).append(m["id"].split(":", 1)[1])
        core.append({"k": e["hub"].split(":", 1)[1], "v": {
            "type": "edition", "work_id": e["work"]["id"], "works": e["works"], "author_id": author["id"],
            "isbns": e["isbns"], "ids": ids, **g, "contributors": e["contributors"], "built_at": t}})
        for m in e["members"]:
            reps.append({"k": f"represents:{e['hub']}|{m['id']}", "v": {
                "type": "represents", "hub": e["hub"], "identifier": m["id"], "from": "edition_hub",
                "via": "isbn" if m["src"] in ("isbndb", "lccat") else "record", "built_at": t}})
        for wid in e["works"]:
            emb.append({"k": f"embodiment:work:{wid}>{e['hub']}", "v": {
                "type": "embodiment", "work_id": f"work:{wid}", "edition_id": e["hub"], "source": "booklist",
                "asserted_at": t}})
        gold.append({"k": e["hub"], "v": {
            "type": "golden", "entity": "edition", "edition_id": e["hub"], "work_id": e["work"]["id"],
            "author_id": author["id"], "values": {a: {"value": v, "from": s} for a, (v, s) in e["golden"].items()},
            "isbns": e["isbns"], "members": [m["id"] for m in e["members"]],
            "rejected": [r["id"] for r in e["rejected"]], "notes": e["notes"], "built_at": t}})
    hubs = sorted({e["hub"] for e in eds})
    # the author's hubs and links before this build (their represents links are what keeps UUIDs stable)
    before = q("SELECT RAW 'edition:' || META(c).id FROM booklist.core.editions AS c WHERE c.author_id = $a",
               {"a": author["id"]})
    # write first, then remove what this build no longer has: a failure part-way leaves the old links in
    # place, so the next run still finds them and keeps the same UUIDs
    for coll, ds in (("core.editions", core), ("vault.represents", reps), ("vault.embodiment", emb),
                     ("vault.golden", gold)):
        for n in range(0, len(ds), 200):
            q(f"UPSERT INTO booklist.{coll} (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": ds[n:n + 200]})
    scope = sorted(set(before) | set(hubs))
    keep_r, keep_e = {d["k"] for d in reps}, {d["k"] for d in emb}
    old_r = [k for k in q("SELECT RAW META(r).id FROM booklist.vault.represents AS r WHERE r.hub IN $h",
                          {"h": scope}) if k not in keep_r]
    old_e = [k for k in q("SELECT RAW META(e).id FROM booklist.vault.embodiment AS e WHERE e.edition_id IN $h",
                          {"h": scope}) if k not in keep_e]
    for coll, ks in (("vault.represents", old_r), ("vault.embodiment", old_e)):
        for n in range(0, len(ks), 500):
            q(f"DELETE FROM booklist.{coll} USE KEYS $k", {"k": ks[n:n + 500]})
    stale = [h.split(":", 1)[1] for h in before if h not in set(hubs)]
    if stale:
        q("DELETE FROM booklist.core.editions USE KEYS $k", {"k": stale})
        q("DELETE FROM booklist.vault.golden USE KEYS $k", {"k": [f"edition:{s}" for s in stale]})
    return {"editions": len(core), "represents": len(reps), "embodiment": len(emb), "stale_removed": len(stale),
            "links_removed": len(old_r) + len(old_e)}


def other_work(author, title, work_id):
    """True if the title is that of another of our author's works (the ISBN is filed under the wrong one)."""
    return any(w["id"] != work_id and WX.same_title(title, w.get("title")) for w in author.get("works") or [])


def load(name, verdicts=None):
    """The author, works and edition hub, from the vault."""
    http = requests.Session()
    http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
    stats = {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}
    author = WX.our_author(name)
    works = WX.gather(author, SimpleNamespace(max_age_days=None), AX.Fetcher(src=W), http, stats)
    return author, works, build(author, works, verdicts), stats


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--author", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    author, works, eds, stats = load(args.author)
    n_rec = sum(len(e["members"]) for e in eds)
    print(f"{author['name']}: {len(eds)} editions from {n_rec} source records; vault {stats}")
    for e in eds:
        g = e["golden"]
        srcs = {}
        for m in e["members"]:
            srcs[m["src"]] = srcs.get(m["src"], 0) + 1
        print(f"  {e['work']['title'][:24]:24} {str(g['year'][0] or '?'):5} {str(g['publisher'][0] or '?')[:28]:28} "
              f"{','.join(e['isbns'][:2]) or '-':28} {g['language'][0] or '?':3} "
              f"{' '.join(f'{k}:{v}' for k, v in sorted(srcs.items()))}"
              + (f"  | {'; '.join(e['notes'])}" if e["notes"] else ""))
    if not args.dry_run:
        print(save(author, eds))


if __name__ == "__main__":
    main()
