# Recipes

These are for what `scripts/tiled_runs.py` does not do. For runs, their
metadata and their data, use its commands first (`SKILL.md`, "Which command
answers what"): they fetch less and need no code. Each recipe here names the
command that covers the same ground.

`chx`, `smi`, `raw`, `migration`, `1234`, `UID` and the column names are
examples; put in the real endstation and the catalog chosen as `SKILL.md`
says ("Which catalog of runs to read"). `scripts/` is in this skill's directory:
call the scripts by their full path. Every recipe only reads.

The Python form comes first: it is the same for both kinds of catalog unless
the recipe says otherwise. The HTTP form differs between them; see
[catalogs.md](catalogs.md). Times are printed as US Eastern clock time; keep
one zone through an answer and name it. The `jq` time format has no zone
name on purpose: `jq` 1.6 prints a wrong one, so the zone is the `TZ` you set.

## Contents

- [Little by default, more on request](#little-by-default-more-on-request)
- [Check the connection](#check-the-connection)
- [List a level of the tree](#list-a-level-of-the-tree)
- [The latest runs in a catalog](#the-latest-runs-in-a-catalog)
- [A run by scan ID](#a-run-by-scan-id)
- [The metadata of one run](#the-metadata-of-one-run)
- [Runs that match metadata or a time range](#runs-that-match-metadata-or-a-time-range)
- [The streams and columns of a run](#the-streams-and-columns-of-a-run)
- [Read a little data](#read-a-little-data)

## Little by default, more on request

Each Python recipe prints the least that answers the usual question. The
variables on its first lines widen it: `count` or `show` (how many runs),
`extra` (start keys to add), `finished` (leave out unfinished runs),
`everything` and `longest` (the whole start document, long values), `rows`
and `columns` (how much data). Change them when the user asks for more;
do not write a new recipe to get it.

The variables limit what is printed, which is what fills the conversation.
They do not limit what the server sends: the Python client fetches the
whole metadata of every run it lists, so a list of `count` runs costs
`count` start documents. Where start documents are large (the summary of
one run prints the size) and many runs are wanted, use the HTTP form of
the recipe: its `select_metadata` makes the server send only the fields
named, and that expression is the variable to widen.

## Check the connection

```bash
scripts/tiled_get.py / | jq '{library_version, queries}'
scripts/tiled_get.py /auth/whoami \
  | jq '{type, identities: [.identities[] | {provider, id}], roles: [.roles[].name]}'
```

The helper leaves the account's API keys and sessions out of the `whoami`
answer. The roles say what the account may do elsewhere; this skill reads
whatever they are.

## List a level of the tree

```bash
scripts/tiled_py.py -c 'print(list(client))'
scripts/tiled_py.py -c '
for key, node in client["chx"].items():
    print(key, node.structure_family, [spec.name for spec in node.specs], len(node))
'
```

```bash
scripts/tiled_get.py /search 'fields==' 'page[limit]==100' | jq -r '.data[].id'
scripts/tiled_get.py /search/chx 'fields==structure_family' 'fields==specs' \
  | jq -r '.data[] | [.id, .attributes.structure_family, (.attributes.specs | map(.name) | join(","))] | @tsv'
scripts/tiled_get.py /search/chx/raw 'fields==' 'page[limit]==1' | jq '.meta.count'
```

The root is small; list it whole. Never list a whole catalog of runs.

## The latest runs in a catalog

The command: `scripts/tiled_runs.py runs chx/raw`.

```bash
scripts/tiled_py.py -c '
from datetime import datetime
from zoneinfo import ZoneInfo
count = 5         # how many runs, 100 at most
extra = ()        # start keys to add to each line, such as ("sample_name",)
finished = False  # True: leave out runs that have no stop document
def pick(doc, path):  # "plan_args.num" reaches inside
    for part in path.split("."):
        doc = doc.get(part) if hasattr(doc, "get") else None
    return doc
def cell(value):  # a long value is cut and its length given
    text = str(value)
    return text if len(text) <= 60 else f"{text[:60]}... ({len(text)} characters)"
zone = ZoneInfo("America/New_York")
catalog = client["chx"]["raw"]
if catalog.is_sql:  # PostgreSQL: the runs written last
    runs = list(catalog.values().tail(count))
else:  # MongoDB: the runs measured last
    runs = list(catalog.sort(("time", -1)).values().head(count))
for run in sorted(runs, key=lambda run: -run.start["time"]):
    start, stop = run.start, run.metadata.get("stop") or {}
    if finished and not stop:
        continue
    when = datetime.fromtimestamp(start["time"], zone).strftime("%Y-%m-%d %H:%M %Z")
    print(start.get("scan_id"), start["uid"], when, start.get("plan_name"), stop.get("exit_status"),
          *[cell(pick(start, key)) for key in extra])
'
```

On PostgreSQL the runs written last are the latest measured only while the
endstation writes to that catalog and nothing old is being copied in. Check
the times printed: if they are not recent, or far apart, these are not the
latest runs. Then read the endstation's other catalog, or search by time.

An exit status of `None` means the run has no stop document: it is still in
progress, or it died. Read it as `run.metadata.get("stop")`: `run.stop`
raises `KeyError` when there is none. `print(run)` is shorter, but it shows
only the first 8 characters of the uid and a time in the machine's local
zone without naming it.

A run that was aborted or that failed has a stop document, so `finished`
keeps it. For the runs that succeeded, use the command with
`--exit-status success`.

Over HTTP, MongoDB-backed and then PostgreSQL-backed; only the catalog and
the sort differ:

```bash
scripts/tiled_get.py /search/chx/raw 'sort==-time' 'page[limit]==5' 'fields==metadata' \
    'select_metadata=={uid: start.uid, scan_id: start.scan_id, time: start.time, plan: start.plan_name, exit: stop.exit_status}' \
    'omit_links==true' \
  | TZ=America/New_York jq -c '.data[].attributes.metadata.selected | .time |= strflocaltime("%Y-%m-%d %H:%M")'
scripts/tiled_get.py /search/smi/migration 'sort==-' 'page[limit]==5' 'fields==metadata' \
    'select_metadata=={uid: start.uid, scan_id: start.scan_id, time: start.time, plan: start.plan_name, exit: stop.exit_status}' \
    'omit_links==true' \
  | TZ=America/New_York jq -c '[.data[].attributes.metadata.selected] | sort_by(-.time)[] | .time |= strflocaltime("%Y-%m-%d %H:%M")'
```

`select_metadata` is a JMESPath expression; its result is in
`metadata.selected`.

A JMESPath function that meets a value of the wrong type fails the whole
page, not one run: HTTP 400, "Malformed 'select_metadata' parameter raised
JMESPathError". A key can change its type over the years of a catalog (a
mapping in new runs, a list in old ones), so a page of old runs can fail
where the newest did not. Plain paths (`start.detectors`) never fail; before
a function, test the type:
`(type(start.detectors) == 'object' && keys(start.detectors)) || start.detectors`.

## A run by scan ID

The command: `scripts/tiled_runs.py runs smi/raw --scan-id 1234`.

Scan IDs repeat: an endstation resets its counter, so one number can name
several runs years apart, and some name dozens. Get all of them, then sort:
sorting a first page only can miss the newest. Report the newest unless the
user gave a date, say which run it is (uid and date), and say how many
others share the scan ID.

```bash
scripts/tiled_py.py -c '
from datetime import datetime
from zoneinfo import ZoneInfo
from bluesky_tiled_plugins.queries import ScanID
show = 10   # how many of the runs with this scan ID to list
extra = ("sample_name",)  # start keys to add to each line
def pick(doc, path):  # "plan_args.num" reaches inside
    for part in path.split("."):
        doc = doc.get(part) if hasattr(doc, "get") else None
    return doc
def cell(value):  # a long value is cut and its length given
    text = str(value)
    return text if len(text) <= 60 else f"{text[:60]}... ({len(text)} characters)"
zone = ZoneInfo("America/New_York")
found = client["smi"]["raw"].search(ScanID(1234, duplicates="all"))
print(len(found), "runs have this scan ID")
if len(found) > 300:
    raise SystemExit("Too many to sort here: ask the user for a date and add a TimeRange.")
for run in sorted(found.values(), key=lambda run: -run.start["time"])[:show]:
    start, stop = run.start, run.metadata.get("stop") or {}
    when = datetime.fromtimestamp(start["time"], zone).strftime("%Y-%m-%d %H:%M %Z")
    print(start.get("scan_id"), start["uid"], when, start.get("plan_name"), stop.get("exit_status"),
          *[cell(pick(start, key)) for key in extra])
'
```

A catalog also takes a uid, or the first characters of one:
`client["smi"]["raw"]["UID"]`. It takes a scan ID too
(`client["smi"]["raw"][1234]`), but use the search above: on a
PostgreSQL-backed catalog that shortcut returns the run written last, which
in a `migration` can be the oldest run with that scan ID.

Over HTTP, ask for the largest page and let `jq` sort; the count comes
first, and if it is above 300 the page does not hold them all:

```bash
scripts/tiled_get.py /search/smi/raw 'filter[eq][condition][key]==start.scan_id' \
    'filter[eq][condition][value]==1234' 'page[limit]==300' 'fields==metadata' \
    'select_metadata=={uid: start.uid, scan_id: start.scan_id, time: start.time, plan: start.plan_name, exit: stop.exit_status}' \
    'omit_links==true' \
  | TZ=America/New_York jq -c '.meta.count, ([.data[].attributes.metadata.selected] | sort_by(-.time)[:10][] | .time |= strflocaltime("%Y-%m-%d %H:%M"))'
```

## The metadata of one run

The command: `scripts/tiled_runs.py run smi/raw/UID`.

A run's node is addressed by its uid. A start document can hold dozens of
keys and many kilobytes (`plan_args` often holds the full description of
every detector), and the user rarely wants all of it. As it stands the
recipe prints a summary and the names of the other keys: answer from that
and offer the rest. Put the keys the user names in `extra`. Set
`everything` only when they ask for the whole document.

```bash
scripts/tiled_py.py -c '
import json
from datetime import datetime
from zoneinfo import ZoneInfo
extra = ()          # start keys to print as well: ("exposure_time", "plan_args.num")
everything = False  # True: every start key and the whole stop document
longest = 300       # characters of one value; raise it for a long value the user wants
def pick(doc, path):  # "plan_args.num" reaches inside
    for part in path.split("."):
        if not hasattr(doc, "get") or part not in doc:
            near = [key for key in getattr(doc, "keys", list)() if part.lower() in key.lower()]
            return f"(no such key; like it: {near})"
        doc = doc[part]
    return doc
zone = ZoneInfo("America/New_York")
run = client["smi"]["raw"]["UID"]
start, stop = run.start, run.metadata.get("stop") or {}
shown = ["scan_id", "uid", "time", "plan_name", "sample_name", "detectors", "motors", "num_points", *extra]
when = datetime.fromtimestamp(start["time"], zone).strftime("%Y-%m-%d %H:%M:%S %Z")
print("scan", start.get("scan_id"), "| uid", start["uid"], "| started", when)
print("plan", start.get("plan_name"), "| exit", stop.get("exit_status"), "| events", stop.get("num_events"))
if "time" in stop:
    print("lasted", round(stop["time"] - start["time"], 1), "s")
print("streams:", list(run))
for key in (list(start) if everything else shown[4:]):
    if everything or key in extra or key in start:
        text = json.dumps(pick(start, key), default=str)
        print(key, "=", text if len(text) <= longest else f"({len(text)} characters, left out)")
others = sorted(set(start) - set(shown))
size = len(json.dumps(dict(start), default=str)) / 1000
if everything:
    print("stop =", json.dumps(dict(stop), indent=1, default=str)[:2000])
else:
    print(f"start document: {len(start)} keys, {size:.1f} kB. Other keys ({len(others)}):",
          ", ".join(others[:60]), "..." if len(others) > 60 else "")
'
```

The sample is not under one name everywhere (`sample_name`, `sample`, a
beamline's own key): look for it among the other keys. A value longer than
`longest` characters is left out and its length printed. To see inside it,
name the part in `extra` with a dotted path (`"plan_args.num"`); raise
`longest` only when the user asks for that value whole.

Key names differ between beamlines, so do not guess them. Take them from
the "other keys" line of this recipe, then put the right ones in `extra`
here or in a recipe that lists runs. A key that does not exist prints the
keys whose names contain it.

The whole document over HTTP, without its long values:

```bash
scripts/tiled_get.py /metadata/smi/raw/UID 'fields==metadata' 'omit_links==true' \
  | jq '.data.attributes.metadata | .start |= with_entries(select((.value | tostring | length) < 300)) | {start, stop}'
```

Over HTTP, let the server select named fields:

```bash
scripts/tiled_get.py /metadata/smi/raw/UID 'fields==metadata' 'omit_links==true' \
    'select_metadata=={plan: start.plan_name, detectors: start.detectors, exit: stop.exit_status, events: stop.num_events}' \
  | jq '.data.attributes.metadata.selected'
```

`start.uid`, `start.scan_id` and `start.time` identify the run. An endstation
adds keys of its own to the start document, and some repeat a field under
another name with another value; report those as they are, and do not use
them to identify the run or correct it.

## Runs that match metadata or a time range

The command: `scripts/tiled_runs.py runs chx/raw --since ... --where plan_name=count`.

Run these searches on a MongoDB-backed `raw` where the endstation has one,
whichever catalog you read the runs from afterwards. Give a time range
whenever you can, and give `TimeRange` its `timezone`: the default is the
machine's zone, which a sandbox may not have. For "last night" or
"yesterday", say in the answer which hours you took.

```bash
scripts/tiled_py.py -c '
from datetime import datetime
from zoneinfo import ZoneInfo
from tiled.queries import Key
from bluesky_tiled_plugins.queries import TimeRange
extra = ("sample_name",)  # start keys to add to each line
def pick(doc, path):  # "plan_args.num" reaches inside
    for part in path.split("."):
        doc = doc.get(part) if hasattr(doc, "get") else None
    return doc
def cell(value):  # a long value is cut and its length given
    text = str(value)
    return text if len(text) <= 60 else f"{text[:60]}... ({len(text)} characters)"
zone = ZoneInfo("America/New_York")
found = client["chx"]["raw"].search(
    TimeRange(since="2026-12-10 18:00", until="2026-12-11 08:00", timezone="America/New_York"))
found = found.search(Key("start.plan_name") == "count")  # leave out for every run in the window
print(len(found), "runs")
if len(found) > 300:
    raise SystemExit("Too many to list: shorten the time range.")
for run in sorted(found.values(), key=lambda run: run.start["time"]):
    start, stop = run.start, run.metadata.get("stop") or {}
    when = datetime.fromtimestamp(start["time"], zone).strftime("%Y-%m-%d %H:%M %Z")
    print(start.get("scan_id"), start["uid"], when, start.get("plan_name"), stop.get("exit_status"),
          stop.get("num_events"), *[cell(pick(start, key)) for key in extra])
'
```

`sample_name` is an example of a key an endstation adds; put the keys the
question is about in `extra`, so the search runs once.

Over HTTP, `filter[eq]` takes a key of the metadata and a value written as
JSON (so a string keeps its double quotes). `filter[comparison]` takes an
operator (`ge`, `gt`, `le`, `lt`), a key and a value; times are Unix seconds,
so work the number out first (the Python form does it for you). Filters
combine.

```bash
scripts/tiled_get.py /search/chx/raw 'filter[eq][condition][key]==start.plan_name' \
    'filter[eq][condition][value]=="count"' \
    'filter[comparison][condition][operator]==ge' 'filter[comparison][condition][key]==start.time' \
    'filter[comparison][condition][value]==1797000000' \
    'sort==-time' 'page[limit]==5' 'fields==metadata' \
    'select_metadata=={uid: start.uid, scan_id: start.scan_id, time: start.time}' 'omit_links==true' \
  | TZ=America/New_York jq -c '.meta.count, (.data[].attributes.metadata.selected | .time |= strflocaltime("%Y-%m-%d %H:%M"))'
```

To find the runs that **have** a key, whatever its value, do not use
`filter[keypresent]` on a MongoDB-backed catalog: the server lists the query
but the catalog answers HTTP 400, "The query type 'KeyPresent' is not
supported on this node". For a key that holds a string, compare it with the
empty string instead: `gt ""` is true for every non-empty string and false
where the key is missing. Two `filter[comparison]` conditions in one request
combine like any other filters, so give the time range as the second one:

```bash
scripts/tiled_get.py /search/chx/raw \
    'filter[comparison][condition][operator]==gt' 'filter[comparison][condition][key]==start.sample_name' \
    'filter[comparison][condition][value]==""' \
    'filter[comparison][condition][operator]==ge' 'filter[comparison][condition][key]==start.time' \
    'filter[comparison][condition][value]==1797000000' \
    'sort==-time' 'page[limit]==5' 'fields==metadata' \
    'select_metadata=={uid: start.uid, time: start.time, sample: start.sample_name}' 'omit_links==true' \
  | jq -c '.data[].attributes.metadata.selected'
```

`filter[regex]` on a metadata key works on MongoDB but reads every run: on a
catalog of about a million runs it took 30 to 60 seconds and once ran into
the time limit. Ask for the key with `select_metadata` and match the text
yourself on the pages you read.

Where the only catalog is PostgreSQL-backed, the same searches work but are
slow: tell the user it may take a while, keep the time range short, and make
the request once. Over HTTP leave the `sort` out and order the results
yourself.

## The streams and columns of a run

The command: `scripts/tiled_runs.py columns smi/raw/UID`.

`run.v2` gives the same layout for both kinds of catalog:

```bash
scripts/tiled_py.py -c '
import math
run = client["smi"]["raw"]["UID"]
print(list(run))
for name, column in run.v2["primary"]["data"].items():
    megabytes = math.prod(column.shape) * column.dtype.itemsize / 1e6
    print(name, column.shape, column.dtype, f"{megabytes:.1f} MB")
'
```

Over HTTP the columns are in a different place for the two kinds of
catalog. MongoDB-backed, then PostgreSQL-backed:

```bash
scripts/tiled_get.py /search/smi/raw/UID 'fields==specs' | jq -r '.data[].id'
scripts/tiled_get.py /search/smi/raw/UID/primary/data 'fields==structure' 'page[limit]==100' \
  | jq -r '.data[] | [.id, (.attributes.structure.shape | tostring), .attributes.structure.data_type.kind] | @tsv'
scripts/tiled_get.py /search/smi/migration/UID/primary 'fields==structure' 'page[limit]==100' \
  | jq -r '.data[] | if .attributes.structure.columns then "\(.id) (table): \(.attributes.structure.columns | join(", "))" else "\(.id)\t\(.attributes.structure.shape | tostring)\t\(.attributes.structure.data_type.kind)" end'
```

## Read a little data

The command: `scripts/tiled_runs.py read smi/raw/UID --columns COLUMN`.

Look at the shapes and sizes first (the recipe above), then read a slice:
the first few events of a column, or a corner of one frame. Slicing a column
asks the server for that part only; `read()` on a stream or a column asks
for all of it.

```bash
scripts/tiled_py.py -c '
from datetime import datetime
from zoneinfo import ZoneInfo
rows = 5               # events to read; raise it for more of a scalar column
columns = ("COLUMN",)  # scalar columns to read
zone = ZoneInfo("America/New_York")
data = client["smi"]["raw"]["UID"].v2["primary"]["data"]
for seconds in data["time"][:rows]:
    print(datetime.fromtimestamp(float(seconds), zone).strftime("%Y-%m-%d %H:%M:%S %Z"))
for name in columns:
    print(name, data[name][:rows])
print(data["IMAGE_COLUMN"][0, :5, :5])  # a corner of the first frame
'
```

When the user wants a whole detector column, say how large it is, show a
small part or a few numbers about one frame (minimum, maximum, mean), and ask
what they need it for. Do not save it to a file. A small table of scalar
columns is different: when the user asks for a file, it may be saved to the
path they name (see "Local files" in `SKILL.md`).
