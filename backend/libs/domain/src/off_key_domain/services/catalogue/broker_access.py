"""Resolve operator-owned source access once for live previews, ingress and saves."""

from dataclasses import dataclass
from typing import Literal

from off_key_core.schemas.system import SystemConnection

from ...config.system_live import (
    HttpCredential,
    LiveCredential,
    LiveSocksProxy,
    SystemLiveSettings,
)


@dataclass(frozen=True)
class BrokerAccess:
    """An optional operator-owned access adapter; never catalogue data."""

    credential: LiveCredential | None = None
    proxy: LiveSocksProxy | None = None
    require_tls: bool = False


@dataclass(frozen=True)
class ResolvedBroker:
    connection: SystemConnection
    credential: LiveCredential | None
    proxy: LiveSocksProxy | None
    # Admitted only by unrestricted mode: its addresses are checked on connect.
    guarded: bool = False


@dataclass(frozen=True)
class ResolvedHttpSource:
    connection: SystemConnection
    credential: HttpCredential | None
    proxy: LiveSocksProxy | None
    guarded: bool = False


BrokerBlock = Literal["host_not_allowed", "credential_missing"]


class BrokerRouteAccess:
    """Access through the operator's broker routes (SYSTEM_BROKER_ROUTES)."""

    def __init__(self, settings: SystemLiveSettings):
        self.settings = settings

    def __call__(self, connection: SystemConnection) -> BrokerAccess | None:
        if connection.protocol != "mqtt":
            return None  # A route carries an MQTT login; HTTP has its own allowlist.
        route = self.settings.route_for(connection.host)
        # The SOCKS client tunnels plain MQTT over TCP only.
        if route is None or (route.socks_proxy and connection.transport != "tcp"):
            return None
        return BrokerAccess(
            credential=route.credential,
            proxy=route.socks_proxy,
            require_tls=route.require_tls,
        )


DbCredentials = dict[tuple[str, str], LiveCredential | HttpCredential]


def resolve_broker(
    settings: SystemLiveSettings,
    connection: SystemConnection,
    access: BrokerAccess | None,
    *,
    db_credentials: DbCredentials | None = None,
) -> ResolvedBroker | ResolvedHttpSource | BrokerBlock:
    """Allowlisted or adapter-backed hosts only; named credentials must exist."""
    if connection.protocol == "http":
        return _resolve_http(settings, connection, db_credentials=db_credentials)
    listed = access is not None or settings.lists_host(connection.host)
    if not listed and not settings.admits_unlisted(connection.host):
        return "host_not_allowed"
    credential: LiveCredential | None = None
    if connection.credential_ref:
        db_match = (
            db_credentials.get(("mqtt", connection.credential_ref))
            if db_credentials
            else None
        )
        if isinstance(db_match, LiveCredential):
            credential = db_match
        else:
            credential = settings.SYSTEM_LIVE_CREDENTIALS.get(connection.credential_ref)
        if credential is None:
            return "credential_missing"
    if credential is None and access is not None:
        credential = access.credential
    proxy = settings.SYSTEM_LIVE_SOCKS_PROXIES.get(connection.host)
    if proxy is None and access is not None:
        proxy = access.proxy
    if access is not None and access.require_tls:
        connection = connection.model_copy(update={"tls": True})
    return ResolvedBroker(connection, credential, proxy, guarded=not listed)


def _resolve_http(
    settings: SystemLiveSettings,
    connection: SystemConnection,
    *,
    db_credentials: DbCredentials | None = None,
) -> ResolvedHttpSource | BrokerBlock:
    """HTTP sources have their own allowlist and credentials: an MQTT login is
    never sent in a request header, and a listed host opens no other port."""
    listed = settings.lists_origin(connection)
    if not listed and not settings.admits_unlisted(connection.host):
        return "host_not_allowed"
    credential: HttpCredential | None = None
    if connection.credential_ref:
        db_match = (
            db_credentials.get(("http", connection.credential_ref))
            if db_credentials
            else None
        )
        if isinstance(db_match, HttpCredential):
            credential = db_match
        else:
            credential = settings.SYSTEM_HTTP_CREDENTIALS.get(connection.credential_ref)
        if credential is None:
            return "credential_missing"
    proxy = settings.SYSTEM_LIVE_SOCKS_PROXIES.get(connection.host)
    return ResolvedHttpSource(connection, credential, proxy, guarded=not listed)


def peer(connection: SystemConnection) -> str:
    """What status messages call the other end of a connection."""
    return "server" if connection.protocol == "http" else "broker"
