"""Fixtures shared by unit, integration, and e2e tests.

``sink`` and ``log_manager`` are always available. ``throwaway_stores`` starts
Docker only when a test requests it, so ``pytest tests/unit`` stays container-free.
"""

from __future__ import annotations

from collections.abc import Iterator
from io import BytesIO
from typing import TYPE_CHECKING

import pytest

from app.config import APP_NAME, Environment, LoggerConfig
from app.logger import LogManager, ProcessIdentity

if TYPE_CHECKING:
    from tests.throwaway_stores import ThrowawayStores


@pytest.fixture
def sink() -> BytesIO:
    """Provide an in-memory binary stream standing in for stdout.

    Returns:
        An empty buffer that a :class:`LogManager` can write records to.
    """
    return BytesIO()


@pytest.fixture
def process_identity() -> ProcessIdentity:
    """Provide a stable identity that does not depend on this machine.

    Returns:
        Identity with a fixed host and version, so records do not follow the
        installed package or the host name.
    """
    return ProcessIdentity(
        env=Environment.DEV,
        app_name=APP_NAME,
        app_version="0.1.0",
        instance="test-host",
    )


@pytest.fixture
def log_manager(sink: BytesIO, process_identity: ProcessIdentity) -> LogManager:
    """Provide a LogManager that writes to ``sink``.

    Args:
        sink: Buffer every record is written to. Tests that inspect logs request
            this fixture; tests that do not can ignore it.
        process_identity: Identity stamped on every record this manager writes.

    Returns:
        A manager whose records tests can ignore or inspect without touching stdout.
    """
    return LogManager(LoggerConfig(), process_identity, stream=sink)


@pytest.fixture(scope="session")
def throwaway_stores() -> Iterator[ThrowawayStores]:
    """Start throwaway Redis, then tear it down.

    Yields:
        Config pointed at the running container, not Compose.
    """
    from tests.throwaway_stores import start_throwaway_stores  # noqa: PLC0415

    with start_throwaway_stores() as stores:
        yield stores
