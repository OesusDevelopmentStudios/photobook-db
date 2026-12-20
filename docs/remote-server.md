# A server on another computer

This guide sets up photobook-db on a computer that the desktop app reaches over the network, such as a NAS,
a Raspberry Pi or a home server. For a server on the computer where you use the app, follow the
[install guide](install-guide.md) instead.

The server runs in a container with Podman; the container image brings everything it needs, FFmpeg included.

## What you need

- A Linux computer with systemd. The container image is for amd64 and arm64 (a 64-bit Raspberry Pi OS). The
  auto-tagging edition is for both too, but needs a faster computer: on a Raspberry Pi it is not recommended
  ([Auto tagging](auto-tagging.md)).
- **Podman 4.6 or newer**.
- A name or address under which your other devices reach it, e.g. `raspberrypi.local`.

## Install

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

Updates, backups and removing the server work as on the computer where you use the app: see the
[install guide](install-guide.md#later). So does [Server Management](install-guide.md#server-management) in the web
admin. After a port change there, a reverse proxy in front of the server needs the new port too.
