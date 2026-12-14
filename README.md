<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo-white.svg">
    <img src="assets/brand/logo-black.svg" width="64" height="64" alt="Aberration mark">
  </picture>
</p>

<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/wordmark-white.svg">
    <img src="assets/brand/wordmark.svg" width="239" height="50" alt="Aberration">
  </picture>
</h1>

<p align="center">
  Domain-agnostic anomaly detection for connected systems: collect MQTT telemetry,<br>
  run streaming detection pipelines on it and review the evidence.
</p>

<p align="center">
  <a href="https://docs.aberration.app/"><strong>Documentation</strong></a> ·
  <a href="https://docs.aberration.app/getting-started/">Getting started</a> ·
  <a href="https://docs.aberration.app/development/contributing-ci/">Contributing</a>
</p>

## Quick start

Requires Docker with the Compose plugin.

```bash
cp .env.example .env                          # development-only defaults
docker compose up -d --build
```

The app is then at <http://localhost:5173>. Create the first user and verify the
stack with [Getting started](https://docs.aberration.app/getting-started/).
Never deploy with the example credentials; see
[Deployment modes](https://docs.aberration.app/operations/deployment-modes/).

### Self-hosted appliance (4 containers)

Run the published GHCR images on a single host without building from source
(`timescaledb`, `core`, `radar` with a supervised Dojo worker, and `frontend`,
plus a small `backup` container that backs the database up daily into `./backups`;
add `--profile forecast` for foundation-model forecasting):

```bash
cp .env.appliance.example .env                # set ABERRATION_TAG, secrets & SUPERUSER_MAIL
docker compose -f compose.appliance.yml up -d
docker compose -f compose.appliance.yml exec core /app/bin/python -m aberration_core.bootstrap_admin
```

The app is then at <http://localhost:8080>.

## Documentation

| | |
| --- | --- |
| **Use** | [Workspace](https://docs.aberration.app/user-guide/workspace/) · [Sources](https://docs.aberration.app/user-guide/sources/) · [Monitors](https://docs.aberration.app/user-guide/monitoring/) · [Composer](https://docs.aberration.app/user-guide/composer/) · [Dojo](https://docs.aberration.app/user-guide/dojo/) |
| **Develop** | [Setup](https://docs.aberration.app/development/setup/) · [Architecture](https://docs.aberration.app/development/architecture/) · [Testing](https://docs.aberration.app/development/testing-debugging/) · [Contributing and CI](https://docs.aberration.app/development/contributing-ci/) |
| **Operate** | [Deployment modes](https://docs.aberration.app/operations/deployment-modes/) · [Production releases](https://docs.aberration.app/operations/production/) · [Recovery](https://docs.aberration.app/operations/recovery/) |
| **Reference** | [Environment variables](https://docs.aberration.app/reference/environment-variables/) · [Backend API](https://docs.aberration.app/reference/backend-api/) · [Brand assets](https://docs.aberration.app/reference/brand/) |

The site is built from [`docs/`](docs/index.md); preview it locally with `zensical serve`.

---

<p align="center">
  <a href="https://www.dlr.de/">
    <img src="https://www.dlr.de/de/pt-lf/aktuelles/pressematerial/logos/bmwk/vorschaubild_bmwk_logo-mit-foerderzusatz_en/@@images/image-600-ea91cd9090327104991124b30fe1de7d.png" alt="Funding acknowledgement" width="250">
  </a>
</p>
