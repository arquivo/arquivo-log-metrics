"""Metric names, what each needs to be measured, and their labels in the spreadsheet.

A metric keeps its meaning for good. If a definition has to change, the new one gets a new name
(``pages`` → ``pages_v2``) and the old name stays readable in older partials.
"""

from .record import FIELD_BLOCK, FIELD_DURATION

# Per day and scope, in output order: (name, required record field or None, spreadsheet label).
SCOPE_METRICS: tuple[tuple[str, str | None, str], ...] = (
    ("requests", None, "Requests"),
    ("requests_filtered", None, "Filtered requests"),
    ("bytes_sent", None, "Bytes sent"),
    ("pages", None, "Pages"),
    ("requests_internal", None, "Internal requests"),
    ("requests_monitoring", None, "Monitoring requests"),
    ("requests_blocked_ip", FIELD_BLOCK, "Blocked (IP)"),
    ("requests_blocked_useragent", FIELD_BLOCK, "Blocked (User-Agent)"),
    ("requests_blocked_signature", FIELD_BLOCK, "Blocked (signature)"),
    ("requests_blocked_other", FIELD_BLOCK, "Blocked (other)"),
    ("requests_declared_robot", None, "Declared robots"),
    ("requests_ipv6", None, "IPv6 requests"),
    ("method_get", None, "GET"),
    ("method_head", None, "HEAD"),
    ("method_post", None, "POST"),
    ("method_other", None, "Other methods"),
    ("status_1xx", None, "Status 1xx"),
    ("status_2xx", None, "Status 2xx"),
    ("status_3xx", None, "Status 3xx"),
    ("status_4xx", None, "Status 4xx"),
    ("status_5xx", None, "Status 5xx"),
    ("status_other", None, "Other status"),
    ("status_403", None, "Status 403"),
    ("status_404", None, "Status 404"),
    ("status_429", None, "Status 429"),
    ("status_503", None, "Status 503"),
    ("duration_us_sum", FIELD_DURATION, "Duration sum (µs)"),
    ("duration_count", FIELD_DURATION, "Requests with duration"),
    ("duration_lt_10ms", FIELD_DURATION, "< 10 ms"),
    ("duration_10_100ms", FIELD_DURATION, "10-100 ms"),
    ("duration_100ms_1s", FIELD_DURATION, "100 ms-1 s"),
    ("duration_1_10s", FIELD_DURATION, "1-10 s"),
    ("duration_10_60s", FIELD_DURATION, "10-60 s"),
    ("duration_ge_60s", FIELD_DURATION, "≥ 60 s"),
)

# Per day, local hour and scope.
HOURLY_METRICS: tuple[tuple[str, str | None, str], ...] = (
    ("requests", None, "Requests"),
    ("bytes_sent", None, "Bytes sent"),
    ("status_5xx", None, "Status 5xx"),
    ("duration_ge_10s", FIELD_DURATION, "≥ 10 s"),
)

PAGES = "pages"
SCOPE_ORDER = {name: i for i, (name, _, _) in enumerate(SCOPE_METRICS)}
HOURLY_ORDER = {name: i for i, (name, _, _) in enumerate(HOURLY_METRICS)}
LABELS = {name: label for name, _, label in SCOPE_METRICS + HOURLY_METRICS}

# Response-time ranges, upper bounds in µs (the last range is open).
DURATION_BOUNDS = (10_000, 100_000, 1_000_000, 10_000_000, 60_000_000)
DURATION_NAMES = (
    "duration_lt_10ms",
    "duration_10_100ms",
    "duration_100ms_1s",
    "duration_1_10s",
    "duration_10_60s",
    "duration_ge_60s",
)
DURATION_GE_10S_FROM = 4  # index of the first range at or above 10 s

METHOD_NAMES = ("method_get", "method_head", "method_post", "method_other")
WATCHED_STATUSES = (403, 404, 429, 503)


def measured(fields: frozenset[str], pages: bool) -> tuple[list[str], list[str]]:
    """Scope and hourly metrics measured for an input whose formats provide `fields`."""

    def ok(name: str, field: str | None) -> bool:
        return (field is None or field in fields) and (pages or name != PAGES)

    return (
        [n for n, f, _ in SCOPE_METRICS if ok(n, f)],
        [n for n, f, _ in HOURLY_METRICS if ok(n, f)],
    )


def sort_metrics(names, order: dict[str, int]) -> list[str]:
    """Known metrics in definition order, then any others (from newer versions) by name."""
    return sorted(names, key=lambda n: (order.get(n, len(order)), n))
