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


BYLINE = re.compile(r"<p[^>]*>((?:\s|<[^>]+>)*by\b.*?)</p>|<dt>\s*By\s*</dt>\s*<dd>(.*?)</dd>", re.S | re.I)


def author_of(page, slug, start):
    """The author the page gives for a book, from the book's cards after `start` (the lists at
    the top): a card is an <article> whose by-line paragraph names the author (linked on the
    shortlist cards, plain on the longlist ones). The name found most often wins; links in
    running prose are not cards and name no one."""
    names = []
    for m in re.finditer(r'href="/the-booker-library/books/' + re.escape(slug) + r'"', page[start:]):
        at = start + m.end()
        ends = [e for e in (page.find("</article>", at), page.find("</dl>", at),
                            page.find('href="/the-booker-library/books/', at)) if e > 0]
        if not ends:
            continue
        b = BYLINE.search(page, at, min(ends) + 5)
        if b:
            raw = b.group(1) if b.group(1) is not None else b.group(2)
            name = re.sub(r"^by\s+|\s*\(prize winner\)$", "", text(raw), flags=re.I).strip()
            if name:
                names.append(name)
    return max(set(names), key=names.count) if names else None


def parse(page):
    """[{stage, title, author, item}] from one prize-year page."""
    # class attributes on this site hold ">" (Tailwind selectors), which breaks tag matching
    page = re.sub(r'\sclass="[^"]*"', "", page)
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
