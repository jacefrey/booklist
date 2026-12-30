# The names of a work, from its editions' names (no database, no network).
#
# Each edition counts once (bv.edition_names has already reconciled the
# records that describe it). Editions are grouped into names by language,
# script and match key; each name keeps:
#   title_proper, subtitle (the subtitle most of its editions carry, if it is
#   part of the title), subtitles_seen, language, script, romanised forms,
#   role, editions, years (first and last), translators, sources (editions,
#   and whether a library record or only retail records stand behind them;
#   Wikidata and our lists where they give the same name), sort title,
#   match key, and flags (a generic title; a key another of the author's
#   works shares).
#
# Roles, by the work's original language (Wikidata's P407 through the work
# satellites; else the language its translated editions name as the
# original; else the language of its earliest edition):
#   original            the original language's name with the most editions
#   original_variant    another name in the original language (a former or
#                       market title)
#   english             for a work not written in English: the English name
#                       with the most editions
#   english_variant     another English name (a UK or US title, a retitled
#                       translation)
#   translation         the name in another language with the most editions
#                       there
#   translation_variant another name in that language (a second translation)
#   source_only         a name only Wikidata or our lists give (no edition
#                       carries it): kept as evidence, never preferred
# An edition in another language that keeps the work's own title (the
# French "Goodbye, Columbus") counts toward that name, as used in its
# language. An edition known only by a romanised title joins the name in
# its own script when one has that romanised form.
import re
from datetime import datetime, timezone

from f.booklist import edition_names as N

RULE, VERSION = "work_names", 3
GENERIC = re.compile(r"^(the )?(selected|collected|complete|new( and selected)?|early|late|last|best|great|"
                     r"other|short|uncollected)?\s*(stories|short stories|tales|novels|novellas|works|fiction|"
                     r"writings|poems|essays|plays|selections|stories and novellas|novels and stories)"
                     r"(\s+\d{4}\s*\d{4})?$")


def generic(title):
    t = re.sub(r"[^\w\s]+", " ", N.fold(title or "")).strip()
    return bool(GENERIC.match(re.sub(r"\s+", " ", t)))


def group_key(e):
    sc = "Latn" if e["script"] in ("Latn", None) else e["script"]
    return (e["language"] or "und", sc, e["match_key"])


def original_language(work, eds):
    """(language, why)."""
    if work.get("original_language"):
        return work["original_language"], "Wikidata's language of work (P407)"
    froms = sorted({e["translation_of"] for e in eds if e.get("translation_of")})
    if len(froms) == 1:
        return froms[0], "the language its translated editions name as the original"
    dated = sorted((e for e in eds if e.get("year") and e.get("language")), key=lambda e: (e["year"], e["edition_id"]))
    if dated:
        return dated[0]["language"], f"the language of its earliest edition ({dated[0]['year']})"
    return None, "no evidence"


def names(work, eds, witnesses, author_keys):
    """work: {id, title (our lists'), original_language}; eds: edition name records with year added;
    witnesses: [{source, title, language, evidence}] (Wikidata label and title, our list title);
    author_keys: {match_key: [work ids]} over the author's works. Returns (names, original language, why)."""
    lang0, why = original_language(work, eds)
    work_key = N.match_key(N.split_subtitle(work.get("title") or "")[0], lang0 or "en")
    this_year = datetime.now(timezone.utc).year
    eds = [{**e, "year": e["year"] if e.get("year") and e["year"] <= this_year else None} for e in eds]
    # an edition with no known language whose title is the work's own: counted with the original,
    # the language assumed
    for i, e in enumerate(eds):
        if not e.get("language") and lang0 and e["match_key"] == work_key:
            eds[i] = {**e, "language": lang0, "language_assumed": True}
    groups = {}
    for e in eds:
        k = group_key(e)
        if e.get("work_title_kept"):
            k = (lang0 or "und", "Latn", e["match_key"])  # the work's own title, used in another language
        elif e.get("romanized_only"):
            # an edition known only by a romanised title: join the name in its own script with that form
            home = next((gk for gk, g in groups.items() if gk[0] == e["language"] and gk[1] != "Latn"
                         and any(x.get("romanized") and N.match_key(x["romanized"]["title"], e["language"]) ==
                                 e["match_key"] for x in g)), None)
            k = home or k
        groups.setdefault(k, []).append(e)
    # a romanised-only group seen before its native group: merge late
    for k in [k for k in groups if k[1] == "Latn" and all(x.get("romanized_only") for x in groups[k])]:
        home = next((gk for gk, g in groups.items() if gk != k and gk[0] == k[0] and gk[1] != "Latn"
                     and any(x.get("romanized") and N.match_key(x["romanized"]["title"], k[0]) == k[2] for x in g)),
                    None)
        if home:
            groups[home] += groups.pop(k)

    # a name that is another name of the same language plus more words ("Goodbye, Columbus and Five Short
    # Stories") is that name with a subtitle
    for k in sorted(groups, key=lambda k: len(k[2] or "")):
        if k not in groups or not k[2] or len(k[2]) < 4:
            continue
        head = N.best_form([{"id": e["edition_id"], "src": "edition", "title_proper": e["title_proper"],
                             "cleaned": []} for e in groups[k]], lang=k[0])["title_proper"]
        for kl in [x for x in list(groups) if x != k and x[:2] == k[:2] and x[2] and x[2].startswith(k[2])]:
            merged = N.absorb({k[2]: [{"id": e["edition_id"], "src": "edition", "title_proper": head,
                                       "cleaned": [], "e": e} for e in groups[k]],
                               kl[2]: [{"id": e["edition_id"], "src": "edition", "title_proper": e["title_proper"],
                                        "subtitle": e.get("subtitle"), "cleaned": [], "e": e} for e in groups[kl]]},
                              k[0])
            moved = [p for p in merged.get(k[2], []) if p["e"] in groups[kl]]
            for p in moved:
                e = p["e"]
                kind = N.subtitle_kind(p["subtitle"])
                groups[k].append({**e, "title_proper": head, "subtitle": p["subtitle"], "subtitle_kind": kind,
                                  "match_key": k[2]})
                groups[kl].remove(e)
            if not groups[kl]:
                del groups[kl]
    out = []
    for (lang, sc, key), g in groups.items():
        recs = [{"id": e["edition_id"], "src": "lccat" if str(e.get("chosen_from", "")).startswith("lccat") else "edition",
                 "title_proper": e["title_proper"], "subtitle": e.get("subtitle"), "cleaned": []}
                for e in g if not e.get("romanized_only") or len(g) == sum(1 for x in g if x.get("romanized_only"))]
        # the form from the name's own-language editions when it has any (not a translation keeping the title)
        own_recs = [r for r, e in zip(recs, [e for e in g if not e.get("romanized_only") or
                                            len(g) == sum(1 for x in g if x.get("romanized_only"))])
                    if e.get("language") in (lang, None)]
        top = N.best_form(own_recs or recs, lang=lang if lang != "und" else None)
        # subtitle: the one most editions of this name carry, if part of the title
        subs = {}
        for e in g:
            if e.get("subtitle") and e.get("language") in (lang, None):  # its own language's subtitles
                sk = (N.match_key(e["subtitle"], lang), e.get("subtitle_kind"))
                subs.setdefault(sk, []).append(e)
        seen = [{"subtitle": N.best_form([{"id": e["edition_id"], "src": "edition", "subtitle": e["subtitle"],
                                            "cleaned": []} for e in es], "subtitle", lang)["subtitle"],
                 "kind": sk[1], "editions": len(es),
                 "first_year": min((e["year"] for e in es if e.get("year")), default=None)}
                for sk, es in sorted(subs.items(), key=lambda kv: -len(kv[1]))]
        own = sum(1 for e in g if e.get("language") in (lang, None))
        lib_subs = {N.match_key(e["subtitle"], lang) for e in g if e.get("subtitle")
                    and str(e.get("chosen_from", "")).startswith("lccat")}
        # part of the name: on more than half its editions, or on half when library records give it
        sub = next((s["subtitle"] for s in seen if s["kind"] == "title" and s["editions"] >= 2 and
                    (s["editions"] * 2 > own or (s["editions"] * 2 == own and N.match_key(s["subtitle"], lang) in lib_subs))),
                   None)
        years = sorted(e["year"] for e in g if e.get("year"))
        roms = {}
        for e in g:
            r = e.get("romanized")
            if r:
                roms.setdefault(r["title"], set()).update(r.get("sources") or [])
            elif e.get("romanized_only"):
                roms.setdefault(e["title_proper"], set()).add(e["edition_id"])
        lib = sum(1 for e in g if str(e.get("chosen_from", "")).startswith("lccat"))
        out.append({
            "language": None if lang == "und" else lang, "script": None if sc == "Latn" and not g[0]["script"] else sc,
            "title_proper": top["title_proper"], "subtitle": sub,
            "full_title": top["title_proper"] + (f": {sub}" if sub else ""),
            "sort_title": N.strip_article(top["title_proper"], lang),
            "match_key": key, "subtitles_seen": seen,
            "romanized": [{"title": t, "sources": sorted(s)} for t, s in sorted(roms.items())],
            "editions": len(g), "library_editions": lib,
            "first_year": years[0] if years else None, "last_year": years[-1] if years else None,
            "used_in_languages": sorted({e["language"] for e in g if e.get("language") and e["language"] != lang}),
            "language_assumed": sum(1 for e in g if e.get("language_assumed")),
            "translators": sorted({t for e in g for t in e.get("translators") or []}),
            "translated": any(e.get("translated") for e in g),
            "edition_ids": sorted(e["edition_id"] for e in g),
            "sources": [],
            "flags": [],
        })
    # witnesses: Wikidata's names and our list title, on the name they give, else as a name of their own
    for w in witnesses:
        wl = w.get("language") or lang0 or "en"
        k = N.match_key(N.split_subtitle(w["title"])[0], wl)  # on the title proper
        hit = next((n for n in out if n["match_key"] == k and (n["language"] in (wl, None) or wl in n["used_in_languages"])),
                   None) or next((n for n in out if n["match_key"] == k), None)
        if hit:
            hit["sources"].append({"source": w["source"], "title": w["title"], "evidence": w.get("evidence")})
        else:
            main, sub = N.split_subtitle(w["title"])
            out.append({"language": wl, "script": N.script(w["title"]), "title_proper": main, "subtitle": sub,
                        "full_title": w["title"], "sort_title": N.strip_article(main, wl),
                        "match_key": N.match_key(main, wl), "subtitles_seen": [], "romanized": [], "editions": 0,
                        "library_editions": 0, "first_year": None, "last_year": None, "used_in_languages": [],
                        "translators": [], "translated": False, "edition_ids": [], "language_assumed": 0,
                        "sources": [{"source": w["source"], "title": w["title"], "evidence": w.get("evidence")}],
                        "flags": []})
    # roles: per language, the name with the most editions (then a library record, then the earliest)
    rank = lambda n: (-n["editions"], -n["library_editions"], n["first_year"] or 9999, n["match_key"] or "")  # noqa: E731
    by_lang = {}
    for n in out:
        by_lang.setdefault(n["language"], []).append(n)
    for lang, ns in by_lang.items():
        ns.sort(key=rank)
        for i, n in enumerate(ns):
            if n["editions"] == 0:
                n["role"] = "source_only"
            elif lang == lang0:
                n["role"] = "original" if i == 0 else "original_variant"
            elif lang == "en":
                n["role"] = "english" if i == 0 else "english_variant"
            elif lang is None:
                n["role"] = "unknown_language"
            else:
                n["role"] = "translation" if i == 0 else "translation_variant"
            n["preferred"] = i == 0 and n["editions"] > 0
    for n in out:
        if generic(n["title_proper"]):
            n["flags"].append("generic title")
        others = [w for w in author_keys.get(n["match_key"], []) if w != work["id"]]
        if others:
            n["flags"].append("key shared with another of the author's works")
        if n["match_key"] == work_key and n["role"] not in ("original", "source_only") and n["language"] == lang0:
            n["flags"].append("our lists' title")
    order = {"original": 0, "english": 1, "original_variant": 2, "english_variant": 3, "translation": 4,
             "translation_variant": 5, "unknown_language": 6, "source_only": 7}
    out.sort(key=lambda n: (order[n["role"]], n["language"] or "zz", rank(n)))
    return out, lang0, why
