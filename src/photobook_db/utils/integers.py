# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""SQLite's integers have 64 bits: a query with a larger one fails with an OverflowError."""

from typing import Annotated

from pydantic import AfterValidator, Field
from pydantic_core import PydanticCustomError


def fits_the_database(number: int) -> bool:
    return -(2**63) <= number < 2**63


def _checked(number: int) -> int:
    if not fits_the_database(number):
        raise PydanticCustomError("int64", "A whole number of at most 64 bits")

    return number


# For every number a request brings, e.g. an id: 422 for one the database cannot hold. The documentation says int64, not
# the limits, which FastAPI would round there.
Int64 = Annotated[int, AfterValidator(_checked), Field(json_schema_extra={"format": "int64"})]
