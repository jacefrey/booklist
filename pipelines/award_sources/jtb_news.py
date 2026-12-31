"""Reader for the James Tait Black fiction shortlists in the University of Edinburgh's own
announcements: one page per cycle (two where the winner was announced separately), with the books
transcribed in award_sources/jtb_news.yaml. The reader checks that each transcribed title (or its
as_listed wording) and its author's surname appear in the saved page, and raises if one doesn't,
so the transcription is held to the page.
"""
import html
import re
from pathlib import Path

import yaml

DATA = Path(__file__).with_name("jtb_news.yaml")
BOOK_SCHEME, AUTHOR_SCHEME = "jtb_book", "jtb_author"


def data():
    return yaml.safe_load(DATA.read_text())["cycles"]


def ident(url):
    return "web:" + re.sub(r"^https?://", "", url).split("#")[0]


def pages(src, cycles):
    out = []
    d = data()
    for c in cycles:
        e = d.get(str(c))
        if not e:
            continue
        out.append((c, ident(e["url"]), e["url"]))
        if e.get("winner_url") and e["winner_url"] != e["url"]:
            out.append((c, ident(e["winner_url"]), e["winner_url"]))
    return out


def book_page(slug):
    raise ValueError("this source has no book pages")


def id_page(scheme, value):
    return None


def parse_book(page):
    raise ValueError("this source has no book pages")


def flat(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", s).lower()


def slug(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")


def parse(page):
    raise ValueError("use parse_cycle")


def parse_cycle(page, src, cycle, ident_=None):
    """A shortlist page gives every book at shortlist, marked before_result (it was published
    before the winner was chosen); a winners page (winner_url, which may be the same page) gives
    the winner at winner. The yaml's winner flags say which book the winners page names."""
    e = data()[str(cycle)]
    text = flat(page)
    is_winner_page = bool(e.get("winner_url")) and ident_ == ident(e["winner_url"])
    is_list_page = ident_ == ident(e["url"])
    out = []
    for b in e["books"]:
        if not is_list_page and not b.get("winner"):
            continue
        seen = flat(b.get("as_listed") or b["title"])
        if seen not in text:
            raise ValueError(f"{cycle}: '{b.get('as_listed') or b['title']}' is not on the page")
        if flat(b["author"].split()[-1]) not in text:
            raise ValueError(f"{cycle}: author {b['author']} is not on the page")
        won = bool(b.get("winner")) and is_winner_page
        out.append({"stage": "winner" if won else "shortlist", "title": b["title"], "item": slug(b["title"]),
                    "book_id": None, "author": b["author"], "author_id": None,
                    **({"before_result": True} if not is_winner_page else {}),
                    **({"as_listed": b["as_listed"]} if b.get("as_listed") else {})})
    return out
