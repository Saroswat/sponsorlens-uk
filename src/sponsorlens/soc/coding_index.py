"""Parse the ONS SOC 2020 Volume 2 coding index workbook.

Verified on Version 14 (27 August 2026, 32,670 entries): sheet "SOC2020 coding index", header
row 1. Columns we need are checked by name; a missing one aborts the ingest.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook

INDEX_SHEET = "SOC2020 coding index"
INFO_SHEET = "INFO"
REQUIRED_COLUMNS = (
    "UNIQUE ID",
    "D",
    "SOC_2020",
    "SOC_2020_ext",
    "INDEXOCC",
    "ADD",
    "IND",
    "SEE",
    "SOC2020_unit_group_title",
    "INDEXOCC_-_natural_word_order",
)
_SOC = re.compile(r"^\d{4}$")
_VERSION = re.compile(r"^Version\s+(\d+):\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4})", re.IGNORECASE)


class CodingIndexSchemaError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class IndexRow:
    unique_id: str
    soc_code: str
    soc_ext_code: str | None
    title: str
    index_title: str
    add_qualifier: str | None
    ind_qualifier: str | None
    default_flag: str | None
    see_note: str | None
    unit_group_title: str
    search_text: str


@dataclass
class CodingIndexParse:
    entries: list[IndexRow]
    version_label: str | None
    skipped: int


def _s(value: object) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def build_search_text(
    title: str, add_qualifier: str | None, ind_qualifier: str | None, unit_group_title: str
) -> str:
    """Text used for fuzzy matching and embeddings: title, qualifiers, then the unit group."""
    parts = [title]
    if add_qualifier:
        parts.append(f"({add_qualifier})")
    if ind_qualifier:
        parts.append(f"in {ind_qualifier}")
    return f"{' '.join(parts)} - {unit_group_title}"


def parse_coding_index(path: Path) -> CodingIndexParse:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if INDEX_SHEET not in wb.sheetnames:
            raise CodingIndexSchemaError(
                f"Coding index sheet {INDEX_SHEET!r} not found (sheets: {wb.sheetnames})"
            )
        version_label = None
        best = -1
        if INFO_SHEET in wb.sheetnames:
            for row in wb[INFO_SHEET].iter_rows(values_only=True):
                for cell in row:
                    m = _VERSION.match(_s(cell) or "")
                    if m and int(m.group(1)) > best:
                        best = int(m.group(1))
                        version_label = f"Version {m.group(1)}: {m.group(2)}"

        rows = wb[INDEX_SHEET].iter_rows(values_only=True)
        header = [_s(h) for h in next(rows, ())]
        missing = [c for c in REQUIRED_COLUMNS if c not in header]
        if missing:
            raise CodingIndexSchemaError(f"Coding index columns missing: {missing}")
        col = {name: header.index(name) for name in REQUIRED_COLUMNS}

        entries: list[IndexRow] = []
        skipped = 0
        for raw in rows:

            def get(name: str, raw: tuple = raw) -> str | None:
                i = col[name]
                return _s(raw[i]) if i < len(raw) else None

            soc = get("SOC_2020")
            index_title = get("INDEXOCC")
            if not soc or not _SOC.match(soc) or not index_title:
                skipped += 1
                continue
            title = get("INDEXOCC_-_natural_word_order") or index_title
            add_q, ind_q = get("ADD"), get("IND")
            group = get("SOC2020_unit_group_title") or ""
            entries.append(
                IndexRow(
                    unique_id=get("UNIQUE ID") or "",
                    soc_code=soc,
                    soc_ext_code=get("SOC_2020_ext"),
                    title=title,
                    index_title=index_title,
                    add_qualifier=add_q,
                    ind_qualifier=ind_q,
                    default_flag=get("D"),
                    see_note=get("SEE"),
                    unit_group_title=group,
                    search_text=build_search_text(title, add_q, ind_q, group),
                )
            )
        return CodingIndexParse(entries=entries, version_label=version_label, skipped=skipped)
    finally:
        wb.close()
