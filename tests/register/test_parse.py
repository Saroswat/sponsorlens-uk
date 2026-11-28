import csv
from pathlib import Path

import pytest

from sponsorlens.register.parse import (
    EXPECTED_HEADERS,
    RegisterSchemaError,
    parse_register,
    parse_type_rating,
)


def write_csv(path: Path, header: list[str], rows: list[list[str]], bom: bool = False) -> Path:
    with open(path, "w", newline="", encoding="utf-8-sig" if bom else "utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


def test_expected_headers_match_real_register():
    assert EXPECTED_HEADERS == (
        "Organisation Name",
        "Town/City",
        "County",
        "Type & Rating",
        "Route",
    )


def test_parses_sample(sample_csv):
    result = parse_register(sample_csv)

    assert result.raw_row_count == 48
    # Avon has 6 rows but only 2 distinct licences; Tesco Stores 4 rows -> 2
    assert result.duplicate_count == 6
    assert len(result.rows) == 42

    asian = next(r for r in result.rows if r.legal_name == "Asian African Foods Ltd")
    assert asian.organisation_name == "Asian African Foods Ltd"  # whitespace trimmed
    assert asian.town == "London"
    assert asian.county is None
    assert asian.name_norm == "asian african foods"


def test_trading_names_are_split(sample_csv):
    rows = parse_register(sample_csv).rows
    casa = next(r for r in rows if r.organisation_name.startswith("CASA BAMBOO"))
    assert casa.legal_name == "CASA BAMBOO LTD"
    assert casa.trading_name == "Pho Le Vietnamese Restaurant"
    assert casa.name_norm == "casa bamboo"
    assert casa.trading_name_norm == "pho le vietnamese restaurant"


def test_route_and_rating_are_cleaned(sample_csv):
    rows = parse_register(sample_csv).rows
    rainbow = next(r for r in rows if r.organisation_name.startswith("RAINBOW"))
    assert rainbow.type_rating == "Worker (UK Expansion Worker: Provisional)"
    assert rainbow.worker_type == "Worker"
    assert rainbow.rating == "UK Expansion Worker: Provisional"


def test_bom_and_header_whitespace_tolerated(tmp_path):
    header = [" Organisation Name", "Town/City ", "County", "Type & Rating", "Route"]
    path = write_csv(
        tmp_path / "r.csv",
        header,
        [["Acme Ltd", "Leeds", "", "Worker (A rating)", "Skilled Worker"]],
        bom=True,
    )
    assert len(parse_register(path).rows) == 1


def test_header_order_does_not_matter(tmp_path):
    header = ["Route", "Organisation Name", "County", "Town/City", "Type & Rating"]
    path = write_csv(
        tmp_path / "r.csv",
        header,
        [["Skilled Worker", "Acme Ltd", "", "Leeds", "Worker (A rating)"]],
    )
    row = parse_register(path).rows[0]
    assert (row.organisation_name, row.town, row.route) == ("Acme Ltd", "Leeds", "Skilled Worker")


@pytest.mark.parametrize(
    "header",
    [
        ["Organisation Name", "Town/City", "County", "Type & Rating"],  # missing
        ["Organisation Name", "Town/City", "County", "Type & Rating", "Route", "Sector"],  # extra
        ["Organisation", "Town/City", "County", "Type & Rating", "Route"],  # renamed
    ],
)
def test_header_drift_fails_loudly(tmp_path, header):
    path = write_csv(tmp_path / "r.csv", header, [])
    with pytest.raises(RegisterSchemaError) as exc:
        parse_register(path)
    assert "header" in str(exc.value).lower()


def test_html_instead_of_csv_fails_loudly(tmp_path):
    path = tmp_path / "r.csv"
    path.write_text(
        "<!DOCTYPE html><html><body>Service unavailable</body></html>", encoding="utf-8"
    )
    with pytest.raises(RegisterSchemaError):
        parse_register(path)


def test_blank_name_rows_are_skipped(tmp_path):
    rows = [
        ["Acme Ltd", "Leeds", "", "Worker (A rating)", "Skilled Worker"],
        ["  ", "Leeds", "", "Worker (A rating)", "Skilled Worker"],
    ]
    result = parse_register(write_csv(tmp_path / "r.csv", list(EXPECTED_HEADERS), rows))
    assert len(result.rows) == 1
    assert result.skipped_count == 1


def test_licence_key_ignores_case_and_whitespace(tmp_path):
    rows = [
        ["Acme Ltd", "Leeds", "", "Worker (A rating)", "Skilled Worker"],
        [" ACME  LTD ", "LEEDS", "", "Worker (A rating)", "Skilled Worker "],
    ]
    result = parse_register(write_csv(tmp_path / "r.csv", list(EXPECTED_HEADERS), rows))
    assert len(result.rows) == 1


@pytest.mark.parametrize(
    ("raw", "worker_type", "rating"),
    [
        ("Worker (A rating)", "Worker", "A"),
        ("Temporary Worker (B rating)", "Temporary Worker", "B"),
        ("Worker (A (Premium))", "Worker", "A (Premium)"),
        ("Temporary Worker (A (SME+))", "Temporary Worker", "A (SME+)"),
        (
            "Worker (UK Expansion Worker: Provisional )",
            "Worker",
            "UK Expansion Worker: Provisional",
        ),
        ("Something new", None, "Something new"),
    ],
)
def test_parse_type_rating(raw, worker_type, rating):
    assert parse_type_rating(raw) == (worker_type, rating)
