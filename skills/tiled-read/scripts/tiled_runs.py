#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "tiled[minimal-client]==0.2.24",
#     "bluesky-tiled-plugins==2.0.16",
#     "httpx2==2.18.1",
# ]
# ///
"""Find Bluesky runs in Tiled and read a little of them, with arguments that say how much.

Each command prints the least that answers the usual question; its options ask for more. Metadata is selected on
the server (`select_metadata`), so a list of runs costs a few fields per run and not their start documents. Data is
read as a slice with the Tiled Python client. The site file, the token and the connection are those of tiled_py.py.

This skill only reads: every request this script makes is a GET.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))
import n2sn_skills as lib
import tiled_py

RUNS_SPEC = "CatalogOfBlueskyRuns"
PAGE = 300  # the largest page the server gives
SUMMARY = ("sample_name", "detectors", "motors", "num_points")

EPILOG = """\
What each command prints, and what to add for more:

ENDSTATION is the name of the endstation asked about, as "catalogs" lists it.

  catalogs              the names at the top of the tree
  catalogs ENDSTATION   each catalog of the endstation: its database, how many runs, its newest run,
                        and which of raw and migration is behind. Run this once before reading runs.
  runs ENDSTATION/raw   the 5 latest runs, one line each: scan ID, uid, start time, plan, exit status
      --count 25            more of them (300 at most)
      --keys sample_name,plan_args.num
                            start keys to add to each line; a dot reaches inside a key
      --scan-id 1234        the runs with that scan ID (scan IDs repeat), newest first
      --since "2026-12-14 18:00" --until "2026-12-15 08:00"
                            runs started in that window (zone: --tz, default America/New_York)
      --where plan_name=count
                            runs whose start key has that value; may be given more than once
      --finished            leave out runs that have no stop document; aborted and failed runs stay
      --exit-status success only runs that ended that way: success, abort or fail
  run ENDSTATION/raw/UID
                        a summary of one run, its streams, the size of its start document and the
                        names of its other keys. Take key names from here; do not guess them.
      --keys exposure_time,plan_args.num    the values of those keys as well
      --all                 every key of the start document, and the stop document
      --max-chars 5000      print values up to that length (longer ones give their length only)
  columns ENDSTATION/raw/UID
                        the columns of the primary stream: shape, type and size in MB
      --stream baseline     another stream
  read ENDSTATION/raw/UID --columns det_intensity,motor_x
                        the first 5 events of those columns, with their times
      --rows 100 --start 50 more events, from a later one
      --csv                 as CSV text (scalar columns only)
      --frame 3 --corner 8  for a detector column: a corner of one frame, never the whole column

Output longer than --max-output characters (20000) is cut and says so: narrow the request first.
For anything else, tiled_py.py -c runs Python with the client connected.

This skill only reads. Exit codes: 0 done; 1 no usable site file or token, no connection, not found;
2 bad arguments.
"""


class Api:
    """GET requests below the server's API root, through the connected client."""

    def __init__(self, client: Any, where: lib.Endpoint):
        self.client, self.where = client, where
        self.root = str(client.context.api_uri).rstrip("/")

    def get(
        self,
        kind: str,
        path: str,
        params: list[tuple[str, str]] | None = None,
        missing_ok: bool = False,
    ) -> Any:
        reply = self.client.context.http_client.get(
            f"{self.root}/{kind}/{quote(path)}", params=params or []
        )
        status = reply.status_code
        if status == 404 and missing_ok:
            return None
        if status == 404:
            raise lib.Exit(
                1,
                f"Not found, or no access: {path or '/'}. List the level above with `catalogs`.",
            )
        if status == 401:
            raise lib.Exit(
                1, f"Token rejected (invalid or expired). {self.where.ask_user}."
            )
        if status >= 400:
            raise lib.Exit(
                1, f"HTTP {status} from Tiled for {path}. Do not retry in a loop."
            )
        return reply.json()

    def node(self, path: str) -> Any:
        """The Python client's node at `path`, for reading data."""
        node = self.client
        for part in path.split("/"):
            try:
                node = node[part]
            except KeyError:
                raise lib.Exit(1, f"Not found, or no access: {path}.") from None
        return node


class Output:
    """Collects the lines to print and cuts them at a limit."""

    def __init__(self, limit: int):
        self.limit, self.lines = limit, []

    def __call__(self, *parts: Any) -> None:
        self.lines.append(" ".join(str(part) for part in parts))

    def text(self) -> str:
        text = "\n".join(self.lines) + "\n"
        if len(text) <= self.limit:
            return text
        note = f"[cut: {len(text)} characters of output, {self.limit} shown. Narrow the request, or raise --max-output.]"
        return text[: self.limit].rsplit("\n", 1)[0] + "\n" + note + "\n"


def select(fields: dict[str, str]) -> str:
    """A JMESPath expression that makes the server send only these fields."""
    return (
        "{"
        + ", ".join(
            f"{json.dumps(name)}: {expression}" for name, expression in fields.items()
        )
        + "}"
    )


def start_path(key: str) -> str:
    return ".".join(["start", *[json.dumps(part) for part in key.split(".")]])


def cut(value: Any, limit: int) -> str:
    if value is None:
        return "(none)"
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= limit else f"({len(text)} characters, left out)"


def events(stop: dict) -> str:
    counts = stop.get("num_events")
    return (
        ", ".join(f"{name} {count}" for name, count in counts.items())
        if isinstance(counts, dict)
        else str(counts)
    )


def when(seconds: float, zone: ZoneInfo, form: str = "%Y-%m-%d %H:%M %Z") -> str:
    return datetime.fromtimestamp(seconds, zone).strftime(form)


def keys_of(text: str | None) -> list[str]:
    return [key.strip() for key in (text or "").split(",") if key.strip()]


def is_sql(api: Api, path: str) -> bool:
    """Whether the catalog of runs at `path` is PostgreSQL-backed (spec version 3.x) and not MongoDB-backed."""
    specs = (
        api.get("metadata", path, [("fields", "specs")])["data"]["attributes"]["specs"]
        or []
    )
    version = next(
        (spec.get("version") or "" for spec in specs if spec["name"] == RUNS_SPEC), None
    )
    if version is None:
        raise lib.Exit(
            1, f"{path} is not a catalog of runs. See what is there with `catalogs`."
        )
    return version.startswith("3")


def filters(args: argparse.Namespace, zone: ZoneInfo) -> list[tuple[str, str]]:
    found = []

    def equal(key: str, value: str) -> None:
        found.extend(
            [
                ("filter[eq][condition][key]", key),
                ("filter[eq][condition][value]", value),
            ]
        )

    def compare(operator: str, text: str) -> None:
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise lib.Exit(
                2,
                f"Not a time: {text!r}. Write it as 2026-12-14 or '2026-12-14 18:00'.",
            ) from None
        seconds = (moment if moment.tzinfo else moment.replace(tzinfo=zone)).timestamp()
        found.extend(
            [
                ("filter[comparison][condition][operator]", operator),
                ("filter[comparison][condition][key]", "start.time"),
                ("filter[comparison][condition][value]", repr(seconds)),
            ]
        )

    if args.scan_id is not None:
        equal("start.scan_id", str(args.scan_id))
    for item in args.where or []:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise lib.Exit(2, f"--where takes KEY=VALUE, not {item!r}.")
        try:
            json.loads(value)
        except ValueError:
            value = json.dumps(value)
        equal(f"start.{key}", value)
    if args.since:
        compare("ge", args.since)
    if args.until:
        compare("le", args.until)
    return found


def cmd_runs(api: Api, args: argparse.Namespace, out: Output) -> None:
    zone, extra = ZoneInfo(args.tz), keys_of(args.keys)
    sql, wanted = is_sql(api, args.path), filters(args, zone)
    fields = {
        "uid": "start.uid",
        "scan_id": "start.scan_id",
        "time": "start.time",
        "plan": "start.plan_name",
        "exit": "stop.exit_status",
    }
    fields.update({f"k{index}": start_path(key) for index, key in enumerate(extra)})
    # --finished and --exit-status are applied here, to the runs read: read a full page, so that --count is the
    # number of runs printed and not the number looked at.
    narrowed = args.finished or args.exit_status is not None
    # PostgreSQL cannot sort by time quickly: take the runs written last, or every match, and sort here.
    limit = PAGE if (sql and wanted) or narrowed else args.count
    params = [
        *wanted,
        ("page[limit]", str(limit)),
        ("fields", "metadata"),
        ("omit_links", "true"),
    ]
    params += [("select_metadata", select(fields)), ("sort", "-" if sql else "-time")]
    if sql and wanted:
        params.pop()
    reply = api.get("search", args.path, params)
    total = (reply.get("meta") or {}).get("count")
    runs = [item["attributes"]["metadata"]["selected"] for item in reply["data"]]
    runs = sorted(runs, key=lambda run: -(run["time"] or 0))
    read = len(runs)
    kind = "PostgreSQL" if sql else "MongoDB"
    out(
        f"{args.path} ({kind}): {total} runs match"
        if wanted
        else f"{args.path} ({kind}): the latest of {total} runs"
    )
    if sql and wanted and total and total > PAGE:
        out(
            f"Only {PAGE} of the matches were read, so newer ones may be missing: add --since."
        )
    unfinished, other, shown = 0, 0, []
    for run in runs:
        if len(shown) == args.count:
            break
        if narrowed and run["exit"] is None:
            unfinished += 1
            continue
        if args.exit_status is not None and run["exit"] != args.exit_status:
            other += 1
            continue
        shown.append(run)
        more = [
            f"{key}={cut(run[f'k{index}'], args.max_chars or 60)}"
            for index, key in enumerate(extra)
        ]
        out(
            run["scan_id"],
            run["uid"],
            when(run["time"], zone),
            run["plan"],
            run["exit"] or "(no stop document)",
            *more,
        )
    if unfinished:
        out(f"{unfinished} unfinished left out.")
    if other:
        out(f"{other} with another exit status left out.")
    more_to_read = bool(total and total > read) and not (sql and wanted)
    if narrowed and len(shown) < args.count and more_to_read:
        what = (
            f"with the exit status {args.exit_status}"
            if args.exit_status is not None
            else "that are finished"
        )
        out(
            f"The {read} runs read hold {len(shown)} {what}, fewer than --count {args.count}; "
            "older runs were not read: add --until to look further back."
        )
    runs = shown
    for index, key in enumerate(extra):
        if runs and all(run[f"k{index}"] is None for run in runs):
            out(
                f"No run listed has the start key {key}: see the key names with `run {args.path}/UID`."
            )
    if sql and not wanted:
        out(
            "PostgreSQL: these are the runs written last. If the times are not recent, read the other catalog."
        )


def cmd_run(api: Api, args: argparse.Namespace, out: Output) -> None:
    zone, extra, limit = ZoneInfo(args.tz), keys_of(args.keys), args.max_chars or 300
    params = [("fields", "metadata"), ("omit_links", "true")]
    if not args.all:
        fields = {
            "names": "keys(start)",
            "size": "length(to_string(start))",
            "stop": "stop",
        }
        fields.update(
            {
                key: f"start.{key}"
                for key in ("uid", "scan_id", "time", "plan_name", *SUMMARY)
            }
        )
        fields.update({f"k{index}": start_path(key) for index, key in enumerate(extra)})
        params.append(("select_metadata", select(fields)))
    metadata = api.get("metadata", args.path, params)["data"]["attributes"]["metadata"]
    if args.all:
        start, stop = metadata.get("start") or {}, metadata.get("stop") or {}
        names, size = list(start), len(json.dumps(start, default=str))
    else:
        start = metadata["selected"]
        stop, names, size = (
            start["stop"] or {},
            start["names"] or [],
            start["size"] or 0,
        )
    streams = [
        item["id"]
        for item in api.get(
            "search", args.path, [("fields", ""), ("page[limit]", "100")]
        )["data"]
    ]
    lasted = f" | lasted {stop['time'] - start['time']:.1f} s" if "time" in stop else ""
    out(
        f"scan {start.get('scan_id')} | uid {start.get('uid')} | started {when(start['time'], zone, '%Y-%m-%d %H:%M:%S %Z')}{lasted}"
    )
    out(
        f"plan {start.get('plan_name')} | exit {stop.get('exit_status') or '(no stop document)'} | events {events(stop)}"
    )
    out("streams:", ", ".join(streams))
    if args.all:
        for key, value in start.items():
            out(key, "=", cut(value, limit))
        out("stop =", cut(stop, max(limit, 2000)))
        return
    for key in SUMMARY:
        if start.get(key) is not None:
            out(key, "=", cut(start[key], limit))
    for index, key in enumerate(extra):
        top = key.split(".")[0]
        near = [name for name in names if top.lower() in name.lower()]
        out(
            key,
            "=",
            cut(start[f"k{index}"], limit)
            if top in names
            else f"(no such key; like it: {', '.join(near) or 'none'})",
        )
    shown = {
        "uid",
        "scan_id",
        "time",
        "plan_name",
        *SUMMARY,
        *[key.split(".")[0] for key in extra],
    }
    others = sorted(set(names) - shown)
    out(
        f"start document: {len(names)} keys, {size / 1000:.1f} kB. Other keys ({len(others)}):",
        ", ".join(others[:60]),
        "..." if len(others) > 60 else "",
    )


def stream_data(api: Api, args: argparse.Namespace) -> Any:
    run = api.node(args.path)
    if args.stream not in run:
        raise lib.Exit(
            1, f"No stream {args.stream} in this run. It has: {', '.join(run)}."
        )
    return run.v2[args.stream]["data"]


def megabytes(column: Any) -> float:
    return math.prod(column.shape) * column.dtype.itemsize / 1e6


def cmd_columns(api: Api, args: argparse.Namespace, out: Output) -> None:
    out(f"columns of the stream {args.stream}:")
    for name, column in stream_data(api, args).items():
        out(name, column.shape, column.dtype, f"{megabytes(column):.3f} MB")


def cmd_read(api: Api, args: argparse.Namespace, out: Output) -> None:
    data, zone, names = stream_data(api, args), ZoneInfo(args.tz), keys_of(args.columns)
    missing = [name for name in names if name not in data]
    if missing or not names:
        raise lib.Exit(
            1,
            f"No column {', '.join(missing) or '(none given)'} in {args.stream}. It has: {', '.join(data)}.",
        )
    rows = slice(args.start, args.start + args.rows)
    # The time column is always printed first, so it is not repeated.
    scalars = [name for name in names if len(data[name].shape) == 1 and name != "time"]
    for name in names:
        column = data[name]
        if len(column.shape) == 1:
            continue
        if args.csv:
            raise lib.Exit(
                2,
                f"{name} is not a scalar column ({column.shape}); --csv takes scalar columns only.",
            )
        corner = (args.frame, *[slice(args.corner)] * (len(column.shape) - 1))
        out(
            f"{name}: shape {column.shape}, {column.dtype}, {megabytes(column):.1f} MB. Corner {args.corner} of frame {args.frame}:"
        )
        out(column[corner])
    if not scalars and "time" not in names:
        return
    times = data["time"][rows] if "time" in data else None
    values = [data[name][rows] for name in scalars]
    count = len(values[0] if values else times)
    if args.csv:
        table = io.StringIO()
        writer = csv.writer(table, lineterminator="\n")
        writer.writerow(["time", *scalars] if times is not None else scalars)
        for index in range(count):
            row = [repr(float(times[index]))] if times is not None else []
            writer.writerow([*row, *[column[index] for column in values]])
        out(table.getvalue().rstrip("\n"))
        return
    out("event", "time" if times is not None else "", *scalars)
    for index in range(count):
        moment = (
            when(float(times[index]), zone, "%Y-%m-%d %H:%M:%S %Z")
            if times is not None
            else ""
        )
        out(args.start + index, moment, *[column[index] for column in values])
    total = data[scalars[0] if scalars else "time"].shape[0]
    if args.start + count < total:
        out(f"{count} of {total} events shown: --rows and --start give more.")


def newest_run(api: Api, path: str, sql: bool) -> dict | None:
    """The newest run of a catalog: by time on MongoDB, the latest of the last five written on PostgreSQL."""
    params = [
        ("page[limit]", "5" if sql else "1"),
        ("sort", "-" if sql else "-time"),
        ("fields", "metadata"),
    ]
    params += [
        ("omit_links", "true"),
        ("select_metadata", select({"uid": "start.uid", "time": "start.time"})),
    ]
    runs = [
        item["attributes"]["metadata"]["selected"]
        for item in api.get("search", path, params)["data"]
    ]
    return max(runs, key=lambda run: run["time"]) if runs else None


def cmd_catalogs(api: Api, args: argparse.Namespace, out: Output) -> None:
    zone, place = ZoneInfo(args.tz), args.path or ""
    children = api.get(
        "search",
        place,
        [("fields", "specs"), ("fields", "structure"), ("page[limit]", "100")],
    )["data"]
    if not place:
        out(", ".join(child["id"] for child in children))
        return
    newest = {}
    for child in children:
        name, attributes = child["id"], child["attributes"]
        spec = next(
            (spec for spec in attributes["specs"] or [] if spec["name"] == RUNS_SPEC),
            None,
        )
        if spec is None:
            out(name, "is not a catalog of runs")
            continue
        sql = (spec.get("version") or "").startswith("3")
        run = newest_run(api, f"{place}/{name}", sql)
        count = (attributes.get("structure") or {}).get("count")
        if run is None:
            out(name, "is empty")
            continue
        newest[name] = run
        what = "latest of the last written" if sql else "newest"
        out(
            f"{place}/{name}",
            "PostgreSQL" if sql else "MongoDB",
            f"about {count} runs,",
            what,
            when(run["time"], zone),
        )
    if {"raw", "migration"} <= newest.keys():
        if newest["migration"]["time"] > newest["raw"]["time"]:
            out("raw is behind: migration has newer runs. Read migration.")
        elif api.get(
            "metadata",
            f"{place}/migration/{newest['raw']['uid']}",
            [("fields", "")],
            missing_ok=True,
        ):
            # Not proof that both are current: a newer run can sit behind the last five written.
            out(
                "migration has the newest run of raw, and its last five written are not newer. "
                "Not checked: runs in migration that are newer and were written earlier."
            )
        else:
            out(
                "migration is behind: it does not have the newest run of raw. Read raw."
            )


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="tiled_runs.py",
        description="Find Bluesky runs in Tiled and read a little of them. Each command prints little; options ask for more.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--tz", default="America/New_York", help="zone for times read and printed"
    )
    common.add_argument(
        "--max-output",
        type=int,
        default=20000,
        help="cut the output after this many characters",
    )
    commands = top.add_subparsers(dest="command", required=True)

    one = commands.add_parser(
        "catalogs",
        parents=[common],
        help="what an endstation holds and which catalog to read",
    )
    one.add_argument(
        "path",
        nargs="?",
        help="the name of an endstation; leave out to list the names at the top of the tree",
    )

    one = commands.add_parser(
        "runs", parents=[common], help="list runs of a catalog, newest first"
    )
    one.add_argument("path", help="a catalog of runs: ENDSTATION/raw")
    one.add_argument(
        "--count", type=int, default=5, help="how many runs (default 5, 300 at most)"
    )
    one.add_argument(
        "--keys",
        help="start keys to add to each line, comma-separated; a.b reaches inside",
    )
    one.add_argument("--scan-id", type=int, help="only runs with this scan ID")
    one.add_argument("--since", help="only runs started at or after this time")
    one.add_argument("--until", help="only runs started at or before this time")
    one.add_argument(
        "--where",
        action="append",
        metavar="KEY=VALUE",
        help="only runs whose start key has this value",
    )
    one.add_argument(
        "--finished",
        action="store_true",
        help="leave out runs with no stop document (aborted and failed runs stay)",
    )
    one.add_argument(
        "--exit-status",
        choices=("success", "abort", "fail"),
        help="only runs that ended with this exit status",
    )
    one.add_argument(
        "--max-chars",
        type=int,
        help="print values of --keys up to this length (default 60)",
    )

    one = commands.add_parser(
        "run",
        parents=[common],
        help="a summary of one run, or chosen keys, or all of it",
    )
    one.add_argument("path", help="a run: ENDSTATION/raw/UID (the whole uid)")
    one.add_argument(
        "--keys",
        help="start keys to print as well, comma-separated; a.b reaches inside",
    )
    one.add_argument(
        "--all",
        action="store_true",
        help="every key of the start document, and the stop document",
    )
    one.add_argument(
        "--max-chars", type=int, help="print values up to this length (default 300)"
    )

    one = commands.add_parser(
        "columns", parents=[common], help="the columns of a stream: shape, type, size"
    )
    one.add_argument("path", help="a run: ENDSTATION/raw/UID")
    one.add_argument("--stream", default="primary")

    one = commands.add_parser(
        "read", parents=[common], help="a few events of chosen columns"
    )
    one.add_argument("path", help="a run: ENDSTATION/raw/UID")
    one.add_argument("--columns", required=True, help="column names, comma-separated")
    one.add_argument("--stream", default="primary")
    one.add_argument("--rows", type=int, default=5, help="how many events (default 5)")
    one.add_argument(
        "--start", type=int, default=0, help="the first event to read (default 0)"
    )
    one.add_argument(
        "--csv", action="store_true", help="print CSV text (scalar columns only)"
    )
    one.add_argument(
        "--frame", type=int, default=0, help="for a detector column: which frame"
    )
    one.add_argument(
        "--corner", type=int, default=5, help="for a detector column: the corner's size"
    )
    return top


def check(args: argparse.Namespace) -> None:
    if args.command == "runs" and not 1 <= args.count <= PAGE:
        raise lib.Exit(2, f"--count must be 1 to {PAGE}.")
    if args.command == "read" and (
        not 1 <= args.rows <= 100_000
        or args.start < 0
        or args.frame < 0
        or not 1 <= args.corner <= 64
    ):
        raise lib.Exit(
            2,
            "--rows must be 1 to 100000, --start and --frame 0 or more, --corner 1 to 64.",
        )
    if args.max_output < 1000:
        raise lib.Exit(2, "--max-output must be 1000 or more.")
    try:
        ZoneInfo(args.tz)
    except (KeyError, ValueError):
        raise lib.Exit(2, f"Unknown time zone: {args.tz}.") from None
    if getattr(args, "path", None):
        args.path = args.path.strip("/")


COMMANDS = {
    "catalogs": cmd_catalogs,
    "runs": cmd_runs,
    "run": cmd_run,
    "columns": cmd_columns,
    "read": cmd_read,
}


def run(argv: list[str], site_file=None, clock=None, connect=tiled_py.connect) -> int:
    try:
        args = parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    where = None
    try:
        check(args)
        site = lib.SiteFile(site_file)
        where = lib.endpoint(
            site,
            tiled_py.URL_KEY,
            subpath_key=tiled_py.SUBPATH_KEY,
            helper_key=tiled_py.HELPER_KEY,
            scope_key=tiled_py.SCOPE_KEY,
        )
        token = lib.load_token(where, clock or lib.Clock(), "Tiled")
        try:
            client = connect(where.base, token)
        except lib.Exit:
            raise
        except Exception as exc:  # noqa: BLE001 - any failure to connect is reported in one line, without the token
            raise tiled_py.connect_failed(exc, where) from None
        out = Output(args.max_output)
        COMMANDS[args.command](Api(client, where), args, out)
        size = len("\n".join(out.lines)) + 1
        if getattr(args, "csv", False) and size > args.max_output:
            # A cut table is a wrong table: write nothing.
            raise lib.Exit(
                1,
                f"The CSV is {size} characters, over --max-output {args.max_output}: nothing written. "
                "Read fewer --rows or columns, or raise --max-output.",
            )
        sys.stdout.write(out.text())
    except lib.Exit as exc:
        if exc.message:
            lib.warn(exc.message)
        return exc.code
    except BrokenPipeError:
        return 0
    except Exception as exc:  # noqa: BLE001 - one line in place of a traceback
        if (
            where is not None
            and getattr(getattr(exc, "response", None), "status_code", None) == 401
        ):
            lib.warn(f"Token rejected (invalid or expired). {where.ask_user}.")
        else:
            lib.warn(
                f"Tiled request failed ({type(exc).__name__}: {str(exc)[:200]}). Do not retry in a loop."
            )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
