#!/usr/bin/env python3
"""Build the static Cloudflare Pages bundle for the public landing site."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[2]
LANDING_DIR = Path(__file__).resolve().parent
ASSETS_DIR = ROOT / "assets/landing"

LEGACY_APP_PREFIXES = (
    "login",
    "register",
    "verify",
    "forgot-password",
    "reset-password",
    "details",
    "monitoring",
    "services",
    "favourites",
    "account",
    "anomalies",
)

HEADERS_TEMPLATE = """/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: no-referrer
  Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; font-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'

/
  Vary: Accept
  Link: </index.md>; rel="alternate"; type="text/markdown", </llms.txt>; rel="describedby"; type="text/plain"

/index.md
  Content-Type: text/markdown; charset=utf-8

/llms.txt
  Content-Type: text/plain; charset=utf-8

/assets/*
  Cache-Control: public, max-age=31536000, immutable
"""

INDEX_FUNCTION = """// Content negotiation for `/` on Cloudflare Pages: clients asking for
// text/markdown receive /index.md with matching Vary and Link headers.
export async function onRequestGet(context) {
  const accept = context.request.headers.get("accept") || "";
  if (/text\\/markdown/i.test(accept)) {
    const markdownUrl = new URL("/index.md", context.request.url);
    const response = await context.env.ASSETS.fetch(
      new Request(markdownUrl, { method: "GET" }),
    );
    const headers = new Headers(response.headers);
    headers.set("Content-Type", "text/markdown; charset=utf-8");
    headers.set("Vary", "Accept");
    headers.set(
      "Link",
      '</index.md>; rel="alternate"; type="text/markdown", </llms.txt>; rel="describedby"; type="text/plain"',
    );
    return new Response(response.body, { status: response.status, headers });
  }
  return context.next();
}
"""


def render_redirects(dashboard_url: str) -> str:
    base = dashboard_url.rstrip("/")
    lines = [
        "# Preserve legacy root-domain bookmarks and verification/reset links.",
    ]
    for prefix in LEGACY_APP_PREFIXES:
        lines.append(f"/{prefix} {base}/{prefix} 301")
        lines.append(f"/{prefix}/* {base}/{prefix}/:splat 301")
    return "\n".join(lines) + "\n"


def build_landing(
    output: Path,
    *,
    domain: str = "aberration.app",
    dashboard_url: str = "https://dashboard.aberration.app",
    docs_url: str = "https://docs.aberration.app",
    demo_url: str = "https://demo.aberration.app",
) -> Path:
    if output.exists():
        shutil.rmtree(output)
    (output / "assets").mkdir(parents=True)
    (output / "functions").mkdir(parents=True)

    environment = Environment(
        loader=FileSystemLoader(LANDING_DIR),
        undefined=StrictUndefined,
        autoescape=False,  # Templates explicitly escape HTML; Markdown must not.
    )
    context = {
        "ingress_base_domain": domain,
        "frontend_base_url": dashboard_url.rstrip("/"),
        "docs_base_url": docs_url.rstrip("/"),
        "demo_base_url": demo_url.rstrip("/"),
    }
    outputs = {
        "landing.html.j2": output / "index.html",
        "landing.md.j2": output / "index.md",
        "landing-llms.txt.j2": output / "llms.txt",
    }
    for template_name, target in outputs.items():
        rendered = environment.get_template(template_name).render(**context)
        if "{{" in rendered or "{%" in rendered or not rendered.strip():
            raise ValueError(f"Unrendered or empty template output: {template_name}")
        target.write_text(rendered, encoding="utf-8")

    manifest = json.loads((LANDING_DIR / "landing-assets.json").read_text())
    for asset in manifest:
        source = ASSETS_DIR / asset["file"]
        shutil.copy2(source, output / "assets" / asset["file"])
    shutil.copytree(ASSETS_DIR / "fonts", output / "fonts")
    shutil.copy2(LANDING_DIR / "legal-panels.js", output / "legal-panels.js")
    shutil.copy2(
        ROOT / "assets/brand/wordmark-white.svg", output / "wordmark-white.svg"
    )
    for icon in ("favicon.svg", "favicon.ico", "apple-touch-icon.png"):
        shutil.copy2(ROOT / "assets/brand" / icon, output / icon)

    (output / "_headers").write_text(HEADERS_TEMPLATE, encoding="utf-8")
    (output / "_redirects").write_text(
        render_redirects(dashboard_url), encoding="utf-8"
    )
    (output / "functions" / "index.js").write_text(INDEX_FUNCTION, encoding="utf-8")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist/landing")
    parser.add_argument("--domain", default="aberration.app")
    parser.add_argument("--dashboard-url", default="https://dashboard.aberration.app")
    parser.add_argument("--docs-url", default="https://docs.aberration.app")
    parser.add_argument("--demo-url", default="https://demo.aberration.app")
    args = parser.parse_args()
    built = build_landing(
        args.out,
        domain=args.domain,
        dashboard_url=args.dashboard_url,
        docs_url=args.docs_url,
        demo_url=args.demo_url,
    )
    print(f"Built Cloudflare Pages landing bundle in {built}")


if __name__ == "__main__":
    main()
