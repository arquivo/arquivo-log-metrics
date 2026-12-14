from pathlib import Path

import pytest

from arquivo_log_metrics.config import load_config

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


@pytest.fixture
def config():
    return load_config(CONFIG_DIR / "arquivo.pt.toml")


@pytest.fixture
def config_path():
    return CONFIG_DIR / "arquivo.pt.toml"
