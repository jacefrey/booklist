"""Award upstream rules: corrections and additions for Wikidata and Open Library from the award work.

Pure functions: no database or network access. pipelines/award_upstream.py loads and queues
(ops.upstream, see upstream_queue.py). Nothing is sent.

Only our stage records that an award's own source or its press stand behind ("backed": a source of
rank official or press) are used to correct anyone. A cycle is "covered" for the stages its backed
sources read (a source's `stages`, else every stage), so a Wikidata statement is called wrong only
where those sources would have listed it.

Wikidata (statements on a category item: P166 award received, P1411 nominated for, with P585 point
in time and, on a person, P1686 for work), from award_reconcile.py's findings and evidence:
  award_fix       a statement that disagrees with a backed record: the wrong stage (a win where the
                  source lists a nomination), the wrong year, or a listing in a covered cycle where
                  the source has no such book (removed, or moved where the registry names the prize
                  it belongs to: `wikidata_misfiled`). A win where we have a nomination of the same
                  book in a cycle the source doesn't cover is left for review.
  award_add       a backed record with no Wikidata statement: added on the work's item (P166 for a
                  win, P1411 for a shortlist or longlist), with the year and the source's page as
                  reference. A work with no Wikidata item is counted, not proposed (work_upstream
                  proposes items).
  award_add_work  a statement on a person with no P1686 (for work): add our work's item.
Each carries QuickStatements lines (data.quickstatements); a statement is removed by its ID.
A fix that replaces a statement keeps what other editors put on it (keep_citations, given the
statement as Wikidata holds it now): its other qualifiers go on the new statement (not on a move to
another prize, where they describe the old one: those are listed instead) and each of its
references is added back, one QuickStatements line per reference, beside our own. Where the item has
another statement for the same prize, QuickStatements would add to that one instead of making a
new one, so the fix is an edit by hand (data.by_hand) and carries no QuickStatements lines. The references
are listed in the proposal (data.carried) for review, since one may support the wrong fact.

Open Library, from the works the award work established (wanted_works.py):
  add_work        an established work Open Library doesn't have
  merge_works     a book Open Library holds as several work records (the candidates that fit
                  title, author and year equally): merge into the one with the most editions
  first_publish_date  Open Library's first publication year is impossible for the listing: after
                  the cycle, or (for a category with `new_books: N` in the registry) more than N
                  years before it, where our year (from Wikidata or a decision) fits.
"""
import re

LADDER = {"longlist": 1, "shortlist": 2, "winner": 3}
BACKED = ("official", "press")
PROP = {"winner": "P166", "nominated": "P1411"}


def norm(t):
    t = re.sub(r"['\u2018\u2019`]", "", (t or "").lower())
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", t)).strip()


def statement_id(st):
    """A statement's ID as the query gives it (Q1-abc...) in Wikidata's own form (Q1$abc...)."""
    return re.sub(r"^(Q\d+)-", r"\1$", st)


def when(year):
    return f"+{year}-00-00T00:00:00Z/9"


def backing(rec):
    """The backed source entries of a stage record, best first."""
    out = [e for src in (rec.get("sources") or {}).values() if isinstance(src, list)
           for e in src if isinstance(e, dict) and e.get("rank") in BACKED]
    return sorted(out, key=lambda e: BACKED.index(e["rank"]))


def kind_of(stage):
    return "winner" if stage == "winner" else "nominated"


def statement(item, kind, cat_qid, cycle, url, for_work=None):
    """A QuickStatements line adding one award statement, with its year and reference."""
    q = f"{item}|{PROP[kind]}|{cat_qid}|P585|{when(cycle)}"
    if for_work and for_work != item:
        q += f"|P1686|{for_work}"
    return q + (f'|S854|"{url}"' if url else "")


def qs_value(snak):
    """A snak's value in QuickStatements form, or None where QuickStatements can't write it."""
    if snak.get("snaktype") in ("somevalue", "novalue"):
        return snak["snaktype"]
    dv = snak.get("datavalue") or {}
    v, t = dv.get("value"), dv.get("type")
    if t == "wikibase-entityid":
        return v.get("id")
    if t == "string":
        return '"' + v.replace('"', '\\"') + '"'
    if t == "time":
        return f"{v['time']}/{v['precision']}"
    if t == "monolingualtext":
        return f'{v["language"]}:"{v["text"]}"'
    if t == "quantity":
        return v["amount"] + ("" if v.get("unit", "1") == "1" else "U" + v["unit"].rsplit("/Q", 1)[-1])
    return None


def snaks_qs(snaks, order, prefix, skip=()):
    """'|P…|value' pairs for the snaks, in their order; (text, [properties not writable])."""
    out, lost = "", []
    for p in order or list(snaks):
        if p in skip:
            continue
        for sn in snaks.get(p, []):
            v = qs_value(sn)
            if v is None:
                lost.append(p)
            else:
                out += f"|{'S' + p[1:] if prefix == 'S' else p}|{v}"
    return out, lost


def describe_ref(ref):
    parts = []
    for p in ref.get("snaks-order") or list(ref.get("snaks") or {}):
        for sn in ref["snaks"].get(p, []):
            parts.append(f"{p} {qs_value(sn)}")
    return "; ".join(parts)


def keep_citations(prop, claim, clash=None):
    """Rewrite an award_fix that replaces a statement so the new statement keeps the old one's other
    qualifiers and references. claim: the statement as Wikidata holds it now, or None if it is gone
    (then the fix is held: someone has already changed it). Returns the proposal, or None."""
    d = prop["v"]["data"]
    qs = d.get("quickstatements") or []
    if claim is None:
        return None
    if len(qs) < 2:  # a plain removal: nothing to carry
        d["carried"] = {"references": [describe_ref(r) for r in claim.get("references") or []], "rank": claim.get("rank")}
        return prop
    new = qs[1]
    base, _, ours = new.partition("|S854|")
    if clash:  # QuickStatements would add to that statement, not make a new one: edit by hand
        item, pid = base.split("|")[0], base.split("|")[1]
        year = next((x for x in base.split("|") if x.startswith("+")), "")[1:5]
        d["quickstatements"] = []
        d["by_hand"] = (f"On https://www.wikidata.org/wiki/{item}#{pid}, edit statement {d['statement']} in "
                        f"place: set it to {base.split('|')[2]}, point in time (P585) {year}"
                        + (f", reference URL (P854) {ours.strip(chr(34))}" if ours else "") +
                        ". QuickStatements can't be used: the item has another statement for the same prize ("
                        + ", ".join(clash) + ").")
        d["carried"] = {"references": [describe_ref(r) for r in claim.get("references") or []],
                        "rank": claim.get("rank")}
        prop["v"]["text"] += " By hand: " + d["by_hand"]
        return prop
    quals, lost = snaks_qs(claim.get("qualifiers") or {}, claim.get("qualifiers-order"), "",
                           skip=("P585", "P1686"))
    dropped = None
    if qs_value(claim.get("mainsnak") or {}) != base.split("|")[2] and quals:
        dropped, quals = quals.strip("|"), ""  # a move to another prize: its qualifiers describe the old one
    lines = [f"-STATEMENT|{d['statement']}", base + quals + (f"|S854|{ours}" if ours else "")]
    refs = []
    for r in claim.get("references") or []:
        text, rl = snaks_qs(r.get("snaks") or {}, r.get("snaks-order"), "S")
        lost += rl
        if ours and text == f"|S854|{ours}":
            continue  # the same citation as ours
        if text:
            lines.append(base + quals + text)
            refs.append(describe_ref(r))
    d["quickstatements"] = lines
    d["carried"] = {"qualifiers": quals.strip("|") or None, "references": refs, "rank": claim.get("rank"),
                    "dropped_qualifiers": dropped, "not_writable": sorted(set(lost)) or None}
    extra = []
    if refs:
        extra.append(f"Keeps its {len(refs)} reference{'s' if len(refs) > 1 else ''}: " + " | ".join(refs) + ".")
    if quals:
        extra.append(f"Keeps its qualifiers {quals.strip('|')}.")
    if dropped:
        extra.append(f"Leaves out its qualifiers {dropped}, which describe the old prize.")
    if claim.get("rank") != "normal":
        extra.append(f"The old statement's rank was {claim.get('rank')}; QuickStatements sets normal.")
    if lost:
        extra.append(f"Can't carry {', '.join(sorted(set(lost)))} with QuickStatements: copy by hand.")
    if extra:
        prop["v"]["text"] = prop["v"]["text"] + " " + " ".join(extra)
    return prop


def wikidata(cat, records, findings, qids, covered, held_stages, misfiled=None):
    """cat: {id, qid, name, award}; records: backed and other stage records of the category
    ({k, work_id, cycle, stage, sources}); findings: award_reconcile findings (source wikidata);
    qids: {work_id: QID}; covered: {cycle: {stage}} read by backed sources; held_stages(cycle):
    the stages the category held that cycle. Returns proposals [{k, v}], held [text], counts."""
    props, held, counts = [], [], {"no_item": 0}
    misfiled = misfiled or {}
    by_key = {r["k"]: r for r in records}
    by_work = {}
    for r in records:
        if backing(r):
            by_work.setdefault(r["work_id"], []).append(r)
    done = set()  # (work_id, cycle) a fix already covers

    def propose(pkind, subject, text, **data):
        props.append({"k": f"wikidata:{pkind}:{subject}", "v": {
            "source": "wikidata", "kind": pkind, "subject": subject, "text": text,
            "data": {**data, "category": cat["id"], "category_item": cat["qid"]}}})

    def ref(rec):
        b = backing(rec)
        return (b[0].get("url"), b[0].get("rank")) if b else (None, None)

    def covers(cycle, kind):
        got = covered.get(str(cycle), set())
        return "winner" in got if kind == "winner" else set(held_stages(str(cycle))) <= got

    for f in findings:
        wd, v = f.get("wikidata") or {}, f["verdict"]
        if v == "unconfirmed" or not wd.get("statement"):
            continue  # our winners with no Wikidata win: added below, from the records
        sid, item, work_item = statement_id(wd["statement"]), wd["item"], wd.get("work_item")
        label, year, their = wd.get("label"), wd.get("year"), wd.get("kind")
        mine = [by_key[o["key"]] for o in f.get("ours") or [] if o.get("key") in by_key]
        mine = [r for r in mine if backing(r)]
        if v == "missing" and not year:  # a statement with no year: compare with every backed record
            mine = by_work.get(f["work_id"], [])
        title = f'"{label}"'
        if v in ("other_stage", "other_cycle") or (v == "missing" and not year):
            cycles = sorted({r["cycle"] for r in mine})
            if len(cycles) != 1:
                held.append(f"{cat['name']}: Wikidata {item} {title} {their} {year or '(no year)'}: "
                            f"{'no backed record of ours' if not cycles else 'several cycles of ours: ' + ', '.join(cycles)}")
                continue
            rec = max(mine, key=lambda r: LADDER[r["stage"]])
            c, st = rec["cycle"], rec["stage"]
            url, rank = ref(rec)
            ours_kind = kind_of(st)
            if v == "other_stage" and ours_kind == "winner" and their == "nominated":
                continue  # a winner's nomination is right; its missing win is added below
            done.add((f["work_id"], c))
            what = (f"says {title} {'won' if their == 'winner' else 'was nominated for'} the {cat['name']}"
                    f"{' in ' + year if year else ' (no year)'}")
            should = f"the {cat['name']} {'won' if ours_kind == 'winner' else st} in {c}"
            propose("award_fix", sid, f"Wikidata {item} {what}; {rank} source lists {title} as {should} "
                    f"({url}). Replace the statement: {PROP[ours_kind]} {cat['qid']}, P585 {c}.",
                    item=item, statement=sid, work_item=work_item, label=label, was={"kind": their, "year": year},
                    should={"kind": ours_kind, "stage": st, "year": c}, evidence=[url],
                    quickstatements=[f"-STATEMENT|{sid}", statement(item, ours_kind, cat["qid"], c, url, work_item)])
        elif v == "missing":
            if not covers(year, their):
                held.append(f"{cat['name']}: Wikidata {item} {title} {their} {year}: outside what the backed "
                            "sources cover")
                continue
            same = [r for r in records if r["cycle"] == str(year) and backing(r) and any(
                norm(label) and norm(label) in norm(e.get("title")) for e in backing(r))]
            if same:
                held.append(f"{cat['name']}: Wikidata {item} {title} {their} {year}: the source lists it within "
                            f"\"{backing(same[0])[0].get('title')}\"")
                continue
            mv = misfiled.get(str(year))
            url = (cat.get("urls") or {}).get(str(year))
            if mv:
                text = (f"Wikidata {item} says {title} {'won' if their == 'winner' else 'was nominated for'} the "
                        f"{cat['name']} in {year}; the prize's own record for {year} has no such book: it belongs to "
                        f"the {mv['name']} ({mv['item']}, {mv['year']}). Move the statement there.")
                qs = [f"-STATEMENT|{sid}", statement(item, their, mv["item"], mv["year"], mv.get("url"), work_item)]
            else:
                text = (f"Wikidata {item} says {title} {'won' if their == 'winner' else 'was nominated for'} the "
                        f"{cat['name']} in {year}; the prize's own record for {year} has no such book. "
                        "Remove the statement.")
                qs = [f"-STATEMENT|{sid}"]
            done.add((f["work_id"], str(year)))
            propose("award_fix", sid, text, item=item, statement=sid, work_item=work_item, label=label,
                    was={"kind": their, "year": year}, should=({"item": mv["item"], "year": mv["year"]} if mv else None),
                    evidence=[u for u in [url] if u], quickstatements=qs)

    for r in records:
        b = backing(r)
        if not b or (r["work_id"], r["cycle"]) in done:
            continue
        kind = kind_of(r["stage"])
        ev = (r.get("sources") or {}).get("wikidata") or []
        q = qids.get(r["work_id"])
        for e in ev:  # a statement on the author with no work: name the work
            if e.get("matched_by") == "author and cycle" and q:
                sid = statement_id(e["statement"])
                propose("award_add_work", sid, f"Wikidata {e['item']} ({e.get('label')}) has the {cat['name']} "
                        f"{r['cycle']} ({'won' if e['kind'] == 'winner' else 'nominated'}) with no work: the "
                        f"{b[0].get('rank')} source names \"{b[0].get('title')}\" ({b[0].get('url')}). Add P1686 {q}.",
                        item=e["item"], statement=sid, work_item=q, cycle=r["cycle"], evidence=[b[0].get("url")],
                        quickstatements=[f"{e['item']}|{PROP[e['kind']]}|{cat['qid']}|P585|{when(r['cycle'])}"
                                         f"|P1686|{q}"])
        if any(e.get("kind") == kind or kind == "nominated" for e in ev):
            continue
        if not q:
            counts["no_item"] += 1
            continue
        url, rank = b[0].get("url"), b[0].get("rank")
        propose("award_add", f"{q}:{cat['id'].split(':', 1)[1]}:{r['cycle']}",
                f"Wikidata {q} (\"{b[0].get('title')}\") has no {cat['name']} {r['cycle']} statement; the {rank} "
                f"source lists it as {'the winner' if kind == 'winner' else r['stage']} ({url}). Add "
                f"{PROP[kind]} {cat['qid']}, P585 {r['cycle']}.", item=q, statement_kind=kind, stage=r["stage"],
                cycle=r["cycle"], work_id=r["work_id"], evidence=[url],
                quickstatements=[statement(q, kind, cat["qid"], r["cycle"], url)])
    return props, held, counts


def ol_add_work(e, work, author):
    """An established work with no Open Library record."""
    claims = e.get("claims") or []
    pubs = sorted({c["publisher"] for c in claims if c.get("publisher")})
    urls = sorted({c["url"] for c in claims if c.get("url")})
    top = {}
    for c in claims:
        if c.get("award_name"):
            k = (c["award_name"], c["cycle"])
            top[k] = max(top.get(k, c["stage"]), c["stage"], key=lambda st: LADDER.get(st, 0))
    listing = "; ".join(f"the {a} {cy} ({st})" for (a, cy), st in sorted(top.items()))
    return {"k": f"openlibrary:add_work:{work['work_id']}", "v": {
        "source": "openlibrary", "kind": "add_work", "subject": f"booklist:{work['work_id']}",
        "text": (f"Open Library has no record of \"{work['title']}\" by {work['author']}"
                 f"{' (' + ', '.join(pubs) + ')' if pubs else ''}, listed for {listing or 'an award'}. Add the work"
                 f"{' and its author' if not author.get('ol') else ' under ' + author['ol']}."),
        "data": {"work_id": work["work_id"], "title": work["title"], "author": work["author"],
                 "author_ol": author.get("ol"), "publishers": pubs, "evidence": urls}}}


def ol_merges(e, by_ol):
    """Duplicate Open Library works of one book, from a strong candidate: [{k, v}] or a held note."""
    c = e.get("candidate") or {}
    best = c.get("best") or {}
    if c.get("verdict") != "strong" or not c.get("duplicates"):
        return [], None
    dups = [a for a in c.get("alternatives") or [] if a.get("author_match") and a.get("title_match") == "same"
            and a.get("year_fits")]
    if not dups:
        return [], None
    keep = best["work"].split(":", 1)[1]
    others = [a["work"].split(":", 1)[1] for a in dups]
    ours = [o for o in others if o in by_ol]
    if ours:
        return [], f"{e['title']}: Open Library duplicates {', '.join(ours)} are works of ours too: merge ours first"
    eds = ", ".join(f"{a['work'].split(':', 1)[1]} ({a.get('edition_count', 0)} editions)" for a in dups)
    return [{"k": f"openlibrary:merge_works:{keep}", "v": {
        "source": "openlibrary", "kind": "merge_works", "subject": f"openlibrary:{keep}",
        "text": (f"Open Library holds \"{e['title']}\" by {e.get('author')} as {len(dups) + 1} work records: "
                 f"{keep} ({best.get('edition_count', 0)} editions), {eds}. Merge them into {keep}."),
        "data": {"work": keep, "duplicates": others, "title": e["title"], "author": e.get("author")}}}], None


def ol_year(work, first_cycle, new_books, cat_name):
    """A first-publication-year fix for one work of a backed record, or (None, held note)."""
    oly, ours, src = work.get("ol_year"), work.get("year"), work.get("year_source")
    ol = work.get("ol")
    if not ol or not oly or not str(first_cycle).isdigit():
        return None, None
    c = int(first_cycle)
    late = oly > c + 1
    early = new_books is not None and oly < c - new_books
    if not (late or early):
        return None, None
    fits = ours and ours != oly and src in ("wikidata", "decision") and c - (new_books or 0) <= ours <= c + 1
    why = (f"after its {cat_name} listing in {c}" if late else
           f"more than {new_books} years before its {cat_name} listing in {c}, which is for new books")
    if not fits:
        return None, f"{work['title']} ({ol}): Open Library's first publication year {oly} is {why}; no year of ours to propose"
    return {"k": f"openlibrary:first_publish_date:{ol}", "v": {
        "source": "openlibrary", "kind": "first_publish_date", "subject": f"openlibrary:{ol}",
        "text": (f"Open Library gives \"{work['title']}\" ({work['author']}, {ol}) the first publication year {oly}, "
                 f"{why}. It was first published in {ours} ({src}). Correct the edition dated {oly} (Open Library "
                 f"takes the work's year from its earliest-dated edition) and set the work's first publish date "
                 f"to {ours}."),
        "data": {"work": ol, "work_id": work["work_id"], "current": oly, "proposed": ours, "year_source": src}}}, None
