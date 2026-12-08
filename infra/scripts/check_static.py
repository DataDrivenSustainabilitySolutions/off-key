"""Validate Cloudflare Pages static site builds without starting the application."""

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]


def _load_landing_builder():
    spec = importlib.util.spec_from_file_location(
        "landing_build", PROJECT / "sites/landing/build.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    for export in ("assets/brand/export.py", "assets/landing/export.py"):
        subprocess.run([sys.executable, PROJECT / export, "--check"], check=True)

    builder = _load_landing_builder()
    assets = json.loads((PROJECT / "sites/landing/landing-assets.json").read_text())

    for docs_url in ("https://docs.aberration.app", ""):
        with tempfile.TemporaryDirectory() as directory:
            out = builder.build_landing(Path(directory) / "landing", docs_url=docs_url)
            html = (out / "index.html").read_text(encoding="utf-8")
            for required in (
                "index.html",
                "index.md",
                "llms.txt",
                "_headers",
                "_redirects",
                "functions/index.js",
            ):
                content = (out / required).read_text(encoding="utf-8")
                if not content.strip():
                    raise ValueError(f"Empty static output: {required}")
            images = re.findall(r'<img\b[^>]*src="/assets/([^"]+)"', html)
            manifest = [asset["file"] for asset in assets]
            if not images or [f for f in manifest if f in images] != images:
                raise ValueError("Hero photographs do not match the image manifest")
            for asset in assets:
                data = (out / "assets" / asset["file"]).read_bytes()
                if asset["type"] == "image/jpeg":
                    valid = data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")
                else:
                    valid = data[:4] == b"RIFF" and data[8:12] == b"WEBP"
                if not valid:
                    raise ValueError(f"Invalid hero image: {asset['file']}")
            redirects = (out / "_redirects").read_text(encoding="utf-8")
            if "/login https://dashboard.aberration.app/login 301" not in redirects:
                raise ValueError("Missing legacy app redirect in _redirects")
            headers = (out / "_headers").read_text(encoding="utf-8")
            if (
                "Content-Security-Policy:" not in headers
                or "Vary: Accept" not in headers
            ):
                raise ValueError("Missing required security or negotiation headers")
    print(
        "Cloudflare Pages landing bundle, redirects, headers and hero assets verified."
    )


if __name__ == "__main__":
    main()
