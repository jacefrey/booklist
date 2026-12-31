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


BASE = "https://thebookerprizes.com/the-booker-library"
BOOK_SCHEME, AUTHOR_SCHEME = "booker_book", "booker_author"


def pages(src, cycles):
    """[(cycle, page identifier, url)] for the cycles asked."""
    return [(c, f"web:thebookerprizes.com/the-booker-library/prize-years/{c}", src["url"].format(cycle=c))
            for c in cycles]


def book_page(slug):
    """(page identifier, url) of a book's own page."""
    return f"web:thebookerprizes.com/the-booker-library/books/{slug}", f"{BASE}/books/{slug}"


def id_page(scheme, value):
    return f"{BASE}/{'books' if scheme == BOOK_SCHEME else 'authors'}/{value}"


def parse_book(page):
    """A book's own page: {title, authors [{name, id}], stages [{stage, cycle}], publisher,
    published (the date it gives, as given), published_year}. Raises if not recognised."""
    page = re.sub(r'\sclass="[^"]*"', "", page)
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    if not h1:
        raise ValueError("Booker book page layout not recognised (no title)")
    by = re.search(r"<p>\s*Written by(.*?)</p>", page, re.S)
    authors = [{"name": text(n), "id": f"{AUTHOR_SCHEME}:{slug}"}
               for slug, n in re.findall(r'href="/the-booker-library/authors/([^"#?]+)"[^>]*>(.*?)</a>',
                                         by.group(1) if by else "")]
    rec = {"title": text(h1.group(1)), "authors": authors, "stages": [], "publisher": None,
           "published": None, "published_year": None}
    for dt, dd in re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", page, re.S):
        dt = text(dt)
        y = re.search(r'href="/the-booker-library/prize-years/(\d{4})"', dd)
        if y:
            st = dt.lower()
            stage = "winner" if "winner" in st else "shortlist" if "short" in st else \
                "longlist" if "long" in st else st
            rec["stages"].append({"stage": stage, "cycle": y.group(1), "label": dt})
        elif dt.lower().startswith("published by"):
            rec["publisher"] = dt[len("published by"):].strip() or None
            t = re.search(r'<time datetime="([^"]+)"', dd)
            if t:
                rec["published"] = t.group(1)[:10]
                rec["published_year"] = t.group(1)[:4]
    return rec


BYLINE = re.compile(r"<p[^>]*>((?:\s|<[^>]+>)*by\b.*?)</p>|<dt>\s*By\s*</dt>\s*<dd>(.*?)</dd>", re.S | re.I)


def author_of(page, slug, start):
    """The author the page gives for a book, from the book's cards after `start` (the lists at
    the top): a card is an <article> whose by-line paragraph names the author (linked on the
    shortlist cards, plain on the longlist ones). The name found most often wins; links in
    running prose are not cards and name no one."""
    names, ids = [], {}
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
                link = re.search(r'href="/the-booker-library/authors/([^"#?]+)"', raw)
                if link:
                    ids[name] = f"{AUTHOR_SCHEME}:{link.group(1)}"
    if not names:
        return None, None
    name = max(set(names), key=names.count)
    return name, ids.get(name)


def parse(page):
    """[{stage, title, item, book_id, author, author_id}] from one prize-year page (author_id where
    the page links the author)."""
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
            author, author_id = author_of(page, slug, end)
            out.append({"stage": STAGE[s.group(1)], "title": title, "item": slug,
                        "book_id": f"{BOOK_SCHEME}:{slug}", "author": author, "author_id": author_id})
    if not any(c["stage"] == "winner" for c in out):
        raise ValueError("Booker page lists no winner")
    return out
