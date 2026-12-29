#!/usr/bin/env python3
"""Queue corrections and additions for the sources from one author's work
and edition findings (work_xref.py), by explicit rules.

    python pipelines/work_upstream.py --author "Edwidge Danticat" --dry-run
    python pipelines/work_upstream.py --author "Edwidge Danticat"

Rebuilds the author's works from the vault (no fetching when the vault is
fresh), then proposes, into ops.upstream (see upstream_queue.py):

Corrections
- edition_date: an Open Library edition dated before its work; or one whose
  date two other sources (ISBNdb, LC catalogue) agree on differently. The
  new value is the other sources' year where they give one.
- edition_author: an Open Library edition credits a placeholder or vendor
  author record ("n/a", "... Staff", "Unknown"): remove it, and credit our
  author if no other author is credited.
- edition_language: an edition with no language whose title differs from
  the work's: ISBNdb's language, else the ISBN's registration group.
- merge_editions: several Open Library edition records with one ISBN.
- replace_ol_id: a Wikidata work links an Open Library work that now
  redirects; link the target instead.
- move_ol_edition_id: a Wikidata work item carries an Open Library edition ID.

Additions (filling gaps)
- create_item: a work with no Wikidata item, when no item has its title as
  an English label.
- add_ol_id: a Wikidata work found by title that has no Open Library work link.

Wikidata proposals carry QuickStatements lines in data.quickstatements.
Nothing is sent. Findings no rule covers (a form disagreement, an ISBN that
two sources give to different books) stay for review.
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
import run_flow as R  # noqa: E402
import upstream_queue as U  # noqa: E402
import work_xref as WX  # noqa: E402

PLACEHOLDER = WX.PLACEHOLDER
ISBN_GROUPS = W.ISBN_GROUPS
OL_LANG = {"pt": "por", "fr": "fre", "es": "spa", "de": "ger", "it": "ita", "nl": "dut", "ja": "jpn", "en": "eng",
           "ko": "kor", "ru": "rus", "tr": "tur", "pl": "pol", "no": "nor", "sv": "swe", "da": "dan", "he": "heb",
           "zh": "chi"}  # MARC language codes
WD_LANG = {"en": "Q1860", "pt": "Q5146", "fr": "Q150", "es": "Q1321", "de": "Q188"}
WD_FORM = {"novel": "Q8261", "stories": "Q1279564"}


def ol_id(i):
    return i.split(":", 1)[1]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--author", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    http = requests.Session()
    http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
    stats = {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}
    author = WX.our_author(args.author)
    works = WX.gather(author, SimpleNamespace(max_age_days=None), AX.Fetcher(src=W), http, stats)
    main_ol = (author.get("ids") or {}).get("openlibrary")
    wd_author = next(iter(sorted(author["wd_ids"])), None)
    props, held = [], []
    import edition_hub  # imports work_xref
    verdicts = edition_hub.verdicts_for(author)

    def propose(source, kind, subject, text, **data):
        props.append({"k": f"{source}:{kind}:{subject}", "v": {"source": source, "kind": kind, "subject": subject,
                                                               "text": text, "data": {**data, "author": author["name"]}}})

    for w in works:
        w["golden"] = WX.golden_work(author, w)
        w["rows"] = WX.edition_rows(author, w, w["golden"])
        w["findings"] = WX.work_findings(author, w, w["golden"], w["rows"])
        title, gy = w["golden"]["title"][0] or w["title"], w["golden"]["year"][0]
        ol_eds = [e for e in w["rows"] if e["src"] == "openlibrary"]
        done = set()
        for e in ol_eds:
            k = ol_id(e["key"])
            # dates: before the work, or two other sources agree on another year
            years = {s: (c.get(s) or {}).get("year") for c in e["checks"].values() for s in ("isbndb", "lccat")
                     if (c.get(s) or {}).get("year")}
            agreed = set(years.values())
            if e.get("year") and gy and e["year"] < gy:
                new = next(iter(agreed)) if len(agreed) == 1 else None
                if new and (new == e["year"] or new < gy):
                    # the other sources agree with Open Library: the edition date stands, and the work's
                    # year is what needs checking
                    held.append(f"{title}: Open Library edition {k} is dated {e['year']}, before the work ({gy}), "
                                f"and {', '.join(W.LABELS[s] for s in years)} agree{'s' if len(years) == 1 else ''} "
                                f"({new}): check the work's year, not the edition")
                    done.add(k)
                    continue
                propose("openlibrary", "edition_date", k,
                        f"\"{title}\": Open Library edition {k} is dated \"{e.get('date')}\", before the work was "
                        f"published ({gy}). " + (f"{', '.join(W.LABELS[s] for s in years)} date{'s' if len(years) == 1 else ''} "
                                                 f"its ISBN {new}: set the date to {new}." if new else
                                                 "No other source dates its ISBN: the date needs checking.")
                        + " Open Library takes a work's first-publication year from its earliest edition.",
                        edition=k, isbn=e["isbn"], was=e.get("date"), value=new, evidence=years)
                done.add(k)
            elif len(years) == 2 and len(agreed) == 1 and e.get("year") and abs(next(iter(agreed)) - e["year"]) > 1:
                new = next(iter(agreed))
                propose("openlibrary", "edition_date", k,
                        f"\"{title}\": Open Library edition {k} (ISBN {', '.join(e['isbn'])}) is dated "
                        f"\"{e.get('date')}\"; ISBNdb and the LC catalogue both give {new}. Set the date to {new}.",
                        edition=k, isbn=e["isbn"], was=e.get("date"), value=new, evidence=years)
                done.add(k)
            # placeholder or vendor author records
            # only author records that were fetched and have a name: a failed fetch is not a placeholder
            junk = [a for a in e["authors"] if a not in author["ol_ids"]
                    and (author["other_ol"].get(a) or {}).get("name")
                    and (PLACEHOLDER.match(author["other_ol"][a]["name"])
                         or len(re.sub(r"[^A-Za-z]", "", author["other_ol"][a]["name"])) <= 1)]
            if junk:
                ours_too = any(a in author["ol_ids"] for a in e["authors"])
                names = ", ".join(f"{ol_id(a)} (\"{author['other_ol'][a]['name']}\")" for a in junk)
                propose("openlibrary", "edition_author", k,
                        f"\"{title}\": Open Library edition {k} credits {names}, a placeholder or vendor record, "
                        + ("as a co-author: remove it." if ours_too else f"as its author: credit {main_ol} "
                           f"({author['name']}) instead."),
                        edition=k, remove=junk, add=None if ours_too else main_ol)
            # a translation with no language
            if not e["language"] and e.get("title") and not WX.same_title(e["title"], title):
                isbn = next(iter(e["isbn"]), None)
                db = WX.lang(next(iter((e["checks"].get(isbn, {}).get("isbndb") or {}).get("language") or []), None) or "") if isbn else None
                db = (db or "").split("-")[0] or None
                grp = next((l for p, l in ISBN_GROUPS if isbn and isbn.startswith(p)), None)
                lg = db or grp
                if lg and lg != (w["golden"]["language"][0] or "en") and lg not in OL_LANG:
                    held.append(f"{title}: Open Library edition {k} has no language; {lg} has no Open Library "
                                f"language code in OL_LANG yet")
                elif lg and lg != (w["golden"]["language"][0] or "en"):
                    propose("openlibrary", "edition_language", k,
                            f"\"{title}\": Open Library edition {k} (\"{e['title']}\", {'; '.join(e['publisher'])}) has no "
                            f"language. {'ISBNdb gives ' + db if db else 'Its ISBN is registered in a ' + lg + ' group'}"
                            + (f"{', and its ISBN group agrees' if db and grp == db else ''}: set /languages/{OL_LANG.get(lg, lg)}."),
                            edition=k, value=OL_LANG[lg], isbndb=db, isbn_group=grp)
        for f in w["findings"]:
            d = f["data"]
            if f["check"] == "ol_duplicate_edition":
                if any(v["verdict"] in ("ol_wrong", "ol_typo") for k_, v in verdicts.items()
                       if k_.endswith(":" + d["isbn"])):
                    held.append(f"{title}: Open Library has several records for ISBN {d['isbn']}, but the ISBN "
                                f"arbiter says a record holds it wrongly: no merge proposed")
                    continue
                eds = [ol_id(x) for x in d["editions"]]
                propose("openlibrary", "merge_editions", d["isbn"],
                        f"\"{title}\": Open Library has {len(eds)} edition records for ISBN {d['isbn']} "
                        f"({', '.join(eds)}). Request a merge.", isbn=d["isbn"], editions=eds)
            elif f["check"] == "ol_duplicate_work" and "redirect" in f["text"]:
                q_ = ol_id(d["wikidata"])
                old, new = ol_id(d["theirs"]), ol_id(d["ours"])
                propose("wikidata", "replace_ol_id", f"{q_}:{old}",
                        f"\"{title}\": Wikidata {q_} links Open Library work {old}, which redirects to {new}. "
                        f"Replace the Open Library ID (P648).", item=q_, was=old, value=new,
                        quickstatements=[f'-{q_}|P648|"{old}"', f'{q_}|P648|"{new}"'])
            elif f["check"] == "wd_ol_edition":
                q_ = ol_id(d["wikidata"])
                eds = [ol_id(x) for x in d["editions"]]
                propose("wikidata", "move_ol_edition_id", q_,
                        f"\"{title}\": Wikidata work {q_} carries Open Library edition ID{'s' if len(eds) > 1 else ''} "
                        f"{', '.join(eds)} in P648, which on a work should name the work. Remove "
                        f"{'them' if len(eds) > 1 else 'it'} (or move to an edition item).",
                        item=q_, editions=eds, quickstatements=[f'-{q_}|P648|"{x}"' for x in eds])
            elif f["check"] == "wd_no_ol_link":
                q_ = ol_id(d["wikidata"])
                propose("wikidata", "add_ol_id", q_, f"\"{title}\": Wikidata {q_} has no Open Library work ID; add "
                        f"{w['ol']} (P648).", item=q_, value=w["ol"], quickstatements=[f'{q_}|P648|"{w["ol"]}"'])
            elif f["check"] == "wd_missing":
                hits = WX.sparql(f"label:{WX.digest([title])}",
                                 'SELECT ?w WHERE { ?w rdfs:label "%s"@en }' % title.replace('"', ""), http)
                if hits:
                    held.append(f"{title}: no Wikidata work found, but items with that label exist: "
                                + ", ".join(h["w"].rsplit("/", 1)[-1] for h in hits))
                    continue
                qs = ["CREATE", f'LAST|Len|"{title}"', f'LAST|Den|"{gy} book by {author["name"]}"' if gy else None,
                      "LAST|P31|Q7725634", f"LAST|P7937|{WD_FORM[w['form']]}" if w.get("form") in WD_FORM else None,
                      f"LAST|P50|{ol_id(wd_author)}" if wd_author else None, f'LAST|P1476|en:"{title}"',
                      f"LAST|P577|+{gy}-00-00T00:00:00Z/9" if gy else None,
                      f"LAST|P407|{WD_LANG[w['golden']['language'][0] or 'en']}"
                      if (w['golden']['language'][0] or 'en') in WD_LANG else None, f'LAST|P648|"{w["ol"]}"']
                propose("wikidata", "create_item", w["ol"],
                        f"\"{title}\" ({gy}, {author['name']}) has no Wikidata item: create one (literary work, "
                        f"{w.get('form')}, author {ol_id(wd_author) if wd_author else '?'}, published {gy}, Open Library "
                        f"{w['ol']}).", work=w["ol"], title=title, year=gy, form=w.get("form"),
                        quickstatements=[x for x in qs if x])
            elif f["check"] in ("isbn_title", "isbn_author") and f["subject"] in verdicts:
                continue  # settled by the ISBN arbiter, which queues its own corrections
            elif f["check"] not in ("isbn_dates", "edition_early", "edition_author", "year"):
                held.append(f"{title}: {f['text']}")

    print(f"proposals: {len(props)}")
    for p in props:
        print(f"  {p['k']}\n      {p['v']['text']}")
    print(f"left for review: {len(held)}")
    for h in held:
        print(f"  {h}")
    if not args.dry_run:
        U.enqueue(props, by="work_upstream")
        print("queued")


if __name__ == "__main__":
    main()
