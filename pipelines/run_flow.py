"""Run a Windmill flow from windmill/ outside Windmill, for bootstrapping.

Python steps run here, by importing the script and calling main(); this is
where the slow work against outside APIs happens, without using Windmill
executions. Steps that call f/booklist/capella_query are sent to Windmill as
single jobs, so the database password never leaves it; large `docs` and
`links` lists are split into batches. Input expressions are evaluated with
Node, as Windmill does.

    python pipelines/run_flow.py f/booklist/author_master [--args '{"x": 1}']

Needs WINDMILL_TOKEN (or the session's network secret) for the database
steps. A `$var:` input is read from Windmill, except secret variables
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
            args[name] = v
        else:
            args[name] = js(t["expr"], ctx)
    return args


def variable(path):
    r = session.get(f"{WM}/variables/get_value/{path}", timeout=60)
    r.raise_for_status()
    return r.json()


def capella(args):
    params = args.get("params") or {}
    key = next((k for k in SPLIT if isinstance(params.get(k), list) and len(params[k]) > BATCH), None)
    batches = ([{**params, key: params[key][i:i + BATCH]} for i in range(0, len(params[key]), BATCH)]
               if key else [params])
    rows = []
    for p in batches:
        for attempt in range(3):
            r = session.post(f"{WM}/jobs/run_wait_result/p/{CAPELLA_QUERY}",
                             json={**args, "params": p}, timeout=600)
            if r.status_code == 200:
                break
            if attempt == 2 or r.status_code < 500:
                raise SystemExit(f"capella_query failed: HTTP {r.status_code}: {r.text[:1500]}")
            time.sleep(10)
        rows += r.json() or []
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
            where = "Windmill"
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
    a = ap.parse_args()
    out = run(a.flow, json.loads(a.args))
    print(json.dumps(out)[:500])


if __name__ == "__main__":
    sys.exit(main())
