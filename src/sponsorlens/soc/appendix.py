"""Parse Immigration Rules Appendix Skilled Occupations (and salary thresholds from Appendix
Skilled Worker) from GOV.UK Content API JSON.

Verified 2026-11-28 against the page last changed 2025-11-11 (HC 1333): eleven <h2>-headed
tables. Tables with a "SOC 2020 occupation code" column are stored; Tables 4-5 (pay bands)
are referenced by Table 3 rows as text. Missing Table 1/6 or renamed columns abort the ingest.
"""

import re
from dataclasses import dataclass
from html import unescape
from typing import Any

CODE_TABLES = {"1", "1a", "2", "2aa", "2a", "2b", "3", "3a", "6"}
REQUIRED_TABLES = {"1", "6"}
_HEADING = re.compile(r"^Table\s+(\d+[a-z]*)\s*:", re.IGNORECASE)
_CODE_TITLE = re.compile(r"^(\d{4})\s+(.+)$", re.S)
_ANNUAL = re.compile(r"£\s?(\d[\d,]*)(?:\.\d+)?")
PAY_SCALE_TABLES = {
    "3",
    "3a",
}  # going rates depend on grade/nation: keep the text, no single number
_HOURLY = re.compile(r"£\s?([\d.]+)\s*per hour", re.IGNORECASE)
_THRESHOLD = re.compile(r"£\s?([\d,]+)\s*per year", re.IGNORECASE)


class AppendixSchemaError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    table_id: str
    soc_code: str
    occupation_title: str
    example_titles: str | None
    going_rate: int | None
    going_rate_hourly: float | None
    rate_90: int | None
    rate_80: int | None
    rate_70: int | None
    going_rate_text: str | None
    phd_points: bool | None


@dataclass
class AppendixParse:
    rules: list[Rule]
    public_updated_at: str | None
    tables_found: list[str]


def _cell_text(html: str) -> str:
    html = re.sub(r"<br\s*/?>|</p>|</li>", "\n", html, flags=re.I)
    text = unescape(re.sub(r"<[^>]+>", "", html))
    lines = [" ".join(line.replace("•", " ").split()) for line in text.splitlines()]
    return "\n".join(line.strip(" |") for line in lines if line.strip(" |")).strip()


def _rows(table_html: str) -> list[list[str]]:
    return [
        [_cell_text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
        for tr in re.findall(r"<tr.*?</tr>", table_html, re.S)
    ]


def parse_money(text: str) -> tuple[int | None, float | None]:
    """'£88,100 (£45.18 per hour)' -> (88100, 45.18); 'Not applicable' -> (None, None)."""
    if not text:
        return None, None
    hourly_m = _HOURLY.search(text)
    hourly = float(hourly_m.group(1)) if hourly_m else None
    stripped = _HOURLY.sub("", text)
    annual_m = _ANNUAL.search(stripped)
    annual = int(annual_m.group(1).replace(",", "")) if annual_m else None
    return annual, hourly


def _find(header: list[str], prefix: str) -> int | None:
    for i, h in enumerate(header):
        if " ".join(h.split()).lower().startswith(prefix.lower()):
            return i
    return None


def _sections(body: str) -> list[tuple[str, str]]:
    """[(table_id, table_html)] in document order, using the preceding <h2> heading."""
    out = []
    parts = re.split(r"(<h2[^>]*>.*?</h2>)", body, flags=re.S)
    current = None
    for part in parts:
        if part.startswith("<h2"):
            m = _HEADING.match(_cell_text(part))
            current = m.group(1).lower() if m else None
            continue
        if current:
            for table in re.findall(r"<table.*?</table>", part, re.S):
                out.append((current, table))
    return out


def parse_appendix(content: dict[str, Any]) -> AppendixParse:
    body = (content.get("details") or {}).get("body") or ""
    sections = _sections(body)
    found = [tid for tid, _ in sections]
    missing = REQUIRED_TABLES - set(found)
    if missing:
        raise AppendixSchemaError(
            f"Appendix tables missing: {sorted('Table ' + t for t in missing)}"
        )

    rules: list[Rule] = []
    for table_id, table_html in sections:
        if table_id not in CODE_TABLES:
            continue
        rows = _rows(table_html)
        if not rows:
            raise AppendixSchemaError(f"Table {table_id} is empty")
        header = rows[0]
        code_i = _find(header, "SOC 2020 occupation code")
        examples_i = _find(header, "Examples of related job titles")
        if code_i is None:
            raise AppendixSchemaError(f"Table {table_id}: no 'SOC 2020 occupation code' column")
        rate_i = _find(header, "Going rate")
        if table_id != "6" and rate_i is None:
            raise AppendixSchemaError(f"Table {table_id}: no 'Going rate' column")
        p90, p80, p70 = (_find(header, f"{p}% of going rate") for p in (90, 80, 70))
        phd_i = _find(header, "Eligible for PhD points")

        def cell(row: list[str], i: int | None) -> str:
            return row[i] if i is not None and i < len(row) else ""

        for row in rows[1:]:
            m = _CODE_TITLE.match(cell(row, code_i))
            if not m:
                continue
            rate_text = cell(row, rate_i)
            annual, hourly = (
                (None, None) if table_id in PAY_SCALE_TABLES else parse_money(rate_text)
            )
            phd = cell(row, phd_i).lower()
            examples = cell(row, examples_i)
            rules.append(
                Rule(
                    table_id=table_id,
                    soc_code=m.group(1),
                    occupation_title=" ".join(m.group(2).split()),
                    example_titles="; ".join(examples.splitlines()) or None,
                    going_rate=annual,
                    going_rate_hourly=hourly,
                    rate_90=parse_money(cell(row, p90))[0],
                    rate_80=parse_money(cell(row, p80))[0],
                    rate_70=parse_money(cell(row, p70))[0],
                    going_rate_text=None if annual is not None or not rate_text else rate_text,
                    phd_points=True
                    if phd.startswith("yes")
                    else False
                    if phd.startswith("no")
                    else None,
                )
            )
    if not any(r.table_id == "1" for r in rules):
        raise AppendixSchemaError("Table 1 has no parsable rows")
    return AppendixParse(
        rules=rules, public_updated_at=content.get("public_updated_at"), tables_found=found
    )


def parse_thresholds(content: dict[str, Any]) -> dict[str, int]:
    """General salary thresholds by Skilled Worker points option ('A' -> 41700, ...)."""
    body = (content.get("details") or {}).get("body") or ""
    thresholds: dict[str, int] = {}
    for table in re.findall(r"<table.*?</table>", body, re.S):
        for row in _rows(table):
            if len(row) >= 2 and re.fullmatch(r"[A-K]", row[0].strip()):
                m = _THRESHOLD.search(row[1])
                if m:
                    thresholds.setdefault(row[0].strip(), int(m.group(1).replace(",", "")))
    if "A" not in thresholds:
        raise AppendixSchemaError(
            "Appendix Skilled Worker: general salary threshold (option A) not found"
        )
    return thresholds
