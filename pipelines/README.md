# Pipelines (draft)

Configuration for running booklist as a hosted, container-free system:
[Windmill Cloud](https://www.windmill.dev) for scheduling and fetching, and
SQL++ in Couchbase Capella for every transformation. See
`../docs/research/2026-12-28-orchestrator-options.md` for how Windmill was
chosen.

**Status: draft.** Written against the Windmill and Couchbase docs; nothing
here has been run yet.

## Layout

The `windmill/` folder follows the layout of Windmill's `wmill sync` command,
so it can be pushed to a workspace as is.

| File | What it does |
|---|---|
| `capella/setup.sqlpp` | Creates the `raw`, `core` and `ops` scopes, the collections and the indexes. Run once in the Capella Query Workbench. |
| `windmill/f/booklist/capella_query.py` | Runs one SQL++ statement with named parameters and returns the rows. The only script that touches the database. |
| `windmill/f/booklist/fetch_openlibrary_work.py` | Fetches one Open Library work. Returns 404s instead of failing. |
| `windmill/f/booklist/openlibrary_fetch_work.flow/` | Fetch, store the response in `raw.openlibrary`, rebuild its `core.works` document, queue redirects and 404s in `ops.review_queue`. |
| `windmill/f/booklist/openlibrary_refresh_works.flow/` | Finds the works checked longest ago and runs the flow above for each, one second apart. |
| `windmill/f/booklist/openlibrary_refresh_works.schedule.yaml` | Runs the refresh at 03:17 UTC on the 1st of each month. |

## How it fits together

1. **raw** keeps each API response as returned, with when and where it was
   fetched.
2. **core** is rebuilt from raw by SQL++ (`MERGE`), so the same raw data always
   gives the same result. New works get our own stable key; the Open Library ID
   is stored under `ids.openlibrary`.
3. **ops.review_queue** collects what needs a person: merged works, missing
   works, and later, ambiguous matches.

The two Python scripts are deliberately small and generic. The logic is in
the SQL++ statements inside the flow definitions.

## Setting it up

1. **Capella:** create a bucket named `booklist`, run `capella/setup.sqlpp`,
   create a database user for Windmill, and allow Windmill Cloud's outbound IP
   addresses on the cluster.
2. **Windmill:** create a folder `booklist`. Add a resource type `capella`
   with fields `connection_string`, `username` and `password`, then a resource
   `f/booklist/capella` of that type. Keep the password as a secret variable.
   No credentials go in this repo.
3. **Load:** with the `wmill` CLI, run `wmill sync push` from `windmill/`
   (it generates the script metadata files), or paste each script and flow
   into the Windmill UI.
4. **Test:** run `openlibrary_fetch_work` by hand with `OL45804W`, then check
   `raw.openlibrary` and `core.works` in Capella.

## To check on the first run

- That Windmill Cloud installs the `couchbase` Python package from the
  import. If it doesn't, add a `# requirements:` header to `capella_query.py`.
- That a dict passed as a named parameter arrives in SQL++ as a JSON object.
- The flow and schedule YAML against what `wmill sync pull` produces for a
  flow made in the UI. Windmill's file format may differ in small details.
