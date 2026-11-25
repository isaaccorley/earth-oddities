"""Shared HTTP client with IPv4 binding and retry on throttling or transient failures."""

import logging
import time

import httpx

from earth_oddities import USER_AGENT

logger = logging.getLogger(__name__)

# Arctic Shift reports its query timeouts as 422.
RETRY_STATUS = {422, 429, 500, 502, 503, 504}


def make_client(timeout: float = 300) -> httpx.Client:
    """Return a client bound to IPv4, since the cluster's compute nodes have no IPv6 route."""
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=timeout,
        follow_redirects=True,
        transport=httpx.HTTPTransport(local_address="0.0.0.0"),
    )


def request(client: httpx.Client, method: str, url: str, attempts: int = 8, **kwargs: object) -> httpx.Response:
    """Send a request, backing off on throttling and transient errors.

    Raises:
        httpx.HTTPStatusError: On a non-retryable status, with the response body in the message.
        RuntimeError: When every attempt failed.
    """
    for attempt in range(attempts):
        delay = min(120, 2**attempt)
        try:
            response = client.request(method, url, **kwargs)
        except httpx.TransportError as error:
            logger.warning("%s %s: %r", method, url, error)
        else:
            if response.status_code not in RETRY_STATUS:
                if response.is_error:
                    message = f"HTTP {response.status_code} for {response.url}: {response.text[:300]}"
                    raise httpx.HTTPStatusError(message, request=response.request, response=response)
                return response
            delay = max(delay, int(response.headers.get("retry-after", "0") or 0))
            logger.warning("%s %s: HTTP %d, retrying in %ds", method, url, response.status_code, delay)
        time.sleep(delay)
    raise RuntimeError(f"{method} {url} failed {attempts} times")
