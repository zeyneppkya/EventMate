"""Entegrasyon testlerinin ortak fixture'ları."""

from pathlib import Path

import pytest

from eventmate.database.seed import seed


@pytest.fixture
def anyio_backend():
    # async testler anyio'nun pytest eklentisiyle asyncio üzerinde çalışır
    return "asyncio"


@pytest.fixture
def db_path(tmp_path) -> Path:
    """Her test için seed edilmiş geçici veritabanı."""
    return seed(tmp_path / "integration.db")
