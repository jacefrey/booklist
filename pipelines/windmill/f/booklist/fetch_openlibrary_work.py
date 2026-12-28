# Fetch one Open Library work as JSON. A 404 is returned as a result, not
# raised, so the flow can queue it for review.
# DRAFT: not yet run.
import requests

USER_AGENT = (
    "booklist/0.1 (open-source reading-list builder; "
    "https://openlibrary.org/developers/api)"
)


def main(work_id: str) -> dict:
    url = f"https://openlibrary.org/works/{work_id}.json"
    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
    if r.status_code not in (200, 404):
        r.raise_for_status()
    try:
        body = r.json()
    except ValueError:
        body = None
    return {"work_id": work_id, "url": url, "status": r.status_code, "body": body}
