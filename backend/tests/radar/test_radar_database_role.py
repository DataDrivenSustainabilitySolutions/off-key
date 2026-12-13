"""RADAR code never touches the tables its database role cannot read."""

import ast
import importlib
import pkgutil
import re
from pathlib import Path

import off_key_core.db
import off_key_mqtt_radar
from off_key_core.db.models import Base
from off_key_core.db.roles import RADAR_DENIED_TABLES

RADAR_SOURCES = Path(off_key_mqtt_radar.__file__).parent


def _denied_models() -> set[str]:
    for module in pkgutil.iter_modules(off_key_core.db.__path__):
        importlib.import_module(f"off_key_core.db.{module.name}")
    return {
        mapper.class_.__name__
        for mapper in Base.registry.mappers
        if mapper.local_table.name in RADAR_DENIED_TABLES
    }


def test_radar_names_no_denied_table_or_model():
    models = _denied_models()
    assert models, "the denied tables must map to models"
    statement = re.compile(
        rf"\b(FROM|JOIN|INTO|UPDATE|TABLE)\s+({'|'.join(RADAR_DENIED_TABLES)})\b",
        re.IGNORECASE,
    )
    offences = []
    for path in RADAR_SOURCES.rglob("*.py"):
        source = path.read_text()
        offences += [f"{path.name}: {match[0]}" for match in statement.finditer(source)]
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                "off_key_core.db"
            ):
                offences += [
                    f"{path.name}: {alias.name}"
                    for alias in node.names
                    if alias.name in models
                ]
    assert offences == []
