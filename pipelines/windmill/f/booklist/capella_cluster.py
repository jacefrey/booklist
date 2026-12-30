# Wake the Capella cluster for a scheduled flow, and put it back as it was.
#
#   wake:    turn the cluster on if it's off, wait until it's healthy, and
#            return the state it was in ("turnedOff" or "healthy").
#   restore: if `was` is off, take an on-demand full backup, wait for it,
#            and turn the cluster off again; otherwise leave it on.
#
# Uses the Capella Management API key in the secret variable
# f/booklist/capella_api_key: the key's secret (token) alone, not its ID
# (Project Owner on the booklist project is enough). Turning on or off takes about 3½ minutes; the backup about one.
import base64
import time
from datetime import datetime, timezone

import requests
import wmill

API = "https://cloudapi.cloud.couchbase.com"
OFF = ("turnedOff", "turningOff")


class Capella:
    def __init__(self, key, project, cluster, bucket):
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {key}"
        o = f"/v4/organizations/{self.get('/v4/organizations')['data'][0]['id']}"
        p = o + "/projects/" + next(x["id"] for x in self.get(f"{o}/projects", perPage=100)["data"]
                                    if x["name"] == project)
        cl = next(x for x in self.get(f"{p}/clusters", perPage=100)["data"] if x["name"] == cluster)
        self.k = f"{p}/clusters/{cl['id']}"
        self.bucket = base64.b64encode(bucket.encode()).decode()

    def call(self, method, path, ok=(200,), **kw):
        r = self.s.request(method, API + path, timeout=60, **kw)
        if r.status_code == 401:
            raise RuntimeError("Capella refused the key: f/booklist/capella_api_key must hold the API key "
                               "secret (the token shown once when the key was made), not the key ID")
        if r.status_code not in ok:
            raise RuntimeError(f"{method} {path.split('/clusters/')[-1]} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else None

    def get(self, path, **params):
        return self.call("GET", path, params=params)

    def state(self):
        return self.get(self.k)["currentState"]

    def wait(self, done, timeout_s=2400):
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            s = self.state()
            print(f"cluster: {s}", flush=True)
            if done(s):
                return s
            if s.endswith("Failed"):
                raise RuntimeError(f"cluster is {s}")
            time.sleep(30)
        raise RuntimeError(f"cluster still {s} after {timeout_s}s")

    def backup(self, timeout_s=3600):
        start = datetime.now(timezone.utc).isoformat()[:19]
        before = {b["id"] for b in self.get(f"{self.k}/backups")["data"]}
        self.call("POST", f"{self.k}/buckets/{self.bucket}/backups", ok=(202,))
        seen, t0 = set(), time.time()
        while time.time() - t0 < timeout_s:
            time.sleep(20)
            seen |= {b["id"] for b in self.get(f"{self.k}/backups")["data"] if b["id"] not in before}
            recs = [self.get(f"{self.k}/backups/{i}") for i in seen]
            if any("fail" in (b.get("status") or "").lower() for b in recs):
                raise RuntimeError(f"backup failed: {recs}")
            if any(b.get("date", "") >= start for b in recs) and \
                    all((b.get("status") or "").lower() == "ready" for b in recs):
                print("backup: ready", flush=True)
                return
        raise RuntimeError("backup not finished in time")


def main(action: str = "wake", was: str = "", project: str = "booklist", cluster: str = "booklist",
         bucket: str = "booklist"):
    c = Capella(wmill.get_variable("f/booklist/capella_api_key"), project, cluster, bucket)
    s = c.state()
    if action == "wake":
        if s in OFF:
            if s == "turningOff":
                s = c.wait(lambda x: x == "turnedOff")
            c.call("POST", f"{c.k}/activationState", ok=(202, 409), json={"turnOnLinkedAppService": False})
            c.wait(lambda x: x == "healthy")
            time.sleep(90)  # the query service lags the cluster state by a minute or so
        elif s != "healthy":
            c.wait(lambda x: x == "healthy")
        return {"was": s}
    if action == "restore":
        if was not in OFF:
            return {"left": s}
        if s != "healthy":
            return {"left": s, "note": "not healthy, so not turned off"}
        c.backup()
        c.call("DELETE", f"{c.k}/activationState", ok=(202, 409))
        return {"left": c.wait(lambda x: x == "turnedOff")}
    raise ValueError(f"unknown action {action}")
