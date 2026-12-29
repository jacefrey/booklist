# Helpers shared by the booklist scripts that run in Windmill and by the
# command-line tools in pipelines/ (which import them from here, so there is
# one copy). Nothing here opens a database connection: functions that read or
# write take the query function `q(statement, params)` of whoever calls them.
import hashlib
import html
import json
import re
import time
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from urllib.parse import quote

import requests

from f.booklist import name_match as NM

VAULT = "booklist.vault"
WDQ = "https://query.wikidata.org/sparql"

# decisions made by rules, not the owner: a rule's rerun never overrides the owner's call
AUTO_RULES = ("author_decide.", "work_decide.form_", "form_terms.wikidata")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(items):
    return hashlib.sha1(json.dumps(sorted(items)).encode()).hexdigest()[:12]


def content_hash(status, body):
    raw = body if isinstance(body, str) else json.dumps(body, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(f"{status}\n{raw}".encode()).hexdigest()[:16]


def fresh(latest, rule, max_age_days=None):
    """rule: the endpoint's cache policy, {max_age_days, not_found_days} (config.yaml `cache`)."""
    if not latest or not latest.get("checked_at") or latest.get("status") not in (200, 404):
        # a server error or a failed request is never an answer worth keeping
        return False
    days = rule["max_age_days"] if latest.get("status") == 200 else rule["not_found_days"]
    if max_age_days is not None:
        days = max_age_days
    age = datetime.now(timezone.utc) - datetime.fromisoformat(latest["checked_at"])
    return age <= timedelta(days=days)


LANG = {"eng": "en", "en": "en", "english": "en", "Q1860": "en", "fre": "fr", "fr": "fr", "french": "fr",
        "Q150": "fr", "fra": "fr", "hat": "ht", "ht": "ht", "Q33491": "ht", "spa": "es", "es": "es", "spanish": "es",
        "Q1321": "es", "deu": "de", "ger": "de", "de": "de", "Q188": "de", "ita": "it", "it": "it", "Q652": "it",
        "por": "pt", "pt": "pt", "Q5146": "pt", "dut": "nl", "nl": "nl", "Q7411": "nl", "jpn": "ja", "Q5287": "ja",
        "swe": "sv", "Q9027": "sv", "nor": "no", "nob": "no", "nno": "no", "Q9043": "no", "dan": "da", "Q9035": "da", "kor": "ko", "Q9176": "ko",
        "chi": "zh", "Q7850": "zh", "heb": "he", "Q9288": "he", "pol": "pl", "Q809": "pl", "tur": "tr", "Q256": "tr"}


def lang(x):
    return LANG.get(str(x or "").strip().lower()) or LANG.get(str(x or "").strip()) or (str(x).lower() if x else None)


def same_title(a, b):
    """Titles match after case, accents, punctuation, spacing and subtitles are set aside."""
    if not a or not b:
        return None

    def forms(t):
        t = html.unescape(str(t))
        out = [NM.norm_title(t), NM.norm_title(re.split(r"\s*(?::|\(|\[|\s[-\u2013\u2014]\s)", t)[0])]  # main title
        m = re.match(r"(.+?[.!?])\s", t + " ")
        if m and not ABBREV.search(m.group(1)) and len(m.group(1).split()) >= 2:
            out.append(NM.norm_title(m.group(1)))  # a first sentence, not "Mrs." or "Dr."
        return {x for x in out if x}

    xs, ys = forms(a), forms(b)
    if not xs or not ys:
        return None  # a title in a script we can't compare
    for x in xs:
        for y in ys:
            if x == y or x.replace(" ", "") == y.replace(" ", ""):
                return True
            short, long_ = sorted((x, y), key=len)
            # a subtitle run on without punctuation ("Portnoy's Complaint Special Archive Edition"), or
            # "Goodbye, Columbus and Five Short Stories": the shorter title starts the longer at a word
            # boundary and has two significant words, so "Night" is not "Nightwood" or "Night Train"
            words = [t for t in short.split() if t not in ("the", "a", "an")]
            if len(words) >= 2 and len(short) >= 8 and long_.startswith(short + " "):
                return True
    return False


def title_related(a, b):
    """Looser than same_title, for checking a link we already hold (an item found by its Open Library
    ID or linked by us): one title, normalised, contains the other as whole words, with plural endings
    set aside ("Pinocchio" in "The Adventures of Pinocchio"; "The Night in Question" for "The Night in
    Questions"), and at least four letters long; or the whole titles differ by a letter or two ("Tokias"
    for "Toklas"). "Night" is still not "Nightwood"."""
    m = same_title(a, b)
    if m is not False:
        return m

    def forms(t):
        t = html.unescape(str(t))
        out = {NM.norm_title(t), NM.norm_title(re.sub(r"[:;/]", " ", t))}
        return {" ".join(w.rstrip("s") for w in x.split()) for x in out if x}

    for x in forms(a):
        for y in forms(b):
            short, long_ = sorted((x, y), key=len)
            if len(short.replace(" ", "")) >= 4 and f" {short} " in f" {long_} ":
                return True
            if len(short) >= 12 and SequenceMatcher(None, x, y).ratio() >= 0.93:
                return True
    return False


ABBREV = re.compile(r"(?:^|\s)(mr|mrs|ms|dr|st|jr|sr|no|vol|pt|ch|[a-z])\.$", re.I)


def sparql(q, name, query, http, rule, max_age_days=None):
    """A Wikidata query result, stored as a response satellite under wdq:<name>."""
    ident = f"wdq:{name}"
    latest = q(f"SELECT RAW d FROM {VAULT}.response AS d USE KEYS $k", {"k": [f"latest:{ident}"]})
    if latest and fresh(latest[0], rule, max_age_days):
        b = q(f"SELECT RAW d.body FROM {VAULT}.response AS d USE KEYS $k", {"k": [latest[0]["response"]]})
        if b:
            return b[0]
    r = None
    for attempt in range(4):
        try:
            r = http.post(WDQ, data={"query": query}, timeout=120)
        except requests.RequestException:  # a dropped connection: wait and retry
            time.sleep(10 * (attempt + 1))
            continue
        if r.status_code == 200:
            break
        time.sleep(10 * (attempt + 1))
    if r is None:
        raise RuntimeError(f"Wikidata query {name} failed")
    r.raise_for_status()
    body = [{k: v["value"] for k, v in row.items()} for row in r.json()["results"]["bindings"]]
    rk, t = f"resp:{ident}:{content_hash(200, body)}", now()
    q(f"UPSERT INTO {VAULT}.response (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d", {"docs": [
        {"k": rk, "v": {"type": "response", "identifier": ident, "scheme": "wdq", "endpoint": "wdq:sparql",
                        "url": WDQ + "?query=" + quote(query), "status": 200, "fetched_at": t, "body": body}},
        {"k": f"latest:{ident}", "v": {"type": "latest", "identifier": ident, "response": rk, "status": 200,
                                       "checked_at": t, "changed_at": t}}]})
    time.sleep(1)
    return body
