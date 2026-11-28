from datetime import UTC, date, datetime

import pytest

from sponsorlens.evaluation.baseline import baseline_predict, extract
from sponsorlens.register.ingest import ingest_file
from sponsorlens.search import clear_index_cache


@pytest.mark.parametrize(
    ("advert", "employer", "town"),
    [
        ("Senior Tax Consultant - Deloitte LLP, London. Join our team.", "Deloitte LLP", "London"),
        (
            "Backend Engineer (Go) at Monzo Bank, London or remote UK.",
            "Monzo Bank",
            "London or remote UK",
        ),
        (
            "Goldman Sachs International is hiring a Strats Analyst in London.",
            "Goldman Sachs International",
            None,
        ),
        (
            "Northbridge Recruitment is hiring on behalf of AstraZeneca UK for a Scientist in Cambridge.",
            "AstraZeneca UK",
            None,
        ),
        (
            "Head Chef - wagamama, Manchester Piccadilly.",
            None,
            None,
        ),  # lower-case brand: heuristic misses
    ],
)
def test_extract_employer(advert, employer, town):
    ex = extract(advert)
    assert ex.employer == employer
    if town is not None:
        assert ex.town == town


@pytest.mark.parametrize(
    ("advert", "recruiter", "excludes"),
    [
        ("Our client, a fintech in London, seeks a developer.", True, False),
        ("We are recruiting on behalf of our client, a FTSE 100 insurer.", True, False),
        ("Audit Associate - Deloitte LLP. We are unable to offer visa sponsorship.", False, True),
        ("Sponsorship is not available for this role.", False, True),
        ("This role is not eligible for visa sponsorship.", False, True),
        ("You must have the right to work in the UK.", False, False),
    ],
)
def test_cues(advert, recruiter, excludes):
    ex = extract(advert)
    assert (ex.recruiter, ex.excludes_sponsorship) == (recruiter, excludes)


@pytest.fixture
def loaded(session_factory, sample_csv):
    clear_index_cache()
    with session_factory() as s:
        ingest_file(
            s,
            sample_csv,
            source_url="x",
            register_date=date(2026, 11, 27),
            fetched_at=datetime(2026, 11, 28, tzinfo=UTC),
        )
    yield session_factory
    clear_index_cache()


def test_decisions(loaded):
    with loaded() as s:
        p = baseline_predict(s, "Data Analyst - Tesco Stores Ltd, Welwyn Garden City.")
        assert (p.verdict, p.sponsors) == ("licensed_match", ["Tesco Stores Limited"])

        p = baseline_predict(s, "Our client, a retailer, seeks a buyer.")
        assert p.verdict == "employer_unknown"

        p = baseline_predict(s, "Baker - Bluebell Artisan Bakery Ltd, Leeds.")
        assert p.verdict == "not_found" and p.sponsors == []

        p = baseline_predict(s, "Auditor - Deloitte LLP, London. We cannot sponsor visas.")
        assert p.verdict == "advert_excludes_sponsorship" and p.sponsors == ["Deloitte LLP"]

        p = baseline_predict(
            s, "Head Chef - wagamama, Leeds.", oracle_employer="Tesco Stores", use_oracle=True
        )
        assert p.sponsors == ["Tesco Stores Limited"]
