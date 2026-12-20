"""Deployment polling stays within the monitors endpoint's 60/minute rate limit."""

import httpx
from tests.support import deployment

MONITORS_FETCH_LIMIT_PER_MINUTE = 60


def test_wait_until_service_accepts_data_stays_within_monitors_rate_limit(monkeypatch):
    """Back-to-back waits over 65 seconds must stay below 60 GET /v1/monitors per minute."""
    now = 0.0
    request_times: list[float] = []

    def fake_monotonic() -> float:
        return now

    def fake_sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    monkeypatch.setattr(deployment.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(deployment.time, "sleep", fake_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/monitors"
        request_times.append(now)
        window = [t for t in request_times if now - t < 60.0]
        if len(window) > MONITORS_FETCH_LIMIT_PER_MINUTE:
            return httpx.Response(429, request=request)
        monitors = [
            {
                "id": "worker-1",
                "operational_status": {
                    "stage": "waiting_for_data" if now >= 35.0 else "starting"
                },
            },
            {
                "id": "worker-2",
                "operational_status": {
                    "stage": "waiting_for_data" if now >= 65.0 else "starting"
                },
            },
        ]
        return httpx.Response(200, json=monitors, request=request)

    with httpx.Client(
        base_url="http://test", transport=httpx.MockTransport(handler)
    ) as client:
        deployment.wait_until_service_accepts_data(client, "worker-1")
        deployment.wait_until_service_accepts_data(client, "worker-2")

    assert request_times
    for timestamp in request_times:
        in_window = sum(1 for t in request_times if 0 <= timestamp - t < 60.0)
        assert in_window <= MONITORS_FETCH_LIMIT_PER_MINUTE // 2
