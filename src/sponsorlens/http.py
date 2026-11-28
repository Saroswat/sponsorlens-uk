"""Shared HTTP client settings for outbound requests."""

import httpx

from sponsorlens import __version__

USER_AGENT = f"SponsorLensUK/{__version__} (sponsor-licence lookup tool)"
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def make_client(**kwargs: object) -> httpx.Client:
    """Build an httpx client with our User-Agent, timeouts and redirect handling."""
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=DEFAULT_TIMEOUT,
        follow_redirects=True,
        **kwargs,  # type: ignore[arg-type]
    )
