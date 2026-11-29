# A server on another computer

This guide sets up photobook-db on a computer that the desktop app reaches over the network, such as a NAS,
a Raspberry Pi or a home server. For a server on the computer where you use the app, follow the
[install guide](install-guide.md) instead.

There are two ways:

- **With Podman** (the simpler one): the container image brings everything the server needs, FFmpeg included.
- **With pipx**, without containers: you install FFmpeg yourself.

## What you need

- A Linux computer with systemd. The container image is for amd64 and arm64 (a 64-bit Raspberry Pi OS).
- With Podman: **Podman 4.4 or newer**. With pipx: **Python 3.12 or newer** and **pipx**.
- A name or address under which your other devices reach it, e.g. `raspberrypi.local`.

## With Podman

Run the install script on that computer, e.g. in an SSH session, with `--lan` so that other devices can
connect:

```sh
curl -fsSL https://github.com/OesusDevelopmentStudios/photobook-db/releases/latest/download/install.sh | sh -s -- --lan
```

It asks where things go, each with a default; `-s -- --help` lists its options. If the computer has a firewall,
open the port, e.g. on Fedora:
`sudo firewall-cmd --add-port=8737/tcp --permanent && sudo firewall-cmd --reload`.

To set it up by hand instead, follow the [install guide](install-guide.md) with `PublishPort=8737:8737` in the
unit file. [deploy/photobook-db.container](../deploy/photobook-db.container) is a unit file with a comment on
each setting.

On its first start, the server writes a one-time setup code to its log:

```sh
podman logs photobook-db 2>&1 | grep "setup code"
```

Then go on with [Create the admin account](#create-the-admin-account).

## With pipx

### 1. Install FFmpeg

The server takes videos only if `ffmpeg` and `ffprobe` are on its `PATH` when it starts. They must decode
H.264 and HEVC, which phones record; a video that FFmpeg cannot decode is refused with "The video cannot be
decoded". Without FFmpeg, the server takes photos only.

Debian, Ubuntu and Raspberry Pi OS (both decoders included):
```sh
sudo apt install ffmpeg
```

Fedora: its `ffmpeg-free` decodes H.264 only through OpenH264 and has no HEVC decoder. Use the `ffmpeg` package
from [RPM Fusion](https://rpmfusion.org/Configuration) instead:
```sh
sudo dnf swap ffmpeg-free ffmpeg --allowerasing
```

To check, both lines must be listed:
```sh
ffmpeg -hide_banner -decoders | grep -E ' (h264|hevc) '
```

### 2. Install the server

```sh
pipx install git+https://github.com/OesusDevelopmentStudios/photobook-db@v0.2.0
```

Use the tag of the [latest release](https://github.com/OesusDevelopmentStudios/photobook-db/releases/latest).

### 3. Run it as a service

[deploy/photobook-db.service](../deploy/photobook-db.service) runs the server as a service of your user. Get it
from the same release, read its comments, and change the folders in it if you want:

```sh
mkdir -p ~/.config/systemd/user
curl -fsSL -o ~/.config/systemd/user/photobook-db.service \
    https://raw.githubusercontent.com/OesusDevelopmentStudios/photobook-db/v0.2.0/deploy/photobook-db.service
systemctl --user daemon-reload
systemctl --user enable --now photobook-db
loginctl enable-linger
```

`loginctl enable-linger` starts it at boot, also before you log in. Open the port in the firewall as above.

On its first start, the server writes a one-time setup code to its log:

```sh
journalctl --user -u photobook-db | grep "setup code"
```

## Create the admin account

On another device, open `http://raspberrypi.local:8737/admin/setup` (with your computer's name), enter the
setup code and create the admin account. Then, at `/admin`, create accounts for the other people who use the
library.

## Use HTTPS

Without it, passwords, photos and videos cross the network unencrypted, and the desktop app warns about it.
On your home network you may accept that; over the internet, don't. Put a reverse proxy that speaks HTTPS in
front of the server: [deploy/Caddyfile.example](../deploy/Caddyfile.example) sets up Caddy, which gets and
renews its certificates by itself.

The desktop app plays a video through a link that carries its own signature. Whoever has the link can play
that one video until it expires, 12 hours later, or its login ends. A proxy that writes an access log records
these links: keep such a log private, or leave it off (Caddy writes none unless you turn it on).

## Connect the desktop app

In photobook, choose **Use a Remote Server…** on the Welcome page, enter the server's address, e.g.
`raspberrypi.local:8737` or your HTTPS name, choose **Check** and log in with your account.

## Later

- **Updates:** with Podman, as in the [install guide](install-guide.md#later). With pipx:
  `pipx install --force git+https://github.com/OesusDevelopmentStudios/photobook-db@vX.Y.Z` with the new
  release's tag, then `systemctl --user restart photobook-db`.
- **Backups:** stop the server, then copy the library folder and the database folder: with the install script,
  the database is in `.photobook` in the library folder; with pipx, in `~/.local/share/photobook-db` unless
  you changed it.
- **Remove it:** with Podman, as in the [install guide](install-guide.md#later). With pipx:
  `systemctl --user disable --now photobook-db`, remove the service file and `pipx uninstall photobook-db`.
  The library and the database stay; delete them yourself if you want to.
