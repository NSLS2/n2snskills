---
name: tiled-read
description: Read-only access to metadata and data in Tiled, the NSLS-II data access service, with the user's own token. Use to list what an endstation's catalogs hold, to find Bluesky runs (the latest runs, a run by scan ID or uid, runs by plan, time or any metadata), to read a run's start and stop documents, its streams and columns, and to read small amounts of data. Its commands print little by default and take arguments for more, so only what is needed is fetched. Use whenever the user asks about runs, scans or measured data at a beamline ("latest runs at CHX", "metadata for scan 1234 at SMI", "what did we measure last night"), mentions Tiled, a catalog, a Bluesky run, a scan ID or a run uid, or wants to look at beamline data, even if they do not say Tiled. It only reads, and declines to write, delete or create API keys whatever the account may do. To migrate code from databroker use databroker-to-tiled; to see why a Tiled request was slow or failed use tempo-traces.
---

# Tiled (read-only)

Tiled serves the metadata and data of NSLS-II measurements as a tree of nodes.
This skill reads it with three scripts in its `scripts/` directory:

| | `scripts/tiled_runs.py` | `scripts/tiled_py.py` | `scripts/tiled_get.py` |
| --- | --- | --- | --- |
| What it is | Commands with arguments for the usual questions | The Tiled Python client, connected, as `client` | One `GET` of the HTTP API; prints JSON for `jq` |
| Call | `tiled_runs.py COMMAND PATH [--option ...]` | `tiled_py.py -c CODE` | `tiled_get.py PATH [NAME==VALUE ...]` |
| Use it | First, for runs, their metadata and their data | When no command does it | For server info, `whoami`, a raw look at a node |

**Start with `tiled_runs.py`.** Each command prints the least that answers
the usual question and has options that ask for more. It makes the server
send only the fields named, so it is also the cheapest on the server and on
this conversation. The other two are for what it does not cover; their
recipes are in [references/recipes.md](references/recipes.md).

**Run each script as a program, by its full path**, with nothing in front of
it: `/path/to/skills/tiled-read/scripts/tiled_runs.py catalogs`. Do not start
one with `python` or `python3`. The script's first line starts it with
[uv](https://docs.astral.sh/uv/), which supplies the Python version and the
packages it needs; the system Python is often too old and fails with a
`SyntaxError` before any request is made. `scripts/...` in this skill is
relative to the skill's directory, not to where you are.

Use them in place of `curl`, `http` and a client you build yourself: they
read the server address from the site file and the token from its file, send
the token only to that server, and keep it off the command line.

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

In a `bla` session (`N2SN_CREDS_DIR` is `/run/nsls2/agent/creds`) the user
is whoever ran `bla tiled-login` on the host: the agent has no Tiled access
of its own, and that sign-in ends after at most 8 hours. There, the command
to pass on is `bla tiled-login`, not the one a script names.

## How the tree is laid out

- A **container** holds other nodes; an **array** or **table** holds data.
  Every node has a structure family, `specs` that say what it represents,
  and `metadata`.
- The root holds one container per endstation, named in lower case (a
  beamline with several endstations has one for each).
  `scripts/tiled_runs.py catalogs` lists them. If the user's name for it is
  not there, say what you found; do not guess.
- **`ENDSTATION` in this skill stands for the endstation the user asked
  about.** If they named none, ask which one, or list the root and ask; do
  not pick one yourself.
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
the other. Before reading runs at an endstation, look it up once:

```bash
scripts/tiled_runs.py catalogs ENDSTATION
```

It prints one line per catalog (its database, about how many runs, its
newest run) and a last line that says which one to read.

- **One catalog of runs, or the other is empty:** read it.
- **`migration` has the newest run of `raw`:** `migration` is not behind,
  and nothing shows `raw` to be. Read `migration` (PostgreSQL) for a run by
  uid or scan ID, its metadata and its data. Read `raw` (MongoDB) for the
  latest runs and for a search by time or by metadata other than the scan
  ID: those are quick and in order only there. The lookup cannot rule out
  a newer run that is only in `migration`; when the user expects a run
  newer than `raw` shows, list the latest runs of `migration` too.
- **`migration` is behind:** read `raw`, and say so.
- **`raw` is behind:** read `migration`, and say so.

A "last written" time that is old does not mean a `migration` is behind: old
runs are copied in after new ones, so judge by the last line.

Name the catalog you read in every answer. What differs between the two
databases (sorting, which searches are quick, where the columns are) is in
[references/catalogs.md](references/catalogs.md). `tiled_runs.py` handles
it; read that file before you sort or search with one of the other scripts,
or when a request is slow or answers HTTP 500.

## Which command answers what

| Question | Command | Prints |
| --- | --- | --- |
| What is at this endstation, which catalog? | `catalogs ENDSTATION` | One line per catalog, and which to read |
| The latest runs | `runs ENDSTATION/raw` | 5 runs: scan ID, uid, start time, plan, exit status |
| The last run that succeeded | `runs ENDSTATION/raw --exit-status success --count 1` | That run, and how many newer ones were left out |
| Scan 1234 | `runs ENDSTATION/raw --scan-id 1234` | Every run with that scan ID, newest first |
| Last night, a plan, a sample | `runs ENDSTATION/raw --since ... --until ... --where plan_name=count` | The runs that match, and how many |
| Tell me about this run | `run ENDSTATION/raw/UID` | A summary, the streams, the names of the other keys |
| One setting of a run | `run ENDSTATION/raw/UID --keys exposure_time` | The summary and that value |
| What was recorded? | `columns ENDSTATION/raw/UID` | Each column's shape, type and size |
| Some values | `read ENDSTATION/raw/UID --columns motor_x` | The first 5 events, with times |

### Choosing the arguments

Decide what the answer needs before the call, and ask for that. Every
option that widens a command costs output, so add one only for a reason.

| The user wants | Add | Cost |
| --- | --- | --- |
| More runs than 5 | `--count N` (300 at most) | One line per run |
| A setting on each run of a list (sample, exposure) | `--keys a,b` | One value per key per run; the server sends only those keys |
| A value inside a key | `--keys plan_args.num` | That value, not the whole key |
| Only runs that succeeded (or were aborted, or failed) | `--exit-status success` (`abort`, `fail`) | Nothing |
| Only runs that ended, however they ended | `--finished` | Nothing |
| A time window | `--since`, `--until` (zone `--tz`, default US Eastern) | Nothing; say in the answer which hours you took |
| One or two settings of one run | `run ... --keys a,b` | Two lines |
| The whole start document | `run ... --all` | Every key; 10 kB is common, more happens |
| A long value in full | `--max-chars N` | That value; without it a long value prints its length only |
| More events | `read ... --rows N --start M` | One line per event |
| A table to save | `read ... --csv`, sent to the file the user named | Scalar columns only |
| A look at an image | `read ... --columns image --frame 3 --corner 8` | A corner of one frame; no option reads a whole detector column |

- **Key names differ between beamlines; do not guess them.** `run PATH/UID`
  prints the names of every start key of that run for the price of one
  line. Run it once on a recent run, then use the right names in `--keys`
  and `--where`. A wrong name prints the names like it.
- **Find the run first, then ask about it.** `runs` gives the uid; `run`,
  `columns` and `read` take `catalog/UID` with the whole uid.
- **A finished run is not a successful run.** `--finished` only leaves out
  runs that have no stop document: a run that was aborted or that failed has
  one, and stays in the list. When the user asks for a successful, good or
  completed run, use `--exit-status success`, and check the exit status
  printed on the line before calling a run successful. Both options read
  one page (up to 300 runs), sort it by start time, and print the first
  `--count` that fit. MongoDB selects the page by newest start time;
  PostgreSQL selects last-written runs, or unordered matches when start
  filters are given, so newer measurements may be missing. Follow the
  script's PostgreSQL warnings before calling a result the most recent.
  The output reports skipped runs and warns when the page limits the answer.
- **Sizes before data.** `columns` before `read`, so you know which columns
  are scalar and which are detector frames.
- **Do not widen to be safe.** `--all`, a large `--count` or `--max-chars`
  are for when the user asked for that much. Output over 20,000 characters
  is cut and says so: narrow the request before raising `--max-output`.
- **`--help`** on the script lists every option with an example.

For what no command does (a node that is not a run, a calculation over
values, a search the options cannot express), use `tiled_py.py -c` or
`tiled_get.py` with the recipes in
[references/recipes.md](references/recipes.md), and keep to the same habit:
print little, and only what was asked.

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
  user names a key or asks for all of it, with the options under "Choosing
  the arguments".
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
| Token missing, unreadable, expired or rejected | Pass on the command it names for the user to run on the host (in a `bla` session: `bla tiled-login`), and stop. Do not sign in or look for another credential |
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
