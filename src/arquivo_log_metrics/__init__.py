"""Metrics from Arquivo.pt web server access logs, as counters that add up across files, days and servers."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("arquivo-log-metrics")
except PackageNotFoundError:  # pragma: no cover - running from a source tree without installing
    __version__ = "0.0.0"
