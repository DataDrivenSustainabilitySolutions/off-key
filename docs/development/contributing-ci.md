# Contributing and CI

How changes move from a branch to `main`: pull-request discipline, local verification, dynamic CI planning and release rehearsals.

## Pull-request guidelines

- Open pull requests against `main` with a focused scope and clear summary of user-facing or operational changes.
- Start every bug fix with a failing test at the lowest layer that reproduces it (or before/after screenshots for purely visual fixes, checked in light and dark mode at desktop and phone widths).
- Update tests, generated contracts and documentation in the same pull request when behavior, routes or configuration change.
- Run `make check` locally before pushing, and push once per completed step rather than work-in-progress commits—every push on an open pull request spends CI minutes.
- Never commit secrets, `.env` files, unencrypted vaults or scratch notes/patches outside `docs/`.

## Current automated checks

This table is the canonical inventory of GitHub Actions workflows. `infra/tests/test_docs.py` verifies that every `.github/workflows/*.yml` file is listed with its exact workflow name and release-gate flag.

Branch protection requires `ci-gate` and GitHub's `CodeQL` check. `ci-gate` depends on every job in `ci.yml` and succeeds only when `changes` produced a valid plan, every planned job succeeded, and every unplanned job was skipped (`infra/tests/test_ci_workflow.py` enforces parity between `ci.yml`, `ci_plan.py` and `ci-gate`).

| Workflow file | Name | Triggers | Checks | Release gate |
| --- | --- | --- | --- | --- |
| `ci.yml` | CI | Pull requests, `main`, merge queue, manual | `changes` selects suites by changed paths and `ci-gate` enforces them. Fast suites cover static sites, lint/types, contracts, Rust/Wasm components, backend, frontend and mocked browser journeys. Full `main` (or `full-ci`) runs add Python 3.12, infrastructure, collection, RADAR Swarm integration, observability and two parallel disposable Swarms rehearsing backup/restore and zero-downtime frontend cutovers. | yes |
| `docker-images.yml` | Docker Images | Called by CI on `main` | Builds, publishes and attests the 4 application images (`frontend`, `core`, `mqtt-radar`, `forecast`) to GHCR. | no |
| `deploy-sites.yml` | Deploy Sites | `main` static-site paths, manual | Builds and deploys the static landing page (`aberration.app`) and Zensical documentation (`docs.aberration.app`) to Cloudflare Pages independently of Swarm releases. | no |
| `deploy-production.yml` | Deploy Production | Completion of CI on `main`, manual | Deploys the newest verified [production release](../operations/production.md) and [public demo](../operations/public-demo.md) behind independent auto-deploy toggles, or verifies Tailscale OIDC connectivity. | no |
| `ghcr-retention.yml` | GHCR Retention | Weekly, manual | Audits or prunes GHCR image versions older than the newest 20 releases while preserving `latest`, semantic version tags, pinned release digests and their attestations ([Image retention](../operations/production.md#image-retention)). | no |
| `version-release.yml` | Version Release | Manual | Tags the CI-verified images of a `main` commit with a semantic version and publishes the `v<version>` GitHub Release for self-hosted appliances ([Releases, upgrades and rollbacks](../operations/deployment-modes.md#releases-upgrades-and-rollbacks)). | no |
| `pr-triage.yml` | PR triage | Pull requests opened, reopened or marked ready | Assigns the author and requests maintainer review on non-draft human PRs from this repository. | no |
| CodeQL default setup | CodeQL | Repository settings | Static security analysis (`CodeQL`, required for merge). | no |

## Pull requests versus `main`

- **Fast suites on PRs:** pull requests run only the fast suites selected for their diff (`static`, `lint`, `backend (3.14)`, `components`, `frontend`, `frontend browser`, `contracts`). A green pull request can merge without rebasing onto the newest `main`.
- **Heavy suites on `main` (and `full-ci`):** `images` / `publish`, `backend (3.12)`, `infrastructure`, `collection`, `radar`, `worker observability` and both `deployment-smoke` Swarm rehearsals run after merging to `main`—and gate production deployment. Add the `full-ci` label to a pull request when changing deployment playbooks, broker transport or production browser journeys that need full rehearsal before merge.
- **Exact-tree check reuse on `main`:** when a `main` merge commit has the exact same Git tree as a pull-request head (or merge-queue run) whose fast suites already passed on top of the previous `main` commit, `ci_plan.py` reuses the passing `backend`, `components`, `frontend`, `frontend browser` and `contracts` results instead of re-running them. `lint`, image publication, heavy suites and `ci-gate` always run.

### Path-based CI planning

`.github/scripts/ci_plan.py` maps the full diff to the minimal required job set:

| Changed paths | Selected CI jobs |
| --- | --- |
| Only root-level `*.md` | `static` (brand/landing asset checks, landing bundle check and `test_docs` navigation/link validation) |
| Landing sources (`sites/landing/**`, `assets/landing/**`) | `static` (plus Cloudflare Pages deployment on `main`) |
| Published docs (`docs/**`, `sites/docs/build.py`, `dev/docs/llms.py`, `zensical.toml`, `requirements-docs.txt`), optionally with landing or root Markdown | `static` including strict `sites/docs/build.py` Zensical + `llms.txt` build (plus Cloudflare Pages deployment on `main`) |
| Application `frontend/**` sources (excluding Docker/lockfile/build inputs and generated `composer/builds` or `fixtures`) | `lint`, `frontend`, `frontend browser`, `contracts`, `images` / `publish`, and both `deployment-smoke` Swarm lanes |
| `backend/**`, `components/**`, `infra/**`, `.github/**`, shared `assets/brand/**`, dependencies, or mixed application + static changes | All application suites and full Swarm release rehearsals (plus `static` when static paths also changed) |

On `main`, a static-only push normally skips application builds and produces no Swarm release artifact—unless the previous `main` release's automatic deployment workflow is still pending, failed or undecided, in which case `ci_plan.py` carries the full release checks forward onto the new commit so a docs push never strands an unpromoted runtime change.

### Disposable Swarm rehearsals and image provenance

- **Source-tree image pinning:** `infra/scripts/image_sources.py` resolves each of the four application images (`frontend`, `core`, `mqtt-radar`, `forecast`) to the newest commit that touched its input paths, letting unchanged images retain their existing digest across releases. Backend Dockerfiles separate third-party `uv` layers from workspace packages to minimize push/pull transfer sizes.
- **Single build, two parallel Swarms:** on PRs with `full-ci`, `images` builds the production images once into a verified zstd artifact; on `main`, `publish` pushes SHA-tagged images and attestations to GHCR. Two disposable Swarm runners then execute in parallel:
  - `rehearsal` exercises database backup/restore and full release redeployment over restored state, producing the 90-day `production-release` manifest on `main`.
  - `browser` exercises zero-downtime frontend-only image cutovers (forward and back while a monitor and MQTT ingestion run) and executes the full production Playwright suite.

## Local quality gate

Run `make check` before pushing:

```bash
make check                 # fast checks matching your branch's changed files
make check ARGS=--browser  # include Dockerized route-mocked Playwright journeys
```

For targeted validation of static sites, documentation or infrastructure:

```bash
# Brand & landing page bundle
python3 assets/brand/export.py --check
python3 assets/landing/export.py --check
uv run --project infra python infra/scripts/check_static.py

# Published Zensical documentation & llms.txt bundle
uv run --no-project --with-requirements requirements-docs.txt python sites/docs/build.py --out /tmp/pages-docs
zensical serve             # live local preview

# Parallel Ansible & CI infrastructure unit tests
make check-infra
```

## Related pages

- [Developer setup](setup.md)
- [Testing and debugging](testing-debugging.md)
- [Production releases](../operations/production.md)
