# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Iterator
from pathlib import Path

import pytest

from photobook_db.db import Database

from .library_services import LibraryServices


@pytest.fixture
def library(request: pytest.FixtureRequest, database: Database, tmp_path: Path) -> LibraryServices:
    """The test file's own `Library`: each file has the services and helpers that its tests need."""
    return request.module.Library(database, tmp_path)


@pytest.fixture
def running_jobs(library: LibraryServices) -> Iterator[None]:
    library.jobs.start()
    yield
    library.jobs.stop()
