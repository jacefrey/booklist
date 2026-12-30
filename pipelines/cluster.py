#!/usr/bin/env python3
"""Turn the booklist Capella cluster on or off, and back it up.

    python pipelines/cluster.py status
    python pipelines/cluster.py on              # wait until healthy and the Data API answers
    python pipelines/cluster.py off [--force] [--no-backup]
    python pipelines/cluster.py backup          # on-demand full backup of the bucket, waited for

A paid cluster costs compute by the hour while on; turned off, Capella
charges only its "OFF amount" (the storage stays). The Data API is billed
while enabled; whether it stops when the cluster is off is not documented,
so `power.data_api_off_when_off` in config.yaml (default false) can turn it
off as well. Leaving it on keeps its address, to which this environment's
network secret is tied.

`off`:
  1. refuses while ops.runs has an author run marked running in the last
     two hours (a run_authors.py leg), unless --force;
  2. takes an on-demand full backup and waits for it (Capella refuses to
     turn off a cluster while a backup runs, and none run while it's off);
  3. turns the cluster off and waits until it reports off.

Capella limits: a cluster stays off at most 30 days; it can't be turned off
during maintenance or in the hour before one; scheduled backups don't run
while it's off, and backups keep expiring on their retention.

The Management API key comes from CAPELLA_API_KEY (the proxy adds it here).
"""
import argparse
import base64
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import deploy as D  # noqa: E402

CFG = yaml.safe_load((HERE / "config.yaml").read_text())
ON = "healthy"
OFF = ("turnedOff", "turnedoff", "off", "offline")


def log(msg):
    print(msg, flush=True)


class Cluster:
    def __init__(self, dry_run=False):
        self.api = D.Api(D.CAPELLA_API, os.environ.get("CAPELLA_API_KEY") or "set-by-proxy", dry_run)
        c = CFG["capella"]
        o = f"/v4/organizations/{self.api.get('/v4/organizations')['data'][0]['id']}"
        p = o + "/projects/" + next(x["id"] for x in self.api.get(f"{o}/projects", params={"perPage": 100})["data"]
                                    if x["name"] == c["project"])
        cl = next(x for x in self.api.get(f"{p}/clusters", params={"perPage": 100})["data"]
                  if x["name"] == c["cluster"]["name"])
        self.id, self.k = cl["id"], f"{p}/clusters/{cl['id']}"
        # Capella bucket IDs are the base64 of the name (the bucket list fails while the cluster is off).
        self.bucket = base64.b64encode(c["bucket"].encode()).decode()

    def state(self):
        return self.api.get(self.k)["currentState"]

    def wait(self, want, timeout_s=3600):
        start, last = time.time(), None
        while True:
            s = self.state()
            if s == want or (want == "off" and s in OFF):
                return s
            if s != last:
                log(f"  cluster: {s}")
                last = s
            if s.endswith("Failed"):
                raise SystemExit(f"cluster is {s}")
            if time.time() - start > timeout_s:
                raise SystemExit(f"cluster still {s} after {timeout_s}s")
            time.sleep(20)

    def data_api(self):
        return self.api.get(f"{self.k}/dataAPI")

    # ------------------------------------------------------------ backups
    def backups(self):
        return [b for b in self.api.get(f"{self.k}/backups")["data"]
                if b.get("bucketId") in (None, self.bucket) or b.get("bucketName") == CFG["capella"]["bucket"]]

    def backup(self, timeout_s=3600):
        """An on-demand full backup of the bucket, waited for, then any other backup still running
        (the list shows only each bucket's latest, so a new one is followed by its ID)."""
        start = datetime.now(timezone.utc).isoformat()
        before = {b["id"] for b in self.backups()}
        log("  backup: starting a full backup")
        self.api.call("POST", f"{self.k}/buckets/{self.bucket}/backups", write=True, ok=(202,))
        if self.api.dry_run:
            return None
        seen, last, t0 = set(), {}, time.time()
        while time.time() - t0 < timeout_s:
            time.sleep(20)
            seen |= {b["id"] for b in self.backups() if b["id"] not in before}
            recs = {i: self.api.get(f"{self.k}/backups/{i}") for i in seen}
            for i, b in recs.items():
                st = (b.get("status") or "").lower()
                if last.get(i) != st:
                    log(f"  backup {i[:8]} ({b.get('source')}): {st}")
                    last[i] = st
                if "fail" in st:
                    raise SystemExit(f"backup failed: {b}")
            mine = [b for b in recs.values() if b.get("date", "") >= start[:19]]
            if mine and all((b.get("status") or "").lower() == "ready" for b in recs.values()):
                return mine[0]
        raise SystemExit(f"backup not finished after {timeout_s}s; check Capella")

    # ------------------------------------------------------------ power
    def turn_on(self):
        s = self.state()
        if s == ON:
            log("  cluster: on")
        else:
            if s in OFF:
                log("  cluster: turning on")
                self.api.call("POST", f"{self.k}/activationState", write=True, ok=(202, 409),
                              json={"turnOnLinkedAppService": False})
            self.wait(ON)
            log("  cluster: on")
        want = CFG["capella"]["cluster"].get("data_api", False)
        if want and not self.data_api().get("enabled"):
            D.data_api(self.api, self.k, True)
        if want:
            self.ping()

    def ping(self, tries=30):
        """Wait until the Data API answers a query (it lags the cluster by a minute or two)."""
        import run_flow as R
        R.DB["host"] = R.data_api_host()
        for _ in range(tries):
            try:
                R.query_direct("SELECT RAW 1", None)
                return log("  data API: answering")
            except SystemExit as e:
                log(f"  data API: not yet ({str(e)[:80]})")
            except Exception as e:  # noqa: BLE001
                log(f"  data API: not yet ({type(e).__name__})")
            time.sleep(20)
        raise SystemExit("the Data API doesn't answer; check Capella")

    def busy(self):
        """Author runs marked running in the last two hours."""
        import run_flow as R
        R.DB["host"] = R.data_api_host()
        since = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        return R.query_direct(
            "SELECT RAW r.name FROM booklist.ops.runs AS r WHERE r.type = 'author_build' "
            "AND r.status = 'running' AND r.started_at > $since", {"since": since})

    def turn_off(self, force=False, backup=True):
        s = self.state()
        if s in OFF:
            return log("  cluster: already off")
        if s != ON:
            raise SystemExit(f"cluster is {s}; try again when it's healthy")
        if not force:
            b = self.busy()
            if b:
                raise SystemExit(f"an author run looks active ({', '.join(b[:3])}); stop it or use --force")
        if backup:
            self.backup()
        if CFG["capella"].get("power", {}).get("data_api_off_when_off"):
            D.data_api(self.api, self.k, False)
        log("  cluster: turning off")
        self.api.call("DELETE", f"{self.k}/activationState", write=True, ok=(202, 409))
        if not self.api.dry_run:
            self.wait("off")
        log("  cluster: off")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("action", choices=["status", "on", "off", "backup"])
    ap.add_argument("--force", action="store_true", help="off: even if an author run looks active")
    ap.add_argument("--no-backup", action="store_true", help="off: skip the backup first")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    c = Cluster(a.dry_run)
    if a.action == "status":
        d = c.data_api()
        log(f"cluster: {c.state()}; data API: {d.get('state')}")
        for b in sorted(c.backups(), key=lambda b: b.get("date") or "")[-5:]:
            log(f"  latest backup {(b.get('date') or '')[:19]} {b.get('status')} {b.get('method')} ({b.get('source')})")
    elif a.action == "on":
        c.turn_on()
    elif a.action == "off":
        c.turn_off(a.force, not a.no_backup)
    else:
        if c.state() != ON:
            raise SystemExit("the cluster must be on to back it up")
        c.backup()


if __name__ == "__main__":
    main()
