"""Build the released components, browser library and replay fixtures together.

`python3 fixtures/composer.py` builds the built-in and agent components, describes each one,
and writes into frontend/src/features/composer/fixtures/:

- library.json: one entry per component (card, digest of its .wasm, author, source);
- oven.graph.json: a graph in the aberration.graph/1 format;
- oven.recording.jsonl: that graph replayed on made-up oven readings, in the
  aberration.recording/1 format;

and into frontend/src/features/composer/builds/ each component transpiled by jco, which is what the
composer runs to replay a graph in the browser, with manifest.json naming each one's digest.

Only the built-in crates go into components/release for the core and RADAR images.
Use --check to reproduce the files without changing the checkout.
"""

import argparse
import csv
import hashlib
import io
import json
import math
import random
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
COMPONENTS = HERE.parent
COMPOSER = COMPONENTS.parent / "frontend/src/features/composer"
TOOL = COMPONENTS / "component"
JCO = COMPONENTS / "browser" / "node_modules" / ".bin" / "jco"

AUTHORS = {
    "builtin": {"kind": "member", "name": "Aberration"},
    "agent/cusum-drift": {"kind": "agent", "name": "Trial agent 2"},
    "agent/mad-score": {"kind": "agent", "name": "Trial agent 6"},
}
CRATES = [
    "builtin/rolling-mean",
    "builtin/zscore-rule",
    "agent/cusum-drift",
    "agent/mad-score",
]
TICKS = 1000
START = 1_766_000_000_000


def run(*args, stdin=None):
    return subprocess.run(
        [str(a) for a in args],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        input=stdin,
    ).stdout


def library():
    entries = []
    for crate in CRATES:
        name = crate.split("/")[1]
        wasm = (COMPONENTS / "dist" / f"{name}.wasm").read_bytes()
        card = json.loads(run(TOOL, "describe", name))
        source = f"components/{crate}/src/lib.rs"
        entries.append(
            {
                "component": f"{name}@{card['version']}",
                "digest": "sha256:" + hashlib.sha256(wasm).hexdigest(),
                "card": card,
                "author": AUTHORS.get(crate, AUTHORS["builtin"]),
                "builtIn": crate.startswith("builtin/"),
                "source": {
                    "path": source,
                    "text": (COMPONENTS.parent / source).read_text(),
                },
            }
        )
    return entries


def transpile(entries, browser):
    """Each component as jco transpiles it for the browser: JavaScript glue and its core modules."""
    if not JCO.exists():
        raise SystemExit(
            "Run npm ci in components/browser first: the browser bundles need jco."
        )
    manifest = {}
    for entry in entries:
        name = entry["component"].split("@")[0]
        out = browser / entry["component"]
        run(
            JCO,
            "transpile",
            COMPONENTS / "dist" / f"{name}.wasm",
            "-o",
            out,
            "--name",
            name,
            "--quiet",
            "--instantiation",
            "async",
            "--no-nodejs-compat",
            "--minify",
        )
        shutil.rmtree(out / "interfaces")
        (out / f"{name}.d.ts").unlink()
        glue = out / f"{name}.js"
        glue.write_text(glue.read_text().rstrip("\n") + "\n")
        manifest[entry["component"]] = {
            "digest": entry["digest"],
            "module": f"{name}.js",
        }
    (browser / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def readings():
    rng = random.Random(11)
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(["time", "zones[0]", "zones[1]", "zones[2]", "exhaust"])
    for i in range(TICKS):
        wave = 1.5 * math.sin(i / 90)
        row = []
        for zone in range(3):
            x = 180 + 4 * zone + wave + rng.gauss(0, 0.3)
            if zone == 1 and i == 700:
                x += 6
            if zone == 2 and i >= 820:
                x += 3
            row.append(None if zone == 0 and 400 <= i < 408 else round(x, 3))
        drift = 0.006 * (i - 500) if i >= 500 else 0
        exhaust = round(62 + drift + rng.gauss(0, 0.4), 3)
        writer.writerow([START + 1000 * i, *row, exhaust])
    return text.getvalue()


def generate(release, browser, fixtures):
    release.mkdir()
    for crate in sorted((COMPONENTS / "builtin").glob("*/Cargo.toml")):
        run(TOOL, "build", crate.parent)
        shutil.copyfile(
            COMPONENTS / "dist" / f"{crate.parent.name}.wasm",
            release / f"{crate.parent.name}.wasm",
        )
    for crate in CRATES:
        if crate.startswith("agent/"):
            run(TOOL, "build", COMPONENTS / crate)
    entries = library()
    transpile(entries, browser)
    by_name = {entry["component"].split("@")[0]: entry for entry in entries}
    reading = lambda entity: {
        "source": "oven-1",
        "entity": entity,
        "field": "temperature",
    }
    nodes = [
        ("smooth", "rolling-mean", {"size": 10}),
        ("spike", "zscore-rule", {"size": 30, "threshold": 4, "direction": "both"}),
        ("drift", "cusum-drift", {"warm_up": 120, "k": 0.5, "h": 40}),
        ("strange", "mad-score", {"size": 50}),
    ]
    graph = {
        "format": "aberration.graph/1",
        "title": "Oven zones and exhaust",
        "inputs": [
            {"id": "zones", "readings": [reading(f"zone-{n}") for n in (1, 2, 3)]},
            {"id": "exhaust", "reading": reading("exhaust")},
        ],
        "nodes": [
            {
                "id": id,
                "component": by_name[name]["component"],
                "digest": by_name[name]["digest"],
                "settings": settings,
            }
            for id, name, settings in nodes
        ],
        "wires": [
            {"from": "zones", "to": "smooth.x"},
            {"from": "smooth.mean", "to": "spike.x"},
            {"from": "exhaust", "to": "drift.x"},
            {"from": "exhaust", "to": "strange.x"},
        ],
    }
    fixtures.mkdir()
    (fixtures / "library.json").write_text(
        json.dumps(entries, indent=2, ensure_ascii=False) + "\n"
    )
    graph_path = fixtures / "oven.graph.json"
    graph_path.write_text(json.dumps(graph, indent=2) + "\n")
    recorded = run(TOOL, "record", graph_path, "/dev/stdin", stdin=readings())
    (fixtures / "oven.recording.jsonl").write_text(recorded)


def files(directory):
    return {
        p.relative_to(directory): p.read_bytes()
        for p in directory.rglob("*")
        if p.is_file()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    outputs = [COMPONENTS / "release", COMPOSER / "builds", COMPOSER / "fixtures"]
    with TemporaryDirectory() as tmp:
        generate(*(Path(tmp) / path.name for path in outputs))
        for path in outputs:
            generated = Path(tmp) / path.name
            if args.check:
                if files(path) != files(generated):
                    raise SystemExit(
                        f"{path} is out of date. Run python3 components/fixtures/composer.py."
                    )
            else:
                shutil.copytree(generated, path, dirs_exist_ok=True)


if __name__ == "__main__":
    main()
