"""Reader for the Booker Prize's own archive: one page per prize year, listing the winner(s),
the shortlist and (from 2001) the longlist.

A one-off reader for compiling history (see award_claims.py); not meant to be rerun on a
schedule. If the site's layout changes, parse() raises rather than returning partial lists.
"""
import html
import re

SECTION = re.compile(r'<dt[^>]*>\s*(Winner|Shortlist|Longlist)\s*</dt>\s*<dd>(.*?)</dd>', re.S)
BOOK = re.compile(r'href="/the-booker-library/books/([^"#?]+)"[^>]*>(.*?)</a>', re.S)
AUTHOR = re.compile(r'href="/the-booker-library/authors/[^"#?]+"[^>]*>(.*?)</a>', re.S)
STAGE = {"Winner": "winner", "Shortlist": "shortlist", "Longlist": "longlist"}


def text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def pages(src, cycles):
    """[(cycle, identifier value, url)] for the cycles asked."""
    return [(c, f"thebookerprizes.com/the-booker-library/prize-years/{c}", src["url"].format(cycle=c))
            for c in cycles]


def author_of(page, slug, start):
    """The author named next to a book's link after `start`: a linked author before the next
    book link, else the text after "by"."""
    for m in re.finditer(r'href="/the-booker-library/books/' + re.escape(slug) + r'"', page[start:]):
        at = start + m.end()
        nxt = page.find('href="/the-booker-library/books/', at)
        seg = page[at:nxt if nxt > 0 else len(page)]
        a = AUTHOR.search(seg)
        if a:
            return text(a.group(1))
        b = re.search(r"\bby\b\s*(?:<[^>]+>\s*)*([^<]+)", seg)
        if b and text(b.group(1)):
            return text(b.group(1))
    return None


def parse(page):
    """[{stage, title, author, item}] from one prize-year page."""
    secs = list(SECTION.finditer(page))
    if not secs or secs[0].group(1) != "Winner":
        raise ValueError("Booker page layout not recognised (no Winner list)")
    end = secs[-1].end()
    out = []
    for s in secs:
        for b in BOOK.finditer(s.group(2)):
            slug, title = b.group(1), text(b.group(2))
            out.append({"stage": STAGE[s.group(1)], "title": title, "item": slug,
                        "author": author_of(page, slug, end)})
    if not any(c["stage"] == "winner" for c in out):
        raise ValueError("Booker page lists no winner")
    return out
