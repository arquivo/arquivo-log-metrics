from pathlib import Path

import pytest

import synth
from arquivo_log_metrics.config import load_config

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


@pytest.fixture
def config():
    return load_config(CONFIG_DIR / "arquivo.pt.toml")


@pytest.fixture
def config_path():
    return CONFIG_DIR / "arquivo.pt.toml"


@pytest.fixture
def logs(tmp_path):
    """A logs directory with four consecutive synthetic days of arquivo.pt, one tar member each."""
    d = tmp_path / "logs"
    d.mkdir()
    for i, day in enumerate(("2026-11-29", "2026-11-30", "2026-12-01", "2026-12-02")):
        synth.write_tar_gz(
            d / f"logfile.{day}.tar.gz",
            {f"logfile.{day}": synth.day_lines("apache:combinedreqtime", day, 200, seed=i)},
        )
    return d
