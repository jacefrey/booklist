"""Read web pages through the vault: a page is fetched only when its saved copy is missing or older
than the endpoint's cache rule (config.yaml), at the source's crawl delay, and each read is saved as
it goes (rules for the saved copy in windmill/f/booklist/web_pages.py)."""
import time

import requests

from f.booklist import booklist_common as C
from f.booklist import vault_sources as V
from f.booklist import web_pages as W
import author_xref as AX

VAULT = "booklist.vault"


class Fetcher:
    """Pages of one source, at its crawl delay (seconds between requests)."""

    def __init__(self, delay):
        self.http = requests.Session()
        self.http.headers.update({"User-Agent": V.USER_AGENT})
        self.delay = delay
        self.last = 0.0

    def get(self, url):
        """(status or None, text, final url, headers)."""
        wait = self.last + self.delay - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            r = self.http.get(url, timeout=60)
        except requests.RequestException:
            self.last = time.time()
            return None, None, url, {}
        self.last = time.time()
        if r.status_code not in (200, 404):
            return None, None, r.url, {}
        headers = {k.lower(): v for k, v in r.headers.items()}
        text = r.text if r.status_code == 200 else None
        if text is not None and "pdf" in headers.get("content-type", ""):
            text = pdf_text(r.content)  # a press release published as a PDF: keep its text
            headers["x-converted-from"] = "application/pdf (pdftotext -layout)"
        return r.status_code, text, r.url, headers


def pdf_text(data):
    import subprocess
    out = subprocess.run(["pdftotext", "-layout", "-", "-"], input=data, capture_output=True, timeout=120)
    if out.returncode:
        raise ValueError("pdftotext failed: " + out.stderr.decode(errors="replace")[:200])
    return out.stdout.decode("utf-8", errors="replace")


def load(plan, fetcher, endpoint, max_age_days, stats, on_page=None):
    """plan: [(identifier, url)]. Returns {identifier: {status, text, url, final_url, fetched_at,
    response}}; stats counts cached, fetched, new, changed, failed. on_page(identifier, page) is
    called after each page, so a long read can save its results as it goes."""
    rule = AX.rule(endpoint)
    out = {}
    for n in range(0, len(plan), 100):
        part = plan[n:n + 100]
        latest = {d["identifier"]: d for d in AX.q(
            f"SELECT RAW d FROM {VAULT}.response AS d USE KEYS $k", {"k": [f"latest:{i}" for i, _ in part]})}
        for ident, url in part:
            prev = latest.get(ident)
            if C.fresh(prev, rule, max_age_days):
                doc = AX.q(f"SELECT RAW d FROM {VAULT}.response AS d USE KEYS $k", {"k": [prev["response"]]})
                if doc:
                    d = doc[0]
                    out[ident] = {"status": d["status"], "text": W.body(d), "url": d["url"],
                                  "final_url": d.get("final_url") or d["url"], "fetched_at": d["fetched_at"],
                                  "response": prev["response"]}
                    stats["cached"] += 1
                    if on_page:
                        on_page(ident, out[ident])
                    continue
            status, text, final, headers = fetcher.get(url)
            if status is None:
                stats["failed"] += 1
                continue
            stats["fetched"] += 1
            t = C.now()
            rk, doc = W.response_doc(ident, endpoint, url, final, status, text, headers, t)
            first = t
            if prev and prev.get("response") == rk:
                first = prev.get("changed_at", t)
            else:
                stats["changed" if prev else "new"] += 1
                AX.q(f"UPSERT INTO {VAULT}.response (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
                     {"docs": [{"k": rk, "v": doc}]})
            AX.q(f"UPSERT INTO {VAULT}.response (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
                 {"docs": [{"k": f"latest:{ident}", "v": {"type": "latest", "identifier": ident, "response": rk,
                                                          "status": status, "checked_at": t, "changed_at": first}}]})
            out[ident] = {"status": status, "text": text, "url": url, "final_url": final, "fetched_at": t,
                          "response": rk}
            if on_page:
                on_page(ident, out[ident])
    return out


def repack(ident, endpoint):
    """Move a page saved the old way (raw text in body, fingerprint on the raw text) to the new
    way. The old copy is removed once the new one and the pointer are written."""
    lt = AX.q(f"SELECT RAW d FROM {VAULT}.response AS d USE KEYS $k", {"k": [f"latest:{ident}"]})
    if not lt:
        return None
    old = AX.q(f"SELECT RAW d FROM {VAULT}.response AS d USE KEYS $k", {"k": [lt[0]["response"]]})
    if not old or old[0].get("body_gz") or old[0].get("body") is None:
        return None
    d = old[0]
    rk, doc = W.response_doc(ident, endpoint, d["url"], d["url"], d["status"], d["body"], {}, d["fetched_at"])
    AX.q(f"UPSERT INTO {VAULT}.response (KEY k, VALUE v) SELECT d.k, d.v FROM $docs AS d",
         {"docs": [{"k": rk, "v": doc}, {"k": f"latest:{ident}", "v": {**lt[0], "response": rk}}]})
    if rk != lt[0]["response"]:
        AX.q(f"DELETE FROM {VAULT}.response USE KEYS $k", {"k": [lt[0]["response"]]})
    return rk
