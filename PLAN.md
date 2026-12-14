# arquivo-log-metrics — implementation plan

Tracking issue: [arquivo/pwa-technologies#1499](https://github.com/arquivo/pwa-technologies/issues/1499)

## 1. Goal

A batch, Unix-pipe-oriented Python tool, `arquivo-log-metrics`, that reads the archived web server access logs and
produces the monthly numbers we report. It replaces:

| Today | Numbers | Replaced by |
|---|---|---|
| AWStats (`logs.arquivo.pt`) | Hits, pages, bandwidth | site-wide counters (§4.1) |
| LogAnalyzer `get-yearly-stats.sh` + manual copy/paste into the sheet *Metrics of APIs and services* | Per-service requests and filtered requests | per-service counters (§4.2) and a new spreadsheet (§5.5) |
| LogAnalyzer `check-yearly-logs.sh` | Missing days | `arquivo-log-metrics check` |

Principles:

- **Every metric is a counter (a sum).** Each input file yields counters per day. Combining files, days, months or
  servers means adding numbers. No averages, ratios, percentiles or distinct counts are stored. Ratios such as mean
  response time are computed when reporting, from two sums.
- **The log format is a plug-in.** Apache httpd today, Caddy JSON when Caddy replaces httpd (#1602). Parsers turn
  lines into one normalised record. Everything after the parser works on that record only.
- **Results stay readable as the tool grows.** The per-file output is versioned JSON. Partials written by older
  versions can be merged with newer ones, and missing metrics are reported as *not measured*, never as zero (§5.3).
- **Distributed as a Docker image**, run by an Ansible playbook with `docker run`.

LogAnalyzer is the reference for *what* we measure, not *how*: its known issues are fixed (§4.4).

Out of scope: distinct counts (unique visitors, distinct IPs), visits/sessions, real-time metrics, GeoIP/ASN, a
database. The ClickHouse proposal in [#1605](https://github.com/arquivo/pwa-technologies/issues/1605) covers the
analytics-platform side.

## 2. Inputs

### 2.1 Files

- `/data/logs/<log_name>/logfile.YYYY-MM-DD.tar.gz`, one per day, for `arquivo.pt_apache`,
  `memorial.arquivo.pt_apache` and `sobre.arquivo.pt_apache`.
- The tar holds either one merged member (`logfile.YYYY-MM-DD`, when the Ansible merge step runs) or **one member per
  server** (`logfile.YYYY-MM-DD.<server>`, when it doesn't). The reader iterates over all members, so both layouts
  work. Plain `.gz`, uncompressed files and stdin work too.
- Sizes: **2–19 GB compressed per day** (Nov–Dec 2026). Assuming the usual ~10× ratio, that is roughly 20–200 GB and
  100 M–1 B lines per day; phase 1 measures it. Performance shapes the design (§5.4).
- Files are sometimes re-copied days later, so `pending` detects a changed input and reprocesses it.
- Rotation is at UTC midnight (`rotatelogs ... 86400` without `-l`), so a file's name is not the local day of all its
  lines (§6.1).

### 2.2 Line formats

The lines below are **made up** and only show the field layout: documentation IP ranges, example domains.

**`arquivo.pt`**: Apache `combinedreqtime` =
`%h %l %u %t "%r" %>s %b "%{Referer}i" "%{User-Agent}i" %D %{ARQUIVO_BLOCK}e`

```
192.0.2.10 - - [03/Dec/2026:14:05:10 +0000] "GET /wayback/20240101120000/https://example.pt/ HTTP/1.1" 200 51234 "https://arquivo.pt/page/search?query=example" "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0" 183421 -
2001:db8::7 - - [03/Dec/2026:14:05:11 +0000] "GET /textsearch?q=example&maxItems=10 HTTP/1.1" 200 8812 "-" "python-requests/2.32.3" 95210 -
198.51.100.23 - - [03/Dec/2026:14:05:12 +0000] "GET /wayback/cdx?url=example.pt&output=json HTTP/1.1" 403 199 "-" "ExampleBot/1.0" 312 useragent
```

**`memorial` / `sobre`**: `combinedreqtime_vhost` / `combinedreqtime_sobre` add `%v` after the timestamp and have no
`ARQUIVO_BLOCK`:

```
192.0.2.44 - - [03/Dec/2026:14:06:00 +0000] memorial.arquivo.pt "GET /example.pt/ HTTP/1.1" 200 20456 "-" "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36" 45012
```

**Older years**: plain `combined` (no `%D`, no `ARQUIVO_BLOCK`):

```
192.0.2.10 - - [14/Mar/2019:09:12:45 +0000] "GET /wayback/cdx?url=example.pt HTTP/1.1" 200 1530 "-" "curl/7.58.0"
```

**Caddy (later)**: one JSON object per line (Caddy v2 `http.log.access`, `format json`):

```json
{"level":"info","ts":1796306710.0,"logger":"http.log.access","msg":"handled request","request":{"remote_ip":"192.0.2.10","remote_port":"51544","client_ip":"192.0.2.10","proto":"HTTP/1.1","method":"GET","host":"arquivo.pt","uri":"/textsearch?q=example","headers":{"User-Agent":["python-requests/2.32.3"],"Referer":["https://arquivo.pt/"]}},"bytes_read":0,"duration":0.0952,"size":8812,"status":200}
```

Before implementing, collect **real samples, anonymised**: replace IPs with `192.0.2.x`/`2001:db8::x` and drop query
strings that could identify people. Take a few hundred lines per log and era, including odd lines (malformed request
lines, `-` bytes, quotes in the User-Agent, each block reason). They confirm the service paths in §4.2 and become test
fixtures. Real log lines never go into the repository.

### 2.3 Normalised record

Every parser yields the same record:

| Field | Apache | Caddy |
|---|---|---|
| `ts` (aware datetime) | `%t` | `ts` (epoch) |
| `client_ip` | `%h` | `request.client_ip` |
| `vhost` | `%v` or config default | `request.host` |
| `method`, `path`, `query` | split from `%r` | `request.method`, `request.uri` |
| `status` | `%>s` | `status` |
| `bytes_sent` | `%b` (`-` → 0) | `size` |
| `duration_us` | `%D`, or *absent* | `duration × 10⁶` |
| `user_agent`, `referer` | quoted fields | `request.headers` |
| `block_reason` | `ARQUIVO_BLOCK`, or *absent* | to define when Caddy's blocking is known |

The parser is selected per log in the config file (`format = "apache:combinedreqtime"`, `"apache:combined"`,
`"apache:vhost"`, `"caddy:json"`). With `format = "auto"`, each tar member is detected from its first lines (`{` →
Caddy), so one day can mix Apache and Caddy members during a migration. A field the format doesn't have is *absent*,
and the metrics that need it are not measured for that input (§5.3).

## 3. Name, command, licence

- Repository, package, command and image: **`arquivo-log-metrics`** (Python package `arquivo_log_metrics`, console
  script `arquivo-log-metrics`, image `docker.io/arquivo/arquivo-log-metrics`).
- Public GitHub repository `arquivo/arquivo-log-metrics`, licence **AGPL-3.0**.
- Conventions as in `arquivo/caddy-fair-admission`: conventional commits (commitlint), semantic-release for versions,
  a GitHub Actions workflow that builds and pushes the image to Docker Hub on release.

## 4. Metrics

Counters are keyed by `day → scope → metric`, plus an hourly breakdown (`day → hour → scope → metric`) for a few
metrics. `scope` is `site` or a service name.

### 4.1 Per scope (site and every service)

| Metric | Definition | KPI |
|---|---|---|
| `requests` | every parsed request | ✅ main KPI |
| `requests_filtered` | `requests` minus internal networks, monitoring and blocked requests (§6.2) | ✅ for services |
| `bytes_sent` | sum of bytes sent, all requests | ✅ "Volume de dados servidos" |
| `pages` | best-effort page views (§4.1.1); optional | "N.º de pageviews" if reliable |
| `requests_internal`, `requests_monitoring` | requests from the internal-network / monitoring lists | |
| `requests_blocked_ip`, `_useragent`, `_signature`, `_other` | `block_reason` values (`_other`: any other value) | |
| `requests_declared_robot` | User-Agent declares itself a robot (pinned list). Only counts self-declared robots: much robot traffic doesn't declare itself (e.g. from big cloud providers), so this is **not** a measure of robot traffic | |
| `requests_ipv6` | client is IPv6 | |
| `method_get`, `method_head`, `method_post`, `method_other` | per HTTP method | |
| `status_1xx` … `status_5xx`, `status_other` | per status class (`status_other`: outside 100–599) | |
| `status_403`, `status_404`, `status_429`, `status_503` | statuses worth watching on their own | |
| `duration_us_sum` | sum of `duration_us`; mean = `duration_us_sum / duration_count` | |
| `duration_count` | requests with a duration (the denominator; older formats have none) | |
| `duration_lt_10ms`, `_10_100ms`, `_100ms_1s`, `_1_10s`, `_10_60s`, `_ge_60s` | requests per response-time range; disjoint ranges, so they add up across files | |

The main traffic KPIs are `requests` (hits) and `bytes_sent`. There is no robot/human split of requests or bytes:
User-Agents can't tell them apart reliably.

#### 4.1.1 Pages (best effort)

Telling a page view from an embedded resource is hard with access logs alone. For replay, every image, script and
stylesheet of an archived page is also a `/wayback/…` request, often without a file extension. The heuristic, applied
to filtered requests with status 2xx/304:

1. the path's extension is not a static asset (`css js gif jpg jpeg png bmp ico svg webp woff woff2 eot rss xml swf
   map`);
2. for replay, the pywb modifier in the timestamp segment decides: embedded-resource modifiers (`im_`, `js_`, `cs_`,
   `oe_`, `if_`, `fr_`, `id_`) are not pages; one request per top-level page view counts (framed `/wayback/<ts>/…`
   *or* its `mp_` content, not both). The exact rule is to be confirmed on the real samples.

It costs a few string comparisons per line. It is kept only if, in phase 1:
- it costs under ~5 % of `map` time, and
- it gives plausible numbers against AWStats pages.

Otherwise `pages` is dropped and hits (`requests`) are the only traffic KPI. Thanks to §5.3, dropping or adding it
later doesn't affect old partials.

A reliable signal would need the browser's `Sec-Fetch-Dest` header (`document` for page views) in the access log
(`"%{Sec-Fetch-Dest}i"` in Apache, or the request headers in Caddy's JSON). That would be a log format change in
`arquivo-operation`, outside this tool; the parser would pick it up as an optional field.

Hourly breakdown (site and services): `requests`, `bytes_sent`, `status_5xx`, `duration_ge_10s` per local hour. Sums
of those give the daily profile and the busiest hour of a day or month. The peak is computed when reporting.

Per input (data quality, in the partial's `quality` block): `lines_read`, `lines_parsed`, `lines_rejected` by reason,
`members`, first and last timestamp. A request whose request line is `-` or malformed (e.g. a 408 on an idle
connection) is not rejected: it is a request, counted with method `other` and no path.

### 4.2 Services

Rules live in each log's config file, so each log only gets the services that exist on it (no Arquivo404 on `sobre`).
Paths match the parsed path on a segment boundary.

`arquivo.pt` (paths to confirm against the real samples):

| Service | Methods | Path rule |
|---|---|---|
| Arquivo.pt API (TextSearch) | GET | `/textsearch` |
| ImageSearch API | GET | `/imagesearch` |
| CDX Server API | GET | `/wayback/cdx` |
| Memento API | GET | `/wayback/timemap` |
| SavePageNow | GET | `/services/savepagenow`, `/services/archivepagenow` |
| SavePageNow record | GET | `/save/now/record` |
| CompletePage | GET | `/services/complete-page` |
| CompletePage record | GET | `/noFrame/patching/record` |
| Arquivo404 | GET | `/arquivo404server`; `/arquivo404.js` before 2022-10-17 |
| Replay (framed) *(new)* | GET | `/wayback/<14-digit timestamp>…` |
| Replay (noFrame) *(new)* | GET | `/noFrame/replay/…` |
| Search UI *(new)* | GET | `/page/search`, `/image/search` |

`memorial` and `sobre`: site-wide counters first. Services are added when their paths are known from the samples.

### 4.3 Proposed later (all counters)

- Referer class (none / arquivo.pt / search engine / other external), for example to measure Arquivo404 click-through.
- Bytes per response-size range.
- HTTP protocol version (1.1 / 2 / 3), once Caddy logs it.

### 4.4 LogAnalyzer issues fixed

| LogAnalyzer | arquivo-log-metrics |
|---|---|
| `grep 'GET /textsearch'` anywhere in the line (also `/textsearchX`, or the text inside a User-Agent) | parsed method + path on a segment boundary |
| Private-range regex with typos (`172\.3[1-2]`, `192\.1681.`), IPv4 only | `ipaddress` CIDR lists, IPv4 and IPv6 |
| Filter list differs from AWStats `SkipHosts` (FCCN networks) | one named list in the config file |
| Every status counted together | status counters |
| Days bucketed by file name | by each line's own timestamp (§6.1) |
| Arquivo404 path change in 2022 not handled | dated alternative paths |
| `/noFrame/patching/record` not counted | separate service |
| Missing days only produce a warning | `check` exits non-zero; `reduce` reports incomplete periods |
| A whole month is uncompressed to disk, then grepped once per service | one streaming pass, nothing written uncompressed |

## 5. Architecture

Map/reduce over files. Each step is a sub-command that can be used on its own in a pipe.

```
logs dir ─▶ pending ─▶ map (one JSON partial per input file) ─▶ partials dir ─▶ reduce ─▶ CSV ─▶ publish ─▶ Google Sheet
```

### 5.1 Commands

```bash
L=/data/logs/arquivo.pt_apache
P=/data/log-metrics/partials/arquivo.pt_apache

arquivo-log-metrics check   $L --year 2026                         # missing days; exit 1 if any
arquivo-log-metrics pending $L --partials $P \
  | xargs -r -n 1 arquivo-log-metrics map --config arquivo.pt.toml --partials $P   # all cores; --workers N to limit
arquivo-log-metrics reduce  $P --from 2026-01 --to 2026-12 > 2026.csv   # a row per day and scope
arquivo-log-metrics publish --credentials sa.json --spreadsheet <id> < 2026.csv

arquivo-log-metrics run --config arquivo.pt.toml --logs $L --partials $P --since 2026-12-01
                                                       # check + pending + map + reduce + optional publish (for cron/Ansible)
arquivo-log-metrics run --config arquivo.pt.toml --logs $L --partials $P --pattern 'logfile.2026-*' --dry-run
                                                       # what a run over every 2026 file would do
```

| Command | Input | Output | Notes |
|---|---|---|---|
| `check` | logs dir, year or range, `--pattern` | missing days | leap years |
| `pending` | logs dir, partials dir, `--pattern` | input paths, one per line | listed when the partial is missing or the input size/mtime differs; `--outdated` also lists partials written with an older rules version or config; `--force` lists everything |
| `map` | inputs, or `-` (stdin) with `--source`, `--date` | one partial per input | written to a temporary file and renamed, so a failure leaves no partial and the next `pending` retries; `--dry-run` prints the partials it would write |
| `reduce` | partials dir, period, `--log`, `--scope`, `--metrics` | CSV on stdout | sums; reports coverage (§5.3); a row per day and scope, `--format long` a row per metric |
| `publish` | CSV on stdin, `--credentials`, `--spreadsheet` | sheet cells | `--dry-run` prints the changes |
| `run` | all of the above | | the single entry point for the scheduled container run; `--dry-run` changes nothing |

`--pattern` is a shell-style pattern on file names, matched by the tool, so it works inside a container where
the host shell can't expand it.

### 5.2 Partial file (JSON)

One per input: `<partials>/<YYYY>/<input-name>.json`. Example (shortened):

```json
{
  "format": "arquivo-log-metrics/partial",
  "format_version": 1,
  "tool_version": "1.0.0",
  "rules_version": 1,
  "log": "arquivo.pt",
  "config_sha256": "…",
  "input": {"name": "logfile.2026-12-03.tar.gz", "size": 20401234567, "mtime": "2026-12-10T16:14:00Z",
            "members": [{"name": "logfile.2026-12-03", "parser": "apache:combinedreqtime"}]},
  "measured": ["requests", "requests_filtered", "bytes_sent", "pages", "duration_us_sum", "duration_count", "…"],
  "quality": {"lines_read": 812345678, "lines_parsed": 812340001, "lines_rejected": {"bad_format": 5677},
              "first_ts": "2026-12-03T00:00:00Z", "last_ts": "2026-12-03T23:59:59Z"},
  "days": {
    "2026-12-03": {
      "scopes": {
        "site": {"requests": 812000000, "bytes_sent": 41234567890123, "…": 0},
        "cdx":  {"requests": 1234567, "requests_filtered": 1200000, "…": 0}
      },
      "hours": {"14": {"site": {"requests": 40000000, "bytes_sent": 2000000000}}}
    },
    "2026-12-04": {"scopes": {"site": {"requests": 4567}}, "hours": {"00": {"site": {"requests": 4567}}}}
  }
}
```

The file contains no IPs, User-Agents or URLs, only counters. It is a few KB in size and can be kept indefinitely.

### 5.3 Compatibility of partials across versions

- `format_version` covers the JSON structure. A reader accepts any version up to its own and refuses newer ones with a
  clear error. New optional keys don't bump it, and readers ignore keys they don't know.
- `measured` lists the metrics the input was processed for. It depends on the tool's rules and on what the format
  provides: no `%D` means no `duration_*`. **A metric missing from `measured` means *not measured*, never zero.**
- A metric keeps its meaning for good. If a definition must change, the new one gets a new name (`pages` → `pages_v2`)
  and the old one stays readable.
- `reduce` sums each metric over the partials that measured it and reports coverage per period, scope and metric:
  `value, days_measured, days_in_period`. In the CSV and the sheet, a period with partial coverage gets a visible
  marker (an empty value plus a note), unless `--allow-incomplete` is given.
- Backfilling a new metric is a choice, not automatic: `pending --outdated` lists the inputs whose partials predate it,
  and running `map` on them rewrites those partials.

### 5.4 Performance: parallelism inside a file

A 19 GB day doesn't suit "one process per file", because the largest file would take one core for hours. `map`
therefore parallelises inside each file:

```
reader: tar/gzip decompress ─▶ ~32 MiB blocks cut at newlines (tagged with member/parser) ─▶ worker pool (N)
worker: parse + classify each line ─▶ counters ─▶ reader adds them up ─▶ partial
```

- Gzip decompression is single-threaded per stream and becomes the limit. The image ships `python-isal` (ISA-L,
  2–3× faster than zlib) with a stdlib fallback. `map -` also accepts already-decompressed input
  (`pigz -dc` / `igzip -dc`).
- The Apache parser uses `bytes` splitting at fixed field positions instead of a general regex, and decodes only the
  fields it needs. The Caddy parser uses `orjson` when it's installed.
- Phase 1 measures the real numbers. Rough target: the 19 GB day in under 15 minutes on 12 cores.

#### 5.4.1 CPU usage

- **By default the tool uses every core available to it.** That is the lower of:
  - the CPU affinity mask (`os.sched_getaffinity`), which honours `docker run --cpuset-cpus` and `taskset`;
  - the cgroup CPU quota (`cpu.max` on cgroup v2, `cpu.cfs_quota_us/cfs_period_us` on v1), rounded up, which
    honours `docker run --cpus`.
- **`--workers N`** overrides the default. It is the total number of parser processes for the whole command; the
  reader processes come on top.
- `run --parallel-files M` (default 1) splits the workers between M files mapped at the same time. That helps when
  decompression, not parsing, is the bottleneck.
- So the CPU limit can be set either in Docker (`--cpus 8`, `--cpuset-cpus 0-7`) or on the command line
  (`--workers 8`). The tool logs the number it chose and why.

### 5.5 Output: CSV and the new spreadsheet

- `reduce` writes CSV with one row per log, day and scope and a column per metric (`--format wide`, the default),
  or one row per metric (`--format long`: `log, period, scope, metric, value, days_measured, days_in_period`).
  Every metric is written unless `--metrics` selects some.
- `publish` writes to a **new** spreadsheet that the team creates and shares with the service account. The tool
  creates missing tabs and header rows; it never creates or shares spreadsheets. The layout is the tool's:
  - one tab per log for site-wide numbers (`arquivo.pt`, `memorial`, `sobre`);
  - one tab per service: TextSearch, ImageSearch, CDX, Memento, SavePageNow, SavePageNow record, CompletePage,
    CompletePage record, Arquivo404, …;
  - one row per day: `Date, Requests, Filtered requests, Bytes sent, …, Coverage`.
- Rows are upserted by `Date`, so re-running a day overwrites only that row. Only counter columns are written; any
  ratios are sheet formulas.
- A spreadsheet holds at most 10 million cells; every metric for every scope of `arquivo.pt` is about 470 a day
  (1.7 million for 10 years). Two spreadsheets keep each one quick to use: a history with a few metrics
  (`--metrics requests,requests_filtered,bytes_sent,pages`) since the start, and a detail one with every metric for
  the recent days.
- The distinct-IP column is not carried over. Previous months are filled by running the tool manually over the
  archive.

## 6. Design decisions

### 6.1 Day boundaries
Lines are bucketed by their own timestamp converted to `Europe/Lisbon` (configurable), not by file name. A file can add
to two days, and the sums still come out right. In summer (UTC+1) the first local hour of day *D* is in file *D-1*, and
a request is written when it ends, so a file can also hold a few lines from the previous UTC day. `reduce` therefore
treats day *D* as complete only when every UTC file overlapping it, plus the next one, is mapped: *D* and *D+1* in
winter, *D-1*, *D* and *D+1* in summer. The files are computed from the time zone, so DST days and other zones work.

### 6.2 Filtering
`requests_filtered` excludes:
- internal networks: private, loopback, ULA and link-local ranges, plus the FCCN networks from AWStats `SkipHosts`;
- monitoring hosts: icinga, loki.cert, sirens, and the HostTracker UA;
- blocked requests.

Each list has a name in the config file and its own counter, so excluded traffic stays visible. Robots are not
excluded, because they can't be identified reliably from the logs (§4.1).

### 6.3 Configuration
One TOML per log (`arquivo.pt.toml`, `memorial.arquivo.pt.toml`, `sobre.arquivo.pt.toml`). Each holds the log format,
time zone, filter lists, static-asset extensions, robot list and services. The configs ship inside the image
(`/etc/arquivo-log-metrics/`) and a mounted file can replace them. The config hash is recorded in every partial.

### 6.4 Dependencies
- Core: Python standard library, plus optional `isal` and `orjson` for speed (both in the image).
- `publish`: `gspread` + `google-auth`. The service-account JSON is passed as `--credentials PATH`; the tool reads it
  only to authenticate, never logs, copies or stores it.

## 7. Packaging and operations

### 7.1 Docker image

- `python:3.13-slim` base, multi-stage build, non-root user, `ENTRYPOINT ["arquivo-log-metrics"]`.
- Tags: semantic version + `latest`, built and pushed by GitHub Actions on release to
  `docker.io/arquivo/arquivo-log-metrics`.
- The image reads mounted directories only. It needs no network access, except `publish`, which calls the Google
  Sheets API.

```bash
docker run --rm --cpus 12 --user "$(id -u wayback):$(id -g wayback)" \
  -v /data/logs/arquivo.pt_apache:/logs:ro \
  -v /data/log-metrics/arquivo.pt_apache:/partials \
  -v /etc/arquivo-log-metrics/service-account.json:/secrets/service-account.json:ro \
  docker.io/arquivo/arquivo-log-metrics:1.0.0 \
  run --config /etc/arquivo-log-metrics/arquivo.pt.toml --logs /logs --partials /partials \
      --since 2026-12-01 \
      --publish --credentials /secrets/service-account.json --spreadsheet <id>
```

The steps can also be piped across containers (`docker run -i … reduce … | docker run -i … publish …`).

### 7.2 Ansible (in `arquivo-operation`, separate PR)

- Role `log_metrics_docker_run`, with variables for the image tag, logs, configs, CPU limit (`--cpus`), spreadsheet
  id and the credentials file path (deployed from the vault).
- Runs on the `statistics` group after the daily log copy (`update_awstats.yml` copy/compress step), or as its own
  playbook scheduled by Jenkins.
- The default run covers the last N days (like `update_awstats.yml`). `pending` makes re-runs cheap. Manual backfills
  use `--since/--until` with the same playbook.

## 8. Repository layout

```
arquivo-log-metrics/
├── pyproject.toml                    # console script `arquivo-log-metrics`, ruff, pytest
├── Dockerfile
├── README.md                         # usage, metric definitions, compatibility rules
├── LICENSE                           # AGPL-3.0
├── .github/workflows/                # ci.yml, commitlint.yml, release.yml (semantic-release + Docker Hub)
├── config/arquivo.pt.toml, memorial.arquivo.pt.toml, sobre.arquivo.pt.toml
├── src/arquivo_log_metrics/
│   ├── cli.py                        # check | pending | map | reduce | publish | run
│   ├── discover.py                   # dates from file names, pending/outdated logic
│   ├── reader.py                     # tar.gz members, .gz, plain, stdin; block splitting; format detection
│   ├── record.py                     # normalised record
│   ├── parsers/apache.py             # combined, combinedreqtime, vhost
│   ├── parsers/caddy.py              # JSON access log
│   ├── rules.py                      # filters, declared robots, pages, services → counter keys
│   ├── mapper.py                     # worker pool, counter merge
│   ├── partial.py                    # JSON schema, versions, atomic write, read with compatibility
│   ├── reduce.py                     # sums + coverage
│   ├── outputs/csv.py, outputs/gsheets.py
│   └── data/robots.txt
└── tests/                            # synthetic + anonymised fixtures only
```

## 9. Delivery phases

| # | Phase | Done when |
|---|---|---|
| 0 | Bootstrap: `git init`, public repo, AGPL-3.0, `pyproject`, Dockerfile, CI (lint, tests, image build), commitlint, semantic-release | CI green on the skeleton; image builds |
| 1 | Reader, record, Apache parsers, block-parallel `map` with site counters, CPU detection; benchmark on 2026-12-03 on p102 (via `docker run`) | < 0.01 % rejected lines; throughput and wall time recorded; decompressor chosen; `pages` kept or dropped (§4.1.1) |
| 2 | JSON partial + compatibility rules, `check`, `pending`, service rules for `arquivo.pt` | a full month mapped; second `pending` lists nothing; a re-copied file is picked up; an older partial without a metric reduces as "not measured" |
| 3 | `reduce` with coverage | CSV for a past month |
| 4 | Comparison with history: one past year against the old sheet (LogAnalyzer) and AWStats hits/pages/bandwidth | differences explained in the README (the §4.4 fixes and definition changes) |
| 5 | `memorial` and `sobre` configs | monthly CSVs for both |
| 6 | `publish` to the new spreadsheet; first release to Docker Hub | `--dry-run` diff correct; a real run upserts only the target rows |
| 7 | Ansible role + schedule; run book in `arquivo-internal` | runs daily unattended, failures alert; manual backfill of previous months done |
| 8 | Caddy parser | Caddy fixtures pass; a mixed Apache/Caddy day produces correct counters |
| 9 | Retire AWStats and LogAnalyzer, stop the per-day merge | per-server and merged input give identical partials for the same days |

## 10. Validation

- Unit tests per parser and rule with synthetic lines: malformed lines, IPv6, missing `%D`, `-` bytes, quotes and
  spaces inside the User-Agent, every block reason, Caddy lines with missing headers.
- Invariant tests:
  - the same synthetic day, merged or split across fake servers, gives identical counters;
  - splitting it into blocks of any size gives identical counters;
  - summing two partials equals mapping the concatenation of their inputs.
- Compatibility tests: partials from every released `format_version` are kept as fixtures and must still reduce.
- The comparison reports from phase 4 stay out of the repository.

## 11. Risks

| Risk | Mitigation |
|---|---|
| Gzip decompression caps per-file throughput | ISA-L; several files in parallel; measured in phase 1 |
| New definitions break the historical series | phase 4 documents each difference; the new spreadsheet starts a clean series, backfilled with the same tool |
| Large backfills (a year ≈ 1–2 TB compressed) | incremental `pending`; partials are tiny, so a backfill runs once |
| Caddy logs change the meaning of a field (client IP, bytes, duration) | separate parser mapping onto the same record; comparison repeated during the migration |

## 12. Confirmed on real logs

Checked on single days of `arquivo.pt` (2013, 2016, 2021, 2026), `memorial.arquivo.pt` and `sobre.arquivo.pt`:

1. `%t` is logged in UTC (`+0000`), and files rotate at UTC midnight; a file also holds requests that started on
   the previous day and ended after midnight.
2. `arquivo.pt` formats by era: `apache:combined` (no `%D`) in 2013–2016, `apache:reqtime` (`%D`, no block field)
   in 2021, `apache:combinedreqtime` in 2026. `memorial` logs `apache:vhost`; `sobre` moved from `apache:reqtime`
   to `apache:vhost`.
3. The service paths of §4.2 match current traffic. Replay also uses shorter timestamps (`/wayback/2024/<url>`).
   The older architecture used other paths (`/search.jsp`, `/nutchwax`); per-service history before the current
   APIs needs dated paths for them.
4. In 2026, framed replay loads its content with `mp_` (one bare framed request for several `mp_` ones), and
   `noFrame` replay is most of the traffic. Whether unmodified `noFrame` URLs are page views is part of the
   comparison with AWStats (phase 4).
5. `memorial` and `sobre` answer 200 to any path, so their `pages` only count extension-less and HTML paths
   (`pages.extensions`).
6. The `pages` heuristic costs about 8 % of the parsing CPU, above the 5 % budget of §4.1.1. It doesn't change
   the wall time of `map`, which the reader limits, but it is over that budget.
