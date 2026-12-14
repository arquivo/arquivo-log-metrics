"""`map`: one input → one partial, parallel inside the input.

The calling process reads and decompresses the input and cuts it into blocks of whole lines, each tagged
with its tar member and format. Worker processes parse and classify the lines of each block and keep their
own counters until the input ends; the caller then adds the workers' counters up. Counters are sums, so the
result doesn't depend on how lines were split into blocks or which worker got which block.
"""

import logging
import multiprocessing as mp
import os
import queue
import sys
import time
import traceback
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import __version__
from .config import Config, parse_config
from .discover import file_date, mtime_iso
from .metrics import measured
from .parsers import AUTO, detect, make_parser
from .parsers.clock import LocalClock
from .partial import FORMAT, FORMAT_VERSION, partial_path
from .reader import DEFAULT_BLOCK_SIZE, decompressor, iter_blocks, open_members, peek
from .rules import RULES_VERSION, Classifier, expand, merge_acc

log = logging.getLogger(__name__)

POLL_SECONDS = 1.0
DETECT_BYTES = 1 << 16


class MapError(RuntimeError):
    pass


@dataclass
class WorkerResult:
    acc: dict = field(default_factory=dict)
    rejected: Counter = field(default_factory=Counter)
    lines_read: int = 0
    lines_parsed: int = 0
    member_lines: Counter = field(default_factory=Counter)
    first: int | None = None
    last: int | None = None

    def merge(self, other: "WorkerResult") -> None:
        merge_acc(self.acc, other.acc)
        self.rejected.update(other.rejected)
        self.lines_read += other.lines_read
        self.lines_parsed += other.lines_parsed
        self.member_lines.update(other.member_lines)
        if other.first is not None and (self.first is None or other.first < self.first):
            self.first = other.first
        if other.last is not None and (self.last is None or other.last > self.last):
            self.last = other.last


class Worker:
    """Parses and classifies blocks, keeping counters across blocks."""

    def __init__(self, config: Config):
        self.config = config
        self.clock = LocalClock(config.timezone)
        self.classifier = Classifier(config)
        self.parsers: dict = {}
        self.result = WorkerResult(acc=self.classifier.acc)

    def process(self, member: int, parser_name: str, block: bytes) -> None:
        parser = self.parsers.get(parser_name)
        if parser is None:
            parser = self.parsers[parser_name] = make_parser(
                parser_name, self.clock, self.config.default_vhost
            )
        parse = parser.parse
        add = self.classifier.add
        rejected = self.result.rejected
        lines = block.split(b"\n")
        lines.pop()  # blocks end with a newline
        if b"\r" in block:  # CRLF line ends; a CR inside a field is escaped by the server
            lines = [line[:-1] if line.endswith(b"\r") else line for line in lines]
        parsed = 0
        for line in lines:
            if not line:
                rejected["empty"] += 1
                continue
            r = parse(line)
            if r.__class__ is str:
                rejected[r] += 1
            else:
                add(r)
                parsed += 1
        self.result.lines_read += len(lines)
        self.result.lines_parsed += parsed
        self.result.member_lines[member] += len(lines)

    def finish(self) -> WorkerResult:
        self.result.first = self.clock.first
        self.result.last = self.clock.last
        return self.result


def _worker_main(config_text: str, config_source: str, tasks, results) -> None:
    try:
        worker = Worker(parse_config(config_text, config_source))
        while (task := tasks.get()) is not None:
            worker.process(*task)
        results.put(("ok", worker.finish()))
    except BaseException:  # reported to the parent, which fails the input
        results.put(("error", traceback.format_exc()))
        sys.exit(1)  # the queue is flushed at exit; the exit code tells the parent to stop feeding blocks


class _Pool:
    def __init__(self, config: Config, workers: int):
        ctx = mp.get_context("spawn")
        self.tasks = ctx.Queue(maxsize=workers * 2)
        self.results = ctx.Queue()
        self.procs = [
            ctx.Process(
                target=_worker_main, args=(config.text, config.log, self.tasks, self.results), daemon=True
            )
            for _ in range(workers)
        ]
        for p in self.procs:
            p.start()

    def _check_alive(self) -> None:
        dead = [p.exitcode for p in self.procs if p.exitcode not in (None, 0)]
        if not dead:
            return
        try:  # prefer the worker's own report
            while True:
                status, value = self.results.get(timeout=POLL_SECONDS)
                if status != "ok":
                    raise MapError(f"worker failed:\n{value}")
        except queue.Empty:
            pass
        raise MapError(f"worker process exited with code {dead[0]}")

    def put(self, task) -> None:
        self._check_alive()
        while True:
            try:
                self.tasks.put(task, timeout=POLL_SECONDS)
                return
            except queue.Full:
                self._check_alive()

    def finish(self) -> WorkerResult:
        for _ in self.procs:
            self.put(None)
        total = WorkerResult()
        for _ in self.procs:
            while True:
                try:
                    status, value = self.results.get(timeout=POLL_SECONDS)
                    break
                except queue.Empty:
                    self._check_alive()
            if status != "ok":
                raise MapError(f"worker failed:\n{value}")
            total.merge(value)
        for p in self.procs:
            p.join()
        return total

    def close(self) -> None:
        for p in self.procs:
            if p.is_alive():
                p.terminate()
        for p in self.procs:
            p.join()
        self.tasks.close()
        self.results.close()
        self.tasks.cancel_join_thread()


@dataclass
class InputInfo:
    name: str
    date: str | None
    size: int | None
    mtime: str | None


def input_info(path: str, source: str | None = None, date: str | None = None) -> InputInfo:
    """Name, date, size and mtime of an input. For stdin, they come from `source` (the original file)."""
    ref = source or path
    name = os.path.basename(ref) if ref != "-" else "-"
    size = mtime = None
    if ref != "-":
        try:
            st = os.stat(ref)
            size, mtime = st.st_size, mtime_iso(st.st_mtime)
        except OSError:
            if path != "-":
                raise
    return InputInfo(name, date or file_date(name), size, mtime)


def map_input(
    path: str,
    config: Config,
    workers: int,
    *,
    source: str | None = None,
    date: str | None = None,
    block_size: int = DEFAULT_BLOCK_SIZE,
) -> dict:
    """Map one input (a file, or ``-`` for stdin) and return its partial.

    `workers` is the number of worker processes; 0 parses in this process (for tests and small inputs).
    """
    info = input_info(path, source, date)
    started = time.monotonic()
    members: list[dict] = []
    total = WorkerResult()
    pool = _Pool(config, workers) if workers > 0 else None
    inline = Worker(config) if pool is None else None
    try:
        with open_members(path, info.name) as stream:
            for idx, (member_name, member) in enumerate(stream):
                entry = {"name": member_name, "parser": config.format}
                members.append(entry)
                if config.format == AUTO:
                    sample, member = peek(member, DETECT_BYTES)
                    entry["parser"] = detect(sample, config.timezone)
                    if entry["parser"] is None and sample:
                        where = info.name if member_name == info.name else f"{info.name}: {member_name}"
                        log.warning("%s: log format not recognised, lines rejected", where)
                for block in iter_blocks(member, block_size):
                    if entry["parser"] is None:
                        n = block.count(b"\n")
                        total.lines_read += n
                        total.rejected["unknown_format"] += n
                        total.member_lines[idx] += n
                    elif pool is not None:
                        pool.put((idx, entry["parser"], block))
                    else:
                        inline.process(idx, entry["parser"], block)
        total.merge(pool.finish() if pool is not None else inline.finish())
    finally:
        if pool is not None:
            pool.close()

    if path != "-":
        after = input_info(path, source, date)
        if (after.size, after.mtime) != (info.size, info.mtime):
            raise MapError(f"{path} changed while it was read; map it again")

    # What the input measured: the fields every parsed member provides. An input with no parsed line
    # (empty, or in no known format) measured nothing, so its days stay incomplete instead of reading zero.
    fields = None
    for idx, entry in enumerate(members):
        entry["lines"] = total.member_lines.get(idx, 0)
        if entry["parser"] is not None and entry["lines"]:
            p = make_parser(entry["parser"], LocalClock("UTC"))
            fields = p.fields if fields is None else fields & p.fields
    scope_metrics, hourly_metrics = measured(fields, config.pages) if total.lines_parsed else ([], [])
    elapsed = time.monotonic() - started
    clock = LocalClock("UTC")
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "tool_version": __version__,
        "rules_version": RULES_VERSION,
        "log": config.log,
        "timezone": config.timezone,
        "config_sha256": config.sha256,
        "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "input": {
            "name": info.name,
            "date": info.date,
            "size": info.size,
            "mtime": info.mtime,
            "members": members,
        },
        "scopes": config.scopes,
        "measured": scope_metrics,
        "measured_hourly": hourly_metrics,
        "quality": {
            "lines_read": total.lines_read,
            "lines_parsed": total.lines_parsed,
            "lines_rejected": dict(sorted(total.rejected.items())),
            "first_ts": clock.iso(total.first),
            "last_ts": clock.iso(total.last),
        },
        "run": {
            "workers": workers,
            "decompressor": decompressor(),
            "seconds": round(elapsed, 1),
        },
        "days": expand(total.acc, scope_metrics, hourly_metrics),
    }


def output_path_for(partials_dir: str | Path, partial: dict) -> Path:
    return partial_path(partials_dir, partial["input"]["date"], partial["input"]["name"])
