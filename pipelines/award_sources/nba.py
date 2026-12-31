"""Reader for the National Book Foundation's own archive: one page per award year and category
(…/national-book-awards-<year>/?cat=fiction), listing the winner(s), the finalists and (from
2013) the longlist.

A one-off reader for compiling history (see award_claims.py). parse() raises rather than
returning partial lists when the layout is not recognised, or when the page shows another
category than the one asked for (the site falls back to another category for a year without
the one asked). 1980–1983 split fiction into hardcover, paperback and first-novel awards; the
registry names the hardcover page for those years (site_query) and the books the site wrongly
lists on one (exclude).
"""
import html
import re

BASE = "https://www.nationalbook.org"
BOOK_SCHEME, AUTHOR_SCHEME = "nba_book", "nba_author"
HEAD = re.compile(r"<h3>\s*(WINNERS?|FINALISTS?|LONGLIST)\s*</h3>")
ITEM = re.compile(r'<h1>\s*<a href="https://www\.nationalbook\.org/books/([^"/?#]+)/?"[^>]*>(.*?)</a>\s*</h1>\s*'
                  r"<h2>(.*?)</h2>", re.S)
LONG_ITEM = re.compile(r'<figcaption>\s*<a href="https://www\.nationalbook\.org/books/([^"/?#]+)/?"[^>]*>(.*?)</a>\s*'
                       r'</figcaption>\s*<p class="author">(.*?)</p>(?:\s*<p class="description">(.*?)<a )?', re.S)
STAGE = {"WINNER": "winner", "WINNERS": "winner", "FINALIST": "shortlist", "FINALISTS": "shortlist",
         "LONGLIST": "longlist"}


def text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def query(src, cycle):
    """The page's query for a cycle: the registry's site_query for that cycle (1980-1983, when
    the award was split and the category sits under another), else cat=<site_category>."""
    return (src.get("site_query") or {}).get(str(cycle)) or f"cat={src.get('site_category', 'fiction')}"


def pages(src, cycles):
    """[(cycle, page identifier, url)] for the cycles asked."""
    return [(c, f"web:nationalbook.org/awards-prizes/national-book-awards-{c}?{query(src, c)}",
             src["url"].format(cycle=c, query=query(src, c))) for c in cycles]


def parse_cycle(page, src, cycle, ident=None):
    """parse() for one cycle's page as the registry asks for it: the active category is the
    query's cat (a sub-cat page shows its parent as active), and the registry's exclude list
    for the cycle drops books the page wrongly lists (book slugs)."""
    q = dict(p.split("=", 1) for p in query(src, cycle).split("&"))
    out = parse(page, q["cat"])
    drop = set((src.get("exclude") or {}).get(str(cycle), []))
    out = [x for x in out if x["item"] not in drop]
    if not any(x["stage"] == "winner" for x in out):
        raise ValueError("NBA page lists no winner once excluded books are dropped")
    return out


def book_page(slug):
    return f"web:nationalbook.org/books/{slug}", f"{BASE}/books/{slug}/"


def id_page(scheme, value):
    return f"{BASE}/books/{value}/"


def parse_book(page):
    raise ValueError("book pages are not read for this source")


def authors(fragment):
    """The names in an <h2>: one per <div>, or the whole text; trailing commas dropped."""
    parts = re.findall(r"<div[^>]*>(.*?)</div>", fragment, re.S) or [fragment]
    return [n for n in (text(p).rstrip(",").strip() for p in parts) if n]


def parse(page, cat="fiction"):
    """[{stage, title, item, book_id, author, author_id}] from one year's category page."""
    act = re.search(r'class="category-winner is-active"\s+href="[^"]*\?cat=([a-z-]+)"', page)
    if not act:
        raise ValueError("NBA page layout not recognised (no active category)")
    if act.group(1) != cat:
        raise ValueError(f"page shows category {act.group(1)}, not {cat}")
    i = page.find('class="finalists-wrapper"')
    j = page.find("Browse awards by year", i)
    if i < 0 or j < 0:
        raise ValueError("NBA page layout not recognised (no finalists section)")
    body = page[i:j]
    heads = list(HEAD.finditer(body))
    if not heads or STAGE[heads[0].group(1)] != "winner":
        raise ValueError("NBA page lists no winner")
    out = []
    for n, h in enumerate(heads):
        part = body[h.end(): heads[n + 1].start() if n + 1 < len(heads) else len(body)]
        found = [(sl, t, by, None) for sl, t, by in ITEM.findall(part)] or LONG_ITEM.findall(part)
        for slug, title, by, pub in found:
            if re.match(r"finalists? not announced", text(title), re.I):
                continue  # a placeholder the site lists for years without published finalists
            names = authors(by)
            out.append({"stage": STAGE[h.group(1)], "title": text(title), "item": slug,
                        "book_id": f"{BOOK_SCHEME}:{slug}", "author": " and ".join(names) or None,
                        "authors": names, "author_id": None, "publisher": text(pub) if pub else None})
    if not any(x["stage"] == "winner" for x in out):
        raise ValueError("NBA page lists no winner")
    return out
