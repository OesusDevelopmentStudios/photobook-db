# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The package's names, imported when first used, so that the tagger process loads none of the server's modules."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from photobook_db.services import auto_tagging


def test_editors_see_the_names_it_imports_when_used() -> None:
    tree = ast.parse(Path(auto_tagging.__file__).read_text(encoding="utf-8"))
    [for_editors] = [node for node in tree.body if isinstance(node, ast.If)]  # if TYPE_CHECKING
    imported = {
        (statement.module.rsplit(".", 1)[1], alias.name)
        for statement in for_editors.body
        if isinstance(statement, ast.ImportFrom) and statement.module is not None
        for alias in statement.names
    }

    assert imported == {(module, name) for name, module in auto_tagging._MODULE_OF.items()}


def test_every_name_is_there_and_no_other() -> None:
    for name in auto_tagging.__all__:
        assert getattr(auto_tagging, name) is not None

    with pytest.raises(AttributeError, match="no attribute 'Nothing'"):
        getattr(auto_tagging, "Nothing")


def test_the_tagger_process_loads_none_of_the_servers_modules() -> None:
    code = (
        "import sys; import photobook_db.services.auto_tagging._process\n"
        "print(sorted(name for name in sys.modules if name.split('.')[0] in ('sqlalchemy', 'fastapi')\n"
        "             or name.startswith(('photobook_db.db', 'photobook_db.services.auto_tagging._service'))))"
    )
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True)

    assert result.stdout == "[]\n"
