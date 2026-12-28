# booklist

Builds a de-duplicated **book master** from many "best books" sources (literary
prizes, all-time canon lists, school curricula, reader-voted lists): one row per
work, keyed by its [Open Library](https://openlibrary.org) work ID (`OL…W`).

The pipeline:

1. **fetch**: checks every Open Library ID recorded in the source against the
   API, follows merged-work redirects, and re-searches rows whose ID is missing
   or doesn't match by title and author. A last pass corrects known source
   misspellings and accepts translations whose Open Library work title is in the
   original language. All responses are cached, so this runs once.
2. **build** (offline): merges spelling variants and duplicate works, picks a
   first-publication year, scores match confidence, classifies each work's form
   (novel, stories, play, poetry, nonfiction) and writes the tables.

## Input

An `.xlsx` workbook with two sheets:

- `TABULAR Awards`: one row per (book, source, year), with columns
  `Author Title - Concat`, `Title`, `Author`, `Form`, `Year Published`,
  `Award`, `Award Class`, `Year Awarded`, `Points`, `OLID (/books/ ?)`
- `AP Works Tested 1971-2017`: AP Literature exam works (rows marked `UPDATE`
  are added to the awards rows)

No other sheet is read.

## Usage

```sh
pip install -r requirements.txt

# 1. query Open Library (rate-limited; resumable; skips what is cached)
python -m booklist fetch --workbook path/to/source.xlsx --cache path/to/ol-cache

# 2. build the master tables
python -m booklist build --workbook path/to/source.xlsx --cache path/to/ol-cache \
    --out path/to/output [--xlsx master.xlsx] [--fetch-subjects]
```

## Output

| File | One row per | Notes |
|---|---|---|
| `books.csv` | work | Open Library metadata, `match_status`, `confidence`, `review_reason`, `form_class`, `in_scope` (novels and story collections) |
| `aliases.csv` | source spelling of a work | maps every source title/author to its `book_id` |
| `sources.csv` | source list or prize | row count, years, `source_type` |
| `appearances.csv` | work on a source in a year | rank, votes, tier (winner, shortlist…) |

Works not found in Open Library get a provisional `BK…` ID.

## Package layout

| Module | Purpose |
|---|---|
| `booklist/match.py` | title/author normalization, match verdicts, study-guide detection |
| `booklist/openlibrary.py` | API client and cached fetch steps |
| `booklist/workbook.py` | reads the two input sheets; known source-data corrections |
| `booklist/build.py` | assembles books / aliases / sources / appearances |
| `booklist/forms.py` | form classification |
| `booklist/form_overrides.py` | hand classifications of well-known works |

Design notes and research are in [`docs/`](docs/).

The `dags/`, `tests/`, `.astro/` and `Dockerfile` files are an Astronomer
(Airflow) scaffold for a future scheduled pipeline; they are not used yet.

Open Library data is [CC0](https://openlibrary.org/developers/licensing).
Please respect the API's [rate limits](https://openlibrary.org/developers/api).
