"""Classify each book's literary form: novel, stories, play, poetry, nonfiction.

Order of evidence: hand overrides, then the source's own Form column, then the
title, then Open Library subjects, then whether the book appears on a fiction
prize or list. Novels and short-story collections are in scope.
"""

import json
import re
from pathlib import Path

import pandas as pd

from .form_overrides import OVERRIDES
from .match import ascii_lower, n

IN_SCOPE = {"novel", "stories"}

SOURCE_FORMS = {"Novel": "novel", "Children's Novel": "novel", "Graphic Novel": "novel", "Novella": "novel",
                "Thriller": "novel", "Stories": "stories", "Children's Stories": "stories", "Poetry": "poetry",
                "Poem": "poetry", "Play": "play", "Essays": "nonfiction"}

# Source types whose entries are fiction, so an unclassified book on one is a novel.
FICTION_SOURCE_TYPES = ["annual_prize", "annual_list", "reader_voted"]
EXTRA_FICTION_SOURCES = {"International Baccalaureate Prescribed Literature in Translation (PLT)"}

STORY_TITLE = re.compile(r"\bstories\b|\btales\b|\bcollected\b|other stories", re.I)
STORY_COLLECTION_TITLE = re.compile(
    r"and other stories|selected stories|collected stories|complete stories|short stories", re.I)
NONFICTION_SUBJECT = re.compile(
    r"biography|autobiography|\bhistory\b|essays|memoir|philosophy|religion|bible|sermons|journalism"
    r"|political science|science|social conditions|travel")


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def override(title, author):
    t, a = n(title), ascii_lower(author)
    for ot, oa, form in OVERRIDES:
        if n(ot) == t and ascii_lower(oa) in a:
            return form
    return None


def classify(books, appearances, sources, cache):
    """Add form_class, form_basis, in_scope and form_flag columns to books."""
    ver = _load(Path(cache) / "verify.json")
    extra = _load(Path(cache) / "subjects_extra.json")

    def subjects(k):
        if not isinstance(k, str):
            return []
        return [s.lower() for s in ((ver.get(k) or {}).get("subject") or extra.get(k) or [])]

    fiction_src = set(sources[sources.source_type.isin(FICTION_SOURCE_TYPES)].index) | EXTRA_FICTION_SOURCES
    on_fiction = set(appearances[appearances.source.isin(fiction_src)].book_id)

    def cls(r):
        o = override(r.title, r.author)
        if o:
            return o, "manual override"
        if isinstance(r.form, str) and r.form in SOURCE_FORMS:
            return SOURCE_FORMS[r.form], "source Form column"
        t, s = str(r.title), subjects(r.ol_work_id)
        if STORY_COLLECTION_TITLE.search(t):
            return "stories", "title"
        fic = any(re.search(r"\bfiction\b|\bnovel", x) for x in s)
        short = any(x.startswith("short stories") or x == "short story" for x in s)
        drama = any(re.search(r"^drama\b|\bplays?\b|tragedies|\bcomedies\b|drama$", x) for x in s)
        poet = any(re.search(r"\bpoetry\b|\bpoems\b|epic poetry|verse", x) for x in s)
        nonf = any(NONFICTION_SUBJECT.search(x) for x in s)
        if short and (STORY_TITLE.search(t) or not fic):
            return "stories", "OL subjects"
        if fic:
            return ("stories" if short and STORY_TITLE.search(t) else "novel"), "OL subjects"
        if drama and not poet:
            return "play", "OL subjects"
        if poet:
            return "poetry", "OL subjects"
        if r.name in on_fiction:
            return "novel", "fiction-prize fallback"
        if nonf:
            return "nonfiction", "OL subjects"
        return "unknown", "no signal"

    out = books.apply(cls, axis=1, result_type="expand")
    books = books.copy()
    books["form_class"], books["form_basis"] = out[0], out[1]
    books["in_scope"] = books.form_class.isin(IN_SCOPE)
    books["form_flag"] = ""
    books.loc[~books.in_scope & books.index.isin(on_fiction), "form_flag"] = "excluded but on a fiction prize/list"
    print(pd.crosstab(books.form_class, books.form_basis, margins=True).to_string())
    return books
