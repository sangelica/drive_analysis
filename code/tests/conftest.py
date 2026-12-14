"""Shared pytest setup: make code/scripts importable and give tests the project paths.

Tests never import config, because config needs DRIVE_BUCKET from .env and
tests must not depend on private settings.
"""
import sys
from pathlib import Path

import pytest

# This file is code/tests/conftest.py, so the project root is two folders up.
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code" / "scripts"))


@pytest.fixture
def sql_dir():
    """Folder holding the real Athena SQL files."""
    return ROOT / "code" / "athena_sql"


@pytest.fixture
def smart_csv():
    """Path of the real SMART glossary."""
    return ROOT / "docs" / "smart_attributes.csv"
