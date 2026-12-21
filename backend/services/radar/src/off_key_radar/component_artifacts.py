"""Materialize pinned WebAssembly component artifacts for a live RADAR monitor.

Each node in an ``aberration.graph/1`` document names ``<name>@<version>`` and
its exact ``sha256:<hex>`` digest. Before starting ``aberration-host stream``,
RADAR populates a per-monitor directory with every referenced ``<name>.wasm``
from a local library directory (when already present with the exact digest) or
from the ``library_components`` table in Postgres, verifying every digest and
enforcing promotion stage rules.
"""

import hashlib
import re
from pathlib import Path
from typing import Any

from off_key_core.components import is_host_builtin, lookup_host_builtin
from off_key_core.db.components import ComponentPromotion, LibraryComponent
from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

COMPONENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
LIVE_STAGES = ("reviewed", "live")
SHADOW_STAGES = ("tested", "reviewed", "live")


def _sha256_digest(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def required_components(graph: dict[str, Any]) -> dict[str, str]:
    """Return ``{name: digest}`` for WebAssembly nodes in ``aberration.graph/1``.

    Host-backed built-in components are validated against their canonical digest
    here and omitted from the returned map since ``aberration-host`` provides
    them directly without a ``.wasm`` artifact on disk.
    """
    nodes = graph.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("Component graph must declare at least one node")
    needed: dict[str, str] = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError("Each component graph node must be an object")
        spec = node.get("component")
        digest = node.get("digest")
        if not isinstance(spec, str) or "@" not in spec:
            raise ValueError(f"Invalid component specifier: {spec!r}")
        name = spec.split("@", 1)[0]
        if not COMPONENT_NAME_RE.match(name):
            raise ValueError(f"Invalid component name: {name!r}")
        if not isinstance(digest, str) or not DIGEST_RE.match(digest):
            raise ValueError(f"Invalid digest for component {name!r}: {digest!r}")
        if lookup_host_builtin(name) is not None:
            if not is_host_builtin(name, digest):
                raise ValueError(
                    f"Host built-in component {name!r} digest mismatch: {digest!r}"
                )
            continue
        previous = needed.get(name)
        if previous is not None and previous != digest:
            raise ValueError(
                f"Component {name!r} is referenced with conflicting digests "
                f"({previous} vs {digest})"
            )
        needed[name] = digest
    return needed


def _read_matching_file(path: Path, expected_digest: str) -> bytes | None:
    if not path.is_file():
        return None
    data = path.read_bytes()
    if _sha256_digest(data) == expected_digest:
        return data
    return None


def _copy_matching_from_fallback(
    needed: dict[str, str],
    target_dir: Path,
    fallback_dir: Path | None,
) -> dict[str, str]:
    target_dir.mkdir(parents=True, exist_ok=True)
    missing: dict[str, str] = {}
    for name, digest in needed.items():
        if fallback_dir is not None:
            local = _read_matching_file(fallback_dir / f"{name}.wasm", digest)
            if local is not None:
                (target_dir / f"{name}.wasm").write_bytes(local)
                continue
        missing[name] = digest
    return missing


def _write_artifacts(target_dir: Path, artifacts: dict[str, bytes]) -> None:
    for name, wasm in artifacts.items():
        (target_dir / f"{name}.wasm").write_bytes(wasm)


async def materialize_graph_components(
    graph: dict[str, Any],
    target_dir: Path,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    fallback_dir: Path | None = None,
    allow_unreviewed: bool = False,
) -> Path:
    """Write every ``<name>.wasm`` referenced by ``graph`` into ``target_dir``.

    Checks ``fallback_dir`` first for an exact digest match (built-ins shipped
    in the image), then queries ``library_components`` in Postgres for built
    artifacts at an allowed promotion stage. Raises ``RuntimeError`` if any
    artifact is missing or fails digest verification.
    """
    import asyncio

    needed = required_components(graph)
    allowed_stages = SHADOW_STAGES if allow_unreviewed else LIVE_STAGES
    live_approved = exists(
        select(ComponentPromotion.id).where(
            ComponentPromotion.component_id == LibraryComponent.id,
            ComponentPromotion.to_stage == "reviewed",
            ComponentPromotion.target == "live",
            ComponentPromotion.state == "approved",
        )
    )
    stage_condition = (
        LibraryComponent.stage.in_(SHADOW_STAGES)
        if allow_unreviewed
        else or_(
            LibraryComponent.stage == "live",
            (LibraryComponent.stage == "reviewed") & live_approved,
        )
    )
    missing = await asyncio.to_thread(
        _copy_matching_from_fallback, needed, target_dir, fallback_dir
    )

    if not missing:
        return target_dir

    if session_factory is None:
        names = ", ".join(sorted(missing))
        raise RuntimeError(
            f"Missing component artifacts ({names}) and no database session available"
        )

    fetched: dict[str, bytes] = {}
    async with session_factory() as session:
        for name, digest in missing.items():
            stmt = (
                select(LibraryComponent.wasm)
                .where(
                    LibraryComponent.name == name,
                    LibraryComponent.wasm_digest == digest,
                    LibraryComponent.build_state == "built",
                    stage_condition,
                    LibraryComponent.wasm.is_not(None),
                )
                .limit(1)
            )
            wasm = (await session.execute(stmt)).scalar_one_or_none()
            if wasm is None:
                raise RuntimeError(
                    f"Component {name!r} ({digest}) is not available as a built "
                    f"artifact in allowed stages {list(allowed_stages)}"
                )
            actual = _sha256_digest(wasm)
            if actual != digest:
                raise RuntimeError(
                    f"Component {name!r} digest mismatch: expected {digest}, "
                    f"got {actual}"
                )
            fetched[name] = wasm

    await asyncio.to_thread(_write_artifacts, target_dir, fetched)
    return target_dir
