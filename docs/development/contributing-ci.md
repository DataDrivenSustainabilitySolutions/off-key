# Contributing and CI

How a change reaches `main`: branches, pull requests and the automated checks.

## Branch and pull-request basics

- Open pull requests against `main` unless the repository workflow says otherwise.
- Keep changes scoped and explain the user-visible or operational impact.
- Update tests and documentation when behaviour, configuration, or interfaces change.
- Do not commit credentials, tokens, private keys, or local runtime environment files.

## Current automated checks

This table is the single inventory of GitHub workflows. `infra/tests/test_docs.py`
fails when a workflow file is missing here or the release gate is not marked.

The branch rule requires `ci-gate` and GitHub's separate `CodeQL` check.
The `ci-gate` job needs every other job in `ci.yml`. It succeeds
only when the `changes` job wrote a plan, every job the plan selected succeeded and
every job it did not select was skipped; a failed, cancelled or unplanned result
fails it. Job names may carry matrix values such as a Python version; a
version bump renames such a job without touching the rule, and
`infra/tests/test_ci_workflow.py` fails if a new job is left out of `ci-gate` or the
plan.

| Workflow file | Name | Triggers | Checks | Release gate |
| --- | --- | --- | --- | --- |
| `ci.yml` | CI | Pull requests, `main`, merge queue, manual | `ci-gate` (required) needs every job: `changes` (plans the run); `static` (focused Cloudflare Pages landing and documentation build checks); `lint` (pre-commit, the `ty` type check and generated contracts, once); `contracts` (tests that read documentation or frontend sources, only when the full suites are planned out); `backend (3.14)` (backend tests on the production interpreter) and `backend (3.12)` (the oldest supported interpreter, where the heavy suites run); `frontend` (lint, tests and build); `frontend browser` (route-mocked journeys against that checked build); `infrastructure` (Ansible syntax, rendered stack and `infra/tests`); `collection` (`postgres` lane and live direct collection against TimescaleDB and a Mosquitto source broker); `radar` (`radar_integration` lane on Swarm with this run's RADAR image); `images` on pull requests, the merge queue and manual runs (builds every application image once, checks the frontend's delayed API start and keeps a run-scoped archive) or `publish` on `main` (pushes and attests the 4 application images); `deployment-smoke (rehearsal)` (every deployment test on a production Swarm: the adaptive monitor, then backup restore and redeployment over state the test creates) and `deployment-smoke (browser)` (every browser journey on a second Swarm, visual pipelines last). On `main` RADAR and both smoke lanes test the images `publish` pushed | yes |
| `docker-images.yml` | Docker Images | Called by CI on `main` | Publishes and attests the 4 application images (`frontend`, `core`, `mqtt-radar`, `forecast`) | no |
| `deploy-sites.yml` | Deploy Sites | `main` static-site paths, manual | Builds and deploys the static landing page (`aberration.app`) and Zensical documentation (`docs.aberration.app`) to Cloudflare Pages independently of Swarm releases | no |
| `deploy-production.yml` | Deploy Production | Completion of CI on `main`, manual | Deploys the newest eligible [production release](../operations/production.md) and [public demo](../operations/public-demo.md) on independent switches. Manual runs target one stack or check Tailscale authentication without deploying. | no |
| `ghcr-retention.yml` | GHCR Retention | Weekly, manual | Lists application image versions beyond the newest 20 releases per image, keeping `latest`, the committed release pins and the kept images' attestations; deletes them on a manual run with `delete` or weekly once the variable `GHCR_RETENTION_ENABLED` is `true` ([Image retention](../operations/production.md#image-retention)) | no |
| `version-release.yml` | Version Release | Manual | Tags the application images CI tested for a `main` commit with a semantic version, which retention keeps, and publishes the GitHub release `v<version>` for appliances ([Releases, upgrades and rollbacks](../operations/deployment-modes.md#releases-upgrades-and-rollbacks)) | no |
| `pr-triage.yml` | PR triage | Pull requests opened, reopened or marked ready | Assigns the author and requests a maintainer review for non-draft human PRs from this repository. Forks and bots rely on CODEOWNERS. | no |
| CodeQL default setup | CodeQL | Repository settings | `CodeQL` (required for merge) | no |

Shared steps live in `.github/actions/setup-backend` (Python, the pinned uv release
and the locked backend sync). Test lanes select their tests by pytest marker; see
[Testing and debugging](testing-debugging.md#radar-production-integration).

### Pull requests and main

Every push to a pull request runs only the fast suites of its plan: `lint`,
`backend (3.14)`, `components`, `frontend`, `frontend browser` and `contracts`.
`components` builds, lints and tests the Rust components and replays their
fixtures under Wasmtime. It also reproduces the built-in Wasm files shipped in
core and RADAR and the browser builds, catalogue and example recording.
Run `python3 dev/check.py --components` to check them. After a component change,
run `npm --prefix components/browser ci` and `python3 components/fixtures/composer.py`
to update the generated files together.

The heavy suites
(`images`, both `deployment-smoke` lanes, `radar`, `collection`, `infrastructure`
and `worker observability`) and `backend (3.12)` run on the `main` push after
merging; a release deploys only when they pass. `lint` type checks against
Python 3.12 on every pull request.

A `main` push does not repeat a fast suite that already passed on exactly its
code. When the merged commit has the same tree as a pull request head whose CI
run succeeded, and that head already contained the previous `main` commit, the
planner skips the `backend`, `frontend`, `frontend browser` and `contracts`
checks that passed there; a merge queue run of the same commit counts the same
way. `lint`, the heavy suites, image publication and `ci-gate` always run, and
any doubt (an unreadable API, a different tree, a renamed or missing check)
runs the suite. The plan's summary names what it took from the earlier run. A green pull request merges directly: the branch
rule does not require it to be up to date with `main`, so merging another pull
request does not re-run its tests.

To run the heavy suites on a pull request before merging it, for example for a
deployment or broker change, add the `full-ci` label and re-run CI (or push). The
planner reads the labels when the run starts, and runs the whole plan if it
cannot read them. Run `make check` before pushing; see
[Local quality gate](#local-quality-gate).

### Planned runs

`.github/scripts/ci_plan.py` selects checks from the complete change:

| Changed paths | Jobs that run |
| --- | --- |
| Only root-level `*.md` | `static`: generated asset checks, Cloudflare Pages landing build validation and documentation navigation/link checks |
| Landing sources under `sites/landing/**`, hero images under `assets/landing/**`, and `assets/landing/export.py` | `static` (and `deploy-sites.yml` deploys to Cloudflare Pages on `main`) |
| Published content in `docs/**`, `sites/docs/build.py`, `dev/docs/llms.py`, `zensical.toml`, or `requirements-docs.txt`, optionally alongside landing changes and root Markdown | `static`, including a strict Zensical + `llms.txt` Cloudflare Pages bundle build (and `deploy-sites.yml` deploys to Cloudflare Pages on `main`) |
| `frontend/**`, optionally root Markdown, except `frontend/Dockerfile`, `.dockerignore`, `.npmrc`, `package.json`, `package-lock.json` and the generated `src/features/composer/builds/` and `fixtures/` directories | `lint`, `frontend`, `frontend browser`, `contracts`, `images` or `publish`, both `deployment-smoke` lanes |
| Backend, dependencies, shared brand assets, other infrastructure/CI changes, mixed frontend/static changes, or unknown paths | every application suite and full release rehearsal |

Static checks skip backend type checking and tests, frontend browser suites,
broker tests, RADAR, observability, Docker builds and Swarm rehearsals.
`deploy-sites.yml` publishes `aberration.app` and `docs.aberration.app` to
Cloudflare Pages. When CI finishes on `main`, `deploy-production.yml` checks
[release eligibility](../operations/production.md). A run with only static checks
produces no release artifact, so it skips deployment. For eligible commits,
each enabled stack checks for runtime changes since its own last verified release.

A static-only push to `main` also checks the previous release's automatic workflow.
It must have recorded image promotion and a decision for both stacks for that
exact CI run and attempt. Disabled stacks count as decided. If the workflow is
still running, was superseded or failed, or its results are unavailable, CI runs
the application release checks alongside the static checks on the new commit.
This keeps a docs change from stranding an earlier application update.

Pull requests compare their merge commit with its base parent, the merge queue
compares the group with its base, and manual runs always run every job. A `main`
push compares with the newest ancestor whose CI run kept the `production-release`
artifact, so a cancelled or superseded run never hides a change. Deletions and
renames count both paths. An empty or unreadable diff, an unexpected checkout or
an API failure selects every job. `infra/tests/test_ci_plan.py` covers these
cases, including a landing push following a cancelled backend run.

Backend, components, infrastructure, collection, observability, image and RADAR
jobs wait for `lint`, and the deployment rehearsals also wait for `frontend`.
The independently required `frontend browser` job verifies
and unpacks that run's checked build using its SHA-256 output, then runs mocked
journeys while the Swarms prepare. Mocked journeys run once with two isolated
workers; production journeys keep one worker for shared catalogue/member state.
The input-picker expiry test controls only browser time over real MQTT receipts;
the sidebar journey still exercises the full two-minute expiry in real time.

`make -C infra check-deploy` runs each infrastructure test in a worker process of
its own, one per processor (`infra/tests/run_suite.py`). A class with a shared
fixture stays whole, and the run fails unless every discovered test ran. From
`infra`, `python -m unittest discover -s tests` is the serial equivalent.

Each rehearsal lane ends by reporting where its deployments spent their time:
Ansible task names and durations only, as the production deployment log prints
them, and the duration of the readiness checks between them.

### Image builds

`infra/scripts/image_sources.py` selects each image's source revision from its
complete committed input paths. All backend paths are shared backend inputs;
frontend and documentation inputs are separate. Build-tool and workflow edits
invalidate every image. The selected revision's input tree must equal the tested
checkout's tree; shallow history disables reuse. Stable revision/version labels
let unchanged builds retain their digest instead of replacing it for each release.
Full/frontend plans still build and rehearse images; static plans reuse unchanged
tested digests as described above. Release evidence
records the source revision per image, and deployment recomputes these revisions
before checking the registry labels. Older release evidence retains its original
all-images-at-the-release-SHA validation.

On pull requests, the merge queue and manual runs, the `images` job builds each
application image once with the inputs the rehearsals test (the `production`
frontend target, the service build arguments, `GIT_COMMIT` and the
`org.opencontainers.image.revision` label, all from
`infra/tests/rehearsal_releases.py`). It exports them as one zstd archive, kept as
a one-day artifact of that run only, and passes the archive digest and every image
ID as job outputs. RADAR and both rehearsal lanes load the archive only after the
digest, image IDs and revision labels match those outputs, then push it to their
own disposable registry; CI never rebuilds a current image elsewhere. Pull
requests never receive registry write credentials and their archive is never
promoted.

On `main`, `publish` tags each candidate with the full commit SHA, attests it and
saves its digest as a seven-day artifact of that run. RADAR and both rehearsals
use those digests directly. Each Swarm verifies the image revisions in parallel.
The browser lane also checks that the published frontend handles a delayed API.
Only the successful rehearsal's 90-day release manifest is used for deployment
and promotion to `latest` after CI passes.

Image builds read the validation cache and the publishing cache on main. BuildKit
still checks the Dockerfile, build arguments and input files; a cache hit does not
skip any test. Cache writes remain owned by the `images` and `publish` jobs,
avoiding competing exports from lanes.

`.github/actions/run-with-build-cache` gives CLI builds the cache runtime
credentials GitHub supplies to JavaScript actions. They are inherited only by that
command and its children, not written to `GITHUB_ENV` for subsequent test steps.
Local rehearsals keep using ordinary Docker builds without GitHub credentials.

Backend images retain the complete installed runtime but put workspace packages
and third-party dependencies in separate layers. Source-only changes can reuse
the larger dependency layer on registry pushes and node pulls. This reduces update
traffic and repeated storage; the first installation remains approximately the
same size.

## Local quality gate

Run `make check` before every push. It runs the fast CI suites for the paths the
branch changed since `origin/main` (`make check ARGS=--all` runs all of them;
`ARGS=--browser` adds the route-mocked browser journeys, which need Docker and
otherwise run only in CI), so
a push does not spend CI minutes on a failure a local run would have caught.
Push once per finished step rather than for work in progress: each push of a pull
request starts a CI run.

Match local work to the changed surface. For landing copy, CSS and images, run
`python assets/brand/export.py --check`, `python assets/landing/export.py --check`
and `uv run --project infra python infra/scripts/check_static.py`; inspect desktop
and mobile screenshots when layout changes. Skip application tests. For published
docs, use a strict docs build and `dev/docs/check_image.py` against the built image.
Root Markdown edits need only formatting/link review. Run targeted component tests
for behavior changes and the broader gate below for shared/runtime/CI changes.

```bash
uv sync --project backend --all-packages --all-groups --frozen
uv run --project backend ruff check .
uv run --project backend ty check --project backend
uv run --project backend python -m pytest -q
uv run --project backend pre-commit run --all-files
npm --prefix frontend ci
npm --prefix frontend run lint
npm --prefix frontend test
npm --prefix frontend run build
python -m pip install -r requirements-docs.txt && zensical build --clean --strict
```

Preview the documentation with `zensical serve`.

Run the smallest relevant tests while developing, then run the complete gate before requesting review.

## Commit hygiene

- Keep generated artifacts out of commits unless the project explicitly requires them.
- Preserve lockfile changes when dependency resolution intentionally changed.
- Treat `.env`, encrypted production vaults, inventories and credentials, and production endpoint details as local or secret-store data.
- Review `git diff --check` and the staged diff before pushing.

## Related pages

- [Developer setup](setup.md)
- [Environment variables](../reference/environment-variables.md)
- [Testing and debugging](testing-debugging.md)
