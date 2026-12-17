# The two kinds of catalog

A catalog of Bluesky runs (spec `CatalogOfBlueskyRuns`) is backed by MongoDB
or by PostgreSQL. The Python recipes hide most of the difference; over HTTP,
and for anything that sorts or searches, it matters.

## Contents

- [How they differ](#how-they-differ)
- [How `migration` is filled](#how-migration-is-filled)
- [Which one a catalog is](#which-one-a-catalog-is)
- [Is `migration` behind `raw`?](#is-migration-behind-raw)
- [When `raw` cannot serve the data of an old run](#when-raw-cannot-serve-the-data-of-an-old-run)

## How they differ

| | MongoDB-backed | PostgreSQL-backed |
| --- | --- | --- |
| Which catalogs | `raw` of the older endstations | `migration`, a copy of such a `raw`; and `raw` of the newest endstations, which never had MongoDB |
| How to tell | `CatalogOfBlueskyRuns` spec version `1`; `catalog.is_sql` is false | spec version `3.x`; `catalog.is_sql` is true |
| Default order | By start time | By when the run was written |
| Newest first over HTTP | `sort==-time` | `sort==-`: the run written last comes first |
| Newest first in Python | `catalog.sort(("time", -1)).values().head(N)` | `catalog.values().tail(N)`, then check the times |
| Sorting that fails | Any other key, `sort==-` included: HTTP 500 | `sort==-time` runs into the time limit; `sort==-start.time` took 33 s on 250,000 runs. Sort a few results yourself instead |
| Quick searches | Scan ID, uid, time range, a metadata key with a time range | Scan ID, uid |
| Slow searches | A metadata key over the whole catalog | Time range, or any other metadata key: seconds on 250,000 runs, the time limit on millions |
| Runs that have a key | `filter[keypresent]`: HTTP 400, not supported. Use a comparison, `gt ""`, on a string key | Not checked |
| Text patterns | `filter[regex]` works but reads every run: 30 to 60 s on a million runs | Not checked |
| Run metadata | `start`, `stop`, `summary` | `start`, `stop` |
| A stream's columns over HTTP | `UID/STREAM/data`: one array per column | `UID/STREAM`: one array per detector, and a table `internal` with the scalar columns |
| A stream's columns in Python | `run.v2[STREAM]["data"]` | the same |

To find runs by a time range or by metadata other than the scan ID, search a
MongoDB-backed `raw` where the endstation has one, and then read the runs you
found from either catalog: a run has the same uid in both.

## How `migration` is filled

`migration` is filled by copying. Some endstations write every new run to
both catalogs, at others the copying is off and `migration` is behind, and
some write new runs to `migration` only, so that `raw` is the one behind. Old
runs were copied in later, so in a `migration` the order written is not the
order measured: the run written last can be years old, and the newest runs
can sit in the middle. That is why the last-written run of a `migration` is
only a hint, and why the latest-runs recipe checks the times it prints.

Moving an endstation to PostgreSQL is a planned operation, so the kind of
database behind a catalog changes rarely. Whether a `migration` keeps up can
change on any day.

## Which one a catalog is

The lookup in `SKILL.md` ("Which catalog of runs to read") prints it for
every catalog of an endstation. Over HTTP, read the spec versions:

```bash
scripts/tiled_get.py /search/chx 'fields==specs' \
  | jq -r '.data[] | [.id, (.attributes.specs | map(.name + " " + (.version // "")) | join(","))] | @tsv'
```

## Is `migration` behind `raw`?

Ask whether the newest run of `raw` is in `migration`. `raw` is MongoDB-backed
wherever there is a `migration`, so its newest run is the one with the latest
start time.

```bash
scripts/tiled_py.py -c '
endstation = client["chx"]
newest = endstation["raw"].sort(("time", -1)).keys().first()
print("migration has the newest run of raw" if newest in endstation["migration"]
      else "migration is behind raw: it does not have " + newest)
'
```

Over HTTP, tell "not there" (HTTP 404) from a request that failed for another
reason; only the first means behind:

```bash
if ! reply=$(scripts/tiled_get.py /search/chx/raw 'sort==-time' 'page[limit]==1' 'fields=='); then
  echo "could not tell: the request for raw failed"
elif uid=$(jq -r '.data[0].id // empty' <<<"$reply"); [ -z "$uid" ]; then
  echo "raw is empty"
elif err=$(scripts/tiled_get.py /metadata/chx/migration/"$uid" 'fields==' 2>&1 >/dev/null); then
  echo "migration has the newest run of raw"
elif grep -q 'HTTP 404' <<<"$err"; then
  echo "migration is behind raw"
else
  echo "could not tell: $err"
fi
```

The other direction happens too: when `migration` holds runs newer than the
newest run of `raw`, `raw` is the one behind. So "migration has the newest
run of raw" shows that `migration` is not behind; it does not show that
`raw` is current. `tiled_runs.py catalogs` also compares the last five runs
written to `migration`, which catches the usual case, but a newer run
written before five older ones were copied in is not seen. When it matters
that nothing newer exists, list the latest runs of both catalogs.

## When `raw` cannot serve the data of an old run

A MongoDB-backed `raw` can list a run, show its metadata and the shape of
its columns, and still answer HTTP 500 for the data of every column: the
files of older runs are no longer where that catalog looks for them. The
same run can read from `migration`, which has its own copy of where the
data is. So when the data of an old run answers HTTP 500 in `raw`:

- Ask once, not in a loop, and try the same uid in `migration` with one
  small slice.
- Expect a whole period to behave this way, not single runs. Find where it
  ends with a few runs spread over time, one small read each, before reading
  many runs; the boundary is not always one clean date.
- Look at the shapes again in the catalog you read. A column that `raw`
  shows as one event holding a fixed, zero-padded buffer, shape
  `(1, BUFFER)`, can be `(ROWS, 1)` in `migration`, with only the rows that
  were written. The values are the same.
- The columns can differ as well. A detector stream of an old run can hold
  the images only, without the per-frame sums that later runs have. Do not
  read the images to make up for it.
- Listing the keys of a stream node in Python can run into the time limit
  on a PostgreSQL-backed catalog. `scripts/tiled_runs.py columns PATH/UID
  --stream NAME` answers quickly.
