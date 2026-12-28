"""Open Library lookups: verify recorded IDs, follow redirects, re-search.

Every step reads and writes JSON/CSV files in a cache directory, so the
rate-limited API calls only have to be made once:

    verify.json         search docs for every work ID recorded in the source
    redirects.json      merged work ID -> current work ID (null if unresolved)
    todo.csv            source rows whose recorded ID is missing or doesn't match
    rematch.json        title+author re-search results for todo.csv
    pass3.json          last-chance search (spelling fixes, translated titles)
    subjects_extra.json subjects for works whose search doc had none
"""

import json
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from . import workbook as wbk
from .match import strip_accents, verdict

USER_AGENT = "booklist/0.1 (open-source reading-list builder; https://openlibrary.org/developers/api)"
BASE = "https://openlibrary.org"

VERIFY_FIELDS = ("key,title,subtitle,author_name,author_key,first_publish_year,edition_count,language,"
                 "subject,ratings_count,readinglog_count,want_to_read_count,already_read_count,id_wikidata")
SEARCH_FIELDS = ("key,title,subtitle,author_name,author_key,first_publish_year,edition_count,language,"
                 "id_wikidata,readinglog_count")
PASS3_FIELDS = ("key,title,subtitle,author_name,first_publish_year,edition_count,language,id_wikidata,"
                "readinglog_count,editions,editions.title,editions.language")


# ---------- HTTP ----------

def get_json(url, timeout=60, retries=4, backoff=4):
    """GET a JSON document, retrying with linear backoff. Returns None on failure."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except Exception as e:  # network errors, 5xx, bad JSON
            if attempt == retries - 1:
                print("  failed:", url, e, flush=True)
            else:
                time.sleep(backoff * (attempt + 1))
    return None


def search(params, fields, limit):
    url = f"{BASE}/search.json?" + urllib.parse.urlencode({**params, "fields": fields, "limit": limit})
    r = get_json(url)
    return None if r is None else r["docs"]


def get_work(work_id):
    return get_json(f"{BASE}/works/{work_id}.json", timeout=30, retries=1)


def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _dump(obj, path):
    with open(path, "w") as f:
        json.dump(obj, f)


# ---------- step 1: verify recorded work IDs ----------

def recorded_ids(awards):
    return sorted(set(awards[wbk.OLID].dropna().astype(str).str.strip()))


def verify(workbook_path, cache, extra_ids=()):
    """Fetch search docs for every recorded work ID (and extra_ids) into verify.json.

    IDs that search doesn't return (merged, deleted) get a works-API stub:
    {"_works_api": "/type/redirect", "location": ...}.
    """
    out = Path(cache) / "verify.json"
    res = _load(out, {})
    ids = recorded_ids(wbk.read_awards(workbook_path)) + list(extra_ids)
    works = sorted({i for i in ids if i.endswith("W") and i not in res})
    print("work ids to verify:", len(works))
    for i in range(0, len(works), 100):
        chunk = works[i:i + 100]
        q = "key:(" + " OR ".join(f"/works/{k}" for k in chunk) + ")"
        docs = search({"q": q}, VERIFY_FIELDS, 200) or []
        for doc in docs:
            res[doc["key"].split("/")[-1]] = doc
        time.sleep(1)
    missing = [k for k in works if k not in res]
    print("missing from search:", len(missing))
    for k in missing:
        x = get_work(k)
        res[k] = ({"_works_api": x.get("type", {}).get("key"), "location": x.get("location"),
                   "title": x.get("title")} if x else {"_error": "not found"})
        time.sleep(0.5)
    _dump(res, out)
    return res


# ---------- step 2: follow redirects ----------

def resolve_redirects(cache, max_hops=5):
    """Map each redirected work ID in verify.json to its current work ID."""
    ver = _load(Path(cache) / "verify.json", {})
    red = _load(Path(cache) / "redirects.json", {})
    for k, v in ver.items():
        if v.get("_works_api") != "/type/redirect" or k in red:
            continue
        loc, hops, target = v.get("location"), 0, None
        while loc and hops < max_hops:
            target = loc.split("/")[-1]
            x = get_work(target)
            if x is None:
                target = None
                break
            if x.get("type", {}).get("key") == "/type/redirect":
                loc, hops = x.get("location"), hops + 1
            else:
                break
        red[k] = target
        time.sleep(0.3)
    _dump(red, Path(cache) / "redirects.json")
    print("redirects resolved:", sum(1 for t in red.values() if t), "of", len(red))
    return red


def verify_redirect_targets(workbook_path, cache):
    """Add search docs for redirect targets to verify.json."""
    red = _load(Path(cache) / "redirects.json", {})
    return verify(workbook_path, cache, extra_ids=[t for t in red.values() if t])


# ---------- step 3: check recorded IDs (offline) ----------

def check(workbook_path, cache):
    """Judge each source row's recorded ID against the cached Open Library doc.

    Returns a DataFrame indexed by source key with columns
    status (verified / verified:script / verified:redirect / todo),
    work_id (accepted work ID or None) and reason (why it needs re-searching).
    Writes the rows needing a re-search to todo.csv.
    """
    ver = _load(Path(cache) / "verify.json", {})
    red = _load(Path(cache) / "redirects.json", {})
    awards = wbk.read_awards(workbook_path)
    out = {}
    for r in awards.drop_duplicates(wbk.KEY).itertuples(index=False):
        row = dict(zip(awards.columns, r))
        k, t, a, o = row[wbk.KEY], row["Title"], row["Author"], row[wbk.OLID]
        if pd.isna(o):
            out[k] = ("todo", None, "no_id", t, a)
            continue
        o = str(o).strip()
        if not o.endswith("W"):
            out[k] = ("todo", None, "edition_id", t, a)
            continue
        d = ver.get(o, {})
        if "key" in d:
            v = verdict(t, a, d)
            out[k] = (("verified" if v == "ok" else "verified:script"), o, "") if v.startswith("ok") \
                else ("todo", None, "bad:" + v)
        elif d.get("_works_api") == "/type/redirect" and red.get(o) and "key" in ver.get(red[o], {}):
            v = verdict(t, a, ver[red[o]])
            out[k] = ("verified:redirect", red[o], "") if v.startswith("ok") \
                else ("todo", None, "redirect:" + v)
        else:
            out[k] = ("todo", None, "not_found")
        out[k] = out[k][:3] + (t, a)
    for r in wbk.read_ap_additions(workbook_path).itertuples(index=False):
        row = dict(zip([wbk.KEY, "Title", "Author"], r[:3]))
        out.setdefault(row[wbk.KEY], ("todo", None, "ap_missing", row["Title"], row["Author"]))
    df = pd.DataFrame.from_dict(out, orient="index", columns=["status", "work_id", "reason", "title", "author"])
    df.index.name = "key"
    todo = df[df.status == "todo"][["title", "author", "reason"]]
    todo.to_csv(Path(cache) / "todo.csv")
    print("checked:", df.status.value_counts().to_dict())
    return df


# ---------- step 4: re-search by title and author ----------

def _candidate(title, author, d, v=None, **extra):
    return {"id": d["key"].split("/")[-1], "title": d.get("title"), **extra,
            "authors": d.get("author_name", [])[:3], "fpy": d.get("first_publish_year"),
            "eds": d.get("edition_count", 0), "rl": d.get("readinglog_count", 0),
            "wd": d.get("id_wikidata"), "v": v or verdict(title, author, d)}


def _best(cands):
    ok = [c for c in cands if c["v"] == "ok"] or [c for c in cands if c["v"] == "ok?:script"]
    return (max(ok, key=lambda c: (c["eds"], c["rl"])) if ok else None), len(ok)


def rematch(cache, workers=4):
    """Search Open Library by title+author for every row in todo.csv (resumable)."""
    out = Path(cache) / "rematch.json"
    todo = pd.read_csv(Path(cache) / "todo.csv").drop_duplicates("key")
    done = _load(out, {})
    lock = threading.Lock()

    def work(row):
        t, au = str(row.title), str(row.author)
        docs = search({"title": t, "author": au}, SEARCH_FIELDS, 15)
        if docs is not None and not any(verdict(t, au, d).startswith("ok") for d in docs):
            docs = (docs or []) + (search({"q": f"{t} {au}"}, SEARCH_FIELDS, 15) or [])
        cands = [_candidate(t, au, d) for d in docs or []]
        best, n_ok = _best(cands)
        with lock:
            done[row.key] = {"best": best, "n_ok": n_ok, "cands": cands[:6], "err": docs is None}
            if len(done) % 25 == 0:
                _dump(done, out)
                print(len(done), flush=True)

    rows = [r for r in todo.itertuples(index=False) if r.key not in done or done[r.key].get("err")]
    print("to re-search:", len(rows), flush=True)
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, rows))
    _dump(done, out)
    return done


# ---------- step 5: last-chance search ----------

def pass3(cache, workers=4):
    """Retry rows rematch couldn't place: fix known source misspellings, search
    "title surname", and also accept a work whose first edition title matches
    (catches translations whose work title is in the original language)."""
    out = Path(cache) / "pass3.json"
    todo = pd.read_csv(Path(cache) / "todo.csv").drop_duplicates("key").set_index("key")
    rem = _load(Path(cache) / "rematch.json", {})
    keys = [k for k in todo.index if not (rem.get(k) or {}).get("best")]
    t = todo.loc[keys, ["title", "author"]].copy()
    t["author"] = t.author.replace(wbk.AUTHOR_FIXES)
    for src_title, (title, author) in wbk.SEARCH_FIXES.items():
        m = t.title == src_title
        t.loc[m, "title"] = title
        if author:
            t.loc[m, "author"] = author
    res = {}
    lock = threading.Lock()

    def work(item):
        key, row = item
        sur = str(row.author).split()[-1]
        docs = search({"q": f"{row.title} {strip_accents(sur)}"}, PASS3_FIELDS, 10) or []
        cands = []
        for d in docs:
            eds = d.get("editions", {}).get("docs", [])
            et = eds[0].get("title") if eds else None
            v = verdict(row.title, row.author, d)
            v2 = verdict(row.title, row.author, {**d, "title": et, "subtitle": None}) if et else "none"
            vv = v if v.startswith("ok") else (v2 if v2.startswith("ok") else v)
            cands.append(_candidate(row.title, row.author, d, vv, ed_title=et))
        best, _ = _best(cands)
        with lock:
            res[key] = {"title": row.title, "author": row.author, "best": best, "cands": cands[:5]}

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, t.iterrows()))
    _dump(res, out)
    print("resolved", sum(1 for v in res.values() if v["best"]), "of", len(res))
    return res


# ---------- step 6: subjects for form classification ----------

def fetch_subjects(cache, work_ids):
    """Fetch work-level subjects for IDs with no subjects in verify.json."""
    out = Path(cache) / "subjects_extra.json"
    ver = _load(Path(cache) / "verify.json", {})
    extra = _load(out, {})
    todo = [k for k in work_ids if not (ver.get(k) or {}).get("subject") and k not in extra]
    print("works needing subjects:", len(todo))
    for i, k in enumerate(todo, 1):
        x = get_work(k)
        extra[k] = (x or {}).get("subjects") or []
        if i % 50 == 0:
            _dump(extra, out)
        time.sleep(0.3)
    _dump(extra, out)
    return extra
