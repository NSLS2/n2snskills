---
name: tiled-read
description: Read-only access to metadata and data in Tiled, the NSLS-II data access service, with the user's own read-only token. Use to list what an endstation's catalogs hold, to find Bluesky runs (the latest runs, a run by scan ID or uid, runs by plan, time or any metadata), to read a run's start and stop documents, its streams and columns, and to read small amounts of data. Works as recipes in two forms, a one-liner against the HTTP API piped to jq, or Python with the Tiled client already connected. Use whenever the user asks about runs, scans or measured data at a beamline ("latest runs at CHX", "metadata for scan 1234 at SMI", "what did we measure last night"), mentions Tiled, a catalog, a Bluesky run, a scan ID or a run uid, or wants to look at beamline data, even if they do not say Tiled. It never writes, deletes or creates API keys. To migrate code from databroker use databroker-to-tiled; to see why a Tiled request was slow or failed use tempo-traces.
---

# Tiled (read-only)

Tiled serves the metadata and data of NSLS-II measurements as a tree of nodes.
This skill reads it in two ways, and each recipe below gives one or both:

| | HTTP one-liner | Python |
| --- | --- | --- |
| Tool | `scripts/tiled_get.py PATH [NAME==VALUE ...]` piped to `jq` | `scripts/tiled_py.py -c CODE`, a file, or `-` for standard input |
| What it is | One `GET` of the Tiled HTTP API; prints the JSON answer | The Tiled Python client, connected, as `client` |
| Good for | Listing, searching, metadata. Starts in 0.2 s, no packages | Bluesky runs by scan ID, streams, **data**, and anything with several steps |
| Limits | Server info, whoami, `/metadata` and `/search` only; no data routes | The first run downloads packages; about 1 s to start after that |

Use the two scripts in place of `curl`, `http` and a hand-made client: they
read the server address from the site file and the token from its file, send
the token only to that server, and keep it off the command line. Both run with
`uv`. Paths in the recipes are relative to this skill's directory.

## Site facts

The server address and the token's name are not in this skill. The scripts
read them from `../_site/nsls2.env` (relative to this skill's directory; the
keys `TILED_URL`, `TILED_SCOPE`, `TILED_TOKEN_SUBPATH`, `TILED_TOKEN_HELPER`),
so there is nothing to look up before the first call. If a script says the
site file is missing or a key is not set, stop and tell the user the site data
is not deployed here; do not guess a host.

## The token is read-only

The token is the user's own Entra access token with the scope named by
`TILED_SCOPE` (`read_only`). The Tiled server maps that scope to the Tiled
scopes `read:metadata` and `read:data`, and to nothing else. So:

- It reads whatever the **user** may read, no more: a node the user has no
  access to answers 404, the same as a node that does not exist.
- It cannot write, delete, register data, create or revoke API keys, or use
  admin routes, whatever roles the account holds. `whoami` lists the account's
  roles, which may include write or admin scopes; the token does not carry
  them. Do not try a write to find out, and if the user asks for one, say that
  this skill is read-only.
- Never print, `cat`, decode or copy the token, and never sign in yourself.
  When a script says the token is missing, expired or rejected, it names the
  command the user runs on the host; pass that on and stop.

## How the tree is laid out

- A **container** holds other nodes; an **array** or **table** holds data.
  Every node has a structure family, `specs` that say what it represents,
  and `metadata`.
- The root holds one container per endstation, named in lower case (`chx`,
  `smi`; a beamline with several endstations has one container for each).
  Under an endstation are its catalogs. A container with the spec
  `CatalogOfBlueskyRuns` holds Bluesky runs keyed by uid; the other
  containers (`sandbox`, `processed` and the like) hold what people put
  there.
- A run (spec `BlueskyRun`) has the metadata `start` and `stop` (the Bluesky
  documents; `stop` is missing while a run is in progress or if it died). Its
  children are streams such as `primary` and `baseline`, which hold the
  columns, with the events along the first axis.

## Which catalog of runs to read

An endstation's runs are in `raw`, and at some endstations also in
`migration`. Two databases stand behind them, and they behave differently:

| | MongoDB-backed | PostgreSQL-backed |
| --- | --- | --- |
| Which catalogs | `raw` of the older endstations | `migration`, a copy of such a `raw`; and `raw` of the newest endstations, which never had MongoDB |
| How to tell | `CatalogOfBlueskyRuns` spec version `1`; `catalog.is_sql` is false | spec version `3.x`; `catalog.is_sql` is true |
| Newest first over HTTP | `sort==-time` | `sort==-`: the run written last comes first |
| Sorting that fails | Any other key, `sort==-` included: HTTP 500 | `sort==-time` runs into the time limit; `sort==-start.time` took 33 s on 250,000 runs. Sort a few results yourself instead |
| Quick searches | Scan ID, uid, time range, a metadata key with a time range | Scan ID, uid |
| Slow searches | A metadata key over the whole catalog | Time range, or any other metadata key: seconds on 250,000 runs, the time limit on millions |
| Run metadata | `start`, `stop`, `summary` | `start`, `stop` |
| A stream's columns over HTTP | `UID/STREAM/data`: one array per column | `UID/STREAM`: one array per detector, and a table `internal` with the scalar columns |

Prefer PostgreSQL when the endstation has it and it is current, with one
exception: to find runs by a time range or by metadata other than the scan
ID, search a MongoDB-backed `raw` where there is one, and then read the runs
you found from either catalog. A run has the same uid in both.

`migration` is filled by copying. Some endstations write every new run to
both catalogs, at others the copying is off and `migration` is behind, and one
writes new runs to `migration` only. Old runs were copied in later, so in a
`migration` the order written is not the order measured: the last runs
written are the newest ones while the endstation writes to it, but among the
runs a search finds, the one written last can be years old.

What each endstation had on 2026-12-12:

| `raw` backed by | `migration` | Endstations | Read |
| --- | --- | --- | --- |
| PostgreSQL | none | `cdi`, `hex`, `isr` (empty), `ixs`, `vppem` | `raw` |
| MongoDB | in step with `raw` | `arpes`, `csx`, `six`, `smi` | `migration` |
| MongoDB | ahead: new runs go only there | `xpdd` | `migration` |
| MongoDB | behind `raw` | `amx`, `bmm`, `chx`, `fmx`, `hxn`, `ios`, `iss`, `pdf`, `qas`, `srx`, `xpd`, `xpeem` | `raw` |
| MongoDB | empty | `cms`, `fxi`, `lix`, `rsoxs`, `ucal` | `raw` |
| MongoDB | none | `esm`, `haxpes`, `nyx`, `opls`, `tes`, `tst`, `xfm`, `xfp` | `raw` |
| no `raw` | | `c2qa`, `dep`, `dssi` | |

Moving an endstation to PostgreSQL is a planned operation, so the first
column changes rarely. Whether a `migration` keeps up can change on any day.
When the answer depends on recent runs and the table says `migration`, or the
table is months old, check with one lookup: is the newest run of `raw` in
`migration`?

```bash
uid=$(scripts/tiled_get.py /search/chx/raw 'sort==-time' 'page[limit]==1' 'fields==' | jq -r '.data[0].id')
scripts/tiled_get.py /metadata/chx/migration/"$uid" 'fields==' >/dev/null 2>&1 \
  && echo "migration has the newest run of raw" || echo "migration is behind raw"
```

```bash
scripts/tiled_py.py -c '
endstation = client["chx"]
print(endstation["raw"].keys().last() in endstation["migration"])
'
```

For an endstation that is not in the table, or a catalog you are unsure of,
read the spec versions:

```bash
scripts/tiled_get.py /search/chx 'fields==specs' \
  | jq -r '.data[] | [.id, (.attributes.specs | map(.name + " " + (.version // "")) | join(","))] | @tsv'
```

```bash
scripts/tiled_py.py -c '
for key, node in client["chx"].items():
    print(key, [s.name for s in node.specs], getattr(node, "is_sql", None))
'
```

Name the catalog you read in every answer. Some endstations have further
catalogs of runs with other names (a sandbox, a retired copy); read those only
when the user names them.

## Recipes

`chx`, `smi`, `raw`, `migration`, `1234` and `UID` are examples; put the real
endstation and the catalog chosen above in. Where the two kinds of catalog
differ, the recipe gives both forms. The recipes print times as
US Eastern clock time; keep one zone through an answer and name it. The `jq`
format has no zone name on purpose: `jq` 1.6 prints a wrong one (`EST` in
summer, `+0000`), so the zone is the `TZ` you set.

### Check the connection and who the token belongs to

```bash
scripts/tiled_get.py / | jq '{library_version, queries}'
scripts/tiled_get.py /auth/whoami \
  | jq '{type, identities: [.identities[] | {provider, id}], roles: [.roles[].name]}'
```

Keep the `jq` filter on `whoami`: the full answer also lists the user's API
keys and sessions, which nobody asked for.

### List a level of the tree

```bash
scripts/tiled_get.py /search 'fields==' 'page[limit]==100' | jq -r '.data[].id'
scripts/tiled_get.py /search/chx 'fields==structure_family' 'fields==specs' \
  | jq -r '.data[] | [.id, .attributes.structure_family, (.attributes.specs | map(.name) | join(","))] | @tsv'
scripts/tiled_get.py /search/chx/raw 'fields==' 'page[limit]==1' | jq '.meta.count'
```

```bash
scripts/tiled_py.py -c 'print(list(client))'
scripts/tiled_py.py -c 'print(len(client["chx"]["raw"]))'
```

### The latest runs in a catalog

MongoDB-backed, then PostgreSQL-backed; only the catalog and the sort differ:

```bash
scripts/tiled_get.py /search/chx/raw 'sort==-time' 'page[limit]==5' 'fields==metadata' \
    'select_metadata=={uid: start.uid, scan_id: start.scan_id, time: start.time, plan: start.plan_name, exit: stop.exit_status}' \
    'omit_links==true' \
  | TZ=America/New_York jq -c '.data[].attributes.metadata.selected | .time |= strflocaltime("%Y-%m-%d %H:%M")'
scripts/tiled_get.py /search/smi/migration 'sort==-' 'page[limit]==5' 'fields==metadata' \
    'select_metadata=={uid: start.uid, scan_id: start.scan_id, time: start.time, plan: start.plan_name, exit: stop.exit_status}' \
    'omit_links==true' \
  | TZ=America/New_York jq -c '.data[].attributes.metadata.selected | .time |= strflocaltime("%Y-%m-%d %H:%M")'
```

The Python form is the same for both:

```bash
scripts/tiled_py.py -c '
from datetime import datetime
from zoneinfo import ZoneInfo
zone = ZoneInfo("America/New_York")
for run in reversed(list(client["chx"]["raw"].values().tail(5))):
    start, stop = run.start, run.stop or {}
    when = datetime.fromtimestamp(start["time"], zone).strftime("%Y-%m-%d %H:%M %Z")
    print(start["scan_id"], start["uid"], when, start.get("plan_name"), stop.get("exit_status"))
'
```

All print the newest run first. On PostgreSQL that is the run written last,
and `.tail()` is the same: it is the latest run measured while the endstation
writes to that catalog, so check that the times in the answer are recent and
in order. An exit status of `null` or `None`
means the run has no stop document: it is still in progress, or it died.
`print(run)` is shorter, but it shows only the first 8 characters of the uid
and a time in the machine's local zone without naming it.

### A run by scan ID

Scan IDs repeat: an endstation resets its counter, so one number can name
several runs years apart. Ask for all of them, newest first; the count comes
first. Report the newest unless the user gave a date, say which run it is (uid
and date), and say how many others share the scan ID.

MongoDB-backed, where the server sorts; then PostgreSQL-backed, where `jq`
sorts the few runs found:

```bash
scripts/tiled_get.py /search/smi/raw 'filter[eq][condition][key]==start.scan_id' \
    'filter[eq][condition][value]==1234' 'sort==-time' 'fields==metadata' \
    'select_metadata=={uid: start.uid, scan_id: start.scan_id, time: start.time, plan: start.plan_name, exit: stop.exit_status}' \
    'omit_links==true' \
  | TZ=America/New_York jq -c '.meta.count, (.data[].attributes.metadata.selected | .time |= strflocaltime("%Y-%m-%d %H:%M"))'
scripts/tiled_get.py /search/smi/migration 'filter[eq][condition][key]==start.scan_id' \
    'filter[eq][condition][value]==1234' 'fields==metadata' \
    'select_metadata=={uid: start.uid, scan_id: start.scan_id, time: start.time, plan: start.plan_name, exit: stop.exit_status}' \
    'omit_links==true' \
  | TZ=America/New_York jq -c '.meta.count, ([.data[].attributes.metadata.selected] | sort_by(-.time)[] | .time |= strflocaltime("%Y-%m-%d %H:%M"))'
```

The Python form sorts the runs found itself, so it is the same for both:

```bash
scripts/tiled_py.py -c '
from datetime import datetime
from zoneinfo import ZoneInfo
from bluesky_tiled_plugins.queries import ScanID
zone = ZoneInfo("America/New_York")
found = client["smi"]["raw"].search(ScanID(1234, duplicates="all"))
print(len(found))
for run in sorted(found.values().head(50), key=lambda run: -run.start["time"]):
    start, stop = run.start, run.stop or {}
    when = datetime.fromtimestamp(start["time"], zone).strftime("%Y-%m-%d %H:%M %Z")
    print(start["scan_id"], start["uid"], when, start.get("plan_name"), stop.get("exit_status"))
'
```

In Python a catalog also takes a uid, or the first characters of one:
`client["smi"]["raw"]["UID"]`. It takes a scan ID too
(`client["smi"]["raw"][1234]`), but use the search above: on a
PostgreSQL-backed catalog that shortcut returns the run written last, which
in a `migration` can be the oldest run with that scan ID.

### The metadata of one run

A run's node is addressed by its uid. A start document can be many kilobytes
(`plan_args` often holds the full description of every detector), so look at
its keys and size first:

```bash
scripts/tiled_get.py /metadata/smi/raw/UID 'fields==metadata' 'omit_links==true' \
  | jq '.data.attributes.metadata | {start_keys: (.start | keys), start_bytes: (.start | tostring | length), stop}'
```

When the user asks for "the metadata" and nothing narrower, show the start
document without its long values, name the keys you left out, and show the
stop document:

```bash
scripts/tiled_get.py /metadata/smi/raw/UID 'fields==metadata' 'omit_links==true' \
  | jq '.data.attributes.metadata | .start |= with_entries(select((.value | tostring | length) < 300)) | {start, stop}'
```

```bash
scripts/tiled_py.py -c '
import json
run = client["smi"]["raw"]["UID"]
for key, value in run.start.items():
    text = json.dumps(value, default=str)
    print(key, "=", text if len(text) < 300 else f"({len(text)} characters, left out)")
print(json.dumps(dict(run.stop or {}), indent=1, default=str))
'
```

For named fields, let the server select them:

```bash
scripts/tiled_get.py /metadata/smi/raw/UID 'fields==metadata' 'omit_links==true' \
    'select_metadata=={plan: start.plan_name, detectors: start.detectors, exit: stop.exit_status, events: stop.num_events}' \
  | jq '.data.attributes.metadata.selected'
```

`start.uid`, `start.scan_id` and `start.time` identify the run. An endstation
adds keys of its own to the start document, and some repeat a field under
another name with another value; report those as they are, and do not use
them to identify the run or correct it.

### Runs that match metadata or a time range

Run these searches on a MongoDB-backed `raw` where the endstation has one,
whichever catalog you read the runs from afterwards. `filter[eq]` takes a key
of the metadata and a value written as JSON (so a string keeps its double
quotes). `filter[comparison]` takes an operator (`ge`, `gt`, `le`, `lt`), a
key and a value; times are Unix seconds. Filters combine; give a time range
whenever you can.

```bash
scripts/tiled_get.py /search/chx/raw 'filter[eq][condition][key]==start.plan_name' \
    'filter[eq][condition][value]=="count"' \
    'filter[comparison][condition][operator]==ge' 'filter[comparison][condition][key]==start.time' \
    "filter[comparison][condition][value]==$(date -d '2026-12-11 00:00 EST' +%s)" \
    'sort==-time' 'page[limit]==5' 'fields==metadata' \
    'select_metadata=={uid: start.uid, scan_id: start.scan_id, time: start.time}' 'omit_links==true' \
  | TZ=America/New_York jq -c '.meta.count, (.data[].attributes.metadata.selected | .time |= strflocaltime("%Y-%m-%d %H:%M"))'
```

```bash
scripts/tiled_py.py -c '
from tiled.queries import Key
from bluesky_tiled_plugins.queries import TimeRange
found = client["chx"]["raw"].search(
    TimeRange(since="2026-12-11", timezone="America/New_York")).search(Key("start.plan_name") == "count")
print(len(found))
for run in reversed(list(found.values().tail(5))):
    print(run.start["scan_id"], run.start["uid"], run.start["time"])
'
```

Give `TimeRange` its `timezone`: the default is the local zone, which a
sandbox may not have. Print the times as the latest-runs recipe does.

Where the only catalog is PostgreSQL-backed, the same filters work (leave the
`sort` out and order the results yourself), but they are slow: tell the user
it may take a while, keep the time range short, and make the request once.
The Python client repeats a request that timed out, so a search that is too
slow there puts its load on the server several times over; prefer the HTTP
form for it.

### The streams and columns of a run

Over HTTP the columns are in a different place for the two kinds of catalog
(see the table above). MongoDB-backed:

```bash
scripts/tiled_get.py /search/smi/raw/UID 'fields==specs' | jq -r '.data[].id'
scripts/tiled_get.py /search/smi/raw/UID/primary/data 'fields==structure' 'page[limit]==100' \
  | jq -r '.data[] | [.id, (.attributes.structure.shape | tostring), .attributes.structure.data_type.kind] | @tsv'
```

PostgreSQL-backed:

```bash
scripts/tiled_get.py /search/smi/migration/UID 'fields==specs' | jq -r '.data[].id'
scripts/tiled_get.py /search/smi/migration/UID/primary 'fields==structure' 'page[limit]==100' \
  | jq -r '.data[] | if .attributes.structure.columns then "\(.id) (table): \(.attributes.structure.columns | join(", "))" else "\(.id)\t\(.attributes.structure.shape | tostring)\t\(.attributes.structure.data_type.kind)" end'
```

In Python, `run.v2` gives the same layout for both:

```bash
scripts/tiled_py.py -c '
run = client["smi"]["raw"]["UID"]
print(list(run))
for name, column in run.v2["primary"]["data"].items():
    print(name, column.shape, column.dtype)
'
```

### Read a little data (Python)

Look at the shapes first (the recipe above), then read only the columns or the
slice the question needs. A detector column can be gigabytes.

```bash
scripts/tiled_py.py -c '
data = client["smi"]["raw"]["UID"].v2["primary"]["data"]
print(data.read(variables=["time", "COLUMN"]).to_dataframe())
print(data["IMAGE_COLUMN"][0, 0, :5, :5])
'
```

## Rules

- **Small requests.** The server is shared and a catalog holds hundreds of
  thousands of runs. Give every search a `page[limit]` (1 to 300; the helper
  uses 20 when there is none), ask only for the `fields` you use, add
  `select_metadata` (a JMESPath expression; its result is in
  `metadata.selected`) and `omit_links==true`. In Python use `.head(N)`,
  `.tail(N)`, `.first()` and `.last()` on `keys()`, `values()` or `items()`,
  and never `list()` a whole catalog of runs.
- **Sort and search as the catalog's database allows** (the table under
  "Which catalog of runs to read"). The wrong sort key is not refused quickly:
  it answers HTTP 500 on MongoDB and runs for a minute on PostgreSQL, and a
  slow search holds a database that every beamline shares. If a request
  times out, do not send it again: narrow it, or use the other catalog.
- **Counts are estimates.** The `structure.count` of a node in a listing, the
  `.meta.count` of a search and `len()` in Python can disagree. Report a count
  as approximate, and use `.meta.count` or `len()` of the search you mean.
- **Times** are Unix seconds (`start.time`). Convert them as the recipes do
  and say which zone you report. The time in a run's printed form
  (`print(run)`) is in the machine's local zone and does not say so.
- **Say what you did not find.** HTTP 404 means no such node or no access;
  an empty search means nothing matched in that catalog. Neither means the
  data does not exist somewhere else: say which catalog you searched, and
  when `migration` is behind or empty, that the run may be in `raw`. Do not
  guess keys, uids or scan IDs.
- **Errors.** A non-zero exit is a failed request, never an empty result.
  `tiled_get.py` prints the server's message and the Tiled request ID on
  standard error; that ID is what the `tempo-traces` skill takes to show where
  the request failed. Report an HTTP 5xx with its request ID; do not retry it
  in a loop.
- **Metadata names people and proposals.** When the user asks for a run's
  metadata, its own operator, sample and proposal are part of the answer.
  Do not compile lists of people across runs.
- A key with characters other than letters, digits, `.`, `_`, `~` and `-` is
  not accepted in a `tiled_get.py` path; use Python for that node.

## Self-Improvement

When this skill is used, capture what would have saved time: a recipe that
was missing (as a one-liner, as Python, or both), a query or parameter that
behaved differently from what is written here, a server limit, or a row of
the endstation table that no longer matches what the server shows (give the
date you checked). Recipes use invented keys, uids and values, never a real
run's metadata.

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
