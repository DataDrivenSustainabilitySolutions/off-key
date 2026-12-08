"""Reference pages name every env key, table and API route, and nothing else."""

import json
import re
import subprocess
from pathlib import Path

from aberration_core.roles import Role, build_role_app
from fastapi import FastAPI
from fastapi.routing import APIRoute
from off_key_api_gateway.api.v1.routes import router
from off_key_core.db.models import Base
from off_key_core.models.pipelines import validate_pipeline
from off_key_core.schemas.pipelines import (
    DESIGN_FILE_SCHEMA,
    PipelineCreate,
    PipelineDesignFile,
)

REPOSITORY = Path(__file__).resolve().parents[3]
REFERENCE = REPOSITORY / "docs/reference"
# Documented names that are not ORM tables.
EXTRA_TABLES = {"off_key_schema_migrations"}


def page(name: str) -> str:
    return (REFERENCE / name).read_text()


def env_keys() -> list[str]:
    lines = (REPOSITORY / ".env.example").read_text().splitlines()
    return [
        line.split("=", 1)[0] for line in lines if re.match(r"[A-Z][A-Z0-9_]*=", line)
    ]


def test_environment_page_covers_env_example_and_names_only_real_variables():
    text = page("environment-variables.md")
    tokens = set(re.findall(r"`([A-Z][A-Z0-9_]*\*?)`", text))
    keys = env_keys()
    assert [key for key in keys if key not in tokens] == []
    unknown = []
    for token in sorted(tokens - set(keys)):
        if token.endswith("*"):
            if not any(key.startswith(token[:-1]) for key in keys):
                unknown.append(token)
            continue
        found = subprocess.run(
            [
                "git",
                "grep",
                "-q",
                "-w",
                token,
                "--",
                "backend",
                "dev",
                "infra",
                "frontend/src",
                "docker-compose*.yml",
            ],
            cwd=REPOSITORY,
        )
        if found.returncode:
            unknown.append(token)
    assert unknown == []


def test_data_model_page_names_every_table_and_no_other():
    documented = set(re.findall(r"^\| `([a-z_]+)` \|", page("data-model.md"), re.M))
    assert documented == set(Base.metadata.tables) | EXTRA_TABLES


def normalise(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path)


def gateway_routes() -> set[tuple[str, str]]:
    app = FastAPI()
    app.include_router(router)
    return {
        (method.upper(), normalise(path))
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }


def documented_gateway_routes() -> tuple[set[tuple[str, str]], set[str]]:
    text = page("backend-api.md")
    section = text.split("## Gateway API", 1)[1].split("## Core worker probes", 1)[0]
    rows = {
        (method, normalise(path))
        for method, path in re.findall(
            r"^\| `([A-Z]+)` \| `(/[^`]*)` \|", section, re.M
        )
        if path != "/health"
    }
    families = set()
    for row in re.findall(r"^\| [A-Z][a-z ]+ \| (`/.*?) \|", section, re.M):
        families |= {
            normalise("/monitors" + path.split("?", 1)[0])
            for path in re.findall(r"`(/[^`]*)`", row)
        }
    return rows, families


def test_api_page_documents_every_gateway_route_and_no_other():
    routes = gateway_routes()
    rows, families = documented_gateway_routes()
    assert (
        sorted(
            route for route in routes if route not in rows and route[1] not in families
        )
        == []
    )
    assert sorted(rows - routes) == []
    assert sorted(families - {path for _, path in routes}) == []


def test_api_page_documents_the_workers_probes_and_no_other():
    worker = build_role_app(
        frozenset({Role.CONTROL, Role.INGEST}), bootstrap_schema_on_start=False
    )
    routes = {
        (method, route.path)
        for route in worker.routes
        if isinstance(route, APIRoute)
        for method in route.methods
    }
    section = page("backend-api.md").split("## Core worker probes", 1)[1]
    section = section.split("## Error model", 1)[0]
    rows = re.findall(r"^\| `([A-Z]+)` \| `(/[^`]*)` \|", section, re.M)
    assert (
        sorted(rows)
        == sorted(routes)
        == [("GET", "/health"), ("GET", "/ready"), ("GET", "/ready/schema")]
    )


def test_design_file_page_shows_a_design_that_runs_and_publishes_its_schema():
    text = page("design-file.md")
    example = json.loads(re.search(r"```json\n(.*?)\n```", text, re.S).group(1))
    file = PipelineDesignFile.model_validate(example)
    assert validate_pipeline(file.definition).issues == []
    assert example["$schema"] == DESIGN_FILE_SCHEMA
    # Every key of the document has its row, and the page links the schema it describes.
    rows = set(re.findall(r"^\| `([$a-z_]+)` \|", text, re.M))
    assert rows == set(PipelineDesignFile.model_json_schema()["properties"])
    published = json.loads(page("design-file.schema.json"))
    assert published["$id"] == DESIGN_FILE_SCHEMA
    assert DESIGN_FILE_SCHEMA.rsplit("/", 1)[-1] in text
    # A design file is what creating a template takes, plus its marker.
    assert set(PipelineCreate.model_fields) == set(PipelineDesignFile.model_fields) - {
        "schema_",
        "format",
        "schema_version",
    }
