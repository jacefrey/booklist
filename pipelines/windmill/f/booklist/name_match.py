# Name and title matching shared by the author scripts (imported as
# f.booklist.name_match).
import re
import unicodedata
from difflib import SequenceMatcher


def ascii_low(s):
    return unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()


def name_tokens(name):
    return sorted(re.sub(r"[^a-z ]", " ", ascii_low(name).replace(".", " ")).split())


def name_ok(ours, theirs):
    """Same words in any order ("Brian Morton" = "Morton, Brian"); dates ignored."""
    theirs = re.sub(r",?\s*(\d{4}|active|fl\.).*$", "", str(theirs or ""))
    a, b = name_tokens(ours), name_tokens(theirs)
    return bool(a) and a == b


def lc_query(name):
    """LC headings are "Surname, Forename"."""
    toks = str(name).replace(",", " ").split()
    return f"{toks[-1]}, {' '.join(toks[:-1])}" if len(toks) > 1 else str(name)


def norm_title(s):
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", ascii_low(s))
    s = re.split(r"[:;/]", s)[0]
    s = re.sub(r"\b(a novel|novel|stories)\b", " ", s)
    s = re.sub(r"^(the|a|an) ", "", re.sub(r"[^a-z0-9 ]+", " ", s).strip())
    return re.sub(r"\s+", " ", s).strip()


def title_in(title, text):
    """Our title appears in a citation like "Her The vegetarian, 2015: t.p. (...)"."""
    t = norm_title(title)
    if len(t) < 4:
        return False
    return f" {t} " in f" {re.sub(r'[^a-z0-9 ]+', ' ', ascii_low(text))} ".replace("  ", " ") or \
        SequenceMatcher(None, t, norm_title(text)).ratio() >= 0.9


def main():
    """Not a job: imported by the author scripts."""
    return "name_match is a module"
