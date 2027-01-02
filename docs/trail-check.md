# The decision trail check on pull requests

Tempa can check on every pull request that each commit can be traced back to how it was made: the recorded session
of the agent that made it, or a statement by a person. It posts the result as a status on the pull request, and a
branch policy can make a merge wait for it. The check uses the decision trail
([telemetry.md](telemetry.md#decision-trail-678)) and its links from commits to sessions.

It works with **Azure DevOps Services** (the cloud service). Other Git hosts fit behind the same interface
(`api/tempa_api/services/git_hosts.py`) but are not built.

## What counts

Every commit the pull request lists, merge commits included, has one of these:

| Outcome      | Meaning                                                                                                                                                 |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `trail`      | a session is linked to it, and its trail is there up to the commit without a gap. The session may still be open                                         |
| `declared`   | a person declared it (below)                                                                                                                            |
| `arriving`   | a linked session's parts are still on their way, or the commit has no link and was pushed less than 15 minutes ago                                      |
| `incomplete` | a session is linked, but its trail has a gap before the commit, or parts that did not come before the session ended or within 7 days of its last upload |
| `missing`    | no session is linked to it and nobody declared it                                                                                                       |

What follows is the setting [`decision_trail_check`](config.md#decision_trail_check-every-commit-of-a-pull-request-accounted-for):

| Value              | All `trail` or `declared` | Some `arriving`         | Some `incomplete` or `missing` |
| ------------------ | ------------------------- | ----------------------- | ------------------------------ |
| `warn` (default)   | passed                    | passed, names them      | passed, names them             |
| `block`            | passed                    | pending                 | failed, names them             |
| `off`              | no check                  | no check                | no check                       |

The status names at most three commits; the page it links to lists them all. Neither holds transcript text or says
whose session it was. A pull request with more than 1000 commits fails under `block`: it is too long to check.

The result is for the pull request as it was when its commits were read (its iteration). After a push there is no
result until Tempa has looked again.

## Declaring commits

Someone who works on the repo's team opens the status's link and chooses the commits, how they were made (without an
agent, or with one but without a trail) and gives a reason. The declaration is kept with their name and the time, is
in the audit log (`decision_trail.declare`) and in the pull request's decision trail, and can never be changed or
removed. It covers those commits only, not ones pushed later; a rebase makes new commits, which need a new one.

It takes a sign-in in the web console. The CLI's login and MCP connections are refused and there is no MCP tool, so
an agent cannot declare its own work with the access it has.

## Setting it up

The check applies to a repo when all of these hold: a team registers it (`repos` in its `node.yaml`, as
`dev.azure.com/<organisation>/<project>/_git/<repo>`), `decision_trail` is on there, `decision_trail_check` is not
`off`, and its organisation is connected.

### 1. A token

Create a personal access token in Azure DevOps with the scopes **Code (read)** and **Code (status)**, for the one
organisation. Use an account made for this. It needs, on the repos to check, the permissions **Read** and
**Contribute to pull requests**, and nothing more. A token expires: the settings page then says that Azure DevOps
does not accept it, and no status is posted until you store a new one.

### 2. Connect the organisation

As a platform owner, open **Settings → Pull request checks**, fill in the organisation's name and the token. The
token goes to the [secret store](auth.md) as `pull_request_token:<organisation>` and is never shown again. With the
API or an MCP client: store that secret, then `PUT /v1/trail-checks/connections` or `set_git_connection`.

Tempa now looks at the open pull requests every `TEMPA_TRAIL_CHECK_SECONDS` (60; 0 turns the check off for the
installation) and posts the status `tempa/decision-trail`. It calls `https://dev.azure.com` and needs no access from
outside.

### 3. Make a merge wait for it

A status does not stop a merge by itself. With `block`, require it in Azure DevOps:

1. Project settings → Repositories → the repo (or all of them) → Policies → the branch.
2. Under **Status checks**, add `tempa/decision-trail`. It is in the list once Tempa has posted it once.
3. Policy requirement: **Required**.
4. Authorized identity: the account of the token, so nobody else can post it.
5. Advanced: turn on **Reset status whenever there are new changes**.

**Evidence → Pull request checks** shows per repo whether the default branch requires the status, looked up once an
hour, and warns when the setting is `block` and it does not.

Start with `warn`: see what is not accounted for, then change to `block`.

### 4. Sooner than every minute (optional)

Where Azure DevOps can reach the Tempa API, add a service hook (Project settings → Service hooks → Web Hooks) for
**Pull request created**, **Pull request updated** and **Pull request merge attempted**, to
`https://<tempa api>/v1/trail-checks/webhook/<tenant>` with basic authentication: any user name, and the tenant's
`webhook_secret` as the password. Tempa uses nothing of what a hook says; it only looks sooner. So a hook that comes
twice, late or not at all does no harm.

## Who can get around it

- **Bypassing the policy.** Whoever has *Bypass policies when completing pull requests* can merge without the check.
  Tempa records every merge of a pull request it has checked in the audit log (`decision_trail.merge`): what each commit
  rested on, the value that applied and the node that set it, and whether the policies were bypassed.
- **Changing the setting.** Lock `decision_trail_check` at a level to keep lower levels from changing it. Every change
  is a config version, and every result keeps the value it was judged with.
- **Pushing to the branch without a pull request.** Only a branch policy prevents that.

## When Tempa is unavailable

No status is posted and the last one stays. Where the status is required, pull requests with new commits wait until
Tempa is back; someone with the bypass right can complete one meanwhile, and Tempa records that once it looks again.
When Azure DevOps refuses or limits the calls, Tempa waits as long as it asks for, or from one minute up to an hour.

## Limits

- **An agent that Tempa does not manage is not detected.** Its commit is `missing`, like one made by hand. Whoever
  declares it says which it was; Tempa keeps the statement and cannot check it.
- A pull request that is opened and completed between two looks is never seen, so it has no result and no
  `decision_trail.merge` entry. Requiring the status prevents it, except for someone who bypasses the policy.
- A link between a commit and a session is a report by the developer's machine, not a proof
  ([telemetry.md](telemetry.md#decision-trail-678)).
- Microsoft does not document the settings of a status policy, so "required" is as Tempa reads them: when in doubt,
  look in Azure DevOps.
- Turning the check off posts `notApplicable`. Whether a policy that still requires the status accepts that was not
  tested: remove the policy when you turn the check off or remove the connection.
- Tested against a simulated Azure DevOps that answers as Microsoft's reference describes, not yet against a real
  organisation.

## Retention

Results and declarations are kept as long as pull request trails (`decision_trail_retention_days`), counted from the
last time Tempa saw the pull request open or closed it.
