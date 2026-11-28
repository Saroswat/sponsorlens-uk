"""Parse the register CSV into clean, de-duplicated licence rows.

Header names are checked against the real register (verified 2026-11-28). Any drift
(missing, extra or renamed columns) raises RegisterSchemaError rather than guessing.
"""

import csv
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from sponsorlens.normalise import clean_text, normalise_name, split_trading_name

EXPECTED_HEADERS: tuple[str, ...] = (
    "Organisation Name",
    "Town/City",
    "County",
    "Type & Rating",
    "Route",
)
_FIELD_BY_HEADER = {
    "Organisation Name": "organisation_name",
    "Town/City": "town",
    "County": "county",
    "Type & Rating": "type_rating",
    "Route": "route",
}

_TYPE_RATING = re.compile(r"^(Temporary Worker|Worker)\s*\((.*)\)$", re.IGNORECASE)
_SPACE_BEFORE_PAREN = re.compile(r"\s+\)")


class RegisterSchemaError(ValueError):
    """The downloaded file does not look like the register we know."""


@dataclass(frozen=True, slots=True)
class RegisterRow:
    key: str
    organisation_name: str
    legal_name: str
    trading_name: str | None
    name_norm: str
    trading_name_norm: str | None
    town: str
    county: str | None
    type_rating: str
    worker_type: str | None
    rating: str
    route: str


@dataclass
class ParseResult:
    rows: list[RegisterRow] = field(default_factory=list)
    raw_row_count: int = 0
    duplicate_count: int = 0
    skipped_count: int = 0


def clean_type_rating(value: str) -> str:
    return _SPACE_BEFORE_PAREN.sub(")", clean_text(value))


def parse_type_rating(value: str) -> tuple[str | None, str]:
    """'Worker (A rating)' -> ('Worker', 'A'). Unknown shapes -> (None, cleaned value)."""
    cleaned = clean_type_rating(value)
    match = _TYPE_RATING.match(cleaned)
    if not match:
        return None, cleaned
    worker_type = "Temporary Worker" if match.group(1).lower().startswith("temp") else "Worker"
    rating = re.sub(r"\s+rating$", "", match.group(2).strip(), flags=re.IGNORECASE)
    return worker_type, rating


def licence_key(
    organisation_name: str, town: str, county: str, type_rating: str, route: str
) -> str:
    """Stable identity for a licence row, insensitive to case and whitespace."""
    parts = (
        clean_text(p).casefold() for p in (organisation_name, town, county, type_rating, route)
    )
    return hashlib.sha1("\x1f".join(parts).encode("utf-8")).hexdigest()


def _check_headers(header: list[str]) -> dict[str, int]:
    found = [h.strip() for h in header]
    missing = [h for h in EXPECTED_HEADERS if h not in found]
    unexpected = [h for h in found if h not in _FIELD_BY_HEADER]
    if missing or unexpected or len(found) != len(set(found)):
        raise RegisterSchemaError(
            f"Register CSV header mismatch: missing={missing}, unexpected={unexpected[:10]}. "
            f"Expected exactly {list(EXPECTED_HEADERS)}"
        )
    return {_FIELD_BY_HEADER[h]: i for i, h in enumerate(found)}


def parse_register(path: Path) -> ParseResult:
    result = ParseResult()
    seen: set[str] = set()
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            try:
                header = next(reader)
            except StopIteration:
                raise RegisterSchemaError("Register CSV header mismatch: file is empty") from None
            idx = _check_headers(header)
            width = len(header)

            for raw in reader:
                if not any(cell.strip() for cell in raw):
                    continue
                result.raw_row_count += 1
                if len(raw) < width:
                    result.skipped_count += 1
                    continue
                values = {name: clean_text(raw[i]) for name, i in idx.items()}
                org = values["organisation_name"]
                if not org:
                    result.skipped_count += 1
                    continue
                type_rating = clean_type_rating(values["type_rating"])
                key = licence_key(
                    org, values["town"], values["county"], type_rating, values["route"]
                )
                if key in seen:
                    result.duplicate_count += 1
                    continue
                seen.add(key)

                legal, trading = split_trading_name(org)
                worker_type, rating = parse_type_rating(type_rating)
                result.rows.append(
                    RegisterRow(
                        key=key,
                        organisation_name=org,
                        legal_name=legal,
                        trading_name=trading,
                        name_norm=normalise_name(legal),
                        trading_name_norm=normalise_name(trading) if trading else None,
                        town=values["town"],
                        county=values["county"] or None,
                        type_rating=type_rating,
                        worker_type=worker_type,
                        rating=rating,
                        route=values["route"],
                    )
                )
    except UnicodeDecodeError as exc:
        raise RegisterSchemaError(f"Register CSV is not valid UTF-8: {exc}") from exc
    return result
