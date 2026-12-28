# Run one SQL++ statement on Couchbase Capella and return its rows.
# Every booklist flow uses this script; the statements themselves live in the
# flow definitions. Values are passed as named parameters ($name), never
# pasted into the statement text.
# DRAFT: not yet run.
from datetime import timedelta
from typing import TypedDict

from couchbase.auth import PasswordAuthenticator
from couchbase.cluster import Cluster
from couchbase.options import ClusterOptions, QueryOptions


class capella(TypedDict):
    connection_string: str  # couchbases://cb.<id>.cloud.couchbase.com
    username: str
    password: str


def main(capella: capella, statement: str, params: dict | None = None) -> list:
    options = ClusterOptions(
        PasswordAuthenticator(capella["username"], capella["password"])
    )
    options.apply_profile("wan_development")
    cluster = Cluster(capella["connection_string"], options)
    cluster.wait_until_ready(timedelta(seconds=20))
    try:
        result = cluster.query(
            statement, QueryOptions(named_parameters=params or {})
        )
        return list(result.rows())
    finally:
        cluster.close()
