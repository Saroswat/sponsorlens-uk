"""Find the current register CSV URL. GOV.UK changes it with every daily update.

1. GOV.UK Content API: `details.attachments[]` entries with `content_type: text/csv`.
2. Fallback: parse the publication page HTML for an absolute asset-host `.csv` link.
"""

import logging
import re
from datetime import date, datetime
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import BaseModel

log = logging.getLogger(__name__)

PUBLICATION_PATH = "/government/publications/register-of-licensed-sponsors-workers"
CONTENT_API_URL = f"https://www.gov.uk/api/content{PUBLICATION_PATH}"
PUBLICATION_URL = f"https://www.gov.uk{PUBLICATION_PATH}"
ALLOWED_CSV_HOSTS = frozenset({"assets.publishing.service.gov.uk"})

_DATE_IN_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})")


class RegisterDiscoveryError(RuntimeError):
    """Neither the Content API nor the publication page yielded a CSV link."""


class RegisterFile(BaseModel):
    url: str
    register_date: date | None
    source: Literal["content_api", "html"]
    title: str | None = None


def is_allowed_csv_url(url: str) -> bool:
    parts = urlparse(url)
    return (
        parts.scheme == "https"
        and parts.hostname in ALLOWED_CSV_HOSTS
        and parts.path.lower().endswith(".csv")
    )


def _date_from_url(url: str) -> date | None:
    match = _DATE_IN_NAME.search(urlparse(url).path.rsplit("/", 1)[-1])
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def _from_content_api(client: httpx.Client) -> RegisterFile | None:
    try:
        resp = client.get(CONTENT_API_URL)
        resp.raise_for_status()
        data = resp.json()
        attachments = data["details"]["attachments"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.warning("Content API lookup failed: %s", exc)
        return None

    candidates = [
        a
        for a in attachments
        if isinstance(a, dict)
        and (
            "csv" in str(a.get("content_type", "")).lower()
            or str(a.get("url", "")).lower().endswith(".csv")
        )
    ]
    # Prefer the worker register if more than one CSV is ever attached.
    candidates.sort(key=lambda a: "worker" not in str(a.get("title", "")).lower())
    for att in candidates:
        url = str(att.get("url", ""))
        if not is_allowed_csv_url(url):
            log.warning("Ignoring CSV attachment on unexpected host: %s", url)
            continue
        register_date = _date_from_url(url)
        if register_date is None:
            try:
                register_date = datetime.fromisoformat(data["public_updated_at"]).date()
            except KeyError, TypeError, ValueError:
                register_date = None
        return RegisterFile(
            url=url, register_date=register_date, source="content_api", title=att.get("title")
        )
    log.warning("Content API returned no usable CSV attachment")
    return None


class _LinkCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            for name, value in attrs:
                if name == "href" and value:
                    self.hrefs.append(value)


def _from_publication_page(client: httpx.Client) -> RegisterFile | None:
    try:
        resp = client.get(PUBLICATION_URL)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("Publication page fetch failed: %s", exc)
        return None

    parser = _LinkCollector()
    parser.feed(resp.text)
    for href in parser.hrefs:
        url = urljoin(PUBLICATION_URL, href)
        if is_allowed_csv_url(url):
            return RegisterFile(url=url, register_date=_date_from_url(url), source="html")
    log.warning("Publication page has no CSV link on an allowed host")
    return None


def discover_register(client: httpx.Client) -> RegisterFile:
    """Return the current register CSV location, or raise RegisterDiscoveryError."""
    found = _from_content_api(client) or _from_publication_page(client)
    if found is None:
        raise RegisterDiscoveryError(
            "Could not find the register CSV via the GOV.UK Content API or the publication page"
        )
    return found
