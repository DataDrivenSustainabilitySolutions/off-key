"""Build an agent's draft into a WebAssembly component, and replay it.

Both run sealed: in fresh user, network, mount and process namespaces, the
process sees a root of its own that holds only the system's `/usr`, the Rust
toolchain, the pinned crates, the components workspace and the build directory, all
read-only but the last. It has no network, an empty environment, a time
limit, CPU, file size and (for builds) memory limits, and its output is cut
off past a cap. `source_check` refuses sources that reach other files before
they get that far; the seal is what holds if it misses one.

One target directory is kept warm between builds, so a change to a draft
rebuilds in under a second. Builds run one at a time, across processes too.

What comes back is untrusted: the compiler's messages quote the draft, and
the card and every output are the component's own words.
"""

import asyncio
import contextlib
import fcntl
import json
import os
import resource
import shutil
import signal
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import uuid4

from off_key_core.config.components import ComponentSettings, get_component_settings

from ...errors import UnavailableError
from .cards import card_problems
from .source_check import problems

UNSHARE = (
    "unshare",
    "--user",
    "--map-root-user",
    "--net",
    "--mount",
    "--pid",
    "--fork",
    "--kill-child",
    "--",
)
# Runs inside the namespaces: a tmpfs root, the listed mounts at their
# targets, a /proc of the sandbox's own processes, then chroot and exec.
SEAL = r"""
set -e
root=$1; chroot=$2; shift 2
mount -t tmpfs -o size=64m seal "$root"
while [ "$1" != "--" ]; do
  kind=$1; from=$2; to=$3; shift 3
  if [ "$kind" = link ]; then
    mkdir -p "$root$(dirname "$to")"; ln -s "$(readlink "$from")" "$root$to"; continue
  fi
  if [ -d "$from" ]; then mkdir -p "$root$to"
  else mkdir -p "$root$(dirname "$to")"; : > "$root$to"; fi
  mount --rbind "$from" "$root$to"
  if [ "$kind" = ro ]; then mount -o remount,bind,ro "$root$to"; fi
done
shift
cwd=$1; shift
mkdir -p "$root/tmp" "$root/proc"
mount -t proc proc "$root/proc"
exec "$chroot" "$root" /bin/sh -c 'cd "$0" && exec "$@"' "$cwd" "$@"
"""
# The crate every draft builds as, so its dependencies stay built.
CRATE = "draft"
MAX_LOG = 20_000
MAX_WASM = 4 << 20
MAX_OUTPUT = 64 << 20
FILE_LIMIT = 512 << 20
CHUNK = 1 << 16

Mount = tuple[str, Path, Path]


class SandboxUnavailable(UnavailableError):
    """This server cannot build components; the message says why."""


@dataclass(frozen=True)
class Built:
    ok: bool
    log: str
    seconds: float
    wasm: bytes | None = None
    card: dict[str, Any] | None = None


@dataclass
class Ran:
    """A replay's lines, and how it ended."""

    lines: list[dict[str, Any]] = field(default_factory=list)
    failure: str | None = None
    seconds: float = 0.0


@dataclass(frozen=True)
class Finished:
    code: int | None
    stdout: bytes
    stderr: bytes
    seconds: float
    timed_out: bool
    overflowed: bool = False


def _limits(cpu_seconds: int, memory: int | None):
    def apply() -> None:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_LIMIT, FILE_LIMIT))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if memory is not None:
            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))

    return apply


async def _read_capped(stream: asyncio.StreamReader, cap: int, keep_tail: bool):
    """Read a stream to its end, keeping at most cap bytes; whether it overflowed."""
    kept = bytearray()
    overflowed = False
    while chunk := await stream.read(CHUNK):
        kept += chunk
        if len(kept) > cap:
            if not keep_tail:
                return bytes(kept[:cap]), True
            del kept[: len(kept) - cap]
            overflowed = True
    return bytes(kept), overflowed


async def sealed(
    command: Sequence[str],
    *,
    mounts: Sequence[Mount],
    env: dict[str, str],
    cwd: Path,
    seconds: float,
    scratch: Path,
    memory: int | None = None,
) -> Finished:
    """Run a command sealed (see the module), within its time and output caps.

    Every process it starts is killed when the time is up or its output
    passes MAX_OUTPUT.
    """
    started = time.monotonic()
    root = scratch / ".seal" / uuid4().hex
    root.mkdir(parents=True)
    chroot = shutil.which("chroot", path="/usr/sbin:/usr/bin:/sbin:/bin") or "chroot"
    spec = [
        part
        for kind, source, target in mounts
        for part in (kind, str(source), str(target))
    ]
    process = await asyncio.create_subprocess_exec(
        *UNSHARE,
        "/bin/sh",
        "-c",
        SEAL,
        "seal",
        str(root),
        chroot,
        *spec,
        "--",
        str(cwd),
        *command,
        cwd=scratch,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
        preexec_fn=_limits(int(seconds * 4) + 1, memory),
    )
    assert process.stdout is not None and process.stderr is not None
    out = asyncio.ensure_future(_read_capped(process.stdout, MAX_OUTPUT, False))
    err = asyncio.ensure_future(_read_capped(process.stderr, MAX_LOG, True))
    exited = asyncio.ensure_future(process.wait())
    pending = {out, err, exited}
    deadline = started + seconds
    timed_out = overflowed = False
    try:
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _kill(process.pid)
                break
            done, pending = await asyncio.wait(
                pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                timed_out = True
                _kill(process.pid)
                break
            if out in done and out.result()[1]:
                overflowed = True
                _kill(process.pid)
                break
        stdout, _ = await out
        stderr, _ = await err
        await exited
    except BaseException:
        _kill(process.pid)
        out.cancel()
        err.cancel()
        exited.cancel()
        await process.wait()
        raise
    finally:
        with contextlib.suppress(OSError):
            root.rmdir()
    return Finished(
        process.returncode,
        stdout,
        stderr,
        time.monotonic() - started,
        timed_out,
        overflowed,
    )


MAX_HOST_CALLS = 256


async def _maybe_handle_host_call(
    raw: bytes,
    stdin: asyncio.StreamWriter,
    host_call_handler,
    calls: int,
) -> tuple[bool, int]:
    if b'"call"' not in raw:
        return False, calls
    try:
        parsed = json.loads(raw)
    except ValueError:
        return False, calls
    if not isinstance(parsed, dict) or "call" not in parsed:
        return False, calls
    calls += 1
    if calls > MAX_HOST_CALLS:
        reply: dict[str, Any] = {
            "ok": False,
            "error": (
                f"Replay exceeded {MAX_HOST_CALLS} host model calls; "
                "increase stride or shorten the replay window."
            ),
            "retryable": False,
        }
    else:
        reply = await asyncio.to_thread(host_call_handler, parsed)
    stdin.write((json.dumps(reply) + "\n").encode("utf-8"))
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        await stdin.drain()
    return True, calls


async def sealed_interactive(
    command: Sequence[str],
    *,
    mounts: Sequence[Mount],
    env: dict[str, str],
    cwd: Path,
    seconds: float,
    scratch: Path,
    host_call_handler,
    memory: int | None = None,
) -> Finished:
    """Run a network-sealed command while servicing stdio JSON-RPC host calls.

    The sealed child keeps ``--net`` isolation; any stdout JSON line containing
    ``"call"`` is handled on the parent host and its JSON reply is written back
    to child stdin, while normal recording lines are accumulated into stdout.
    """
    started = time.monotonic()
    root = scratch / ".seal" / uuid4().hex
    root.mkdir(parents=True)
    chroot = shutil.which("chroot", path="/usr/sbin:/usr/bin:/sbin:/bin") or "chroot"
    spec = [
        part
        for kind, source, target in mounts
        for part in (kind, str(source), str(target))
    ]
    process = await asyncio.create_subprocess_exec(
        *UNSHARE,
        "/bin/sh",
        "-c",
        SEAL,
        "seal",
        str(root),
        chroot,
        *spec,
        "--",
        str(cwd),
        *command,
        cwd=scratch,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=16 * 1024 * 1024,
        start_new_session=True,
        preexec_fn=_limits(int(seconds * 4) + 1, memory),
    )
    assert (
        process.stdin is not None
        and process.stdout is not None
        and process.stderr is not None
    )
    err = asyncio.ensure_future(_read_capped(process.stderr, MAX_LOG, True))
    kept = bytearray()
    timed_out = overflowed = False
    calls = 0
    deadline = started + seconds
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _kill(process.pid)
                break
            try:
                raw = await asyncio.wait_for(
                    process.stdout.readline(), timeout=remaining
                )
            except TimeoutError:
                timed_out = True
                _kill(process.pid)
                break
            if not raw:
                break
            handled, calls = await _maybe_handle_host_call(
                raw, process.stdin, host_call_handler, calls
            )
            if handled:
                continue
            kept += raw
            if len(kept) > MAX_OUTPUT:
                overflowed = True
                _kill(process.pid)
                break
        with contextlib.suppress(OSError):
            process.stdin.close()
        stderr, _ = await err
        await process.wait()
    except BaseException:
        _kill(process.pid)
        err.cancel()
        await process.wait()
        raise
    finally:
        with contextlib.suppress(OSError):
            root.rmdir()
    return Finished(
        process.returncode,
        bytes(kept[:MAX_OUTPUT]),
        stderr,
        time.monotonic() - started,
        timed_out,
        overflowed,
    )


def _kill(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)


def _manifest(guest: Path, version: str) -> str:
    return f"""[package]
name = "{CRATE}"
edition = "2024"
version = "{version}"
publish = false

[lib]
crate-type = ["cdylib"]
path = "src/lib.rs"

[dependencies]
aberration-guest = {{ path = {json.dumps(str(guest))} }}
serde = {{ version = "1", default-features = false, features = ["derive", "alloc"] }}

[profile.release]
opt-level = "s"
panic = "abort"
debug = false

[workspace]
"""


@dataclass(frozen=True)
class Tools:
    toolchain: Path
    wasm_tools: Path
    registry: Path


def _find_tools() -> Tools:
    """The real toolchain behind rustup's proxies, which need no rustup inside."""
    cargo = shutil.which("cargo")
    wasm_tools = shutil.which("wasm-tools")
    if cargo is None or wasm_tools is None:
        missing = "cargo" if cargo is None else "wasm-tools"
        raise SandboxUnavailable(
            f"This server cannot build components: {missing} is not installed."
        )
    real = Path(cargo).resolve()
    if shutil.which("rustup"):
        found = subprocess.run(
            ["rustup", "which", "cargo"], capture_output=True, text=True, check=False
        )
        if found.returncode == 0:
            real = Path(found.stdout.strip()).resolve()
    home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    return Tools(real.parent.parent, Path(wasm_tools).resolve(), home / "registry")


class Sandbox:
    """The server's one build directory and the host that replays."""

    def __init__(self, settings: ComponentSettings):
        self.settings = settings
        self._lock = asyncio.Lock()
        self._tools: Tools | None = None

    def wit(self) -> str | None:
        """The contract every component meets, as WIT."""
        root = self.settings.COMPONENTS_DIR
        path = root / "wit" / "component.wit" if root else None
        return path.read_text() if path and path.is_file() else None

    def _env(self) -> dict[str, str]:
        assert self._tools and self.settings.COMPONENT_BUILD_DIR
        return {
            "PATH": f"{self._tools.toolchain / 'bin'}:{self._tools.wasm_tools.parent}"
            ":/usr/bin:/bin",
            "HOME": str(self.settings.COMPONENT_BUILD_DIR),
            "CARGO_HOME": str(self.settings.COMPONENT_BUILD_DIR / "cargo-home"),
            "CARGO_NET_OFFLINE": "true",
            "CARGO_TERM_COLOR": "never",
            "CARGO_INCREMENTAL": "0",
        }

    def _mounts(self) -> list[Mount]:
        """What a sealed process sees: the system, the tools, the build directory."""
        assert self._tools
        settings = self.settings
        assert settings.COMPONENTS_DIR and settings.COMPONENT_BUILD_DIR
        assert settings.COMPONENT_HOST
        build = settings.COMPONENT_BUILD_DIR
        system: list[Mount] = [("ro", Path("/usr"), Path("/usr"))]
        for name in ("bin", "lib", "lib64", "sbin"):
            path = Path("/") / name
            if path.is_symlink():
                system.append(("link", path, path))
            elif path.is_dir():
                system.append(("ro", path, path))
        # Compilers and linkers are often symlinks through /etc/alternatives.
        if Path("/etc/alternatives").is_dir():
            system.append(("ro", Path("/etc/alternatives"), Path("/etc/alternatives")))
        devices: list[Mount] = [
            ("rw", Path("/dev") / name, Path("/dev") / name)
            for name in ("null", "zero", "urandom")
        ]
        host = settings.COMPONENT_HOST.resolve()
        return [
            *system,
            *devices,
            ("ro", self._tools.toolchain, self._tools.toolchain),
            ("ro", self._tools.wasm_tools, self._tools.wasm_tools),
            ("ro", host, host),
            ("rw", build, build),
            ("ro", self._tools.registry, build / "cargo-home" / "registry"),
            ("ro", settings.COMPONENTS_DIR, settings.COMPONENTS_DIR),
        ]

    async def _sealed(
        self,
        command: Sequence[str],
        cwd: Path,
        seconds: float,
        memory: int | None = None,
    ) -> Finished:
        assert self.settings.COMPONENT_BUILD_DIR
        return await sealed(
            command,
            mounts=self._mounts(),
            env=self._env(),
            cwd=cwd,
            seconds=seconds,
            scratch=self.settings.COMPONENT_BUILD_DIR,
            memory=memory,
        )

    async def _sealed_interactive(
        self,
        command: Sequence[str],
        cwd: Path,
        seconds: float,
        host_call_handler,
        memory: int | None = None,
    ) -> Finished:
        assert self.settings.COMPONENT_BUILD_DIR
        return await sealed_interactive(
            command,
            mounts=self._mounts(),
            env=self._env(),
            cwd=cwd,
            seconds=seconds,
            scratch=self.settings.COMPONENT_BUILD_DIR,
            host_call_handler=host_call_handler,
            memory=memory,
        )

    async def ready(self) -> None:
        """Raise SandboxUnavailable unless builds can run, sealed, here."""
        if self._tools is not None:
            return
        settings = self.settings
        missing = [
            name
            for name, value in (
                ("COMPONENTS_DIR", settings.COMPONENTS_DIR),
                ("COMPONENT_BUILD_DIR", settings.COMPONENT_BUILD_DIR),
                ("COMPONENT_HOST", settings.COMPONENT_HOST),
            )
            if value is None
        ]
        if missing:
            raise SandboxUnavailable(
                "This server does not build components: "
                f"{', '.join(missing)} is not set. Ask your operator."
            )
        if shutil.which("unshare") is None:
            raise SandboxUnavailable(
                "This server cannot build components: unshare is not installed."
            )
        tools = _find_tools()
        assert settings.COMPONENT_BUILD_DIR is not None
        (settings.COMPONENT_BUILD_DIR / "cargo-home" / "registry").mkdir(
            parents=True, exist_ok=True
        )
        self._tools = tools
        probe = await self._sealed(["true"], settings.COMPONENT_BUILD_DIR, 10)
        if probe.code != 0:
            self._tools = None
            raise SandboxUnavailable(
                "This server cannot seal a build (user and mount namespaces are "
                "not allowed here), so it builds no components."
            )

    async def build(self, source: str, version: str) -> Built:
        """Compile a draft; the log holds the compiler's messages."""
        found = problems(source)
        if found:
            return Built(False, "\n".join(str(problem) for problem in found), 0.0)
        await self.ready()
        settings = self.settings
        assert settings.COMPONENTS_DIR and settings.COMPONENT_BUILD_DIR
        assert settings.COMPONENT_HOST
        root = settings.COMPONENT_BUILD_DIR
        crate = root / CRATE
        target = root / "target"
        out = root / "out" / f"{CRATE}.wasm"
        async with self._lock, _locked(root / "build.lock"):
            started = time.monotonic()
            (crate / "src").mkdir(parents=True, exist_ok=True)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.unlink(missing_ok=True)
            (crate / "Cargo.toml").write_text(
                _manifest(settings.COMPONENTS_DIR / "guest", version)
            )
            lock = crate / "Cargo.lock"
            if not lock.exists():
                shutil.copyfile(settings.COMPONENTS_DIR / "Cargo.lock", lock)
            (crate / "src" / "lib.rs").write_text(source)
            left = settings.COMPONENT_BUILD_SECONDS
            compiled = await self._sealed(
                [
                    "cargo",
                    "build",
                    "--release",
                    "--offline",
                    "--quiet",
                    "--message-format",
                    "short",
                    "--target",
                    "wasm32-unknown-unknown",
                    "--target-dir",
                    str(target),
                    "--manifest-path",
                    str(crate / "Cargo.toml"),
                ],
                crate,
                left,
                settings.COMPONENT_BUILD_MEMORY_MB << 20,
            )
            log = _log(compiled.stderr)
            if compiled.timed_out:
                return Built(False, f"The build took longer than {left:.0f} s.", left)
            if compiled.code != 0:
                return Built(False, log or "The build failed.", compiled.seconds)
            module = target / "wasm32-unknown-unknown" / "release" / f"{CRATE}.wasm"
            wrapped = await self._sealed(
                ["wasm-tools", "component", "new", str(module), "-o", str(out)],
                crate,
                max(left - compiled.seconds, 5),
                settings.COMPONENT_BUILD_MEMORY_MB << 20,
            )
            if wrapped.code != 0 or not out.is_file():
                reason = (
                    f"The build took longer than {left:.0f} s."
                    if wrapped.timed_out
                    else _log(wrapped.stderr) or "The module is not a component."
                )
                return Built(False, reason, time.monotonic() - started)
            wasm = out.read_bytes()
            if len(wasm) > MAX_WASM:
                return Built(
                    False,
                    f"The component is {len(wasm)} bytes; at most {MAX_WASM} fit.",
                    time.monotonic() - started,
                )
            described = await self._sealed(
                [str(settings.COMPONENT_HOST.resolve()), "describe", str(out)],
                crate,
                10,
            )
            seconds = time.monotonic() - started
            if described.code != 0 or described.overflowed:
                reason = (
                    "Describing the component took longer than 10 s."
                    if described.timed_out
                    else _log(described.stderr)
                    or "The component does not describe itself."
                )
                return Built(False, reason, seconds)
            card = json.loads(described.stdout)
            if said := card_problems(card):
                return Built(False, "The card is refused: " + "; ".join(said), seconds)
            if card.get("version") != version:
                return Built(
                    False,
                    f"The card says version {card.get('version')!r}; the library "
                    f'gives this draft {version!r}. Use env!("CARGO_PKG_VERSION").',
                    seconds,
                )
            return Built(True, log, seconds, wasm, card)

    async def replay(
        self,
        wasm: bytes,
        csv: str,
        settings: dict[str, Any],
        fuel: int,
    ) -> Ran:
        """Replay readings through a built component, with fuel per tick."""
        await self.ready()
        assert self.settings.COMPONENT_BUILD_DIR and self.settings.COMPONENT_HOST
        work = self.settings.COMPONENT_BUILD_DIR / "replays" / uuid4().hex
        work.mkdir(parents=True)
        try:
            (work / "component.wasm").write_bytes(wasm)
            (work / "readings.csv").write_text(csv)
            finished = await self._sealed(
                [
                    str(self.settings.COMPONENT_HOST.resolve()),
                    "replay",
                    str(work / "component.wasm"),
                    str(work / "readings.csv"),
                    "--settings",
                    json.dumps(settings),
                    "--fuel",
                    str(fuel),
                    "--fuel-per-tick",
                ],
                work,
                self.settings.COMPONENT_REPLAY_SECONDS,
            )
        finally:
            shutil.rmtree(work, ignore_errors=True)
        ran = Ran(seconds=finished.seconds)
        for raw in finished.stdout.splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict):
                ran.lines.append(line)
        if finished.overflowed:
            ran.failure = (
                f"The replay wrote more than {MAX_OUTPUT >> 20} MiB and was stopped: "
                "keep event reasons short."
            )
        elif finished.timed_out:
            ran.failure = (
                "The replay took longer than "
                f"{self.settings.COMPONENT_REPLAY_SECONDS:.0f} s and was stopped."
            )
        elif finished.code != 0:
            said = _log(finished.stderr).splitlines()
            ran.failure = said[-1] if said else "The replay stopped without a reason."
        return ran

    async def replay_graph(
        self,
        graph: dict[str, Any],
        artifacts: dict[str, bytes],
        csv: str,
        fuel: int,
        *,
        host_call_handler=None,
    ) -> Ran:
        """Replay readings through a pinned multi-node component graph."""
        await self.ready()
        assert self.settings.COMPONENT_BUILD_DIR and self.settings.COMPONENT_HOST
        work = self.settings.COMPONENT_BUILD_DIR / "replays" / uuid4().hex
        library_dir = work / "library"
        library_dir.mkdir(parents=True)
        try:
            for name, wasm in artifacts.items():
                (library_dir / f"{name}.wasm").write_bytes(wasm)
            (work / "graph.json").write_text(json.dumps(graph))
            (work / "readings.csv").write_text(csv)
            cmd = [
                str(self.settings.COMPONENT_HOST.resolve()),
                "record",
                str(work / "graph.json"),
                str(work / "readings.csv"),
                "--library",
                str(library_dir),
                "--fuel",
                str(fuel),
            ]
            if host_call_handler is not None:
                cmd.append("--host-calls")
                finished = await self._sealed_interactive(
                    cmd,
                    work,
                    self.settings.COMPONENT_REPLAY_SECONDS,
                    host_call_handler,
                )
            else:
                finished = await self._sealed(
                    cmd,
                    work,
                    self.settings.COMPONENT_REPLAY_SECONDS,
                )
        finally:
            shutil.rmtree(work, ignore_errors=True)
        ran = Ran(seconds=finished.seconds)
        for raw in finished.stdout.splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict):
                ran.lines.append(line)
        if finished.overflowed:
            ran.failure = (
                f"The replay wrote more than {MAX_OUTPUT >> 20} MiB and was stopped: "
                "replay a shorter window or keep event reasons short."
            )
        elif finished.timed_out:
            ran.failure = (
                "The replay took longer than "
                f"{self.settings.COMPONENT_REPLAY_SECONDS:.0f} s and was stopped."
            )
        elif finished.code != 0:
            said = _log(finished.stderr).splitlines()
            ran.failure = said[-1] if said else "The replay stopped without a reason."
        return ran


@contextlib.asynccontextmanager
async def _locked(path: Path):
    """Hold a lock on path, so processes sharing a build directory take turns."""
    with path.open("a") as handle:
        await asyncio.to_thread(fcntl.flock, handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _log(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace").strip()
    return text[-MAX_LOG:]


@lru_cache(maxsize=1)
def get_sandbox() -> Sandbox:
    return Sandbox(get_component_settings())
