# photobook-db

[![CI](https://github.com/OesusDevelopmentStudios/photobook-db/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/OesusDevelopmentStudios/photobook-db/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/tag/OesusDevelopmentStudios/photobook-db?sort=semver&label=release)](https://github.com/OesusDevelopmentStudios/photobook-db/tags)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2FOesusDevelopmentStudios%2Fphotobook-db%2Fmaster%2Fpyproject.toml)](pyproject.toml)
[![Container image](https://img.shields.io/badge/container-ghcr.io-blue?logo=podman)](https://github.com/OesusDevelopmentStudios/photobook-db/pkgs/container/photobook-db)

Photo and video library server for [Photobook](https://github.com/OesusDevelopmentStudios/photobook).

photobook-db stores your photos and videos in a library folder, arranges them by their tags and keeps a database of
tags and metadata. The Photobook desktop app connects to it to search, browse, tag and upload photos and videos. Its
web admin manages the accounts, the tags and the settings and, with the helper the install script adds, the server's
port, folders and updates.

It runs as a Podman container, on the computer where you use the app or on another one such as a NAS or a Raspberry
Pi.

## Install

- On the computer where you use the app: the [install guide](docs/install-guide.md).
- On another computer: [A server on another computer](docs/remote-server.md).
- From an older version: [Updating from 0.3 to 0.4](docs/updating-to-0.4.md).

The app and the server go together by their 0.x line: Photobook 0.4 needs photobook-db 0.4.

## Web admin

Accounts, what each person may see, ratings, recovery and settings: [The web admin](docs/web-admin.md).

## Tags

How namespaces, ratings, albums' tags, owners and implications work, and how the admin manages them: [Tags](docs/tags.md).

## Auto tagging

The auto-tagging edition learns from the tags people give and tags the other photos and videos of a category by
itself, on the server's computer, without any network access. It also finds photos and videos that are nearly the
same. It needs a faster computer than the standard edition,
and is not recommended on a Raspberry Pi: [Auto tagging](docs/auto-tagging.md).

## Development

Needs Python 3.12 or newer. Development instructions and rules are available in [CONTRIBUTING.md](CONTRIBUTING.md).
