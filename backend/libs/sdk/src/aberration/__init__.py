"""Script the Aberration API from Python.

``Client`` has one typed method per operation of the API, named as in its
OpenAPI document and as the MCP tools call them, plus a few helpers for work
that takes several calls: reading a window of values, testing a design in the
Dojo and waiting for what runs there. Models live in ``aberration.api``.

    from aberration import Client

    client = Client()  # ABERRATION_URL and ABERRATION_KEY
    for device in client.list_devices():
        print(device["id"], device["reading_ids"])
"""

import json
import os
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from aberration.api import (
    GraphReplayCreate,
    GraphReplayView,
    Measurement,
    Operations,
)

__all__ = ["ApiError", "Client", "TimedOut"]


class ApiError(Exception):
    """The API refused a call; ``detail`` holds its words, often what to change."""

    def __init__(self, status: int, detail: Any, operation: str):
        self.status = status
        self.detail = detail
        self.operation = operation
        said = detail if isinstance(detail, str) else json.dumps(detail)
        super().__init__(f"{operation} answered {status}: {said}")


class TimedOut(Exception):
    """What was waited for had not ended in time; ``last`` is how it stood."""

    def __init__(self, what: str, last: Any):
        self.last = last
        super().__init__(f"{what} had not ended in time")


def _sent(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list | tuple):
        return [_sent(item) for item in value]
    return value


def _time(value: datetime | str) -> datetime:
    found = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return found if found.tzinfo else found.replace(tzinfo=UTC)


class Client(Operations):
    """The API of one installation, called with an agent's key or a member's token.

    ``url`` is the API's base, such as ``https://<dashboard>/api``, and ``key``
    the credential; they default to ``ABERRATION_URL`` and ``ABERRATION_KEY``.
    A refusal raises ``ApiError``.
    """

    def __init__(
        self,
        url: str | None = None,
        key: str | None = None,
        *,
        timeout: float = 60.0,
        http: httpx.Client | None = None,
        pause: float = 3.0,
    ):
        url = url or os.environ.get("ABERRATION_URL")
        key = key or os.environ.get("ABERRATION_KEY")
        if not url or not key:
            raise ValueError(
                "Give the API's base URL and a key, or set ABERRATION_URL "
                "(such as https://<dashboard>/api) and ABERRATION_KEY."
            )
        self._url = url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {key}"}
        self._owns_http = http is None
        self._http = http or httpx.Client(timeout=timeout)
        self._pause = pause

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def _call(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        body: Any = None,
        media: str = "application/json",
    ) -> Any:
        params = {
            name: _sent(value)
            for name, value in (query or {}).items()
            if value is not None
        }
        headers = dict(self._headers)
        content = None
        if body is not None:
            headers["Content-Type"] = media
            content = (
                json.dumps(body, default=_sent) if media == "application/json" else body
            )
        response = self._http.request(
            method,
            self._url + path,
            params=params,
            headers=headers,
            content=content,
        )
        answered = (
            response.headers.get("content-type", "")
            .lower()
            .startswith("application/json")
        )
        if not response.is_success:
            if answered and response.content:
                try:
                    said = response.json()
                except ValueError:
                    said = response.text
            else:
                said = response.text
            detail = said.get("detail", said) if isinstance(said, dict) else said
            raise ApiError(response.status_code, detail, f"{method} {path}")
        if not response.content:
            return None
        return response.json() if answered else response.text

    # Work that takes several calls ---------------------------------------------

    def measurements(
        self,
        reading_id: str,
        start: datetime | str,
        end: datetime | str | None = None,
    ) -> list[Measurement]:
        """Every recorded value of a reading from ``start`` until before
        ``end`` (now if left out), oldest first, read page by page."""
        since = _time(start)
        before = _time(end) if end is not None else None
        found: list[Measurement] = []
        while True:
            page = self.list_measurements(
                reading_id, limit=10_000, after_timestamp=before, paginated=True
            )
            assert isinstance(page, dict)
            values = page["data"]
            found += [item for item in values if _time(item["timestamp"]) >= since]
            cursor = page["pagination"]["next_cursor"]
            if (
                not values
                or not page["pagination"]["has_more"]
                or cursor is None
                or _time(values[-1]["timestamp"]) <= since
            ):
                break
            before = _time(cursor["timestamp"])
        return found[::-1]

    def replay_graph(
        self,
        graph: dict[str, Any],
        bindings: Mapping[str, list[str]],
        *,
        days: int = 7,
        dataset_id: str | None = None,
        max_stale_ms: int | None = None,
    ) -> GraphReplayView:
        """Replay a pinned `aberration.graph/1` component graph over recorded
        telemetry or a Dojo dataset (including fault-injected copies and label
        evaluation)."""
        payload: GraphReplayCreate = {
            "graph": graph,
            "bindings": {key: list(refs) for key, refs in bindings.items()},
            "days": days,
        }
        if dataset_id is not None:
            payload["dataset_id"] = dataset_id
        if max_stale_ms is not None:
            payload["max_stale_ms"] = max_stale_ms
        return self.replay_component_graph(payload)

    def wait_until[T](
        self,
        read: Callable[[], T],
        done: Callable[[T], bool],
        *,
        timeout: float = 600,
        what: str = "It",
    ) -> T:
        """Read until ``done`` holds, pausing between reads; raise ``TimedOut``
        after ``timeout`` seconds."""
        last = time.monotonic() + timeout
        while not done(state := read()):
            if time.monotonic() >= last:
                raise TimedOut(what, state)
            time.sleep(self._pause)
        return state
