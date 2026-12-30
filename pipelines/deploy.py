"""Create or update booklist's Capella database and Windmill workspace.

Reads pipelines/config.yaml and the windmill/ folder, then brings both
services to match them through their REST APIs. Safe to re-run: anything
that already exists is left alone or updated in place.

    python pipelines/deploy.py                 # apply
    python pipelines/deploy.py --dry-run       # show what would change
    python pipelines/deploy.py --only windmill # one service

API tokens come from the environment, never from files in the repo:
    CAPELLA_API_KEY   Capella Management API key (Organization Owner)
    WINDMILL_TOKEN    Windmill user token for the workspace
In a session whose network proxy adds these credentials itself, any
placeholder value works.

The database password for Windmill is generated here and sent straight to
Capella and to a Windmill secret variable. It is never printed or written
to disk.
"""

import argparse
import json
import base64
import os
import secrets
import sys
import time
from pathlib import Path

import requests
import yaml

HERE = Path(__file__).resolve().parent
CAPELLA_API = "https://cloudapi.cloud.couchbase.com"
WINDMILL_API = "https://app.windmill.dev/api"


def log(msg):
    print(msg, flush=True)


class Api:
    def __init__(self, base, token, dry_run):
        self.base = base
        self.dry_run = dry_run
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token}"

    def call(self, method, path, ok=(200, 201, 202, 204), write=False, **kw):
        if write and self.dry_run:
            log(f"    (dry run) {method} {path}")
            return None
        r = self.s.request(method, self.base + path, timeout=60, **kw)
        if r.status_code not in ok:
            raise SystemExit(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            return r.text

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body, **kw):
        return self.call("POST", path, write=True, json=body, **kw)


# ---------------------------------------------------------------- Capella


def capella(cfg, api, wm):
    c = cfg["capella"]
    log("Capella")

    org = api.get("/v4/organizations")["data"][0]["id"]
    o = f"/v4/organizations/{org}"

    projects = api.get(f"{o}/projects", params={"perPage": 100})["data"]
    project = next((p["id"] for p in projects if p["name"] == c["project"]), None)
    if project:
        log(f"  project {c['project']}: exists")
    else:
        log(f"  project {c['project']}: creating")
        r = api.post(f"{o}/projects", {"name": c["project"]})
        project = r and r["id"]
    if not project:
        return log("  (dry run stops here: the project doesn't exist yet)")
    p = f"{o}/projects/{project}"

    cl = c["cluster"]
    free = cl.get("tier", "free") == "free"
    clusters = api.get(f"{p}/clusters", params={"perPage": 100})["data"]
    cluster = next((x for x in clusters if x["name"] == cl["name"]), None)
    if cluster:
        log(f"  cluster {cl['name']}: exists ({cluster['currentState']})")
        cluster_id = cluster["id"]
    elif free:
        log(f"  cluster {cl['name']}: creating (free tier, {cl['provider']} {cl['region']})")
        r = api.post(
            f"{p}/clusters/freeTier",
            {"name": cl["name"],
             "cloudProvider": {"type": cl["provider"], "region": cl["region"]}},
        )
        if not r:
            return log("  (dry run stops here: the cluster doesn't exist yet)")
        cluster_id = r["id"]
    else:
        n = cl["node"]
        log(f"  cluster {cl['name']}: creating (paid, one node {n['cpu']} CPU / {n['ram']} GB,"
            f" {cl['provider']} {cl['region']})")
        r = api.post(f"{p}/clusters", {
            "name": cl["name"],
            "cloudProvider": {"type": cl["provider"], "region": cl["region"], "cidr": cl["cidr"]},
            "serviceGroups": [{
                "node": {"compute": {"cpu": n["cpu"], "ram": n["ram"]},
                         "disk": {"storage": n["storage"], "type": n["disk"], "iops": n["iops"]}},
                "numOfNodes": 1, "services": cl["services"]}],
            "availability": {"type": "single"},
            "support": {"plan": cl["plan"], "timezone": "PT"},
        })
        if not r:
            return log("  (dry run stops here: the cluster doesn't exist yet)")
        cluster_id = r["id"]
    k = f"{p}/clusters/{cluster_id}"

    cluster = wait_healthy(api, f"{p}/clusters/freeTier/{cluster_id}" if free else k)
    if not free:
        data_api(api, k, cl.get("data_api", False))

    buckets = api.get(f"{k}/buckets")["data"]
    bucket = next((b for b in buckets if b["name"] == c["bucket"]), None)
    if bucket:
        log(f"  bucket {c['bucket']}: exists")
        bucket_id = bucket["id"]
    else:
        log(f"  bucket {c['bucket']}: creating")
        r = api.post(f"{k}/buckets/freeTier", {"name": c["bucket"]}) if free else \
            api.post(f"{k}/buckets", {"name": c["bucket"], "type": "couchbase",
                                      "storageBackend": "couchstore", "replicas": 0,
                                      "memoryAllocationInMb": c.get("bucket_ram_mb", 1024)})
        # Capella bucket IDs are the base64 of the bucket name.
        bucket_id = (r and r.get("id")) or base64.b64encode(c["bucket"].encode()).decode()
    b = f"{k}/buckets/{bucket_id}"

    existing = {} if not bucket else {
        s["name"]: {x["name"] for x in s.get("collections") or []}
        for s in api.get(f"{b}/scopes")["scopes"]
    }
    for scope, collections in c["scopes"].items():
        if scope not in existing:
            log(f"  scope {scope}: creating")
            api.post(f"{b}/scopes", {"name": scope})
            existing[scope] = set()
        for coll in collections:
            if coll in existing[scope]:
                log(f"  collection {scope}.{coll}: exists")
            else:
                log(f"  collection {scope}.{coll}: creating")
                api.post(f"{b}/scopes/{scope}/collections", {"name": coll})

    for ix in c["indexes"]:
        scope, coll = ix["keyspace"].split(".")
        found = bucket and api.get(
            f"{k}/queryService/indexes/{ix['name']}", ok=(200, 404),
            params={"bucket": c["bucket"], "scope": scope, "collection": coll})
        if found and found.get("indexName") == ix["name"]:
            log(f"  index {ix['name']}: exists")
        else:
            log(f"  index {ix['name']}: creating")
            api.post(f"{k}/queryService/indexes", {"definition": ix["definition"]})

    backup_schedule(api, b, (c.get("backup") or {}).get("schedule"))

    cidrs = {x["cidr"] for x in api.get(f"{k}/allowedcidrs", params={"perPage": 100})["data"]}
    for a in c["allowed_cidrs"]:
        if a["cidr"] in cidrs:
            log(f"  allowed address {a['cidr']}: exists")
        else:
            log(f"  allowed address {a['cidr']}: adding")
            api.post(f"{k}/allowedcidrs", {"cidr": a["cidr"], "comment": a.get("comment", "")})

    # Database users. A new password is made only when the user is new or
    # Windmill has lost its copy; otherwise both stay as they are.
    users = api.get(f"{k}/users", params={"perPage": 100})["data"]
    w = cfg["windmill"]
    for name, var in [(c["database_user"], w["password_variable"]),
                      (c.get("bootstrap_user"), w.get("bootstrap_password_variable"))]:
        if name and var:
            database_user(api, k, wm, c["bucket"], users, name, var)

    conn = cluster.get("connectionString", "") if cluster else ""
    if conn and not conn.startswith("couchbase"):
        conn = "couchbases://" + conn
    return conn


def database_user(api, k, wm, bucket, users, name, var):
    user = next((u for u in users if u["name"] == name), None)
    if not wm:
        return log(f"  database user {name}: skipped (needs Windmill to hold its password)")
    if user and wm.exists(f"/variables/exists/{var}"):
        return log(f"  database user {name}: exists, Windmill has its password")
    if user:
        # Windmill has lost the password: replace the user with a new one.
        log(f"  database user {name}: replacing (Windmill has no password)")
        api.call("DELETE", f"{k}/users/{user['id']}", write=True)
    else:
        log(f"  database user {name}: creating")
    password = new_password()
    api.post(f"{k}/users", {
        "name": name, "password": password,
        "access": [{"privileges": ["data_reader", "data_writer"],
                    "resources": {"buckets": [{"name": bucket}]}}]})
    wm.set_variable(var, password, f"Capella password for the {name} database user")


def backup_schedule(api, b, want):
    """The bucket's backup schedule, set to match the config (paid clusters)."""
    if not want:
        return log("  backup schedule: none in config")
    cur = api.get(f"{b}/backup/schedules", ok=(200, 404))
    if cur and cur.get("type") and contains(cur, want):
        return log("  backup schedule: as configured")
    log(f"  backup schedule: {'updating' if cur and cur.get('type') else 'creating'}")
    if cur and cur.get("type"):
        api.call("PUT", f"{b}/backup/schedules", write=True, json=want, ok=(202, 204))
    else:
        api.call("POST", f"{b}/backup/schedules", write=True, json=want, ok=(202, 201))


def data_api(api, k, want):
    """Turn the Data API on or off to match the config, and wait for it."""
    if api.dry_run:
        return log(f"  data API: would be turned {'on' if want else 'off'} if needed")
    cur = api.get(f"{k}/dataAPI")
    if bool(cur.get("enabled")) == want and cur.get("state") in ("enabled", "disabled"):
        return log(f"  data API: {'on' if want else 'off'} ({cur.get('connectionString') or '-'})")
    log(f"  data API: turning {'on' if want else 'off'}")
    api.call("PUT", f"{k}/dataAPI", json={"enableDataApi": want, "enableNetworkPeering": False},
             write=True, ok=(202, 204))
    for _ in range(90):
        time.sleep(20)
        cur = api.get(f"{k}/dataAPI")
        if cur.get("state") in ("enabled", "disabled") and bool(cur.get("enabled")) == want:
            return log(f"  data API: {cur['state']} ({cur.get('connectionString') or '-'})")
        log(f"  waiting for the data API ({cur.get('state')})...")
    raise SystemExit("data API still changing; re-run later")


def wait_healthy(api, path, timeout_s=1800):
    if api.dry_run:
        return api.get(path)
    start = time.time()
    while True:
        cluster = api.get(path)
        state = cluster["currentState"]
        if state == "healthy":
            return cluster
        if state.endswith("Failed") or state in ("turnedOff", "offline"):
            raise SystemExit(f"cluster is {state}; turn it on or fix it in Capella, then re-run")
        if time.time() - start > timeout_s:
            raise SystemExit(f"cluster still {state} after {timeout_s}s; re-run later")
        log(f"  waiting for the cluster ({state})...")
        time.sleep(30)


def new_password():
    # Letters, digits and a few safe symbols; Capella needs upper, lower,
    # digit and symbol.
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    core = "".join(secrets.choice(alphabet) for _ in range(28))
    return "Aa1!" + core


# ---------------------------------------------------------------- Windmill


class Windmill:
    def __init__(self, api, workspace):
        self.api = api
        self.w = f"/w/{workspace}"

    def exists(self, path):
        return self.api.get(self.w + path) is True

    def post(self, path, body):
        return self.api.post(self.w + path, body)

    def set_variable(self, path, value, description, secret=True):
        if self.exists(f"/variables/exists/{path}"):
            log(f"  variable {path}: updating")
            self.post(f"/variables/update/{path}", {"value": value, "description": description})
        else:
            log(f"  variable {path}: creating{' (secret)' if secret else ''}")
            self.post("/variables/create", {"path": path, "value": value,
                                            "is_secret": secret, "description": description})


def windmill_setup(cfg, wm):
    c = cfg["windmill"]
    log("Windmill: folder and resource type")
    if wm.exists(f"/folders/exists/{c['folder']}"):
        log(f"  folder {c['folder']}: exists")
    else:
        log(f"  folder {c['folder']}: creating")
        wm.post("/folders/create", {"name": c["folder"]})

    rt = c["resource_type"]
    body = {"name": rt["name"], "schema": rt["schema"], "description": rt["description"]}
    if wm.exists(f"/resources/type/exists/{rt['name']}"):
        log(f"  resource type {rt['name']}: updating")
        wm.post(f"/resources/type/update/{rt['name']}",
                {"schema": rt["schema"], "description": rt["description"]})
    else:
        log(f"  resource type {rt['name']}: creating")
        wm.post("/resources/type/create", body)


def windmill_secret_placeholders(cfg, wm):
    for v in cfg["windmill"].get("secret_variables", []):
        if wm.exists(f"/variables/exists/{v['path']}"):
            log(f"  variable {v['path']}: exists")
        else:
            log(f"  variable {v['path']}: creating with a placeholder; set its value in Windmill")
            wm.post("/variables/create", {"path": v["path"], "value": "set-me", "is_secret": True,
                                          "description": v["description"]})


def windmill_cache_policy(cfg, wm):
    """The API cache's freshness rules (config.yaml `cache`), as a plain variable."""
    c = cfg.get("cache")
    if c:
        wm.set_variable(c["variable"], json.dumps({k: v for k, v in c.items() if k != "variable"}),
                        "API cache freshness rules, from config.yaml (set by deploy.py)", secret=False)


def windmill_resource(cfg, wm, conn):
    c = cfg["windmill"]
    if not conn:
        return log("  resource: skipped (no Capella connection string yet)")
    value = {"connection_string": conn,
             "username": cfg["capella"]["database_user"],
             "password": f"$var:{c['password_variable']}"}
    if wm.exists(f"/resources/exists/{c['resource']}"):
        log(f"  resource {c['resource']}: updating")
        wm.post(f"/resources/update_value/{c['resource']}", {"value": value})
    else:
        log(f"  resource {c['resource']}: creating")
        wm.post("/resources/create", {"path": c["resource"], "value": value,
                                      "resource_type": c["resource_type"]["name"]})


def contains(stored, ours):
    """True if everything in ours is in stored (Windmill adds fields of its own)."""
    if isinstance(ours, dict):
        return isinstance(stored, dict) and all(contains(stored.get(k), v) for k, v in ours.items())
    if isinstance(ours, list):
        return isinstance(stored, list) and len(stored) == len(ours) and \
            all(contains(a, b) for a, b in zip(stored, ours))
    return stored == ours


def script_summary(content):
    """The script's first line of description: after a leading `# requirements:` block, without
    comment marks or docstring quotes."""
    lines = content.splitlines()
    if lines and lines[0].replace(" ", "").lower() == "#requirements:":
        lines = lines[1:]
        while lines and lines[0].startswith("#") and lines[0].lstrip("# ").strip() and " " not in lines[0].lstrip("# ").strip():
            lines = lines[1:]  # the pinned packages, one per line
    return (lines[0] if lines else "").lstrip("# ").strip().strip('"').strip()


def windmill_code(cfg, wm):
    # Unchanged scripts and flows are skipped: each deploy starts a Windmill
    # dependency job, which counts against the execution limit.
    root = HERE / cfg["windmill"]["source_dir"]
    log("Windmill: scripts, flows, schedules")
    prune(cfg, wm, root)
    for f in sorted(root.rglob("*.py")):
        path = f.relative_to(root).with_suffix("").as_posix()
        content = f.read_text()
        summary = script_summary(content)
        if wm.exists(f"/scripts/exists/p/{path}"):
            cur = wm.api.get(f"{wm.w}/scripts/get/p/{path}") or {}
            if cur.get("content") == content and cur.get("summary") == summary:
                log(f"  script {path}: unchanged")
                continue
        log(f"  script {path}: deploying")
        wm.post("/scripts/create", {"path": path, "summary": summary, "content": content,
                                    "language": "python3", "auto_parent": True})
    for f in sorted(root.rglob("flow.yaml")):
        path = f.parent.relative_to(root).as_posix().removesuffix(".flow")
        flow = yaml.safe_load(f.read_text())
        body = {"path": path, "summary": flow["summary"],
                "description": flow.get("description", ""),
                "value": flow["value"], "schema": flow.get("schema")}
        if wm.exists(f"/flows/exists/{path}"):
            cur = wm.api.get(f"{wm.w}/flows/get/{path}") or {}
            if contains(cur, {k: v for k, v in body.items() if k != "path"}):
                log(f"  flow {path}: unchanged")
                continue
            log(f"  flow {path}: updating")
            wm.post(f"/flows/update/{path}", body)
        else:
            log(f"  flow {path}: creating")
            wm.post("/flows/create", body)
    for f in sorted(root.rglob("*.schedule.yaml")):
        path = f.relative_to(root).as_posix().removesuffix(".schedule.yaml")
        s = yaml.safe_load(f.read_text())
        body = {"path": path, **s}
        if wm.exists(f"/schedules/exists/{path}"):
            log(f"  schedule {path}: updating")
            body.pop("path")
            enabled = body.pop("enabled", True)
            wm.post(f"/schedules/update/{path}", body)
            # update ignores "enabled"; it has its own endpoint.
            wm.post(f"/schedules/setenabled/{path}", {"enabled": enabled})
        else:
            log(f"  schedule {path}: creating")
            wm.post("/schedules/create", body)


def prune(cfg, wm, root):
    """Delete scripts, flows and schedules in the folder that the repo no
    longer has. Only the configured folder is touched."""
    prefix = f"f/{cfg['windmill']['folder']}/"
    want_scripts = {f.relative_to(root).with_suffix("").as_posix()
                    for f in root.rglob("*.py")}
    want_flows = {f.parent.relative_to(root).as_posix().removesuffix(".flow")
                  for f in root.rglob("flow.yaml")}
    want_schedules = {f.relative_to(root).as_posix().removesuffix(".schedule.yaml")
                      for f in root.rglob("*.schedule.yaml")}
    a = wm.api
    schedules = a.get(wm.w + "/schedules/list",
                      params={"path_start": prefix, "per_page": 100}) or []
    for path in sorted({x["path"] for x in schedules} - want_schedules):
        log(f"  schedule {path}: deleting (not in repo)")
        a.call("DELETE", f"{wm.w}/schedules/delete/{path}", write=True)
    flows = [p for p in a.get(wm.w + "/flows/list_paths") or [] if p.startswith(prefix)]
    for path in sorted(set(flows) - want_flows):
        log(f"  flow {path}: deleting (not in repo)")
        a.call("DELETE", f"{wm.w}/flows/delete/{path}", write=True)
    # Deleting a script needs workspace admin rights; archiving doesn't, and
    # an archived script no longer runs or lists.
    scripts = [x["path"] for x in a.get(wm.w + "/scripts/list", params={
        "path_start": prefix, "show_archived": "false", "per_page": 100}) or []]
    for path in sorted(set(scripts) - want_scripts):
        log(f"  script {path}: archiving (not in repo)")
        a.call("POST", f"{wm.w}/scripts/archive/p/{path}", write=True)


# ---------------------------------------------------------------- main


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=HERE / "config.yaml", type=Path)
    ap.add_argument("--only", choices=["capella", "windmill"])
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    cfg = yaml.safe_load(args.config.read_text())

    wm = None
    if args.only != "capella":
        token = os.environ.get("WINDMILL_TOKEN") or "set-by-proxy"
        wm = Windmill(Api(WINDMILL_API, token, args.dry_run), cfg["windmill"]["workspace"])
        windmill_setup(cfg, wm)
        windmill_secret_placeholders(cfg, wm)
        windmill_cache_policy(cfg, wm)

    conn = None
    if args.only != "windmill":
        key = os.environ.get("CAPELLA_API_KEY") or "set-by-proxy"
        conn = capella(cfg, Api(CAPELLA_API, key, args.dry_run), wm)

    if wm:
        if args.only != "windmill":
            windmill_resource(cfg, wm, conn)
        windmill_code(cfg, wm)
    log("done")


if __name__ == "__main__":
    sys.exit(main())
