#!/usr/bin/env python3
"""Build the API vault for some authors and render each one's cross-reference
matrix: sources across, attributes down, with the golden record first.

    python pipelines/author_xref.py --author "Arthur Koestler" --out OUT/
    python pipelines/author_xref.py --author "Name One" --author "Name Two" --out OUT/

For each author it:
1. reads our author (core.authors), works (core.works) and crosswalk
   (core.author_ids), and records them as `represents` links;
2. fetches the whole record behind each identifier we can fetch (Open
   Library, Wikidata, Library of Congress, VIAF), unless the vault already
   has a fresh one, and stores it as a response satellite: a new satellite
   only when the content changed;
3. records what each record says it is the same as (`same_as` links), and
   fetches records it points at that we hadn't linked (one hop);
4. picks one identifier per scheme by how many records point at it, builds
   the golden record by per-attribute rules, and stores it (vault.golden);
5. writes OUT/index.html: one matrix per author.

The database is reached through the Capella Data API (see run_flow.py).
Design: docs/architecture/2026-12-29-api-vault.md.
"""
import argparse
import html
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "windmill"))
sys.path.insert(0, str(HERE))
from f.booklist import booklist_common as C  # noqa: E402
from f.booklist import name_match as NM  # noqa: E402
from f.booklist import vault_sources as V  # noqa: E402
import run_flow as R  # noqa: E402

VAULT = "booklist.vault"


now = C.now


def q(statement, params=None):
    return R.query_direct(statement, params or {})


def name_key(name):
    from f.booklist.author_master_decide import name_key as nk
    return nk(name)


# ---------------------------------------------------------------- fetching

ISBNDB_HOST = "api2.isbndb.com"


def isbndb_quota_file():
    """A file whose existence says ISBNdb's daily quota is used up (set by run_authors.py), or None."""
    p = os.environ.get("ISBNDB_QUOTA_FILE")
    return Path(p) if p else None


class Fetcher:
    """One request a second per host, retries on 429 and server errors. Once ISBNdb refuses for its
    daily quota (403, or 429 after two retries), no more ISBNdb requests are made: the quota file
    (ISBNDB_QUOTA_FILE) is written so other processes stop too, and the records are left unfetched
    (not stored as failures), to be fetched on a later run. ISBNDB_OFF=1 skips ISBNdb the same way
    from the start: records already stored are still used, none are fetched."""

    def __init__(self, min_interval_s=1.0, src=None):
        self.src = src or V  # a sources module: url(), ACCEPT
        self.s = requests.Session()
        self.s.headers["User-Agent"] = V.USER_AGENT
        self.last, self.gap, self.calls = {}, min_interval_s, 0

    def get(self, scheme, value):
        u = self.src.url(scheme, value)
        host = urlparse(u).netloc
        accept = getattr(self.src, "ACCEPT", {}).get(scheme) or V.ACCEPT.get(scheme, "application/json")
        headers = {"Accept": accept}
        qf = isbndb_quota_file() if host == ISBNDB_HOST else None
        if (qf and qf.exists()) or (host == ISBNDB_HOST and os.environ.get("ISBNDB_OFF")):
            return u, None, None
        for attempt in range(4):
            wait = self.last.get(host, 0) + self.gap - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.last[host] = time.monotonic()
            self.calls += 1
            try:
                r = self.s.get(u, headers=headers, timeout=60)
            except requests.RequestException:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code in (404, 410):
                return u, 404, None
            if r.status_code == 200:
                if "xml" in accept:  # XML is UTF-8 unless it says otherwise
                    return u, 200, r.content.decode(r.encoding if "charset" in r.headers.get("content-type", "")
                                                    else "utf-8", errors="replace")
                try:
                    return u, 200, r.json()
                except ValueError:
                    return u, 502, None
            if qf and (r.status_code == 403 or (r.status_code == 429 and attempt >= 2)):
                qf.write_text(f"{now()} {r.status_code} {r.text[:200]}\n")
                return u, None, None
            time.sleep(10 * (attempt + 1))
        return u, None, None


def policy():
    c = yaml.safe_load((HERE / "config.yaml").read_text())["cache"]
    return c.get("default") or {}, c.get("endpoints") or {}


def rule(ep):
    default, eps = policy()
    return {**default, **eps.get(ep, {})}


def fresh(latest, ep, max_age_days):
    return C.fresh(latest, rule(ep), max_age_days)


content_hash = C.content_hash


def load_records(idents, fetcher, max_age_days, stats, src=None):
    """Latest response for each identifier, fetching (and storing) where stale.
    src: a sources module with endpoint(scheme, value); default vault_sources."""
    idents = sorted(set(idents))
    if not idents:
        return {}
    latest = {d["identifier"]: d for d in q(
        f"SELECT RAW d FROM {VAULT}.response AS d USE KEYS $k",
        {"k": [f"latest:{i}" for i in idents]})}
    bodies = {d["k"]: d for d in q(
        f"SELECT META(d).id AS k, d.* FROM {VAULT}.response AS d USE KEYS $k",
        {"k": [x["response"] for x in latest.values()]})}
    out, docs = {}, []
    for i in idents:
        scheme, value = i.split(":", 1)
        prev = latest.get(i)
        ep = src.endpoint(scheme, value) if src else V.ENDPOINT[scheme]
        if fresh(prev, ep, max_age_days) and prev["response"] in bodies:
            b = bodies[prev["response"]]
            out[i] = {"status": b["status"], "body": b.get("body"), "fetched_at": b["fetched_at"],
                      "checked_at": prev["checked_at"], "url": b["url"], "response": prev["response"]}
            stats["cached"] += 1
            continue
        u, status, body = fetcher.get(scheme, value)
        if status is None:
            stats["failed"] += 1
            continue
        stats["fetched"] += 1
        t = now()
        rk = f"resp:{i}:{content_hash(status, body)}"
        if prev and prev.get("response") == rk:
            first = bodies.get(rk, {}).get("fetched_at", prev.get("changed_at", t))
        else:
            first = t
            stats["changed" if prev else "new"] += 1
            docs.append({"k": rk, "v": {"type": "response", "identifier": i, "scheme": scheme,
                                        "endpoint": ep, "url": u, "status": status,
                                        "fetched_at": t, "body": body}})
        docs.append({"k": f"latest:{i}", "v": {"type": "latest", "identifier": i, "response": rk,
                                               "status": status, "checked_at": t, "changed_at": first}})
        out[i] = {"status": status, "body": body, "fetched_at": first, "checked_at": t, "url": u,
                  "response": rk}
    for n in range(0, len(docs), 50):
        q(f"UPSERT INTO {VAULT}.response (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
          {"docs": docs[n:n + 50]})
    return out


# ---------------------------------------------------------------- the author

def find_author(name):
    rows = q("SELECT META(a).id AS id, a.name, a.name_variants, a.ids FROM booklist.core.authors AS a "
             "WHERE a.name_key = $k", {"k": name_key(name)})
    if not rows:
        rows = q("SELECT META(a).id AS id, a.name, a.name_variants, a.ids FROM booklist.core.authors AS a "
                 "WHERE a.name_key LIKE $k ORDER BY a.name LIMIT 2", {"k": f"%{name_key(name)}%"})
    if len(rows) != 1:
        raise SystemExit(f"{name}: {'no' if not rows else 'more than one'} author matches")
    a = rows[0]
    # what we know about the works comes from the mart (bv_works.py), not the hub
    a["works"] = q("SELECT m.work_id AS id, m.display_title AS title, m.first_pub_year AS year, "
                   "m.ids.openlibrary AS ol FROM booklist.mart.works_current AS m "
                   "WHERE m.author_id = $id ORDER BY m.first_pub_year, m.display_title", {"id": a["id"]})
    a["titles"] = [w["title"] for w in a["works"]]
    a["links"] = q("SELECT d.source, d.source_id, d.evidence FROM booklist.core.author_ids AS d "
                   "WHERE d.author_id = $id", {"id": a["id"]})
    return a


# Decisions made by rules, not by the owner (bv_works ranks the owner's own above these).
AUTO_RULES = C.AUTO_RULES


def save_decisions(docs):
    """Write decisions to ops.decisions without losing anyone's call. A new decision is inserted. An
    existing one is updated only if something in it changes, and the earlier state goes into its
    history. A rule never overrides the owner: a rule's rerun leaves alone a decision the owner made,
    rejected or withdrew. The owner's own commands always update."""
    auto = "(" + " OR ".join(f"s.v.rule LIKE '{r}%'" for r in AUTO_RULES) + ")"
    auto_d = "(" + " OR ".join(f"d.rule LIKE '{r}%'" for r in AUTO_RULES) + ")"
    for n in range(0, len(docs), 100):
        q("MERGE INTO booklist.ops.decisions AS d USING $docs AS s ON KEY s.k "
          "WHEN MATCHED THEN UPDATE "
          "SET d.history = ARRAY_APPEND(IFMISSINGORNULL(d.history, []), "
          "  {'status': d.status, 'rule': d.rule, 'reason': d.reason, 'data': d.data, 'by': d.decided_by, "
          "   'at': d.decided_at}), "
          "d.status = s.v.status, d.rule = s.v.rule, d.reason = s.v.reason, d.decided_by = s.v.decided_by, "
          "d.decided_at = s.v.decided_at, d.data = s.v.data, d.finding = s.v.finding "
          f"WHERE (d.status != s.v.status OR d.data != s.v.data OR d.rule != s.v.rule OR d.reason != s.v.reason) "
          f"AND (NOT {auto} OR (d.status = 'accepted' AND {auto_d})) "
          "WHEN NOT MATCHED THEN INSERT s.v", {"docs": docs[n:n + 100]})


def parse_record(i, rec):
    scheme, value = i.split(":", 1)
    a = V.parse(scheme, rec["body"]) if rec["status"] == 200 else V.empty()
    if scheme == "wikidata" and rec["status"] == 200:
        ents = (rec["body"] or {}).get("entities") or {}
        if ents and value not in ents:  # Wikidata answered with the item this one was merged into
            a["redirect"] = V.ident("wikidata", next(iter(ents)))
            a["same_as"].insert(0, {"to": a["redirect"], "property": "redirect"})
    if scheme == "viaf":
        a["places"] = sorted({p.upper() for p in a["places"] if re.fullmatch(r"[A-Za-z]{2}", p)})
    return a


def save_links(hub, author, records, parsed):
    t = now()
    fetched = [i for i, r in records.items() if r["status"] in (200, 404)]
    if fetched:
        q(f"DELETE FROM {VAULT}.same_as AS s WHERE s.from_id IN $f", {"f": fetched})
    docs = [{"k": f"same_as:{i}>{l['to']}", "v": {"type": "same_as", "from_id": i, "to_id": l["to"],
                                                  "property": l["property"], "response": records[i]["response"],
                                                  "asserted_at": t}}
            for i in fetched for l in parsed[i]["same_as"]]
    reps = {}
    for l in author["links"]:
        i = V.ident(l["source"], l["source_id"])
        if i:
            reps.setdefault(i, []).extend(l.get("evidence") or [])
    # only this step's own links: other steps (award_claims.py) link the hub to their sources too
    q(f"DELETE FROM {VAULT}.represents AS r WHERE r.hub = $h AND (r.`from` = 'core.author_ids' OR r.`from` IS MISSING)",
      {"h": hub})
    docs_r = [{"k": f"represents:{hub}|{i}", "v": {"type": "represents", "hub": hub, "identifier": i,
                                                   "evidence": ev, "from": "core.author_ids", "built_at": t}}
              for i, ev in reps.items()]
    seen = set(reps) | set(records) | {l["to"] for p in parsed.values() for l in p["same_as"]}
    docs_i = [{"k": i, "v": {"type": "identifier", "scheme": i.split(":", 1)[0], "value": i.split(":", 1)[1],
                             "page": V.page(*i.split(":", 1))}} for i in sorted(seen)]
    for coll, ds in (("same_as", docs), ("represents", docs_r), ("identifier", docs_i)):
        for n in range(0, len(ds), 200):
            q(f"UPSERT INTO {VAULT}.{coll} (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": ds[n:n + 200]})


# ---------------------------------------------------------------- golden record

MONTHS = {m: n for n, m in enumerate(["january", "february", "march", "april", "may", "june", "july",
                                       "august", "september", "october", "november", "december"], 1)}


def year(d):
    m = re.search(r"(\d{4})", str(d or ""))
    return m.group(1) if m else None


def iso(d):
    """'5 September 1905' -> '1905-09-05'; other forms as given."""
    s = str(d or "").strip()
    m = re.fullmatch(r"(\d{1,2}) ([A-Za-z]+),? (\d{4})", s) or None
    if m and m.group(2).lower() in MONTHS:
        return f"{m.group(3)}-{MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
    m = re.fullmatch(r"([A-Za-z]+) (\d{1,2}),? (\d{4})", s)
    if m and m.group(1).lower() in MONTHS:
        return f"{m.group(3)}-{MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    return s or None


ORDER = {"name": ["lc", "wikidata", "openlibrary", "viaf", "booklist"],
         "born": ["lc", "wikidata", "viaf", "openlibrary"],
         "died": ["lc", "wikidata", "viaf", "openlibrary"],
         "description": ["wikidata", "openlibrary", "lc"],
         "places": ["lc", "viaf"]}


def same_name(a, b):
    """Looser than name_ok, for telling a pen name from a fuller form of the same name:
    initials are ignored, and one name's words may be a subset of the other's
    when the surnames agree ("Robert Heinlein" = "Robert A. Heinlein" = "Heinlein, Robert Anson")."""
    if NM.name_ok(a, b):
        return True
    ta = [t for t in NM.name_tokens(V.direct_order(a)) if len(t) > 1]
    tb = [t for t in NM.name_tokens(V.direct_order(b)) if len(t) > 1]
    la = NM.ascii_low(V.direct_order(a)).split()[-1:] if a else []
    lb = NM.ascii_low(V.direct_order(b)).split()[-1:] if b else []
    if not ta or not tb or la != lb:
        return False
    # given names must agree: both sides need one, and their first initials must match
    # (otherwise "E. L. Doctorow" = "Cory Doctorow" and "Philip Roth" = "Roth")
    ga = NM.ascii_low(V.direct_order(a)).replace(".", " ").split()[:-1]
    gb = NM.ascii_low(V.direct_order(b)).replace(".", " ").split()[:-1]
    if not ga or not gb or ga[0][:1] != gb[0][:1]:
        return False
    short, long_ = sorted((set(ta), set(tb)), key=len)
    return short <= long_


def build(author, records, parsed, represented):
    """Columns for the matrix, the identifier vote, and the golden record."""
    cols = [{"id": "booklist", "scheme": "booklist", "value": author["id"], "kind": "ours",
             "attrs": {**V.empty(), "name": author["name"],
                       "names": [n for n in author.get("name_variants") or [] if n != author["name"]],
                       "titles": author["titles"],
                       "same_as": [{"to": V.ident("openlibrary", author["ids"]["openlibrary"]),
                                    "property": "author mastering"}] if (author.get("ids") or {}).get("openlibrary") else []}}]
    for i in sorted(records, key=lambda x: (V.SCHEMES.index(x.split(":")[0]), x not in represented, x)):
        scheme, value = i.split(":", 1)
        r = records[i]
        cols.append({"id": i, "scheme": scheme, "value": value, "attrs": parsed[i],
                     "kind": "linked" if i in represented else "found", "status": r["status"],
                     "fetched_at": r["fetched_at"], "checked_at": r["checked_at"], "page": V.page(scheme, value)})

    # Identifier vote: records pointing at a candidate, plus candidates pointing back.
    asserts = {c["id"]: {l["to"] for l in c["attrs"]["same_as"]} for c in cols}
    cands = {}
    for i in set(represented) | {x for s in asserts.values() for x in s} | set(records):
        cands.setdefault(i.split(":", 1)[0], set()).add(i)
    # An ID that a source labels with another name (Wikidata's "subject named as") belongs to
    # another identity of the author, a pen name or persona, unless that name is ours.
    ours = [author["name"], *(author.get("name_variants") or [])]
    aliases = {}
    for c in cols:
        for l in c["attrs"]["same_as"]:
            n = l.get("named_as")
            if n:
                n = V.direct_order(V.strip_dates(n))
                if not any(same_name(o, n) for o in ours) and not re.search(r"[^\x00-\u024f]", n):
                    aliases.setdefault(l["to"], n)
    vote, golden_ids = {}, {}
    for scheme, cs in cands.items():
        for c in cs:
            pointed = {x for x, s in asserts.items() if c in s and x != c}
            back = {x for x in asserts.get(c, set()) if x in asserts and x != c}
            redirected = (parsed.get(c) or {}).get("redirect")
            vote[c] = {"support": len(pointed | back), "pointed_by": sorted(pointed), "points_to": sorted(back),
                       "redirect": redirected, "linked": c in represented}
        ok = [c for c in cs if not vote[c]["redirect"] and vote[c]["support"] > 0 and c not in aliases]
        if ok:
            top = max(vote[c]["support"] for c in ok)
            golden_ids[scheme] = sorted(c for c in ok if vote[c]["support"] == top)
    # Other identities: libraries keep separate records for pen names and real names (LC 500
    # see-also), and Wikidata lists them all on one item, so they tie or compete in the vote.
    # Where the tie has one record with our name, that one is primary; a record whose name is
    # not ours but is named in a see-also of the author's records is another identity.
    named = lambda c: (parsed.get(c) or {}).get("name")
    is_ours = lambda c: bool(named(c)) and any(NM.name_ok(o, named(c)) for o in ours)
    for scheme, win in list(golden_ids.items()):
        if len(win) > 1 and sum(map(is_ours, win)) == 1:
            golden_ids[scheme] = [c for c in win if is_ours(c)]
    see_also = {tuple(NM.name_tokens(x["name"])) for p in parsed.values() for x in p.get("see_also", []) if x.get("name")}
    see_also_ids = {x["to"] for p in parsed.values() for x in p.get("see_also", []) if x.get("to")}
    identities = {c: named(c) for c in parsed
                  if named(c) and not is_ours(c) and c not in sum(golden_ids.values(), [])
                  and (tuple(NM.name_tokens(named(c))) in see_also or c in see_also_ids
                       or any(x.get("name") and NM.name_ok(o, x["name"]) for o in ours for x in parsed[c].get("see_also", [])))}
    for i, n in aliases.items():
        if i not in sum(golden_ids.values(), []):
            identities.setdefault(i, n)
    golden_cols = [c for c in cols if c["id"] == "booklist" or c["id"] in sum(golden_ids.values(), [])]
    rejected = []

    def pick(attr):
        for scheme in ORDER[attr]:
            for c in golden_cols:
                v = c["attrs"].get(attr)
                if c["scheme"] == scheme and v and (c["id"], attr) not in rejected:
                    return {"value": v, "from": c["id"]}
        return None

    g = {a: pick(a) for a in ORDER}
    while g["died"] and g["born"] and year(g["died"]["value"]) and year(g["born"]["value"]) \
            and year(g["died"]["value"]) <= year(g["born"]["value"]):
        rejected.append((g["died"]["from"], "died"))  # a death date not after the birth date
        g["died"] = pick("died")
    g["rejected"] = [{"from": c, "attr": a} for c, a in rejected]
    g["identities"] = identities
    for a in ("born", "died"):
        if g[a]:
            g[a]["value"] = iso(g[a]["value"])
    names, seen = [], {tuple(NM.name_tokens((g["name"] or {}).get("value")))}
    for c in golden_cols:
        for n in c["attrs"]["names"]:
            k = tuple(NM.name_tokens(n))
            if k and k not in seen:
                seen.add(k)
                names.append(V.trim(n))
    g["names"] = {"value": names, "from": "all golden records"}
    cited = {}
    for c in cols:
        for t in author["titles"]:
            if any(NM.title_in(t, x) for x in c["attrs"]["titles"]):
                cited.setdefault(t, []).append(c["id"])
    g["cited"] = {"value": cited, "from": "titles in LC citations and VIAF work lists"}
    g["ids"] = golden_ids
    return cols, vote, g


def findings(author, cols, vote, g, represented):
    """Each finding: key (check and subject, stable across runs), check, text, data.
    A decision in ops.decisions with the same key resolves it."""
    out = []

    def add(check, subject, text, **data):
        out.append({"key": f"{check}:{author['id']}:{subject}", "check": check, "subject": subject,
                    "text": text, "data": data})

    names_by_id = {c["id"]: c["attrs"].get("name") for c in cols}
    for scheme, win in sorted(g["ids"].items(), key=lambda x: V.SCHEMES.index(x[0])):
        linked = sorted(i for i in represented if i.startswith(scheme + ":"))
        if len(win) > 1:
            add("tie", scheme, f"{V.LABELS[scheme]}: {len(win)} identifiers tie ({', '.join(win)}).",
                scheme=scheme, ids=win)
        for i in linked:
            if i in g["identities"]:
                add("identity", i, f"{V.LABELS[scheme]}: we link {i}, the record for another identity "
                                   f"(\"{g['identities'][i]}\"); keep it as an identity, not the main record.",
                    scheme=scheme, identifier=i, name=g["identities"][i])
            elif i not in win:
                best = max(win, key=lambda w: vote[w]["support"])
                add("relink", i, f"{V.LABELS[scheme]}: we link {i} (support {vote[i]['support']}), but the records "
                                 f"point to {best} (support {vote[best]['support']}).",
                    scheme=scheme, linked=i, to=best, support_linked=vote[i]["support"],
                    support_to=vote[best]["support"], linked_redirects_to=(vote[i].get("redirect")),
                    linked_name=names_by_id.get(i), our_name=author["name"])
        for w in win:
            if w not in represented and scheme in V.FETCHABLE + ["isni", "gnd", "bnf"]:
                add("missing", w, f"{V.LABELS[scheme]}: {w} is not in our crosswalk yet (support {vote[w]['support']}).",
                    scheme=scheme, identifier=w, support=vote[w]["support"])
    for c in cols[1:]:
        if c["attrs"].get("redirect"):
            add("redirect", c["id"], f"{c['id']} is a redirect to {c['attrs']['redirect']}.",
                identifier=c["id"], to=c["attrs"]["redirect"], linked=c["id"] in represented)
        if c["status"] == 404:
            add("not_found", c["id"], f"{c['id']} is not found at the source.", identifier=c["id"])
    for r in g.get("rejected", []):
        add("bad_death_date", r["from"],
            f"Source error: {r['from']} gives a death date that is not after the birth date; ignored.",
            identifier=r["from"])
    # Dates against our works: a same-name person often fails this; so does a wrong work date.
    born, died = year((g.get("born") or {}).get("value")), year((g.get("died") or {}).get("value"))
    for w in author.get("works", []):
        y = w.get("year")
        if not y:
            continue
        if born and y < int(born) + 12:
            add("work_date", w["id"], f"Work date: \"{w['title']}\" has first-publication year {y} (from Open Library), "
                                      f"before the author was 12 (born {born}): probably an Open Library error, or the wrong author.",
                work_id=w["id"], title=w["title"], year=y, ol=w.get("ol"), born=born, died=died)
        elif died and y > int(died) + 1:
            add("work_date", w["id"], f"Dates: \"{w['title']}\" ({y}) is dated after the author's death ({died}); "
                                      f"posthumous, or a later edition's date.",
                work_id=w["id"], title=w["title"], year=y, ol=w.get("ol"), born=born, died=died)
    gn = (g["name"] or {}).get("value")
    known = [gn, *g["names"]["value"]] if gn else []
    for c in cols:
        n = c["attrs"].get("name")
        if n and known and not any(NM.name_ok(k, n) for k in known) and c["id"] in sum(g["ids"].values(), ["booklist"]):
            add("name", c["id"], f"Name differs in {c['id']}: \"{n}\".", identifier=c["id"], name=n, golden=gn)
    return out


def decided(findings_, decisions):
    """Split findings into open and resolved by a decision."""
    open_, resolved = [], []
    for f in findings_:
        d = decisions.get(f["key"])
        (resolved if d else open_).append({**f, "decision": d} if d else f)
    return open_, resolved


# ---------------------------------------------------------------- reference set

def expected(g):
    return {"name": (g["name"] or {}).get("value"), "born": year((g.get("born") or {}).get("value")),
            "died": year((g.get("died") or {}).get("value")),
            "ids": {k: v for k, v in sorted(g["ids"].items())}}


def reference(set_name, author, g):
    """Store a proposed reference record, or compare with a confirmed one."""
    k = f"{set_name}:{author['id']}"
    have = q("SELECT RAW d FROM booklist.ops.reference AS d USE KEYS $k", {"k": [k]})
    exp = expected(g)
    if have and have[0].get("status") == "confirmed":
        ref, out = have[0]["expected"], []
        for f in ("name", "born", "died"):
            if ref.get(f) != exp.get(f):
                out.append({"key": f"reference:{author['id']}:{f}", "check": "reference", "subject": f, "data": {},
                            "text": f"Reference: {f} is {exp.get(f)!r}; the confirmed reference says {ref.get(f)!r}."})
        for scheme in sorted(set(ref.get("ids", {})) | set(exp["ids"])):
            a, b = sorted(ref.get("ids", {}).get(scheme, [])), sorted(exp["ids"].get(scheme, []))
            if a != b:
                out.append({"key": f"reference:{author['id']}:{scheme}", "check": "reference", "subject": scheme, "data": {},
                            "text": f"Reference: {V.LABELS[scheme]} is {b}; the confirmed reference says {a}."})
        return out
    q("UPSERT INTO booklist.ops.reference (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
      {"docs": [{"k": k, "v": {"type": "reference", "set": set_name, "entity": "author", "author_id": author["id"],
                               "name": author["name"], "n_works": len(author["titles"]), "expected": exp,
                               "status": "proposed", "proposed_by": "identifier vote and golden-record rules",
                               "proposed_at": now(), "notes": (have[0].get("notes") if have else []) or []}}]})
    return []


# ---------------------------------------------------------------- rendering

def esc(x):
    return html.escape(str(x))


def cell(status, inner, title=""):
    t = f' title="{esc(title)}"' if title else ""
    return f'<td class="{status}"{t}>{inner}</td>'


def render_author(author, cols, vote, g, notes, resolved=()):
    gid = set(sum(g["ids"].values(), []))
    head = ['<th class="attr"></th>', '<th class="golden">Golden record</th>']
    for c in cols:
        if c["id"] == "booklist":
            head.append('<th class="src ours"><span class="lab">Booklist</span><span class="sub">our record</span></th>')
            continue
        badge = "linked" if c["kind"] == "linked" else "found via a link"
        if c["id"] in g["identities"]:
            badge = "other identity"
        cls = "src" + (" pick" if c["id"] in gid else "") + (" found" if c["kind"] == "found" else "")
        head.append(f'<th class="{cls}"><span class="lab">{esc(V.LABELS[c["scheme"]])}</span>'
                    f'<a class="sub" href="{esc(c["page"])}">{esc(c["value"])}</a>'
                    f'<span class="badge">{badge}</span></th>')
    rows = []

    def row(label, gval, per_col, note=""):
        n = f'<span class="note">{esc(note)}</span>' if note else ""
        rows.append(f'<tr><th class="attr">{esc(label)}{n}</th>{gval}{"".join(per_col)}</tr>')

    def gcell(attr, fmt=lambda v: esc(v)):
        x = g.get(attr)
        if not x:
            return '<td class="golden empty">—</td>'
        return f'<td class="golden">{fmt(x["value"])}<span class="from">{esc(x["from"])}</span></td>'

    gn = (g["name"] or {}).get("value")
    row("Name", gcell("name"), [
        cell("diff", "redirect to " + esc(c["attrs"]["redirect"])) if c["attrs"].get("redirect") else
        cell("info", esc(c["attrs"]["name"])) if c["id"] in g["identities"] else
        cell("empty", "") if not c["attrs"].get("name") else
        cell("same" if gn and NM.name_ok(gn, c["attrs"]["name"]) else "diff", esc(c["attrs"]["name"]))
        for c in cols])
    for attr, label in (("born", "Born"), ("died", "Died")):
        gy = year((g.get(attr) or {}).get("value"))
        row(label, gcell(attr), [
            cell("empty", "") if not c["attrs"].get(attr) else
            cell("same" if year(c["attrs"][attr]) == gy else "diff", esc(c["attrs"][attr]))
            for c in cols])

    def names(v):
        if not v:
            return ""
        shown = ", ".join(esc(x) for x in v[:4])
        more = f' <span class="more">+{len(v) - 4} more</span>' if len(v) > 4 else ""
        return f'<span class="count">{len(v)}</span> {shown}{more}'
    row("Other names", f'<td class="golden">{names(g["names"]["value"])}<span class="from">union of golden records</span></td>',
        [cell("info" if c["attrs"]["names"] else "empty", names(c["attrs"]["names"])) for c in cols])
    row("Description", gcell("description"),
        [cell("info" if c["attrs"].get("description") else "empty", esc(c["attrs"].get("description") or "")) for c in cols])
    row("Places", gcell("places", lambda v: esc(", ".join(v))),
        [cell("info" if c["attrs"]["places"] else "empty", esc(", ".join(c["attrs"]["places"][:8]))) for c in cols])
    cited = g["cited"]["value"]
    n_titles = len(author["titles"])
    gc = (f'<span class="count">{len(cited)} of {n_titles}</span> ' + ", ".join(f"<i>{esc(t)}</i>" for t in list(cited)[:3])) \
        if n_titles else "—"
    per = []
    for c in cols:
        if c["id"] == "booklist":
            per.append(cell("info", f'<span class="count">{n_titles}</span> ' +
                            ", ".join(f"<i>{esc(t)}</i>" for t in author["titles"][:3])))
        elif c["attrs"]["titles"]:
            mine = [t for t, by in cited.items() if c["id"] in by]
            per.append(cell("same" if mine else "info",
                            f'<span class="count">{len(mine)} of {n_titles}</span> ours, of '
                            f'{len(c["attrs"]["titles"])} cited' + (": " + ", ".join(f"<i>{esc(t)}</i>" for t in mine[:2]) if mine else "")))
        else:
            per.append(cell("empty", ""))
    row("Our works cited", f'<td class="golden">{gc}<span class="from">LC citations, VIAF work lists</span></td>', per)

    for scheme in V.SCHEMES:
        win = g["ids"].get(scheme, [])
        alts = sorted((c for c in vote if c.startswith(scheme + ":") and c not in win),
                      key=lambda c: -vote[c]["support"])
        if not win and not alts:
            continue

        def idlink(i, strong=False):
            s, v = i.split(":", 1)
            a = f'<a href="{esc(V.page(s, v))}">{esc(v)}</a>'
            return f"<b>{a}</b>" if strong else a
        gv = "<br>".join(f'{idlink(w, True)} <span class="sup">{vote[w]["support"]}</span>' for w in win)
        if alts:
            gv += "".join(f'<br>{idlink(a)} <span class="sup">other identity: {esc(g["identities"][a])}</span>'
                          if a in g["identities"] else
                          f'<br><s>{idlink(a)}</s> <span class="sup">{vote[a]["support"]}</span>' for a in alts[:4])
        per = []
        for c in cols:
            mine = sorted({l["to"] for l in c["attrs"]["same_as"] if l["to"].startswith(scheme + ":")})
            if c["scheme"] == scheme:
                per.append(cell("self", '<span class="selfmark">this record</span>'))
            elif not mine:
                per.append(cell("empty", ""))
            else:
                st = "same" if set(mine) & set(win) else "diff"
                per.append(cell(st, "<br>".join(idlink(m) for m in mine)))
        row(V.LABELS[scheme], f'<td class="golden ids">{gv or "—"}</td>', per, "ID")

    per = []
    for c in cols:
        if c["id"] == "booklist":
            per.append(cell("info", "core.authors"))
        else:
            st = {200: "", 404: "not found"}.get(c["status"], str(c["status"]))
            per.append(cell("meta", f'{esc(c["checked_at"][:10])}'
                                    + (f' <span class="more">(changed {esc(c["fetched_at"][:10])})</span>'
                                       if c["fetched_at"][:10] != c["checked_at"][:10] else "")
                                    + (f' <b>{st}</b>' if st else "")))
    row("Record checked", '<td class="golden meta">built ' + esc(now()[:10]) + "</td>", per)

    notes_html = "".join(f"<li>{esc(n)}</li>" for n in notes) or "<li>No disagreements found.</li>"
    resolved_html = ("<h3>Resolved by decisions</h3><ul class='notes done'>" + "".join(
        f"<li>{esc(f['text'])} <span class='more'>Decision: {esc(f['decision']['kind'])}, "
        f"{esc((f['decision'].get('reason') or ''))}</span></li>" for f in resolved) + "</ul>") if resolved else ""
    life = " – ".join(x for x in [year((g.get("born") or {}).get("value")), year((g.get("died") or {}).get("value"))] if x)
    return f"""
<section class="author" id="a-{esc(author['id'])}">
  <h2>{esc(gn or author['name'])}{f' <span class="life">{esc(life)}</span>' if life else ''}</h2>
  <p class="desc">{esc((g.get('description') or {}).get('value') or '')}</p>
  <div class="wrap"><table>
    <thead><tr>{''.join(head)}</tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table></div>
  <h3>What the records disagree on</h3>
  <ul class="notes">{notes_html}</ul>
  {resolved_html}
</section>"""


CSS = """
:root { --bg:#fbfaf7; --ink:#1f2328; --mute:#6b7075; --line:#e4e1da; --gold:#fff4d6; --goldline:#e9c46a;
        --same:#e6f2ea; --sameink:#1d5c38; --diff:#fde8e4; --diffink:#8a2c1b; --self:#eef0f4; }
@media (prefers-color-scheme: dark) {
  :root:not([data-theme=light]) { --bg:#16181b; --ink:#e6e6e3; --mute:#9a9ea3; --line:#2c3035; --gold:#3a3220; --goldline:#8a7130;
          --same:#1d3326; --sameink:#9fd8b3; --diff:#3d221d; --diffink:#f2b3a6; --self:#23272d; } }
:root[data-theme=dark] { --bg:#16181b; --ink:#e6e6e3; --mute:#9a9ea3; --line:#2c3035; --gold:#3a3220; --goldline:#8a7130;
          --same:#1d3326; --sameink:#9fd8b3; --diff:#3d221d; --diffink:#f2b3a6; --self:#23272d; }
* { box-sizing: border-box; }
body { margin: 0; padding: 28px 32px 60px; background: var(--bg); color: var(--ink);
       font: 14px/1.45 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif; }
header h1 { font-size: 22px; margin: 0 0 4px; letter-spacing: -0.01em; }
header p { margin: 0 0 18px; color: var(--mute); max-width: 860px; }
nav { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
nav button { border: 1px solid var(--line); background: transparent; color: var(--ink); border-radius: 999px;
             padding: 5px 12px; font: inherit; cursor: pointer; }
.pick select { font: inherit; font-size: 16px; padding: 6px 10px; border-radius: 8px; border: 1px solid var(--line);
               background: var(--bg); color: var(--ink); margin-left: 6px; min-height: 40px; }
nav button[aria-pressed=true] { background: var(--ink); color: var(--bg); border-color: var(--ink); }
.legend { display: flex; flex-wrap: wrap; gap: 14px; color: var(--mute); font-size: 12px; margin: 10px 0 22px; }
.legend span::before { content: ""; display: inline-block; width: 11px; height: 11px; border-radius: 3px;
                       margin-right: 6px; vertical-align: -1px; background: var(--c); border: 1px solid var(--line); }
.legend span.plain::before { display: none; }
.author { display: none; } .author.on { display: block; }
h2 { font-size: 20px; margin: 4px 0 2px; } .life { color: var(--mute); font-weight: 400; }
.desc { color: var(--mute); margin: 0 0 14px; }
h3 { font-size: 14px; margin: 22px 0 6px; }
.wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 10px; }
table { border-collapse: separate; border-spacing: 0; min-width: 100%; }
th, td { padding: 8px 10px; border-bottom: 1px solid var(--line); vertical-align: top; text-align: left;
         min-width: 150px; max-width: 260px; }
tr:last-child th, tr:last-child td { border-bottom: 0; }
thead th { position: sticky; top: 0; background: var(--bg); font-weight: 600; border-bottom: 2px solid var(--line); }
th.attr { position: sticky; left: 0; background: var(--bg); min-width: 130px; font-weight: 600; z-index: 1; }
thead th.attr { z-index: 2; }
.note { display: inline-block; margin-left: 6px; font-size: 10px; color: var(--mute); border: 1px solid var(--line);
        border-radius: 4px; padding: 0 4px; font-weight: 500; }
.golden { background: var(--gold); border-left: 2px solid var(--goldline); border-right: 2px solid var(--goldline);
          min-width: 200px; }
thead .golden { background: var(--gold); }
.src .lab, .src .sub, .src .badge { display: block; }
.src .sub { font-weight: 400; font-family: ui-monospace, Menlo, monospace; font-size: 12px; }
.src .badge { font-weight: 400; font-size: 11px; color: var(--mute); }
.src.pick .lab::after { content: " ★"; color: var(--goldline); }
.src.found { opacity: .85; } .src.found .badge { font-style: italic; }
td.same { background: var(--same); color: var(--sameink); }
td.diff { background: var(--diff); color: var(--diffink); }
td.self { background: var(--self); } .selfmark { color: var(--mute); font-size: 12px; }
td.empty { color: var(--mute); }
td.meta, .golden.meta { font-size: 12px; color: var(--mute); }
.from { display: block; font-size: 11px; color: var(--mute); margin-top: 3px; font-family: ui-monospace, Menlo, monospace; }
.count { display: inline-block; min-width: 18px; padding: 0 5px; border-radius: 9px; background: var(--line);
         font-size: 11px; text-align: center; margin-right: 3px; }
.more { color: var(--mute); font-size: 12px; }
.sup { font-size: 11px; color: var(--mute); }
.ids a, td a, thead a { color: inherit; } .ids s a { color: var(--mute); }
.notes { margin: 0; padding-left: 20px; } .notes.done { color: var(--mute); } .notes li { margin: 3px 0; }
.summary { margin-bottom: 26px; }
table.sum th, table.sum td { min-width: 0; padding: 6px 10px; }
table.sum .num, table.sum td.n, table.sum td.z { text-align: right; font-variant-numeric: tabular-nums; }
table.sum td.st { font-size: 12px; color: var(--mute); }
table.sum td.st.confirmed { color: var(--sameink); font-weight: 600; }
table.sum td.n { color: var(--diffink); font-weight: 600; }
table.sum .ids-s { font-size: 12px; color: var(--mute); font-family: ui-monospace, Menlo, monospace; max-width: none; }
table.sum .name { position: sticky; left: 0; background: var(--bg); }
footer { margin-top: 36px; color: var(--mute); font-size: 12px; }
"""

JS = """
const bs=[...document.querySelectorAll('nav button')], ss=[...document.querySelectorAll('.author')];
function show(i){ bs.forEach((b,j)=>b.setAttribute('aria-pressed', i===j)); ss.forEach((s,j)=>s.classList.toggle('on', i===j)); }
bs.forEach((b,i)=>b.onclick=()=>show(i));
const w=document.getElementById('who'); if(w){ w.onchange=()=>show(+w.value); }
document.querySelectorAll('a[data-i]').forEach(a=>a.onclick=e=>{ e.preventDefault(); const i=+a.dataset.i;
  if(w) w.value=i; show(i); w && w.scrollIntoView({behavior:'smooth'}); });
show(0);
"""


KINDS = [("identity", "other identity", ("another identity",)),
         ("link", "our link", ("we link", "not in our crosswalk", "tie")),
         ("source", "source error", ("Source error", "is a redirect", "not found at the source", "Work date")),
         ("name", "name", ("Name differs",)),
         ("reference", "reference", ("Reference:",))]


def kind(note):
    for k, _, keys in KINDS:
        if any(x in note for x in keys):
            return k
    return "other"


def summarise(author, g, notes, n_records):
    counts = {}
    for n in notes:
        counts[kind(n)] = counts.get(kind(n), 0) + 1
    return {"name": (g["name"] or {}).get("value") or author["name"], "works": len(author["titles"]),
            "records": n_records, "counts": counts,
            "ids": {s: [i.split(":", 1)[1] for i in g["ids"].get(s, [])] for s in ("lc", "wikidata", "openlibrary", "viaf")}}


def summary_table(summary):
    head = "".join(f"<th>{esc(l)}</th>" for _, l, _ in KINDS[:4])
    short = {"lc": "LC", "wikidata": "WD", "openlibrary": "OL", "viaf": "VIAF"}
    rows = []
    for i, x in enumerate(summary):
        cells = "".join(f'<td class="{"n" if x["counts"].get(k) else "z"}">{x["counts"].get(k, "")}</td>'
                        for k, _, _ in KINDS[:4])
        ids = " · ".join(f'{short[s]} {esc(", ".join(v))}' for s, v in x["ids"].items() if v)
        st = x.get("status") or ""
        rows.append(f'<tr><td class="name"><a href="#" data-i="{i}">{esc(x["name"])}</a></td>'
                    f'<td class="st {esc(st)}">{esc(st)}</td><td class="num">{x["works"]}</td><td class="num">{x["records"]}</td>{cells}'
                    f'<td class="ids-s">{ids}</td></tr>')
    total = {k: sum(x["counts"].get(k, 0) for x in summary) for k, _, _ in KINDS[:4]}
    clean = sum(1 for x in summary if not any(x["counts"].get(k) for k in ("link", "source", "name")))
    conf = sum(1 for x in summary if x.get("status") == "confirmed")
    return (f'<section class="summary"><h2>{len(summary)} authors</h2>'
            f'<p class="desc">{clean} with no link, source or name findings; {conf} confirmed as reference records. Findings: '
            + ", ".join(f"{total[k]} {l}" for k, l, _ in KINDS[:4]) + ". Click a name for its matrix.</p>"
            f'<div class="wrap"><table class="sum"><thead><tr><th class="name">Author</th><th>Reference</th><th>Works</th><th>Records</th>'
            f'{head}<th>Main IDs: Library of Congress, Wikidata, Open Library, VIAF</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div></section>')


def page(sections, names, summary=None, title="Author cross-reference"):
    if len(names) > 12:
        nav = ('<label class="pick">Author <select id="who">' +
               "".join(f'<option value="{i}">{esc(n)}</option>' for i, n in enumerate(names)) + "</select></label>")
    else:
        nav = "".join(f"<button>{esc(n)}</button>" for n in names) if len(names) > 1 else ""
    legend = ("<div class='legend'><span style='--c:var(--gold)'>golden record</span>"
              "<span style='--c:var(--same)'>agrees with golden</span>"
              "<span style='--c:var(--diff)'>disagrees</span>"
              "<span style='--c:var(--self)'>the record's own ID</span>"
              "<span class='plain'>★ record used for the golden record</span>"
              "<span class='plain'>small numbers: how many records point to an ID</span></div>")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title><meta name="claude:search" content="A cross-reference matrix for book authors: one column per source record (Open Library, Wikidata, Library of Congress, VIAF) and one row per attribute, with a derived golden record first. Cells are coloured by whether each source agrees with the golden value, and a list below names the disagreements. Like a master data crosswalk or authority reconciliation table."><style>{CSS}</style></head>
<body><header><h1>{esc(title)}</h1>
<p>One author at a time: each column is one source's record, as stored in the booklist API vault; each row
is an attribute. The golden record is derived from the records the identifier vote picks, by fixed rules per
attribute; its source is shown under each value.</p></header>
{summary_table(summary) if summary and len(summary) > 12 else ''}
<nav>{nav}</nav>{legend}{''.join(sections)}
<footer>Built {esc(now())} by pipelines/author_xref.py.</footer>
<script>{JS}</script></body></html>"""


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--author", action="append", default=[], help="author name as in core.authors (repeatable)")
    ap.add_argument("--min-works", type=int, help="also take every author with at least this many of our works")
    ap.add_argument("--out", required=True, help="folder for index.html")
    ap.add_argument("--max-age-days", type=int, help="override the freshness rule; 0 fetches everything again")
    ap.add_argument("--reference", metavar="SET",
                    help="keep each author's golden record in ops.reference under this set name: as proposed, "
                         "or, where one is already confirmed, compare with it")
    ap.add_argument("--title", default="Author cross-reference", help="page title")
    ap.add_argument("--no-hop", action="store_true", help="don't fetch records that only the sources link to")
    args = ap.parse_args()
    R.DB["host"] = R.data_api_host()
    todo = list(args.author)
    if args.min_works:
        todo += [x for x in q("SELECT RAW a.name FROM booklist.core.works AS w JOIN booklist.core.authors AS a "
                              "ON KEYS w.author_id GROUP BY a.name HAVING COUNT(*) >= $n "
                              "ORDER BY COUNT(*) DESC, a.name", {"n": args.min_works}) if x not in todo]
    if not todo:
        ap.error("give --author or --min-works")
    fetcher, sections, names, summary = Fetcher(), [], [], []
    for name in todo:
        stats = {"cached": 0, "fetched": 0, "new": 0, "changed": 0, "failed": 0}
        author = find_author(name)
        hub = f"author:{author['id']}"
        represented = {i for i in (V.ident(l["source"], l["source_id"]) for l in author["links"]) if i}
        todo = [i for i in represented if i.split(":")[0] in V.FETCHABLE]
        records = load_records(todo, fetcher, args.max_age_days, stats)
        parsed = {i: parse_record(i, r) for i, r in records.items()}
        if not args.no_hop:
            more = {l["to"] for p in parsed.values() for l in p["same_as"]
                    if l["to"].split(":")[0] in V.FETCHABLE and l["to"] not in records}
            extra = load_records(sorted(more), fetcher, args.max_age_days, stats)
            records.update(extra)
            parsed.update({i: parse_record(i, r) for i, r in extra.items()})
        save_links(hub, author, records, parsed)
        cols, vote, g = build(author, records, parsed, represented)
        found = findings(author, cols, vote, g, represented)
        status = None
        if args.reference:
            found += reference(args.reference, author, g)
            status = (q("SELECT RAW d.status FROM booklist.ops.reference AS d USE KEYS $k",
                        {"k": [f"{args.reference}:{author['id']}"]}) or [None])[0]
        decisions = {d["key"]: d for d in q(
            "SELECT META(d).id AS `key`, d.kind, d.reason, d.decided_at FROM booklist.ops.decisions AS d "
            "USE KEYS $k WHERE d.status = 'accepted'", {"k": [f["key"] for f in found]})} if found else {}
        open_, resolved = decided(found, decisions)
        notes = [f["text"] for f in open_]
        q(f"UPSERT INTO {VAULT}.golden (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
          {"docs": [{"k": hub, "v": {"type": "golden", "hub": hub, "author_id": author["id"], **g,
                                     "findings": open_, "resolved": resolved, "built_at": now()}}]})
        sections.append(render_author(author, cols, vote, g, notes, resolved))
        summary.append({**summarise(author, g, notes, len(records)), "status": status})
        names.append((g["name"] or {}).get("value") or author["name"])
        print(f"{name}: {len(records)} records ({stats}); {len(notes)} findings", file=sys.stderr)
        for n in notes:
            print(f"  - {n}", file=sys.stderr)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(page(sections, names, summary, args.title))
    print(out / "index.html")


if __name__ == "__main__":
    main()
