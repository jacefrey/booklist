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
so it also works with Windmill's `wmill sync` command.

| File | What it does |
|---|---|
| `config.yaml` | Everything to create in Capella and Windmill: cluster, bucket, scopes, collections, indexes, database user, allowed addresses, Windmill folder and resource. No credentials. |
| `deploy.py` | Applies `config.yaml` and `windmill/` through the Capella and Windmill APIs. Idempotent: safe to re-run. Removes scripts, flows and schedules in the Windmill folder that the repo no longer has (scripts are archived, since deleting needs admin rights). |
| `windmill/f/booklist/capella_query.py` | Runs one SQL++ statement with named parameters and returns the rows. The only script that touches the database. |
| `windmill/f/booklist/api_cache.py` | The API cache every fetch script uses (see *API cache* below). |
| `windmill/f/booklist/fetch_openlibrary_works.py` | Fetches a list of Open Library works through the cache, one request per `min_interval_s` (default 1). Caches 200s and 404s; lists other errors as failed without storing them, and stops early on a 429. |
| `windmill/f/booklist/openlibrary_fetch_works.flow/` | Fetch a batch through the cache (`raw.openlibrary`), rebuild their `core.works` documents, queue redirects and 404s in `ops.review_queue`. Each Capella step is one statement for the whole batch. |
| `windmill/f/booklist/master_v2_build_core.flow/` | Builds `core.works`, `core.lists`, `core.appearances` and `core.aliases` from the Master v2 rows in `raw.master_v2`, and queues its unconfirmed matches in `ops.review_queue` (keeping any decision already recorded). |
| `windmill/f/booklist/isbn_resolve.flow/` | For review items without a decision or proposal: searches ISBNdb by title and author (`isbndb_search.py`), looks the matching ISBNs up in Open Library (`openlibrary_works_by_isbn.py`), and proposes the work most of them point to (`isbn_match_decide.py`). Caches answers in `raw.isbndb` and `raw.openlibrary`; writes `ops.match_proposals` and `ops.ol_corrections`; changes nothing in core. |
| `windmill/f/booklist/author_master.flow/` | Gives each of our authors the Open Library author ID most of their works carry (`openlibrary_work_authors.py`, `author_master_decide.py`), stores `core.authors` and links works to them, checks every work against its author (`ops.author_checks`), records duplicate Open Library authors (`ops.ol_corrections`), and proposes works by author where a work has the wrong author or none, or ISBNs conflict (`author_resolve.py`; `ops.match_proposals`, method `author`). |
| `windmill/f/booklist/author_crosswalk.flow/` | Links each author to IDs in other sources (Wikidata, VIAF, LC, GND, ISNI, BnF, WorldCat Entities, Goodreads, LibraryThing) in `core.author_ids`, from Open Library author records (`openlibrary_authors.py`) and Wikidata items that link the author's Open Library key (`wikidata_authors_by_ol.py`); rows built by `author_crosswalk_decide.py`. |
| `run_flow.py` | Runs a flow from `windmill/` outside Windmill: Python steps run locally, `capella_query` steps go to the cluster's Data API (or, with `--db windmill`, to Windmill as jobs), large lists in batches. For bootstrapping, where slow calls to outside APIs would use up Windmill executions. |
| `author_xref.py` | API vault prototype for authors: stores each source's whole record for an author in `vault`, records same-as and represents links, derives a golden record, and writes an HTML cross-reference matrix (`--author NAME --out DIR`). |
| `research/authority_benchmark.py` | One-off research: checks a sample of our prize books against library authorities (Library of Congress, VIAF, WorldCat Entities, BnF, GND, ISNI, Wikidata, Open Library). Not deployed to Windmill. See `docs/research/2026-12-29-authority-benchmark.md`. |
| `load_master_v2.py` | Puts each row of a Master v2 workbook (exported as .xlsx, kept outside the repo) into `raw.master_v2` through Windmill, then runs the flow above. Re-runnable. |
| `windmill/f/booklist/openlibrary_refresh_works.flow/` | Finds the works checked longest ago (none within 30 days) and passes them to the flow above as one batch. |
| `windmill/f/booklist/openlibrary_refresh_works.schedule.yaml` | Runs the refresh for up to 250 works at 03:17 UTC on the 1st of each month. |

## How it fits together

1. **raw** keeps each API response as returned, with when and where it was
   fetched.
2. **core** is rebuilt from raw by SQL++ (`MERGE`), so the same raw data always
   gives the same result. New works get our own stable key; the Open Library ID
   is stored under `ids.openlibrary`.
   Each source keeps its own fields: the seed lists set `title`, `author`
   and `ids.booklist_v2`; Open Library data goes under `openlibrary` and
   never overwrites them.
3. **ops.review_queue** collects what needs a person: merged works, missing
   works, and later, ambiguous matches.

The two Python scripts are deliberately small and generic. The logic is in
the SQL++ statements inside the flow definitions.

## Setting it up

Everything is applied through the two services' APIs by `deploy.py`. Nothing
is configured by hand except the two API keys, which neither service lets
you create any other way.

1. **One-time keys** (in the web consoles):
   - Capella: an organization API key with the Organization Owner role.
   - Windmill: a user token for the workspace.

   Give them to `deploy.py` as `CAPELLA_API_KEY` and `WINDMILL_TOKEN`, or
   store them in the environment's secret store. Never commit them.
2. **Preview:** `python pipelines/deploy.py --dry-run`
3. **Apply:** `python pipelines/deploy.py`. A new cluster takes
   several minutes to deploy (the Data API about 6 more); the script waits.
4. **Test:** run `f/booklist/openlibrary_fetch_works` with `["OL45804W"]` through
   the Windmill API or UI, then check `raw.openlibrary` and `core.works`.

**ISBNdb key:** `deploy.py` creates the secret variable
`f/booklist/isbndb_key` with a placeholder. Put the real key in it once, in
Windmill under Variables; it is never in the repo or in `config.yaml`.

**Match proposals** (`ops.match_proposals`, key `isbn::<book_id>`) have a
`status`: `confirmed` (the ISBNs agree with the current ID), `resolved` (a
work found for an item with none), `replace` (the ISBNs point to a different
work), `conflict` (no work has 60% of the ISBNs), `not_in_openlibrary` or
`no_isbndb_match`. Nothing is applied until a `decision` is recorded.

The database password for Windmill is generated by `deploy.py` and stored
only as a Windmill secret variable. If that variable is ever lost, re-running
`deploy.py` replaces the database user with a new password.

## What the first run showed (2026-12-28)

- `deploy.py` created everything from an empty Capella organization and
  Windmill workspace, and a second run changed nothing.
- Windmill Cloud installed the `couchbase` package from the import, and a
  dict passed as a named parameter arrived in SQL++ as a JSON object.
- `openlibrary_fetch_work` for `OL45804W` took about 6 seconds: one raw
  document, one `core.works` row, nothing queued for review.
- **Cost:** Windmill counts one execution per started second of each job.
  The first design ran four steps per work, about 7 executions each; a
  500-work refresh would have needed about 3,500 against the free plan's
  1,000.

## Batch design (2026-12-29)

The fetch flow now takes a list of works, and each Capella step handles the
whole batch in one statement. Measured on 11 works (10 found, one 404):
fetching took about 10 seconds at one request a second, and each of the
three Capella steps about 1.2 seconds, for about 17 executions in all.

So a batch costs about one execution per work plus about 5. The monthly
refresh of 250 works should cost about 255. The pause between requests runs
inside the fetch script and is counted; at Open Library's limits it can't be
much shorter. Raise `batch_size` or lower `min_interval_s` in the schedule
to trade executions for coverage.
- Not yet compared: these YAML files against what `wmill sync pull`
  produces. `deploy.py` sends them through the API, which accepted them.

## Bootstrapping outside Windmill (2026-12-29)

Windmill counts one execution per second of a job's run time, so the first
full passes over every work (thousands of calls to Open Library at about one
a second) would use most of the free plan's monthly 1,000. `run_flow.py`
runs the same flow files from any machine that can reach the outside APIs:
Python steps run there, and the database steps go to the cluster's Data API
(HTTPS on port 443) as the `bootstrap` database user, using no Windmill
executions. `--db windmill` sends them to Windmill instead, about 2
executions per 1,000 documents. `load_master_v2.py` works the same way.

The Data API is a paid-cluster feature, billed per hour while it is on plus
per GiB; `capella.cluster.data_api` in `config.yaml` turns it on or off
through `deploy.py`. The bootstrap user's password is made by `deploy.py`
and kept in the Windmill secret variable
`f/booklist/capella_bootstrap_password`. A Claude Code cloud session gets it
as a network secret (basic auth) for the Data API host, entered once by a
person, so the password never appears in the session.

Upgrading a Capella organization from the free tier to paid deletes its
free-tier cluster and its data (2026-12-29). `cluster.tier` is `paid` since:
one node, 2 CPU / 8 GB, Basic support plan.

The full `author_master` pass cost about 50 executions this way, against
about 300 inside Windmill. Ongoing, scheduled work (refreshing a batch of
works a month, new award announcements) runs in Windmill itself.

## API cache (2026-12-29)

Every answer from an outside API is kept in Capella, so the same call isn't
made twice while its answer is fresh. One collection per source in the `raw`
scope (`raw.openlibrary`, `raw.isbndb`), one document per request, keyed by
the request:

| Key | Request |
|---|---|
| `ol:work:<work id>` | Open Library `/works/{id}.json` |
| `ol:work-search:<work id>` | Open Library search by work key (100 works per request, stored one per work) |
| `ol:isbn-search:<isbn13>` | Open Library search by ISBN (80 per request, stored one per ISBN) |
| `ol:search:<query>` | Open Library search by title and author key |
| `isbndb:books:<query>` | ISBNdb `/books/{query}`; each book cut to the fields we use |
| `ol:author:<author key>` | Open Library `/authors/{key}.json` |
| `lc:name-search:<query>` | Library of Congress name search (`suggest2`, personal names) (`raw.loc`) |
| `lc:name:<lccn>` | Library of Congress name record: heading, variants, dates, cited sources (670), links (024) (`raw.loc`) |
| `wd:lc-author:<lccn>` | Wikidata items whose LC ID (P244) is that LCCN (`raw.wikidata`) |
| `wd:ol-author:<author key>` | Wikidata items whose Open Library ID (P648) is that key, with their other authority IDs (`raw.wikidata`; 200 keys per SPARQL request) |

Queries in keys are lowercased with accents and punctuation removed. Each
document holds `source`, `endpoint`, `ident`, `url`, `params`, `status`,
`fetched_at` and `body` (the answer). Not-found answers are cached too.
Other failures aren't, so they are asked again next run. Batch answers are
split per item, so a later run needing any of those items finds them.

Each fetch step in a flow runs as four steps: the fetch script with
`plan_only` lists the keys it needs; a `capella_query` looks them up; the
script fetches only what is missing or stale; a `capella_query` stores the
new answers. Freshness rules per endpoint are in `config.yaml` (`cache`).
deploy.py stores them as the `f/booklist/cache_policy` variable. A flow's
`max_age_days` input overrides them for one run (`0` asks every API again).

The 205 ISBNdb searches made before the cache are kept with `partial` set:
they hold only the editions that matched the work.

## Author crosswalk (2026-12-29)

`core.author_ids` holds one document per (our author, source, source ID):

```json
{"author_id": "<core.authors key>", "source": "viaf", "source_id": "108238901",
 "evidence": [{"found_via": "openlibrary", "cache_key": "ol:author:OL382524A"},
              {"found_via": "wikidata", "cache_key": "wd:ol-author:OL382524A"}],
 "conflict": false}
```

`cache_key` is the raw document the link was read from, and holds the
details. Sources of links (`found_via`): our own Open Library match (`
booklist_author_master`, `role` main or duplicate), the Open Library author
record's `remote_ids`, and Wikidata items that link the author's Open
Library key. `conflict` is true when one source gives an author more than
one ID.

For authors still without a Wikidata link, the flow searches Library of
Congress names and accepts a candidate only when it is the one whose LC
record cites one of our titles for that author (`found_via:
lc_name_search`, `match: name_and_title`); that record's links and the
Wikidata item for its LC ID follow (`found_via: lc`, `wikidata_by_lc`). A
name alone isn't accepted (common names match other people), nor is an Open
Library author's bibliography, which can merge people with the same name.
The decide step's `lc_fallback` output counts outcomes. The flow rebuilds the whole collection each run, from the cache.

## API vault prototype: authors (2026-12-29)

`author_xref.py` tries the design in
`docs/architecture/2026-12-29-api-vault.md` on one author at a time.

- **Hub:** `core.authors` stands in for the author hub; `vault.identifier`
  holds every identifier seen (`wikidata:Q78494`, `lc:n79109681`, ...).
- **Satellites:** `vault.response` holds whole records as returned: Open
  Library author JSON, Wikidata entity JSON, Library of Congress MARC XML and
  VIAF cluster JSON, keyed `resp:<identifier>:<content hash>`. A refetch adds
  a satellite only when the content changed; `latest:<identifier>` points at
  the current one and records when it was last checked. Freshness rules are
  the `ol:author-record`, `wd:entity`, `lc:name-marc` and `viaf:cluster`
  entries under `cache` in `config.yaml`.
- **Links:** `vault.same_as` holds what each record says it is the same as
  (`same_as:<from>><to>`, with the property and response behind it);
  `vault.represents` holds our author's identifiers from `core.author_ids`.
  Records that the sources point at but we haven't linked are fetched too
  (one hop) and shown as "found via a link".
- **Golden record:** one identifier per scheme wins by support (records
  pointing at it, plus records it points back to); redirects lose. Name,
  dates, description and places come from the winning records by fixed
  order (LC, then Wikidata, Open Library, VIAF); other names are their
  union. Stored in `vault.golden` with the source of each value and a list
  of findings.
- **Matrix:** one column per record (ours first), one row per attribute and
  identifier scheme; cells are coloured by agreement with the golden record.

Parsers are in `windmill/f/booklist/vault_sources.py`, separate from fetching,
so stored records can be read again when the rules change. Wikidata's
`wbgetentities` API refused requests from this environment (429) and lobid
(GND) is not reachable, so Wikidata is read from `Special:EntityData` and GND
only appears as identifiers.


### Reference set: authors with the most works (2026-12-29)

```sh
python pipelines/author_xref.py --min-works 6 --reference authors-most-works \
    --title "Author reference set" --out OUT/
```

Runs the vault for every author with at least six of our works (68 authors)
and keeps each golden record in `ops.reference` (key
`authors-most-works:<author_id>`) as `proposed`. Once a record is marked
`confirmed`, later runs compare with it instead of replacing it, and any
difference becomes a `Reference:` finding. The page starts with a summary
table: reference status and findings per author by kind (other identity, our
link, source error, name).

`reference_confirm.py --set authors-most-works --clean` confirms every
proposed author with no findings on our links, sources or names (pen-name
identities allowed); `--author NAME` confirms named ones; `--dry-run`
lists them first. On 2026-12-29 the 35 clean authors were confirmed first,
then 32 more once decisions had resolved their findings (below): 67 of 68
are confirmed. The last, Joyce Carol Oates, was confirmed once ISNI became a
vault source: its records showed that two of our ISNI links are her pen
names (Lauren Kelly, Fernandes), now kept as other identities. All 68 are
confirmed.

### Decisions (2026-12-29)

```sh
python pipelines/author_decide.py --set authors-most-works --dry-run
python pipelines/author_decide.py --set authors-most-works
python pipelines/run_flow.py f/booklist/apply_decisions
```

Each finding now has a stable key (`<check>:<author_id>:<subject>`).
`author_decide.py` settles open findings by the rules in its docstring and
writes one `ops.decisions` document per finding (keyed by the finding's key,
with reason, rule and evidence), plus proposed corrections for the sources in
`ops.upstream`. Findings no rule settles stay open. `author_xref.py` shows a
finding with an accepted decision under "Resolved by decisions" instead of
counting it.

The `apply_decisions` flow applies decisions to core: Open Library relinks on
`core.authors` (the old ID kept in `ids.openlibrary_duplicates`), replaced
crosswalk rows marked `duplicate`, new rows for relinks and additions, pen-name
rows marked `other_identity`, and works' Open Library relinks (`work_relink`,
the old ID kept in `ids.openlibrary_was`). Only decisions accepted and within
their effective period apply. Work years, forms and form terms are not
written to the hub: `bv_works.py` turns those decisions into computed
satellites (it used to write `first_pub_year` with `first_pub_year_from`;
hubs written that way are read correctly). `master_v2_build_core`,
`author_master` and `author_crosswalk` run it as their last step, so a rebuild
keeps the decisions.

First run, on the 68 authors: 60 decisions (17 relinks, 16 other identities,
18 work years from Wikidata, 9 accepted source issues) and 26 upstream
proposals (18 Open Library first-publication dates, 6 Open Library author
duplicates, 1 VIAF death date, 1 WorldCat duplicate). Nothing has been sent.

`ops.upstream` is a queue with a log. Each correction has a `route` (how it
would reach the source: `openlibrary_edit`, `openlibrary_merge_request`,
`report_to_member_library`, `report_to_oclc`), a `page` linking the record,
a `status` (proposed, approved, rejected, sent, fixed_upstream, withdrawn)
and a `history` of every status change with who, when and a note.

```sh
python pipelines/upstream_queue.py list [--source openlibrary] [--status proposed]
python pipelines/upstream_queue.py set KEY --status approved --note "..."
```

Re-running `author_decide.py` refreshes a queued correction's text and
evidence but never its status or history. Nothing sends anything yet. Open
Library's first-publication year may come from an edition's date rather than
the work record, so each date correction needs its edition found before it
is sent.

ISNI is a vault source too (its SRU service, `isni-b` records): each
contributing library's form of the name, the most-used one taken as the
record's name. A cached server error is never reused: the next run fetches
it again.

BnF is now a vault source: data.bnf.fr gives the name, years, a biography,
the VIAF cluster and see-also links to other identities. Its see-also links
settled the Stephen King tie (the second BnF record is Richard Bachman) and
Julian Barnes's.

Rules this set added:
- **Other identities.** Libraries keep separate records for pen names and
  real names (LC 500 see-also fields: Joyce Carol Oates as Rosamond Smith,
  Dickens as Boz), and Wikidata lists them on one item. Where tied records
  include one with our author's name, it is the main record; records whose
  name is a see-also of the author's records are kept as other identities.
- **Death dates.** A death date that is not after the birth date is ignored
  and reported as a source error.
- **Work dates.** A work whose first-publication year (from Open Library)
  falls before the author was 12 is reported as a probable Open Library error.
- **Names.** The name check accepts any of the golden record's other names.

### Works and editions: three matrices (2026-12-29)

```sh
python pipelines/work_xref.py --author "Edwidge Danticat" --out OUT/
```

For one author (run `author_xref.py` for them first), one section per work:

1. **Work × source:** our record, the Open Library work and the Wikidata work
   item (found by its Open Library link, else by title among the author's
   Wikidata works; edition items are set aside), with a golden value first.
2. **Work × edition:** every Open Library edition, plus Wikidata edition
   items with ISBNs Open Library lacks; flagged when dated before the work,
   credited to another author record, or titled differently.
3. **Edition × source:** one block per ISBN, comparing Open Library (every
   edition record with that ISBN), ISBNdb and the LC catalogue (SRU, MARC).

A summary table lists who each source credits across all the works and
editions (Open Library and Wikidata author IDs, ISBNdb and LC name strings),
marked ours or not: the links back to the author. Records are stored as vault
responses; the script also writes `vault.embodiment` (work → edition, per
source), `vault.authorship` (work or edition → credited author, per source),
`same_as` links and a golden record `work:<work_id>` with its findings.

First run, Danticat (6 works, 68 editions, 61 ISBNs): the 1960 date that
made The Dew Breaker look older than the author came from one Open Library
edition (ISBNdb dates that ISBN 2006). Wikidata links three of the works to
Open Library work IDs that now redirect to ours, which is why a lookup by
Open Library ID missed them. Open Library has duplicate edition records for
6 ISBNs; one Open Library ISBN belongs to a different book in ISBNdb; two
editions credit junk author records ("n/a", "BookSource Staff"). Nothing is
decided or queued for the sources yet. Google Books is not used: its
anonymous quota was exhausted.

`work_upstream.py --author NAME [--dry-run]` turns work and edition findings
into proposed corrections and additions in `ops.upstream`, by the rules in
its docstring: Open Library edition dates, placeholder or vendor author
records, missing languages and duplicate edition records; Wikidata links to
redirected Open Library works, edition IDs on work items, and new items for
works Wikidata lacks (with QuickStatements lines). For Danticat: 16 queued
(15 corrections, 1 new Wikidata item); a form disagreement and an ISBN that
two sources give to different books stay for review.

### Edition hub (2026-12-29)

```sh
python pipelines/edition_hub.py --author "Edwidge Danticat" [--dry-run]
```

Our own edition records, `core.editions` (key = UUID, `edition:<uuid>` in the
vault), alongside the author and work hubs. Source edition records (Open
Library editions, Wikidata edition items) that share an ISBN are one
edition, so duplicate Open Library records collapse; the ISBNdb and LC
catalogue records for its ISBNs join it, unless the source gives the ISBN to
a book by someone else (a different title alone is taken as a translation's).
UUIDs are kept across rebuilds: a cluster takes the hub its records already
represent. Golden values follow the docstring's order (LC first, then
ISBNdb or Open Library); an Open Library date before the work is not used.
Writes `represents` (edition → each source record), `embodiment` (our work →
our edition) and a golden record per edition. `work_xref.py` now builds the
hub too and draws matrices 2 and 3 from it (`--no-hub` to leave it unsaved).

Danticat: 59 editions from 143 source records; 6 with duplicate Open Library
records (one with four), 3 translations whose ISBNdb title is the translated
one, 1 ISBN that ISBNdb gives to another book.

### ISBN arbiter (2026-12-29)

```sh
python pipelines/isbn_arbiter.py --author "Philip Roth" [--dry-run]
```

Settles ISBNs that Open Library files under one of our editions while ISBNdb
or the LC catalogue gives them to another book or title. Rules (the
docstring has the weights):
1. The source's own record: crediting our author, or the same title with no
   other author, or a title in another script with the ISBN in another
   language's group, is the same book. No lookups.
2. Otherwise evidence is weighed: an ISBN Open Library holds with an invalid
   check digit (a typo that the ISBN-13 conversion turns into someone
   else's ISBN); where Open Library's record came from (bookseller import vs
   library record or scan); page counts; the publisher's registrant prefix
   (from ISBN International's range message); and witnesses by ISBN: Google
   Books (only volumes carrying the ISBN), LC, LIBRIS, DNB, BnF catalogue,
   Internet Archive, Wikidata, and other Open Library works holding it.
3. For Open Library errors, the edition's own ISBN is searched for (ISBNdb
   and Google Books title searches); only a single match is proposed.

Verdicts (`ol_typo`, `ol_wrong`, `source_wrong`, `same_book`, `undecided`)
go to `ops.isbn_verdicts`; `edition_hub.py` applies them (a wrong ISBN comes
off the Open Library record, a same-book record joins the edition) and
`work_upstream.py` stops holding the findings they settle. Corrections go to
the upstream queue: `fix_isbn`, `remove_isbn`, `invalid_isbn` for Open
Library, `wrong_record` for ISBNdb or LC. Google Books needs a key, held as
a network secret (header `X-Goog-Api-Key`), never in code or config.

Danticat: 3 disputes; the Crockett ISBN is Open Library's error (bookseller
import, page count). Roth: 17; the Hatter Fox clash is an invalid ISBN-10
on two Open Library records, and 3 invalid check digits were found in all.

### Collections and their parts; work decisions (2026-12-29)

A collection is one work whose parts are works of their own, each with its
own form (Goodbye, Columbus: the 1959 collection, containing the novella
"Goodbye, Columbus" and five short stories). `work_xref.py` now:
- drops a title-matched Wikidata item that is a part of another matched
  item (its P361, or the other's P527), so the collection, not its title
  novella, is our work;
- saves the collection's parts from Wikidata "has part" (P527) in
  `vault.composition` (work hub → part item) and in the golden work record,
  and lists them as Contents on the works page;
- records `represents` from our work to its Wikidata item when there is
  exactly one.
Awards stay on the collection, the work our lists name.

`work_decide.py --author NAME` turns work findings into decisions: a work we
class as a novel whose Wikidata item is a short story collection (with
parts, or Open Library subjects saying short stories) becomes
`work_form = stories`, which the work's form satellite (`bv_works.py`) then
uses. A story cycle Wikidata calls a novel (The Dew Breaker) stays open:
that is our call.

### Form terms (2026-12-29)

```sh
python pipelines/form_terms.py vocab
python pipelines/form_terms.py wikidata --all
python pipelines/form_terms.py assign --work TITLE --author NAME --terms short_story_cycle,novel_in_stories --reason TEXT
python pipelines/form_terms.py remove --work TITLE --author NAME --terms TERM
python pipelines/form_terms.py list [--term TERM]
```

A controlled vocabulary (`form_terms` in config.yaml: novel, novella, short
story collection, cycle, sequence, composite novel, novel-in-stories,
fix-up, episodic novel, with Wikidata items where they exist and broader
terms) alongside `core.works.form_class`, which stays coarse and decides
scope. Terms are not mutually exclusive. Each term on a work is a decision
(`form_term:<work_id>:<term>`) from the Wikidata rule (the item found by
P648 names the term's item as form, class or genre) or from an `assign`
with a reason; `remove` rejects one, and the Wikidata rule never re-adds a
rejected term or overrides an assigned one (`author_xref.save_decisions`,
the one writer for all decision tools). Each change refreshes the work's
form satellite, so `mart.works_current.form_terms` follows at once.

The `wikidata` command also lists works we class as novels that Wikidata
calls short story collections (22 at the first run).

### Business Vault: computed satellites for works; the works mart (2026-12-29)

```sh
python pipelines/bv_works.py --all [--dry-run]
python pipelines/run_flow.py f/booklist/apply_decisions   # same refresh, as its last step
```

The rules live in `windmill/f/booklist/bv_works.py`; `pipelines/bv_works.py`
is its command line and the `refresh()` the decision tools call. The
`apply_decisions` flow ends with a `refresh_works` step that runs it on every
work (or the flow's `work_ids`), so `master_v2_build_core`, `author_master`
and `author_crosswalk`, which end with `apply_decisions`, leave the mart in
step with the rebuilt hubs. Unchanged works add no version (about 30 seconds
for 4,165 works with the Wikidata answers cached). In Windmill the step
connects with the `f/booklist/capella` resource; under `run_flow.py` it is
given the run's Data API query function instead. Helpers it shares with the
command-line tools (title matching, the Wikidata query cache) are in
`windmill/f/booklist/booklist_common.py`.

A Wikidata item already linked to a work (by its Open Library ID, or by us)
counts if one of its titles is related to ours: the same title, one inside the
other as whole words ("Pinocchio", "The Adventures of Pinocchio"), or a
letter or two apart (our "Tokias" for "Toklas"). Finding a work by its
author's titles needs an exact title.

The work hub (`core.works`) is identity: our UUID and business keys. What we
conclude about a work lives in computed satellites attached to it, one per
rule family: `bv.work_title` (display and original title), `bv.work_publication`
(first-publication year), `bv.work_form` (form class and form terms),
`bv.work_language` (original language). Each keeps insert-only versions
(`v:<work_id>:<load time>:<hashdiff>`, linked to the previous one) and a `cur:<work_id>`
pointer. A version is added only when a value, its method, its evidence or
the rule version changes; a rerun adds nothing. Every value records its
method (source selection, standardisation, manual or rule decision, none),
source, evidence, reason and the candidates considered; a value nothing
supports is null with a reason. Decisions (`ops.decisions`, with optional
effective_from/until) outrank every source. Ties break by a stable order.

Rule version 1 was a faithful port of the v2 values. Reviewing its 218 year
conflicts showed the v2 year is Open Library's `first_publish_year`, often
impossible (1800 for George Eliot), and that many matched Wikidata items
were editions. Since version 4 the Wikidata work item (editions followed to
their work, or found by author and exact title) outranks v2, and years the
author's life rules out are never chosen (see the module docstring). On
2026-12-29 that changed 576 years: 97 filled, 64 impossible v2 years
replaced, 407 where the work item differs, 8 left null for review. With
`--propose` the Wikidata errors found are queued in `ops.upstream`.

Where the rules leave a year null or wrong, an owner's decision settles it,
with its evidence:

```sh
python pipelines/work_decide.py year --work WORK_ID --value 1865 \
    --evidence wikidata:Q92640 --reason "Wikidata Q92640 gives 1865"
```

`mart.works_current` (one document per work) assembles the hub's identity
with the current value of each satellite, the source of each and the
satellite versions it read. It is the read path for what we know about a
work: `author_xref.py`, `work_xref.py`, `form_terms.py` and
`work_decide.py` read it. The tools that record work decisions
(`author_decide.py`, `work_decide.py`, `form_terms.py`) refresh the
satellites and mart rows of the works they touch, and `apply_decisions` no
longer writes work years, forms or form terms to the hub. The hub's v2
attributes stay as they were, read only as the `booklist_v2` source.
Windmill flows that match on identity (Open Library IDs, author IDs) still
read `core.works`.


### Edition names (2026-12-30)

```sh
python pipelines/bv_editions.py --author "Philip Roth" [--dry-run] [--review FILE]
```

`bv.edition_names` holds, for each edition in an author's edition hub, the
edition's name as its records give it (rules in
`windmill/f/booklist/edition_names.py`; the LC parser in `work_sources.py`
now also returns the MARC title fields):

- the parts of the title: title proper (245 `$a`), subtitle (`$b`) and what
  kind it is (part of the title, a genre word such as "a novel" or "Roman",
  or an edition note), part number and name, alternative and parallel
  titles, variant titles (246);
- language and script; for a language written in another script, the title
  in that script (from the record, or LC's 880 field) with the romanised form
  beside it, or a flag when only a romanised form is known;
- translation: the uniform title (240: "Everyman. Spanish"), the original's
  language (041 `$h`), translators (700 `$e`, or the statement of
  responsibility); a 240 that is a collective heading ("Short stories.
  Selections") is kept as such, never as the work's title;
- sort title (LC's non-filing count, else the language's articles), match key
  (no case, accents, punctuation, spaces or leading article), and each source
  record's reading with what cleaning changed.

Library records are read by structure. Retail and Open Library titles are
cleaned of bracketed series and edition notes, an appended author name,
"/ druk 1", proof notes, inverted articles and missing spaces; a title that
is another record's title plus more words ("The Farming of Bones A Novel",
"Operation Shylock. Ein Bekenntnis") is read as that title with a subtitle.
The edition's name is the heaviest group of records by match key (a library
record weighs 3, others 1); its written form keeps a library record's words,
the leading article and accents, in title case for English and sentence case
for other languages. The language is the records' vote, with the ISBN's
registration group as one vote (978-0 and 978-1 count as English).

First run (Danticat and Roth, 401 editions): every edition named; 32
translations identified; 8 where the records still disagree (typos such as
"PUSH, BLIKK, MINNE", or a retail record of another book); 9 with no
language (no ISBN and no language in any record). Versions follow the
satellite convention (`v:<edition uuid>:<load time>:<hashdiff>`,
`cur:<edition uuid>`); a rerun adds none.

Edition names, rule version 4: each record has `byline`, the name its
records print for the author. An edition in another language keeps the
work's title only if the title proper is the same with its accents
(German "Operation Shylock", not French "Opération Shylock"); work names
take a name's form from its own-language editions.

### Work names (2026-12-30)

```sh
python pipelines/bv_work_names.py --author "Philip Roth" [--dry-run] [--review FILE]
```

`bv.work_names` holds all of a work's names in one versioned record, built
from its editions' names (`bv.edition_names`, so run `bv_editions.py`
first), each edition counting once. Rules in
`windmill/f/booklist/work_names.py`. Editions are grouped into names by
language, script and match key. Each name has its title proper, a subtitle
(only one carried by more than half its editions, or by half when library
records give it), the subtitles seen with their kind and counts, sort title,
match key, romanised forms, editions and library editions, first and last
year, other languages that use it, translators, the sources that give the
same name (Wikidata's label and original title, our lists' title), and flags
(a generic title; a key another of the author's works shares).

Roles follow the work's original language (Wikidata's P407; else what its
translated editions name; else its earliest edition's language): original
and original_variant; english and english_variant for a work not written in
English; translation and translation_variant in each other language;
source_only for a name only Wikidata or our lists give. The name with the
most editions in a language is preferred there. A name that is another
plus more words is read as that name with a subtitle ("Goodbye, Columbus and
Five Short Stories"). An edition with no known language whose title is the
work's own counts toward the original, marked as assumed. Editions keeping
the work's title in another language count toward it, as used there.

First run (Danticat 6 works, Roth 15): 99 names in 15 languages. Step 3
(open) points the work title satellite at these names.

### Display titles from the work names (2026-12-30)

The work title satellite (`bv_works.title`, rule version 5) now reads
`bv.work_names`. Its display title is, in order:
1. an owner's `work_title` decision (`work_decide.py title`), which can give
   a subtitle too;
2. the editions' consensus: the preferred English name (the original's,
   for a work written in English), when two or more editions carry it;
3. our lists' title, with title case put right ("Claire Of The Sea Light"
   to "Claire of the Sea Light": articles, conjunctions and short
   prepositions lower case unless first, last, after a colon or after
   "Or,"; "up", "off", "on" and "so" are left alone, being often adverbs);
4. a single edition's name;
5. Wikidata's English label.

New fields: `display_subtitle` (the subtitle most of the name's editions
carry, else one of kind `title` its earliest editions carry on two or more)
and `full_title` (title and subtitle; a subtitle starting "and" joins
without a colon: "Goodbye, Columbus and Five Short Stories"). For a work
not written in English, the original title prefers the editions' preferred
name in that language over Wikidata's P1476.

First run: 21 works take their title from the editions, 914 have our lists'
title case put right, 3,230 are unchanged.

### Part editions (2026-12-30)

```sh
python pipelines/part_editions.py --author "Philip Roth"
python pipelines/part_editions.py confirm --edition EDITION_ID [--part wikidata:Q...] --reason "..."
python pipelines/part_editions.py reject --edition EDITION_ID --reason "..."
```

A collection shares its title with one of its parts (Goodbye, Columbus), so
an edition of the part alone is matched to the collection by title. Rules in
`windmill/f/booklist/part_editions.py`: for a work with three or more printed
editions giving a page count, a printed edition under half the median is a
candidate part edition (naming the part whose title it carries, when the
work's Wikidata parts are known); under 20 pages is a page count that looks
wrong. Audio and e-books are not judged. The owner confirms or rejects each
(kind `edition_part`, key `edition_part:<edition_id>`); decided editions
leave the listing, and confirmed ones no longer count toward the work's
names. They stay in the collection's edition hub until part works get hubs
of their own.

### Author satellites (2026-12-30)

```sh
python pipelines/bv_authors.py [--author NAME ...] [--dry-run] [--review FILE]
python pipelines/bv_authors.py name --author NAME [--value NAME] [--sort "Family, Given"] --reason "..."
```

Three computed satellites on the author hub, and `mart.authors_current`
(rules and their order in `windmill/f/booklist/bv_authors.py`; the
apply_decisions flow runs it last, after bv_works):

- `author_name`: display_name, sort_name, description. Display name: an
  owner's `author_name` decision; else the printed byline, when one is on
  three or more of the author's English-language editions and on more than
  half of those with a byline (each edition's `byline` in
  `bv.edition_names`: its records voted, an LC statement of responsibility,
  245 `$c`, counting three times; others' credits, publishers and other
  people's names left out); else the reviewed golden record's name
  (unless it only adds middle names to ours); else Wikidata's English label
  when it is our name in another spelling (same letters, a given name spelt
  a little differently, a middle name cut short, or ours without middle
  names; never a fuller name, and never losing our accents); else our
  lists' name. Sort name from Wikidata's family name (P734) when the name
  ends or begins with it; family name first for citizens of China, Taiwan,
  Hong Kong or Korea; else the last word with its particles.
- `author_life`: born, died (`{date, precision, year}`), born_year,
  died_year. The golden record's LC dates, else Wikidata's most precise
  non-deprecated statement; Wikidata's date when it is the same year as
  LC's and more precise. dates_disputed lists the fields whose years differ
  between the sources (Wikidata's statements and LC), for review.
- `author_ids`: ids (the golden record's vote, else the crosswalk's
  non-conflicting rows), ids_conflicting, and wikidata_shared_with: other
  author hubs claiming the same Wikidata item. A shared item's facts are
  used only by a hub whose name matches the item's label.
- A Wikidata item is our author only if one of its English names (label or
  aliases, so pen names count) matches ours, loosely: words in either order,
  initials, "Jr." dropped, a letter or two off, the end of a longer name, or
  either half of a combined entry ("X/Y", "X and Y"). Otherwise its dates
  and description are not used and `wikidata_name_mismatch` records it for
  review (5 at the first run: links to another person, and one entry naming
  two authors). Reviewed (golden) authors are not checked.

First run (2,449 authors): golden record for 74, one usable Wikidata item
for 1,883; no birth date for 639; 121 display names differ from our lists'
(mostly initials, accents and Mc/Mac capitals). 18 Wikidata items are
claimed by two hubs: duplicate hubs for one person (typos, name forms) and
a few wrong links (a translator or relative's item).

### Batch runner for authors, works and editions (2026-12-30)

```sh
python pipelines/run_authors.py --work-dir DIR [--limit N] [--max-isbns 600] [--retry-partial]
python pipelines/run_authors.py --status
```

Runs, per author (most works first): `author_xref`, `work_xref`,
`isbn_arbiter`, `edition_hub`, `bv_editions`, `bv_work_names`; then
`bv_works --all` and `bv_authors` once at the end. Progress in `ops.runs`
(`author_build:<author_id>`: done, partial, deferred, failed), so a run
resumes where the last stopped; logs per author in DIR/logs.

ISBNdb allows 5,000 requests a day and is asked one ISBN at a time. Before
an author runs, its works' Open Library edition lists are fetched (cached
for work_xref) and their ISBNs counted; an author over `--max-isbns` is
deferred (a classic with hundreds of editions), to run by name when wanted.
When ISBNdb refuses for its quota, the shared fetcher writes
DIR/isbndb_quota and every step stops asking it; the current author is
marked partial and the runner stops.

### Turning the cluster off and on; backups (2026-12-30)

```sh
python pipelines/cluster.py status
python pipelines/cluster.py on          # waits until healthy and the Data API answers
python pipelines/cluster.py off         # refuses during an author run; backs up first
python pipelines/cluster.py backup      # on-demand full backup, waited for
python pipelines/run_authors.py --work-dir DIR --wake --off-when-done
```

Measured on the one-node cluster: turning off takes about 3½ minutes
including a full backup (about a minute for 330,000 documents, 478 MB);
turning on takes about 3½ minutes. The Data API keeps its address (and
reports itself enabled while the cluster is off), so this environment's
network secret for it keeps working; `power.data_api_off_when_off` in
config.yaml stays false.

Backups: `backup.schedule` in config.yaml (applied by deploy.py) is a weekly
full backup on Sunday with daily incrementals, kept 30 days. Scheduled
backups only run while the cluster is on; `cluster.py off` takes one first.
Capella keeps a cluster off for at most 30 days.

Windmill's monthly refresh (03:17 UTC on the 1st) wakes the cluster itself:
its first step (`f/booklist/capella_cluster`, action `wake`) turns the
cluster on if it's off and records how it was; its last step (`restore`),
and the flow's failure handler, put it back as it was, taking a backup
before turning it off again. That costs 2 executions and about 10 minutes
when the cluster was off. The script needs a Capella Management API key
(Project Owner on the booklist project is enough; its secret, not its ID) in the Windmill secret
variable `f/booklist/capella_api_key`, which deploy.py creates with a
placeholder; the key is pasted in Windmill once, by hand.

### Two phases: everything without ISBNdb, then ISBNdb where it adds something (2026-12-30)

ISBNdb never creates an edition: editions come from Open Library's edition
records (and Wikidata's), and ISBNdb is asked by their ISBNs as one more
witness. On the first 34 authors (6,363 editions) it supplied 97% of format
values, 25% of page counts, 18% of languages and 2–3% of titles, years and
publishers. Its quota counts every ISBN, bulk requests included, so it
can't be stretched; the LC catalogue costs as much time per ISBN but had a
record for only 9% of editions.

```sh
python pipelines/run_authors.py --work-dir DIR --no-isbndb      # phase 1: all authors, no ISBNdb
python pipelines/isbndb_backfill.py --work-dir DIR [--limit N]   # phase 2: daily, after 00:00 UTC
python pipelines/isbndb_backfill.py --work-dir DIR fetch --dry-run
```

Phase 1 marks authors no_isbndb (nobody is deferred). Phase 2 asks ISBNdb
about one ISBN per edition that still lacks format, pages or language, most
listed works first, then rebuilds those authors' editions from the stored
records; an author with nothing left to ask becomes done. `ISBNDB_OFF=1`
makes every step skip ISBNdb (stored records are still used).

### Awards: award, category, cycle, stage (2026-12-31)

```sh
python pipelines/award_master.py [--dry-run] [--review FILE]
```

`awards.yaml` is the awards registry: each award with its name history, kind
(juried or reader-voted) and the Master v2 lists that feed it, and the
categories in scope (only the novel-ish categories the original spreadsheet
covered). `award_master.py` turns the Master v2 award rows into:

- `core.awards` (`award:<award>`), `core.award_categories`
  (`award_category:<award>:<category>`)
- `core.award_cycles` (`award_cycle:<award>:<category>:<cycle>`): one round of
  a category, labelled as the award labels it. A cycle is not a publication
  year: Costa 2019 was announced in January 2020. `announced` (stage dates) is
  empty until a source supplies them.
- `core.award_stages` (`award_stage:<award>:<category>:<cycle>:<work_id>:<stage>`): one stage one
  work reached, with `ladder` 1 longlist, 2 shortlist, 3 winner (honor is off
  the ladder), the award's own `label`, and each source's evidence under
  `sources.<source>`. A work's best result is its highest `ladder`.

Rules: a category's `match` routes rows by their class label; stages come from
the label, then the category's `default_stage`, then Master v2's tier. Costa
Book of the Year also records the Novel win it was chosen from (`implies`).
One-off "best of" contests take their contest's cycle and keep the book's
original year as evidence. Goodreads Choice's winner is the nominee with the
most votes, and none when several tie. Salon Book Awards and Library Reads stay
lists. The review lists cycles with more than one winner: some are joint
prizes, others are rows labelled with a publication year instead of the award
year, or finalists labelled as winners; they wait for the Wikidata/Wikipedia
reconcile. Award Wikidata IDs are filled by that reconcile, not by hand.

### Awards reconcile with Wikidata (2026-12-31)

```sh
python pipelines/award_reconcile.py [--dry-run] [--review FILE]
```

Run after `award_master.py`. Finds the Wikidata item of each award and
category (by its names, its `search:` names and the Master v2 list names;
only award or prize items; a `wikidata:` pin in awards.yaml outranks the
lookup), then reads each category item's P166 (won) and P1411 (nominated)
statements with their P585 year and, for statements on a person, P1686 (for
work). A statement's work is matched to ours by Open Library ID, Wikidata ID,
then title and author's surname, preferring the copy that has a record in the
category. Matches go on the stage record as `sources.wikidata`; disagreements
go to `ops.award_checks` with a verdict: `other_cycle` (same work and stage,
another cycle), `other_stage`, `missing` (a work we have, with no record in
the category) and `unconfirmed` (our winner, no Wikidata win, in a category
where Wikidata records wins). Nothing in our stage records is changed by a
finding; corrections wait for a decision.

`originals:` in awards.yaml: a one-off "best of" contest chose among the
category's past winners, and the spreadsheet kept only the "best of" row for
those books, so each row also records the original win in the cycle of its
year (this restored six Booker and six James Tait Black winners).

Wikidata ranks last among award sources (see below): its findings carry
`source: wikidata`, and an agreement with Wikidata is a second opinion, not
proof.

### Award history from ranked sources (2026-12-31)

```sh
python pipelines/award_claims.py --award booker [--cycles 1969-2025] [--dry-run] [--review FILE]
```

Sources of award history are ranked in awards.yaml (`source_ranks`): the
award's own website or archive, then news coverage and press releases, then
Wikipedia, then anything else (Wikidata included). When they disagree the
better-ranked source wins; lower ones fill gaps or stand as a second opinion.

Compiling an award's history is mostly a one-off, award-by-award job, so each
source has its own small reader in `award_sources/` (the source's `reader:`).
The shared part, in `award_claims.py`:

- each page read is saved in the vault (`vault.response`, identifier
  `web:<url>`, endpoint `web:<source id>`, cache rule in config.yaml), so the
  evidence outlives the site and a rerun reads nothing twice;
- each book the source lists at a stage is a claim in `vault.award_claims`,
  with the page it came from, the source's rank and the work it matched (by
  title and author's surname; by title alone only for a work we already have
  in the category, flagged). Claims that match none of our works are kept:
  they are the award's full history;
- a matched claim is evidence on our stage record (`sources.<source id>`);
  disagreements go to `ops.award_checks` with the source and its rank:
  `other_stage`, `other_cycle`, `missing` (one of our works the source lists
  that we don't record in the category) and `unlisted` (we record a work in a
  cycle the source covers and the source doesn't list it).

Nothing here changes which stage records exist; corrections wait for a
decision. Booker: `award_sources/booker.py` reads thebookerprizes.com's
prize-year pages (winner, shortlist, and the longlist from 2001), at the 20 s
crawl delay its robots.txt asks for.

Corrections: `award_claims.py --award A --accept` records each finding's
correction as an accepted owner decision in `ops.decisions`
(`award_stage_add` for the source's top stage in its cycle,
`award_stage_remove` for a record the source doesn't list), and marks the
finding decided. `award_master.py` applies accepted decisions on every
build, so the spreadsheet rows stay as they were. A stage record exists only
while Master v2 or a decision says so. Rerun `award_claims.py` afterwards to
attach the source's evidence to the new records.

### Wanted works (2026-12-31)

```sh
python pipelines/wanted_works.py [--dry-run] [--review FILE]
```

Run after `award_claims.py`. Every book an award source lists that matches
none of our works is wanted, at any stage (longlists included). One entry per
book across sources and awards in `ops.wanted_works`, keyed by normalised
title and author's surname (until the sources' own book IDs are in the
vault), with every stage that puts it there. Statuses: `wanted`;
`established` once a claim for the book matches one of our works;
`out_of_scope` when the owner says so (kept on every rebuild). Rebuilt from
the claims each run, so nobody keeps it by hand.

### Saved pages and sources' own IDs (2026-12-31)

Web pages (award archives) go in `vault.response` like API answers, but
gzipped (`body_gz`, `encoding: gzip+base64`), with the address asked for,
the address it ended at (`final_url`) and the headers that date it
(`last-modified`, `etag`, `date`). The fingerprint in the response key is
taken on a normalised copy (scripts, styles, Drupal view IDs and image
tokens removed), so rereading an unchanged page stores nothing new. Rules in
`windmill/f/booklist/web_pages.py`; reading through the vault in
`award_sources/pages.py` (`repack` moved the first Booker pages over).

Each source's own book and author IDs are identifier hubs in
`vault.identifier` (`booker_book:<slug>`, `booker_author:<slug>`) with the
label the source shows and, after `--book-pages`, the record read from the
book's own page (title, authors, stages, publisher, date as given). The
source's authorship is in `vault.authorship`; `vault.represents` links our
work and author hubs to them (`from: award_claims`, with how they matched).
Claims and wanted works carry the book ID. `author_xref.py` removes only its
own represents links (`from: core.author_ids`).

Candidates and establishing (`wanted_works.py`):
`--candidates` searches Open Library for each wanted book (title and author,
then title alone, then free text; cached as `ol:title-search`) and keeps a
judged candidate on the entry: `ours`, `strong` (title and author fit, the
record with most editions; Open Library duplicates counted), `weak` (found by
an edition's title, or a partial fit) or `none`. `--accept-strong` records
the owner's acceptance of each strong candidate (`wanted_work_accept`
decisions; entry status `accepted`). `--establish` builds a work hub in
`core.works` for each accepted entry (seeded from the Open Library work and
the claims; `form_class` novel from the award's scope), with its author
ours by Open Library author key or name, else a new author hub and its Open
Library link in `core.author_ids`. Their authors get `priority` 1, which
`run_authors.py` runs first, and authors already built are queued again.
Then `award_claims.py --accept`, `award_master.py` and `award_claims.py`
give the new works their award records.

Registry facts per category (`awards.yaml`), from the award's own record:
`forms` are the work forms it admits (`default_forms` otherwise: novel and
stories); a work established from its lists takes the form when its
categories agree on one (`form_class_basis: award_scope`, shown by bv_works
as the source `award_scope`), else its form is left to its own sources.
`wanted_works.py --form-scope` brings those works in line after a change
to `forms`. `stages` gives the cycle each stage below winner was first held
(the Booker's longlist from 2001); award_master.py lists stage records in
cycles before a stage was held and held stages with no records, and writes
`stages_held` on each cycle. `joint` gives the cycles with more than one
winner and how many; only other multi-winner cycles are listed as problems.

### Upstream proposals from the award work (2026-12-31)

```sh
python pipelines/award_upstream.py [--award KEY ...] [--dry-run] [--review FILE]
```

`award_reconcile.py` runs it at its end (or run it alone). It turns the award work
into proposals in `ops.upstream` (see `upstream_queue.py`; statuses and
history of proposals already there are kept; nothing is sent). Only stage
records an award's own source or its press stands behind are used, and only
for the cycles and stages those sources read. Rules in
`windmill/f/booklist/award_upstream.py`:

- Wikidata `award_fix`: a statement on a category item with the wrong stage
  or year, or in a covered cycle the source has no such book for (removed,
  or moved to the prize the registry's `wikidata_misfiled` names). Statements
  are removed by ID (`-STATEMENT` in QuickStatements). A replacement keeps
  what other editors added: the old statement is read from Wikidata (entity
  JSON, at most a day old), its other qualifiers go on the new statement (not
  on a move to another prize, where they are listed instead) and each of its
  references is added back by one more QuickStatements line. The references
  are listed in the proposal (`data.carried`) for review. A statement that is
  already gone is held, not proposed. Where the item has another statement
  for the same prize, QuickStatements would add to that one, so the fix is
  an edit by hand (`data.by_hand`) with no QuickStatements lines.
- Wikidata `award_add`: a backed record with no statement, added on the
  work's item (an edition item is resolved to its work) with year and the
  source's page as reference. Works with no item are counted only.
- Wikidata `award_add_work`: a statement on an author with no work (P1686).
- Open Library `add_work` (an established work it doesn't have),
  `merge_works` (one book as several work records, from the candidate
  search) and `first_publish_date` (a year after the listing, or, where the
  category's `new_books` says it lists new books, too long before it, when
  our year from Wikidata or a decision fits).
