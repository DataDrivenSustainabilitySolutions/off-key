# aberration documentation

Documentation for the aberration anomaly-detection platform.

Use the guides below for setup, operation, and development. The **Archive** retains material from the former GitHub wiki for reference.

## When to use this page

Use this page as the entry point to choose the right runbook for your role.

## Start here

- [How aberration works](how-it-works.md): the whole system on one page, with diagrams.
- [Getting started](getting-started.md): first local run from clone to a healthy stack.
- [Environment variables](reference/environment-variables.md): runtime configuration and validation rules.
- [Deployment modes](operations/deployment-modes.md): local, cluster, Swarm, and external-ingress operations.

## User guide

- [Web app](user-guide/web-app.md): account, entity, favorites, services, and anomaly workflows.
- [Monitoring](user-guide/monitoring.md): monitoring strategies and workload lifecycle.

## Developer guide

- [Developer setup](development/setup.md): supported local toolchain, run modes, and debug workflows.
- [Architecture overview](development/architecture.md): service interplay, data flows, dependencies, and failure paths.
- [Monitoring pipelines](development/monitoring-pipelines.md): graph contracts, numerical ownership, activation, bounded inspection and rollout.
- [Backend API guide](reference/backend-api.md): endpoint contracts, examples, and errors.
- [Data model](reference/data-model.md): core entities and relationships.
- [Design file](reference/design-file.md): the JSON document a monitoring design travels as, with its schema.
- [Testing and debugging](development/testing-debugging.md): test commands, health checks, and triage playbooks.
- [Contributing and CI](development/contributing-ci.md): contribution process and current CI checks.
