# Shared cache for answers from outside APIs, kept in Capella's raw scope.
# Every request has a key built from what was asked ("ol:work:OL45804W",
# "isbndb:books:<query>"). A fetch script is called twice in its flow: with
# plan_only to list the keys it needs, then, after a database step has looked
# those keys up, with the stored answers in `cached`. It calls the API only
# for keys that are missing or older than the policy allows, and returns the
# new answers for the flow to save. Policy (config.yaml, `cache`) comes in as
# the f/booklist/cache_policy variable.
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone

DEFAULT = {"max_age_days": 30, "not_found_days": 30}


def norm_query(s):
    """Lowercase, accents dropped, punctuation to spaces, words kept in order."""
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9: ]+", " ", s)).strip()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Cache:
    def __init__(self, endpoint, cached=None, policy=None, max_age_days=None):
        if isinstance(policy, str):
            try:
                policy = json.loads(policy)
            except ValueError:
                policy = {}
        policy = policy or {}
        rule = {**DEFAULT, **(policy.get("default") or {}),
                **((policy.get("endpoints") or {}).get(endpoint) or {})}
        if max_age_days is not None:  # a run's own override; 0 fetches everything again
            rule = {"max_age_days": max_age_days, "not_found_days": max_age_days}
        self.endpoint, self.rule = endpoint, rule
        self.docs = {d["k"]: d for d in (cached or []) if d}
        self.new, self.hits, self.stale = [], 0, 0

    def key(self, ident):
        return f"{self.endpoint}:{ident}"

    def get(self, ident):
        """The stored answer if it is fresh enough, else None."""
        d = self.docs.get(self.key(ident))
        if not d or not d.get("fetched_at"):
            return None
        days = self.rule["max_age_days"] if d.get("status") == 200 else self.rule["not_found_days"]
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(d["fetched_at"].replace("Z", "+00:00"))
        except ValueError:
            age = timedelta(days=10**5)
        if age > timedelta(days=days):
            self.stale += 1
            return None
        self.hits += 1
        return d

    def put(self, ident, status, body, url=None, params=None):
        """Keep a new answer (200 or 404; other failures aren't cached)."""
        d = {"k": self.key(ident), "source": self.endpoint.split(":")[0],
             "endpoint": self.endpoint, "ident": ident, "url": url, "params": params,
             "status": status, "fetched_at": now(), "body": body}
        self.docs[d["k"]] = d
        self.new.append({"k": d["k"], "v": {k: v for k, v in d.items() if k != "k"}})
        return d

    def stats(self):
        return {"endpoint": self.endpoint, "hits": self.hits, "stale": self.stale,
                "fetched": len(self.new)}


def main():
    """Not a job: imported by the fetch scripts."""
    return "api_cache is a module for the fetch scripts"
