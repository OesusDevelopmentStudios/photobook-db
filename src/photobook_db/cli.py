# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import argparse
import getpass
import json
import logging
import sys

import uvicorn

from photobook_db.app import create_app
from photobook_db.config import Config, ConfigError, config_from_environment
from photobook_db.db import DATABASE_FILE_NAME, open_database
from photobook_db.services.auth import AuthService, Role
from photobook_db.utils.problems import Problem


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="photobook-db", description="Photo and video library server for Photobook")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="run the server (settings: PHOTOBOOK_* environment variables)")
    commands.add_parser("openapi", help="print the API schema, e.g. to update docs/openapi.json")
    commands.add_parser("reset-admin-password", help="give the admin account a new password; the server may be running")

    command = parser.parse_args(arguments).command
    try:
        config = config_from_environment()
    except ConfigError as error:
        return _fail(str(error))

    if command == "serve":
        return _serve(config)

    if command == "reset-admin-password":
        return _reset_admin_password(config)

    return _print_openapi(config)


def _serve(config: Config) -> int:
    for description, folder in (("data folder", config.data_dir), ("library folder", config.library_dir)):
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            return _fail(f"cannot create the {description} {folder}: {error.strerror}")

    # Our messages appear in the same style as Uvicorn's, e.g. "WARNING:  ..."
    logging.basicConfig(level=logging.INFO, format="%(levelname)-9s %(message)s")
    for warning in config.warnings:
        logging.getLogger("photobook_db").warning(warning)

    # One process: the database and the background jobs assume it.
    uvicorn.run(
        create_app(config),
        host=config.host,
        port=config.port,
        proxy_headers=True,
        forwarded_allow_ips=list(config.trusted_proxies),
    )
    return 0


def _print_openapi(config: Config) -> int:
    print(json.dumps(create_app(config).openapi(), indent=2))
    return 0


def _reset_admin_password(config: Config) -> int:
    """For an admin who forgot it. Whoever can run this can read the database file too, so nothing else is asked."""
    database_path = config.data_dir / DATABASE_FILE_NAME
    if not database_path.is_file():  # opening it would make a new one
        return _fail(f"there is no database in {config.data_dir}")

    database = open_database(database_path)
    try:
        auth = AuthService(database)
        admin = next((user for user in auth.list_users() if user.role == Role.ADMIN), None)
        if admin is None:
            return _fail("there is no admin account yet: create it at /admin/setup")

        print(f"The admin account is {admin.username}.")
        password = getpass.getpass("New password: ")
        if getpass.getpass("New password again: ") != password:
            return _fail("the passwords differ; nothing was changed")

        auth.update_user(admin.id, password=password)
    except Problem as problem:  # only the password can be refused
        return _fail(f"a password has {problem.extra['errors'][0]['message']}; nothing was changed")
    except (EOFError, KeyboardInterrupt):
        return _fail("no password was given; nothing was changed")
    finally:
        database.close()

    print("The password is changed, and the admin is logged out on every device.")
    return 0


def _fail(message: str) -> int:
    print(f"photobook-db: {message}", file=sys.stderr)
    return 1
