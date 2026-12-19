"""The composer's fixtures: a library of real component builds, a graph and its replay recording.

`python3 fixtures/composer.py` builds the built-in and agent components, describes each one,
and writes into frontend/src/features/composer/fixtures/:

- library.json: one entry per component (card, digest of its .wasm, author, source);
- oven.graph.json: a graph in the aberration.graph/1 format;
- oven.recording.jsonl: that graph replayed on made-up oven readings, in the
  aberration.recording/1 format;

and into frontend/src/features/composer/builds/ each component transpiled by jco, which is what the
composer runs to replay a graph in the browser, with manifest.json naming each one's digest.

The graph host is not built yet, so this replays each node with the single-component host,
one instance per feature, and stitches the outputs into one recording.
"""

import csv
import hashlib
import io
import json
import math
import random
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
COMPONENTS = HERE.parent
OUT = COMPONENTS.parent / "frontend" / "src" / "features" / "composer" / "fixtures"
BROWSER = COMPONENTS.parent / "frontend" / "src" / "features" / "composer" / "builds"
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
        [str(a) for a in args], check=True, capture_output=True, text=True, input=stdin
    ).stdout


def library():
    entries = []
    for crate in CRATES:
        name = crate.split("/")[1]
        run(TOOL, "build", COMPONENTS / crate)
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


def transpile(entries):
    """Each component as jco transpiles it for the browser: JavaScript glue and its core modules."""
    if not JCO.exists():
        raise SystemExit(
            "Run npm ci in components/browser first: the browser bundles need jco."
        )
    shutil.rmtree(BROWSER, ignore_errors=True)
    manifest = {}
    for entry in entries:
        name = entry["component"].split("@")[0]
        out = BROWSER / entry["component"]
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
    (BROWSER / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def readings():
    rng = random.Random(11)
    zones, exhaust = [], []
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
        zones.append(row)
        drift = 0.006 * (i - 500) if i >= 500 else 0
        exhaust.append(round(62 + drift + rng.gauss(0, 0.4), 3))
    return zones, exhaust


def replay(component, column, settings):
    """One instance of a component on one column, as a list of output dicts per tick."""
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(["time", "x"])
    for i, x in enumerate(column):
        writer.writerow([START + 1000 * i, "" if x is None else repr(x)])
    out = run(
        TOOL,
        "replay",
        component,
        "/dev/stdin",
        "--settings",
        json.dumps(settings),
        stdin=text.getvalue(),
    )
    return [json.loads(line)["outputs"] for line in out.splitlines()]


def number(value):
    """A port value in the recording's spelling: an integral float as an integer, like JSON.stringify."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: number(item) for key, item in value.items()}
    if isinstance(value, list):
        return [number(item) for item in value]
    return value


def main():
    entries = library()
    transpile(entries)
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
    zones, exhaust = readings()
    columns = list(zip(*zones))
    smooth = [replay("rolling-mean", column, nodes[0][2]) for column in columns]
    means = [[tick["mean"] for tick in instance] for instance in smooth]
    spike = [replay("zscore-rule", column, nodes[1][2]) for column in means]
    drift = replay("cusum-drift", exhaust, nodes[2][2])
    strange = replay("mad-score", exhaust, nodes[3][2])

    graph = number(graph)
    canonical = json.dumps(
        graph, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    header = {
        "format": "aberration.recording/1",
        "graph": "sha256:" + hashlib.sha256(canonical.encode()).hexdigest(),
        "host": "0.1.0",
        "from": START,
        "to": START + 1000 * (TICKS - 1),
        "ticks": TICKS,
        "every": 250,
    }
    lines = [header]
    for i in range(TICKS):
        lines.append(
            {
                "time": START + 1000 * i,
                "ports": number(
                    {
                        "zones": list(zones[i]),
                        "exhaust": exhaust[i],
                        "smooth.mean": [instance[i]["mean"] for instance in smooth],
                        "spike.fired": [instance[i]["fired"] for instance in spike],
                        "drift.drift": drift[i]["drift"],
                        "strange.score": strange[i]["score"],
                    }
                ),
            }
        )
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "library.json").write_text(
        json.dumps(entries, indent=2, ensure_ascii=False) + "\n"
    )
    (OUT / "oven.graph.json").write_text(json.dumps(graph, indent=2) + "\n")
    (OUT / "oven.recording.jsonl").write_text(
        "".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines)
    )


if __name__ == "__main__":
    main()
