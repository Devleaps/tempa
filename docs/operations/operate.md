# Operate: running a customer installation

The runbook for Devleaps' Operate service on a customer installation of Tempa (Tempa Private, option C,
TEMPA-345): how an upgrade goes from a Renovate pull request to a checked installation, how it is rolled back,
and what the customer provides. Each customer has a private GitOps repository made from
[`deploy/customer-template`](../../deploy/customer-template/README.md) (Helm values or Azure Container Apps
tfvars); merging its `main` is the deploy.

## What the customer provides

| What | Why |
|------|-----|
| A **change window** (default: Tuesday 06:00 to 10:00, Europe/Amsterdam) and who approves outside it | Renovate opens upgrade pull requests in it; Devleaps merges only in it, except for a security release by agreement |
| The **platform**: a Kubernetes cluster with an ingress and External Secrets, or an Azure subscription for the Container Apps module | where Tempa runs; Devleaps gets the least rights that deploy it (a GitOps sync, or a pipeline identity) |
| A **managed Postgres 16** or later with backups (point-in-time restore) | the database; the rollback relies on its backups |
| A **secret store** (Azure Key Vault, or the store behind External Secrets) that Devleaps may write the installation's secrets to | no secret is ever in the GitOps repository |
| A **DNS name** and its certificate (or cert-manager / Front Door managed certificates) | the public host |
| **Sign-in**: an Entra app registration (or their OIDC provider) and the operators' accounts in their directory | Devleaps' operators sign in as the installation's operators (`TEMPA_OPERATORS`) |
| **Outbound access** to `ghcr.io` (or a mirror in their registry) and, for the status report, to `tempa.devleaps.nl` | images and the opt-in status report |
| An **incident contact**: a name, a phone number and an e-mail address on the customer's side, and their escalation hours | who Devleaps calls when an upgrade or the installation fails |

Devleaps provides: the Operate team as CODEOWNERS of the repository, the upgrade in the change window, the checks
below, the status report watch in the Tempa Cloud operator console (**Fleet**), and the incident contact on
Devleaps' side (the Operate on-call, through the support address in the contract).

## Before the window

When Renovate opens "Update Tempa" (label `tempa-upgrade`):

1. **Read the release notes** of every release between the running one and the new one (GitHub releases of
   Devleaps/tempa): migrations that contract a table, new required settings, changed defaults. A release that
   needs a new setting or secret gets it in the same pull request (a commit on Renovate's branch).
2. **Check the pull request moves one set**: the chart version and both image tags (Helm), or `tempa_version`
   (Azure Container Apps), all to the same release. Never merge a partial set.
3. **Check the release ran on Tempa Cloud** (stable) or on the LTS line (lts) without an incident: the
   status page and the Fleet view of other installations on it.
4. Tell the customer's contact the planned time, the release and what changes for them.

## Pre-checks (in the window, before merging)

On the running installation (`kubectl exec deploy/tempa-api -- ...`, or `az containerapp exec --name <api app>
--command ...`):

```sh
tempa-admin doctor            # every line ok or warn; a fail is fixed first
tempa-admin upgrade-check     # the running image: database reachable, no unknown revision, modules load
```

Then the new image's view of the same database, without starting it as the app: run `tempa-admin upgrade-check`
from the new image (a one-off pod or Container Apps Job with the same settings). It lists the migrations
`migrate` will apply (`database.pending`) and **refuses (exit 1) a database with a revision it does not know**:
then the database is newer than the image, so do not upgrade to it.

Take or confirm a backup: the managed Postgres' point-in-time restore window covers now, or
`tempa-admin backup` (docs/operations/backup-restore.md). Note the time; a rollback restores to it.

## Upgrade

Merge the pull request (squash). That is the deploy:

- **Helm**: Argo CD syncs `helm/`. The `migrate` init container of the first new tempa-api pod runs the
  migrations (one at a time, on the advisory lock), then the pods roll one by one (two replicas, a
  PodDisruptionBudget). A failed migration leaves the pod in `Init:CrashLoopBackOff` and the old pods serving.
- **Azure Container Apps**: the customer's pipeline runs `terraform plan` on the merge; read it (only the image
  tags and the revision should change), then apply. A new revision takes the traffic once its migrations ran.

Watch the rollout until every pod or revision runs the new release.

## Post-checks

```sh
tempa-admin doctor            # every line ok (or the same warns as before)
tempa-admin upgrade-check     # database.pending is empty, current equals heads
```

- `https://<host>/readyz` answers `ready`, `https://<host>/.well-known/tempa.json` shows the new version.
- Sign in to tempa-web as an operator: the tree, the audit log, the operator console's Health page.
- A developer machine (or a test device) runs `tempa sync` and gets a profile.
- **The status report**: `tempa-admin status-report --dry-run` shows the new version and `health` all true;
  `tempa-admin status-report` sends it now, and the Fleet view in the Tempa Cloud console shows the installation
  on the new version, healthy, not stale. (Without it, the daily report shows the same within 24 hours.)
- The pod logs of the last minutes are free of errors (`permission denied`, tracebacks).

Tell the customer's contact it is done, and close the change with the pull request's link.

## Rollback

When a post-check fails and the cause is not fixed within the window:

1. **Revert the pull request** (GitHub's Revert, merged in the window): the old chart and images deploy again.
   Migrations are expand-only between releases, so the previous release runs on the migrated database
   (docs/operations.md "Migrations"): this is the normal rollback, and no data is lost.
2. **Only when the previous release cannot run on the migrated database** (the release notes said a
   migration contracts something, or `tempa-admin doctor` on the old image fails on the database): restore the
   backup taken before the upgrade into a **new** database (`tempa-admin restore`,
   docs/operations/backup-restore.md), point the Secret's `TEMPA_DATABASE_URL` at it, and deploy the previous
   release. Changes made since the backup are lost: agree that with the customer's contact first.
3. Run the post-checks on the old release, tell the customer, and open an issue on Devleaps/tempa with what
   failed. Renovate proposes the release again; close that pull request until the fix is out, or let it wait on
   the Dependency Dashboard.

A rollback is also an incident when the installation was down or degraded for its users: see below.

## Incidents

- **Who**: the Operate on-call at Devleaps; the customer's incident contact (above). The Fleet view flags an
  installation as **stale** after 48 hours without a status report and **unhealthy** when a `/readyz` check or
  the migrations fail; both are a reason to call the customer.
- **How**: the process of [incidents.md](incidents.md) (severity, roles, the timeline), with the customer's
  contact in the communication lead's place of the public status page: a customer installation has no public
  status page.
- **After**: a short write-up for the customer within five working days: what happened, the impact, what
  changes so it does not happen again.

## Security releases

A release that fixes a vulnerability may be merged outside the change window, by agreement with the customer's
contact. Devleaps tells Private customers of a security release ahead of its publication; Renovate opens the
pull request as soon as it is out.
