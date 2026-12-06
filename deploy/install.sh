#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios
#
# Installs photobook-db on this computer: a Podman container that systemd runs as a service of your user,
# never as root. It asks where things go, each with a default, writes the Quadlet unit, starts the server,
# adds the host helper for the web admin's Server Management and tells you how to create the admin account.
#
#   curl -fsSL https://github.com/OesusDevelopmentStudios/photobook-db/releases/latest/download/install.sh | sh
#   curl -fsSL …/install.sh | sh -s -- --version 0.2.0     # a fixed release instead of the latest
#   sh install.sh --help                                   # every question as an option

set -eu

IMAGE=ghcr.io/oesusdevelopmentstudios/photobook-db
SERVER_PORT=8737  # inside the container
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/containers/systemd"
UNIT_FILE="$UNIT_DIR/photobook-db.container"
START_TIMEOUT=900  # seconds; the first start downloads the image
# The host helper: the server asks it through MANAGE_DIR (/manage inside) for what a container cannot change itself.
# The paths are fixed: the helper and its units use them too.
MANAGE_DIR="$HOME/.local/share/photobook-db/manage"
HELPER="$HOME/.local/libexec/photobook-db/manage.sh"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
HELPER_IN_IMAGE=/usr/share/photobook-db/host
# Written when this script turns lingering on, so that a later run knows it may offer to turn it off again
LINGER_NOTE="$HOME/.local/share/photobook-db/linger"

usage() {
    cat <<'EOF'
Installs the photobook-db server for your user with Podman and systemd.

Usage: install.sh [options]

  --library DIR    where the photos and videos go (default: ~/Pictures/photobook-library)
  --database DIR   the database and thumbnails (default: .photobook in the library folder)
  --port PORT      the port on this computer (default: 8737)
  --lan            other devices can connect too (default: only this computer)
  --no-lan
  --boot           start the server at boot, also before you log in (default); asks before turning on
                   lingering, which starts all your user services at boot
  --no-boot        start it when you log in (to the desktop, if lingering stays on)
  --version X      a fixed release, e.g. 0.2.0, not updated by itself (default: the latest, updated daily
                   if podman-auto-update.timer is on)
  --replace        replace an existing photobook-db unit; its answers are the defaults
  --yes            ask nothing: use the options given and the defaults
  -h, --help       this text
EOF
}

fail() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

# The answer to a question, read from the terminal: stdin is this script itself under `curl … | sh`.
# Prints the default if nothing is typed, or if --yes was given.
ask() {
    if [ "$assume_defaults" = yes ]; then
        printf '%s' "$2"
        return
    fi

    printf '%s (Default: %s): ' "$1" "$2" >/dev/tty
    IFS= read -r reply </dev/tty || fail "no answer"
    printf '%s' "${reply:-$2}"
}

ask_yes_no() {
    while :; do
        answer=$(ask "$1" "$2") || exit 1
        case $answer in
            y | Y | yes) printf yes; return ;;
            n | N | no) printf no; return ;;
        esac
    done
}

# An absolute path; ~ is the home folder. Podman's volume syntax and systemd's specifiers rule out some
# characters.
folder() {
    # shellcheck disable=SC2088  # a ~ typed as an answer, which the shell does not expand
    case $1 in
        "~") path=$HOME ;;
        "~/"*) path="$HOME/${1#"~/"}" ;;
        /*) path=$1 ;;
        *) path="$PWD/$1" ;;
    esac
    case $path in
        *[[:space:]:%]*) fail "$path: a folder for the server cannot contain spaces, ':' or '%'" ;;
    esac
    printf '%s' "${path%/}"
}

version=""
library=""
database=""
port=""
lan=""
boot=""
assume_defaults=no
replace=no

while [ $# -gt 0 ]; do
    case $1 in
        --library | --database | --port | --version)
            [ $# -ge 2 ] || fail "$1 needs a value"
            case $1 in
                --library) library=$2 ;;
                --database) database=$2 ;;
                --port) port=$2 ;;
                --version) version=${2#v} ;;
            esac
            shift
            ;;
        --lan) lan=yes ;;
        --no-lan) lan=no ;;
        --boot) boot=yes ;;
        --no-boot) boot=no ;;
        --replace) replace=yes ;;
        --yes) assume_defaults=yes ;;
        -h | --help) usage; exit 0 ;;
        *) fail "unknown option $1 (see --help)" ;;
    esac
    shift
done

# What is needed before anything is asked
[ "$(id -u)" -ne 0 ] || fail "run this as your own user, not as root: the server runs as a service of yours"
command -v podman >/dev/null 2>&1 \
    || fail "Podman is needed: sudo dnf install podman (Ubuntu, Debian: sudo apt install podman)"
# The unit below needs Quadlet's UserNS=keep-id:uid=…,gid=… and Health* keys (4.5) and AutoUpdate= (4.6); an older
# Quadlet refuses unknown keys, and the server would never start.
podman_version=$(podman --version | sed -n 's/^podman version \([0-9]*\)\.\([0-9]*\).*/\1 \2/p')
# shellcheck disable=SC2086  # the two numbers
set -- $podman_version
if [ $# -ne 2 ] || [ "$1" -lt 4 ] || { [ "$1" -eq 4 ] && [ "$2" -lt 6 ]; }; then
    fail "Podman 4.6 or newer is needed; this is $(podman --version)"
fi
systemctl --user show-environment >/dev/null 2>&1 \
    || fail "systemd does not run for your user; log in to a desktop first"
# Not ':', a special builtin: a failed redirection on one ends the whole script.
if [ "$assume_defaults" = no ] && ! { true </dev/tty; } 2>/dev/null; then
    fail "no terminal to ask in: give the options and --yes (see --help)"
fi

# The service of a pipx install (before 0.3.0) has the container's name, and a unit file of the user's own wins over
# the one Quadlet makes: the old server would go on running instead of the container.
if [ -e "$SYSTEMD_USER_DIR/photobook-db.service" ]; then
    fail "an older photobook-db service is set up ($SYSTEMD_USER_DIR/photobook-db.service) and would run instead of
the container. Stop and remove it first:
  systemctl --user disable --now photobook-db
  rm $SYSTEMD_USER_DIR/photobook-db.service"
fi

if [ -e "$UNIT_FILE" ] && [ "$replace" = no ]; then
    [ "$assume_defaults" = no ] || fail "$UNIT_FILE exists already; add --replace to replace it"
    [ "$(ask_yes_no "photobook-db is set up already. Replace its unit file? The photos, videos and database stay" no)" = yes ] \
        || { echo "Nothing changed."; exit 0; }
fi

# The host side of a volume in the existing unit, e.g. the library folder for /library; %h is the home folder.
unit_volume() {
    source=$(sed -n "s#^Volume=\(.*\):$1\(:[^:]*\)\{0,1\}\$#\1#p" "$UNIT_FILE" | tail -n 1)
    case $source in
        %h/*) source="$HOME/${source#%h/}" ;;
    esac
    printf '%s' "$source"
}

# An existing unit's answers are the defaults: Server Management may have changed them since the last run.
default_library="$HOME/Pictures/photobook-library"
default_database=""
default_port=8737
default_lan=no
if [ -e "$UNIT_FILE" ]; then
    default_library=$(unit_volume /library)
    default_library=${default_library:-$HOME/Pictures/photobook-library}
    default_database=$(unit_volume /data)
    publish=$(sed -n 's/^PublishPort=//p' "$UNIT_FILE" | tail -n 1)  # [address:]port:8737
    if [ -n "$publish" ]; then
        host_side=${publish%:*}
        default_port=${host_side##*:}
        case $host_side in
            127.0.0.1:*) default_lan=no ;;
            *) default_lan=yes ;;
        esac
    fi
fi

# The questions not answered by options
[ -n "$library" ] || library=$(ask "Library folder, for the photos and videos" "$default_library")
library=$(folder "$library")
[ -n "$database" ] || database=$(ask "Database folder, also for the thumbnails" "${default_database:-$library/.photobook}")
database=$(folder "$database")
[ -n "$port" ] || port=$(ask "Port" "$default_port")
case $port in
    "" | *[!0-9]*) fail "$port is not a port number" ;;
esac
if [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then
    fail "$port is not a port number"
fi
[ -n "$lan" ] || lan=$(ask_yes_no "Can other devices in the network connect too?" "$default_lan")
[ -n "$boot" ] || boot=$(ask_yes_no "Start the server at boot, also before you log in?" yes)

# Lingering starts the user's services at boot: all of them, so it is never changed without asking.
linger=$(loginctl show-user "$(id -u)" -p Linger --value 2>/dev/null || true)
[ "$linger" = yes ] || rm -f "$LINGER_NOTE"
change_linger=""
wanted_by=default.target  # with the user's services: at boot with lingering, else at login
if [ "$boot" = yes ] && [ "$linger" != yes ]; then
    echo "Starting at boot needs lingering, which is off for your user. With it, every service of yours that"
    echo "starts when you log in starts at boot instead."
    if [ "$(ask_yes_no "Turn lingering on?" yes)" = yes ]; then
        change_linger=enable-linger
    else
        boot=no
    fi
elif [ "$boot" = no ] && [ "$linger" = yes ]; then
    if [ -e "$LINGER_NOTE" ]; then
        echo "Lingering is on for your user: photobook-db's install.sh turned it on ($(cat "$LINGER_NOTE"))."
        echo "Other services of yours may rely on it since."
        [ "$(ask_yes_no "Turn lingering off?" no)" = no ] || change_linger=disable-linger
    fi
    # Lingering stays on, so the user's services start at boot: this one waits for a desktop login instead.
    [ "$change_linger" = disable-linger ] || wanted_by=graphical-session.target
fi

manage_dir=$(folder "$MANAGE_DIR")
mkdir -p "$library" "$database" "$manage_dir" "$UNIT_DIR"

if [ -n "$version" ]; then
    image="$IMAGE:$version"
    image_lines="Image=$image"
else
    image="$IMAGE:latest"
    image_lines="Image=$image
AutoUpdate=registry"
fi
health_command="python3 -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:$SERVER_PORT/api/v1/server/info', timeout=5)\""

if [ "$lan" = yes ]; then
    publish="PublishPort=$port:$SERVER_PORT"
else
    publish="PublishPort=127.0.0.1:$port:$SERVER_PORT"
fi

# Lets the desktop app see that the server runs on this computer; some containers have no machine ID.
machine_lines=""
if [ -r /etc/machine-id ]; then
    machine_lines="Volume=/etc/machine-id:/run/host/machine-id:ro
Environment=PHOTOBOOK_HOST_LIBRARY_DIR=$library"
fi

cat >"$UNIT_FILE" <<EOF
# Written by photobook-db's install.sh. Run it again to change the answers.

[Unit]
Description=photobook-db photo and video library server

[Container]
$image_lines
ContainerName=photobook-db
$publish
Volume=$library:/library:Z
Volume=$database:/data:Z
# Server Management in the web admin asks the host helper through this folder
Volume=$manage_dir:/manage:Z
$machine_lines
# Files the server writes belong to you
UserNS=keep-id:uid=1000,gid=1000
HealthCmd=$health_command
HealthInterval=1m
# Checked every 2 seconds until the server first answers: a restart is known to have worked within seconds
HealthStartupCmd=$health_command
HealthStartupInterval=2s

[Service]
Restart=on-failure
TimeoutStartSec=$START_TIMEOUT

[Install]
WantedBy=$wanted_by
EOF
echo "Wrote $UNIT_FILE"

systemctl --user daemon-reload
echo "Starting photobook-db; the first start downloads the image, which can take a few minutes…"
systemctl --user restart photobook-db || fail "the server did not start; see: journalctl --user -u photobook-db"
case $change_linger in
    enable-linger)
        loginctl enable-linger
        mkdir -p "$(dirname "$LINGER_NOTE")"
        echo "turned on $(date +%Y-%m-%d)" >"$LINGER_NOTE"
        ;;
    disable-linger)
        loginctl disable-linger
        rm -f "$LINGER_NOTE"
        ;;
esac

if command -v curl >/dev/null 2>&1; then
    waited=0
    until curl -fsS -o /dev/null "http://127.0.0.1:$port/api/v1/server/info" 2>/dev/null; do
        systemctl --user is-failed --quiet photobook-db \
            && fail "the server did not start; see: journalctl --user -u photobook-db"
        [ "$waited" -lt "$START_TIMEOUT" ] || fail "the server did not answer; see: journalctl --user -u photobook-db"
        sleep 2
        waited=$((waited + 2))
    done
fi

# One file of the image's host helper, replaced only once it is complete.
copy_from_image() {  # name, where it goes
    if podman run --rm --entrypoint cat "$image" "$HELPER_IN_IMAGE/$1" >"$2.new" 2>/dev/null && [ -s "$2.new" ]; then
        mv -f "$2.new" "$2"
    else
        rm -f "$2.new"
        return 1
    fi
}

# From the image, so the helper always matches the server; releases before 0.3.0 have none.
mkdir -p "$(dirname "$HELPER")" "$SYSTEMD_USER_DIR"
if copy_from_image manage.sh "$HELPER" \
    && copy_from_image photobook-db-manage.path "$SYSTEMD_USER_DIR/photobook-db-manage.path" \
    && copy_from_image photobook-db-manage.service "$SYSTEMD_USER_DIR/photobook-db-manage.service"; then
    chmod 755 "$HELPER"
    systemctl --user daemon-reload
    systemctl --user enable --now photobook-db-manage.path
    systemctl --user start photobook-db-manage.service  # its first status, so the server sees the helper
    echo "Added the host helper for Server Management in the web admin: $HELPER"
else
    echo "This version of photobook-db has no helper for Server Management in the web admin."
fi

echo
echo "photobook-db runs at http://localhost:$port"
setup_code=$(podman logs photobook-db 2>&1 | sed -n 's/.*setup code \([^[:space:]]*\).*/\1/p' | tail -n 1)
if [ -n "$setup_code" ]; then
    echo "Create the admin account at http://localhost:$port/admin/setup with the setup code $setup_code"
else
    echo "Log in to the web admin at http://localhost:$port/admin"
fi
echo "Then connect the desktop app to http://localhost:$port"
if [ "$wanted_by" = graphical-session.target ]; then
    echo "It starts when you log in to your desktop, not over SSH or a console: lingering is on for your user."
fi
if [ "$lan" = yes ]; then
    echo "Other devices connect to this computer's name or address, port $port;"
    echo "open that port in the firewall if there is one."
fi
