# CLAUDE.md

Instructions for Claude Code sessions working in this repository.

## This repository is public

Commit **code and public-safe documentation** (design notes and research go in
`docs/`; see `docs/README.md`). Never commit, quote in code, comments or docs,
or write into commit messages:

- input workbooks (`*.xlsx`) or any personal data from them (reading status,
  purchase history, personal notes)
- build outputs or caches (`master/`, `data/`, `ol-cache/`, `*.pkl`, `*.csv`)
- file IDs or links for any cloud-storage location, real names, emails or other
  personal details

Review `git diff --cached` for such content before every commit. Work on a
`claude/…` branch; do not merge to `main`.

## Code rules

- Paths come in as command-line arguments. No hard-coded paths.
- `booklist/workbook.py` reads only the `TABULAR Awards` and
  `AP Works Tested 1971-2017` sheets. Do not add code that reads other sheets.
- Open Library requests use `openlibrary.USER_AGENT` (a generic project
  string), stay rate-limited, and are cached in the `--cache` directory.
- Keep data outside the repo: inputs, cache and outputs live in a scratch
  directory passed as arguments.

## Running

```sh
pip install -r requirements.txt
python -m booklist fetch --workbook SRC.xlsx --cache CACHE/
python -m booklist build --workbook SRC.xlsx --cache CACHE/ --out OUT/ --xlsx master.xlsx
```

`build` is offline unless `--fetch-subjects` is given. Changes to matching or
classification should be checked by rebuilding from an existing cache and
diffing `books.csv` against the previous build.

The `dags/` Airflow scaffold is unused; leave it unchanged unless asked.
