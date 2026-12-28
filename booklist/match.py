"""Title/author normalization and matching against Open Library search docs."""

import difflib
import re
import unicodedata


def strip_accents(s):
    return unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()


def ascii_lower(s):
    return strip_accents(s).lower()


def n(s):
    """Normalize a title for comparison.

    Drops accents, any subtitle (text after ':' '(' or '['), a leading article
    and all non-alphanumerics.
    """
    s = ascii_lower(s).replace("&", "and")
    s = re.sub(r"\s*[:(\[].*", "", s)
    s = re.sub(r"^(the|a|an) ", "", s.strip())
    return re.sub(r"[^a-z0-9]", "", s)


def nfull(s):
    """Normalize a full title, keeping the subtitle and leading article."""
    return re.sub(r"[^a-z0-9]", "", ascii_lower(s).replace("&", "and"))


def toks(s):
    return {t for t in re.findall(r"[a-z]+", ascii_lower(s)) if len(t) > 2}


def surname(author):
    """Normalized last word of an author name, ignoring parenthesized parts."""
    parts = re.sub(r"\(.*?\)", "", str(author)).split()
    return n(parts[-1]) if parts else ""


# Study guides, summaries and adaptations that show up in title searches.
GUIDE = re.compile(
    r"summary|cliffs ?notes|sparknotes|study guide|analysis of|reader'?s guide|\bfilm\b"
    r"|notes on|companion|workbook|lesson plan|quicklet|bookrags",
    re.I,
)


def title_score(a, b):
    a, b = n(a), n(b)
    if not a or not b:
        return 0
    if a == b:
        return 1
    if a in b or b in a:
        return 0.9 if min(len(a), len(b)) >= 6 else 0.6
    return difflib.SequenceMatcher(None, a, b).ratio()


def author_ok(src, ol_names):
    """True/False if the source author does/doesn't match; None if undecidable."""
    if not ol_names:
        return None
    st = toks(src)
    if any(toks(o) & st for o in ol_names):
        return True
    if all(not re.search(r"[A-Za-z]", o) for o in ol_names):
        return None  # Open Library names are in a non-Latin script only
    words = str(src).split()
    sn = n(words[-1]) if words else ""

    def ol_surname(o):
        return o.split(",")[0] if "," in o else o.replace(",", " ").split()[-1]

    return any(difflib.SequenceMatcher(None, sn, n(ol_surname(o))).ratio() > 0.8 for o in ol_names)


def verdict(title, author, doc):
    """Classify an Open Library search doc as a match for (title, author).

    Returns one of: ok, ok?:script, review:title, review:title-diff, review,
    wrong:guide, wrong:author. Anything starting with "ok" is accepted.
    """
    ot = doc.get("title") or ""
    full = ot + " " + (doc.get("subtitle") or "")
    if GUIDE.search(full) and not GUIDE.search(str(title)):
        return "wrong:guide"
    ts = max(title_score(title, ot), title_score(title, full))
    au = author_ok(author, doc.get("author_name", []))
    if au is False:
        return "wrong:author"
    if ts >= 0.85 and au:
        return "ok"
    if ts >= 0.85 and au is None:
        return "ok?:script"
    if au and ts >= 0.6:
        return "review:title"
    if au:
        return "review:title-diff"
    return "review"
