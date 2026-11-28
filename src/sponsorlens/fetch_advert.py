"""Fetch a user-supplied job advert URL (the `fetch_advert` agent tool).

Polite and defensive, because the URL comes from the public:
- http/https on default ports only; every hop (including redirects) must resolve to a public
  IP address (no localhost, private ranges, link-local/cloud metadata) - SSRF protection;
- robots.txt is obeyed (4xx = allowed, 5xx/unreachable = disallowed, per RFC 9309);
- short timeouts, a size cap, HTML/text only;
- if the site blocks us, we say so and ask the user to paste the advert text instead.
Structured JobPosting data (schema.org JSON-LD), which most job boards embed, is extracted.
"""

import ipaddress
import json
import socket
from collections.abc import Callable
from html import unescape
from html.parser import HTMLParser
from typing import Any, Literal
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from pydantic import BaseModel

from sponsorlens.http import USER_AGENT

ROBOTS_AGENT = "SponsorLensUK"
MAX_BYTES = 2 * 1024 * 1024
MAX_TEXT_CHARS = 15_000
MAX_REDIRECTS = 4
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
BLOCKED_STATUSES = {401, 403, 429, 451, 503}
PASTE_HINT = "Please copy the advert text from the page and paste it instead."

Resolver = Callable[[str], list[str]]


class JobPosting(BaseModel):
    title: str | None = None
    hiring_organization: str | None = None
    location: str | None = None
    salary: str | None = None
    employment_type: str | None = None
    date_posted: str | None = None
    description: str | None = None


class FetchResult(BaseModel):
    status: Literal["ok", "blocked", "disallowed_by_robots", "error"]
    url: str
    final_url: str | None = None
    title: str | None = None
    text: str | None = None
    truncated: bool = False
    job_posting: JobPosting | None = None
    message: str | None = None


class UnsafeUrl(ValueError):
    pass


def _system_resolve(host: str) -> list[str]:
    return list({info[4][0] for info in socket.getaddrinfo(host, None)})


def check_url(url: str, resolve: Resolver) -> str:
    """Return the hostname if the URL is safe to fetch, else raise UnsafeUrl."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UnsafeUrl("Only http(s) URLs can be fetched")
    try:
        port = parts.port
    except ValueError as exc:
        raise UnsafeUrl("Invalid port") from exc
    if port is not None and port != {"http": 80, "https": 443}[parts.scheme]:
        raise UnsafeUrl("Only default ports are allowed")
    host = parts.hostname
    if host.lower() in ("localhost",) or host.lower().endswith(
        (".localhost", ".local", ".internal")
    ):
        raise UnsafeUrl("Local addresses are not allowed")
    try:
        addresses = [host] if _is_ip(host) else resolve(host)
    except OSError as exc:
        raise UnsafeUrl(f"Could not resolve {host}") from exc
    if not addresses:
        raise UnsafeUrl(f"Could not resolve {host}")
    for addr in addresses:
        ip = ipaddress.ip_address(addr.split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise UnsafeUrl("Private, loopback or reserved addresses are not allowed")
    return host


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _robots_allows(client: httpx.Client, url: str) -> bool:
    parts = urlparse(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        resp = client.get(robots_url, timeout=httpx.Timeout(5.0), follow_redirects=False)
    except httpx.HTTPError:
        return False  # unreachable: be conservative
    if resp.status_code >= 500:
        return False
    if resp.status_code != 200:
        return True  # 3xx/4xx: no usable robots.txt -> allowed
    parser = RobotFileParser()
    parser.parse(resp.text.splitlines())
    return parser.can_fetch(ROBOTS_AGENT, url)


class _TextExtractor(HTMLParser):
    _SKIP = {"script", "style", "noscript", "template", "svg", "head"}
    _BLOCK = {
        "p",
        "div",
        "br",
        "li",
        "ul",
        "ol",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "section",
        "article",
        "header",
        "footer",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title: str | None = None
        self.ld_json: list[str] = []
        self._skip_depth = 0
        self._in_title = False
        self._in_ld = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and dict(attrs).get("type", "").lower() == "application/ld+json":
            self._in_ld = True
            self.ld_json.append("")
        if tag == "title":
            self._in_title = True
        if tag in self._SKIP:
            self._skip_depth += 1
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_ld = False
        if tag == "title":
            self._in_title = False
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_ld:
            self.ld_json[-1] += data
        elif self._in_title:
            self.title = (self.title or "") + data
        elif not self._skip_depth:
            self.parts.append(data)


def _clean_lines(text: str) -> str:
    lines = [" ".join(line.split()) for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _html_to_text(fragment: str) -> str:
    ex = _TextExtractor()
    ex.feed(f"<div>{fragment}</div>")
    return _clean_lines("".join(ex.parts))


def _find_job_posting(node: Any) -> dict | None:
    if isinstance(node, list):
        for item in node:
            found = _find_job_posting(item)
            if found:
                return found
    elif isinstance(node, dict):
        types = node.get("@type")
        types = types if isinstance(types, list) else [types]
        if "JobPosting" in types:
            return node
        if "@graph" in node:
            return _find_job_posting(node["@graph"])
    return None


def _name(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        return _name(value.get("name"))
    if isinstance(value, list) and value:
        return _name(value[0])
    return None


def _location(value: Any) -> str | None:
    places = value if isinstance(value, list) else [value]
    names = []
    for place in places:
        if not isinstance(place, dict):
            continue
        addr = place.get("address")
        if isinstance(addr, dict):
            names.append(addr.get("addressLocality") or addr.get("addressRegion") or "")
        elif isinstance(addr, str):
            names.append(addr)
    names = [n.strip() for n in names if n and n.strip()]
    return "; ".join(dict.fromkeys(names)) or None


def parse_job_posting(ld_blocks: list[str]) -> JobPosting | None:
    for block in ld_blocks:
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        jp = _find_job_posting(data)
        if not jp:
            continue
        salary = jp.get("baseSalary")
        description = jp.get("description")
        return JobPosting(
            title=_name(jp.get("title")),
            hiring_organization=_name(jp.get("hiringOrganization")),
            location=_location(jp.get("jobLocation")),
            salary=json.dumps(salary, separators=(",", ":"))[:300] if salary else None,
            employment_type=_name(jp.get("employmentType")),
            date_posted=_name(jp.get("datePosted")),
            description=_html_to_text(unescape(description))[:5000]
            if isinstance(description, str)
            else None,
        )
    return None


def fetch_advert(
    url: str,
    *,
    client: httpx.Client | None = None,
    resolve: Resolver = _system_resolve,
) -> FetchResult:
    """Fetch and extract an advert page. Never raises for network/site problems."""
    own_client = client is None
    http = client or httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
    current = url.strip()
    try:
        for _hop in range(MAX_REDIRECTS + 1):
            try:
                check_url(current, resolve)
            except UnsafeUrl as exc:
                return FetchResult(status="error", url=url, message=f"{exc}. {PASTE_HINT}")
            if not _robots_allows(http, current):
                return FetchResult(
                    status="disallowed_by_robots",
                    url=url,
                    final_url=current,
                    message=f"This site's robots.txt does not allow automated access. {PASTE_HINT}",
                )
            try:
                with http.stream("GET", current, timeout=TIMEOUT, follow_redirects=False) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get(
                        "location"
                    ):
                        current = urljoin(current, resp.headers["location"])
                        continue
                    if resp.status_code in BLOCKED_STATUSES:
                        return FetchResult(
                            status="blocked",
                            url=url,
                            final_url=current,
                            message=(
                                f"The site refused the request (HTTP {resp.status_code}). "
                                f"{PASTE_HINT}"
                            ),
                        )
                    if resp.status_code != 200:
                        return FetchResult(
                            status="error",
                            url=url,
                            final_url=current,
                            message=f"The page returned HTTP {resp.status_code}. {PASTE_HINT}",
                        )
                    ctype = resp.headers.get("content-type", "text/html").lower()
                    if "html" not in ctype and "text/plain" not in ctype:
                        return FetchResult(
                            status="error",
                            url=url,
                            final_url=current,
                            message=(
                                f"The link is not a web page ({ctype.split(';')[0]}). {PASTE_HINT}"
                            ),
                        )
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            break
                    encoding = resp.charset_encoding or "utf-8"
            except httpx.HTTPError as exc:
                return FetchResult(
                    status="error",
                    url=url,
                    final_url=current,
                    message=f"Could not load the page ({type(exc).__name__}). {PASTE_HINT}",
                )

            html = bytes(body).decode(encoding, errors="replace")
            if "html" in ctype:
                ex = _TextExtractor()
                ex.feed(html)
                text = _clean_lines("".join(ex.parts))
                title = " ".join((ex.title or "").split()) or None
                job_posting = parse_job_posting(ex.ld_json)
            else:
                text, title, job_posting = _clean_lines(html), None, None
            truncated = len(text) > MAX_TEXT_CHARS or len(body) > MAX_BYTES
            return FetchResult(
                status="ok",
                url=url,
                final_url=current,
                title=title,
                text=text[:MAX_TEXT_CHARS],
                truncated=truncated,
                job_posting=job_posting,
            )
        return FetchResult(status="error", url=url, message=f"Too many redirects. {PASTE_HINT}")
    finally:
        if own_client:
            http.close()
