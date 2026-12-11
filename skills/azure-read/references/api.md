# Azure, Log Analytics and Graph API notes

What `scripts/azure_read.py` calls, the API versions and fields it uses, and
what the gateway leaves out. `SUB` is `AZURE_SUBSCRIPTION_ID` from the site
file. The API versions are in `API` at the top of the script. Check a newer
version against Microsoft's REST reference before you change one.

## Paths (all `GET`)

| Command | Gateway | Path | Parameters |
| --- | --- | --- | --- |
| `status` | ARM | `/subscriptions/SUB` | `api-version=2022-12-01` |
| `usage REGION` | ARM | `/subscriptions/SUB/providers/Microsoft.CognitiveServices/locations/REGION/usages` | `api-version=2024-10-01` |
| `models REGION` | ARM | `.../Microsoft.CognitiveServices/locations/REGION/models` | `api-version=2024-10-01` |
| `resource-groups` | ARM | `/subscriptions/SUB/resourcegroups` | `api-version=2021-04-01` |
| `resources` | ARM | `/subscriptions/SUB[/resourceGroups/RG]/resources` | `api-version=2021-04-01`, `$filter=resourceType eq 'TYPE'` |
| `role-assignments` | ARM | `SCOPE/providers/Microsoft.Authorization/roleAssignments`, then `/subscriptions/SUB/providers/Microsoft.Authorization/roleDefinitions` for the names | `api-version=2022-04-01`, `$filter=assignedTo('ID')` |
| `activity-log` | ARM | `/subscriptions/SUB/providers/Microsoft.Insights/eventtypes/management/values` | `api-version=2015-04-01`, `$filter=eventTimestamp ge ... and eventTimestamp le ...[ and resourceGroupName eq 'RG']`, `$select` |
| `get PATH` | ARM | `PATH` (under `/subscriptions`) | `--api-version`, `--param` |
| `workspaces` | ARM | `/subscriptions/SUB/providers/Microsoft.OperationalInsights/workspaces` | `api-version=2022-10-01` |
| `logs` | Logs | `/v1/workspaces/CUSTOMER_ID/query` | `query`, `timespan` |
| `user` | Graph | `/v1.0/users/ID-OR-UPN` | `$select` |
| `user-manager` | Graph | `/v1.0/users/ID-OR-UPN/manager` | `$select` |
| `user-groups` | Graph | `/v1.0/users/ID-OR-UPN/transitiveMemberOf` | `$select`, `$top=999` |
| `group NAME` | Graph | `/v1.0/groups` | `$filter=displayName eq 'NAME'`, `$select` |
| `group ID` | Graph | `/v1.0/groups/ID` | `$select` |
| `group-members` | Graph | `/v1.0/groups/ID/members` or `/transitiveMembers` | `$select`, `$top=999` |

`logs WORKSPACE` with a name first lists the workspaces (ARM) to find the
customer ID. Pass the customer ID to skip that request.

## The allow lists

The script's `ARM_ALLOWED`, `LOGS_ALLOWED` and `GRAPH_ALLOWED` and the
`path_reg` lists of the gateway's three access rules for this skill (Azure
Resource Manager, Log Analytics and Graph; named in the site notes) are the same
lists.
HAProxy matches them without regard to case, and so does the script. Change both
together:

```text
ARM             ^/subscriptions(/[0-9a-f-]{36}(?!.*(\.\.|%2e|%2f|%5c))(/.*)?)?$
Log Analytics   ^/v1/workspaces/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/query$
Graph           ^/v1\.0/users/[^/%]+$
                ^/v1\.0/users/[^/%]+/(manager|transitiveMemberOf)$
                ^/v1\.0/groups$
                ^/v1\.0/groups/[^/%]+$
                ^/v1\.0/groups/[^/%]+/(members|transitiveMembers)$
```

Every rule allows `GET` only. Query parameters are not limited by the gateway,
only by the script.

Not published, on purpose:

- Any `POST`, `PUT`, `PATCH` or `DELETE`, including ARM actions such as
  `listKeys`, `listSecrets` and `regenerateKey`. Reader could not call them
  anyway.
- `/providers/...` and `/tenants` at the root of ARM: everything is under the
  subscription.
- Graph `/users` as a list (no searching the whole directory: use `bnl-ldap`),
  `/users/ID/memberOf` (it needs `Directory.Read.All`, which the app does not
  hold), `/me`, applications, service principals, sign-in and audit logs.
- Azure Resource Graph and Cost Management: they need new rules first.

## Paging

ARM lists return `value` and `nextLink`; Graph returns `value` and
`@odata.nextLink`. The links point at `management.azure.com` or
`graph.microsoft.com`. The script accepts a link only if it is https, has that
host with no user and no port other than 443, and has the same path as the
request it continues.
It then sends only the path and query to the gateway, where the allow list is
checked again. A command follows up to `--max-pages` links (default 5, at most
20) and prints the rest as `next`. `--next LINK` continues from there, on the
same command.

Log Analytics has no paging. It returns at most 500,000 rows or 64 MB, and the
script reads at most 100 MiB. Keep queries small with `take` or `summarize`.

## Log Analytics by GET

The query API takes `GET /v1/workspaces/ID/query?query=KQL&timespan=DURATION`
as well as a `POST` with a JSON body. The gateway allows only `GET`, so the KQL
travels in the URL. HAProxy's buffer (`tune.bufsize`, 32 kB) limits the request
line, and the script refuses a query string over 8000 characters before it
sends anything. `--timespan` is an ISO 8601 duration (`PT30M`, `PT6H`, `P7D`) or
`START/END` in UTC (`2026-12-01T00:00Z/2026-12-02T00:00Z`).

An answer can be partial: HTTP 200 with the rows and an `error` object (for
example a query that hit a limit). The script prints that error to standard
error and still prints the rows.

## Fields returned

- `usage`: `name` (the quota name, such as `OpenAI.GlobalStandard.gpt-4o`),
  `current`, `limit`, `unit`.
- `models`: `kind`, `format`, `name`, `version`, `lifecycleStatus`,
  `isDefaultVersion`, `deprecation`, `capabilities` (as Azure gives them,
  including `maxContextToken` and `maxOutputToken` where Azure publishes them),
  and `skus` with `name`, `usageName`, `deprecationDate` and `capacity`
  (`default`, `maximum`).
- `resources`: `name`, `type`, `resourceGroup`, `location`, `kind`, `sku`,
  `id`. `resource-groups`: `name`, `location`, `tags`.
- `role-assignments`: `role` (the role name, or the definition ID if the name is
  not found), `principalId`, `principalType`, `scope`, `createdOn` and
  `condition` if set. The principal is an object ID: look it up with `user` or
  `group`.
- `activity-log`: `time`, `time_eastern`, `operation`, `status`, `subStatus`,
  `caller`, `resourceId`, `level`, `correlationId`, and `properties` with
  `--details`. The log keeps 90 days.
- `workspaces`: `name`, `resourceGroup`, `location`, `customerId`,
  `retentionInDays`, `sku`.
- `logs`: `workspace`, `timespan` and `tables`, one entry per result table
  (most queries give one, `PrimaryResult`; a `fork` gives one per branch), each
  with `name`, `columns`, `row_count` (all rows returned) and `rows` as objects
  keyed by column, at most `--limit` per table.
- Graph `user`: `id`, `displayName`, `userPrincipalName`, `mail`, `jobTitle`,
  `department`, `officeLocation`, `accountEnabled`, `userType`. Groups:
  `id`, `displayName`, `description`, `mail`, `securityEnabled`,
  `mailEnabled`, `groupTypes`, `onPremisesSyncEnabled`. Members and memberships
  add `type` (`user`, `group`, `servicePrincipal`, ...).
- `get`: the answer as Azure gives it, masked. A list with a `nextLink` is
  returned as `items` and `next`, like the other list commands.

## Masking

`clean()` walks the whole answer before printing. It masks keys as well as
values. It replaces a value under a key that matches `SENSITIVE_KEY` (password,
secret, pwd, token, credential, api-key, key names of storage and Service Bus) with
`[redacted]`; if that value is an object or a list, every value inside it is
replaced too (an ARM parameter `{"dbPassword": {"type": ..., "value": ...}}`).
One exception: a number or `true`/`false` stays when the key's only secret-like
word is `token`, because the model catalog gives token limits as strings
(`"maxContextToken": "128000"`). A number under a password or secret key is
masked.

`mask_text()` runs on every other string, and on error messages before they are
cut to length. First, every JSON object inside the text (a `Properties` cell of
a log row, an error that quotes a request) is decoded and passed through
`clean()`, so a secret nested under a secret key
(`{"dbPassword": {"value": ...}}`) is hidden; an object with nothing to hide is
left as written. Text cut short inside many braces stops that scan after 100
failed starts, and an object nested too deep to walk is skipped. Then
`TEXT_MASKS` runs over all of it: private key blocks, `Authorization` headers,
bearer and basic credentials, JWTs, `NAME=value` pairs for account keys, SAS signatures
(`sig=`), passwords and client secrets (also with a prefix such as
`AZURE_CLIENT_SECRET=`, and quoted values as a whole), `"password": "..."` and
`"password": 1234` in embedded JSON (a number under a key that is only about
tokens stays), `--password VALUE` options, passwords in URLs, and GitHub, AWS
and Slack token shapes. The script prints how many values it masked. The
masking is a safety net for free text, not a guarantee.

## Retries and limits

- At most 30 requests per command, pages and retries included. Not counted: the
  shared library connects again once when the gateway has closed a kept-alive
  connection, and only for that, so a request is sent at most twice.
- 429, 500, 502, 503, 504, a time out or a lost connection: up to two retries per
  request, after `Retry-After` seconds when given (else 1 s, then 2 s), with at
  most 30 s of waiting per command. HAProxy's own 503 "No backend token" is not
  retried.
- The shared library allows 60 s per request and keeps at least 0.1 s between
  requests after the first two. The gateway limits each source address to 100
  requests per 10 s (logged, not enforced).

## Checked against the live gateway

8 December 2026, through the gateway (record the
date, the command and what differed when something changes):

- Worked with the API versions above: `status`, `usage eastus2`,
  `models eastus2`, `resource-groups`, `resources --type`, `role-assignments
  --group`, `activity-log --since 7d` (1000 events in 5 pages, `next` set),
  `workspaces`, `get .../resources --param '$top=2'` over three pages and then
  `--next`, `user`, `user-manager`, `user-groups` (1149 groups in one page with
  `$top=999`), `group NAME`, `group-members NAME`.
- The model catalog gives every capability as a string, numbers included
  (`"maxContextToken": "128000"`). Masking leaves a number or `true`/`false`
  under a secret-like key alone for this reason.
- The gateway first answered every HTTP/1.1 request with 400 "The request is
  badly formed" from Microsoft: HAProxy talked HTTP/2 to the backends and sent
  no `:authority` for an HTTP/1.1 client's request. Fixed in the rules by
  offering only HTTP/1.1 to the Microsoft backends (`alpn: http/1.1`). Until
  that was deployed, these checks sent the request target in absolute form.
- `role-assignments` reads the role definitions in one request: 1005 came back
  in one page with no `nextLink`.

9 December 2026, after the GET and HTTP/1.1 rules were deployed
(NSLS2/ansible#5252), with the script as it is:

- `status`, `usage`, `resource-groups`, `workspaces`, `user-manager` and
  `group` work with no workaround.
- `logs` by `GET` works: a `summarize` gave one table, `PrimaryResult`; a
  `fork` of two branches gave two tables, both named `GenericResult`. A KQL
  error comes back as 400 with `SyntaxError` and `SYN0002` in the inner errors.
  The protected table `ApiManagementGatewayLlmLog` gives 0 rows, not an error.
- A `POST` to the Log Analytics route gets 405 from HAProxy.

10 December 2026:

- API Management lists (`get .../Microsoft.ApiManagement/service/NAME/subscriptions`)
  return a `nextLink` with the default port written out
  (`https://management.azure.com:443/...`). The script refused it until it
  accepted port 443.
