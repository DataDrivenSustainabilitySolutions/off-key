#!/usr/bin/env python3
"""Build the static Cloudflare Pages bundle for the published documentation."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

DOCS_HEADERS = """/*
  X-Content-Type-Options: nosniff
  Cache-Control: no-cache

/*.md
  Content-Type: text/markdown; charset=utf-8
"""


def build_docs(output: Path) -> Path:
    if output.exists():
        shutil.rmtree(output)

    subprocess.run(
        ["zensical", "build", "--clean", "--strict"],
        cwd=ROOT,
        check=True,
    )
    built_site = ROOT / "site"
    shutil.copytree(built_site, output)

    subprocess.run(
        [sys.executable, str(ROOT / "dev/docs/llms.py"), str(output)],
        cwd=ROOT,
        check=True,
    )
    (output / "_headers").write_text(DOCS_HEADERS, encoding="utf-8")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist/docs")
    args = parser.parse_args()
    built = build_docs(args.out)
    print(f"Built Cloudflare Pages docs bundle in {built}")


if __name__ == "__main__":
    main()
