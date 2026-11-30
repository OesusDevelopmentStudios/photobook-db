# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Plain functions and constants that tests in several folders share."""

import io
import time
from collections.abc import Callable, Iterable

import pytest
from PIL import Image

from photobook_db.services.jobs import JobInfo, JobsService, JobStatus
from photobook_db.utils.problems import Problem

PASSWORD = "correct horse battery"
NAMESPACES = frozenset({"category", "author", "character", "rating", "album", "general"})


def user_tags(tags: Iterable[object]) -> list[str]:
    """The tags as text, without the meta tags: the server adds those to every file it stores."""
    return [str(tag) for tag in tags if not str(tag).startswith("meta:")]


def raised_problem(action: Callable[[], object]) -> Problem:
    with pytest.raises(Problem) as raised:
        action()
    return raised.value


def jpeg_bytes(colour: str = "teal", size: tuple[int, int] = (40, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="JPEG")
    return buffer.getvalue()


def wait_for_job(jobs: JobsService, job_id: int) -> JobInfo:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = jobs.get_job(job_id)
        if job.status in (JobStatus.DONE, JobStatus.FAILED):
            return job

        time.sleep(0.01)

    raise AssertionError(f"Job {job_id} did not finish in time")
