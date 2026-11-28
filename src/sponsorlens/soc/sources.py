"""Where the role-eligibility reference data lives (verified 2026-11-28), and safe downloads.

- ONS SOC 2020 Volume 2 coding index: Excel file linked from the ONS methodology page; the
  filename changes per version, so it is discovered from the page. Open Government Licence v3.0.
- Appendix Skilled Occupations / Appendix Skilled Worker: GOV.UK Content API JSON
  (HTML tables in details.body). Open Government Licence v3.0 (Crown copyright).
"""

import hashlib
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import BaseModel

ONS_PAGE_URL = (
    "https://www.ons.gov.uk/methodology/classificationsandstandards/"
    "standardoccupationalclassificationsoc/soc2020/soc2020volume2codingrulesandconventions"
)
APPENDIX_SKILLED_OCCUPATIONS_URL = (
    "https://www.gov.uk/api/content/guidance/immigration-rules/"
    "immigration-rules-appendix-skilled-occupations"
)
APPENDIX_SKILLED_OCCUPATIONS_PAGE = (
    "https://www.gov.uk/guidance/immigration-rules/immigration-rules-appendix-skilled-occupations"
)
APPENDIX_SKILLED_WORKER_URL = (
    "https://www.gov.uk/api/content/guidance/immigration-rules/"
    "immigration-rules-appendix-skilled-worker"
)
APPENDIX_SKILLED_WORKER_PAGE = (
    "https://www.gov.uk/guidance/immigration-rules/immigration-rules-appendix-skilled-worker"
)
ONS_HOST = "www.ons.gov.uk"
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
_EXCEL_NAME = re.compile(r"codingindexexcel(\d{8})(v\d+)?\.xlsx$", re.IGNORECASE)


class SourceDiscoveryError(RuntimeError):
    pass


class SourceFile(BaseModel):
    url: str
    published: str | None


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self.hrefs.extend(v for k, v in attrs if k == "href" and v)


def discover_coding_index(client: httpx.Client) -> SourceFile:
    """Find the current coding index Excel link on the ONS page."""
    resp = client.get(ONS_PAGE_URL)
    resp.raise_for_status()
    parser = _Links()
    parser.feed(resp.text)
    for href in parser.hrefs:
        url = urljoin(ONS_PAGE_URL, href)
        if urlparse(url).hostname != ONS_HOST:
            continue
        match = _EXCEL_NAME.search(url)
        if match:
            d = match.group(1)
            published = f"{d[:4]}-{d[4:6]}-{d[6:]}" + (
                f" {match.group(2)}" if match.group(2) else ""
            )
            return SourceFile(url=url, published=published)
    raise SourceDiscoveryError("No SOC 2020 coding index Excel link found on the ONS page")


def download(
    client: httpx.Client,
    url: str,
    dest_dir: Path,
    name_prefix: str,
    suffix: str,
    allowed_hosts: set[str],
) -> tuple[Path, str]:
    """Stream `url` to dest_dir/<prefix>_<date>_<sha12><suffix>; returns (path, sha256)."""
    if urlparse(url).scheme != "https" or urlparse(url).hostname not in allowed_hosts:
        raise SourceDiscoveryError(f"Refusing to download from {url!r}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    partial = dest_dir / f"{name_prefix}-{datetime.now(UTC):%Y%m%d%H%M%S%f}.partial"
    digest = hashlib.sha256()
    size = 0
    try:
        with client.stream("GET", url, timeout=httpx.Timeout(120.0, connect=10.0)) as resp:
            resp.raise_for_status()
            with open(partial, "wb") as f:
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > MAX_DOWNLOAD_BYTES:
                        raise ValueError("Download too large")
                    digest.update(chunk)
                    f.write(chunk)
        sha = digest.hexdigest()
        final = dest_dir / f"{name_prefix}_{datetime.now(UTC):%Y-%m-%d}_{sha[:12]}{suffix}"
        partial.replace(final)
    finally:
        partial.unlink(missing_ok=True)
    return final, sha
