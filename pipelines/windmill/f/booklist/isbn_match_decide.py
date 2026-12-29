# Decide, for each work, which Open Library work its ISBNs point to, and
# collect problems in Open Library worth proposing as corrections. No
# network: inputs are the ISBNdb searches and the ISBN -> work map.
import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher

AGREE = 0.6  # share of found ISBNs the top work needs


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"^(the|a|an) ", "", re.sub(r"[^a-z0-9 ]+", " ", s).strip())
    return re.sub(r"\s+", " ", s).strip()


def main(searches: list, isbn_works: dict) -> dict:
    proposals, corrections = [], {}
    for s in searches:
        eds = s.get("editions", [])
        votes, titles, isbns_by_work = Counter(), {}, {}
        for e in eds:
            w = isbn_works.get(e["isbn13"])
            if w:
                votes[w["work"]] += 1
                titles[w["work"]] = w
                isbns_by_work.setdefault(w["work"], []).append(e["isbn13"])
        n_found = sum(votes.values())
        years = sorted(str(e.get("date_published", ""))[:4] for e in eds
                       if re.match(r"\d{4}", str(e.get("date_published", ""))))
        current = s.get("current_ol")
        top, top_n = (votes.most_common(1)[0] if votes else (None, 0))
        share = top_n / n_found if n_found else 0
        if not eds:
            status = "no_isbndb_match"
        elif not n_found:
            status = "not_in_openlibrary"
        elif share < AGREE:
            status = "conflict"
        elif current == top:
            status = "confirmed"
        elif not current:
            status = "resolved"
        else:
            status = "replace"
        proposals.append({
            "k": "isbn::" + s["book_id"],
            "v": {"type": "match_proposal", "method": "isbn", "book_id": s["book_id"],
                  "work_id": s.get("work_id"), "title": s["title"], "author": s.get("author"),
                  "current_ol": current, "proposed_ol": top if status in ("confirmed", "resolved", "replace") else None,
                  "status": status, "share": round(share, 2),
                  "isbndb_hits": s.get("hits"), "editions_matched": len(eds), "isbns_in_ol": n_found,
                  "votes": [{"work": w, "isbns": c, "ol_title": titles[w].get("title"),
                             "edition_count": titles[w].get("edition_count"),
                             "sample_isbns": isbns_by_work[w][:5]} for w, c in votes.most_common(5)],
                  "earliest_isbndb_year": years[0] if years else None,
                  "decision": None}})

        # Proposed Open Library corrections.
        if len(votes) > 1:
            same = [w for w in votes if SequenceMatcher(None, norm(titles[w].get("title")), norm(s["title"])).ratio() >= 0.8]
            if len(same) > 1:
                key = "duplicate_works::" + "+".join(sorted(same))
                corrections[key] = {"kind": "duplicate_works", "works": sorted(same),
                                    "titles": {w: titles[w].get("title") for w in same},
                                    "evidence": f"editions of '{s['title']}' by {s.get('author')} are spread over these works"}
        if top and status in ("confirmed", "resolved", "replace"):
            olt = titles[top].get("title") or ""
            ed_titles = [e.get("title") for e in eds if isbn_works.get(e["isbn13"], {}).get("work") == top]
            if re.search(r"\((?:[^)]*\b(?:series|frontiers|classics|library|edition|books?)\b)[^)]*\)", olt, re.I):
                corrections[f"title_has_series::{top}"] = {
                    "kind": "title_has_series", "works": [top], "ol_title": olt,
                    "suggested_title": re.sub(r"\s*\(.*?\)\s*", " ", olt).strip(),
                    "evidence": "work title carries a series or edition name"}
            elif ed_titles and max(SequenceMatcher(None, norm(olt), norm(t)).ratio() for t in ed_titles) < 0.5:
                corrections[f"title_differs::{top}"] = {
                    "kind": "title_differs_from_editions", "works": [top], "ol_title": olt,
                    "edition_titles": sorted(set(ed_titles))[:5],
                    "evidence": f"work title differs from all {len(ed_titles)} matched editions; "
                                "fine if it is the original-language title, wrong otherwise"}
    return {"proposals": proposals,
            "corrections": [{"k": k, "v": {"type": "ol_correction", "status": "proposed", **v}}
                            for k, v in corrections.items()],
            "searches": [{"k": "search::" + s["book_id"], "v": {k: v for k, v in s.items()}} for s in searches]}
