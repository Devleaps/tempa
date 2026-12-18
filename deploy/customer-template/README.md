# Installation template: GitOps with Renovate

The starting point for a **GitOps repository that runs one Tempa installation**, on Kubernetes (Helm) or Azure
Container Apps (Terraform). Copy this folder into a private repository, fill it in, and from then on Tempa
upgrades arrive there as Renovate pull requests that a person merges in the installation's change window.
Devleaps uses it for the installations it operates (Tempa Private under an Operate contract, TEMPA-345).

| File                                    | For                                                                                                                                                                     |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `helm/Chart.yaml`, `helm/values.yaml`   | Kubernetes: the published Tempa chart (`oci://ghcr.io/devleaps/charts/tempa`, source in `deploy/helm/tempa`) as a dependency, with the customer's values under `tempa:` |
| `azure-container-apps/terraform.tfvars` | Azure Container Apps: the values for the Terraform module `deploy/terraform/azure-container-apps`                                                                       |
| `renovate.json`                         | the upgrade pull requests: chart and images as one set, on the installation's channel, in the change window, never merged automatically                                 |

Keep the folder that fits the platform and delete the other.

## A new installation repository

1. **Create the repository** (private), with branch protection on `main`: a pull request and one approval,
   CODEOWNERS the people who run the installation. Copy this folder's
   contents to its root.
2. **Fill in the values.** Replace every `<placeholder>`. Pin `tempa_version` (Azure Container Apps), or the
   chart version and both image tags (Helm), to the release the installation starts on; all of them are the same
   release. No secret goes into the repository:
   - Secrets: `tempa-admin init-secrets` once, into the installation's secret store (Azure Key Vault, or the store
     behind External Secrets); the database URLs and login and mail credentials next to them. See the chart's
     README "Secrets" or the module's README.
   - Status report (optional, docs/operations.md "Status report"; only when an operator such as Devleaps
     receives the installation's reports): put the token the operator issued in the secret store: `TEMPA_STATUS_REPORT_TOKEN` in the
     api Secret (Helm) or `TF_VAR_status_report_token` (Azure Container Apps). The URL is in the values
     (`TEMPA_STATUS_REPORT_URL`, `status_report_url`). URL and token go together, or tempa-api does not start:
     without a receiving operator, remove the URL.
3. **Set the channel and the change window** in `renovate.json` ([docs/releases.md](../../docs/releases.md)).
   Renovate reads the versions from the git tags of Devleaps/tempa:
   - **stable** (the default): only releases promoted to stable (git tags `stable-vX.Y.Z`); a new major waits on
     the Dependency Dashboard. Start on a stable release.
   - **lts**: in the two `extractVersion` rules, use `^v(?<version>\d+\.\d+\.\d+)$` (chart) and
     `^(?<version>v\d+\.\d+\.\d+)$` (images, `tempa_version`), and set the last rule's `matchUpdateTypes` to
     `["major", "minor"]`: only patch releases of the installation's line (`release/X.Y`) are proposed, and the move
     to the next LTS line waits for approval. Start on the newest release of that line.
   - **Change window**: the first package rule's `schedule` (cron, `Europe/Amsterdam`), so the pull request
     appears when someone may merge it. Default: Tuesday 06:00 to 10:00.
4. **Install the Renovate GitHub App** on the repository, with read access to Devleaps/tempa for its tags
   while that repository is private. Renovate opens its onboarding pull request; merge it and check that the
   Dependency Dashboard issue lists `tempa-chart`, `tempa-api` and `tempa-web` (or `tempa_version`).
5. **First installation**, as an upgrade from nothing: apply (Argo CD sync of `helm/`, or the Terraform
   pipeline), then check `/readyz` and the version in `/.well-known/tempa.json`.

## Editions

The template runs the Community images, `tempa-community-api` and `tempa-community-web`
([docs/releases.md](../../docs/releases.md#images)); an Enterprise installation runs the Enterprise images with its
licence:

- **Helm:** in `helm/values.yaml` set `tempa.api.image.repository` to `ghcr.io/devleaps/tempa-enterprise-api`,
  `tempa.web.image.repository` to `ghcr.io/devleaps/tempa-enterprise-web` and both tags to the Enterprise release,
  and `tempa.licence.existingSecret` to the Secret with the licence file (the chart's README "Enterprise licence").
  Renovate's rule matches every edition's image names, so upgrades arrive as before.
- **Azure Container Apps:** the Terraform module runs `<image_registry>/<image_names.api>` and `<image_names.web>`.
  Mirror the Enterprise images into the installation's registry, with their signatures
  ([docs/releases.md](../../docs/releases.md#mirroring-to-a-private-registry)), set
  `image_names = { api = "tempa-enterprise-api", web = "tempa-enterprise-web" }` and pass the licence as
  `TF_VAR_licence`:

  ```sh
  az acr import --name <acr> --source ghcr.io/devleaps/tempa-enterprise-api:<version> \
    --image devleaps/tempa-enterprise-api:<version> --username <github-user> --password <token-with-read:packages>
  cosign copy --only=sig,att ghcr.io/devleaps/tempa-enterprise-api:<version> <acr>.azurecr.io/devleaps/tempa-enterprise-api:<version>
  # the same for tempa-enterprise-web
  ```

  An installation that mirrored them as `devleaps/tempa-api` and `devleaps/tempa-web` before sets
  `image_names = { api = "tempa-api", web = "tempa-web" }` and keeps its mirror.

`/.well-known/tempa.json` reports the edition that runs (`edition`); without a licence it is `community`.

## How an upgrade arrives

Renovate reads the release tags of Devleaps/tempa (the chart and both images of a release share its version).
When a release is out on the installation's channel it opens **one** pull request, "Update Tempa", that moves all three (or
`tempa_version`) together, labelled `tempa-upgrade`, in the change window. It never merges by itself. Whoever
runs the installation reads the release notes and checks the backup, merges (the deploy), checks `/readyz` and the
version, and rolls back when that fails ([docs/operations.md](../../docs/operations.md#rollback)).

The chart and the images always move as one set: the chart published with a release runs that release's images,
and the tags in `values.yaml` must equal the chart's version (with a `v`). A pull request that moves only some of
them is a mistake: close it and look at the Renovate log.

## What this template does not do

- It holds no secrets and no personal data; the repository may be shared with everyone who runs the installation.
- It does not deploy by itself: Argo CD (Helm) or the installation's Terraform pipeline does, from `main`.
- No stable release has been promoted yet (TEMPA-339); until then the template pins the newest edge release, and a
  stable installation gets its first upgrade pull request with the first promotion.

CI (the `customer-template` job of `.github/workflows/ci.yml`) checks `renovate.json` with Renovate's own
`renovate-config-validator`, renders `helm/values.yaml` with this repository's chart (placeholders filled in),
and checks that the chart, both image tags and `tempa_version` name one release.
