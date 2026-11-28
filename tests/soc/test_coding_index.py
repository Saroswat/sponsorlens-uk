from datetime import UTC, datetime

import httpx
import pytest
import respx
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select

from sponsorlens.models import ReferenceSnapshot, SocIndexEntry
from sponsorlens.soc.coding_index import (
    CodingIndexSchemaError,
    build_search_text,
    parse_coding_index,
)
from sponsorlens.soc.ingest import ingest_coding_index
from sponsorlens.soc.sources import ONS_PAGE_URL, SourceDiscoveryError, discover_coding_index

NOW = datetime(2026, 11, 28, tzinfo=UTC)

ONS_HTML = """<html><body>
<a href="/file?uri=/methodology/classificationsandstandards/standardoccupationalclassificationsoc/soc2020/soc2020volume2codingrulesandconventions/soc2020volume2thecodingindexzip20260827v4.zip">zip</a>
<a href="/file?uri=/methodology/classificationsandstandards/standardoccupationalclassificationsoc/soc2020/soc2020volume2codingrulesandconventions/soc2020volume2thecodingindexexcel20260827v4.xlsx">xlsx</a>
<a href="https://evil.example.com/soc2020volume2thecodingindexexcel.xlsx">bad</a>
</body></html>"""


@pytest.fixture
def index_xlsx(fixtures_dir):
    return fixtures_dir / "soc_coding_index_sample.xlsx"


@respx.mock
def test_discover_coding_index_from_ons_page():
    respx.get(ONS_PAGE_URL).respond(html=ONS_HTML)
    with httpx.Client() as client:
        found = discover_coding_index(client)
    assert found.url.startswith("https://www.ons.gov.uk/file?uri=")
    assert found.url.endswith("soc2020volume2thecodingindexexcel20260827v4.xlsx")
    assert found.published == "2026-08-27 v4"


@respx.mock
def test_discover_fails_loudly_without_link():
    respx.get(ONS_PAGE_URL).respond(html="<a href='https://evil.example.com/codingindexexcel.xlsx'>x</a>")
    with httpx.Client() as client, pytest.raises(SourceDiscoveryError):
        discover_coding_index(client)


def test_parse_real_sample(index_xlsx):
    parsed = parse_coding_index(index_xlsx)
    assert parsed.version_label == "Version 14: 27 August 2026"
    assert len(parsed.entries) == 104

    pm = [e for e in parsed.entries if e.index_title == "Manager, project"]
    by_qualifier = {(e.add_qualifier, e.ind_qualifier): e.soc_code for e in pm}
    assert by_qualifier[("computing/IT", None)] == "2131"
    assert by_qualifier[(None, "building construction")] == "2455"
    assert by_qualifier[(None, "financial services")] == "2440"

    dev = next(e for e in parsed.entries if e.index_title == "Developer, software")
    assert dev.title == "Software developer"
    assert dev.default_flag == "O"
    assert dev.unit_group_title.startswith("Programmers and software development")


def test_search_text_includes_qualifiers_and_group():
    text = build_search_text(
        title="Project manager",
        add_qualifier="computing/IT",
        ind_qualifier=None,
        unit_group_title="IT business analysts, architects and systems designers",
    )
    assert "Project manager" in text and "computing/IT" in text
    assert "IT business analysts" in text
    text2 = build_search_text("Project manager", None, "building construction", "Construction project managers")
    assert "building construction" in text2


def test_missing_required_column_fails_loudly(index_xlsx, tmp_path):
    wb = load_workbook(index_xlsx)
    ws = wb["SOC2020 coding index"]
    for cell in ws[1]:
        if cell.value == "SOC_2020":
            cell.value = "SOC2020_CODE"
    bad = tmp_path / "bad.xlsx"
    wb.save(bad)
    with pytest.raises(CodingIndexSchemaError, match="SOC_2020"):
        parse_coding_index(bad)


def test_missing_sheet_fails_loudly(tmp_path):
    wb = Workbook()
    wb.active.title = "Something else"
    path = tmp_path / "x.xlsx"
    wb.save(path)
    with pytest.raises(CodingIndexSchemaError, match="sheet"):
        parse_coding_index(path)


def test_ingest_creates_dated_snapshot_and_skips_unchanged(session_factory, index_xlsx):
    with session_factory() as s:
        first = ingest_coding_index(s, index_xlsx, source_url="https://www.ons.gov.uk/file?uri=x.xlsx", retrieved_at=NOW)
    with session_factory() as s:
        again = ingest_coding_index(s, index_xlsx, source_url="https://www.ons.gov.uk/file?uri=x.xlsx", retrieved_at=NOW)

    assert first.status == "ingested" and first.row_count == 104
    assert again.status == "unchanged" and again.snapshot_id == first.snapshot_id
    with session_factory() as s:
        snap = s.get(ReferenceSnapshot, first.snapshot_id)
        assert snap.dataset == "soc_coding_index"
        assert snap.published == "Version 14: 27 August 2026"
        assert snap.retrieved_at.date() == NOW.date()
        assert s.scalar(select(func.count()).select_from(SocIndexEntry)) == 104
