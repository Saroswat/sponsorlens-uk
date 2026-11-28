import json
from datetime import date

import httpx
import pytest
import respx

from sponsorlens.register.discovery import (
    CONTENT_API_URL,
    PUBLICATION_URL,
    RegisterDiscoveryError,
    discover_register,
)

CSV_URL = (
    "https://assets.publishing.service.gov.uk/media/6b095b82c29db7468056c17e/"
    "SP_-_Worker_and_Temporary_Worker_Web_Register_-_2026-11-27.csv"
)


@pytest.fixture
def content_api_json(fixtures_dir):
    return json.loads((fixtures_dir / "content_api.json").read_text(encoding="utf-8"))


@pytest.fixture
def publication_html(fixtures_dir):
    return (fixtures_dir / "publication_page.html").read_text(encoding="utf-8")


@respx.mock
def test_uses_content_api_attachment(content_api_json):
    respx.get(CONTENT_API_URL).respond(json=content_api_json)
    page = respx.get(PUBLICATION_URL)

    with httpx.Client() as client:
        found = discover_register(client)

    assert found.url == CSV_URL
    assert found.source == "content_api"
    assert found.register_date == date(2026, 11, 27)
    assert not page.called


@respx.mock
def test_falls_back_to_html_when_api_fails(publication_html):
    respx.get(CONTENT_API_URL).respond(status_code=503)
    respx.get(PUBLICATION_URL).respond(html=publication_html)

    with httpx.Client() as client:
        found = discover_register(client)

    assert found.url == CSV_URL  # absolute asset link, not the relative /csv-preview/ link
    assert found.source == "html"
    assert found.register_date == date(2026, 11, 27)


@respx.mock
def test_falls_back_when_api_has_no_csv(content_api_json, publication_html):
    content_api_json["details"]["attachments"] = [
        {"content_type": "application/pdf", "url": "https://assets.publishing.service.gov.uk/x.pdf"}
    ]
    respx.get(CONTENT_API_URL).respond(json=content_api_json)
    respx.get(PUBLICATION_URL).respond(html=publication_html)

    with httpx.Client() as client:
        assert discover_register(client).source == "html"


@respx.mock
def test_falls_back_when_api_returns_garbage(publication_html):
    respx.get(CONTENT_API_URL).respond(text="not json")
    respx.get(PUBLICATION_URL).respond(html=publication_html)

    with httpx.Client() as client:
        assert discover_register(client).source == "html"


@respx.mock
def test_rejects_csv_on_untrusted_host(content_api_json, publication_html):
    content_api_json["details"]["attachments"][0]["url"] = "https://evil.example.com/register.csv"
    respx.get(CONTENT_API_URL).respond(json=content_api_json)
    respx.get(PUBLICATION_URL).respond(html=publication_html)

    with httpx.Client() as client:
        found = discover_register(client)

    assert found.url == CSV_URL
    assert found.source == "html"


@respx.mock
def test_raises_when_nothing_found():
    respx.get(CONTENT_API_URL).respond(status_code=500)
    respx.get(PUBLICATION_URL).respond(html="<html><a href='/csv-preview/x.csv'>x</a></html>")

    with httpx.Client() as client, pytest.raises(RegisterDiscoveryError):
        discover_register(client)


@respx.mock
def test_date_falls_back_to_public_updated_at(content_api_json):
    att = content_api_json["details"]["attachments"][0]
    att["url"] = "https://assets.publishing.service.gov.uk/media/abc/register.csv"
    att["filename"] = "register.csv"
    respx.get(CONTENT_API_URL).respond(json=content_api_json)

    with httpx.Client() as client:
        found = discover_register(client)

    assert found.register_date == date(2026, 11, 27)
