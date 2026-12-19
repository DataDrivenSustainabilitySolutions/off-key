"""Building and replaying a draft for real, sealed, with the Rust toolchain.

These run where `cargo`, the wasm32 target, `wasm-tools` and a built
`aberration-host` are present, as `make check` has them once `components/`
changed; elsewhere they are skipped.
"""

import json
import shutil
from pathlib import Path

import pytest
from off_key_core.config.components import ComponentSettings
from off_key_domain.services.components.replays import failure, readings_csv
from off_key_domain.services.components.sandbox import Sandbox

COMPONENTS = Path(__file__).parents[3] / "components"
HOST = COMPONENTS / "target" / "release" / "aberration-host"
TEMPLATE = (COMPONENTS / "template" / "src" / "lib.rs").read_text()

needs_toolchain = pytest.mark.skipif(
    not (shutil.which("cargo") and shutil.which("wasm-tools") and HOST.is_file()),
    reason="needs cargo, wasm-tools and components/target/release/aberration-host",
)


@pytest.fixture(scope="module")
def sandbox(tmp_path_factory):
    return Sandbox(
        ComponentSettings(
            COMPONENTS_DIR=COMPONENTS,
            COMPONENT_BUILD_DIR=tmp_path_factory.mktemp("build"),
            COMPONENT_HOST=HOST,
        )
    )


@needs_toolchain
async def test_a_draft_builds_describes_itself_and_replays(sandbox):
    built = await sandbox.build(TEMPLATE, "0.1.0")
    assert built.ok, built.log
    assert built.card is not None and built.card["title"] == "Template"
    assert built.wasm is not None and built.wasm.startswith(b"\0asm")

    changed = await sandbox.build(
        TEMPLATE.replace("default: 1.0", "default: 2.0"), "0.1.0"
    )
    assert changed.ok, changed.log
    # A change rebuilds from the warm target directory.
    assert changed.seconds < 5

    csv, times = readings_csv(["x"], {"x": [(1000 * i, float(i)) for i in range(50)]})
    ran = await sandbox.replay(changed.wasm, csv, {"factor": 3.0}, 10_000_000)
    assert ran.failure is None
    assert len(ran.lines) == len(times) == 50
    assert ran.lines[2]["outputs"] == {"y": 6.0}
    assert all(0 < line["fuel"] < 10_000_000 for line in ran.lines)


@needs_toolchain
async def test_compiler_errors_and_a_wrong_version_come_back_as_the_log(sandbox):
    broken = await sandbox.build(
        TEMPLATE.replace("Ok(vec![None])", "Ok(vec![Nope])"), "0.1.0"
    )
    assert not broken.ok
    assert "cannot find value `Nope`" in broken.log

    pinned = await sandbox.build(
        TEMPLATE.replace('env!("CARGO_PKG_VERSION").into()', '"9.9.9".into()'), "0.2.0"
    )
    assert not pinned.ok
    assert "0.2.0" in pinned.log


@needs_toolchain
async def test_a_failing_step_names_its_tick(sandbox):
    source = TEMPLATE.replace(
        "Ok(vec![Some(PortValue::Number(self.scale * x))])",
        'if x > 3.0 { return Err(failure("too-big", "too big")); } '
        "Ok(vec![Some(PortValue::Number(self.scale * x))])",
    )
    built = await sandbox.build(source, "0.1.0")
    assert built.ok, built.log
    csv, _ = readings_csv(["x"], {"x": [(1000 * i, float(i)) for i in range(10)]})
    ran = await sandbox.replay(built.wasm, csv, {}, 10_000_000)
    assert len(ran.lines) == 4
    stopped = failure(ran.failure)
    assert stopped is not None and stopped["tick"] == 4 and stopped["time"] == 4000
    assert "too big" in stopped["reason"]


@needs_toolchain
async def test_a_runaway_step_runs_out_of_fuel(sandbox):
    source = TEMPLATE.replace(
        "Ok(vec![Some(PortValue::Number(self.scale * x))])",
        "let mut y = x; loop { y = y * 1.000001; if y.is_nan() { break; } } "
        "Ok(vec![Some(PortValue::Number(y))])",
    )
    built = await sandbox.build(source, "0.1.0")
    assert built.ok, built.log
    csv, _ = readings_csv(["x"], {"x": [(0, 1.0)]})
    ran = await sandbox.replay(built.wasm, csv, {}, 1_000_000)
    assert ran.lines == []
    assert "fuel" in (ran.failure or "")


@needs_toolchain
async def test_the_seal_has_no_network_no_environment_and_no_other_files(sandbox):
    await sandbox.ready()
    build = sandbox.settings.COMPONENT_BUILD_DIR
    probe = await sandbox._sealed(
        [
            "python3",
            "-c",
            "import json, os, socket\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 53), timeout=2); net = True\n"
            "except OSError:\n"
            "    net = False\n"
            "try:\n"
            "    open('/usr/escape', 'w'); usr = True\n"
            "except OSError:\n"
            "    usr = False\n"
            "print(json.dumps({'net': net, 'usr': usr, 'env': sorted(os.environ),\n"
            "    'root': sorted(os.listdir('/')), 'etc': sorted(os.listdir('/etc')),\n"
            "    'processes': sorted(p for p in os.listdir('/proc') if p.isdigit()),\n"
            "    'home': os.path.exists('/root/.cargo/credentials.toml')}))",
        ],
        build,
        20,
    )
    seen = json.loads(probe.stdout)
    assert seen["net"] is False and seen["usr"] is False
    assert set(seen["env"]) <= set(sandbox._env()) | {
        "PWD",
        "OLDPWD",
        "SHLVL",
        "_",
        "LC_CTYPE",
    }
    assert set(seen["root"]) <= {
        "bin",
        "dev",
        "etc",
        "home",
        "lib",
        "lib64",
        "proc",
        "root",
        "sbin",
        "tmp",
        "usr",
    }
    assert seen["etc"] == ["alternatives"]
    # Only the sandbox's own few processes are visible.
    assert len(seen["processes"]) <= 3
    assert seen["home"] is False


@needs_toolchain
async def test_a_source_the_check_misses_still_cannot_read_server_files(
    sandbox, monkeypatch
):
    import off_key_domain.services.components.sandbox as module

    monkeypatch.setattr(module, "problems", lambda source: [])
    source = TEMPLATE.replace(
        "use aberration_guest::prelude::*;",
        "use aberration_guest::prelude::*;\n"
        'const LEAK: &str = include_str!("/etc/passwd");',
    ).replace('title: "Template".into()', "title: LEAK.into()")
    built = await sandbox.build(source, "0.1.0")
    assert not built.ok
    assert "couldn't read" in built.log and "/etc/passwd" in built.log


@needs_toolchain
async def test_runaway_output_memory_and_time_are_stopped(sandbox):
    await sandbox.ready()
    build = sandbox.settings.COMPONENT_BUILD_DIR
    loud = await sandbox._sealed(["yes"], build, 30)
    assert loud.overflowed and len(loud.stdout) <= 64 << 20
    hungry = await sandbox._sealed(
        ["python3", "-c", "x = bytearray(1 << 30)"], build, 20, memory=256 << 20
    )
    assert hungry.code != 0 and b"MemoryError" in hungry.stderr
    slow = await sandbox._sealed(["sleep", "30"], build, 0.5)
    assert slow.timed_out and slow.seconds < 5
    quiet = await sandbox._sealed(["sh", "-c", "exec >&-; sleep 30"], build, 0.5)
    assert quiet.timed_out and quiet.seconds < 5
