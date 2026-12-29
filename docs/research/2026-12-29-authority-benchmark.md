# Authority sources for authors and works: a benchmark

Date: 2026-12-29. Script: `pipelines/research/authority_benchmark.py`.

## Question

Which library and linked-data authorities can identify the **authors** and
**works** on our prize lists, how often each one finds them, how often a
name is ambiguous, and how well the sources agree with each other and with
our Open Library matches. The candidates were Library of Congress, VIAF,
WorldCat Entities, BnF, GND, ISNI, IdRef, Wikidata and Open Library.

## Method

- **Sample:** 100 works from prize lists in `core.appearances`, from 2020
  on: winners, shortlists and longlists of 13 prizes, about 8 per prize,
  drawn at random with a fixed seed. No Women's Prize entries that recent
  are in our data yet.
- **Search by name, where a source offers it:**
  - Library of Congress: `suggest2`, personal names only
  - ISNI: SRU
  - BnF: SPARQL, by `foaf:name`
  - GND: DNB SPARQL, by preferred and variant names
  - Wikidata: SPARQL, by label and alias, humans only
- **Crosswalk:** each author's Wikidata item, found by our Open Library
  author key (P648) or by a unique name match, gives their LC, VIAF, BnF,
  GND, ISNI, WorldCat Entities and Open Library IDs. The VIAF cluster is
  then read for its sources and work titles.
- **Works:**
  - Wikidata: work items by this author, title match
  - VIAF: work titles in the author's cluster
  - Library of Congress: name/title authorities
  - BnF: work records with `dcterms:creator`
  - GND: works with `gndo:firstAuthor`
  - WorldCat Entities: through the Wikidata work item's ID
- **Cost:** about 1,100 requests, one a second per host, about 10
  minutes. Every answer is cached, so a rerun is free.

## Access from a script

| Source | Search | Fetch by ID | Notes |
|---|---|---|---|
| Library of Congress (id.loc.gov) | yes | yes | `suggest2`; JSON |
| VIAF | **no**: `api/search` and `api/cluster-record` answer 403 | yes, `viaf.org/viaf/{id}` (JSON) | The old SRU search redirects to the web UI. `sourceID/LC|…` returned an empty object. |
| WorldCat Entities | **no** without OCLC credentials | yes, `id.oclc.org/worldcat/entity/{id}` (JSON-LD) | |
| BnF | yes (SPARQL) | yes | |
| GND | yes, through `sparql.dnb.de/api/gnd` | yes | lobid.org reset the connection from this environment |
| ISNI | yes (SRU) | yes | |
| IdRef | not tested | not tested | reset the connection from this environment |
| Wikidata | yes (SPARQL) | yes | |

## Results: authors

| Source | Found by name | Name matches several people | Linked from Wikidata | Search agrees with Wikidata |
|---|---|---|---|---|
| Wikidata | 95% | 22% | (identified 83%) | n/a |
| Library of Congress | 98% | 24% | 79% | 77% |
| GND | 92% | 16% | 70% | 67% |
| ISNI | 92% | 49% | 71% | 68% |
| BnF | 45% | 5% | 51% | 35% |
| VIAF | no search | n/a | 80% | n/a |
| WorldCat Entities | no search | n/a | 63% (all resolve) | n/a |
| Open Library (our match) | n/a | n/a | 59% | 57% |

- **Wikidata identified 83 of 100 authors.**
  - 57 were found through our Open Library author key.
  - 26 were found by a unique name match; 24 of those items have no Open
    Library ID at all.
  - Of the 17 not identified, about 5 have no item (e.g. Kate Briggs, Tim
    Finch, Uschi Gatward, and a co-author pair stored as one name).
  - The other 12 have a name shared by several people in Wikidata (Sarah
    Perry, Alan Garner, Thomas Morris, Andrew McMillan), and no Open
    Library link to tell them apart.
- **Library of Congress has a name authority for almost every prize
  author.** A quarter of names match several LC people. Where Wikidata
  carries an LCCN, it is one of the LC candidates in 77 of 79 cases. The
  one disagreement is Karen Jennings: Wikidata's LCCN belongs to someone
  else. That's the same author Open Library mismatched (see the author
  mastering notes).
- **VIAF is the hub, but only by ID.** 80 authors have a VIAF cluster.
  - The median cluster combines 21 sources. Most common: LC 79, Wikidata
    78, DNB 77, ISNI 73, SUDOC 73, Netherlands 68, BnF 67, Norway 66,
    Israel 65, Canada 64.
  - Without search access, VIAF can't be the starting point; it has to be
    reached through an ID from somewhere else.
- **GND covers English-language prize authors surprisingly well:** 92%
  found by name, with less ambiguity than LC.
- **ISNI is weak for identity.** Half the names return several ISNI
  records, often duplicates of the same person.
- **BnF only knows authors who have been published in France:** 45% found.
- **Open Library vs Wikidata:** where Wikidata has an Open Library author
  ID, ours matches in 57 of 59 cases. The other two (Alice Zeniter, Juliana
  Delgado Lopera) are Open Library duplicate author records.

## Results: works

| Source | Work found |
|---|---|
| VIAF (title in the author's cluster) | 71% |
| Wikidata work item | 63% |
| GND work record | 17% |
| BnF work record | 12% |
| Library of Congress name/title authority | 10% |
| WorldCat Entities (through Wikidata) | 0%: Wikidata work items carry no WorldCat Entity IDs |
| Any of the above | 81% |

- **Coverage falls for newer books and lesser prize tiers.** Wikidata has a
  work item for:
  - 15 of 17 winners, 43 of 70 shortlisted, and 5 of 13 longlisted books
  - 34 of 47 books from 2020–21, but 29 of 53 from 2022–25
- **Institutional work authorities are rare for new novels.** LC, BnF and
  GND create work records selectively, mostly for translated or
  much-studied works.
  - LC's name/title headings, where they exist, use the original-language
    title plus a language ("Umibe no Kafuka. English").
  - GND and VIAF also file works under original titles.
- **VIAF clusters list titles, not stable work IDs** we can reach from
  here. They confirm that a work exists but don't identify it.
- **Wikidata work items link to other catalogs:** Open Library 30,
  Goodreads 28, LibraryThing 12, OCLC work 10, VIAF 8, GND 7, BnF 1.
- **Our Open Library work vs Wikidata's: 27 of 30 agree.**
  - *The Island of Missing Trees* and *Such a Fun Age*: Open Library has
    duplicate works.
  - *Drive Your Plow Over the Bones of the Dead*: Wikidata links an Open
    Library edition, not a work.
- **WorldCat Entities couldn't be evaluated for works.** It has no public
  search, and no Wikidata work item in the sample carries its ID. Testing
  it needs OCLC API credentials.

## Conclusions

1. **Authors: anchor identity on the Library of Congress name authority,
   with VIAF as the crosswalk and Wikidata as the open path to both.**
   - LC finds almost everyone and is the most consistent with the other
     sources.
   - VIAF ties LC to DNB, BnF, ISNI and national libraries elsewhere.
   - Wikidata is the only source here that lets us get from our Open
     Library key to all of them in one query.
   - For authors Wikidata can't place, LC's own search plus a Wikidata
     lookup by LCCN (P244) is the fallback that resolves ambiguous names.
2. **ISNI and BnF add little for this corpus.** ISNI's duplicates make it
   unreliable for disambiguation. BnF only covers translated authors.
3. **No authority identifies recent novels well. The work ID has to be
   ours.**
   - Open Library and Wikidata are the best outside links: 63% of works
     have a Wikidata item, falling to about 55% for books from 2022 on.
   - Institutional work records exist for 10–17%.
   - Prize-list books are newer than most authority work records.
4. **Disagreements are useful findings:**
   - Open Library duplicate works and authors
   - a wrong LCCN on Wikidata
   - Wikidata linking an edition where a work belongs

   They're candidates for corrections, like the Open Library ones we
   already queue.
5. **Contributing back:** 24 Wikidata author items in the sample have no
   Open Library ID. Adding P648 would make the crosswalk work for others
   too.
6. **Still open:**
   - WorldCat Entities for works (needs OCLC credentials)
   - IdRef and lobid (not reachable from this environment)
   - a bigger sample with translated and older works, where LC, BnF and GND
     work authorities are more common
