# arquivo-log-metrics

Monthly metrics from the Arquivo.pt web server access logs: requests, bytes sent, page views and per-service
requests, as counters that add up across files, days, servers and months.

It reads the daily log archives (`logfile.YYYY-MM-DD.tar.gz`), writes one small JSON *partial* per input,
sums partials per period into CSV and can publish monthly rows to a Google Sheets spreadsheet. Each step is a
sub-command that works on its own in a Unix pipe.

```
logs dir ─▶ pending ─▶ map (one partial per input) ─▶ partials dir ─▶ reduce ─▶ CSV ─▶ publish ─▶ sheet
```

## Usage

```bash
P=/data/log-metrics/partials/arquivo.pt_apache

arquivo-log-metrics check   /data/logs/arquivo.pt_apache --year 2026          # missing days; exit 1 if any
arquivo-log-metrics pending /data/logs/arquivo.pt_apache --partials $P \
  | xargs -r -n 1 arquivo-log-metrics map --config arquivo.pt.toml --partials $P
arquivo-log-metrics reduce  $P --from 2026-01 --to 2026-12 > 2026.csv           # a row per day and scope
arquivo-log-metrics publish --credentials sa.json --spreadsheet <id> --config arquivo.pt.toml < 2026.csv

# All of the above for the scheduled run: check, pending, map, reduce, publish.
arquivo-log-metrics run --config arquivo.pt.toml --logs /data/logs/arquivo.pt_apache --partials $P \
  --days 7 --publish --credentials sa.json --spreadsheet <id>
```

| Command | Does | Notes |
|---|---|---|
| `check` | lists days without a log file, and empty files | exit 1 if any |
| `pending` | lists inputs whose partial is missing, unreadable, or for a different size/mtime of the input | `--outdated` also lists partials from older rules, formats or `--config`; `--force` lists everything |
| `map` | counts one or more inputs into partials | `-` reads stdin (with `--source` for the original file); `--stdout` prints the partial |
| `reduce` | sums partials per `day` (default), `hour`, `month` or `year` into CSV | `--format wide` (default) or `long`; `--log`, `--scope`, `--metrics` filter; `--allow-incomplete` |
| `publish` | upserts CSV rows from stdin (either shape) into the spreadsheet | `--dry-run` prints the changes |
| `run` | `check` + `pending` + `map` + `reduce` (+ `publish`) for `--since`..`--until` (default: the last `--days 7` days up to yesterday) | exit 1 if a day is missing or an input fails, after doing the rest |

`-v` logs progress to stderr. Exit codes: 0 success, 1 problems found (missing days, failed inputs), 2 usage or
configuration error.

### Inputs

A tar archive with one merged member or one member per server, gzip, plain text or stdin. The format is
recognised by the content, not the file name, and decompression streams: nothing is written to disk.

Log formats, set per log in the config file (`format`), or detected per tar member with `auto`:

| Format | Apache `LogFormat` |
|---|---|
| `apache:combinedreqtime` | `%h %l %u %t "%r" %>s %b "%{Referer}i" "%{User-Agent}i" %D %{ARQUIVO_BLOCK}e` |
| `apache:vhost` | `%h %l %u %t %v "%r" %>s %b "%{Referer}i" "%{User-Agent}i" %D` |
| `apache:reqtime` | `combined` + `%D` |
| `apache:combined` | `%h %l %u %t "%r" %>s %b "%{Referer}i" "%{User-Agent}i"` |
| `caddy:json` | Caddy v2 `http.log.access`, `format json` |

Lines that don't parse are counted by reason in the partial's `quality` block. A request whose request line
is `-` or malformed (e.g. a 408 on an idle connection) is still a request: it is counted, with no method and
no path.

### CPU

`map` reads and decompresses the input in one process and parses it in worker processes, so one large file
uses every core. By default it uses the CPUs available to it: the lower of the CPU affinity mask
(`docker run --cpuset-cpus`, `taskset`) and the cgroup CPU quota (`docker run --cpus`). `--workers N` sets the
number of worker processes. `run --parallel-files M` maps M files at a time and splits the workers between
them. Gzip is decompressed with ISA-L (`isal`) when it is installed, in its own thread.

## Metrics

Every metric is a counter. Ratios are computed when reporting, from two counters: for example, the mean
response time is `duration_us_sum / duration_count`.

Counters are kept per local day (time zone from the config, `Europe/Lisbon` by default) and per scope: `site`
for every request of the log, and one scope per service.

| Metric | Definition |
|---|---|
| `requests` | every request |
| `requests_filtered` | `requests` minus internal networks, monitoring and blocked requests |
| `bytes_sent` | response bytes (`%b`), all requests |
| `pages` | best-effort page views (below) |
| `requests_internal`, `requests_monitoring` | requests from the `filters.internal` / `filters.monitoring` lists |
| `requests_blocked_ip`, `_useragent`, `_signature`, `_other` | by `ARQUIVO_BLOCK` value |
| `requests_declared_robot` | the User-Agent declares a robot or HTTP library ([list](src/arquivo_log_metrics/data/robots.txt)). Much automated traffic doesn't declare itself, so this is **not** a measure of robot traffic |
| `requests_ipv6` | the client address is IPv6 |
| `method_get`, `_head`, `_post`, `_other` | by HTTP method |
| `status_1xx` … `status_5xx`, `status_other` | by status class |
| `status_403`, `_404`, `_429`, `_503` | single statuses worth watching |
| `duration_us_sum`, `duration_count` | sum of `%D` and the number of requests that have one |
| `duration_lt_10ms`, `_10_100ms`, `_100ms_1s`, `_1_10s`, `_10_60s`, `_ge_60s` | requests per response-time range |

Per local hour: `requests`, `bytes_sent`, `status_5xx` and `duration_ge_10s` (`reduce --by hour`). On the day
clocks go back, the repeated hour holds both.

**Pages** are GET requests with status 2xx or 304, from filtered traffic, whose path is not a static asset
(`pages.static_extensions`) nor an excluded prefix. For replay, the pywb modifier after the timestamp
decides: only the modifiers in `page_modifiers` count. The framed URL `/wayback/<ts>/<url>` loads its content
from `/wayback/<ts>mp_/<url>`, and navigation inside the frame only loads `mp_` URLs, so counting `mp_` counts
each view once.

**Services** are matched on the parsed method and path (no query string), on a segment boundary:
`/textsearch` matches `/textsearch` and `/textsearch/…` but not `/textsearchX`. A request counts in the first
matching service. Paths can be limited to a date range (`since`, `until`), e.g. `/arquivo404.js` before
2022-10-17.

### Days and completeness

Each line is counted on its own local day, not the day in its file name. Logs rotate at UTC midnight, so a
local day can span two files: in summer (UTC+1) the first local hour of day *D* is in file *D-1*. A request
is written when it ends, so a file can also hold a few lines from the day before.

A local day is **complete** when every UTC file overlapping it, plus the next one, has a partial. In winter
day *D* needs files *D* and *D+1*; in summer *D-1*, *D* and *D+1*. `reduce` reports for each value how many
days of its period were complete (`days_measured`, `days_in_period`).

## Output

`reduce` writes CSV with one row per log, day and scope (`--by` changes the period), in one of two shapes:

```
# --format wide (default): a column per metric
log,period,scope,days_complete,days_in_period,requests,requests_filtered,bytes_sent,…
arquivo.pt,2026-12-01,site,1,1,73590232,72095114,1507437186968,…

# --format long: a row per metric
log,period,scope,metric,value,days_measured,days_in_period
arquivo.pt,2026-12-01,site,requests,73590232,1,1
```

Every metric is written by default; `--metrics requests,requests_filtered,bytes_sent,pages` keeps only those
(the option can be repeated), and `--scope` keeps only some scopes. An empty value means *not measured* or
*incomplete*, never zero. With `--allow-incomplete`, incomplete periods get the sum of what was measured.

`publish` writes to a spreadsheet the team creates and shares with the service account. It adds missing tabs,
header columns and rows, and never creates or shares spreadsheets:

- one tab per log for its site-wide numbers, one tab per service (named by the service `title` in the configs
  passed with `--config`);
- one row per day, upserted by its `Date` (`Month` or `Year` with `--by month` or `--by year`); one column
  per metric, then `Coverage`, which says when a day is incomplete.

Only those cells are written: formulas in other columns stay. New days are added at the end of the tab.
A spreadsheet holds at most 10 million cells, and `publish` refuses to go over it. Every metric for every
scope of `arquivo.pt` takes about 470 cells a day, about 1.7 million for 10 years; a few metrics keep a long
history small and quick to open. For example, two scheduled runs with two spreadsheets:

```bash
# History: a few metrics, every day since the start.
arquivo-log-metrics run … --metrics requests,requests_filtered,bytes_sent,pages --publish --spreadsheet <history>
# Detail: every metric for the recent days.
arquivo-log-metrics run … --days 30 --publish --spreadsheet <detail>
```

The service-account key file is only passed to google-auth; it is never logged, copied or stored.

## Partials

One JSON file per input, `<partials>/<YYYY>/<input name>.json`, with counters only: no addresses, User-Agents
or URLs. A few tens of KB; keep them indefinitely. A partial is written to a temporary file and renamed, so a
failed `map` leaves no partial and the next `pending` lists the input again.

Compatibility rules:

- `format_version` covers the JSON structure. A reader accepts any version up to its own and refuses newer
  ones. New optional keys don't change it; readers ignore keys they don't know.
- `scopes`, `measured` and `measured_hourly` list what the input was processed for. They depend on the rules
  and on what the log format provides (no `%D`, no `duration_*`). **A metric missing from them is not
  measured, never zero.** Zero counters are left out of `days`.
- A metric keeps its meaning for good. If a definition changes, the new one gets a new name (`pages_v2`).
- Backfilling a new metric is a choice: `pending --outdated --config …` lists the inputs mapped with older
  rules or another config, and mapping them again rewrites their partials. `RULES_VERSION` in
  [`rules.py`](src/arquivo_log_metrics/rules.py) changes whenever a rule changes meaning.

## Configuration

One TOML file per log; [`config/`](config) has those for `arquivo.pt`, `memorial.arquivo.pt` and
`sobre.arquivo.pt`, and the image ships them in `/etc/arquivo-log-metrics/`. Each sets the log name, format,
time zone, filter lists (`filters.internal`, `filters.monitoring`), robot patterns, page rules and services.
See [`config/arquivo.pt.toml`](config/arquivo.pt.toml) for every option. The config's SHA-256 is recorded in
every partial.

## Docker

```bash
docker run --rm --cpus 12 --user "$(id -u wayback):$(id -g wayback)" \
  -v /data/logs/arquivo.pt_apache:/logs:ro \
  -v /data/log-metrics/arquivo.pt_apache:/partials \
  -v /etc/arquivo-log-metrics/service-account.json:/secrets/service-account.json:ro \
  docker.io/arquivo/arquivo-log-metrics:1 \
  run --config /etc/arquivo-log-metrics/arquivo.pt.toml --logs /logs --partials /partials \
      --publish --credentials /secrets/service-account.json --spreadsheet <id>
```

The image only reads mounted directories; only `publish` uses the network (the Google Sheets API). Steps can
be piped across containers: `docker run -i … reduce … | docker run -i … publish …`.

## Development

```bash
python -m venv .venv
.venv/bin/pip install -e '.[fast,gsheets,dev]'
.venv/bin/pytest
.venv/bin/ruff check src tests && .venv/bin/ruff format --check src tests
```

Tests use synthetic lines only ([`tests/synth.py`](tests/synth.py)): documentation address ranges and
example hosts. Real log lines never go into the repository. `tests/fixtures/partials/` keeps a partial of every
released `format_version`; they must still reduce.

Commits follow [Conventional Commits](https://www.conventionalcommits.org/); releases, the changelog and the
Docker image (`docker.io/arquivo/arquivo-log-metrics`) are made by semantic-release from `main`.

## Licence

[AGPL-3.0](LICENSE).
