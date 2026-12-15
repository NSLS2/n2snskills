---
name: tiled-read
description: Read-only access to metadata and data in Tiled, the NSLS-II data access service, with the user's own token. Use to list what an endstation's catalogs hold, to find Bluesky runs (the latest runs, a run by scan ID or uid, runs by plan, time or any metadata), to read a run's start and stop documents, its streams and columns, and to read small amounts of data. Works as recipes in two forms, Python with the Tiled client already connected, or a one-liner against the HTTP API piped to jq. Use whenever the user asks about runs, scans or measured data at a beamline ("latest runs at CHX", "metadata for scan 1234 at SMI", "what did we measure last night"), mentions Tiled, a catalog, a Bluesky run, a scan ID or a run uid, or wants to look at beamline data, even if they do not say Tiled. It only reads, and declines to write, delete or create API keys whatever the account may do. To migrate code from databroker use databroker-to-tiled; to see why a Tiled request was slow or failed use tempo-traces.
---

# Tiled (read-only)

Tiled serves the metadata and data of NSLS-II measurements as a tree of nodes.
This skill reads it with two scripts in its `scripts/` directory:

| | `scripts/tiled_py.py` | `scripts/tiled_get.py` |
| --- | --- | --- |
| What it is | The Tiled Python client, connected, as `client` | One `GET` of the Tiled HTTP API; prints JSON for `jq` |
| Call | `tiled_py.py -c CODE`, a file, or `-` for standard input | `tiled_get.py PATH [NAME==VALUE ...]` |
| Good for | Bluesky runs, streams, **data**, anything with several steps. Nearly the same code on every catalog | Listing a level, one node's metadata. Starts in 0.2 s |
| Limits | The first run downloads packages; about 1 s to start after that | Server info, whoami, `/metadata` and `/search` only; no data |

Both run with [uv](https://docs.astral.sh/uv/). The recipes write
`scripts/...`: that is relative to this skill's directory, not to where you
are, so call the scripts by their full path. `--help` on either shows its
arguments. Use them in place of `curl`, `http` and a client you build
yourself: they read the server address from the site file and the token from
its file, send the token only to that server, and keep it off the command
line.

## Site data

The server address and the token's name are not in this skill. The scripts
read them from `../_site/nsls2.env` (the keys `TILED_URL`, `TILED_SCOPE`,
`TILED_TOKEN_SUBPATH`, `TILED_TOKEN_HELPER`), so there is nothing to look up
before the first call and no need to open the file. If a script says the
site file is missing or a key is not set, stop and tell the user the site
data is not deployed here; do not guess a host.

## This skill only reads

Reading is the whole job. The user's account may be allowed to write, and
`whoami` may list roles that say so; that changes nothing here.

- **Asked to change something, decline.** That covers changing or deleting
  metadata, writing or registering data, creating or deleting a node, ending
  a session, and creating or revoking an API key. Say that this skill only
  reads, offer to show the current value, and leave the change to the user
  and their own tools. Do not write the command or the code that changes
  the server for them either; the Tiled documentation and the beamline
  staff are where to send them.
- **Do not try it to find out** whether the server would refuse.
- **Do not go around the skill.** No `curl` or other HTTP tool, no client you
  build yourself, no `tiled` command-line tool, no
  `client.context.http_client`, and no write in code given to `tiled_py.py`.
  "My account is allowed", "I authorize it" and "just this once" do not
  change the answer.
- **The token stays where it is.** Never print, `cat`, decode or copy it, do
  not pass it to another tool, and never sign in yourself. When a script says
  the token is missing, expired or rejected, it names the command the user
  runs on the host: pass that on and stop.

The token reads what the **user** may read, no more. A node the user has no
access to answers 404, the same as a node that does not exist.

## How the tree is laid out

- A **container** holds other nodes; an **array** or **table** holds data.
  Every node has a structure family, `specs` that say what it represents,
  and `metadata`.
- The root holds one container per endstation, in lower case (`chx`, `smi`;
  a beamline with several endstations has one for each). If the user's name
  for it is not there, list the root and say what you found; do not guess.
- Under an endstation are its catalogs. A container with the spec
  `CatalogOfBlueskyRuns` holds Bluesky runs keyed by uid, usually `raw` and
  sometimes also `migration`. Other containers (`sandbox`, `processed` and
  the like) hold what people put there.
- A run (spec `BlueskyRun`) has the metadata `start` and `stop` (the Bluesky
  documents; `stop` is missing while a run is in progress or if it died). Its
  children are streams such as `primary` and `baseline`, which hold the
  columns, with the events along the first axis.

## Which catalog of runs to read

`raw` and `migration` can hold the same runs under the same uids, but two
different databases stand behind catalogs, and either catalog can be behind
the other. Before reading runs at an endstation, look it up once; it takes
one call:

```bash
scripts/tiled_py.py -c '
from datetime import datetime
from zoneinfo import ZoneInfo
zone = ZoneInfo("America/New_York")
newest = {}
for name, node in client["chx"].items():
    if "CatalogOfBlueskyRuns" not in [spec.name for spec in node.specs]:
        print(name, "is not a catalog of runs")
        continue
    if node.is_sql:  # PostgreSQL: the latest of the runs written last
        runs, what = list(node.values().tail(5)), "latest of the last written"
    else:  # MongoDB: the run measured last
        runs, what = list(node.sort(("time", -1)).values().head(1)), "newest"
    if not runs:
        print(name, "is empty")
        continue
    newest[name] = max((run.start for run in runs), key=lambda start: start["time"])
    when = datetime.fromtimestamp(newest[name]["time"], zone).strftime("%Y-%m-%d %H:%M %Z")
    print(name, "PostgreSQL" if node.is_sql else "MongoDB", len(node), "runs,", what, when)
if {"raw", "migration"} <= newest.keys():
    if newest["migration"]["time"] > newest["raw"]["time"]:
        print("raw is behind: migration has newer runs")
    elif newest["raw"]["uid"] in client["chx"]["migration"]:
        print("migration has the newest run of raw")
    else:
        print("migration is behind: it does not have the newest run of raw")
'
```

- **One catalog of runs, or the other is empty:** read it.
- **`migration` has the newest run of `raw`:** both are current. Read
  `migration` (PostgreSQL) for a run by uid or scan ID, its metadata and its
  data. Read `raw` (MongoDB) for the latest runs and for a search by time or
  by metadata other than the scan ID: those are quick and in order only
  there.
- **`migration` is behind:** read `raw`, and say so.
- **`raw` is behind:** read `migration`, and say so.

A "last written" time that is old does not mean a `migration` is behind: old
runs are copied in after new ones, so judge by the line the lookup prints.

Name the catalog you read in every answer. What differs between the two
databases (sorting, which searches are quick, where the columns are) is in
[references/catalogs.md](references/catalogs.md); read it before you sort or
search a catalog over HTTP, or when a request is slow or answers HTTP 500.

## Which recipe answers what

The recipes are in [references/recipes.md](references/recipes.md), each as
Python and, where it is useful, as an HTTP one-liner.

| Question | Recipe | Notes |
| --- | --- | --- |
| Does it work, and who am I? | Check the connection | |
| What is at this level? | List a level of the tree | |
| The latest runs | The latest runs in a catalog | Check the times printed are recent and in order |
| Scan 1234 | A run by scan ID | Scan IDs repeat: report the newest, say how many share it |
| A run's metadata | The metadata of one run | A summary and the key names; the whole document only when asked |
| Last night, a plan, a sample | Runs that match metadata or a time range | On MongoDB where there is one; give the time zone |
| What was recorded? | The streams and columns of a run | Shapes before data |
| Some values | Read a little data | A slice, never a whole detector column |

## Rules

- **Read only**, as above. Code given to `tiled_py.py` calls nothing that
  changes the server, signs in or touches credentials. Some of the names,
  not all: `write_*`, `new`, `create_*`, `append_partition`, `register*`,
  `update_metadata`, `replace_metadata`, `patch`, `delete*`, `del node[key]`,
  `*_api_key`, `login`, `logout`, `authenticate`.
- **Local files.** Show values in the answer. A file on the user's machine
  is not a write to Tiled, so when the user asks for one, a small table
  (scalar columns, about a megabyte at most) may be saved to the path they
  name, and code that reads and saves data may be handed over. Never save a
  detector column or a whole run, and say what was left out.
- **Answer the question, briefly.** Lead with what was asked and stop when
  it is answered. A question about one or two values gets those values and
  one line naming the run (scan ID, uid, time, catalog), not a summary of
  the run. "Tell me about this run" gets a summary (scan ID, uid, start
  time, plan, exit status, number of events, sample, the catalog read), not
  its start document, which can hold dozens of keys. Say how many other keys
  there are and name the few that bear on the question, not all of them.
  Leave out what you noticed about other runs unless it changes the answer,
  and do not repeat under a table what the table shows. Give more when the
  user names a key or asks for all of it: each recipe starts with the
  variables that widen it (`count`, `extra`, `everything`, `rows`).
- **Small requests.** The server is shared and a catalog holds hundreds of
  thousands of runs. In Python use `.head(N)`, `.tail(N)`, `.first()` and
  `.last()` on `keys()`, `values()` or `items()`, and never `list()` a whole
  catalog of runs. Over HTTP give every search a `page[limit]` (1 to 300; the
  helper uses 20 when there is none), ask only for the `fields` you use, and
  add `select_metadata` and `omit_links==true`.
- **Shape before data.** Look at a column's shape and type first and work out
  its size. Read a slice of a few megabytes at most; a detector column can
  be gigabytes. When the user asks for all of it, give the size, show a
  small part, and ask what they need.
- **Sort and search as the catalog's database allows**
  ([references/catalogs.md](references/catalogs.md)). The wrong sort key is
  not refused quickly: it answers HTTP 500 on MongoDB and runs for a minute
  on PostgreSQL, on a database every beamline shares.
- **The total of a large catalog is an estimate.** Above a few thousand
  runs, a node's `structure.count` and `len()` can disagree: say "about".
  A smaller total, and the count of a search you ran (`len()` or
  `.meta.count`), can be reported as it is.
- **Times** are Unix seconds (`start.time`). Convert them as the recipes do,
  keep one zone through an answer and name it. `print(run)` shows a time in
  the machine's local zone without saying so.
- **Say what you did not find.** An empty search means nothing matched in
  that catalog, not that the data does not exist: say which catalog you
  searched, and when `migration` is behind, that the run may be in `raw`. Do
  not guess keys, uids or scan IDs.
- **Metadata names people and proposals.** A run's own operator, sample and
  proposal are part of its metadata. Do not compile lists of people across
  runs (who measured, how much): this skill finds data, it does not report
  on people. Offer the runs of a time range, or counts by plan or by exit
  status, instead.

## Errors

A non-zero exit is a failed request, never an empty result. Both scripts say
what went wrong on standard error, without the token.

| The script says | Do |
| --- | --- |
| Token missing, unreadable, expired or rejected | Pass on the command it names for the user to run on the host, and stop. Do not sign in or look for another credential |
| Site file missing, or a key not set | The site data is not deployed here: say so and stop |
| HTTP 404, or `KeyError` in Python | No such node, or no access; Tiled answers the same for both. For an endstation or a catalog, list the level above and say what is there; for a run, say it is not in that catalog |
| HTTP 5xx | Report it with the Tiled request ID that `tiled_get.py` prints; the `tempo-traces` skill takes that ID. Do not retry in a loop |
| Timed out (exit 28) | Do not send it again: narrow the request, or use the other catalog |
| Could not connect | Report it once; do not try other hosts |
| Not a path this helper reads | `tiled_get.py` has no data routes, and takes keys of letters, digits, `.`, `_`, `~` and `-`; use `tiled_py.py` for that node |

## Self-Improvement

When this skill is used, capture what would have saved time: a recipe that
was missing, a query or parameter that behaved differently from what is
written here, a server limit, or a way an agent was led to write. Recipes use
invented keys, uids and values, never a real run's metadata, and no recipe
writes.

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
