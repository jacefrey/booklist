# Saved copies of web pages (award archives and other sources read as HTML), kept in the vault
# as response satellites like the API answers, but compressed and fingerprinted on their content.
#
# A page is stored as it came (gzip, then base64, in body_gz), with the address asked for, the
# address it ended at, and the headers that say when it last changed. Its fingerprint is taken on
# a normalised copy (scripts, styles and per-render noise such as Drupal view IDs and image
# tokens removed), so rereading an unchanged page doesn't store a new copy.
import base64
import gzip
import hashlib
import re

HEADERS = ("last-modified", "etag", "content-type", "date")
NOISE = [
    re.compile(r"<script\b.*?</script>", re.S | re.I),
    re.compile(r"<style\b.*?</style>", re.S | re.I),
    re.compile(r"<noscript\b.*?</noscript>", re.S | re.I),
    re.compile(r"js-view-dom-id-[0-9a-f]+"),
    re.compile(r"([?&])itok=[\w-]+"),
    re.compile(r'\s(?:data-drupal-[\w-]+|nonce|data-once)="[^"]*"'),
    re.compile(r'\sid="[\w-]*--[0-9A-Za-z_-]{6,}"'),
]


def pack(text):
    return base64.b64encode(gzip.compress(text.encode("utf-8"), mtime=0)).decode("ascii")


def unpack(body_gz):
    return gzip.decompress(base64.b64decode(body_gz)).decode("utf-8")


def normalise(text):
    for rx in NOISE:
        text = rx.sub(lambda m: m.group(1) if rx.groups else "", text)
    return re.sub(r"\s+", " ", text).strip()


def fingerprint(status, text):
    return hashlib.sha1(f"{status}\n{normalise(text or '')}".encode("utf-8")).hexdigest()[:16]


def body(doc):
    """The page text of a stored response, whichever way it was stored."""
    if doc.get("body_gz"):
        return unpack(doc["body_gz"])
    return doc.get("body")


def response_doc(ident, endpoint, url, final_url, status, text, headers, fetched_at):
    h = {k: v for k, v in ((k, (headers or {}).get(k)) for k in HEADERS) if v}
    return (f"resp:{ident}:{fingerprint(status, text)}",
            {"type": "response", "identifier": ident, "scheme": ident.split(":", 1)[0], "endpoint": endpoint,
             "url": url, "final_url": final_url, "status": status, "fetched_at": fetched_at, "headers": h,
             "encoding": "gzip+base64", "bytes": len((text or "").encode("utf-8")),
             "fingerprint": "normalised html", "body_gz": pack(text) if text else None})
