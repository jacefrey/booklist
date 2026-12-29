# Curating the API vault: checks, findings and decisions

Date: 2026-12-29. Status: decisions and the upstream outbox are built for
authors (`pipelines/author_decide.py`, the `apply_decisions` flow; see
`pipelines/README.md`); the rest is a design proposal. Builds on
`2026-12-29-api-vault.md` and the author prototype (`pipelines/author_xref.py`).

## Goal

Build the vault in stages so that every stage both checks itself and checks
its sources:

- **Validate our links:** each identifier we attach to an author, work or
  list is the right one.
- **Cover every angle:** each entity has the identifiers, names and
  relationships the sources know about.
- **Find errors in the sources:** duplicates, conflated people, wrong
  cross-links and wrong values in Open Library, Wikidata, the national
  libraries and VIAF, with evidence good enough to report upstream.

## Three layers, kept apart

| Layer | What it holds | Who writes it | Rebuilt? |
|---|---|---|---|
| Assertions | What each source's record says: its values and the identifiers it calls the same (`vault.response`, `vault.same_as`) | Fetch and parse | Yes, from stored responses |
| Conclusions | Which identifiers represent our entity, and the golden record (`vault.represents`, `vault.golden`) | Rules: the identifier vote and survivorship | Yes, on every run |
| Decisions | A person's ruling on a link, value or finding, with a reason | Review | Never; rules read them as input |

QA works by comparing these layers. A **check** reads assertions and
conclusions and writes **findings**; a person resolves findings with
**decisions**. Rules never overwrite decisions.

## Findings

One collection, `ops.findings`, for every entity type.

| Field | Meaning |
|---|---|
| key | `<check>:<subject>`, so a rerun updates the same finding instead of adding another |
| check | The check's name and version |
| subject | The hub, link or identifier it is about |
| suspect | `our_link`, `source:<scheme>` or `coverage` |
| kind | For example `date_conflict`, `duplicate_record`, `conflation`, `missing_backlink` |
| severity | `blocker` (the golden record may be wrong), `warning`, `info` |
| evidence | Response keys (`resp:<identifier>:<hash>`), with the property or field used. The hash fixes the evidence even after the source changes |
| independent_support | How many independent sources stand on each side |
| status | `open`, `accepted`, `rejected`, `fixed_upstream`, `gone` (the condition no longer holds) |
| proposed_action | Relink, reject a link, override a value, or an upstream correction |
| first_seen, last_seen | When the check first and last raised it |

A finding whose condition disappears on a rerun becomes `gone`, not deleted,
so the history shows what changed and why.

## Checks

Each check is a small function over one entity's assertions and conclusions,
named and versioned in the repo. Findings say which version raised them.

### Our links

| Check | Raises when |
|---|---|
| Name | A linked record's name doesn't match ours or a listed variant (word order, initials and diacritics allowed) |
| Dates against works | The author was born after one of our works was first published, or died long before it without a posthumous publication. Cheap and strong against same-name people |
| Titles | None of our titles appears in the record's works: LC 670 citations, VIAF work lists, Wikidata works, Open Library works |
| Backlinks | A links B but B doesn't link A; the link is kept but weaker |
| Cluster consistency | One cluster holds two identifiers of a scheme that should be unique (two LC IDs, two Wikidata items) whose records disagree |
| Collision | One outside identifier is claimed by two of our entities |
| Redirect | A linked identifier now redirects; relink to the target, recorded as a decision by rule |
| Vote overturned | The identifier vote prefers a different identifier from the one our matching chose (Koestler's Open Library record) |

### Coverage

| Check | Raises when |
|---|---|
| Missing identifier | A record in the cluster asserts an identifier we don't represent (Tom Lin's BnF) |
| Coverage by scheme | Summary: share of entities with each scheme, tracked per run |
| Other identities | Pseudonyms and real names (LC 500 fields, Wikidata P742) that aren't linked, which matters where a prize list gives the pen name |
| Authorship | Co-authors, translators and editors in a source that our work–author links lack |

### Source errors

| Kind | Signs |
|---|---|
| Duplicate record | Two records in one source both belong to the cluster (two Open Library authors, two BnF IDs) |
| Conflation | One record looks like two people: an Open Library author whose works span an impossible range, a Wikidata item with two LC IDs whose dates differ, a VIAF cluster holding an ID whose dates don't match |
| Wrong cross-link | A record points to an identifier the cluster rejects (Wikidata to a stub Open Library author) |
| Wrong value | One source's name or dates disagree with the independent majority |
| Missing backlink | A source lacks the reverse of a link the other source makes (Wikidata links an Open Library author that doesn't link back) |
| Stale record | A redirect or deprecated identifier still in use by other sources |

## Weighing sources

Sources aren't equal and aren't independent:

- **Curated authorities** (LC, BnF, GND, ISNI) are maintained by
  cataloguers. **Open** sources (Wikidata, Open Library) take anyone's edits.
- **Copies count once.** Wikidata imports from VIAF; VIAF clusters the
  national libraries; Open Library copies identifiers from Wikidata. A
  finding counts *independent* support: for example, LC and the Wikidata
  value it was copied into count as one, unless their records disagree.
- The identifier vote moves from a plain count to weighted support. Weights
  sit in `config.yaml`, so changing them is a reviewed change, measured
  against the reference set.

## Decisions

`ops.decisions`, one document per ruling:

- **subject:** hub, link, value or finding
- **ruling:** accept, reject, relink to X, or set a value
- **reason**, **who**, **when**
- **evidence:** the response keys the reviewer looked at

As built for authors: a finding has a stable key, `<check>:<author_id>:<subject>`,
and its decision has the same key, so it stays resolved across runs. Rules
settle most findings (`author_decide.py`); the owner settles the rest.

The golden-record rules read decisions first. A decision that the sources
later make moot (an upstream fix lands) is flagged for review, not
silently dropped.

## Reporting back to sources

Each source gets an outbox in `ops.upstream`, in the form that source accepts:

| Source | Form |
|---|---|
| Wikidata | QuickStatements lines (add, remove or deprecate a claim), with references to the evidence |
| Open Library | Author merge requests and `remote_ids` fixes; `ops.ol_corrections` becomes this outbox |
| Library of Congress | Text for its name-authority feedback form |
| VIAF | Not editable: fix the member library's record instead |

Nothing is sent without approval. After a fix lands, a refetch sees it and
the finding becomes `fixed_upstream`.

## Stages

Each stage ends at a gate: numbers to look at and findings to clear before
the next.

1. **Reference set.** About 50 authors chosen to cover the hard cases:
   famous, obscure, same-name, non-Latin names, pseudonyms, co-authors,
   translated authors, and records already known to be wrong. Checked by
   hand once; the expected golden record is stored as decisions. Gate:
   checks and vote reproduce the reference set.
2. **Full run, clear cases.** Run the vault over all authors. Accept
   clusters where at least two independent sources link each other both
   ways and the dates fit our works. Gate: share accepted, findings by kind.
3. **Triage by kind, largest first.** A pattern points to a rule bug: fix
   the rule, rerun, and compare with the reference set. One-off cases go to
   review as decisions.
4. **Upstream outbox.** Review and send corrections per source.
5. **Works, lists, editions.** The same loop for each hub, with their own
   checks: titles across languages, prize years and categories, ISBNs.
6. **Ongoing.** On refresh, a changed response that a golden value or
   decision relies on raises a finding.

## Regression

Every change to parsing, checks, weights or survivorship is run against the
reference set and then the whole vault. The run reports:

- reference set: expected golden records reproduced, and any that changed
- whole vault: golden records that changed, findings opened, closed and gone,
  by kind

This is the vault's version of comparing `books.csv` with the previous build.

## Review screen

The cross-reference matrix becomes the review screen: findings beside the
cells they concern, with accept, reject or relink on each. Artifact pages
can keep their own data, so decisions could be stored there and pulled into
`ops.decisions` by a pipeline step. To be confirmed before relying on it;
the fallback is a review sheet the pipeline reads.

## Open questions

- Source weights: start equal within each group (curated, open) and tune
  against the reference set, or set by hand first?
- How long to keep `gone` findings and superseded responses.
- Whether accepted-by-rule clusters need any human sampling, for example a
  random 2% each run.
