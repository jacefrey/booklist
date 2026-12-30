# Editions that may hold only part of their work (no database, no network).
#
# A collection shares its title with one of its parts (Goodbye, Columbus:
# the 1959 collection and its title novella), so an edition of the part
# alone is matched to the collection by title. Its length gives it away:
# a printed edition far shorter than the work's other printed editions.
#
# Per work with three or more printed editions that give a page count:
#   pages < 20                 a page count that looks wrong (a data issue,
#                              not a part)
#   pages < half the median    a candidate part edition: the owner confirms
#                              it (an edition_part decision) or rejects it
# Audio and e-book editions are not judged: their "pages" count discs or
# screens, or are missing.
# The candidate names the part whose title matches the edition's, when the
# work's parts are known (Wikidata P527, kept in the golden work record).
import re
import statistics

RULE, VERSION = "part_editions", 1
NOT_PRINT = re.compile(r"audio|\bcd\b|cassette|mp3|e-?book|kindle|digital|electronic", re.I)
MIN_EDITIONS, SHARE, TOO_FEW = 3, 0.5, 20


def pages(v):
    m = re.search(r"\d+", str(v or ""))
    return int(m.group()) if m else None


def value(g, field):
    return ((g.get("values") or {}).get(field) or {}).get("value")


def fold(s):
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def check(work, editions, parts=()):
    """work: {id, title}; editions: golden edition records; parts: [{id, title}] of the work.
    Returns findings: [{edition_id, kind: 'part' | 'pages', pages, median, reason, part}]."""
    printed = [(g, pages(value(g, "pages"))) for g in editions if not NOT_PRINT.search(str(value(g, "format") or ""))]
    counts = [p for _, p in printed if p and p >= TOO_FEW]
    if len(counts) < MIN_EDITIONS:
        return []
    med = statistics.median(counts)
    out = []
    for g, p in printed:
        if not p:
            continue
        eid = g["edition_id"].split(":", 1)[-1]
        base = {"edition_id": eid, "work_id": work["id"], "pages": p, "median": med,
                "title": value(g, "title"), "year": value(g, "year"), "publisher": value(g, "publisher"),
                "language": value(g, "language"), "members": g.get("members") or []}
        if p < TOO_FEW:
            out.append({**base, "kind": "pages", "part": None,
                        "reason": f"{p} pages: not a printed book's length; the page count looks wrong"})
        elif p < SHARE * med:
            part = next((x for x in parts if fold(x.get("title")) and fold(x["title"]) == fold(value(g, "title"))),
                        None)
            out.append({**base, "kind": "part", "part": part,
                        "reason": f"{p} pages against a median of {med:g} for the work's {len(counts)} printed "
                                  f"editions" + (f"; its title is that of the part {part['title']} ({part['id']})"
                                                 if part else "")})
    return out
