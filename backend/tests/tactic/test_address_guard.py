"""Sources admitted only by unrestricted mode never reach the stack itself."""

import ipaddress
import socket
from contextlib import closing

import pytest
from off_key_core.schemas.system import SystemConnection
from off_key_domain.config.system_live import BrokerRoute, SystemLiveSettings
from off_key_domain.services.catalogue import address_guard
from off_key_domain.services.catalogue.address_guard import (
    BlockedAddress,
    address_blocked,
    checked_addresses,
    guard_client,
    guarded_connection,
)
from off_key_domain.services.catalogue.broker_access import (
    BrokerRouteAccess,
    ResolvedHttpSource,
    resolve_broker,
)
from off_key_domain.services.catalogue.broker_check import probe_http
from off_key_domain.services.catalogue.system_live_http import HttpSession
from paho.mqtt.client import Client
from paho.mqtt.enums import CallbackAPIVersion

UNRESTRICTED = SystemLiveSettings(SYSTEM_ALLOW_UNRESTRICTED_SOURCES=True)
STACK = (ipaddress.ip_network("172.18.0.0/16"),)


def mqtt(host: str) -> SystemConnection:
    return SystemConnection(id="m", label="Broker", host=host, port=1883)


def http(host: str, port: int = 80) -> SystemConnection:
    return SystemConnection(
        id="h", label="API", protocol="http", host=host, port=port, tls=False
    )


def answers(*addresses: str):
    def lookup(host, port, *args, **kwargs):
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, port),
            )
            for address in addresses
        ]

    return lookup


@pytest.fixture
def listener():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    with closing(server):
        yield server.getsockname()[1]


@pytest.mark.parametrize(
    "host",
    ["169.254.169.254", "127.0.0.1", "localhost", "api.localhost", "::1", "0.0.0.0"],
)
def test_unrestricted_mode_refuses_internal_names_for_both_protocols(host):
    assert resolve_broker(UNRESTRICTED, mqtt(host), None) == "host_not_allowed"
    assert resolve_broker(UNRESTRICTED, http(host), None) == "host_not_allowed"


def test_only_hosts_admitted_by_unrestricted_mode_are_guarded():
    settings = SystemLiveSettings(
        SYSTEM_ALLOW_UNRESTRICTED_SOURCES=True,
        SYSTEM_LIVE_ALLOWED_HOSTS=["listed.example.com"],
        SYSTEM_HTTP_ALLOWED_ORIGINS=["http://listed.example.com:80"],
        SYSTEM_BROKER_ROUTES=[BrokerRoute(name="plant", hosts=["routed.example"])],
    )
    routes = BrokerRouteAccess(settings)
    for connection, guarded in (
        (mqtt("broker.example.com"), True),
        (mqtt("listed.example.com"), False),
        (mqtt("routed.example"), False),
        (http("api.example.com"), True),
        (http("listed.example.com"), False),
    ):
        resolved = resolve_broker(settings, connection, routes(connection))
        assert not isinstance(resolved, str)
        assert resolved.guarded is guarded


def test_operator_listed_internal_hosts_stay_reachable():
    settings = SystemLiveSettings(
        SYSTEM_ALLOW_UNRESTRICTED_SOURCES=True,
        SYSTEM_LIVE_ALLOWED_HOSTS=["localhost"],
    )
    resolved = resolve_broker(settings, mqtt("localhost"), None)
    assert not isinstance(resolved, str) and not resolved.guarded


@pytest.mark.parametrize(
    ("address", "blocked"),
    [
        ("172.18.0.2", True),  # The database on the stack's own network.
        ("169.254.169.254", True),
        ("::ffff:127.0.0.1", True),
        ("fe80::1", True),
        ("224.0.0.1", True),
        ("192.168.1.10", False),  # A plant LAN outside the stack.
        ("10.20.0.7", False),
        ("203.0.113.9", False),
    ],
)
def test_addresses_inside_the_stack_or_reserved_are_blocked(address, blocked):
    assert address_blocked(ipaddress.ip_address(address), STACK) is blocked


def test_attached_networks_come_from_the_kernel_route_tables():
    v4 = (
        "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
        "eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\n"
        "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\n"
    )
    v6 = (
        "fd000000000000000000000000000000 40 00000000000000000000000000000000 00 "
        "00000000000000000000000000000000 00000100 00000001 00000000 00000001 eth0\n"
        "00000000000000000000000000000000 00 00000000000000000000000000000000 00 "
        "fd000000000000000000000000000001 00000400 00000001 00000000 00000003 eth0\n"
        "00000000000000000000000000000001 80 00000000000000000000000000000000 00 "
        "00000000000000000000000000000000 00000000 00000002 00000000 80200001 lo\n"
    )
    assert address_guard._v4_routes(v4) == [ipaddress.ip_network("172.18.0.0/16")]
    assert address_guard._v6_routes(v6) == [ipaddress.ip_network("fd00::/64")]


def test_a_name_resolving_inside_the_stack_is_refused(monkeypatch):
    monkeypatch.setattr(address_guard, "attached_networks", lambda: STACK)
    monkeypatch.setattr(socket, "getaddrinfo", answers("172.18.0.2"))
    with pytest.raises(BlockedAddress):
        checked_addresses("timescaledb", 5432)
    monkeypatch.setattr(socket, "getaddrinfo", answers("169.254.169.254"))
    with pytest.raises(BlockedAddress):
        checked_addresses("rebind.example.com", 80)


def test_one_internal_answer_refuses_the_whole_name(monkeypatch):
    monkeypatch.setattr(address_guard, "attached_networks", lambda: STACK)
    monkeypatch.setattr(socket, "getaddrinfo", answers("203.0.113.9", "127.0.0.1"))
    with pytest.raises(BlockedAddress):
        checked_addresses("mixed.example.com", 1883)


def test_the_connection_goes_to_the_checked_address(monkeypatch, listener):
    lookups = []

    def lookup(host, port, *args, **kwargs):
        lookups.append(host)
        return answers("127.0.0.1")(host, port)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(address_guard, "address_blocked", lambda address: False)
    with closing(guarded_connection(("broker.example.com", listener), 2)) as sock:
        assert sock.getpeername() == ("127.0.0.1", listener)
    assert lookups == ["broker.example.com"]


def test_guarded_paho_client_does_not_open_a_socket_to_loopback(listener):
    client = Client(CallbackAPIVersion.VERSION2)
    guard_client(client)
    with pytest.raises(BlockedAddress):
        client.connect("127.0.0.1", listener)

    plain = Client(CallbackAPIVersion.VERSION2)
    plain.connect("127.0.0.1", listener)
    plain.socket().close()


def test_guarded_http_check_reports_the_blocked_address(listener):
    connection = http("127.0.0.1", listener)
    resolved = ResolvedHttpSource(connection, None, None, guarded=True)
    status, message, _ = probe_http(resolved, None, 2)
    assert status == "blocked"
    assert message == str(BlockedAddress())

    session = HttpSession(connection, None, None, guarded=True)
    with pytest.raises(BlockedAddress):
        session.get("/", 1)
    session.close()
