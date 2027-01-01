# Contributing to photobook-db

Readability comes first. The code should be easy to understand and maintain for someone who has
never seen it before.

## Building and running the server

Servers are deployed only as a container (see the README). For development and tests, set up a virtual
environment (Python 3.12 or newer) in the repository and install the project with its development tools:

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev,autotag]'
```

FFmpeg (`ffmpeg` and `ffprobe` on `PATH`) is optional: with it the server takes videos, and the video tests run;
without it they are skipped. The tests make their videos with codecs every FFmpeg has. Phone videos need H.264
and HEVC decoders, which Debian and Ubuntu's `ffmpeg` has. Fedora's `ffmpeg-free` decodes H.264 only through
OpenH264 and has no HEVC decoder; RPM Fusion's `ffmpeg` has both (`sudo dnf swap ffmpeg-free ffmpeg
--allowerasing`). To check, both lines must be listed: `ffmpeg -hide_banner -decoders | grep -E ' (h264|hevc) '`.

Run the server (in the virtual environment):

```sh
photobook-db serve
curl http://127.0.0.1:8737/api/v1/server/info
```

### The container images

There are two editions, both built from `Containerfile`. The standard one is the default; the auto-tagging one also has
the picture models and what runs them, and downloads about 400 MB while it is built:

```sh
podman build -t photobook-db .
podman build -t photobook-db:autotag --target autotag .
```

`tools/prepare_models.py` makes the models, from downloads at a fixed revision with a fixed checksum.

`tools/check_autotag_image.sh photobook-db:autotag` runs the auto-tagging tests inside the image, where the real models
are, and then prints how fast the server's own hardware check found them. CI runs it on amd64 and arm64.

### Running your changes in the auto-tagging edition

onnxruntime, which runs the picture models, is not yet available for the newest Python, so the virtual environment may
have the tagger's settings but not the tagger. The auto-tagging image has both: build it once, then run it with your
working tree's code mounted over the installed package. Rebuild it only when the dependencies change.

```sh
podman build -t photobook-db:autotag --target autotag .
podman run --rm -it -p 127.0.0.1:8737:8737 --userns=keep-id --security-opt label=disable \
    -v "$PWD/src/photobook_db:/usr/local/lib/python3.14/site-packages/photobook_db:ro" \
    -v /path/to/data:/data -v /path/to/library:/library \
    photobook-db:autotag
```

`--userns=keep-id` runs the server as you, so it can write to your folders; `--security-opt label=disable` lets it read
them on SELinux without relabelling your files. The server reads the pictures once with each model it needs and keeps
what it read in `autotag.sqlite3` in the data folder: keep that file to skip the reading next time.

With a Python for which onnxruntime exists, the virtual environment runs the tagger too: make the models with
`tools/prepare_models.py <folder>` (it needs `onnx` as well) and start the server with
`PHOTOBOOK_AUTO_TAGGING_MODELS=<folder>`.

## Available settings

These environment variables are read when the server starts.

| Environment variable | Default | Meaning |
|---|---|---|
| `PHOTOBOOK_HOST` | `127.0.0.1` | Address to listen on. `0.0.0.0` makes the server reachable from other computers |
| `PHOTOBOOK_PORT` | `8737` | Port to listen on |
| `PHOTOBOOK_DATA_DIR` | `~/.local/share/photobook-db` | Folder for the database. Created if missing |
| `PHOTOBOOK_LIBRARY_DIR` | `~/Pictures/photobook-library` | Folder for the photos and videos, arranged by their tags. Created if missing |
| `PHOTOBOOK_TRUSTED_PROXIES` | `127.0.0.1` | Addresses (or networks, comma-separated, or `*`) of a reverse proxy whose `X-Forwarded-*` headers are believed. See [deploy/Caddyfile.example](deploy/Caddyfile.example) |
| `PHOTOBOOK_HOST_MACHINE_ID_FILE` | `/etc/machine-id` | The machine ID of the computer the server runs on. A desktop app that proves it runs there gets the library folder's path, to open a photo's or video's folder in the file manager. The container image reads `/run/host/machine-id`: mount the host's `/etc/machine-id` there, read-only, as [deploy/photobook-db.container](deploy/photobook-db.container) does |
| `PHOTOBOOK_HOST_LIBRARY_DIR` | `PHOTOBOOK_LIBRARY_DIR` | The library folder as programs on that computer see it; in a container, the host folder mounted at `/library` |
| `PHOTOBOOK_HOST_DATA_DIR` | `PHOTOBOOK_DATA_DIR` | The same for the folder mounted at `/data`. Only shown in the web admin, and only needed without the host helper |
| `PHOTOBOOK_MANAGE_DIR` | not set | The folder shared with the host helper that `deploy/install.sh` adds, for the web admin's Server Management; the container image sets `/manage`. Not set: Server Management is unavailable |
| `PHOTOBOOK_AUTO_TAGGING_MODELS` | not set | The folder with the picture models; the auto-tagging image sets `/opt/photobook-models`. Not set: the standard edition, without auto tagging |
| `PHOTOBOOK_AUTO_TAGGING_FORCE` | not set | `1`: auto tagging may be turned on also with less than 2 GB of memory, where it is otherwise not possible; `install.sh --force-auto-tagging` sets it |

## API documentation

The interactive API documentation is at <http://127.0.0.1:PHOTOBOOK_PORT/api/docs>.

## Workflow

- **Small commits.** Each commit does one thing, passes the tests and can be reviewed on its own.
- **Tests come with the code.** New logic comes with a test in `tests/`.
- Before committing:
  ```sh
  pytest                          # runs in parallel; pytest -n0 path/to/test.py::name runs one test alone;
                                  # one that takes over a minute fails
  flake8
  shellcheck deploy/install.sh deploy/host/manage.sh tools/check_autotag_image.sh    # after changing one of them
  ```
- **CI** (`.github/workflows/`): `ci.yml` runs the same on every push. `images.yml` builds both editions and runs the
  real picture models; it runs on `master` and by hand, so start it on your branch after a change to the tagger or the
  image. `release.yml` publishes the images and the install script for a pushed version tag.

## Code layout

```
src/photobook_db/
├── app.py          creates the services and the web application; contains no logic of its own
├── config.py       settings read from environment variables at startup
├── db/             database tables (models.py), connection and migrations
├── api/v1/         REST API: one router per resource
├── admin_web/      web admin pages (templates/) and their scripts, icons and stylesheet; no build step
├── services/       one package per service, each with a single responsibility
└── utils/          small helpers shared by several services
deploy/             the install script, the host helper behind Server Management (host/) and examples
docs/               the guides for admins, and the API schema
tests/              mirrors src/photobook_db/: tests/api/v1/test_server.py tests api/v1/server.py
tools/              scripts for building and checking the container images; not part of the server
```

**Routers and admin pages are thin.** They validate the input, call a service and turn the result
into a response. Decisions live in the services, where they can be unit-tested, and the REST API
and the admin pages use the same services.

### Service layout

```
services/<service_name>/       snake_case, e.g. services/tags/
├── __init__.py                public interface: the only module other code may import
└── _<module>.py               internals, e.g. _normalise.py
```

| Service | What it does |
|---|---|
| `access` | the only place that decides what a user may see and use: highest rating and restricted tags |
| `album_library` | the albums as one user knows them: list, search, change |
| `albums` | what is said about an album itself: name, rating, tags of its own |
| `auth` | accounts, passwords, logins and the signed links for videos |
| `auto_tagging` | learns tags and adds them, and finds nearly equal pictures; the models run in a process of their own |
| `duplicates` | the pairs the tagger found, joined into sets |
| `importer` | takes uploads: checks a file, reads its facts and stores it |
| `jobs` | work in the background: moving files, facts and tags of older files, deleting for good |
| `media` | photos and videos: their tags, album order, rotation, deletion and merging |
| `previews` | thumbnails and the pictures shown while scrubbing through a video |
| `same_machine` | whether an app runs on the server's own computer |
| `search` | the search language and the search |
| `server_management` | requests to the host helper: port, folders, update |
| `server_settings` | the settings of the web admin |
| `storage` | the files in the library folder: the path template, writing and moving |
| `tag_admin` | renames, merges, owners and implications, with everything that follows from them |
| `tags` | tag names, namespaces and ratings |
| `updates` | asks GitHub for a newer release |
| `variants` | photos and videos linked as variants of each other |
| `video_probe` | the only service that runs FFmpeg |

- Services never create each other. `app.py` creates them and passes in their dependencies, so
  tests can pass in fakes.

## Database changes

The schema changes only through Alembic migrations in `src/photobook_db/db/migrations/versions/`,
one migration per reviewable change. The server applies them itself when it starts. Before a release,
the migrations added since the last one are squashed into one (such as `0006_release_0_4_0`), so that a
server of the last release upgrades in one step. `_RENAMED_REVISIONS` in `src/photobook_db/db/_migrations.py` then
names the last of the squashed ones, so that databases of the development version go on. Compare both ways on a copy
of a real database, every row and the schema, before the old ones go.

1. Change the tables in `src/photobook_db/db/models.py`.
2. Let Alembic write the migration. It compares the models with `migration-dev.sqlite3` in the
   repository root (ignored by git), so bring that file up to date first. Use the next number as id:
   ```sh
   alembic upgrade head
   alembic revision --autogenerate --rev-id 0007 -m "short description"
   ```
3. Read the generated file and tidy it up; it is code like any other.
4. `pytest` fails if the models and the migrations do not describe the same schema.

## API changes

The API schema is committed as [docs/openapi.json](docs/openapi.json), and a test checks that it matches the code. After an intended API change, update it with:

```sh
photobook-db openapi > docs/openapi.json
```

## Python style

Formatting follows PEP 8, checked by flake8 with a maximum line length of 120 columns.

| What | Style | Example |
|---|---|---|
| Modules, packages, functions, variables | `snake_case` | `server_info()` |
| Classes | `PascalCase` | `ServerInfo` |
| Constants | `UPPER_SNAKE_CASE` | `API_VERSION` |
| Internal modules and names | leading `_` | `_normalise.py` |

- **Type hints everywhere.** Every function has type hints for its parameters and its return type.
- **Names are verbose.** No single-letter names, not even for loop counters: `image_index`, not `i`.
- **Each function has a single responsibility.**
- **Comments are short** and only where they add something the code does not already say.

## License headers

Every source file starts with an SPDX header:

```python
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios
```
