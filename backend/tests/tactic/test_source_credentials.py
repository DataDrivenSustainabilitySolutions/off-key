"""Unit tests for DB credentials, allowlists + SSRF guard, and IngestionSample."""

from datetime import UTC, datetime

import pytest
from off_key_core.schemas.system import SystemConnection
from off_key_domain.config.system_live import (
    HttpCredential,
    LiveCredential,
    SystemLiveSettings,
)
from off_key_domain.services.catalogue.broker_access import (
    ResolvedBroker,
    ResolvedHttpSource,
    resolve_broker,
)
from off_key_domain.services.catalogue.source_credentials import SourceCredentialWrite
from off_key_domain.services.collection.adapter import IngestionSample
from pydantic import SecretStr, ValidationError


def test_unrestricted_sources_allows_non_allowlisted_hosts_but_blocks_metadata_ssrf():
    strict = SystemLiveSettings(SYSTEM_ALLOW_UNRESTRICTED_SOURCES=False)
    unrestricted = SystemLiveSettings(SYSTEM_ALLOW_UNRESTRICTED_SOURCES=True)

    mqtt = SystemConnection(id="m1", label="Plant", host="broker.internal", port=1883)
    http = SystemConnection(
        id="h1", label="API", protocol="http", host="api.internal", port=8080, tls=False
    )
    metadata_ip = SystemConnection(
        id="h2",
        label="Meta",
        protocol="http",
        host="169.254.169.254",
        port=80,
        tls=False,
    )
    metadata_dns = SystemConnection(
        id="h3",
        label="GCP Meta",
        protocol="http",
        host="metadata.google.internal",
        port=80,
        tls=False,
    )
    ipv6_link_local = SystemConnection(
        id="h4",
        label="V6 LL",
        protocol="http",
        host="fe80::1",
        port=80,
        tls=False,
    )

    assert resolve_broker(strict, mqtt, None) == "host_not_allowed"
    assert resolve_broker(strict, http, None) == "host_not_allowed"

    assert isinstance(resolve_broker(unrestricted, mqtt, None), ResolvedBroker)
    assert isinstance(resolve_broker(unrestricted, http, None), ResolvedHttpSource)
    # Cloud metadata & link-local addresses stay blocked in unrestricted mode
    assert resolve_broker(unrestricted, metadata_ip, None) == "host_not_allowed"
    assert resolve_broker(unrestricted, metadata_dns, None) == "host_not_allowed"
    assert resolve_broker(unrestricted, ipv6_link_local, None) == "host_not_allowed"


def test_resolve_broker_prefers_db_credentials_and_isolates_protocols():
    settings = SystemLiveSettings(
        SYSTEM_ALLOW_UNRESTRICTED_SOURCES=True,
        SYSTEM_LIVE_CREDENTIALS={
            "shared": LiveCredential(
                username="env-user", password=SecretStr("env-pass")
            )
        },
        SYSTEM_HTTP_CREDENTIALS={
            "shared": HttpCredential(token=SecretStr("env-token"))
        },
    )
    db_creds = {
        ("mqtt", "shared"): LiveCredential(
            username="db-user", password=SecretStr("db-pass")
        ),
        ("http", "api-db"): HttpCredential(
            token=SecretStr("db-secret"), header="X-Api-Key"
        ),
    }

    mqtt = SystemConnection(
        id="m1", label="Plant", host="broker.local", credential_ref="shared"
    )
    resolved_mqtt = resolve_broker(settings, mqtt, None, db_credentials=db_creds)
    assert isinstance(resolved_mqtt, ResolvedBroker)
    assert resolved_mqtt.credential is not None
    assert resolved_mqtt.credential.username == "db-user"
    assert resolved_mqtt.credential.password.get_secret_value() == "db-pass"

    http_db = SystemConnection(
        id="h1",
        label="API",
        protocol="http",
        host="api.local",
        port=443,
        tls=True,
        credential_ref="api-db",
    )
    resolved_http = resolve_broker(settings, http_db, None, db_credentials=db_creds)
    assert isinstance(resolved_http, ResolvedHttpSource)
    assert resolved_http.credential is not None
    assert resolved_http.credential.request_header() == ("X-Api-Key", "db-secret")

    # Cross-protocol isolation: an HTTP credential ref cannot satisfy an MQTT connection
    mqtt_wrong = SystemConnection(
        id="m2", label="Wrong", host="broker.local", credential_ref="api-db"
    )
    assert (
        resolve_broker(settings, mqtt_wrong, None, db_credentials=db_creds)
        == "credential_missing"
    )


def test_source_credential_write_masks_secrets_and_validates_protocol_kinds():
    mqtt_write = SourceCredentialWrite(
        protocol="mqtt",
        kind="userpass",
        username="collector",
        password=SecretStr("super-secret-password-9876"),
    )
    assert "super-secret-password-9876" not in repr(mqtt_write)
    assert mqtt_write.public_metadata() == {
        "username": "collector",
        "secret_hint": "••••9876",
    }

    http_header = SourceCredentialWrite(
        protocol="http",
        kind="header",
        header="X-API-Key",
        token=SecretStr("tok-abcdef"),
    )
    assert "tok-abcdef" not in repr(http_header)
    assert http_header.public_metadata() == {
        "header": "X-API-Key",
        "secret_hint": "••••cdef",
    }

    with pytest.raises(ValidationError):
        SourceCredentialWrite(protocol="mqtt", kind="bearer", token=SecretStr("abc"))
    with pytest.raises(ValidationError):
        SourceCredentialWrite(
            protocol="http", kind="header", header="Host", token=SecretStr("abc")
        )


def test_ingestion_sample_row_conversion():
    ts = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    num = IngestionSample(reading_id="r1", timestamp=ts, value=42)
    assert num.telemetry_row() == {
        "reading_id": "r1",
        "timestamp": ts,
        "received_at": ts,
        "value": 42.0,
        "value_bool": None,
        "value_text": None,
    }
    assert num.state_row() == {
        "reading_id": "r1",
        "value": 42,
        "received_at": ts,
        "event_time": ts,
        "is_snapshot": False,
    }

    flag = IngestionSample(reading_id="r2", timestamp=ts, value=True)
    assert flag.telemetry_row() == {
        "reading_id": "r2",
        "timestamp": ts,
        "received_at": ts,
        "value": None,
        "value_bool": True,
        "value_text": None,
    }
    assert flag.state_row()["value"] is True
