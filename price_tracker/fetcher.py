"""Downloads product pages politely.

- says who it is in the User-Agent and follows each site's robots.txt
- waits between two requests to the same site
- retries a few times when a site is busy (429, 5xx), honouring Retry-After
- explains failures in plain words ("the page was not found", "the shop refused the request")
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests

from . import __version__

AGENT_NAME = "PriceTracker"
USER_AGENT = f"Mozilla/5.0 (compatible; {AGENT_NAME}/{__version__}; personal price checks)"
HEADERS = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
           "Accept-Language": "en-US,en;q=0.8,ar;q=0.6"}
RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_PAGE_BYTES = 5 * 1024 * 1024  # product pages are far smaller; a bigger answer is refused, not kept in memory


class FetchError(Exception):
    """The page could not be downloaded; the message says why in plain words."""


@dataclass(frozen=True)
class Page:
    url: str  # after redirects
    content: bytes


class Fetcher:
    def __init__(self, session: requests.Session | None = None, delay: float = 1.0, timeout: float = 15,
                 retries: int = 2, respect_robots: bool = True, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.session = session or requests.Session()
        self.delay, self.timeout, self.retries, self.respect_robots = delay, timeout, retries, respect_robots
        self.sleep, self.clock = sleep, clock
        self._last_visit: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}

    def get(self, url: str) -> Page:
        url = url.strip()
        parts = urlparse(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise FetchError("Enter the full link of the product page, starting with https://")
        host = parts.netloc
        if self.respect_robots and not self.allowed(url):
            raise FetchError(f"{host} does not allow automatic visits to this page (its robots.txt says so).")

        for attempt in range(self.retries + 1):
            self._wait_turn(host)
            try:
                response = self.session.get(url, headers=HEADERS, timeout=self.timeout, stream=True)
            except requests.exceptions.Timeout:
                error = FetchError(f"{host} did not answer within {self.timeout:g} seconds. Try again later.")
            except requests.exceptions.SSLError:
                raise FetchError(f"The secure connection to {host} failed (SSL certificate problem).") from None
            except requests.exceptions.ConnectionError:
                error = FetchError(f"Could not connect to {host}. Check the link and your internet connection.")
            except requests.exceptions.RequestException as problem:
                raise FetchError(f"Could not download the page: {problem}") from None
            else:
                if response.status_code in RETRY_STATUS and attempt < self.retries:
                    self.sleep(_retry_after(response, attempt))
                    continue
                return self._page(response, host)
            if attempt < self.retries:
                self.sleep(2 ** attempt)
        raise error

    def _page(self, response: requests.Response, host: str) -> Page:
        status = response.status_code
        if status == 404 or status == 410:
            raise FetchError("The page was not found (404). The product may have been removed: check the link.")
        if status in (401, 403):
            raise FetchError(f"{host} refused the request ({status}). Some shops block automatic price checks.")
        if status == 429:
            raise FetchError(f"{host} asks to slow down (429). Try again later.")
        if status >= 500:
            raise FetchError(f"{host} had a server problem ({status}). Try again later.")
        if status >= 400:
            raise FetchError(f"{host} answered with error {status}.")
        kind = response.headers.get("Content-Type", "text/html").split(";")[0].strip().lower()
        if kind and "html" not in kind and "xml" not in kind and not kind.startswith("text/"):
            raise FetchError(f"This link is not a web page ({kind}). Open the product page and copy its link.")
        return Page(response.url or "", _body(response, host))

    def _wait_turn(self, host: str) -> None:
        last = self._last_visit.get(host)
        if last is not None:
            waited = self.clock() - last
            if waited < self.delay:
                self.sleep(self.delay - waited)
        self._last_visit[host] = self.clock()

    def allowed(self, url: str) -> bool:
        """What the site's robots.txt says. A missing or unreadable robots.txt allows everything."""
        parts = urlparse(url)
        root = f"{parts.scheme}://{parts.netloc}"
        if root not in self._robots:
            self._robots[root] = None
            try:
                response = self.session.get(f"{root}/robots.txt", headers=HEADERS, timeout=self.timeout, stream=True)
                if response.status_code == 200 and "html" not in response.headers.get("Content-Type", ""):
                    rules = RobotFileParser()
                    rules.parse(_body(response, parts.netloc).decode("utf-8", "replace").splitlines())
                    self._robots[root] = rules
            except (requests.exceptions.RequestException, FetchError):
                pass
        rules = self._robots[root]
        return rules is None or rules.can_fetch(AGENT_NAME, url)


def _body(response: requests.Response, host: str) -> bytes:
    """The answer's bytes, refused once they pass MAX_PAGE_BYTES instead of being read to the end."""
    too_large = FetchError(f"{host} sent a page too large to be a product page (over "
                           f"{MAX_PAGE_BYTES // (1024 * 1024)} MB).")
    try:
        if int(response.headers.get("Content-Length") or 0) > MAX_PAGE_BYTES:
            raise too_large
        body = bytearray()
        for chunk in response.iter_content(64 * 1024):
            body += chunk
            if len(body) > MAX_PAGE_BYTES:
                raise too_large
        return bytes(body)
    except ValueError:  # a Content-Length that is not a number
        raise FetchError(f"{host} sent a broken answer.") from None
    finally:
        response.close()


def _retry_after(response: requests.Response, attempt: int) -> float:
    try:
        return min(float(response.headers.get("Retry-After", "")), 30.0)
    except ValueError:
        return float(2 ** attempt)
