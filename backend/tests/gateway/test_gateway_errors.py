"""Database conditions a client can act on become plain 503 answers."""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from off_key_api_gateway.api.errors import DomainErrorRoute
from sqlalchemy.exc import DBAPIError


class _Cause(Exception):
    def __init__(self, sqlstate: str):
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


def _client(sqlstate: str) -> TestClient:
    router = APIRouter(route_class=DomainErrorRoute)

    @router.get("/fails")
    async def fails():
        raise DBAPIError("SELECT 1", None, _Cause(sqlstate))

    app = FastAPI()
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("sqlstate", "detail"),
    [
        (
            "57014",
            "This took too long to load. Choose a shorter range, then try again.",
        ),
        ("53300", "The database is busy. Try again shortly."),
    ],
)
def test_cancelled_and_crowded_queries_ask_the_reader_to_retry(sqlstate, detail):
    response = _client(sqlstate).get("/fails")
    assert response.status_code == 503
    assert response.json() == {"detail": detail}


def test_other_database_errors_stay_internal():
    assert _client("23505").get("/fails").status_code == 500
