# The name of an edition, from the records that describe it (no database, no network).
#
# Each source record of an edition (Library of Congress MARC, Open Library,
# ISBNdb, Wikidata) is read into the parts of a title: the title proper
# (MARC 245 $a), subtitle ($b), part number and name ($n, $p), alternative
# title ("Candide, or Optimism"), parallel titles ("= ..."), variant titles
# (246), the uniform title (240/130: the work's title, and for a translation
# its language), the languages (041: the text's, and the original's), the
# title in its own script (880), and translators. Library records are read
# by their structure (ISBD punctuation marks where a part ends); retail
# records are cleaned of what booksellers add (series and edition notes in
# brackets, the author's name, "/ druk 1", inverted articles, missing
# spaces after commas).
#
# The edition's name is the consensus of its records: records are grouped
# by a match key (the title proper without case, accents, punctuation,
# spaces or a leading article), each group weighed (a library record 3,
# others 1), and the heaviest group wins. Its written form is the best-kept
# one in the group (a library record's words; a form in mixed case over all
# capitals or all lower case). The subtitle is chosen the same way among the
# winning group's records, and kept if a library record or two records give
# it. A subtitle that only names the genre ("a novel", "roman", "stories") or
# an edition ("Oprah's Book Club") is kept but marked as such.
#
# For a language written in another script (Hebrew, Russian, Chinese ...),
# the title in that script is the name, and a romanised form (LC romanises
# under the ALA-LC tables) is kept beside it.
import html
import re
import unicodedata

from f.booklist import work_sources as W

RULE, VERSION = "edition_names", 4
WEIGHT = {"lccat": 3, "openlibrary": 1, "isbndb": 1, "wikidata": 1}
LIBRARY = {"lccat"}

LANG3 = {"eng": "en", "fre": "fr", "fra": "fr", "spa": "es", "ger": "de", "deu": "de", "ita": "it", "por": "pt",
         "dut": "nl", "nld": "nl", "swe": "sv", "nor": "no", "nob": "no", "nno": "no", "dan": "da", "fin": "fi",
         "cat": "ca", "cze": "cs", "ces": "cs", "pol": "pl", "rus": "ru", "ukr": "uk", "bul": "bg", "heb": "he",
         "yid": "yi", "ara": "ar", "per": "fa", "fas": "fa", "tur": "tr", "gre": "el", "ell": "el", "chi": "zh",
         "zho": "zh", "jpn": "ja", "kor": "ko", "hun": "hu", "rum": "ro", "ron": "ro", "hrv": "hr", "srp": "sr",
         "slv": "sl", "slo": "sk", "slk": "sk", "est": "et", "lav": "lv", "lit": "lt", "ice": "is", "isl": "is",
         "hat": "ht", "vie": "vi", "tha": "th", "hin": "hi", "ind": "id", "may": "ms", "msa": "ms", "glg": "gl",
         "baq": "eu", "eus": "eu", "wel": "cy", "cym": "cy", "gle": "ga", "alb": "sq", "sqi": "sq", "mac": "mk",
         "mkd": "mk", "arm": "hy", "hye": "hy", "geo": "ka", "kat": "ka", "afr": "af", "lat": "la"}
NAMES = {"english": "en", "french": "fr", "spanish": "es", "german": "de", "italian": "it", "portuguese": "pt",
         "dutch": "nl", "swedish": "sv", "norwegian": "no", "danish": "da", "finnish": "fi", "catalan": "ca",
         "czech": "cs", "polish": "pl", "russian": "ru", "hebrew": "he", "turkish": "tr", "greek": "el",
         "chinese": "zh", "japanese": "ja", "korean": "ko", "hungarian": "hu", "romanian": "ro",
         "haitian creole": "ht", "arabic": "ar", "vietnamese": "vi"}
# the script a language is written in, where it is not Latin
SCRIPT_OF = {"he": "Hebr", "yi": "Hebr", "ru": "Cyrl", "uk": "Cyrl", "bg": "Cyrl", "mk": "Cyrl", "zh": "Hani",
             "ja": "Jpan", "ko": "Kore", "ar": "Arab", "fa": "Arab", "el": "Grek", "hi": "Deva", "th": "Thai",
             "hy": "Armn", "ka": "Geor"}
ARTICLES = {"en": ["the", "a", "an"], "es": ["el", "la", "los", "las", "lo", "un", "una"],
            "fr": ["le", "la", "les", "l'", "un", "une"], "it": ["il", "lo", "la", "i", "gli", "le", "l'", "un", "uno", "una"],
            "pt": ["o", "a", "os", "as", "um", "uma"], "de": ["der", "die", "das", "ein", "eine"],
            "nl": ["de", "het", "een", "'t"], "ca": ["el", "la", "els", "les", "l'"], "ro": [], "sv": [], "no": [],
            "da": []}
GENRE = re.compile(r"^(a |an |une? |um |uma |una? |ein |eine )?(novel|novella|novelette|romance|roman|romanzo|"
                   r"novela|romaani|powie[sś][cć]|short stories|stories|tales|nouvelles|racconti|cuentos|contos|"
                   r"relatos|erz[aä]hlungen|verhalen|noveller|novellen|novel in stories|memoir|novel of .*|"
                   r"collection|story collection)$", re.I)
EDITION = re.compile(r"\b(book club|edition|anniversary|classics?|tie-?in|movie|film|bestsell|large print|"
                     r"paperback|hardcover|reprint|unabridged|abridged|audio|ed\.|em portugu|spanish|"
                     r"translated|vintage|penguin|international|library)\b", re.I)
TRANSLATOR = re.compile(r"(?:traducci[oó]n(?: del \w+)?(?: de| por)|translated(?: from the \w+)?(?: by)|"
                        r"traduit(?: de l'\w+)?(?: \(\w+\))? par|traduzione(?: dall'\w+)? di|tradu[cç][aã]o(?: de)?|"
                        r"traducci[oó] d[e']|(?:aus dem \w+(?: \w+)? )?(?:übersetzt )?von|vertaald door|"
                        r"[öo]versatt av|oversat af|suomentanut|przełożył[a]?|přeložil[a]?)\s+([^;.\[\]]+)",
                        re.I)
ABBREV = re.compile(r"(?:^|\s)(mr|mrs|ms|dr|st|jr|sr|no|vol|pt|ch|[a-z])\.$", re.I)


# ---------------------------------------------------------------- small helpers

def lang_code(x):
    x = str(x or "").strip()
    if not x or x.lower() in ("und", "mul", "zxx", "none"):
        return None
    lo = x.lower()
    base = lo.split("-")[0]
    if len(base) == 2:
        return base  # "en", "en-GB"
    return LANG3.get(lo) or NAMES.get(lo)


def script(s):
    """The script of a title's letters: Latn, Hebr, Cyrl, Hani, Jpan, Kore, Arab, Grek, ... (None if no letters)."""
    counts = {}
    for ch in str(s or ""):
        if not ch.isalpha():
            continue
        n = unicodedata.name(ch, "")
        sc = ("Latn" if n.startswith("LATIN") else "Hebr" if n.startswith("HEBREW") else
              "Cyrl" if n.startswith("CYRILLIC") else "Grek" if n.startswith("GREEK") else
              "Arab" if n.startswith("ARABIC") else "Kore" if n.startswith("HANGUL") else
              "Jpan" if n.startswith(("HIRAGANA", "KATAKANA")) else "Hani" if n.startswith("CJK") else
              "Deva" if n.startswith("DEVANAGARI") else "Thai" if n.startswith("THAI") else
              "Armn" if n.startswith("ARMENIAN") else "Geor" if n.startswith("GEORGIAN") else "Zyyy")
        counts[sc] = counts.get(sc, 0) + 1
    if not counts:
        return None
    if counts.get("Jpan"):
        return "Jpan"  # kana with kanji: Japanese
    return max(sorted(counts), key=lambda k: counts[k])


def fold(s):
    s = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()


def strip_article(s, lang):
    """The title without its leading article (the language's, and English's)."""
    words = s.split(" ", 1)
    arts = set(ARTICLES.get(lang or "en", [])) | set(ARTICLES["en"])
    low = fold(s)
    for a in sorted(arts, key=len, reverse=True):
        if a.endswith("'") and low.startswith(a) and len(s) > len(a):
            return s[len(a):].lstrip()
        if len(words) == 2 and fold(words[0]) == a:
            return words[1]
    return s


def match_key(title, lang=None):
    """Case, accents, punctuation, spaces and a leading article set aside ("The ghost writer." = "Ghost
    Writer"; "Portnoy s Complaint" = "Portnoy's complaint")."""
    if not title:
        return None
    t = strip_article(str(title).strip(), lang)
    return re.sub(r"[\W_]+", "", fold(t)) or None


SMALL = {"a", "an", "the", "and", "but", "or", "nor", "for", "so", "yet", "as", "at", "by", "in", "of", "off", "on",
         "per", "to", "up", "via", "vs", "de", "la", "le", "el", "et", "y", "e", "o", "i", "di", "da", "du", "des",
         "del", "der", "die", "das", "und", "von", "van", "en", "un", "une", "con", "contra", "do", "dos"}


def casing(s):
    """upper, lower, title (significant words capitalised), sentence (only the first word and names)."""
    words = re.findall(r"[^\W\d_]+", str(s or ""))
    if not words or not any(ch.isupper() or ch.islower() for w in words for ch in w):
        return "none"  # no letter case (Hebrew, Chinese ...)
    if all(w.isupper() for w in words if len(w) > 1) and any(len(w) > 1 for w in words):
        return "upper"
    if words[0][0].islower():
        return "lower"
    rest = [w for w in words[1:] if fold(w) not in SMALL and len(w) > 1]
    if not rest:
        return "title"
    caps = sum(1 for w in rest if w[0].isupper())
    return "title" if caps >= len(rest) * 0.75 else "sentence"


def isbd_end(s):
    """A MARC subfield without the punctuation that ends it (" /", " :", " =", " ;", ",", and "." unless an
    abbreviation ends the title)."""
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    s = re.sub(r"\s*[/:=;,]\s*$", "", s).strip()
    if s.endswith(".") and not ABBREV.search(s) and not s.endswith("..."):
        s = s[:-1].strip()
    return s


# ---------------------------------------------------------------- cleaning retail titles

def clean(title, author_names=(), lang=None):
    """(clean title, [what was removed or changed]). For titles from booksellers and Open Library."""
    notes = []
    t = unicodedata.normalize("NFC", re.sub(r"\s+", " ", str(title or "")).strip())
    if not t:
        return None, notes
    m = re.search(r"\s*[-\u2013\u2014]+\s*(advance reading copy|uncorrected proof|arc|galley)\b.*$", t, re.I)
    if m:  # "The human stain-Advance Reading copy-Uncorrected Proof"
        notes.append(f"removed \"{m.group(0).strip(' -')}\"")
        t = t[:m.start()].strip()
    m = re.search(r"\s+/\s+.*$", t)  # "Portnoy's klacht / druk 1": a statement after " / "
    if m:
        notes.append(f"removed \"{m.group(0).strip()}\"")
        t = t[:m.start()].strip()
    while True:  # trailing bracketed notes: "(Vintage International)", "(Em Portugues do Brasil)"
        m = re.search(r"\s*[(\[]([^()\[\]]*)[)\]]\s*$", t)
        if not m or m.start() == 0:
            break
        notes.append(f"removed \"({m.group(1)})\"")
        t = t[:m.start()].strip()
    for name in sorted({n for n in author_names if n}, key=len, reverse=True):  # "Ghost Writer Philip Roth"
        for form in {name, re.sub(r"^(.*), (.*)$", r"\2 \1", name)}:
            if len(form) > 3 and fold(t).endswith(" " + fold(form)) and len(t) > len(form) + 3:
                notes.append(f"removed the author's name \"{t[-len(form):]}\"")
                t = re.sub(r"[\s,:;/-]+$", "", t[:-len(form)]).strip()
                break
    if re.search(r"\w,\w", t):  # "PUSH,BLIKK,MINNE"
        t = re.sub(r"(\w),(\w)", r"\1, \2", t)
        notes.append("added spaces after commas")
    m = re.match(r"^(.*?),\s*(\w+'?)$", t)  # "Complexo de Portnoy, O"
    if m and fold(m.group(2)) in set(ARTICLES.get(lang or "en", [])) | set(ARTICLES["en"]) | {"o", "a", "el", "la", "le", "il", "der", "die", "das"}:
        t = f"{m.group(2)} {m.group(1)}" if not m.group(2).endswith("'") else f"{m.group(2)}{m.group(1)}"
        t = t[0].upper() + t[1:]
        notes.append("moved the inverted article to the front")
    t = isbd_end(t)
    return (t or None), notes


RUN_ON = re.compile(r"^(.{4,}?)[\s.,:;-]+((?:a |an )?(?:novel|roman|romanzo|novela|роман|рассказы|повесть|novellen|"
                    r"erz[aä]hlungen|nouvelles|racconti|cuentos))\.?$", re.I)


def run_on_genre(t):
    """"Der menschliche Makel Roman" -> ("Der menschliche Makel", "Roman"), for a retail title."""
    m = RUN_ON.match(t or "")
    return (m.group(1).strip(), m.group(2)) if m and len(m.group(1).split()) >= 2 else (t, None)


def split_volume(t):
    """"Болезнь Портного Профессор желания ; Прощай, Коламбус": in catalogue punctuation " ; " separates
    the titles of different works in one volume. Returns (first title, [the others])."""
    bits = [b.strip() for b in re.split(r"\s+;\s+", t or "") if b.strip()]
    return (bits[0], bits[1:]) if len(bits) > 1 else (t, [])


def split_subtitle(t):
    """A flat title "Main: subtitle" or "Main : subtitle" as (main, subtitle)."""
    m = re.match(r"^(.+?)\s*:\s+(.+)$", t or "")
    return (m.group(1).strip(), m.group(2).strip()) if m else (t, None)


def split_alternative(t):
    """"Candide, or Optimism" -> ("Candide", "Optimism")."""
    m = re.match(r"^(.+?),?\s+(?:or|ou|o|oder|ovvero|of)[,:]?\s+(.+)$", t or "", re.I)
    if m and t and re.search(r",\s+(or|ou|oder|ovvero)[,:]?\s", t, re.I):
        return m.group(1).strip(), m.group(2).strip()
    return t, None


# ---------------------------------------------------------------- one source record -> parts

def from_marc(tp):
    """Parts from the MARC title fields (work_sources.title_parts)."""
    f = tp.get("245") or {}
    sub = f.get("subfields") or []
    a = " ".join(v for c, v in sub if c == "a")
    b = " ".join(v for c, v in sub if c == "b")
    n = [isbd_end(v) for c, v in sub if c == "n"]
    p = [isbd_end(v) for c, v in sub if c == "p"]
    c_ = " ".join(v for c, v in sub if c == "c")
    parallel = []
    if " = " in b or b.startswith("= "):
        bits = re.split(r"\s*=\s*", b)
        b, parallel = bits[0], [isbd_end(x) for x in bits[1:] if isbd_end(x)]
    if a.rstrip().endswith("=") and b:  # "$a Title = $b Parallel title"
        parallel, b = [isbd_end(b)], ""
    title, also = split_volume(isbd_end(a))
    title, alt = split_alternative(title)
    out = {"title_proper": title, "with_titles": also, "subtitle": isbd_end(b) or None, "part_number": n[0] if n else None,
           "part_name": p[0] if p else None, "alternative_title": alt, "parallel_titles": parallel,
           "nonfiling": f.get("nonfiling") or 0, "responsibility": isbd_end(c_) or None, "cleaned": []}
    u = tp.get("uniform")
    if u:
        us = dict((c, v) for c, v in u["subfields"] if c in "alnpkfs")
        ut = isbd_end(us.get("a", ""))
        qual = None
        m = re.match(r"^(.*?)\s*\(([^)]*)\)$", ut)
        if m:
            ut, qual = m.group(1).strip(), m.group(2)
        collective = bool(us.get("k")) or fold(ut) in {"short stories", "novels", "works", "selections", "poems",
                                                       "stories", "novellas", "essays", "plays", "fiction"}
        out["uniform"] = {"title": ut, "qualifier": qual, "language": lang_code(isbd_end(us.get("l", ""))) or
                          (isbd_end(us["l"]) if us.get("l") else None), "part": isbd_end(us.get("p", "")) or None,
                          "kind": "collective" if collective else "work", "tag": u.get("tag")}
    l041 = tp.get("041") or {}
    out["languages"] = [lang_code(x) for x in l041.get("a", []) if lang_code(x)]
    out["original_languages"] = [lang_code(x) for x in l041.get("h", []) if lang_code(x)]
    out["variants"] = [{"title": isbd_end(" ".join(v for c, v in x["subfields"] if c in "ab")),
                        "kind": {"0": "portion", "1": "parallel", "2": "distinctive", "3": "other", "4": "cover",
                                 "5": "added title page", "6": "caption", "7": "running", "8": "spine"}.get(x["ind2"], "variant")}
                       for x in tp.get("246") or [] if any(c == "a" for c, _ in x["subfields"])]
    v = tp.get("880_245")
    if v:
        vs = v["subfields"]
        out["vernacular"] = {"title_proper": isbd_end(" ".join(x for c, x in vs if c == "a")),
                             "subtitle": isbd_end(" ".join(x for c, x in vs if c == "b")) or None}
    trans = list(tp.get("translators") or [])
    for m in TRANSLATOR.finditer(c_ or ""):
        name = isbd_end(m.group(1))
        if name and name not in trans:
            trans.append(name)
    out["translators"] = trans
    return out


def parts(member, author_names, lang=None):
    """The title parts one source record gives, with what cleaning changed."""
    src, r = member["src"], member["rec"]
    if src == "lccat" and r.get("title_parts", {}).get("245"):
        out = from_marc(r["title_parts"])
    else:
        title, notes = clean(r.get("title"), author_names, lang)
        sub = r.get("subtitle")
        if src == "isbndb" and r.get("title_long") and r.get("title_long") != r.get("title"):
            long_, n2 = clean(r["title_long"], author_names, lang)
            main, s2 = split_subtitle(long_)
            if match_key(main, lang) == match_key(title, lang) and s2:
                sub = sub or s2
        title, also = split_volume(title)
        if not sub and title:
            title, sub = split_subtitle(title)
        if not sub and title:
            title, sub = run_on_genre(title)
            if sub:
                notes.append(f"read \"{sub}\" as a subtitle")
        sub, n3 = clean(sub, author_names, lang) if sub else (None, [])
        title, alt = split_alternative(title)
        out = {"title_proper": title, "with_titles": also, "subtitle": sub, "part_number": None, "part_name": None,
               "alternative_title": alt, "parallel_titles": [], "nonfiling": 0, "responsibility": None,
               "cleaned": notes + n3, "variants": [], "translators": [], "languages": [], "original_languages": []}
    langs = out.get("languages") or [lang_code(x) for x in (r.get("language") or []) if lang_code(x)]
    out.update({"id": member["id"], "src": src, "language": langs[0] if langs else None,
                "script": script(out["title_proper"]),
                "translation_of": (r.get("translation_of") or None)})
    return out


# ---------------------------------------------------------------- the edition's name

def subtitle_kind(s):
    if not s:
        return None
    f = fold(s).strip(" .")
    if GENRE.match(f):
        return "genre"
    if EDITION.search(f):
        return "edition"
    return "title"


CASE_RANK = {"title": 0, "none": 0, "sentence": 1, "lower": 2, "upper": 3}


def case_rank(t, lang):
    """English titles are printed in title case; most other languages capitalise only the first word and
    names (German its nouns too), so there sentence case is the right form."""
    c = casing(t)
    if lang in (None, "en"):
        return CASE_RANK.get(c, 1)
    return {"sentence": 0, "none": 0, "title": 1, "lower": 2, "upper": 3}.get(c, 1)


def accents(t):
    return sum(1 for ch in unicodedata.normalize("NFD", t or "") if unicodedata.combining(ch))


def best_form(group, field="title_proper", lang=None):
    """The best-kept written form in a group of records with the same match key: the words a library
    record gives (accents, punctuation), written as printed where a record in title case has exactly those
    words (catalogues use sentence case by rule); else title case over sentence case over all capitals or
    all lower case; then fewer cleanings, then more records with that form."""
    lib = [p for p in group if p["src"] in LIBRARY and p.get(field)]
    ref = re.sub(r"\W+", " ", fold(lib[0][field])).strip() if lib else None
    counts = {}
    for p in group:
        counts[p.get(field)] = counts.get(p.get(field), 0) + 1
    with_article = any(strip_article(p.get(field) or "", lang) != (p.get(field) or "") for p in group)
    most_accents = max(accents(p.get(field)) for p in group)

    def score(p):
        t = p.get(field) or ""
        same_words = ref is None or re.sub(r"\W+", " ", fold(t)).strip() == ref
        return (not same_words,
                with_article and field == "title_proper" and strip_article(t, lang) == t,  # article dropped
                accents(t) < most_accents,  # accents lost
                case_rank(t, lang), p["src"] not in LIBRARY, len(p.get("cleaned") or []), -counts[t], p["id"])
    return min(group, key=score)


def quality(group, lang=None):
    """For breaking a tie between groups: a well-kept form wins over all capitals or a cleaned title."""
    b = best_form(group, lang=lang)
    return (case_rank(b["title_proper"], lang), -accents(b["title_proper"]), len(b.get("cleaned") or []))


def edition_language(ps, golden_lang, isbn_lang=None):
    votes = {}
    for p in ps:
        if p["language"]:
            votes[p["language"]] = votes.get(p["language"], 0) + WEIGHT.get(p["src"], 1)
    if isbn_lang:  # the ISBN's registration group (978-5: Russian ...), one vote
        votes[isbn_lang] = votes.get(isbn_lang, 0) + 1
    g = lang_code(golden_lang)
    if g:
        votes[g] = votes.get(g, 0) + 0.5  # the hub's own choice breaks a tie
    return max(sorted(votes), key=lambda k: votes[k]) if votes else None


def absorb(groups, lang):
    """A record whose title is another group's title plus more words ("Operation Shylock. Ein Bekenntnis",
    "The Farming of Bones A Novel", "Goodbye, Columbus and five short stories") joins that group, the
    rest becoming its subtitle: the shorter title is the title proper. Returns the groups, merged."""
    for ks in sorted((k for k in groups if k), key=len):
        if ks not in groups:
            continue
        head = best_form(groups[ks], lang=lang)["title_proper"]
        hf = re.sub(r"\W+", " ", fold(strip_article(head, lang))).strip()
        if len(hf) < 4:
            continue
        for kl in sorted(k for k in list(groups) if k and k != ks and k.startswith(ks)):
            moved = []
            for p in groups[kl]:
                t = strip_article(p["title_proper"], lang)
                if not re.sub(r"\W+", " ", fold(t)).strip().startswith(hf + " "):
                    continue
                n, i = len(hf.replace(" ", "")), 0  # the remainder as written: skip the head's letters
                while n and i < len(t):
                    if re.match(r"\w", fold(t[i])):
                        n -= 1
                    i += 1
                rest = re.sub(r"^[\s.,:;/=!-]+", "", t[i:]).strip()
                if rest:
                    moved.append({**p, "title_proper": head, "subtitle": p.get("subtitle") or rest,
                                  "cleaned": p["cleaned"] + [f"read \"{rest}\" as a subtitle"]})
            if moved:
                ids = {p["id"] for p in moved}
                groups[ks] = groups[ks] + moved
                groups[kl] = [p for p in groups[kl] if p["id"] not in ids]
                if not groups[kl]:
                    del groups[kl]
    return groups


# what follows the author in a byline: other people's roles ("Philip Roth. Aus d. Amerikan. von Kai Molvig",
# "Edwidge Danticat ; translated by ...")
CREDIT = re.compile(r"\s*(?:[;=/]|[.,]?\s+\b(?:aus|from the|translated|transl|übers|übersetzt|trad|traduc|traducción|"
                    r"tr\.|ed\.|edited|with an?|introd|foreword|preface|afterword|illustrat|read by|narrated|"
                    r"en|y|und|and)\b(?!\s+[A-Z][a-z]+\s*$)).*$", re.I)


def clean_byline(s, src):
    """One name as printed: "by", brackets, dates and others' credits removed; "Roth, Philip" turned
    round; "PHILIP ROTH" and "Philip. Roth" put right."""
    s = re.sub(r"\s+", " ", html.unescape(str(s or ""))).strip()
    s = re.sub(r"\[[^\]]*\]|\((?:by|ed\.?)\)", " ", s, flags=re.I)
    s = re.sub(r"^\s*(?:by|par|von|di|por|door|af)\s+", "", s, flags=re.I)
    s = CREDIT.sub("", s)
    s = re.sub(r",?\s*\(?\d{4}\s*-\s*(?:\d{4})?\)?\s*$", "", s)
    s = s.strip(" .,;:/")
    m = re.fullmatch(r"([^,]+),\s*([^,]+?)(?:,\s*(jr\.?|sr\.?|ii|iii))?", s, flags=re.I)
    if m:  # an inverted heading
        s = f"{m.group(2)} {m.group(1)}" + (f", {m.group(3)}" if m.group(3) else "")
    s = re.sub(r"\b([A-Z][a-z]{2,})\.\s", r"\1 ", s)  # "Philip. Roth"
    if s.isupper() and len(s) > 3:
        s = " ".join(w.capitalize() if len(w.strip(".")) > 1 else w for w in s.split())
    return re.sub(r"\s+", " ", s).strip(" .,;:/") or None


def byline(members, author_names):
    """The edition's byline: the name its records print for our author, voted (an LC record's statement
    of responsibility, 245 $c, copied from the title page, counts three times). Names that are not our
    author (a publisher, a translator, a co-author) are left out. None if no record gives one."""
    from f.booklist import bv_authors as BA
    votes = []
    for m in members:
        r, src = m["rec"], m["src"]
        if src == "wikidata":
            continue
        raw = r.get("author_names") or []
        if src == "lccat":
            c = [v for k, v in ((r.get("title_parts") or {}).get("245") or {}).get("subfields", []) if k == "c"]
            raw = c[:1] + list(raw)
        for x in raw:
            n = clean_byline(x, src)
            if n and any(BA.same_person(n, a) for a in author_names):
                votes.append((n, src, m["id"]))
                break
    if not votes:
        return None
    groups = {}
    for n, src, i in votes:
        groups.setdefault(" ".join(BA.fold(n)), []).append((n, src, i))
    w = lambda g: sum(WEIGHT.get(src, 1) for _, src, _ in g)  # noqa: E731
    key, g = sorted(groups.items(), key=lambda kv: (-w(kv[1]), kv[0]))[0]
    form = sorted(g, key=lambda x: (x[1] not in LIBRARY, -accents(x[0]), x[0].isupper(), x[0]))[0][0]
    return {"name": form, "key": key, "weight": w(g), "of": sum(w(x) for x in groups.values()),
            "sources": sorted(i for _, _, i in g),
            "others": sorted({n for k, x in groups.items() if k != key for n, _, _ in x})}


def exact_key(t):
    """A title's letters and digits, lower case, accents kept, no leading English article."""
    return re.sub(r"[\W_]+", "", re.sub(r"^(the|a|an)\s+", "", unicodedata.normalize("NFC", str(t or "")).lower()))


def name(ed, author_names):
    """The name record of one edition (from the edition hub build: members with records, golden values)."""
    golden_lang = (ed.get("golden") or {}).get("language", (None,))[0]
    isbn = (ed.get("isbns") or [None])[0]
    # 978-0 and 978-1 are the English-language groups: a vote here, though not proof of the language
    isbn_lang = W.isbn_language(isbn) or ("en" if isbn and isbn.startswith(("9780", "9781")) else None)
    ps0 = [parts(m, author_names) for m in ed["members"] if m["rec"].get("title")]
    lang = edition_language(ps0, golden_lang, isbn_lang)
    ps = [parts(m, author_names, lang) for m in ed["members"] if m["rec"].get("title")]
    ps = [p for p in ps if p["title_proper"]]
    if not ps:
        return None
    native = SCRIPT_OF.get(lang)
    in_script = [p for p in ps if native and p["script"] not in ("Latn", None)]
    romanised = [p for p in ps if native and p["script"] == "Latn"]
    pool = in_script or ps
    # the title in its own script may be in an LC record's 880 field
    if native and not in_script:
        for p in ps:
            v = p.get("vernacular")
            if v and v.get("title_proper"):
                pool = [{**p, **v, "id": p["id"] + "#880", "script": script(v["title_proper"]), "cleaned": []}]
                break
    groups = {}
    for p in pool:
        groups.setdefault(match_key(p["title_proper"], lang), []).append(p)
    groups = absorb(groups, lang)
    weight = lambda g: sum(WEIGHT.get(p["src"], 1) for p in g)  # noqa: E731
    ranked = sorted(groups.items(), key=lambda kv: (-weight(kv[1]), quality(kv[1], lang), kv[0] or ""))
    key, win = ranked[0]
    top = best_form(win, lang=lang)
    # subtitle: among the winning group's records
    subs = {}
    for p in win:
        if p.get("subtitle"):
            subs.setdefault(match_key(p["subtitle"], lang), []).append(p)
    sub, sub_from = None, []
    if subs:
        sk, sg = sorted(subs.items(), key=lambda kv: (-weight(kv[1]), kv[0] or ""))[0]
        if weight(sg) >= 2 or any(p["src"] in LIBRARY for p in sg):
            sub, sub_from = best_form(sg, "subtitle", lang)["subtitle"], [p["id"] for p in sg]
    kind = subtitle_kind(sub)
    lib = next((p for p in sorted(win, key=lambda p: p["id"]) if p["src"] in LIBRARY), None)
    nonfiling = lib["nonfiling"] if lib and lib["title_proper"] == top["title_proper"] else 0
    sort_title = top["title_proper"][nonfiling:] if nonfiling else strip_article(top["title_proper"], lang)
    rom = None
    work_key = match_key(ed["work"].get("title"), "en")
    # a Latin title that is the work's own title is the original's, not a romanisation
    romanised = [p for p in romanised if match_key(p["title_proper"], lang) != work_key
                 and match_key(p["title_proper"], "en") != work_key]
    if native and pool is not ps and romanised:
        rg = {}
        for p in romanised:
            rg.setdefault(match_key(p["title_proper"], lang), []).append(p)
        rk, rgrp = sorted(rg.items(), key=lambda kv: (-weight(kv[1]), kv[0] or ""))[0]
        rf = best_form(rgrp, lang=lang)
        rom = {"title": rf["title_proper"], "scheme": "ALA-LC" if any(p["src"] in LIBRARY for p in rgrp) else None,
               "sources": sorted(p["id"] for p in rgrp)}
    uniform = next((p["uniform"] for p in ps if p.get("uniform")), None)
    # translated: 041 $h names the original's language; a uniform title with a language ("Everyman.
    # Spanish") says so too; Open Library's translation_of names the original title
    orig_langs = sorted({x for p in ps for x in p.get("original_languages") or [] if x != lang})
    translated = bool(orig_langs) or bool(uniform and uniform["kind"] == "work" and uniform.get("language")) \
        or any(p.get("translation_of") for p in ps)
    translation_of = orig_langs[0] if orig_langs else None
    translators = sorted({t for p in ps for t in p.get("translators") or []})
    full = top["title_proper"] + (f": {sub}" if sub and kind == "title" else "")
    if top.get("part_number") or top.get("part_name"):
        full += ". " + ", ".join(x for x in (top.get("part_number"), top.get("part_name")) if x)
    return {
        "edition_id": ed["hub"].split(":", 1)[1], "work_id": ed["work"]["id"],
        "language": lang, "script": script(top["title_proper"]), "romanized": rom,
        "title_proper": top["title_proper"], "subtitle": sub, "subtitle_kind": kind,
        "part_number": top.get("part_number"), "part_name": top.get("part_name"),
        "alternative_title": top.get("alternative_title"),
        "parallel_titles": sorted({t for p in ps for t in p.get("parallel_titles") or []}),
        # other works in the same volume (an omnibus): from the chosen record
        "with_titles": top.get("with_titles") or [],
        "full_title": full, "sort_title": sort_title, "match_key": key, "casing": casing(top["title_proper"]),
        "uniform_title": uniform, "translation_of": translation_of, "translated": translated,
        "original_title": (uniform["title"] if uniform and uniform["kind"] == "work" and translated else
                           next((p["translation_of"] for p in ps if p.get("translation_of")
                                 and not re.fullmatch(r"OL\d+[WM]", str(p["translation_of"]))), None)),
        "romanized_only": (bool(native) and script(top["title_proper"]) == "Latn"
                           and match_key(top["title_proper"], "en") != work_key),
        # the edition carries the work's own title, not one in its language ("The Human Stain" in Chinese)
        # (accents count: French "Opération Shylock" is a French title, German "Operation Shylock" the work's own)
        "work_title_kept": bool(lang and lang != "en" and exact_key(top["title_proper"]) == exact_key(
            split_subtitle(ed["work"].get("title") or "")[0])),
        "translators": translators,
        "byline": byline(ed["members"], author_names),
        "variant_titles": sorted({(v["title"], v["kind"]) for p in ps for v in p.get("variants") or [] if v["title"]}),
        "chosen_from": top["id"], "subtitle_from": sub_from,
        "agreement": {"weight": weight(win), "of": sum(weight(g) for g in groups.values()), "groups": len(groups)},
        "sources": [{"id": p["id"], "src": p["src"], "title_proper": p["title_proper"], "subtitle": p.get("subtitle"),
                     "language": p["language"], "key": match_key(p["title_proper"], lang), "cleaned": p["cleaned"]}
                    for p in sorted(ps, key=lambda p: p["id"])],
        "other_titles": [{"title": best_form(g, lang=lang)["title_proper"], "weight": weight(g),
                          "sources": sorted(p["id"] for p in g)} for k, g in ranked[1:]],
    }
