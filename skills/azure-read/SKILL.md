---
name: azure-read
description: >
  Read-only lookups in the NSLS-II Azure subscription and the BNL Entra directory through a read-only gateway, with
  the user's own Entra token: Azure OpenAI and AI Services quota and the model catalog of a region (versions, SKUs,
  capacity, context and output token limits), resource groups and resources, role assignments with role names, the
  activity log (who changed what), any other Azure Resource Manager GET, Log Analytics workspaces and KQL queries, and
  in Microsoft Graph a user, their manager and groups, a group and its members. Use whenever the user asks about
  Azure quota, models, resources, permissions, deployments that changed, gateway or app logs in Log Analytics, or
  Entra users and groups, even if they only say "check Azure" or "run this KQL". It never changes anything and needs
  no Azure login or az CLI.
---

# azure-read

Read-only access to Azure Resource Manager (ARM), Log Analytics and Microsoft
Graph, so you can answer Azure questions from the real state instead of
guessing. `scripts/azure_read.py` sends only `GET` requests, to a fixed list of
paths, to a read-only gateway. The gateway checks the user's Entra token and its
role, then reads Azure as an app that has Reader on one subscription and a few
Graph read permissions. **No Azure credential exists on this machine**, and
`az login` is not needed.

Prerequisite is [uv](https://docs.astral.sh/uv/); the script uses only the
Python standard library. Run it from the skill directory:

```bash
scripts/azure_read.py --help
scripts/azure_read.py status
scripts/azure_read.py usage eastus2 --name gpt-4o
scripts/azure_read.py models eastus2 --name gpt-5
scripts/azure_read.py resources --group RG --type Microsoft.Web/sites
scripts/azure_read.py role-assignments --assignee OBJECT_ID
scripts/azure_read.py activity-log --group RG --since 24h
scripts/azure_read.py workspaces
scripts/azure_read.py logs WORKSPACE 'AppRequests | summarize count() by ResultCode' --timespan PT6H
scripts/azure_read.py user someone@bnl.gov
scripts/azure_read.py group-members 'GROUP NAME' --transitive
```

Run `status` first in a session: it shows whether the token holds the role,
how many minutes it has left, and that the gateway can read the subscription.
Output is JSON. List commands return `items`, `count` and `next`. A `next` link
means there is more: rerun the same command with `--next LINK`, or raise
`--max-pages` (default 5, at most 20). Paths, API versions, fields and limits
are in [references/api.md](references/api.md).

## Site data

Nothing about the site is in this skill. The three gateway addresses, the role,
the subscription ID and the token file come from `../_site/nsls2.env` (the
`AZURE_*` keys, `GRAPH_API_URL` and the `OBS_*` token keys). The explanation,
including who holds the role, what the gateway's app may read and how its token
is kept, is in `../_site/nsls2.md`, section "Azure and Microsoft Graph". The
script reads the file as data and sends the token only to hosts under the site
domain. If the file or a key is missing, say so and do not guess hosts.

## Which command answers what

| Question | Command |
| --- | --- |
| How much Azure OpenAI or AI Services quota is used and left in a region? | `usage REGION [--name TEXT]` |
| Which models and versions can be deployed in a region, with which SKUs, capacity and token limits? | `models REGION [--name TEXT] [--format OpenAI]` (token limits are under `capabilities`, such as `maxContextToken`) |
| What is in the subscription or a resource group? | `resource-groups`, `resources [--group RG] [--type TYPE]` |
| Who has which Azure role, here or through a group? | `role-assignments [--group RG \| --scope ID] [--assignee OBJECT_ID]` |
| Who changed or deleted something, and when? | `activity-log [--group RG] [--since 7d] [--details]` |
| Any other ARM read (a resource's properties, a deployment, a policy) | `get PATH --api-version V [--param NAME=VALUE]` |
| What do the logs say (APIM gateway, App Service, containers)? | `workspaces`, then `logs WORKSPACE 'KQL' [--timespan P7D]` |
| Who is this person in Entra, who is their manager, which groups are they in? | `user ID-OR-UPN`, `user-manager ...`, `user-groups ...` |
| What is this group and who is in it? | `group NAME-OR-ID`, `group-members NAME-OR-ID [--transitive]` |

Graph lookups take an object ID or a user principal name (`name@bnl.gov`). To
find someone by name, life number or department, use `bnl-ldap` first and pass
the UPN here.

## Rules

- **Read-only, three APIs.** There is no way to create, change, delete, start,
  restart, deploy or grant anything, and none must be added. If the user wants a
  change, write the exact `az` command or a script for them to run in their own
  shell. The script refuses any path off its list and takes the hosts only from
  the site file. Do not run `az` yourself, and never call
  `management.azure.com`, `api.loganalytics.io` or `graph.microsoft.com`
  directly.
- **Never print the token** or put it on a command line. It is in the file named
  by the site data under `${N2SN_CREDS_DIR:-$XDG_RUNTIME_DIR/nsls2/creds}`; do
  not `cat` it. Do not ask the user to paste it, and never try to create or
  refresh one yourself.
- **Reader is the limit, not the user's own rights.** Everyone with the role
  reads the same data. Keys, secrets and connection strings cannot be read
  (`listKeys` and other POST actions are not allowed). Protected Log Analytics
  tables, such as the AI gateway's prompt logs, return 0 rows: that means "not
  visible", not "empty". Say so when it matters.
- **Masking is a convenience, not a control.** Tags, resource properties, log
  rows and error messages are free text. The script hides anything under a key
  named like a secret and a few common shapes in text (passwords, keys, SAS
  signatures, bearer tokens), but not every way a secret can be written. If
  something still looks like a secret, do not repeat it: tell the user where it
  is, so that it is removed and rotated.
- **Keep queries small.** End KQL with `| take N`, `| summarize` or a
  `| project` of the columns you need, and choose the shortest `--timespan` that
  answers the question (default `P1D`). `--limit` (default 100, at most 1000)
  caps the rows printed per table, not the rows Log Analytics returns. A query
  over 8000 characters once encoded is refused, because the gateway takes it in
  the URL.
- **Keep it small.** A command makes one request per page, and the script stops
  at 30 requests including retries and pages, waiting at most 30 seconds in
  total before retries. Prefer filters (`--group`, `--type`, `--name`,
  `--assignee`) to more pages, and do not loop over many resources or users
  without the user's agreement.
- **Times.** ARM and Log Analytics return UTC. `activity-log` adds
  `time_eastern`; convert other times to US Eastern before you report them.
- **Content goes to the model.** Resource names, IP addresses, log rows and
  directory data are internal. The NSLS-II AI policy still applies. Use only what
  the question needs, and do not copy directory data (names, groups, managers)
  into files or repositories.

## Errors

- **Token missing, unreadable or expired:** the message names the helper the
  user runs on the host (from the site file). The token lasts about an hour. Ask
  for a refresh, do not try to sign in, and rerun the command afterwards.
- **"Token rejected":** the gateway refused the user's token. Same remedy.
- **"your account lacks the ... role":** the user does not hold the role named in
  the site file. Report it; retrying will not help, and do not look for a way
  round it.
- **"lacks the ... scope":** the token is not a user token for the API; refresh
  it.
- **"the gateway has no Azure token yet":** the gateway's token minter has not
  loaded its own Azure token. Tell the user; an administrator looks at it.
- **HTTP 401 from Microsoft with an `error.code`:** Microsoft refused the
  gateway's own token, not the user's. Same as above.
- **HTTP 403 with `AuthorizationFailed` or `Authorization_RequestDenied`:** the
  question is outside what the gateway's app may read (another subscription, a
  POST action, a Graph permission it does not have). Report it.
- **HTTP 400 from Log Analytics:** usually a KQL error; the inner message names
  it (for example `SyntaxError ... at 'wherex'`). Fix the query.
- **HTTP 404 with no JSON:** the path is not published by the gateway, or the
  gateway is not deployed. **With JSON** (`ResourceNotFound`,
  `ResourceGroupNotFound`, `Request_ResourceNotFound`): the name or ID is
  wrong.
- **HTTP 405:** the gateway does not allow that method on that path.
- **429, 5xx or a connection error:** the script retries twice within its
  budget, then stops. Say so; do not hammer it.

## Self-Improvement

After using this skill:

1. **If a command failed against the real service** (a field, path, filter or
   API version that differs): fix `scripts/azure_read.py`, add a test with the
   real shape in `tests/test_azure_read.py`, and record it in
   `references/api.md`.
2. **If a question needed a lookup the commands cannot do**: if it is an ARM
   `GET` under the subscription, use `get` and consider a command for it. For a
   new Graph path or another Azure API, add a command only if it is a safe `GET`
   on data that holds no secrets. Add its path to the script's allow lists
   **and to the `path_reg` lists of the gateway's rules** (the site notes say
   where they are kept; the two must stay identical), and add a test that
   proves nothing else opened up.
3. **If a secret got through the masking**: tell the user where it is, so that
   it is removed and rotated. Add a pattern only for a shape that Azure itself
   writes often, as one simple line with a test; keep the list short.
4. **If a workaround was needed**: write it next to the guidance it changes.

**Proposing the change.** The installed copy of this skill is read-only and
shared by every NSLS-II user, so do not edit it; the updates described above are
proposals. When something here was wrong or missing and the lesson would help
other users, tell the user at the end of the task what should change and why,
and encourage them to open a pull request to `NSLS2/n2snskills`. If they agree,
make the change in a worktree of that repository based on `upstream/main` and
follow the `nsls2-commit` skill to commit it and hand over the pull request
command. A lesson that only applies to one repository belongs in that
repository's `AGENTS.md` instead. Suggest this once per session and do not
interrupt the task for it.
