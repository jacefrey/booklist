#!/usr/bin/env python3
"""Decide disputed ISBNs: when Open Library files an ISBN under one of our
editions and ISBNdb or the LC catalogue gives it to another book (or under
another title), which is right?

    python pipelines/isbn_arbiter.py --author "Philip Roth" --dry-run
    python pipelines/isbn_arbiter.py --author "Philip Roth"

The disputes come from the edition hub (edition_hub.py) built without
verdicts. Each is settled by explicit rules, in this order:

1. The source's own record. It is the same book when it credits our author
   (a different title is then a translation's or a variant), or when its
   title matches and it credits no one else; or when its title is in
   another script and the ISBN is registered in another language's group.
   No lookups are needed then.
2. Otherwise the evidence is weighed, each item for "ours" (the ISBN is our
   edition's, so the source is wrong) or "other" (the ISBN is the other
   book's, so Open Library is wrong):
   - check digit: an ISBN Open Library holds as written with a bad check
     digit, which becomes the disputed ISBN-13 only by conversion, is a typo
     (verdict ol_typo, whatever else is found);
   - provenance: Open Library's source_records. Only bookseller imports
     (bwb, amazon, promise, idb) count for "other" (+1); a library record
     or a scan (marc, ia) for "ours" (+2);
   - pages: Open Library's page count matching the other book's and none of
     our work's other editions (+1 other), or the reverse (+1 ours);
   - registrant: another edition of our work, from the same publisher,
     carries the same registrant prefix (+1 ours);
   - witnesses by ISBN: Google Books (only volumes carrying the ISBN), LC
     catalogue, LIBRIS, DNB, BnF catalogue, Internet Archive and Wikidata.
     A record with our title or author counts +2 ours; with the other
     book's, +2 other; Open Library works by another author holding the
     ISBN, +1 other.
   Verdict: ol_wrong when "other" leads by 2 or more, source_wrong when
   "ours" does, else undecided.
3. For ol_typo and ol_wrong, the edition's own ISBN is searched for (ISBNdb
   and Google Books title searches): an edition by our author, same year,
   same publisher, carrying an ISBN none of our editions has. Only a single
   match is proposed.

Writes ops.isbn_verdicts (key "<source>:<isbn>"), which edition_hub.py
applies, and proposes corrections into ops.upstream:
- openlibrary fix_isbn (ol_typo) or remove_isbn (ol_wrong), with the
  candidate ISBN if one was found;
- isbndb or lccat wrong_record (source_wrong).
Every ISBN Open Library holds with a bad check digit is proposed for
fixing too (openlibrary invalid_isbn), disputed or not.
"""
import argparse
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import vault_sources as V  # noqa: E402
from f.booklist import work_sources as W  # noqa: E402
import author_xref as AX  # noqa: E402
import edition_hub as EH  # noqa: E402
import run_flow as R  # noqa: E402
import upstream_queue as U  # noqa: E402
import work_xref as WX  # noqa: E402

q, now = AX.q, AX.now
WEAK = ("bwb:", "amazon:", "promise:", "idb:")
STRONG = ("marc:", "ia:", "marc_")
BY_ISBN = ("gbooks", "libris", "dnb", "bnfcat", "ia", "ol-isbn")
STOP = {"books", "book", "press", "publishing", "publishers", "publisher", "inc", "group", "limited", "ltd", "co",
        "company", "the", "and", "of", "distributed", "by", "brand", "incorporated", "llc", "pub", "pr"}


def tokens(s):
    return {t for t in re.findall(r"[a-z]+", WX.NM.ascii_low(s))
            if t not in STOP and len(t) > 1}


def latin(s):
    """Is the title written in Latin letters (ignoring bracketed notes like "(HardCover)")?"""
    return bool(re.search(r"[A-Za-z]", re.sub(r"\(.*?\)|\[.*?\]", "", s or "")))


class Arbiter:
    def __init__(self, author, works, eds, stats):
        self.author, self.works, self.eds, self.stats = author, works, eds, stats
        self.fetcher = AX.Fetcher(src=W)
        self.http = requests.Session()
        self.http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
        self.ranges = W.parse_ranges(self.body("isbnrange:current"))
        self.raw = {}  # OL edition id -> raw record
        bodies = AX.load_records([f"ol-editions:{w['ol']}" for w in works], self.fetcher, None, stats, src=W)
        for b in bodies.values():
            for e in (b.get("body") or {}).get("entries", []):
                self.raw[f"openlibrary:{W.ol_key(e.get('key'))}"] = e

    def body(self, ident):
        r = AX.load_records([ident], self.fetcher, None, self.stats, src=W).get(ident) or {}
        return r.get("body")

    def bodies(self, idents):
        return {i: r.get("body") for i, r in AX.load_records(idents, self.fetcher, None, self.stats, src=W).items()}

    # ------------------------------------------------------------ disputes

    def disputes(self):
        out = []
        for e in self.eds:
            for r in e["rejected"]:
                out.append(self.dispute(e, r))
            for m in e["members"]:
                if m["src"] in ("isbndb", "lccat") and m.get("title_differs"):
                    out.append(self.dispute(e, m))
        return out

    def dispute(self, e, r):
        i = r["isbn"]
        ols = [m for m in e["members"] if m["src"] == "openlibrary" and i in m["rec"]["isbn"]]
        return {"edition": e, "isbn": i, "source": r["src"], "rec": r["rec"], "ol": ols,
                "work": e["work"], "title": next((m["rec"]["title"] for m in ols if m["rec"].get("title")),
                                                 e["work"]["title"])}

    # ------------------------------------------------------------ step 1: the source's own record

    def own_record(self, d):
        r, a = d["rec"], self.author
        names = [n for n in r.get("author_names") or [] if not WX.PLACEHOLDER.match(n)]
        ours = [n for n in names if WX.credits_ours(a, name=n)]
        others = [n for n in names if n not in ours]
        same = WX.same_title(r["title"], d["title"]) or WX.same_title(r.get("title_long") or "", d["title"]) \
            or WX.same_title(r["title"], d["work"]["title"])
        wlang = d["work"]["golden"]["language"][0] or "en"
        glang = W.isbn_language(d["isbn"])
        if ours and not same and EH.other_work(a, r["title"], d["work"]["id"]):
            return None, (f"{W.LABELS[d['source']]} credits our author, but \"{r['title']}\" is another of their "
                          f"works: the ISBN may be filed under the wrong one")
        if ours:
            return "same_book", f"{W.LABELS[d['source']]} credits our author ({ours[0]}); the title is a variant or a translation's"
        if same and not others:
            return "same_book", f"{W.LABELS[d['source']]} has the same title and credits no other author"
        if not latin(r["title"]) and glang and glang != wlang and not [n for n in others if latin(n)]:
            # (a name in another script can't be compared with ours: a translation credits the author so)
            return "same_book", (f"{W.LABELS[d['source']]}'s title is in another script and the ISBN is registered "
                                 f"in a {glang} group: a translation")
        if same:
            return None, f"same title, but {W.LABELS[d['source']]} credits {', '.join(others)}"
        return None, None

    # ------------------------------------------------------------ step 2: evidence

    def weigh(self, d):
        ev = []  # (side, weight, text)
        i, a = d["isbn"], self.author
        r = d["rec"]
        other_title = r["title"]
        other_names = [n for n in r.get("author_names") or [] if not WX.PLACEHOLDER.match(n)]
        typo = []
        for m in d["ol"]:
            raw = self.raw.get(m["id"]) or {}
            vals = [x for f in ("isbn_10", "isbn_13") for x in raw.get(f, [])]
            if not any(W.valid_isbn(x) and W.isbn13(x) == i for x in vals):  # held validly too: no typo
                for x in raw.get("isbn_10", []):  # a typo shows only by conversion from an ISBN-10
                    if W.isbn13(x) == i and not W.valid_isbn(x):
                        typo.append((m["id"], x))
            srcs = raw.get("source_records") or []
            if srcs and all(s.startswith(WEAK) for s in srcs):
                ev.append(("other", 1, f"Open Library {m['id'].split(':', 1)[1]} comes only from bookseller imports "
                                       f"({', '.join(srcs)})"))
            elif any(s.startswith(STRONG) for s in srcs) or raw.get("ocaid"):
                ev.append(("ours", 2, f"Open Library {m['id'].split(':', 1)[1]} comes from a library record or a scan "
                                      f"({', '.join(srcs) or 'ocaid ' + raw.get('ocaid')})"))
        # provenance counts once per side, however many duplicate records carry it
        seen, kept = set(), []
        for e in ev:
            if (e[0], e[1]) not in seen:
                seen.add((e[0], e[1]))
                kept.append(e)
        ev = kept
        for oid, x in typo[:1]:
            ev.append(("other", 3, f"Open Library {oid.split(':', 1)[1]} holds ISBN {x}, whose check digit is invalid; "
                                   f"converted to ISBN-13 it becomes {i}"))
        # pages
        olp = {self.pages(m["rec"].get("pages")) for m in d["ol"]} - {None}
        rp = self.pages(r.get("pages"))
        typical = {self.pages(x["rec"].get("pages")) for e in self.eds if e["work"]["id"] == d["work"]["id"]
                   for x in e["members"] if x["id"] not in {m["id"] for m in d["ol"]} and x["id"] != f"{d['source']}:{i}"
                   and x["src"] in ("openlibrary", "isbndb", "lccat")} - {None}
        near = lambda p, ps: any(abs(p - x) <= 3 for x in ps)  # noqa: E731
        if olp and rp and len(typical) >= 2:
            p = next(iter(olp))
            if near(p, {rp}) and not near(p, typical):
                ev.append(("other", 1, f"Open Library's {p} pages match the other book ({rp}), not our work's editions "
                                       f"({', '.join(map(str, sorted(typical)[:6]))})"))
            elif near(p, typical) and not near(p, {rp}):
                ev.append(("ours", 1, f"Open Library's {p} pages match our work's other editions, not the other book's {rp}"))
        # registrant prefix shared with another edition of our work from the same publisher
        _, reg, _ = W.split_isbn(i, self.ranges)
        pub = set().union(*[tokens(p) for m in d["ol"] for p in m["rec"].get("publisher") or []] or [set()])
        if reg and pub:
            for e in self.eds:
                if e["work"]["id"] != d["work"]["id"] or e is d["edition"]:
                    continue
                epub = tokens(e["golden"]["publisher"][0] or "")
                if epub & pub and any(W.split_isbn(x, self.ranges)[1] == reg for x in e["isbns"]):
                    ev.append(("ours", 1, f"another {e['golden']['publisher'][0]} edition of this work also has "
                                          f"registrant {reg}"))
                    break
        # witnesses by ISBN
        bodies = self.bodies([f"{s}:{i}" for s in BY_ISBN + ("lccat",)])
        recs = []
        for s in BY_ISBN:
            recs += W.WITNESSES[s](bodies.get(f"{s}:{i}"), i)
        lc = W.parse_lccat(bodies.get(f"lccat:{i}"), i)
        if lc.get("title") and d["source"] != "lccat":
            recs.append(W.witness("lccat", f"lccat:{i}", lc["title"], lc["author_names"], "; ".join(lc["publisher"]),
                                  lc.get("date"), lc.get("pages"), lc["isbn"]))
        recs += self.wikidata(i)
        members = {m["id"] for m in d["edition"]["members"]}
        counted = set()  # one vote per source and side: two DNB records for one ISBN are one witness
        for w in recs:
            if w["id"] in members:
                continue  # already in the cluster: the claim, not an independent witness
            side = self.side(w, d, other_title, other_names)
            if w["src"] == "ol-isbn":
                if w["id"] == f"openlibrary:{d['work']['ol']}" or side == "ours":
                    continue  # our own work holding it is the claim, not a witness
                if any(x in a["ol_ids"] for x in w.get("author_ids", [])) or ("ol-isbn", "other") in counted:
                    continue
                counted.add(("ol-isbn", "other"))
                ev.append(("other", 1, f"Open Library also files it under {w['id'].split(':', 1)[1]} "
                                       f"\"{w['title']}\" ({', '.join(w['authors'][:2])})"))
                continue
            if side and (w["src"], side) not in counted:
                counted.add((w["src"], side))
                ev.append((side, 2, f"{W.LABELS.get(w['src'], w['src'])} {w['id'].split(':', 1)[1]}: \"{w['title']}\" "
                                    f"({', '.join(w['authors'][:2]) or 'no author'})"))
        return ev, typo, [w["src"] for w in recs]

    def side(self, w, d, other_title, other_names):
        a = self.author
        t = w.get("title") or ""
        ours_t = WX.same_title(t, d["title"]) or WX.same_title(t, d["work"]["title"])
        other_t = WX.same_title(t, other_title)
        ours_a = any(WX.credits_ours(a, name=n) for n in w["authors"])
        other_a = any(AX.same_name(n, o) for n in w["authors"] for o in other_names)
        ours, other = (ours_t and not other_t) or ours_a, (other_t and not ours_t) or other_a
        if ours and not other:
            return "ours"
        if other and not ours:
            return "other"
        return None

    def wikidata(self, i):
        hy, _, _ = W.split_isbn(i, self.ranges)
        i10 = W.isbn10(i)
        vals = [x for x in (hy, i, i10) if x]
        if hy and i10:
            vals.append(hy[4:-1] + i10[-1])  # the ISBN-10 hyphenated like the 13
        body = WX.sparql(f"isbn-items:{i}", """SELECT ?e ?eLabel ?aLabel WHERE {
  VALUES ?v { %s } { ?e wdt:P212 ?v } UNION { ?e wdt:P957 ?v }
  OPTIONAL { { ?e wdt:P50 ?a } UNION { ?e wdt:P629/wdt:P50 ?a } }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en,mul". } }""" % " ".join(f'"{v}"' for v in vals),
                         self.http)
        out = {}
        for row in body:
            qid = row["e"].rsplit("/", 1)[-1]
            w = out.setdefault(qid, W.witness("wikidata", f"wikidata:{qid}", row.get("eLabel"), [], isbns=[i]))
            if row.get("aLabel"):
                w["authors"].append(row["aLabel"])
        return list(out.values())

    @staticmethod
    def pages(p):
        m = re.search(r"\d+", str(p or ""))
        return int(m.group()) if m and 20 <= int(m.group()) <= 5000 else None

    # ------------------------------------------------------------ step 3: the edition's own ISBN

    def candidates(self, d):
        used = {x for e in self.eds for x in e["isbns"]} | {d["isbn"]}
        recs = []
        for m in d["ol"]:
            rec = m["rec"]
            pub = set().union(*[tokens(p) for p in rec.get("publisher") or []] or [set()])
            yr = rec.get("year")
            if not pub or not yr:
                continue
            t = d["work"]["title"]
            key = re.sub(r"\s+", " ", WX.NM.ascii_low(t)).strip()
            found = W.parse_isbndb_search(self.body(f"isbndb-title:{key}"))
            found += W.parse_gbooks(self.body(f"gbooks-search:{key}|{self.author['name']}"))
            for w in found:
                if not any(WX.credits_ours(self.author, name=n) for n in w["authors"]):
                    continue
                if w["year"] != yr or not (tokens(w.get("publisher") or "") & pub):
                    continue
                for x in w["isbns"]:
                    if x not in used:
                        recs.append((x, w))
        uniq = sorted({x for x, _ in recs})
        if len(uniq) == 1:
            w = next(w for x, w in recs if x == uniq[0])
            return {"isbn": uniq[0], "from": w["src"], "title": w["title"], "publisher": w.get("publisher"),
                    "year": w["year"]}, uniq
        return None, uniq

    # ------------------------------------------------------------ run

    def decide(self, d):
        v, why = self.own_record(d)
        doc = {"type": "isbn_verdict", "isbn": d["isbn"], "source": d["source"], "author_id": self.author["id"],
               "work_id": d["work"]["id"], "edition_id": d["edition"]["hub"],
               "ol_records": [m["id"] for m in d["ol"]], "other_title": d["rec"]["title"],
               "other_authors": d["rec"].get("author_names") or [], "our_title": d["title"],
               "decided_at": now(), "decided_by": "isbn_arbiter"}
        if v:
            return {**doc, "verdict": v, "score": {"ours": 0, "other": 0},
                    "evidence": [{"side": "ours", "weight": 0, "text": why}], "witnesses": [], "candidate": None}
        ev, typo, seen = self.weigh(d)
        if why:
            ev.insert(0, ("note", 0, why))
        ours = sum(wt for s, wt, _ in ev if s == "ours")
        other = sum(wt for s, wt, _ in ev if s == "other")
        if typo:
            verdict = "ol_typo"
        elif other - ours >= 2:
            verdict = "ol_wrong"
        elif ours - other >= 2:
            verdict = "source_wrong"
        else:
            verdict = "undecided"
        cand, considered = self.candidates(d) if verdict in EH.OL_WRONG else (None, [])
        return {**doc, "verdict": verdict, "score": {"ours": ours, "other": other},
                "evidence": [{"side": s, "weight": wt, "text": t} for s, wt, t in ev],
                "typo": [{"record": o, "written": x} for o, x in typo], "witnesses": sorted(set(seen)),
                "candidate": cand, "candidates_considered": considered}

    def invalid(self):
        """Every ISBN Open Library holds, for our works, with a bad check digit."""
        out = []
        for e in self.eds:
            for m in e["members"]:
                raw = self.raw.get(m["id"]) or {}
                for f in ("isbn_10", "isbn_13"):
                    for x in raw.get(f, []):
                        if not W.valid_isbn(x):
                            out.append({"record": m["id"], "field": f, "written": x, "as13": W.isbn13(x),
                                        "title": m["rec"].get("title"), "work": e["work"]["title"]})
        return out


def proposals(vs, bad):
    props = []

    def propose(source, kind, subject, text, **data):
        props.append({"k": f"{source}:{kind}:{subject}", "v": {"source": source, "kind": kind, "subject": subject,
                                                               "text": text, "data": data}})

    for v in vs:
        ev = "; ".join(e["text"] for e in v["evidence"] if e["side"] in ("other", "ours"))[:900]
        cand = v.get("candidate")
        fix = (f" The edition's own ISBN looks to be {cand['isbn']} ({cand['from']}: {cand['publisher']}, {cand['year']})."
               if cand else " Its own ISBN is not known.")
        for o in v["ol_records"]:
            oid = o.split(":", 1)[1]
            if v["verdict"] == "ol_typo":
                written = next((t["written"] for t in v["typo"] if t["record"] == o), None)
                if not written:
                    continue
                n = sum(1 for t in v["typo"] if t["written"] == written)
                printed = (f" {n} Open Library records hold the same number, so the book may print it that way."
                           if n > 1 else "")
                propose("openlibrary", "fix_isbn", f"{oid}:{written}",
                        f"Open Library {oid} (\"{v['our_title']}\") holds ISBN {written}, whose check digit is invalid; "
                        f"converted to ISBN-13 it becomes {v['isbn']}, which is \"{v['other_title']}\".{printed} Check it "
                        f"against the book; keep it, if at all, only as an invalid ISBN-10, with no ISBN-13 derived from it."
                        + fix,
                        edition=oid, isbn=v["isbn"], written=written, candidate=cand, verdict=v["verdict"])
            elif v["verdict"] == "ol_wrong":
                propose("openlibrary", "remove_isbn", f"{oid}:{v['isbn']}",
                        f"Open Library {oid} (\"{v['our_title']}\") has ISBN {v['isbn']}, which belongs to "
                        f"\"{v['other_title']}\" ({', '.join(v['other_authors'][:2])}). Evidence: {ev}." + fix,
                        edition=oid, isbn=v["isbn"], candidate=cand, verdict=v["verdict"])
        if v["verdict"] == "source_wrong":
            propose(v["source"], "wrong_record", v["isbn"],
                    f"{W.LABELS[v['source']]} gives ISBN {v['isbn']} to \"{v['other_title']}\", but it is "
                    f"\"{v['our_title']}\". Evidence: {ev}.", isbn=v["isbn"], verdict=v["verdict"])
    disputed = {(t["record"], t["written"]) for v in vs for t in v.get("typo") or []}
    for b in bad:
        if (b["record"], b["written"]) in disputed:
            continue
        oid = b["record"].split(":", 1)[1]
        propose("openlibrary", "invalid_isbn", f"{oid}:{b['written']}",
                f"Open Library {oid} (\"{b['title']}\") has {b['field']} {b['written']}, whose check digit is "
                f"invalid. Check it against the book.", edition=oid, written=b["written"], field=b["field"])
    return list({p["k"]: p for p in props}.values())  # one per key: ISBNdb and LC can dispute one ISBN


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--author", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    author, works, eds, stats = EH.load(args.author, verdicts={})
    arb = Arbiter(author, works, eds, stats)
    ds = arb.disputes()
    vs = [arb.decide(d) for d in ds]
    bad = arb.invalid()
    print(f"{author['name']}: {len(ds)} disputed ISBNs; vault {stats}")
    for v in sorted(vs, key=lambda v: (v["verdict"] == "same_book", v["isbn"])):
        print(f"\n  {v['isbn']} {W.LABELS[v['source']]} \"{v['other_title']}\" vs ours \"{v['our_title']}\" -> "
              f"{v['verdict'].upper()}  (ours {v['score']['ours']}, other {v['score']['other']})")
        for e in v["evidence"]:
            print(f"      [{e['side']} {e['weight']}] {e['text']}")
        if v.get("candidate"):
            print(f"      candidate ISBN: {v['candidate']}")
        elif v.get("candidates_considered"):
            print(f"      candidates (not single): {v['candidates_considered']}")
    print(f"\ninvalid check digits on Open Library: {len(bad)}")
    for b in bad:
        print(f"  {b['record']} {b['field']} {b['written']} ({b['work']})")
    props = proposals(vs, bad)
    print(f"\nproposals: {len(props)}")
    for p in props:
        print(f"  {p['k']}\n      {p['v']['text'][:300]}")
    if args.dry_run:
        return
    stale = q("SELECT RAW META(v).id FROM booklist.ops.isbn_verdicts AS v WHERE v.author_id = $a", {"a": author["id"]})
    keep = {f"{v['source']}:{v['isbn']}" for v in vs}
    gone = [k for k in stale if k not in keep]
    if gone:
        q("DELETE FROM booklist.ops.isbn_verdicts USE KEYS $k", {"k": gone})
    docs = [{"k": f"{v['source']}:{v['isbn']}", "v": v} for v in vs]
    for n in range(0, len(docs), 100):
        q("UPSERT INTO booklist.ops.isbn_verdicts (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
          {"docs": docs[n:n + 100]})
    U.enqueue(props, by="isbn_arbiter")
    print(f"saved {len(docs)} verdicts; queued {len(props)} proposals")


if __name__ == "__main__":
    main()
