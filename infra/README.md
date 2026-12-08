# Production infrastructure

This directory is the authoritative Ansible and Docker Swarm deployment for Offkey.
Application and infrastructure changes share a tested commit. Local development uses
root `docker-compose.yml`; VM provisioning and Windows/network setup are retired.

Start with [GitHub setup](../docs/operations/github-setup.md), then use the
[production runbook](../docs/operations/production.md) and
[recovery runbook](../docs/operations/recovery.md).

```sh
make -C infra setup
make check-infra
# After GitHub setup and a tested main commit:
make deploy-prod REVISION=<full-main-commit-sha>
```

The root deploy command dispatches GitHub Actions. Direct Ansible commands under
`infra/Makefile` remain available for controlled provisioning and recovery.

The public landing page (`aberration.app`) and documentation site
(`docs.aberration.app`) are hosted on Cloudflare Pages rather than inside Docker
Swarm; see [static site and documentation hosting](../docs/operations/production.md#documentation-hosting).
Their templates and builders live under [`../sites/landing/`](../sites/landing/)
and [`../sites/docs/`](../sites/docs/), deployed automatically by
`.github/workflows/deploy-sites.yml`.

The landing page leads with a photographic industrial sensor assembly on a light
studio background, followed by dark technical sections. Source photographs live
in [`../assets/landing/`](../assets/landing/); regenerate exported WebP/JPEG
assets with `python3 assets/landing/export.py`. The monochrome mark and favicon
come from [`../assets/brand/`](../assets/brand/); run
`python3 assets/brand/export.py` from the repository root after editing the
master SVG.

The header's For agents link and footer's Humans / Agents links show an `#agents`
view for people handing Aberration to their own agent. The Cloudflare Pages
build publishes [`landing-llms.txt.j2`](../sites/landing/landing-llms.txt.j2) at
`/llms.txt` (the [llmstxt.org](https://llmstxt.org/) index),
[`landing.md.j2`](../sites/landing/landing.md.j2) at `/index.md`, a Pages
Function (`functions/index.js`) returning `/index.md` for
`Accept: text/markdown` requests to `/`, and `_redirects` forwarding legacy app
paths to the dashboard. Keep the Markdown in step with the page copy. The
documentation build publishes the matching `llms.txt`, `llms-full.txt` and
per-page Markdown at `https://docs.aberration.app` (`dev/docs/llms.py`).

The footer opens self-contained Impressum, Privacy, and Contact sections using
fragment links. The Impressum carries the operator details from mietkartei.de;
the bracketed fields in the other sections are intentional templates; replace
them with verified privacy and contact information before publication.
The sections and close links work without JavaScript or additional routes.

Never commit inventories, vaults, passwords, credentials, tailnet identity or backups.
The original private infrastructure repository remains the historical archive until
an operator verifies the first integrated release and archives it.
