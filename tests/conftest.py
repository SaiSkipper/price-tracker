from __future__ import annotations

import gc
import json
from datetime import datetime

import pytest
import requests

from price_tracker.db import Database
from price_tracker.fetcher import Fetcher

NOW = datetime(2026, 12, 6, 12, 0)


class FakeResponse:
    def __init__(self, url: str, status: int = 200, body: str | bytes = "", headers: dict | None = None) -> None:
        self.url, self.status_code = url, status
        self.content = body.encode("utf-8") if isinstance(body, str) else body
        self.text = self.content.decode("utf-8", "replace")
        self.headers = {"Content-Type": "text/html; charset=utf-8", **(headers or {})}

    def iter_content(self, chunk_size: int = 1):
        return (self.content[i:i + chunk_size] for i in range(0, len(self.content), chunk_size))

    def close(self) -> None:
        pass


class FakeSession:
    """Answers requests from a dict {url: html | (status, body, headers) | exception}. Records every call."""

    def __init__(self, pages: dict | None = None) -> None:
        self.pages = dict(pages or {})
        self.calls: list[str] = []

    def get(self, url: str, headers: dict | None = None, timeout: float | None = None,
            stream: bool = False) -> FakeResponse:
        self.calls.append(url)
        answer = self.pages.get(url)
        if answer is None:
            return FakeResponse(url, 404, "not found", {"Content-Type": "text/plain"})
        if isinstance(answer, list):  # several answers in turn
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, tuple):
            return FakeResponse(url, *answer)
        return FakeResponse(url, 200, answer)


def page(price: str, name: str = "Desk Lamp", currency: str = "USD", stock: str = "InStock") -> str:
    """A product page with JSON-LD, the way most shops write it."""
    product = {"@type": "Product", "name": name, "offers": {"@type": "Offer", "price": price, "priceCurrency": currency,
                                                           "availability": f"https://schema.org/{stock}"}}
    return (f'<html><head><script type="application/ld+json">{json.dumps(product)}</script></head>'
            f"<body><h1>{name}</h1></body></html>")


@pytest.fixture
def db() -> Database:
    database = Database(":memory:")
    yield database
    database.close()


@pytest.fixture
def session() -> FakeSession:
    return FakeSession()


@pytest.fixture
def fetcher(session: FakeSession) -> Fetcher:
    return Fetcher(session=session, delay=0, sleep=lambda _s: None)  # type: ignore[arg-type]


@pytest.fixture(scope="session")
def tk_root():
    """One Tk interpreter for all GUI tests: creating several in one process is unreliable on Windows."""
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display available")
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def window(tk_root):
    import tkinter as tk

    top = tk.Toplevel(tk_root)
    top.withdraw()
    yield top
    top.destroy()
    gc.collect()  # free the test's Tk variables now, on the main thread, not later in a worker thread


__all__ = ["NOW", "FakeSession", "FakeResponse", "page", "requests"]
