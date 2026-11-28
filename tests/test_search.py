import csv
import json
from datetime import UTC, date, datetime

import pytest

from sponsorlens.register.ingest import ingest_file
from sponsorlens.register.parse import EXPECTED_HEADERS
from sponsorlens.search import clear_index_cache, search_register

FETCHED = datetime(2026, 11, 28, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_index_cache()
    yield
    clear_index_cache()


@pytest.fixture
def loaded(session_factory, sample_csv):
    with session_factory() as s:
        ingest_file(
            s, sample_csv, source_url="x", register_date=date(2026, 11, 27), fetched_at=FETCHED
        )
    return session_factory


def search(factory, name, **kw):
    with factory() as s:
        return search_register(s, name, **kw)


def top(result):
    return result.candidates[0]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Tesco Stores", "Tesco Stores Limited"),
        ("TESCO STORES LTD", "Tesco Stores Limited"),
        ("Tesco Stores Ltd.", "Tesco Stores Limited"),
        ("F-Secure UK Ltd", "F-Secure (UK) Limited"),
        ("F Secure", "F-Secure (UK) Limited"),
        ("Google UK Limited", "Google (UK) Limited"),
        ("Google", "Google (UK) Limited"),
        ("26 Degrees Global Markets (UK) Limited", "26 DEGREES GLOBAL MARKETS (UK)LIMITED"),
        (
            "Tescon Business and Process Consultancy",
            "Tescon Business & Process Consultancy Limited",
        ),
        ("Bidvest Group", "THE BIDVEST GROUP (UK) PLC"),
        ("Sage Group", "The Sage Group plc"),
        ("Deloitte", "Deloitte LLP"),
        ("Sainsbury's", "J Sainsbury Plc"),
    ],
)
def test_name_variants_find_the_right_sponsor(loaded, query, expected):
    result = search(loaded, query)
    assert top(result).organisation_name == expected
    assert top(result).score >= 85


def test_exact_normalised_match_scores_100(loaded):
    c = top(search(loaded, "Amazon UK Services Limited"))
    assert c.organisation_name == "Amazon UK Services Ltd"
    assert c.score == 100
    assert c.matched_on == "legal_name"
    assert c.routes == [
        "Global Business Mobility: Graduate Trainee",
        "Global Business Mobility: Senior or Specialist Worker",
        "Skilled Worker",
    ]
    assert c.type_ratings == ["Temporary Worker (A rating)", "Worker (A rating)"]


def test_trading_name_match(loaded):
    c = top(search(loaded, "Pho Le Vietnamese Restaurant"))
    assert c.organisation_name == "CASA BAMBOO LTD T/a Pho Le Vietnamese Restaurant"
    assert c.legal_name == "CASA BAMBOO LTD"
    assert c.trading_name == "Pho Le Vietnamese Restaurant"
    assert c.matched_on == "trading_name"
    assert c.score == 100


def test_query_with_trading_as(loaded):
    c = top(search(loaded, "Hilton Pharmacy Limited trading as Hilton Pharmacy and Opticians"))
    assert c.organisation_name == "Hilton Pharmacy Ltd T/A Hilton Pharmacy & Opticians"


def test_typo_still_retrieved(loaded):
    names = [c.organisation_name for c in search(loaded, "Ocado Retial").candidates[:3]]
    assert "Ocado Retail Limited" in names


def test_similar_names_ranked_by_closeness(loaded):
    names = [c.organisation_name for c in search(loaded, "Tesco").candidates]
    assert names[:2] == ["Tesco Stores Limited", "Tesco Personal Finance plc"]
    # a different word ("Tescon") is at best a weak, low-ranked candidate
    if "Tescon Business & Process Consultancy Limited" in names:
        assert names.index("Tescon Business & Process Consultancy Limited") >= 2


def test_one_sponsor_many_locations(loaded):
    no_town = top(search(loaded, "Anglo Beef Processors"))
    assert len(no_town.locations) == 8
    assert no_town.town_match is None

    york = top(search(loaded, "Anglo Beef Processors", town="York"))
    assert york.town_match is True
    assert york.score == 100

    bristol = top(search(loaded, "Anglo Beef Processors", town="Bristol"))
    assert bristol.town_match is False


@pytest.mark.parametrize(
    "town",
    ["Stoke-on-Trent", "STOKE ON TRENT", "Hanley, Stoke on Trent", "Staffordshire"],
)
def test_town_matching_is_forgiving(session_factory, tmp_path, town):
    path = tmp_path / "r.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(EXPECTED_HEADERS)
        w.writerow(
            [
                "Potteries Ltd",
                "Stoke on Trent",
                "Staffordshire",
                "Worker (A rating)",
                "Skilled Worker",
            ]
        )
    with session_factory() as s:
        ingest_file(s, path, source_url="x", register_date=date(2026, 11, 27), fetched_at=FETCHED)

    assert top(search(session_factory, "Potteries", town=town)).town_match is True


def test_same_name_different_towns_town_breaks_tie(session_factory, tmp_path):
    path = tmp_path / "r.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(EXPECTED_HEADERS)
        w.writerow(["Acme Widgets Ltd", "Leeds", "", "Worker (A rating)", "Skilled Worker"])
        w.writerow(["ACME WIDGETS LIMITED", "York", "", "Worker (A rating)", "Skilled Worker"])
    with session_factory() as s:
        ingest_file(s, path, source_url="x", register_date=date(2026, 11, 27), fetched_at=FETCHED)

    no_town = search(session_factory, "Acme Widgets")
    assert [c.score for c in no_town.candidates[:2]] == [100, 100]

    york = search(session_factory, "Acme Widgets Ltd", town="York")
    assert top(york).organisation_name == "ACME WIDGETS LIMITED"
    assert top(york).town_match is True
    assert york.candidates[1].town_match is False


def test_unrelated_name_has_no_strong_candidate(loaded):
    result = search(loaded, "Bluebell Artisan Bakery")
    assert all(c.score < 70 for c in result.candidates)


def _ingest_names(session_factory, tmp_path, names):
    path = tmp_path / "names.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(EXPECTED_HEADERS)
        for n in names:
            w.writerow([n, "London", "", "Worker (A rating)", "Skilled Worker"])
    with session_factory() as s:
        ingest_file(s, path, source_url="x", register_date=date(2026, 11, 27), fetched_at=FETCHED)


@pytest.mark.parametrize(
    ("query", "junk"),
    [
        # short names that merely occur *inside* the query (seen on the real register)
        ("Tesco", "PontStreet9 Limited t/a Co."),
        ("Tesco", "TES Inc Ltd"),
        ("Bluebell Artisan Bakery", "Ery Limited"),
        ("Bluebell Artisan Bakery", "Bel UK Limited"),
        ("Pret A Manger", "A A HOMES AND HOUSING (PREMIER) LIMITED"),
    ],
)
def test_substring_junk_is_not_a_strong_match(session_factory, tmp_path, query, junk):
    """Score scale: >=90 strong, 80-89 plausible, <80 weak."""
    _ingest_names(
        session_factory, tmp_path, [junk, "Tesco Stores Limited", "Pret a Manger (Europe) Limited"]
    )
    scores = {c.organisation_name: c.score for c in search(session_factory, query).candidates}
    assert scores.get(junk, 0) < 80


def test_town_bonus_does_not_promote_weak_names(session_factory, tmp_path):
    _ingest_names(
        session_factory, tmp_path, ["Goldman Sachs International", "Bank Sepah International PLC"]
    )
    result = search(session_factory, "Goldman Sachs International", town="London")
    scores = {c.organisation_name: c for c in result.candidates}
    assert scores["Goldman Sachs International"].score == 100
    weak = scores.get("Bank Sepah International PLC")
    if weak is not None:
        assert weak.town_match is True
        assert weak.score == weak.name_score < 80


def test_extra_words_lower_the_score(session_factory, tmp_path):
    _ingest_names(
        session_factory,
        tmp_path,
        [
            "Tesco Stores Limited",
            "Tesco Personal Finance plc",
            "Tescon Business & Process Consultancy Limited",
        ],
    )
    scores = {c.organisation_name: c.score for c in search(session_factory, "Tesco").candidates}
    assert scores["Tesco Stores Limited"] > scores["Tesco Personal Finance plc"]
    assert scores["Tesco Stores Limited"] >= 85
    assert scores.get("Tescon Business & Process Consultancy Limited", 0) < 80


def test_limit_and_result_shape(loaded):
    result = search(loaded, "Limited", limit=3)
    assert len(result.candidates) <= 3
    assert result.register_date == date(2026, 11, 27)
    assert result.query_normalised == "limited"
    payload = json.loads(result.model_dump_json())
    assert set(payload) >= {
        "query",
        "query_normalised",
        "town",
        "snapshot_id",
        "register_date",
        "candidates",
    }


def test_empty_query(loaded):
    assert search(loaded, "   ").candidates == []


def test_empty_database(session_factory):
    result = search(session_factory, "Tesco")
    assert result.candidates == []
    assert result.snapshot_id is None


def test_index_refreshes_after_new_snapshot(loaded, sample_csv, tmp_path):
    assert (
        search(loaded, "Brand New Widgets").candidates == []
        or top(search(loaded, "Brand New Widgets")).score < 90
    )

    rows = (
        sample_csv.read_text(encoding="utf-8").rstrip("\r\n")
        + "\nBrand New Widgets Ltd,Leeds,,Worker (A rating),Skilled Worker\n"
    )
    day2 = tmp_path / "day2.csv"
    day2.write_text(rows, encoding="utf-8")
    with loaded() as s:
        ingest_file(s, day2, source_url="x", register_date=date(2026, 11, 28), fetched_at=FETCHED)

    c = top(search(loaded, "Brand New Widgets"))
    assert c.organisation_name == "Brand New Widgets Ltd"
    assert c.score == 100
