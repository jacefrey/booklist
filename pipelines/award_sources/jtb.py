"""Reader for the James Tait Black Prizes' own list of fiction winners (University of Edinburgh):
one page, one line per year, "Author - Title (Publisher) - Year", listed by year of publication
(the year the prize is for; it is awarded the year after). Joint awards read "Joint Award: A - T
(P) and B - T (P) - Year". The page lists winners only (the source's stages: [winner]).

A one-off reader for compiling history (see award_claims.py). An award to two books by one author
("I, Claudius and Claudius The God") is one entry, as the list gives it (and as our works hold it).
The registry's errata correct a line the university's own other pages contradict (the line is kept
as the claim's label). parse_cycle() raises when a year's line is missing or not recognised.
"""
import html
import re

BOOK_SCHEME, AUTHOR_SCHEME = "jtb_book", "jtb_author"
YEAR = re.compile(r"\s+(?:-\s*)?\(?\s*(\d{4})(?:\s*winner\s*\))?\s*$")


def text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def pages(src, cycles):
    return [(c, "web:james-tait-black.ed.ac.uk/winners/fiction", src["url"]) for c in cycles]


def book_page(slug):
    raise ValueError("this source has no book pages")


def id_page(scheme, value):
    return None


def parse_book(page):
    raise ValueError("this source has no book pages")


def slug(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")


def entry(part):
    """'Author - Title (Publisher)' -> (author, title, publisher)."""
    author, sep, rest = part.partition(" - ")
    if not sep:
        raise ValueError(f"not recognised: {part}")
    author = re.sub(r",\s*translated by .*$", "", author).strip()
    m = re.match(r"(.*?)\s*\(([^()]*)\)\s*$", rest)
    title, pub = (m.group(1), m.group(2)) if m else (rest, None)
    return author.strip(), title.strip(), pub


def lines(page):
    i = page.find("listed by year of publication")
    if i < 0:
        raise ValueError("JTB fiction page not recognised (no note on publication years)")
    out = {}
    for p in re.findall(r"<(?:p|li)[^>]*>(.*?)</(?:p|li)>", page[i:], re.S):
        t = text(p)
        m = YEAR.search(t)
        if not m or " - " not in t[:m.start()]:
            continue
        out.setdefault(m.group(1), t[:m.start()])
    return out


def parse(page):
    raise ValueError("use parse_cycle")


def parse_cycle(page, src, cycle, ident=None):
    row = lines(page).get(str(cycle))
    if row is None:
        raise ValueError(f"no line for {cycle}")
    joint = row.startswith("Joint Award:")
    parts = re.split(r"\)\s+and\s+", row[len("Joint Award:"):].strip()) if joint else [row]
    parts = [p if p.endswith(")") or i == len(parts) - 1 else p + ")" for i, p in enumerate(parts)]
    if joint and len(parts) == 1:  # no publishers: "A - T1 and B - T2"
        parts = re.split(r"\s+and\s+(?=[^-]+ - )", row[len("Joint Award:"):].strip())
    fix = (src.get("errata") or {}).get(str(cycle)) or {}
    out = []
    for p in parts:
        author, title, pub = entry(p)
        out.append({"stage": "winner", "title": fix.get("title", title), "item": slug(title), "book_id": None,
                    "author": fix.get("author", author), "author_id": None, "publisher": pub, "label": row,
                    **({"erratum": fix.get("note")} if fix else {})})
    return out
