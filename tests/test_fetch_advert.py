import json

import httpx
import pytest
import respx

from sponsorlens.fetch_advert import MAX_TEXT_CHARS, fetch_advert

PUBLIC_IP = "93.184.216.34"


def resolver(mapping=None):
    mapping = mapping or {}
    return lambda host: mapping.get(host, [PUBLIC_IP])


JOB_HTML = """<!doctype html><html><head><title>Data Analyst - Acme</title>
<script type="application/ld+json">{json}</script>
<style>.x{{color:red}}</style><script>var tracking = 1;</script></head>
<body><nav>Menu</nav><h1>Data Analyst</h1><p>Acme Widgets Ltd is hiring in Leeds.</p>
<p>Visa sponsorship is not available for this role.</p></body></html>"""

JOB_LD = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data Analyst",
    "hiringOrganization": {"@type": "Organization", "name": "Acme Widgets Ltd"},
    "jobLocation": {
        "@type": "Place",
        "address": {"addressLocality": "Leeds", "postalCode": "LS1 1AA"},
    },
    "baseSalary": {
        "@type": "MonetaryAmount",
        "currency": "GBP",
        "value": {"minValue": 40000, "maxValue": 45000, "unitText": "YEAR"},
    },
    "description": "<p>Build dashboards.</p>",
}


def fetch(url, **kw):
    with httpx.Client() as client:
        return fetch_advert(url, client=client, resolve=kw.pop("resolve", resolver()), **kw)


@respx.mock
def test_fetches_text_and_job_posting():
    respx.get("https://jobs.example.com/robots.txt").respond(text="User-agent: *\nAllow: /\n")
    respx.get("https://jobs.example.com/job/1").respond(
        html=JOB_HTML.format(json=json.dumps(JOB_LD))
    )

    r = fetch("https://jobs.example.com/job/1")

    assert r.status == "ok"
    assert r.title == "Data Analyst - Acme"
    assert "Acme Widgets Ltd is hiring in Leeds." in r.text
    assert "sponsorship is not available" in r.text
    assert "tracking" not in r.text and "color:red" not in r.text
    assert r.job_posting.hiring_organization == "Acme Widgets Ltd"
    assert r.job_posting.title == "Data Analyst"
    assert r.job_posting.location == "Leeds"
    assert "40000" in r.job_posting.salary
    assert r.job_posting.description == "Build dashboards."


@respx.mock
def test_robots_disallow_is_respected():
    respx.get("https://jobs.example.com/robots.txt").respond(
        text="User-agent: *\nDisallow: /job/\n"
    )
    page = respx.get("https://jobs.example.com/job/1")

    r = fetch("https://jobs.example.com/job/1")

    assert r.status == "disallowed_by_robots"
    assert "paste" in r.message.lower()
    assert not page.called


@respx.mock
def test_missing_robots_means_allowed():
    respx.get("https://jobs.example.com/robots.txt").respond(status_code=404)
    respx.get("https://jobs.example.com/job/1").respond(html="<p>Hello</p>")
    assert fetch("https://jobs.example.com/job/1").status == "ok"


@respx.mock
def test_robots_server_error_means_disallowed():
    respx.get("https://jobs.example.com/robots.txt").respond(status_code=503)
    page = respx.get("https://jobs.example.com/job/1")
    assert fetch("https://jobs.example.com/job/1").status == "disallowed_by_robots"
    assert not page.called


@pytest.mark.parametrize("code", [401, 403, 429, 503])
@respx.mock
def test_blocked_responses_ask_for_pasted_text(code):
    respx.get("https://jobs.example.com/robots.txt").respond(status_code=404)
    respx.get("https://jobs.example.com/job/1").respond(status_code=code)
    r = fetch("https://jobs.example.com/job/1")
    assert r.status == "blocked"
    assert "paste" in r.message.lower()


@respx.mock
def test_timeout_is_reported():
    respx.get("https://jobs.example.com/robots.txt").respond(status_code=404)
    respx.get("https://jobs.example.com/job/1").mock(side_effect=httpx.ConnectTimeout("slow"))
    r = fetch("https://jobs.example.com/job/1")
    assert r.status == "error"
    assert "paste" in r.message.lower()


@pytest.mark.parametrize(
    "url",
    [
        "ftp://jobs.example.com/x",
        "file:///etc/passwd",
        "http://localhost/admin",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://10.0.0.5/",
        "http://169.254.169.254/latest/meta-data/",
        "https://jobs.example.com:8443/x",
        "not a url",
    ],
)
def test_unsafe_urls_rejected_without_request(url):
    with respx.mock(assert_all_called=False) as mock:
        r = fetch(url)
        assert not mock.calls
    assert r.status == "error"


def test_hostname_resolving_to_private_ip_rejected():
    with respx.mock(assert_all_called=False) as mock:
        r = fetch(
            "https://intranet.example.com/x",
            resolve=resolver({"intranet.example.com": ["192.168.1.10"]}),
        )
        assert not mock.calls
    assert r.status == "error"


@respx.mock
def test_redirect_to_private_address_is_blocked():
    respx.get("https://jobs.example.com/robots.txt").respond(status_code=404)
    respx.get("https://jobs.example.com/job/1").respond(
        status_code=302, headers={"location": "http://10.1.2.3/secret"}
    )
    secret = respx.get("http://10.1.2.3/secret")
    r = fetch("https://jobs.example.com/job/1")
    assert r.status == "error"
    assert not secret.called


@respx.mock
def test_redirect_followed_and_robots_checked_on_new_host():
    respx.get("https://short.example/robots.txt").respond(status_code=404)
    respx.get("https://short.example/j").respond(
        status_code=301, headers={"location": "https://jobs.example.com/job/9"}
    )
    respx.get("https://jobs.example.com/robots.txt").respond(text="User-agent: *\nDisallow: /\n")
    final = respx.get("https://jobs.example.com/job/9")
    r = fetch("https://short.example/j")
    assert r.status == "disallowed_by_robots"
    assert not final.called


@respx.mock
def test_long_pages_are_truncated_and_flagged():
    respx.get("https://jobs.example.com/robots.txt").respond(status_code=404)
    respx.get("https://jobs.example.com/job/1").respond(html="<p>" + "word " * 20000 + "</p>")
    r = fetch("https://jobs.example.com/job/1")
    assert r.status == "ok"
    assert r.truncated
    assert len(r.text) <= MAX_TEXT_CHARS


@respx.mock
def test_non_html_rejected():
    respx.get("https://jobs.example.com/robots.txt").respond(status_code=404)
    respx.get("https://jobs.example.com/job.pdf").respond(
        content=b"%PDF-1.7", headers={"content-type": "application/pdf"}
    )
    r = fetch("https://jobs.example.com/job.pdf")
    assert r.status == "error"
    assert "paste" in r.message.lower()
