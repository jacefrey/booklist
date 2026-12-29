# Fetch Library of Congress name authority records (MARC XML) for candidate
# LCCNs, through the API cache (endpoint lc:name, collection raw.loc). Each
# record is cut to what we use: heading (100), variants (400), dates (046),
# cited sources (670, which name the author's works) and links to other
# authorities (024: ISNI, VIAF, Wikidata ...).
import re
import time

import requests

from f.booklist.api_cache import Cache

USER_AGENT = "booklist/0.1 (open-source reading-list builder)"
ENDPOINT = "lc:name"


def fields(xml, tag):
    out = []
    for f in re.findall(rf'<marcxml:datafield[^>]*tag="{tag}"[^>]*>(.*?)</marcxml:datafield>', xml, re.S):
        out.append({c: re.sub(r"\s+", " ", v).strip()
                    for c, v in re.findall(r'<marcxml:subfield code="(\w)">(.*?)</marcxml:subfield>', f, re.S)})
    return out


def parse(xml):
    text = lambda f: " ".join(v for k, v in f.items() if k.isalpha())
    return {"heading": " ".join(text(f) for f in fields(xml, "100")),
            "variants": [text(f) for f in fields(xml, "400")],
            "dates": [text(f) for f in fields(xml, "046")],
            "sources": [text(f) for f in fields(xml, "670")],
            "ids": {f.get("2"): f.get("a") for f in fields(xml, "024") if f.get("2") and f.get("a")}}


def wanted(searches, max_candidates):
    return sorted({h["lccn"] for s in searches.values() if len(s["candidates"]) <= max_candidates
                   for h in s["candidates"]})


def main(searches: dict, cached: list = None, policy: str = None, plan_only: bool = False,
         max_age_days: int = None, max_candidates: int = 5, min_interval_s: float = 1.0):
    """searches: loc_name_search's by_name. Names with more than max_candidates LC
    people (very common names) are skipped."""
    lccns = wanted(searches, max_candidates)
    c = Cache(ENDPOINT, cached, policy, max_age_days)
    if plan_only:
        return [c.key(x) for x in lccns]
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    records, last = {}, 0.0
    for x in lccns:
        d = c.get(x)
        if d is None:
            wait = last + min_interval_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            url = f"https://id.loc.gov/authorities/names/{x}.marcxml.xml"
            try:
                r = s.get(url, timeout=60)
            except requests.RequestException:
                continue
            if r.status_code not in (200, 404):
                continue
            d = c.put(x, r.status_code, parse(r.text) if r.status_code == 200 else None, url=url)
        if d["status"] == 200:
            records[x] = d["body"]
    return {"records": records, "cache": c.new, "stats": c.stats()}
