# GitHub setup

One-time repository, Tailscale and SSH configuration enabling automated continuous deployment from `main` to production and the public demo.

Production secrets live exclusively in GitHub's protected `production` environment (backed by an offline copy in your password manager), allowing the repository itself to remain public while restricting deployment execution to verified `main` commits.

## 1. Create the `production` GitHub environment

In **aberrated-systems/aberration → Settings → Environments**, create an environment named **`production`**:

- Restrict **Deployment branches** to **`main` only**.
- Leave required reviewers disabled if you want unattended continuous deployment after verification.
- Create two environment variables initially set to `false` until each stack completes its first manual bootstrap deploy:
  - `AUTO_DEPLOY_ENABLED=false`
  - `DEMO_AUTO_DEPLOY_ENABLED=false`

Pausing these toggles affects automatic post-CI triggers only; manual workflow dispatches remain available.

## 2. Configure environment secrets

Add these secrets under the `production` environment:

| Secret | Value |
| --- | --- |
| `OFFKEY_PROD_VAULT` | Raw contents of the **encrypted** production `vault.yml` (starting with `$ANSIBLE_VAULT;`, plain text without base64). |
| `OFFKEY_VAULT_PASSWORD` | Password unlocking `OFFKEY_PROD_VAULT`. |
| `OFFKEY_PROD_INVENTORY` | Portable production `hosts.yml` modeled on `infra/ansible/inventories/prod/hosts.yml.example`. |
| `OFFKEY_DEMO_VAULT` | Encrypted `vault.yml` for the [public demo](public-demo.md). |
| `OFFKEY_DEMO_INVENTORY` | Demo `hosts.yml` listing the Swarm manager and the worker labeled `offkey-demo=true`. |
| `OFFKEY_DEMO_VAULT_PASSWORD` | Optional separate password for `OFFKEY_DEMO_VAULT` when different from `OFFKEY_VAULT_PASSWORD`. |
| `OFFKEY_DEPLOY_SSH_KEY` | Dedicated Ed25519 private SSH key for deployment. |
| `OFFKEY_DEPLOY_KNOWN_HOSTS` | Verified SSH `known_hosts` entries for every inventory host and port. |
| `TS_OAUTH_CLIENT_ID` | Management Tailscale OIDC federated client ID (from step 4). |
| `TS_AUDIENCE` | Management Tailscale OIDC audience (from step 4). |
| `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID` | Cloudflare Pages credentials (`Pages:Edit`) used by `deploy-sites.yml` to publish `aberration.app` and `docs.aberration.app`. |

Notes on inventories, vaults and registry access:

- Host names in `hosts.yml` must match `docker node ls`. Use management-tailnet IPs, actual SSH ports (for example `22` on the manager and `2222` on workers) and deployment usernames. Omit local workstation settings (`ansible_ssh_private_key_file`, `ProxyJump`, `UserKnownHostsFile`).
- GitHub caps individual secrets at 48 KiB; pasting raw `$ANSIBLE_VAULT;` text avoids base64 size overhead. Because GitHub Secrets are write-only, always keep your primary encrypted vault, inventory and vault password in independent recovery storage and edit them via `make -C infra vault-edit` / `inventory-upload`.
- Deployments pull GHCR images using the workflow's short-lived `GITHUB_TOKEN`—no personal access token is needed. If packages are private, grant **aberrated-systems/aberration** read access under **Package settings → Manage Actions access**.

## 3. Authorize SSH keys and verify host fingerprints

1. Generate a dedicated deployment keypair (`ssh-keygen -t ed25519 -f ~/.ssh/offkey-deploy`), store the private key in `OFFKEY_DEPLOY_SSH_KEY`, and append the public key to each target host's deployment user `authorized_keys` (retaining your separate personal recovery key). Deployment users require Docker access and non-interactive `sudo` for Ansible.
2. Read each server's Ed25519 host key fingerprint from a trusted out-of-band console or verified session—never rely on unverified `ssh-keyscan`. Enroll each fingerprint with `infra/scripts/trust_ssh_host.py` (using `[address]:2222` notation for non-default ports) and upload the resulting file to `OFFKEY_DEPLOY_KNOWN_HOSTS`. CI enforces strict host-key verification.

## 4. Configure Tailscale workload identity federation

In the **management** tailnet admin console:

1. Define `tag:offkey-ci` in your ACL policy, granting TCP access **only** to the Swarm nodes' OpenSSH ports (never to the source broker-route tailnet, NFS, PostgreSQL or MQTT ports):

   ```json
   {
     "tagOwners": { "tag:offkey-ci": ["autogroup:admin"] },
     "grants": [
       { "src": ["tag:offkey-ci"], "dst": ["100.100.10.1"], "ip": ["tcp:22"] },
       { "src": ["tag:offkey-ci"], "dst": ["100.100.10.2", "100.100.10.3"], "ip": ["tcp:2222"] }
     ]
   }
   ```

   Audit existing tailnet grants as well so a broad legacy allow-all rule does not widen `tag:offkey-ci` access.

2. Under [Trust credentials](https://login.tailscale.com/admin/settings/trust-credentials), create an OIDC federated identity trusting `https://token.actions.githubusercontent.com` with `auth_keys` scope to create ephemeral `tag:offkey-ci` devices, restricted to these exact immutable claims:

   | Claim | Exact value |
   | --- | --- |
   | `sub` | `repo:aberrated-systems@267597369/aberration@914288466:environment:production` |
   | `repository` | `aberrated-systems/aberration` |
   | `ref` | `refs/heads/main` |
   | `workflow_ref` | `aberrated-systems/aberration/.github/workflows/deploy-production.yml@refs/heads/main` |

   After any GitHub organization rename or transfer, re-verify the repository's immutable subject prefix with `gh api 'repos/{owner}/{repo}/actions/oidc/customization/sub'` and append `:environment:production`.

3. Copy the resulting client ID and audience into `TS_OAUTH_CLIENT_ID` and `TS_AUDIENCE`.
4. Verify connectivity without touching servers: run **Actions → Deploy Production → Run workflow** on `main` with action **`check-tailscale`** and an empty revision. The runner joins the management tailnet ephemerally using only `TS_OAUTH_CLIENT_ID` and `TS_AUDIENCE`, opens no SSH connections and reads no vaults.

## 5. Protect `main`

In **Settings → Rules → Rulesets** (or branch protection):

- Require pull-request review and `CODEOWNERS` approval for infrastructure, workflow and SQL migration paths.
- Require status checks **`ci-gate`** (GitHub Actions) and **`CodeQL`** (GitHub Advanced Security). Do not bind individual matrix job names directly, as Python or runner versions evolve behind `ci-gate` ([Current automated checks](../development/contributing-ci.md#current-automated-checks)).
- Do not mark `Deploy Production` as a pre-merge check; it runs post-merge and independently verifies that the exact `main` commit's CI run succeeded.

## 6. Run the initial controlled release

1. Wait for a `main` push CI run to finish green.
2. Open **Actions → Deploy Production → Run workflow** on `main`, paste the full 40-character commit SHA, and check **`bootstrap`** (check `bootstrap` only on the very first integrated release; leave it unchecked thereafter).
3. During the maintenance window, the playbook fences configuration changes, stops writers if migrations are pending, validates a private database dump on the database node, applies migrations, deploys the CI-rehearsed image digests and restarts active monitors from their checkpoints.
4. Verify the dashboard, sign-in, **Sources** status and running monitors. On the Swarm manager, confirm `/opt/stacks/off-key/release.json` records the deployed SHA and `release-maintenance.json` has been cleared. If anything fails, follow [Recovery](recovery.md#retry-the-interrupted-release) and retry the same SHA before deploying newer commits.

## 7. Enable automatic deployments and image retention

1. Set `AUTO_DEPLOY_ENABLED=true` in the `production` GitHub environment. Subsequent `main` merges touching runtime files deploy automatically once CI succeeds; documentation and landing-page pushes skip Swarm deployment and publish via `Deploy Sites` instead.
2. Repeat manual bootstrap and initialization for the [public demo](public-demo.md), then set `DEMO_AUTO_DEPLOY_ENABLED=true` when ready.
3. Inspect one dry-run output of the weekly **GHCR Retention** workflow, then set repository variable `GHCR_RETENTION_ENABLED=true` to prune superseded registry images automatically ([Image retention](production.md#image-retention)).

From any workstation, trigger a manual release of a tested `main` SHA with `make deploy-prod REVISION=<40-char-SHA>`—no local production secrets are needed. Updating vault secrets or host inventories does not auto-trigger a release; dispatch a tested SHA manually after updating environment secrets.
