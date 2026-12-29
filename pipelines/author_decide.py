#!/usr/bin/env python3
"""Propose decisions for the open findings of a reference set, by explicit
rules, and the corrections to send to sources.

    python pipelines/author_decide.py --set authors-most-works --dry-run
    python pipelines/author_decide.py --set authors-most-works

Reads each proposed author's open findings from vault.golden (written by
author_xref.py) and writes, for those a rule settles:
- ops.decisions: one per finding, keyed by the finding's key, status
  accepted. author_xref.py shows the finding as resolved, and the
  apply_decisions flow applies it to core (relinks, identities, work years).
- ops.upstream: corrections for the source that holds the error, queued as
  proposed (see upstream_queue.py). Nothing is sent anywhere by this script.

Findings no rule settles stay open for review. The rules:
- relink: our link redirects, or names another person, or nothing supports it, or the record the
  sources point to leads by two or more, or by one when ours has at most one.
- tie: for a source we can't read directly, accept and report the duplicate.
- identity: keep a pen-name or persona record as another identity.
- missing: add an identifier with support from two or more records.
- bad_death_date: accept (the golden record already ignores it); report to
  the source.
- name: accept a name written in another script or transliteration.
- work_date: take the earliest publication year from the work's Wikidata
  item, found among the author's works by title; correct core, and propose
  the fix to Open Library. Left open when Wikidata has no match.
"""
import argparse
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import name_match as NM  # noqa: E402
from f.booklist import vault_sources as V  # noqa: E402
import run_flow as R  # noqa: E402
from author_xref import same_name  # noqa: E402
import upstream_queue as U  # noqa: E402

WDQ = "https://query.wikidata.org/sparql"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def q(statement, params=None):
    return R.query_direct(statement, params or {})


def works_by(qid, session):
    """Wikidata works by an author, with their earliest publication year; kept in the vault."""
    ident = f"wdq:works-by:{qid}"
    latest = q("SELECT RAW d FROM booklist.vault.response AS d USE KEYS $k", {"k": [f"latest:{ident}"]})
    if latest:
        b = q("SELECT RAW d.body FROM booklist.vault.response AS d USE KEYS $k", {"k": [latest[0]["response"]]})
        if b:
            return b[0]
    query = ("SELECT ?w ?label (MIN(YEAR(?d)) AS ?y) WHERE { ?w wdt:P50 wd:%s . "
             "?w rdfs:label ?label FILTER(LANG(?label) = 'en') OPTIONAL { ?w wdt:P577 ?d } } "
             "GROUP BY ?w ?label" % qid)
    for attempt in range(3):
        r = session.post(WDQ, data={"query": query}, timeout=120)
        if r.status_code == 200:
            break
        time.sleep(10 * (attempt + 1))
    r.raise_for_status()
    body = [{"qid": x["w"]["value"].rsplit("/", 1)[-1], "title": x["label"]["value"],
             "year": int(x["y"]["value"]) if x.get("y") else None} for x in r.json()["results"]["bindings"]]
    h = hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
    rk, t = f"resp:{ident}:{h}", now()
    q("UPSERT INTO booklist.vault.response (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": [
        {"k": rk, "v": {"type": "response", "identifier": ident, "scheme": "wdq", "endpoint": "wdq:works-by",
                        "url": WDQ + "?query=" + quote(query), "status": 200, "fetched_at": t, "body": body}},
        {"k": f"latest:{ident}", "v": {"type": "latest", "identifier": ident, "response": rk, "status": 200,
                                       "checked_at": t, "changed_at": t}}]})
    time.sleep(1)
    return body


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", required=True, help="reference set name")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    refs = q("SELECT r.author_id, r.name FROM booklist.ops.reference AS r WHERE r.`set` = $s "
             "ORDER BY r.n_works DESC, r.name", {"s": args.set})
    golden = {g["author_id"]: g for g in q("SELECT RAW g FROM booklist.vault.golden AS g USE KEYS $k",
                                           {"k": [f"author:{r['author_id']}" for r in refs]})}
    http = requests.Session()
    http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
    decisions, upstream, left = [], [], []
    t = now()

    def decide(f, kind, reason, **data):
        decisions.append({"k": f["key"], "v": {"type": "decision", "kind": kind, "status": "accepted",
                                               "entity": "author", "author_id": f["key"].split(":")[1],
                                               "finding": f["text"], "check": f["check"], "data": data,
                                               "reason": reason, "rule": f"author_decide.{f['check']}",
                                               "decided_by": "owner", "decided_at": t}})

    def propose(source, kind, subject, text, **data):
        upstream.append({"k": f"{source}:{kind}:{subject}", "v": {
            "type": "upstream", "source": source, "kind": kind, "subject": subject, "text": text,
            "data": data}})

    for r in refs:
        g = golden.get(r["author_id"]) or {}
        qid = next(iter((g.get("ids") or {}).get("wikidata", [])), None)
        for f in g.get("findings", []):
            d, c = f.get("data") or {}, f["check"]
            if c == "relink":
                sl, st = d["support_linked"], d["support_to"]
                other = d.get("linked_name") and not same_name(d.get("our_name") or "", d["linked_name"])
                if d.get("linked_redirects_to") or other or sl == 0 or st - sl >= 2 or (sl <= 1 and st >= 2):
                    why = ("our link is a redirect" if d.get("linked_redirects_to") else
                           f"our link is a record for another person ({d['linked_name']})" if other else
                           f"support {st} for {d['to']} against {sl} for ours")
                    decide(f, "relink", why, scheme=d["scheme"], **{"from": d["linked"]}, to=d["to"])
                    if d["scheme"] == "openlibrary" and sl == 0 and not d.get("linked_redirects_to"):
                        propose("openlibrary", "merge_authors", d["linked"],
                                f"{r['name']}: Open Library author {d['linked']} looks like a duplicate of "
                                f"{d['to']} (no other record points to it). Merge into {d['to']}.",
                                duplicate=d["linked"], keep=d["to"], author=r["name"])
                    continue
            elif c == "tie" and d["scheme"] not in V.FETCHABLE:
                decide(f, "accept", "equal support for each; likely a duplicate at the source", ids=d["ids"])
                propose(d["scheme"], "duplicate", "|".join(d["ids"]),
                        f"{r['name']}: {V.LABELS[d['scheme']]} has {len(d['ids'])} records for one person "
                        f"({', '.join(d['ids'])}); merge them.", ids=d["ids"], author=r["name"])
                continue
            elif c == "identity":
                decide(f, "identity", f"record for another identity: {d['name']}",
                       scheme=d["scheme"], identifier=d["identifier"], name=d["name"])
                continue
            elif c == "missing" and d.get("support", 0) >= 2:
                decide(f, "add_id", f"support {d['support']}", scheme=d["scheme"], identifier=d["identifier"])
                continue
            elif c == "redirect":
                decide(f, "accept", "covered by the relink to the target" if d.get("linked")
                       else "found through a link, not one of ours; nothing to change")
                continue
            elif c == "bad_death_date":
                decide(f, "accept", "the golden record ignores it")
                src = d["identifier"].split(":")[0]
                propose(src, "wrong_death_date", d["identifier"],
                        f"{r['name']}: {d['identifier']} gives a death date that is not after the birth date "
                        f"(the person is living or the date is the birth year)."
                        + (" VIAF can't be edited: report to OCLC, or fix the member record it came from."
                           if src == "viaf" else ""), author=r["name"])
                continue
            elif c == "name" and re.search(r"[^\x00-\x7f]", d.get("name") or "") \
                    and not NM.name_ok(d.get("golden") or "", d.get("name") or ""):
                decide(f, "accept", "the name in another script or a transliteration", name=d["name"])
                continue
            elif c == "work_date" and qid:
                qq = qid.split(":", 1)[1]
                works = works_by(qq, http)
                hits = [w for w in works if w["year"] and NM.norm_title(w["title"]) == NM.norm_title(d["title"])]
                if not hits:
                    hits = [w for w in works if w["year"] and NM.title_in(d["title"], w["title"])]
                years = sorted({w["year"] for w in hits})
                if len(years) >= 1 and years[0] != d["year"]:
                    y = years[0]
                    born, died = int(d.get("born") or 0), int(d.get("died") or 9999)
                    if not (born and y < born + 12) and not (y > died + 1 and d["year"] <= died + 1):
                        decide(f, "work_year", f"Wikidata {', '.join(w['qid'] for w in hits)} gives {y}",
                               work_id=d["work_id"], value=y, was=d["year"],
                               wikidata=[w["qid"] for w in hits])
                        if d.get("ol"):
                            propose("openlibrary", "first_publish_date", d["ol"],
                                    f"\"{d['title']}\" ({r['name']}): Open Library's first publication year "
                                    f"{d['year']} is wrong; Wikidata {hits[0]['qid']} gives {y}.",
                                    work=d["ol"], was=d["year"], value=y, wikidata=[w["qid"] for w in hits])
                        continue
            left.append((r["name"], f["text"]))

    print(f"decisions: {len(decisions)}")
    for x in decisions:
        print(f"  {x['v']['kind']:10} {x['v']['finding'][:110]}  [{x['v']['reason']}]")
    print(f"upstream proposals: {len(upstream)}")
    for x in upstream:
        print(f"  {x['k']}: {x['v']['text'][:140]}")
    print(f"left open: {len(left)}")
    for n, txt in left:
        print(f"  {n}: {txt}")
    if args.dry_run:
        return
    for i in range(0, len(decisions), 100):
        q("UPSERT INTO booklist.ops.decisions (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
          {"docs": decisions[i:i + 100]})
    U.enqueue(upstream)  # keeps the status and history of proposals already queued
    wids = {(d["v"].get("data") or {}).get("work_id") for d in decisions if d["v"].get("kind") == "work_year"} - {None}
    import bv_works  # here: bv_works imports work_xref, which imports this module
    print("saved", bv_works.refresh(work_ids=wids, quiet=True) if wids else "")


if __name__ == "__main__":
    main()
