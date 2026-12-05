#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios
#
# The host helper of photobook-db: changes what a container cannot change for itself, when the web admin's
# Server Management page asks. It runs as your user, started by photobook-db-manage.path when the server
# writes a request into the folder it shares with this computer (/manage in the container). install.sh copies
# it out of the server's image.
#
# The request is a file "request" of key=value lines; anything not listed here is refused:
#   id=<letters, digits, ->   repeated in status.json, so the server knows which request an outcome answers
#   kind=port, value=<1024…65535>   publish the server on another port of this computer
# The outcome and what the unit says now go to status.json next to it; the log stays on this computer.
# Without a request it only writes status.json, so the server sees that a helper is there.
#
# The container can write anything into the shared folder, so nothing there is trusted: the request is taken out
# of it first and checked, and status.json is replaced, never written through.

set -eu

HELPER_VERSION=1  # tells the server which requests it can make; grows when a request is added or changed
SERVICE=photobook-db
SERVER_PORT=8737  # inside the container
MANAGE="$HOME/.local/share/photobook-db/manage"
UNIT="${XDG_CONFIG_HOME:-$HOME/.config}/containers/systemd/photobook-db.container"
LOG="$HOME/.local/state/photobook-db/manage.log"
PORT_WAIT=180  # seconds for the server to answer its health check after a port change

now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

log() { printf '%s %s\n' "$(now)" "$*" >>"$LOG"; }

# Text from the request, safe to log and show: no control characters, at most 100 characters.
shown() { printf '%s' "$1" | tr -d '\000-\037' | cut -c 1-100; }

json_string() { printf '"%s"' "$(printf '%s' "$1" | tr -d '\000-\037' | sed 's/\\/\\\\/g; s/"/\\"/g')"; }

json_string_or_null() {
    if [ -n "$1" ]; then json_string "$1"; else printf null; fi
}

# --- What the unit says now

# The last value of a key, as systemd reads a key given twice.
unit_value() { sed -n "s/^$1=//p" "$UNIT" | tail -n 1; }

# The host side of a volume, e.g. the library folder for /library; %h is the home folder.
volume_source() {
    source=$(sed -n "s#^Volume=\(.*\):$1\(:[^:]*\)\{0,1\}\$#\1#p" "$UNIT" | tail -n 1)
    case $source in
        %h/*) source="$HOME/${source#%h/}" ;;
    esac
    printf '%s' "$source"
}

publish_count() { grep -c '^PublishPort=' "$UNIT" || true; }

# PublishPort=[address:]port:8737, split into its parts.
read_publish() {
    publish=$(unit_value PublishPort)
    published_to=${publish##*:}
    host_side=${publish%:*}
    unit_port=${host_side##*:}
    case $host_side in
        *:*) unit_address=${host_side%:*} ;;
        *) unit_address="" ;;
    esac
}

unit_json() {
    if [ ! -f "$UNIT" ]; then
        printf null
        return
    fi

    read_publish
    case $unit_port in
        "" | *[!0-9]*) port_json=null ;;
        *) port_json=$unit_port ;;
    esac
    printf '{"port": %s, "address": %s, "image": %s, "library_dir": %s, "data_dir": %s}' \
        "$port_json" "$(json_string "$unit_address")" "$(json_string_or_null "$(unit_value Image)")" \
        "$(json_string_or_null "$(volume_source /library)")" "$(json_string_or_null "$(volume_source /data)")"
}

# --- status.json

state=idle
request_id=""
request_kind=""
request_value=""
outcome=""
message=""
finished_at=""

log_tail() {
    [ -f "$LOG" ] || return 0
    tail -n 20 "$LOG" | {
        separator=""
        while IFS= read -r line; do
            printf '%s\n    %s' "$separator" "$(json_string "$line")"
            separator=","
        done
    }
}

# Written next to it and renamed over it: the server never reads half of it, and a link the container put in its
# place is replaced rather than followed (-T: also a link to a folder).
write_status() {
    new_status=$(mktemp "$MANAGE/.status.XXXXXX")
    if [ -n "$request_kind" ]; then
        request_json=$(printf '{"id": %s, "kind": %s, "value": %s}' "$(json_string_or_null "$request_id")" \
            "$(json_string "$request_kind")" "$(json_string "$request_value")")
    else
        request_json=null
    fi
    {
        printf '{\n'
        printf '  "helper_version": %s,\n' "$HELPER_VERSION"
        printf '  "state": %s,\n' "$(json_string "$state")"
        printf '  "unit": %s,\n' "$(unit_json)"
        printf '  "request": %s,\n' "$request_json"
        printf '  "outcome": %s,\n' "$(json_string_or_null "$outcome")"
        printf '  "message": %s,\n' "$(json_string_or_null "$message")"
        printf '  "finished_at": %s,\n' "$(json_string_or_null "$finished_at")"
        printf '  "log": [%s\n  ]\n' "$(log_tail)"
        printf '}\n'
    } >"$new_status"
    mv -fT "$new_status" "$MANAGE/status.json"
}

# done: carried out; refused: nothing was changed; failed: tried, and the old settings are back.
finish() {
    outcome=$1
    message=$2
    finished_at=$(now)
    state=idle
    log "$outcome: $message"
    write_status
}

# --- Changing the unit

swapped=no

quadlet_program() {
    for candidate in "$(command -v quadlet || true)" /usr/libexec/podman/quadlet /usr/lib/podman/quadlet; do
        if [ -n "$candidate" ] && [ -x "$candidate" ]; then
            printf '%s' "$candidate"
            return
        fi
    done
}

# Quadlet's own check of a unit, without installing it. Without Quadlet's program (moved by a distribution) the
# health check after the restart still catches a unit that does not work.
unit_is_valid() {  # the unit, alone in its folder
    quadlet=$(quadlet_program)
    if [ -z "$quadlet" ]; then
        log "quadlet not found: the new unit is not checked before the restart"
        return 0
    fi

    QUADLET_UNIT_DIRS=$(dirname "$1") "$quadlet" -dryrun -user >"$work/quadlet.out" 2>&1 \
        && grep -q "^---$SERVICE.service---" "$work/quadlet.out"
}

put_unit() {  # file; copied next to the unit and renamed, so systemd never reads half of it
    cp "$1" "$UNIT.new"
    mv -f "$UNIT.new" "$UNIT"
}

# True once the restarted server answers its health check. Every step is checked here: set -e does not act in a
# function called as a condition.
restart_and_wait() {  # seconds
    if ! systemctl --user daemon-reload; then
        log "systemd did not reload its units"
        return 1
    fi
    if ! systemctl --user restart "$SERVICE"; then
        log "the restart failed"
        return 1
    fi

    waited=0
    while :; do
        health=$(podman inspect --format '{{.State.Health.Status}}' "$SERVICE" 2>/dev/null || true)
        [ "$health" != healthy ] || return 0
        if systemctl --user is-failed --quiet "$SERVICE"; then
            log "the service failed"
            return 1
        fi
        if [ "$waited" -ge "$1" ]; then
            log "no answer to the health check after $1 s (${health:-no health status})"
            return 1
        fi
        sleep 2
        waited=$((waited + 2))
    done
}

# Restarts the server with the new unit; if it does not come up, the old unit goes back and starts again.
apply_unit() {  # new unit, seconds to wait
    cp -p "$UNIT" "$work/old.container"
    swapped=yes
    put_unit "$1"
    if restart_and_wait "$2"; then
        swapped=no
        return 0
    fi

    log "putting the old unit back"
    put_unit "$work/old.container"
    swapped=no
    restart_and_wait "$2" || log "the server does not start with the old unit either; see journalctl --user -u $SERVICE"
    return 1
}

port_in_use() {
    command -v ss >/dev/null 2>&1 || return 1
    [ -n "$(ss -ltnH "sport = :$1" 2>/dev/null)" ]
}

change_port() {
    port=$1
    case $port in
        "" | 0* | *[!0-9]*) finish refused "$(shown "$port") is not a port number."; return ;;
    esac
    if [ "${#port}" -gt 5 ] || [ "$port" -lt 1024 ] || [ "$port" -gt 65535 ]; then
        finish refused "The port must be between 1024 and 65535."
        return
    fi

    read_publish
    if [ "$(publish_count)" -ne 1 ] || [ "$published_to" != "$SERVER_PORT" ]; then
        finish refused "The unit does not publish the server's port $SERVER_PORT exactly once; change it by hand."
        return
    fi
    if [ "$port" = "$unit_port" ]; then
        finish refused "The server uses port $port already."
        return
    fi
    if port_in_use "$port"; then
        finish refused "Port $port is in use on this computer."
        return
    fi

    old_port=$unit_port
    mkdir "$work/unit"
    awk -v line="PublishPort=${unit_address:+$unit_address:}$port:$SERVER_PORT" \
        '/^PublishPort=/ { print line; next } { print }' "$UNIT" >"$work/unit/$SERVICE.container"
    if ! unit_is_valid "$work/unit/$SERVICE.container"; then
        log "quadlet: $(head -c 2000 "$work/quadlet.out")"
        finish refused "Quadlet does not accept the unit with port $port; nothing was changed."
        return
    fi

    log "changing the port from $old_port to $port"
    if apply_unit "$work/unit/$SERVICE.container" "$PORT_WAIT"; then
        finish "done" "The server now listens on port $port."
    else
        finish failed "The server did not start on port $port; it is back on port $old_port."
    fi
}

# --- A request from start to end

# Whatever stops the helper halfway, the server is not left with a unit it may not start with, and status.json
# does not stay "working".
on_exit() {
    code=$?
    set +e
    if [ "$swapped" = yes ]; then
        log "stopped halfway (exit $code); putting the old unit back"
        put_unit "$work/old.container"
        systemctl --user daemon-reload
        systemctl --user restart "$SERVICE"
        swapped=no
    fi
    if [ "$state" = working ]; then
        finish failed "The helper stopped halfway; the old settings are back."
    fi
    rm -rf "$work"
}

mkdir -p "$MANAGE" "$(dirname "$LOG")"
if [ -f "$LOG" ] && [ "$(wc -l <"$LOG")" -gt 1000 ]; then
    tail -n 500 "$LOG" >"$LOG.new" && mv -f "$LOG.new" "$LOG"
fi

work=$(mktemp -d "${XDG_RUNTIME_DIR:-/tmp}/photobook-db-manage.XXXXXX")
trap on_exit EXIT
trap 'exit 1' HUP INT TERM

if [ ! -e "$MANAGE/request" ] && [ ! -L "$MANAGE/request" ]; then
    write_status
    exit 0
fi

# Taken out of the shared folder first: the server may write the next request meanwhile.
mv -fT "$MANAGE/request" "$work/request"
if [ -L "$work/request" ] || [ ! -f "$work/request" ] || [ "$(wc -c <"$work/request")" -gt 4096 ]; then
    request_kind=unreadable
    finish refused "The request is not a small plain file."
    exit 0
fi

request_field() { sed -n "s/^$1=//p" "$work/request" | head -n 1 | tr -d '\000-\037'; }
request_id=$(request_field id | cut -c 1-64)
case $request_id in
    *[!A-Za-z0-9-]*) request_id="" ;;
esac
request_kind=$(shown "$(request_field kind)")
request_value=$(shown "$(request_field value)")
[ -n "$request_kind" ] || request_kind=none
log "request ${request_id:-without id}: $request_kind $request_value"

if [ ! -f "$UNIT" ]; then
    finish refused "There is no unit $UNIT to change."
    exit 0
fi

state=working
write_status
case $request_kind in
    port) change_port "$request_value" ;;
    *) finish refused "The helper does not know the request \"$request_kind\"." ;;
esac
