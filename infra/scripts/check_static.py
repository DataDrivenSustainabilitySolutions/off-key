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

    for docs_url, demo_url in (
        ("https://docs.aberration.app", "https://demo.aberration.app"),
        ("", ""),
    ):
        with tempfile.TemporaryDirectory() as directory:
            out = builder.build_landing(
                Path(directory) / "landing", docs_url=docs_url, demo_url=demo_url
            )
            html = (out / "index.html").read_text(encoding="utf-8")
            for required in (
                "index.html",
                "index.md",
                "llms.txt",
                "_headers",
                "_redirects",
                "functions/index.js",
                "wordmark-white.svg",
                "favicon.svg",
                "fonts/OFL.txt",
            ):
                content = (out / required).read_text(encoding="utf-8")
                if not content.strip():
                    raise ValueError(f"Empty static output: {required}")
            for icon, signature in (
                ("favicon.ico", b"\0\0\1\0"),
                ("apple-touch-icon.png", b"\x89PNG"),
            ):
                if not (out / icon).read_bytes().startswith(signature):
                    raise ValueError(f"Invalid static icon: {icon}")
            images = re.findall(r'<img\b[^>]*src="/assets/([^"]+)"', html)
            products = {a["file"] for a in assets if a["name"].startswith("product_")}
            if not products.issubset(images):
                raise ValueError("Missing product screenshot")
            photos = [image for image in images if image not in products]
            manifest = [a["file"] for a in assets if a["name"].startswith("hero_")]
            if not photos or [f for f in manifest if f in photos] != photos:
                raise ValueError("Hero photographs do not match the image manifest")
            for asset in assets:
                data = (out / "assets" / asset["file"]).read_bytes()
                if asset["type"] == "image/jpeg":
                    valid = data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")
                else:
                    valid = data[:4] == b"RIFF" and data[8:12] == b"WEBP"
                if not valid:
                    raise ValueError(f"Invalid landing image: {asset['file']}")
            fonts = re.findall(r'url\("/(fonts/[^"]+\.woff2)"\)', html)
            if not fonts or any((out / f).read_bytes()[:4] != b"wOF2" for f in fonts):
                raise ValueError("Missing or invalid landing font")
            if ('/sources"' in html) != bool(demo_url) or (
                '/user-guide/monitoring/"' in html
            ) != bool(docs_url):
                raise ValueError("Incorrect optional demo or documentation link")
            redirects = (out / "_redirects").read_text(encoding="utf-8")
            if "/login https://dashboard.aberration.app/login 301" not in redirects:
                raise ValueError("Missing legacy app redirect in _redirects")
            headers = (out / "_headers").read_text(encoding="utf-8")
            if (
                "Content-Security-Policy:" not in headers
                or "font-src 'self'" not in headers
                or "Vary: Accept" not in headers
            ):
                raise ValueError("Missing required security or negotiation headers")
    print(
        "Cloudflare Pages landing bundle, links, redirects, headers and assets verified."
    )


if __name__ == "__main__":
    main()
