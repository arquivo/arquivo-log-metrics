"""Command line: check | pending | map | reduce | publish | run."""

import argparse
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

from . import __version__
from .config import ConfigError, load_config
from .cpu import available_cpus
from .discover import check, day_ranges, list_logs, pending
from .mapper import input_info, map_input, output_path_for
from .outputs import gsheets
from .outputs.csv import SHAPES, CsvError, read_rows, write_rows
from .partial import PartialError, check_writable, partial_path, write_partial
from .reader import DEFAULT_BLOCK_SIZE
from .reduce import BY, ReduceError, load_partials, parse_bound, reduce_log, warn_incomplete

log = logging.getLogger("arquivo_log_metrics")

EXIT_OK, EXIT_PROBLEMS, EXIT_USAGE = 0, 1, 2


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid date {value!r}, expected YYYY-MM-DD") from None


def _yesterday() -> date:
    return datetime.now(UTC).date() - timedelta(days=1)


def _workers(requested: int | None) -> int:
    if requested is not None:
        log.info("using %d worker processes (--workers)", requested)
        return requested
    n, reason = available_cpus()
    log.info("using %d worker processes (%s)", n, reason)
    return n


def _rate(partial: dict) -> str:
    q = partial["quality"]
    rejected = sum(q["lines_rejected"].values())
    pct = 100 * rejected / q["lines_read"] if q["lines_read"] else 0
    return f"{q['lines_read']} lines, {rejected} rejected ({pct:.4f} %), {partial['run']['seconds']} s"


# -- commands ----------------------------------------------------------------------------------------------


def cmd_check(args) -> int:
    if args.year:
        start, end = date(args.year, 1, 1), min(date(args.year, 12, 31), _yesterday())
    else:
        start, end = args.since, args.until or _yesterday()
    if start is None:
        raise ReduceError("give --year or --since")
    missing, empty = check(args.logs, start, end, args.pattern, args.exclude or ())
    for d in missing:
        print(f"{d}\tmissing")
    for f in empty:
        print(f"{f.date}\tempty\t{f.path}")
    log.info("%s to %s: %d missing, %d empty", start, end, len(missing), len(empty))
    return EXIT_PROBLEMS if missing or empty else EXIT_OK


def cmd_pending(args) -> int:
    sha = load_config(args.config).sha256 if args.config else None
    if args.outdated and sha is None:
        log.info("no --config given: --outdated ignores config changes")
    for p in pending(
        args.logs,
        args.partials,
        args.since,
        args.until,
        outdated=args.outdated,
        force=args.force,
        config_sha256=sha,
        pattern=args.pattern,
        exclude=args.exclude or (),
    ):
        log.info("%s: %s", p.file.path.name, p.reason)
        print(p.file.path)
    return EXIT_OK


def _map_one(path: str, config, workers: int, args) -> bool:
    try:
        partial = map_input(
            path,
            config,
            workers,
            source=getattr(args, "source", None),
            date=getattr(args, "date", None),
            block_size=getattr(args, "block_size", DEFAULT_BLOCK_SIZE),
        )
    except Exception as e:  # one failed input must not stop the others; the exit code reports it
        log.error("%s: %s: %s", path, type(e).__name__, e)
        log.debug("traceback", exc_info=True)
        return False
    if getattr(args, "stdout", False):
        json.dump(partial, sys.stdout, indent=1, sort_keys=True)
        sys.stdout.write("\n")
    else:
        if partial["input"]["date"] is None:
            log.error("%s: no date in the input name; give --date", path)
            return False
        out = output_path_for(args.partials, partial)
        try:
            write_partial(out, partial)
        except OSError as e:
            log.error("%s: cannot write %s: %s", path, out, e.strerror)
            return False
        log.info("%s → %s: %s", partial["input"]["name"], out, _rate(partial))
    return True


def _planned_partial(path: str, args) -> tuple[str, str]:
    """Where `map` would write the partial of `path`, and what it would do."""
    info = input_info(path, getattr(args, "source", None), getattr(args, "date", None))
    if getattr(args, "stdout", False):
        return "-", "print"
    if info.date is None:
        return "?", "fails: no date in the input name; give --date"
    out = partial_path(args.partials, info.date, info.name)
    return str(out), "replace" if out.exists() else "write"


def cmd_map(args) -> int:
    if not args.stdout and not args.partials:
        raise ConfigError("give --partials DIR or --stdout")
    if "-" in args.inputs and len(args.inputs) > 1:
        raise ConfigError("'-' (stdin) must be the only input")
    config = load_config(args.config)
    if args.dry_run:
        for path in args.inputs:
            out, action = _planned_partial(path, args)
            print(f"map\t{path}\t{action}\t{out}")
        return EXIT_OK
    if not args.stdout:
        check_writable(args.partials)
    workers = _workers(args.workers)
    ok = all([_map_one(path, config, workers, args) for path in args.inputs])
    return EXIT_OK if ok else EXIT_PROBLEMS


def _names(values: list[str] | None) -> set[str] | None:
    """Names from repeatable, comma-separated options (``--metrics a,b --metrics c``)."""
    names = {n.strip() for v in values or [] for n in v.split(",") if n.strip()}
    return names or None


def _reduce(partials: list[str], args, start: date | None, end: date | None) -> list:
    logs = set(args.log) if getattr(args, "log", None) else None
    rows = []
    for lp in load_partials(partials, logs, start, end).values():
        rows += reduce_log(
            lp,
            args.by,
            start,
            end,
            _names(getattr(args, "scope", None)),
            _names(getattr(args, "metrics", None)),
            args.allow_incomplete,
        )
    warn_incomplete(rows)
    return rows


def cmd_reduce(args) -> int:
    start, end = parse_bound(args.since, args.by, False), parse_bound(args.until, args.by, True)
    rows = _reduce(args.partials, args, start, end)
    if not rows:
        log.warning("no data for the selected logs and period")
    write_rows(rows, sys.stdout, args.format)
    return EXIT_OK


def _titles(config_paths: list[str] | None) -> dict[str, str]:
    titles = {}
    for path in config_paths or []:
        titles.update({s.name: s.title for s in load_config(path).services})
    return titles


def _publish(rows, args) -> int:
    if not args.credentials or not args.spreadsheet:
        raise ConfigError("publishing needs --credentials and --spreadsheet")
    client = gsheets.GspreadClient(args.credentials, args.spreadsheet)
    configs = args.config if isinstance(args.config, list) else [args.config] if args.config else []
    titles = _titles(configs)
    new_tabs, changes = gsheets.plan(client, rows, titles, args.layout, args.tab or gsheets.SINGLE_TAB)
    for tab in new_tabs:
        print(f"+ tab {tab}")
    per_tab: dict[str, list] = {}
    for ch in changes:
        per_tab.setdefault(ch.tab, []).append(ch)
    for tab, chs in per_tab.items():
        updated = [ch for ch in chs if ch.old not in ("", None)]
        print(f"{tab}: {len(chs)} cells to write, {len(updated)} of them replace a value")
        for ch in updated:
            print(f"  {tab}!{ch.a1}: {ch.old!r} → {ch.new!r}")
    if getattr(args, "dry_run", False) or getattr(args, "publish_dry_run", False):
        log.info("dry run: %d new tabs, %d cells to write", len(new_tabs), len(changes))
        return EXIT_OK
    gsheets.apply(client, new_tabs, changes)
    log.info("published: %d new tabs, %d cells written", len(new_tabs), len(changes))
    return EXIT_OK


def cmd_publish(args) -> int:
    return _publish(read_rows(sys.stdin), args)


def _run_range(args) -> tuple[date, date]:
    """``--since``/``--until``; with only ``--pattern``, the dates of the matching files; else the last
    ``--days`` days up to yesterday."""
    if args.pattern and not args.since:
        files = list_logs(args.logs, None, args.until, args.pattern, args.exclude or ())
        if not files:
            raise ConfigError(f"no file in {args.logs} matches {args.pattern!r}")
        return date.fromisoformat(files[0].date), args.until or date.fromisoformat(files[-1].date)
    until = args.until or _yesterday()
    return args.since or until - timedelta(days=args.days - 1), until


def cmd_run(args) -> int:
    config = load_config(args.config)
    since, until = _run_range(args)
    status = EXIT_OK

    missing, empty = check(args.logs, since, until, args.pattern, args.exclude or ())
    if not args.dry_run:
        for first, last, n in day_ranges(missing):
            log.error("%s: no log file", first if n == 1 else f"{first} to {last} ({n} days)")
        for f in empty:
            log.error("%s: empty log file", f.path)
    if missing or empty:
        status = EXIT_PROBLEMS

    todo = pending(
        args.logs,
        args.partials,
        since,
        until,
        outdated=args.outdated,
        config_sha256=config.sha256,
        pattern=args.pattern,
        exclude=args.exclude or (),
    )
    log.info("%d inputs to map between %s and %s", len(todo), since, until)
    if args.dry_run:
        # Nothing is read or written: what a run would do, one tab-separated line per step.
        for first, last, n in day_ranges(missing):
            print(f"missing\t{first}\t{last}\t{n}")
        for f in empty:
            print(f"empty\t{f.path}")
        for p in todo:
            out = partial_path(args.partials, p.file.date, p.file.path.name)
            print(f"map\t{p.file.path}\t{p.reason}\t{out}")
        print(f"reduce\t{since}\t{until}\tby {args.by}")
        if args.publish:
            print(f"publish\t{args.spreadsheet}")
        return status
    if todo:
        check_writable(args.partials)
    workers = _workers(args.workers)
    files = max(1, min(args.parallel_files, len(todo) or 1))
    per_file = max(1, workers // files)
    if files > 1:
        log.info("mapping %d files at a time, %d workers each", files, per_file)
    with ThreadPoolExecutor(max_workers=files) as pool:
        results = list(pool.map(lambda p: _map_one(str(p.file.path), config, per_file, args), todo))
    if not all(results):
        status = EXIT_PROBLEMS

    rows = _reduce([args.partials], args, since, until)
    if args.output:
        with open(args.output, "w", encoding="utf-8", newline="") as f:
            write_rows(rows, f, args.format)
    else:
        write_rows(rows, sys.stdout, args.format)

    if args.publish:
        status = max(status, _publish(rows, args))
    return status


# -- argument parsing --------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="arquivo-log-metrics",
        description="Monthly metrics from web server access logs, as counters that add up.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="log progress to stderr")
    p.add_argument("-q", "--quiet", action="store_true", help="log errors only")
    sub = p.add_subparsers(dest="command", required=True)

    def workers(sp):
        sp.add_argument(
            "--workers",
            type=int,
            metavar="N",
            help="parser processes (default: the CPUs available, from the affinity mask and cgroup quota; "
            "0 parses in the main process)",
        )

    s = sub.add_parser("check", help="list days without a log file; exit 1 if any")
    s.add_argument("logs", help="logs directory")
    s.add_argument(
        "--pattern",
        help="only files whose name matches this shell-style pattern, e.g. 'logfile.2026-*' (quote it)",
    )
    s.add_argument(
        "--exclude",
        action="append",
        metavar="PATTERN",
        help="leave out files whose name matches this shell-style pattern (repeatable), e.g. "
        "'logfile.2026-02-04.p*'",
    )
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--year", type=int, help="the whole year (up to yesterday, UTC)")
    g.add_argument("--since", type=_date, metavar="YYYY-MM-DD")
    s.add_argument("--until", type=_date, metavar="YYYY-MM-DD", help="default: yesterday (UTC)")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("pending", help="list inputs whose partial is missing or out of date")
    s.add_argument("logs", help="logs directory")
    s.add_argument(
        "--pattern",
        help="only files whose name matches this shell-style pattern, e.g. 'logfile.2026-*' (quote it)",
    )
    s.add_argument(
        "--exclude",
        action="append",
        metavar="PATTERN",
        help="leave out files whose name matches this shell-style pattern (repeatable), e.g. "
        "'logfile.2026-02-04.p*'",
    )
    s.add_argument("--partials", required=True, help="partials directory")
    s.add_argument("--since", type=_date, metavar="YYYY-MM-DD")
    s.add_argument("--until", type=_date, metavar="YYYY-MM-DD")
    s.add_argument(
        "--outdated",
        action="store_true",
        help="also list partials from older rules or format versions, or another --config",
    )
    s.add_argument("--force", action="store_true", help="list every input")
    s.add_argument("--config", help="config file, to detect config changes with --outdated")
    s.set_defaults(func=cmd_pending)

    s = sub.add_parser("map", help="count one or more inputs into partials")
    s.add_argument(
        "inputs", nargs="+", metavar="INPUT", help="log file (.tar.gz, .gz or plain), or - for stdin"
    )
    s.add_argument("--config", required=True, help="config file of the log")
    s.add_argument("--partials", help="partials directory")
    s.add_argument(
        "--dry-run", action="store_true", help="print each input and the partial it would write, read nothing"
    )
    s.add_argument("--stdout", action="store_true", help="print the partial instead of writing it")
    s.add_argument("--source", help="with -, the original file: its name, date, size and mtime are recorded")
    s.add_argument("--date", type=lambda v: _date(v).isoformat(), help="input date, when not in its name")
    s.add_argument("--block-size", type=int, default=DEFAULT_BLOCK_SIZE, help=argparse.SUPPRESS)
    workers(s)
    s.set_defaults(func=cmd_map)

    def reduce_args(sp):
        sp.add_argument("--log", action="append", help="only this log (repeatable)")
        sp.add_argument("--scope", action="append", help="only this scope: site or a service (repeatable)")
        sp.add_argument(
            "--metrics",
            action="append",
            metavar="NAMES",
            help="only these metrics, comma-separated (repeatable; default: every metric)",
        )
        sp.add_argument("--by", choices=BY, default="day", help="period of each row (default: day)")
        sp.add_argument(
            "--format",
            choices=SHAPES,
            default="wide",
            help="wide: a column per metric (default); long: a row per metric",
        )
        sp.add_argument(
            "--allow-incomplete",
            action="store_true",
            help="give values for periods with missing days (sum of the measured days)",
        )

    s = sub.add_parser("reduce", help="sum partials per period into CSV")
    s.add_argument("partials", nargs="+", help="partials directory")
    s.add_argument("--from", dest="since", metavar="PERIOD", help="YYYY, YYYY-MM or YYYY-MM-DD")
    s.add_argument("--to", dest="until", metavar="PERIOD", help="YYYY, YYYY-MM or YYYY-MM-DD")
    reduce_args(s)
    s.set_defaults(func=cmd_reduce)

    def publish_args(sp, required: bool):
        sp.add_argument("--credentials", required=required, help="service-account JSON key file")
        sp.add_argument("--spreadsheet", required=required, help="spreadsheet id")
        sp.add_argument(
            "--layout",
            choices=gsheets.LAYOUTS,
            default="tabs",
            help="tabs: a tab per log and per service (default); single: every log and scope in one tab",
        )
        sp.add_argument(
            "--tab", metavar="NAME", help=f"the tab of --layout single (default {gsheets.SINGLE_TAB})"
        )
        if required:
            sp.add_argument("--dry-run", action="store_true", help="print the changes without writing them")
        else:
            sp.add_argument(
                "--publish-dry-run",
                action="store_true",
                help="map and reduce, then print the spreadsheet changes without writing them",
            )

    s = sub.add_parser("publish", help="upsert CSV rows from reduce (stdin) into the spreadsheet")
    publish_args(s, True)
    s.add_argument(
        "--config", action="append", help="config files, for the services' tab titles (repeatable)"
    )
    s.set_defaults(func=cmd_publish)

    s = sub.add_parser("run", help="check, pending, map, reduce (and publish): the scheduled entry point")
    s.add_argument("--config", required=True, help="config file of the log")
    s.add_argument("--logs", required=True, help="logs directory")
    s.add_argument("--partials", required=True, help="partials directory")
    s.add_argument(
        "--pattern",
        help="only files whose name matches this shell-style pattern, e.g. 'logfile.2026-*' (quote it); "
        "without --since, the run covers the dates of the matching files",
    )
    s.add_argument(
        "--exclude",
        action="append",
        metavar="PATTERN",
        help="leave out files whose name matches this shell-style pattern (repeatable), e.g. "
        "'logfile.2026-02-04.p*'",
    )
    s.add_argument(
        "--dry-run",
        action="store_true",
        help="print the missing days, the inputs to map and the partials they would write; change nothing",
    )
    s.add_argument("--since", type=_date, metavar="YYYY-MM-DD", help="default: --days before --until")
    s.add_argument("--until", type=_date, metavar="YYYY-MM-DD", help="default: yesterday (UTC)")
    s.add_argument("--days", type=int, default=7, help="days to cover when --since is not given (default 7)")
    s.add_argument("--outdated", action="store_true", help="also remap partials from older rules or config")
    s.add_argument(
        "--parallel-files",
        type=int,
        default=1,
        metavar="M",
        help="map M files at a time, sharing the workers (default 1)",
    )
    s.add_argument("--output", help="write the CSV here instead of stdout")
    s.add_argument("--publish", action="store_true", help="publish the rows to the spreadsheet")
    publish_args(s, False)
    reduce_args(s)
    workers(s)
    s.set_defaults(func=cmd_run)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    level = logging.ERROR if args.quiet else logging.INFO if args.verbose else logging.WARNING
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    if getattr(args, "workers", None) is not None and args.workers < 0:
        log.error("--workers must be 0 or more")
        return EXIT_USAGE
    if getattr(args, "tab", None) is not None and (args.layout != "single" or not args.tab.strip()):
        log.error("--tab needs a name and --layout single")
        return EXIT_USAGE
    try:
        return args.func(args)
    except (ConfigError, ReduceError, PartialError, CsvError, gsheets.PublishError, FileNotFoundError) as e:
        log.error("%s", e)
        return EXIT_USAGE
    except BrokenPipeError:
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
