"""Where a source the operator did not list may connect.

With ``SYSTEM_ALLOW_UNRESTRICTED_SOURCES`` a member can name any broker or HTTP
host. Such a host is resolved when its socket opens, and the connection goes
only to the addresses that were checked, so a DNS name cannot point it back at
the stack itself: loopback, link-local (cloud metadata), unspecified, multicast
and reserved addresses are refused, and so is every network this container is
directly attached to (its database, core and the Docker host). Hosts on other
private networks, such as a plant LAN, stay reachable. Hosts the operator lists
or routes are trusted and never pass through here.
"""

import ipaddress
import socket
import struct
from functools import lru_cache
from pathlib import Path

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

# Names that answer with instance credentials on cloud hosts, and loopback names.
_INTERNAL_NAMES = frozenset(
    {"metadata.google.internal", "metadata.goog", "instance-data", "localhost"}
)
_ROUTES_V4 = Path("/proc/net/route")
_ROUTES_V6 = Path("/proc/net/ipv6_route")


class BlockedAddress(ConnectionRefusedError):
    """A source host resolved to an address it may not reach."""

    def __init__(self) -> None:
        super().__init__(
            "The host resolves to an address inside the stack or a reserved "
            "range; the operator must list it to allow it."
        )


def _plain(address: IPAddress) -> IPAddress:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _reserved(address: IPAddress) -> bool:
    return (
        address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_multicast
        or address.is_reserved
        or (isinstance(address, ipaddress.IPv6Address) and address.is_site_local)
    )


def _v4_routes(text: str) -> list[IPNetwork]:
    networks: list[IPNetwork] = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 8 or int(fields[2], 16) != 0:
            continue  # Routes through a gateway lead away from this host.
        destination, mask = (
            socket.inet_ntoa(struct.pack("<I", int(field, 16)))
            for field in (fields[1], fields[7])
        )
        if mask != "0.0.0.0":
            networks.append(ipaddress.ip_network(f"{destination}/{mask}", strict=False))
    return networks


def _v6_routes(text: str) -> list[IPNetwork]:
    networks: list[IPNetwork] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 10 or int(fields[4], 16) != 0 or fields[9] == "lo":
            continue
        length = int(fields[1], 16)
        if length:
            address = ipaddress.IPv6Address(bytes.fromhex(fields[0]))
            networks.append(ipaddress.IPv6Network(f"{address}/{length}", strict=False))
    return networks


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


@lru_cache(maxsize=1)
def attached_networks() -> tuple[IPNetwork, ...]:
    """The networks this container reaches without a gateway (Linux only)."""
    return (*_v4_routes(_read(_ROUTES_V4)), *_v6_routes(_read(_ROUTES_V6)))


def address_blocked(
    address: IPAddress, networks: tuple[IPNetwork, ...] | None = None
) -> bool:
    address = _plain(address)
    attached = attached_networks() if networks is None else networks
    return _reserved(address) or any(address in network for network in attached)


def name_blocked(host: str) -> bool:
    """What can be refused from the name alone, before any lookup."""
    name = host.strip().lower().rstrip(".")
    if name in _INTERNAL_NAMES or name.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    return address_blocked(address)


def checked_addresses(host: str, port: int) -> list[tuple]:
    """Resolve ``host``; refuse it if any of its addresses is blocked, so that
    a name with one public and one internal answer cannot pick the latter."""
    if name_blocked(host):
        raise BlockedAddress
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not found or any(
        address_blocked(ipaddress.ip_address(str(entry[4][0]).split("%")[0]))
        for entry in found
    ):
        raise BlockedAddress
    return found


def guarded_connection(
    address: tuple[str, int],
    timeout: float | None,
    source_address: tuple[str, int] | None = None,
) -> socket.socket:
    """``socket.create_connection`` limited to the addresses that were checked."""
    error: OSError | None = None
    for family, kind, protocol, _, target in checked_addresses(*address):
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(timeout)
            if source_address and source_address != ("", 0):
                sock.bind(source_address)
            sock.connect(target)
            return sock
        except OSError as exc:
            error = exc
            sock.close()
    raise error or BlockedAddress()


def guard_client(client) -> None:
    """Open this Paho client's direct sockets through ``guarded_connection``.
    A proxied client is left alone: the operator's proxy resolves the name."""
    direct = client._create_socket_connection

    def connect():
        if client._get_proxy():
            return direct()
        return guarded_connection(
            (client._host, client._port),
            client._connect_timeout,
            (client._bind_address, client._bind_port),
        )

    client._create_socket_connection = connect
