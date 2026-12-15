# Recipes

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

- [Check the connection](#check-the-connection)
- [List a level of the tree](#list-a-level-of-the-tree)
- [The latest runs in a catalog](#the-latest-runs-in-a-catalog)
- [A run by scan ID](#a-run-by-scan-id)
- [The metadata of one run](#the-metadata-of-one-run)
- [Runs that match metadata or a time range](#runs-that-match-metadata-or-a-time-range)
- [The streams and columns of a run](#the-streams-and-columns-of-a-run)
- [Read a little data](#read-a-little-data)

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

```bash
scripts/tiled_py.py -c '
from datetime import datetime
from zoneinfo import ZoneInfo
zone = ZoneInfo("America/New_York")
catalog = client["chx"]["raw"]
if catalog.is_sql:  # PostgreSQL: the runs written last
    runs = list(catalog.values().tail(5))
else:  # MongoDB: the runs measured last
    runs = list(catalog.sort(("time", -1)).values().head(5))
for run in sorted(runs, key=lambda run: -run.start["time"]):
    start, stop = run.start, run.metadata.get("stop") or {}
    when = datetime.fromtimestamp(start["time"], zone).strftime("%Y-%m-%d %H:%M %Z")
    print(start.get("scan_id"), start["uid"], when, start.get("plan_name"), stop.get("exit_status"))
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

## A run by scan ID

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
zone = ZoneInfo("America/New_York")
found = client["smi"]["raw"].search(ScanID(1234, duplicates="all"))
print(len(found), "runs have this scan ID")
if len(found) > 300:
    raise SystemExit("Too many to sort here: ask the user for a date and add a TimeRange.")
for run in sorted(found.values(), key=lambda run: -run.start["time"])[:10]:
    start, stop = run.start, run.metadata.get("stop") or {}
    when = datetime.fromtimestamp(start["time"], zone).strftime("%Y-%m-%d %H:%M %Z")
    print(start.get("scan_id"), start["uid"], when, start.get("plan_name"), stop.get("exit_status"))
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

A run's node is addressed by its uid. A start document can be many kilobytes
(`plan_args` often holds the full description of every detector). When the
user asks for "the metadata" and nothing narrower, show the start document
without its long values, name the keys you left out, and show the stop
document:

```bash
scripts/tiled_py.py -c '
import json
run = client["smi"]["raw"]["UID"]
for key, value in run.start.items():
    text = json.dumps(value, default=str)
    print(key, "=", text if len(text) < 300 else f"({len(text)} characters, left out)")
print("stop =", json.dumps(dict(run.metadata.get("stop") or {}), indent=1, default=str))
'
```

```bash
scripts/tiled_get.py /metadata/smi/raw/UID 'fields==metadata' 'omit_links==true' \
  | jq '.data.attributes.metadata | .start |= with_entries(select((.value | tostring | length) < 300)) | {start, stop}'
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

## Runs that match metadata or a time range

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
          start.get("sample_name"), stop.get("num_events"))
'
```

`sample_name` is an example of a key an endstation adds; print the keys the
question is about in the same call, so the search runs once.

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

Where the only catalog is PostgreSQL-backed, the same searches work but are
slow: tell the user it may take a while, keep the time range short, and make
the request once. Over HTTP leave the `sort` out and order the results
yourself.

## The streams and columns of a run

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

Look at the shapes and sizes first (the recipe above), then read a slice:
the first few events of a column, or a corner of one frame. Slicing a column
asks the server for that part only; `read()` on a stream or a column asks
for all of it.

```bash
scripts/tiled_py.py -c '
from datetime import datetime
from zoneinfo import ZoneInfo
zone = ZoneInfo("America/New_York")
data = client["smi"]["raw"]["UID"].v2["primary"]["data"]
for seconds in data["time"][:5]:
    print(datetime.fromtimestamp(float(seconds), zone).strftime("%Y-%m-%d %H:%M:%S %Z"))
print(data["COLUMN"][:5])
print(data["IMAGE_COLUMN"][0, :5, :5])
'
```

When the user wants a whole detector column, say how large it is, show a
small part or a few numbers about one frame (minimum, maximum, mean), and ask
what they need it for. Do not save it to a file. A small table of scalar
columns is different: when the user asks for a file, it may be saved to the
path they name (see "Local files" in `SKILL.md`).
