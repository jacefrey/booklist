#!/usr/bin/env python3
"""Computed satellites for works (Business Vault), and the current-state mart.

    python pipelines/bv_works.py --all [--dry-run]
    python pipelines/bv_works.py --author "Philip Roth" [--dry-run]

The work hub (core.works) is identity: our UUID and business keys. What we
conclude about a work lives in computed satellites attached to it, one per
rule family, each with its own history:

- bv.work_title        display_title, original_title, original_title_language
- bv.work_publication  first_pub_year
- bv.work_form         form_class, form_terms
- bv.work_language     original_language

Each satellite has a version per decision, `v:<work_id>:<hashdiff>`, and a
pointer to the current one, `cur:<work_id>`. A new version is written only
when the decision changes: a value, how it was reached (method), the
evidence it rests on, or the rule version. Run times, and changes to losing
candidates, are not part of it, so a rerun adds nothing. Every value says:
  value      the result, or null with a reason (nothing qualified)
  method     source_selection, standardization, manual_decision, rule_decision, none
  source     where it came from (booklist_v2, wikidata, a decision key)
  evidence   what it rests on (the Wikidata item, the decision, the hub's v2 field)
  reason     why this candidate won
  candidates every candidate considered, in rank order (not part of the hash)
and the version records its inputs (the vault responses read), the rule and
rule version, and when it was loaded.

Inputs
- decisions (ops.decisions, accepted and in their effective period):
  work_year, work_form, form_term. A decision outranks every source.
- Wikidata: the work's item (the hub's Wikidata ID; else the one item with
  the work's Open Library ID, P648, that is neither an edition nor a part of
  another work), read by batched queries kept in the vault.
- booklist_v2: the attributes the v2 build put on the hub (where a decision
  has since overwritten one, the decision's recorded "was").

Choosing the Wikidata item (title, publication and language rules, version 2):
the item our work is linked to in vault.represents, else the hub's Wikidata
ID, else the one work item with its Open Library ID; and only if one of its
titles matches ours (otherwise it is a wrong link, kept as a reason).
English variants (American, British, Australian English) count as English;
a language with no known code is kept as its item.

Rules (a faithful port of v2: no value changes without a decision)
- display_title: booklist_v2 (the title our lists use); else Wikidata's
  English label. original_title: Wikidata P1476 when not English.
- first_pub_year: decision; else booklist_v2; else Wikidata's earliest
  P577. A Wikidata year more than a year away is kept as a candidate and
  counted as a conflict, not applied.
- form_class: decision; else booklist_v2. form_terms: accepted form_term
  decisions, sorted.
- original_language: Wikidata P407; else null ("no source gives one").
Ties are broken by a stable order (source rank, then the candidate's key).

The mart (mart.works_current, one document per work) assembles the hub's
identity and the current value of every satellite, with the source of each
and the satellite versions it read. It is the read path for what we know
about a work: author_xref.py, work_xref.py, form_terms.py and work_decide.py
read it, and the tools that record work decisions call refresh() for the
works they touch. Nothing writes values to the hub any more; its v2
attributes stay as they were, as the booklist_v2 source.
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import vault_sources as V  # noqa: E402
import author_xref as AX  # noqa: E402
import run_flow as R  # noqa: E402
import work_xref as WX  # noqa: E402

q, now = AX.q, AX.now
# Bump a version when its rule changes: every work then gets a new version, recording the change.
RULES = {"work_title": ("bv_works.title", 2), "work_publication": ("bv_works.publication", 2),
         "work_form": ("bv_works.form", 1), "work_language": ("bv_works.language", 2)}


# ---------------------------------------------------------------- inputs

def hubs(all_=False, author=None, work_ids=None):
    fields = ("META(w).id AS id, w.title, w.author, w.author_id, w.first_pub_year, w.first_pub_year_from, "
              "w.form_class, w.form_class_from, w.ids, w.in_scope")
    if all_:
        return q(f"SELECT {fields} FROM booklist.core.works AS w WHERE w.type = 'work'")
    if work_ids is None:
        aid = WX.our_author(author)["id"]
        return q(f"SELECT {fields} FROM booklist.core.works AS w WHERE w.author_id = $a", {"a": aid})
    return q(f"SELECT {fields} FROM booklist.core.works AS w USE KEYS $k", {"k": sorted(work_ids)})


def active(d, t):
    eff = d.get("data") or {}
    return d.get("status") == "accepted" and (not eff.get("effective_from") or eff["effective_from"] <= t) \
        and (not eff.get("effective_until") or t < eff["effective_until"])


def decisions(ids, t):
    rows = q("SELECT META(d).id AS k, d.* FROM booklist.ops.decisions AS d "
             "WHERE d.kind IN ['work_year', 'work_form', 'form_term'] AND d.status IS VALUED")
    out = {}
    for d in rows:
        wid = (d.get("data") or {}).get("work_id") or d.get("work_id")
        if wid in ids:
            out.setdefault(wid, {}).setdefault(d["kind"], []).append(d)
    for w in out.values():
        for k in w:
            w[k].sort(key=lambda d: d["k"])
    return out, t


def wikidata(works, http):
    """{work_id: (item record or None, why, input keys)} from batched Wikidata queries."""
    ols = sorted({w["ids"]["openlibrary"] for w in works if (w.get("ids") or {}).get("openlibrary")})
    linked = {}  # work -> the Wikidata item work_xref linked it to
    for r in q("SELECT r.hub, r.identifier FROM booklist.vault.represents AS r "
               "WHERE r.hub LIKE 'work:%' AND r.identifier LIKE 'wikidata:%'"):
        linked[r["hub"][5:]] = r["identifier"][9:]
    qids = sorted({w["ids"]["wikidata"] for w in works
                   if re.fullmatch(r"Q\d+", str((w.get("ids") or {}).get("wikidata") or ""))} | set(linked.values()))
    sel = """?w ?ol ?title ?label ?date ?lang ?partof ?editionof WHERE { %s
  OPTIONAL { ?w wdt:P648 ?ol }
  OPTIONAL { ?w wdt:P1476 ?title } OPTIONAL { ?w rdfs:label ?label FILTER(LANG(?label) = "en") }
  OPTIONAL { ?w wdt:P577 ?date } OPTIONAL { ?w wdt:P407 ?lang }
  OPTIONAL { ?w wdt:P361 ?partof } OPTIONAL { ?w wdt:P629 ?editionof } }"""
    rows, inputs = [], []
    for n in range(0, len(ols), 100):
        chunk = ols[n:n + 100]
        name = f"bv-works-ol:{WX.digest(chunk)}"
        rows += WX.sparql(name, "SELECT " + sel % ("VALUES ?ol { %s } ?w wdt:P648 ?ol ."
                                                   % " ".join(f'"{x}"' for x in chunk)), http)
        inputs.append(f"wdq:{name}")
    for n in range(0, len(qids), 100):
        chunk = qids[n:n + 100]
        name = f"bv-works-q:{WX.digest(chunk)}"
        rows += WX.sparql(name, "SELECT " + sel % ("VALUES ?w { %s }" % " ".join(f"wd:{x}" for x in chunk)), http)
        inputs.append(f"wdq:{name}")
    items = {}
    for r in rows:
        qid = r["w"].rsplit("/", 1)[-1]
        it = items.setdefault(qid, {"qid": qid, "ol": set(), "titles": set(), "label": None, "years": set(),
                                    "langs": set(), "part_of": set(), "edition_of": set()})
        if r.get("ol"):
            it["ol"].add(r["ol"])
        if r.get("title"):
            it["titles"].add(r["title"])
        if r.get("label"):
            it["label"] = r["label"]
        if r.get("date") and r["date"][:1] in "+-0123456789":
            y = WX.W.year(r["date"].lstrip("+"))
            if y:
                it["years"].add(y)
        if r.get("lang"):
            it["langs"].add(r["lang"].rsplit("/", 1)[-1])
        if r.get("partof"):
            it["part_of"].add(r["partof"].rsplit("/", 1)[-1])
        if r.get("editionof"):
            it["edition_of"].add(r["editionof"].rsplit("/", 1)[-1])
    latest = {d["identifier"]: d["response"] for d in q(
        "SELECT RAW d FROM booklist.vault.response AS d USE KEYS $k", {"k": [f"latest:{i}" for i in inputs]})}
    keys = sorted(latest.values())
    by_ol = {}
    for it in items.values():
        for o in it["ol"]:
            by_ol.setdefault(o, []).append(it)
    out = {}
    for w in works:
        ids = w.get("ids") or {}
        rep = linked.get(w["id"])
        if rep and rep in items:
            it, why = items[rep], "the Wikidata item our work is linked to (vault.represents)"
        elif ids.get("wikidata") in items:
            it, why = items[ids["wikidata"]], "the hub's Wikidata ID"
        else:
            cands = [it for it in by_ol.get(ids.get("openlibrary"), []) if not it["edition_of"]]
            cq = {it["qid"] for it in cands}
            cands = [it for it in cands if not (it["part_of"] & cq)]
            if len(cands) > 1:
                out[w["id"]] = (None, f"{len(cands)} Wikidata items share its Open Library ID: "
                                      f"{', '.join(sorted(c['qid'] for c in cands))}", keys)
                continue
            if not cands:
                out[w["id"]] = (None, "no Wikidata work item has its Open Library ID", keys)
                continue
            it, why = cands[0], "the one Wikidata work item with its Open Library ID (P648)"
        names = [x for x in [it["label"], *sorted(it["titles"])] if x]
        if names and not any(WX.same_title(n, w.get("title")) for n in names):
            # a wrong link on Wikidata's side (a story, a translation): don't take its values
            out[w["id"]] = (None, f"Wikidata {it['qid']} ({why}) has another title: \"{names[0]}\"", keys)
            continue
        out[w["id"]] = (it, why, keys)
    return out


# ---------------------------------------------------------------- rules

EN_VARIANTS = {"Q7976", "Q7979", "Q44676", "Q1860"}  # American, British, Australian English; English


def lang_code(qid):
    if qid in EN_VARIANTS:
        return "en"
    code = WX.lang(qid)
    return code if code and code != qid.lower() else qid

def val(value, method, source, evidence, reason, candidates):
    return {"value": value, "method": method, "source": source, "evidence": evidence, "reason": reason,
            "candidates": candidates}


def none(reason, candidates=()):
    return val(None, "none", None, [], reason, list(candidates))


def pick(cands, reason_none):
    """cands: [(rank, key, value, method, source, evidence, reason)]; the first by (rank, key) wins."""
    cands = sorted([c for c in cands if c[2] not in (None, "", [])], key=lambda c: (c[0], c[1]))
    shown = [{"value": c[2], "source": c[4], "evidence": c[5]} for c in cands]
    if not cands:
        return none(reason_none)
    c = cands[0]
    return val(c[2], c[3], c[4], c[5], c[6], shown)


def title_sat(w, wd):
    it = wd[0]
    cands = [(1, "booklist_v2", w.get("title"), "source_selection", "booklist_v2", [f"core.works:{w['id']}.title"],
              "the title our lists use")]
    if it and it["label"]:
        cands.append((2, f"wikidata:{it['qid']}", it["label"], "source_selection", "wikidata",
                      [f"wikidata:{it['qid']}"], "Wikidata's English label"))
    out = {"display_title": pick(cands, "no title from any source")}
    orig = sorted(t for t in it["titles"]) if it else []
    lang = sorted(it["langs"]) if it else []
    lang0 = lang_code(lang[0]) if len(lang) == 1 else None
    if orig and lang0 and lang0 != "en":
        out["original_title"] = val(orig[0], "source_selection", "wikidata", [f"wikidata:{it['qid']}"],
                                    "Wikidata's title (P1476) of a work not written in English",
                                    [{"value": t, "source": "wikidata"} for t in orig])
        out["original_title_language"] = val(lang0, "standardization", "wikidata", [f"wikidata:{it['qid']}"],
                                             "Wikidata's language of work (P407), as a language code", [])
    else:
        why = ("written in English" if lang0 == "en" else
               "no Wikidata work item" if not it else "Wikidata gives no single language of work")
        out["original_title"] = none(f"no original title kept: {why}")
        out["original_title_language"] = none(f"no original title kept: {why}")
    return out


def publication_sat(w, wd, dec):
    it = wd[0]
    cands, conflicts = [], []
    for d in dec.get("work_year", []):
        cands.append((0, d["k"], (d.get("data") or {}).get("value"), "manual_decision" if d.get("decided_by") == "owner"
                      and not str(d.get("rule", "")).startswith(("author_decide", "work_decide")) else "rule_decision",
                      d["k"], [d["k"]], d.get("reason") or "a decision"))
    v2 = w.get("first_pub_year")
    if w.get("first_pub_year_from"):  # a decision overwrote the v2 value: use what it recorded as "was"
        v2 = next(((d.get("data") or {}).get("was") for d in dec.get("work_year", [])
                   if d["k"] == w["first_pub_year_from"]), None)
    cands.append((1, "booklist_v2", v2, "source_selection", "booklist_v2", [f"core.works:{w['id']}.first_pub_year"],
                  "the year the v2 build settled"))
    wy = min(it["years"]) if it and it["years"] else None
    if wy:
        cands.append((2, f"wikidata:{it['qid']}", wy, "source_selection", "wikidata", [f"wikidata:{it['qid']}"],
                      "Wikidata's earliest publication date (P577)"))
    out = {"first_pub_year": pick(cands, "no source gives a first-publication year")}
    chosen = out["first_pub_year"]["value"]
    if chosen and wy and abs(wy - chosen) > 1 and out["first_pub_year"]["method"] == "source_selection":
        conflicts.append(f"first_pub_year {chosen} vs Wikidata {wy}")
    return out, conflicts


def form_sat(w, dec, t):
    cands = []
    for d in dec.get("work_form", []):
        if active(d, t):
            cands.append((0, d["k"], (d.get("data") or {}).get("value"), "rule_decision", d["k"], [d["k"]],
                          d.get("reason") or "a decision"))
    v2 = w.get("form_class")
    if w.get("form_class_from"):
        v2 = next(((d.get("data") or {}).get("was") for d in dec.get("work_form", [])
                   if d["k"] == w["form_class_from"]), None)
    cands.append((1, "booklist_v2", v2, "source_selection", "booklist_v2", [f"core.works:{w['id']}.form_class"],
                  "the v2 classification"))
    terms = sorted({(d.get("data") or {}).get("term") for d in dec.get("form_term", []) if active(d, t)} - {None})
    keys = sorted(d["k"] for d in dec.get("form_term", []) if active(d, t))
    return {"form_class": pick(cands, "no form classification"),
            "form_terms": val(terms, "rule_decision" if terms else "none", "ops.decisions" if terms else None, keys,
                              "accepted form_term decisions" if terms else "no form terms", [])}


def language_sat(wd):
    it = wd[0]
    langs = sorted(it["langs"]) if it else []
    if len(langs) == 1:
        code = lang_code(langs[0])
        known = code != langs[0]
        return {"original_language": val(code, "standardization" if known else "source_selection", "wikidata",
                                         [f"wikidata:{it['qid']}"],
                                         "Wikidata's language of work (P407), as a language code" if known else
                                         "Wikidata's language of work (P407); no code known, so kept as the item",
                                         [])}
    if len(langs) > 1:
        return {"original_language": none(f"Wikidata gives {len(langs)} languages: {', '.join(langs)}",
                                          [{"value": x, "source": "wikidata"} for x in langs])}
    return {"original_language": none("no source gives a language" if it else f"no language: {wd[1]}")}


# ---------------------------------------------------------------- versions

def hashdiff(rule, version, values):
    material = {k: {f: v[f] for f in ("value", "method", "source", "evidence")} for k, v in sorted(values.items())}
    raw = json.dumps({"rule": rule, "version": version, "values": material}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def write(sats, works, dry):
    """sats: {sat: {work_id: (values, inputs)}}. Returns counts of new and unchanged versions."""
    t, stats = now(), {}
    for sat, per in sats.items():
        rule, version = RULES[sat]
        ids = sorted(per)
        cur = {}
        for n in range(0, len(ids), 500):
            for d in q(f"SELECT META(c).id AS k, c.version FROM booklist.bv.{sat} AS c USE KEYS $k",
                       {"k": [f"cur:{i}" for i in ids[n:n + 500]]}):
                cur[d["k"][4:]] = d["version"]
        docs, new = [], 0
        for wid in ids:
            values, inputs = per[wid]
            h = hashdiff(rule, version, values)
            vk = f"v:{wid}:{h}"
            if cur.get(wid) == vk:
                continue
            new += 1
            docs.append({"k": vk, "v": {"type": "satellite", "sat": sat, "work_id": wid, "hub": f"work:{wid}",
                                        "hashdiff": h, "rule": rule, "rule_version": version, "values": values,
                                        "inputs": inputs, "previous": cur.get(wid), "load_ts": t,
                                        "record_source": "bv_works"}})
            docs.append({"k": f"cur:{wid}", "v": {"type": "current", "sat": sat, "work_id": wid, "version": vk,
                                                  "values": {k: v["value"] for k, v in values.items()},
                                                  "sources": {k: v["source"] for k, v in values.items()},
                                                  "since": t}})
        stats[sat] = {"new": new, "unchanged": len(ids) - new}
        if not dry:
            for n in range(0, len(docs), 200):
                q(f"UPSERT INTO booklist.bv.{sat} (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
                  {"docs": docs[n:n + 200]})
    return stats


def mart(works, dry):
    ids = [w["id"] for w in works]
    cur = {}
    for sat in RULES:
        for n in range(0, len(ids), 500):
            for d in q(f"SELECT c.* FROM booklist.bv.{sat} AS c USE KEYS $k", {"k": [f"cur:{i}" for i in ids[n:n + 500]]}):
                cur.setdefault(d["work_id"], {})[sat] = d
    t, docs = now(), []
    for w in works:
        c = cur.get(w["id"], {})
        values, sources = {}, {}
        for s in RULES:
            values.update((c.get(s) or {}).get("values") or {})
            sources.update((c.get(s) or {}).get("sources") or {})
        docs.append({"k": w["id"], "v": {"type": "work", "work_id": w["id"], "author_id": w.get("author_id"),
                                         "author": w.get("author"), "ids": w.get("ids"), "in_scope": w.get("in_scope"),
                                         **values, "sources": sources,
                                         "versions": {s: (c.get(s) or {}).get("version") for s in RULES},
                                         "built_at": t}})
    if not dry:
        for n in range(0, len(docs), 200):
            q("UPSERT INTO booklist.mart.works_current (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
              {"docs": docs[n:n + 200]})
    return len(docs)


def refresh(all_=False, author=None, work_ids=None, dry=False, quiet=False):
    """Recompute the satellites and mart rows for these works. Called by the tools that record
    decisions (form_terms.py, work_decide.py, author_decide.py), so the mart follows at once."""
    say = (lambda *a: None) if quiet else print
    http = requests.Session()
    http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
    works = sorted(hubs(all_, author, work_ids), key=lambda w: w["id"])
    if not works:
        return {}
    t = datetime.now(timezone.utc).isoformat(timespec="seconds")
    dec, _ = decisions({w["id"] for w in works}, t)
    wd = wikidata(works, http)
    sats = {s: {} for s in RULES}
    conflicts, absent = [], {}
    for w in works:
        d, x = dec.get(w["id"], {}), wd[w["id"]]
        inputs = x[2] if x[0] else []
        sats["work_title"][w["id"]] = (title_sat(w, x), inputs)
        pub, c = publication_sat(w, x, d)
        sats["work_publication"][w["id"]] = (pub, inputs)
        conflicts += [f"{w['title']} ({w.get('author')}): {s}" for s in c]
        sats["work_form"][w["id"]] = (form_sat(w, d, t), [])
        sats["work_language"][w["id"]] = (language_sat(x), inputs)
        for s in sats.values():
            for k, v in s[w["id"]][0].items():
                if v["value"] in (None, []):
                    absent[k] = absent.get(k, 0) + 1
    with_wd = sum(1 for x in wd.values() if x[0])
    say(f"{len(works)} works; Wikidata item for {with_wd}")
    say("absent (null with a reason):", ", ".join(f"{k} {n}" for k, n in sorted(absent.items())))
    say(f"year conflicts kept as candidates: {len(conflicts)}")
    for c in conflicts[:15]:
        say(f"  {c}")
    versions = write(sats, works, dry)
    rows = mart(works, dry)
    say("versions:", versions)
    say("mart rows:", rows)
    return {"versions": versions, "mart": rows}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--author")
    g.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    refresh(args.all, args.author, dry=args.dry_run)


if __name__ == "__main__":
    main()
