"""Load a Book Master v2 workbook into Capella, then build core from it.

Each row of each tab goes into raw.master_v2 as it is, keyed by tab and
row ID; then the Windmill flow f/booklist/master_v2_build_core merges them
into core. Both steps run in Windmill, so Capella's password never leaves
it. Safe to re-run: raw rows are replaced, core is merged.

    python pipelines/load_master_v2.py --xlsx MASTER_V2.xlsx [--dry-run]

The workbook is the Master v2 Google Sheet exported as .xlsx. It holds no
reading history; keep it outside the repo all the same. WINDMILL_TOKEN as
for deploy.py.
"""

import argparse
import json
import math
import os
from pathlib import Path

import pandas as pd
import requests
import yaml

HERE = Path(__file__).resolve().parent
WINDMILL_API = "https://app.windmill.dev/api"

# tab -> column whose value makes the row's key (None: the row number)
TABS = {
    "books": "book_id",
    "out_of_scope": "book_id",
    "review_queue": "book_id",
    "sources": "source",
    "appearances": None,
    "aliases": None,
}
RENAME = {"decision (ok / replace / not-in-OL)": "decision"}

UPSERT = """UPSERT INTO booklist.`raw`.master_v2 (KEY k, VALUE v)
SELECT d.k, d.v FROM $docs AS d"""


def clean(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v.item() if hasattr(v, "item") else v


def rows(xlsx):
    tabs = pd.read_excel(xlsx, sheet_name=list(TABS))
    for tab, key_col in TABS.items():
        df = tabs[tab].rename(columns=RENAME)
        for i, rec in enumerate(df.to_dict("records")):
            rec = {k: clean(v) for k, v in rec.items()}
            key = rec[key_col] if key_col else i + 1
            yield {"k": f"{tab}::{key}", "v": {"tab": tab, "row": i + 2, **rec}}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--xlsx", required=True, type=Path)
    ap.add_argument("--batch", type=int, default=1000)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = yaml.safe_load((HERE / "config.yaml").read_text())["windmill"]
    w = f"{WINDMILL_API}/w/{cfg['workspace']}"
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {os.environ.get('WINDMILL_TOKEN') or 'set-by-proxy'}"

    docs = list(rows(args.xlsx))
    keys = [d["k"] for d in docs]
    assert len(keys) == len(set(keys)), "duplicate row keys"
    counts = pd.Series([k.split("::")[0] for k in keys]).value_counts()
    print("rows:", counts.to_dict(), "total", len(docs))
    if args.dry_run:
        return

    for i in range(0, len(docs), args.batch):
        batch = docs[i:i + args.batch]
        r = s.post(f"{w}/jobs/run_wait_result/p/{cfg['resource'].rsplit('/', 1)[0]}/capella_query",
                   json={"capella": f"$res:{cfg['resource']}", "statement": UPSERT,
                         "params": {"docs": batch}}, timeout=300)
        if r.status_code != 200:
            raise SystemExit(f"batch at {i}: HTTP {r.status_code}: {r.text[:500]}")
        print(f"  raw rows {i + 1}-{i + len(batch)}: stored")

    r = s.post(f"{w}/jobs/run_wait_result/f/f/{cfg['folder']}/master_v2_build_core",
               json={}, timeout=600)
    if r.status_code != 200:
        raise SystemExit(f"build_core: HTTP {r.status_code}: {r.text[:1000]}")
    print("build_core: done", json.dumps(r.json())[:200])


if __name__ == "__main__":
    main()
