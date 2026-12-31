# requirements:
# requests
# couchbase
"""Computed satellites for works (Business Vault), and the current-state mart.

In Windmill this script is the last step of apply_decisions (so every flow
that rebuilds the hubs or applies decisions refreshes them). From the command
line: python pipelines/bv_works.py --all | --author NAME [--dry-run].

The work hub (core.works) is identity: our UUID and business keys. What we
conclude about a work lives in computed satellites attached to it, one per
rule family, each with its own history:

- bv.work_title        display_title, original_title, original_title_language
- bv.work_publication  first_pub_year
- bv.work_form         form_class, form_terms
- bv.work_language     original_language

Each satellite has a version per decision, `v:<work_id>:<load time>:<hashdiff>`, and a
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

Choosing the Wikidata work item (rule version 4): the item our work is linked
to in vault.represents, else the hub's Wikidata ID, else the one item with
its Open Library ID (P648). An edition item (P629, an instance of edition, or
an ISBN) is followed to its work. Failing that, the one work by the author
(P50) whose title matches ours exactly (with several, the one with clearly the
most Wikipedia articles). A work item counts only if one of its titles
matches ours. Batched queries are cached in the vault under a name that
includes the query text.

Rules
- display_title: booklist_v2 (the title our lists use); else Wikidata's
  English label. original_title: Wikidata P1476 when not English.
- first_pub_year: decision; else the Wikidata work item's earliest P577; else
  booklist_v2 (which is Open Library's first_publish_year). A year before the
  author turned 10, more than 35 years after the author died (unless both
  sources agree on it), or in the future, is implausible: kept as a
  candidate, never chosen, and null with a reason if nothing else is left.
  Life dates come from the author's Wikidata item, and count only when that
  link is corroborated (one of their works resolves to an item naming them).
- form_class: decision; else booklist_v2. form_terms: accepted form_term
  decisions, sorted.
- original_language: Wikidata P407 (English variants count as English); else
  null with a reason.
Ties are broken by a stable order (source rank, then the candidate's key).
With --propose, the Wikidata errors these rules find (an implausible P577 on
a work item; an Open Library work ID on an edition item) are queued in
ops.upstream as proposed.

The mart (mart.works_current, one document per work) assembles the hub's
identity and the current value of every satellite, with the source of each
and the satellite versions it read. It is the read path for what we know
about a work: author_xref.py, work_xref.py, form_terms.py and work_decide.py
read it, and the tools that record work decisions call refresh() for the
works they touch. Nothing writes values to the hub any more; its v2
attributes stay as they were, as the booklist_v2 source.
"""
import hashlib
import html
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import TypedDict

import requests

from f.booklist import booklist_common as C
from f.booklist import edition_names as N
from f.booklist import vault_sources as V

now = C.now
WDQ_RULE = {"max_age_days": 30, "not_found_days": 7}  # config.yaml cache "wdq:sparql"; main() reads the variable


def q(statement, params=None):
    raise RuntimeError("bv_works: no database connection (call use() or run main())")


def use(query, wdq_rule=None):
    """Set the query function, q(statement, params) -> rows, and the Wikidata cache rule."""
    global q, WDQ_RULE
    q = query
    if wdq_rule:
        WDQ_RULE = wdq_rule


def sparql(name, query, http):
    return C.sparql(q, name, query, http, WDQ_RULE)
# Bump a version when its rule changes: every work then gets a new version, recording the change.
RULES = {"work_title": ("bv_works.title", 5), "work_publication": ("bv_works.publication", 4),
         "work_form": ("bv_works.form", 2), "work_language": ("bv_works.language", 4)}


# ---------------------------------------------------------------- inputs

def hubs(all_=False, author_id=None, work_ids=None):
    fields = ("META(w).id AS id, w.title, w.author, w.author_id, w.first_pub_year, w.first_pub_year_from, "
              "w.form_class, w.form_class_from, w.form_class_basis, w.ids, w.in_scope")
    if all_:
        return q(f"SELECT {fields} FROM booklist.core.works AS w WHERE w.type = 'work'")
    if work_ids is None:
        return q(f"SELECT {fields} FROM booklist.core.works AS w WHERE w.author_id = $a", {"a": author_id})
    # all works of these works' authors: an author's life dates count only when one of their works
    # corroborates the author's Wikidata link, so a partial refresh must see the same works a full run does
    picked = q(f"SELECT {fields} FROM booklist.core.works AS w USE KEYS $k", {"k": sorted(work_ids)})
    aids = sorted({w["author_id"] for w in picked if w.get("author_id")})
    rest = q(f"SELECT {fields} FROM booklist.core.works AS w WHERE w.author_id IN $a AND w.type = 'work'",
             {"a": aids}) if aids else []
    return list({w["id"]: w for w in picked + rest}.values())


AUTO_RULES = C.AUTO_RULES  # decisions made by rules, not the owner


def decision_cands(ds, t):
    """Candidates from the decisions in force (accepted, within their effective period). The owner's
    own decisions outrank rule decisions; among equals the latest wins (then the key, for stability)."""
    out = []
    for d in ds:
        if not active(d, t):
            continue
        manual = not str(d.get("rule", "")).startswith(AUTO_RULES)
        when = str(d.get("decided_at") or "")
        tie = "".join(chr(0x10FFFF - ord(c)) for c in when) + "|" + d["k"]  # later decided_at sorts first
        out.append((0 if manual else 0.5, tie, (d.get("data") or {}).get("value"),
                    "manual_decision" if manual else "rule_decision", d["k"],
                    [d["k"], f"decided_at:{when}"], d.get("reason") or "a decision"))
    return out


def recovered(w, field, ds):
    """The hub's v2 value. apply_decisions used to overwrite it with a decision, recording what it "was";
    that holds only while the hub still carries the decision's value (a rebuild from master_v2 puts a new
    v2 value back, and then the hub's value is v2 again)."""
    cur, frm = w.get(field), w.get(field + "_from")
    if frm:
        d = next((d for d in ds if d["k"] == frm), None)
        if d and (d.get("data") or {}).get("value") == cur:
            return (d.get("data") or {}).get("was")
    return cur


def active(d, t):
    eff = d.get("data") or {}
    return d.get("status") == "accepted" and (not eff.get("effective_from") or eff["effective_from"] <= t) \
        and (not eff.get("effective_until") or t < eff["effective_until"])


def decisions(ids, t):
    rows = q("SELECT META(d).id AS k, d.* FROM booklist.ops.decisions AS d "
             "WHERE d.kind IN ['work_year', 'work_form', 'form_term', 'work_title'] AND d.status IS VALUED")
    out = {}
    for d in rows:
        wid = (d.get("data") or {}).get("work_id") or d.get("work_id")
        if wid in ids:
            out.setdefault(wid, {}).setdefault(d["kind"], []).append(d)
    for w in out.values():
        for k in w:
            w[k].sort(key=lambda d: d["k"])
    return out, t


SEL = """?w ?ol ?title ?label ?date ?lang ?partof ?editionof ?inst ?isbn ?author ?links WHERE { %s
  OPTIONAL { ?w wdt:P648 ?ol }
  OPTIONAL { ?w wdt:P1476 ?title } OPTIONAL { ?w rdfs:label ?label FILTER(LANG(?label) = "en") }
  OPTIONAL { ?w wdt:P577 ?date } OPTIONAL { ?w wdt:P407 ?lang }
  OPTIONAL { ?w wdt:P361 ?partof } OPTIONAL { ?w wdt:P629 ?editionof } OPTIONAL { ?w wdt:P31 ?inst }
  OPTIONAL { ?w wdt:P212|wdt:P957 ?isbn } OPTIONAL { ?w wdt:P50 ?author }
  OPTIONAL { ?w wikibase:sitelinks ?links } }"""
EDITION_CLASSES = {"Q3331189", "Q122731938"}  # version, edition or translation; literary work edition


def wd_items(http, ols=(), qids=(), tag="bv-works"):
    """Item records from batched queries kept in the vault: by Open Library ID (P648) and by QID."""
    rows, inputs = [], []
    ols, qids = sorted(set(ols)), sorted(set(qids))
    for n in range(0, len(ols), 100):
        chunk = ols[n:n + 100]
        name = f"{tag}-ol:{C.digest(chunk + [SEL])}"  # the query text is part of the name: a changed
        rows += sparql(name, "SELECT " + SEL % ("VALUES ?ol { %s } ?w wdt:P648 ?ol ."
                                                   % " ".join(f'"{x}"' for x in chunk)), http)
        inputs.append(f"wdq:{name}")
    for n in range(0, len(qids), 100):
        chunk = qids[n:n + 100]
        name = f"{tag}-q:{C.digest(chunk + [SEL])}"  # query never reads an older one's cached result
        rows += sparql(name, "SELECT " + SEL % ("VALUES ?w { %s }" % " ".join(f"wd:{x}" for x in chunk)), http)
        inputs.append(f"wdq:{name}")
    items = {}
    for r in rows:
        qid = r["w"].rsplit("/", 1)[-1]
        it = items.setdefault(qid, {"qid": qid, "ol": set(), "titles": set(), "label": None, "years": set(),
                                    "langs": set(), "part_of": set(), "edition_of": set(), "inst": set(),
                                    "isbn": False, "authors": set(), "links": 0})
        if r.get("ol"):
            it["ol"].add(r["ol"])
        if r.get("title"):
            it["titles"].add(r["title"])
        if r.get("label"):
            it["label"] = r["label"]
        y = wd_year(r.get("date"))
        if y:
            it["years"].add(y)
        for f, k in (("lang", "langs"), ("partof", "part_of"), ("editionof", "edition_of"), ("inst", "inst"),
                     ("author", "authors")):
            if r.get(f):
                it[k].add(r[f].rsplit("/", 1)[-1])
        if r.get("isbn"):
            it["isbn"] = True
        if r.get("links"):
            it["links"] = max(it["links"], int(r["links"]))
    # a merged or deleted QID still answers a VALUES query, with every OPTIONAL empty: not an item
    items = {k: it for k, it in items.items() if it["label"] or it["titles"] or it["inst"] or it["years"]}
    return items, inputs


def strict_title(a, b):
    """Equal titles, ignoring case, punctuation and a leading article; a subtitle may be missing on one side
    (the loose matching in work_xref takes "Harry Potter: A Magical Year" for any Harry Potter)."""
    def norm(t):
        t = re.sub(r"[^a-z0-9 ]", "", re.sub(r"&", "and", html.unescape(str(t or "")).lower().replace("’", "'")
                                              .replace("'", "")))
        return re.sub(r"^(the|a|an) ", "", " ".join(t.split()))
    if not a or not b:
        return False
    full = {norm(a), norm(b)}
    if len(full) == 1:
        return True
    short = lambda t: norm(re.split(r"[:(]", str(t))[0])
    return norm(a) == short(b) or short(a) == norm(b)


def wd_year(v):
    """The year of a Wikidata time value ("+1387-01-01T..", "-0500-..", or a bare date), signed; None if absent.
    (work_sources.year only knows 1500-2099.)"""
    m = re.match(r"\s*([+-]?)(\d{1,4})-", str(v or ""))
    if not m:
        return None
    y = int(m.group(2)) * (-1 if m.group(1) == "-" else 1)
    return y or None


def is_edition(it):
    return bool(it["edition_of"] or it["inst"] & EDITION_CLASSES or it["isbn"])


def author_qids(works):
    aids = sorted({w["author_id"] for w in works if w.get("author_id")})
    out = {}
    for n in range(0, len(aids), 500):
        for r in q("SELECT d.author_id, d.source_id FROM booklist.core.author_ids AS d "
                   "WHERE d.source = 'wikidata' AND d.author_id IN $a", {"a": aids[n:n + 500]}):
            if re.fullmatch(r"Q\d+", str(r["source_id"])):
                out.setdefault(r["author_id"], set()).add(r["source_id"])
    return out


def author_facts(qids, http):
    """{author QID: {"born": year, "died": year, "works": [(work QID, English label, sitelinks)]}}
    (works: not editions or articles)."""
    out, inputs = {}, []
    qids = sorted(set(qids))
    for n in range(0, len(qids), 50):
        chunk = qids[n:n + 50]
        query = """SELECT ?a ?born ?died ?w ?label ?links WHERE { VALUES ?a { %s }
  OPTIONAL { ?a wdt:P569 ?born } OPTIONAL { ?a wdt:P570 ?died }
  OPTIONAL { ?w wdt:P50 ?a . ?w rdfs:label ?label FILTER(LANG(?label) = "en") ?w wikibase:sitelinks ?links
             FILTER NOT EXISTS { ?w wdt:P629 ?x } FILTER NOT EXISTS { ?w wdt:P31 wd:Q3331189 }
             FILTER NOT EXISTS { ?w wdt:P31 wd:Q13442814 } FILTER NOT EXISTS { ?w wdt:P212 ?i } } }"""
        name = f"bv-authors:{C.digest(chunk + [query])}"  # the query text is part of the name
        rows = sparql(name, query % " ".join(f"wd:{x}" for x in chunk), http)
        inputs.append(f"wdq:{name}")
        for r in rows:
            a = out.setdefault(r["a"].rsplit("/", 1)[-1], {"born": None, "died": None, "works": set()})
            y = wd_year(r.get("died"))
            if y:
                a["died"] = max(y, a["died"] or y)
            y = wd_year(r.get("born"))
            if y:
                a["born"] = min(y, a["born"] or y)
            if r.get("w"):
                a["works"].add((r["w"].rsplit("/", 1)[-1], r["label"], int(r.get("links") or 0)))
    return out, inputs


def wikidata(works, http):
    """{work_id: (work item or None, why, input keys, (author's birth year, death year))}.

    The item: the one our work is linked to (vault.represents), else the hub's Wikidata ID, else the one
    item with its Open Library ID (P648). An edition item (P629 edition of, an instance of edition, or
    an ISBN) is not the work: follow its P629 to the work. With no work item that way, the one work by
    the author (P50) with our title. A work item counts only if one of its titles matches ours."""
    linked = {}
    # a work's latest link wins (work_xref adds links and never removes one), in a stable order
    for r in q("SELECT r.hub, r.identifier, r.built_at FROM booklist.vault.represents AS r "
               "WHERE r.hub LIKE 'work:%' AND r.identifier LIKE 'wikidata:%' ORDER BY r.built_at, r.identifier"):
        linked[r["hub"][5:]] = r["identifier"][9:]
    ols = {w["ids"]["openlibrary"] for w in works if (w.get("ids") or {}).get("openlibrary")}
    qids = {w["ids"]["wikidata"] for w in works
            if re.fullmatch(r"Q\d+", str((w.get("ids") or {}).get("wikidata") or ""))} | set(linked.values())
    items, inputs = wd_items(http, ols, qids)
    aq = author_qids(works)
    facts, more = author_facts({x for s in aq.values() for x in s}, http)
    inputs += more
    by_ol = {}
    for it in items.values():
        for o in it["ol"]:
            by_ol.setdefault(o, []).append(it)

    def first(w):
        """(item, why) before following editions, or (None, why)."""
        ids = w.get("ids") or {}
        if linked.get(w["id"]) in items:
            return items[linked[w["id"]]], "the Wikidata item our work is linked to (vault.represents)"
        if ids.get("wikidata") in items:
            return items[ids["wikidata"]], "the hub's Wikidata ID"
        cands = sorted(by_ol.get(ids.get("openlibrary"), []), key=lambda c: c["qid"])  # stable order
        works_ = [c for c in cands if not is_edition(c)]
        cq = {c["qid"] for c in works_}
        works_ = [c for c in works_ if not (c["part_of"] & cq)]
        if len(works_) == 1:
            return works_[0], "the one Wikidata work item with its Open Library ID (P648)"
        if len(works_) > 1:
            return None, f"{len(works_)} Wikidata work items share its Open Library ID"
        if cands:
            if len(cands) == 1:
                ed_p648[w["id"]] = (cands[0]["qid"], ids.get("openlibrary"))
            return cands[0], "an edition item with its Open Library ID (P648)"
        return None, "no Wikidata item has its Open Library ID"

    def titled(it, w):
        names = [x for x in [it["label"], *sorted(it["titles"])] if x]
        return not names or any(C.title_related(n, w.get("title")) for n in names)

    plan, need, ed_p648 = {}, set(), {}
    for w in works:
        it, why = first(w)
        if it and is_edition(it):
            tgt = sorted(it["edition_of"])
            why = f"{it['qid']} is an edition" + (f"; its work (P629) {tgt[0]}" if len(tgt) == 1 else "")
            it = None
            if len(tgt) == 1:
                plan[w["id"]] = ("follow", tgt[0], why)
                need.add(tgt[0])
                continue
        if it and titled(it, w):
            plan[w["id"]] = ("ok", it["qid"], why)
            continue
        if it:
            why = f"Wikidata {it['qid']} ({why}) has another title"
        found = {(x, n) for a in aq.get(w.get("author_id"), ()) for x, lab, n in (facts.get(a) or {}).get("works", ())
                 if strict_title(lab, w.get("title"))}
        hits = sorted({x for x, _ in found})
        if len(hits) > 1:  # several items with our title: the work is the one with most Wikipedia articles,
            ranked = sorted(found, key=lambda f: -f[1])  # if it has at least 5 and more than all others together
            if ranked[0][1] >= 5 and ranked[0][1] > sum(n for _, n in ranked[1:]):
                hits = [ranked[0][0]]
                why += f"; of {len(found)} items by the author with our title, the one with most Wikipedia articles"
        if len(hits) == 1:
            plan[w["id"]] = ("author", hits[0], f"{why}; the one work by the author (P50) with our title")
            need.add(hits[0])
        else:
            plan[w["id"]] = ("none", None, why + (f"; {len(hits)} works by the author have our title" if hits else ""))
    if need - set(items):
        extra, more = wd_items(http, qids=need - set(items), tag="bv-works-follow")
        items.update(extra)
        inputs += more
    latest = {d["identifier"]: d["response"] for d in q(
        "SELECT RAW d FROM booklist.vault.response AS d USE KEYS $k", {"k": [f"latest:{i}" for i in inputs]})}
    keys = sorted(latest.values())
    # an author's life dates count only if the author's Wikidata link is corroborated: one of their works
    # resolves to an item that names that author (P50); a wrong person's dates would reject good years
    corroborated = set()
    for w in works:
        it = items.get(plan[w["id"]][1]) if plan[w["id"]][1] else None
        if it and it["authors"] & aq.get(w.get("author_id"), set()):
            corroborated.add(w.get("author_id"))
    out = {}
    for w in works:
        kind, qid, why = plan[w["id"]]
        life = aq.get(w.get("author_id"), ()) if w.get("author_id") in corroborated else ()
        born = min([facts[a]["born"] for a in life if (facts.get(a) or {}).get("born")] or [None])
        died = max([facts[a]["died"] for a in life if (facts.get(a) or {}).get("died")] or [None])
        it = items.get(qid) if qid else None
        if it and kind == "author" and not any(strict_title(n, w.get("title")) for n in [it["label"], *it["titles"]] if n):
            it, why = None, f"{why}, whose titles don't match ours exactly"
        if it and kind != "ok" and (is_edition(it) or not titled(it, w)):
            it, why = None, f"{why}, which is not a work item with our title"
        notes = {}
        if w["id"] in ed_p648 and it and kind == "follow":
            notes["edition_p648"] = {"edition": ed_p648[w["id"]][0], "ol": ed_p648[w["id"]][1], "work": it["qid"]}
        out[w["id"]] = (it, why, keys, (born, died), notes)
    return out


# ---------------------------------------------------------------- rules

EN_VARIANTS = {"Q7976", "Q7979", "Q44676", "Q1860"}  # American, British, Australian English; English


def lang_code(qid):
    if qid in EN_VARIANTS:
        return "en"
    code = C.lang(qid)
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


def work_names(ids):
    """{work id: (version key, names)} from bv.work_names, for the works that have them."""
    ids, out = sorted(ids), {}
    for n in range(0, len(ids), 500):
        cur = q("SELECT c.work_id, c.version FROM booklist.bv.work_names AS c USE KEYS $k",
                {"k": [f"cur:{i}" for i in ids[n:n + 500]]})
        vals = q("SELECT META(c).id AS k, c.`values`.names FROM booklist.bv.work_names AS c USE KEYS $k",
                 {"k": [c["version"] for c in cur]}) if cur else []
        names = {v["k"]: v["names"] for v in vals}
        out.update({c["work_id"]: (c["version"], names.get(c["version"]) or []) for c in cur})
    return out


# words title case keeps lower case inside a title; not "up", "off", "on", "so" (often adverbs: "Wake Up")
LOWER = {"a", "an", "the", "and", "but", "or", "nor", "for", "as", "at", "by", "in", "of", "to", "vs"}


def list_casing(title):
    """Our lists' title with title case put right ("Claire Of The Sea Light" -> "Claire of the Sea Light"):
    small words lower case unless first, last or after a colon. Other casings are left as they are."""
    t = title or ""
    words = re.findall(r"[^\W\d_]+", t)
    if N.casing(t) != "title" or not any(w[0].isupper() and w.lower() in LOWER for w in words[1:-1]):
        return t
    parts = re.split(r"(\s+)", t)
    out, first = [], True
    for i, p in enumerate(parts):
        core = re.sub(r"[^\w']", "", p)
        last = i == len(parts) - 1
        if not first and not last and core.lower() in LOWER and core[:1].isupper():
            p = p.replace(core, core.lower(), 1)
        if p.strip():
            first = p.rstrip().endswith((":", "?", "!", "—")) or p.strip().lower() in ("or,", "or;")
        out.append(p)
    return "".join(out)


def join_subtitle(title, sub):
    """"Goodbye, Columbus" + "And Five Short Stories" -> "Goodbye, Columbus and Five Short Stories"; else a colon."""
    if not sub:
        return title
    m = re.match(r"(?i)(and|&)\s+(.*)", sub)
    return f"{title} and {m.group(2)}" if m else f"{title}: {sub}"


def names_choice(nm, lang0):
    """The name the editions agree on for display: the English one (the original's when written in
    English), with its subtitle: the one most of its editions carry, else one of kind `title` that its
    earliest editions carry (on two or more). Returns (name, subtitle, why) or None."""
    if not nm:
        return None
    ns = nm[1]
    n = next((x for x in ns if x.get("preferred") and x["role"] == ("original" if lang0 in ("en", None) else "english")),
             None) or next((x for x in ns if x.get("preferred") and x["language"] == "en"), None)
    if not n:
        return None
    sub, why_sub = n.get("subtitle"), "carried by most of its editions"
    if not sub:
        s = next((s for s in n.get("subtitles_seen") or [] if s["kind"] == "title" and s["editions"] >= 2
                  and n.get("first_year") and s.get("first_year") == n["first_year"]), None)
        sub, why_sub = (s["subtitle"], f"carried by its earliest editions ({s['first_year']}; "
                                       f"{s['editions']} of {n['editions']} editions)") if s else (None, None)
    why = (f"the name {n['editions']} of its editions carry"
           + (f" ({n['library_editions']} with a library record)" if n.get("library_editions") else ""))
    return n, sub, why, why_sub


def title_sat(w, wd, nm=None, ds=(), t=None):
    it = wd[0]
    lang = sorted(it["langs"]) if it else []
    lang0 = lang_code(lang[0]) if len(lang) == 1 else None
    ch = names_choice(nm, lang0)
    cands = decision_cands(ds, t)
    if ch and ch[0]["editions"] >= 2:
        cands.append((1, "editions", ch[0]["title_proper"], "consensus", "editions", [nm[0]], ch[2]))
    lt = list_casing(w.get("title"))
    cands.append((2, "booklist_v2", lt, "standardization" if lt != w.get("title") else "source_selection",
                  "booklist_v2", [f"core.works:{w['id']}.title"],
                  "the title our lists use" + (", title case put right" if lt != w.get("title") else "")))
    if ch and ch[0]["editions"] < 2:
        cands.append((2.5, "editions", ch[0]["title_proper"], "consensus", "editions", [nm[0]], ch[2]))
    if it and it["label"]:
        cands.append((3, f"wikidata:{it['qid']}", it["label"], "source_selection", "wikidata",
                      [f"wikidata:{it['qid']}"], "Wikidata's English label"))
    out = {"display_title": pick(cands, "no title from any source")}
    dt = out["display_title"]
    if dt["method"] in ("manual_decision", "rule_decision"):
        d = next(d for d in ds if d["k"] == dt["source"])
        sub = (d.get("data") or {}).get("subtitle")
        out["display_subtitle"] = val(sub, dt["method"], dt["source"], dt["evidence"], dt["reason"], []) if sub \
            else none("the decision gives no subtitle")
    elif dt["source"] == "editions" and ch[1]:
        out["display_subtitle"] = val(ch[1], "consensus", "editions", [nm[0]], ch[3], ch[0].get("subtitles_seen"))
    else:
        out["display_subtitle"] = none("no subtitle most editions, or its earliest editions, carry"
                                       if dt["source"] == "editions" else "the title is not from the editions")
    out["full_title"] = val(join_subtitle(dt["value"], out["display_subtitle"]["value"]), "derivation", None,
                            [], "display title and subtitle", []) if dt["value"] else none("no title")
    orig = sorted(t for t in it["titles"]) if it else []
    lang = sorted(it["langs"]) if it else []
    lang0 = lang_code(lang[0]) if len(lang) == 1 else None
    on = next((x for x in (nm[1] if nm else []) if x.get("preferred") and x["role"] == "original"), None)
    if on and lang0 and lang0 != "en" and on["language"] == lang0 and on["editions"] >= 2:
        out["original_title"] = val(on["title_proper"], "consensus", "editions", [nm[0]],
                                    f"the name {on['editions']} of its editions in the original language carry",
                                    [{"value": t, "source": "wikidata"} for t in orig])
        out["original_title_language"] = val(lang0, "standardization", "wikidata", [f"wikidata:{it['qid']}"],
                                             "Wikidata's language of work (P407), as a language code", [])
    elif orig and lang0 and lang0 != "en":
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


def publication_sat(w, wd, dec, t):
    """Decision; else Wikidata's work item; else booklist_v2 (Open Library's first_publish_year, as v2
    took it). A year before the author turned 10, more than 35 years after the author died, or in
    the future, is implausible: kept as a candidate, never chosen."""
    it, (born, died) = wd[0], wd[3]
    this_year = datetime.now(timezone.utc).year

    def implausible(y):
        if y and y > this_year:
            return "in the future"
        if y and born and y < born + 10:
            return f"before the author (born {born}) was 10"
        if y and died and y > died + 35:
            return f"more than 35 years after the author died ({died})"
        return None

    cands, excluded = [], []
    v2 = recovered(w, "first_pub_year", dec.get("work_year", []))
    wy = min(it["years"]) if it and it["years"] else None
    agree = bool(v2 and wy and abs(v2 - wy) <= 1)  # two sources agree: posthumous is real

    def add(rank, key, y, method, source, evidence, reason):
        bad = implausible(y) if method == "source_selection" else None
        if bad and agree and bad.startswith("more than 35 years after"):
            bad = None
        if bad:
            excluded.append({"value": y, "source": source, "evidence": evidence, "excluded": bad})
        else:
            cands.append((rank, key, y, method, source, evidence, reason))

    cands += decision_cands(dec.get("work_year", []), t)
    if wy:
        add(1, f"wikidata:{it['qid']}", wy, "source_selection", "wikidata", [f"wikidata:{it['qid']}"],
            f"the earliest publication date (P577) of the Wikidata work item ({wd[1]})")
    add(2, "booklist_v2", v2, "source_selection", "booklist_v2", [f"core.works:{w['id']}.first_pub_year"],
        "the v2 year (Open Library's first_publish_year)" + ("" if it else f"; no Wikidata work item: {wd[1]}"))
    out = {"first_pub_year": pick(cands, "no plausible first-publication year" if excluded
                                  else "no source gives a first-publication year")}
    out["first_pub_year"]["candidates"] += excluded
    chosen = out["first_pub_year"]["value"]
    change = (v2, chosen, out["first_pub_year"]["source"], [e["excluded"] for e in excluded]) \
        if chosen != v2 and out["first_pub_year"]["method"] in ("source_selection", "none") else None
    return out, change


def form_sat(w, dec, t):
    cands = decision_cands(dec.get("work_form", []), t)
    v2 = recovered(w, "form_class", dec.get("work_form", []))
    if w.get("form_class_basis") == "award_scope":  # established from an award list (wanted_works.py)
        cands.append((1, "award_scope", v2, "source_selection", "award_scope", [f"core.works:{w['id']}.form_class"],
                      "the form the listing award categories admit (awards.yaml forms)"))
    else:
        cands.append((1, "booklist_v2", v2, "source_selection", "booklist_v2", [f"core.works:{w['id']}.form_class"],
                      "the v2 classification"))
    terms = sorted({(d.get("data") or {}).get("term") for d in dec.get("form_term", []) if active(d, t)} - {None})
    keys = sorted(d["k"] for d in dec.get("form_term", []) if active(d, t))
    return {"form_class": pick(cands, "no form classification"),
            "form_terms": val(terms, ("manual_decision" if any(not str(d.get("rule", "")).startswith(AUTO_RULES)
                                                             for d in dec.get("form_term", []) if active(d, t))
                                      else "rule_decision") if terms else "none", "ops.decisions" if terms else None, keys,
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

def proposals(works, wd, sats):
    """Wikidata corrections the rules found: an implausible publication date on a work item, and an Open
    Library work ID (P648) on an edition item instead of its work. Queued as proposed in ops.upstream."""
    props = []
    for w in works:
        it, notes = wd[w["id"]][0], wd[w["id"]][4]
        fy = sats["work_publication"][w["id"]][0]["first_pub_year"]
        for c in fy["candidates"]:
            if c["source"] == "wikidata" and c.get("excluded") and it:
                ours = fy["value"]
                props.append({"k": f"wikidata:fix_date:{it['qid']}", "v": {
                    "source": "wikidata", "kind": "fix_date", "subject": f"wikidata:{it['qid']}",
                    "text": f"{it['label'] or w['title']} ({w.get('author')}): publication date (P577) {c['value']} "
                            f"is {c['excluded']}." + (f" Our first-publication year is {ours}." if ours else ""),
                    "data": {"item": it["qid"], "p577": c["value"], "ours": ours, "work_id": w["id"],
                             "rule": "bv_works.publication"}}})
        e = notes.get("edition_p648")
        if e:
            props.append({"k": f"wikidata:move_ol_id:{e['edition']}", "v": {
                "source": "wikidata", "kind": "move_ol_id", "subject": f"wikidata:{e['edition']}",
                "text": f"{w['title']} ({w.get('author')}): Open Library work ID {e['ol']} (P648) is on the edition "
                        f"item {e['edition']}; it belongs on the work item {e['work']} (the edition's P629).",
                "data": {"item": e["edition"], "ol": e["ol"], "work_item": e["work"], "work_id": w["id"],
                         "rule": "bv_works.wikidata"}}})
    return list({p["k"]: p for p in props}.values())  # two works can resolve to one item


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
            for d in q(f"SELECT META(c).id AS k, c.version, c.hashdiff FROM booklist.bv.{sat} AS c USE KEYS $k",
                       {"k": [f"cur:{i}" for i in ids[n:n + 500]]}):
                cur[d["k"][4:]] = (d["version"], d.get("hashdiff") or d["version"].rsplit(":", 1)[-1])
        docs, new = [], 0
        for wid in ids:
            values, inputs = per[wid]
            h = hashdiff(rule, version, values)
            prev = cur.get(wid, (None, None))
            if prev[1] == h:
                continue
            # the load time is part of the key: returning to an earlier decision adds a version, never
            # overwrites the earlier record (which would break the chain of previous links)
            vk = f"v:{wid}:{re.sub(r'[^0-9]', '', t)}:{h}"
            new += 1
            docs.append({"k": vk, "v": {"type": "satellite", "sat": sat, "work_id": wid, "hub": f"work:{wid}",
                                        "hashdiff": h, "rule": rule, "rule_version": version, "values": values,
                                        "inputs": inputs, "previous": prev[0], "load_ts": t,
                                        "record_source": "bv_works"}})
            docs.append({"k": f"cur:{wid}", "v": {"type": "current", "sat": sat, "work_id": wid, "version": vk,
                                                  "hashdiff": h,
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


def refresh(all_=False, author_id=None, work_ids=None, dry=False, quiet=False, propose=None):
    """Recompute the satellites and mart rows for these works (all, an author's, or the given works with
    the rest of their authors' works). propose: a function given the Wikidata corrections found, to
    queue them (the command line's --propose); None finds none.
    Returns counts, and the works whose year differs from v2 as `conflicts`."""
    say = (lambda *a: None) if quiet else print
    http = requests.Session()
    http.headers.update({"User-Agent": V.USER_AGENT, "Accept": "application/sparql-results+json"})
    works = sorted(hubs(all_, author_id, work_ids), key=lambda w: w["id"])
    if not works:
        return {}
    t = datetime.now(timezone.utc).isoformat(timespec="seconds")
    dec, _ = decisions({w["id"] for w in works}, t)
    wd = wikidata(works, http)
    nms = work_names({w["id"] for w in works})
    sats = {s: {} for s in RULES}
    conflicts, absent = [], {}
    for w in works:
        d, x = dec.get(w["id"], {}), wd[w["id"]]
        inputs = x[2] if x[0] else []
        sats["work_title"][w["id"]] = (title_sat(w, x, nms.get(w["id"]), d.get("work_title", []), t),
                                       inputs + ([nms[w["id"]][0]] if w["id"] in nms else []))
        pub, c = publication_sat(w, x, d, t)
        sats["work_publication"][w["id"]] = (pub, inputs)
        if c:
            conflicts.append({"work_id": w["id"], "title": w["title"], "author": w.get("author"), "v2": c[0],
                              "now": c[1], "source": c[2], "excluded": c[3],
                              "item": x[0]["qid"] if x[0] else None, "why": x[1]})
        sats["work_form"][w["id"]] = (form_sat(w, d, t), [])
        sats["work_language"][w["id"]] = (language_sat(x), inputs)
        for s in sats.values():
            for k, v in s[w["id"]][0].items():
                if v["value"] in (None, []):
                    absent[k] = absent.get(k, 0) + 1
    with_wd = sum(1 for x in wd.values() if x[0])
    say(f"{len(works)} works; Wikidata item for {with_wd}")
    say("absent (null with a reason):", ", ".join(f"{k} {n}" for k, n in sorted(absent.items())))
    say(f"first_pub_year differs from v2: {len(conflicts)}")
    if propose:
        props = proposals(works, wd, sats)
        say(f"Wikidata corrections: {len(props)} ("
            + ", ".join(f"{k} {n}" for k, n in sorted(Counter(p['v']['kind'] for p in props).items()))
            + ")" + (" (dry run: not queued)" if dry else ""))
        if not dry:
            propose(props)
    versions = write(sats, works, dry)
    rows = mart(works, dry)
    say("versions:", versions)
    say("mart rows:", rows)
    return {"works": len(works), "versions": versions, "mart": rows, "conflicts": conflicts}


class capella(TypedDict):  # the Windmill resource type (as in capella_query)
    connection_string: str
    username: str
    password: str


def cluster_query(res):
    """q(statement, params) on the cluster, with the Couchbase SDK (in Windmill)."""
    from couchbase.auth import PasswordAuthenticator
    from couchbase.cluster import Cluster
    from couchbase.options import ClusterOptions, QueryOptions
    options = ClusterOptions(PasswordAuthenticator(res["username"], res["password"]))
    options.apply_profile("wan_development")
    cluster = Cluster(res["connection_string"], options)
    cluster.wait_until_ready(timedelta(seconds=20))
    return lambda statement, params=None: list(cluster.query(
        statement, QueryOptions(named_parameters=params or {}, timeout=timedelta(seconds=600))).rows())


def main(capella: capella, cache_policy: str | dict | None = None, work_ids: list | None = None, dry_run: bool = False):
    """Refresh every work's satellites and mart row (or only work_ids', with their authors' other works).
    Unchanged works add no version, so a run after a rebuild writes only what changed."""
    rule = None
    if isinstance(cache_policy, str):  # the f/booklist/cache_policy variable holds JSON
        cache_policy = json.loads(cache_policy)
    if cache_policy:
        rule = {**(cache_policy.get("default") or {}), **(cache_policy.get("endpoints") or {}).get("wdq:sparql", {})}
    # run_flow.py (bootstrap, outside Windmill) passes its own query function in place of the resource
    use(capella["query"] if "query" in capella else cluster_query(capella), rule)
    out = refresh(all_=not work_ids, work_ids=set(work_ids or []) or None, dry=dry_run)
    return {**out, "conflicts": len(out.get("conflicts") or [])}
