"""Run a Windmill flow from windmill/ outside Windmill, for bootstrapping.

Python steps run here, by importing the script and calling main() (a step
given the Capella resource gets this run's query function instead); this is
where the slow work against outside APIs happens, without using Windmill
executions. Steps that call f/booklist/capella_query go to the cluster's
Data API (HTTPS; config.yaml `data_api`), logged in by this session's
network proxy as the bootstrap database user, so the password never passes
through here. With --db windmill they are sent to Windmill as single jobs
instead. Large `docs`, `links` and `keys` lists are split into batches.
Input expressions are evaluated with Node, as Windmill does.

    python pipelines/run_flow.py f/booklist/author_master [--args '{"x": 1}']

Needs the session's network secrets (or WINDMILL_TOKEN and CAPELLA_API_KEY):
the Capella Management API finds the Data API address; Windmill holds the
variables. A `$var:` input is read from Windmill, except secret variables
(config.yaml `secret_variables`), which get a placeholder: this session's
network proxy adds those keys itself (ISBNdb).
"""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests
import yaml

HERE = Path(__file__).resolve().parent
CFG = yaml.safe_load((HERE / "config.yaml").read_text())
ROOT = HERE / CFG["windmill"]["source_dir"]
WM = f"https://app.windmill.dev/api/w/{CFG['windmill']['workspace']}"
CAPELLA_QUERY = "f/booklist/capella_query"
CAPELLA_RESOURCE = "f/booklist/capella"
SPLIT = ("docs", "links", "keys")  # long lists go in batches (Windmill caps results at 2 MB)
BATCH = 1000

SECRETS = {v["path"] for v in CFG["windmill"].get("secret_variables", [])}
sys.path.insert(0, str(ROOT))  # scripts import each other as f.booklist.<name>

session = requests.Session()
session.headers["Authorization"] = f"Bearer {os.environ.get('WINDMILL_TOKEN') or 'set-by-proxy'}"


def js(expr, ctx):
    code = ("const c=JSON.parse(require('fs').readFileSync(0,'utf8'));"
            "const {flow_input, results}=c;"
            f"process.stdout.write(JSON.stringify(({expr}) ?? null));")
    out = subprocess.run(["node", "-e", code], input=json.dumps(ctx), capture_output=True,
                         text=True, check=True)
    return json.loads(out.stdout)


def inputs(transforms, ctx, remote):
    args = {}
    for name, t in (transforms or {}).items():
        if t["type"] == "static":
            v = t.get("value")
            if isinstance(v, str) and v.startswith("$var:") and not remote:
                path = v[len("$var:"):]
                v = "proxy-injected" if path in SECRETS else variable(path)
            elif v == "$res:" + CAPELLA_RESOURCE and not remote:
                # a Python step that queries the cluster itself: here it gets this run's query function
                v = {"query": lambda statement, params=None: capella({"statement": statement, "params": params})}
            args[name] = v
        else:
            args[name] = js(t["expr"], ctx)
    return args


def variable(path):
    r = session.get(f"{WM}/variables/get_value/{path}", timeout=60)
    r.raise_for_status()
    return r.json()


def data_api_host():
    """The cluster's Data API address, from the Capella Management API."""
    c = CFG["capella"]
    api = requests.Session()
    api.headers["Authorization"] = f"Bearer {os.environ.get('CAPELLA_API_KEY') or 'set-by-proxy'}"
    base = "https://cloudapi.cloud.couchbase.com/v4/organizations"
    get = lambda url: api.get(url, timeout=60).json()["data"]
    o = f"{base}/{get(base)[0]['id']}"
    p = f"{o}/projects/" + next(x["id"] for x in get(f"{o}/projects") if x["name"] == c["project"])
    k = f"{p}/clusters/" + next(x["id"] for x in get(f"{p}/clusters") if x["name"] == c["cluster"]["name"])
    d = api.get(f"{k}/dataAPI", timeout=60).json()
    if not d.get("enabled"):
        raise SystemExit("the cluster's Data API is off: set data_api in config.yaml and deploy, or use --db windmill")
    return d["connectionString"].rstrip("/")


def query_direct(statement, params):
    body = {"statement": statement, "timeout": "600s",
            **{f"${k}": v for k, v in (params or {}).items()}}
    for attempt in range(3):
        try:
            r = session.post(f"{DB['host']}/_p/query/query/service", json=body, timeout=700,
                             headers={"Authorization": None, "Accept": "application/json"})
        except requests.RequestException as e:
            r = e
        if not isinstance(r, Exception) and r.status_code < 500:
            break
        if attempt == 2:
            raise SystemExit(f"Data API query failed: {getattr(r, 'text', r)!s:.1500}")
        time.sleep(10)
    out = r.json() if r.content else {}
    if r.status_code != 200 or out.get("status") != "success":
        raise SystemExit(f"Data API query failed: HTTP {r.status_code}: {json.dumps(out.get('errors') or r.text)[:1500]}")
    return out.get("results") or []


def query_windmill(args, params):
    for attempt in range(3):
        r = session.post(f"{WM}/jobs/run_wait_result/p/{CAPELLA_QUERY}",
                         json={**args, "params": params}, timeout=600)
        if r.status_code == 200:
            return r.json() or []
        if attempt == 2 or r.status_code < 500:
            raise SystemExit(f"capella_query failed: HTTP {r.status_code}: {r.text[:1500]}")
        time.sleep(10)


DB = {"via": "data-api", "host": None}


def capella(args):
    params = args.get("params") or {}
    key = next((k for k in SPLIT if isinstance(params.get(k), list) and len(params[k]) > BATCH), None)
    batches = ([{**params, key: params[key][i:i + BATCH]} for i in range(0, len(params[key]), BATCH)]
               if key else [params])
    rows = []
    for p in batches:
        rows += (query_direct(args["statement"], p) if DB["via"] == "data-api"
                 else query_windmill(args, p))
    return rows


def local(path, args):
    f = ROOT / (path + ".py")
    spec = importlib.util.spec_from_file_location(path.replace("/", "_"), f)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.main(**args)


def run(path, flow_input):
    flow = yaml.safe_load((ROOT / (path + ".flow") / "flow.yaml").read_text())
    props = (flow.get("schema") or {}).get("properties") or {}
    fi = {k: v["default"] for k, v in props.items() if "default" in v}
    fi.update(flow_input or {})
    results = {}
    for m in flow["value"]["modules"]:
        v = m["value"]
        t0 = time.time()
        ctx = {"flow_input": fi, "results": results}
        if v["type"] == "script" and v["path"] == CAPELLA_QUERY:
            out = capella(inputs(v.get("input_transforms"), ctx, remote=True))
            where = "Data API" if DB["via"] == "data-api" else "Windmill"
        elif v["type"] == "script":
            out = local(v["path"], inputs(v.get("input_transforms"), ctx, remote=False))
            where = "here"
        elif v["type"] == "flow":
            out = run(v["path"], inputs(v.get("input_transforms"), ctx, remote=False))
            where = "subflow"
        else:
            raise SystemExit(f"step {m['id']}: type {v['type']} isn't supported here")
        results[m["id"]] = out
        size = len(out) if isinstance(out, (list, dict)) else ""
        stats = f" cache {out['stats']}" if isinstance(out, dict) and "stats" in out else ""
        print(f"  {path} / {m['id']}: {where}, {time.time() - t0:.0f}s, {size}{stats}", flush=True)
    return results[flow["value"]["modules"][-1]["id"]]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("flow", help="flow path, e.g. f/booklist/author_master")
    ap.add_argument("--args", default="{}", help="flow input as JSON")
    ap.add_argument("--db", choices=["data-api", "windmill"], default="data-api",
                    help="where database steps run (default: the cluster's Data API)")
    a = ap.parse_args()
    DB["via"] = a.db
    if a.db == "data-api":
        DB["host"] = data_api_host()
    out = run(a.flow, json.loads(a.args))
    print(json.dumps(out)[:500])


if __name__ == "__main__":
    sys.exit(main())
