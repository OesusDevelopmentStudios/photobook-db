# Install guide

This guide sets up photobook-db on the computer where you use the photobook desktop app, step by step. The
server then runs in the background as a service of your user, never as root. For a server on a NAS or a
Raspberry Pi, see [A server on another computer](remote-server.md) instead.

With the server on the same computer, the desktop app can also show a photo's or video's file in its folder
("Open Containing Folder").

The install script does all of this for you. It asks where things go, each with a default, and needs no
`sudo` once Podman is installed:

```sh
curl -fsSL https://github.com/OesusDevelopmentStudios/photobook-db/releases/latest/download/install.sh | sh
```

Add `-s -- --help` to see its options, e.g. `| sh -s -- --version 0.4.0` for a fixed release, or
`| sh -s -- --auto-tagging` for the edition that tags photos and videos by itself ([Auto tagging](auto-tagging.md)).

The script also adds a small helper next to the container. With it, the web admin changes the server's port and
folders and installs updates: see [Server Management](#server-management).

To do it by hand instead, follow the steps below. A server set up by hand works the same, without the helper;
running the script later with `--replace` adds it.

## What you need

- **Podman 4.6 or newer**, with systemd. Fedora, Ubuntu 24.04 and Debian 13 have it.
- About 230 MB for the container image (with FFmpeg, for videos), and room for your photos and videos. The
  auto-tagging edition, which tags photos and videos by itself, needs about 620 MB and a faster computer:

| | Standard | Auto tagging: minimum | Auto tagging: recommended |
|---|---|---|---|
| Processor | 64-bit Intel, AMD or ARM | Intel or AMD with AVX2 (most since 2013–2015); ARM with dot product (ARMv8.2) | a desktop or server processor of the last 5 years |
| Cores | 1 | 4 | 6 or more |
| Memory | 1 GB | 4 GB (below 2 GB it is not possible) | 8 GB |
| Extra disk space | – | 1 GB | 1 GB |
| Graphics card | not used | not needed, not used | not needed, not used |
| One picture, one core | – | at most 5 seconds | about 1 second a drawing, 0.1 seconds a photo |
| First reading of 10,000 pictures, one core | – | drawings up to 14 hours | drawings about 3 hours, photos about 15 minutes; with 4 cores, drawings about 1 hour 15 minutes |

Auto tagging is not recommended on a Raspberry Pi and similar small boards: see [Auto tagging](auto-tagging.md).

## 1. Install Podman

Fedora:
```sh
sudo dnf install podman
```

Ubuntu:
```sh
sudo apt install podman
```

Arch:
```sh
sudo pacman -S podman
```

## 2. Make the folders

The photos and videos go into a library folder; the database and the thumbnails go into `.photobook` inside it, so
one folder holds everything to back up:

```sh
mkdir -p ~/Pictures/photobook-library/.photobook ~/.config/containers/systemd
```

To keep them elsewhere, use your own paths here and in the next step.

## 3. Write the unit file

The unit file tells systemd how to run the server's container. Copy all of this into a terminal:

```sh
cat > ~/.config/containers/systemd/photobook-db.container <<'EOF'
[Unit]
Description=photobook-db photo and video library server

[Container]
Image=ghcr.io/oesusdevelopmentstudios/photobook-db:latest
AutoUpdate=registry
ContainerName=photobook-db
# Only this computer can connect. For other devices too: PublishPort=8737:8737
PublishPort=127.0.0.1:8737:8737

# The photos and videos, and the database with the thumbnails
Volume=%h/Pictures/photobook-library:/library:Z
Volume=%h/Pictures/photobook-library/.photobook:/data:Z

# Lets the desktop app see that the server runs on this computer, and where the library is
Volume=/etc/machine-id:/run/host/machine-id:ro
Environment=PHOTOBOOK_HOST_LIBRARY_DIR=%h/Pictures/photobook-library
# Shown to the admin, as the server only knows its folder in the container
Environment=PHOTOBOOK_HOST_DATA_DIR=%h/Pictures/photobook-library/.photobook

# Files the server writes belong to you
UserNS=keep-id:uid=1000,gid=1000

HealthCmd=python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8737/api/v1/server/info', timeout=5)"
HealthInterval=1m

[Service]
Restart=on-failure
# The first start downloads the image
TimeoutStartSec=900

[Install]
WantedBy=default.target
EOF
```

`%h` is your home folder; systemd fills it in. Some changes you may want:

- **Another port**, if 8737 is taken: change the first number only, e.g. `PublishPort=127.0.0.1:9000:8737`.
  The app then connects to port 9000.
- **Other devices too**, e.g. the app on a laptop: `PublishPort=8737:8737`. If the computer has a firewall,
  open the port, e.g. on Fedora:
  `sudo firewall-cmd --add-port=8737/tcp --permanent && sudo firewall-cmd --reload`.
- **Auto tagging**, on a computer that has what it needs (above):
  `Image=ghcr.io/oesusdevelopmentstudios/photobook-db:latest-autotag`. See [Auto tagging](auto-tagging.md).

## 4. Start it

```sh
systemctl --user daemon-reload
systemctl --user start photobook-db
```

The first start downloads the image, which can take a few minutes. The server then starts again each time
you log in. To start it at boot, also before you log in, turn on lingering; it starts every service of
yours that starts at login at boot instead:

```sh
loginctl enable-linger
```

## 5. Create the admin account

On its first start, the server writes a one-time **setup code** to its log:

```sh
podman logs photobook-db 2>&1 | grep "setup code"
```

Open <http://localhost:8737/admin/setup> in a browser, enter the code and create the admin account. Then,
at <http://localhost:8737/admin>, create accounts for the other people who use the library.

## 6. Connect the desktop app

In photobook, choose **Use a Local Server…** on the Welcome page, set the port if you changed it, connect,
and log in with your account. The app warns that the connection is not encrypted (plain HTTP): on your own
computer that is fine.

## Server Management

With the helper the install script adds, the web admin's **Settings** change the server itself. Each change asks for
your password again.

- **Settings → Server → Port:** the server restarts on the new port within seconds. The desktop app, and any other
  device, then needs the new address.
- **Settings → Server → Library folder** and **Database folder:** the photos and videos, or the database with the
  thumbnails, move to an empty or new folder in your home folder or under `/mnt`, `/media`, `/run/media` or `/srv`.
  A database inside the library folder moves with it. On the same disk the folder is only renamed, which takes seconds.
  To another disk everything is copied and checked first, and the old copy is removed once the server runs with the new
  one. The server is stopped while the files move, and the page says about how long that takes. Don't restart the
  computer meanwhile.
- **Settings → Updates → Update**, when a newer release is out: it is downloaded while the server runs, the
  database is backed up to `.photobook/backups/` (the last 3 backups are kept), and the server restarts. If the new
  version does not start, the old one comes back with its database. A release of a new 0.x line needs the new
  desktop app too, so the page asks a second time.

If anything goes wrong, the server stays as it was and the page says why. The helper is
`~/.local/libexec/photobook-db/manage.sh`, started by `photobook-db-manage.path`; it logs to
`~/.local/state/photobook-db/manage.log`.

## Later

- **Updates:** with one click in the web admin (see [Server Management](#server-management)), or by themselves
  once a day: `systemctl --user enable --now podman-auto-update.timer`. The timer makes no backup of the database, and
  also installs a new 0.x line, which needs the new desktop app too. For the update to 0.4, see
  [Updating from 0.3 to 0.4](updating-to-0.4.md).
- **Stop or start it:** `systemctl --user stop photobook-db`, `systemctl --user start photobook-db`.
- **Backups:** copy the library folder, with `.photobook` in it. Stop the server first, so that the copy of the
  database is complete. An update from the web admin also backs up the database to `.photobook/backups/` first.
- **Remove it:** `systemctl --user stop photobook-db`, remove the unit file, then
  `systemctl --user daemon-reload`. The library folder stays; delete it yourself if you want to. To remove the
  helper too: `systemctl --user disable --now photobook-db-manage.path`, then delete
  `~/.config/systemd/user/photobook-db-manage.path` and `.service`, `~/.local/libexec/photobook-db`,
  `~/.local/share/photobook-db` and `~/.local/state/photobook-db`.
