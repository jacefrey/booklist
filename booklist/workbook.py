"""Load the source rows from the input workbook.

Only two sheets are ever read: the tabular awards sheet and the AP Literature
sheet. Any other sheet in the workbook (personal tracking, notes, pivots) is
never opened by this package.
"""

import pandas as pd

AWARDS_SHEET = "TABULAR Awards"
AP_SHEET = "AP Works Tested 1971-2017"
AP_SOURCE = "Works referred to on the AP Literature exams since 1971"
AP_SOURCE_YEAR = 2024

KEY = "Author Title - Concat"  # one source row's "Title by Author" key
OLID = "OLID (/books/ ?)"      # Open Library ID recorded in the source

# Rows where the source has the author in the Title column and vice versa,
# identified by the (wrong) value found in the Title column.
SWAPPED_TITLES = ["Randall Kenan", "Sarah Hall", "Martin Amis"]

# Author misspellings in the source lists, corrected before re-searching.
AUTHOR_FIXES = {
    "William Kent Nrueger": "William Kent Krueger",
    "Elie Weisel": "Elie Wiesel",
    "Lawrence Durell": "Lawrence Durrell",
    "Harriet Arnot": "Harriette Arnow",
    "David Henry Wang": "David Henry Hwang",
}

# (source title) -> (title, author or None) corrections used for re-searching.
SEARCH_FIXES = {
    "The Autobiography Of Alice B. Tokias": ("The Autobiography of Alice B. Toklas", None),
    "Lucy": ("Lucy by the Sea", "Elizabeth Strout"),
    "Martin Amis": ("Inside Story", "Martin Amis"),
    "Translation Of Monkey By Wu Cheng'En": ("Monkey", "Wu Cheng'en"),
    "Atomised/The Elementary Particles": ("Atomised", None),
}


def read_awards(path):
    """The awards sheet, one row per (book, source, year)."""
    return pd.read_excel(path, sheet_name=AWARDS_SHEET).dropna(subset=["Award"]).copy()


def read_ap_additions(path):
    """AP exam works not yet carried into the awards sheet (Points Status UPDATE)."""
    ap = pd.read_excel(path, sheet_name=AP_SHEET, header=4).iloc[:, 1:13].dropna(subset=["Title"])
    apm = ap[ap["Points Status"] == "UPDATE"]
    return pd.DataFrame({
        KEY: apm.Title + " by " + apm.Author,
        "Title": apm.Title,
        "Author": apm.Author,
        "Award": AP_SOURCE,
        "Award Class": apm.Years,
        "Year Awarded": AP_SOURCE_YEAR,
        "Points": apm.Points,
        "Year Published": pd.to_numeric(apm["Year Published"], errors="coerce"),
    })


def load_rows(path):
    """All source rows, with swapped title/author rows fixed and whitespace cleaned."""
    raw = pd.concat([read_awards(path), read_ap_additions(path)], ignore_index=True)
    sw = raw.Title.isin(SWAPPED_TITLES)
    raw.loc[sw, ["Title", "Author"]] = raw.loc[sw, ["Author", "Title"]].values
    raw["Title"] = raw.Title.astype(str).str.replace("\xa0", " ").str.strip()
    raw["Author"] = (raw.Author.astype(str).str.replace("\xa0", " ")
                     .str.replace(r"\s+", " ", regex=True).str.strip())
    return raw
